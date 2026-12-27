#!/usr/bin/env python3
"""Run an authorized, resumable hypothesis campaign through a configured host."""

import argparse
import fcntl
import json
import math
import os
from pathlib import Path
import sys
from threading import Event

if __package__:
    from . import swarm_flow as flow, swarm_generations as generations
    from . import swarm_schedule as schedule
    from .process_runner import run_process
    from .swarm_campaign_git import apply, capture_worker, open_worker, require_clean_revision, stage
    from .swarm_campaign_host import HostDeferred, HostHalted, HostIncomplete, Publication, call_host
else:
    import swarm_flow as flow
    import swarm_generations as generations
    import swarm_schedule as schedule
    from process_runner import run_process
    from swarm_campaign_git import apply, capture_worker, open_worker, require_clean_revision, stage
    from swarm_campaign_host import HostDeferred, HostHalted, HostIncomplete, Publication, call_host


def argv(value, field):
    if not isinstance(value, list) or not value or any(
            not isinstance(item, str) or "\0" in item for item in value):
        raise flow.FlowError(f"{field} must be a nonempty argv array")
    flow.text(value[0], f"{field} executable")
    return value


def exact(root, raw):
    ref = flow.evidence_ref(root, raw["path"])
    if ref["sha256"] != raw["sha256"]:
        raise flow.FlowError(f"Evidence digest changed: {ref['path']}")
    return ref


def read(path):
    return flow.read_bound(path.resolve(strict=True))[0]


def config(root, path):
    raw, source = flow.read_bound(path.resolve(strict=True))
    if type(raw.get("schema_version")) is not int or raw["schema_version"] != 1:
        raise flow.FlowError("Use campaign configuration schema_version 1")
    for key in ("goal", "change", "coordinator", "reviewer"):
        flow.text(raw[key], key)
    workers = flow.paths(raw["researchers"], "researchers")
    if raw["reviewer"] in [raw["coordinator"], *workers]:
        raise flow.FlowError("The reviewer must be distinct from the coordinator and all researchers")
    if type(raw.get("parallelism")) is not int or raw["parallelism"] < 1:
        raise flow.FlowError("Declare a positive parallelism")
    limit = raw.get("generation_limit")
    if limit is not None and (type(limit) is not int or limit < 1):
        raise flow.FlowError("Generation limit must be a positive integer when selected")
    timeout = raw.get("timeout_seconds")
    if timeout is not None and (type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0):
        raise flow.FlowError("Timeout must be finite and positive when selected")
    argv(raw["host_argv"], "host_argv")
    argv(raw["verify_argv"], "verify_argv")
    dispatch_settings = raw.get("scheduling", {})
    if (not isinstance(dispatch_settings, dict)
            or dispatch_settings.keys() - {"mode", "review_slots", "assessments"}
            or dispatch_settings.get("mode", "fixed") not in {"fixed", "ready"}
            or type(dispatch_settings.get("review_slots", 1)) is not int
            or dispatch_settings.get("review_slots", 1) < 1
            or not isinstance(dispatch_settings.get("assessments", {}), dict)):
        raise flow.FlowError("Invalid campaign scheduling configuration")
    inputs = [exact(root, item) for item in raw.get("host_inputs", [])]
    resources = {name: exact(root, ref) for name, ref in raw.get("resources", {}).items()}
    return raw | {"inputs": inputs, "resources": resources, "source": source}


def result(status, **values):
    return {"status": status, **values, "authorization_created": False}


def job(role, name, actor, **data):
    return {"role": role, "job": name, "actor": actor, **data}


def check_host_inputs(config_data):
    changed = flow.unchanged([config_data["source"], *config_data["inputs"]])
    if changed:
        raise flow.FlowError(f"Campaign configuration or host inputs changed: {changed}")


def invoke(config_data, request, cwd, directory, *, halted=None):
    check_host_inputs(config_data)
    reply = call_host(config_data["host_argv"], request, cwd, directory, config_data.get("timeout_seconds"),
                      halted=halted)
    check_host_inputs(config_data)
    return reply


