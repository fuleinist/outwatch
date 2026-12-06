"""Tests for normalisation, timestamp parsing, active filters, and freshness."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from outwatch.normalize import (
    MELBOURNE_TZ,
    Outage,
    classify_wp_record,
    compute_freshness,
    is_ausnet_active_unplanned,
    is_ausnet_upcoming_planned,
    parse_iso_offset_time,
    parse_melbourne_time,
    to_iso,
)


class NormalizeTests(unittest.TestCase):
    """Deterministic unit tests for outwatch.normalize."""

    def test_parse_melbourne_time_summer_dst(self) -> None:
        dt = parse_melbourne_time("2026-12-07 08:11AM")
        self.assertIsNotNone(dt)
        assert dt is not None
        self.assertEqual(dt.utcoffset(), timedelta(hours=11))
        self.assertEqual(to_iso(dt), "2026-12-07T08:11:00+11:00")

    def test_parse_melbourne_time_winter_aest(self) -> None:
        dt = parse_melbourne_time("2025-07-22 09:50AM")
        self.assertIsNotNone(dt)
        assert dt is not None
        self.assertEqual(dt.utcoffset(), timedelta(hours=10))
        self.assertEqual(to_iso(dt), "2025-07-22T09:50:00+10:00")

    def test_parse_wp_compact_iso_offsets(self) -> None:
        awst = parse_iso_offset_time("20261214T070000+08:00")
        utc = parse_iso_offset_time("20261204T160013+00:00")
        self.assertIsNotNone(awst)
        self.assertIsNotNone(utc)
        assert awst is not None and utc is not None
        self.assertEqual(to_iso(awst), "2026-12-14T07:00:00+08:00")
        self.assertEqual(to_iso(utc), "2026-12-04T16:00:13+00:00")

    def test_compute_freshness_thresholds(self) -> None:
        now = datetime(2026, 12, 7, 10, 0, 0, tzinfo=timezone.utc)
        live = compute_freshness("2026-12-07T09:55:00+00:00", True, now)
        self.assertEqual(live["state"], "live")
        self.assertEqual(live["age_seconds"], 300)

        delayed = compute_freshness("2026-12-07T09:30:00+00:00", True, now)
        self.assertEqual(delayed["state"], "delayed")
        self.assertEqual(delayed["age_seconds"], 1800)

        stale = compute_freshness("2026-12-07T08:00:00+00:00", True, now)
        self.assertEqual(stale["state"], "stale")
        self.assertEqual(stale["age_seconds"], 7200)

        unavailable = compute_freshness(
            "2026-12-07T09:50:00+00:00", False, now, error="HTTP 503"
        )
        self.assertEqual(unavailable["state"], "unavailable")
        self.assertEqual(unavailable["age_seconds"], 600)
        self.assertEqual(unavailable["error"], "HTTP 503")

    def test_ausnet_unplanned_filter_rejects_old_and_restored(self) -> None:
        now = datetime(2026, 12, 7, 6, 30, tzinfo=MELBOURNE_TZ)
        fresh_active = {
            "type": "Unplanned",
            "status": "RESPONDING",
            "actualTimeOfRestoration": "",
            "statusLastUpdated": "2026-12-07 05:00AM",
        }
        self.assertTrue(is_ausnet_active_unplanned(fresh_active, now))

        too_old = dict(fresh_active, statusLastUpdated="2026-12-03 01:00AM")
        self.assertFalse(is_ausnet_active_unplanned(too_old, now))

        restored = dict(fresh_active, actualTimeOfRestoration="2026-12-07 05:10AM")
        self.assertFalse(is_ausnet_active_unplanned(restored, now))

    def test_ausnet_planned_filter_window(self) -> None:
        now = datetime(2026, 12, 7, 6, 30, tzinfo=MELBOURNE_TZ)
        in_window = {
            "type": "Planned",
            "status": "SCHEDULED",
            "incidentStatus": "Pre-Arranged",
            "plannedStartTime": "2026-12-10 09:00AM",
        }
        self.assertTrue(is_ausnet_upcoming_planned(in_window, now))

        cancelled = dict(in_window, incidentStatus="Cancelled")
        self.assertFalse(is_ausnet_upcoming_planned(cancelled, now))

        too_far = dict(in_window, plannedStartTime="2026-12-30 09:00AM")
        self.assertFalse(is_ausnet_upcoming_planned(too_far, now))

    def test_wp_classifier_handles_active_upcoming_past_and_offmap(self) -> None:
        now = datetime(2026, 12, 7, 6, 30, tzinfo=MELBOURNE_TZ)
        active = {
            "onMap": True,
            "startTime": "20261206T180000+08:00",
            "restorationTime": "20261207T100000+08:00",
        }
        self.assertEqual(classify_wp_record(active, now), "active")

        upcoming = {
            "onMap": True,
            "startTime": "20261208T080000+08:00",
            "restorationTime": "20261208T160000+08:00",
        }
        self.assertEqual(classify_wp_record(upcoming, now), "upcoming")

        past = {
            "onMap": True,
            "startTime": "20261205T080000+08:00",
            "restorationTime": "20261205T160000+08:00",
        }
        self.assertIsNone(classify_wp_record(past, now))

        off_map = dict(active, onMap=False)
        self.assertIsNone(classify_wp_record(off_map, now))

    def test_outage_roundtrip_dict(self) -> None:
        rec = Outage(
            id="ausnet:INCD-1",
            network_id="ausnet",
            network_name="AusNet Services",
            kind="unplanned",
            status="Crews responding",
            status_raw="RESPONDING",
            cause="Tree on line",
            suburbs=["MILL PARK"],
            postcodes=["3082"],
            customers_affected=42,
            started_at="2026-12-07T03:00:00+11:00",
            restored_at=None,
            estimated_restore_at="2026-12-07T09:00:00+11:00",
            updated_at="2026-12-07T04:00:00+11:00",
            latitude=-37.67,
            longitude=145.06,
            source_url="https://example.invalid",
        )
        self.assertEqual(Outage.from_dict(rec.to_dict()), rec)


if __name__ == "__main__":
    unittest.main()
