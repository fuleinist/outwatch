"""Pure small-business continuity plan during a power outage (outageproof).

Evaluates cold-chain hold limits, direct power dependencies, declared stock
exposure, prioritised actions, and a failure timeline from outage records and
published food-safety rules. All functions are pure: callers supply records
and a reference timestamp, and nothing here reads the system clock, touches
storage, or makes network calls.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from outwatch.estimate import format_duration

HOLD_MINUTES: dict[str, int | None] = {
    "chilled_display": 240,
    "cold_room": 240,
    "freezer_full": 2880,
    "freezer_half": 1440,
    "hot_holding": 240,
    "medicine_fridge": None,
    "pos": 0,
    "it_uplink": 0,
    "lights": 0,
    "security_alarm": 0,
}

SOURCES: dict[str, str] = {
    "fsanz_code": "https://www.foodstandards.gov.au/food-standards-code",
    "nsw_food": "https://www.foodauthority.nsw.gov.au/",
    "healthdirect": "https://www.healthdirect.gov.au/food-safety",
    "freezer": (
        "https://www.foodsafety.gov/food-safety-charts/"
        "food-safety-during-power-outage"
    ),
    "vaccine": (
        "https://www.health.gov.au/resources/publications/"
        "national-vaccine-storage-guidelines-strive-for-5"
    ),
}

ASSETS: dict[str, dict[str, Any]] = {
    "chilled_display": {
        "id": "chilled_display",
        "label": "Chilled display",
        "category": "cold_chain",
        "hold_minutes": HOLD_MINUTES["chilled_display"],
        "source_key": "fsanz_code",
        "rule": "Above 5 \u00b0C for more than 4 hours, discard the food.",
        "note": "Assumes the door stays shut and stock started at or below 5 \u00b0C.",
    },
    "cold_room": {
        "id": "cold_room",
        "label": "Cold room",
        "category": "cold_chain",
        "hold_minutes": HOLD_MINUTES["cold_room"],
        "source_key": "fsanz_code",
        "rule": "Above 5 \u00b0C for more than 4 hours, discard the food.",
        "note": "Applied to the food inside, not the room air temperature.",
    },
    "freezer_full": {
        "id": "freezer_full",
        "label": "Freezer, full",
        "category": "cold_chain",
        "hold_minutes": HOLD_MINUTES["freezer_full"],
        "source_key": "freezer",
        "rule": "A full freezer holds about 48 hours if the door stays shut.",
        "note": "Food with ice crystals remaining can be refrozen.",
    },
    "freezer_half": {
        "id": "freezer_half",
        "label": "Freezer, half full",
        "category": "cold_chain",
        "hold_minutes": HOLD_MINUTES["freezer_half"],
        "source_key": "freezer",
        "rule": "A half full freezer holds about 24 hours if the door stays shut.",
        "note": "Group frozen items together so they keep each other cold.",
    },
    "hot_holding": {
        "id": "hot_holding",
        "label": "Hot holding",
        "category": "cold_chain",
        "hold_minutes": HOLD_MINUTES["hot_holding"],
        "source_key": "fsanz_code",
        "rule": "Below 60 \u00b0C for more than 4 hours, discard the food.",
        "note": "Applies to cooked food held hot for service.",
    },
    "medicine_fridge": {
        "id": "medicine_fridge",
        "label": "Medicine fridge",
        "category": "cold_chain",
        "hold_minutes": HOLD_MINUTES["medicine_fridge"],
        "source_key": "vaccine",
        "rule": "No published hold time. Keep the door shut and call the supplier.",
        "note": "Follow the National Vaccine Storage Guidelines (Strive for 5).",
    },
    "pos": {
        "id": "pos",
        "label": "Point of sale and card terminal",
        "category": "dependency",
        "hold_minutes": HOLD_MINUTES["pos"],
        "source_key": None,
        "rule": "The terminal stops when the power stops.",
        "note": "",
    },
    "it_uplink": {
        "id": "it_uplink",
        "label": "Internet and phone line",
        "category": "dependency",
        "hold_minutes": HOLD_MINUTES["it_uplink"],
        "source_key": None,
        "rule": "The service stops when the premises power stops.",
        "note": "",
    },
    "lights": {
        "id": "lights",
        "label": "Lighting",
        "category": "dependency",
        "hold_minutes": HOLD_MINUTES["lights"],
        "source_key": None,
        "rule": "The lights stop when the power stops.",
        "note": "",
    },
    "security_alarm": {
        "id": "security_alarm",
        "label": "Security alarm",
        "category": "dependency",
        "hold_minutes": HOLD_MINUTES["security_alarm"],
        "source_key": None,
        "rule": "Check the alarm after the power returns.",
        "note": "",
    },
}

PRESETS: dict[str, dict[str, Any]] = {
    "generic": {
        "label": "Generic small business",
        "assets": ["chilled_display", "freezer_half", "pos"],
    },
    "cafe": {
        "label": "Cafe or restaurant",
        "assets": [
            "chilled_display",
            "freezer_half",
            "hot_holding",
            "pos",
            "lights",
        ],
    },
    "bakery": {
        "label": "Bakery",
        "assets": [
            "chilled_display",
            "freezer_full",
            "hot_holding",
            "pos",
            "lights",
        ],
    },
    "butcher": {
        "label": "Butcher",
        "assets": ["cold_room", "chilled_display", "freezer_full", "pos"],
    },
    "grocer": {
        "label": "Grocer",
        "assets": ["chilled_display", "freezer_full", "pos"],
    },
    "pharmacy": {
        "label": "Pharmacy",
        "assets": ["chilled_display", "medicine_fridge", "pos"],
    },
    "office": {
        "label": "Office",
        "assets": ["it_uplink", "pos", "lights"],
    },
}

_MAX_STOCK_AUD = 1_000_000.0
_METHOD = "Hold times are published food-safety rules. Stock values are yours."
_RISK_BASIS = "Owner-declared stock values. No loss probability is modelled."
_DEFAULT_WINDOW_DAYS = 365


def _aware(dt: datetime) -> datetime:
    """Return dt with UTC attached if it is timezone-naive."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _parse_iso(value: Any, *, allow_naive_utc: bool = False) -> datetime | None:
    """Parse an ISO 8601 timestamp string, returning None when invalid."""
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
        if allow_naive_utc:
            return parsed.replace(tzinfo=timezone.utc)
        return None
    return parsed


