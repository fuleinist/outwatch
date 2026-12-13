"""Tests for suburb outage history: pure module, API builder, HTTP route, and CLI."""

from __future__ import annotations

import contextlib
import copy
import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from outwatch.cli import run_history
from outwatch.history import (
    DEFAULT_HISTORY_DAYS,
    MAX_HISTORY_DAYS,
    normalise_suburb,
    parse_history_days,
    suburb_history,
)
from outwatch.normalize import MELBOURNE_TZ, to_iso
from outwatch.server import (
    ServerContext,
    build_history_payload,
    create_server,
)
from outwatch.store import OutageStore

FIXED_NOW = datetime(2026, 12, 7, 6, 5, tzinfo=MELBOURNE_TZ)


def _sample(
    outage_id: str,
    *,
    suburbs: list[str] | None = None,
    started_at: str | None = "2026-11-15T10:00:00+11:00",
    duration_minutes: Any = 60,
    cause: str = "Storm damage",
    cause_bucket: str | None = None,
    source: str = "feed_actual",
    network_id: str = "ausnet",
) -> dict[str, Any]:
    """Build one synthetic completed-outage history sample."""
    row: dict[str, Any] = {
        "network_id": network_id,
        "outage_id": f"{network_id}:{outage_id}",
        "kind": "unplanned",
        "cause": cause,
        "suburbs": ["Reservoir"] if suburbs is None else suburbs,
        "started_at": started_at,
        "restored_at": "2026-11-15T11:00:00+11:00",
        "duration_minutes": duration_minutes,
        "customers_affected": 42,
        "source": source,
        "recorded_at": to_iso(FIXED_NOW),
    }
    if cause_bucket is not None:
        row["cause_bucket"] = cause_bucket
    return row


class NormaliseAndDaysTests(unittest.TestCase):
    """Verify normalise_suburb and parse_history_days edge cases."""

    def test_normalise_suburb_variants(self) -> None:
        self.assertEqual(normalise_suburb("Reservoir"), "reservoir")
        self.assertEqual(normalise_suburb("  RESERVOIR  "), "reservoir")
        self.assertEqual(normalise_suburb("Mill   Park"), "mill park")
        self.assertEqual(normalise_suburb("Mill Park."), "mill park")
        self.assertEqual(normalise_suburb("Mill Park.."), "mill park.")
        self.assertEqual(normalise_suburb("   "), "")
        self.assertEqual(normalise_suburb("."), "")

    def test_parse_history_days_defaults_clamps_and_rejects_bad(self) -> None:
        self.assertEqual(parse_history_days(None), DEFAULT_HISTORY_DAYS)
        self.assertEqual(parse_history_days(""), DEFAULT_HISTORY_DAYS)
        self.assertEqual(parse_history_days("   "), DEFAULT_HISTORY_DAYS)
        self.assertEqual(parse_history_days(30), 30)
        self.assertEqual(parse_history_days("90"), 90)
        self.assertEqual(parse_history_days(1825), MAX_HISTORY_DAYS)
        self.assertEqual(parse_history_days(9999), MAX_HISTORY_DAYS)
        self.assertEqual(parse_history_days("9999"), MAX_HISTORY_DAYS)
        for bad in (0, -1, "0", "-7", "abc", "12.5", True, False):
            with self.assertRaises(ValueError):
                parse_history_days(bad)  # type: ignore[arg-type]


