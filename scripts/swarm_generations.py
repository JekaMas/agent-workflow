#!/usr/bin/env python3
"""Plan and reconcile local hypothesis generations without granting execution authority."""

import argparse
from hashlib import sha256
import json
import re
from pathlib import Path
import sys

if __package__:
    from . import swarm_flow as flow
    from .comparison_receipt import compare
else:
    import swarm_flow as flow
    from comparison_receipt import compare


STATES = {"positive", "no_gain", "failed", "blocked"}


def identifier(value, field):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]*", flow.text(value, field)):
        raise flow.FlowError(f"{field} needs a lower-case identifier")
    return value


def bound_ref(root, given):
    observed = flow.evidence_ref(root, given["path"])
    if observed["sha256"] != given["sha256"]:
        raise flow.FlowError(f"Evidence digest differs for {observed['path']}")
    return observed


def read_ref(reference):
    data, observed = flow.read_bound(Path(reference["path"]))
    if observed != reference:
        raise flow.FlowError(f"Evidence changed while reading {reference['path']}")
    return data


def retain_input(run_dir, name, ref):
    raw = Path(ref["resolved_path"]).read_bytes()
    if sha256(raw).hexdigest() != ref["sha256"]:
        raise flow.FlowError(f"Original input changed while saving {ref['path']}")
    return flow.store_bytes(run_dir / name, raw)


def config_map(value, field, *, required=False):
    if not isinstance(value, dict) or (required and not value):
        raise flow.FlowError(f"{field} needs {'a nonempty' if required else 'an'} object")
    for key in value:
        identifier(key, field)
    return value


def indexed(items, field):
    if not isinstance(items, list):
        raise flow.FlowError(f"{field} needs a list")
    values = {}
    for item in items:
        key = identifier(item["id"], field)
        if key in values:
            raise flow.FlowError(f"Duplicate {field} identity {key}")
        values[key] = item
    return values


def previous_result(root, common, source):
    ref = bound_ref(root, source)
    path = Path(ref["resolved_path"])
    data = read_ref(ref)
    if path.name != "result.json" or data["state"] != "complete":
        raise flow.FlowError("Choose a completed previous generation")
    flow.require_anchor(path.parent, "result", ref, data["plan"])
    if data["git_common_dir"] != str(common):
        raise flow.FlowError("Previous generation belongs to another repository")
    return data, ref


def combined_predecessors(root, base, previous, combines, writes, effects):
    eligible = {row["revision"]: row for group in ("pending_integrations", "combined_review")
                for row in previous.get(group, [])}
    owners = [Path(path) for path in writes]
    predecessors = []
    for revision in combines:
        flow.commit(root, revision)
        predecessor = eligible.get(revision)
        if predecessor is None or flow.git(root, "merge-base", revision, base) == revision:
            raise flow.FlowError("A combined hypothesis must name an unintegrated prior pending candidate")
        if (not set(predecessor["effects"]) <= set(effects)
                or any(not any(Path(path).is_relative_to(owner) for owner in owners)
                       for path in predecessor["paths"])):
            raise flow.FlowError(f"The combined hypothesis must own the predecessor paths and effects: {revision}")
        predecessors.append(predecessor)
    return predecessors


def configuration(root, manifest, lineage, previous):
    tracks = config_map(manifest["tracks"], "tracks", required=True)
    for key, settings in tracks.items():
        limit = settings.get("patience")
        if limit is not None and (type(limit) is not int or limit < 1):
            raise flow.FlowError(f"Patience for {key} must be a positive integer")
    resources = {key: {"path": str(root / flow.text(ref["path"], "resource path")), "sha256": ref["sha256"]}
                 for key, ref in
                 config_map(manifest.get("resources", {}), "resources").items()}
    hypotheses = {}
    for key, item in indexed(manifest["hypotheses"], "hypothesis").items():
        track = identifier(item["track"], "track")
        if track not in tracks:
            raise flow.FlowError(f"Hypothesis {key} uses undeclared track {track}")
        reuse = flow.paths(item.get("resources", []), "resources", empty=True)
        if any(resource not in resources for resource in reuse):
            raise flow.FlowError(f"Hypothesis {key} uses an undeclared resource")
        writes = flow.paths(item.get("writes", []), "writes", empty=True)
        for path in writes:
            flow.ownership_path(root, path)
        effects = flow.paths(item.get("effects", []), "effects", empty=True)
        for effect in effects:
            identifier(effect, "effect scope")
        hypothesis = {"track": track, "owner": flow.text(item["owner"], "owner"),
                      "objective": flow.text(item["objective"], "objective"),
                      "writes": writes, "effects": effects, "resources": reuse}
        if "combines" in item:
            combines = flow.paths(item["combines"], "combined prior revisions")
            combined_predecessors(root, lineage["base_revision"], previous, combines, writes, effects)
            hypothesis["combines"] = combines
        hypotheses[key] = hypothesis
    if not hypotheses:
        raise flow.FlowError("Declare at least one hypothesis")
    return tracks, resources, hypotheses