def worker_evidence(worker, directory, raw, resources):
    ref = exact(worker, raw)
    path = Path(ref["resolved_path"])
    known = {generations.identity(row) for row in resources.values()}
    if (generations.identity(ref) not in known
            and not any(path.is_relative_to(scope.resolve()) for scope in (worker, directory))):
        raise flow.FlowError("Worker evidence must be in its checkout, its private job record, or an approved resource")
    return ref


def comparison_files(worker, directory, comparison, resources):
    try:
        data = read(Path(comparison["path"]))
    except (ValueError, UnicodeError):
        return []
    if data.get("mode") not in {"classification", "equivalent-runtime"}:
        return []
    refs = [data[key] for key in ("frame", "baseline", "candidate")]
    if "tradeoff" in data:
        refs.append(data["tradeoff"]["policy"])
    return [worker_evidence(worker, directory, ref, resources)["path"] for ref in refs]


def plan_review(root, base, scope, config_data, actor, worktree, writes, frame):
    manifest = scope / "manifest.json"
    payload = {"change": config_data["change"], "base_revision": base,
               "frame": {"name": scope.name, "files": list(dict.fromkeys(frame))},
               "implementer": actor, "verifier": config_data["reviewer"],
               "final_holdout": False,
               "lanes": [{"id": "implementation", "owner": actor,
                          "worktree": str(worktree), "writes": writes}]}
    flow.record(manifest, payload)
    run_dir = scope / "flow"
    if not run_dir.exists():
        flow.plan(root, manifest, run_dir)
    else:
        plan, _ = flow.load_plan(run_dir)
        changed = flow.unchanged([plan["manifest"], *plan["frame"]["files"]])
        if changed:
            raise flow.FlowError(f"The frozen review inputs changed: {changed}")
    return run_dir


def review(root, config_data, scope, run_dir, packet, role, cwd, *, halted=None):
    request = job(role, scope.name, config_data["reviewer"], packet=packet,
                  instructions=(
                      "Independently inspect the exact frozen packet, candidate and retained evidence. "
                      "Return verdict PASS, FAIL or BLOCKED and a concrete reason. "
                      "Keep reviewed scope exact. This role writes no product code."))
    reply, receipt = invoke(config_data, request, cwd, scope / "review", halted=halted)
    flow.text(reply["reason"], "review reason")
    review_file = scope / "verdict.json"
    flow.record(review_file, {"verifier": config_data["reviewer"], "packet_sha256": packet["sha256"],
                              "verdict": reply["verdict"], "receipt": receipt})
    return flow.decide(run_dir, Path(packet["path"]), review_file)


def combined_frames(root, previous, hypothesis):
    """Make the earlier independent decisions visible in the new review."""
    if not hypothesis.get("combines"):
        return []
    carried = {item["revision"]: item for group in ("pending_integrations", "combined_review")
               for item in previous.get(group, [])}
    return [exact(root, ref) for revision in hypothesis["combines"]
            for ref in (carried[revision].get("reviews") or [carried[revision]["decision"]])]


