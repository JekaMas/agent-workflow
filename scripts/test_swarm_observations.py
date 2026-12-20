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


COMPLETE_USAGE = {"input_tokens": 60, "cached_input_tokens": 30, "cache_write_input_tokens": 0,
                  "output_tokens": 10, "reasoning_output_tokens": 2}


def event(event_type, **payload):
    return json.dumps({"type": event_type, "payload": payload}) + "\n"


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

    def test_selected_turns_deduplicate_shared_responses_without_inherited_settings(self):
        self.a.write_text(
            event("session_meta", id="root") + event("session_meta", id="inherited") +
            event("turn_context", turn_id="foreign-turn", model="foreign", effort="high") +
            usage(thread_id="inherited", turn_id="foreign-turn", response_id="foreign", usage=COMPLETE_USAGE) +
            event("turn_context", turn_id="turn", model="model", effort="medium") +
            usage(usage=COMPLETE_USAGE) + event("event_msg", type="task_complete", turn_id="turn")
        )
        self.b.write_text(
            event("turn_context", turn_id="other", model="model", effort="high") +
            usage(thread_id="fork", turn_id="other", usage=COMPLETE_USAGE) +
            usage(thread_id="fork", turn_id="other", response_id="response-2", usage=COMPLETE_USAGE) +
            event("event_msg", type="task_complete", turn_id="other")
        )
        report = summarize([self.a, self.b], selected_turns=[("root", "turn"), ("fork", "other")])
        self.assertEqual(report["status"], "observed")
        self.assertEqual(report["response_observations"], 2)
        self.assertEqual(report["duplicate_records"], 1)
        self.assertEqual(report["tokens"]["input_tokens"], 120)
        self.assertEqual(report["model_efforts"], [("model", "high"), ("model", "medium")])
        first, second = report["selected_turns"]
        self.assertEqual(first["model_efforts"], [("model", "medium")])
        self.assertEqual(second["model_efforts"], [("model", "high")])
        self.assertEqual(second["response_observations"], 2)
        self.assertEqual([first["shared_response_observations"], second["shared_response_observations"]], [1, 1])

    def test_selected_turns_are_partial_without_complete_terminal_evidence(self):
        self.a.write_text(usage(usage=COMPLETE_USAGE) +
                          usage(turn_id="aborted", response_id="response-2", usage=COMPLETE_USAGE) +
                          event("event_msg", type="turn_aborted", turn_id="aborted"))
        self.b.write_text(event("turn_context", turn_id="missing", model="unattributed", effort="low"))
        report = summarize([self.a, self.b], selected_turns=[("root", "turn"), ("root", "aborted"),
                                                             ("root", "missing")])
        self.assertEqual(report["status"], "partial")
        active, aborted, missing = report["selected_turns"]
        self.assertEqual((active["status"], active["terminal_events"]), ("partial", []))
        self.assertEqual((aborted["status"], aborted["terminal_events"]), ("partial", ["aborted"]))
        self.assertEqual((missing["status"], missing["model_efforts"]), ("unmeasured", []))

    def test_unqualified_context_and_terminal_never_cross_an_ambiguous_turn(self):
        self.a.write_text(usage(usage=COMPLETE_USAGE) +
                          event("turn_context", turn_id="turn", model="ambiguous", effort="high") +
                          event("event_msg", type="task_complete", turn_id="turn"))
        self.b.write_text(usage(thread_id="fork", response_id="response-2", usage=COMPLETE_USAGE))
        report = summarize([self.a, self.b], selected_turns=[("root", "turn")])
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["model_efforts"], [])
        self.assertEqual(report["selected_turns"][0]["terminal_events"], [])

    def test_selected_response_conflicts_are_not_silently_counted(self):
        self.a.write_text(usage(usage=COMPLETE_USAGE))
        self.b.write_text(usage(thread_id="fork", usage=COMPLETE_USAGE | {"input_tokens": 61}))
        with self.assertRaisesRegex(ValueError, "Conflicting usage"):
            summarize([self.a, self.b], selected_turns=[("root", "turn"), ("fork", "turn")])


if __name__ == "__main__":
    unittest.main()
