"""Pure connectivity impact assessment during a power outage (towerdown).

Evaluates fixed-line nbn availability from premises power rules and mobile
tower availability from published battery holdover ranges. All functions are
pure: callers supply outage records and a reference timestamp, and nothing
here reads the system clock, touches storage, or makes network calls.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

HOLDOVER: dict[str, int] = {
    "mobile_low_minutes": 180,
    "mobile_high_minutes": 720,
    "nbn_battery_minutes": 300,
}

SOURCES: dict[str, str] = {
    "nbn_power": "https://www.nbnco.com.au/learn/what-happens-in-a-power-blackout",
    "nbn_battery": (
        "https://www.nbnco.com.au/learn/network-technology/"
        "fibre-to-the-premises-explained-fttp/battery-back-up-information"
    ),
    "nbn_guide": (
        "https://www.nbnco.com.au/content/dam/nbnco/documents/"
        "nbn-fibre-user-guide.pdf"
    ),
    "mobile_battery": (
        "https://www.telstra.com.au/exchange/"
        "-mobile-networks-explained--why-your-mobile-signal-and-coverage-"
    ),
    "mobile_hardening": (
        "https://www.infrastructure.gov.au/media-communications/phone/"
        "mobile-network-hardening-program"
    ),
}

_METHOD = (
    "Fixed line follows premises power. Mobile is an estimate from published "
    "tower battery figures."
)
_HANDSET_NOTE = (
    "Your phone needs its own charge. A power cut also stops the charger."
)


def _aware(dt: datetime) -> datetime:
    """Return dt with UTC attached if it is timezone-naive."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _parse_iso(value: Any) -> datetime | None:
    """Parse an ISO 8601 timestamp with an explicit offset, else None."""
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


def _assess_fixed_line(
    *,
    power_active: bool,
    elapsed_minutes: int | None,
    has_battery_backup: bool,
) -> dict[str, Any]:
    """Evaluate fixed-line nbn state per SPEC section 16.3."""
    nbn_holdover = HOLDOVER["nbn_battery_minutes"]
    holdover_minutes = nbn_holdover if has_battery_backup else None
    source = SOURCES["nbn_battery"] if has_battery_backup else SOURCES["nbn_power"]

    if not power_active:
        state = "up"
        label = "Your power is on, so your nbn service is on."
        remaining_minutes: int | None = None
    elif elapsed_minutes is None:
        state = "unknown"
        label = "The start time is missing, so the nbn state is unknown."
        remaining_minutes = None
    elif not has_battery_backup:
        state = "down"
        label = "Your nbn service is off while the power is off."
        remaining_minutes = None
    elif elapsed_minutes < nbn_holdover:
        remaining_minutes = max(0, nbn_holdover - elapsed_minutes)
        state = "running_on_battery"
        label = f"Your nbn battery has about {remaining_minutes} minutes left."
    else:
        remaining_minutes = 0
        state = "battery_flat"
        label = "Your nbn battery is likely flat by now."

    return {
        "service": "nbn",
        "state": state,
        "label": label,
        "remaining_minutes": remaining_minutes,
        "holdover_minutes": holdover_minutes,
        "source": source,
    }


def _assess_mobile(
    *,
    power_active: bool,
    elapsed_minutes: int | None,
) -> dict[str, Any]:
    """Evaluate mobile tower backup state per SPEC section 16.4."""
    low = HOLDOVER["mobile_low_minutes"]
    high = HOLDOVER["mobile_high_minutes"]

    if not power_active:
        state = "up"
        label = "Your power is on, so the mobile network is not affected by a power cut."
        rem_low: int | None = None
        rem_high: int | None = None
    elif elapsed_minutes is None:
        state = "unknown"
        label = "The start time is missing, so the mobile state is unknown."
        rem_low = None
        rem_high = None
    else:
        rem_low = max(0, low - elapsed_minutes)
        rem_high = max(0, high - elapsed_minutes)
        if elapsed_minutes < low:
            state = "likely_up"
            label = "Mobile towers near you usually hold about 3 to 12 hours."
        elif elapsed_minutes <= high:
            state = "degraded"
            label = "Tower backup is part used. Coverage may drop."
        else:
            state = "at_risk"
            label = "Tower batteries are likely flat. Expect no coverage."

    return {
        "state": state,
        "label": label,
        "elapsed_minutes": elapsed_minutes,
        "holdover_low_minutes": low,
        "holdover_high_minutes": high,
        "remaining_low_minutes": rem_low,
        "remaining_high_minutes": rem_high,
        "note": _HANDSET_NOTE,
        "sources": [SOURCES["mobile_battery"], SOURCES["mobile_hardening"]],
    }


