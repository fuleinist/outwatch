"""Standard-library ThreadingHTTPServer exposing the outwatch JSON API and static UI."""

from __future__ import annotations

import copy
import json
import mimetypes
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from outwatch import __version__, ics
from outwatch.connectivity import assess_connectivity
from outwatch.continuity import PRESETS, assess_continuity, parse_stock
from outwatch.estimate import build_summary, estimate_for_outage
from outwatch.history import (
    DEFAULT_HISTORY_DAYS,
    parse_history_days,
    suburb_history,
)
from outwatch.networks import collected_networks, get_network, list_networks
from outwatch.normalize import ensure_aware, to_iso
from outwatch.postcodes import is_valid_postcode, resolve_postcode
from outwatch.store import OutageStore

DEFAULT_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

_STATE_PRIORITY = {
    "unavailable": 4,
    "stale": 3,
    "delayed": 2,
    "live": 1,
}


@dataclass
class ServerContext:
    """Shared dependencies injected into HTTP request handlers."""

    store: OutageStore
    static_dir: Path = DEFAULT_STATIC_DIR
    fixtures_mode: bool = False
    now_fn: Callable[[], datetime] = lambda: datetime.now(timezone.utc)

    def is_sample_data(self) -> bool:
        """Return True when serving fixture/sample data."""
        if self.fixtures_mode:
            return True
        latest = self.store.read_latest_json()
        return bool(latest and latest.get("sample_data"))


def _sort_outages(
    outages: list[dict[str, Any]], postcode: str | None = None
) -> list[dict[str, Any]]:
    def key(rec: dict[str, Any]) -> tuple[int, int, int, str]:
        pc_match = 0 if (postcode and postcode in (rec.get("postcodes") or [])) else 1
        kind_rank = 0 if rec.get("kind") == "unplanned" else 1
        customers = rec.get("customers_affected")
        cust_rank = -(customers if isinstance(customers, int) else -1)
        started = str(rec.get("started_at") or "")
        return (pc_match, kind_rank, cust_rank, started)

    return sorted(outages, key=key)


def _network_estimates(ctx: ServerContext) -> dict[str, dict[str, Any]]:
    """Return estimate summaries for networks that have SQLite history samples."""
    summaries: dict[str, dict[str, Any]] = {}
    for net in collected_networks():
        samples = ctx.store.history_samples(net.id)
        if samples:
            summaries[net.id] = build_summary(samples)
    return summaries