def _earliest_timestamp(
    records: list[dict[str, Any]], field: str
) -> tuple[datetime | None, str | None]:
    """Return (earliest_dt, original_iso) for parseable values of field."""
    best_dt: datetime | None = None
    best_raw: str | None = None
    for rec in records:
        raw = rec.get(field)
        parsed = _parse_iso(raw)
        if parsed is None:
            continue
        if best_dt is None or parsed < best_dt:
            best_dt = parsed
            best_raw = str(raw)
    return best_dt, best_raw


def _earliest_non_empty(records: list[dict[str, Any]], field: str) -> str | None:
    """Return the earliest non-empty timestamp string for field, or None."""
    _dt, parsed_raw = _earliest_timestamp(records, field)
    if parsed_raw is not None:
        return parsed_raw
    non_empty = [
        str(rec.get(field)).strip()
        for rec in records
        if isinstance(rec.get(field), str) and str(rec.get(field)).strip()
    ]
    return min(non_empty) if non_empty else None


def _round_money(value: float) -> float:
    """Round an AUD value to two decimals and normalise negative zero."""
    rounded = round(float(value), 2)
    return 0.0 if rounded == 0 else rounded


def _validate_stock_amount(value: Any, token: str) -> float:
    """Validate and round a single stock amount, raising ValueError if invalid."""
    if isinstance(value, bool):
        raise ValueError(f"Invalid stock entry: {token}")
    try:
        amount = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid stock entry: {token}") from exc
    if not math.isfinite(amount) or amount < 0 or amount > _MAX_STOCK_AUD:
        raise ValueError(f"Invalid stock entry: {token}")
    return _round_money(amount)