class SuburbHistoryPureTests(unittest.TestCase):
    """Verify pure suburb_history aggregation rules from SPEC section 15."""

    def test_matching_variants_and_multi_suburb_records(self) -> None:
        samples = [
            _sample("M1", suburbs=["Reservoir"], duration_minutes=30),
            _sample("M2", suburbs=["reservoir"], duration_minutes=60),
            _sample("M3", suburbs=["  RESERVOIR. "], duration_minutes=90),
            _sample("M4", suburbs=["Preston", "Reservoir"], duration_minutes=120),
            _sample("OTHER", suburbs=["Bundoora"], duration_minutes=45),
        ]
        res = suburb_history(samples, suburb="Reservoir", days=365, now=FIXED_NOW)
        self.assertEqual(res["totals"]["outages"], 4)
        self.assertEqual(res["suburb"], "Reservoir")

    def test_empty_suburbs_never_matches(self) -> None:
        samples = [
            _sample("E1", suburbs=[], duration_minutes=45),
            _sample("E2", suburbs=[""], duration_minutes=60),
            _sample("E3", suburbs=["   "], duration_minutes=75),
        ]
        res = suburb_history(samples, suburb="Reservoir", days=365, now=FIXED_NOW)
        self.assertEqual(res["totals"]["outages"], 0)
        self.assertEqual(res["excluded_unparsed"], 0)
        self.assertEqual(res["excluded_duration"], 0)
        # Empty query must not match empty suburbs either.
        res_empty = suburb_history(samples, suburb="", days=365, now=FIXED_NOW)
        self.assertEqual(res_empty["totals"]["outages"], 0)

    def test_window_exclusion_and_exact_boundary(self) -> None:
        since_dt = FIXED_NOW - timedelta(days=30)
        samples = [
            _sample(
                "TOO_OLD",
                started_at=to_iso(since_dt - timedelta(seconds=1)),
                duration_minutes=40,
            ),
            _sample(
                "EXACT",
                started_at=to_iso(since_dt),
                duration_minutes=50,
            ),
            _sample(
                "RECENT",
                started_at=to_iso(FIXED_NOW - timedelta(days=2)),
                duration_minutes=70,
            ),
            _sample(
                "NEWER",
                started_at=to_iso(FIXED_NOW - timedelta(days=1)),
                duration_minutes=90,
            ),
        ]
        res = suburb_history(samples, suburb="Reservoir", days=30, now=FIXED_NOW)
        self.assertEqual(res["totals"]["outages"], 3)
        ids = {r["outage_id"] for r in res["recent"]}
        self.assertNotIn("ausnet:TOO_OLD", ids)
        self.assertIn("ausnet:EXACT", ids)

    def test_unparseable_start_counted(self) -> None:
        samples = [
            _sample("BAD1", started_at="not-a-timestamp", duration_minutes=60),
            _sample("BAD2", started_at="", duration_minutes=60),
            _sample("BAD3", started_at=None, duration_minutes=60),
            _sample("OTHER_BAD", suburbs=["Preston"], started_at="bad"),
            _sample("GOOD", started_at="2026-12-01T10:00:00+11:00", duration_minutes=60),
        ]
        res = suburb_history(samples, suburb="Reservoir", days=365, now=FIXED_NOW)
        self.assertEqual(res["totals"]["outages"], 1)
        self.assertEqual(res["excluded_unparsed"], 3)
        self.assertEqual(res["excluded_duration"], 0)

    def test_bad_durations_counted_and_bounds_accepted(self) -> None:
        samples = [
            _sample("SHORT", duration_minutes=4),
            _sample("ZERO", duration_minutes=0),
            _sample("NEG", duration_minutes=-10),
            _sample("OVER_MAX", duration_minutes=30241),
            _sample("HUGE", duration_minutes=129601),
            _sample("MISSING", duration_minutes=None),
            _sample("MIN_OK", duration_minutes=5),
            _sample("MID_OK", duration_minutes=60),
            _sample("MAX_OK", duration_minutes=30240),
        ]
        res = suburb_history(samples, suburb="Reservoir", days=365, now=FIXED_NOW)
        self.assertEqual(res["totals"]["outages"], 3)
        self.assertEqual(res["excluded_duration"], 6)
        self.assertEqual(res["totals"]["longest_minutes"], 30240)

        over_max = suburb_history(
            [_sample("OVER_MAX_ONLY", duration_minutes=30241)],
            suburb="Reservoir",
            days=365,
            now=FIXED_NOW,
        )
        self.assertEqual(over_max["totals"]["outages"], 0)
        self.assertEqual(over_max["excluded_duration"], 1)

    def test_percentiles_and_longest(self) -> None:
        durations = [15, 30, 45, 60, 95, 120, 180, 240, 420]
        samples = [
            _sample(
                f"P{i}",
                started_at=to_iso(FIXED_NOW - timedelta(days=i + 1)),
                duration_minutes=dur,
            )
            for i, dur in enumerate(durations)
        ]
        res = suburb_history(samples, suburb="Reservoir", days=365, now=FIXED_NOW)
        totals = res["totals"]
        self.assertEqual(totals["outages"], 9)
        self.assertEqual(totals["median_minutes"], 95)
        self.assertEqual(totals["p10_minutes"], 15)
        self.assertEqual(totals["p90_minutes"], 420)
        self.assertEqual(totals["longest_minutes"], 420)
        self.assertEqual(totals["median_label"], "1 h 35 m")

    def test_confidence_insufficient_band(self) -> None:
        samples = [
            _sample("I1", duration_minutes=40, cause="Storm"),
            _sample("I2", duration_minutes=80, cause="Tree on lines"),
        ]
        res = suburb_history(samples, suburb="Reservoir", days=365, now=FIXED_NOW)
        self.assertEqual(res["confidence"], "insufficient")
        self.assertIsNone(res["totals"]["median_minutes"])
        self.assertIsNone(res["totals"]["p10_minutes"])
        self.assertIsNone(res["totals"]["p90_minutes"])
        self.assertIsNone(res["totals"]["median_label"])
        self.assertEqual(res["totals"]["longest_minutes"], 80)
        self.assertEqual(len(res["by_cause"]), 2)
        for row in res["by_cause"]:
            self.assertIsNone(row["median_minutes"])
            self.assertIsNone(row["median_label"])

    def test_confidence_early_band(self) -> None:
        samples = [
            _sample(f"E{i}", duration_minutes=30 + i * 15, cause="Storm")
            for i in range(5)
        ]
        res = suburb_history(samples, suburb="Reservoir", days=365, now=FIXED_NOW)
        self.assertEqual(res["confidence"], "early")
        self.assertEqual(res["totals"]["outages"], 5)
        self.assertEqual(res["totals"]["median_minutes"], 60)
        self.assertEqual(res["totals"]["median_label"], "1 h")
        self.assertEqual(res["by_cause"][0]["median_minutes"], 60)

    def test_confidence_ok_band(self) -> None:
        samples = [
            _sample(f"K{i}", duration_minutes=20 + i * 10, cause="Transformer fault")
            for i in range(9)
        ]
        res = suburb_history(samples, suburb="Reservoir", days=365, now=FIXED_NOW)
        self.assertEqual(res["confidence"], "ok")
        self.assertEqual(
            res["confidence_label"],
            "Typical duration from 9 completed outages",
        )
        self.assertEqual(res["totals"]["outages"], 9)
        self.assertEqual(res["totals"]["median_minutes"], 60)

    def test_cause_counts_shares_and_order_with_ties(self) -> None:
        samples = [
            _sample("C1", cause="Storm", duration_minutes=120),
            _sample("C2", cause="Wind", duration_minutes=60),
            _sample("C3", cause="Storm", duration_minutes=90),
            _sample("C4", cause="Tree", duration_minutes=50),
            _sample("C5", cause="Transformer", duration_minutes=40),
            _sample("C6", cause="Tree", duration_minutes=70),
            _sample("C7", cause="Cable fault", duration_minutes=80),
        ]
        res = suburb_history(samples, suburb="Reservoir", days=365, now=FIXED_NOW)
        buckets = [row["bucket"] for row in res["by_cause"]]
        # weather=3, equipment=2, vegetation=2 -> equipment before vegetation on tie.
        self.assertEqual(buckets, ["weather", "equipment", "vegetation"])
        self.assertEqual(res["totals"]["top_cause"], "weather")
        self.assertEqual(res["by_cause"][0]["count"], 3)
        self.assertEqual(res["by_cause"][0]["share"], round(3 / 7, 3))
        self.assertEqual(res["by_cause"][1]["share"], round(2 / 7, 3))

    def test_empty_cause_maps_to_unknown(self) -> None:
        samples = [
            _sample("U1", cause="", duration_minutes=30),
            _sample("U2", cause="   ", duration_minutes=60),
            _sample("U3", cause="Unlisted issue", duration_minutes=90),
        ]
        res = suburb_history(samples, suburb="Reservoir", days=365, now=FIXED_NOW)
        self.assertEqual(len(res["by_cause"]), 1)
        self.assertEqual(res["by_cause"][0]["bucket"], "unknown")
        self.assertEqual(res["by_cause"][0]["count"], 3)
        self.assertEqual(res["totals"]["top_cause"], "unknown")

    def test_zero_month_included_inside_by_month(self) -> None:
        samples = [
            _sample("OCT", started_at="2026-10-10T10:00:00+11:00", duration_minutes=60),
            _sample("DEC", started_at="2026-12-03T10:00:00+11:00", duration_minutes=90),
        ]
        res = suburb_history(samples, suburb="Reservoir", days=65, now=FIXED_NOW)
        by_month = {row["month"]: row for row in res["by_month"]}
        self.assertEqual(
            [row["month"] for row in res["by_month"]],
            ["2026-10", "2026-11", "2026-12"],
        )
        self.assertEqual(by_month["2026-10"]["count"], 1)
        self.assertEqual(by_month["2026-10"]["median_minutes"], 60)
        self.assertEqual(by_month["2026-11"]["count"], 0)
        self.assertIsNone(by_month["2026-11"]["median_minutes"])
        self.assertEqual(by_month["2026-12"]["count"], 1)
        self.assertEqual(by_month["2026-12"]["median_minutes"], 90)

    def test_by_month_crosses_year_boundary(self) -> None:
        feb_now = datetime(2026, 2, 15, 10, 0, tzinfo=MELBOURNE_TZ)
        samples = [
            _sample("DEC", started_at="2025-12-20T09:00:00+11:00", duration_minutes=45),
            _sample("JAN", started_at="2026-01-12T09:00:00+11:00", duration_minutes=75),
        ]
        res = suburb_history(samples, suburb="Reservoir", days=90, now=feb_now)
        months = [row["month"] for row in res["by_month"]]
        self.assertEqual(months, ["2025-11", "2025-12", "2026-01", "2026-02"])
        by_month = {row["month"]: row for row in res["by_month"]}
        self.assertEqual(by_month["2025-11"]["count"], 0)
        self.assertEqual(by_month["2025-12"]["count"], 1)
        self.assertEqual(by_month["2026-01"]["count"], 1)
        self.assertEqual(by_month["2026-02"]["count"], 0)

    def test_recent_capped_at_five_newest_first(self) -> None:
        samples = [
            _sample(
                f"R{i}",
                started_at=to_iso(FIXED_NOW - timedelta(days=10 - i)),
                duration_minutes=30 + i * 5,
            )
            for i in range(8)
        ]
        res = suburb_history(samples, suburb="Reservoir", days=365, now=FIXED_NOW)
        self.assertEqual(len(res["recent"]), 5)
        self.assertEqual(
            [row["outage_id"] for row in res["recent"]],
            ["ausnet:R7", "ausnet:R6", "ausnet:R5", "ausnet:R4", "ausnet:R3"],
        )
        first = res["recent"][0]
        self.assertEqual(first["duration_minutes"], 65)
        self.assertEqual(first["duration_label"], "1 h 5 m")
        self.assertEqual(first["cause_bucket"], "weather")
        self.assertEqual(first["source"], "feed_actual")
        self.assertEqual(first["suburbs"], ["Reservoir"])

    def test_purity_repeatable_and_no_input_mutation(self) -> None:
        samples = [
            _sample("P1", started_at="2026-11-01T10:00:00+11:00", duration_minutes=60),
            _sample("P2", started_at="2026-11-10T10:00:00+11:00", duration_minutes=90),
            _sample("P3", started_at="2026-11-20T10:00:00+11:00", duration_minutes=120),
        ]
        snapshot = copy.deepcopy(samples)
        first = suburb_history(samples, suburb="Reservoir", days=90, now=FIXED_NOW)
        second = suburb_history(samples, suburb="Reservoir", days=90, now=FIXED_NOW)
        self.assertEqual(first, second)
        self.assertEqual(samples, snapshot)

    def test_note_names_suburb_window_and_archive_start(self) -> None:
        later_samples = [
            _sample("N1", started_at="2026-11-20T10:00:00+11:00", duration_minutes=60),
        ]
        res_later = suburb_history(
            later_samples, suburb="Reservoir", days=365, now=FIXED_NOW
        )
        self.assertIn("Reservoir", res_later["note"])
        self.assertIn("365", res_later["note"])
        self.assertIn("2026-11-20", res_later["note"])

        since_dt = FIXED_NOW - timedelta(days=30)
        full_samples = [
            _sample("N2", started_at=to_iso(since_dt), duration_minutes=60),
        ]
        res_full = suburb_history(
            full_samples, suburb="Reservoir", days=30, now=FIXED_NOW
        )
        self.assertIn("Reservoir", res_full["note"])
        self.assertIn("30", res_full["note"])
        self.assertNotIn("archive starts", res_full["note"])


