"""End-to-end local HTTP server tests using an ephemeral localhost port."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from outwatch.cli import run_collect
from outwatch.normalize import MELBOURNE_TZ
from outwatch.server import ServerContext, create_server
from outwatch.store import OutageStore

FIXTURES_DIR = Path(__file__).parent / "fixtures"
FIXED_NOW = datetime(2026, 12, 7, 6, 5, tzinfo=MELBOURNE_TZ)


class ServerHttpTests(unittest.TestCase):
    """Spin up ThreadingHTTPServer on port 0 and test all HTTP routes."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        store = OutageStore(
            db_path=Path(cls._tmp.name) / "outwatch.db",
            latest_path=Path(cls._tmp.name) / "latest.json",
        )
        run_collect(
            store=store,
            fixture_dir=FIXTURES_DIR,
            now=FIXED_NOW,
            stream=io.StringIO(),
        )
        ctx = ServerContext(
            store=store,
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

    def _get(self, path: str) -> tuple[int, str, bytes]:
        try:
            with urllib.request.urlopen(f"{self.base}{path}", timeout=5) as resp:
                return resp.status, resp.headers.get("Content-Type", ""), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers.get("Content-Type", ""), exc.read()

    def _get_json(self, path: str) -> tuple[int, dict[str, Any]]:
        code, _ctype, body = self._get(path)
        return code, json.loads(body.decode("utf-8"))

    def test_health_and_coverage_http(self) -> None:
        code, health = self._get_json("/api/health")
        self.assertEqual(code, 200)
        self.assertTrue(health["ok"])

        code, cov = self._get_json("/api/coverage")
        self.assertEqual(code, 200)
        self.assertGreaterEqual(len(cov["networks"]), 12)

    def test_lookup_valid_and_invalid_postcodes(self) -> None:
        code, vic = self._get_json("/api/lookup?postcode=3082")
        self.assertEqual(code, 200)
        self.assertEqual(vic["state"], "VIC")
        self.assertGreater(len(vic["outages"]), 0)

        code, wa = self._get_json("/api/lookup?postcode=6000")
        self.assertEqual(code, 200)
        self.assertEqual(wa["state"], "WA")
        self.assertGreater(len(wa["outages"]), 0)

        code, bad = self._get_json("/api/lookup?postcode=12")
        self.assertEqual(code, 400)
        self.assertIn("error", bad)

    def test_outages_and_snapshots_routes(self) -> None:
        code, data = self._get_json("/api/outages?network=ausnet")
        self.assertEqual(code, 200)
        self.assertEqual(data["network"], "ausnet")

        code, bad = self._get_json("/api/outages?network=nope")
        self.assertEqual(code, 400)
        self.assertIn("error", bad)

        code, snaps = self._get_json("/api/snapshots?network=ausnet&limit=5")
        self.assertEqual(code, 200)
        self.assertEqual(len(snaps["snapshots"]), 1)

    def test_estimates_route(self) -> None:
        code, data = self._get_json("/api/estimates?network=ausnet")
        self.assertEqual(code, 200)
        self.assertEqual(data["network"], "ausnet")
        self.assertEqual(data["summary"]["total_samples"], 4)
        self.assertEqual(data["summary"]["buckets"][0]["cause_bucket"], "unknown")
        self.assertEqual(data["summary"]["buckets"][0]["confidence"], "early")

        code, ausgrid = self._get_json("/api/estimates?network=ausgrid")
        self.assertEqual(code, 200)
        self.assertIsNone(ausgrid["summary"])
        self.assertEqual(ausgrid["message"], "This network is not collected.")

        code, bad = self._get_json("/api/estimates?network=nope")
        self.assertEqual(code, 400)
        self.assertIn("Unknown network", bad["error"])

    def test_static_assets_and_404(self) -> None:
        code, ctype, body = self._get("/")
        self.assertEqual(code, 200)
        self.assertIn("text/html", ctype)
        self.assertIn(b"outwatch", body)

        code_css, ctype_css, _ = self._get("/styles.css")
        self.assertEqual(code_css, 200)
        self.assertIn("text/css", ctype_css)

        code_js, ctype_js, _ = self._get("/app.js")
        self.assertEqual(code_js, 200)
        self.assertIn("javascript", ctype_js)

        code_404, err = self._get_json("/does-not-exist")
        self.assertEqual(code_404, 404)
        self.assertIn("error", err)


if __name__ == "__main__":
    unittest.main()
