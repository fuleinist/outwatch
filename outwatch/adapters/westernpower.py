"""Western Power (WA) public outage feed adapter."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from outwatch.adapters.base import NetworkAdapter, ParseResult
from outwatch.fetch import fetch_json
from outwatch.normalize import (
    Outage,
    classify_wp_record,
    ensure_aware,
    parse_iso_offset_time,
    to_iso,
)

WP_LIST_URL = "https://www.westernpower.com.au/api/corp/outage/all-outages"


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class WesternPowerAdapter(NetworkAdapter):
    """Adapter for Western Power public all-outages JSON array."""

    network_id = "westernpower"
    network_name = "Western Power"
    source_url = WP_LIST_URL
    fixture_filename = "wp_all.json"

    def fetch(self) -> tuple[bytes, Any]:
        """Fetch Western Power outage JSON array."""
        return fetch_json(self.source_url)

    def parse(
        self, payload: Any, now: datetime | None = None
    ) -> list[Outage]:
        """Parse and filter Western Power outage array."""
        return self.parse_with_stats(payload, now=now).outages

    def parse_with_stats(
        self, payload: Any, now: datetime | None = None
    ) -> ParseResult:
        """Parse Western Power payload, returning kept outages and dropped counts."""
        if not isinstance(payload, list):
            raise ValueError("Western Power payload must be a JSON list")

        ref_now = ensure_aware(now)
        outages: list[Outage] = []
        dropped = 0

        for rec in payload:
            if not isinstance(rec, dict):
                dropped += 1
                continue
            bucket = classify_wp_record(rec, ref_now)
            if bucket is None:
                dropped += 1
                continue
            outages.append(self._normalise(rec, bucket=bucket, ref_now=ref_now))

        return ParseResult(
            outages=outages,
            raw_count=len(payload),
            dropped_count=dropped,
        )

    def _normalise(
        self, rec: dict[str, Any], bucket: str, ref_now: datetime
    ) -> Outage:
        raw_id = str(rec.get("outageId") or "").strip()
        raw_type = str(rec.get("outageType") or "").strip().upper()
        if raw_type == "U":
            kind = "unplanned"
        elif raw_type in {"F", "P"}:
            kind = "planned"
        else:
            kind = "unknown"

        if bucket == "upcoming":
            status_label = "Scheduled"
        elif kind == "unplanned":
            status_label = "Outage active"
        elif kind == "planned":
            status_label = "Planned work active"
        else:
            status_label = "Active"

        start_dt = parse_iso_offset_time(rec.get("startTime"))
        est_dt = parse_iso_offset_time(rec.get("restorationTime"))
        updated_dt = (
            parse_iso_offset_time(rec.get("outageUpdatedTime"))
            or start_dt
            or ref_now
        )

        suburbs: list[str] = []
        for area in rec.get("areas") or []:
            cleaned = str(area).strip()
            if cleaned and cleaned not in suburbs:
                suburbs.append(cleaned)

        return Outage(
            id=f"{self.network_id}:{raw_id}",
            network_id=self.network_id,
            network_name=self.network_name,
            kind=kind,
            status=status_label,
            status_raw=raw_type,
            cause="",
            suburbs=suburbs,
            postcodes=[],
            customers_affected=_to_int(rec.get("affectedCustomers")),
            started_at=to_iso(start_dt),
            restored_at=None,
            estimated_restore_at=to_iso(est_dt),
            updated_at=to_iso(updated_dt) or to_iso(ref_now) or "",
            latitude=_to_float(rec.get("latitudeCentroid")),
            longitude=_to_float(rec.get("longitudeCentroid")),
            source_url=self.source_url,
        )