def parse_stock(raw: str | None) -> dict[str, float]:
    """Parse a comma-separated stock string into an asset-to-AUD map.

    Whitespace around tokens is ignored and a repeated asset keeps its last
    value. Raises ValueError on a missing colon, unknown asset id, non-numeric
    value, negative value, non-finite value, or value above 1,000,000.
    """
    if raw is None:
        return {}
    if not isinstance(raw, str):
        raise ValueError(f"Invalid stock entry: {raw}")
    cleaned = raw.strip()
    if not cleaned:
        return {}

    parsed: dict[str, float] = {}
    for part in cleaned.split(","):
        token = part.strip()
        if not token:
            continue
        asset_id, sep, value_text = token.partition(":")
        if not sep:
            raise ValueError(f"Invalid stock entry: {token}")
        asset_key = asset_id.strip()
        if asset_key not in ASSETS:
            raise ValueError(f"Invalid stock entry: {token}")
        amount_text = value_text.strip()
        if not amount_text:
            raise ValueError(f"Invalid stock entry: {token}")
        parsed[asset_key] = _validate_stock_amount(amount_text, token)
    return parsed


def _normalise_stock(stock: dict[str, float] | None) -> dict[str, float]:
    """Validate and copy a caller-supplied stock mapping without mutating it."""
    if not stock:
        return {}
    normalised: dict[str, float] = {}
    for asset_id, amount in stock.items():
        token = f"{asset_id}:{amount}"
        if not isinstance(asset_id, str) or asset_id not in ASSETS:
            raise ValueError(f"Invalid stock entry: {token}")
        normalised[asset_id] = _validate_stock_amount(amount, token)
    return normalised


def _planned_summary(record: dict[str, Any]) -> str:
    """Build the planned interruption summary, matching ics.summary_text."""
    suburbs = [
        str(item).strip()
        for item in (record.get("suburbs") or [])
        if str(item).strip()
    ]
    if suburbs:
        extra = len(suburbs) - 1
        if extra > 0:
            return (
                f"Planned power interruption - {suburbs[0]}"
                f" (and {extra} more)"
            )
        return f"Planned power interruption - {suburbs[0]}"
    postcodes = [
        str(item).strip()
        for item in (record.get("postcodes") or [])
        if str(item).strip()
    ]
    if postcodes:
        return f"Planned power interruption - {', '.join(postcodes)}"
    return "Planned power interruption - your area"


