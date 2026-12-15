"""load_config(), the table sets file, and the plugin/parser registries.

A plugin that is configured but never instantiated fails silently — its index
table is not registered and its provenance kind is not indexed, which surfaces
much later as empty query results. These tests pin the loud-failure behaviour.
"""

from __future__ import annotations

import pytest
from amplify_db_utils import DuckDBParquetConfig

from improv.config import (
    PARSER_REGISTRY,
    PLUGIN_REGISTRY,
    build_parsers,
    build_plugins,
    load_config,
    load_table_sets,
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Drop every IMPROV_* var so tests don't inherit a developer's shell."""
    import os

    for key in list(os.environ):
        if key.startswith("IMPROV_"):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def sets_file(tmp_path, monkeypatch):
    """Write a table sets file, point IMPROV_TABLE_SETS_FILE at it, return a writer."""
    path = tmp_path / "table_sets.toml"

    def write(text: str):
        path.write_text(text)
        monkeypatch.setenv("IMPROV_TABLE_SETS_FILE", str(path))
        return path

    write('[sets.main]\nplugins = ["geolocation"]\n')
    return write


# --- registries ------------------------------------------------------------

def test_every_registered_plugin_instantiates():
    """Each registry entry must import and construct with no arguments."""
    for name in PLUGIN_REGISTRY:
        plugin = build_plugins([name])[0]
        assert isinstance(plugin.kind, str) and plugin.kind


def test_every_registered_parser_instantiates():
    for name in PARSER_REGISTRY:
        parser = build_parsers([name])[0]
        assert hasattr(parser, "parse")


def test_registered_plugin_kinds_are_unique():
    """Two plugins claiming one kind means the service silently routes to one."""
    kinds = [build_plugins([name])[0].kind for name in PLUGIN_REGISTRY]
    assert len(kinds) == len(set(kinds))


def test_unknown_plugin_name_raises():
    with pytest.raises(RuntimeError, match="no_such_plugin"):
        build_plugins(["no_such_plugin"])


def test_unknown_parser_name_raises():
    with pytest.raises(RuntimeError, match="no_such_parser"):
        build_parsers(["no_such_parser"])


def test_duplicate_plugin_name_raises():
    with pytest.raises(RuntimeError, match="Duplicate"):
        build_plugins(["geolocation", "geolocation"])


def test_plugin_order_is_preserved():
    names = ["sample_context", "geolocation", "blob"]
    assert [p.kind for p in build_plugins(names)] == names


# --- load_config -----------------------------------------------------------

def test_duckdb_backend_requires_db_root(monkeypatch, sets_file):
    monkeypatch.setenv("IMPROV_API_TOKEN", "t")
    with pytest.raises(RuntimeError, match="IMPROV_DB_ROOT"):
        load_config()


def test_unknown_backend_raises(monkeypatch):
    """Previously an UnboundLocalError from the unassigned db_cfg."""
    monkeypatch.setenv("IMPROV_DB_BACKEND", "postgres")
    with pytest.raises(RuntimeError, match="Unknown IMPROV_DB_BACKEND"):
        load_config()


def test_loads_duckdb_config(monkeypatch, tmp_path, sets_file):
    sets_file(
        '[sets.ifcb]\n'
        'plugins = ["geolocation", "sample_context"]\n'
        'parsers = ["ifcb"]\n'
        '[sets.archive]\n'
        'partition_by = ["instrument"]\n'
    )
    monkeypatch.setenv("IMPROV_DB_ROOT", str(tmp_path / "store"))
    monkeypatch.setenv("IMPROV_DATABASE_URL", "sqlite:///:memory:")
    monkeypatch.setenv("IMPROV_API_TOKEN", "secret")

    config = load_config()

    assert list(config.table_sets) == ["ifcb", "archive"]
    ifcb = config.table_sets["ifcb"]
    assert isinstance(ifcb.db_config, DuckDBParquetConfig)
    assert ifcb.db_config.root == str(tmp_path / "store" / "ifcb")
    assert ifcb.partition_by == ["instrument", "year", "month"]
    assert [p.kind for p in ifcb.plugins] == ["geolocation", "sample_context"]
    assert len(ifcb.parsers) == 1
    archive = config.table_sets["archive"]
    assert archive.partition_by == ["instrument"]
    assert archive.plugins == [] and archive.parsers == []
    assert config.database_url == "sqlite:///:memory:"
    assert config.api_token == "secret"
    assert config.storage is None


def test_table_sets_file_is_required(monkeypatch, tmp_path):
    monkeypatch.setenv("IMPROV_DB_ROOT", str(tmp_path / "store"))
    with pytest.raises(RuntimeError, match="IMPROV_TABLE_SETS_FILE"):
        load_config()


def test_backend_name_is_case_and_space_insensitive(monkeypatch, tmp_path, sets_file):
    monkeypatch.setenv("IMPROV_DB_BACKEND", "  DuckDB ")
    monkeypatch.setenv("IMPROV_DB_ROOT", str(tmp_path / "store"))
    assert isinstance(load_config().table_sets["main"].db_config, DuckDBParquetConfig)


def test_s3_use_ssl_and_threads_are_wired(monkeypatch, sets_file):
    monkeypatch.setenv("IMPROV_DB_ROOT", "s3://bucket/prefix/")
    monkeypatch.setenv("IMPROV_S3_ENDPOINT", "vast-s3.example:9000")
    monkeypatch.setenv("IMPROV_S3_USE_SSL", "false")
    monkeypatch.setenv("IMPROV_DUCKDB_THREADS", "4")

    db_config = load_config().table_sets["main"].db_config

    assert db_config.root == "s3://bucket/prefix/main"
    assert db_config.s3_use_ssl is False
    assert db_config.threads == 4


def test_bad_boolean_raises(monkeypatch, tmp_path, sets_file):
    monkeypatch.setenv("IMPROV_DB_ROOT", str(tmp_path / "store"))
    monkeypatch.setenv("IMPROV_S3_USE_SSL", "maybe")
    with pytest.raises(RuntimeError, match="IMPROV_S3_USE_SSL"):
        load_config()


def test_bad_thread_count_raises(monkeypatch, tmp_path, sets_file):
    monkeypatch.setenv("IMPROV_DB_ROOT", str(tmp_path / "store"))
    monkeypatch.setenv("IMPROV_DUCKDB_THREADS", "lots")
    with pytest.raises(RuntimeError, match="IMPROV_DUCKDB_THREADS"):
        load_config()


def test_vastdb_backend_reports_missing_var_by_name(monkeypatch, sets_file):
    """A missing VAST var must name itself, not surface as a bare KeyError."""
    pytest.importorskip("vastdb")
    monkeypatch.setenv("IMPROV_DB_BACKEND", "vastdb")
    monkeypatch.setenv("IMPROV_VASTDB_ENDPOINT", "https://vast.example")
    with pytest.raises(RuntimeError, match="IMPROV_VASTDB_ACCESS_KEY"):
        load_config()


# --- object store selection ------------------------------------------------

def test_storage_path_builds_hashdir_store(monkeypatch, tmp_path, sets_file):
    from storage.fs import HashdirStore

    monkeypatch.setenv("IMPROV_DB_ROOT", str(tmp_path / "store"))
    monkeypatch.setenv("IMPROV_STORAGE_PATH", str(tmp_path / "objects"))
    assert isinstance(load_config().storage, HashdirStore)


def test_object_bucket_requires_endpoint(monkeypatch, tmp_path, sets_file):
    pytest.importorskip("boto3")
    monkeypatch.setenv("IMPROV_DB_ROOT", str(tmp_path / "store"))
    monkeypatch.setenv("IMPROV_OBJECT_BUCKET", "images")
    with pytest.raises(RuntimeError, match="IMPROV_OBJECT_S3_ENDPOINT"):
        load_config()


def test_object_bucket_builds_s3_store(monkeypatch, tmp_path, sets_file):
    pytest.importorskip("boto3")
    from improv.objectstore import S3ObjectStore

    monkeypatch.setenv("IMPROV_DB_ROOT", str(tmp_path / "store"))
    monkeypatch.setenv("IMPROV_OBJECT_BUCKET", "images")
    monkeypatch.setenv("IMPROV_OBJECT_S3_ENDPOINT", "https://vast-s3.example")
    monkeypatch.setenv("IMPROV_OBJECT_S3_ACCESS_KEY", "ak")
    monkeypatch.setenv("IMPROV_OBJECT_S3_SECRET_KEY", "sk")

    storage = load_config().storage

    assert isinstance(storage, S3ObjectStore)
    assert storage.bucket_name == "images"


def test_s3_object_store_wins_over_storage_path(monkeypatch, tmp_path, sets_file):
    pytest.importorskip("boto3")
    from improv.objectstore import S3ObjectStore

    monkeypatch.setenv("IMPROV_DB_ROOT", str(tmp_path / "store"))
    monkeypatch.setenv("IMPROV_STORAGE_PATH", str(tmp_path / "objects"))
    monkeypatch.setenv("IMPROV_OBJECT_BUCKET", "images")
    monkeypatch.setenv("IMPROV_OBJECT_S3_ENDPOINT", "https://vast-s3.example")
    monkeypatch.setenv("IMPROV_OBJECT_S3_ACCESS_KEY", "ak")
    monkeypatch.setenv("IMPROV_OBJECT_S3_SECRET_KEY", "sk")

    assert isinstance(load_config().storage, S3ObjectStore)


# --- table sets file -------------------------------------------------------

def _load(path):
    return load_table_sets(path, backend="duckdb")


def test_plugins_get_their_sets_partition_scheme(tmp_path, monkeypatch):
    """Index tables must co-partition with the set's images (see store.tables)."""
    monkeypatch.setenv("IMPROV_DB_ROOT", str(tmp_path))
    path = tmp_path / "s.toml"
    path.write_text(
        '[sets.archive]\npartition_by = ["instrument"]\n'
        'plugins = ["geolocation", "sample_context", "machine_classification"]\n'
    )
    archive = _load(path)["archive"]
    assert all(p.partition_by == ["instrument"] for p in archive.plugins)


def test_plugin_instances_are_not_shared_between_sets(tmp_path, monkeypatch):
    monkeypatch.setenv("IMPROV_DB_ROOT", str(tmp_path))
    path = tmp_path / "s.toml"
    path.write_text(
        '[sets.a]\nplugins = ["geolocation"]\n'
        '[sets.b]\npartition_by = []\nplugins = ["geolocation"]\n'
    )
    sets = _load(path)
    assert sets["a"].plugins[0] is not sets["b"].plugins[0]
    assert sets["a"].plugins[0].partition_by == ["instrument", "year", "month"]
    assert sets["b"].plugins[0].partition_by == []


def test_explicit_duckdb_root_and_object_prefix(tmp_path):
    path = tmp_path / "s.toml"
    path.write_text(
        f'[sets.ifcb]\nduckdb_root = "{tmp_path / 'x'}"\nobject_prefix = "ifcb/"\n'
    )
    ifcb = _load(path)["ifcb"]  # IMPROV_DB_ROOT not needed when duckdb_root is set
    assert ifcb.db_config.root == str(tmp_path / "x")
    assert ifcb.object_prefix == "ifcb/"


@pytest.mark.parametrize(
    "text, match",
    [
        ('[sets.main]\npartition_by = ["site"]\n', "Unknown partition key"),
        ('[sets.main]\npartition_by = ["year", "year"]\n', "Duplicate partition key"),
        ('[sets.main]\npartition_by = "instrument"\n', "list of strings"),
        ('[sets.main]\nplugin = ["geolocation"]\n', "Unknown key"),
        ('[sets.main]\nplugins = ["nope"]\n', "table set 'main' plugins"),
        ('[sets.Main]\n', "Invalid table set"),
        ('[sets.main-1]\n', "Invalid table set"),
        ('[other]\nx = 1\n', "Unknown top-level"),
        ('', "No table sets declared"),
        ('[sets.main\n', "Invalid TOML"),
        ('[sets.main]\nobject_prefix = 3\n', "object_prefix"),
    ],
)
def test_invalid_table_sets_file_raises(tmp_path, monkeypatch, text, match):
    monkeypatch.setenv("IMPROV_DB_ROOT", str(tmp_path))
    path = tmp_path / "s.toml"
    path.write_text(text)
    with pytest.raises(RuntimeError, match=match):
        _load(path)


def test_two_sets_sharing_a_root_are_rejected(tmp_path):
    path = tmp_path / "s.toml"
    path.write_text(
        f'[sets.a]\nduckdb_root = "{tmp_path}"\n[sets.b]\nduckdb_root = "{tmp_path}/"\n'
    )
    with pytest.raises(RuntimeError, match="both use"):
        _load(path)


def test_missing_table_sets_file_raises(tmp_path):
    with pytest.raises(RuntimeError, match="not found"):
        _load(tmp_path / "nope.toml")


def test_vastdb_schema_defaults_to_set_name(monkeypatch, tmp_path):
    pytest.importorskip("vastdb")
    for var in ("ENDPOINT", "ACCESS_KEY", "SECRET_KEY", "BUCKET"):
        monkeypatch.setenv(f"IMPROV_VASTDB_{var}", "x")
    path = tmp_path / "s.toml"
    path.write_text('[sets.ifcb]\n[sets.stingray]\nvastdb_schema = "improv_stingray"\n')
    sets = load_table_sets(path, backend="vastdb")
    assert sets["ifcb"].db_config.schema == "ifcb"
    assert sets["stingray"].db_config.schema == "improv_stingray"


def test_table_sets_path_that_is_a_directory_raises(tmp_path):
    """Docker turns a missing bind-mount source into a directory."""
    with pytest.raises(RuntimeError, match="Cannot read table sets file"):
        _load(tmp_path)
