"""ImprovConfig and load_config().

improv stores each instrument class in its own **table set**: its own VAST DB
schema (or DuckDB root), with the same table names inside (``images``,
``provenance``, plugin index tables), its own partition scheme, ID parsers
and plugins. Table sets are declared in a TOML file; connection settings and
secrets stay in environment variables.

Table sets file (IMPROV_TABLE_SETS_FILE), one ``[sets.<name>]`` table per set::

    [sets.ifcb]
    partition_by  = ["instrument", "year", "month"]  # subset of these; default all
    parsers       = ["ifcb"]                          # PARSER_REGISTRY names
    plugins       = ["geolocation", "sample_context"] # PLUGIN_REGISTRY names
    vastdb_schema = "improv_ifcb"   # vastdb backend; default: the set name
    duckdb_root   = "/data/ifcb"    # duckdb backend; default: IMPROV_DB_ROOT/<name>
    object_prefix = "ifcb/"         # prefix for image-byte keys; default ""

Set names must match ``[a-z][a-z0-9_]*`` — they appear in URLs
(``/sets/<name>/...``), schema names and folder names. A set whose
``partition_by`` has neither year nor month accepts records without a
timestamp.

Environment variables (for load_config):

Table sets
  IMPROV_TABLE_SETS_FILE  — path to the TOML file above      [required]

Columnar store (shared by every table set)
  IMPROV_DB_BACKEND       — "duckdb" (default) or "vastdb"
  IMPROV_DB_ROOT          — base path or s3:// URL; each set defaults to
                            IMPROV_DB_ROOT/<set name>        [duckdb, required
                            unless every set has duckdb_root]
  IMPROV_S3_ENDPOINT      — S3 endpoint as bare host:port    [duckdb, optional]
  IMPROV_S3_ACCESS_KEY    — S3 access key                    [duckdb, optional]
  IMPROV_S3_SECRET_KEY    — S3 secret key                    [duckdb, optional]
  IMPROV_S3_USE_SSL       — "false" for an http-only endpoint [duckdb, optional]
  IMPROV_DUCKDB_THREADS   — DuckDB thread count              [duckdb, optional]
  IMPROV_VASTDB_ENDPOINT  — VAST DB endpoint                 [vastdb, required]
  IMPROV_VASTDB_ACCESS_KEY, IMPROV_VASTDB_SECRET_KEY         [vastdb, required]
  IMPROV_VASTDB_BUCKET                                       [vastdb, required]
  (the schema is per table set: ``vastdb_schema`` in the file)

OLTP database (shared by every table set)
  IMPROV_DATABASE_URL     — SQLAlchemy URL (PostgreSQL or SQLite); required to
                            serve the REST surface

Object store (at most one; S3 wins if both are set)
  IMPROV_OBJECT_BUCKET    — S3 bucket for image bytes and blobs
  IMPROV_OBJECT_S3_ENDPOINT   — full URL *with scheme*
  IMPROV_OBJECT_S3_ACCESS_KEY, IMPROV_OBJECT_S3_SECRET_KEY
  IMPROV_OBJECT_S3_CA_BUNDLE  — CA bundle path for an internal CA (optional)
  IMPROV_STORAGE_PATH     — local/NFS path for HashdirStore object storage

Auth
  IMPROV_API_TOKEN        — shared bearer token for the REST surface (required
                            for service mode; protects every write endpoint plus
                            ingest-task read and classifier decode)
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from amplify_db_utils import DuckDBParquetConfig

from improv.ids import DEFAULT_PARTITION_BY, validate_partition_by

if TYPE_CHECKING:
    from amplify_db_utils.vastdb_store import VastDBConfig
    from improv.ids import ImageIdParser
    from improv.plugins import ProvenancePlugin
    from storage.object import ObjectStore


@dataclass
class TableSetConfig:
    """One instrument class's tables: where they live and how they are keyed.

    Every table in the set (``images``, ``provenance``, each plugin's index
    table) is created in ``db_config``'s schema/root and partitioned on
    ``partition_by``. Each plugin's ``partition_by`` is set to the same list
    when the set is loaded, so a plugin's own ``create_index`` agrees with
    ``improv schema sync``.
    """

    name: str
    db_config: "DuckDBParquetConfig | VastDBConfig"
    partition_by: list[str] = field(default_factory=lambda: list(DEFAULT_PARTITION_BY))
    parsers: "list[ImageIdParser]" = field(default_factory=list)
    plugins: "list[ProvenancePlugin]" = field(default_factory=list)
    object_prefix: str = ""


@dataclass
class ImprovConfig:
    # Columnar table sets, by name — at least one is required to serve
    table_sets: dict[str, TableSetConfig]

    # OLTP database — required for service mode; omit for batch-producer use
    database_url: str | None = None

    # Object store for image bytes and binary products — optional, shared by
    # every table set (each set separates its keys with object_prefix)
    storage: "ObjectStore | None" = None

    # Shared bearer token for the REST surface — required for service mode
    api_token: str | None = None


# ---------------------------------------------------------------------------
# Plugin and parser registries
#
# Each table set selects plugins and parsers by name in the table sets file.
# Values are zero-argument factories, and instrument-specific
# ones import inside the factory so that core stays importable without their
# dependencies — the same discipline improv.plugins.__init__ follows.
#
# A plugin that is configured but absent means its index table is never
# registered and its provenance kind is never indexed. That failure is silent
# at the data layer, so an unknown name raises here instead.
# ---------------------------------------------------------------------------


def _geolocation() -> "ProvenancePlugin":
    from improv.plugins.geolocation import GeoLocationPlugin

    return GeoLocationPlugin()


def _sample_context() -> "ProvenancePlugin":
    from improv.plugins.sample_context import SampleContextPlugin

    return SampleContextPlugin()


def _blob() -> "ProvenancePlugin":
    from improv.plugins.blob import BlobPlugin

    return BlobPlugin()


def _machine_classification() -> "ProvenancePlugin":
    from improv.plugins.classification import MachineClassificationPlugin

    return MachineClassificationPlugin()


def _ifcb_features() -> "ProvenancePlugin":
    from improv.plugins.ifcb import IFCBFeaturesPlugin

    return IFCBFeaturesPlugin()


def _ifcb_cnn_classification() -> "ProvenancePlugin":
    from improv.plugins.ifcb import IFCBCNNClassificationPlugin

    return IFCBCNNClassificationPlugin()


def _ifcb_parser() -> "ImageIdParser":
    from improv.plugins.ifcb import IFCBImageIdParser

    return IFCBImageIdParser()


#: Name → factory for provenance plugins selectable in a table set's ``plugins``.
PLUGIN_REGISTRY: dict[str, Callable[[], "ProvenancePlugin"]] = {
    "geolocation": _geolocation,
    "sample_context": _sample_context,
    "blob": _blob,
    "machine_classification": _machine_classification,
    "ifcb_features": _ifcb_features,
    "ifcb_cnn_classification": _ifcb_cnn_classification,
}

#: Name → factory for image ID parsers selectable in a table set's ``parsers``.
PARSER_REGISTRY: dict[str, Callable[[], "ImageIdParser"]] = {
    "ifcb": _ifcb_parser,
}


def _build_from_registry(
    names: list[str],
    registry: dict[str, Callable[[], object]],
    source: str,
) -> list:
    """Instantiate registry entries for *names*, preserving order.

    Raises RuntimeError on an unknown or duplicated name rather than silently
    skipping it — a missing plugin is invisible until queries come back empty.
    """
    built = []
    seen: set[str] = set()
    for name in names:
        if name not in registry:
            raise RuntimeError(
                f"Unknown name {name!r} in {source}. "
                f"Available: {', '.join(sorted(registry))}."
            )
        if name in seen:
            raise RuntimeError(f"Duplicate name {name!r} in {source}.")
        seen.add(name)
        built.append(registry[name]())
    return built


def build_plugins(
    names: list[str], source: str = "plugins"
) -> "list[ProvenancePlugin]":
    """Instantiate the named provenance plugins.

    *source* names where the list came from, for error messages.
    """
    return _build_from_registry(names, PLUGIN_REGISTRY, source)


def build_parsers(
    names: list[str], source: str = "parsers"
) -> "list[ImageIdParser]":
    """Instantiate the named image ID parsers.

    Order matters: parsers are tried in sequence and first match wins
    (see improv.ids.make_partition_keys).
    """
    return _build_from_registry(names, PARSER_REGISTRY, source)


# ---------------------------------------------------------------------------
# Environment loading
# ---------------------------------------------------------------------------


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    lowered = raw.strip().lower()
    if lowered in ("1", "true", "yes", "on"):
        return True
    if lowered in ("0", "false", "no", "off"):
        return False
    raise RuntimeError(f"{name} must be a boolean, got {raw!r}.")


def _env_int(name: str) -> int | None:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be an integer, got {raw!r}.") from None


def _require(name: str) -> str:
    """Read a required env var, reporting the variable name on failure."""
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} is required.")
    return value


def _backend() -> str:
    backend = os.environ.get("IMPROV_DB_BACKEND", "duckdb").strip().lower()
    if backend not in ("duckdb", "vastdb"):
        raise RuntimeError(
            f"Unknown IMPROV_DB_BACKEND {backend!r}. Expected 'duckdb' or 'vastdb'."
        )
    return backend


def _vastdb_config(schema: str) -> "VastDBConfig":
    # Imported lazily so non-VAST installs (local/CI) never load vastdb.
    from amplify_db_utils.vastdb_store import VastDBConfig

    return VastDBConfig(
        endpoint=_require("IMPROV_VASTDB_ENDPOINT"),
        access_key=_require("IMPROV_VASTDB_ACCESS_KEY"),
        secret_key=_require("IMPROV_VASTDB_SECRET_KEY"),
        bucket=_require("IMPROV_VASTDB_BUCKET"),
        schema=schema,
        add_written_at=True,
    )


def _duckdb_config(root: str) -> DuckDBParquetConfig:
    return DuckDBParquetConfig(
        root=root,
        s3_endpoint=os.environ.get("IMPROV_S3_ENDPOINT"),
        s3_access_key=os.environ.get("IMPROV_S3_ACCESS_KEY"),
        s3_secret_key=os.environ.get("IMPROV_S3_SECRET_KEY"),
        s3_use_ssl=_env_bool("IMPROV_S3_USE_SSL", True),
        threads=_env_int("IMPROV_DUCKDB_THREADS"),
    )


# ---------------------------------------------------------------------------
# Table sets file
# ---------------------------------------------------------------------------

_SET_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")

_SET_KEYS = frozenset(
    {"partition_by", "parsers", "plugins", "vastdb_schema", "duckdb_root", "object_prefix"}
)


def _str_list(value: object, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise RuntimeError(f"{where} must be a list of strings.")
    return value


def _opt_str(value: object, where: str) -> str | None:
    if value is not None and (not isinstance(value, str) or not value.strip()):
        raise RuntimeError(f"{where} must be a non-empty string.")
    return value


def build_table_set(name: str, spec: dict, backend: str) -> TableSetConfig:
    """Build one TableSetConfig from its ``[sets.<name>]`` table.

    Raises RuntimeError on an invalid name, an unknown key, an invalid
    partition scheme, or an unknown plugin/parser name.
    """
    where = f"table set {name!r}"
    if not _SET_NAME_RE.match(name):
        raise RuntimeError(
            f"Invalid {where}: names must match [a-z][a-z0-9_]* "
            "(they are used in URLs, schema names and folder names)."
        )
    if not isinstance(spec, dict):
        raise RuntimeError(f"{where} must be a TOML table.")
    unknown = sorted(set(spec) - _SET_KEYS)
    if unknown:
        raise RuntimeError(
            f"Unknown key(s) {unknown} in {where}. Allowed: {', '.join(sorted(_SET_KEYS))}."
        )

    raw_partition = spec.get("partition_by", list(DEFAULT_PARTITION_BY))
    try:
        partition_by = validate_partition_by(
            _str_list(raw_partition, f"{where} partition_by")
        )
    except ValueError as exc:
        raise RuntimeError(f"Invalid partition_by in {where}: {exc}") from None

    parsers = build_parsers(
        _str_list(spec.get("parsers", []), f"{where} parsers"), f"{where} parsers"
    )
    plugins = build_plugins(
        _str_list(spec.get("plugins", []), f"{where} plugins"), f"{where} plugins"
    )
    # Every table in a set shares its partition scheme (see store.tables).
    for plugin in plugins:
        plugin.partition_by = list(partition_by)

    object_prefix = spec.get("object_prefix", "")
    if not isinstance(object_prefix, str):
        raise RuntimeError(f"{where} object_prefix must be a string.")

    if backend == "vastdb":
        schema = _opt_str(spec.get("vastdb_schema"), f"{where} vastdb_schema") or name
        db_config = _vastdb_config(schema)
    else:
        root = _opt_str(spec.get("duckdb_root"), f"{where} duckdb_root")
        if root is None:
            base = os.environ.get("IMPROV_DB_ROOT")
            if not base:
                raise RuntimeError(
                    f"IMPROV_DB_ROOT is required: {where} has no duckdb_root."
                )
            root = f"{base.rstrip('/')}/{name}"
        db_config = _duckdb_config(root)

    return TableSetConfig(
        name=name,
        db_config=db_config,
        partition_by=partition_by,
        parsers=parsers,
        plugins=plugins,
        object_prefix=object_prefix,
    )


def _location(db_config: "DuckDBParquetConfig | VastDBConfig") -> str:
    """Where a set's tables live — used to reject two sets sharing one."""
    if isinstance(db_config, DuckDBParquetConfig):
        return db_config.root.rstrip("/")
    return f"{db_config.bucket}.{db_config.schema}"


