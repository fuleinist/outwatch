"""Tests for the RFC 5545 calendar builder in outwatch.ics."""

from __future__ import annotations

import copy
import unittest
from datetime import datetime, timedelta

from outwatch import ics
from outwatch.normalize import MELBOURNE_TZ

WATCH_NOW = datetime(2026, 12, 14, 6, 0, tzinfo=MELBOURNE_TZ)
WATCH_NOW_UTC = "20261213T190000Z"
EXPECTED_UID = "ausnet-INCD-223517-U@outwatch.fuleinist.dev"


def _planned_outage(**overrides):
    """One planned outage shaped like a stored record."""
    outage = {
        "id": "ausnet:INCD-223517-U",
        "network_id": "ausnet",
        "network_name": "AusNet Services",
        "kind": "planned",
        "status": "Scheduled",
        "status_raw": "SCHEDULED",
        "cause": "Planned",
        "suburbs": ["BALMATTUM"],
        "postcodes": ["3666"],
        "customers_affected": 2,
        "started_at": "2026-12-23T09:00:00+11:00",
        "estimated_restore_at": "2026-12-23T11:30:00+11:00",
        "updated_at": "2026-12-14T06:00:00+11:00",
        "lat": None,
        "lon": None,
        "source_url": "https://example.invalid",
        "restored_at": None,
    }
    outage.update(overrides)
    return outage


def _build(*outages, **kwargs):
    kwargs.setdefault("calendar_name", "outwatch planned interruptions - 3666")
    kwargs.setdefault("now", WATCH_NOW)
    return ics.build_calendar(outages=list(outages), **kwargs)


class EscapeTextTests(unittest.TestCase):
    def test_backslash_escaped_first(self):
        self.assertEqual(ics.escape_text("a\\b"), "a\\\\b")
        self.assertEqual(ics.escape_text("c:\\feed\\a.txt"), "c:\\\\feed\\\\a.txt")

    def test_semicolon_comma_and_newline_escaped(self):
        self.assertEqual(ics.escape_text("x;y"), "x\\;y")
        self.assertEqual(ics.escape_text("x,y"), "x\\,y")
        self.assertEqual(ics.escape_text("x\ny"), "x\\ny")
        self.assertEqual(ics.escape_text("a;\\b,c\nd"), "a\\;\\\\b\\,c\\nd")

    def test_crlf_and_cr_normalised(self):
        self.assertEqual(ics.escape_text("x\r\ny"), "x\\ny")
        self.assertEqual(ics.escape_text("x\ry"), "x\\ny")


class FoldLineTests(unittest.TestCase):
    def test_short_line_returned_unchanged(self):
        self.assertEqual(ics.fold_line("SUMMARY:Short"), ["SUMMARY:Short"])
        # Exactly 75 octets is still one physical line.
        edge = "X" * 75
        self.assertEqual(ics.fold_line(edge), [edge])

    def test_long_ascii_line_folded_and_unfoldable(self):
        original = "DESCRIPTION:" + "y" * 200
        parts = ics.fold_line(original)
        self.assertGreater(len(parts), 1)
        self.assertEqual(parts[0], original[:75])
        for part in parts[1:]:
            self.assertTrue(part.startswith(" "))
            self.assertFalse(part.startswith("  "))
            self.assertLessEqual(len(part.encode("utf-8")), 75)
        self.assertLessEqual(len(parts[0].encode("utf-8")), 75)
        rejoined = parts[0] + "".join(part[1:] for part in parts[1:])
        self.assertEqual(rejoined, original)

    def test_multibyte_characters_never_split(self):
        original = "\u0101" * 40  # 80 octets, two bytes each
        parts = ics.fold_line(original)
        self.assertGreater(len(parts), 1)
        rejoined = parts[0] + "".join(part[1:] for part in parts[1:])
        self.assertEqual(rejoined, original)
        for part in parts:
            self.assertLessEqual(len(part.encode("utf-8")), 75)
            part.encode("utf-8")  # raises if a character was cut in half
        # First chunk stops on a character boundary, not mid-character.
        self.assertEqual(parts[0], "\u0101" * 37)


