"""End-to-end host handoff and exact local integration in disposable repositories."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


RUNNER = Path(__file__).with_name("swarm_campaign.py")
HOST = r"""
import hashlib
import json
from pathlib import Path
import sys

log, mode, request, reply = map(Path, sys.argv[1:])
message = json.loads(request.read_bytes())
role, job = message["role"], message["job"]
with log.open("a") as stream:
    stream.write(json.dumps([role, job]) + "\n")
result = {"role": role, "job": job, "reason": "Deterministic host fixture"}
if role == "coordinator":
    if mode.name == "host-drift":
        log.with_name("roles.json").write_text("changed after campaign start")
    i = message["generation"]
    if i == 3:
        result["action"] = "stop"
    else:
        result["action"] = "plan"
        targets = ["first", "second"] if i == 1 and mode.name != "retry" else ["later"]
        result["manifest"] = {
            "name": f"generation-{i}", "tracks": {"feedback": {"patience": 1 if mode.name == "retry" else 3}},
            "hypotheses": [
                {"id": file, "track": "feedback", "owner": "researcher",
                 "objective": "check the scoped fixture", "writes": [file + ".txt"],
                 "effects": ["feedback"] if mode.name == "combine" else [file],
                 "resources": []} for file in targets
            ],
        }
        if mode.name == "combine" and i == 2:
            result["manifest"]["hypotheses"] = [
                {"id": "combined", "track": "feedback", "owner": "researcher",
                 "objective": "independently evaluate both previously overlapping positives",
                 "writes": ["first.txt", "second.txt"], "effects": ["feedback"], "resources": [],
                 "combines": [item["revision"] for item in message["previous"]["combined_review"]]}
            ]
