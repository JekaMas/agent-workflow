"""Exercise isolated candidate capture and clean integration with real Git."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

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
