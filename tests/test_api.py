"""Tests for API payload builders covering all four UI states without HTTP sockets."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from outwatch.cli import run_collect
from outwatch.normalize import MELBOURNE_TZ
from outwatch.server import (
    ServerContext,
    build_coverage_payload,
    build_estimates_payload,
    build_health_payload,
    build_lookup_payload,
    build_outages_payload,
)
from outwatch.store import OutageStore

FIXTURES_DIR = Path(__file__).parent / "fixtures"
FIXED_NOW = datetime(2026, 12, 7, 6, 5, tzinfo=MELBOURNE_TZ)


class ApiPayloadTests(unittest.TestCase):
    """Verify all API payloads and the four required lookup states."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = OutageStore(
            db_path=Path(self._tmp.name) / "outwatch.db",
            latest_path=Path(self._tmp.name) / "latest.json",
        )
        run_collect(
            store=self.store,
            fixture_dir=FIXTURES_DIR,
            now=FIXED_NOW,
            stream=io.StringIO(),
        )
        self.ctx = ServerContext(
            store=self.store,
            fixtures_mode=True,
            now_fn=lambda: FIXED_NOW + timedelta(seconds=30),
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_health_payload(self) -> None:
        payload = build_health_payload(self.ctx)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["version"], "0.1.0")
        self.assertTrue(payload["sample_data"])
        self.assertIn("2026-12-07T06:05:30+11:00", payload["now"])

    def test_coverage_includes_all_required_networks(self) -> None:
        payload = build_coverage_payload(self.ctx)
        ids = {n["id"] for n in payload["networks"]}
        required = {
            "ausnet",
            "westernpower",
            "ausgrid",
            "energex",
            "ergon",
            "powercor",
            "unitedenergy",
            "jemena",
            "sapn",
            "tasnetworks",
            "evoenergy",
            "powerwater",
        }
        self.assertTrue(required.issubset(ids))
        by_id = {n["id"]: n for n in payload["networks"]}
        self.assertEqual(by_id["ausnet"]["status"], "live")
        self.assertEqual(by_id["westernpower"]["status"], "live")
        self.assertEqual(by_id["ausgrid"]["status"], "blocked")
        self.assertEqual(by_id["powerwater"]["status"], "not_collected")

    def test_state_1_live_with_records(self) -> None:
        vic = build_lookup_payload(self.ctx, "3082")
        self.assertEqual(vic["state"], "VIC")
        self.assertEqual(vic["status"], "live")
        self.assertEqual(vic["age_seconds"], 30)
        self.assertEqual(len([o for o in vic["outages"] if o["kind"] == "unplanned"]), 8)

        wa = build_lookup_payload(self.ctx, "6000")
        self.assertEqual(wa["state"], "WA")
        self.assertEqual(wa["status"], "live")
        self.assertEqual(len([o for o in wa["outages"] if o["kind"] == "unplanned"]), 5)

    def test_state_2_live_with_no_records(self) -> None:
        self.store.record_snapshot(
            "ausnet",
            (FIXED_NOW + timedelta(seconds=15)).isoformat(timespec="seconds"),
            ok=True,
            outages=[],
        )
        vic = build_lookup_payload(self.ctx, "3082")
        self.assertEqual(vic["status"], "live")
        self.assertEqual(vic["outages"], [])
        self.assertEqual(vic["age_seconds"], 15)

    def test_state_3_unavailable_with_stale_snapshot(self) -> None:
        self.store.record_snapshot(
            "ausnet",
            (FIXED_NOW + timedelta(seconds=20)).isoformat(timespec="seconds"),
            ok=False,
            outages=[],
            error="Timeout after 20s",
        )
        vic = build_lookup_payload(self.ctx, "3082")
        self.assertEqual(vic["status"], "unavailable")
        self.assertEqual(vic["error"], "Timeout after 20s")
        self.assertEqual(vic["age_seconds"], 30)
        self.assertGreater(len(vic["outages"]), 0)

    def test_state_4_not_covered_and_nsw_split_warning(self) -> None:
        nsw = build_lookup_payload(self.ctx, "2000")
        self.assertEqual(nsw["state"], "NSW")
        self.assertEqual(nsw["status"], "not_covered")
        self.assertEqual(nsw["outages"], [])
        self.assertEqual(
            [n["name"] for n in nsw["networks"]],
            ["Ausgrid", "Endeavour Energy", "Essential Energy"],
        )
        self.assertTrue(any("split is not available" in w for w in nsw["warnings"]))

        citipower = build_lookup_payload(self.ctx, "3000")
        self.assertEqual(citipower["state"], "VIC")
        self.assertEqual(citipower["status"], "not_covered")
        self.assertEqual(citipower["outages"], [])

    def test_outages_endpoint_payload(self) -> None:
        res = build_outages_payload(self.ctx, "ausnet")
        self.assertEqual(res["network"], "ausnet")
        self.assertEqual(res["state"], "live")
        self.assertEqual(len(res["outages"]), 13)


