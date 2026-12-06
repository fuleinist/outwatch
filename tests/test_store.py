"""Tests for SQLite snapshot storage, pruning, stale-while-error, and latest.json."""

from __future__ import annotations

import io
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from outwatch.cli import run_collect
from outwatch.fetch import FetchError, fetch_json
from outwatch.normalize import MELBOURNE_TZ, Outage
from outwatch.store import MAX_SNAPSHOTS_PER_NETWORK, OutageStore

FIXTURES_DIR = Path(__file__).parent / "fixtures"
FIXED_NOW = datetime(2026, 12, 7, 6, 5, tzinfo=MELBOURNE_TZ)


def _sample_outage(oid: str = "ausnet:TEST-1") -> Outage:
    return Outage(
        id=oid,
        network_id="ausnet",
        network_name="AusNet Services",
        kind="unplanned",
        status="Crews responding",
        status_raw="RESPONDING",
        cause="Equipment fault",
        suburbs=["MILL PARK"],
        postcodes=["3082"],
        customers_affected=120,
        started_at="2026-12-07T04:00:00+11:00",
        restored_at=None,
        estimated_restore_at="2026-12-07T08:00:00+11:00",
        updated_at="2026-12-07T05:00:00+11:00",
        latitude=-37.67,
        longitude=145.06,
        source_url="https://example.invalid",
    )


class _FailingAdapter:
    network_id = "ausnet"
    network_name = "AusNet Services"
    source_url = "https://example.invalid"
    fixture_filename = "ausnet_combined.json"

    def fetch(self) -> tuple[bytes, Any]:
        raise FetchError("HTTP 503: Service Unavailable")

    def parse(self, payload: Any, now: datetime | None = None) -> list[Outage]:
        return []

    def parse_with_stats(self, payload: Any, now: datetime | None = None) -> Any:
        raise FetchError("HTTP 503: Service Unavailable")


class StoreTests(unittest.TestCase):
    """Tests for OutageStore SQLite operations and stale-while-error."""

    def test_prunes_snapshots_to_last_30(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = OutageStore(
                db_path=Path(tmp) / "outwatch.db",
                latest_path=Path(tmp) / "latest.json",
            )
            base = datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc)
            for i in range(35):
                ts = (base + timedelta(minutes=i)).isoformat(timespec="seconds")
                store.record_snapshot("ausnet", ts, True, [_sample_outage(f"ausnet:{i}")])
            snaps = store.list_snapshots("ausnet", limit=50)
            self.assertEqual(len(snaps), MAX_SNAPSHOTS_PER_NETWORK)

    def test_stale_while_error_preserves_last_good_outages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = OutageStore(
                db_path=Path(tmp) / "outwatch.db",
                latest_path=Path(tmp) / "latest.json",
            )
            good_ts = "2026-12-07T05:50:00+11:00"
            fail_ts = "2026-12-07T06:00:00+11:00"
            store.record_snapshot("ausnet", good_ts, True, [_sample_outage()])
            store.record_snapshot(
                "ausnet", fail_ts, False, [], error="HTTP 503: upstream down"
            )

            state = store.get_network_state("ausnet", now=FIXED_NOW)
            self.assertEqual(state["state"], "unavailable")
            self.assertEqual(state["error"], "HTTP 503: upstream down")
            self.assertEqual(state["fetched_at"], good_ts)
            self.assertEqual(state["age_seconds"], 900)
            self.assertEqual(len(state["outages"]), 1)
            self.assertEqual(state["outages"][0]["id"], "ausnet:TEST-1")

    def test_latest_json_fallback_when_sqlite_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "outwatch.db"
            latest_path = Path(tmp) / "latest.json"
            store = OutageStore(db_path=db_path, latest_path=latest_path)
            buf = io.StringIO()
            rc = run_collect(
                store=store,
                fixture_dir=FIXTURES_DIR,
                now=FIXED_NOW,
                stream=buf,
            )
            self.assertEqual(rc, 0)
            self.assertTrue(latest_path.exists())

            # Remove SQLite and confirm fallback reads from latest.json
            db_path.unlink()
            fallback_store = OutageStore(db_path=db_path, latest_path=latest_path)
            st = fallback_store.get_network_state("westernpower", now=FIXED_NOW)
            self.assertEqual(st["state"], "live")
            self.assertEqual(st["record_count"], 12)

    def test_forced_error_on_one_network_leaves_other_usable(self) -> None:
        from outwatch.adapters import WesternPowerAdapter

        with tempfile.TemporaryDirectory() as tmp:
            store = OutageStore(
                db_path=Path(tmp) / "outwatch.db",
                latest_path=Path(tmp) / "latest.json",
            )
            # First run succeeds for both
            run_collect(
                store=store,
                fixture_dir=FIXTURES_DIR,
                now=FIXED_NOW - timedelta(minutes=15),
                stream=io.StringIO(),
            )
            # Second run fails AusNet while Western Power succeeds
            buf = io.StringIO()
            rc = run_collect(
                store=store,
                adapters=[_FailingAdapter(), WesternPowerAdapter()],
                fixture_dir=FIXTURES_DIR,
                now=FIXED_NOW,
                stream=buf,
            )
            self.assertEqual(rc, 0)
            output = buf.getvalue()
            self.assertIn("ausnet ERROR", output)
            self.assertIn("westernpower ok", output)

            aus = store.get_network_state("ausnet", now=FIXED_NOW)
            wp = store.get_network_state("westernpower", now=FIXED_NOW)
            self.assertEqual(aus["state"], "unavailable")
            self.assertGreater(len(aus["outages"]), 0)
            self.assertEqual(wp["state"], "live")
            self.assertEqual(wp["record_count"], 12)

    def test_fetch_json_retries_once_on_5xx_and_timeout(self) -> None:
        import urllib.error

        calls = {"n": 0}

        class _Resp:
            status = 200

            def __enter__(self) -> _Resp:
                return self

            def __exit__(self, *_a: Any) -> None:
                return None

            def read(self) -> bytes:
                return b'{"ok": true}'

        def flaky_503(req: Any, timeout: float = 20.0) -> Any:
            calls["n"] += 1
            if calls["n"] == 1:
                raise urllib.error.HTTPError(
                    req.full_url, 503, "Service Unavailable", {}, None
                )
            return _Resp()

        raw, parsed = fetch_json("https://example.invalid/test", opener=flaky_503)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(raw, b'{"ok": true}')
        self.assertEqual(parsed, {"ok": True})

        timeout_calls = {"n": 0}

        def flaky_timeout(_req: Any, timeout: float = 20.0) -> Any:
            timeout_calls["n"] += 1
            if timeout_calls["n"] == 1:
                raise TimeoutError("timed out")
            return _Resp()

        _raw2, parsed2 = fetch_json("https://example.invalid/test", opener=flaky_timeout)
        self.assertEqual(timeout_calls["n"], 2)
        self.assertEqual(parsed2, {"ok": True})

    def test_fetch_json_raises_on_invalid_json(self) -> None:
        class _BadResp:
            status = 200

            def __enter__(self) -> _BadResp:
                return self

            def __exit__(self, *_a: Any) -> None:
                return None

            def read(self) -> bytes:
                return b"<html>not json</html>"

        with self.assertRaises(FetchError):
            fetch_json("https://example.invalid/bad", opener=lambda _r, timeout=20.0: _BadResp())


if __name__ == "__main__":
    unittest.main()
