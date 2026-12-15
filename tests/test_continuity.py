"""Tests for outageproof small-business continuity assessment (pure module)."""

from __future__ import annotations

import ast
import contextlib
import copy
import io
import json
import math
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from outwatch.cli import main as cli_main
from outwatch.cli import run_collect, run_continuity
from outwatch.continuity import (
    ASSETS,
    HOLD_MINUTES,
    PRESETS,
    SOURCES,
    assess_continuity,
    parse_stock,
)
from outwatch.estimate import format_duration
from outwatch.normalize import MELBOURNE_TZ, Outage
from outwatch.server import (
    ServerContext,
    build_continuity_payload,
    create_server,
)
from outwatch.store import OutageStore

FIXTURES_DIR = Path(__file__).parent / "fixtures"
FIXED_NOW = datetime.fromisoformat("2026-12-07T06:05:00+11:00")
CONTINUITY_PATH = Path(__file__).resolve().parent.parent / "outwatch" / "continuity.py"


def _outage(
    *,
    outage_id: str = "ausnet:INCD-1-U",
    kind: str = "unplanned",
    started_at: str | None = "2026-12-07T05:05:00+11:00",
    estimated_restore_at: str | None = "2026-12-07T09:00:00+11:00",
    suburbs: list[str] | None = None,
    postcodes: list[str] | None = None,
) -> dict[str, Any]:
    """Build one normalised outage record dict for continuity tests."""
    return {
        "id": outage_id,
        "network_id": "ausnet",
        "network_name": "AusNet Services",
        "kind": kind,
        "status": "Crews responding" if kind == "unplanned" else "Scheduled",
        "status_raw": "RESPONDING" if kind == "unplanned" else "SCHEDULED",
        "cause": "Storm",
        "suburbs": ["MILL PARK"] if suburbs is None else suburbs,
        "postcodes": ["3082"] if postcodes is None else postcodes,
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
    """Return an ISO timestamp with offset `minutes` before `now`."""
    return (now - timedelta(minutes=minutes)).isoformat(timespec="seconds")


def _planned_in(
    minutes_ahead: int,
    *,
    duration_minutes: int | None = 180,
    now: datetime = FIXED_NOW,
    suburbs: list[str] | None = None,
    postcodes: list[str] | None = None,
) -> dict[str, Any]:
    """Build one planned outage record starting `minutes_ahead` after `now`."""
    start = now + timedelta(minutes=minutes_ahead)
    end_iso = (
        (start + timedelta(minutes=duration_minutes)).isoformat(timespec="seconds")
        if duration_minutes is not None
        else None
    )
    return _outage(
        outage_id="ausnet:PL-1",
        kind="planned",
        started_at=start.isoformat(timespec="seconds"),
        estimated_restore_at=end_iso,
        suburbs=suburbs,
        postcodes=postcodes,
    )


def _history_totals(
    *,
    outages: int = 12,
    median_minutes: int | None = 190,
    p90_minutes: int | None = 400,
    confidence: str | None = None,
) -> dict[str, Any]:
    """Build a history_totals dict matching suburb_history totals."""
    data: dict[str, Any] = {
        "outages": outages,
        "median_minutes": median_minutes,
        "p10_minutes": 45 if median_minutes is not None else None,
        "p90_minutes": p90_minutes,
        "longest_minutes": p90_minutes,
        "median_label": (
            format_duration(median_minutes)
            if median_minutes is not None
            else None
        ),
        "top_cause": "weather" if outages else None,
    }
    if confidence is not None:
        data["confidence"] = confidence
    return data


class ContinuityPureTests(unittest.TestCase):
    """Verify pure continuity constants, parse_stock, and assess_continuity."""

    def test_parse_stock_happy_path_whitespace_rounding_and_duplicates(self) -> None:
        self.assertEqual(parse_stock(None), {})
        self.assertEqual(parse_stock(""), {})
        self.assertEqual(parse_stock("   "), {})
        parsed = parse_stock(
            " chilled_display:2400 , freezer_half: 1800.456 , "
            "chilled_display:2500.5 , pos:0 , cold_room:1000000 "
        )
        self.assertEqual(
            parsed,
            {
                "chilled_display": 2500.5,
                "freezer_half": 1800.46,
                "pos": 0.0,
                "cold_room": 1000000.0,
            },
        )

    def test_parse_stock_rejects_missing_colon(self) -> None:
        with self.assertRaisesRegex(
            ValueError, r"^Invalid stock entry: chilled_display$"
        ):
            parse_stock("chilled_display")

    def test_parse_stock_rejects_unknown_asset_id(self) -> None:
        with self.assertRaisesRegex(
            ValueError, r"^Invalid stock entry: espresso_machine:500$"
        ):
            parse_stock("chilled_display:100,espresso_machine:500")

    def test_parse_stock_rejects_non_numeric_value(self) -> None:
        for bad in ("pos:abc", "pos:", "pos:10:20"):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(
                    ValueError, f"^Invalid stock entry: {bad}$"
                ):
                    parse_stock(bad)

    def test_parse_stock_rejects_negative_value(self) -> None:
        with self.assertRaisesRegex(ValueError, r"^Invalid stock entry: pos:-1$"):
            parse_stock("pos:-1")
        with self.assertRaisesRegex(
            ValueError, r"^Invalid stock entry: chilled_display:-0\.01$"
        ):
            parse_stock("chilled_display:-0.01")

    def test_parse_stock_rejects_non_finite_and_over_limit_values(self) -> None:
        for bad in ("pos:nan", "pos:inf", "pos:-inf", "pos:1000000.01", "pos:2000000"):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(
                    ValueError, f"^Invalid stock entry: {bad}$"
                ):
                    parse_stock(bad)

    def test_cold_chain_all_four_states_in_active_mode(self) -> None:
        # At 240 min elapsed: chilled_display (hold 240) -> at_risk (0),
        # freezer_half (hold 1440) -> safe (1200), medicine_fridge -> unknown.
        res_limit = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="pharmacy",
            stock={
                "chilled_display": 1200,
                "medicine_fridge": 3500,
                "freezer_half": 900,
            },
            outages=[_outage(started_at=_started_minutes_ago(240))],
            planned=[],
            history_totals=None,
            now=FIXED_NOW,
        )
        by_id = {item["id"]: item for item in res_limit["assets"]}
        self.assertEqual(res_limit["mode"], "active")
        self.assertEqual(by_id["chilled_display"]["state"], "at_risk")
        self.assertEqual(by_id["chilled_display"]["state_label"], "At the limit")
        self.assertEqual(by_id["chilled_display"]["fails_in_minutes"], 0)
        self.assertEqual(by_id["chilled_display"]["fails_in_label"], "0 m")

        self.assertEqual(by_id["freezer_half"]["state"], "safe")
        self.assertEqual(by_id["freezer_half"]["state_label"], "Safe for now")
        self.assertEqual(by_id["freezer_half"]["fails_in_minutes"], 1200)
        self.assertEqual(by_id["freezer_half"]["fails_in_label"], "20 h")

        self.assertEqual(by_id["medicine_fridge"]["state"], "unknown")
        self.assertEqual(
            by_id["medicine_fridge"]["state_label"], "No published hold time"
        )
        self.assertIsNone(by_id["medicine_fridge"]["fails_in_minutes"])
        self.assertEqual(by_id["medicine_fridge"]["fails_in_label"], "Unknown")

        # At 300 min elapsed: chilled_display (hold 240) -> lost (-60).
        res_lost = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="generic",
            stock={"chilled_display": 2400},
            outages=[_outage(started_at=_started_minutes_ago(300))],
            planned=[],
            history_totals=None,
            now=FIXED_NOW,
        )
        chilled = {item["id"]: item for item in res_lost["assets"]}["chilled_display"]
        self.assertEqual(chilled["state"], "lost")
        self.assertEqual(chilled["state_label"], "Past the limit, discard")
        self.assertEqual(chilled["fails_in_minutes"], -60)
        self.assertEqual(chilled["fails_in_label"], "-1 h")
        self.assertEqual(res_lost["risk"]["value_lost_aud"], 2400.0)

    def test_cold_chain_safe_and_at_risk_paths_in_scheduled_mode(self) -> None:
        # 6-hour (360 min) planned window in 120 min:
        # chilled_display (hold 240 <= 360) -> at_risk,
        # freezer_half (hold 1440 > 360) -> safe,
        # medicine_fridge (hold None) -> unknown.
        res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="generic",
            stock={
                "chilled_display": 2400,
                "freezer_half": 1800,
                "medicine_fridge": 1500,
            },
            outages=[],
            planned=[_planned_in(120, duration_minutes=360)],
            history_totals=None,
            now=FIXED_NOW,
        )
        self.assertEqual(res["mode"], "scheduled")
        by_id = {item["id"]: item for item in res["assets"]}
        self.assertEqual(by_id["chilled_display"]["state"], "at_risk")
        self.assertEqual(by_id["chilled_display"]["state_label"], "At the limit")
        self.assertEqual(by_id["chilled_display"]["fails_in_minutes"], 360)
        self.assertEqual(by_id["freezer_half"]["state"], "safe")
        self.assertEqual(by_id["freezer_half"]["state_label"], "Safe for now")
        self.assertEqual(by_id["freezer_half"]["fails_in_minutes"], 1560)
        self.assertEqual(by_id["medicine_fridge"]["state"], "unknown")
        self.assertEqual(res["risk"]["value_at_risk_aud"], 2400.0)
        self.assertEqual(res["risk"]["value_lost_aud"], 0.0)
        self.assertEqual(res["risk"]["value_unquantified_aud"], 1500.0)

        # Short 2-hour window or missing end time keeps chilled_display safe.
        for duration in (120, None):
            with self.subTest(duration=duration):
                short_res = assess_continuity(
                    postcode="3082",
                    state="VIC",
                    preset="generic",
                    stock={"chilled_display": 2400},
                    outages=[],
                    planned=[_planned_in(120, duration_minutes=duration)],
                    history_totals=None,
                    now=FIXED_NOW,
                )
                item = {a["id"]: a for a in short_res["assets"]}["chilled_display"]
                self.assertEqual(item["state"], "safe")
                self.assertEqual(short_res["risk"]["value_at_risk_aud"], 0.0)

    def test_dependency_lines_off_in_active_and_on_in_scheduled_and_clear(
        self,
    ) -> None:
        stock = {"security_alarm": 0}
        active_res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="office",
            stock=stock,
            outages=[_outage(started_at=_started_minutes_ago(45))],
            planned=[],
            history_totals=None,
            now=FIXED_NOW,
        )
        for item in active_res["assets"]:
            self.assertEqual(item["category"], "dependency")
            self.assertEqual(item["state"], "off")
            self.assertEqual(item["state_label"], "Off")
            self.assertEqual(item["fails_in_minutes"], 0)
            self.assertEqual(item["fails_in_label"], "0 m")
            self.assertIsNone(item["source"])

        for mode_expected, planned_list in (
            ("scheduled", [_planned_in(240)]),
            ("clear", []),
        ):
            with self.subTest(mode=mode_expected):
                res = assess_continuity(
                    postcode="3082",
                    state="VIC",
                    preset="office",
                    stock=stock,
                    outages=[],
                    planned=planned_list,
                    history_totals=None,
                    now=FIXED_NOW,
                )
                self.assertEqual(res["mode"], mode_expected)
                for item in res["assets"]:
                    self.assertEqual(item["state"], "on")
                    self.assertEqual(item["state_label"], "On")
                    self.assertEqual(item["fails_in_minutes"], 0)

    def test_medicine_fridge_is_unknown_and_lands_in_unquantified_bucket(self) -> None:
        res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="pharmacy",
            stock={"medicine_fridge": 4250.555, "chilled_display": 300},
            outages=[_outage(started_at=_started_minutes_ago(600))],
            planned=[],
            history_totals=_history_totals(outages=12, median_minutes=300),
            now=FIXED_NOW,
        )
        med = {item["id"]: item for item in res["assets"]}["medicine_fridge"]
        self.assertEqual(med["state"], "unknown")
        self.assertIsNone(med["hold_minutes"])
        self.assertEqual(med["hold_label"], "Unknown")
        self.assertIsNone(med["fails_in_minutes"])
        self.assertEqual(med["fails_in_label"], "Unknown")
        self.assertEqual(med["source"], SOURCES["vaccine"])
        self.assertEqual(res["risk"]["value_unquantified_aud"], 4250.56)
        self.assertEqual(res["risk"]["value_lost_aud"], 300.0)
        self.assertEqual(res["risk"]["value_projected_aud"], 300.0)

    def test_value_projected_zero_when_history_missing_or_insufficient(self) -> None:
        for totals in (
            None,
            {},
            _history_totals(outages=2, median_minutes=None),
            {"outages": 2, "median_minutes": 500, "p90_minutes": 900},
            {
                "outages": 10,
                "median_minutes": 500,
                "p90_minutes": 900,
                "confidence": "insufficient",
            },
        ):
            with self.subTest(totals=totals):
                res = assess_continuity(
                    postcode="3082",
                    state="VIC",
                    preset="cafe",
                    stock={"chilled_display": 2400, "freezer_half": 1800},
                    outages=[],
                    planned=[],
                    history_totals=totals,
                    now=FIXED_NOW,
                )
                self.assertEqual(res["outage_clock"]["confidence"], "insufficient")
                self.assertIsNone(res["outage_clock"]["median_minutes"])
                self.assertEqual(res["risk"]["value_projected_aud"], 0.0)

        # When confident and median > 240 but <= 1440, only chilled/hot are projected.
        res_ok = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="cafe",
            stock={
                "chilled_display": 2400.124,
                "hot_holding": 600.125,
                "freezer_half": 1800,
            },
            outages=[],
            planned=[],
            history_totals=_history_totals(outages=10, median_minutes=300),
            now=FIXED_NOW,
        )
        self.assertEqual(res_ok["outage_clock"]["confidence"], "ok")
        self.assertEqual(res_ok["risk"]["value_projected_aud"], 3000.24)

    def test_active_beats_scheduled_when_both_present(self) -> None:
        res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="cafe",
            stock={"chilled_display": 1000},
            outages=[_outage(started_at=_started_minutes_ago(90))],
            planned=[_planned_in(1440, duration_minutes=360)],
            history_totals=None,
            now=FIXED_NOW,
        )
        self.assertEqual(res["mode"], "active")
        self.assertTrue(res["power"]["active"])
        self.assertIsNotNone(res["next_planned"])
        self.assertEqual(res["next_planned"]["minutes_to_start"], 1440)

    def test_planned_record_alone_in_outages_never_sets_mode_active(self) -> None:
        planned_in_outages = [
            _outage(
                outage_id="ausnet:PL-1",
                kind="planned",
                started_at=_started_minutes_ago(60),
            )
        ]
        res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="generic",
            stock={"chilled_display": 1000},
            outages=planned_in_outages,
            planned=[],
            history_totals=None,
            now=FIXED_NOW,
        )
        self.assertEqual(res["mode"], "clear")
        self.assertFalse(res["power"]["active"])
        self.assertEqual(res["power"]["outages"], 0)
        self.assertIsNone(res["power"]["started_at"])
        self.assertIsNone(res["power"]["elapsed_minutes"])

    def test_purity_determinism_no_mutation_and_forbidden_imports(self) -> None:
        outages = [_outage(started_at=_started_minutes_ago(120))]
        planned = [_planned_in(600, duration_minutes=300)]
        stock = {"chilled_display": 2400.0, "cold_room": 500.0}
        history = _history_totals(outages=12, median_minutes=300)

        snap_outages = copy.deepcopy(outages)
        snap_planned = copy.deepcopy(planned)
        snap_stock = copy.deepcopy(stock)
        snap_history = copy.deepcopy(history)

        first = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="cafe",
            stock=stock,
            outages=outages,
            planned=planned,
            history_totals=history,
            now=FIXED_NOW,
        )
        second = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="cafe",
            stock=stock,
            outages=outages,
            planned=planned,
            history_totals=history,
            now=FIXED_NOW,
        )
        self.assertEqual(first, second)
        self.assertEqual(outages, snap_outages)
        self.assertEqual(planned, snap_planned)
        self.assertEqual(stock, snap_stock)
        self.assertEqual(history, snap_history)
        self.assertNotIn("sample_data", first)

        # Static import check: never imports store, server, ics, or socket.
        tree = ast.parse(CONTINUITY_PATH.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        for forbidden in (
            "outwatch.store",
            "outwatch.server",
            "outwatch.ics",
            "socket",
        ):
            self.assertNotIn(forbidden, imported)

    def test_note_text_for_all_three_modes_and_no_currency_symbol(self) -> None:
        active_res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="cafe",
            stock={"chilled_display": 2400},
            outages=[_outage(started_at=_started_minutes_ago(300))],
            planned=[],
            history_totals=None,
            now=FIXED_NOW,
        )
        self.assertIn("3082", active_res["note"])
        self.assertIn("no power for 300 minutes", active_res["note"])
        self.assertIn("2400 dollars", active_res["note"])
        self.assertNotIn("$", active_res["note"])

        sched_res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="generic",
            stock={"freezer_half": 1800},
            outages=[],
            planned=[_planned_in(4320, duration_minutes=1500)],
            history_totals=None,
            now=FIXED_NOW,
        )
        self.assertIn("3082", sched_res["note"])
        self.assertIn("planned interruption in 3 days", sched_res["note"])
        self.assertIn("1800 dollars", sched_res["note"])
        self.assertNotIn("$", sched_res["note"])

        clear_res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="cafe",
            stock={},
            outages=[],
            planned=[],
            history_totals=_history_totals(outages=12, median_minutes=190),
            now=FIXED_NOW,
        )
        self.assertIn("3082", clear_res["note"])
        self.assertIn("no outage on record", clear_res["note"])
        self.assertIn("3 hours 10 minutes", clear_res["note"])
        self.assertNotIn("$", clear_res["note"])

    def test_naive_now_is_treated_as_utc(self) -> None:
        naive_now = datetime(2026, 12, 7, 10, 0, 0)
        utc_start = "2026-12-07T08:00:00Z"
        res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="generic",
            stock={},
            outages=[_outage(started_at=utc_start)],
            planned=[],
            history_totals=None,
            now=naive_now,
        )
        self.assertEqual(
            res["generated_at"],
            datetime(2026, 12, 7, 10, 0, 0, tzinfo=timezone.utc).isoformat(
                timespec="seconds"
            ),
        )
        self.assertEqual(res["power"]["elapsed_minutes"], 120)

    def test_missing_or_future_start_time_handling(self) -> None:
        future_start = (FIXED_NOW + timedelta(minutes=30)).isoformat(timespec="seconds")
        future_res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="generic",
            stock={"chilled_display": 500},
            outages=[_outage(started_at=future_start)],
            planned=[],
            history_totals=None,
            now=FIXED_NOW,
        )
        self.assertEqual(future_res["power"]["elapsed_minutes"], 0)

        missing_res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="generic",
            stock={"chilled_display": 500},
            outages=[_outage(started_at=None)],
            planned=[],
            history_totals=None,
            now=FIXED_NOW,
        )
        self.assertEqual(missing_res["mode"], "active")
        self.assertIsNone(missing_res["power"]["elapsed_minutes"])
        chilled = {a["id"]: a for a in missing_res["assets"]}["chilled_display"]
        self.assertEqual(chilled["state"], "unknown")
        self.assertIsNone(chilled["fails_in_minutes"])
        self.assertEqual(missing_res["timeline"], [])

    def test_multiple_unplanned_outages_pick_earliest_start_and_restore(self) -> None:
        early_start = "2026-12-07T02:00:00+11:00"
        late_start = "2026-12-07T04:00:00+11:00"
        early_restore = "2026-12-07T07:30:00+11:00"
        late_restore = "2026-12-07T09:00:00+11:00"
        res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="generic",
            stock={},
            outages=[
                _outage(
                    outage_id="ausnet:PL-EARLY",
                    kind="planned",
                    started_at="2026-12-07T00:30:00+11:00",
                    estimated_restore_at="2026-12-07T06:30:00+11:00",
                ),
                _outage(
                    outage_id="ausnet:U-2",
                    started_at=late_start,
                    estimated_restore_at=early_restore,
                ),
                _outage(
                    outage_id="ausnet:U-1",
                    started_at=early_start,
                    estimated_restore_at=late_restore,
                ),
            ],
            planned=[],
            history_totals=None,
            now=FIXED_NOW,
        )
        self.assertEqual(res["power"]["outages"], 2)
        self.assertEqual(res["power"]["started_at"], early_start)
        self.assertEqual(res["power"]["estimated_restore_at"], early_restore)
        self.assertEqual(res["power"]["elapsed_minutes"], 245)

    def test_planned_selection_skips_past_records_and_formats_summary(self) -> None:
        past = _planned_in(-60, suburbs=["EPPING"])
        first_future = _planned_in(
            90, duration_minutes=180, suburbs=["MILL PARK", "BUNDOORA"]
        )
        later_future = _planned_in(300, suburbs=["LALOR"])
        res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="generic",
            stock={},
            outages=[],
            planned=[past, first_future, later_future],
            history_totals=None,
            now=FIXED_NOW,
        )
        self.assertEqual(res["mode"], "scheduled")
        self.assertIsNotNone(res["next_planned"])
        self.assertEqual(res["next_planned"]["minutes_to_start"], 90)
        self.assertEqual(
            res["next_planned"]["summary"],
            "Planned power interruption - MILL PARK (and 1 more)",
        )

        # Fallback summary with postcodes only and with neither.
        pc_only = _planned_in(30, suburbs=[], postcodes=["3082"])
        res_pc = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="generic",
            stock={},
            outages=[],
            planned=[pc_only],
            history_totals=None,
            now=FIXED_NOW,
        )
        self.assertEqual(
            res_pc["next_planned"]["summary"],
            "Planned power interruption - 3082",
        )

    def test_preset_defaults_extra_stock_lines_and_validation_errors(self) -> None:
        res_default = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="",
            stock={"cold_room": 1500},
            outages=[],
            planned=[],
            history_totals=None,
            now=FIXED_NOW,
        )
        self.assertEqual(res_default["business"]["preset"], "generic")
        self.assertEqual(res_default["business"]["label"], "Generic small business")
        self.assertEqual(res_default["business"]["assets"], 4)
        self.assertEqual(
            [item["id"] for item in res_default["preset_assets"]],
            ["chilled_display", "freezer_half", "pos"],
        )
        self.assertEqual(
            [item["id"] for item in res_default["assets"]],
            ["chilled_display", "freezer_half", "pos", "cold_room"],
        )

        with self.assertRaisesRegex(ValueError, r"^Unknown preset: nope$"):
            assess_continuity(
                postcode="3082",
                state="VIC",
                preset="nope",
                stock={},
                outages=[],
                planned=[],
                history_totals=None,
                now=FIXED_NOW,
            )

        with self.assertRaisesRegex(ValueError, r"Invalid stock entry"):
            assess_continuity(
                postcode="3082",
                state="VIC",
                preset="cafe",
                stock={"bad_asset": 100.0},
                outages=[],
                planned=[],
                history_totals=None,
                now=FIXED_NOW,
            )

    def test_actions_active_mode_rules_and_priority_order(self) -> None:
        res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="cafe",
            stock={"medicine_fridge": 1000, "chilled_display": 2000},
            outages=[_outage(started_at=_started_minutes_ago(300))],
            planned=[],
            history_totals=None,
            now=FIXED_NOW,
        )
        actions = res["actions"]
        priorities = [a["priority"] for a in actions]
        self.assertEqual(priorities, sorted(priorities))
        self.assertLessEqual(len(actions), 8)
        texts = [a["text"] for a in actions]
        self.assertTrue(any("vaccines" in t for t in texts))
        self.assertTrue(any("Discard chilled food" in t for t in texts))
        self.assertTrue(any("door shut" in t for t in texts))
        self.assertTrue(any("Card payments are down" in t for t in texts))
        self.assertTrue(any("coldest unit" in t for t in texts))

        # History must never change the action list.
        res_with_history = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="cafe",
            stock={"medicine_fridge": 1000, "chilled_display": 2000},
            outages=[_outage(started_at=_started_minutes_ago(300))],
            planned=[],
            history_totals=_history_totals(outages=20, median_minutes=500),
            now=FIXED_NOW,
        )
        self.assertEqual(res["actions"], res_with_history["actions"])

    def test_actions_scheduled_and_clear_modes(self) -> None:
        # <= 120 minutes fires all three scheduled rules.
        soon = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="cafe",
            stock={},
            outages=[],
            planned=[_planned_in(90)],
            history_totals=None,
            now=FIXED_NOW,
        )
        self.assertEqual(
            [a["priority"] for a in soon["actions"]],
            [2, 3, 4],
        )
        self.assertEqual(
            [a["when"] for a in soon["actions"]],
            ["before_start", "before_start", "at_start"],
        )

        # > 1440 minutes fires only rule 8 (print plan).
        far = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="cafe",
            stock={},
            outages=[],
            planned=[_planned_in(2880)],
            history_totals=None,
            now=FIXED_NOW,
        )
        self.assertEqual([a["priority"] for a in far["actions"]], [4])

        # Clear mode: cafe gets rules 9 and 10; office (no cold chain) gets rule 10.
        clear_cafe = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="cafe",
            stock={},
            outages=[],
            planned=[],
            history_totals=None,
            now=FIXED_NOW,
        )
        self.assertEqual([a["priority"] for a in clear_cafe["actions"]], [5, 6])

        clear_office = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="office",
            stock={},
            outages=[],
            planned=[],
            history_totals=None,
            now=FIXED_NOW,
        )
        self.assertEqual([a["priority"] for a in clear_office["actions"]], [6])

    def test_timeline_active_scheduled_clear_and_caps(self) -> None:
        all_cold = {
            "chilled_display": 100,
            "cold_room": 100,
            "freezer_full": 100,
            "freezer_half": 100,
            "hot_holding": 100,
            "medicine_fridge": 100,
        }
        active_res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="cafe",
            stock=all_cold,
            outages=[_outage(started_at=_started_minutes_ago(60))],
            planned=[],
            history_totals=None,
            now=FIXED_NOW,
        )
        tl_active = active_res["timeline"]
        self.assertEqual(len(tl_active), 6)
        self.assertEqual(
            tl_active[0],
            {"at_minutes": 60, "at_label": "1 h", "text": "Now"},
        )
        self.assertEqual(
            [e["at_minutes"] for e in tl_active],
            sorted(e["at_minutes"] for e in tl_active),
        )
        self.assertFalse(any("Medicine fridge" in e["text"] for e in tl_active))

        sched_res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="cafe",
            stock=all_cold,
            outages=[],
            planned=[_planned_in(120)],
            history_totals=None,
            now=FIXED_NOW,
        )
        tl_sched = sched_res["timeline"]
        self.assertLessEqual(len(tl_sched), 8)
        self.assertEqual(
            tl_sched[0],
            {"at_minutes": 0, "at_label": "0 m", "text": "Now"},
        )
        self.assertEqual(
            tl_sched[1],
            {"at_minutes": 120, "at_label": "2 h", "text": "Power off"},
        )
        self.assertEqual(tl_sched[2]["at_minutes"], 360)
        self.assertTrue(tl_sched[2]["text"].endswith(": past the limit"))

        clear_res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="cafe",
            stock=all_cold,
            outages=[],
            planned=[],
            history_totals=None,
            now=FIXED_NOW,
        )
        self.assertEqual(clear_res["timeline"], [])

    def test_constants_sources_and_payload_contract(self) -> None:
        self.assertEqual(len(HOLD_MINUTES), 10)
        self.assertEqual(len(ASSETS), 10)
        self.assertEqual(len(PRESETS), 7)
        self.assertEqual(set(HOLD_MINUTES), set(ASSETS))

        for asset_id, defn in ASSETS.items():
            self.assertEqual(defn["id"], asset_id)
            self.assertEqual(defn["hold_minutes"], HOLD_MINUTES[asset_id])
            if defn["category"] == "cold_chain":
                self.assertIn(defn["source_key"], SOURCES)

        for preset_id, preset_def in PRESETS.items():
            self.assertTrue(preset_def["label"])
            for asset_id in preset_def["assets"]:
                self.assertIn(asset_id, ASSETS, msg=f"preset {preset_id}")

        res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="butcher",
            stock={"cold_room": 5000.333},
            outages=[],
            planned=[],
            history_totals=_history_totals(outages=8, median_minutes=200),
            now=FIXED_NOW,
        )
        expected_keys = {
            "postcode",
            "state",
            "generated_at",
            "mode",
            "method",
            "business",
            "preset_assets",
            "power",
            "next_planned",
            "outage_clock",
            "assets",
            "risk",
            "actions",
            "timeline",
            "sources",
            "note",
        }
        self.assertEqual(set(res), expected_keys)
        self.assertEqual(res["sources"], SOURCES)
        self.assertEqual(res["risk"]["currency"], "AUD")
        self.assertTrue(math.isfinite(res["risk"]["value_projected_aud"]))
        for item in res["assets"]:
            if item["hold_minutes"] is not None and item["hold_minutes"] > 0:
                self.assertIn(item["source"], SOURCES.values())

    def test_clear_mode_cold_chain_fails_in_equals_hold_minutes(self) -> None:
        res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="bakery",
            stock={"chilled_display": 800, "freezer_full": 2200, "hot_holding": 350},
            outages=[],
            planned=[],
            history_totals=None,
            now=FIXED_NOW,
        )
        self.assertEqual(res["mode"], "clear")
        by_id = {item["id"]: item for item in res["assets"]}
        self.assertEqual(by_id["chilled_display"]["fails_in_minutes"], 240)
        self.assertEqual(by_id["chilled_display"]["fails_in_label"], "4 h")
        self.assertEqual(by_id["chilled_display"]["state"], "safe")
        self.assertEqual(by_id["freezer_full"]["fails_in_minutes"], 2880)
        self.assertEqual(by_id["freezer_full"]["fails_in_label"], "2 d")
        self.assertEqual(by_id["hot_holding"]["fails_in_minutes"], 240)
        self.assertEqual(by_id["pos"]["fails_in_minutes"], 0)
        self.assertEqual(by_id["pos"]["state"], "on")

    def test_outage_clock_early_confidence_and_default_null_shape(self) -> None:
        res_empty = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="generic",
            stock={},
            outages=[],
            planned=[],
            history_totals=None,
            now=FIXED_NOW,
        )
        self.assertEqual(
            res_empty["outage_clock"],
            {
                "median_minutes": None,
                "p90_minutes": None,
                "confidence": "insufficient",
                "confidence_label": "No completed outages on record",
                "window_days": 365,
            },
        )

        res_early = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="grocer",
            stock={"chilled_display": 1500, "freezer_full": 4000},
            outages=[],
            planned=[],
            history_totals=_history_totals(
                outages=4, median_minutes=260, p90_minutes=500
            ),
            now=FIXED_NOW,
        )
        self.assertEqual(res_early["outage_clock"]["confidence"], "early")
        self.assertEqual(res_early["outage_clock"]["median_minutes"], 260)
        self.assertEqual(res_early["outage_clock"]["p90_minutes"], 500)
        self.assertIn(
            "4 completed outages",
            res_early["outage_clock"]["confidence_label"],
        )
        self.assertEqual(res_early["risk"]["value_projected_aud"], 1500.0)

    def test_all_money_values_rounded_to_two_decimals(self) -> None:
        res = assess_continuity(
            postcode="3082",
            state="VIC",
            preset="pharmacy",
            stock={
                "chilled_display": 100.126,
                "medicine_fridge": 200.444,
                "cold_room": 300.555,
            },
            outages=[_outage(started_at=_started_minutes_ago(240))],
            planned=[],
            history_totals=_history_totals(outages=10, median_minutes=300),
            now=FIXED_NOW,
        )
        by_id = {item["id"]: item for item in res["assets"]}
        self.assertEqual(by_id["chilled_display"]["value_aud"], 100.13)
        self.assertEqual(by_id["medicine_fridge"]["value_aud"], 200.44)
        self.assertEqual(by_id["cold_room"]["value_aud"], 300.56)
        self.assertEqual(res["risk"]["value_at_risk_aud"], 400.69)
        self.assertEqual(res["risk"]["value_unquantified_aud"], 200.44)
        self.assertEqual(res["risk"]["value_projected_aud"], 400.69)


