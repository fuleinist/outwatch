"""Restoration estimates (restorecast) from completed outage history.

This module turns completed unplanned outage records into deterministic
restoration estimates: a median duration, an 80% range (nearest-rank p10 to
p90) and the number of cases behind them. Samples that are too thin never
produce a number.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from outwatch.normalize import parse_iso_offset_time

MIN_SAMPLES = 3
CONFIDENT_SAMPLES = 8
MIN_DURATION_MINUTES = 5
MAX_DURATION_MINUTES = 21 * 24 * 60
CAUSE_BUCKETS = (
    "weather",
    "vegetation",
    "equipment",
    "third-party",
    "overload",
    "unknown",
)

_CAUSE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "weather",
        ("storm", "wind", "lightning", "rain", "flood", "heat", "weather", "cyclone"),
    ),
    (
        "vegetation",
        ("tree", "trees", "vegetation", "branch", "palm", "foliage"),
    ),
    (
        "equipment",
        (
            "equipment",
            "transformer",
            "cable",
            "fuse",
            "insulator",
            "switch",
            "pole",
            "wire",
            "substation",
            "hardware",
        ),
    ),
    (
        "third-party",
        ("vehicle", "third party", "third-party", "excavation", "dig", "vandal"),
    ),
    ("overload", ("overload", "load", "demand")),
)


def bucket_cause(cause: str) -> str:
    """Map a free-text outage cause to one of the fixed cause buckets."""
    text = (cause or "").strip().lower()
    if not text:
        return "unknown"
    for bucket, keywords in _CAUSE_KEYWORDS:
        for keyword in keywords:
            if keyword in text:
                return bucket
    return "unknown"


def percentile(values: list[int], pct: float) -> int:
    """Return the nearest-rank percentile of a list of durations in minutes."""
    if not values:
        raise ValueError("percentile requires at least one value")
    ordered = sorted(int(v) for v in values)
    n = len(ordered)
    rank = math.ceil(pct / 100.0 * n)
    rank = max(1, min(n, rank))
    return int(ordered[rank - 1])


def summarise_durations(durations: list[int]) -> dict[str, Any] | None:
    """Summarise minute durations as n, median, p10 and p90, or None if empty."""
    values = [int(d) for d in durations if d is not None]
    if not values:
        return None
    return {
        "n": len(values),
        "median_minutes": percentile(values, 50),
        "p10_minutes": percentile(values, 10),
        "p90_minutes": percentile(values, 90),
    }


def confidence_for(n: int) -> str:
    """Return the confidence label for a completed-case sample count."""
    if n >= CONFIDENT_SAMPLES:
        return "ok"
    if n >= MIN_SAMPLES:
        return "early"
    return "insufficient"


def format_duration(minutes: int) -> str:
    """Format a duration in minutes as a short deterministic label."""
    total = int(minutes)
    if total < 60:
        return f"{total} m"
    if total < 1440:
        hours, remainder = divmod(total, 60)
        return f"{hours} h {remainder} m" if remainder else f"{hours} h"
    days, remainder = divmod(total, 1440)
    hours = remainder // 60
    return f"{days} d {hours} h" if hours else f"{days} d"


def _iso_bound(values: list[str], pick_min: bool) -> str | None:
    """Return the earliest (pick_min) or latest ISO timestamp among values."""
    best: str | None = None
    best_key: datetime | None = None
    for value in values:
        parsed = parse_iso_offset_time(value)
        if parsed is None:
            continue
        if best_key is None:
            best, best_key = value, parsed
            continue
        if (parsed < best_key) == pick_min:
            best, best_key = value, parsed
    return best


def build_summary(
    samples: list[dict[str, Any]], kind: str = "unplanned"
) -> dict[str, Any]:
    """Build the estimates summary for one network from history sample dicts."""
    rows = [s for s in samples if (s.get("kind") or kind) == kind]
    buckets: dict[str, list[int]] = {}
    aggregates: dict[str, list[int]] = {}
    sources = {"feed_actual": 0, "observed_close": 0}
    starts: list[str] = []
    ends: list[str] = []

    for sample in rows:
        source = sample.get("source")
        if source in sources:
            sources[source] += 1
        if sample.get("started_at"):
            starts.append(str(sample["started_at"]))
        if sample.get("restored_at"):
            ends.append(str(sample["restored_at"]))
        duration = sample.get("duration_minutes")
        if duration is None:
            continue
        duration = int(duration)
        cause_bucket = sample.get("cause_bucket") or bucket_cause(
            str(sample.get("cause") or "")
        )
        buckets.setdefault(cause_bucket, []).append(duration)
        sample_kind = sample.get("kind") or kind
        aggregates.setdefault(sample_kind, []).append(duration)

    bucket_rows: list[dict[str, Any]] = []
    for cause_bucket, durations in buckets.items():
        stats = summarise_durations(durations)
        if stats is None:
            continue
        bucket_rows.append(
            {
                "kind": kind,
                "cause_bucket": cause_bucket,
                "n": stats["n"],
                "median_minutes": stats["median_minutes"],
                "p10_minutes": stats["p10_minutes"],
                "p90_minutes": stats["p90_minutes"],
                "confidence": confidence_for(stats["n"]),
            }
        )
    bucket_rows.sort(key=lambda row: (-row["n"], row["cause_bucket"]))

    aggregate_rows: list[dict[str, Any]] = []
    for aggregate_kind, durations in aggregates.items():
        stats = summarise_durations(durations)
        if stats is None:
            continue
        aggregate_rows.append(
            {
                "kind": aggregate_kind,
                "n": stats["n"],
                "median_minutes": stats["median_minutes"],
                "p10_minutes": stats["p10_minutes"],
                "p90_minutes": stats["p90_minutes"],
                "confidence": confidence_for(stats["n"]),
            }
        )
    aggregate_rows.sort(key=lambda row: (-row["n"], row["kind"]))

    return {
        "total_samples": len(rows),
        "buckets": bucket_rows,
        "aggregates": aggregate_rows,
        "window": {
            "from": _iso_bound(starts, True),
            "to": _iso_bound(ends, False),
        },
        "sources": sources,
    }


def _numeric_estimate(
    basis: str, cause_bucket: str, row: dict[str, Any]
) -> dict[str, Any]:
    """Build the numeric estimate dict from a bucket or aggregate summary row."""
    n = int(row["n"])
    median = int(row["median_minutes"])
    p10 = int(row["p10_minutes"])
    p90 = int(row["p90_minutes"])
    confidence = str(row["confidence"])
    if confidence == "ok":
        label = f"Typically back in about {format_duration(median)}"
        note = "Estimate, not a promise."
    else:
        label = f"Early estimate: about {format_duration(median)}"
        note = f"Only {n} completed cases so far."
    return {
        "basis": basis,
        "cause_bucket": cause_bucket,
        "n": n,
        "confidence": confidence,
        "median_minutes": median,
        "p10_minutes": p10,
        "p90_minutes": p90,
        "label": label,
        "range_label": (
            f"80% of {n} completed cases: "
            f"{format_duration(p10)} to {format_duration(p90)}"
        ),
        "note": note,
    }


def _insufficient_estimate(basis: str, cause_bucket: str, n: int) -> dict[str, Any]:
    """Build the no-number estimate dict for samples below MIN_SAMPLES."""
    return {
        "basis": basis,
        "cause_bucket": cause_bucket,
        "n": n,
        "confidence": "insufficient",
        "median_minutes": None,
        "p10_minutes": None,
        "p90_minutes": None,
        "label": "Not enough history for an estimate",
        "range_label": "",
        "note": f"{n} completed case{'' if n == 1 else 's'} so far. "
        f"{MIN_SAMPLES} are needed.",
    }


def estimate_for_outage(
    outage: dict[str, Any], summary: dict[str, Any] | None
) -> dict[str, Any] | None:
    """Build the estimate dict for one outage, or None for planned outages."""
    if not outage or outage.get("kind") != "unplanned":
        return None
    cause_bucket = bucket_cause(str(outage.get("cause") or ""))
    if not summary or not summary.get("total_samples"):
        return _insufficient_estimate("network", cause_bucket, 0)

    bucket_row: dict[str, Any] | None = None
    for row in summary.get("buckets") or []:
        if row.get("cause_bucket") == cause_bucket:
            bucket_row = row
            break
    if bucket_row is not None and int(bucket_row.get("n") or 0) >= MIN_SAMPLES:
        return _numeric_estimate("cause", cause_bucket, bucket_row)

    aggregate_row: dict[str, Any] | None = None
    for row in summary.get("aggregates") or []:
        if row.get("kind") == "unplanned":
            aggregate_row = row
            break
    if aggregate_row is not None and int(aggregate_row.get("n") or 0) >= MIN_SAMPLES:
        return _numeric_estimate("network", cause_bucket, aggregate_row)

    best_n = 0
    if bucket_row is not None:
        best_n = max(best_n, int(bucket_row.get("n") or 0))
    if aggregate_row is not None:
        best_n = max(best_n, int(aggregate_row.get("n") or 0))
    return _insufficient_estimate("network", cause_bucket, best_n)