def load_table_sets(path: str | Path, backend: str | None = None) -> dict[str, TableSetConfig]:
    """Read the table sets file at *path* and build every set.

    Raises RuntimeError if the file is missing or unreadable, declares no sets,
    or two sets would share one schema/root (their tables would collide).
    """
    backend = backend or _backend()
    try:
        with open(path, "rb") as f:
            doc = tomllib.load(f)
    except FileNotFoundError:
        raise RuntimeError(f"Table sets file not found: {path}") from None
    except OSError as exc:
        # e.g. IsADirectoryError: Docker creates a directory at a bind-mount
        # source that does not exist on the host.
        raise RuntimeError(f"Cannot read table sets file {path}: {exc}") from None
    except tomllib.TOMLDecodeError as exc:
        raise RuntimeError(f"Invalid TOML in table sets file {path}: {exc}") from None

    unknown = sorted(set(doc) - {"sets"})
    if unknown:
        raise RuntimeError(f"Unknown top-level key(s) {unknown} in {path}; expected [sets.<name>].")
    raw_sets = doc.get("sets")
    if not isinstance(raw_sets, dict) or not raw_sets:
        raise RuntimeError(f"No table sets declared in {path}; add at least one [sets.<name>].")

    sets = {name: build_table_set(name, spec, backend) for name, spec in raw_sets.items()}

    seen: dict[str, str] = {}
    for name, ts in sets.items():
        loc = _location(ts.db_config)
        if loc in seen:
            raise RuntimeError(
                f"Table sets {seen[loc]!r} and {name!r} both use {loc!r}; "
                "each set needs its own schema/root."
            )
        seen[loc] = name
    return sets


