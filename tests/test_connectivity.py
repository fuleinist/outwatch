"""Tests for towerdown connectivity assessment: pure module, API, and CLI."""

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

from outwatch.cli import main as cli_main
from outwatch.cli import run_collect, run_connectivity
from outwatch.connectivity import HOLDOVER, SOURCES, assess_connectivity
from outwatch.normalize import MELBOURNE_TZ
from outwatch.server import (
    ServerContext,
    build_connectivity_payload,
    create_server,
)
from outwatch.store import OutageStore

FIXTURES_DIR = Path(__file__).parent / "fixtures"
FIXED_NOW = datetime.fromisoformat("2026-12-07T06:05:00+11:00")

EXPECTED_METHOD = (
    "Fixed line follows premises power. Mobile is an estimate from published "
    "tower battery figures."
)
EXPECTED_HANDSET_NOTE = (
    "Your phone needs its own charge. A power cut also stops the charger."
)


def _outage(
    *,
    outage_id: str = "ausnet:INCD-1-U",
    kind: str = "unplanned",
    started_at: str | None = "2026-12-07T05:05:00+11:00",
    estimated_restore_at: str | None = "2026-12-07T09:00:00+11:00",
) -> dict[str, Any]:
    """Build one normalised outage record dict for connectivity tests."""
    return {
        "id": outage_id,
        "network_id": "ausnet",
        "network_name": "AusNet Services",
        "kind": kind,
        "status": "Crews responding" if kind == "unplanned" else "Scheduled",
        "status_raw": "RESPONDING" if kind == "unplanned" else "SCHEDULED",
        "cause": "Storm",
        "suburbs": ["MILL PARK"],
        "postcodes": ["3082"],
        "customers_affected": 40,
        "started_at": started_at,
        "restored_at": None,
        "estimated_restore_at": estimated_restore_at,
        "updated_at": "2026-12-07T06:00:00+11:00",
        "latitude": -37.67,
        "longitude": 145.06,
        "source_url": "https://example.invalid/outage",
    }


def _started_minutes_ago(minutes: int, now: datetime = FIXED_NOW) -> str:
    """Return an ISO timestamp with +11:00 offset `minutes` before `now`."""
    return (now - timedelta(minutes=minutes)).isoformat(timespec="seconds")


