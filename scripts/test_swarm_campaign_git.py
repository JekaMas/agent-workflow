"""Exercise isolated candidate capture and clean integration with real Git."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Lock
from time import sleep
import unittest
from unittest.mock import patch

from scripts import swarm_campaign_git as campaign
from scripts.swarm_flow import FlowError, git


class SwarmCampaignGitTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        self.root = self.directory / "repo"
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.email", "test@example.invalid")
        git(self.root, "config", "user.name", "Campaign fixture")
        (self.root / "one.txt").write_text("one\n")
        (self.root / "two.txt").write_text("two\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-m", "Base")
        self.base = git(self.root, "rev-parse", "HEAD")

    def worker(self, job):
        return campaign.open_worker(self.root, self.base, self.directory / job)

    def candidate(self, job, path, content):
        worker = self.worker(job)
        (worker / path).write_text(content)
        return campaign.capture_worker(self.root, worker, self.base, [path], job)

    def test_parallel_registration_serializes_shared_worktree_metadata(self):
        jobs = [self.directory / f"lane-{index}" / "worktree" for index in range(4)]
        for path in jobs:
            path.parent.mkdir()
        ready = Barrier(len(jobs))
        counter = Lock()
        active = peak = 0

        def observe(root, *args):
            nonlocal active, peak
            if args[:2] != ("worktree", "add"):
                return git(root, *args)
            with counter:
                active += 1
                peak = max(peak, active)
            try:
                sleep(0.06)
                return git(root, *args)
            finally:
                with counter:
                    active -= 1

        def open_lane(path):
            ready.wait(timeout=3)
            return campaign.open_worker(self.root, self.base, path)

        with patch.object(campaign.flow, "git", observe), ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            self.assertEqual(jobs, list(pool.map(open_lane, jobs)))
        self.assertEqual(1, peak)
        self.assertEqual([self.base] * len(jobs), [git(path, "rev-parse", "HEAD") for path in jobs])

    def test_research_capture_and_local_merge_are_exact_and_repeatable(self):
        first = self.candidate("first", "one.txt", "first\n")
        second = self.candidate("second", "two.txt", "second\n")
        worker = self.worker("first")
        self.assertEqual(campaign.capture_worker(self.root, worker, self.base, ["one.txt"], "first"), first)
        with self.assertRaisesRegex(FlowError, "declared assignment"):
            campaign.capture_worker(self.root, worker, self.base, ["one.txt"], "different")
        stage = self.directory / "integration"
        integration, revision = campaign.stage(self.root, self.base, [first, second], stage)
        self.assertEqual(campaign.stage(self.root, self.base, [first, second], stage), (integration, revision))
        self.assertEqual((integration / "one.txt").read_text(), "first\n")
        self.assertEqual((integration / "two.txt").read_text(), "second\n")
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.base)
        self.assertEqual(campaign.apply(self.root, self.base, revision, "main"), revision)
        self.assertEqual(campaign.apply(self.root, self.base, revision, "main"), revision)

    def test_capture_rejects_outside_staged_aliased_and_hidden_changes(self):
        worker = self.worker("outside")
        (worker / "two.txt").write_text("outside\n")
        with self.assertRaisesRegex(FlowError, "outside its assignment"):
            campaign.capture_worker(self.root, worker, self.base, ["one.txt"], "outside")
        self.assertEqual(git(worker, "diff", "--cached", "--name-only"), "")
        worker = self.worker("staged")
        (worker / "one.txt").write_text("staged\n")
        git(worker, "add", "one.txt")
        with self.assertRaisesRegex(FlowError, "unstaged"):
            campaign.capture_worker(self.root, worker, self.base, ["one.txt"], "staged")
        worker = self.worker("symbolic")
        (worker / "link").symlink_to("one.txt")
        with self.assertRaisesRegex(FlowError, "aliased"):
            campaign.capture_worker(self.root, worker, self.base, ["link"], "symbolic")
        worker = self.worker("hard")
        os.link(worker / "one.txt", worker / "link")
        with self.assertRaisesRegex(FlowError, "multiply linked"):
            campaign.capture_worker(self.root, worker, self.base, ["link"], "hard")
        worker = self.worker("hidden")
        git(worker, "update-index", "--assume-unchanged", "two.txt")
        (worker / "two.txt").write_text("hidden\n")
        with self.assertRaisesRegex(FlowError, "hides changes"):
            campaign.capture_worker(self.root, worker, self.base, ["one.txt"], "hidden")
        self.assertEqual(git(self.root, "status", "--porcelain"), "")

    def test_actual_merge_conflict_and_dirty_target_are_preserved(self):
        first = self.candidate("first", "one.txt", "first\n")
        second = self.candidate("second", "one.txt", "second\n")
        stage = self.directory / "conflict"
        with self.assertRaises(FlowError):
            campaign.stage(self.root, self.base, [first, second], stage)
        self.assertEqual(git(stage, "rev-parse", "MERGE_HEAD"), second)
        self.assertIn("<<<<<<<", (stage / "one.txt").read_text())
        with self.assertRaisesRegex(FlowError, "incomplete Git operation"):
            campaign.stage(self.root, self.base, [first, second], stage)
        (self.root / "two.txt").write_text("keep this local edit\n")
        with self.assertRaisesRegex(FlowError, "Worktree has changes"):
            campaign.apply(self.root, self.base, first, "main")
        self.assertEqual((self.root / "two.txt").read_text(), "keep this local edit\n")
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.base)

    def test_open_rejects_in_repo_and_unowned_paths(self):
        with self.assertRaisesRegex(FlowError, "outside the target"):
            campaign.open_worker(self.root, self.base, self.root / "scratch")
        existing = self.directory / "existing"
        git(self.root, "worktree", "add", "--detach", str(existing), self.base)
        with self.assertRaisesRegex(FlowError, "does not belong"):
            campaign.open_worker(self.root, self.base, existing)

    def test_external_research_commit_and_nonselected_target_are_refused(self):
        worker = self.worker("worker")
        (worker / "one.txt").write_text("researched\n")
        git(worker, "commit", "-am", "A worker-created commit")
        with self.assertRaisesRegex(FlowError, "moved the scratch HEAD"):
            campaign.capture_worker(self.root, worker, self.base, ["one.txt"], "worker")
        with self.assertRaisesRegex(FlowError, "target branch"):
            campaign.apply(self.root, self.base, git(worker, "rev-parse", "HEAD"), "other")

    def test_advanced_target_is_never_overwritten(self):
        candidate = self.candidate("research", "one.txt", "proposed\n")
        (self.root / "two.txt").write_text("new local commit\n")
        git(self.root, "commit", "-am", "Independent update")
        current = git(self.root, "rev-parse", "HEAD")
        with self.assertRaisesRegex(FlowError, "advanced"):
            campaign.apply(self.root, self.base, candidate, "main")
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), current)
        self.assertEqual((self.root / "two.txt").read_text(), "new local commit\n")


    def test_confirmed_application_is_not_reapplied_after_target_rewind(self):
        candidate = self.candidate("research", "one.txt", "proposed\n")
        campaign.apply(self.root, self.base, candidate, "main")
        git(self.root, "checkout", "-qB", "main", self.base)
        with self.assertRaisesRegex(FlowError, "moved after its recorded Git application"):
            campaign.apply(self.root, self.base, candidate, "main", already_applied=True)
        self.assertEqual(self.base, git(self.root, "rev-parse", "HEAD"))
        self.assertEqual("one\n", (self.root / "one.txt").read_text())

    def test_apply_preserves_ignored_and_hidden_worktree_contents(self):
        candidate = self.candidate("research", "new.txt", "candidate\n")
        exclude = self.root / ".git/info/exclude"
        exclude.write_text(exclude.read_text() + "\nnew.txt\n")
        (self.root / "new.txt").write_text("ignored user data\n")
        self.assertEqual(git(self.root, "status", "--porcelain"), "")
        with self.assertRaisesRegex(FlowError, "would be overwritten"):
            campaign.apply(self.root, self.base, candidate, "main")
        self.assertEqual("ignored user data\n", (self.root / "new.txt").read_text())
        self.assertEqual(self.base, git(self.root, "rev-parse", "HEAD"))
        git(self.root, "update-index", "--assume-unchanged", "one.txt")
        (self.root / "one.txt").write_text("hidden user data\n")
        self.assertEqual(git(self.root, "status", "--porcelain"), "")
        with self.assertRaisesRegex(FlowError, "hides changes"):
            campaign.apply(self.root, self.base, candidate, "main")
        self.assertEqual("hidden user data\n", (self.root / "one.txt").read_text())
        self.assertEqual(self.base, git(self.root, "rev-parse", "HEAD"))
