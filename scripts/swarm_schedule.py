"""Select and run bounded schedules for one frozen swarm generation."""

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import hashlib
from itertools import combinations, islice
import json
from math import inf

if __package__:
    from . import swarm_generations
else:
    import swarm_generations


def schedule_frame_sha256(jobs):
    """Identify the complete, canonically ordered hypothesis mapping."""
    raw = json.dumps(jobs, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def select(jobs, *, requested, parallelism, review_slots, plan_sha256, observation=None):
    """Return the eligible route using an independently bound predictive assessment.

    The caller checks the assessment source and binds it to the campaign. Its
    plan_sha256 is schedule_frame_sha256(jobs), so it can be declared in advance.
    """
    if requested != "ready":
        return {"mode": "fixed", "reason": "fixed_requested"}
    if parallelism != 2 or type(review_slots) is not int or review_slots < 2:
        return {"mode": "fixed", "reason": "insufficient_review_capacity"}
    if len(jobs) <= parallelism:
        return {"mode": "fixed", "reason": "single_batch"}

    scopes = []
    for job in jobs.values():
        if job["writes"] and not job["effects"]:
            return {"mode": "fixed", "reason": "unresolved_effect_scope"}
        scopes.append({"paths": job["writes"], "effects": job["effects"]})
    if any(swarm_generations.conflict(a, b) for a, b in combinations(scopes, 2)):
        return {"mode": "fixed", "reason": "overlapping_scope"}

    if not isinstance(observation, dict):
        return {"mode": "fixed", "reason": "missing_observation"}
    if (plan_sha256 != schedule_frame_sha256(jobs)
            or observation.get("plan_sha256") != plan_sha256):
        return {"mode": "fixed", "reason": "stale_observation"}
    bounds = observation.get("fixed_lower_seconds"), observation.get("ready_upper_seconds")
    if any(type(value) not in (int, float) or not 0 < value < inf for value in bounds):
        return {"mode": "fixed", "reason": "invalid_observation"}
    if bounds[1] >= bounds[0]:
        return {"mode": "fixed", "reason": "uncertain_gain"}
    return {"mode": "ready", "reason": "predictive_gain"}


def dispatch(jobs, run_job, *, parallelism, mode, halted, on_halted):
    """Dispatch normal workers and return rows in frozen-plan order.

    on_halted must only read completed evidence or produce an undispatched row.
    A running worker remains responsible for its own phase-level halt checks.
    """
    if mode not in {"fixed", "ready"}:
        raise ValueError(f"Unknown swarm schedule: {mode}")

    def run_or_readback(key, job):
        action = on_halted if halted.is_set() else run_job
        return action(key, job)

    assignments = iter(jobs.items())
    rows = {}
    with ThreadPoolExecutor(max_workers=parallelism) as pool:
        if mode == "fixed":
            for batch in iter(lambda: list(islice(assignments, parallelism)), []):
                if halted.is_set():
                    rows.update((key, on_halted(key, job)) for key, job in batch)
                    break
                pending = [(key, pool.submit(run_or_readback, key, job)) for key, job in batch]
                rows.update((key, task.result()) for key, task in pending)
        else:
            pending = {}
            while not halted.is_set():
                for key, job in islice(assignments, parallelism - len(pending)):
                    pending[pool.submit(run_or_readback, key, job)] = key
                if not pending:
                    break
                done, _ = wait(pending, return_when=FIRST_COMPLETED)
                for task in done:
                    rows[pending.pop(task)] = task.result()
            rows.update((key, task.result()) for task, key in pending.items())

    rows.update((key, on_halted(key, job)) for key, job in assignments)
    return [rows[key] for key in jobs]
