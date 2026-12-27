#!/usr/bin/env python3
"""Record the evidence boundary of an opt-in OpenSpec swarm."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import NamedTemporaryFile
from unicodedata import normalize


class FlowError(ValueError):
    pass


def json_object(raw, path):
    def fields(items):
        result = {}
        for key, value in items:
            if key in result:
                raise FlowError(f"Duplicate JSON field {key!r} in {path}")
            result[key] = value
        return result

    def invalid_constant(value):
        raise FlowError(f"Non-finite JSON value {value!r} in {path}")

    value = json.loads(raw, object_pairs_hook=fields, parse_constant=invalid_constant)
    if not isinstance(value, dict):
        raise FlowError(f"Expected a JSON object in {path}")
    return value


def git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False)
    if result.returncode:
        raise FlowError(result.stderr.decode(errors="replace").strip() or f"Git {args[0]} failed")
    return result.stdout.decode(errors="surrogateescape").strip("\n")


def read(path):
    return json_object(path.read_bytes(), path)


def record(path, value):
    """Publish a whole immutable record without a partly written final name."""
    raw = (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()
    return store_bytes(path, raw)


def store_bytes(path, raw):
    with NamedTemporaryFile(dir=path.parent) as temporary:
        temporary.write(raw)
        temporary.flush()
        os.fsync(temporary.fileno())
        try:
            os.link(temporary.name, path)
        except FileExistsError:
            if path.read_bytes() != raw:
                raise FlowError(f"Refusing to replace evidence at {path}") from None
    return {"path": str(path), "resolved_path": str(path.resolve(strict=True)),
            "sha256": sha256(raw).hexdigest()}


def retain_anchor(run_dir, name, reference, data):
    return record(run_dir / f"{name}-{reference['sha256']}.anchor.json", {"record": reference, "data": data})


def require_anchor(run_dir, name, reference, data):
    path = run_dir / f"{name}-{reference['sha256']}.anchor.json"
    if not path.is_file() or read(path) != {"record": reference, "data": data}:
        raise FlowError(f"The {name} record does not match its immutable anchor")


def evidence_ref(root, raw):
    path = root / text(raw, "evidence path")
    if not path.is_file():
        raise FlowError(f"Evidence file unavailable: {path}")
    resolved = path.resolve(strict=True)
    checksum = sha256()
    with resolved.open("rb") as stream:
        before = os.fstat(stream.fileno())
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
        after = os.fstat(stream.fileno())
    current = path.stat()
    fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
    if any(getattr(before, k) != getattr(after, k) or getattr(after, k) != getattr(current, k)
           for k in fields) or path.resolve(strict=True) != resolved:
        raise FlowError(f"Evidence changed while hashing {path}")
    return {"path": str(path), "resolved_path": str(resolved),
            "sha256": checksum.hexdigest()}


def read_bound(path):
    resolved = path.resolve(strict=True)
    raw = resolved.read_bytes()
    data = json_object(raw, path)
    if path.resolve(strict=True) != resolved:
        raise FlowError(f"Evidence changed while loading {path}")
    return data, {"path": str(path), "resolved_path": str(resolved), "sha256": sha256(raw).hexdigest()}


def unchanged(refs):
    changed = []
    for expected in refs:
        try:
            observed = evidence_ref(Path("/"), expected["path"])
        except (OSError, FlowError):
            observed = None
        if expected != observed:
            changed.append(expected["path"])
    return changed


def text(value, field):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise FlowError(f"{field} needs a nonempty, exact string")
    return value


def paths(values, field, *, empty=False):
    if not isinstance(values, list) or (not empty and not values):
        raise FlowError(f"{field} needs {'a' if empty else 'a nonempty'} path list")
    if len(set(text(path, field) for path in values)) != len(values):
        raise FlowError(f"Repeated path in {field}")
    return values


def commit(root, revision):
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", text(revision, "revision")):
        raise FlowError("Use the full Git commit identity")
    if git(root, "rev-parse", "--verify", revision + "^{commit}") != revision:
        raise FlowError("Revision is not an exact commit")
    return revision


def checkout(root):
    root = root.resolve(strict=True)
    if Path(git(root, "rev-parse", "--show-toplevel")).resolve() != root:
        raise FlowError(f"Expected an actual Git worktree root: {root}")
    common = (root / git(root, "rev-parse", "--git-common-dir")).resolve(strict=True)
    return root, common


def overlaps(a, b):
    # Keep ownership portable across case-insensitive and normalization-insensitive
    # worktrees, including paths not yet present on disk.
    a, b = (Path(normalize("NFC", path.as_posix()).casefold()) for path in (a, b))
    return a.is_relative_to(b) or b.is_relative_to(a)


def same_file_or_ancestor(a, b):
    """Catch same-volume aliases even when Path.resolve preserves name case."""
    for endpoint, candidate in ((a, b), (b, a)):
        try:
            if any(endpoint.samefile(parent) for parent in (candidate, *candidate.parents) if parent.exists()):
                return True
        except FileNotFoundError:
            continue
    return False


def ownership_path(worktree, value):
    path = Path(value)
    if (path.is_absolute() or path.as_posix() != value or value == "."
            or ".." in path.parts or ".git" in path.parts):
        raise FlowError(f"Use a canonical repository-relative ownership path: {value}")
    resolved = (worktree / path).resolve()
    if not resolved.is_relative_to(worktree):
        raise FlowError(f"Ownership resolves outside its worktree: {value}")
    if ".git" in resolved.relative_to(worktree).parts:
        raise FlowError(f"Ownership resolves into Git internals: {value}")
    return path, resolved


def plan(root, manifest_path, run_dir):
    root, common = checkout(root)
    manifest, manifest_ref = read_bound(manifest_path.absolute())
    change = text(manifest["change"], "change")
    base = commit(root, manifest["base_revision"])
    implementer = text(manifest["implementer"], "implementer")
    verifier = text(manifest["verifier"], "verifier")
    if verifier == implementer:
        raise FlowError("Verifier must be different from the implementer")
    holdout = manifest.get("final_holdout", False)
    if type(holdout) is not bool:
        raise FlowError("final_holdout must be a Boolean")
    frame = manifest["frame"]
    files = [evidence_ref(root, raw) for raw in paths(frame["files"], "frame.files")]
    lanes = manifest["lanes"]
    if not isinstance(lanes, list) or not lanes:
        raise FlowError("Declare the actual lanes")
    lane_ids = set()
    owned = []
    resolved_lanes = []
    for lane in lanes:
        lane_id = text(lane["id"], "lane.id")
        if lane_id in lane_ids:
            raise FlowError(f"Repeated lane {lane_id}")
        lane_ids.add(lane_id)
        owner = text(lane["owner"], "lane.owner")
        writes = paths(lane["writes"], "lane.writes", empty=True)
        if owner == verifier:
            raise FlowError("The independent verifier cannot execute a candidate lane")
        raw_worktree = lane.get("worktree")
        if not raw_worktree and writes:
            raise FlowError(f"Declare the worktree for writing lane {lane_id}")
        worktree, head, branch = None, None, None
        if raw_worktree:
            worktree, shared = checkout(root / text(raw_worktree, "lane.worktree"))
            if shared != common:
                raise FlowError("Lane belongs to a different Git repository")
            head = git(worktree, "rev-parse", "HEAD")
            branch = git(worktree, "rev-parse", "--abbrev-ref", "HEAD")
            if writes:
                git(worktree, "merge-base", "--is-ancestor", base, head)
        for raw in writes:
            logical, physical = ownership_path(worktree, raw)
            shared = physical.relative_to(worktree)
            for old_logical, old_physical, old_alias, old_lane in owned:
                if old_lane != lane_id and any((
                    overlaps(logical, old_logical), overlaps(physical, old_physical),
                    overlaps(shared, old_alias), overlaps(logical, old_alias), overlaps(shared, old_logical),
                    same_file_or_ancestor(old_physical, physical),
                )):
                    raise FlowError(f"Overlapping write ownership (portable path semantics): "
                                    f"{old_lane} and {lane_id} ({raw})")
            owned.append((logical, physical, shared, lane_id))
        resolved_lanes.append({"id": lane_id, "owner": owner, "worktree": str(worktree) if worktree else None,
                               "head": head, "branch": branch, "writes": writes})
    run_dir = run_dir.resolve()
    run_dir.mkdir(mode=0o700)
    manifest_bytes = Path(manifest_ref["resolved_path"]).read_bytes()
    if sha256(manifest_bytes).hexdigest() != manifest_ref["sha256"]:
        raise FlowError("The original swarm manifest changed during planning")
    snapshot = store_bytes(run_dir / "manifest.input.json", manifest_bytes)
    data = {
        "root": str(root), "git_common_dir": str(common), "run_dir": str(run_dir),
        "change": change, "base_revision": base, "implementer": implementer, "verifier": verifier,
        "final_holdout": holdout, "frame": {"name": text(frame["name"], "frame.name"), "files": files},
        "lanes": resolved_lanes, "manifest": manifest_ref, "manifest_snapshot": snapshot,
        "authorization_created": False,
    }
    reference = record(run_dir / "plan.json", data)
    retain_anchor(run_dir, "plan", reference, data["manifest"])
    return reference


def load_plan(run_dir):
    path = run_dir / "plan.json"
    data, reference = read_bound(path)
    if data["run_dir"] != str(run_dir.resolve()):
        raise FlowError("Run directory differs from the recorded plan")
    require_anchor(run_dir, "plan", reference, data["manifest"])
    verify_manifest_policy(data)
    return data, reference


def verify_manifest_policy(data):
    snapshot = Path(data["run_dir"]) / "manifest.input.json"
    manifest, observed = read_bound(snapshot)
    if (observed["path"] != data["manifest_snapshot"]["path"]
            or observed["sha256"] != data["manifest_snapshot"]["sha256"]
            or observed["sha256"] != data["manifest"]["sha256"]):
        raise FlowError("The archived swarm manifest does not match the original manifest")
    root = Path(data["root"])
    keys = ("change", "base_revision", "implementer", "verifier")
    expected_lanes = [
        {key: lane[key] for key in ("id", "owner", "writes")} | {
            "worktree": str((root / lane["worktree"]).resolve()) if lane.get("worktree") else None}
        for lane in manifest["lanes"]
    ]
    actual_lanes = [{key: lane[key] for key in ("id", "owner", "writes", "worktree")} for lane in data["lanes"]]
    expected_paths = [str(root / value) for value in manifest["frame"]["files"]]
    if (any(data[key] != manifest[key] for key in keys)
            or data["final_holdout"] != manifest.get("final_holdout", False)
            or data["frame"]["name"] != manifest["frame"]["name"]
            or [ref["path"] for ref in data["frame"]["files"]] != expected_paths
            or actual_lanes != expected_lanes):
        raise FlowError("Swarm policy differs from its original manifest")


def freeze(run_dir, revision, evidence):
    data, plan_ref = load_plan(run_dir)
    root, common = checkout(Path(data["root"]))
    if str(common) != data["git_common_dir"]:
        raise FlowError("Git worktree no longer belongs to the planned repository")
    candidate = commit(root, revision)
    git(root, "merge-base", "--is-ancestor", data["base_revision"], candidate)
    owned = [Path(raw) for lane in data["lanes"] for raw in lane["writes"]]
    changes = [Path(raw) for raw in git(root, "diff", "--name-only", "-z", "--no-renames",
                                       data["base_revision"], candidate).split("\0") if raw]
    outside = [str(path) for path in changes if not any(path.is_relative_to(owner) for owner in owned)]
    if outside:
        raise FlowError(f"Candidate changes extend beyond declared write ownership: {outside}")
    refs = [evidence_ref(root, raw) for raw in paths(evidence, "candidate evidence")]
    packet = {"plan": plan_ref, "candidate_revision": candidate, "evidence": refs,
              "authorization_created": False}
    key = sha256(json.dumps(packet, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return record(run_dir / f"packet-{key}.json", packet)


def load_packet(run_dir, path):
    data, plan_ref = load_plan(run_dir)
    path = path.resolve(strict=True)
    if path.parent != run_dir.resolve() or not re.fullmatch(r"packet-[0-9a-f]{64}\.json", path.name):
        raise FlowError("Use a frozen packet from this run directory")
    packet, reference = read_bound(path)
    calculated = sha256(json.dumps(packet, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if path.name != f"packet-{calculated}.json":
        raise FlowError("Frozen packet contents do not match its identity")
    return data, plan_ref, packet, reference


def stale_inputs(data, plan_ref, packet):
    changed = unchanged([data["manifest"], *data["frame"]["files"], *packet["evidence"]])
    if packet["plan"] != plan_ref:
        changed.append(plan_ref["path"])
    return changed


def reserve_holdout(run_dir, path):
    data, plan_ref, packet, packet_ref = load_packet(run_dir, path)
    if not data["final_holdout"]:
        raise FlowError("This run did not opt in to a final holdout")
    changed = stale_inputs(data, plan_ref, packet)
    if changed:
        raise FlowError(f"Cannot reserve a holdout on stale inputs: {changed}")
    marker = run_dir / "holdout-reservation.json"
    # Publish atomically and refuse even an identical second reservation.
    body = {"plan": plan_ref, "packet": packet_ref, "authorization_created": False}
    with NamedTemporaryFile(dir=run_dir) as temporary:
        temporary.write((json.dumps(body, indent=2, sort_keys=True) + "\n").encode())
        temporary.flush()
        os.fsync(temporary.fileno())
        try:
            os.link(temporary.name, marker)
        except FileExistsError:
            raise FlowError("The final holdout reservation has already been used") from None
    reference = evidence_ref(run_dir, marker.name)
    retain_anchor(run_dir, "holdout", reference, body)
    return reference | body


def decide(run_dir, path, review_path):
    data, plan_ref, packet, packet_ref = load_packet(run_dir, path)
    review, source = read_bound(review_path.absolute())
    receipt = evidence_ref(Path(data["root"]), review["receipt"]["path"])
    if receipt["sha256"] != review["receipt"]["sha256"]:
        raise FlowError("Independent review receipt does not match its digest")
    if review["verifier"] != data["verifier"] or review["packet_sha256"] != packet_ref["sha256"]:
        raise FlowError("Review must name the planned verifier and exact packet")
    verdict = review["verdict"]
    if verdict not in ("PASS", "FAIL", "BLOCKED"):
        raise FlowError("Use an explicit PASS, FAIL, or BLOCKED")
    holdout_refs = []
    if verdict == "PASS" and data["final_holdout"]:
        marker = run_dir / "holdout-reservation.json"
        if not marker.is_file():
            raise FlowError("The final holdout must be reserved for this exact packet")
        reserved, marker_ref = read_bound(marker)
        require_anchor(run_dir, "holdout", marker_ref, reserved)
        if reserved["plan"] != plan_ref or reserved["packet"] != packet_ref:
            raise FlowError("The final holdout must be reserved for this exact packet")
        evaluation = review.get("holdout_evaluation")
        if (not isinstance(evaluation, dict) or evaluation.get("packet_sha256") != packet_ref["sha256"]
                or evaluation.get("reservation_sha256") != marker_ref["sha256"]):
            raise FlowError("A holdout PASS requires an evaluation of this packet and reservation")
        for name in ("evaluator", "result"):
            declared = evaluation[name]
            observed = evidence_ref(Path(data["root"]), declared["path"])
            if observed["sha256"] != declared["sha256"]:
                raise FlowError(f"The holdout {name} does not match its declared digest")
            holdout_refs.append(observed)
        evaluator = holdout_refs[0]
        if not any(item["resolved_path"] == evaluator["resolved_path"] and item["sha256"] == evaluator["sha256"]
                   for item in data["frame"]["files"]):
            raise FlowError("The holdout evaluator must be bound in the original comparison frame")
        try:
            held_result, result_ref = read_bound(Path(holdout_refs[1]["path"]))
        except json.JSONDecodeError as error:
            raise FlowError("The holdout result itself must bind this packet, reservation and evaluator") from error
        if result_ref != holdout_refs[1]:
            raise FlowError("The holdout result changed while it was read")
        if (held_result.get("packet_sha256") != packet_ref["sha256"]
                or held_result.get("reservation_sha256") != marker_ref["sha256"]
                or held_result.get("evaluator_sha256") != holdout_refs[0]["sha256"]):
            raise FlowError("The holdout result itself must bind this packet, reservation and evaluator")
        declared = held_result["observations"]
        actual = evidence_ref(Path(data["root"]), declared["path"])
        if actual["sha256"] != declared["sha256"]:
            raise FlowError("Holdout observations do not match their declared digest")
        previous = [plan_ref, packet_ref, marker_ref, source, receipt,
                    *data["frame"]["files"], *packet["evidence"], *holdout_refs]
        if any(actual["sha256"] == earlier["sha256"] or actual["resolved_path"] == earlier["resolved_path"]
               for earlier in previous):
            raise FlowError("Holdout observations must be separate from previously bound evidence")
        holdout_refs.append(actual)
        holdout_refs.append(marker_ref)
    changed = stale_inputs(data, plan_ref, packet) + unchanged([plan_ref, packet_ref, source, receipt, *holdout_refs])
    status = "stale" if changed else {"PASS": "review_bound", "FAIL": "rejected", "BLOCKED": "blocked"}[verdict]
    result = {"packet": packet_ref, "review": source, "receipt": receipt, "verdict": verdict,
              "status": status, "stale_inputs": changed, "authorization_created": False,
              "boundary": "Mechanically bound review. Authenticate the verifier via its actual role or channel."}
    if holdout_refs:
        result["holdout_evidence"] = holdout_refs
    key = sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return record(run_dir / f"decision-{key}.json", result) | result


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    p = commands.add_parser("plan", help="Record the actual lanes and semantic comparison frame")
    p.add_argument("--root", type=Path, default=Path.cwd())
    p.add_argument("--manifest", type=Path, required=True)
    for name in ("freeze", "reserve-holdout", "decide"):
        parser = commands.add_parser(name)
        if name == "freeze":
            parser.add_argument("--candidate", required=True)
            parser.add_argument("--evidence", action="append", required=True)
        else:
            parser.add_argument("--packet", type=Path, required=True)
        if name == "decide":
            parser.add_argument("--review", type=Path, required=True)
    for parser in commands.choices.values():
        parser.add_argument("--run-dir", type=Path, required=True)
    args = vars(cli.parse_args(argv))
    command = args.pop("command")
    args["run_dir"] = args["run_dir"].resolve()
    try:
        if command == "plan":
            result = plan(args["root"], args["manifest"], args["run_dir"])
        elif command == "freeze":
            result = freeze(args["run_dir"], args["candidate"], args["evidence"])
        elif command == "reserve-holdout":
            result = reserve_holdout(args["run_dir"], args["packet"])
        else:
            result = decide(args["run_dir"], args["packet"], args["review"])
    except (FlowError, OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(json.dumps({"status": "invalid", "reason": str(error)}), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 1 if result.get("status") in ("stale", "rejected", "blocked") else 0


if __name__ == "__main__":
    sys.exit(main())