def lineage_for(root, common, manifest):
    name = identifier(manifest["name"], "generation")
    base = flow.commit(root, manifest["base_revision"])
    previous, prior = {}, None
    if manifest.get("previous") is not None:
        previous, prior = previous_result(root, common, manifest["previous"])
        flow.git(root, "merge-base", "--is-ancestor", previous["base_revision"], base)
    lineage = previous.get("lineage", [])
    if name in lineage:
        raise flow.FlowError(f"Generation {name} already exists in this lineage")
    return {"name": name, "base_revision": base, "lineage": [*lineage, name], "previous": prior}, previous


def plan(root, run_dir, manifest_path):
    root, common = flow.checkout(root)
    manifest, source = flow.read_bound(manifest_path.resolve(strict=True))
    lineage, previous = lineage_for(root, common, manifest)
    tracks, inputs, hypotheses = configuration(root, manifest, lineage, previous)
    resources = {key: bound_ref(root, ref) for key, ref in inputs.items()}

    run_dir.mkdir(mode=0o700)
    snapshot = retain_input(run_dir, "manifest.input.json", source)
    data = {**lineage,
            "root": str(root), "git_common_dir": str(common), "manifest": source, "snapshot": snapshot,
            "tracks": tracks, "hypotheses": hypotheses,
            "resources": resources, "authorization_created": False}
    ref = flow.record(run_dir / "plan.json", data)
    flow.retain_anchor(run_dir, "plan", ref, source)
    return ref | {"assignments": hypotheses, "resources": resources, "authorization_created": False}


def load_plan(run_dir):
    data, ref = flow.read_bound(run_dir / "plan.json")
    flow.require_anchor(run_dir, "plan", ref, data["manifest"])
    root, common = flow.checkout(Path(data["root"]))
    if str(common) != data["git_common_dir"]:
        raise flow.FlowError("Generation worktree no longer belongs to the planned repository")
    changed = flow.unchanged([data["manifest"], data["snapshot"]])
    if changed:
        raise flow.FlowError(f"Frozen generation inputs changed: {changed}")
    if (data["snapshot"]["path"] != str(run_dir / "manifest.input.json")
            or data["snapshot"]["sha256"] != data["manifest"]["sha256"]):
        raise flow.FlowError("Archived generation manifest does not match the submitted input")
    original = read_ref(data["snapshot"])
    lineage, previous = lineage_for(root, common, original)
    tracks, resources, hypotheses = configuration(root, original, lineage, previous)
    declarations = {key: {field: value[field] for field in ("path", "sha256")}
                    for key, value in data["resources"].items()}
    expected = lineage | {"tracks": tracks, "hypotheses": hypotheses}
    if any(data[key] != value for key, value in expected.items()) or resources != declarations:
        raise flow.FlowError("Generation plan differs from its submitted manifest")
    return root, common, data, ref, previous


def changed_paths(root, base, candidate):
    flow.commit(root, candidate)
    flow.git(root, "merge-base", "--is-ancestor", base, candidate)
    return [path for path in flow.git(root, "diff", "--name-only", "-z", "--no-renames",
                                     base, candidate).split("\0") if path]


def identity(reference):
    return reference["resolved_path"], reference["sha256"]


def require_eligible_comparison(root, reference, bound):
    raw = Path(reference["resolved_path"]).read_bytes()
    if sha256(raw).hexdigest() != reference["sha256"]:
        raise flow.FlowError("Comparison receipt changed while reading")
    try:
        report = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return
    if not isinstance(report, dict):
        return
    mode = report.get("mode")
    shared = mode in ("classification", "equivalent-runtime") and {"frame", "baseline", "candidate"} <= report.keys()
    has_tradeoff = mode == "classification" and "tradeoff" in report
    if not shared and not has_tradeoff:
        return
    report = flow.json_object(raw, reference["path"])
    if shared and report.get("status") in ("partial", "noncomparable"):
        raise flow.FlowError("An incomplete or noncomparable shared comparison cannot support a positive result")
    if has_tradeoff:
        tradeoff = report["tradeoff"]
        if tradeoff.get("eligible") is not True:
            raise flow.FlowError("The paired comparison explicitly ruled this tradeoff ineligible")
    inputs = [report[name] for name in ("frame", "baseline", "candidate")]
    if has_tradeoff:
        inputs.append(tradeoff["policy"])
    refs = [bound_ref(root, source) for source in inputs]
    if any(identity(source) not in bound for source in refs):
        raise flow.FlowError("Candidate review did not bind the comparison inputs and tradeoff policy")
    if compare(*(Path(source["resolved_path"]) for source in refs)) != report or flow.unchanged(refs):
        label = "tradeoff" if has_tradeoff else "shared comparison"
        raise flow.FlowError(f"The reviewed {label} must reproduce from its current paired inputs")


