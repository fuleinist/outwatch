"""Tests for Australian postcode validation and network resolution."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from outwatch.postcodes import is_valid_postcode, postcode_to_state, resolve_postcode
from outwatch.store import OutageStore


class PostcodeTests(unittest.TestCase):
    """Tests covering all states, ACT ranges, VIC SQLite index, and invalid codes."""

    def test_validation(self) -> None:
        self.assertTrue(is_valid_postcode("3082"))
        self.assertTrue(is_valid_postcode("0800"))
        self.assertFalse(is_valid_postcode("12"))
        self.assertFalse(is_valid_postcode("30821"))
        self.assertFalse(is_valid_postcode("308a"))

    def test_state_ranges(self) -> None:
        self.assertEqual(postcode_to_state("3082"), "VIC")
        self.assertEqual(postcode_to_state("6000"), "WA")
        self.assertEqual(postcode_to_state("2000"), "NSW")
        self.assertEqual(postcode_to_state("2601"), "ACT")
        self.assertEqual(postcode_to_state("2905"), "ACT")
        self.assertEqual(postcode_to_state("4000"), "QLD")
        self.assertEqual(postcode_to_state("5000"), "SA")
        self.assertEqual(postcode_to_state("7000"), "TAS")
        self.assertEqual(postcode_to_state("0810"), "NT")
        self.assertEqual(postcode_to_state("9999"), "unknown")

    def test_nsw_and_qld_return_multiple_networks_with_warning(self) -> None:
        nsw = resolve_postcode("2000")
        self.assertEqual(nsw.state, "NSW")
        self.assertEqual(nsw.network_ids, ["ausgrid", "endeavour", "essential"])
        self.assertTrue(any("split is not available" in w for w in nsw.warnings))

        qld = resolve_postcode("4000")
        self.assertEqual(qld.state, "QLD")
        self.assertEqual(qld.network_ids, ["energex", "ergon"])
        self.assertTrue(any("split is not available" in w for w in qld.warnings))

    def test_single_distributor_states(self) -> None:
        self.assertEqual(resolve_postcode("6000").network_ids, ["westernpower"])
        self.assertEqual(resolve_postcode("5000").network_ids, ["sapn"])
        self.assertEqual(resolve_postcode("7000").network_ids, ["tasnetworks"])
        self.assertEqual(resolve_postcode("2600").network_ids, ["evoenergy"])
        self.assertEqual(resolve_postcode("0800").network_ids, ["powerwater"])

    def test_vic_uses_sqlite_index_when_available(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = OutageStore(
                db_path=Path(tmp) / "test.db",
                latest_path=Path(tmp) / "latest.json",
            )
            store.replace_postcodes(
                "VIC",
                [
                    ("3121", "RICHMOND", "CitiPower", "VIC"),
                    ("3082", "MILL PARK", "AusNet Services", "VIC"),
                ],
            )
            res_citipower = resolve_postcode("3121", store)
            self.assertEqual(res_citipower.state, "VIC")
            self.assertEqual(res_citipower.network_ids, ["citipower"])
            self.assertEqual(res_citipower.suburbs, ["RICHMOND"])

            res_ausnet = resolve_postcode("3082", store)
            self.assertEqual(res_ausnet.network_ids, ["ausnet"])


if __name__ == "__main__":
    unittest.main()