class FormatUtcTests(unittest.TestCase):
    def test_naive_treated_as_utc(self):
        naive = datetime(2026, 12, 22, 22, 0, 0)
        self.assertEqual(ics.format_utc(naive), "20261222T220000Z")

    def test_aware_converted_to_utc(self):
        melbourne_morning = datetime(2026, 12, 23, 9, 0, tzinfo=MELBOURNE_TZ)
        self.assertEqual(ics.format_utc(melbourne_morning), "20261222T220000Z")


class SummaryTextTests(unittest.TestCase):
    def test_single_suburb(self):
        outage = _planned_outage()
        self.assertEqual(
            ics.summary_text(outage),
            "Planned power interruption - BALMATTUM",
        )

    def test_multiple_suburbs_counts_remainder(self):
        outage = _planned_outage(suburbs=["BALMATTUM", "WANGARATTA", "RUTHVEN"])
        self.assertEqual(
            ics.summary_text(outage),
            "Planned power interruption - BALMATTUM (and 2 more)",
        )

    def test_postcode_and_area_fallbacks(self):
        no_suburbs = _planned_outage(suburbs=[], postcodes=["3666", "3677"])
        self.assertEqual(
            ics.summary_text(no_suburbs),
            "Planned power interruption - 3666, 3677",
        )
        bare = _planned_outage(suburbs=[], postcodes=[])
        self.assertEqual(
            ics.summary_text(bare),
            "Planned power interruption - your area",
        )


class BuildEventTests(unittest.TestCase):
    def test_event_structure_with_two_alarms(self):
        event = ics.build_event(_planned_outage(), now=WATCH_NOW)
        self.assertIsNotNone(event)
        assert event is not None
        lines = event.split("\r\n")
        self.assertEqual(lines[0], "BEGIN:VEVENT")
        self.assertEqual(lines[-1], "END:VEVENT")
        self.assertIn(f"DTSTAMP:{WATCH_NOW_UTC}", lines)
        self.assertIn("DTSTART:20261222T220000Z", lines)
        self.assertIn("DTEND:20261223T003000Z", lines)
        self.assertIn(f"UID:{EXPECTED_UID}", lines)
        self.assertIn(
            "SUMMARY:Planned power interruption - BALMATTUM", lines
        )
        description = next(
            line for line in lines if line.startswith("DESCRIPTION:")
        )
        self.assertIn("Network: AusNet Services", description)
        self.assertIn("Status: Scheduled", description)
        self.assertIn("BALMATTUM", description)
        self.assertIn("LOCATION:BALMATTUM", lines)
        self.assertEqual(lines.count("BEGIN:VALARM"), 2)
        self.assertEqual(lines.count("END:VALARM"), 2)
        self.assertEqual(lines.count("ACTION:DISPLAY"), 2)
        self.assertIn("TRIGGER:-P2D", lines)
        self.assertIn("TRIGGER:-PT1H", lines)
        self.assertIn("DESCRIPTION:Power interruption in 48 hours", lines)
        self.assertIn("DESCRIPTION:Power interruption in 1 hour", lines)

    def test_drops_unplanned_startless_and_past(self):
        self.assertIsNone(
            ics.build_event(
                _planned_outage(kind="unplanned"), now=WATCH_NOW
            )
        )
        self.assertIsNone(
            ics.build_event(_planned_outage(started_at=None), now=WATCH_NOW)
        )
        past = _planned_outage(
            started_at="2026-12-01T09:00:00+11:00",
            estimated_restore_at="2026-12-01T12:00:00+11:00",
        )
        self.assertIsNone(ics.build_event(past, now=WATCH_NOW))
        # A start exactly now is still upcoming.
        edge = _planned_outage(
            started_at="2026-12-14T06:00:00+11:00",
            estimated_restore_at="2026-12-14T09:00:00+11:00",
        )
        self.assertIsNotNone(ics.build_event(edge, now=WATCH_NOW))

    def test_assumed_end_when_only_start_published(self):
        outage = _planned_outage(estimated_restore_at=None)
        event = ics.build_event(outage, now=WATCH_NOW)
        self.assertIsNotNone(event)
        assert event is not None
        lines = event.split("\r\n")
        # Start + 4 hours = 2026-12-23T13:00+11:00 = 02:00Z.
        self.assertIn("DTEND:20261223T020000Z", lines)
        description = next(
            line for line in lines if line.startswith("DESCRIPTION:")
        )
        self.assertIn(
            "End time assumed: the feed published a start only.", description
        )

    def test_state_appended_to_location(self):
        event = ics.build_event(_planned_outage(), now=WATCH_NOW, state="VIC")
        self.assertIsNotNone(event)
        assert event is not None
        # RFC 5545 escapes commas inside TEXT values such as LOCATION.
        self.assertIn("LOCATION:BALMATTUM\\, VIC", event.split("\r\n"))