def accepted_candidate(root, generation, item, comparison, decision_ref, previous):
    saved = read_ref(decision_ref)
    run_dir = Path(decision_ref["resolved_path"]).parent
    plan_data, _, packet, packet_ref = flow.load_packet(run_dir, Path(saved["packet"]["path"]))
    if plan_data["git_common_dir"] != generation["git_common_dir"]:
        raise flow.FlowError("Candidate was reviewed in a different repository")
    if (plan_data["base_revision"] != generation["base_revision"]
            or plan_data["implementer"] != item["owner"]):
        raise flow.FlowError("Candidate review does not match the assigned base and owner")
    if packet_ref != saved["packet"] or identity(comparison) not in map(identity, packet["evidence"]):
        raise flow.FlowError("Candidate review did not bind the exact comparison receipt")
    frame = set(map(identity, plan_data["frame"]["files"]))
    bound = frame | set(map(identity, packet["evidence"]))
    require_eligible_comparison(root, comparison, bound)
    if any(identity(generation["resources"][key]) not in frame for key in item["resources"]):
        raise flow.FlowError("Candidate review did not bind its declared reused resources")
    observed = flow.decide(run_dir, Path(packet_ref["path"]), Path(saved["review"]["path"]))
    if observed["status"] != "review_bound" or identity(observed) != identity(decision_ref):
        raise flow.FlowError("Candidate needs a current independently bound PASS")
    candidate = packet["candidate_revision"]
    changes = changed_paths(root, generation["base_revision"], candidate)
    owners = [Path(path) for path in item["writes"]]
    if not changes or any(not any(Path(path).is_relative_to(owner) for owner in owners) for path in changes):
        raise flow.FlowError("Reviewed candidate must change only paths owned by its hypothesis")
    result = {"revision": candidate, "base_revision": generation["base_revision"],
              "decision": decision_ref, "paths": changes, "effects": item["effects"]}
    combines = item.get("combines", [])
    if combines:
        predecessors = combined_predecessors(root, generation["base_revision"], previous,
                                             combines, item["writes"], item["effects"])
        if candidate in combines or any(not conflict(result, earlier) for earlier in predecessors):
            raise flow.FlowError("A combined candidate must be a fresh revision overlapping each predecessor")
        reviews = [ref for earlier in predecessors for ref in earlier.get("reviews") or [earlier["decision"]]]
        if any(identity(ref) not in bound for ref in reviews) or flow.unchanged(reviews):
            raise flow.FlowError("Combined review must bind the exact prior candidate decisions")
        result["combines"] = combines
    return result


def track_actions(generation, observed, previous, complete):
    actions = {}
    for track, settings in generation["tracks"].items():
        states = [observed[key]["status"] for key, item in generation["hypotheses"].items()
                  if item["track"] == track and key in observed]
        count = sum(item["track"] == track for item in generation["hypotheses"].values())
        streak = previous.get("tracks", {}).get(track, {}).get("no_gain_generations", 0)
        limit = settings.get("patience")
        if not complete:
            action = "continue_current_generation"
        elif "positive" in states:
            streak, action = 0, "integrate_and_reassess"
        elif count and set(states) == {"no_gain"}:
            streak += 1
            action = "diagnose" if limit is not None and streak >= limit else "consider_next_generation"
        elif count:
            action = "resolve_blockers"
        else:
            action = "diagnose" if limit is not None and streak >= limit else "not_scheduled"
        actions[track] = {"no_gain_generations": streak, "action": action}
    return actions


def conflict(left, right):
    return bool(set(left["effects"]) & set(right["effects"])) or any(
        flow.overlaps(Path(path), Path(other)) for path in left["paths"] for other in right["paths"]
    )


