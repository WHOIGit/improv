"""ImageRecord — one row per image in the columnar store."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class ImageRecord(BaseModel):
    # Envelope
    image_id: str
    # Acquisition time. Optional only in a table set that does not partition
    # on year/month (e.g. archive data with no capture dates); the write path
    # rejects a missing timestamp everywhere else (see ids.resolve_partition_fields).
    timestamp: datetime | None = None

    # Partition keys — filled at write from the ID parser / hint and the
    # timestamp. Which of them a table set actually partitions on is set per
    # table set; the others are ordinary nullable columns.
    instrument: str | None = None
    year: int | None = None
    month: int | None = None

    # Segmentation lineage — nullable; None for IFCB and acquisition frames
    parent_image_id: str | None = None
    segmentation_run_id: str | None = None
    roi_index: int | None = None

    # Bounding box — individual columns for VAST DB predicate pushdown
    bbox_x: int | None = None
    bbox_y: int | None = None
    bbox_w: int | None = None
    bbox_h: int | None = None
