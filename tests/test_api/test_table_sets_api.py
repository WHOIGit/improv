"""Two table sets behind one API: URL routing, isolation, per-set rules.

``main`` uses the default scheme (instrument/year/month) with the test parsers;
``archive`` partitions on instrument only, has no parsers, accepts records
without a timestamp, and keeps its image bytes under an ``archive/`` prefix.
"""

from __future__ import annotations

import pytest
from amplify_db_utils import DuckDBParquetConfig, DuckDBParquetStore
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from storage.fs import HashdirStore

from improv.api.auth import StaticTokenVerifier
from improv.api.deps import LoadedTableSet
from improv.api.routers import include_routers
from improv.config import ImprovConfig, TableSetConfig
from improv.oltp.models import Base
from improv.plugins.geolocation import GeoLocationPlugin
from improv.plugins.sample_context import SampleContextPlugin
from improv.store.tables import create_service_tables

from tests.conftest import AlphaParser, BetaParser
from tests.test_api.conftest import TEST_TOKEN

ALPHA_ID = "ALPHA_20240115T120000_001"


@pytest.fixture
def api(tmp_path):
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    archive_plugins = [SampleContextPlugin()]
    for p in archive_plugins:
        p.partition_by = ["instrument"]
    sets = {
        "main": TableSetConfig(
            name="main",
            db_config=DuckDBParquetConfig(root=str(tmp_path / "main")),
            parsers=[AlphaParser(), BetaParser()],
            plugins=[GeoLocationPlugin(), SampleContextPlugin()],
        ),
        "archive": TableSetConfig(
            name="archive",
            db_config=DuckDBParquetConfig(root=str(tmp_path / "archive")),
            partition_by=["instrument"],
            plugins=archive_plugins,
            object_prefix="archive/",
        ),
    }
    loaded = {}
    for name, ts in sets.items():
        store = DuckDBParquetStore(ts.db_config)
        create_service_tables(store, ts.plugins, ts.partition_by)
        loaded[name] = LoadedTableSet(config=ts, store=store)

    storage = HashdirStore(str(tmp_path / "objects"))
    app = FastAPI()
    app.state.table_sets = loaded
    app.state.session_factory = sessionmaker(bind=engine)
    app.state.config = ImprovConfig(
        table_sets=sets, database_url="sqlite:///:memory:", storage=storage
    )
    app.state.verifier = StaticTokenVerifier(TEST_TOKEN)
    include_routers(app)

    with TestClient(app) as c:
        c.headers["Authorization"] = f"Bearer {TEST_TOKEN}"
        yield c, storage
    engine.dispose()


def test_unknown_set_is_404(api):
    client, _ = api
    resp = client.get(f"/sets/nope/images/{ALPHA_ID}/metadata")
    assert resp.status_code == 404
    assert "archive" in resp.json()["detail"] and "main" in resp.json()["detail"]


def test_old_unscoped_image_urls_are_gone(api):
    client, _ = api
    assert client.get(f"/images/{ALPHA_ID}/metadata").status_code == 404


def test_sets_are_isolated(api):
    client, _ = api
    resp = client.post(
        "/sets/main/images/ingest",
        json={"image_id": ALPHA_ID, "timestamp": "2024-01-15T12:00:00Z"},
    )
    assert resp.status_code == 201
    assert client.get(f"/sets/main/images/{ALPHA_ID}/metadata").status_code == 200
    # Same ID, other set: not there.
    resp = client.get(f"/sets/archive/images/{ALPHA_ID}/metadata", params={"instrument": "ALPHA"})
    assert resp.status_code == 404


def test_archive_accepts_images_without_timestamp(api):
    client, _ = api
    resp = client.post(
        "/sets/archive/images/ingest",
        json={"image_id": "site3_A_0001", "instrument": "ARCH"},
    )
    assert resp.status_code == 201, resp.text
    body = client.get(
        "/sets/archive/images/site3_A_0001/metadata", params={"instrument": "ARCH"}
    ).json()
    assert body["timestamp"] is None
    assert body["instrument"] == "ARCH"


def test_main_rejects_images_without_timestamp(api):
    client, _ = api
    resp = client.post("/sets/main/images/ingest", json={"image_id": ALPHA_ID})
    assert resp.status_code == 422
    assert "no timestamp" in resp.json()["detail"]


def test_archive_provenance_without_timestamp(api):
    client, _ = api
    resp = client.post(
        "/sets/archive/images/site3_A_0001/provenance",
        params={"instrument": "ARCH"},
        json={"kind": "sample_context", "source": "s", "data": {"sample_id": "A", "source": "site3"}},
    )
    assert resp.status_code == 201, resp.text
    records = client.get(
        "/sets/archive/images/site3_A_0001/provenance", params={"instrument": "ARCH"}
    ).json()
    assert len(records) == 1 and records[0]["timestamp"] is None


def test_main_rejects_provenance_without_timestamp(api):
    client, _ = api
    resp = client.post(
        f"/sets/main/images/{ALPHA_ID}/provenance",
        json={"kind": "k", "source": "s", "data": {}},
    )
    assert resp.status_code == 422


def test_image_bytes_use_the_sets_object_prefix(api):
    client, storage = api
    storage.put("archive/site3_A_0001", b"archive-bytes")
    storage.put(ALPHA_ID, b"main-bytes")

    assert client.get("/sets/archive/images/site3_A_0001").content == b"archive-bytes"
    assert client.get(f"/sets/main/images/{ALPHA_ID}").content == b"main-bytes"
    # The archive set does not see an unprefixed key.
    storage.put("site3_A_0002", b"x")
    assert client.get("/sets/archive/images/site3_A_0002").status_code == 404


def test_global_routes_stay_unscoped(api):
    client, _ = api
    resp = client.post(
        "/instruments",
        json={"name": "ARCH", "type": "archive", "deployment_start": "2007-01-01T00:00:00Z"},
    )
    assert resp.status_code == 201, resp.text
    assert client.get("/instruments/ARCH").status_code == 200
    assert client.get("/sets/archive/instruments/ARCH").status_code == 404