def research_one(root, base, config_data, directory, generation, key, hypothesis, resources, halted, previous):
    scope = directory / "workers" / key
    scope.mkdir(parents=True, exist_ok=True)
    observed = scope / "observation.json"
    research_dir = scope / "research"
    if observed.exists() and not research_dir.is_dir():
        raise flow.FlowError(f"The recorded worker observation has lost its host attempt: {scope}")
    if halted.is_set() and not research_dir.is_dir():
        ref = flow.record(scope / "not-dispatched.json", {"reason": "Campaign halted before this dispatch"})
        return {"id": key, "status": "blocked", "receipt": ref}
    worktree = open_worker(root, base, scope / "worktree")
    selected = {name: resources[name] for name in hypothesis["resources"]}
    combined = combined_frames(root, previous, hypothesis)
    request = job("researcher", key, hypothesis["owner"], hypothesis=hypothesis,
                  resources=selected, prior_combined_decisions=combined, source_revision=base, workspace=str(worktree),
                  instructions=(
                      "Research this frozen hypothesis and preserve its observed comparison. "
                      "Write only in your declared paths in the assigned checkout. Leave edits "
                      "uncommitted for exact capture. Reply with status positive, no_gain, blocked "
                      "or failed, concrete reason, and optional evidence file references "
                      "{path,sha256}; positive requires the exact comparison in receipt "
                      "{path,sha256}. Retain first failures and preserve original evidence."))
    reply, host_receipt = invoke(config_data, request, worktree, research_dir, halted=halted)
    flow.text(reply["reason"], "research reason")
    status = reply["status"]
    if status not in generations.STATES:
        raise flow.FlowError("Unknown researcher result status")
    receipt = (worker_evidence(worktree, scope, reply["receipt"], selected)
               if reply.get("receipt") is not None else host_receipt)
    decision = None
    if status == "positive" and halted.is_set() and not (scope / "review").is_dir():
        status = "blocked"
        receipt = flow.record(scope / "review-not-dispatched.json",
                              {"reason": "Campaign halted before this review", "comparison": receipt})
    if status == "positive":
        if reply.get("receipt") is None:
            raise flow.FlowError("A positive result must provide exact comparison evidence")
        candidate = capture_worker(root, worktree, base, hypothesis["writes"], key)
        if not candidate:
            raise flow.FlowError("A positive result did not produce an owned Git change")
        evidence = [host_receipt["path"], receipt["path"]]
        evidence.extend(worker_evidence(worktree, scope, item, selected)["path"]
                        for item in reply.get("evidence", []))
        evidence += comparison_files(worktree, scope, receipt, selected)
        run_dir = plan_review(root, base, scope, config_data, hypothesis["owner"],
                              worktree, hypothesis["writes"],
                              [str(generation / "plan.json"), *[r["path"] for r in selected.values()],
                               *[r["path"] for r in combined]])
        packet = flow.freeze(run_dir, candidate, list(dict.fromkeys(evidence)))
        observed_review = review(root, config_data, scope, run_dir, packet, "reviewer", worktree, halted=halted)
        if observed_review["status"] == "review_bound":
            decision = {name: observed_review[name] for name in ("path", "sha256")}
        else:
            status = "blocked"
            receipt = {name: observed_review[name] for name in ("path", "sha256")}
    row = {"id": key, "status": status, "receipt": {name: receipt[name] for name in ("path", "sha256")}}
    if decision is not None:
        row["decision"] = decision
    flow.record(observed, row)
    return row


def research(root, base, config_data, directory, generation, previous):
    _, _, frozen, _, _ = generations.load_plan(generation)
    jobs = frozen["hypotheses"]
    halted = Event()
    if any((directory / "workers").glob("*/policy-halt.json")):
        halted.set()

    def run_job(key, hypothesis):
        scope = directory / "workers" / key
        existing_halt = scope / "policy-halt.json"
        for blocked in (existing_halt, scope / "deferred-dispatch.json"):
            if blocked.exists():
                return {"id": key, "status": "blocked", "receipt": flow.evidence_ref(scope, blocked.name)}
        try:
            return research_one(root, base, config_data, directory, generation, key,
                                hypothesis, frozen["resources"], halted, previous)
        except HostDeferred as error:
            diagnostic = flow.record(scope / "deferred-dispatch.json", {"status": "blocked", "reason": str(error)})
            return {"id": key, "status": "blocked", "receipt": diagnostic}
        except HostHalted as error:
            halted.set()
            diagnostic = flow.record(existing_halt, {"status": "policy_halt", "reason": str(error)})
            return {"id": key, "status": "blocked", "receipt": diagnostic}
        except HostIncomplete as error:
            halted.set()
            flow.record(scope / "host-incomplete.json", {"status": "blocked", "reason": str(error)})
            raise
        except (OSError, ValueError, KeyError, TypeError) as error:
            diagnostic = flow.record(scope / "worker-failure.json", {"status": "failed", "reason": str(error)})
            return {"id": key, "status": "failed", "receipt": diagnostic}

    width = config_data["parallelism"]
    settings = config_data.get("scheduling", {})
    frame = schedule.schedule_frame_sha256(jobs)
    assessment = settings.get("assessments", {}).get(frame)
    choice = schedule.select(jobs, requested=settings.get("mode", "fixed"), parallelism=width,
                             review_slots=settings.get("review_slots", 1), plan_sha256=frame,
                             observation=assessment)
    flow.record(directory / "schedule.json", {
        **choice, "plan_sha256": frame, "parallelism": width,
        "configuration": config_data["source"], "predictive_assessment": assessment,
    })
    rows = schedule.dispatch(jobs, run_job, parallelism=width, mode=choice["mode"],
                             halted=halted, on_halted=run_job)
    inputs = directory / "results.json"
    flow.record(inputs, {"results": rows})
    return generations.reconcile(generation, inputs)


