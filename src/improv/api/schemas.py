"""API-layer request/response Pydantic models.

These are distinct from the internal models (ImageRecord, ProvenanceEnvelope)
to give the REST API an independent schema surface.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

class ImageResponse(BaseModel):
    image_id: str
    instrument: str | None
    timestamp: datetime | None
    year: int | None
    month: int | None
    parent_image_id: str | None = None
    segmentation_run_id: str | None = None
    roi_index: int | None = None
    bbox_x: int | None = None
    bbox_y: int | None = None
    bbox_w: int | None = None
    bbox_h: int | None = None


class ImageIngest(BaseModel):
    image_id: str
    # Optional only in table sets that do not partition on year/month;
    # elsewhere a missing timestamp is rejected with 422.
    timestamp: datetime | None = None
    instrument: str | None = None
    parent_image_id: str | None = None
    segmentation_run_id: str | None = None
    roi_index: int | None = None
    bbox_x: int | None = None
    bbox_y: int | None = None
    bbox_w: int | None = None
    bbox_h: int | None = None


# ---------------------------------------------------------------------------
# Provenance
# ---------------------------------------------------------------------------

class ProvenanceResponse(BaseModel):
    image_id: str
    kind: str
    source: str
    timestamp: datetime | None
    data: dict
    instrument: str | None = None
    year: int | None = None
    month: int | None = None


class ProvenanceIngest(BaseModel):
    kind: str
    source: str
    data: dict
    # Optional only in table sets that do not partition on year/month;
    # elsewhere a missing timestamp is rejected with 422.
    timestamp: datetime | None = None


class ProvenanceBatchRecord(BaseModel):
    # Batch records carry their own image_id (unlike single-record ingest, where
    # image_id comes from the path).
    image_id: str
    kind: str
    source: str
    data: dict
    # Optional only in table sets that do not partition on year/month;
    # elsewhere a missing timestamp is rejected with 422.
    timestamp: datetime | None = None


class ProvenanceBatchIngest(BaseModel):
    records: list[ProvenanceBatchRecord]


# ---------------------------------------------------------------------------
# Classification / taxonomy
# ---------------------------------------------------------------------------

class TaxonomyCreate(BaseModel):
    model_version: str
    class_names: list[str]


class TaxonomyResponse(BaseModel):
    classifier: str
    model_version: str
    class_names: list[str]
    created_at: datetime


class DecodeRequest(BaseModel):
    model_version: str
    scores: list[float]
    winner_index: int


class DecodedClassificationResponse(BaseModel):
    winner: str
    scores: dict[str, float]


# ---------------------------------------------------------------------------
# Datasets
# ---------------------------------------------------------------------------

class DatasetSpanCreate(BaseModel):
    instrument: str
    time_start: datetime
    time_end: datetime


class DatasetSpanResponse(BaseModel):
    span_id: str
    instrument: str
    time_start: datetime
    time_end: datetime


class DatasetCreate(BaseModel):
    name: str
    description: str | None = None


class DatasetResponse(BaseModel):
    name: str
    description: str | None
    spans: list[DatasetSpanResponse]


# ---------------------------------------------------------------------------
# Instruments
# ---------------------------------------------------------------------------

class InstrumentCreate(BaseModel):
    name: str
    type: str
    deployment_start: datetime
    serial_number: str | None = None
    deployment_end: datetime | None = None
    description: str | None = None


class InstrumentResponse(BaseModel):
    name: str
    type: str
    deployment_start: datetime
    serial_number: str | None
    deployment_end: datetime | None
    description: str | None


# ---------------------------------------------------------------------------
# Samples
# ---------------------------------------------------------------------------

class SampleCreate(BaseModel):
    sample_id: str
    instrument: str
    time_start: datetime
    time_end: datetime
    # Single sample-level position (e.g. one IFCB bin's location). Optional:
    # not every instrument has one — some need per-image geolocation instead
    # (see improv.plugins.geolocation), depending on image-to-sample ratio.
    lat: float | None = None
    lon: float | None = None
    depth: float | None = None
    quality_flag: int | None = None
    alternate_sample_id: str | None = None
    storage_key: str | None = None
    metadata: dict = {}


class BatchRegisterResponse(BaseModel):
    registered: int
    skipped: int


class SampleResponse(BaseModel):
    sample_id: str
    instrument: str
    time_start: datetime
    time_end: datetime
    lat: float | None = None
    lon: float | None = None
    depth: float | None = None
    quality_flag: int | None
    alternate_sample_id: str | None
    storage_key: str | None
    metadata: dict


# ---------------------------------------------------------------------------
# Ingest Tasks
# ---------------------------------------------------------------------------

class IngestTaskCreate(BaseModel):
    task_id: str
    instrument: str | None = None


class IngestTaskUpdate(BaseModel):
    status: str  # "complete" or "failed"


class IngestTaskResponse(BaseModel):
    task_id: str
    instrument: str | None
    status: str
    created_at: datetime
    updated_at: datetime
