"""Tests for postcode watches: store, HTTP API, calendar feed, and CLI."""

from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from outwatch import ics
from outwatch.cli import (
    run_calendar,
    run_collect,
    run_digest,
    run_watch_add,
    run_watch_list,
    run_watch_remove,
)
from outwatch.normalize import MELBOURNE_TZ, to_iso
from outwatch.server import ServerContext, create_server
from outwatch.store import OutageStore

FIXTURES_DIR = Path(__file__).parent / "fixtures"
WATCH_NOW = datetime(2026, 12, 14, 6, 0, tzinfo=MELBOURNE_TZ)
WATCH_NOW_UTC = "20261213T190000Z"
EXPECTED_UID = "ausnet-INCD-223517-U@outwatch.fuleinist.dev"


def _unfold(text: str) -> str:
    """Undo RFC 5545 folding so logical lines can be asserted."""
    return text.replace("\r\n ", "")


def _request(
    base: str, path: str, method: str = "GET", body: bytes | None = None
) -> tuple[int, Any, bytes]:
    req = urllib.request.Request(f"{base}{path}", data=body, method=method)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()


def _get_json(base: str, path: str) -> tuple[int, dict[str, Any]]:
    code, _headers, body = _request(base, path)
    return code, json.loads(body.decode("utf-8"))


def _post_json(
    base: str, path: str, obj: Any
) -> tuple[int, dict[str, Any]]:
    code, _headers, body = _request(
        base, path, method="POST", body=json.dumps(obj).encode("utf-8")
    )
    return code, json.loads(body.decode("utf-8"))


def _delete_json(base: str, path: str) -> tuple[int, dict[str, Any]]:
    code, _headers, body = _request(base, path, method="DELETE")
    return code, json.loads(body.decode("utf-8"))