def available_resources(config_data, previous):
    selected = dict(config_data["resources"])
    for name, row in previous.get("results", {}).items():
        ref = row["receipt"]
        if not flow.unchanged([ref]):
            alias = f"previous.{name}"
            if alias in selected:
                raise flow.FlowError(f"Reserved resource name collides: {alias}")
            selected[alias] = ref
    return selected


def check_diagnosed_tracks(previous, proposed, resources):
    diagnosed = {name for name, track in previous.get("tracks", {}).items() if track["action"] == "diagnose"}
    continued = [row for row in proposed["hypotheses"] if row["track"] in diagnosed]
    if not continued:
        return
    plan_ref = previous["plan"]
    earlier, observed = flow.read_bound(Path(plan_ref["path"]))
    if observed != plan_ref:
        raise flow.FlowError("The previous diagnosis frame changed")
    for row in continued:
        prior = [old for old in earlier["hypotheses"].values() if old["track"] == row["track"]]
        used = {earlier["resources"][key]["sha256"] for old in prior for key in old["resources"]}
        current = {resources[key]["sha256"] for key in row.get("resources", [])}
        goal = " ".join(flow.text(row["objective"], "diagnostic objective").casefold().split())
        if (not current - used or any(" ".join(old["objective"].casefold().split()) == goal for old in prior)):
            raise flow.FlowError(f"Track {row['track']} needs a changed objective and bound evidence after diagnosis")


def generation_plan(root, base, config_data, index, directory, previous):
    number = f"generation-{index:04}"
    resources = available_resources(config_data, previous)
    request = job("coordinator", number, config_data["coordinator"], goal=config_data["goal"],
                  source_revision=base, researchers=config_data["researchers"],
                  resource_choices=resources, previous=previous, generation=index,
                  instructions=(
                      "Decide whether another generation has a discriminating hypothesis. "
                      "Reply action stop and concrete reason, or action plan, reason and manifest "
                      "{name,tracks,hypotheses}. For each hypothesis name id,track,owner,objective,"
                      "writes,effects,resources, using only the given researchers and resource IDs. "
                      "If jointly evaluating carried candidates, declare combines with their exact reviewed revisions. "
                      "Choose explicit track patience where appropriate. After a diagnosis, continuation requires "
                      "a changed objective and a selected exact resource with new bytes for that track. Retain the previous frame "
                      "and negatives; respect no-gain diagnosis, and plan joint verification for overlaps."))
    proposal, receipt = invoke(config_data, request, root, directory / "coordinator")
    reason = flow.text(proposal["reason"], "coordinator reason")
    if proposal["action"] == "stop":
        return result("stopped", reason=reason, receipt=receipt)
    if proposal["action"] != "plan":
        raise flow.FlowError("Coordinator action must be plan or stop")
    proposed = proposal["manifest"]
    used = set()
    for row in proposed["hypotheses"]:
        if row["owner"] not in config_data["researchers"]:
            raise flow.FlowError("Coordinator selected an undeclared researcher")
        used.update(flow.paths(row.get("resources", []), "selected resources", empty=True))
    if not used <= resources.keys():
        raise flow.FlowError("Coordinator selected a resource outside the authorized exact choices")
    check_diagnosed_tracks(previous, proposed, resources)
    manifest = {"name": proposed["name"], "tracks": proposed["tracks"], "hypotheses": proposed["hypotheses"],
                "base_revision": base,
                "resources": {key: resources[key] for key in sorted(used)}}
    if previous:
        manifest["previous"] = {name: previous[name] for name in ("path", "sha256")}
    path = directory / "manifest.json"
    flow.record(path, manifest)
    generation = directory / "generation"
    if not generation.exists():
        generations.plan(root, generation, path)
    else:
        _, _, frozen, _, _ = generations.load_plan(generation)
        if frozen["manifest"]["path"] != str(path):
            raise flow.FlowError("The retained generation plan belongs to a different manifest")
    return result("planned", generation=str(generation), receipt=receipt)


