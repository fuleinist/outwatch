"""Pure suburb outage history summaries from completed outage archive samples.

This module aggregates completed unplanned outage records for one suburb over
a bounded lookback window. All functions are pure: callers supply the sample
list and reference timestamp, and nothing here reads the system clock or
touches storage.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from outwatch.estimate import (
    CAUSE_BUCKETS,
    MAX_DURATION_MINUTES,
    MIN_DURATION_MINUTES,
    bucket_cause,
    confidence_for,
    format_duration,
    percentile,
)
from outwatch.normalize import ensure_aware, parse_iso_offset_time, to_iso

DEFAULT_HISTORY_DAYS = 365
MAX_HISTORY_DAYS = 1825
RECENT_LIMIT = 5

_CAUSE_BUCKET_SET: frozenset[str] = frozenset(CAUSE_BUCKETS)


def normalise_suburb(name: str) -> str:
    """Case-fold, collapse whitespace, strip ends, and drop one trailing dot."""
    text = " ".join(str(name or "").split()).casefold()
    if text.endswith("."):
        text = text[:-1].rstrip()
    return text


def parse_history_days(raw: str | int | None) -> int:
    """Parse a lookback window in days, defaulting to 365 and clamping at 1825."""
    if raw is None:
        return DEFAULT_HISTORY_DAYS
    if isinstance(raw, bool):
        raise ValueError("days must be a positive integer")
    if isinstance(raw, int):
        days = raw
    elif isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            return DEFAULT_HISTORY_DAYS
        try:
            days = int(cleaned)
        except ValueError as exc:
            raise ValueError("days must be a positive integer") from exc
    else:
        raise ValueError("days must be a positive integer")

    if days <= 0:
        raise ValueError("days must be a positive integer")
    return min(days, MAX_HISTORY_DAYS)


def _month_keys(since_dt: datetime, now_dt: datetime) -> list[str]:
    """Return ascending YYYY-MM keys from the calendar month of since to now."""
    year, month = since_dt.year, since_dt.month
    end_year, end_month = now_dt.year, now_dt.month
    keys: list[str] = []
    while (year, month) <= (end_year, end_month):
        keys.append(f"{year:04d}-{month:02d}")
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return keys


def _resolve_cause_bucket(sample: dict[str, Any]) -> str:
    """Return a valid cause bucket for a sample, deriving from cause if needed."""
    raw_bucket = str(sample.get("cause_bucket") or "").strip().lower()
    if raw_bucket in _CAUSE_BUCKET_SET:
        return raw_bucket
    return bucket_cause(str(sample.get("cause") or ""))


def _parse_duration_minutes(sample: dict[str, Any]) -> int | None:
    """Return an integer duration when valid and within bounds, else None."""
    raw = sample.get("duration_minutes")
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, float) and not raw.is_integer():
        return None
    try:
        minutes = int(raw)
    except (TypeError, ValueError):
        return None
    if minutes < MIN_DURATION_MINUTES or minutes > MAX_DURATION_MINUTES:
        return None
    return minutes


def _suburb_matches(sample: dict[str, Any], query_norm: str) -> bool:
    """Return True when any entry in sample['suburbs'] equals query_norm."""
    if not query_norm:
        return False
    suburbs = sample.get("suburbs")
    if not isinstance(suburbs, (list, tuple)) or not suburbs:
        return False
    for entry in suburbs:
        normalised = normalise_suburb(str(entry))
        if normalised and normalised == query_norm:
            return True
    return False


def _confidence_label(confidence: str, count: int) -> str:
    """Build a plain-English confidence summary for the completed sample count."""
    if confidence == "ok":
        return f"Typical duration from {count} completed outages"
    if confidence == "early":
        return f"Early pattern from {count} completed outages"
    if count == 0:
        return "No completed outages on record in this window"
    plural = "" if count == 1 else "s"
    return f"Not enough completed outages yet ({count} record{plural}; 3 needed)"


def _build_note(
    suburb: str,
    window_days: int,
    since_dt: datetime,
    matched_count: int,
    earliest_start: datetime | None,
) -> str:
    """Build a single plain-English sentence naming suburb, window, and archive start."""
    if not suburb:
        return f"No suburb was specified for the {window_days}-day outage history window."
    archive_clause = ""
    if earliest_start is not None and earliest_start > since_dt:
        archive_clause = f" (archive starts {earliest_start.date().isoformat()})"
    if matched_count == 0:
        return (
            f"No completed outages on record for {suburb} in the last "
            f"{window_days} days{archive_clause}."
        )
    return (
        f"Completed unplanned outages for {suburb} over the last "
        f"{window_days} days{archive_clause}."
    )


def suburb_history(
    samples: list[dict[str, Any]],
    *,
    suburb: str,
    days: int,
    now: datetime,
) -> dict[str, Any]:
    """Summarise completed unplanned outage history for one suburb over a window.

    Pure function: never reads the system clock and never mutates input samples.
    """
    window_days = parse_history_days(days)
    ref_now = ensure_aware(now)
    since_dt = ref_now - timedelta(days=window_days)
    display_suburb = str(suburb or "").strip()
    query_norm = normalise_suburb(display_suburb)

    excluded_unparsed = 0
    excluded_duration = 0
    matched: list[tuple[datetime, int, str, dict[str, Any]]] = []
    earliest_archive_start: datetime | None = None

    for sample in samples:
        if not isinstance(sample, dict):
            continue
        parsed_any = parse_iso_offset_time(sample.get("started_at"))
        if parsed_any is not None:
            if earliest_archive_start is None or parsed_any < earliest_archive_start:
                earliest_archive_start = parsed_any
        if not _suburb_matches(sample, query_norm):
            continue
        if parsed_any is None:
            excluded_unparsed += 1
            continue
        if parsed_any < since_dt:
            continue
        duration = _parse_duration_minutes(sample)
        if duration is None:
            excluded_duration += 1
            continue
        bucket = _resolve_cause_bucket(sample)
        matched.append((parsed_any, duration, bucket, sample))

    count = len(matched)
    confidence = confidence_for(count)
    confidence_text = _confidence_label(confidence, count)

    cause_durations: dict[str, list[int]] = {}
    month_keys = _month_keys(since_dt, ref_now)
    month_durations: dict[str, list[int]] = {key: [] for key in month_keys}
    all_durations: list[int] = []
    earliest_matched: datetime | None = None

    for started_dt, duration, bucket, _sample in matched:
        all_durations.append(duration)
        cause_durations.setdefault(bucket, []).append(duration)
        local_start = started_dt.astimezone(ref_now.tzinfo)
        month_key = f"{local_start.year:04d}-{local_start.month:02d}"
        if month_key in month_durations:
            month_durations[month_key].append(duration)
        if earliest_matched is None or started_dt < earliest_matched:
            earliest_matched = started_dt

    by_cause: list[dict[str, Any]] = []
    for bucket, durations in cause_durations.items():
        bucket_count = len(durations)
        if confidence == "insufficient":
            bucket_median: int | None = None
            bucket_median_label: str | None = None
        else:
            bucket_median = percentile(durations, 50)
            bucket_median_label = format_duration(bucket_median)
        by_cause.append(
            {
                "bucket": bucket,
                "count": bucket_count,
                "share": round(bucket_count / count, 3),
                "median_minutes": bucket_median,
                "median_label": bucket_median_label,
            }
        )
    by_cause.sort(key=lambda row: (-row["count"], row["bucket"]))

    if confidence == "insufficient":
        median_minutes: int | None = None
        p10_minutes: int | None = None
        p90_minutes: int | None = None
        median_label: str | None = None
    else:
        median_minutes = percentile(all_durations, 50)
        p10_minutes = percentile(all_durations, 10)
        p90_minutes = percentile(all_durations, 90)
        median_label = format_duration(median_minutes)

    totals = {
        "outages": count,
        "median_minutes": median_minutes,
        "p10_minutes": p10_minutes,
        "p90_minutes": p90_minutes,
        "longest_minutes": max(all_durations) if all_durations else None,
        "median_label": median_label,
        "top_cause": by_cause[0]["bucket"] if by_cause else None,
    }

    by_month: list[dict[str, Any]] = []
    for month_key in month_keys:
        durations = month_durations[month_key]
        by_month.append(
            {
                "month": month_key,
                "count": len(durations),
                "median_minutes": percentile(durations, 50) if durations else None,
            }
        )

    matched_newest = sorted(
        matched,
        key=lambda item: (item[0], str(item[3].get("outage_id") or "")),
        reverse=True,
    )
    recent: list[dict[str, Any]] = []
    for _started_dt, duration, bucket, sample in matched_newest[:RECENT_LIMIT]:
        recent.append(
            {
                "outage_id": str(sample.get("outage_id") or ""),
                "started_at": str(sample.get("started_at") or ""),
                "duration_minutes": duration,
                "duration_label": format_duration(duration),
                "cause_bucket": bucket,
                "cause": str(sample.get("cause") or ""),
                "source": str(sample.get("source") or ""),
                "suburbs": [str(s) for s in (sample.get("suburbs") or [])],
            }
        )

    archive_ref = earliest_matched if earliest_matched is not None else earliest_archive_start
    note = _build_note(
        display_suburb,
        window_days,
        since_dt,
        count,
        archive_ref,
    )

    return {
        "suburb": display_suburb,
        "window_days": window_days,
        "since": to_iso(since_dt),
        "generated_at": to_iso(ref_now),
        "confidence": confidence,
        "confidence_label": confidence_text,
        "totals": totals,
        "by_cause": by_cause,
        "by_month": by_month,
        "recent": recent,
        "excluded_unparsed": excluded_unparsed,
        "excluded_duration": excluded_duration,
        "note": note,
    }
