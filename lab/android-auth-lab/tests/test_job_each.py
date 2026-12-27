"""job_each.run_one: PASS needs a clean job, stray processes killed included (R5-6-02)."""
import contextlib
import io
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import job_each  # noqa: E402


class FakeClient:
    def __init__(self, job):
        self.job = job

    def submit(self, harness, prompt, timeout=0, files=None):
        self.numbers = files["numbers.txt"].decode().split()
        return "j1"

    def wait(self, job_id, limit=0, poll=0):
        return self.job


class JobEachStrayTest(unittest.TestCase):
    def run_with(self, **extra):
        client = FakeClient(dict({"state": "exited", "exit": 0, "timed_out": False}, **extra))
        original = job_each.product_of
        job_each.product_of = lambda c, j: str(int(c.numbers[0]) * int(c.numbers[1]))
        try:
            return job_each.run_one(client, "stub")
        finally:
            job_each.product_of = original

    def test_pass_needs_stray_processes_killed_to_be_zero(self):
        self.assertEqual(self.run_with(stray_processes_killed=0)["result"], "PASS")
        self.assertEqual(self.run_with(stray_processes_killed=2)["result"], "FAIL")
        self.assertEqual(self.run_with()["result"], "FAIL", "a missing count is not clean")


class JobEachPausedTest(unittest.TestCase):
    """Owner decision D65: OMP is paused, so the default run is five harnesses and naming OMP is a clear error."""

    def test_the_default_list_has_five_harnesses_and_no_omp(self):
        self.assertEqual(job_each.HARNESSES, ["codex", "claude", "agy", "pi", "vibe"])
        self.assertEqual(job_each.PAUSED_HARNESSES, {"omp"})

    def test_naming_omp_is_refused_before_anything_is_submitted(self):
        with mock.patch.object(sys, "argv", ["job_each.py", "--harness", "omp", "--output", "x.jsonl"]), \
             mock.patch.object(job_each, "JobClient") as client, contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit) as stopped:
                job_each.main()
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("OMP is paused", err.getvalue())
        client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
