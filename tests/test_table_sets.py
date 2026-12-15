"""Per-table-set partition schemes, below the API.

A table set picks any subset of (instrument, year, month) as its partition
keys. These tests pin what changes with the scheme — what a write requires,
what a read filters on — and what must not change for the default scheme.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from improv.ids import (
    make_partition_keys,
    requires_timestamp,
    resolve_partition_fields,
    validate_partition_by,
)
from improv.models.image import ImageRecord
from improv.models.provenance import ProvenanceEnvelope
from improv.plugins.geolocation import GeoLocationPlugin
from improv.plugins.sample_context import SampleContextPlugin
from improv.service import ImageService
from improv.store.tables import create_service_tables, service_tables

TS = datetime(2024, 1, 15, 12, 0, 0, tzinfo=timezone.utc)


# --- ids helpers -------------------------------------------------------------

def test_validate_partition_by_accepts_any_subset_in_any_order():
    assert validate_partition_by([]) == []
    assert validate_partition_by(("month", "instrument")) == ["month", "instrument"]


@pytest.mark.parametrize("bad", [["site"], ["year", "year"]])
def test_validate_partition_by_rejects(bad):
    with pytest.raises(ValueError):
        validate_partition_by(bad)


def test_requires_timestamp_only_for_time_keys():
    assert requires_timestamp(["instrument", "year", "month"])
    assert requires_timestamp(["month"])
    assert not requires_timestamp(["instrument"])
    assert not requires_timestamp([])


def test_make_partition_keys_is_limited_to_the_scheme(parsers):
    image_id = "ALPHA_20240115T120000_001"
    assert make_partition_keys(image_id, parsers, partition_by=["instrument"]) == {
        "instrument": "ALPHA"
    }
    assert make_partition_keys(image_id, parsers, partition_by=[]) == {}


def test_make_partition_keys_without_instrument_key_never_raises(parsers):
    """No parser match and no hint is only fatal when the scheme needs instrument."""
    assert make_partition_keys("UNKNOWN", parsers, partition_by=["year"]) == {}
    with pytest.raises(ValueError, match="no parser matched"):
        make_partition_keys("UNKNOWN", parsers, partition_by=["instrument"])


def test_resolve_partition_fields_normalizes_naive_timestamp(parsers):
    fields = resolve_partition_fields(
        "ALPHA_20240115T120000_001", datetime(2024, 3, 1, 8), parsers
    )
    assert fields["timestamp"].tzinfo is timezone.utc
    assert (fields["instrument"], fields["year"], fields["month"]) == ("ALPHA", 2024, 3)


def test_resolve_partition_fields_timestamp_rules(parsers):
    with pytest.raises(ValueError, match="no timestamp"):
        resolve_partition_fields("X1", None, parsers, "ARCH", ["instrument", "year"])
    fields = resolve_partition_fields("X1", None, parsers, "ARCH", ["instrument"])
    assert fields == {"timestamp": None, "instrument": "ARCH", "year": None, "month": None}


def test_resolve_partition_fields_allows_no_instrument_when_not_partitioned(parsers):
    fields = resolve_partition_fields("X1", None, parsers, None, [])
    assert fields["instrument"] is None


# --- table declarations ------------------------------------------------------

def test_every_table_uses_the_sets_scheme():
    plugins = [GeoLocationPlugin(), SampleContextPlugin()]
    for p in plugins:
        p.partition_by = ["instrument"]
    specs = list(service_tables(plugins, ["instrument"]))
    assert [s.name for s in specs] == ["images", "provenance", "geolocation_index", "sample_index"]
    assert all(s.partition_by == ["instrument"] for s in specs)


def test_plugin_scheme_mismatch_is_rejected():
    """A hand-built plugin list whose index scheme disagrees with its set."""
    with pytest.raises(ValueError, match="geolocation"):
        list(service_tables([GeoLocationPlugin()], ["instrument"]))


def test_default_scheme_is_unchanged():
    specs = list(service_tables([GeoLocationPlugin()]))
    assert all(s.partition_by == ["instrument", "year", "month"] for s in specs)


# --- service on a set with no time partition ---------------------------------

@pytest.fixture
def archive_service(store, session):
    """A set like Sibert's archive images: partitioned on instrument only, no dates."""
    plugins = [SampleContextPlugin()]
    for p in plugins:
        p.partition_by = ["instrument"]
    create_service_tables(store, plugins, ["instrument"])
    return ImageService(
        store=store,
        session=session,
        plugins=plugins,
        partition_by=["instrument"],
    )


def test_image_without_timestamp_round_trips(archive_service):
    archive_service.ingest_images(
        [ImageRecord(image_id="site3_sampleA_0001", instrument="ARCH")]
    )
    got = archive_service.get_image("site3_sampleA_0001", instrument="ARCH")
    assert got is not None
    assert got.timestamp is None
    assert (got.instrument, got.year, got.month) == ("ARCH", None, None)


def test_image_with_timestamp_still_gets_year_month(archive_service):
    archive_service.ingest_images(
        [ImageRecord(image_id="site3_sampleA_0002", instrument="ARCH", timestamp=TS)]
    )
    got = archive_service.get_image("site3_sampleA_0002", instrument="ARCH")
    assert (got.year, got.month) == (2024, 1)


def test_provenance_without_timestamp_round_trips(archive_service):
    env = ProvenanceEnvelope(
        image_id="site3_sampleA_0001",
        kind="sample_context",
        source="archive",
        instrument="ARCH",
        data={"sample_id": "sampleA", "source": "site3"},
    )
    archive_service.ingest_provenance([env])
    archive_service.ingest_provenance([env])  # retry collapses on read

    got = archive_service.get_provenance("site3_sampleA_0001", instrument="ARCH")
    assert len(got) == 1
    assert got[0].timestamp is None
    plugin = archive_service._plugins["sample_context"]
    assert plugin.query_by_sample_id(archive_service._store, "sampleA") == [
        "site3_sampleA_0001"
    ]


def test_instrument_partitioned_set_still_needs_an_instrument(archive_service):
    with pytest.raises(ValueError, match="no parser matched"):
        archive_service.ingest_images([ImageRecord(image_id="site3_sampleA_0003")])


def test_time_partitioned_set_rejects_missing_timestamp(store_with_tables, session, parsers):
    svc = ImageService(store=store_with_tables, session=session, parsers=parsers)
    with pytest.raises(ValueError, match="no timestamp"):
        svc.ingest_images([ImageRecord(image_id="ALPHA_20240115T120000_001")])
    with pytest.raises(ValueError, match="no timestamp"):
        svc.ingest_provenance(
            [ProvenanceEnvelope(image_id="ALPHA_20240115T120000_001", kind="k", source="s", data={})]
        )


def test_unpartitioned_set_needs_neither(store, session):
    create_service_tables(store, [], [])
    svc = ImageService(store=store, session=session, partition_by=[])
    svc.ingest_images([ImageRecord(image_id="free_1")])
    assert svc.get_image("free_1") is not None


def test_blob_key_with_no_timestamps_uses_latest_write(archive_service):
    for key in ("blob/v1", "blob/v2"):
        archive_service.ingest_provenance(
            [ProvenanceEnvelope(
                image_id="site3_sampleA_0001", kind="blob", source=key,
                instrument="ARCH", data={"object_key": key},
            )]
        )
    assert archive_service.get_blob_key("site3_sampleA_0001", instrument="ARCH") == "blob/v2"


def test_object_key_uses_the_sets_prefix(store, session):
    svc = ImageService(store=store, session=session, object_prefix="stingray/")
    assert svc.object_key("A_1") == "stingray/A_1"
