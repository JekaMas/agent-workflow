"""Local execution proofs for immutable generations and reviewed integration queues."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts import comparison_receipt
from scripts import swarm_flow as flow


CLI = Path(__file__).with_name("swarm_generations.py")


class SwarmGenerationTests(unittest.TestCase):
    def setUp(self):
        location = tempfile.TemporaryDirectory()
        self.addCleanup(location.cleanup)
        self.root = Path(location.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Generation fixture")
        self.git("config", "user.email", "generations@example.invalid")
        for name in ("a.py", "b.py", "c.py"):
            (self.repo / name).write_text("value = 0\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")
        self.resource = self.root / "dataset"
        self.resource.write_text("original reusable observations")
        self.comparison = self.root / "comparison"
        self.comparison.write_text("matched comparison receipt")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def ref(self, path):
        return {"path": str(path), "sha256": sha256(path.read_bytes()).hexdigest()}

    def write(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data))
        return path

    def cli(self, mode, run_dir, *args, code=0):
        result = subprocess.run([sys.executable, "-B", str(CLI), mode, "--run-dir", str(run_dir), *args],
                                capture_output=True, text=True, check=False)
        self.assertEqual(code, result.returncode, result.stdout + result.stderr)
        return json.loads(result.stderr if code else result.stdout)

    def proposal(self, name, path="a.py", effect=None):
        return {"id": name, "track": "lexical", "owner": "research-" + name,
                "objective": f"Compare {name} against the same recorded baseline",
                "writes": [path], "effects": [effect or name], "resources": ["data"]}

    def generation(self, name, proposals, previous=None, base=None, *, code=0):
        manifest = self.write(f"{name}-manifest.json", {
            "name": name, "base_revision": base or self.base, "previous": previous,
            "tracks": {"lexical": {"patience": 2}},
            "hypotheses": proposals, "resources": {"data": self.ref(self.resource)},
        })
        run_dir = self.root / name
        response = self.cli("plan", run_dir, "--root", str(self.repo), "--manifest", str(manifest), code=code)
        return response if code else run_dir

    def reconcile(self, run_dir, results, *, code=0):
        path = self.write(f"{run_dir.name}-results.json", {"results": results})
        return self.cli("reconcile", run_dir, "--results", str(path), code=code)

    def result(self, hypothesis, status, decision=None, receipt=None):
        row = {"id": hypothesis, "status": status, "receipt": self.ref(receipt or self.comparison)}
        return row if decision is None else row | {"decision": decision}

    def reviewed(self, proposal, path=None, *, evidence=(), additional=()):
        key = proposal["id"]
        name = path or proposal["writes"][0]
        self.git("checkout", "-q", "--detach", self.base)
        for changed in (name, *additional):
            (self.repo / changed).write_text(f"value = {key!r}\n")
        self.git("add", name, *additional)
        self.git("commit", "-qm", key)
        revision = self.git("rev-parse", "HEAD")
        identity = f"{key}-{Path(name).stem}"
        run_dir = self.root / f"review-{identity}"
        manifest = self.write(f"review-{identity}.json", {
            "base_revision": self.base, "change": "candidate", "implementer": proposal["owner"],
            "verifier": "retained-reviewer", "frame": {"name": "matched scope", "files": [str(self.resource)]},
            "lanes": [{"id": "build", "owner": proposal["owner"], "worktree": ".",
                       "writes": [name, *additional]}],
        })
        flow.plan(self.repo, manifest, run_dir)
        packet = flow.freeze(run_dir, revision, [str(self.comparison), *map(str, evidence)])
        receipt = self.root / f"reviewed-{identity}.txt"
        receipt.write_text("Retained independent review of candidate and matched comparison")
        review = self.write(f"verdict-{identity}.json", {
            "verifier": "retained-reviewer", "packet_sha256": packet["sha256"], "verdict": "PASS",
            "receipt": self.ref(receipt),
        })
        decision = flow.decide(run_dir, Path(packet["path"]), review)
        self.assertEqual(decision["status"], "review_bound")
        return revision, self.ref(Path(decision["path"]))

    def test_patience_counts_completed_no_gain_generations_not_failures(self):
        prior = None
        for index, (status, expected) in enumerate((("no_gain", 1), ("failed", 1), ("no_gain", 2)), 1):
            run = self.generation(f"generation-{index}", [self.proposal("trial")], prior)
            result = self.reconcile(run, [self.result("trial", status)])
            self.assertEqual(expected, result["tracks"]["lexical"]["no_gain_generations"])
            prior = self.ref(Path(result["path"]))
        self.assertEqual("diagnose", result["tracks"]["lexical"]["action"])
        self.assertEqual([], result["merge_queue"])
        self.assertFalse(result["authorization_created"])

    def test_partial_results_retain_input_and_do_not_advance_patience(self):
        run = self.generation("in-progress", [self.proposal("trial"), self.proposal("other")])
        partial = self.reconcile(run, [self.result("trial", "no_gain")])
        self.assertEqual("partial", partial["state"])
        self.assertEqual(0, partial["tracks"]["lexical"]["no_gain_generations"])
        self.assertFalse((run / "result.json").exists())
        closed = self.reconcile(run, [self.result("trial", "positive"), self.result("other", "no_gain")])
        self.assertEqual("awaiting_review", closed["results"]["trial"]["status"])
        self.assertEqual([], closed["merge_queue"])
        saved = Path(partial["snapshot"]["path"])
        self.assertEqual("no_gain", json.loads(saved.read_text())["results"][0]["status"])

    def test_stale_reused_resource_is_retained_without_counting_no_gain(self):
        run = self.generation("stale", [self.proposal("trial")])
        self.resource.write_text("changed observations")
        result = self.reconcile(run, [self.result("trial", "no_gain")])
        self.assertEqual("stale", result["reuse"]["data"]["status"])
        self.assertEqual("stale_resources", result["results"]["trial"]["status"])
        self.assertEqual(0, result["tracks"]["lexical"]["no_gain_generations"])

    def test_reviewed_compatible_candidates_are_queued_and_overlap_needs_combined_review(self):
        one, two, three = (self.proposal("one", "a.py", "shared"),
                           self.proposal("two", "b.py", "shared"),
                           self.proposal("three", "c.py"))
        run = self.generation("scoped", [one, two, three])
        a, pa = self.reviewed(one)
        b, pb = self.reviewed(two)
        c, pc = self.reviewed(three)
        result = self.reconcile(run, [self.result(name, "positive", decision)
                                     for name, decision in (("one", pa), ("two", pb), ("three", pc))])
        self.assertEqual([c], [row["revision"] for row in result["merge_queue"]])
        self.assertEqual({a, b}, {row["revision"] for row in result["combined_review"]})
        self.assertEqual("integrate_and_reassess", result["tracks"]["lexical"]["action"])
        next_run = self.generation("after-one", [self.proposal("replay")], self.ref(Path(result["path"])), c)
        next_result = self.reconcile(next_run, [self.result("replay", "no_gain")])
        self.assertEqual([c], next_result["integrated_revisions"])
        self.assertEqual({a, b}, {row["revision"] for row in next_result["pending_integrations"]})

    def test_positive_requires_bound_comparison_and_owned_write(self):
        proposal = self.proposal("trial")
        run = self.generation("rejected", [proposal])
        _, wrong_owner = self.reviewed(proposal, "b.py")
        invalid = self.reconcile(run, [self.result("trial", "positive", wrong_owner)], code=2)
        self.assertIn("owned", invalid["reason"])
        _, valid = self.reviewed(proposal)
        other = self.root / "substitute"
        other.write_text("different comparison scope")
        invalid = self.reconcile(run, [self.result("trial", "positive", valid, other)], code=2)
        self.assertIn("exact comparison receipt", invalid["reason"])
        self.assertFalse((run / "result.json").exists())

    def overlapping_previous(self):
        one = self.proposal("one", "a.py", "shared")
        two = self.proposal("two", "b.py", "shared")
        independent = self.proposal("independent", "c.py")
        first = self.generation("first", [one, two, independent])
        reviews = {proposal["id"]: self.reviewed(proposal) for proposal in (one, two, independent)}
        prior = self.reconcile(first, [self.result(key, "positive", review)
                                       for key, (_, review) in reviews.items()])
        combined = self.proposal("combined", "a.py", "shared") | {
            "writes": ["a.py", "b.py"], "combines": [reviews[key][0] for key in ("one", "two")],
        }
        return self.ref(Path(prior["path"])), combined, reviews

    def test_combined_review_can_queue_exact_overlapping_predecessors(self):
        prior, combined, reviews = self.overlapping_previous()
        run = self.generation("composition", [combined], prior)
        evidence = [Path(reviews[key][1]["path"]) for key in ("one", "two")]
        revision, reviewed = self.reviewed(combined, evidence=evidence, additional=("b.py",))
        result = self.reconcile(run, [self.result("combined", "positive", reviewed)])
        self.assertEqual([revision], [row["revision"] for row in result["merge_queue"]])
        self.assertCountEqual(combined["combines"], result["merge_queue"][0]["combines"])
        self.assertEqual([], result["combined_review"])
        self.assertEqual([reviews["independent"][0]], [row["revision"] for row in result["pending_integrations"]])

    def test_combination_cannot_replace_predecessors_without_review_and_scope(self):
        prior, combined, reviews = self.overlapping_previous()
        result = self.generation("omitted-scope", [combined | {"writes": ["a.py"]}], prior, code=2)
        self.assertIn("own the predecessor paths and effects", result["reason"])
        result = self.generation("wrong-revision", [combined | {"combines": [reviews["independent"][0]]}],
                                 prior, code=2)
        self.assertIn("unintegrated prior pending candidate", result["reason"])
        result = self.generation("malformed", [combined | {"combines": ["abbrev"]}], prior, code=2)
        self.assertIn("full Git commit identity", result["reason"])

        run = self.generation("composition", [combined], prior)
        evidence = [Path(reviews["one"][1]["path"])]
        _, reviewed = self.reviewed(combined, evidence=evidence, additional=("b.py",))
        result = self.reconcile(run, [self.result("combined", "positive", reviewed)], code=2)
        self.assertIn("bind the exact prior candidate decisions", result["reason"])
        self.assertFalse((run / "result.json").exists())

    def test_overlapping_current_candidates_keep_carried_alternatives(self):
        prior, combined, reviews = self.overlapping_previous()
        competing = self.proposal("competing", "a.py", "shared")
        run = self.generation("composition", [combined, competing], prior)
        evidence = [Path(reviews[key][1]["path"]) for key in ("one", "two")]
        _, approved = self.reviewed(combined, evidence=evidence, additional=("b.py",))
        _, alternative = self.reviewed(competing)
        result = self.reconcile(run, [self.result("combined", "positive", approved),
                                      self.result("competing", "positive", alternative)])
        self.assertEqual([], result["merge_queue"])
        self.assertEqual(2, len(result["combined_review"]))
        self.assertCountEqual([revision for revision, _ in reviews.values()],
                              [row["revision"] for row in result["pending_integrations"]])

    def test_review_cannot_override_an_explicitly_ineligible_tradeoff(self):
        proposal = self.proposal("tradeoff")
        self.comparison.write_text(json.dumps({
            "mode": "classification", "status": "comparable", "tradeoff": {"eligible": False},
        }))
        run = self.generation("ineligible", [proposal])
        _, reviewed = self.reviewed(proposal)
        invalid = self.reconcile(run, [self.result("tradeoff", "positive", reviewed)], code=2)
        self.assertIn("explicitly ruled this tradeoff ineligible", invalid["reason"])
        self.assertFalse((run / "result.json").exists())

    def test_reanchoring_does_not_rewrite_the_submitted_plan(self):
        run = self.generation("reanchored", [self.proposal("trial")])
        plan = flow.read(run / "plan.json")
        plan["hypotheses"]["trial"]["owner"] = "different-owner"
        plan["hypotheses"]["trial"]["effects"] = ["different-scope"]
        plan["tracks"]["lexical"]["patience"] = 9
        (run / "plan.json").write_text(json.dumps(plan))
        _, ref = flow.read_bound(run / "plan.json")
        flow.retain_anchor(run, "plan", ref, plan["manifest"])
        result = self.reconcile(run, [self.result("trial", "no_gain")], code=2)
        self.assertIn("differs from its submitted manifest", result["reason"])

    def classified_pair(self):
        frame = self.write("frame.json", {
            "schema_version": 1, "mode": "classification", "population": "paired fixture",
            "operation": "lexical proposals", "partition": "held", "evaluator_sha256": "1" * 64,
            "reference_sha256": "2" * 64, "cases": [{"id": "pos", "reference": True}],
        })
        arm = {"revision": "one", "configuration_sha256": "3" * 64, "frame_sha256": self.ref(frame)["sha256"]}
        baseline = self.write("baseline.json", arm | {"observations": [{"id": "pos", "decision": "negative"}]})
        candidate = self.write("candidate.json", arm | {"observations": [{"id": "pos", "decision": "positive"}]})
        policy = self.write("policy.json", {
            "schema_version": 1, "false_positive_cost_range": [.5, 2], "min_coverage": 1, "max_coverage_drop": 0,
        })
        sources = (frame, baseline, candidate, policy)
        result = comparison_receipt.compare(*sources)
        self.assertTrue(result["tradeoff"]["eligible"])
        self.comparison.write_text(json.dumps(result))
        return sources

    def test_tradeoff_rejects_stale_or_unbound_embedded_comparison_inputs(self):
        sources = self.classified_pair()
        first, second = self.proposal("stale"), self.proposal("unbound")
        stale = self.generation("stale-tradeoff", [first])
        unbound = self.generation("unbound-tradeoff", [second])
        _, full_review = self.reviewed(first, evidence=sources)
        _, missing_policy = self.reviewed(second, evidence=sources[:-1])
        answer = self.reconcile(unbound, [self.result("unbound", "positive", missing_policy)], code=2)
        self.assertIn("did not bind the comparison inputs and tradeoff policy", answer["reason"])
        sources[2].write_text("{}")
        answer = self.reconcile(stale, [self.result("stale", "positive", full_review)], code=2)
        self.assertIn("Evidence digest differs", answer["reason"])

    def test_tradeoff_queues_only_after_exact_paired_result_and_review_reproduce(self):
        sources = self.classified_pair()
        proposal = self.proposal("eligible")
        run = self.generation("eligible-tradeoff", [proposal])
        revision, decision = self.reviewed(proposal, evidence=sources)
        result = self.reconcile(run, [self.result("eligible", "positive", decision)])
        self.assertEqual([revision], [item["revision"] for item in result["merge_queue"]])

    def test_incomplete_shared_comparisons_cannot_queue_without_a_tradeoff(self):
        for mode, status in (("classification", "partial"), ("equivalent-runtime", "noncomparable")):
            with self.subTest(mode=mode):
                comparison = self.ref(self.resource)
                self.comparison.write_text(json.dumps({
                    "mode": mode, "status": status, "frame": comparison,
                    "baseline": comparison, "candidate": comparison,
                }))
                proposal = self.proposal(mode)
                run = self.generation(status, [proposal])
                _, decision = self.reviewed(proposal)
                result = self.reconcile(run, [self.result(mode, "positive", decision)], code=2)
                self.assertIn("incomplete or noncomparable shared comparison", result["reason"])
                self.assertFalse((run / "result.json").exists())


    def test_policy_free_summary_must_reproduce_from_bound_inputs(self):
        sources = self.classified_pair()[:3]
        report = comparison_receipt.compare(*sources)
        report["candidate_counts"]["tp"] = 99
        self.comparison.write_text(json.dumps(report))
        proposal = self.proposal("wrong-summary")
        run = self.generation("policy-free", [proposal])
        _, reviewed = self.reviewed(proposal, evidence=sources)
        result = self.reconcile(run, [self.result("wrong-summary", "positive", reviewed)], code=2)
        self.assertIn("shared comparison must reproduce", result["reason"])
        self.assertFalse((run / "result.json").exists())


if __name__ == "__main__":
    unittest.main()