def merge_plan(candidates, carried):
    # Multiple independently accepted claims may point to one reviewed commit.
    unique = {}
    for item in candidates:
        entry = unique.setdefault(item["revision"], item | {"hypotheses": [], "reviews": []})
        entry["hypotheses"].append(item["hypothesis"])
        entry["reviews"].append(item["decision"])
        entry["effects"] = sorted(set(entry["effects"]) | set(item["effects"]))
        if "combines" in item:
            entry["combines"] = sorted(set(entry.get("combines", [])) | set(item["combines"]))
    entries = sorted(unique.values(), key=lambda row: row["revision"])
    queue, blocked = [], []
    for entry in entries:
        combines = set(entry.get("combines", []))
        overlaps = [other["revision"] for other in entries if other["revision"] != entry["revision"]
                    and (conflict(entry, other) or combines.intersection(other.get("combines", [])))]
        overlaps.extend(other["revision"] for other in carried
                        if other["revision"] not in combines and conflict(entry, other))
        if overlaps:
            blocked.append(entry | {"overlaps": sorted(set(overlaps))})
        else:
            queue.append(entry)
    return queue, blocked


def pending_integrations(root, generation, previous, accepted):
    integrated = set()
    result = {}
    for group in ("pending_integrations", "merge_queue", "combined_review"):
        for earlier in previous.get(group, []):
            revision = earlier["revision"]
            ancestor = flow.git(root, "merge-base", revision, generation["base_revision"])
            if ancestor == revision:
                integrated.add(revision)
            elif revision not in accepted:
                # A previous observed decision remains historical. Rebind it to
                # the current integration baseline before suggesting it again.
                result[revision] = earlier
    return [result[key] for key in sorted(result)], sorted(integrated)


def reconcile(run_dir, results_path):
    root, common, generation, plan_ref, previous = load_plan(run_dir)
    source, source_ref = flow.read_bound(results_path.resolve(strict=True))
    results = indexed(source["results"], "result")
    if results.keys() - generation["hypotheses"].keys():
        raise flow.FlowError("Results contain undeclared hypotheses")
    stale = set(flow.unchanged(generation["resources"].values()))
    observed, candidates = {}, []
    for key in sorted(results):
        row = results[key]
        item = generation["hypotheses"][key]
        status = row["status"]
        if status not in STATES:
            raise flow.FlowError(f"Unknown result status for {key}")
        receipt = bound_ref(root, row["receipt"])
        outdated = any(generation["resources"][name]["path"] in stale for name in item["resources"])
        if outdated:
            status = "stale_resources"
        elif status == "positive":
            if row.get("decision") is None:
                status = "awaiting_review"
            else:
                decision = bound_ref(root, row["decision"])
                candidate = accepted_candidate(root, generation, item, receipt, decision, previous)
                candidates.append(candidate | {"hypothesis": key})
        observed[key] = {"status": status, "declared_status": row["status"], "receipt": receipt}
    complete = len(observed) == len(generation["hypotheses"]) and all(
        result["status"] != "awaiting_review" for result in observed.values())
    pending, integrated = pending_integrations(root, generation, previous, {r["revision"] for r in candidates})
    queue, combined = merge_plan(candidates, pending)
    if not complete:
        queue, combined = [], []
    superseded = {revision for row in queue for revision in row.get("combines", [])}
    pending = [row for row in pending if row["revision"] not in superseded]
    snapshot = retain_input(run_dir, f"results-{source_ref['sha256']}.input.json", source_ref)
    outcome = {"state": "complete" if complete else "partial", "name": generation["name"],
               "lineage": generation["lineage"], "git_common_dir": str(common),
               "base_revision": generation["base_revision"], "plan": plan_ref,
               "source": source_ref, "snapshot": snapshot, "results": observed,
               "tracks": track_actions(generation, observed, previous, complete),
               "reuse": {key: {"status": "stale" if ref["path"] in stale else "exact", "reference": ref}
                         for key, ref in generation["resources"].items()},
               "merge_queue": queue, "combined_review": combined,
               "pending_integrations": pending, "integrated_revisions": integrated,
               "authorization_created": False}
    if complete:
        ref = flow.record(run_dir / "result.json", outcome)
        flow.retain_anchor(run_dir, "result", ref, plan_ref)
    else:
        ref = flow.record(run_dir / f"partial-{source_ref['sha256']}.json", outcome)
    return ref | outcome


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    prepare = commands.add_parser("plan")
    prepare.add_argument("--root", type=Path, default=Path.cwd())
    prepare.add_argument("--manifest", type=Path, required=True)
    observe = commands.add_parser("reconcile")
    observe.add_argument("--results", type=Path, required=True)
    for command in commands.choices.values():
        command.add_argument("--run-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        run_dir = args.run_dir.resolve()
        result = (plan(args.root, run_dir, args.manifest) if args.operation == "plan"
                  else reconcile(run_dir, args.results))
    except (flow.FlowError, OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(json.dumps({"status": "invalid", "reason": str(error)}), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
