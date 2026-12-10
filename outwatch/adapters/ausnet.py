"""AusNet Services (VIC) outage and postcode index adapter."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from outwatch.adapters.base import ParseResult
from outwatch.estimate import (
    MAX_DURATION_MINUTES,
    MIN_DURATION_MINUTES,
    bucket_cause,
)
from outwatch.fetch import fetch_json
from outwatch.normalize import (
    AUSNET_STATUS_LABELS,
    Outage,
    ensure_aware,
    is_ausnet_active_unplanned,
    is_ausnet_upcoming_planned,
    parse_melbourne_time,
    to_iso,
)

AUSNET_LIST_URL = (
    "https://outagetrackerservice.ausnetservices.com.au/api/v1/outages/combinedoutage"
)
AUSNET_POSTCODES_URL = (
    "https://outagetrackerservice.ausnetservices.com.au/api/v1/outages/postcodes"
)


def _extract_details(
    record: dict[str, Any],
) -> tuple[list[str], list[str]]:
    suburbs: list[str] = []
    postcodes: list[str] = []
    for item in record.get("details") or []:
        if not isinstance(item, dict):
            continue
        town = str(item.get("townName") or "").strip()
        if town and town not in suburbs:
            suburbs.append(town)
        raw_pc = item.get("postCode")
        if raw_pc is not None and str(raw_pc).strip():
            pc = str(raw_pc).strip().zfill(4)
            if pc not in postcodes:
                postcodes.append(pc)
    return suburbs, postcodes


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


class AusNetAdapter:
    """Adapter for AusNet Services public outage feeds."""

    network_id = "ausnet"
    network_name = "AusNet Services"
    source_url = AUSNET_LIST_URL
    postcodes_url = AUSNET_POSTCODES_URL
    fixture_filename = "ausnet_combined.json"

    def fetch(self) -> tuple[bytes, Any]:
        """Fetch AusNet combined outage JSON."""
        return fetch_json(self.source_url)

    def fetch_postcodes(self) -> tuple[bytes, Any]:
        """Fetch AusNet Victorian postcode-to-distributor index."""
        return fetch_json(self.postcodes_url)

    def parse(
        self, payload: Any, now: datetime | None = None
    ) -> list[Outage]:
        """Parse and filter AusNet combined outage payload."""
        return self.parse_with_stats(payload, now=now).outages

    def parse_with_stats(
        self, payload: Any, now: datetime | None = None
    ) -> ParseResult:
        """Parse AusNet payload, returning kept outages and dropped record counts."""
        if isinstance(payload, dict) and isinstance(payload.get("data"), list):
            records = payload["data"]
        elif isinstance(payload, list):
            records = payload
        else:
            raise ValueError("AusNet payload must be a list or {'data': [...]}")

        ref_now = ensure_aware(now)
        outages: list[Outage] = []
        dropped = 0

        for rec in records:
            if not isinstance(rec, dict):
                dropped += 1
                continue
            if is_ausnet_active_unplanned(rec, ref_now):
                outages.append(self._normalise(rec, kind="unplanned", ref_now=ref_now))
            elif is_ausnet_upcoming_planned(rec, ref_now):
                outages.append(self._normalise(rec, kind="planned", ref_now=ref_now))
            else:
                dropped += 1

        return ParseResult(
            outages=outages,
            raw_count=len(records),
            dropped_count=dropped,
        )

    def history_samples(
        self, payload: Any, now: datetime | None = None
    ) -> list[dict[str, Any]]:
        """Extract completed unplanned outage samples from a combined payload.

        Keeps records that are unplanned and have both an unplanned start time
        and an actual restoration time, drops durations outside the sane range,
        and deduplicates by outage id (first occurrence wins).
        """
        if isinstance(payload, dict) and isinstance(payload.get("data"), list):
            records = payload["data"]
        elif isinstance(payload, list):
            records = payload
        else:
            raise ValueError("AusNet payload must be a list or {'data': [...]}")

        ref_now = ensure_aware(now)
        recorded_at = to_iso(ref_now) or ""
        samples: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        for rec in records:
            if not isinstance(rec, dict):
                continue
            if str(rec.get("type") or "") != "Unplanned":
                continue
            raw_id = str(rec.get("id") or rec.get("incident") or "").strip()
            if not raw_id:
                continue
            start_dt = parse_melbourne_time(rec.get("unplannedStartTime"))
            restored_dt = parse_melbourne_time(rec.get("actualTimeOfRestoration"))
            if start_dt is None or restored_dt is None:
                continue
            duration_minutes = int(
                round((restored_dt - start_dt).total_seconds() / 60)
            )
            if (
                duration_minutes < MIN_DURATION_MINUTES
                or duration_minutes > MAX_DURATION_MINUTES
            ):
                continue
            if raw_id in seen_ids:
                continue
            seen_ids.add(raw_id)
            cause = str(rec.get("cause") or "").strip()
            suburbs, _postcodes = _extract_details(rec)
            samples.append(
                {
                    "network_id": self.network_id,
                    "outage_id": f"{self.network_id}:{raw_id}",
                    "kind": "unplanned",
                    "cause": cause,
                    "cause_bucket": bucket_cause(cause),
                    "suburbs": suburbs,
                    "started_at": to_iso(start_dt) or "",
                    "restored_at": to_iso(restored_dt) or "",
                    "duration_minutes": duration_minutes,
                    "customers_affected": _to_int(rec.get("nmiCount")),
                    "source": "feed_actual",
                    "recorded_at": recorded_at,
                }
            )
        return samples

    def _normalise(
        self, rec: dict[str, Any], kind: str, ref_now: datetime
    ) -> Outage:
        raw_id = str(rec.get("id") or rec.get("incident") or "").strip()
        status_raw = str(rec.get("status") or "").strip()
        status_label = AUSNET_STATUS_LABELS.get(
            status_raw.upper(),
            status_raw.title() if status_raw else "Unknown",
        )
        suburbs, postcodes = _extract_details(rec)

        if kind == "unplanned":
            start_dt = parse_melbourne_time(rec.get("unplannedStartTime"))
            est_dt = parse_melbourne_time(rec.get("latestEstimatedTimeToRestoration"))
        else:
            start_dt = parse_melbourne_time(
                rec.get("plannedStartTime") or rec.get("plannedDate")
            )
            est_dt = parse_melbourne_time(
                rec.get("plannedEndTime")
                or rec.get("latestEstimatedTimeToRestoration")
            )

        restored_dt = parse_melbourne_time(rec.get("actualTimeOfRestoration"))
        updated_dt = (
            parse_melbourne_time(rec.get("statusLastUpdated"))
            or parse_melbourne_time(rec.get("incidentLastUpdated"))
            or start_dt
            or ref_now
        )

        return Outage(
            id=f"{self.network_id}:{raw_id}",
            network_id=self.network_id,
            network_name=self.network_name,
            kind=kind,
            status=status_label,
            status_raw=status_raw,
            cause=str(rec.get("cause") or "").strip(),
            suburbs=suburbs,
            postcodes=postcodes,
            customers_affected=_to_int(rec.get("nmiCount")),
            started_at=to_iso(start_dt),
            restored_at=to_iso(restored_dt),
            estimated_restore_at=to_iso(est_dt),
            updated_at=to_iso(updated_dt) or to_iso(ref_now) or "",
            latitude=_to_float(rec.get("latitude")),
            longitude=_to_float(rec.get("longitude")),
            source_url=self.source_url,
        )

    @staticmethod
    def parse_postcodes(payload: Any) -> list[tuple[str, str, str, str]]:
        """Parse AusNet postcodes endpoint into (postcode, suburb, distributor, state)."""
        container = payload.get("data") if isinstance(payload, dict) else None
        entries = None
        if isinstance(container, dict) and isinstance(container.get("postCodes"), list):
            entries = container["postCodes"]
        elif isinstance(payload, dict) and isinstance(payload.get("postCodes"), list):
            entries = payload["postCodes"]
        if entries is None:
            raise ValueError("AusNet postcodes payload missing postCodes list")

        rows: list[tuple[str, str, str, str]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            item = entry.get("item")
            distributor = str(entry.get("distributor") or "").strip()
            suburb = str(entry.get("suburb") or "").strip()
            if item is None or not distributor:
                continue
            postcode = str(item).strip().zfill(4)
            rows.append((postcode, suburb, distributor, "VIC"))
        return rows
