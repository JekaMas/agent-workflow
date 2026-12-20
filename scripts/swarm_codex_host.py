#!/usr/bin/env python3
"""Run one noninteractive Codex campaign role through the local CLI."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

try:
    from . import swarm_campaign_host as host, swarm_flow as flow
except ImportError:  # direct script entry
    import swarm_campaign_host as host
    import swarm_flow as flow


GOVERNING_CODES = {
    "contentfilter", "contentpolicyviolation", "cyberpolicy", "biopolicy",
    "misalignmentpolicyviolation", "inferencehookdenied", "workspaceaccessdenied",
}


def known_governing_code(path):
    """Read only native error records. Older exec streams may carry just the message."""
    with path.open("rb") as stream:
        for raw in stream:
            try:
                event = flow.json_object(raw, path)
            except ValueError:
                continue
            if event.get("type") not in {"error", "turn.failed"}:
                continue
            error = event.get("error")
            if not isinstance(error, dict):
                error = event
            for key in ("code", "reason", "codexErrorInfo", "codex_error_info"):
                value = error.get(key)
                codes = value if isinstance(value, dict) else (value,)
                for code in codes:
                    if isinstance(code, str):
                        normalized = code.casefold().replace("_", "").replace("-", "")
                        if normalized in GOVERNING_CODES:
                            return code
            message = error.get("message")
            if isinstance(message, str) and message.rstrip().endswith("reason: content_filter"):
                return "content_filter"
    return None


def codex_argv(executable, settings, role, output):
    if not isinstance(settings, dict) or settings.keys() - {"model", "reasoning_effort"}:
        raise flow.FlowError("Each Codex role may configure model and reasoning_effort")
    sandbox = "workspace-write" if role == "researcher" else "read-only"
    argv = [flow.text(executable, "Codex executable"), "exec", "--json", "--sandbox", sandbox,
            "--output-last-message", str(output)]
    if "model" in settings:
        argv.extend(["--model", flow.text(settings["model"], "model")])
    if "reasoning_effort" in settings:
        effort = flow.text(settings["reasoning_effort"], "reasoning_effort")
        argv.extend(["-c", f"model_reasoning_effort={json.dumps(effort)}"])
    return [*argv, "-"]


def native_terminal(path):
    lifecycle = []
    thread = terminal = message = None
    with path.open("rb") as stream:
        for raw in stream:
            if not raw.strip():
                continue
            event = flow.json_object(raw, path)
            kind = event.get("type")
            if kind in {"thread.started", "turn.started", "turn.failed", "turn.completed", "turn.aborted"}:
                lifecycle.append(kind)
            if kind == "thread.started":
                thread = event.get("thread_id")
            if kind == "turn.completed":
                terminal = event
            if kind == "item.completed" and lifecycle == ["thread.started", "turn.started"]:
                item = event.get("item")
                if not isinstance(item, dict):
                    raise flow.FlowError("Codex recorded a malformed completed item")
                if item.get("type") == "agent_message":
                    message = item.get("text")
    if (lifecycle != ["thread.started", "turn.started", "turn.completed"]
            or not isinstance(thread, str) or not thread.strip()):
        raise flow.FlowError("Codex did not record a single thread and one successful terminal turn")
    if not isinstance(message, str) or not message.strip():
        raise flow.FlowError("Codex completed without a recorded final agent message")
    return {"thread_id": thread, "terminal": terminal}, flow.json_object(message, path)


def run_codex(executable, config_path, request_path, reply_path):
    request, request_ref = flow.read_bound(request_path)
    host.check_request(request)
    roles, config_ref = flow.read_bound(config_path)
    if roles.keys() - host.ROLES:
        raise flow.FlowError("Codex roles configuration contains an unknown role")
    if request["role"] not in roles:
        raise flow.FlowError("Configure the requested Codex role before dispatch")
    directory = reply_path.parent / "codex"
    directory.mkdir(mode=0o700)
    answer = directory / "last-message.json"
    argv = codex_argv(executable, roles[request["role"]], request["role"], answer)
    prompt = (
        "Carry out the exact assigned campaign request below. Follow the project instructions and the assigned role. "
        "Return only one JSON object that follows the request's reply contract. Echo the exact role and job fields. "
        "Report unsuccessful work accurately and preserve its evidence.\n\n"
        + json.dumps(request, ensure_ascii=False, indent=2)
        + "\n"
    ).encode()
    prompt_ref = flow.store_bytes(directory / "prompt.txt", prompt)
    stdout, stderr = directory / "stdout.jsonl", directory / "stderr.log"
    started = time.monotonic()
    result = {"argv": argv, "configuration": config_ref, "request": request_ref, "prompt": prompt_ref,
              "cwd": str(Path.cwd().resolve()), "role": request["role"], "job": request["job"], "exit_code": None}
    with stdout.open("xb") as native_events, stderr.open("xb") as native_errors:
        try:
            proc = subprocess.run(argv, input=prompt, stdout=native_events, stderr=native_errors, check=False)
        except OSError as error:
            result.update(status="unavailable", reason=str(error))
        except KeyboardInterrupt:
            result.update(status="interrupted", reason="Local Codex invocation interrupted")
        else:
            result["exit_code"] = proc.returncode
            result["status"] = "exited" if proc.returncode == 0 else "failed"
    result.update(stdout=flow.evidence_ref(directory, str(stdout)), stderr=flow.evidence_ref(directory, str(stderr)),
                  duration_seconds=time.monotonic() - started)
    governing = known_governing_code(stdout)
    if governing is not None:
        result.update(status="halted", governing_code=governing)
    elif result["exit_code"] == 0:
        try:
            terminal, final_message = native_terminal(stdout)
            result.update(terminal)
            reply, result["answer"] = host.read_reply(answer, request)
            if final_message != reply:
                raise flow.FlowError("Codex answer does not match the recorded final agent message")
            if "host_evidence" in reply:
                raise flow.FlowError("The Codex adapter owns the host_evidence field")
            if flow.unchanged([config_ref, request_ref, prompt_ref]):
                raise flow.FlowError("Codex inputs changed during the assigned job")
        except (OSError, ValueError) as error:
            result.update(status="incomplete", reason=str(error))
        else:
            result["status"] = "complete"
    reference = flow.record(directory / "receipt.json", result)
    if result["status"] == "halted":
        raise host.HostHalted(f"Codex governing refusal; inspect {reference['path']}")
    if result["status"] != "complete":
        raise flow.FlowError(f"Codex attempt ended {result['status']}; inspect {reference['path']}")
    reply["host_evidence"] = [
        {"path": bound["path"], "sha256": bound["sha256"]}
        for bound in (request_ref, prompt_ref, result["stdout"], result["stderr"], result["answer"], reference)
    ]
    flow.record(reply_path, reply)
    return reference


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--roles", type=Path, required=True)
    parser.add_argument("request", type=Path)
    parser.add_argument("reply", type=Path)
    args = parser.parse_args(argv)
    try:
        reference = run_codex(args.codex, args.roles.resolve(strict=True),
                              args.request.absolute(), args.reply.absolute())
    except host.HostHalted as error:
        print(str(error), file=sys.stderr)
        return host.HALT_EXIT
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(reference, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
