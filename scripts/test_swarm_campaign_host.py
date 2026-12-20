"""Fixture coverage for the campaign host and native Codex adapter."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

try:
    from . import swarm_campaign_host as host, swarm_flow as flow
except ImportError:
    import swarm_campaign_host as host
    import swarm_flow as flow


NATIVE_FAKE = r"""#!/usr/bin/env python3
import json
from pathlib import Path
import sys

request = json.loads(sys.stdin.read().split("\n\n", 1)[1])
response = {"role": request["role"], "job": request["job"], "outcome": "ok"}
print(json.dumps({"type": "thread.started", "thread_id": "fixture-thread"}))
print(json.dumps({"type": "turn.started"}))
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(response)}}))
terminal = request.get("terminal", "turn.completed")
if terminal:
    event = {"type": terminal, "usage": {"input_tokens": 11, "output_tokens": 5}}
    if request.get("native_policy_halt"):
        event["error"] = {"message": "Incomplete response returned, reason: content_filter"}
    print(json.dumps(event))
print("native diagnostics", file=sys.stderr)
if request.get("alter_answer"):
    response["outcome"] = "different from recorded event"
Path(sys.argv[sys.argv.index("--output-last-message") + 1]).write_text(json.dumps(response))
"""


class SwarmCampaignHostTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.request = {"role": "researcher", "job": "g1-hypothesis", "payload": "literal input"}

    def worker(self, source):
        adapter = self.root / "worker.py"
        adapter.write_text(source)
        return [sys.executable, str(adapter)]

    def native_command(self):
        fake = self.root / "codex-fixture"
        fake.write_text(NATIVE_FAKE)
        fake.chmod(0o700)
        roles = self.root / "roles.json"
        roles.write_text(json.dumps({"researcher": {"model": "fixture-model", "reasoning_effort": "high"},
                                     "reviewer": {}}))
        return [
            sys.executable, str(Path(__file__).with_name("swarm_codex_host.py")),
            "--codex", str(fake), "--roles", str(roles),
        ]

    def test_exact_completed_attempt_reuses_reply_and_binds_complete_streams(self):
        command = self.worker("""
from pathlib import Path
import json, sys
request = json.loads(Path(sys.argv[-2]).read_bytes())
print("x" * 70000)
print("diagnostic", file=sys.stderr)
with Path("spawns").open("a") as out:
    out.write("1")
Path(sys.argv[-1]).write_text(json.dumps({"role":request["role"], "job":request["job"], "status":"no_gain"}))
""")
        attempt = self.root / "attempt"
        reply, ref = host.call_host(command, self.request, self.root, attempt)
        receipt = flow.read(Path(ref["path"]))
        self.assertEqual(reply["status"], "no_gain")
        self.assertEqual((attempt / "host.stdout.log").stat().st_size, 70001)
        self.assertEqual(flow.unchanged([receipt["stdout"], receipt["stderr"], receipt["reply"]]), [])
        self.assertEqual(host.call_host(command, self.request, self.root, attempt), (reply, ref))
        self.assertEqual((self.root / "spawns").read_text(), "1")
        (attempt / "host.stdout.log").write_bytes(b"altered")
        with self.assertRaisesRegex(flow.FlowError, "evidence changed"):
            host.call_host(command, self.request, self.root, attempt)

    def test_failed_wrong_identity_and_interrupted_attempts_do_not_relaunch(self):
        command = self.worker("""
