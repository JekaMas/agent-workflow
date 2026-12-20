import json
from pathlib import Path
import tempfile
import unittest

if __package__:
    from .swarm_observations import summarize
else:
    from swarm_observations import summarize


def usage(**changes):
    return json.dumps({"type": "token_usage_record", "payload": {
        "thread_id": "root", "turn_id": "turn", "response_id": "response-1",
        "model": "model", "usage": {"input_tokens": 60, "cached_input_tokens": 30, "output_tokens": 10},
        "thread_token_usage": {"input_tokens": 1000},
    } | changes}) + "\n"


class SwarmObservationCases(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.a, self.b = root / "first.jsonl", root / "second.jsonl"

    def test_native_response_dedup_and_cumulative_exclusion(self):
        self.a.write_text(usage())
        self.b.write_text(usage(thread_id="fork", turn_id="different") +
                          usage(thread_id="fork", response_id="response-2", usage={"input_tokens": 80}))
        report = summarize([self.a, self.b])
        self.assertEqual(report["response_observations"], 2)
        self.assertEqual(report["duplicate_records"], 1)
        self.assertEqual(report["tokens"]["input_tokens"], 140)
        self.assertEqual(report["tokens"]["cached_input_tokens"], 30)
        self.assertEqual(report["unknown_response_counts"]["cached_input_tokens"], 1)
        self.b.write_text(usage(usage={"input_tokens": 30}))
        with self.assertRaisesRegex(ValueError, "Conflicting usage"):
            summarize([self.a, self.b])

    def test_incomplete_or_unmeasured_streams_are_explicit(self):
        self.a.write_text('{"type":"turn_context","payload":{"model":"model","effort":"high"}}\n')
        self.b.write_text(usage().strip())
        report = summarize([self.a, self.b])
        self.assertEqual(report["unmeasured_streams"], [str(self.a)])
        self.assertEqual(report["model_efforts"], [("model", "high")])
        self.assertEqual(report["response_observations"], 1)
        self.assertEqual(report["status"], "partial")
        self.b.write_text(usage() + '{"type":')
        report = summarize([self.b])
        self.assertEqual(report["streams"][0]["incomplete_tail_bytes"], len('{"type":'))
        self.assertEqual(report["status"], "partial")
        self.assertEqual(summarize([self.a])["status"], "unmeasured")
        self.assertEqual(summarize([self.a])["tokens"], {})


if __name__ == "__main__":
    unittest.main()