class HistoryBuilderTests(unittest.TestCase):
    """Verify build_history_payload against SQLite store using the test_api pattern."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = OutageStore(
            db_path=Path(self._tmp.name) / "outwatch.db",
            latest_path=Path(self._tmp.name) / "latest.json",
        )
        self.store.record_history(
            [
                _sample(
                    "MP1",
                    suburbs=["MILL PARK"],
                    started_at="2026-10-05T08:00:00+11:00",
                    duration_minutes=45,
                    cause="Storm",
                ),
                _sample(
                    "MP2",
                    suburbs=["Mill Park"],
                    started_at="2026-11-12T12:00:00+11:00",
                    duration_minutes=90,
                    cause="Tree on lines",
                ),
                _sample(
                    "MP3",
                    suburbs=["MILL PARK."],
                    started_at="2026-12-01T14:00:00+11:00",
                    duration_minutes=120,
                    cause="Storm",
                ),
                _sample(
                    "RS1",
                    suburbs=["Reservoir"],
                    started_at="2026-12-02T09:00:00+11:00",
                    duration_minutes=60,
                    cause="Transformer failure",
                ),
            ]
        )
        self.ctx = ServerContext(
            store=self.store,
            fixtures_mode=True,
            now_fn=lambda: FIXED_NOW,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_builder_default_suburb_and_custom_suburb(self) -> None:
        payload = build_history_payload(self.ctx, "3082", None, 365, None)
        self.assertEqual(payload["postcode"], "3082")
        self.assertEqual(payload["suburb"], "MILL PARK")
        self.assertEqual(payload["window_days"], 365)
        self.assertTrue(payload["sample_data"])
        self.assertEqual(payload["confidence"], "early")
        self.assertEqual(payload["totals"]["outages"], 3)
        self.assertEqual(payload["totals"]["median_minutes"], 90)
        self.assertEqual(payload["networks"][0]["id"], "ausnet")
        self.assertTrue(payload["networks"][0]["collected"])

        override = build_history_payload(self.ctx, "3082", "Reservoir", 365, None)
        self.assertEqual(override["suburb"], "Reservoir")
        self.assertEqual(override["totals"]["outages"], 1)

    def test_builder_validation_and_clamping(self) -> None:
        with self.assertRaises(ValueError):
            build_history_payload(self.ctx, "12", None, 365, None)
        with self.assertRaises(ValueError):
            build_history_payload(self.ctx, "3082", None, 0, None)
        with self.assertRaises(ValueError):
            build_history_payload(self.ctx, "3082", None, "bad", None)
        with self.assertRaises(KeyError):
            build_history_payload(self.ctx, "3082", None, 365, "unknown_net")

        clamped = build_history_payload(self.ctx, "3082", None, 9999, None)
        self.assertEqual(clamped["window_days"], 1825)

    def test_builder_uncollected_network_and_missing_mapping(self) -> None:
        uncollected_net = build_history_payload(
            self.ctx, "3082", None, 365, "ausgrid"
        )
        self.assertEqual(uncollected_net["totals"]["outages"], 0)
        self.assertIn("not collected", uncollected_net["note"].lower())

        nsw = build_history_payload(self.ctx, "2000", None, 365, None)
        self.assertEqual(nsw["suburb"], "")
        self.assertEqual(nsw["totals"]["outages"], 0)
        self.assertIn("not collected", nsw["note"].lower())

        wa_no_suburb = build_history_payload(self.ctx, "6000", None, 365, None)
        self.assertEqual(wa_no_suburb["suburb"], "")
        self.assertEqual(wa_no_suburb["totals"]["outages"], 0)
        self.assertIn("no suburb mapping", wa_no_suburb["note"].lower())


class HistoryHttpAndCliTests(unittest.TestCase):
    """Verify /api/history HTTP responses and `outwatch history` CLI output."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.store = OutageStore(
            db_path=Path(cls._tmp.name) / "outwatch.db",
            latest_path=Path(cls._tmp.name) / "latest.json",
        )
        cls.store.record_history(
            [
                _sample(
                    "HTTP1",
                    suburbs=["MILL PARK"],
                    started_at="2026-11-10T10:00:00+11:00",
                    duration_minutes=60,
                    cause="Storm",
                ),
                _sample(
                    "HTTP2",
                    suburbs=["MILL PARK"],
                    started_at="2026-11-20T10:00:00+11:00",
                    duration_minutes=90,
                    cause="Storm",
                ),
                _sample(
                    "HTTP3",
                    suburbs=["MILL PARK"],
                    started_at="2026-12-01T10:00:00+11:00",
                    duration_minutes=150,
                    cause="Tree on lines",
                ),
            ]
        )
        ctx = ServerContext(
            store=cls.store,
            fixtures_mode=True,
            now_fn=lambda: FIXED_NOW,
        )
        cls.server = create_server(host="127.0.0.1", port=0, context=ctx)
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)
        cls._tmp.cleanup()

    def _get_json(self, path: str) -> tuple[int, dict[str, Any]]:
        try:
            with urllib.request.urlopen(f"{self.base}{path}", timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_http_history_route_valid_and_errors(self) -> None:
        code, data = self._get_json("/api/history?postcode=3082&days=365")
        self.assertEqual(code, 200)
        for key in (
            "postcode",
            "suburb",
            "networks",
            "window_days",
            "since",
            "generated_at",
            "sample_data",
            "confidence",
            "confidence_label",
            "totals",
            "by_cause",
            "by_month",
            "recent",
            "excluded_unparsed",
            "excluded_duration",
            "note",
        ):
            self.assertIn(key, data)
        self.assertEqual(data["totals"]["outages"], 3)

        code_bad_pc, err_pc = self._get_json("/api/history?postcode=12")
        self.assertEqual(code_bad_pc, 400)
        self.assertIn("error", err_pc)

        code_bad_days, err_days = self._get_json("/api/history?postcode=3082&days=0")
        self.assertEqual(code_bad_days, 400)
        self.assertIn("error", err_days)

        code_clamp, clamped = self._get_json("/api/history?postcode=3082&days=9999")
        self.assertEqual(code_clamp, 200)
        self.assertEqual(clamped["window_days"], 1825)

        code_unknown_net, err_net = self._get_json(
            "/api/history?postcode=3082&network=nope"
        )
        self.assertEqual(code_unknown_net, 400)
        self.assertIn("Unknown network", err_net["error"])

        code_uncollected, nsw = self._get_json("/api/history?postcode=2000")
        self.assertEqual(code_uncollected, 200)
        self.assertEqual(nsw["totals"]["outages"], 0)
        self.assertIn("not collected", nsw["note"].lower())

    def test_cli_run_history_text_json_and_errors(self) -> None:
        buf = io.StringIO()
        rc = run_history(
            self.store, "3082", None, 365, False, now=FIXED_NOW, stream=buf
        )
        self.assertEqual(rc, 0)
        text = buf.getvalue()
        self.assertIn("Suburb: MILL PARK (3082)", text)
        self.assertIn("Window: last 365 days", text)
        self.assertIn("Completed unplanned outages: 3", text)
        self.assertIn("Confidence: early", text)
        self.assertIn("Median: 1 h 30 m", text)
        self.assertIn("p10 to p90: 1 h to 2 h 30 m", text)
        self.assertIn("Longest: 2 h 30 m", text)
        self.assertIn("Cause weather:", text)
        self.assertIn("Cause vegetation:", text)

        json_buf = io.StringIO()
        rc_json = run_history(
            self.store, "3082", None, 365, True, now=FIXED_NOW, stream=json_buf
        )
        self.assertEqual(rc_json, 0)
        parsed = json.loads(json_buf.getvalue())
        self.assertEqual(parsed["postcode"], "3082")
        self.assertEqual(parsed["totals"]["outages"], 3)

        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            self.assertEqual(run_history(self.store, "12", None, 365, False), 1)
            self.assertEqual(run_history(self.store, "9999", None, 365, False), 1)
        self.assertIn("four digits", err_buf.getvalue())
        self.assertIn("9999", err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