class ConnectivityPureTests(unittest.TestCase):
    """Verify pure assess_connectivity rules from SPEC section 16."""

    def test_pure_determinism_and_no_input_mutation(self) -> None:
        outages = [_outage(started_at=_started_minutes_ago(90))]
        snapshot = copy.deepcopy(outages)
        first = assess_connectivity(
            postcode="3082",
            state="VIC",
            outages=outages,
            now=FIXED_NOW,
            has_battery_backup=False,
        )
        second = assess_connectivity(
            postcode="3082",
            state="VIC",
            outages=outages,
            now=FIXED_NOW,
            has_battery_backup=False,
        )
        self.assertEqual(first, second)
        self.assertEqual(outages, snapshot)
        self.assertNotIn("sample_data", first)

    def test_no_outages_both_up_and_empty_actions(self) -> None:
        res = assess_connectivity(
            postcode="3082",
            state="VIC",
            outages=[],
            now=FIXED_NOW,
        )
        self.assertFalse(res["power"]["active"])
        self.assertEqual(res["power"]["outages"], 0)
        self.assertIsNone(res["power"]["started_at"])
        self.assertIsNone(res["power"]["estimated_restore_at"])
        self.assertIsNone(res["power"]["elapsed_minutes"])
        self.assertEqual(res["fixed_line"]["state"], "up")
        self.assertEqual(
            res["fixed_line"]["label"],
            "Your power is on, so your nbn service is on.",
        )
        self.assertIsNone(res["fixed_line"]["remaining_minutes"])
        self.assertIsNone(res["fixed_line"]["holdover_minutes"])
        self.assertEqual(res["mobile"]["state"], "up")
        self.assertEqual(
            res["mobile"]["label"],
            "Your power is on, so the mobile network is not affected by a power cut.",
        )
        self.assertEqual(res["actions"], [])
        self.assertIn("3082", res["note"])

    def test_planned_only_leaves_power_inactive(self) -> None:
        planned = [
            _outage(
                outage_id="ausnet:PL-1",
                kind="planned",
                started_at=_started_minutes_ago(120),
            ),
            _outage(
                outage_id="ausnet:PL-2",
                kind="planned",
                started_at=_started_minutes_ago(30),
            ),
        ]
        res = assess_connectivity(
            postcode="3666",
            state="VIC",
            outages=planned,
            now=FIXED_NOW,
        )
        self.assertFalse(res["power"]["active"])
        self.assertEqual(res["power"]["outages"], 0)
        self.assertEqual(res["fixed_line"]["state"], "up")
        self.assertEqual(res["mobile"]["state"], "up")
        self.assertEqual(res["actions"], [])

    def test_future_start_floors_elapsed_at_zero(self) -> None:
        future_start = (FIXED_NOW + timedelta(minutes=45)).isoformat(timespec="seconds")
        res = assess_connectivity(
            postcode="3082",
            state="VIC",
            outages=[_outage(started_at=future_start)],
            now=FIXED_NOW,
        )
        self.assertTrue(res["power"]["active"])
        self.assertEqual(res["power"]["elapsed_minutes"], 0)
        self.assertEqual(res["mobile"]["elapsed_minutes"], 0)
        self.assertEqual(res["fixed_line"]["state"], "down")
        self.assertEqual(res["mobile"]["state"], "likely_up")
        self.assertEqual(res["mobile"]["remaining_low_minutes"], 180)
        self.assertEqual(res["mobile"]["remaining_high_minutes"], 720)

    def test_missing_start_time_yields_unknown_null_remaining_and_rule_6(self) -> None:
        res = assess_connectivity(
            postcode="3082",
            state="VIC",
            outages=[_outage(started_at=None)],
            now=FIXED_NOW,
            has_battery_backup=True,
        )
        self.assertTrue(res["power"]["active"])
        self.assertEqual(res["power"]["outages"], 1)
        self.assertIsNone(res["power"]["started_at"])
        self.assertIsNone(res["power"]["elapsed_minutes"])
        self.assertEqual(res["fixed_line"]["state"], "unknown")
        self.assertEqual(
            res["fixed_line"]["label"],
            "The start time is missing, so the nbn state is unknown.",
        )
        self.assertIsNone(res["fixed_line"]["remaining_minutes"])
        self.assertEqual(res["fixed_line"]["holdover_minutes"], 300)
        self.assertEqual(res["mobile"]["state"], "unknown")
        self.assertEqual(
            res["mobile"]["label"],
            "The start time is missing, so the mobile state is unknown.",
        )
        self.assertIsNone(res["mobile"]["elapsed_minutes"])
        self.assertIsNone(res["mobile"]["remaining_low_minutes"])
        self.assertIsNone(res["mobile"]["remaining_high_minutes"])
        self.assertEqual(len(res["actions"]), 1)
        self.assertEqual(
            res["actions"][0]["text"],
            "Check the outage start time on your network map, then run this again.",
        )

    def test_unparseable_start_time_yields_unknown(self) -> None:
        res = assess_connectivity(
            postcode="3082",
            state="VIC",
            outages=[_outage(started_at="not-an-iso-time")],
            now=FIXED_NOW,
        )
        self.assertTrue(res["power"]["active"])
        self.assertEqual(res["fixed_line"]["state"], "unknown")
        self.assertEqual(res["mobile"]["state"], "unknown")
        self.assertIsNone(res["mobile"]["remaining_low_minutes"])
        self.assertIsNone(res["mobile"]["remaining_high_minutes"])
        self.assertEqual(len(res["actions"]), 1)
        self.assertIn("start time", res["actions"][0]["text"])

    def test_fixed_line_down_without_battery(self) -> None:
        res = assess_connectivity(
            postcode="3082",
            state="VIC",
            outages=[_outage(started_at=_started_minutes_ago(45))],
            now=FIXED_NOW,
            has_battery_backup=False,
        )
        self.assertEqual(res["fixed_line"]["service"], "nbn")
        self.assertEqual(res["fixed_line"]["state"], "down")
        self.assertEqual(
            res["fixed_line"]["label"],
            "Your nbn service is off while the power is off.",
        )
        self.assertIsNone(res["fixed_line"]["remaining_minutes"])
        self.assertIsNone(res["fixed_line"]["holdover_minutes"])
        self.assertEqual(res["fixed_line"]["source"], SOURCES["nbn_power"])

    def test_fixed_line_battery_running_at_60_minutes(self) -> None:
        res = assess_connectivity(
            postcode="3082",
            state="VIC",
            outages=[_outage(started_at=_started_minutes_ago(60))],
            now=FIXED_NOW,
            has_battery_backup=True,
        )
        self.assertEqual(res["fixed_line"]["state"], "running_on_battery")
        self.assertEqual(res["fixed_line"]["remaining_minutes"], 240)
        self.assertEqual(res["fixed_line"]["holdover_minutes"], 300)
        self.assertEqual(
            res["fixed_line"]["label"],
            "Your nbn battery has about 240 minutes left.",
        )
        self.assertEqual(res["actions"], [])

    def test_fixed_line_battery_flat_at_300_minutes(self) -> None:
        res = assess_connectivity(
            postcode="3082",
            state="VIC",
            outages=[_outage(started_at=_started_minutes_ago(300))],
            now=FIXED_NOW,
            has_battery_backup=True,
        )
        self.assertEqual(res["fixed_line"]["state"], "battery_flat")
        self.assertEqual(res["fixed_line"]["remaining_minutes"], 0)
        self.assertEqual(res["fixed_line"]["holdover_minutes"], 300)
        self.assertEqual(
            res["fixed_line"]["label"],
            "Your nbn battery is likely flat by now.",
        )
        priorities = [a["priority"] for a in res["actions"]]
        self.assertEqual(priorities, [2, 3])

    def test_mobile_likely_up_at_120_and_179_minutes(self) -> None:
        for elapsed, exp_low, exp_high in ((120, 60, 600), (179, 1, 541)):
            res = assess_connectivity(
                postcode="3082",
                state="VIC",
                outages=[_outage(started_at=_started_minutes_ago(elapsed))],
                now=FIXED_NOW,
            )
            self.assertEqual(res["mobile"]["state"], "likely_up")
            self.assertEqual(
                res["mobile"]["label"],
                "Mobile towers near you usually hold about 3 to 12 hours.",
            )
            self.assertEqual(res["mobile"]["remaining_low_minutes"], exp_low)
            self.assertEqual(res["mobile"]["remaining_high_minutes"], exp_high)

    def test_mobile_degraded_at_180_360_and_720_minutes(self) -> None:
        for elapsed, exp_high in ((180, 540), (360, 360), (720, 0)):
            res = assess_connectivity(
                postcode="3082",
                state="VIC",
                outages=[_outage(started_at=_started_minutes_ago(elapsed))],
                now=FIXED_NOW,
            )
            self.assertEqual(res["mobile"]["state"], "degraded")
            self.assertEqual(
                res["mobile"]["label"],
                "Tower backup is part used. Coverage may drop.",
            )
            self.assertEqual(res["mobile"]["remaining_low_minutes"], 0)
            self.assertEqual(res["mobile"]["remaining_high_minutes"], exp_high)

    def test_mobile_at_risk_at_721_and_1200_minutes(self) -> None:
        for elapsed in (721, 1200):
            res = assess_connectivity(
                postcode="3082",
                state="VIC",
                outages=[_outage(started_at=_started_minutes_ago(elapsed))],
                now=FIXED_NOW,
            )
            self.assertEqual(res["mobile"]["state"], "at_risk")
            self.assertEqual(
                res["mobile"]["label"],
                "Tower batteries are likely flat. Expect no coverage.",
            )
            self.assertEqual(res["mobile"]["remaining_low_minutes"], 0)
            self.assertEqual(res["mobile"]["remaining_high_minutes"], 0)

    def test_earliest_start_and_estimated_restore_across_multiple_outages(self) -> None:
        earliest_start = "2026-12-07T02:00:00+11:00"
        later_start = "2026-12-07T04:00:00+11:00"
        earliest_restore = "2026-12-07T07:30:00+11:00"
        later_restore = "2026-12-07T09:00:00+11:00"
        outages = [
            _outage(
                outage_id="ausnet:PL-EARLIER",
                kind="planned",
                started_at="2026-12-07T00:30:00+11:00",
                estimated_restore_at="2026-12-07T06:30:00+11:00",
            ),
            _outage(
                outage_id="ausnet:U-2",
                kind="unplanned",
                started_at=later_start,
                estimated_restore_at=earliest_restore,
            ),
            _outage(
                outage_id="ausnet:U-1",
                kind="unplanned",
                started_at=earliest_start,
                estimated_restore_at=later_restore,
            ),
        ]
        res = assess_connectivity(
            postcode="3082",
            state="VIC",
            outages=outages,
            now=FIXED_NOW,
        )
        self.assertTrue(res["power"]["active"])
        self.assertEqual(res["power"]["outages"], 2)
        self.assertEqual(res["power"]["started_at"], earliest_start)
        self.assertEqual(res["power"]["estimated_restore_at"], earliest_restore)
        self.assertEqual(res["power"]["elapsed_minutes"], 245)

    def test_actions_sorted_and_exact_texts(self) -> None:
        res_all = assess_connectivity(
            postcode="3082",
            state="VIC",
            outages=[_outage(started_at=_started_minutes_ago(1200))],
            now=FIXED_NOW,
            has_battery_backup=False,
        )
        self.assertEqual(
            res_all["actions"],
            [
                {
                    "priority": 1,
                    "text": "Your internet is already off. Use mobile data.",
                },
                {
                    "priority": 2,
                    "text": "Charge your phone now. Tower backup is finite.",
                },
                {
                    "priority": 3,
                    "text": (
                        "A landline over nbn will not work. Use a mobile for 000."
                    ),
                },
                {
                    "priority": 4,
                    "text": (
                        "If you need coverage, move towards a town or a major road."
                    ),
                },
            ],
        )

    def test_constants_method_sources_and_handset_note(self) -> None:
        self.assertEqual(
            HOLDOVER,
            {
                "mobile_low_minutes": 180,
                "mobile_high_minutes": 720,
                "nbn_battery_minutes": 300,
            },
        )
        res = assess_connectivity(
            postcode="3082",
            state="VIC",
            outages=[_outage(started_at=_started_minutes_ago(185))],
            now=FIXED_NOW,
        )
        self.assertEqual(res["method"], EXPECTED_METHOD)
        self.assertEqual(res["sources"], SOURCES)
        self.assertEqual(
            res["mobile"]["sources"],
            [SOURCES["mobile_battery"], SOURCES["mobile_hardening"]],
        )
        self.assertEqual(res["mobile"]["note"], EXPECTED_HANDSET_NOTE)
        self.assertEqual(res["mobile"]["holdover_low_minutes"], 180)
        self.assertEqual(res["mobile"]["holdover_high_minutes"], 720)
        self.assertIn("3082", res["note"])


