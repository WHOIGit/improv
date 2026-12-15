"""Image ID parsing and partition key extraction.

Each instrument registers an ImageIdParser at startup. Parsers are tried in
order; each returns None if the ID doesn't match its pattern. Callers pass
an instrument hint for point lookups when no parser matches.

Write path is never ambiguous — ImageRecord always carries explicit instrument
and timestamp, so partition keys are fully determined at write time.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol, Sequence

#: Columns a table set may partition on. Each table set picks a subset
#: (see improv.config.TableSetConfig). Order in a table set's ``partition_by``
#: is the on-disk partition order for the DuckDB backend.
PARTITION_KEYS: tuple[str, ...] = ("instrument", "year", "month")

#: The scheme improv used before table sets existed, and the default for any
#: caller that does not say otherwise (batch producers, tests).
DEFAULT_PARTITION_BY: tuple[str, ...] = PARTITION_KEYS

_TIME_KEYS = frozenset({"year", "month"})


@dataclass
class ImageIdParts:
    """Instrument identity and acquisition timestamp extracted from an image ID."""
    instrument: str
    timestamp: datetime


class ImageIdParser(Protocol):
    """Protocol for instrument-specific image ID parsers.

    Parsers must be mutually exclusive — if multiple parsers could match the
    same ID format, behaviour is undefined (first match wins).
    """

    def parse(self, image_id: str) -> ImageIdParts | None:
        """Parse image_id and return ImageIdParts, or None if it doesn't match."""
        ...


def validate_partition_by(partition_by: Sequence[str]) -> list[str]:
    """Return *partition_by* as a list, or raise ValueError if it is invalid.

    A valid scheme is any subset of PARTITION_KEYS with no duplicates.
    """
    keys = list(partition_by)
    unknown = [k for k in keys if k not in PARTITION_KEYS]
    if unknown:
        raise ValueError(
            f"Unknown partition key(s) {unknown}. "
            f"Allowed: {', '.join(PARTITION_KEYS)}."
        )
    if len(set(keys)) != len(keys):
        raise ValueError(f"Duplicate partition key in {keys}.")
    return keys


def requires_timestamp(partition_by: Sequence[str]) -> bool:
    """True if a table set partitioned on *partition_by* needs every record's timestamp.

    year and month are derived from the timestamp, so a set that partitions on
    either cannot accept a record without one. A set that partitions on neither
    (e.g. archive data with no capture dates) can.
    """
    return bool(_TIME_KEYS.intersection(partition_by))


def _parse_id(image_id: str, parsers: list[ImageIdParser]) -> ImageIdParts | None:
    for parser in parsers:
        parts = parser.parse(image_id)
        if parts is not None:
            return parts
    return None


def make_partition_keys(
    image_id: str,
    parsers: list[ImageIdParser],
    instrument_hint: str | None = None,
    partition_by: Sequence[str] = DEFAULT_PARTITION_BY,
) -> dict:
    """Extract the read-side partition filter for an image ID.

    Returns only the keys in *partition_by* that can be determined:

    - On a parser match: instrument, year and month from the parser.
    - Else, with ``instrument_hint``: instrument only (year/month cannot be
      derived from a hint; the caller scans that instrument's partitions).
    - Else: nothing — the caller scans every partition.

    With the default *partition_by* the result is unchanged from before table
    sets: ``{"instrument", "year", "month"}`` on a match, ``{"instrument"}`` on
    a hint.

    Raises ValueError only when *partition_by* includes ``instrument`` and
    neither a parser match nor a hint is available — that set cannot locate
    the row's partition at all.
    """
    parts = _parse_id(image_id, parsers)
    if parts is not None:
        found = {
            "instrument": parts.instrument,
            "year": parts.timestamp.year,
            "month": parts.timestamp.month,
        }
    elif instrument_hint is not None:
        found = {"instrument": instrument_hint}
    elif "instrument" in partition_by:
        raise ValueError(
            f"Cannot determine instrument for image_id {image_id!r}: "
            "no parser matched and no instrument hint provided."
        )
    else:
        found = {}
    return {k: found[k] for k in partition_by if k in found}


def resolve_partition_fields(
    image_id: str,
    timestamp: datetime | str | None,
    parsers: list[ImageIdParser],
    instrument_hint: str | None = None,
    partition_by: Sequence[str] = DEFAULT_PARTITION_BY,
) -> dict:
    """Compute the write-side ``timestamp``, ``instrument``, ``year``, ``month`` for one record.

    Shared by every write path (images, provenance, enrich_envelopes) so they
    cannot disagree:

    - ``timestamp`` is normalized to a tz-aware UTC datetime (naive → UTC), or
      left None. A None timestamp is rejected when *partition_by* includes
      year or month.
    - ``instrument`` comes from the parser, else the hint. When *partition_by*
      includes instrument and neither is available, raises ValueError;
      otherwise it may be None.
    - ``year``/``month`` always come from the record's own timestamp, or None
      when there is no timestamp.

    Raises:
        ValueError: On a missing timestamp or instrument that the partition
            scheme needs.
    """
    ts = timestamp
    if isinstance(ts, str):
        ts = datetime.fromisoformat(ts)
    if ts is not None and ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    if ts is None and requires_timestamp(partition_by):
        raise ValueError(
            f"Record for image_id {image_id!r} has no timestamp, but this table "
            f"set partitions on {list(partition_by)}, which needs one."
        )

    parts = _parse_id(image_id, parsers)
    if parts is not None:
        instrument = parts.instrument
    else:
        instrument = instrument_hint
    if instrument is None and "instrument" in partition_by:
        raise ValueError(
            f"Cannot determine instrument for image_id {image_id!r}: "
            "no parser matched and no instrument hint provided."
        )

    return {
        "timestamp": ts,
        "instrument": instrument,
        "year": ts.year if ts is not None else None,
        "month": ts.month if ts is not None else None,
    }
