"""Normal managed entry and opt-in rendering in disposable Git checkouts."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from scripts import bootstrap, integration


class SwarmIntegrationTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        self.consumer = self.root / "consumer"
        self.home = self.root / "home"
        for path in (self.source, self.consumer):
            path.mkdir()
            self.git(path, "init", "-q")
            self.git(path, "config", "user.name", "Swarm fixture")
            self.git(path, "config", "user.email", "swarm-fixture@example.invalid")
        for directory in ("defaults", "skills", "docs", "scripts", "policies"):
            shutil.copytree(bootstrap.SOURCE / directory, self.source / directory,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        self.git(self.source, "add", ".")
        self.git(self.source, "commit", "-qm", "Candidate workflow")
        self.revision = self.git(self.source, "rev-parse", "HEAD").strip()
        (self.consumer / "AGENTS.md").write_text("Retain consumer-owned constraints.\n")
        self.git(self.consumer, "add", "AGENTS.md")
        self.git(self.consumer, "commit", "-qm", "Consumer baseline")

    def git(self, path, *args):
        return subprocess.check_output(["git", "-C", str(path), *args], stderr=subprocess.PIPE, text=True)

    def install_repo(self, profile):
        bootstrap.repo_apply(self.consumer, profile, self.source, self.revision, str(self.source), True)

    def test_opt_in_renders_both_clients(self):
        profile = {"schema": 1, "languages": []}
        self.install_repo(profile)
        skill = self.consumer / ".agents/skills/openspec-swarm/SKILL.md"
        command = self.consumer / ".claude/commands/opsx/swarm.md"
        self.assertIn(".agents/workflow/skills/sdd-swarm/SKILL.md", skill.read_text())
        self.assertIn(".agents/skills/openspec-swarm/SKILL.md", command.read_text())
        self.assertIn("Retain consumer-owned constraints.", (self.consumer / "AGENTS.md").read_text())
        check = subprocess.run(["python3", "-B", str(self.consumer / ".agents/workflow/scripts/check_opsx_routes.py"),
                                "--root", str(self.consumer)], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertIn('"operation": "swarm"', check.stdout)
        env = {**os.environ, "OPENSPEC_TELEMETRY": "0", "DO_NOT_TRACK": "1", "OPENSPEC_NO_UPDATE_CHECK": "1"}
        native = subprocess.run(["openspec", "new", "change", "fixture-change", "--schema", "spec-driven", "--json"],
                                cwd=self.consumer, env=env, capture_output=True, text=True)
        self.assertEqual(native.returncode, 0, native.stderr)
        self.assertIn('"schema": "spec-driven"', native.stdout)
        change = self.consumer / "openspec/changes/fixture-change"
        (change / "proposal.md").write_text("## Why\n\nExercise the ordinary consumer workflow.\n")
        (change / "design.md").write_text("## Decision\n\nUse the native schema.\n")
        (change / "tasks.md").write_text("## 1. Delivery\n\n- [ ] 1.1 Verify the ordinary path\n")
        spec = change / "specs/example/spec.md"
        spec.parent.mkdir(parents=True)
        spec.write_text(
            "## ADDED Requirements\n\n### Requirement: Ordinary apply\n"
            "The example SHALL use native apply.\n\n#### Scenario: Apply the scoped change\n"
            "- **WHEN** native apply is selected\n- **THEN** the scoped task is emitted\n"
        )
        apply = subprocess.run(["openspec", "instructions", "apply", "--change", "fixture-change", "--json"],
                               cwd=self.consumer, env=env, capture_output=True, text=True)
        self.assertEqual(apply.returncode, 0, apply.stderr)
        instructions = json.loads(apply.stdout)
        self.assertEqual(instructions["state"], "ready")
        self.assertEqual(instructions["schemaName"], "spec-driven")
        self.assertEqual(instructions["progress"], {"total": 1, "complete": 0, "remaining": 1})

        bootstrap.personal(self.source, self.revision, self.home, None, True, False)
        for client in (".agents", ".claude"):
            p = self.home / client / "skills/sdd-swarm/SKILL.md"
            self.assertTrue(p.is_file())
            self.assertIn("evidence", p.read_text())
        self.assertFalse((self.home / ".agents/skills/openspec-swarm").exists())

    def test_default_and_invalid_profile_preserve_standard_routes(self):
        default = {"schema": 1, "languages": []}
        opt_in = default | {"swarm_mode": True}
        disabled = default | {"swarm_mode": False}
        original = integration.integration_files(disabled)
        selected = integration.integration_files(default)
        self.assertEqual(original, {path: selected[path] for path in original})
        self.assertNotIn(".agents/skills/openspec-swarm/SKILL.md", original)
        self.assertEqual(integration.integration_files(opt_in), selected)
        with self.assertRaisesRegex(ValueError, "swarm_mode must be a boolean"):
            self.install_repo(default | {"swarm_mode": "true"})
        self.assertFalse((self.consumer / ".agents/workflow-install.json").exists())
        self.install_repo(disabled)
        self.assertFalse((self.consumer / ".claude/commands/opsx/swarm.md").exists())
        self.assertFalse((self.consumer / ".agents/skills/openspec-swarm").exists())
        self.install_repo(default)
        swarm_command = self.consumer / ".claude/commands/opsx/swarm.md"
        generated = swarm_command.read_text()
        swarm_command.write_text(generated + "\nConsumer edit\n")
        with self.assertRaisesRegex(ValueError, "modified file.*swarm"):
            self.install_repo(disabled)
        self.assertIn("Consumer edit", swarm_command.read_text())
        swarm_command.write_text(generated)
        bootstrap.repo_apply(self.consumer, disabled, self.source, self.revision, str(self.source), False)
        self.assertTrue(swarm_command.is_file())
        self.install_repo(disabled)
        self.assertFalse(swarm_command.exists())
        self.assertTrue((self.consumer / ".claude/commands/opsx/apply.md").is_file())
        bootstrap.status(self.consumer)

        unmanaged = self.home / ".agents/skills/sdd-swarm"
        unmanaged.mkdir(parents=True)
        (unmanaged / "SKILL.md").write_text("Managed by its existing owner.")
        with self.assertRaisesRegex(ValueError, "unmanaged personal skill"):
            bootstrap.personal(self.source, self.revision, self.home, None, True, False)
        self.assertEqual((unmanaged / "SKILL.md").read_text(), "Managed by its existing owner.")
        self.assertFalse((self.home / ".local/share/agent-workflow/current").exists())

    def test_personal_rollback_reconciles_optional_skill(self):
        self.git(self.source, "rm", "-rq", "skills/sdd-swarm")
        self.git(self.source, "commit", "-qm", "Fixture package without optional skill")
        previous = self.git(self.source, "rev-parse", "HEAD").strip()
        state = self.home / ".local/share/agent-workflow"
        bootstrap.personal(self.source, previous, self.home, None, True, False)
        bootstrap.personal(self.source, self.revision, self.home, None, True, False)
        links = [self.home / parent / "skills/sdd-swarm" for parent in (".agents", ".claude")]
        self.assertTrue(all((path / "SKILL.md").is_file() for path in links))

        bootstrap.personal(self.source, previous, self.home, None, False, False)
        self.assertEqual((state / "current").resolve().name, self.revision)
        self.assertTrue(all(path.is_symlink() for path in links))
        bootstrap.personal(self.source, previous, self.home, None, True, False)
        self.assertEqual((state / "current").resolve().name, previous)
        self.assertTrue(all(not path.exists() and not path.is_symlink() for path in links))
        self.assertTrue((self.home / ".agents/skills/sdd-workflow/SKILL.md").is_file())


if __name__ == "__main__":
    unittest.main()