def _build_actions(
    *,
    power_active: bool,
    elapsed_minutes: int | None,
    fixed_state: str,
    mobile_state: str,
) -> list[dict[str, Any]]:
    """Build priority-sorted household actions per SPEC section 16.5."""
    if not power_active:
        return []
    if elapsed_minutes is None:
        return [
            {
                "priority": 1,
                "text": (
                    "Check the outage start time on your network map, "
                    "then run this again."
                ),
            }
        ]
    actions: list[dict[str, Any]] = []
    if fixed_state == "down":
        actions.append(
            {
                "priority": 1,
                "text": "Your internet is already off. Use mobile data.",
            }
        )
    if mobile_state in {"degraded", "at_risk"}:
        actions.append(
            {
                "priority": 2,
                "text": "Charge your phone now. Tower backup is finite.",
            }
        )
    if fixed_state in {"down", "battery_flat"}:
        actions.append(
            {
                "priority": 3,
                "text": (
                    "A landline over nbn will not work. Use a mobile for 000."
                ),
            }
        )
    if mobile_state == "at_risk":
        actions.append(
            {
                "priority": 4,
                "text": (
                    "If you need coverage, move towards a town or a major road."
                ),
            }
        )
    actions.sort(key=lambda item: item["priority"])
    return actions


def _build_note(
    *,
    postcode: str,
    power_active: bool,
    outage_count: int,
    elapsed_minutes: int | None,
    fixed_state: str,
    mobile_state: str,
) -> str:
    """Return one plain sentence naming the postcode and the reason for the state."""
    if not power_active:
        return f"Postcode {postcode} has no active unplanned power outage on record."
    plural = "" if outage_count == 1 else "s"
    if elapsed_minutes is None:
        return (
            f"Postcode {postcode} has {outage_count} active unplanned outage{plural}, "
            "but the start time is missing so connectivity state is unknown."
        )
    return (
        f"Postcode {postcode} has {outage_count} active unplanned outage{plural} "
        f"({elapsed_minutes} minutes elapsed), leaving nbn {fixed_state} and "
        f"mobile {mobile_state}."
    )


def assess_connectivity(
    *,
    postcode: str,
    state: str,
    outages: list[dict[str, Any]],
    now: datetime,
    has_battery_backup: bool = False,
) -> dict[str, Any]:
    """Assess fixed-line nbn and mobile connectivity for a postcode during an outage.

    Pure function: never reads the system clock, touches storage, or mutates inputs.
    """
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
        estimated_restore_at = _earliest_non_empty(unplanned, "estimated_restore_at")
        if started_dt is not None:
            delta_seconds = (ref_now - started_dt).total_seconds()
            elapsed_minutes = max(0, int(delta_seconds // 60))

    fixed_line = _assess_fixed_line(
        power_active=power_active,
        elapsed_minutes=elapsed_minutes,
        has_battery_backup=bool(has_battery_backup),
    )
    mobile = _assess_mobile(
        power_active=power_active,
        elapsed_minutes=elapsed_minutes,
    )
    actions = _build_actions(
        power_active=power_active,
        elapsed_minutes=elapsed_minutes,
        fixed_state=fixed_line["state"],
        mobile_state=mobile["state"],
    )
    note = _build_note(
        postcode=postcode,
        power_active=power_active,
        outage_count=outage_count,
        elapsed_minutes=elapsed_minutes,
        fixed_state=fixed_line["state"],
        mobile_state=mobile["state"],
    )

    return {
        "postcode": postcode,
        "state": state,
        "generated_at": ref_now.isoformat(timespec="seconds"),
        "method": _METHOD,
        "power": {
            "active": power_active,
            "outages": outage_count,
            "started_at": started_raw,
            "estimated_restore_at": estimated_restore_at,
            "elapsed_minutes": elapsed_minutes,
        },
        "fixed_line": fixed_line,
        "mobile": mobile,
        "actions": actions,
        "sources": dict(SOURCES),
        "note": note,
    }
