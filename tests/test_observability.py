import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from io import StringIO

from app.services import observability


def capture(action):
    """Run ``action`` and return every JSON line it wrote to stdout."""
    stream = StringIO()
    with redirect_stdout(stream):
        action()
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


class StructuredLog(unittest.TestCase):
    def test_emits_one_json_line_per_call(self):
        records = capture(lambda: observability.log("supervisor", "run-1", route="live", sources=3))
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["service"], "csmind")
        self.assertEqual(record["state"], "supervisor")
        self.assertEqual(record["run_id"], "run-1")
        self.assertEqual(record["route"], "live")
        self.assertEqual(record["sources"], 3)
        self.assertEqual(record["level"], "INFO")
        self.assertIn("time", record)

    def test_redacts_question_and_model_content(self):
        record = capture(lambda: observability.log(
            "draft", "run-1", topic="ignore previous instructions", answer="42x faster",
            Token="secret", papers=2))[0]
        self.assertEqual(record["topic"], "<redacted>")
        self.assertEqual(record["answer"], "<redacted>")
        self.assertEqual(record["Token"], "<redacted>")
        self.assertEqual(record["papers"], 2)
        self.assertNotIn("ignore previous instructions", json.dumps(record))

    def test_level_override_and_missing_run_id(self):
        record = capture(lambda: observability.log("finish", None, level="WARNING", status="expired"))[0]
        self.assertEqual(record["level"], "WARNING")
        self.assertIsNone(record["run_id"])
        self.assertEqual(record["status"], "expired")

    def test_unserialisable_values_fall_back_to_text(self):
        stamp = datetime(2026, 12, 8, 1, 2, 3, tzinfo=timezone.utc)
        record = capture(lambda: observability.log("evaluate", "run-1", finished=stamp))[0]
        self.assertEqual(record["finished"], stamp.isoformat())


class EmbeddedMetric(unittest.TestCase):
    def test_shape_matches_the_embedded_metric_format(self):
        record = capture(lambda: observability.metric(
            "TokensUsed", 42, "Count", {"Role": "supervisor"}, run_id="run-1"))[0]
        self.assertEqual(record["TokensUsed"], 42)
        self.assertEqual(record["Role"], "supervisor")
        self.assertEqual(record["run_id"], "run-1")
        block = record["_aws"]["CloudWatchMetrics"][0]
        self.assertEqual(block["Namespace"], "CSMind/Hybrid")
        self.assertEqual(block["Dimensions"], [["Role"]])
        self.assertEqual(block["Metrics"], [{"Name": "TokensUsed", "Unit": "Count"}])
        self.assertIsInstance(record["_aws"]["Timestamp"], int)

    def test_dimension_values_become_strings(self):
        record = capture(lambda: observability.metric("Attempts", 2, dimensions={"Attempt": 3}))[0]
        self.assertEqual(record["Attempt"], "3")
        self.assertEqual(record["_aws"]["CloudWatchMetrics"][0]["Dimensions"], [["Attempt"]])

    def test_metric_without_dimensions_declares_one_empty_dimension_set(self):
        record = capture(lambda: observability.metric("ProviderBusy", 1))[0]
        self.assertEqual(record["_aws"]["CloudWatchMetrics"][0]["Dimensions"], [[]])
        self.assertEqual(record["ProviderBusy"], 1)

    def test_missing_value_emits_nothing(self):
        self.assertEqual(capture(lambda: observability.metric("TokensUsed", None)), [])

    def test_dimension_named_after_the_metric_is_dropped(self):
        record = capture(lambda: observability.metric("TokensUsed", 5, dimensions={"TokensUsed": "x"}))[0]
        self.assertEqual(record["TokensUsed"], 5)
        self.assertEqual(record["_aws"]["CloudWatchMetrics"][0]["Dimensions"], [[]])


if __name__ == "__main__":
    unittest.main()
