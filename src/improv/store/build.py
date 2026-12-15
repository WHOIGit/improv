"""Construct a ColumnarStore for one table set.

Shared by the API lifespan and the ``improv schema`` CLI so the two cannot
drift apart — the CLI must provision exactly the stores the workers will open.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from amplify_db_utils import ColumnarStore

    from amplify_db_utils import DuckDBParquetConfig
    from amplify_db_utils.vastdb_store import VastDBConfig


def build_store(db_config: "DuckDBParquetConfig | VastDBConfig") -> "ColumnarStore":
    """Build the columnar store for one table set's *db_config*.

    Creates no tables. Raises RuntimeError if the config is of an unrecognized
    type, or names the VAST backend without the ``vastdb`` extra installed.
    """
    from amplify_db_utils import DuckDBParquetConfig, DuckDBParquetStore

    # DuckDB checked first so non-VAST deployments never import vastdb.
    if isinstance(db_config, DuckDBParquetConfig):
        return DuckDBParquetStore(db_config)

    try:
        from amplify_db_utils.vastdb_store import VastDBConfig, VastDBStore
    except ImportError:
        # vastdb not installed, so db_config cannot be a VastDBConfig —
        # report the config error rather than the missing driver.
        raise RuntimeError(
            f"Unsupported db_config type: {type(db_config).__name__}"
        ) from None

    if isinstance(db_config, VastDBConfig):
        return VastDBStore(db_config)

    raise RuntimeError(
        f"Unsupported db_config type: {type(db_config).__name__}"
    )
