"""Tests for the restorecast estimate module: buckets, percentiles, summaries."""

from __future__ import annotations

import unittest

from outwatch.estimate import (
    build_summary,
    bucket_cause,
    confidence_for,
    estimate_for_outage,
    format_duration,
    percentile,
    summarise_durations,
)


def _sample(
    outage_id: str,
    duration: int | None,
    cause: str = "",
    started: str = "2026-11-01T00:00:00+11:00",
    restored: str = "2026-11-01T01:00:00+11:00",
    source: str = "feed_actual",
    kind: str = "unplanned",
) -> dict[str, object]:
    """Build one history sample dict with deterministic timestamps."""
    return {
        "network_id": "ausnet",
        "outage_id": f"ausnet:{outage_id}",
        "kind": kind,
        "cause": cause,
        "cause_bucket": bucket_cause(cause),
        "suburbs": ["Melton"],
        "started_at": started,
        "restored_at": restored,
        "duration_minutes": duration,
        "customers_affected": 100,
        "source": source,
        "recorded_at": "2026-12-07T06:05:00+11:00",
    }


class CauseBucketTests(unittest.TestCase):
    """Verify free-text causes map onto the fixed buckets."""

    def test_bucket_cause_known_causes(self) -> None:
        self.assertEqual(bucket_cause("Storm damage"), "weather")
        self.assertEqual(bucket_cause("Wind gust"), "weather")
        self.assertEqual(bucket_cause("Tree on lines"), "vegetation")
        self.assertEqual(bucket_cause("Transformer failure"), "equipment")
        self.assertEqual(bucket_cause("Cable fault"), "equipment")
        self.assertEqual(bucket_cause("Vehicle accident"), "third-party")
        self.assertEqual(bucket_cause("Excavation damage"), "third-party")
        self.assertEqual(bucket_cause("Overload on feeder"), "overload")

    def test_bucket_cause_empty_and_unrecognised(self) -> None:
        self.assertEqual(bucket_cause(""), "unknown")
        self.assertEqual(bucket_cause("   "), "unknown")
        self.assertEqual(bucket_cause(None), "unknown")  # type: ignore[arg-type]
        self.assertEqual(bucket_cause("Mystery reason"), "unknown")


class PercentileTests(unittest.TestCase):
    """Verify nearest-rank percentiles and their clamping."""

    def test_percentile_single_value(self) -> None:
        for pct in (10, 50, 90):
            self.assertEqual(percentile([61], pct), 61)

    def test_percentile_four_values(self) -> None:
        values = [39, 61, 85, 121]
        self.assertEqual(percentile(values, 10), 39)
        self.assertEqual(percentile(values, 50), 61)
        self.assertEqual(percentile(values, 90), 121)

    def test_percentile_clamps_extreme_values(self) -> None:
        self.assertEqual(percentile([5, 10], 0), 5)
        self.assertEqual(percentile([5, 10], 100), 10)

    def test_percentile_rejects_empty(self) -> None:
        with self.assertRaises(ValueError):
            percentile([], 50)

    def test_summarise_durations(self) -> None:
        self.assertIsNone(summarise_durations([]))
        stats = summarise_durations([39, 61, 85, 121])
        self.assertEqual(stats["n"], 4)
        self.assertEqual(stats["median_minutes"], 61)
        self.assertEqual(stats["p10_minutes"], 39)
        self.assertEqual(stats["p90_minutes"], 121)


class ConfidenceTests(unittest.TestCase):
    """Verify the confidence thresholds at the 3 and 8 sample boundaries."""

    def test_confidence_for(self) -> None:
        self.assertEqual(confidence_for(0), "insufficient")
        self.assertEqual(confidence_for(2), "insufficient")
        self.assertEqual(confidence_for(3), "early")
        self.assertEqual(confidence_for(7), "early")
        self.assertEqual(confidence_for(8), "ok")
        self.assertEqual(confidence_for(40), "ok")


class FormatDurationTests(unittest.TestCase):
    """Verify the short deterministic duration labels."""

    def test_format_duration(self) -> None:
        self.assertEqual(format_duration(45), "45 m")
        self.assertEqual(format_duration(95), "1 h 35 m")
        self.assertEqual(format_duration(120), "2 h")
        self.assertEqual(format_duration(1500), "1 d 1 h")
        self.assertEqual(format_duration(2880), "2 d")