class ConnectivityServerAndCliTests(unittest.TestCase):
    """Verify build_connectivity_payload, GET /api/connectivity, and CLI."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.store = OutageStore(
            db_path=Path(cls._tmp.name) / "outwatch.db",
            latest_path=Path(cls._tmp.name) / "latest.json",
        )
        run_collect(
            store=cls.store,
            fixture_dir=FIXTURES_DIR,
            now=datetime(2026, 12, 7, 6, 5, tzinfo=MELBOURNE_TZ),
            stream=io.StringIO(),
        )
        cls.ctx = ServerContext(
            store=cls.store,
            fixtures_mode=True,
            now_fn=lambda: FIXED_NOW,
        )
        cls.server = create_server(host="127.0.0.1", port=0, context=cls.ctx)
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

    def test_http_connectivity_wa_6000_returns_full_payload(self) -> None:
        code, data = self._get_json("/api/connectivity?postcode=6000")
        self.assertEqual(code, 200)
        for key in (
            "postcode",
            "state",
            "generated_at",
            "sample_data",
            "method",
            "power",
            "fixed_line",
            "mobile",
            "actions",
            "sources",
            "note",
        ):
            self.assertIn(key, data)
        self.assertEqual(data["postcode"], "6000")
        self.assertEqual(data["state"], "WA")
        self.assertTrue(data["sample_data"])
        self.assertTrue(data["power"]["active"])

    def test_http_connectivity_battery_query_param(self) -> None:
        code_on, with_bat = self._get_json("/api/connectivity?postcode=3082&battery=1")
        self.assertEqual(code_on, 200)
        self.assertEqual(with_bat["fixed_line"]["holdover_minutes"], 300)
        self.assertIn(
            with_bat["fixed_line"]["state"],
            {"running_on_battery", "battery_flat"},
        )

        code_other, no_bat = self._get_json(
            "/api/connectivity?postcode=3082&battery=true"
        )
        self.assertEqual(code_other, 200)
        self.assertIsNone(no_bat["fixed_line"]["holdover_minutes"])
        self.assertEqual(no_bat["fixed_line"]["state"], "down")

    def test_http_connectivity_invalid_postcode_returns_400(self) -> None:
        code, body = self._get_json("/api/connectivity?postcode=12")
        self.assertEqual(code, 400)
        self.assertEqual(body, {"error": "Invalid postcode"})

        code_missing, body_missing = self._get_json("/api/connectivity")
        self.assertEqual(code_missing, 400)
        self.assertEqual(body_missing, {"error": "Invalid postcode"})

    def test_http_connectivity_not_collected_and_unknown_postcodes(self) -> None:
        code_nsw, nsw = self._get_json("/api/connectivity?postcode=2000")
        self.assertEqual(code_nsw, 200)
        self.assertFalse(nsw["power"]["active"])
        self.assertEqual(nsw["fixed_line"]["state"], "unknown")
        self.assertEqual(nsw["mobile"]["state"], "unknown")
        self.assertIn("Ausgrid", nsw["note"])
        self.assertIn("not collected", nsw["note"].lower())

        code_unk, unk = self._get_json("/api/connectivity?postcode=9999")
        self.assertEqual(code_unk, 200)
        self.assertFalse(unk["power"]["active"])
        self.assertEqual(unk["fixed_line"]["state"], "unknown")
        self.assertEqual(unk["mobile"]["state"], "unknown")

        code_404, body_404 = self._get_json("/api/nonexistent")
        self.assertEqual(code_404, 404)
        self.assertIn("error", body_404)

    def test_builder_raises_value_error_on_bad_postcode(self) -> None:
        with self.assertRaisesRegex(ValueError, "Invalid postcode"):
            build_connectivity_payload(self.ctx, "abc")

    def test_cli_run_connectivity_text_json_and_invalid(self) -> None:
        buf = io.StringIO()
        rc = run_connectivity(
            self.store,
            "3082",
            has_battery_backup=False,
            as_json=False,
            now=FIXED_NOW,
            stream=buf,
        )
        self.assertEqual(rc, 0)
        text = buf.getvalue()
        self.assertIn("Postcode: 3082 (VIC)", text)
        self.assertIn("Fixed line (nbn): down", text)
        self.assertIn("Mobile:", text)
        self.assertIn("Mobile remaining:", text)
        self.assertIn("Action 1:", text)

        json_buf = io.StringIO()
        rc_json = run_connectivity(
            self.store,
            "3082",
            has_battery_backup=True,
            as_json=True,
            now=FIXED_NOW,
            stream=json_buf,
        )
        self.assertEqual(rc_json, 0)
        parsed = json.loads(json_buf.getvalue())
        self.assertEqual(parsed["postcode"], "3082")
        self.assertEqual(parsed["fixed_line"]["holdover_minutes"], 300)

        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            self.assertEqual(run_connectivity(self.store, "12"), 1)
            self.assertEqual(
                cli_main(["connectivity", "--postcode", "12"]),
                1,
            )
        self.assertIn("Invalid postcode", err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