from pathlib import Path
import sys
Path(sys.argv[-1]).write_text('{"role":"reviewer","job":"different"}')
""")
        attempt = self.root / "wrong"
        with self.assertRaisesRegex(flow.FlowError, "invalid_reply"):
            host.call_host(command, self.request, self.root, attempt)
        receipt = flow.read(attempt / "receipt.json")
        self.assertIn("assigned role and job", receipt["reason"])
        with self.assertRaisesRegex(flow.FlowError, "invalid_reply"):
            host.call_host(command, self.request, self.root, attempt)
        failing = self.worker("raise SystemExit(5)")
        with self.assertRaisesRegex(flow.FlowError, "failed"):
            host.call_host(failing, self.request, self.root, self.root / "failure")
        interrupted = self.root / "interrupted"
        interrupted.mkdir()
        flow.record(interrupted / "request.json", self.request)
        with self.assertRaisesRegex(flow.FlowError, "incomplete"):
            host.call_host(command, self.request, self.root, interrupted)

    def test_native_adapter_preserves_full_prompt_and_role_arguments(self):
        argv = self.native_command()
        request = self.request | {"payload": "z" * 80000}
        attempt = self.root / "native"
        reply, _ = host.call_host(argv, request, self.root, attempt)
        self.assertEqual({key: value for key, value in reply.items() if key != "host_evidence"},
                         {"role": "researcher", "job": request["job"], "outcome": "ok"})
        native = flow.read(attempt / "codex" / "receipt.json")
        self.assertEqual(native["thread_id"], "fixture-thread")
        self.assertEqual(native["terminal"]["usage"]["output_tokens"], 5)
        self.assertIn("workspace-write", native["argv"])
        self.assertIn("fixture-model", native["argv"])
        self.assertIn('model_reasoning_effort="high"', native["argv"])
        self.assertIn("z" * 80000, Path(native["prompt"]["path"]).read_text())
        self.assertNotIn("z" * 80000, native["argv"])
        self.assertEqual(flow.unchanged([native["stdout"], native["stderr"], native["answer"]]), [])
        host.call_host(argv, request | {"role": "reviewer"}, self.root, self.root / "read-only")
        self.assertIn("read-only", flow.read(self.root / "read-only" / "codex" / "receipt.json")["argv"])

    def test_native_stream_edits_invalidate_resume_without_dispatch(self):
        argv = self.native_command()
        attempt = self.root / "native"
        reply, outer_ref = host.call_host(argv, self.request, self.root, attempt)
        outer = flow.read(Path(outer_ref["path"]))
        native_stdout = attempt / "codex" / "stdout.jsonl"
        self.assertIn(str(native_stdout), [record["path"] for record in reply["host_evidence"]])
        self.assertEqual(flow.unchanged(outer["host_evidence"]), [])
        native_stdout.write_bytes(b"altered original stream")
        with self.assertRaisesRegex(flow.FlowError, "no longer matches its recorded bytes"):
            host.call_host(argv, self.request, self.root, attempt)
        self.assertEqual(native_stdout.read_bytes(), b"altered original stream")
        self.assertEqual(flow.unchanged([outer_ref]), [])

    def test_host_cannot_accept_reply_after_replacing_request(self):
        command = self.worker("""
from pathlib import Path
import json, sys
request = Path(sys.argv[-2])
payload = json.loads(request.read_bytes())
request.write_text("{}")
Path(sys.argv[-1]).write_text(json.dumps({"role":payload["role"], "job":payload["job"]}))
""")
        attempt = self.root / "rewrite"
        with self.assertRaisesRegex(flow.FlowError, "invalid_reply"):
            host.call_host(command, self.request, self.root, attempt)
        self.assertIn("changed during execution", flow.read(attempt / "receipt.json")["reason"])

    def test_native_adapter_refuses_missing_terminal_or_different_final_answer(self):
        argv = self.native_command()
        for i, change in enumerate(({"terminal": ""}, {"terminal": "turn.failed"}, {"alter_answer": True})):
            attempt = self.root / f"invalid-{i}"
            with self.subTest(change=change), self.assertRaisesRegex(flow.FlowError, "Host attempt ended failed"):
                host.call_host(argv, self.request | change, self.root, attempt)
            self.assertFalse((attempt / "reply.json").exists())
            result = flow.read(attempt / "codex" / "receipt.json")
            self.assertEqual(result["status"], "incomplete")
            self.assertEqual(flow.unchanged([result["stdout"], result["stderr"]]), [])

    def test_governing_native_failure_remains_a_typed_stop_on_replay(self):
        argv = self.native_command()
        attempt = self.root / "halted"
        request = self.request | {"terminal": "turn.failed", "native_policy_halt": True}
        for _ in range(2):
            with self.assertRaisesRegex(host.HostHalted, "halted"):
                host.call_host(argv, request, self.root, attempt)
        self.assertFalse((attempt / "reply.json").exists())
        native = flow.read(attempt / "codex" / "receipt.json")
        self.assertEqual(native["governing_code"], "content_filter")
        self.assertEqual(flow.read(attempt / "receipt.json")["exit_code"], host.HALT_EXIT)

    def test_malformed_optional_evidence_does_not_downgrade_an_explicit_stop(self):
        command = self.worker("""
from pathlib import Path
import json, sys
payload = json.loads(Path(sys.argv[-2]).read_bytes())
reply = {"role":payload["role"], "job":payload["job"], "status":"policy_halt", "host_evidence":False}
Path(sys.argv[-1]).write_text(json.dumps(reply))
""")
        attempt = self.root / "halted"
        with self.assertRaisesRegex(host.HostHalted, "halted"):
            host.call_host(command, self.request, self.root, attempt)
        self.assertIn("Host evidence must be a list", flow.read(attempt / "receipt.json")["reason"])


if __name__ == "__main__":
    unittest.main()
