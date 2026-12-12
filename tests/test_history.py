"""Tests for completed-outage history extraction and episode tracking."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from outwatch.adapters.ausnet import AusNetAdapter
from outwatch.adapters.westernpower import WesternPowerAdapter
from outwatch.normalize import MELBOURNE_TZ, to_iso
from outwatch.store import OutageStore

FIXTURES_DIR = Path(__file__).parent / "fixtures"
FIXED_NOW = datetime(2026, 12, 7, 6, 5, tzinfo=MELBOURNE_TZ)


def _fixture_payload() -> dict:
    """Load the captured AusNet combined outage fixture."""
    raw = (FIXTURES_DIR / "ausnet_combined.json").read_text(encoding="utf-8")
    return json.loads(raw)


def _record(
    outage_id: str = "INCD-1",
    start: str = "2026-12-07 01:00AM",
    restored: str | None = "2026-12-07 02:00AM",
    rec_type: str = "Unplanned",
    cause: str = "",
) -> dict:
    """Build one synthetic AusNet combined-outage record."""
    rec: dict = {
        "id": outage_id,
        "type": rec_type,
        "unplannedStartTime": start,
        "cause": cause,
        "nmiCount": 10,
        "details": [{"townName": "Melton", "postCode": 3337, "customerCount": 10}],
    }
    if restored is not None:
        rec["actualTimeOfRestoration"] = restored
    return rec


class AusNetHistoryExtractionTests(unittest.TestCase):
    """Verify history_samples against the real captured fixture."""

    def test_history_samples_from_fixture(self) -> None:
        adapter = AusNetAdapter()
        samples = adapter.history_samples(_fixture_payload(), now=FIXED_NOW)
        self.assertEqual(len(samples), 4)
        durations = sorted(s["duration_minutes"] for s in samples)
        self.assertEqual(durations, [39, 61, 85, 121])
        for sample in samples:
            self.assertEqual(sample["network_id"], "ausnet")
            self.assertTrue(sample["outage_id"].startswith("ausnet:"))
            self.assertEqual(sample["kind"], "unplanned")
            self.assertEqual(sample["source"], "feed_actual")
            self.assertEqual(sample["cause_bucket"], "unknown")
            self.assertEqual(sample["recorded_at"], to_iso(FIXED_NOW))
            self.assertTrue(sample["started_at"])
            self.assertTrue(sample["restored_at"])
            self.assertIsInstance(sample["suburbs"], list)

    def test_history_samples_deduplicates_by_id(self) -> None:
        adapter = AusNetAdapter()
        payload = [_record("INCD-DUP"), _record("INCD-DUP")]
        samples = adapter.history_samples(payload, now=FIXED_NOW)
        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0]["outage_id"], "ausnet:INCD-DUP")

    def test_history_samples_drops_incomplete_records(self) -> None:
        adapter = AusNetAdapter()
        payload = [
            _record("INCD-PLAN", rec_type="Planned"),  # not unplanned
            _record("INCD-NORESTORE", restored=None),  # still active
            _record("INCD-NODETAILS", restored=None),
            # 3 minutes is below the sane minimum duration.
            _record("INCD-SHORT", start="2026-12-07 01:00AM",
                    restored="2026-12-07 01:03AM"),
            {"type": "Unplanned", "id": "", "unplannedStartTime": "2026-12-07 01:00AM",
             "actualTimeOfRestoration": "2026-12-07 02:00AM"},  # no id
            "not-a-dict",
        ]
        samples = adapter.history_samples(payload, now=FIXED_NOW)
        self.assertEqual(samples, [])

    def test_history_samples_rejects_bad_payload(self) -> None:
        adapter = AusNetAdapter()
        with self.assertRaises(ValueError):
            adapter.history_samples("nope", now=FIXED_NOW)

    def test_westernpower_has_no_history_samples(self) -> None:
        adapter = WesternPowerAdapter()
        self.assertEqual(adapter.history_samples({"data": []}), [])


class StoreHistoryTests(unittest.TestCase):
    """Verify outage_history and outage_episodes store behaviour."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = OutageStore(
            db_path=Path(self._tmp.name) / "outwatch.db",
            latest_path=Path(self._tmp.name) / "latest.json",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _sample(self, outage_id: str, duration: int, source: str = "feed_actual") -> dict:
        """Build one history sample row dict."""
        return {
            "network_id": "ausnet",
            "outage_id": f"ausnet:{outage_id}",
            "kind": "unplanned",
            "cause": "Storm",
            "cause_bucket": "weather",
            "suburbs": ["Melton"],
            "started_at": "2026-12-07T05:00:00+11:00",
            "restored_at": "2026-12-07T06:00:00+11:00",
            "duration_minutes": duration,
            "customers_affected": 100,
            "source": source,
            "recorded_at": "2026-12-07T06:05:00+11:00",
        }

    def test_record_history_is_idempotent(self) -> None:
        samples = [self._sample("H1", 45), self._sample("H2", 90)]
        self.assertEqual(self.store.record_history(samples), 2)
        self.assertEqual(self.store.record_history(samples), 0)
        rows = self.store.history_samples("ausnet")
        self.assertEqual(len(rows), 2)
        self.assertEqual(sorted(r["duration_minutes"] for r in rows), [45, 90])
        # Suburbs come back as a decoded list, not JSON text.
        self.assertEqual(rows[0]["suburbs"], ["Melton"])

    def test_record_history_derives_missing_bucket(self) -> None:
        sample = self._sample("H3", 60)
        sample.pop("cause_bucket")
        sample["cause"] = "Tree on lines"
        self.store.record_history([sample])
        rows = self.store.history_samples("ausnet")
        self.assertEqual(rows[0]["cause_bucket"], "vegetation")

    def test_track_episodes_closes_after_two_consecutive_missing(self) -> None:
        outage = {
            "id": "ausnet:EP1",
            "kind": "unplanned",
            "cause": "Storm",
            "suburbs": ["Melton"],
            "started_at": "2026-12-07T05:00:00+11:00",
        }
        self.assertEqual(
            self.store.track_episodes("ausnet", [outage], "2026-12-07T06:00:00+11:00"),
            0,
        )
        # One missing snapshot only bumps the counter; the episode stays open.
        self.assertEqual(
            self.store.track_episodes("ausnet", [], "2026-12-07T06:30:00+11:00"), 0
        )
        self.assertEqual(self.store.history_samples("ausnet"), [])
        # Two consecutive misses close the episode with an observed_close row.
        # The restoration boundary is the last time the outage was seen.
        closed = self.store.track_episodes(
            "ausnet", [], "2026-12-07T07:00:00+11:00"
        )
        self.assertEqual(closed, 1)
        rows = self.store.history_samples("ausnet")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["source"], "observed_close")
        self.assertEqual(row["duration_minutes"], 60)
        self.assertEqual(row["started_at"], "2026-12-07T05:00:00+11:00")
        self.assertEqual(row["restored_at"], "2026-12-07T06:00:00+11:00")
        self.assertEqual(row["cause_bucket"], "weather")
        # The episode row is removed once closed.
        self.assertEqual(
            self.store.track_episodes("ausnet", [], "2026-12-07T07:30:00+11:00"), 0
        )

    def test_track_episodes_reset_counter_when_seen_again(self) -> None:
        outage = {
            "id": "ausnet:EP2",
            "kind": "unplanned",
            "cause": "",
            "suburbs": [],
            "started_at": "2026-12-07T05:00:00+11:00",
        }
        self.store.track_episodes("ausnet", [outage], "2026-12-07T06:00:00+11:00")
        self.store.track_episodes("ausnet", [], "2026-12-07T06:30:00+11:00")
        # Reappearing resets missing_count, so the episode does not close.
        self.store.track_episodes("ausnet", [outage], "2026-12-07T07:00:00+11:00")
        self.store.track_episodes("ausnet", [], "2026-12-07T07:30:00+11:00")
        self.assertEqual(self.store.history_samples("ausnet"), [])

    def test_track_episodes_keeps_existing_feed_actual_row(self) -> None:
        self.store.record_history([self._sample("EP3", 45)])
        outage = {
            "id": "ausnet:EP3",
            "kind": "unplanned",
            "cause": "Storm",
            "suburbs": ["Melton"],
            "started_at": "2026-12-07T05:00:00+11:00",
        }
        self.store.track_episodes("ausnet", [outage], "2026-12-07T06:00:00+11:00")
        self.store.track_episodes("ausnet", [], "2026-12-07T06:30:00+11:00")
        self.store.track_episodes("ausnet", [], "2026-12-07T07:00:00+11:00")
        # The observed_close insert is ignored; the feed_actual row survives.
        rows = self.store.history_samples("ausnet")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source"], "feed_actual")
        self.assertEqual(rows[0]["duration_minutes"], 45)

    def test_track_episodes_skips_planned_outages(self) -> None:
        planned = {
            "id": "ausnet:PL1",
            "kind": "planned",
            "cause": "",
            "suburbs": [],
            "started_at": "2026-12-08T01:00:00+11:00",
        }
        self.store.track_episodes("ausnet", [planned], "2026-12-07T06:00:00+11:00")
        self.store.track_episodes("ausnet", [], "2026-12-07T06:30:00+11:00")
        self.store.track_episodes("ausnet", [], "2026-12-07T07:00:00+11:00")
        self.assertEqual(self.store.history_samples("ausnet"), [])


if __name__ == "__main__":
    unittest.main()
