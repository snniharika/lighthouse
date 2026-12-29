import importlib.util
from pathlib import Path
import unittest


_BENCHMARK_PATH = (
    Path(__file__).resolve().parents[1]
    / "benchmarks"
    / "benchmark_pipeline.py"
)
_SPEC = importlib.util.spec_from_file_location(
    "benchmark_pipeline",
    _BENCHMARK_PATH,
)
benchmark_pipeline = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(benchmark_pipeline)


class TestPipelineBenchmarkSummary(unittest.TestCase):
    def test_zero_events_have_zero_counts_and_undefined_rates(self):
        summary = benchmark_pipeline.summarize_persisted_state([], [])
        submissions = benchmark_pipeline.summarize_submissions([])

        self.assertEqual(submissions["submitted"], 0)
        self.assertEqual(submissions["accepted"], 0)
        self.assertEqual(submissions["failed"], 0)
        self.assertEqual(summary["events_processed"], 0)
        self.assertEqual(summary["events_failed"], 0)
        self.assertEqual(summary["events_dead_lettered"], 0)
        self.assertEqual(summary["events_pending_or_processing"], 0)
        self.assertEqual(summary["total_retries"], 0)
        self.assertIsNone(summary["retry_rate"])
        self.assertIsNone(summary["processing_failure_rate"])

    def test_failed_events_and_persisted_retries_use_distinct_denominators(self):
        summary = benchmark_pipeline.summarize_persisted_state(
            [
                ("PROCESSED", 2),
                ("FAILED", 2),
                ("DEAD_LETTER", 3),
                ("PROCESSING", 2),
                ("PENDING", 0),
                ("DEAD_LETTER", 0),
            ],
            [
                ("DISPATCHED", 1),
                ("PENDING", 3),
                ("DEAD_LETTER", 2),
            ],
        )

        self.assertEqual(summary["events_processed"], 1)
        self.assertEqual(summary["events_failed"], 1)
        self.assertEqual(summary["events_dead_lettered"], 2)
        self.assertEqual(summary["events_pending_or_processing"], 2)
        self.assertEqual(summary["event_retries"], 5)
        self.assertEqual(summary["outbox_retries"], 3)
        self.assertEqual(summary["outbox_dead_lettered"], 1)
        self.assertEqual(summary["total_retries"], 8)
        self.assertEqual(summary["total_attempts"], 15)
        self.assertAlmostEqual(summary["retry_rate"], 8 / 15)
        self.assertEqual(summary["failed_processing_attempts"], 7)
        self.assertEqual(summary["resolved_processing_attempts"], 8)
        self.assertAlmostEqual(summary["processing_failure_rate"], 7 / 8)

    def test_http_failure_responses_do_not_create_retry_counts(self):
        result = benchmark_pipeline.summarize_submissions(
            [
                (12.0, 202, 101),
                (18.0, 503, None),
                (22.0, "ERROR", None),
            ]
        )

        self.assertEqual(result["submitted"], 3)
        self.assertEqual(result["accepted"], 1)
        self.assertEqual(result["failed"], 2)
        self.assertEqual(result["event_ids"], [101])


if __name__ == "__main__":
    unittest.main()
