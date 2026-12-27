"""Exercise scheduler admission and dispatch with controlled workers."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
import unittest
from unittest.mock import patch

from scripts import swarm_schedule


def fixture_jobs():
    return {
        key: {"track": "test", "owner": "researcher", "objective": f"Evaluate {key}",
              "writes": [f"src/{key}"], "effects": [key], "resources": []}
        for key in ("a", "b", "c", "d")
    }


class ScheduleSelectionTests(unittest.TestCase):
    def setUp(self):
        self.jobs = fixture_jobs()
        self.digest = swarm_schedule.schedule_frame_sha256(self.jobs)
        self.observation = {"plan_sha256": self.digest, "fixed_lower_seconds": 130,
                            "ready_upper_seconds": 100}

    def select(self, **settings):
        options = {"requested": "ready", "parallelism": 2, "review_slots": 2,
                   "plan_sha256": self.digest, "observation": self.observation}
        return swarm_schedule.select(self.jobs, **(options | settings))

    def test_admits_only_explicit_exact_predictive_gain(self):
        self.assertEqual(self.select(), {"mode": "ready", "reason": "predictive_gain"})
        self.assertEqual(self.select(requested="fixed")["reason"], "fixed_requested")
        reverse = dict(reversed(self.jobs.items()))
        self.assertEqual(swarm_schedule.schedule_frame_sha256(reverse), self.digest)
        self.jobs["a"]["objective"] = "Changed objective under the same job name"
        self.assertEqual(self.select()["reason"], "stale_observation")

    def test_falls_back_for_fewer_reviewer_slots_or_jobs(self):
        self.assertEqual(self.select(review_slots=1)["reason"], "insufficient_review_capacity")
        self.assertEqual(self.select(parallelism=3)["reason"], "insufficient_review_capacity")
        del self.jobs["c"], self.jobs["d"]
        self.assertEqual(self.select()["reason"], "single_batch")

    def test_falls_back_for_invalid_or_uncertain_assessments(self):
        self.assertEqual(self.select(observation=None)["reason"], "missing_observation")
        self.assertEqual(self.select(observation=self.observation | {"plan_sha256": "stale"})["reason"],
                         "stale_observation")
        for invalid in (None, False, 0, -1.0, "10", float("nan"), float("inf")):
            with self.subTest(invalid=invalid):
                observation = self.observation | {"ready_upper_seconds": invalid}
                self.assertEqual(self.select(observation=observation)["reason"], "invalid_observation")
        uncertain = self.observation | {"fixed_lower_seconds": 100}
        self.assertEqual(self.select(observation=uncertain)["reason"], "uncertain_gain")

    def test_falls_back_for_overlap_or_undeclared_writer_effects(self):
        for writes, effects, reason in (
            (["src/B/child"], ["a"], "overlapping_scope"),
            (["src/a"], ["b"], "overlapping_scope"),
            (["src/a"], [], "unresolved_effect_scope"),
        ):
            with self.subTest(reason=reason, writes=writes):
                self.jobs["a"].update(writes=writes, effects=effects)
                digest = swarm_schedule.schedule_frame_sha256(self.jobs)
                observed = self.observation | {"plan_sha256": digest}
                self.assertEqual({"mode": "fixed", "reason": reason},
                                 self.select(plan_sha256=digest, observation=observed))


class ScheduleDispatchTests(unittest.TestCase):
    def test_ready_refills_active_slice_and_retains_result_order(self):
        jobs = fixture_jobs()
        a_started, c_started, release_a = Event(), Event(), Event()
        halted = Event()
        lock = Lock()
        active = set()
        max_active = []

        def run(key, _):
            with lock:
                active.add(key)
                max_active.append(len(active))
            try:
                if key == "a":
                    a_started.set()
                    self.assertTrue(release_a.wait(5), "straggler release was never received")
                elif key == "b":
                    self.assertTrue(a_started.wait(5), "straggler did not enter the first slice")
                elif key == "c":
                    with lock:
                        self.assertIn("a", active)
                    c_started.set()
                return {"id": key, "status": "positive", "receipt": f"fixture {key}"}
            finally:
                with lock:
                    active.remove(key)

        with ThreadPoolExecutor(max_workers=1) as driver:
            outcome = driver.submit(swarm_schedule.dispatch, jobs, run, parallelism=2,
                                    mode="ready", halted=halted, on_halted=run)
            try:
                self.assertTrue(c_started.wait(5), "the idle lane did not dispatch the next job")
            finally:
                release_a.set()
            ready = outcome.result(5)
        expected = [{"id": key, "status": "positive", "receipt": f"fixture {key}"} for key in jobs]
        self.assertEqual(ready, expected)
        self.assertEqual(max(max_active), 2)

        def same_acceptance(key, _):
            return {"id": key, "status": "positive", "receipt": f"fixture {key}"}

        fixed = swarm_schedule.dispatch(jobs, same_acceptance, parallelism=2, mode="fixed",
                                        halted=halted, on_halted=same_acceptance)
        self.assertEqual(fixed, ready)

    def test_fixed_keeps_slice_order(self):
        events = []

        class Future:
            def __init__(self, key):
                self.key = key

            def result(self):
                events.append(("collect", self.key))
                return self.key

        with patch.object(swarm_schedule, "ThreadPoolExecutor") as executor:
            pool = executor.return_value.__enter__.return_value

            def submit(_, key, job):
                events.append(("submit", key))
                return Future(key)

            pool.submit.side_effect = submit
            rows = swarm_schedule.dispatch(fixture_jobs(), None, parallelism=2, mode="fixed",
                                           halted=Event(), on_halted=None)
        self.assertEqual(rows, ["a", "b", "c", "d"])
        self.assertEqual(events, [
            ("submit", "a"), ("submit", "b"), ("collect", "a"), ("collect", "b"),
            ("submit", "c"), ("submit", "d"), ("collect", "c"), ("collect", "d"),
        ])

    def test_halt_preserves_inflight_outcome_and_blocks_pending(self):
        for mode in ("fixed", "ready"):
            with self.subTest(mode=mode):
                b_started, halted = Event(), Event()
                readback = []

                def run(key, _):
                    if key == "a":
                        self.assertTrue(b_started.wait(5), "second worker never started")
                        halted.set()
                        return (key, "halted")
                    if key == "b":
                        b_started.set()
                        self.assertTrue(halted.wait(5), "the first worker did not halt")
                        return (key, "prior evidence retained")
                    self.fail(f"New worker launched after a policy halt: {key}")

                def on_halted(key, _):
                    readback.append(key)
                    return (key, "blocked")

                rows = swarm_schedule.dispatch(fixture_jobs(), run, parallelism=2, mode=mode,
                                               halted=halted, on_halted=on_halted)
                self.assertEqual(rows, [("a", "halted"), ("b", "prior evidence retained"),
                                        ("c", "blocked"), ("d", "blocked")])
                self.assertEqual(readback, ["c", "d"])

    def test_preexisting_halt_reads_back_every_job_without_dispatch(self):
        halted = Event()
        halted.set()

        def readback(key, _):
            return (key, "saved" if key == "a" else "blocked")

        for mode in ("fixed", "ready"):
            with self.subTest(mode=mode):
                rows = swarm_schedule.dispatch(fixture_jobs(), None, parallelism=2, mode=mode,
                                               halted=halted, on_halted=readback)
                self.assertEqual(rows, [("a", "saved"), ("b", "blocked"), ("c", "blocked"), ("d", "blocked")])

    def test_worker_failure_row_survives_and_remaining_jobs_run(self):
        def run(key, _):
            return {"id": key, "status": "failed" if key == "a" else "no_gain"}

        for mode in ("fixed", "ready"):
            with self.subTest(mode=mode):
                rows = swarm_schedule.dispatch(fixture_jobs(), run, parallelism=2, mode=mode,
                                               halted=Event(), on_halted=run)
                self.assertEqual([row["status"] for row in rows], ["failed", "no_gain", "no_gain", "no_gain"])


if __name__ == "__main__":
    unittest.main()
