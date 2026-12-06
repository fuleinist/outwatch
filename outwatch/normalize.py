"""Normalised outage model, timestamp parsing, active filters, and freshness states."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

MELBOURNE_TZ = ZoneInfo("Australia/Melbourne")
PERTH_TZ = ZoneInfo("Australia/Perth")

AUSNET_ACTIVE_UNPLANNED_STATUSES: frozenset[str] = frozenset(
    {
        "OUTAGE REPORTED",
        "RESPONDING",
        "IN PROGRESS",
        "AWAITING ASSESSMENT",
        "AWAITING CONSTRUCTION",
        "CONSTRUCTION RESPONDING",
        "DELAYED",
    }
)

AUSNET_STATUS_LABELS: dict[str, str] = {
    "OUTAGE REPORTED": "Outage reported",
    "RESPONDING": "Crews responding",
    "IN PROGRESS": "In progress",
    "AWAITING ASSESSMENT": "Awaiting assessment",
    "AWAITING CONSTRUCTION": "Awaiting repair",
    "CONSTRUCTION RESPONDING": "Repair crew responding",
    "DELAYED": "Delayed",
    "SCHEDULED": "Scheduled",
}

LIVE_MAX_AGE_SECONDS = 600
DELAYED_MAX_AGE_SECONDS = 3600


@dataclass
class Outage:
    """Normalised outage record shared across all network adapters."""

    id: str
    network_id: str
    network_name: str
    kind: str
    status: str
    status_raw: str
    cause: str
    suburbs: list[str]
    postcodes: list[str]
    customers_affected: int | None
    started_at: str | None
    restored_at: str | None
    estimated_restore_at: str | None
    updated_at: str
    latitude: float | None
    longitude: float | None
    source_url: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize record to a JSON-compatible dictionary."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Outage:
        """Reconstruct an Outage from a dictionary."""
        return cls(
            id=str(data["id"]),
            network_id=str(data["network_id"]),
            network_name=str(data["network_name"]),
            kind=str(data["kind"]),
            status=str(data["status"]),
            status_raw=str(data.get("status_raw", "")),
            cause=str(data.get("cause", "")),
            suburbs=list(data.get("suburbs", [])),
            postcodes=list(data.get("postcodes", [])),
            customers_affected=data.get("customers_affected"),
            started_at=data.get("started_at"),
            restored_at=data.get("restored_at"),
            estimated_restore_at=data.get("estimated_restore_at"),
            updated_at=str(data["updated_at"]),
            latitude=data.get("latitude"),
            longitude=data.get("longitude"),
            source_url=str(data["source_url"]),
        )


def ensure_aware(dt: datetime | None = None) -> datetime:
    """Return a timezone-aware datetime (UTC if naive or None)."""
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def to_iso(dt: datetime | None) -> str | None:
    """Format a timezone-aware datetime as ISO 8601 with offset."""
    if dt is None:
        return None
    return ensure_aware(dt).isoformat(timespec="seconds")


def parse_melbourne_time(value: Any) -> datetime | None:
    """Parse AusNet local timestamps in Australia/Melbourne timezone."""
    if not value or not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    formats = (
        "%Y-%m-%d %I:%M%p",
        "%Y-%m-%d %I:%M %p",
        "%Y-%m-%d %H:%M:%S.%f Australia/Melbourne",
        "%Y-%m-%d %H:%M:%S Australia/Melbourne",
        "%Y-%m-%d %H:%M",
    )
    for fmt in formats:
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=MELBOURNE_TZ)
        except ValueError:
            continue
    return parse_iso_offset_time(cleaned, default_tz=MELBOURNE_TZ)


def parse_iso_offset_time(
    value: Any, default_tz: ZoneInfo | timezone | None = None
) -> datetime | None:
    """Parse compact or extended ISO 8601 timestamps with explicit offset."""
    if not value or not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        if default_tz is None:
            return None
        return parsed.replace(tzinfo=default_tz)
    return parsed


def is_ausnet_active_unplanned(record: dict[str, Any], now: datetime) -> bool:
    """Return True when an AusNet unplanned record passes the SPEC 5.2 filter."""
    if record.get("type") != "Unplanned":
        return False
    actual_restore = record.get("actualTimeOfRestoration")
    if actual_restore and str(actual_restore).strip():
        return False
    status = str(record.get("status") or "").strip().upper()
    if status not in AUSNET_ACTIVE_UNPLANNED_STATUSES:
        return False
    updated = parse_melbourne_time(record.get("statusLastUpdated"))
    if updated is None:
        return False
    ref_now = ensure_aware(now)
    age = ref_now - updated
    return timedelta(hours=-2) <= age <= timedelta(hours=72)


def is_ausnet_upcoming_planned(record: dict[str, Any], now: datetime) -> bool:
    """Return True when an AusNet planned record falls in the next 14 days."""
    if record.get("type") != "Planned":
        return False
    status = str(record.get("status") or "").strip().upper()
    if status != "SCHEDULED":
        return False
    incident_status = str(record.get("incidentStatus") or "").strip().lower()
    if incident_status in {"cancelled", "completed"}:
        return False
    planned_start = parse_melbourne_time(
        record.get("plannedStartTime") or record.get("plannedDate")
    )
    if planned_start is None:
        return False
    ref_now = ensure_aware(now)
    return ref_now <= planned_start <= ref_now + timedelta(days=14)


def classify_wp_record(record: dict[str, Any], now: datetime) -> str | None:
    """Classify a Western Power record as 'active', 'upcoming', or None (drop)."""
    if not record.get("onMap"):
        return None
    start = parse_iso_offset_time(record.get("startTime"))
    if start is None:
        return None
    restoration = parse_iso_offset_time(record.get("restorationTime"))
    ref_now = ensure_aware(now)
    if start > ref_now:
        return "upcoming"
    if restoration is None or restoration > ref_now:
        return "active"
    return None


def compute_freshness(
    fetched_at: str | None,
    ok: bool,
    now: datetime,
    error: str | None = None,
) -> dict[str, Any]:
    """Compute SPEC 5.3 freshness payload from last fetch metadata."""
    ref_now = ensure_aware(now)
    fetched_dt = parse_iso_offset_time(fetched_at) if fetched_at else None
    age_seconds: int | None = None
    if fetched_dt is not None:
        age_seconds = max(0, int((ref_now - fetched_dt).total_seconds()))

    if not ok or fetched_dt is None:
        state = "unavailable"
    elif age_seconds is not None and age_seconds <= LIVE_MAX_AGE_SECONDS:
        state = "live"
    elif age_seconds is not None and age_seconds <= DELAYED_MAX_AGE_SECONDS:
        state = "delayed"
    else:
        state = "stale"

    return {
        "fetched_at": fetched_at,
        "age_seconds": age_seconds,
        "state": state,
        "error": error,
    }