def verification(config_data, scope, worktree, revision):
    check_host_inputs(config_data)
    path = scope / "verify.json"
    marker = scope / "verify-started.json"
    invocation = {"revision": revision, "argv": config_data["verify_argv"]}
    publication = Publication(path, "verify", invocation)

    def validate(saved):
        if any(saved[key] != value for key, value in invocation.items()) or flow.unchanged(
                [saved["stdout"], saved["stderr"]]):
            raise flow.FlowError("Combined verification inputs or retained streams changed")

    if publication.ready():
        if path.exists() and not publication.prepared.exists() and not any(scope.glob("verify-*.anchor.json")):
            saved, ref = flow.read_bound(path)
            validate(saved)
        else:
            saved, ref = publication.load(validate)
    else:
        if marker.exists():
            raise flow.FlowError(f"Combined verification has no terminal receipt; inspect {marker}")
        flow.record(marker, invocation)
        checked = run_process(config_data["verify_argv"], worktree, os.environ.copy(),
                              config_data.get("timeout_seconds"), scope / "check-streams")
        saved = invocation | {"status": checked["status"], "exit_code": checked["exit_code"],
                              "stdout": flow.evidence_ref(scope, checked["stdout_artifact"]),
                              "stderr": flow.evidence_ref(scope, checked["stderr_artifact"])}
        ref = publication.publish(saved)
    if saved["status"] != "exited" or saved["exit_code"] != 0:
        raise flow.FlowError("Combined project verification did not pass")
    return [ref, saved["stdout"], saved["stderr"]]


def integrate(root, base, config_data, directory, outcome):
    queue = outcome["merge_queue"]
    if not queue:
        return result("observed", revision=base)
    scope = directory / "integration"
    scope.mkdir(exist_ok=True)
    worktree, revision = stage(root, base, [row["revision"] for row in queue], scope / "worktree")
    checked = verification(config_data, scope, worktree, revision)
    require_clean_revision(worktree, revision, "Combined project verification")
    writes = sorted({path for row in queue for path in row["paths"]})
    frame = [outcome["path"], *[ref["path"] for row in queue for ref in row["reviews"]]]
    run_dir = plan_review(root, base, scope, config_data, config_data["coordinator"], worktree, writes, frame)
    packet = flow.freeze(run_dir, revision, [ref["path"] for ref in checked])
    verdict = review(root, config_data, scope, run_dir, packet, "integration", worktree)
    if verdict["status"] != "review_bound":
        return result("integration_blocked", revision=revision, evidence=verdict)
    require_clean_revision(worktree, revision, "Independent integration review")
    target = config_data.get("merge_branch")
    if target is None:
        return result("integration_staged", revision=revision, evidence=verdict)
    check_host_inputs(config_data)
    if flow.unchanged(checked):
        raise flow.FlowError("Combined verification evidence changed before Git application")
    pending = result("integrated", revision=revision, evidence=verdict, observations=outcome)
    if flow.unchanged(terminal_artifacts(directory, pending)):
        raise flow.FlowError("Reviewed campaign evidence changed before Git application")
    decision = {name: verdict[name] for name in ("path", "resolved_path", "sha256")}
    intent = {"base": base, "revision": revision, "branch": target, "decision": decision}
    application = scope / "apply-observation.json"
    retained = flow.record(scope / "apply-intent.json", intent)
    if application.exists() and read(application) != {"intent": retained, "revision": revision}:
        raise flow.FlowError(f"The retained Git application differs from the exact integration: {application}")
    merged = apply(root, base, revision, target, already_applied=application.exists())
    flow.record(application, {"intent": retained, "revision": merged})
    return result("integrated", revision=merged, evidence=verdict)


