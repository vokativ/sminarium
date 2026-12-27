"""acp_suite.py's command line and run loop around the tasks: repeatable --harness (one process, one results file per harness), the ledger rows
when each harness run ends (RUN_NOT_CLEAN after an interrupt or a failed clean-up), and the agentd probe before each task of a VM run. The client, the hooks and the tasks are fakes: no server, no device,
no VM, no quota. The tasks themselves are tested against the fake backends in test_acp_suite.py.

    python3 -m unittest discover -s lab/android-auth-lab/tests -p 'test_acp_suite_cli.py' -v
"""
import contextlib
import io
import json
import os
import re
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
for path in (LAB, LAB.parent / "client"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
import acp_suite  # noqa: E402
sys.path.insert(0, str(LAB.parents[1] / "scripts"))
import testplan  # noqa: E402

SHA = "ab" * 32
UTC = r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$"
URL = "http://127.0.0.1:8765"


class FakeClient:
    """Stands in for AcpClient in run_main: it knows two available harnesses and their versions, and counts how often it was made."""
    instances = []

    def __init__(self, url, token_file=None, client_id=None, prefix=""):
        self.url, self.prefix = url, prefix
        FakeClient.instances.append(self)

    def health(self):
        return {"harnesses": {"claude": "claude 2.1.0", "omp": "omp 18.16.0"}}

    def harnesses(self):
        return {"harnesses": [{"name": "claude", "available": True}, {"name": "omp", "available": True}], "backend": {"name": "fake"}}

    def made(self):  # the real client's ledger: these fakes make no session
        return []

    def unconfirmed(self):
        return 0


class CountingHooks(acp_suite.Hooks):
    def __init__(self):
        self.setups = 0

    def setup(self):
        self.setups += 1


def parse(*argv):
    return acp_suite.parse_args(["--backend", "app", "--output", "o.jsonl", *argv])


def refused(*argv):
    """The stderr text of a command line that parse_args refuses (exit status 2)."""
    err = io.StringIO()
    try:
        with mock.patch("sys.stderr", err):
            parse(*argv)
    except SystemExit as stop:
        assert stop.code == 2, stop.code
        return err.getvalue()
    raise AssertionError(f"parse_args accepted {argv}")


class ArgumentsTest(unittest.TestCase):
    def test_harness_is_repeatable_and_keeps_the_order(self):
        args = parse("--harness", "omp", "--harness", "claude")
        self.assertEqual((args.harnesses, args.harness, args.prompt_style), (["omp", "claude"], "omp", "real"))

    def test_one_harness_parses_as_before(self):
        args = parse("--harness", "omp")
        self.assertEqual((args.harnesses, args.harness), (["omp"], "omp"))

    def test_a_harness_is_required(self):
        self.assertIn("--harness", refused())

    def test_the_same_harness_twice_is_refused(self):
        self.assertIn("twice", refused("--harness", "claude", "--harness", "claude"))

    def test_fake_and_real_harnesses_are_not_mixed_but_two_fakes_are_fine(self):
        self.assertIn("cannot be mixed", refused("--harness", "test-acp", "--harness", "omp"))
        self.assertIn("only for the test-acp*", refused("--harness", "test-acp", "--harness", "omp", "--prompt-style", "fake"))
        args = parse("--harness", "test-acp", "--harness", "test-acp-resume")
        self.assertEqual((args.harnesses, args.prompt_style), (["test-acp", "test-acp-resume"], "fake"))

    def test_a_model_is_checked_against_every_harness(self):
        self.assertIn("--model", refused("--harness", "claude", "--harness", "omp", "--model", "haiku"))
        self.assertEqual(parse("--harness", "claude", "--model", "haiku").model, "haiku")


class OutputPathsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="acp-cli-paths-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.real = pathlib.Path(os.path.realpath(self.tmp))

    def test_one_harness_keeps_the_name_as_given(self):
        self.assertEqual(acp_suite.output_paths(str(self.tmp / "o.jsonl"), ["claude"]), {"claude": str(self.real / "o.jsonl")})

    def test_several_harnesses_get_the_harness_before_the_suffix(self):
        self.assertEqual(acp_suite.output_paths(str(self.tmp / "acp-app-2026-11-04.jsonl"), ["claude", "omp"]),
                         {"claude": str(self.real / "acp-app-2026-11-04-claude.jsonl"), "omp": str(self.real / "acp-app-2026-11-04-omp.jsonl")})

    def test_a_name_without_the_suffix_gets_one(self):
        self.assertEqual(acp_suite.output_paths(str(self.tmp / "o"), ["claude", "omp"]),
                         {"claude": str(self.real / "o-claude.jsonl"), "omp": str(self.real / "o-omp.jsonl")})

    def test_a_directory_that_does_not_exist_is_refused(self):
        with self.assertRaises(ValueError):
            acp_suite.output_paths(str(self.tmp / "missing" / "o.jsonl"), ["claude", "omp"])

    def test_reserve_all_makes_every_file_or_none(self):
        paths = acp_suite.output_paths(str(self.tmp / "o.jsonl"), ["claude", "omp"])
        pathlib.Path(paths["omp"]).write_text("old\n")
        with self.assertRaises(FileExistsError):
            acp_suite.reserve_all(paths)
        self.assertFalse(pathlib.Path(paths["claude"]).exists(), "the file made before the clash is removed again")
        self.assertEqual(pathlib.Path(paths["omp"]).read_text(), "old\n", "the old file is not touched")
        pathlib.Path(paths["omp"]).unlink()
        acp_suite.reserve_all(paths)
        self.assertTrue(all(pathlib.Path(p).exists() for p in paths.values()))


class ProbeTest(unittest.TestCase):
    def client(self, outcome, prefix=""):
        client = mock.Mock(url=URL, prefix=prefix)
        if isinstance(outcome, BaseException):
            client.call.side_effect = outcome
        else:
            client.call.return_value = outcome
        return client

    def test_what_the_probe_asks(self):
        client = self.client({"harnesses": {}}, prefix="/vm")
        self.assertIsNone(acp_suite.health_problem(client))
        client.call.assert_called_once_with("GET", "/vm/v1/health", timeout=10)

    def test_classification(self):
        cases = [({"ok": True}, None),
                 (acp_suite.ApiError(401, "unauthorized"), None),  # agentd answered: the forwarder works
                 (acp_suite.ApiError(503, "busy"), None),
                 (acp_suite.ApiError(None, f"cannot reach {URL}: [Errno 111] Connection refused"), f"cannot reach {URL}: [Errno 111] Connection refused"),
                 (acp_suite.ApiError(None, f"cannot reach {URL}: Remote end closed connection without response"),
                  f"cannot reach {URL}: Remote end closed connection without response"),
                 (TimeoutError("GET /v1/health: no reply by the deadline"), f"no answer from {URL} within 10 s")]
        for outcome, expected in cases:
            with self.subTest(outcome=repr(outcome)):
                self.assertEqual(acp_suite.health_problem(self.client(outcome)), expected)

    def test_one_retry_after_three_seconds_and_the_second_reason_counts(self):
        self.assertEqual((acp_suite.PREFLIGHT_RETRY_WAIT, acp_suite.PREFLIGHT_TIMEOUT), (3, 10))
        for answers, expected, waits in (([None], None, []), (["first", None], None, [3]), (["first", "second"], "second", [3])):
            with self.subTest(answers=answers):
                probe = mock.Mock(side_effect=answers)
                with mock.patch.object(acp_suite.time, "sleep") as sleep:
                    self.assertEqual(acp_suite.forwarder_problem(probe), expected)
                self.assertEqual([call.args[0] for call in sleep.call_args_list], waits)
                self.assertEqual(probe.call_count, len(answers))


class RunMainCase(unittest.TestCase):
    """acp_suite.main with a fake client and fake tasks (each task writes one row through Run.row, as the real ones do)."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="acp-cli-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.executed, self.results, self.hooks = [], {}, CountingHooks()
        FakeClient.instances = []

        def execute(run, name):
            self.executed.append((run.harness, name))
            return run.row(name, self.results.get((run.harness, name), "PASS"), {}, run.now())

        self.cleanup = mock.Mock()
        for patcher in (mock.patch.object(acp_suite, "AcpClient", FakeClient), mock.patch.object(acp_suite.Run, "execute", execute),
                        mock.patch.object(acp_suite.Run, "cleanup", self.cleanup),
                        mock.patch.object(acp_suite.runner_common, "install_termination_handlers"),
                        mock.patch.object(acp_suite, "PREFLIGHT_RETRY_WAIT", 0),
                        mock.patch.dict(os.environ, {"INSTALLED_APK_SHA256": SHA, "PBA_LEDGER": "off"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_cli(self, harnesses=("claude",), backend="app", env=None):
        """(exit code, stderr). Two tasks, so a run that passes is incomplete (exit 3), never green."""
        argv = ["--backend", backend, *[a for h in harnesses for a in ("--harness", h)], "--output", str(self.tmp / "out.jsonl"),
                "--task", "create_file", "--task", "memory"]
        err = io.StringIO()
        with mock.patch.dict(os.environ, env or {}), mock.patch("sys.stderr", err):
            code = acp_suite.main(argv, hooks=self.hooks, log=lambda line: None)
        return code, err.getvalue()

    def rows(self, name):
        return [json.loads(line) for line in (self.tmp / name).read_text().splitlines()]

    def ledger(self, env=None):
        path = self.tmp / "ledger.jsonl"
        return path, {"PBA_LEDGER": str(path), **(env or {})}

    # -- several harnesses in one process --------------------------------------------------------------------------------------

    def test_one_harness_writes_the_file_it_was_given(self):
        code, _ = self.run_cli()
        self.assertEqual(code, 3)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["out.jsonl"])
        self.assertEqual([(r["harness"], r["task"]) for r in self.rows("out.jsonl")], [("claude", "create_file"), ("claude", "memory")])

    def test_several_harnesses_run_in_order_in_one_process_with_one_file_each(self):
        code, _ = self.run_cli(("claude", "omp"))
        self.assertEqual(code, 3)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["out-claude.jsonl", "out-omp.jsonl"])
        for harness in ("claude", "omp"):
            self.assertEqual([(r["harness"], r["task"]) for r in self.rows(f"out-{harness}.jsonl")], [(harness, "create_file"), (harness, "memory")])
        self.assertEqual(self.executed, [("claude", "create_file"), ("claude", "memory"), ("omp", "create_file"), ("omp", "memory")])
        self.assertEqual(self.hooks.setups, 1, "wake and adb forward once")
        self.assertEqual(len(FakeClient.instances), 1, "one client")
        self.assertEqual(self.cleanup.call_count, 2, "each harness's own session is cleaned up")

    def test_a_failing_harness_does_not_stop_the_next_and_the_exit_code_is_the_worst(self):
        self.results = {("claude", "create_file"): "FAIL"}
        code, err = self.run_cli(("claude", "omp"))
        self.assertEqual(code, 1)
        self.assertIn("[claude] not green", err)
        self.assertEqual([r["result"] for r in self.rows("out-omp.jsonl")], ["PASS", "PASS"])

    def test_an_existing_file_refuses_the_whole_run_before_anything_runs(self):
        (self.tmp / "out-omp.jsonl").write_text("old\n")
        code, err = self.run_cli(("claude", "omp"))
        self.assertEqual(code, 2)
        self.assertIn("out-omp.jsonl", err)
        self.assertEqual((self.executed, self.hooks.setups), ([], 0))
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["out-omp.jsonl"])

    # -- the ledger ------------------------------------------------------------------------------------------------------------

    def test_every_row_goes_to_the_ledger_with_the_apk_sha_on_the_app(self):
        path, env = self.ledger()
        code, _ = self.run_cli(("claude", "omp"), env=env)
        entries = acp_suite.results_ledger.read(path)
        files = [(self.tmp / f"out-{h}.jsonl") for h in ("claude", "omp")]
        rows = [row for f in files for row in self.rows(f.name)]
        self.assertEqual(code, 3)
        self.assertEqual(len(entries), 4)
        for entry, row in zip(entries, rows):
            self.assertRegex(row["utc"], UTC)
            self.assertEqual((entry["backend"], entry["runner"], entry["harness"], entry["task"], entry["result"], entry["seconds"], entry["utc"]),
                             ("app", "acp_suite", row["harness"], row["task"], "PASS", row["seconds"], row["utc"]))
            self.assertEqual(entry["build"], {"apk_sha256": SHA})
        self.assertEqual([entry["file"] for entry in entries], [str(os.path.realpath(f)) for f in files for _ in range(2)])

    def test_the_vm_ledger_row_carries_the_harness_version(self):
        path, env = self.ledger()
        with mock.patch.object(acp_suite, "health_problem", return_value=None):
            code, _ = self.run_cli(backend="vm", env=env)
        self.assertEqual(code, 3)
        self.assertEqual([(e["backend"], e["task"], e["build"]) for e in acp_suite.results_ledger.read(path)],
                         [("vm", "create_file", {"harness_version": "claude 2.1.0"}), ("vm", "memory", {"harness_version": "claude 2.1.0"})])

    def test_ledger_off_writes_nothing(self):
        default = self.tmp / "default-ledger.jsonl"
        with mock.patch.object(acp_suite.results_ledger, "DEFAULT", default):
            code, _ = self.run_cli(env={"PBA_LEDGER": "off"})
        self.assertEqual(code, 3)
        self.assertFalse(default.exists())
        self.assertTrue(all("utc" in row for row in self.rows("out.jsonl")))

    def test_a_ledger_error_is_a_warning_and_never_changes_the_exit_code(self):
        (self.tmp / "file").write_text("x")
        code, err = self.run_cli(env={"PBA_LEDGER": str(self.tmp / "file" / "ledger.jsonl")})  # its parent is a file: the append fails
        self.assertEqual(code, 3)
        self.assertIn("warning: ledger:", err)
        self.assertEqual(len(self.rows("out.jsonl")), 2)

    # -- the ledger rows of a run are written when the run is over, and only a clean run keeps its results --------------------------

    def ledgered(self, harnesses=("claude",), execute=None, cleanup=None):
        """(exit code, ledger rows) of a run with PBA_LEDGER pointing at a temporary file and the git state of the checkout fixed to a clean
        commit `abc`. `execute(run, name)` and `cleanup(run)` replace the setUp fakes when given."""
        path, env = self.ledger()
        patches = [mock.patch.dict(acp_suite.results_ledger._STATE, {acp_suite.results_ledger.REPO: ("abc", False)})]
        if execute:
            patches.append(mock.patch.object(acp_suite.Run, "execute", execute))
        if cleanup:
            patches.append(mock.patch.object(acp_suite.Run, "cleanup", cleanup))
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            code, _ = self.run_cli(harnesses, env=env)
        return code, acp_suite.results_ledger.read(path)

    def owed(self, rows, task="create_file"):
        entry = {"layer": "L2", "backend": "app", "runner": "acp_suite", "harness": "claude", "task": task, "cmd": "x", "why": "y"}
        return testplan.owed({"device": [entry]}, rows, "abc", None, True)

    def test_a_clean_run_writes_its_task_rows_with_their_own_results_and_one_run_id(self):
        seen = []

        def execute(run, name):
            seen.append(len(acp_suite.results_ledger.read(self.tmp / "ledger.jsonl")))
            return run.row(name, "PASS", {}, run.now())
        code, entries = self.ledgered(("claude", "omp"), execute=execute)
        self.assertEqual(code, 3)
        self.assertEqual(seen, [0, 0, 2, 2], "a harness's rows reach the ledger when its run is finalized, not task by task")
        self.assertEqual([(e["harness"], e["task"], e["result"], e["run_verdict"]) for e in entries],
                         [("claude", "create_file", "PASS", "clean"), ("claude", "memory", "PASS", "clean"),
                          ("omp", "create_file", "PASS", "clean"), ("omp", "memory", "PASS", "clean")])
        ids = [e["run_id"] for e in entries]
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]{32}", i) for i in ids))
        self.assertEqual((ids[0] == ids[1], ids[2] == ids[3], ids[0] == ids[2]), (True, True, False), "one run_id per harness run")
        self.assertTrue(all("detail" not in e and "own_result" not in e for e in entries))
        self.assertEqual(self.owed(entries), [], "a clean run's PASS settles the entry")

    def test_a_clean_run_with_a_passing_cleanup_row_keeps_its_results(self):
        code, entries = self.ledgered(cleanup=lambda run: run.row("cleanup", "PASS", {"deleted": True}, run.now()))
        self.assertEqual([(e["task"], e["result"]) for e in entries], [("create_file", "PASS"), ("memory", "PASS"), ("cleanup", "PASS")])
        self.assertEqual(self.owed(entries), [])

    def test_a_failing_cleanup_makes_every_row_of_that_run_run_not_clean(self):
        for task, result in (("cleanup", "FAIL"), ("cleanup", "ERROR"), ("cleanup", "UNVERIFIED"), ("cleanup_fork", "ERROR")):
            with self.subTest(task=task, result=result):
                for stale in ("ledger.jsonl", "out.jsonl"):
                    (self.tmp / stale).unlink(missing_ok=True)
                code, entries = self.ledgered(cleanup=lambda run, task=task, result=result: run.row(task, result, {"error": "x"}, run.now()))
                self.assertEqual(code, 1 if result in ("FAIL", "ERROR") else 3)
                self.assertEqual([(e["task"], e["result"]) for e in entries],
                                 [("create_file", "RUN_NOT_CLEAN"), ("memory", "RUN_NOT_CLEAN"), (task, "RUN_NOT_CLEAN")])
                for entry in entries:
                    self.assertEqual((entry["run_verdict"], entry["detail"]), ("not_clean", f"{task}: {result}"))
                self.assertEqual([e["own_result"] for e in entries], ["PASS", "PASS", result])
                self.assertEqual(len(self.owed(entries)), 1, "the PASS of a task of an unclean run settles nothing")
                self.assertEqual([r["result"] for r in self.rows("out.jsonl")], ["PASS", "PASS", result], "the results file is unchanged")

    def test_only_the_harness_run_whose_cleanup_failed_is_not_clean(self):
        def cleanup(run):
            if run.harness == "claude":
                run.row("cleanup", "FAIL", {"deleted": False}, run.now())
        code, entries = self.ledgered(("claude", "omp"), cleanup=cleanup)
        self.assertEqual([(e["harness"], e["task"], e["result"]) for e in entries],
                         [("claude", "create_file", "RUN_NOT_CLEAN"), ("claude", "memory", "RUN_NOT_CLEAN"), ("claude", "cleanup", "RUN_NOT_CLEAN"),
                          ("omp", "create_file", "PASS"), ("omp", "memory", "PASS")])

    def test_a_cleanup_that_raises_makes_the_run_not_clean_and_exits_1(self):
        def cleanup(run):
            raise RuntimeError("boom")
        code, entries = self.ledgered(cleanup=cleanup)
        self.assertEqual(code, 1)
        self.assertEqual([e["result"] for e in entries], [acp_suite.RUN_NOT_CLEAN] * 3)
        self.assertEqual(entries[0]["detail"], "clean-up raised: RuntimeError: boom")
        self.assertEqual([(r["task"], r["result"]) for r in self.rows("out.jsonl")][-1], ("cleanup", "ERROR"))
        self.assertEqual(self.rows("out.jsonl")[-1]["detail"], {"error": "RuntimeError: boom"})

    def test_a_raising_cleanup_fails_a_run_whose_tasks_all_passed(self):
        def cleanup(run):
            raise RuntimeError("boom")
        with mock.patch.object(acp_suite, "exit_code", return_value=(0, [])):  # the whole suite ran green
            code, _ = self.ledgered(cleanup=cleanup)
        self.assertEqual(code, 1)

    def test_an_interrupt_beats_a_cleanup_error(self):
        def execute(run, name):
            raise KeyboardInterrupt

        def cleanup(run):
            raise RuntimeError("boom")
        code, _ = self.ledgered(execute=execute, cleanup=cleanup)
        self.assertEqual(code, 130)

    def test_an_interrupt_still_flushes_the_rows_as_run_not_clean(self):
        def execute(run, name):
            run.row(name, "PASS", {}, run.now())
            if name == "memory":
                raise KeyboardInterrupt
        code, entries = self.ledgered(("claude", "omp"), execute=execute)
        self.assertEqual(code, 130)
        self.assertEqual([(e["harness"], e["task"], e["result"], e["run_verdict"], e["detail"], e["own_result"]) for e in entries],
                         [("claude", "create_file", "RUN_NOT_CLEAN", "not_clean", "interrupted", "PASS"),
                          ("claude", "memory", "RUN_NOT_CLEAN", "not_clean", "interrupted", "PASS")], "omp did not run after the interrupt")
        self.assertEqual(self.cleanup.call_count, 1, "the run still cleaned up")
        self.assertEqual(len(self.owed(entries)), 1)

    def test_an_interrupt_during_the_cleanup_is_not_clean_either(self):
        def cleanup(run):
            raise KeyboardInterrupt
        code, entries = self.ledgered(cleanup=cleanup)
        self.assertEqual(code, 130)
        self.assertEqual([(e["result"], e["detail"]) for e in entries], [(acp_suite.RUN_NOT_CLEAN, "interrupted")] * 2)

    def test_an_unexpected_exception_flushes_the_rows_as_run_not_clean_and_propagates(self):
        def execute(run, name):
            run.row(name, "PASS", {}, run.now())
            raise RuntimeError("crash")
        path, env = self.ledger()
        with mock.patch.dict(acp_suite.results_ledger._STATE, {acp_suite.results_ledger.REPO: ("abc", False)}), \
                mock.patch.object(acp_suite.Run, "execute", execute):
            with self.assertRaises(RuntimeError):
                self.run_cli(env=env)
        entries = acp_suite.results_ledger.read(path)
        self.assertEqual([(e["task"], e["result"]) for e in entries], [("create_file", acp_suite.RUN_NOT_CLEAN)])
        self.assertEqual(entries[0]["detail"], "aborted by RuntimeError: crash")

    def test_a_preflight_stop_makes_the_run_not_clean(self):
        unavailable = {"harnesses": [{"name": "claude", "available": False, "reason": "no"}], "backend": {}}
        with mock.patch.object(FakeClient, "harnesses", return_value=unavailable):
            code, entries = self.ledgered()
        self.assertEqual(code, 1)
        self.assertEqual([(e["task"], e["result"]) for e in entries], [("preflight", acp_suite.RUN_NOT_CLEAN)])

    # -- the agentd probe before each task of a VM run --------------------------------------------------------------------------

    def test_the_app_backend_is_not_probed(self):
        with mock.patch.object(acp_suite, "health_problem") as probe:
            code, _ = self.run_cli()
        self.assertEqual(code, 3)
        probe.assert_not_called()

    def test_the_vm_backend_is_probed_before_each_task(self):
        with mock.patch.object(acp_suite, "health_problem", return_value=None) as probe:
            code, _ = self.run_cli(("claude", "omp"), backend="vm")
        self.assertEqual((code, probe.call_count, len(self.executed)), (3, 4, 4))

    def test_a_drop_that_comes_back_on_the_retry_does_not_stop_the_run(self):
        with mock.patch.object(acp_suite, "health_problem", side_effect=[None, "blip", None]) as probe:
            code, _ = self.run_cli(backend="vm")
        self.assertEqual((code, probe.call_count, len(self.executed)), (3, 3, 2))
        self.assertEqual([r["task"] for r in self.rows("out.jsonl")], ["create_file", "memory"], "no preflight row")

    def test_a_dead_forwarder_writes_an_error_row_stops_the_run_and_skips_the_rest(self):
        path, env = self.ledger()
        down = f"no answer from {URL} within 10 s"
        with mock.patch.object(acp_suite, "health_problem", side_effect=[None, down, down]) as probe:
            code, err = self.run_cli(("claude", "omp"), backend="vm", env=env)
        self.assertEqual(code, 1)
        self.assertEqual(probe.call_count, 3, "one try and one retry for the task that found the drop, none after")
        self.assertEqual(self.executed, [("claude", "create_file")], "nothing ran after the probe failed")
        rows = self.rows("out-claude.jsonl")
        self.assertEqual([(r["task"], r["result"]) for r in rows], [("create_file", "PASS"), ("preflight", "ERROR")])
        self.assertEqual(rows[1]["detail"]["error"], f"forwarder: {down}")
        self.assertEqual(rows[1]["detail"]["before_task"], "memory")
        self.assertRegex(rows[1]["utc"], UTC)
        self.cleanup.assert_not_called()
        self.assertIn("stopping: agentd on", err)
        self.assertIn("not run: omp", err)
        self.assertEqual((self.tmp / "out-omp.jsonl").read_text(), "", "the file of the harness that did not run stays empty")
        self.assertEqual([(e["backend"], e["harness"], e["task"], e["result"]) for e in acp_suite.results_ledger.read(path)],
                         [("vm", "claude", "create_file", acp_suite.RUN_NOT_CLEAN), ("vm", "claude", "preflight", acp_suite.RUN_NOT_CLEAN)],
                         "the session was left on the backend: the run is not clean, so the task PASS settles nothing")
        self.assertIn("forwarder was down", acp_suite.results_ledger.read(path)[0]["detail"])


if __name__ == "__main__":
    unittest.main()
