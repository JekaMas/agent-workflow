"""Invoke a configured campaign host with exact, retained job evidence."""

from __future__ import annotations

from hashlib import sha256
import json
import math
import os
from pathlib import Path

try:
    from . import process_runner, swarm_flow as flow
except ImportError:  # direct script entry
    import process_runner
    import swarm_flow as flow


ROLES = {"coordinator", "researcher", "reviewer", "integration"}
HALT_EXIT = 77


class HostHalted(flow.FlowError):
    """A configured host reported a governing stop for this assigned job."""


class HostIncomplete(flow.FlowError):
    """No persisted terminal status authorizes replay of this host attempt."""


class Publication:
    """Persist a complete outcome before committing its ordinary receipt and anchor."""

    def __init__(self, path, name, binding):
        self.path = path
        self.name = name
        self.binding = binding
        self.prepared = path.with_name(f"{path.stem}.prepared.json")

    def ready(self):
        return self.path.exists() or self.prepared.exists()

    def intent(self, value):
        raw = (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()
        reference = {"path": str(self.path), "resolved_path": str(self.path.resolve()),
                     "sha256": sha256(raw).hexdigest()}
        return {"record": reference, "binding": self.binding, "value": value}, raw

    def publish(self, value):
        if self.path.is_symlink() or self.prepared.is_symlink():
            raise flow.FlowError(f"Publication paths must be local files: {self.path}")
        intent, raw = self.intent(value)
        flow.record(self.prepared, intent)
        flow.retain_anchor(self.path.parent, self.name, intent["record"], self.binding)
        return flow.store_bytes(self.path, raw)

    def load(self, validate):
        if self.path.is_symlink() or self.prepared.is_symlink():
            raise flow.FlowError(f"Publication paths must be local files: {self.path}")
        if self.path.exists():
            value, reference = flow.read_bound(self.path)
            flow.require_anchor(self.path.parent, self.name, reference, self.binding)
            if self.prepared.exists() and flow.read(self.prepared) != self.intent(value)[0]:
                raise flow.FlowError(f"The prepared publication changed: {self.prepared}")
            validate(value)
            return value, reference

        intent, reference = flow.read_bound(self.prepared)
        value = intent["value"]
        if intent != self.intent(value)[0]:
            raise flow.FlowError(f"The prepared publication differs from its current inputs: {self.prepared}")
        validate(value)
        if flow.unchanged([reference]):
            raise flow.FlowError(f"The prepared publication changed during readback: {self.prepared}")
        return value, self.publish(value)


def raise_failure(status, reference):
    error = HostHalted if status == "halted" else flow.FlowError
    raise error(f"Host attempt ended {status}; inspect {reference['path']}")


def check_request(request):
    if (not isinstance(request, dict)
            or not isinstance(request.get("role"), str) or request["role"] not in ROLES):
        raise flow.FlowError("Host request needs a supported campaign role")
    flow.text(request.get("job"), "host job")


def check_reply(reply, request):
    if (reply.get("role"), reply.get("job")) != (request["role"], request["job"]):
        raise flow.FlowError("Host reply does not match the assigned role and job")


def read_reply(path, request):
    if path.is_symlink():
        raise flow.FlowError("Host reply must be a local file, not a symlink")
    reply, reference = flow.read_bound(path)
    check_reply(reply, request)
    return reply, reference


def host_evidence(directory, reply):
    declarations = reply.get("host_evidence", [])
    if not isinstance(declarations, list):
        raise flow.FlowError("Host evidence must be a list of path and SHA-256 references")
    references = {}
    for declaration in declarations:
        if not isinstance(declaration, dict) or set(declaration) != {"path", "sha256"}:
            raise flow.FlowError("Host evidence needs a path and SHA-256")
        path = directory / flow.text(declaration["path"], "host evidence path")
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(directory):
            raise flow.FlowError("Host evidence must be inside its private attempt directory")
        reference = flow.evidence_ref(directory, str(resolved))
        if reference["resolved_path"] in references or reference["sha256"] != declaration["sha256"]:
            raise flow.FlowError("Host evidence is duplicated or no longer matches its recorded bytes")
        references[reference["resolved_path"]] = reference
    return list(references.values())


def resume_host(directory, request, command, cwd):
    request_path = directory / "request.json"
    if not request_path.is_file() or request_path.is_symlink():
        raise HostIncomplete(f"Host attempt is incomplete; retain and inspect {directory}")
    saved, saved_ref = flow.read_bound(request_path)
    publication = Publication(directory / "receipt.json", "host", saved_ref)
    if not publication.ready():
        raise HostIncomplete(f"Host attempt is incomplete; retain and inspect {directory}")

    reply = None

    def validate(receipt):
        nonlocal reply
        if (saved != request or saved_ref != receipt["request"]
                or receipt["command"] != command or receipt["cwd"] != str(cwd)):
            raise flow.FlowError(f"Host attempt has different inputs: {directory}")
        changed = flow.unchanged([receipt["stdout"], receipt["stderr"]])
        if receipt["status"] == "complete":
            reply, reply_ref = read_reply(directory / "reply.json", request)
            if reply_ref != receipt["reply"] or host_evidence(directory, reply) != receipt.get("host_evidence", []):
                raise flow.FlowError(f"Completed host evidence changed: {directory}")
        else:
            refs = list(receipt.get("host_evidence", []))
            if "reply" in receipt:
                refs.append(receipt["reply"])
            changed += flow.unchanged(refs)
        if changed:
            raise flow.FlowError(f"Completed host evidence changed: {directory}")

    receipt, reference = publication.load(validate)
    if receipt["status"] != "complete":
        raise_failure(receipt["status"], reference)
    return reply, reference


class HostDeferred(flow.FlowError):
    """A stopped campaign did not admit a fresh host attempt."""


def call_host(argv, request, cwd, directory, timeout=None, *, halted=None):
    """Run a single local host attempt, or read a completed exact attempt."""
    check_request(request)
    if (not isinstance(argv, (list, tuple)) or not argv or not argv[0]
            or any(not isinstance(arg, str) or "\0" in arg for arg in argv)):
        raise flow.FlowError("Host command must be a nonempty argv list")
    if timeout is not None and (
        type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0
    ):
        raise flow.FlowError("Host timeout must be a positive finite number when specified")
    cwd = Path(cwd).resolve(strict=True)
    directory = Path(directory)
    if directory.is_symlink():
        raise flow.FlowError("Host attempt directory must not be a symlink")
    directory = directory.resolve()
    request_path, reply_path = directory / "request.json", directory / "reply.json"
    command = [*argv, str(request_path), str(reply_path)]
    if directory.exists():
        return resume_host(directory, request, command, cwd)
    if halted is not None and halted.is_set():
        raise HostDeferred(f"Campaign stopped before host dispatch: {directory}")
    try:
        directory.mkdir(mode=0o700)
    except FileExistsError:
        return resume_host(directory, request, command, cwd)
    request_ref = flow.record(request_path, request)
    process = process_runner.run_process(command, cwd, dict(os.environ), timeout, directory / "host")
    receipt = {
        "request": request_ref, "cwd": str(cwd), "command": command,
        "status": process["status"], "exit_code": process["exit_code"], "duration_seconds": process["duration_seconds"],
        "stdout": flow.evidence_ref(directory, process["stdout_artifact"]),
        "stderr": flow.evidence_ref(directory, process["stderr_artifact"]),
    }
    if process["status"] == "exited":
        if process["exit_code"] == 0:
            try:
                reply, receipt["reply"] = read_reply(reply_path, request)
                if reply.get("status") == "policy_halt":
                    receipt["status"] = "halted"
                receipt["host_evidence"] = host_evidence(directory, reply)
                if flow.unchanged([request_ref]):
                    raise flow.FlowError("Host request changed during execution")
            except (OSError, ValueError) as error:
                if receipt["status"] != "halted":
                    receipt["status"] = "invalid_reply"
                receipt["reason"] = str(error)
            else:
                if receipt["status"] != "halted":
                    receipt["status"] = "complete"
        elif process["exit_code"] == HALT_EXIT:
            receipt["status"] = "halted"
        else:
            receipt["status"] = "failed"
    reference = Publication(directory / "receipt.json", "host", request_ref).publish(receipt)
    if receipt["status"] != "complete":
        raise_failure(receipt["status"], reference)
    return reply, reference