elif role == "researcher":
    if mode.name == "policy-halt" and job == "first":
        result["status"] = "policy_halt"
    elif job == "later":
        result["status"] = "no_gain"
    else:
        names = ["first", "second"] if job == "combined" else [job]
        for name in names:
            path = Path.cwd() / (name + ".txt")
            path.write_text("verified update " + name)
        result["status"] = "positive"
        result["receipt"] = {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
elif role == "integration" and mode.name == "reject":
    result["verdict"] = "FAIL"
else:
    result["verdict"] = "PASS"
reply.write_text(json.dumps(result))
"""


class SwarmCampaignTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / "project"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Campaign fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        for name in ("first", "second"):
            (self.repo / (name + ".txt")).write_text("before")
        self.git("add", ".")
        self.git("commit", "-qm", "initial")
        self.base = self.git("rev-parse", "HEAD")
        self.host = self.root / "host.py"
        self.host.write_text(HOST)
        self.log = self.root / "jobs.jsonl"
        self.directory = self.root / "campaign"
        self.configuration = self.root / "campaign.json"

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def configure(self, mode="accept", **overrides):
        data = {"schema_version": 1, "goal": "run a whole campaign", "change": "fixture",
                "coordinator": "coordinator", "reviewer": "independent", "researchers": ["researcher"],
                "parallelism": 2, "merge_branch": "main",
                "host_argv": [sys.executable, "-B", str(self.host), str(self.log), mode],
                "verify_argv": [sys.executable, "-c",
                                "from pathlib import Path; assert Path('first.txt').read_text() "
                                "== 'verified update first'; assert Path('second.txt').read_text() "
                                "== 'verified update second'"]}
        self.configuration.write_text(json.dumps(data | overrides))

    def call(self):
        return subprocess.run([sys.executable, "-B", str(RUNNER), "--root", str(self.repo),
                               "--config", str(self.configuration), "--run-dir", str(self.directory)],
                              capture_output=True, text=True, check=False)

    def test_runs_generations_and_merges_both_reviewed_positives(self):
        self.configure()
        process = self.call()
        self.assertEqual(0, process.returncode, process.stderr)
        final = json.loads(process.stdout)
        self.assertEqual("stopped", final["status"])
        self.assertEqual(2, final["generations"])
        self.assertNotEqual(self.git("rev-parse", "HEAD"), self.base)
        first = json.loads((self.directory / "generation-0001/terminal.json").read_text())["progress"]
        self.assertEqual("integrated", first["status"])
        self.assertEqual(2, len(first["observations"]["merge_queue"]))
        second = json.loads((self.directory / "generation-0002/terminal.json").read_text())["progress"]
        self.assertEqual(1, second["observations"]["tracks"]["feedback"]["no_gain_generations"])
        before = self.log.read_bytes()
        resumed = self.call()
        self.assertEqual(0, resumed.returncode, resumed.stderr)
        self.assertEqual(before, self.log.read_bytes())

    def test_combined_review_refusal_preserves_original_checkout(self):
        self.configure(mode="reject")
        process = self.call()
        self.assertEqual(1, process.returncode, process.stderr)
        self.assertEqual("integration_blocked", json.loads(process.stdout)["status"])
        self.assertEqual(self.base, self.git("rev-parse", "HEAD"))
        self.assertEqual("before", (self.repo / "first.txt").read_text())
        self.assertTrue((self.directory / "generation-0001/integration/verify.json").is_file())

    def test_staging_requires_no_target_branch_authority(self):
        self.configure(merge_branch=None)
        process = self.call()
        self.assertEqual(0, process.returncode, process.stderr)
        self.assertEqual("integration_staged", json.loads(process.stdout)["status"])
        self.assertEqual(self.base, self.git("rev-parse", "HEAD"))
        self.assertEqual("", self.git("status", "--porcelain"))

    def test_governing_refusal_retains_results_and_stops_new_dispatch(self):
        self.configure(mode="policy-halt", parallelism=1)
        process = self.call()
        self.assertEqual(77, process.returncode, process.stderr)
        self.assertEqual("policy_halt", json.loads(process.stdout)["status"])
        self.assertEqual(self.base, self.git("rev-parse", "HEAD"))
        self.assertFalse((self.directory / "generation-0002").exists())
        self.assertTrue((self.directory / "generation-0001/workers/first/policy-halt.json").is_file())
        self.assertTrue((self.directory / "generation-0001/workers/second/not-dispatched.json").is_file())
        self.assertNotIn(["researcher", "second"], [json.loads(line) for line in self.log.read_text().splitlines()])
        before = self.log.read_bytes()
        self.assertEqual(77, self.call().returncode)
        self.assertEqual(before, self.log.read_bytes())

    def test_target_and_host_input_mismatch_do_not_launch_further_jobs(self):
        self.configure(merge_branch="other")
        invalid = self.call()
        self.assertEqual(2, invalid.returncode, invalid.stderr)
        self.assertFalse(self.log.exists())
        from hashlib import sha256

        roles = self.root / "roles.json"
        roles.write_text("{}")
        self.configure(mode="host-drift",
                       host_inputs=[{"path": str(roles), "sha256": sha256(roles.read_bytes()).hexdigest()}])
        drift = self.call()
        self.assertEqual(2, drift.returncode, drift.stderr)
        self.assertIn("host inputs changed", drift.stderr)
        self.assertEqual([["coordinator", "generation-0001"]], [json.loads(line) for line in self.log.read_text().splitlines()])
        self.assertEqual(self.base, self.git("rev-parse", "HEAD"))

    def test_joint_result_supersedes_only_the_reviewed_overlapping_predecessors(self):
        self.configure(mode="combine")
        process = self.call()
        self.assertEqual(0, process.returncode, process.stderr)
        first = json.loads((self.directory / "generation-0001/terminal.json").read_text())["progress"]
        self.assertEqual("observed", first["status"])
        self.assertEqual(2, len(first["observations"]["combined_review"]))
        self.assertEqual([], first["observations"]["merge_queue"])
        second = json.loads((self.directory / "generation-0002/terminal.json").read_text())["progress"]
        self.assertEqual("integrated", second["status"])
        self.assertEqual([], second["observations"]["pending_integrations"])
        self.assertEqual([second["revision"]], [item["revision"] for item in second["observations"]["merge_queue"]])
        self.assertEqual("verified update first", (self.repo / "first.txt").read_text())
        self.assertEqual("verified update second", (self.repo / "second.txt").read_text())

    def test_diagnosed_track_cannot_repeat_an_unchanged_hypothesis(self):
        self.configure(mode="retry")
        process = self.call()
        self.assertEqual(2, process.returncode, process.stderr)
        self.assertIn("needs a changed objective and bound evidence", process.stderr)
        jobs = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual([["coordinator", "generation-0001"], ["researcher", "later"],
                          ["coordinator", "generation-0002"]], jobs)

    def test_changed_completed_evidence_refuses_readback_without_redispatch(self):
        self.configure(generation_limit=1)
        process = self.call()
        self.assertEqual(0, process.returncode, process.stderr)
        watched = self.directory / "generation-0001/workers/first/research/receipt.json"
        receipt = json.loads(watched.read_text())
        Path(receipt["stdout"]["path"]).write_text("different evidence")
        before = self.log.read_bytes()
        resumed = self.call()
        self.assertEqual(2, resumed.returncode, resumed.stderr)
        self.assertIn("Completed campaign evidence changed", resumed.stderr)
        self.assertEqual(before, self.log.read_bytes())

    def test_changed_worker_comparison_refuses_completed_readback(self):
        self.configure(generation_limit=1)
        completed = self.call()
        self.assertEqual(0, completed.returncode, completed.stderr)
        final = json.loads(completed.stdout)
        receipt = final["observations"]["results"]["first"]["receipt"]
        Path(receipt["path"]).write_text("Retrospectively changed comparison")
        observed_jobs = self.log.read_bytes()
        refused = self.call()
        self.assertEqual(2, refused.returncode, refused.stderr)
        self.assertIn("Completed campaign evidence changed", refused.stderr)
        self.assertEqual(observed_jobs, self.log.read_bytes())


if __name__ == "__main__":
    unittest.main()
