"""ImageService — central business logic object.

Owns a ColumnarStore, a SQLAlchemy Session, registered ImageIdParsers,
registered ProvenancePlugins, and an optional ObjectStore.

Ingest flows:
  ingest_images       — write to columnar store
  ingest_provenance   — write to provenance table; dual-write index via plugin

Retrieval flows:
  get_image           — point lookup
  get_provenance      — full or kind-filtered provenance log for one image
  query_images        — time-range ± spatial filter
  get_sample          — OLTP sample record
  get_sample_images   — time-range query scoped to a sample's bounds
  get_dataset_images  — multi-span query for a named dataset
  get_blob_key        — resolve storage key for a binary product
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Iterator, Sequence

from pydantic import BaseModel

from improv.ids import (
    DEFAULT_PARTITION_BY,
    resolve_partition_fields,
    validate_partition_by,
)
from improv.plugins import SpatialQueryPlugin
from improv.store.images import (
    bulk_get_images,
    get_image,
    get_images,
    write_images,
)
from improv.store.provenance import (
    get_provenance,
    get_provenance_by_kind,
    write_provenance,
)

if TYPE_CHECKING:
    import pyarrow as pa
    from amplify_db_utils import ColumnarStore
    from sqlalchemy.orm import Session
    from storage.object import ObjectStore

    from improv.ids import ImageIdParser
    from improv.models.image import ImageRecord
    from improv.models.provenance import ProvenanceEnvelope
    from improv.oltp.models import (
        ClassifierTaxonomy,
        Dataset,
        DatasetSpan,
        IngestTask,
        Instrument,
        Sample,
    )
    from improv.plugins import ProvenancePlugin


class ImageService:
    """Business logic for one table set, plus the shared OLTP database.

    Columnar operations (images, provenance, plugin indexes, image bytes) act
    on this service's table set: its ``store``, ``parsers``, ``plugins``,
    ``partition_by`` and ``object_prefix``. OLTP operations (instruments,
    samples, datasets, ingest tasks, taxonomies) go to the shared ``session``
    and are the same whichever table set the service was built for.

    ``store`` may be None for a service used only for OLTP operations (the
    API's global routes); any columnar call on such a service fails.
    """

    def __init__(
        self,
        store: "ColumnarStore | None",
        session: "Session",
        parsers: "list[ImageIdParser] | None" = None,
        plugins: "list[ProvenancePlugin] | None" = None,
        storage: "ObjectStore | None" = None,
        *,
        partition_by: Sequence[str] = DEFAULT_PARTITION_BY,
        object_prefix: str = "",
    ) -> None:
        self._store = store
        self._session = session
        self._parsers: list[ImageIdParser] = parsers or []
        self._plugins: dict[str, ProvenancePlugin] = {
            p.kind: p for p in (plugins or [])
        }
        self._storage = storage
        self._partition_by: list[str] = validate_partition_by(partition_by)
        self._object_prefix = object_prefix

    @property
    def partition_by(self) -> list[str]:
        """The partition keys of this service's table set."""
        return list(self._partition_by)

    # ------------------------------------------------------------------
    # Ingest
    # ------------------------------------------------------------------

    def ingest_images(self, records: "list[ImageRecord]") -> None:
        """Write image records to the columnar store."""
        write_images(self._store, records, self._parsers, self._partition_by)

    def enrich_envelopes(
        self,
        records: "list[ProvenanceEnvelope]",
    ) -> "list[ProvenanceEnvelope]":
        """Return copies of *records* with partition keys (instrument, year, month) filled in.

        Batch producers that call ``plugin.extract_index_record`` directly need
        the same enrichment that ``ingest_provenance`` applies internally.  Call
        this first so that index records have consistent partition keys.

        Raises ValueError if a record lacks a timestamp or instrument that this
        table set's partition scheme needs.
        """
        enriched = []
        for r in records:
            fields = resolve_partition_fields(
                r.image_id,
                r.timestamp,
                self._parsers,
                instrument_hint=r.instrument,
                partition_by=self._partition_by,
            )
            enriched.append(r.model_copy(update=fields))
        return enriched

    def ingest_provenance(
        self,
        records: "list[ProvenanceEnvelope]",
        write_indexes: bool = True,
    ) -> None:
        """Write provenance records and dual-write plugin index entries.

        Enriches partition key fields (instrument, year, month) on each record
        before writing, so that plugin index records have consistent keys.

        For each record, if a registered plugin handles its kind, calls
        extract_index_record and collects the result. Index records are grouped
        by target table and written with one batched store.write per table, so a
        batch of N provenance records costs 1 + (number of distinct index
        tables) writes rather than 1 + N.  Records with no registered plugin are
        stored with no index write.

        Pass ``write_indexes=False`` to skip index writes entirely. Batch
        producers may do so and perform their own batched store.write.
        """
        enriched = self.enrich_envelopes(records)

        write_provenance(self._store, enriched, self._parsers, self._partition_by)

        if not write_indexes:
            return

        # Collect all index records first (extraction may raise on bad input,
        # e.g. an out-of-range winner_index), then write each table's batch in
        # one call. Grouping by table also merges any plugins that share one.
        index_batches: dict[str, list[dict]] = defaultdict(list)
        for envelope in enriched:
            plugin = self._plugins.get(envelope.kind)
            if plugin is None:
                continue
            index_record = plugin.extract_index_record(envelope)
            if index_record is not None and plugin.index_table is not None:
                schema = plugin.index_schema
                if isinstance(schema, type) and issubclass(schema, BaseModel):
                    index_record = schema(**index_record).model_dump()
                index_batches[plugin.index_table].append(index_record)

        for table, index_records in index_batches.items():
            self._store.write(table, index_records)

    # ------------------------------------------------------------------
    # Retrieval
    # ------------------------------------------------------------------

    def get_image(
        self,
        image_id: str,
        instrument: str | None = None,
    ) -> "ImageRecord | None":
        return get_image(
            self._store, image_id, self._parsers, instrument, self._partition_by
        )

    def get_provenance(
        self,
        image_id: str,
        kind: str | None = None,
        instrument: str | None = None,
    ) -> "list[ProvenanceEnvelope]":
        if kind is not None:
            return get_provenance_by_kind(
                self._store,
                image_id,
                kind,
                self._parsers,
                instrument,
                self._partition_by,
            )
        return get_provenance(
            self._store, image_id, self._parsers, instrument, self._partition_by
        )

    def _spatial_plugin(self) -> "SpatialQueryPlugin | None":
        """Return the first registered plugin advertising the spatial query capability."""
        for plugin in self._plugins.values():
            if isinstance(plugin, SpatialQueryPlugin):
                return plugin
        return None

    def query_images(
        self,
        instrument: str,
        time_start: datetime,
        time_end: datetime,
        lat_min: float | None = None,
        lat_max: float | None = None,
        lon_min: float | None = None,
        lon_max: float | None = None,
    ) -> "list[ImageRecord]":
        """Return images matching time range ± spatial bounding box.

        When spatial bounds are provided, filters via a registered
        SpatialQueryPlugin and intersects with the time-range result.
        """
        if any(v is not None for v in [lat_min, lat_max, lon_min, lon_max]):
            if None in (lat_min, lat_max, lon_min, lon_max):
                raise ValueError(
                    "All four spatial bounds (lat_min, lat_max, lon_min, lon_max) "
                    "must be provided together."
                )
            spatial = self._spatial_plugin()
            if spatial is None:
                raise RuntimeError(
                    "Spatial query requested but no SpatialQueryPlugin is registered."
                )
            geo_ids = set(
                spatial.query_spatial(
                    self._store,
                    lat_min,  # type: ignore[arg-type]
                    lat_max,  # type: ignore[arg-type]
                    lon_min,  # type: ignore[arg-type]
                    lon_max,  # type: ignore[arg-type]
                    time_start,
                    time_end,
                )
            )
            return [
                img
                for img in get_images(self._store, instrument, time_start, time_end)
                if img.image_id in geo_ids
            ]

        return list(get_images(self._store, instrument, time_start, time_end))

    # ------------------------------------------------------------------
    # Instrument registration
    # ------------------------------------------------------------------

    def register_instrument(
        self,
        name: str,
        type: str,
        deployment_start: "datetime",
        serial_number: str | None = None,
        deployment_end: "datetime | None" = None,
        description: str | None = None,
    ) -> "tuple[Instrument, bool]":
        """Register an instrument; return (instrument, created)."""
        from improv.oltp.queries import get_instrument, register_instrument
        existing = get_instrument(self._session, name)
        if existing is not None:
            return existing, False
        instrument = register_instrument(
            self._session, name, type, deployment_start,
            serial_number=serial_number,
            deployment_end=deployment_end,
            description=description,
        )
        self._session.commit()
        return instrument, True

    def get_instrument(self, name: str) -> "Instrument | None":
        from improv.oltp.queries import get_instrument
        return get_instrument(self._session, name)

    # ------------------------------------------------------------------
    # Sample registration
    # ------------------------------------------------------------------

    def register_sample(
        self,
        sample_id: str,
        instrument: str,
        time_start: "datetime",
        time_end: "datetime",
        lat: float | None = None,
        lon: float | None = None,
        depth: float | None = None,
        quality_flag: int | None = None,
        alternate_sample_id: str | None = None,
        storage_key: str | None = None,
        meta: dict | None = None,
    ) -> "tuple[Sample, bool]":
        """Register a sample; return (sample, created).

        lat/lon/depth are a single sample-level position (e.g. one IFCB
        bin's location) — optional, since not every instrument has one.
        """
        from improv.oltp.queries import get_sample, register_sample
        existing = get_sample(self._session, sample_id)
        if existing is not None:
            return existing, False
        sample = register_sample(
            self._session, sample_id, instrument, time_start, time_end,
            lat=lat,
            lon=lon,
            depth=depth,
            quality_flag=quality_flag,
            alternate_sample_id=alternate_sample_id,
            storage_key=storage_key,
            meta=meta,
        )
        self._session.commit()
        return sample, True

    def register_samples_batch(
        self,
        records: list[dict],
    ) -> "tuple[int, int]":
        """Register a batch of samples idempotently; return (registered, skipped)."""
        from improv.oltp.queries import get_sample, register_sample
        registered = skipped = 0
        for r in records:
            existing = get_sample(self._session, r["sample_id"])
            if existing is not None:
                skipped += 1
                continue
            register_sample(
                self._session,
                r["sample_id"],
                r["instrument"],
                r["time_start"],
                r["time_end"],
                lat=r.get("lat"),
                lon=r.get("lon"),
                depth=r.get("depth"),
                quality_flag=r.get("quality_flag"),
                alternate_sample_id=r.get("alternate_sample_id"),
                storage_key=r.get("storage_key"),
                meta=r.get("metadata"),
            )
            registered += 1
        if registered:
            self._session.commit()
        return registered, skipped

    # ------------------------------------------------------------------
    # Sample-scoped
    # ------------------------------------------------------------------

    def get_sample(self, sample_id: str) -> "Sample | None":
        from improv.oltp.queries import get_sample
        return get_sample(self._session, sample_id)

    def get_sample_images(self, sample_id: str) -> "list[ImageRecord]":
        """Return all images for a sample, resolved via OLTP time bounds."""
        from improv.oltp.queries import get_sample
        sample = get_sample(self._session, sample_id)
        if sample is None:
            return []
        return list(
            get_images(
                self._store,
                sample.instrument,
                sample.time_start,
                sample.time_end,
            )
        )

    # ------------------------------------------------------------------
    # Dataset-scoped
    # ------------------------------------------------------------------

    def get_dataset_images(self, dataset_name: str) -> "Iterator[ImageRecord]":
        """Yield images for all spans of a named dataset."""
        from improv.oltp.queries import resolve_dataset_to_filters
        for f in resolve_dataset_to_filters(self._session, dataset_name):
            yield from get_images(
                self._store, f["instrument"], f["time_start"], f["time_end"]
            )

    def create_dataset(
        self, name: str, description: str | None = None
    ) -> "tuple[Dataset, bool]":
        """Create a dataset; return (dataset, created) where created=False if it already existed."""
        from improv.oltp.queries import get_dataset, register_dataset
        existing = get_dataset(self._session, name)
        if existing is not None:
            return existing, False
        dataset = register_dataset(self._session, name, description)
        self._session.commit()
        return dataset, True

    def get_dataset(self, name: str) -> "Dataset | None":
        from improv.oltp.queries import get_dataset
        return get_dataset(self._session, name)

    def list_datasets(self) -> "list[Dataset]":
        from improv.oltp.models import Dataset
        return list(self._session.query(Dataset).all())

    def add_dataset_spans(
        self,
        dataset_name: str,
        spans: "list[dict]",
    ) -> "list[DatasetSpan]":
        """Add one or more spans to an existing dataset.  Raises ValueError if not found."""
        from improv.oltp.queries import add_dataset_span, get_dataset
        if get_dataset(self._session, dataset_name) is None:
            raise ValueError(f"Dataset {dataset_name!r} not found.")
        result = []
        for s in spans:
            result.append(
                add_dataset_span(
                    self._session,
                    dataset_name,
                    s["instrument"],
                    s["time_start"],
                    s["time_end"],
                )
            )
        self._session.commit()
        return result

    def get_dataset_spans(self, dataset_name: str) -> "list[DatasetSpan]":
        from improv.oltp.queries import get_dataset_spans
        return get_dataset_spans(self._session, dataset_name)

    # ------------------------------------------------------------------
    # Ingest tasks
    # ------------------------------------------------------------------

    def register_ingest_task(
        self,
        task_id: str,
        instrument: str | None = None,
    ) -> "tuple[IngestTask, bool]":
        """Register an ingest task; return (task, created).

        If the task already exists, returns (existing_task, False).
        This is the idempotency gate for ingest scripts.
        """
        from improv.oltp.queries import get_ingest_task, register_ingest_task
        existing = get_ingest_task(self._session, task_id)
        if existing is not None:
            return existing, False
        task = register_ingest_task(
            self._session, task_id, instrument,
            now=datetime.now(tz=timezone.utc),
        )
        self._session.commit()
        return task, True

    def update_ingest_task(self, task_id: str, status: str) -> "IngestTask | None":
        """Update an ingest task's status. Valid: pending, complete, failed."""
        from improv.oltp.queries import update_ingest_task
        task = update_ingest_task(
            self._session, task_id, status,
            now=datetime.now(tz=timezone.utc),
        )
        if task is not None:
            self._session.commit()
        return task

    def delete_ingest_task(self, task_id: str) -> bool:
        """Delete an ingest task. Returns True if deleted."""
        from improv.oltp.queries import delete_ingest_task
        deleted = delete_ingest_task(self._session, task_id)
        if deleted:
            self._session.commit()
        return deleted

    def get_ingest_task(self, task_id: str) -> "IngestTask | None":
        from improv.oltp.queries import get_ingest_task
        return get_ingest_task(self._session, task_id)

    # ------------------------------------------------------------------
    # Classifier taxonomy (label-map)
    # ------------------------------------------------------------------

    def register_classifier_taxonomy(
        self,
        classifier: str,
        model_version: str,
        class_names: "list[str]",
    ) -> "tuple[ClassifierTaxonomy, bool]":
        """Register a classifier's ordered label-map; return (taxonomy, created).

        classifier is the plugin kind (e.g. "ifcb_cnn_classification").
        Idempotent on (classifier, model_version). Any change to the class list
        or order must use a new model_version.
        """
        from improv.oltp.queries import (
            get_classifier_taxonomy,
            register_classifier_taxonomy,
        )
        existing = get_classifier_taxonomy(self._session, classifier, model_version)
        if existing is not None:
            return existing, False
        taxonomy = register_classifier_taxonomy(
            self._session, classifier, model_version, class_names,
            now=datetime.now(tz=timezone.utc),
        )
        self._session.commit()
        return taxonomy, True

    def get_classifier_taxonomy(
        self, classifier: str, model_version: str
    ) -> "ClassifierTaxonomy | None":
        from improv.oltp.queries import get_classifier_taxonomy
        return get_classifier_taxonomy(self._session, classifier, model_version)

    def get_latest_classifier_taxonomy(
        self, classifier: str
    ) -> "ClassifierTaxonomy | None":
        from improv.oltp.queries import get_latest_classifier_taxonomy
        return get_latest_classifier_taxonomy(self._session, classifier)

    def decode_classification(
        self,
        classifier: str,
        model_version: str,
        scores: "list[float]",
        winner_index: int,
    ) -> dict:
        """Turn a positional score vector into names via the exact-version label-map.

        Returns ``{"winner": <name>, "scores": {name: score, ...}}``.
        Raises ValueError if no taxonomy is registered for
        (classifier, model_version) or its length does not match the vector.
        """
        taxonomy = self.get_classifier_taxonomy(classifier, model_version)
        if taxonomy is None:
            raise ValueError(
                f"No taxonomy registered for classifier={classifier!r} "
                f"model_version={model_version!r}."
            )
        names = taxonomy.class_names
        if len(names) != len(scores):
            raise ValueError(
                f"Taxonomy for {classifier!r}/{model_version!r} has {len(names)} "
                f"classes but score vector has {len(scores)}."
            )
        if not 0 <= winner_index < len(names):
            raise ValueError(
                f"winner_index {winner_index} out of range for {len(names)} classes."
            )
        return {
            "winner": names[winner_index],
            "scores": {name: score for name, score in zip(names, scores)},
        }

    # ------------------------------------------------------------------
    # Binary products
    # ------------------------------------------------------------------

    def get_blob_key(self, image_id: str, instrument: str | None = None) -> str | None:
        """Resolve an object key for the blob (segmentation mask) of an image.

        Looks up provenance records with kind="blob" and returns the object_key
        from the most recent record's data payload. Returns None if no blob exists.
        """
        records = self.get_provenance(image_id, kind="blob", instrument=instrument)
        if not records:
            return None
        # Most recent record is authoritative. Timestamps are optional in some
        # table sets, so order by timestamp when present, then by write time;
        # epoch seconds avoid comparing naive with tz-aware datetimes.
        def _recency(r: "ProvenanceEnvelope") -> tuple:
            return (
                r.timestamp is not None,
                r.timestamp.timestamp() if r.timestamp is not None else 0.0,
                r.written_at.timestamp() if r.written_at is not None else 0.0,
            )

        latest = max(records, key=_recency)
        return latest.data.get("object_key")

    # ------------------------------------------------------------------
    # Image bytes
    # ------------------------------------------------------------------

    def object_key(self, image_id: str) -> str:
        """Object-store key for an image's bytes in this table set.

        ``object_prefix`` + ``image_id``. Producers that put image bytes
        directly should use this so the service can find them.
        """
        return f"{self._object_prefix}{image_id}"

    def get_image_bytes(self, image_id: str) -> bytes:
        """Return an image's bytes from the object store.

        Raises:
            RuntimeError: If no object store is configured.
            KeyError: If no object exists under ``object_key(image_id)``.
        """
        if self._storage is None:
            raise RuntimeError("Object store not configured on this service instance.")
        return bytes(self._storage.get(self.object_key(image_id)))