def _attach_estimates(
    outages: list[dict[str, Any]], summaries: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Return outage dicts carrying an "estimate" field without mutating inputs.

    Networks with SQLite history samples get a freshly computed estimate;
    otherwise the estimate embedded in the stored payload is kept, defaulting
    to None. Planned outages always end up with None.
    """
    decorated: list[dict[str, Any]] = []
    for rec in outages:
        item = copy.deepcopy(rec)
        summary = summaries.get(str(item.get("network_id") or ""))
        if summary is not None:
            item["estimate"] = estimate_for_outage(item, summary)
        else:
            item.setdefault("estimate", None)
        decorated.append(item)
    return decorated


def build_health_payload(ctx: ServerContext) -> dict[str, Any]:
    """Build JSON response for GET /api/health."""
    now = ensure_aware(ctx.now_fn())
    return {
        "ok": True,
        "version": __version__,
        "now": to_iso(now),
        "sample_data": ctx.is_sample_data(),
    }


def build_coverage_payload(ctx: ServerContext) -> dict[str, Any]:
    """Build JSON response for GET /api/coverage."""
    now = ensure_aware(ctx.now_fn())
    items: list[dict[str, Any]] = []
    for net in list_networks():
        if net.collected:
            st = ctx.store.get_network_state(net.id, now)
            items.append(
                {
                    "id": net.id,
                    "name": net.name,
                    "states": list(net.states),
                    "collected": True,
                    "status": st["state"],
                    "fetched_at": st["fetched_at"],
                    "age_seconds": st["age_seconds"],
                    "record_count": st["record_count"],
                    "source_url": net.source_url,
                    "note": net.note,
                    "error": st["error"],
                }
            )
        else:
            items.append(
                {
                    "id": net.id,
                    "name": net.name,
                    "states": list(net.states),
                    "collected": False,
                    "status": net.default_status,
                    "fetched_at": None,
                    "age_seconds": None,
                    "record_count": 0,
                    "source_url": net.source_url,
                    "note": net.note,
                    "error": None,
                }
            )
    return {
        "networks": items,
        "now": to_iso(now),
        "sample_data": ctx.is_sample_data(),
    }


def build_lookup_payload(ctx: ServerContext, postcode: str) -> dict[str, Any]:
    """Build JSON response for GET /api/lookup?postcode=XXXX."""
    now = ensure_aware(ctx.now_fn())
    res = resolve_postcode(postcode, ctx.store)
    net_entries: list[dict[str, Any]] = []
    collected_states: list[dict[str, Any]] = []

    ambiguous_unindexed = len(res.network_ids) > 1 and any(
        (n := get_network(nid)) is not None and not n.collected
        for nid in res.network_ids
    )

    for nid in res.network_ids:
        net = get_network(nid)
        if net is None:
            continue
        if net.collected:
            st = ctx.store.get_network_state(net.id, now)
            net_entries.append(
                {
                    "id": net.id,
                    "name": net.name,
                    "collected": True,
                    "status": st["state"],
                    "fetched_at": st["fetched_at"],
                    "age_seconds": st["age_seconds"],
                    "error": st["error"],
                }
            )
            if not ambiguous_unindexed:
                collected_states.append(st)
        else:
            net_entries.append(
                {
                    "id": net.id,
                    "name": net.name,
                    "collected": False,
                    "status": net.default_status,
                    "fetched_at": None,
                    "age_seconds": None,
                    "error": None,
                }
            )

    outages: list[dict[str, Any]] = []
    fetched_at: str | None = None
    age_seconds: int | None = None
    error: str | None = None

    if res.state == "unknown" or not net_entries:
        overall_status = "unknown"
    elif not collected_states:
        overall_status = "not_covered"
    else:
        for st in collected_states:
            outages.extend(st["outages"])
        outages = _sort_outages(outages, postcode=postcode)
        outages = _attach_estimates(outages, _network_estimates(ctx))
        worst = max(
            collected_states,
            key=lambda s: _STATE_PRIORITY.get(s["state"], 0),
        )
        overall_status = worst["state"]
        fetched_at = worst["fetched_at"]
        age_seconds = worst["age_seconds"]
        error = worst["error"]

    return {
        "postcode": postcode,
        "state": res.state,
        "status": overall_status,
        "suburbs": res.suburbs,
        "networks": net_entries,
        "outages": outages,
        "fetched_at": fetched_at,
        "age_seconds": age_seconds,
        "error": error,
        "warnings": res.warnings,
        "sample_data": ctx.is_sample_data(),
    }


def build_outages_payload(ctx: ServerContext, network_id: str) -> dict[str, Any]:
    """Build JSON response for GET /api/outages?network=ID."""
    net = get_network(network_id)
    if net is None:
        raise KeyError(network_id)
    now = ensure_aware(ctx.now_fn())
    if not net.collected:
        return {
            "network": net.id,
            "network_name": net.name,
            "state": net.default_status,
            "fetched_at": None,
            "age_seconds": None,
            "error": None,
            "outages": [],
            "sample_data": ctx.is_sample_data(),
        }
    st = ctx.store.get_network_state(net.id, now)
    return {
        "network": net.id,
        "network_name": net.name,
        "state": st["state"],
        "fetched_at": st["fetched_at"],
        "age_seconds": st["age_seconds"],
        "error": st["error"],
        "outages": _attach_estimates(
            _sort_outages(st["outages"]), _network_estimates(ctx)
        ),
        "sample_data": ctx.is_sample_data(),
    }


def build_estimates_payload(ctx: ServerContext, network_id: str) -> dict[str, Any]:
    """Build JSON response for GET /api/estimates?network=ID.

    Raises KeyError for unknown networks so the handler can answer 400.
    """
    net = get_network(network_id)
    if net is None:
        raise KeyError(network_id)
    now = ensure_aware(ctx.now_fn())
    if not net.collected:
        return {
            "network": net.id,
            "network_name": net.name,
            "summary": None,
            "message": "This network is not collected.",
            "sample_data": ctx.is_sample_data(),
        }
    samples = ctx.store.history_samples(net.id)
    if samples:
        summary = build_summary(samples)
    else:
        latest = ctx.store.read_latest_json()
        entry = (latest or {}).get("networks", {}).get(net.id) or {}
        embedded = entry.get("estimates")
        summary = (
            embedded if isinstance(embedded, dict) else build_summary([])
        )
    return {
        "network": net.id,
        "network_name": net.name,
        "generated_at": to_iso(now),
        "summary": summary,
        "method": (
            "Median and 80% range from completed unplanned outage records. "
            "Small samples are labelled."
        ),
        "sample_data": ctx.is_sample_data(),
    }


def build_history_payload(
    ctx: ServerContext,
    postcode: str,
    suburb: str | None = None,
    days: int | str | None = DEFAULT_HISTORY_DAYS,
    network_id: str | None = None,
) -> dict[str, Any]:
    """Build JSON response for GET /api/history.

    Raises ValueError for an invalid postcode or days value, and KeyError for
    an unknown network id so the HTTP handler can answer 400.
    """
    cleaned_pc = str(postcode or "").strip()
    if not is_valid_postcode(cleaned_pc):
        raise ValueError("Postcode must be exactly four digits (e.g. 3082).")

    window_days = parse_history_days(days)

    cleaned_net = str(network_id or "").strip().lower() or None
    explicit_net = None
    if cleaned_net is not None:
        explicit_net = get_network(cleaned_net)
        if explicit_net is None:
            raise KeyError(cleaned_net)

    now = ensure_aware(ctx.now_fn())
    res = resolve_postcode(cleaned_pc, ctx.store)

    if explicit_net is not None:
        target_nets = [explicit_net]
    else:
        target_nets = [
            net
            for nid in res.network_ids
            if (net := get_network(nid)) is not None
        ]

    networks_payload = [
        {"id": net.id, "name": net.name, "collected": net.collected}
        for net in target_nets
    ]
    collected_target_nets = [net for net in target_nets if net.collected]

    requested_suburb = str(suburb or "").strip()
    if requested_suburb:
        chosen_suburb = requested_suburb
    elif res.suburbs:
        chosen_suburb = res.suburbs[0]
    else:
        chosen_suburb = ""

    note_override: str | None = None
    if explicit_net is not None and not explicit_net.collected:
        history = suburb_history(
            [], suburb=chosen_suburb, days=window_days, now=now
        )
        note_override = (
            f"{explicit_net.name} is not collected, so no outage history "
            f"is on record."
        )
    elif not collected_target_nets:
        history = suburb_history(
            [], suburb=chosen_suburb, days=window_days, now=now
        )
        if target_nets:
            names = ", ".join(net.name for net in target_nets)
            note_override = (
                f"Postcode {cleaned_pc} is on {names} (not collected), "
                f"so no outage history is on record."
            )
        else:
            note_override = (
                f"Postcode {cleaned_pc} has no known network or suburb "
                f"mapping, so no outage history is on record."
            )
    elif not chosen_suburb:
        history = suburb_history([], suburb="", days=window_days, now=now)
        note_override = (
            f"No suburb mapping is on record for postcode {cleaned_pc}; "
            f"pass a suburb name to query history."
        )
    else:
        samples: list[dict[str, Any]] = []
        for net in collected_target_nets:
            samples.extend(ctx.store.history_samples(net.id))
        history = suburb_history(
            samples,
            suburb=chosen_suburb,
            days=window_days,
            now=now,
        )

    return {
        "postcode": cleaned_pc,
        "suburb": history["suburb"],
        "networks": networks_payload,
        "window_days": history["window_days"],
        "since": history["since"],
        "generated_at": history["generated_at"],
        "sample_data": ctx.is_sample_data(),
        "confidence": history["confidence"],
        "confidence_label": history["confidence_label"],
        "totals": history["totals"],
        "by_cause": history["by_cause"],
        "by_month": history["by_month"],
        "recent": history["recent"],
        "excluded_unparsed": history["excluded_unparsed"],
        "excluded_duration": history["excluded_duration"],
        "note": note_override if note_override is not None else history["note"],
    }


def build_connectivity_payload(
    ctx: ServerContext,
    postcode: str,
    has_battery_backup: bool = False,
) -> dict[str, Any]:
    """Build JSON response for GET /api/connectivity.

    Raises ValueError for an invalid postcode so the handler can answer 400.
    """
    cleaned_pc = str(postcode or "").strip()
    if not is_valid_postcode(cleaned_pc):
        raise ValueError("Invalid postcode")

    now = ensure_aware(ctx.now_fn())
    lookup = build_lookup_payload(ctx, cleaned_pc)

    if lookup["status"] in {"not_covered", "unknown"}:
        assessed = assess_connectivity(
            postcode=cleaned_pc,
            state=lookup["state"],
            outages=[],
            now=now,
            has_battery_backup=has_battery_backup,
        )
        if lookup["networks"]:
            names = ", ".join(str(net["name"]) for net in lookup["networks"])
            reason = f"{names} is not collected"
            note = (
                f"Postcode {cleaned_pc} is on {names} (not collected), "
                "so power and connectivity states are unknown."
            )
        else:
            reason = f"Postcode {cleaned_pc} has no known network mapping"
            note = (
                f"Postcode {cleaned_pc} is outside known Australian network "
                "ranges, so power and connectivity states are unknown."
            )
        assessed["fixed_line"]["state"] = "unknown"
        assessed["fixed_line"]["label"] = f"{reason}, so the nbn state is unknown."
        assessed["mobile"]["state"] = "unknown"
        assessed["mobile"]["label"] = f"{reason}, so the mobile state is unknown."
        assessed["note"] = note
    else:
        assessed = assess_connectivity(
            postcode=cleaned_pc,
            state=lookup["state"],
            outages=lookup["outages"],
            now=now,
            has_battery_backup=has_battery_backup,
        )

    return {
        "postcode": assessed["postcode"],
        "state": assessed["state"],
        "generated_at": assessed["generated_at"],
        "sample_data": ctx.is_sample_data(),
        "method": assessed["method"],
        "power": assessed["power"],
        "fixed_line": assessed["fixed_line"],
        "mobile": assessed["mobile"],
        "actions": assessed["actions"],
        "sources": assessed["sources"],
        "note": assessed["note"],
    }


def build_continuity_payload(
    ctx: ServerContext,
    postcode: str,
    preset: str = "generic",
    stock: str | None = None,
) -> dict[str, Any]:
    """Build JSON response for GET /api/continuity.

    Raises ValueError for an invalid postcode, unknown preset, or malformed
    stock entry so the handler can answer 400.
    """
    cleaned_pc = str(postcode or "").strip()
    if not is_valid_postcode(cleaned_pc):
        raise ValueError("Invalid postcode")

    cleaned_preset = str(preset or "").strip() or "generic"
    parsed_stock = parse_stock(stock)

    now = ensure_aware(ctx.now_fn())
    lookup = build_lookup_payload(ctx, cleaned_pc)
    planned_payload = planned_outages_for_postcode(ctx, cleaned_pc)
    history_payload = build_history_payload(ctx, cleaned_pc, days=365)

    if lookup["status"] in {"not_covered", "unknown"}:
        assessed = assess_continuity(
            postcode=cleaned_pc,
            state=lookup["state"],
            preset=cleaned_preset,
            stock=parsed_stock,
            outages=[],
            planned=[],
            history_totals=None,
            now=now,
        )
        if lookup["networks"]:
            names = ", ".join(str(net["name"]) for net in lookup["networks"])
            assessed["note"] = (
                f"Postcode {cleaned_pc} is on {names} (not collected), "
                "so outage status and history are unknown."
            )
        else:
            assessed["note"] = (
                f"Postcode {cleaned_pc} is outside known Australian network "
                "ranges, so outage status and history are unknown."
            )
    else:
        totals = history_payload["totals"]
        history_totals = {
            "median_minutes": totals["median_minutes"],
            "p90_minutes": totals["p90_minutes"],
            "confidence": history_payload["confidence"],
            "confidence_label": history_payload["confidence_label"],
            "window_days": history_payload["window_days"],
        }
        assessed = assess_continuity(
            postcode=cleaned_pc,
            state=lookup["state"],
            preset=cleaned_preset,
            stock=parsed_stock,
            outages=lookup["outages"],
            planned=planned_payload["outages"],
            history_totals=history_totals,
            now=now,
        )

    return {
        "postcode": assessed["postcode"],
        "state": assessed["state"],
        "generated_at": assessed["generated_at"],
        "sample_data": ctx.is_sample_data(),
        "mode": assessed["mode"],
        "method": assessed["method"],
        "business": assessed["business"],
        "preset_assets": assessed["preset_assets"],
        "power": assessed["power"],
        "next_planned": assessed["next_planned"],
        "outage_clock": assessed["outage_clock"],
        "assets": assessed["assets"],
        "risk": assessed["risk"],
        "actions": assessed["actions"],
        "timeline": assessed["timeline"],
        "sources": assessed["sources"],
        "note": assessed["note"],
    }


def _parse_started_at(rec: dict[str, Any]) -> datetime | None:
    """Parse a stored outage start timestamp; naive values are treated as UTC."""
    raw = rec.get("started_at")
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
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


def planned_outages_for_postcode(
    ctx: ServerContext, postcode: str
) -> dict[str, Any]:
    """Return planned interruptions matching a postcode, for watch and calendar.

    A planned record enters the list only when it matches the postcode:
    its postcodes contain the postcode, or it publishes no postcodes and
    one of its suburbs equals one of the postcode's resolved suburbs under
    casefold(). The lookup list may show the whole network; this never does.
    """
    lookup = build_lookup_payload(ctx, postcode)
    ref_now = ensure_aware(ctx.now_fn())
    resolved_suburbs = {
        str(item).strip().casefold()
        for item in lookup["suburbs"]
        if str(item).strip()
    }
    keyed: list[tuple[datetime, dict[str, Any]]] = []
    geo_missing: list[str] = []
    unaddressable: list[str] = []
    for rec in lookup["outages"]:
        if rec.get("kind") != "planned":
            continue
        rec_postcodes = [
            str(item).strip() for item in (rec.get("postcodes") or [])
        ]
        rec_suburbs = [
            str(item).strip().casefold()
            for item in (rec.get("suburbs") or [])
            if str(item).strip()
        ]
        if postcode in rec_postcodes:
            matches = True
        elif not rec_postcodes:
            matches = bool(resolved_suburbs & set(rec_suburbs))
        else:
            matches = False
        if not matches:
            network_name = str(rec.get("network_name") or "")
            if not rec_postcodes and not rec_suburbs:
                geo_missing.append(network_name)
            elif not rec_postcodes and not resolved_suburbs:
                unaddressable.append(network_name)
            continue
        start = _parse_started_at(rec)
        if start is None or start < ref_now:
            continue
        keyed.append((start, rec))
    keyed.sort(key=lambda item: item[0])
    planned = [rec for _start, rec in keyed]

    checkable = any(bool(n.get("collected")) for n in lookup["networks"])
    if planned:
        note = ""
    elif geo_missing:
        names = ", ".join(
            sorted({name for name in geo_missing if name.strip()})
        )
        note = (
            f"{names} does not publish a suburb or postcode per outage,"
            " so no planned interruption can be matched to this address."
        )
    elif unaddressable:
        names = ", ".join(sorted({n for n in unaddressable if n.strip()}))
        note = (
            f"{names} publishes a suburb per outage but no postcode,"
            " so no planned interruption can be matched to this address."
        )
    elif not checkable:
        names = ", ".join(
            str(n.get("name"))
            for n in lookup["networks"]
            if not n.get("collected")
        )
        if names:
            note = (
                f"This postcode is on {names},"
                " and outwatch does not collect it yet."
            )
        else:
            note = (
                "This postcode is outside known Australian residential"
                " ranges."
            )
    else:
        note = (
            "No planned interruptions are published for this postcode"
            " in the next 14 days."
        )
    return {
        "postcode": lookup["postcode"],
        "state": lookup["state"],
        "status": lookup["status"],
        "checkable": checkable,
        "suburbs": lookup["suburbs"],
        "networks": lookup["networks"],
        "warnings": lookup["warnings"],
        "outages": planned,
        "note": note,
        "sample_data": lookup["sample_data"],
    }


def _planned_entry(planned: dict[str, Any]) -> dict[str, Any]:
    """Summarise planned outages for a watch listing."""
    items = planned["outages"]
    next_start_at: str | None = None
    next_summary: str | None = None
    if items:
        start = _parse_started_at(items[0])
        next_start_at = to_iso(start) if start is not None else None
        next_summary = ics.summary_text(items[0])
    return {
        "count": len(items),
        "next_start_at": next_start_at,
        "next_summary": next_summary,
    }


def build_watch_list_payload(ctx: ServerContext) -> dict[str, Any]:
    """Return every saved watch plus its current planned-outage summary."""
    now = ensure_aware(ctx.now_fn())
    watches: list[dict[str, Any]] = []
    for watch in ctx.store.list_watches():
        entry = dict(watch)
        entry["planned"] = _planned_entry(
            planned_outages_for_postcode(ctx, watch["postcode"])
        )
        watches.append(entry)
    return {
        "watches": watches,
        "now": to_iso(now),
        "sample_data": ctx.is_sample_data(),
    }


def build_watch_create_payload(
    ctx: ServerContext, payload: dict[str, Any]
) -> dict[str, Any]:
    """Validate a POST /api/watch body and store the new watch."""
    if not isinstance(payload, dict):
        raise ValueError("Body must be a JSON object")
    if "postcode" not in payload:
        raise KeyError("postcode")
    postcode = str(payload.get("postcode") or "").strip()
    label = str(payload.get("label") or "").strip()[:60]
    if not is_valid_postcode(postcode):
        raise ValueError("Postcode must be exactly four digits (e.g. 3082).")
    watch = ctx.store.add_watch(postcode, label)
    result = dict(watch)
    result["planned"] = _planned_entry(
        planned_outages_for_postcode(ctx, postcode)
    )
    return result


def build_calendar_payload(
    ctx: ServerContext,
    postcode: str | None = None,
    watch_id: int | None = None,
) -> dict[str, Any]:
    """Build the iCalendar feed payload for a postcode or saved watch."""
    label = ""
    if postcode is None:
        if watch_id is None:
            raise ValueError("Provide postcode or watch")
        watch = ctx.store.get_watch(int(watch_id))
        if watch is None:
            raise KeyError(str(watch_id))
        postcode = watch["postcode"]
        label = watch["label"]
    postcode = str(postcode).strip()
    if not is_valid_postcode(postcode):
        raise ValueError("Postcode must be exactly four digits (e.g. 3082).")
    now = ensure_aware(ctx.now_fn())
    planned = planned_outages_for_postcode(ctx, postcode)
    name = f"outwatch planned interruptions - {label or postcode}"
    if not planned["checkable"]:
        name = f"{name} (network not collected)"
    result = ics.build_calendar(
        outages=planned["outages"],
        calendar_name=name,
        now=now,
        note=planned["note"],
        postcode=postcode,
        state=planned["state"],
    )
    result["note"] = planned["note"]
    result["postcode"] = postcode
    return result


class OutwatchHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying an Outwatch ServerContext."""

    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        context: ServerContext,
    ) -> None:
        self.context = context
        super().__init__(server_address, OutwatchRequestHandler)