def _load_storage() -> "ObjectStore | None":
    """Build the object store from the environment, or None if unconfigured."""
    bucket = os.environ.get("IMPROV_OBJECT_BUCKET")
    if bucket:
        # Imported lazily: pulls boto3, which only the [s3] extra installs.
        from improv.objectstore import build_s3_object_store

        return build_s3_object_store(
            bucket=bucket,
            endpoint_url=_require("IMPROV_OBJECT_S3_ENDPOINT"),
            access_key=_require("IMPROV_OBJECT_S3_ACCESS_KEY"),
            secret_key=_require("IMPROV_OBJECT_S3_SECRET_KEY"),
            verify=os.environ.get("IMPROV_OBJECT_S3_CA_BUNDLE") or True,
        )

    storage_path = os.environ.get("IMPROV_STORAGE_PATH")
    if storage_path:
        from storage.fs import HashdirStore

        return HashdirStore(storage_path)

    return None


def load_config(*, include_storage: bool = True) -> ImprovConfig:
    """Build ImprovConfig from environment variables and the table sets file.

    Raises RuntimeError on a missing required variable, an invalid table sets
    file, or an unrecognized backend, plugin, or parser name.

    Args:
        include_storage: When False, leave ``storage`` as None instead of
            constructing the object store. Building it opens an S3 client or
            touches IMPROV_STORAGE_PATH, so a caller that only needs the
            columnar config — ``improv schema sync`` — would otherwise fail on
            an object store it never uses, in a container that need not have
            the storage path mounted.
    """
    backend = _backend()
    return ImprovConfig(
        table_sets=load_table_sets(_require("IMPROV_TABLE_SETS_FILE"), backend),
        database_url=os.environ.get("IMPROV_DATABASE_URL"),
        storage=_load_storage() if include_storage else None,
        api_token=os.environ.get("IMPROV_API_TOKEN"),
    )
