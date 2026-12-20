"""Unittest output and immutable capture recovery, with real local runner fixtures."""
import copy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts import requirement_tests as evidence
from scripts import test_requirement_tests as fixtures


class UnittestObservationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.RequirementEvidenceGraphTest()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.root = self.fixture.root
        self.manifest = self.fixture.manifest
        self.graph = self.fixture.graph
        self.write_manifest = self.fixture.write_manifest

    def test_unittest_observer_handles_docstring_descriptions(self) -> None:
        raw = "\n".join((
            "test_ok (pkg.Case.test_ok)", "A useful description. ... ok",
            "test_fail (pkg.Case.test_fail)", "A failing assertion. ... FAIL",
            "test_error (pkg.Case.test_error)", "An exception. ... ERROR",
            "test_skip (pkg.Case.test_skip)", "Unavailable fixture. ... skipped 'reason'",
            "test_expected (pkg.Case.test_expected)", "Known failure. ... expected failure",
            "test_unexpected (pkg.Case.test_unexpected)", "Unexpected pass. ... unexpected success",
            "test_old (pkg.Case)", "Older qualified-name format. ... ok",
            "test_noisy (pkg.Case.test_noisy)", "Description. ... child output", "more output", "ok",
            "test_fail (pkg.Case.test_fail) ... ok",
            "test_unfinished (pkg.Case.test_unfinished)", "Description without an outcome.",
            "Ran 10 tests in 0.1s", "OK",
        ))
        self.assertEqual({
            "unittest::pkg.Case.test_ok": "pass", "unittest::pkg.Case.test_fail": "fail",
            "unittest::pkg.Case.test_error": "fail", "unittest::pkg.Case.test_skip": "skip",
            "unittest::pkg.Case.test_expected": "skip", "unittest::pkg.Case.test_unexpected": "fail",
            "unittest::pkg.Case.test_old": "pass", "unittest::pkg.Case.test_noisy": "pass",
        }, evidence.parse_unittest_events(raw))
        self.assertEqual({}, evidence.parse_unittest_events("Ran 2 tests in 0.1s\n\nOK\n"))


    def captured_unparsed_report(self):
        graph = self.graph()
        source = self.root / "retained.json"
        with patch.object(evidence, "parse_unittest_events", return_value={}):
            report = evidence.run_selection(graph, graph.select(all_cases=True), source)
        self.assertEqual("incomplete", report["status"])
        self.assertTrue(all(row["status"] == "missing" for row in report["cases"].values()))
        return graph, source, report

    def test_incomplete_headers_do_not_own_following_results(self):
        for ending, outcome in (("ok", "pass"), ("FAIL", "fail"), ("ERROR", "fail"),
                                ("skipped 'reason'", "skip"), ("expected failure", "skip"),
                                ("unexpected success", "fail")):
            raw = "test_a (pkg.Case.test_a)\ntest_b (pkg.Case.test_b) ... " + ending + "\n"
            for stream in (raw, raw.replace("\n", "\r\n")):
                with self.subTest(ending=ending, crlf="\r" in stream):
                    self.assertEqual({"unittest::pkg.Case.test_b": outcome},
                                     evidence.parse_unittest_events(stream))
        self.assertEqual({"unittest::pkg.Case.test_c": "fail", "unittest::pkg.Case.test_b": "pass"},
                         evidence.parse_unittest_events(
                             "test_c (pkg.Case.test_c) ... FAIL\n"
                             "test_a (pkg.Case.test_a)\nunfinished child output\nok\n"
                             "test_b (pkg.Case.test_b) ... ok\n"))
        self.assertEqual({"unittest::pkg.Case.test_b": "pass"}, evidence.parse_unittest_events(
            "test_a (pkg.Case.test_a\ntest_b (pkg.Case.test_b) ... ok\n"))

    def test_unittest_reparse_keeps_mixed_stream_header_ownership(self):
        source = self.root / "tests/ownership_test.py"
        source.write_text("print('test_unfinished (pkg.Case.test_unfinished)')\n" + source.read_text())
        for case in self.manifest["cases"]:
            case["source_sha256"] = evidence.sha256_bytes(source.read_bytes())
        self.write_manifest()
        graph, capture, _ = self.captured_unparsed_report()
        with patch.object(evidence, "run_process", side_effect=AssertionError("Do not rerun captures")):
            recovered = evidence.reparse_unittest_report(graph, capture)
        self.assertEqual("passed", recovered["status"])
        self.assertEqual({row["test_id"] for row in graph.cases.values()},
                         set(recovered["commands"][0]["observed_tests"]))

    def test_owned_terminal_outcome_survives_stray_output_and_malformed_header(self):
        raw = "\n".join((
            "test_inline (pkg.Case.test_inline) ... FAIL", "ok",
            "test_broken (pkg.Case.test_broken", "ok",
            "test_description (pkg.Case.test_description)", "A description ... ERROR", "ok",
            "test_child (pkg.Case.test_child) ... child output", "ok", "FAIL", "ok",
            "test_orphan (pkg.Case.test_orphan) ... child output",
            "test_broken_again (pkg.Case.test_broken_again", "ok",
            "test_valid (pkg.Case.test_valid) ... ok",
        ))
        self.assertEqual({
            "unittest::pkg.Case.test_inline": "fail",
            "unittest::pkg.Case.test_description": "fail",
            "unittest::pkg.Case.test_child": "fail",
            "unittest::pkg.Case.test_valid": "pass",
        }, evidence.parse_unittest_events(raw))


    def test_unittest_reparse_reuses_exact_capture_without_execution(self) -> None:
        graph, source, report = self.captured_unparsed_report()
        original = source.read_bytes()
        with patch.object(evidence, "run_process", side_effect=AssertionError("Do not rerun captured tests")):
            recovered = evidence.reparse_unittest_report(graph, source)
        self.assertEqual("passed", recovered["status"])
        self.assertTrue(all(row["status"] == "passed" for row in recovered["cases"].values()))
        self.assertEqual(original, source.read_bytes())
        self.assertEqual(report["started_at"], recovered["started_at"])
        self.assertEqual(report["finished_at"], recovered["finished_at"])
        self.assertFalse(recovered["observation_recovery"]["executed_commands"])
        self.assertEqual(recovered, evidence.reparse_unittest_report(graph, source))


    def test_unittest_reparse_rejects_changed_inputs_and_adverse_results(self) -> None:
        graph, source, report = self.captured_unparsed_report()
        for mutation in ("failed_report", "failed_command", "conflicting_observation"):
            changed = copy.deepcopy(report)
            if mutation == "failed_report":
                changed["status"] = "failed"
            elif mutation == "failed_command":
                changed["commands"][0]["exit_code"] = 1
            else:
                first = next(iter(graph.cases.values()))["test_id"]
                changed["commands"][0]["observed_tests"][first] = "fail"
            candidate = self.root / (mutation + ".json")
            candidate.write_text(json.dumps(changed), encoding="utf-8")
            with self.subTest(mutation=mutation), self.assertRaises(evidence.MatrixError):
                evidence.reparse_unittest_report(graph, candidate)
        self.manifest["commands"][0]["env"] = {"CHANGED_INPUT": "1"}
        self.write_manifest()
        with self.assertRaises(evidence.MatrixError):
            evidence.reparse_unittest_report(self.graph(), source)


    def test_unittest_reparse_rejects_tampered_capture(self) -> None:
        graph, source, report = self.captured_unparsed_report()
        artifact = Path(report["commands"][0]["stderr_artifact"])
        artifact.write_bytes(artifact.read_bytes() + b"changed capture\n")
        with self.assertRaises(evidence.MatrixError):
            evidence.reparse_unittest_report(graph, source)


if __name__ == "__main__":
    unittest.main()
