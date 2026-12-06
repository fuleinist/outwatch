"""Tests for the AusNet Services adapter against trimmed real fixtures."""

from __future__ import annotations

import json
import unittest
from datetime import datetime
from pathlib import Path

from outwatch.adapters.ausnet import AusNetAdapter
from outwatch.normalize import MELBOURNE_TZ

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "ausnet_combined.json"
FIXED_NOW = datetime(2026, 12, 7, 6, 5, tzinfo=MELBOURNE_TZ)


class AusNetAdapterTests(unittest.TestCase):
    """Fixture-based tests for AusNetAdapter."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.payload = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        cls.adapter = AusNetAdapter()

    def test_fixture_counts_and_active_filter(self) -> None:
        res = self.adapter.parse_with_stats(self.payload, now=FIXED_NOW)
        self.assertEqual(res.raw_count, 24)
        unplanned = [o for o in res.outages if o.kind == "unplanned"]
        planned = [o for o in res.outages if o.kind == "planned"]
        self.assertEqual(len(unplanned), 8)
        self.assertEqual(len(planned), 5)
        self.assertEqual(res.dropped_count, 11)

    def test_drops_restored_cancelled_old_and_far_future(self) -> None:
        outages = self.adapter.parse(self.payload, now=FIXED_NOW)
        kept_ids = {o.id for o in outages}
        # Restored records dropped
        self.assertNotIn("ausnet:INCD-227128-U", kept_ids)
        self.assertNotIn("ausnet:INCD-227143-U", kept_ids)
        # Cancelled unplanned & planned dropped
        self.assertNotIn("ausnet:INCD-227160-U", kept_ids)
        self.assertNotIn("ausnet:INCD-222568-U", kept_ids)
        # Previous-year records dropped
        self.assertNotIn("ausnet:INCD-125504-W", kept_ids)
        self.assertNotIn("ausnet:INCD-174585-U", kept_ids)
        # Planned > 14 days ahead dropped
        self.assertNotIn("ausnet:INCD-222431-U", kept_ids)
        self.assertNotIn("ausnet:INCD-223517-U", kept_ids)

    def test_field_mapping_and_melbourne_offset(self) -> None:
        outages = self.adapter.parse(self.payload, now=FIXED_NOW)
        by_id = {o.id: o for o in outages}
        rec = by_id["ausnet:INCD-227132-U"]
        self.assertEqual(rec.network_id, "ausnet")
        self.assertEqual(rec.network_name, "AusNet Services")
        self.assertEqual(rec.kind, "unplanned")
        self.assertEqual(rec.status, "Repair crew responding")
        self.assertEqual(rec.status_raw, "CONSTRUCTION RESPONDING")
        self.assertEqual(rec.customers_affected, 2882)
        self.assertEqual(rec.started_at, "2026-12-07T02:23:00+11:00")
        self.assertEqual(rec.estimated_restore_at, "2026-12-07T09:00:00+11:00")
        self.assertEqual(rec.updated_at, "2026-12-07T05:17:00+11:00")
        self.assertIsNone(rec.restored_at)
        self.assertIn("3091", rec.postcodes)
        self.assertTrue(len(rec.suburbs) > 0)

    def test_accepts_bare_list_payload(self) -> None:
        bare = self.payload["data"]
        outages = self.adapter.parse(bare, now=FIXED_NOW)
        self.assertEqual(len(outages), 13)

    def test_invalid_payload_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            self.adapter.parse({"unexpected": 1}, now=FIXED_NOW)

    def test_parse_postcodes_payload(self) -> None:
        sample = {
            "data": {
                "id": "vic",
                "postCodes": [
                    {
                        "item": 3082,
                        "suburb": "MILL PARK",
                        "distributor": "AusNet Services",
                        "phone": "133 799",
                    },
                    {
                        "item": 3000,
                        "suburb": "MELBOURNE",
                        "distributor": "CitiPower",
                        "phone": "131 280",
                    },
                ],
            }
        }
        rows = self.adapter.parse_postcodes(sample)
        self.assertEqual(
            rows,
            [
                ("3082", "MILL PARK", "AusNet Services", "VIC"),
                ("3000", "MELBOURNE", "CitiPower", "VIC"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
