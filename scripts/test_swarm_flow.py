import json
import os
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("swarm_flow.py")


class SwarmFlowCases(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.repo = self.folder / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Swarm test")
        self.git("config", "user.email", "swarm@example.test")
        (self.repo / "logic").mkdir()
        (self.repo / "tests").mkdir()
        (self.repo / "logic/value").write_text("base")
        (self.repo / "tests/value").write_text("test")
        (self.repo / "contract").write_text("authority stays external")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")
        self.run_dir = self.folder / "run"
        self.manifest = self.folder / "manifest.json"
        self.raw = {
            "change": "example", "base_revision": self.base,
            "frame": {"name": "baseline frame", "files": ["contract"]},
            "implementer": "worker", "verifier": "reviewer",
            "lanes": [
                {"id": "research", "owner": "researcher", "writes": []},
                {"id": "impl", "owner": "worker", "worktree": str(self.repo), "writes": ["logic"]},
                {"id": "fixtures", "owner": "tester", "worktree": str(self.repo), "writes": ["tests"]},
            ],
        }
        self.capture = self.folder / "native.log"
        self.capture.write_text("Native command ended with observed fixtures")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def call(self, command, *args, code=0):
        proc = subprocess.run([sys.executable, "-B", str(SCRIPT), command, "--run-dir", str(self.run_dir),
                               *map(str, args)], text=True, capture_output=True, check=False)
        self.assertEqual(proc.returncode, code, proc.stderr)
        return json.loads(proc.stderr if code == 2 else proc.stdout)

    def plan(self, code=0):
        self.manifest.write_text(json.dumps(self.raw))
        return self.call("plan", "--root", self.repo, "--manifest", self.manifest, code=code)

    def candidate(self):
        (self.repo / "logic/value").write_text("candidate")
        self.git("add", "logic/value")
        self.git("commit", "-qm", "candidate")
        return self.git("rev-parse", "HEAD")

    def freeze(self, revision):
        return self.call("freeze", "--candidate", revision, "--evidence", self.capture)

    def review(self, packet, verdict="PASS", verifier="reviewer", code=0, holdout=None):
        path = self.folder / f"{verifier}-{verdict}-{packet['sha256']}.review.json"
        receipt = self.folder / f"{verifier}-{verdict}.txt"
        receipt.write_text("Independent result from the review channel")
        review = {"verifier": verifier, "verdict": verdict, "packet_sha256": packet["sha256"],
                  "receipt": {"path": str(receipt), "sha256": sha256(receipt.read_bytes()).hexdigest()}}
        if holdout is not None:
            review["holdout_evaluation"] = holdout
        path.write_text(json.dumps(review))
        return self.call("decide", "--packet", packet["path"], "--review", path, code=code)

    def held(self, packet, reservation):
        evaluator = self.repo / "contract"
        result = self.folder / "holdout-result.json"
        observations = self.folder / "held-observations.json"
        observations.write_text('{"scope": "mechanical fixture only", "evaluated_cases": 1}')
        result.write_text(json.dumps({
            "packet_sha256": packet["sha256"], "reservation_sha256": reservation["sha256"],
            "evaluator_sha256": sha256(evaluator.read_bytes()).hexdigest(),
            "observations": {"path": str(observations), "sha256": sha256(observations.read_bytes()).hexdigest()},
        }))
        return {"packet_sha256": packet["sha256"], "reservation_sha256": reservation["sha256"],
                "evaluator": {"path": str(evaluator), "sha256": sha256(evaluator.read_bytes()).hexdigest()},
                "result": {"path": str(result), "sha256": sha256(result.read_bytes()).hexdigest()}}

    def test_bound_success_and_retained_review_failures(self):
        plan = self.plan()
        revision = self.candidate()
        packet = self.freeze(revision)
        self.assertFalse(json.loads(Path(plan["path"]).read_text())["authorization_created"])
        self.assertEqual(self.review(packet, "FAIL", code=1)["status"], "rejected")
        self.assertEqual(self.review(packet, "BLOCKED", code=1)["status"], "blocked")
        self.assertEqual(self.review(packet, verifier="worker", code=2)["status"], "invalid")
        self.capture.write_text("New output after the original rejected packet")
        repaired = self.freeze(revision)
        self.assertNotEqual(packet["path"], repaired["path"])
        self.assertTrue(Path(packet["path"]).is_file())
        bound = self.review(repaired)
        self.assertEqual(bound["status"], "review_bound")
        self.assertFalse(bound["authorization_created"])
        self.assertEqual(len(list(self.run_dir.glob("decision-*.json"))), 3)

    def test_disjoint_shared_worktree_rejects_path_overlaps(self):
        self.plan()
        self.run_dir = self.folder / "conflict"
        self.raw["lanes"][2]["writes"] = ["logic/value"]
        self.assertIn("Overlapping", self.plan(code=2)["reason"])
        self.run_dir = self.folder / "alias"
        (self.repo / "alias").symlink_to(self.repo / "logic", target_is_directory=True)
        self.raw["lanes"][2]["writes"] = ["alias"]
        self.assertIn("Overlapping", self.plan(code=2)["reason"])
        self.run_dir = self.folder / "hardlink"
        os.link(self.repo / "logic/value", self.repo / "tests/hardlink")
        self.raw["lanes"][2]["writes"] = ["tests/hardlink"]
        self.raw["lanes"][1]["writes"] = ["logic/value"]
        self.assertIn("Overlapping", self.plan(code=2)["reason"])
        self.run_dir = self.folder / "bad-path"
        self.raw["lanes"][2]["writes"] = ["tests/../logic"]
        self.assertIn("canonical", self.plan(code=2)["reason"])
        self.run_dir = self.folder / "ambiguous"
        self.manifest.write_text('{"change":"a","change":"b"}')
        duplicate = self.call("plan", "--root", self.repo, "--manifest", self.manifest, code=2)
        self.assertIn("Duplicate JSON", duplicate["reason"])

    def test_drift_and_holdout_can_never_promote_other_packet(self):
        self.raw["final_holdout"] = True
        self.plan()
        revision = self.candidate()
        packet = self.freeze(revision)
        self.assertEqual(self.review(packet, code=2)["status"], "invalid")
        reservation = self.call("reserve-holdout", "--packet", packet["path"])
        self.assertEqual(self.call("reserve-holdout", "--packet", packet["path"], code=2)["status"], "invalid")
        self.assertIn("requires an evaluation", self.review(packet, code=2)["reason"])
        held = self.held(packet, reservation)
        self.assertEqual(self.review(packet, holdout=held)["status"], "review_bound")
        spoofed = held | {"reservation_sha256": "0" * 64}
        self.assertEqual(self.review(packet, holdout=spoofed, code=2)["status"], "invalid")
        result_path = Path(held["result"]["path"])
        prior = result_path.read_bytes()
        old = {"path": str(self.capture), "sha256": sha256(self.capture.read_bytes()).hexdigest()}
        self.assertIn("itself must bind", self.review(packet, holdout=held | {"result": old}, code=2)["reason"])
        substituted = json.loads(prior) | {"observations": old}
        result_path.write_text(json.dumps(substituted))
        fake = held | {"result": {"path": str(result_path), "sha256": sha256(result_path.read_bytes()).hexdigest()}}
        self.assertIn("separate from previously bound", self.review(packet, holdout=fake, code=2)["reason"])
        for metadata in (self.run_dir / "holdout-reservation.json", Path(packet["path"]),
                         self.folder / "reviewer-PASS.txt"):
            with self.subTest(metadata=metadata.name):
                underlying = {"path": str(metadata), "sha256": sha256(metadata.read_bytes()).hexdigest()}
                result_path.write_text(json.dumps(json.loads(prior) | {"observations": underlying}))
                check = held | {"result": {"path": str(result_path),
                                           "sha256": sha256(result_path.read_bytes()).hexdigest()}}
                self.assertIn("separate from previously bound", self.review(packet, holdout=check, code=2)["reason"])
        result_path.write_text("Changed result")
        self.assertEqual(self.review(packet, holdout=held, code=2)["status"], "invalid")
        result_path.write_bytes(prior)
        self.capture.write_text("Drift after freezing")
        self.assertEqual(self.review(packet, holdout=held, code=1)["status"], "stale")
        other = self.freeze(revision)
        self.assertEqual(self.review(other, code=2)["status"], "invalid")
        self.assertEqual(self.call("reserve-holdout", "--packet", other["path"], code=2)["status"], "invalid")
        self.assertTrue((self.run_dir / "holdout-reservation.json").is_file())

    def test_altered_plan_cannot_change_manifest_policy(self):
        plan = self.plan()
        revision = self.candidate()
        path = Path(plan["path"])
        data = json.loads(path.read_text())
        data["verifier"] = "attacker"
        data["final_holdout"] = True
        path.write_text(json.dumps(data))
        response = self.call("freeze", "--candidate", revision, "--evidence", self.capture, code=2)
        self.assertIn("immutable anchor", response["reason"])
        new_ref = plan | {"sha256": sha256(path.read_bytes()).hexdigest()}
        anchor = self.run_dir / f"plan-{new_ref['sha256']}.anchor.json"
        anchor.write_text(json.dumps({"record": new_ref, "data": data["manifest"]}))
        response = self.call("freeze", "--candidate", revision, "--evidence", self.capture, code=2)
        self.assertIn("differs from its original manifest", response["reason"])

    def test_original_manifest_drift_is_retained_as_stale(self):
        self.plan()
        packet = self.freeze(self.candidate())
        self.manifest.write_text("{}")
        result = self.review(packet, code=1)
        self.assertEqual(result["status"], "stale")
        self.assertEqual(result["stale_inputs"], [str(self.manifest)])

    def test_nonexistent_case_and_unicode_aliases_overlap(self):
        self.raw["lanes"][1]["writes"] = ["logic/Fóó"]
        self.raw["lanes"][2]["writes"] = ["logic/FO\u0301O\u0301/new"]
        self.assertIn("Overlapping", self.plan(code=2)["reason"])

    def test_replacing_holdout_marker_does_not_rebind_holdout(self):
        self.raw["final_holdout"] = True
        self.plan()
        revision = self.candidate()
        first = self.freeze(revision)
        self.call("reserve-holdout", "--packet", first["path"])
        self.capture.write_text("other proposed evidence")
        second = self.freeze(revision)
        marker = self.run_dir / "holdout-reservation.json"
        retained = json.loads(marker.read_text())
        retained["packet"] = dict(second, resolved_path=second["path"])
        marker.write_text(json.dumps(retained))
        self.assertIn("immutable anchor", self.review(second, code=2)["reason"])
        self.assertIn("already been used",
                      self.call("reserve-holdout", "--packet", second["path"], code=2)["reason"])


if __name__ == "__main__":
    unittest.main()
