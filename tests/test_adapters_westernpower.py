"""Tests for the Western Power adapter against trimmed real fixtures."""

from __future__ import annotations

import json
import unittest
from datetime import datetime
from pathlib import Path

from outwatch.adapters.westernpower import WesternPowerAdapter
from outwatch.normalize import MELBOURNE_TZ

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "wp_all.json"
FIXED_NOW = datetime(2026, 12, 7, 6, 5, tzinfo=MELBOURNE_TZ)


class WesternPowerAdapterTests(unittest.TestCase):
    """Fixture-based tests for WesternPowerAdapter."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.payload = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        cls.adapter = WesternPowerAdapter()

    def test_fixture_counts_and_active_upcoming_split(self) -> None:
        res = self.adapter.parse_with_stats(self.payload, now=FIXED_NOW)
        self.assertEqual(res.raw_count, 16)
        unplanned = [o for o in res.outages if o.kind == "unplanned"]
        planned = [o for o in res.outages if o.kind == "planned"]
        self.assertEqual(len(unplanned), 5)
        self.assertEqual(len(planned), 7)
        self.assertEqual(res.dropped_count, 4)

    def test_drops_off_map_records(self) -> None:
        outages = self.adapter.parse(self.payload, now=FIXED_NOW)
        kept_ids = {o.id for o in outages}
        self.assertNotIn("westernpower:INCD-2201781-U", kept_ids)
        self.assertNotIn("westernpower:INCD-512602-V", kept_ids)

    def test_field_mapping_and_timezone_parsing(self) -> None:
        outages = self.adapter.parse(self.payload, now=FIXED_NOW)
        by_id = {o.id: o for o in outages}
        rec = by_id["westernpower:INCD-2210041-U"]
        self.assertEqual(rec.network_id, "westernpower")
        self.assertEqual(rec.network_name, "Western Power")
        self.assertEqual(rec.kind, "unplanned")
        self.assertEqual(rec.status, "Outage active")
        self.assertEqual(rec.status_raw, "U")
        self.assertEqual(rec.cause, "")
        self.assertEqual(rec.postcodes, [])
        self.assertEqual(
            rec.suburbs, ["BASSENDEAN", "BAYSWATER", "MORLEY", "EDEN HILL"]
        )
        self.assertEqual(rec.customers_affected, 252)
        self.assertEqual(rec.started_at, "2026-12-07T00:11:17+08:00")
        self.assertEqual(rec.estimated_restore_at, "2026-12-07T07:30:00+08:00")
        self.assertEqual(rec.updated_at, "2026-12-06T16:13:55+00:00")
        self.assertIsNone(rec.restored_at)

    def test_upcoming_planned_record_has_scheduled_status(self) -> None:
        outages = self.adapter.parse(self.payload, now=FIXED_NOW)
        by_id = {o.id: o for o in outages}
        rec = by_id["westernpower:INCD-202884-X"]
        self.assertEqual(rec.kind, "planned")
        self.assertEqual(rec.status, "Scheduled")
        self.assertEqual(rec.status_raw, "F")
        self.assertEqual(rec.customers_affected, 326)

    def test_invalid_payload_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            self.adapter.parse({"not": "a list"}, now=FIXED_NOW)


if __name__ == "__main__":
    unittest.main()