class BuildCalendarTests(unittest.TestCase):
    def test_calendar_envelope_and_filename(self):
        result = _build(_planned_outage(), postcode="3666")
        body = result["body"]
        self.assertEqual(result["event_count"], 1)
        self.assertEqual(result["filename"], "outwatch-planned-3666.ics")
        self.assertEqual(
            result["calendar_name"], "outwatch planned interruptions - 3666"
        )
        self.assertTrue(body.startswith("BEGIN:VCALENDAR\r\n"))
        self.assertTrue(body.endswith("END:VCALENDAR\r\n"))
        self.assertNotIn("\n", body.replace("\r\n", ""))
        lines = body.split("\r\n")
        self.assertIn("VERSION:2.0", lines)
        self.assertIn(f"PRODID:{ics.ICS_PRODID}", lines)
        self.assertIn("CALSCALE:GREGORIAN", lines)
        self.assertIn("METHOD:PUBLISH", lines)
        self.assertIn(
            "X-WR-CALNAME:outwatch planned interruptions - 3666", lines
        )

    def test_physical_lines_within_75_octets(self):
        long_outage = _planned_outage(
            suburbs=["BALMATTUM", "WANGARATTA", "RUTHVEN", "TALLANGATTA"],
            source_url="https://www.ausnetservices.au/connectivity-and-outages",
        )
        result = _build(long_outage, postcode="3666")
        for line in result["body"].split("\r\n"):
            self.assertLessEqual(len(line.encode("utf-8")), 75)
        # Continuation lines begin with exactly one space.
        for line in result["body"].split("\r\n")[1:]:
            if line.startswith(" "):
                self.assertFalse(line.startswith("  "))

    def test_note_becomes_calendar_description(self):
        without_note = _build(postcode="2000")
        self.assertNotIn("X-WR-CALDESC", without_note["body"])
        with_note = _build(
            postcode="2000",
            note=(
                "This postcode is on Ausgrid,"
                " and outwatch does not collect it yet."
            ),
        )
        self.assertIn("X-WR-CALDESC:", with_note["body"])
        # The long description folds across a CRLF + space boundary; unfold
        # before checking the note content is present.
        unfolded = with_note["body"].replace("\r\n ", "")
        self.assertIn("does not collect it yet", unfolded)

    def test_past_and_unplanned_events_excluded(self):
        past = _planned_outage(
            id="ausnet:PAST-1",
            started_at="2026-12-01T09:00:00+11:00",
            estimated_restore_at="2026-12-01T12:00:00+11:00",
        )
        unplanned = _planned_outage(id="ausnet:UNP-1", kind="unplanned")
        future = _planned_outage()
        result = _build(past, unplanned, future, postcode="3666")
        self.assertEqual(result["event_count"], 1)
        self.assertEqual(result["body"].count("BEGIN:VEVENT"), 1)
        self.assertIn(EXPECTED_UID, result["body"])

    def test_input_list_not_mutated(self):
        outage = _planned_outage()
        outages = [outage]
        snapshot = copy.deepcopy(outages)
        _build(outage, postcode="3666")
        self.assertEqual(outages, snapshot)

    def test_empty_calendar_still_valid(self):
        result = _build(postcode="2000")
        self.assertEqual(result["event_count"], 0)
        self.assertEqual(result["filename"], "outwatch-planned-2000.ics")
        self.assertTrue(result["body"].startswith("BEGIN:VCALENDAR\r\n"))
        self.assertTrue(result["body"].endswith("END:VCALENDAR\r\n"))


if __name__ == "__main__":
    unittest.main()