class BuildSummaryTests(unittest.TestCase):
    """Verify summary totals, ordering, window and source counts."""

    def _samples(self) -> list[dict[str, object]]:
        return [
            _sample("W1", 30, "Storm"),
            _sample("W2", 60, "Storm"),
            _sample("W3", 90, "Storm"),
            _sample("V1", 45, "Tree"),
            _sample("V2", 75, "Tree"),
        ]

    def test_build_summary_counts_and_order(self) -> None:
        summary = build_summary(self._samples())
        self.assertEqual(summary["total_samples"], 5)
        buckets = summary["buckets"]
        self.assertEqual([b["cause_bucket"] for b in buckets], ["weather", "vegetation"])
        self.assertEqual(buckets[0]["n"], 3)
        self.assertEqual(buckets[0]["median_minutes"], 60)
        self.assertEqual(buckets[0]["confidence"], "early")
        self.assertEqual(buckets[1]["n"], 2)
        self.assertEqual(buckets[1]["confidence"], "insufficient")
        self.assertEqual(len(summary["aggregates"]), 1)
        self.assertEqual(summary["aggregates"][0]["kind"], "unplanned")
        self.assertEqual(summary["aggregates"][0]["n"], 5)

    def test_build_summary_window_and_sources(self) -> None:
        samples = self._samples()
        samples[0]["started_at"] = "2026-10-01T00:00:00+11:00"
        samples[4]["restored_at"] = "2026-11-30T23:59:00+11:00"
        samples[4]["source"] = "observed_close"
        summary = build_summary(samples)
        self.assertEqual(summary["window"]["from"], "2026-10-01T00:00:00+11:00")
        self.assertEqual(summary["window"]["to"], "2026-11-30T23:59:00+11:00")
        self.assertEqual(summary["sources"]["feed_actual"], 4)
        self.assertEqual(summary["sources"]["observed_close"], 1)

    def test_build_summary_skips_missing_durations_and_planned(self) -> None:
        samples = self._samples()
        samples.append(_sample("X1", None, "Storm"))
        samples.append(_sample("P1", 20, kind="planned"))
        summary = build_summary(samples)
        # total_samples counts the unplanned rows including the None duration;
        # the None-duration row is skipped from bucket statistics.
        self.assertEqual(summary["total_samples"], 6)
        self.assertEqual(summary["buckets"][0]["n"], 3)  # weather keeps 3 cases
        planned_only = build_summary([samples[-1]])
        self.assertEqual(planned_only["total_samples"], 0)
        self.assertEqual(planned_only["buckets"], [])

    def test_build_summary_derives_bucket_from_cause(self) -> None:
        sample = _sample("D1", 50, "Tree on lines")
        sample.pop("cause_bucket")
        summary = build_summary([sample])
        self.assertEqual(summary["buckets"][0]["cause_bucket"], "vegetation")


class EstimateForOutageTests(unittest.TestCase):
    """Verify per-outage estimate selection across basis and confidence."""

    def _summary_with(self, n_weather: int, n_other: int = 0) -> dict[str, object]:
        samples: list[dict[str, object]] = []
        for i in range(n_weather):
            samples.append(_sample(f"W{i}", 30 + i, "Storm"))
        for i in range(n_other):
            samples.append(_sample(f"O{i}", 50 + i, "Overload"))
        return build_summary(samples)

    def test_cause_bucket_basis_when_bucket_has_samples(self) -> None:
        summary = self._summary_with(8)
        est = estimate_for_outage({"kind": "unplanned", "cause": "Storm"}, summary)
        self.assertIsNotNone(est)
        self.assertEqual(est["basis"], "cause")
        self.assertEqual(est["cause_bucket"], "weather")
        self.assertEqual(est["confidence"], "ok")
        self.assertEqual(est["label"], "Typically back in about 33 m")
        self.assertEqual(est["note"], "Estimate, not a promise.")
        self.assertEqual(est["p10_minutes"], 30)
        self.assertEqual(
            est["range_label"],
            "80% of 8 completed cases: 30 m to 37 m",
        )

    def test_network_basis_when_cause_bucket_is_thin(self) -> None:
        # unknown bucket has only 1 case; aggregate unplanned has 8.
        summary = self._summary_with(1, 7)
        est = estimate_for_outage({"kind": "unplanned", "cause": "Mystery"}, summary)
        self.assertIsNotNone(est)
        self.assertEqual(est["basis"], "network")
        self.assertEqual(est["n"], 8)
        self.assertEqual(est["confidence"], "ok")

    def test_insufficient_when_all_buckets_thin(self) -> None:
        summary = self._summary_with(2)
        est = estimate_for_outage({"kind": "unplanned", "cause": "Storm"}, summary)
        self.assertIsNotNone(est)
        self.assertEqual(est["confidence"], "insufficient")
        self.assertIsNone(est["median_minutes"])
        self.assertIsNone(est["p10_minutes"])
        self.assertIsNone(est["p90_minutes"])
        self.assertEqual(est["label"], "Not enough history for an estimate")
        self.assertEqual(est["range_label"], "")
        self.assertEqual(est["note"], "2 completed cases so far. 3 are needed.")

    def test_insufficient_without_summary(self) -> None:
        est = estimate_for_outage({"kind": "unplanned", "cause": ""}, None)
        self.assertIsNotNone(est)
        self.assertEqual(est["confidence"], "insufficient")
        self.assertEqual(est["n"], 0)
        self.assertEqual(est["note"], "0 completed cases so far. 3 are needed.")

    def test_planned_outages_get_no_estimate(self) -> None:
        summary = self._summary_with(8)
        self.assertIsNone(estimate_for_outage({"kind": "planned"}, summary))
        self.assertIsNone(estimate_for_outage({}, summary))
        self.assertIsNone(estimate_for_outage(None, summary))


if __name__ == "__main__":
    unittest.main()