class OutwatchRequestHandler(BaseHTTPRequestHandler):
    """HTTP handler for /api/* JSON endpoints and static assets."""

    server: OutwatchHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        """Silence noisy default stderr logging during tests and normal runs."""
        return

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)
        try:
            if path == "/api/health":
                self._send_json(HTTPStatus.OK, build_health_payload(self.server.context))
                return
            if path == "/api/coverage":
                self._send_json(
                    HTTPStatus.OK, build_coverage_payload(self.server.context)
                )
                return
            if path == "/api/lookup":
                self._handle_lookup(params)
                return
            if path == "/api/outages":
                self._handle_outages(params)
                return
            if path == "/api/estimates":
                self._handle_estimates(params)
                return
            if path == "/api/history":
                self._handle_history(params)
                return
            if path == "/api/connectivity":
                self._handle_connectivity(params)
                return
            if path == "/api/continuity":
                self._handle_continuity(params)
                return
            if path == "/api/snapshots":
                self._handle_snapshots(params)
                return
            if path == "/api/watch":
                self._send_json(
                    HTTPStatus.OK, build_watch_list_payload(self.server.context)
                )
                return
            if path == "/api/calendar":
                self._handle_calendar(params)
                return
            if path.startswith("/api/"):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown API endpoint"})
                return
            self._serve_static(path)
        except Exception as exc:  # pragma: no cover - defensive 500 handler
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": f"Internal server error: {exc}"},
            )

    def _handle_lookup(self, params: dict[str, list[str]]) -> None:
        raw_pc = (params.get("postcode") or [""])[0].strip()
        if not is_valid_postcode(raw_pc):
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "Postcode must be exactly four digits (e.g. 3082)."},
            )
            return
        self._send_json(
            HTTPStatus.OK, build_lookup_payload(self.server.context, raw_pc)
        )

    def _handle_outages(self, params: dict[str, list[str]]) -> None:
        net_id = (params.get("network") or [""])[0].strip().lower()
        if not net_id or get_network(net_id) is None:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": f"Unknown network: {net_id or '(empty)'}"},
            )
            return
        self._send_json(
            HTTPStatus.OK, build_outages_payload(self.server.context, net_id)
        )

    def _handle_estimates(self, params: dict[str, list[str]]) -> None:
        net_id = (params.get("network") or [""])[0].strip().lower()
        if not net_id or get_network(net_id) is None:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": f"Unknown network: {net_id or '(empty)'}"},
            )
            return
        self._send_json(
            HTTPStatus.OK, build_estimates_payload(self.server.context, net_id)
        )

    def _handle_history(self, params: dict[str, list[str]]) -> None:
        raw_pc = (params.get("postcode") or [""])[0].strip()
        raw_suburb = (params.get("suburb") or [""])[0].strip() or None
        raw_days = (params.get("days") or [""])[0].strip() or None
        raw_network = (params.get("network") or [""])[0].strip().lower() or None
        try:
            payload = build_history_payload(
                self.server.context,
                postcode=raw_pc,
                suburb=raw_suburb,
                days=raw_days,
                network_id=raw_network,
            )
        except KeyError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": f"Unknown network: {exc.args[0]}"},
            )
            return
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        self._send_json(HTTPStatus.OK, payload)

    def _handle_connectivity(self, params: dict[str, list[str]]) -> None:
        raw_pc = (params.get("postcode") or [""])[0].strip()
        raw_battery = (params.get("battery") or [""])[0].strip()
        has_battery = raw_battery == "1"
        try:
            payload = build_connectivity_payload(
                self.server.context,
                postcode=raw_pc,
                has_battery_backup=has_battery,
            )
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        self._send_json(HTTPStatus.OK, payload)

    def _handle_continuity(self, params: dict[str, list[str]]) -> None:
        raw_pc = (params.get("postcode") or [""])[0].strip()
        raw_preset = (params.get("preset") or [""])[0].strip()
        raw_stock = (params.get("stock") or [""])[0].strip() or None
        try:
            payload = build_continuity_payload(
                self.server.context,
                postcode=raw_pc,
                preset=raw_preset,
                stock=raw_stock,
            )
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        self._send_json(HTTPStatus.OK, payload)

    def _handle_snapshots(self, params: dict[str, list[str]]) -> None:
        net_id = (params.get("network") or [""])[0].strip().lower()
        if not net_id or get_network(net_id) is None:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": f"Unknown network: {net_id or '(empty)'}"},
            )
            return
        raw_limit = (params.get("limit") or ["10"])[0].strip()
        try:
            limit = int(raw_limit)
        except ValueError:
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"error": "limit must be an integer"}
            )
            return
        if limit < 1 or limit > 100:
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"error": "limit must be between 1 and 100"}
            )
            return
        snaps = self.server.context.store.list_snapshots(net_id, limit=limit)
        self._send_json(HTTPStatus.OK, {"network": net_id, "snapshots": snaps})

    def _handle_calendar(self, params: dict[str, list[str]]) -> None:
        raw_watch = (params.get("watch") or [""])[0].strip()
        raw_pc = (params.get("postcode") or [""])[0].strip()
        if not raw_watch and not raw_pc:
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"error": "Provide postcode or watch"}
            )
            return
        watch_id: int | None = None
        if raw_watch:
            try:
                watch_id = int(raw_watch)
            except ValueError:
                self._send_json(
                    HTTPStatus.BAD_REQUEST, {"error": "watch must be an integer"}
                )
                return
        try:
            result = build_calendar_payload(
                self.server.context, postcode=raw_pc or None, watch_id=watch_id
            )
        except KeyError:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Watch not found"})
            return
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        self._send_calendar(result["body"], result["filename"])

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path != "/api/watch":
            self._send_json(
                HTTPStatus.METHOD_NOT_ALLOWED, {"error": "Method not allowed"}
            )
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw_body = self.rfile.read(length) if length > 0 else b""
            try:
                payload = json.loads(raw_body.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise ValueError("Body must be a JSON object") from None
            result = build_watch_create_payload(self.server.context, payload)
        except sqlite3.IntegrityError:
            self._send_json(
                HTTPStatus.CONFLICT,
                {"error": "That postcode and label are already watched."},
            )
            return
        except KeyError:
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"error": "postcode is required"}
            )
            return
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        except Exception as exc:  # pragma: no cover - defensive 500 handler
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": f"Internal server error: {exc}"},
            )
            return
        self._send_json(HTTPStatus.CREATED, result)

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path != "/api/watch":
            self._send_json(
                HTTPStatus.METHOD_NOT_ALLOWED, {"error": "Method not allowed"}
            )
            return
        params = parse_qs(parsed.query)
        raw_id = (params.get("id") or [""])[0].strip()
        try:
            watch_id = int(raw_id)
        except ValueError:
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"error": "id must be an integer"}
            )
            return
        try:
            deleted = self.server.context.store.delete_watch(watch_id)
        except Exception as exc:  # pragma: no cover - defensive 500 handler
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": f"Internal server error: {exc}"},
            )
            return
        if not deleted:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Watch not found"})
            return
        self._send_json(HTTPStatus.OK, {"deleted": True, "id": watch_id})

    def _send_calendar(self, body: str, filename: str) -> None:
        encoded = body.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/calendar; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header(
            "Content-Disposition", f'attachment; filename="{filename}"'
        )
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)

    def _serve_static(self, url_path: str) -> None:
        rel = "index.html" if url_path in {"", "/"} else url_path.lstrip("/")
        static_root = self.server.context.static_dir.resolve()
        candidate = (static_root / rel).resolve()
        if not candidate.is_relative_to(static_root) or not candidate.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return
        content_type, _ = mimetypes.guess_type(str(candidate))
        if candidate.suffix == ".js":
            content_type = "application/javascript; charset=utf-8"
        elif candidate.suffix == ".css":
            content_type = "text/css; charset=utf-8"
        elif candidate.suffix == ".html":
            content_type = "text/html; charset=utf-8"
        elif content_type is None:
            content_type = "application/octet-stream"

        body = candidate.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        body = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def create_server(
    host: str = "127.0.0.1",
    port: int = 8787,
    context: ServerContext | None = None,
) -> OutwatchHTTPServer:
    """Create a configured OutwatchHTTPServer bound to host:port."""
    ctx = context or ServerContext(store=OutageStore())
    return OutwatchHTTPServer((host, port), ctx)