class ContinuityApiAndCliTests(unittest.TestCase):
    """Verify build_continuity_payload, GET /api/continuity, and CLI."""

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

    def _store_with_outages(
        self, outages: list[dict[str, Any]]
    ) -> tuple[tempfile.TemporaryDirectory[str], ServerContext]:
        tmp = tempfile.TemporaryDirectory()
        store = OutageStore(
            db_path=Path(tmp.name) / "outwatch.db",
            latest_path=Path(tmp.name) / "latest.json",
        )
        store.init_db()
        store.replace_postcodes(
            "VIC", [("3082", "MILL PARK", "AusNet Services", "VIC")]
        )
        store.record_snapshot(
            network_id="ausnet",
            fetched_at=FIXED_NOW.isoformat(timespec="seconds"),
            ok=True,
            outages=[Outage.from_dict(rec) for rec in outages],
        )
        ctx = ServerContext(
            store=store,
            fixtures_mode=True,
            now_fn=lambda: FIXED_NOW,
        )
        return tmp, ctx

    def test_builder_active_unplanned_returns_spec_17_8_keys(self) -> None:
        tmp, ctx = self._store_with_outages(
            [_outage(started_at=_started_minutes_ago(90))]
        )
        try:
            payload = build_continuity_payload(
                ctx,
                "3082",
                preset="cafe",
                stock="chilled_display:2400,freezer_half:1800",
            )
        finally:
            tmp.cleanup()
        expected_order = [
            "postcode",
            "state",
            "generated_at",
            "sample_data",
            "mode",
            "method",
            "business",
            "preset_assets",
            "power",
            "next_planned",
            "outage_clock",
            "assets",
            "risk",
            "actions",
            "timeline",
            "sources",
            "note",
        ]
        self.assertEqual(list(payload.keys()), expected_order)
        self.assertEqual(payload["mode"], "active")
        self.assertTrue(payload["sample_data"])
        self.assertTrue(payload["power"]["active"])
        self.assertEqual(payload["power"]["outages"], 1)

    def test_builder_invalid_postcode_raises_value_error(self) -> None:
        for bad in ("12", "abc", ""):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, r"^Invalid postcode$"):
                    build_continuity_payload(self.ctx, bad)

    def test_builder_unknown_preset_raises_exact_message(self) -> None:
        with self.assertRaisesRegex(ValueError, r"^Unknown preset: nope$"):
            build_continuity_payload(self.ctx, "3082", preset="nope")

    def test_builder_malformed_stock_raises_value_error(self) -> None:
        for bad in ("pos:abc", "chilled_display", "bad_asset:100"):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, r"Invalid stock entry"):
                    build_continuity_payload(self.ctx, "3082", stock=bad)

    def test_builder_not_collected_postcode_clear_and_names_network(self) -> None:
        payload = build_continuity_payload(self.ctx, "2000", preset="")
        self.assertEqual(payload["mode"], "clear")
        self.assertEqual(payload["business"]["preset"], "generic")
        self.assertIsNone(payload["outage_clock"]["median_minutes"])
        self.assertIn("Ausgrid", payload["note"])
        self.assertIn("not collected", payload["note"].lower())

        unk = build_continuity_payload(self.ctx, "9999")
        self.assertEqual(unk["mode"], "clear")
        self.assertIsNone(unk["outage_clock"]["median_minutes"])
        self.assertIn("9999", unk["note"])

    def test_builder_planned_record_produces_scheduled_mode(self) -> None:
        tmp, ctx = self._store_with_outages(
            [_planned_in(120, duration_minutes=300)]
        )
        try:
            payload = build_continuity_payload(
                ctx, "3082", preset="cafe", stock="chilled_display:2400"
            )
        finally:
            tmp.cleanup()
        self.assertEqual(payload["mode"], "scheduled")
        self.assertIsNotNone(payload["next_planned"])
        self.assertEqual(payload["next_planned"]["minutes_to_start"], 120)

    def test_cli_run_continuity_text_prints_assets_and_actions(self) -> None:
        buf = io.StringIO()
        rc = run_continuity(
            self.store,
            "3082",
            preset="cafe",
            stock="chilled_display:2400,freezer_half:1800",
            as_json=False,
            now=FIXED_NOW,
            stream=buf,
        )
        self.assertEqual(rc, 0)
        text = buf.getvalue()
        self.assertIn(
            "Continuity plan for 3082 (VIC), preset Cafe or restaurant", text
        )
        self.assertIn("Mode: Power is out now", text)
        self.assertIn("Chilled display", text)
        self.assertIn("2400.00 AUD", text)
        self.assertIn("Freezer, half full", text)
        self.assertIn("1800.00 AUD", text)
        self.assertIn("Value at risk", text)
        self.assertIn("Actions", text)
        self.assertIn("  1. ", text)

    def test_cli_run_continuity_json_prints_valid_dict_with_mode(self) -> None:
        buf = io.StringIO()
        rc = run_continuity(
            self.store,
            "3082",
            preset="cafe",
            stock="chilled_display:2400",
            as_json=True,
            now=FIXED_NOW,
            stream=buf,
        )
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertIsInstance(parsed, dict)
        self.assertIn("mode", parsed)
        self.assertEqual(parsed["postcode"], "3082")
        self.assertEqual(parsed["business"]["preset"], "cafe")

    def test_cli_run_continuity_bad_postcode_exits_1(self) -> None:
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            self.assertEqual(
                run_continuity(self.store, "12", now=FIXED_NOW), 1
            )
            self.assertEqual(
                cli_main(["continuity", "--postcode", "12"]), 1
            )
        self.assertIn("Invalid postcode", err_buf.getvalue())

    def test_cli_run_continuity_bad_preset_exits_1(self) -> None:
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            self.assertEqual(
                run_continuity(
                    self.store, "3082", preset="nope", now=FIXED_NOW
                ),
                1,
            )
            self.assertEqual(
                cli_main(
                    ["continuity", "--postcode", "3082", "--preset", "nope"]
                ),
                1,
            )
        self.assertIn("Unknown preset: nope", err_buf.getvalue())

    def test_cli_run_continuity_bad_stock_exits_1(self) -> None:
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            self.assertEqual(
                run_continuity(
                    self.store, "3082", stock="pos:abc", now=FIXED_NOW
                ),
                1,
            )
        self.assertIn("Invalid stock entry: pos:abc", err_buf.getvalue())

    def test_http_continuity_returns_400_for_bad_params(self) -> None:
        cases = (
            ("/api/continuity?postcode=12", "Invalid postcode"),
            ("/api/continuity?postcode=3082&preset=nope", "Unknown preset: nope"),
            (
                "/api/continuity?postcode=3082&stock=pos:abc",
                "Invalid stock entry: pos:abc",
            ),
        )
        for url_path, expected_err in cases:
            with self.subTest(url_path=url_path):
                code, body = self._get_json(url_path)
                self.assertEqual(code, 400)
                self.assertEqual(body, {"error": expected_err})

    def test_http_continuity_returns_200_with_mode_for_valid_request(
        self,
    ) -> None:
        code, body = self._get_json(
            "/api/continuity?postcode=3082&preset=cafe"
            "&stock=chilled_display:2400,freezer_half:1800"
        )
        self.assertEqual(code, 200)
        self.assertIn("mode", body)
        self.assertEqual(body["postcode"], "3082")
        self.assertEqual(body["business"]["preset"], "cafe")
        self.assertTrue(body["sample_data"])


if __name__ == "__main__":
    unittest.main()