class StoreWatchTests(unittest.TestCase):
    """Unit tests for the watches table in OutageStore."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = OutageStore(
            db_path=Path(self._tmp.name) / "outwatch.db",
            latest_path=Path(self._tmp.name) / "latest.json",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_add_watch_defaults(self) -> None:
        watch = self.store.add_watch("3666", now=WATCH_NOW)
        self.assertEqual(watch["id"], 1)
        self.assertEqual(watch["postcode"], "3666")
        self.assertEqual(watch["label"], "")
        self.assertEqual(watch["created_at"], to_iso(WATCH_NOW))
        self.assertIsNone(watch["last_checked_at"])
        self.assertEqual(watch["last_event_count"], 0)

    def test_add_watch_duplicate_raises(self) -> None:
        self.store.add_watch("3666", "Home")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.add_watch("3666", "Home")
        # Same postcode with a different label is fine.
        watch = self.store.add_watch("3666", "Work")
        self.assertEqual(watch["label"], "Work")

    def test_list_get_delete(self) -> None:
        first = self.store.add_watch("3666", "Home")
        second = self.store.add_watch("3082", "Work")
        watches = self.store.list_watches()
        self.assertEqual(
            [item["id"] for item in watches], [first["id"], second["id"]]
        )
        self.assertEqual(self.store.get_watch(second["id"])["postcode"], "3082")
        self.assertIsNone(self.store.get_watch(999))
        self.assertTrue(self.store.delete_watch(first["id"]))
        self.assertFalse(self.store.delete_watch(first["id"]))
        self.assertEqual(len(self.store.list_watches()), 1)

    def test_record_watch_check(self) -> None:
        watch = self.store.add_watch("3666", "Home")
        self.store.record_watch_check(watch["id"], 3, now=WATCH_NOW)
        refreshed = self.store.get_watch(watch["id"])
        assert refreshed is not None
        self.assertEqual(refreshed["last_checked_at"], to_iso(WATCH_NOW))
        self.assertEqual(refreshed["last_event_count"], 3)


class WatchHttpTests(unittest.TestCase):
    """End-to-end HTTP tests for the watch API and calendar feed."""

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
            now=WATCH_NOW,
            stream=io.StringIO(),
        )
        cls._start_server()

    @classmethod
    def _start_server(cls) -> None:
        ctx = ServerContext(
            store=cls.store,
            fixtures_mode=True,
            now_fn=lambda: WATCH_NOW,
        )
        cls.server = create_server(host="127.0.0.1", port=0, context=ctx)
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)
        cls._tmp.cleanup()

    def test_calendar_3666_acceptance(self) -> None:
        code, headers, body = _request(self.base, "/api/calendar?postcode=3666")
        self.assertEqual(code, 200)
        self.assertEqual(
            headers.get("Content-Type"), "text/calendar; charset=utf-8"
        )
        self.assertEqual(
            headers.get("Content-Disposition"),
            'attachment; filename="outwatch-planned-3666.ics"',
        )
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        text = body.decode("utf-8")
        self.assertTrue(text.startswith("BEGIN:VCALENDAR\r\n"))
        self.assertTrue(text.endswith("END:VCALENDAR\r\n"))
        lines = text.split("\r\n")
        self.assertIn("VERSION:2.0", lines)
        self.assertIn(f"PRODID:{ics.ICS_PRODID}", lines)
        self.assertIn(
            "X-WR-CALNAME:outwatch planned interruptions - 3666", lines
        )
        # Exactly one event, the planned Balmattum outage, with both alarms.
        self.assertEqual(text.count("BEGIN:VEVENT"), 1)
        self.assertIn(f"UID:{EXPECTED_UID}", text)
        self.assertEqual(text.count("BEGIN:VALARM"), 2)
        self.assertEqual(text.count("ACTION:DISPLAY"), 2)
        self.assertIn("TRIGGER:-P2D", text)
        self.assertIn("TRIGGER:-PT1H", text)

    def test_calendar_bad_postcode(self) -> None:
        code, err = _get_json(self.base, "/api/calendar?postcode=12")
        self.assertEqual(code, 400)
        self.assertIn("four digits", err["error"])
        code, err = _get_json(self.base, "/api/calendar?postcode=abc")
        self.assertEqual(code, 400)
        self.assertIn("error", err)

    def test_calendar_by_watch_id(self) -> None:
        code, created = _post_json(
            self.base, "/api/watch", {"postcode": "3666", "label": "Cal"}
        )
        self.assertEqual(code, 201)
        watch_id = created["id"]
        try:
            code, headers, body = _request(
                self.base, f"/api/calendar?watch={watch_id}"
            )
            self.assertEqual(code, 200)
            self.assertEqual(
                headers.get("Content-Type"), "text/calendar; charset=utf-8"
            )
            self.assertEqual(
                headers.get("Content-Disposition"),
                'attachment; filename="outwatch-planned-3666.ics"',
            )
            text = _unfold(body.decode("utf-8"))
            self.assertIn(f"UID:{EXPECTED_UID}", text)
            self.assertEqual(text.count("BEGIN:VEVENT"), 1)
            self.assertIn(
                "X-WR-CALNAME:outwatch planned interruptions - Cal", text
            )
            code, err = _get_json(self.base, "/api/calendar?watch=9999")
            self.assertEqual(code, 404)
            self.assertIn("Watch not found", err["error"])
            code, err = _get_json(self.base, "/api/calendar?watch=abc")
            self.assertEqual(code, 400)
            code, err = _get_json(self.base, "/api/calendar")
            self.assertEqual(code, 400)
        finally:
            _delete_json(self.base, f"/api/watch?id={watch_id}")

    def test_calendar_lines_folded(self) -> None:
        code, _headers, body = _request(self.base, "/api/calendar?postcode=3666")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        for line in text.split("\r\n"):
            self.assertLessEqual(len(line.encode("utf-8")), 75)
        unfolded = _unfold(text)
        self.assertIn(f"UID:{EXPECTED_UID}", unfolded)
        self.assertIn(
            "SUMMARY:Planned power interruption - BALMATTUM", unfolded
        )

    def test_calendar_no_past_start(self) -> None:
        code, _headers, body = _request(self.base, "/api/calendar?postcode=3666")
        self.assertEqual(code, 200)
        text = _unfold(body.decode("utf-8"))
        starts = [
            line.split(":", 1)[1]
            for line in text.splitlines()
            if line.startswith("DTSTART:")
        ]
        self.assertGreaterEqual(len(starts), 1)
        for stamp in starts:
            self.assertGreaterEqual(stamp, WATCH_NOW_UTC)

    def test_calendar_uncollected_postcode(self) -> None:
        code, headers, body = _request(self.base, "/api/calendar?postcode=2000")
        self.assertEqual(code, 200)
        self.assertEqual(
            headers.get("Content-Type"), "text/calendar; charset=utf-8"
        )
        text = _unfold(body.decode("utf-8"))
        self.assertEqual(text.count("BEGIN:VEVENT"), 0)
        self.assertIn("not collected", text)
        self.assertIn(
            "X-WR-CALNAME:outwatch planned interruptions - 2000"
            " (network not collected)",
            text,
        )

    def test_watch_api_lifecycle(self) -> None:
        code, data = _get_json(self.base, "/api/watch")
        self.assertEqual(code, 200)
        self.assertIn("watches", data)
        self.assertIn("now", data)
        initial = len(data["watches"])

        code, created = _post_json(
            self.base, "/api/watch", {"postcode": "3666", "label": "Home"}
        )
        self.assertEqual(code, 201)
        self.assertEqual(created["postcode"], "3666")
        self.assertEqual(created["label"], "Home")
        self.assertIsInstance(created["id"], int)
        planned = created["planned"]
        self.assertEqual(planned["count"], 1)
        self.assertIsNotNone(planned["next_start_at"])
        self.assertIn("BALMATTUM", planned["next_summary"])

        # Duplicate (postcode, label) is a conflict.
        code, dup = _post_json(
            self.base, "/api/watch", {"postcode": "3666", "label": "Home"}
        )
        self.assertEqual(code, 409)
        self.assertIn("already watched", dup["error"])

        # Same postcode with a different label is allowed.
        code, second = _post_json(
            self.base, "/api/watch", {"postcode": "3666", "label": "Work"}
        )
        self.assertEqual(code, 201)

        code, data = _get_json(self.base, "/api/watch")
        self.assertEqual(len(data["watches"]), initial + 2)

        # Validation errors.
        code, err = _post_json(self.base, "/api/watch", {"postcode": "12"})
        self.assertEqual(code, 400)
        self.assertIn("four digits", err["error"])
        code, err = _post_json(self.base, "/api/watch", {"label": "No PC"})
        self.assertEqual(code, 400)
        self.assertIn("postcode", err["error"])
        code, err = _post_json(
            self.base, "/api/watch", ["not", "an", "object"]
        )
        self.assertEqual(code, 400)
        code, _headers, _body = _request(
            self.base, "/api/watch", method="POST", body=b"not json"
        )
        self.assertEqual(code, 400)

        # Delete both watches.
        for watch_id in (created["id"], second["id"]):
            code, deleted = _delete_json(
                self.base, f"/api/watch?id={watch_id}"
            )
            self.assertEqual(code, 200)
            self.assertTrue(deleted["deleted"])
        code, data = _get_json(self.base, "/api/watch")
        self.assertEqual(len(data["watches"]), initial)

        # Unknown and malformed ids.
        code, err = _delete_json(self.base, "/api/watch?id=9999")
        self.assertEqual(code, 404)
        self.assertIn("Watch not found", err["error"])
        code, err = _delete_json(self.base, "/api/watch?id=abc")
        self.assertEqual(code, 400)
        code, err = _delete_json(self.base, "/api/watch")
        self.assertEqual(code, 400)

    def test_watch_persistence_across_restart(self) -> None:
        code, data = _get_json(self.base, "/api/watch")
        self.assertEqual(code, 200)
        before = len(data["watches"])
        code, created = _post_json(
            self.base, "/api/watch", {"postcode": "3666", "label": "Restart"}
        )
        self.assertEqual(code, 201)
        watch_id = created["id"]
        # A brand-new server on the same store must still see the watch.
        ctx = ServerContext(
            store=self.store, fixtures_mode=True, now_fn=lambda: WATCH_NOW
        )
        server2 = create_server(host="127.0.0.1", port=0, context=ctx)
        thread2 = threading.Thread(
            target=server2.serve_forever, daemon=True
        )
        thread2.start()
        try:
            base2 = f"http://127.0.0.1:{server2.server_address[1]}"
            code, data = _get_json(base2, "/api/watch")
            self.assertEqual(code, 200)
            self.assertEqual(len(data["watches"]), before + 1)
            labels = [item["label"] for item in data["watches"]]
            self.assertIn("Restart", labels)
            code, deleted = _delete_json(base2, f"/api/watch?id={watch_id}")
            self.assertEqual(code, 200)
            self.assertTrue(deleted["deleted"])
        finally:
            server2.shutdown()
            server2.server_close()
            thread2.join(timeout=3)


class CliWatchTests(unittest.TestCase):
    """Direct tests for the watch, digest, and calendar CLI commands."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = OutageStore(
            db_path=Path(self._tmp.name) / "outwatch.db",
            latest_path=Path(self._tmp.name) / "latest.json",
        )
        run_collect(
            store=self.store,
            fixture_dir=FIXTURES_DIR,
            now=WATCH_NOW,
            stream=io.StringIO(),
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_cli_calendar_writes_file(self) -> None:
        out_path = Path(self._tmp.name) / "feed.ics"
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = run_calendar(
                self.store, "3666", out_path=out_path, now=WATCH_NOW
            )
        self.assertEqual(code, 0)
        # read_bytes avoids universal-newline translation so the exact
        # CRLF line endings required by RFC 5545 are preserved.
        text = out_path.read_bytes().decode("utf-8")
        self.assertTrue(text.startswith("BEGIN:VCALENDAR\r\n"))
        self.assertTrue(text.endswith("END:VCALENDAR\r\n"))
        self.assertNotIn("\r\r\n", text)
        self.assertIn(EXPECTED_UID, text)
        self.assertIn("TRIGGER:-P2D", text)
        self.assertIn("TRIGGER:-PT1H", text)
        self.assertIn("Wrote 1 event to", out.getvalue())

    def test_cli_calendar_stdout_and_bad_postcode(self) -> None:
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = run_calendar(self.store, "3666", now=WATCH_NOW)
        self.assertEqual(code, 0)
        self.assertTrue(out.getvalue().startswith("BEGIN:VCALENDAR"))
        self.assertIn("1 event", err.getvalue())

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = run_calendar(self.store, "12", now=WATCH_NOW)
        self.assertEqual(code, 2)
        self.assertIn("four digits", err.getvalue())

    def test_cli_watch_add_list_remove(self) -> None:
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(run_watch_add(self.store, "3666", "Home"), 0)
            self.assertIn("Added watch", out.getvalue())
            # Duplicate watch exits 1 with a clear message.
            self.assertEqual(run_watch_add(self.store, "3666", "Home"), 1)
            self.assertIn("Already watching", err.getvalue())
            # Listing shows the saved watch.
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(run_watch_list(self.store), 0)
            self.assertIn("3666 Home", out.getvalue())
            # Removing an unknown id exits 1.
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(run_watch_remove(self.store, 999), 1)
            # Removing the real watch exits 0.
            watch = self.store.list_watches()[0]
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(run_watch_remove(self.store, watch["id"]), 0)
            self.assertIn("Removed watch", out.getvalue())
            # Empty store reports no watches yet.
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(run_watch_list(self.store), 0)
            self.assertEqual(out.getvalue().strip(), "No watches yet.")

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(run_watch_add(self.store, "12", "Home"), 2)
        self.assertIn("four digits", err.getvalue())

    def test_cli_digest(self) -> None:
        # No watches yet: exit 1 with guidance.
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(run_digest(self.store, now=WATCH_NOW), 1)
        self.assertIn("No watches yet", err.getvalue())

        self.store.add_watch("3666", "Home")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(run_digest(self.store, now=WATCH_NOW), 0)
        line = out.getvalue().strip()
        self.assertIn("3666 Home", line)
        self.assertIn("1 planned interruption", line)
        self.assertIn("BALMATTUM", line)
        watch = self.store.list_watches()[0]
        self.assertEqual(watch["last_checked_at"], to_iso(WATCH_NOW))
        self.assertEqual(watch["last_event_count"], 1)

        # A second run reports no new events since the last check.
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(run_digest(self.store, now=WATCH_NOW), 0)
        self.assertIn("0 new since last check", out.getvalue())

        # --out writes the digest to a file and reports it on stdout.
        digest_path = Path(self._tmp.name) / "digest.txt"
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = run_digest(
                self.store, out_path=digest_path, now=WATCH_NOW
            )
        self.assertEqual(code, 0)
        self.assertIn("Wrote digest for 1 watches to", out.getvalue())
        file_text = digest_path.read_text(encoding="utf-8")
        self.assertIn("3666 Home", file_text)
        self.assertIn("1 planned interruption", file_text)


if __name__ == "__main__":
    unittest.main()