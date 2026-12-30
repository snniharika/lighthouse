import importlib
import os
import unittest
from unittest.mock import patch


class TestRateLimitConfiguration(unittest.TestCase):
    def setUp(self):
        self.rate_limit = importlib.import_module("app.rate_limit")

    def test_default_is_used_when_environment_variable_is_missing(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(
                self.rate_limit._positive_int(
                    "EVENT_INGEST_RATE_LIMIT_PER_MINUTE",
                    120,
                ),
                120,
            )

    def test_positive_environment_value_is_used(self):
        with patch.dict(
            os.environ,
            {"EVENT_INGEST_RATE_LIMIT_PER_MINUTE": "12000"},
            clear=True,
        ):
            self.assertEqual(
                self.rate_limit._positive_int(
                    "EVENT_INGEST_RATE_LIMIT_PER_MINUTE",
                    120,
                ),
                12000,
            )

    def test_module_loads_configured_limit(self):
        with patch.dict(
            os.environ,
            {"EVENT_INGEST_RATE_LIMIT_PER_MINUTE": "3000"},
            clear=True,
        ):
            configured_module = importlib.reload(self.rate_limit)
            self.assertEqual(
                configured_module.EVENT_INGEST_RATE_LIMIT_PER_MINUTE,
                3000,
            )
        importlib.reload(self.rate_limit)

    def test_non_positive_or_non_integer_values_are_rejected(self):
        for value in ("0", "-1", "one", "1.5"):
            with self.subTest(value=value), patch.dict(
                os.environ,
                {"EVENT_INGEST_RATE_LIMIT_PER_MINUTE": value},
                clear=True,
            ):
                with self.assertRaisesRegex(
                    ValueError, "must be a positive integer"
                ):
                    self.rate_limit._positive_int(
                        "EVENT_INGEST_RATE_LIMIT_PER_MINUTE",
                        120,
                    )


if __name__ == "__main__":
    unittest.main()
