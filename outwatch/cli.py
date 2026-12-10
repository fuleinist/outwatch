"""Command-line interface for outwatch collect and serve commands."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from outwatch import __version__
from outwatch.adapters import AusNetAdapter, NetworkAdapter, default_adapters
from outwatch.normalize import ensure_aware, parse_iso_offset_time, to_iso
from outwatch.server import ServerContext, create_server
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
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI arguments and dispatch collect or serve."""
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

    return 2
