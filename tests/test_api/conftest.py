"""API test fixtures.

Builds a bare FastAPI app with routers but no lifespan, publishing the same
``app.state`` components ``create_app`` does — table_sets, session_factory,
config — so route dependencies exercise the production per-request session
path. The app has one table set, ``TEST_SET``, so columnar routes live under
``/sets/main/...``.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from amplify_db_utils import DuckDBParquetConfig, DuckDBParquetStore
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from improv.api.auth import StaticTokenVerifier
from improv.api.deps import LoadedTableSet
from improv.api.routers import include_routers
from improv.config import ImprovConfig, TableSetConfig
from improv.oltp.models import Base
from improv.plugins.geolocation import GeoLocationPlugin
from improv.plugins.sample_context import SampleContextPlugin
from improv.store.tables import create_service_tables

from tests.conftest import AlphaParser, BetaParser

# Shared token the test client authenticates with by default.
TEST_TOKEN = "test-token"

# The one table set the test app serves; columnar URLs are /sets/main/...
TEST_SET = "main"


@pytest.fixture
def client(tmp_path):
    db_config = DuckDBParquetConfig(root=str(tmp_path / "store"))
    store = DuckDBParquetStore(db_config)

    # StaticPool + check_same_thread=False: one shared connection so every
    # per-request Session sees the same in-memory SQLite database.
    from sqlalchemy.pool import StaticPool
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    plugins = [GeoLocationPlugin(), SampleContextPlugin()]
    parsers = [AlphaParser(), BetaParser()]
    create_service_tables(store, plugins)

    table_set = TableSetConfig(
        name=TEST_SET,
        db_config=db_config,
        parsers=parsers,
        plugins=plugins,
    )

    app = FastAPI()
    app.state.table_sets = {TEST_SET: LoadedTableSet(config=table_set, store=store)}
    app.state.session_factory = sessionmaker(bind=engine)
    app.state.config = ImprovConfig(
        table_sets={TEST_SET: table_set},
        database_url="sqlite:///:memory:",
    )
    app.state.verifier = StaticTokenVerifier(TEST_TOKEN)
    include_routers(app)

    with TestClient(app) as c:
        c.headers["Authorization"] = f"Bearer {TEST_TOKEN}"
        yield c

    engine.dispose()