class EstimatesPayloadTests(unittest.TestCase):
    """Verify the /api/estimates builder and per-outage estimate attachment."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = OutageStore(
            db_path=Path(self._tmp.name) / "outwatch.db",
            latest_path=Path(self._tmp.name) / "latest.json",
        )
        run_collect(
            store=self.store,
            fixture_dir=FIXTURES_DIR,
            now=FIXED_NOW,
            stream=io.StringIO(),
        )
        self.ctx = ServerContext(
            store=self.store,
            fixtures_mode=True,
            now_fn=lambda: FIXED_NOW + timedelta(seconds=30),
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _new_store(self) -> OutageStore:
        """Build a second store sharing the temp directory."""
        return OutageStore(
            db_path=Path(self._tmp.name) / "second.db",
            latest_path=Path(self._tmp.name) / "second-latest.json",
        )

    def test_estimates_payload_for_collected_network(self) -> None:
        payload = build_estimates_payload(self.ctx, "ausnet")
        self.assertEqual(payload["network"], "ausnet")
        self.assertEqual(payload["network_name"], "AusNet Services")
        self.assertEqual(payload["generated_at"], "2026-12-07T06:05:30+11:00")
        self.assertEqual(
            payload["method"],
            "Median and 80% range from completed unplanned outage records. "
            "Small samples are labelled.",
        )
        self.assertTrue(payload["sample_data"])
        summary = payload["summary"]
        self.assertEqual(summary["total_samples"], 4)
        self.assertEqual(len(summary["buckets"]), 1)
        bucket = summary["buckets"][0]
        self.assertEqual(bucket["cause_bucket"], "unknown")
        self.assertEqual(bucket["n"], 4)
        self.assertEqual(bucket["median_minutes"], 61)
        self.assertEqual(bucket["p10_minutes"], 39)
        self.assertEqual(bucket["p90_minutes"], 121)
        self.assertEqual(bucket["confidence"], "early")
        self.assertEqual(summary["aggregates"][0]["kind"], "unplanned")
        self.assertEqual(summary["aggregates"][0]["n"], 4)
        self.assertEqual(summary["sources"]["feed_actual"], 4)
        self.assertEqual(summary["sources"]["observed_close"], 0)

    def test_estimates_unknown_network_raises(self) -> None:
        with self.assertRaises(KeyError):
            build_estimates_payload(self.ctx, "nope")

    def test_estimates_uncollected_network_has_null_summary(self) -> None:
        payload = build_estimates_payload(self.ctx, "ausgrid")
        self.assertIsNone(payload["summary"])
        self.assertEqual(payload["message"], "This network is not collected.")
        self.assertEqual(payload["network_name"], "Ausgrid")

    def test_lookup_payload_attaches_estimates(self) -> None:
        vic = build_lookup_payload(self.ctx, "3082")
        for outage in vic["outages"]:
            if outage["kind"] != "unplanned":
                self.assertIsNone(outage.get("estimate"))
                continue
            est = outage.get("estimate")
            self.assertIsInstance(est, dict)
            self.assertTrue(est["label"])
            self.assertEqual(est["confidence"], "early")
            self.assertEqual(est["median_minutes"], 61)
            self.assertIn(est["basis"], ("cause", "network"))
        # WA has no history samples, so its outages carry no estimate.
        wa = build_lookup_payload(self.ctx, "6000")
        for outage in wa["outages"]:
            self.assertIsNone(outage.get("estimate"))

    def test_outages_payload_attaches_estimates(self) -> None:
        res = build_outages_payload(self.ctx, "ausnet")
        saw_unplanned = False
        for outage in res["outages"]:
            if outage["kind"] != "unplanned":
                self.assertIsNone(outage.get("estimate"))
                continue
            saw_unplanned = True
            est = outage.get("estimate")
            self.assertIsInstance(est, dict)
            self.assertTrue(est["label"])
        self.assertTrue(saw_unplanned)

    def test_estimates_falls_back_to_latest_json(self) -> None:
        store2 = self._new_store()
        embedded = {
            "total_samples": 9,
            "buckets": [],
            "aggregates": [],
            "window": {"from": None, "to": None},
            "sources": {"feed_actual": 9, "observed_close": 0},
        }
        doc = {
            "generated_at": "2026-12-07T06:05:00+11:00",
            "sample_data": True,
            "networks": {
                "ausnet": {
                    "name": "AusNet Services",
                    "state": "live",
                    "estimates": embedded,
                    "outages": [],
                }
            },
        }
        Path(store2.latest_path).write_text(json.dumps(doc), encoding="utf-8")
        ctx2 = ServerContext(store=store2, fixtures_mode=True)
        payload = build_estimates_payload(ctx2, "ausnet")
        self.assertEqual(payload["summary"], embedded)

    def test_estimates_without_history_or_latest_json(self) -> None:
        store3 = self._new_store()
        ctx3 = ServerContext(store=store3, fixtures_mode=True)
        payload = build_estimates_payload(ctx3, "ausnet")
        self.assertEqual(payload["summary"]["total_samples"], 0)
        self.assertEqual(payload["summary"]["buckets"], [])


if __name__ == "__main__":
    unittest.main()
