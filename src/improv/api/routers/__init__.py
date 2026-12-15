"""API routers and the single place that mounts them.

Two groups of routes:

- **Table-set routes** under ``/sets/{set_name}/...`` read or write a table
  set's columnar data: image records and bytes, provenance, blobs, decoded
  classifications, and a sample's images.
- **Global routes** touch only the shared OLTP database: instruments, samples,
  datasets, ingest tasks, classifier taxonomies and stateless decode.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI


def include_routers(app: "FastAPI") -> None:
    """Mount every improv router on *app*.

    Shared by ``create_app`` and the API tests so both serve the same routes.
    Order matters within ``/sets/{set_name}/images``: the images router (whose
    literal ``/search`` and ``/ingest`` must win over ``/{image_id}``) is
    mounted first.
    """
    from improv.api.routers import (
        blobs,
        classification,
        datasets,
        images,
        ingest_tasks,
        instruments,
        provenance,
        samples,
    )

    # Table-set routes
    app.include_router(images.router)
    app.include_router(provenance.router)
    app.include_router(blobs.router)
    app.include_router(classification.set_router)
    app.include_router(samples.set_router)

    # Global (OLTP-only) routes
    app.include_router(instruments.router)
    app.include_router(samples.router)
    app.include_router(datasets.router)
    app.include_router(ingest_tasks.router)
    app.include_router(classification.router)
