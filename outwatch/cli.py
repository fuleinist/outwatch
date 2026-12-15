"""CLI for outwatch collect, serve, history, connectivity, watch, digest, calendar."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from outwatch import __version__
from outwatch.adapters import AusNetAdapter, NetworkAdapter, default_adapters
from outwatch.estimate import format_duration
from outwatch.normalize import ensure_aware, parse_iso_offset_time, to_iso
from outwatch.postcodes import is_valid_postcode
from outwatch.server import (
    ServerContext,
    build_calendar_payload,
    build_connectivity_payload,
    build_continuity_payload,
    build_history_payload,
    create_server,
    planned_outages_for_postcode,
)
from outwatch.store import DEFAULT_DB_PATH, DEFAULT_LATEST_PATH, OutageStore


def _load_fixture_file(fixture_dir: Path, filename: str) -> tuple[bytes, Any]:
    path = fixture_dir / filename
    if not path.is_file():
        raise FileNotFoundError(f"Missing fixture file: {path}")
    raw = path.read_bytes()
    payload = json.loads(raw.decode("utf-8"))
    return raw, payload


def _sync_ausnet_postcodes(
    adapter: AusNetAdapter,
    store: OutageStore,
    fixture_dir: Path | None,
) -> None:
    try:
        if fixture_dir is not None:
            pc_file = fixture_dir / "ausnet_postcodes.json"
            if not pc_file.is_file():
                return
            payload = json.loads(pc_file.read_text(encoding="utf-8"))
        else:
            _raw, payload = adapter.fetch_postcodes()
        rows = adapter.parse_postcodes(payload)
        if rows:
            store.replace_postcodes("VIC", rows)
    except Exception:
        # Postcode index sync is best-effort and must not fail outage collection.
        return


def run_collect(
    store: OutageStore,
    adapters: Sequence[NetworkAdapter] | None = None,
    fixture_dir: Path | None = None,
    now: datetime | None = None,
    stream: Any = None,
) -> int:
    """Run one collection pass across all adapters, writing SQLite and latest.json."""
    out_stream = stream if stream is not None else sys.stdout
    ref_now = ensure_aware(now)
    fetched_iso = to_iso(ref_now) or datetime.now(timezone.utc).isoformat(timespec="seconds")
    active_adapters = list(adapters) if adapters is not None else default_adapters()
    store.init_db()

    successes = 0
    for adapter in active_adapters:
        t0 = time.monotonic()
        try:
            if fixture_dir is not None:
                raw, payload = _load_fixture_file(fixture_dir, adapter.fixture_filename)
            else:
                raw, payload = adapter.fetch()
            digest = hashlib.sha256(raw).hexdigest()
            result = adapter.parse_with_stats(payload, now=ref_now)
            store.record_snapshot(
                network_id=adapter.network_id,
                fetched_at=fetched_iso,
                ok=True,
                outages=result.outages,
                error=None,
                raw_sha256=digest,
            )
            if isinstance(adapter, AusNetAdapter):
                _sync_ausnet_postcodes(adapter, store, fixture_dir)
            history_fn = getattr(adapter, "history_samples", None)
            history_rows = history_fn(payload) if callable(history_fn) else []
            history_n = store.record_history(history_rows)
            closed_n = store.track_episodes(
                adapter.network_id,
                [o.to_dict() for o in result.outages],
                fetched_iso,
            )
            elapsed = time.monotonic() - t0
            unplanned_n = sum(1 for o in result.outages if o.kind == "unplanned")
            planned_n = sum(1 for o in result.outages if o.kind == "planned")
            history_suffix = (
                f" {history_n} history, {closed_n} closed" if history_n > 0 else ""
            )
            print(
                f"{adapter.network_id} ok {len(result.outages)} records "
                f"({unplanned_n} unplanned, {planned_n} planned, "
                f"{result.dropped_count} dropped){history_suffix} {elapsed:.2f}s",
                file=out_stream,
            )
            successes += 1
        except Exception as exc:
            elapsed = time.monotonic() - t0
            reason = str(exc).strip() or exc.__class__.__name__
            store.record_snapshot(
                network_id=adapter.network_id,
                fetched_at=fetched_iso,
                ok=False,
                outages=[],
                error=reason,
                raw_sha256=None,
            )
            print(
                f"{adapter.network_id} ERROR {reason} ({elapsed:.2f}s)",
                file=out_stream,
            )

    store.write_latest_json(now=ref_now, sample_data=fixture_dir is not None)
    return 0 if successes > 0 else 1


def _format_count(count: int) -> str:
    return f"{count} event" if count == 1 else f"{count} events"


def run_calendar(
    store: OutageStore,
    postcode: str,
    out_path: Path | None = None,
    now: datetime | None = None,
) -> int:
    """Write an iCalendar feed for one postcode and report the event count."""
    if not is_valid_postcode(postcode):
        print(
            "Postcode must be exactly four digits (e.g. 3082).",
            file=sys.stderr,
        )
        return 2
    ref_now = ensure_aware(now)
    ctx = ServerContext(store=store, now_fn=lambda: ref_now)
    try:
        result = build_calendar_payload(ctx, postcode=postcode)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    body = result["body"]
    count = result["event_count"]
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w", encoding="utf-8", newline="") as handle:
            handle.write(body)
        print(f"Wrote {_format_count(count)} to {out_path}")
    else:
        print(_format_count(count), file=sys.stderr)
        sys.stdout.write(body)
    return 0


def run_watch_add(store: OutageStore, postcode: str, label: str) -> int:
    """Save a watch on a postcode and print the stored row."""
    if not is_valid_postcode(postcode):
        print(
            "Postcode must be exactly four digits (e.g. 3082).",
            file=sys.stderr,
        )
        return 2
    label = label.strip()
    try:
        watch = store.add_watch(postcode, label)
    except sqlite3.IntegrityError:
        name = f"{postcode} {label}".strip()
        print(f"Already watching {name}.", file=sys.stderr)
        return 1
    name = f"{watch['postcode']} {watch['label']}".strip()
    print(f"Added watch {watch['id']}: {name}")
    return 0


def run_watch_list(store: OutageStore) -> int:
    """Print one line per saved watch."""
    watches = store.list_watches()
    if not watches:
        print("No watches yet.")
        return 0
    for watch in watches:
        name = f"{watch['postcode']} {watch['label']}".strip()
        checked = watch["last_checked_at"] or "never"
        print(
            f"{watch['id']}: {name} | last checked {checked}"
            f" | {watch['last_event_count']} events"
        )
    return 0


def run_watch_remove(store: OutageStore, watch_id: int) -> int:
    """Delete a saved watch by id."""
    if store.delete_watch(watch_id):
        print(f"Removed watch {watch_id}.")
        return 0
    print(f"No watch with id {watch_id}.", file=sys.stderr)
    return 1


def _digest_line(watch: dict[str, Any], planned: dict[str, Any]) -> str:
    """Build the one-line digest entry for a saved watch."""
    label = str(watch.get("label") or "").strip()
    name = f"{watch['postcode']} {label}".strip()
    items = planned.get("outages") or []
    previous = int(watch.get("last_event_count") or 0)
    new_count = max(0, len(items) - previous)
    if not items:
        return (
            f"{name}: no planned interruptions in the next 14 days,"
            f" {new_count} new since last check"
        )
    first = items[0]
    start = str(first.get("started_at") or "unknown start")
    suburbs = [
        str(item).strip()
        for item in (first.get("suburbs") or [])
        if str(item).strip()
    ]
    where = suburbs[0] if suburbs else "your area"
    count = len(items)
    plural = "s" if count != 1 else ""
    return (
        f"{name}: {count} planned interruption{plural},"
        f" next {start} in {where}, {new_count} new since last check"
    )


def run_digest(
    store: OutageStore,
    out_path: Path | None = None,
    now: datetime | None = None,
) -> int:
    """Print one digest line per watch and refresh its check stamps."""
    watches = store.list_watches()
    if not watches:
        print(
            "No watches yet. Add one with:"
            " py -3 -m outwatch watch add --postcode 3666 [--label Home]",
            file=sys.stderr,
        )
        return 1
    ref_now = ensure_aware(now)
    ctx = ServerContext(store=store, now_fn=lambda: ref_now)
    lines: list[str] = []
    for watch in watches:
        planned = planned_outages_for_postcode(ctx, watch["postcode"])
        lines.append(_digest_line(watch, planned))
        store.record_watch_check(
            watch["id"], len(planned["outages"]), now=ref_now
        )
    text = "\n".join(lines) + "\n"
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        print(f"Wrote digest for {len(watches)} watches to {out_path}")
    else:
        sys.stdout.write(text)
    return 0


def run_history(
    store: OutageStore,
    postcode: str,
    suburb: str | None = None,
    days: int | str | None = None,
    as_json: bool = False,
    *,
    now: datetime | None = None,
    stream: Any = None,
) -> int:
    """Print completed outage history for one suburb as plain text or JSON."""
    out_stream = stream if stream is not None else sys.stdout
    cleaned_pc = str(postcode or "").strip()
    if not is_valid_postcode(cleaned_pc):
        print(
            "Postcode must be exactly four digits (e.g. 3082).",
            file=sys.stderr,
        )
        return 1

    ref_now = ensure_aware(now)
    ctx = ServerContext(store=store, now_fn=lambda: ref_now)
    try:
        payload = build_history_payload(
            ctx,
            postcode=cleaned_pc,
            suburb=suburb,
            days=days,
            network_id=None,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if not payload["suburb"]:
        print(payload["note"], file=sys.stderr)
        return 1

    if as_json:
        print(
            json.dumps(payload, indent=2, ensure_ascii=False),
            file=out_stream,
        )
        return 0

    totals = payload["totals"]
    since_date = str(payload["since"] or "")[:10]
    count = int(totals["outages"])
    median_text = totals["median_label"] or "Not enough data"
    if totals["p10_minutes"] is not None and totals["p90_minutes"] is not None:
        range_text = (
            f"{format_duration(totals['p10_minutes'])} to "
            f"{format_duration(totals['p90_minutes'])}"
        )
    else:
        range_text = "Not enough data"
    longest_text = (
        format_duration(totals["longest_minutes"])
        if totals["longest_minutes"] is not None
        else "None"
    )

    lines = [
        f"Suburb: {payload['suburb']} ({payload['postcode']})",
        f"Window: last {payload['window_days']} days (since {since_date})",
        f"Completed unplanned outages: {count}",
        f"Confidence: {payload['confidence']} ({payload['confidence_label']})",
        f"Median: {median_text}",
        f"p10 to p90: {range_text}",
        f"Longest: {longest_text}",
    ]
    for row in payload["by_cause"]:
        pct = row["share"] * 100.0
        row_median = row["median_label"] or "Not enough data"
        lines.append(
            f"Cause {row['bucket']}: {row['count']} ({pct:.1f}%), "
            f"median {row_median}"
        )
    if payload.get("note"):
        lines.append(f"Note: {payload['note']}")
    print("\n".join(lines), file=out_stream)
    return 0


def run_connectivity(
    store: OutageStore,
    postcode: str,
    has_battery_backup: bool = False,
    as_json: bool = False,
    *,
    now: datetime | None = None,
    stream: Any = None,
) -> int:
    """Print fixed-line nbn and mobile connectivity assessment as text or JSON."""
    out_stream = stream if stream is not None else sys.stdout
    cleaned_pc = str(postcode or "").strip()
    if not is_valid_postcode(cleaned_pc):
        print("Invalid postcode: must be four digits (e.g. 3082).", file=sys.stderr)
        return 1

    ref_now = ensure_aware(now)
    ctx = ServerContext(store=store, now_fn=lambda: ref_now)
    try:
        payload = build_connectivity_payload(
            ctx,
            postcode=cleaned_pc,
            has_battery_backup=has_battery_backup,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if as_json:
        print(
            json.dumps(payload, indent=2, ensure_ascii=False),
            file=out_stream,
        )
        return 0

    power = payload["power"]
    fixed = payload["fixed_line"]
    mobile = payload["mobile"]
    if power["active"]:
        if power["elapsed_minutes"] is not None:
            power_text = (
                f"out ({power['outages']} active unplanned, "
                f"{power['elapsed_minutes']} min elapsed)"
            )
        else:
            power_text = (
                f"out ({power['outages']} active unplanned, start time unknown)"
            )
    else:
        power_text = "no active unplanned outage"

    rem_low = mobile["remaining_low_minutes"]
    rem_high = mobile["remaining_high_minutes"]
    if rem_low is not None and rem_high is not None:
        range_text = f"{rem_low} to {rem_high} min"
    elif not power["active"]:
        range_text = (
            f"not discharging (tower backup "
            f"{mobile['holdover_low_minutes']} to {mobile['holdover_high_minutes']} min)"
        )
    else:
        range_text = "unknown"

    lines = [
        f"Postcode: {payload['postcode']} ({payload['state']})",
        f"Power: {power_text}",
        f"Fixed line ({fixed['service']}): {fixed['state']} - {fixed['label']}",
        f"Mobile: {mobile['state']} - {mobile['label']}",
        f"Mobile remaining: {range_text}",
    ]
    for action in payload["actions"]:
        lines.append(f"Action {action['priority']}: {action['text']}")
    if payload.get("note"):
        lines.append(f"Note: {payload['note']}")
    print("\n".join(lines), file=out_stream)
    return 0


def run_continuity(
    store: OutageStore,
    postcode: str,
    preset: str = "generic",
    stock: str | None = None,
    as_json: bool = False,
    *,
    now: datetime | None = None,
    stream: Any = None,
) -> int:
    """Print small-business continuity plan as plain text or JSON."""
    out_stream = stream if stream is not None else sys.stdout
    ref_now = ensure_aware(now)
    ctx = ServerContext(store=store, now_fn=lambda: ref_now)
    try:
        payload = build_continuity_payload(
            ctx,
            postcode=postcode,
            preset=preset,
            stock=stock,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if as_json:
        print(
            json.dumps(payload, indent=2, ensure_ascii=False),
            file=out_stream,
        )
        return 0

    mode_labels = {
        "active": "Power is out now",
        "scheduled": "Planned interruption ahead",
        "clear": "No outage on record",
    }
    mode_label = mode_labels.get(payload["mode"], str(payload["mode"]))

    power = payload["power"]
    if power["active"]:
        if power["elapsed_minutes"] is not None:
            elapsed_label = format_duration(power["elapsed_minutes"])
            power_line = (
                f"Power: out for {elapsed_label} "
                f"({power['outages']} active unplanned)"
            )
        else:
            power_line = (
                f"Power: state unknown ({power['outages']} active unplanned)"
            )
    else:
        power_line = "Power: on"

    clock = payload["outage_clock"]
    if clock["median_minutes"] is not None:
        median_label = format_duration(clock["median_minutes"])
        clock_line = (
            f"Typical completed outage here: {median_label}, "
            f"{clock['confidence_label']}"
        )
    else:
        clock_line = (
            "Typical completed outage here: no completed outages on record"
        )

    postcode_out = payload["postcode"]
    state_out = payload["state"]
    preset_label = payload["business"]["label"]
    lines = [
        f"Continuity plan for {postcode_out} ({state_out}), preset {preset_label}",
        f"Mode: {mode_label}",
        power_line,
        clock_line,
    ]
    for asset in payload["assets"]:
        label = str(asset["label"])
        value = float(asset["value_aud"])
        hold_label = asset["hold_label"] or "Unknown"
        fails_label = asset["fails_in_label"] or "Unknown"
        state_label = asset["state_label"] or "Unknown"
        lines.append(
            f"{label:<34} {value:>9.2f} AUD  holds {hold_label:<9} "
            f"fails in {fails_label:<12} {state_label}"
        )

    risk = payload["risk"]
    risk_buckets = (
        ("value_lost_aud", "Past the limit"),
        ("value_at_risk_aud", "At the limit"),
        ("value_unquantified_aud", "No published hold time"),
        ("value_projected_aud", "At stake at the local median"),
    )
    lines.append("")
    lines.append("Value at risk")
    for key, bucket_label in risk_buckets:
        bucket_val = float(risk[key])
        if bucket_val > 0:
            lines.append(f"  {bucket_label}: {bucket_val:.2f} AUD")

    lines.append("")
    lines.append("Actions")
    for i, action in enumerate(payload["actions"], start=1):
        lines.append(f"  {i}. {action['text']}")

    lines.append("")
    lines.append(str(payload["note"]))
    print("\n".join(lines), file=out_stream)
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Create the top-level CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="outwatch",
        description="Normalised Australian power outage collector and local web server.",
    )
    parser.add_argument(
        "--version", action="version", version=f"outwatch {__version__}"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    collect_cmd = sub.add_parser(
        "collect", help="Fetch public outage feeds and write a snapshot."
    )
    collect_cmd.add_argument(
        "--offline-fixtures",
        type=Path,
        default=None,
        help="Read ausnet_combined.json and wp_all.json from DIR instead of the network.",
    )
    collect_cmd.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="SQLite database path (default: data/outwatch.db).",
    )
    collect_cmd.add_argument(
        "--latest",
        type=Path,
        default=DEFAULT_LATEST_PATH,
        help="Static latest.json output path (default: data/latest.json).",
    )
    collect_cmd.add_argument(
        "--now",
        type=str,
        default=None,
        help="Optional ISO 8601 timestamp override for deterministic collection.",
    )

    serve_cmd = sub.add_parser(
        "serve", help="Serve the local API and web UI from stored snapshots."
    )
    serve_cmd.add_argument(
        "--host",
        type=str,
        default="127.0.0.1",
        help="Bind host (default: 127.0.0.1).",
    )
    serve_cmd.add_argument(
        "--port",
        type=int,
        default=8787,
        help="Bind port (default: 8787).",
    )
    serve_cmd.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="SQLite database path (default: data/outwatch.db).",
    )
    serve_cmd.add_argument(
        "--latest",
        type=Path,
        default=DEFAULT_LATEST_PATH,
        help="Fallback latest.json path (default: data/latest.json).",
    )
    serve_cmd.add_argument(
        "--fixtures",
        action="store_true",
        help="Mark served data as sample data in API responses and UI.",
    )

    calendar_cmd = sub.add_parser(
        "calendar",
        help="Write an RFC 5545 feed of planned interruptions for a postcode.",
    )
    calendar_cmd.add_argument(
        "--postcode",
        type=str,
        required=True,
        help="Four-digit postcode to export.",
    )
    calendar_cmd.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Write the feed to this path instead of stdout.",
    )
    calendar_cmd.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="SQLite database path (default: data/outwatch.db).",
    )
    calendar_cmd.add_argument(
        "--latest",
        type=Path,
        default=DEFAULT_LATEST_PATH,
        help="Fallback latest.json path (default: data/latest.json).",
    )
    calendar_cmd.add_argument(
        "--now",
        type=str,
        default=None,
        help="Optional ISO 8601 timestamp override for deterministic output.",
    )

    watch_cmd = sub.add_parser("watch", help="Manage saved postcode watches.")
    watch_sub = watch_cmd.add_subparsers(dest="watch_command", required=True)

    watch_add_cmd = watch_sub.add_parser("add", help="Save a watch on a postcode.")
    watch_add_cmd.add_argument(
        "--postcode",
        type=str,
        required=True,
        help="Four-digit postcode to watch.",
    )
    watch_add_cmd.add_argument(
        "--label",
        type=str,
        default="",
        help="Optional friendly label, for example Home.",
    )
    watch_add_cmd.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="SQLite database path (default: data/outwatch.db).",
    )
    watch_add_cmd.add_argument(
        "--latest",
        type=Path,
        default=DEFAULT_LATEST_PATH,
        help="Fallback latest.json path (default: data/latest.json).",
    )

    watch_list_cmd = watch_sub.add_parser("list", help="List saved watches.")
    watch_list_cmd.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="SQLite database path (default: data/outwatch.db).",
    )
    watch_list_cmd.add_argument(
        "--latest",
        type=Path,
        default=DEFAULT_LATEST_PATH,
        help="Fallback latest.json path (default: data/latest.json).",
    )

    watch_remove_cmd = watch_sub.add_parser(
        "remove", help="Delete a saved watch by id."
    )
    watch_remove_cmd.add_argument(
        "--id",
        type=int,
        required=True,
        help="Id of the watch to delete.",
    )
    watch_remove_cmd.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="SQLite database path (default: data/outwatch.db).",
    )
    watch_remove_cmd.add_argument(
        "--latest",
        type=Path,
        default=DEFAULT_LATEST_PATH,
        help="Fallback latest.json path (default: data/latest.json).",
    )

    digest_cmd = sub.add_parser(
        "digest",
        help="Print one text digest line per saved watch.",
    )
    digest_cmd.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Write the digest to this path as well as stdout.",
    )
    digest_cmd.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="SQLite database path (default: data/outwatch.db).",
    )
    digest_cmd.add_argument(
        "--latest",
        type=Path,
        default=DEFAULT_LATEST_PATH,
        help="Fallback latest.json path (default: data/latest.json).",
    )
    digest_cmd.add_argument(
        "--now",
        type=str,
        default=None,
        help="Optional ISO 8601 timestamp override for deterministic output.",
    )

    history_cmd = sub.add_parser(
        "history",
        help="Show completed unplanned outage history for a postcode or suburb.",
    )
    history_cmd.add_argument(
        "--postcode",
        type=str,
        required=True,
        help="Four-digit Australian postcode.",
    )
    history_cmd.add_argument(
        "--suburb",
        type=str,
        default=None,
        help="Optional suburb name (defaults to the postcode's first mapped suburb).",
    )
    history_cmd.add_argument(
        "--days",
        type=str,
        default=None,
        help="Lookback window in days (default: 365, max: 1825).",
    )
    history_cmd.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print the history JSON payload instead of plain text.",
    )
    history_cmd.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="SQLite database path (default: data/outwatch.db).",
    )

    connectivity_cmd = sub.add_parser(
        "connectivity",
        help="Check fixed-line nbn and mobile backup status during a power outage.",
    )
    connectivity_cmd.add_argument(
        "--postcode",
        type=str,
        required=True,
        help="Four-digit Australian postcode.",
    )
    connectivity_cmd.add_argument(
        "--battery",
        action="store_true",
        help="Declare an nbn battery backup or UPS at the premises.",
    )
    connectivity_cmd.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print the connectivity JSON payload instead of plain text.",
    )
    connectivity_cmd.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="SQLite database path (default: data/outwatch.db).",
    )

    continuity_cmd = sub.add_parser(
        "continuity",
        help="Build a small business continuity plan for a power cut.",
    )
    continuity_cmd.add_argument(
        "--postcode",
        type=str,
        required=True,
        help="Four-digit Australian postcode.",
    )
    continuity_cmd.add_argument(
        "--preset",
        type=str,
        default="generic",
        help="Business preset id (default: generic).",
    )
    continuity_cmd.add_argument(
        "--stock",
        type=str,
        default=None,
        help="Comma-separated asset_id:aud stock entries.",
    )
    continuity_cmd.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print the continuity JSON payload instead of plain text.",
    )
    continuity_cmd.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="SQLite database path (default: data/outwatch.db).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI arguments and dispatch the selected command."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "collect":
        now_dt: datetime | None = None
        if args.now:
            now_dt = parse_iso_offset_time(args.now)
            if now_dt is None:
                print(f"Invalid --now timestamp: {args.now}", file=sys.stderr)
                return 2
        store = OutageStore(db_path=args.db, latest_path=args.latest)
        return run_collect(
            store=store,
            fixture_dir=args.offline_fixtures,
            now=now_dt,
        )

    if args.command == "serve":
        store = OutageStore(db_path=args.db, latest_path=args.latest)
        ctx = ServerContext(store=store, fixtures_mode=bool(args.fixtures))
        server = create_server(host=args.host, port=args.port, context=ctx)
        print(
            f"outwatch serving on http://{args.host}:{args.port} "
            f"(db={args.db}, latest={args.latest})",
            flush=True,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0

    if args.command == "calendar":
        now_dt = parse_iso_offset_time(args.now) if args.now else None
        if args.now and now_dt is None:
            print(f"Invalid --now timestamp: {args.now}", file=sys.stderr)
            return 2
        store = OutageStore(db_path=args.db, latest_path=args.latest)
        return run_calendar(
            store, args.postcode, out_path=args.out, now=now_dt
        )

    if args.command == "watch":
        store = OutageStore(db_path=args.db, latest_path=args.latest)
        if args.watch_command == "add":
            return run_watch_add(store, args.postcode, args.label)
        if args.watch_command == "list":
            return run_watch_list(store)
        if args.watch_command == "remove":
            return run_watch_remove(store, args.id)
        return 2

    if args.command == "digest":
        now_dt = parse_iso_offset_time(args.now) if args.now else None
        if args.now and now_dt is None:
            print(f"Invalid --now timestamp: {args.now}", file=sys.stderr)
            return 2
        store = OutageStore(db_path=args.db, latest_path=args.latest)
        return run_digest(store, out_path=args.out, now=now_dt)

    if args.command == "history":
        store = OutageStore(db_path=args.db)
        return run_history(
            store,
            args.postcode,
            args.suburb,
            args.days,
            bool(args.as_json),
        )

    if args.command == "connectivity":
        store = OutageStore(db_path=args.db)
        return run_connectivity(
            store,
            args.postcode,
            has_battery_backup=bool(args.battery),
            as_json=bool(args.as_json),
        )

    if args.command == "continuity":
        store = OutageStore(db_path=args.db)
        return run_continuity(
            store,
            args.postcode,
            preset=args.preset,
            stock=args.stock,
            as_json=bool(args.as_json),
        )

    return 2