def run(root, config_path, run_dir):
    root, common = flow.checkout(root)
    if run_dir.is_relative_to(root) or run_dir.is_relative_to(common):
        raise flow.FlowError("Use a private campaign directory outside the target checkout and Git metadata")
    config_data = config(root, config_path)
    selected_branch = config_data.get("merge_branch")
    if selected_branch is not None and flow.git(root, "symbolic-ref", "--quiet", "--short", "HEAD") != flow.text(
            selected_branch, "merge_branch"):
        raise flow.FlowError("The checkout must be on the explicitly selected local merge branch")
    run_dir.mkdir(mode=0o700, exist_ok=True)
    with (run_dir / "campaign.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise flow.FlowError("This campaign already has an active coordinator") from error
        return locked_run(root, common, config_data, run_dir)


def terminal_artifacts(directory, progress):
    observations = progress.get("observations")
    bound = []
    routed = directory / "schedule.json"
    if routed.is_file():
        bound.append(flow.evidence_ref(directory, routed.name))
    if observations:
        bound.append(flow.evidence_ref(directory, observations["path"]))
        if bound[-1]["sha256"] != observations["sha256"]:
            raise flow.FlowError("Generation results changed before terminal recording")
        bound.extend([observations["source"], observations["snapshot"], observations["plan"]])
        generation_dir = Path(observations["plan"]["path"]).parent
        _, _, plan, plan_ref, _ = generations.load_plan(generation_dir)
        if plan_ref != observations["plan"]:
            raise flow.FlowError("The completed generation points to a different plan")
        bound.extend([plan["manifest"], plan["snapshot"]])
        bound.extend(item["reference"] for item in observations["reuse"].values() if item["status"] == "exact")
        bound.extend(flow.evidence_ref(directory, str(path))
                     for path in sorted((directory / "workers").glob("*/observation.json")))
        bound.extend(row["receipt"] for row in observations["results"].values())
        for bucket in ("merge_queue", "combined_review"):
            for candidate in observations[bucket]:
                for decision_ref in candidate["reviews"]:
                    decision, current = flow.read_bound(Path(decision_ref["path"]))
                    if current != decision_ref:
                        raise flow.FlowError("A reviewed research decision changed")
                    plan, plan_ref, packet, packet_ref = flow.load_packet(
                        Path(current["resolved_path"]).parent, Path(decision["packet"]["path"]))
                    bound.extend([current, plan_ref, packet_ref, plan["manifest"], *plan["frame"]["files"],
                                  *packet["evidence"], decision["review"], decision["receipt"],
                                  *decision.get("holdout_evidence", [])])
    host_receipts = [directory / "coordinator/receipt.json", directory / "integration/review/receipt.json"]
    host_receipts.extend((directory / "workers").glob("*/research/receipt.json"))
    host_receipts.extend((directory / "workers").glob("*/review/receipt.json"))
    for path in sorted(host_receipts):
        if not path.is_file():
            continue
        host, ref = flow.read_bound(path)
        flow.require_anchor(path.parent, "host", ref, host["request"])
        anchor = flow.evidence_ref(path.parent, f"host-{ref['sha256']}.anchor.json")
        refs = [ref, anchor, host["request"], host["stdout"], host["stderr"], *host.get("host_evidence", [])]
        if "reply" in host:
            refs.append(host["reply"])
        bound.extend(refs)
    integration = directory / "integration"
    verified = integration / "verify.json"
    if verified.is_file():
        checked, ref = flow.read_bound(verified)
        bound.extend([ref, checked["stdout"], checked["stderr"]])
    for name in ("apply-intent.json", "apply-observation.json"):
        path = integration / name
        if path.is_file():
            bound.append(flow.evidence_ref(integration, name))
    reviewed = progress.get("evidence")
    if isinstance(reviewed, dict):
        bound.append({name: reviewed[name] for name in ("path", "resolved_path", "sha256")})
        bound.extend(reviewed[key] for key in ("packet", "review", "receipt"))
    unique = {}
    for ref in bound:
        if unique.setdefault(ref["path"], ref) != ref:
            raise flow.FlowError("Conflicting evidence identities in a completed campaign generation")
    return list(unique.values())


def check_campaign_target(root, base, directory, config_data):
    if flow.git(root, "status", "--porcelain"):
        raise flow.FlowError("Campaign target has changes; preserve them before continuing")
    head = flow.git(root, "rev-parse", "HEAD")
    if head == base:
        return
    path = directory / "integration/apply-intent.json"
    if not path.is_file():
        raise flow.FlowError("Campaign target advanced without a retained integration intent")
    intent = read(path)
    if (intent["base"], intent["revision"], intent["branch"]) != (base, head, config_data.get("merge_branch")):
        raise flow.FlowError("Campaign target differs from the retained integration intent")
    if flow.unchanged([intent["decision"]]):
        raise flow.FlowError("Campaign target advanced but its retained review decision changed")
    if not (directory / "generation/result.json").is_file():
        raise flow.FlowError("Campaign target advanced without its retained generation outcome")


def validate_terminal(root, base, terminal, *, pending):
    if flow.unchanged(terminal["artifacts"]):
        raise flow.FlowError("Completed campaign evidence changed; retain the original observation")
    progress = terminal["progress"]
    if "observations" in progress and progress["observations"]["base_revision"] != base:
        raise flow.FlowError("The completed generation belongs to a different campaign baseline")
    if pending:
        expected = progress["revision"] if progress["status"] == "integrated" else base
        if flow.git(root, "rev-parse", "HEAD") != expected or flow.git(root, "status", "--porcelain"):
            raise flow.FlowError("Campaign target changed before terminal publication")


def require_tip(root, revision):
    if flow.git(root, "rev-parse", "HEAD") != revision:
        raise flow.FlowError("Repository moved outside the retained campaign baseline")


def locked_run(root, common, config_data, run_dir):
    identity = run_dir / "campaign.json"
    entry = {"root": str(root), "git_common_dir": str(common), "configuration": config_data}
    publication = Publication(identity, "campaign", config_data["source"])

    def validate_identity(existing):
        if existing != entry | {"base": existing["base"]}:
            raise flow.FlowError("Campaign configuration, repository or exact resources changed")
        flow.commit(root, existing["base"])
        if not identity.exists() and (
                flow.git(root, "rev-parse", "HEAD") != existing["base"]
                or flow.git(root, "status", "--porcelain")):
            raise flow.FlowError("The initial campaign target changed before publication")

    if publication.ready():
        existing, _ = publication.load(validate_identity)
        base = existing["base"]
    else:
        if flow.git(root, "status", "--porcelain"):
            raise flow.FlowError("Start a campaign from a clean source worktree")
        base = flow.git(root, "rev-parse", "HEAD")
        publication.publish(entry | {"base": base})
    previous = {}
    index = 1
    while config_data.get("generation_limit") is None or index <= config_data["generation_limit"]:
        directory = run_dir / f"generation-{index:04}"
        directory.mkdir(exist_ok=True)
        terminal = directory / "terminal.json"
        outcome_store = Publication(terminal, "terminal", config_data["source"])
        if outcome_store.ready():
            stored, _ = outcome_store.load(
                lambda value: validate_terminal(root, base, value, pending=not terminal.exists()))
            progress = stored["progress"]
        else:
            check_campaign_target(root, base, directory, config_data)
            declared = generation_plan(root, base, config_data, index, directory, previous)
            if declared["status"] == "stopped":
                progress = declared
            else:
                outcome = research(root, base, config_data, directory, Path(declared["generation"]), previous)
                halts = sorted(str(path) for path in (directory / "workers").glob("*/policy-halt.json"))
                integration = (result("policy_halt", evidence=halts, revision=base) if halts
                               else integrate(root, base, config_data, directory, outcome))
                progress = integration | {"observations": outcome}
            payload = {"progress": progress, "artifacts": terminal_artifacts(directory, progress)}
            validate_terminal(root, base, payload, pending=True)
            outcome_store.publish(payload)
        if progress["status"] in {"stopped", "integration_staged", "integration_blocked", "policy_halt"}:
            require_tip(root, base)
            return progress | {"generations": index - int(progress["status"] == "stopped"),
                               "campaign": str(identity)}
        previous = progress["observations"]
        base = progress["revision"]
        index += 1
    require_tip(root, base)
    return result("generation_limit_reached", generations=index - 1,
                  revision=base, observations=previous, campaign=str(identity))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        outcome = run(args.root, args.config, args.run_dir.resolve())
    except HostHalted as error:
        print(json.dumps(result("policy_halt", reason=str(error))))
        return 77
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps(result("blocked", reason=str(error))), file=sys.stderr)
        return 2
    print(json.dumps(outcome, indent=2))
    if outcome["status"] == "policy_halt":
        return 77
    return 1 if outcome["status"] == "integration_blocked" else 0


if __name__ == "__main__":
    sys.exit(main())
