"""Mechanical comparison claims, using synthetic records only."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scripts.comparison_receipt import ComparisonError, compare


class ComparisonReceiptTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.frame = {
            "schema_version": 1, "mode": "classification", "operation": "example",
            "population": "fixture", "partition": "development", "evaluator_sha256": "1" * 64,
            "reference_sha256": "2" * 64,
            "cases": [{"id": "p", "reference": True}, {"id": "n", "reference": False},
                      {"id": "u", "reference": None}],
        }

    def fixture(self, before, after):
        frame = self.root / "frame.json"
        frame.write_text(json.dumps(self.frame))
        fingerprint = hashlib.sha256(frame.read_bytes()).hexdigest()
        paths = [frame]
        for name, rows in (("before", before), ("after", after)):
            path = self.root / (name + ".json")
            path.write_text(json.dumps({
                "revision": name, "configuration_sha256": "3" * 64,
                "frame_sha256": fingerprint, "observations": rows,
            }))
            paths.append(path)
        return paths

    def decisions(self, **values):
        return [{"id": key, "decision": decision} for key, decision in values.items()]

    def test_classification_keeps_unknown_and_abstention_in_their_denominators(self):
        paths = self.fixture(self.decisions(p="abstain", n="positive", u="positive"),
                             self.decisions(p="positive", n="negative", u="positive"))
        result = compare(*paths)
        self.assertEqual(result["status"], "comparable")
        self.assertEqual(result["baseline_counts"]["abstained_positive"], 1)
        self.assertEqual(result["baseline_counts"]["fn"], 1)
        self.assertEqual(result["baseline_counts"]["fp"], 1)
        self.assertEqual(result["baseline_counts"]["unadjudicated_positive"], 1)
        self.assertAlmostEqual(result["baseline_counts"]["coverage"], 2/3)
        self.assertEqual(result["deltas"]["tp"], 1)
        self.assertFalse(result["qualification_created"])

    def test_missing_case_or_substituted_frame_cannot_claim_a_delta(self):
        paths = self.fixture(self.decisions(p="positive", n="negative", u="abstain"),
                             self.decisions(n="negative"))
        partial = compare(*paths)
        self.assertEqual(partial["status"], "partial")
        self.assertIsNone(partial["deltas"])
        self.assertEqual(partial["candidate_counts"]["reference_positives"], 1)
        self.assertIsNone(partial["candidate_counts"]["recall"])
        self.assertIsNone(partial["candidate_counts"]["precision"])
        after = json.loads(paths[2].read_text())
        after["frame_sha256"] = "0" * 64
        paths[2].write_text(json.dumps(after))
        with self.assertRaisesRegex(ComparisonError, "frozen comparison frame"):
            compare(*paths)

    def test_runtime_requires_matching_output_and_terminal_scope(self):
        self.frame.update(mode="equivalent-runtime", start="admitted", finish="exported",
                          cache_state="warm", cases=[{"id": "p"}])
        row = {"id": "p", "outcome": "completed", "output_sha256": "b" * 64}
        paths = self.fixture([row | {"elapsed_seconds": 5}], [row | {"elapsed_seconds": 3}])
        self.assertEqual(compare(*paths)["totals"]["delta_seconds"], -2)
        changed = row | {"output_sha256": "c" * 64, "elapsed_seconds": 1}
        paths = self.fixture([row | {"elapsed_seconds": 5}], [changed])
        result = compare(*paths)
        self.assertEqual(result["status"], "noncomparable")
        self.assertIsNone(result["totals"])
        paths = self.fixture([row | {"elapsed_seconds": 5}], [row | {"outcome": "failed", "elapsed_seconds": 1}])
        self.assertEqual(compare(*paths)["rows"][0]["status"], "incomplete")

    def tradeoff_policy(self, **overrides):
        path = self.root / "tradeoff.json"
        path.write_text(json.dumps({
            "schema_version": 1, "false_positive_cost_range": [0.5, 2],
            "min_coverage": 0.9, "max_coverage_drop": 0,
        } | overrides))
        return path

    def test_three_recovered_findings_can_justify_one_false_positive(self):
        self.frame["cases"] = [{"id": key, "reference": key != "n"} for key in ("a", "b", "c", "n")]
        paths = self.fixture(self.decisions(a="negative", b="negative", c="negative", n="negative"),
                             self.decisions(a="positive", b="positive", c="positive", n="positive"))
        result = compare(*paths, self.tradeoff_policy())["tradeoff"]
        self.assertTrue(result["eligible"])
        self.assertEqual([r["conservative"] for r in result["benefit_at_cost_endpoints"]], [2.5, 1])
        self.assertFalse(compare(*paths, self.tradeoff_policy(min_precision=0.95))["tradeoff"]["eligible"])

    def test_unadjudicated_changes_and_abstentions_are_not_free(self):
        paths = self.fixture(self.decisions(p="negative", n="negative", u="negative"),
                             self.decisions(p="positive", n="abstain", u="positive"))
        result = compare(*paths, self.tradeoff_policy())["tradeoff"]
        self.assertFalse(result["eligible"])
        self.assertEqual(result["paired_changes"]["unadjudicated_positive_added"], 1)
        self.assertIn("nonpositive_worst_case_benefit", result["failed"])
        self.assertIn("coverage_guard", result["failed"])

    def test_positive_net_gain_can_still_fail_incumbent_retention(self):
        self.frame["cases"] = [{"id": key, "reference": True} for key in "abc"]
        paths = self.fixture(self.decisions(a="positive", b="negative", c="negative"),
                             self.decisions(a="negative", b="positive", c="positive"))
        result = compare(*paths, self.tradeoff_policy(min_tp_retention=0.95))["tradeoff"]
        self.assertEqual(result["avoided_fn"], 1)
        self.assertEqual(result["paired_changes"]["true_positive_recovered"], 2)
        self.assertEqual(result["paired_changes"]["true_positive_lost"], 1)
        self.assertIn("true_positive_retention_guard", result["failed"])


if __name__ == "__main__":
    unittest.main()
