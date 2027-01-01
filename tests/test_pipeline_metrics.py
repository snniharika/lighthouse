import unittest

from app import pipeline_metrics
from prometheus_client import generate_latest


class TestPipelineMetrics(unittest.TestCase):
    @staticmethod
    def _value(metric, sample_name):
        samples = [
            sample
            for family in metric.collect()
            for sample in family.samples
            if sample.name == sample_name
        ]
        return samples[0].value if samples else 0

    def test_pipeline_counters_have_no_user_or_event_labels(self):
        counters = (
            pipeline_metrics.EVENTS_ACCEPTED,
            pipeline_metrics.API_ABUSE_REQUESTS,
            pipeline_metrics.API_ABUSE_THRESHOLD_VIOLATIONS,
            pipeline_metrics.API_ABUSE_ALERTS_GENERATED,
            pipeline_metrics.EVENTS_PROCESSED,
            pipeline_metrics.EVENTS_FAILED,
            pipeline_metrics.EVENTS_DEAD_LETTERED,
            pipeline_metrics.OUTBOX_DISPATCHED,
            pipeline_metrics.OUTBOX_DISPATCH_FAILURES,
            pipeline_metrics.CELERY_TASK_FAILURES,
            pipeline_metrics.ELASTICSEARCH_INDEX_FAILURES,
            pipeline_metrics.REDIS_PUBLICATION_FAILURES,
            pipeline_metrics.PROCESS_EVENT_RECONCILIATION_EVENTS_EXAMINED,
            pipeline_metrics.PROCESS_EVENT_RECONCILIATION_EVENTS_RECOVERED,
            pipeline_metrics.PROCESS_EVENT_RECONCILIATION_FAILURES,
        )
        for counter in counters:
            with self.subTest(metric=counter._name):
                self.assertEqual(counter._labelnames, ())

        self.assertEqual(pipeline_metrics.RETRY_ATTEMPTS._labelnames, ("pipeline",))
        self.assertEqual(
            pipeline_metrics.RECOVERY_OPERATIONS._labelnames,
            ("resource",),
        )

    def test_counter_and_histogram_record_pipeline_outcomes(self):
        accepted_before = self._value(
            pipeline_metrics.EVENTS_ACCEPTED,
            "lighthouse_events_accepted_total",
        )
        pipeline_metrics.EVENTS_ACCEPTED.inc()
        self.assertEqual(
            self._value(
                pipeline_metrics.EVENTS_ACCEPTED,
                "lighthouse_events_accepted_total",
            ),
            accepted_before + 1,
        )

        processing_before = self._value(
            pipeline_metrics.EVENT_PROCESSING_DURATION,
            "lighthouse_event_processing_duration_seconds_count",
        )
        pipeline_metrics.EVENT_PROCESSING_DURATION.observe(0.125)
        self.assertEqual(
            self._value(
                pipeline_metrics.EVENT_PROCESSING_DURATION,
                "lighthouse_event_processing_duration_seconds_count",
            ),
            processing_before + 1,
        )

    def test_api_abuse_metrics_are_exposed_without_labels(self):
        exposition = generate_latest().decode("utf-8")
        for name in (
            "lighthouse_api_abuse_requests_observed_total",
            "lighthouse_api_abuse_threshold_violations_total",
            "lighthouse_api_abuse_alerts_generated_total",
        ):
            with self.subTest(metric=name):
                self.assertIn(name, exposition)


if __name__ == "__main__":
    unittest.main()