def _extract_next_planned(
    planned: list[dict[str, Any]], ref_now: datetime
) -> tuple[dict[str, Any] | None, int | None]:
    """Return (next_planned_block, planned_duration_minutes) for ref_now."""
    for rec in planned:
        if not isinstance(rec, dict):
            continue
        kind = rec.get("kind")
        if kind not in (None, "", "planned"):
            continue
        raw_start = rec.get("started_at") or rec.get("starts_at")
        start_dt = _parse_iso(raw_start, allow_naive_utc=True)
        if start_dt is None or start_dt < ref_now:
            continue
        raw_end = rec.get("estimated_restore_at") or rec.get("ends_at")
        ends_at = (
            str(raw_end).strip()
            if isinstance(raw_end, str) and raw_end.strip()
            else None
        )
        end_dt = _parse_iso(ends_at, allow_naive_utc=True) if ends_at else None
        duration_minutes: int | None = None
        if end_dt is not None and end_dt > start_dt:
            duration_minutes = int((end_dt - start_dt).total_seconds() // 60)
        minutes_to_start = max(
            0, int((start_dt - ref_now).total_seconds() // 60)
        )
        block = {
            "starts_at": str(raw_start).strip(),
            "ends_at": ends_at,
            "minutes_to_start": minutes_to_start,
            "summary": _planned_summary(rec),
        }
        return block, duration_minutes
    return None, None


def _coerce_int(value: Any) -> int | None:
    """Return an int from value when numeric and non-bool, else None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(value):
        return int(value)
    return None


def _build_outage_clock(
    history_totals: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build the outage_clock summary from suburb history totals."""
    if not isinstance(history_totals, dict) or not history_totals:
        return {
            "median_minutes": None,
            "p90_minutes": None,
            "confidence": "insufficient",
            "confidence_label": "No completed outages on record",
            "window_days": _DEFAULT_WINDOW_DAYS,
        }

    nested = history_totals.get("totals")
    totals = nested if isinstance(nested, dict) else history_totals

    outages_count = _coerce_int(totals.get("outages"))
    raw_conf = history_totals.get("confidence") or totals.get("confidence")
    if raw_conf in {"ok", "early", "insufficient"}:
        confidence = str(raw_conf)
    elif outages_count is not None:
        if outages_count >= 8:
            confidence = "ok"
        elif outages_count >= 3:
            confidence = "early"
        else:
            confidence = "insufficient"
    elif _coerce_int(totals.get("median_minutes")) is not None:
        confidence = "ok"
    else:
        confidence = "insufficient"

    window_days = (
        _coerce_int(history_totals.get("window_days"))
        or _coerce_int(totals.get("window_days"))
        or _DEFAULT_WINDOW_DAYS
    )

    raw_label = history_totals.get("confidence_label") or totals.get(
        "confidence_label"
    )
    if isinstance(raw_label, str) and raw_label.strip():
        confidence_label = raw_label.strip()
    elif confidence == "ok":
        if outages_count:
            confidence_label = (
                f"Typical duration from {outages_count} completed outages"
            )
        else:
            confidence_label = "Typical duration from completed outages"
    elif confidence == "early":
        if outages_count:
            confidence_label = (
                f"Early pattern from {outages_count} completed outages"
            )
        else:
            confidence_label = "Early pattern from completed outages"
    elif not outages_count:
        confidence_label = "No completed outages on record"
    else:
        plural = "" if outages_count == 1 else "s"
        confidence_label = (
            f"Not enough completed outages yet "
            f"({outages_count} record{plural}; 3 needed)"
        )

    if confidence == "insufficient":
        median_minutes: int | None = None
        p90_minutes: int | None = None
    else:
        median_minutes = _coerce_int(totals.get("median_minutes"))
        p90_minutes = _coerce_int(totals.get("p90_minutes"))

    return {
        "median_minutes": median_minutes,
        "p90_minutes": p90_minutes,
        "confidence": confidence,
        "confidence_label": confidence_label,
        "window_days": window_days,
    }


def _format_minutes(minutes: int | None) -> str:
    """Format a duration in minutes with format_duration, or Unknown."""
    if minutes is None:
        return "Unknown"
    if minutes < 0:
        return f"-{format_duration(abs(minutes))}"
    return format_duration(minutes)


def _assess_asset(
    *,
    asset_id: str,
    value_aud: float,
    mode: str,
    elapsed_minutes: int | None,
    minutes_to_start: int | None,
    planned_duration_minutes: int | None,
) -> dict[str, Any]:
    """Evaluate one asset line per SPEC section 17.4."""
    defn = ASSETS[asset_id]
    category = str(defn["category"])
    hold_minutes: int | None = defn["hold_minutes"]
    source_key = defn["source_key"]
    source_url = SOURCES[source_key] if source_key else None

    if category == "dependency":
        fails_in_minutes: int | None = 0
        if mode == "active":
            state = "off"
            state_label = "Off"
        else:
            state = "on"
            state_label = "On"
    elif hold_minutes is None:
        fails_in_minutes = None
        state = "unknown"
        state_label = "No published hold time"
    elif mode == "active":
        if elapsed_minutes is None:
            fails_in_minutes = None
            state = "unknown"
            state_label = "Start time missing"
        else:
            fails_in_minutes = hold_minutes - elapsed_minutes
            if fails_in_minutes > 0:
                state = "safe"
                state_label = "Safe for now"
            elif fails_in_minutes == 0:
                state = "at_risk"
                state_label = "At the limit"
            else:
                state = "lost"
                state_label = "Past the limit, discard"
    elif mode == "scheduled":
        lead = minutes_to_start if minutes_to_start is not None else 0
        fails_in_minutes = lead + hold_minutes
        if (
            planned_duration_minutes is not None
            and planned_duration_minutes >= hold_minutes
        ):
            state = "at_risk"
            state_label = "At the limit"
        else:
            state = "safe"
            state_label = "Safe for now"
    else:
        fails_in_minutes = hold_minutes
        state = "safe"
        state_label = "Safe for now"

    return {
        "id": asset_id,
        "label": str(defn["label"]),
        "category": category,
        "value_aud": _round_money(value_aud),
        "hold_minutes": hold_minutes,
        "hold_label": _format_minutes(hold_minutes),
        "fails_in_minutes": fails_in_minutes,
        "fails_in_label": _format_minutes(fails_in_minutes),
        "state": state,
        "state_label": state_label,
        "rule": str(defn["rule"]),
        "source": source_url,
    }


def _build_risk(
    assets: list[dict[str, Any]], outage_clock: dict[str, Any]
) -> dict[str, Any]:
    """Build the four AUD risk buckets per SPEC section 17.5."""
    lost = sum(
        float(item["value_aud"])
        for item in assets
        if item["state"] == "lost"
    )
    at_risk = sum(
        float(item["value_aud"])
        for item in assets
        if item["state"] == "at_risk"
    )
    unquantified = sum(
        float(item["value_aud"])
        for item in assets
        if item["state"] == "unknown"
    )

    median = outage_clock["median_minutes"]
    if outage_clock["confidence"] == "insufficient" or median is None:
        projected = 0.0
    else:
        projected = sum(
            float(item["value_aud"])
            for item in assets
            if item["hold_minutes"] is not None
            and median > item["hold_minutes"]
        )

    return {
        "value_lost_aud": _round_money(lost),
        "value_at_risk_aud": _round_money(at_risk),
        "value_unquantified_aud": _round_money(unquantified),
        "value_projected_aud": _round_money(projected),
        "currency": "AUD",
        "basis": _RISK_BASIS,
    }


def _build_actions(
    *,
    mode: str,
    assets: list[dict[str, Any]],
    minutes_to_start: int | None,
) -> list[dict[str, Any]]:
    """Build priority-sorted business actions per SPEC section 17.6."""
    actions: list[dict[str, Any]] = []
    cold_chain = [item for item in assets if item["category"] == "cold_chain"]
    has_medicine = any(item["id"] == "medicine_fridge" for item in assets)
    pos_off = any(
        item["id"] == "pos" and item["state"] == "off" for item in assets
    )

    if has_medicine:
        actions.append(
            {
                "priority": 1,
                "when": "now",
                "text": (
                    "Do not throw out vaccines. Keep the door shut, "
                    "label the stock and call your vaccine provider."
                ),
                "why": (
                    "No published hold time exists, so the supplier "
                    "decides, not this tool."
                ),
            }
        )

    if mode == "active":
        if any(item["state"] == "lost" for item in cold_chain):
            actions.append(
                {
                    "priority": 1,
                    "when": "now",
                    "text": (
                        "Discard chilled food that has been above 5 \u00b0C "
                        "for more than 4 hours. Do not taste it."
                    ),
                    "why": "2 hour / 4 hour rule.",
                }
            )
        if any(item["state"] in {"at_risk", "lost"} for item in cold_chain):
            actions.append(
                {
                    "priority": 2,
                    "when": "now",
                    "text": (
                        "Keep every fridge and freezer door shut. Each "
                        "opening loses the cold air you have left."
                    ),
                    "why": "The hold time assumes the door stays shut.",
                }
            )
        if pos_off:
            actions.append(
                {
                    "priority": 2,
                    "when": "now",
                    "text": (
                        "Card payments are down. Switch to cash, and "
                        "write orders on paper."
                    ),
                    "why": "The terminal needs mains power.",
                }
            )
        if any(item["state"] == "safe" for item in cold_chain):
            actions.append(
                {
                    "priority": 3,
                    "when": "now",
                    "text": (
                        "Move the highest value chilled stock into the "
                        "coldest unit you have."
                    ),
                    "why": "The coldest unit buys the most time.",
                }
            )
    elif mode == "scheduled":
        lead = minutes_to_start if minutes_to_start is not None else 0
        if lead <= 1440:
            actions.append(
                {
                    "priority": 2,
                    "when": "before_start",
                    "text": (
                        "Chill the stock down now, and freeze water "
                        "bottles for the display."
                    ),
                    "why": "A colder start buys the full hold time.",
                }
            )
        if lead <= 120:
            actions.append(
                {
                    "priority": 3,
                    "when": "before_start",
                    "text": "Stop chilled deliveries, and sell down the display.",
                    "why": "Stock you do not receive is stock you cannot lose.",
                }
            )
        actions.append(
            {
                "priority": 4,
                "when": "at_start",
                "text": (
                    "Print this plan before the power goes off. The "
                    "printer needs power too."
                ),
                "why": "The plan is useless on a dead screen.",
            }
        )
    else:
        if cold_chain:
            actions.append(
                {
                    "priority": 5,
                    "when": "now",
                    "text": (
                        "Check each fridge thermometer today, and write "
                        "the reading on the plan."
                    ),
                    "why": "A plan is only useful when the baseline is known.",
                }
            )
        actions.append(
            {
                "priority": 6,
                "when": "now",
                "text": (
                    "Keep one torch, one thermometer and a cash float "
                    "on the premises."
                ),
                "why": "The three items the plan assumes.",
            }
        )

    actions.sort(key=lambda item: item["priority"])
    return actions[:8]


def _build_timeline(
    *,
    mode: str,
    assets: list[dict[str, Any]],
    elapsed_minutes: int | None,
    minutes_to_start: int | None,
) -> list[dict[str, Any]]:
    """Build the sorted event timeline per SPEC section 17.7."""
    if mode == "clear":
        return []

    cold_known = [
        item
        for item in assets
        if item["category"] == "cold_chain" and item["hold_minutes"] is not None
    ]
    entries: list[dict[str, Any]] = []

    if mode == "active":
        if elapsed_minutes is None:
            return []
        entries.append(
            {
                "at_minutes": elapsed_minutes,
                "at_label": format_duration(elapsed_minutes),
                "text": "Now",
            }
        )
        for item in cold_known:
            at_min = elapsed_minutes + int(item["hold_minutes"])
            entries.append(
                {
                    "at_minutes": at_min,
                    "at_label": format_duration(at_min),
                    "text": f"{item['label']}: past the limit",
                }
            )
        entries.sort(key=lambda entry: entry["at_minutes"])
        return entries[:6]

    lead = minutes_to_start if minutes_to_start is not None else 0
    entries.append(
        {
            "at_minutes": 0,
            "at_label": format_duration(0),
            "text": "Now",
        }
    )
    entries.append(
        {
            "at_minutes": lead,
            "at_label": format_duration(lead),
            "text": "Power off",
        }
    )
    for item in cold_known:
        at_min = lead + int(item["hold_minutes"])
        entries.append(
            {
                "at_minutes": at_min,
                "at_label": format_duration(at_min),
                "text": f"{item['label']}: past the limit",
            }
        )
    entries.sort(key=lambda entry: entry["at_minutes"])
    return entries[:8]


def _format_dollars(amount: float) -> str:
    """Format an AUD value as a plain number and the word dollars."""
    rounded = _round_money(amount)
    if rounded.is_integer():
        return f"{int(rounded)} dollars"
    return f"{rounded:.2f} dollars"


def _format_spoken_duration(minutes: int) -> str:
    """Format minutes in plain spoken English for read-aloud notes."""
    total = max(0, int(minutes))
    if total < 60:
        unit = "minute" if total == 1 else "minutes"
        return f"{total} {unit}"
    if total < 1440:
        hours, remainder = divmod(total, 60)
        h_unit = "hour" if hours == 1 else "hours"
        if remainder:
            m_unit = "minute" if remainder == 1 else "minutes"
            return f"{hours} {h_unit} {remainder} {m_unit}"
        return f"{hours} {h_unit}"
    days, remainder = divmod(total, 1440)
    hours = remainder // 60
    d_unit = "day" if days == 1 else "days"
    if hours:
        h_unit = "hour" if hours == 1 else "hours"
        return f"{days} {d_unit} {hours} {h_unit}"
    return f"{days} {d_unit}"


def _build_note(
    *,
    postcode: str,
    mode: str,
    elapsed_minutes: int | None,
    minutes_to_start: int | None,
    risk: dict[str, Any],
    outage_clock: dict[str, Any],
) -> str:
    """Return a plain note naming the postcode, mode, and largest exposure."""
    if mode == "active":
        if elapsed_minutes is not None:
            m_unit = "minute" if elapsed_minutes == 1 else "minutes"
            lead = (
                f"Postcode {postcode} has no power for "
                f"{elapsed_minutes} {m_unit}."
            )
        else:
            lead = (
                f"Postcode {postcode} has an active unplanned outage "
                "with no start time on record."
            )
        if risk["value_lost_aud"] > 0:
            tail = (
                f"{_format_dollars(risk['value_lost_aud'])} of stock "
                "is past its limit."
            )
        elif risk["value_at_risk_aud"] > 0:
            tail = (
                f"{_format_dollars(risk['value_at_risk_aud'])} of stock "
                "is at its limit."
            )
        elif risk["value_unquantified_aud"] > 0:
            tail = (
                f"{_format_dollars(risk['value_unquantified_aud'])} of stock "
                "has no published hold time."
            )
        elif risk["value_projected_aud"] > 0:
            tail = (
                f"{_format_dollars(risk['value_projected_aud'])} of stock "
                "is exposed at the local median duration."
            )
        else:
            tail = "No declared stock is past its limit."
        return f"{lead} {tail}"

    if mode == "scheduled":
        wait = _format_spoken_duration(
            minutes_to_start if minutes_to_start is not None else 0
        )
        lead = f"Postcode {postcode} has a planned interruption in {wait}."
        if risk["value_at_risk_aud"] > 0:
            tail = (
                f"{_format_dollars(risk['value_at_risk_aud'])} of stock "
                "is exposed."
            )
        elif risk["value_projected_aud"] > 0:
            tail = (
                f"{_format_dollars(risk['value_projected_aud'])} of stock "
                "is exposed at the local median duration."
            )
        elif risk["value_unquantified_aud"] > 0:
            tail = (
                f"{_format_dollars(risk['value_unquantified_aud'])} of stock "
                "has no published hold time."
            )
        else:
            tail = "No declared stock exceeds its hold time."
        return f"{lead} {tail}"

    lead = f"Postcode {postcode} has no outage on record."
    median = outage_clock["median_minutes"]
    if outage_clock["confidence"] != "insufficient" and median is not None:
        typical = _format_spoken_duration(median)
        if risk["value_projected_aud"] > 0:
            tail = (
                f"The typical completed outage here lasts {typical}, putting "
                f"{_format_dollars(risk['value_projected_aud'])} of stock at stake."
            )
        else:
            tail = f"The typical completed outage here lasts {typical}."
    elif risk["value_unquantified_aud"] > 0:
        tail = (
            f"{_format_dollars(risk['value_unquantified_aud'])} of stock "
            "has no published hold time."
        )
    else:
        tail = "No completed outage history is on record for this postcode."
    return f"{lead} {tail}"


def assess_continuity(
    *,
    postcode: str,
    state: str,
    preset: str,
    stock: dict[str, float],
    outages: list[dict[str, Any]],
    planned: list[dict[str, Any]],
    history_totals: dict[str, Any] | None,
    now: datetime,
) -> dict[str, Any]:
    """Build a small-business continuity plan for a postcode during a power cut.

    Pure function: never reads the system clock, touches storage, or mutates
    caller inputs. A naive ``now`` is treated as UTC.
    """
    raw_preset = "" if preset is None else str(preset).strip()
    preset_key = raw_preset if raw_preset else "generic"
    if preset_key not in PRESETS:
        raise ValueError(f"Unknown preset: {preset}")

    normalised_stock = _normalise_stock(stock)
    ref_now = _aware(now)

    unplanned = [
        rec
        for rec in outages
        if isinstance(rec, dict) and rec.get("kind") == "unplanned"
    ]
    power_active = len(unplanned) > 0
    outage_count = len(unplanned)

    started_dt: datetime | None = None
    started_raw: str | None = None
    estimated_restore_at: str | None = None
    elapsed_minutes: int | None = None

    if power_active:
        started_dt, started_raw = _earliest_timestamp(unplanned, "started_at")
        estimated_restore_at = _earliest_non_empty(
            unplanned, "estimated_restore_at"
        )
        if started_dt is not None:
            delta_seconds = (ref_now - started_dt).total_seconds()
            elapsed_minutes = max(0, int(delta_seconds // 60))

    next_planned, planned_duration = _extract_next_planned(planned, ref_now)
    minutes_to_start = (
        next_planned["minutes_to_start"] if next_planned is not None else None
    )

    if power_active:
        mode = "active"
    elif next_planned is not None:
        mode = "scheduled"
    else:
        mode = "clear"

    preset_def = PRESETS[preset_key]
    preset_asset_ids: list[str] = list(preset_def["assets"])
    asset_ids = list(preset_asset_ids)
    for extra_id in normalised_stock:
        if extra_id not in asset_ids:
            asset_ids.append(extra_id)

    asset_lines = [
        _assess_asset(
            asset_id=asset_id,
            value_aud=normalised_stock.get(asset_id, 0.0),
            mode=mode,
            elapsed_minutes=elapsed_minutes,
            minutes_to_start=minutes_to_start,
            planned_duration_minutes=planned_duration,
        )
        for asset_id in asset_ids
    ]

    outage_clock = _build_outage_clock(history_totals)
    risk = _build_risk(asset_lines, outage_clock)
    actions = _build_actions(
        mode=mode,
        assets=asset_lines,
        minutes_to_start=minutes_to_start,
    )
    timeline = _build_timeline(
        mode=mode,
        assets=asset_lines,
        elapsed_minutes=elapsed_minutes,
        minutes_to_start=minutes_to_start,
    )
    note = _build_note(
        postcode=postcode,
        mode=mode,
        elapsed_minutes=elapsed_minutes,
        minutes_to_start=minutes_to_start,
        risk=risk,
        outage_clock=outage_clock,
    )

    preset_assets = [
        {"id": asset_id, "label": str(ASSETS[asset_id]["label"])}
        for asset_id in preset_asset_ids
    ]

    return {
        "postcode": postcode,
        "state": state,
        "generated_at": ref_now.isoformat(timespec="seconds"),
        "mode": mode,
        "method": _METHOD,
        "business": {
            "preset": preset_key,
            "label": str(preset_def["label"]),
            "assets": len(asset_lines),
        },
        "preset_assets": preset_assets,
        "power": {
            "active": power_active,
            "outages": outage_count,
            "started_at": started_raw,
            "elapsed_minutes": elapsed_minutes,
            "estimated_restore_at": estimated_restore_at,
        },
        "next_planned": next_planned,
        "outage_clock": outage_clock,
        "assets": asset_lines,
        "risk": risk,
        "actions": actions,
        "timeline": timeline,
        "sources": dict(SOURCES),
        "note": note,
    }
