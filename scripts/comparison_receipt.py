#!/usr/bin/env python3
"""Recompute a narrow empirical comparison from a frozen frame and two arms."""

import argparse
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sys

if __package__:
    from .swarm_flow import json_object
else:
    from swarm_flow import json_object


class ComparisonError(ValueError):
    pass


def read(path):
    raw = path.read_bytes()
    document = json_object(raw, path)
    return document, {"path": str(path.resolve()), "sha256": sha256(raw).hexdigest()}


def identifier(value):
    return isinstance(value, str) and bool(value.strip())


def digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def frame_units(frame):
    fields = ("operation", "population", "partition")
    if frame.get("schema_version") != 1 or any(not identifier(frame.get(key)) for key in fields):
        raise ComparisonError("The frame needs a version, operation, population, and partition")
    if not all(digest(frame.get(key)) for key in ("evaluator_sha256", "reference_sha256")):
        raise ComparisonError("The frame needs exact evaluator and reference digests")
    if frame.get("mode") not in ("classification", "equivalent-runtime"):
        raise ComparisonError("Use classification or equivalent-runtime")
    if frame["mode"] == "equivalent-runtime":
        for key in ("start", "finish", "cache_state"):
            if not identifier(frame.get(key)):
                raise ComparisonError("Runtime comparisons need exact start, finish, and cache state")
    expected = frame.get("cases")
    if not isinstance(expected, list) or not expected:
        raise ComparisonError("The frozen frame needs nonempty case membership")
    indexed = {}
    for row in expected:
        if not isinstance(row, dict) or not identifier(row.get("id")) or row["id"] in indexed:
            raise ComparisonError("Each frozen case needs one unique ID")
        if frame["mode"] == "classification" and (
            "reference" not in row or (row["reference"] is not None and type(row["reference"]) is not bool)
        ):
            raise ComparisonError("Class references must be true, false, or null")
        indexed[row["id"]] = row
    return indexed


def observations(arm, frame_sha, cases):
    if not identifier(arm.get("revision")) or not digest(arm.get("configuration_sha256")):
        raise ComparisonError("Each arm needs an exact revision and configuration digest")
    if arm.get("frame_sha256") != frame_sha:
        raise ComparisonError("Observation arm does not bind the frozen comparison frame")
    rows = arm.get("observations")
    if not isinstance(rows, list):
        raise ComparisonError("Arm observations must be a list")
    indexed = {}
    for row in rows:
        key = row.get("id") if isinstance(row, dict) else None
        if not identifier(key) or key not in cases or key in indexed:
            raise ComparisonError("Arm observations must name distinct cases in the frozen frame")
        indexed[key] = row
    return indexed


def fraction(numerator, denominator):
    return numerator / denominator if denominator else None


def classification(cases, rows):
    counts = Counter()
    for key, case in cases.items():
        if key not in rows:
            counts["missing"] += 1
            continue
        decision = rows[key].get("decision")
        if decision not in ("positive", "negative", "abstain"):
            raise ComparisonError("Each classification observation needs a decision")
        counts[decision] += 1
        reference = case["reference"]
        if reference is None:
            counts["unadjudicated"] += 1
            counts["unadjudicated_positive"] += decision == "positive"
            continue
        if reference:
            counts["tp" if decision == "positive" else "fn"] += 1
            counts["abstained_positive"] += decision == "abstain"
        elif decision != "abstain":
            counts["fp" if decision == "positive" else "tn"] += 1
    fields = ("tp", "fp", "fn", "tn", "abstain", "abstained_positive",
              "unadjudicated", "unadjudicated_positive", "missing")
    result = {field: counts[field] for field in fields}
    result["reference_positives"] = sum(case["reference"] is True for case in cases.values())
    result["reference_negatives"] = sum(case["reference"] is False for case in cases.values())
    result["unknown_references"] = sum(case["reference"] is None for case in cases.values())
    result["precision"] = None if counts["missing"] else fraction(counts["tp"], counts["tp"] + counts["fp"])
    result["recall"] = None if counts["missing"] else fraction(counts["tp"], result["reference_positives"])
    result["coverage"] = fraction(counts["positive"] + counts["negative"], len(cases))
    return result


def runtime(cases, baseline, candidate):
    rows = []
    for key in cases:
        before, after = baseline.get(key), candidate.get(key)
        if before is None or after is None:
            rows.append({"id": key, "status": "missing"})
            continue
        if any(row.get("outcome") not in ("completed", "failed", "interrupted") for row in (before, after)):
            raise ComparisonError("Runtime observations need a terminal or interrupted outcome")
        for row in (before, after):
            elapsed = row.get("elapsed_seconds")
            if (elapsed is not None
                    and (type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed < 0)):
                raise ComparisonError("Elapsed seconds must be finite and nonnegative, or null")
        if any(row["outcome"] != "completed" or row.get("elapsed_seconds") is None for row in (before, after)):
            rows.append({"id": key, "status": "incomplete",
                         "baseline_outcome": before["outcome"], "candidate_outcome": after["outcome"]})
            continue
        if not digest(before.get("output_sha256")) or before["output_sha256"] != after.get("output_sha256"):
            rows.append({"id": key, "status": "different_outputs"})
            continue
        rows.append({"id": key, "status": "comparable",
                     "baseline_seconds": before["elapsed_seconds"], "candidate_seconds": after["elapsed_seconds"]})
    complete = all(row["status"] == "comparable" for row in rows)
    totals = None
    if complete:
        old = sum(row["baseline_seconds"] for row in rows)
        new = sum(row["candidate_seconds"] for row in rows)
        totals = {"baseline_seconds": old, "candidate_seconds": new, "delta_seconds": new - old}
    return {"status": "comparable" if complete else "noncomparable", "rows": rows, "totals": totals}


