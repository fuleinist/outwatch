"""RFC 5545 iCalendar builder for planned interruption feeds.

Pure standard-library helpers: text escaping, 75-octet line folding, UTC
formatting, and VEVENT/VCALENDAR assembly. Nothing here touches the network
or the database; callers hand in outage dictionaries produced by the
collection pipeline.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

ICS_PRODID = "-//fuleinist//outwatch//EN"
ICS_UID_DOMAIN = "outwatch.fuleinist.dev"
ASSUMED_WINDOW_HOURS = 4

_CRLF = "\r\n"
_MAX_LINE_BYTES = 75
_CONT_CONTENT_BYTES = _MAX_LINE_BYTES - 1  # continuation line carries one space


def escape_text(value: Any) -> str:
    """Escape a value for use inside an iCalendar TEXT property.

    Backslashes are escaped first so later replacements cannot double-escape,
    then semicolons, commas, and newlines (collapsed to ``\\n`` as two
    characters: a literal backslash followed by ``n``).
    """
    text = str(value)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\\", "\\\\")
    text = text.replace(";", "\\;")
    text = text.replace(",", "\\,")
    text = text.replace("\n", "\\n")
    return text


def fold_line(line: str) -> list[str]:
    """Split one content line into physical lines of at most 75 UTF-8 octets.

    The first physical line carries up to 75 octets; every continuation line
    starts with a single space followed by up to 74 octets of content. A
    multi-byte character is never split across physical lines.
    """
    encoded = line.encode("utf-8")
    if len(encoded) <= _MAX_LINE_BYTES:
        return [line]
    parts: list[str] = []
    offset = 0
    limit = _MAX_LINE_BYTES
    first = True
    while offset < len(encoded):
        cut = min(offset + limit, len(encoded))
        # Back the cut off while it lands inside a multi-byte character
        # (UTF-8 continuation bytes have the pattern 10xxxxxx).
        while cut > offset and cut < len(encoded) and (encoded[cut] & 0xC0) == 0x80:
            cut -= 1
        if cut == offset:
            cut = offset + limit  # pathological: never happen, avoid a loop
        chunk = encoded[offset:cut]
        text = chunk.decode("utf-8")
        if first:
            parts.append(text)
            first = False
            limit = _CONT_CONTENT_BYTES
        else:
            parts.append(" " + text)
        offset += len(chunk)
    return parts


def format_utc(dt: datetime) -> str:
    """Format a datetime as an iCalendar UTC timestamp (``YYYYMMDDTHHMMSSZ``)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _require_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _parse_event_time(value: Any) -> datetime | None:
    """Parse a stored ISO 8601 timestamp; naive values are treated as UTC."""
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _format_offset(offset: timedelta) -> str:
    total_minutes = int(offset.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    total_minutes = abs(total_minutes)
    return f"{sign}{total_minutes // 60:02d}:{total_minutes % 60:02d}"


def _format_local(dt: datetime) -> str:
    offset = dt.utcoffset() or timedelta(0)
    return f"{dt.strftime('%Y-%m-%d %H:%M')} {_format_offset(offset)}"


def _uid_for(outage: dict[str, Any]) -> str:
    network_id = str(outage.get("network_id") or "").strip()
    raw_id = str(outage.get("id") or "").strip()
    if network_id and raw_id.startswith(f"{network_id}:"):
        raw_id = raw_id[len(network_id) + 1 :]
    raw_id = raw_id.replace(":", "-")
    return f"{network_id}-{raw_id}@{ICS_UID_DOMAIN}"


def summary_text(outage: dict[str, Any]) -> str:
    """Build the SUMMARY line text for one outage dictionary."""
    suburbs = [
        str(item).strip()
        for item in (outage.get("suburbs") or [])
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
        for item in (outage.get("postcodes") or [])
        if str(item).strip()
    ]
    if postcodes:
        return f"Planned power interruption - {', '.join(postcodes)}"
    return "Planned power interruption - your area"


def build_event(
    outage: dict[str, Any], *, now: datetime, state: str = ""
) -> str | None:
    """Build one VEVENT block for a planned outage.

    Returns ``None`` when the outage is not a planned record, has no usable
    start time, or has already started. The end time falls back to a four
    hour window when the feed published a start only.
    """
    if outage.get("kind") != "planned":
        return None
    ref_now = _require_aware(now)
    start = _parse_event_time(outage.get("started_at"))
    if start is None or start < ref_now:
        return None

    end = _parse_event_time(outage.get("estimated_restore_at"))
    assumed_end = False
    if end is None or end <= start:
        end = start + timedelta(hours=ASSUMED_WINDOW_HOURS)
        assumed_end = True

    suburbs = [
        str(item).strip()
        for item in (outage.get("suburbs") or [])
        if str(item).strip()
    ]

    description_parts = []
    network_name = str(outage.get("network_name") or "").strip()
    if network_name:
        description_parts.append(f"Network: {network_name}")
    description_parts.append(
        f"Window: {_format_local(start)} to {_format_local(end)}"
    )
    customers = outage.get("customers_affected")
    if isinstance(customers, int) and not isinstance(customers, bool):
        description_parts.append(f"Customers affected: {customers}")
    status = outage.get("status")
    if isinstance(status, str) and status.strip():
        description_parts.append(f"Status: {status.strip()}")
    if suburbs:
        description_parts.append(f"Suburbs: {', '.join(suburbs)}")
    if assumed_end:
        description_parts.append(
            "End time assumed: the feed published a start only."
        )
    source_url = str(outage.get("source_url") or "").strip()
    if source_url:
        description_parts.append(f"Source: {source_url}")
    description_parts.append("Data: outwatch, public network outage feeds.")
    description = "\n".join(description_parts)

    location = ""
    if suburbs:
        location = ", ".join(suburbs)
        state_text = str(state or "").strip()
        if state_text:
            location = f"{location}, {state_text}"

    lines = [
        "BEGIN:VEVENT",
        f"DTSTAMP:{format_utc(ref_now)}",
        f"DTSTART:{format_utc(start)}",
        f"DTEND:{format_utc(end)}",
        f"UID:{_uid_for(outage)}",
        f"SUMMARY:{escape_text(summary_text(outage))}",
        f"DESCRIPTION:{escape_text(description)}",
    ]
    if location:
        lines.append(f"LOCATION:{escape_text(location)}")
    lines.extend(
        [
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            "DESCRIPTION:Power interruption in 48 hours",
            "TRIGGER:-P2D",
            "END:VALARM",
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            "DESCRIPTION:Power interruption in 1 hour",
            "TRIGGER:-PT1H",
            "END:VALARM",
            "END:VEVENT",
        ]
    )
    return _CRLF.join(lines)


def build_calendar(
    *,
    outages: list[dict[str, Any]],
    calendar_name: str,
    now: datetime,
    note: str = "",
    postcode: str | None = None,
    state: str = "",
) -> dict[str, Any]:
    """Assemble a complete RFC 5545 calendar feed.

    Returns a dictionary with ``body`` (the full CRLF-joined, folded feed
    ending with ``END:VCALENDAR\\r\\n``), ``calendar_name``, ``event_count``,
    and ``filename``. The input outage list is never mutated.
    """
    ref_now = _require_aware(now)
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{ICS_PRODID}",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{escape_text(calendar_name)}",
    ]
    note_text = str(note or "").strip()
    if note_text:
        lines.append(f"X-WR-CALDESC:{escape_text(note_text)}")

    event_count = 0
    for outage in outages:
        block = build_event(outage, now=ref_now, state=state)
        if block is None:
            continue
        lines.extend(block.split(_CRLF))
        event_count += 1

    lines.append("END:VCALENDAR")

    physical: list[str] = []
    for line in lines:
        physical.extend(fold_line(line))
    body = _CRLF.join(physical) + _CRLF

    if postcode:
        filename = f"outwatch-planned-{postcode}.ics"
    else:
        filename = "outwatch-planned.ics"

    return {
        "body": body,
        "calendar_name": calendar_name,
        "event_count": event_count,
        "filename": filename,
    }