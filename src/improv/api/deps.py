"""FastAPI dependency injection helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterator

from fastapi import HTTPException, Request

from improv.service import ImageService

if TYPE_CHECKING:
    from amplify_db_utils import ColumnarStore

    from improv.config import TableSetConfig


@dataclass
class LoadedTableSet:
    """A table set's config plus the columnar store opened for it at startup."""

    config: "TableSetConfig"
    store: "ColumnarStore"


def get_service(request: Request) -> Iterator[ImageService]:
    """Yield an OLTP-only ImageService scoped to this request.

    For the global routes (instruments, samples, datasets, ingest tasks,
    classifier taxonomies), which touch only the shared OLTP database. The
    service has no columnar store, so a columnar call on it fails — routes that
    read or write images or provenance use ``get_set_service`` instead.

    A SQLAlchemy Session is not thread-safe, and every route is a sync ``def``
    that FastAPI runs in a threadpool — so the Session cannot be shared. Worker
    count is irrelevant to this: each worker process would still share one
    Session across its own threadpool.
    """
    state = request.app.state
    session = state.session_factory()
    try:
        yield ImageService(
            store=None,
            session=session,
            storage=state.config.storage,
        )
    finally:
        session.close()


def get_set_service(set_name: str, request: Request) -> Iterator[ImageService]:
    """Yield an ImageService for the table set named in the URL (``/sets/{set_name}/...``).

    The set's columnar store, parsers, plugins, partition scheme and object
    prefix are shared process-wide (opened once in ``create_app``'s lifespan);
    only the Session is per-request. ``ImageService.__init__`` is cheap enough
    to build per request.

    Raises:
        HTTPException: 404 if no table set has that name. Checked before a
            Session is opened.
    """
    state = request.app.state
    loaded: LoadedTableSet | None = state.table_sets.get(set_name)
    if loaded is None:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown table set {set_name!r}. "
            f"Configured: {', '.join(sorted(state.table_sets)) or '(none)'}.",
        )
    ts = loaded.config
    session = state.session_factory()
    try:
        yield ImageService(
            store=loaded.store,
            session=session,
            parsers=ts.parsers,
            plugins=ts.plugins,
            storage=state.config.storage,
            partition_by=ts.partition_by,
            object_prefix=ts.object_prefix,
        )
    finally:
        session.close()