def tradeoff(policy, cases, baseline, candidate, old, new, complete):
    if type(policy.get("schema_version")) is not int or policy["schema_version"] != 1:
        raise ComparisonError("Use tradeoff policy schema_version 1")
    ratio = policy.get("false_positive_cost_range")
    if (not isinstance(ratio, list) or len(ratio) != 2
            or any(type(value) not in (int, float) or not math.isfinite(value) or value <= 0 for value in ratio)
            or ratio[0] > ratio[1]):
        raise ComparisonError("Specify an ordered positive FP-to-FN cost interval")
    gates = ("min_coverage", "max_coverage_drop", "min_precision", "min_recall", "min_tp_retention")
    for name in gates:
        if name not in policy and name not in ("min_coverage", "max_coverage_drop"):
            continue
        value = policy.get(name)
        if type(value) not in (int, float) or not 0 <= value <= 1:
            raise ComparisonError(f"Specify a fractional {name}")
    if not complete:
        return {"eligible": False, "reason": "missing_observations"}
    # Positive changes on unadjudicated cases may add a false alarm. Removing
    # an unadjudicated positive may miss a true finding. Report these as bounds.
    changes = Counter()
    for key, case in cases.items():
        before = baseline[key]["decision"] == "positive"
        after = candidate[key]["decision"] == "positive"
        if case["reference"] is None:
            changes["unadjudicated_positive_added"] += after and not before
            changes["unadjudicated_positive_removed"] += before and not after
        elif case["reference"]:
            changes["true_positive_recovered"] += after and not before
            changes["true_positive_lost"] += before and not after
        else:
            changes["false_positive_added"] += after and not before
            changes["false_positive_removed"] += before and not after
    avoided_fn = old["fn"] - new["fn"]
    added_fp = new["fp"] - old["fp"]
    retention = fraction(old["tp"] - changes["true_positive_lost"], old["tp"])
    benefits = [
        {"fp_cost": cost, "observed": avoided_fn - cost * added_fp,
         "conservative": avoided_fn - changes["unadjudicated_positive_removed"]
         - cost * (added_fp + changes["unadjudicated_positive_added"])}
        for cost in ratio
    ]
    failed = []
    if min(row["conservative"] for row in benefits) <= 0:
        failed.append("nonpositive_worst_case_benefit")
    if new["coverage"] < policy["min_coverage"] or old["coverage"] - new["coverage"] > policy["max_coverage_drop"]:
        failed.append("coverage_guard")
    for metric in ("precision", "recall"):
        floor = policy.get("min_" + metric)
        if floor is not None and (new[metric] is None or new[metric] < floor):
            failed.append(metric + "_guard")
    floor = policy.get("min_tp_retention")
    if floor is not None and retention is not None and retention < floor:
        failed.append("true_positive_retention_guard")
    return {"eligible": not failed, "failed": failed, "avoided_fn": avoided_fn, "added_fp": added_fp,
            "incumbent_tp_retention": retention, "paired_changes": dict(changes),
            "benefit_at_cost_endpoints": benefits, "qualification_created": False}


def compare(frame_path, baseline_path, candidate_path, policy_path=None):
    frame, frame_ref = read(frame_path)
    before, before_ref = read(baseline_path)
    after, after_ref = read(candidate_path)
    cases = frame_units(frame)
    baseline = observations(before, frame_ref["sha256"], cases)
    candidate = observations(after, frame_ref["sha256"], cases)
    output = {"mode": frame["mode"], "frame": frame_ref, "baseline": before_ref, "candidate": after_ref,
              "cases": len(cases), "qualification_created": False}
    if frame["mode"] == "equivalent-runtime":
        if policy_path is not None:
            raise ComparisonError("Tradeoff policy applies only to classification")
        return output | runtime(cases, baseline, candidate)
    old, new = classification(cases, baseline), classification(cases, candidate)
    complete = not (old["missing"] or new["missing"])
    deltas = {key: new[key] - old[key] if old[key] is not None and new[key] is not None else None for key in old}
    result = output | {"status": "comparable" if complete else "partial",
                       "baseline_counts": old, "candidate_counts": new, "deltas": deltas if complete else None}
    if policy_path is not None:
        policy, policy_ref = read(policy_path)
        result["tradeoff"] = tradeoff(policy, cases, baseline, candidate, old, new, complete)
        result["tradeoff"]["policy"] = policy_ref
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("frame", "baseline", "candidate"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--tradeoff", type=Path, help="Frozen classification utility and coverage policy")
    args = parser.parse_args(argv)
    try:
        result = compare(args.frame, args.baseline, args.candidate, args.tradeoff)
    except (OSError, ValueError, TypeError, OverflowError) as error:
        print(json.dumps({"status": "invalid", "reason": str(error)}), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "comparable" and result.get("tradeoff", {}).get("eligible", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
