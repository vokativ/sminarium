"""Tests for scripts/wscheck: summary parsing, shard expansion, scheduling order, ownership markers, orphan preflight, process-group and marker containment, fail-closed accounting, the full-run lock (WSCHECK_LOCK_WAIT validation, WSCHECK_LOCK_FD handoff).

Run: python3 -m unittest discover -s scripts/tests -p test_wscheck.py
"""

import ast
import contextlib
import errno
import fcntl
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import secrets
import signal
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

WSCHECK_PATH = pathlib.Path(__file__).resolve().parents[1] / "wscheck"


def load_wscheck():
    loader = importlib.machinery.SourceFileLoader("wscheck", str(WSCHECK_PATH))
    spec = importlib.util.spec_from_loader("wscheck", loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules["wscheck"] = module
    spec.loader.exec_module(module)
    return module


ws = load_wscheck()

SCOPES = ws.scopes_available()
needs_scopes = unittest.skipUnless(SCOPES, "systemd-run --user --scope is not available here")

_MODULE_ENV = None
_MODULE_TMP = None


def setUpModule():
    """Every test gets its own lock path and no inherited lock fd, so this file passes as a target of an outer full run that holds the real lock."""
    global _MODULE_ENV, _MODULE_TMP
    _MODULE_TMP = tempfile.mkdtemp(prefix="wscheck-test-module-")
    _MODULE_ENV = mock.patch.dict(os.environ, {"WSCHECK_LOCK": os.path.join(_MODULE_TMP, "module.lock")})
    _MODULE_ENV.start()
    os.environ.pop("WSCHECK_LOCK_FD", None)


def tearDownModule():
    _MODULE_ENV.stop()
    shutil.rmtree(_MODULE_TMP, ignore_errors=True)

BIG_TEST_FILE = '''\
import unittest


class AlphaTest(unittest.TestCase):
    def test_a(self):
        pass

    def test_b(self):
        pass


class AlphaTestExtra(unittest.TestCase):
    def test_extra(self):
        pass


class BetaTest(unittest.TestCase):
    def test_c(self):
        pass


class GammaTest(unittest.TestCase):
    def test_d(self):
        self.skipTest("skipped on purpose")

    def test_e(self):
        pass
'''

FAILING_TEST_FILE = '''\
import unittest


class BrokenTest(unittest.TestCase):
    def test_fails(self):
        self.fail("on purpose")

    def test_passes(self):
        pass
'''


def wait_until(predicate, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


class ParseSummaryTest(unittest.TestCase):
    def test_ok(self):
        text = "..\n" + "-" * 70 + "\nRan 2 tests in 0.001s\n\nOK\n"
        self.assertEqual(ws.parse_summary(text), {"ran": 2, "seconds": 0.001, "ok": True, "failures": 0, "errors": 0, "skipped": 0})

    def test_ok_with_skips(self):
        summary = ws.parse_summary("Ran 1 test in 2.5s\n\nOK (skipped=1)\n")
        self.assertEqual((summary["ran"], summary["ok"], summary["skipped"]), (1, True, 1))

    def test_failed_with_failures_errors_skips(self):
        summary = ws.parse_summary("Ran 226 tests in 1388.759s\n\nFAILED (failures=3, errors=2, skipped=7)\n")
        self.assertEqual(summary, {"ran": 226, "seconds": 1388.759, "ok": False, "failures": 3, "errors": 2, "skipped": 7})

    def test_failed_errors_only(self):
        summary = ws.parse_summary("Ran 5 tests in 0.1s\n\nFAILED (errors=1)\n")
        self.assertEqual((summary["ok"], summary["failures"], summary["errors"], summary["skipped"]), (False, 0, 1, 0))

    def test_ok_with_expected_failures(self):
        summary = ws.parse_summary("Ran 4 tests in 0.1s\n\nOK (skipped=1, expected failures=2, unexpected successes=1)\n")
        self.assertEqual((summary["ok"], summary["skipped"]), (True, 1))

    def test_no_tests_ran(self):
        summary = ws.parse_summary("Ran 0 tests in 0.000s\n\nNO TESTS RAN\n")
        self.assertEqual((summary["ran"], summary["ok"]), (0, False))

    def test_no_summary(self):
        self.assertIsNone(ws.parse_summary("Traceback (most recent call last):\nImportError: nope\n"))
        self.assertIsNone(ws.parse_summary(""))

    def test_nested_run_does_not_shadow_the_real_summary(self):
        text = "Ran 9 tests in 1.0s\nthis line is test output, not a verdict\n...\nRan 3 tests in 2.0s\n\nFAILED (failures=1)\n"
        summary = ws.parse_summary(text)
        self.assertEqual((summary["ran"], summary["failures"]), (3, 1))


class ShardExpansionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = pathlib.Path(self.tmp.name)
        tests = self.repo / "x" / "tests"
        tests.mkdir(parents=True)
        (tests / "test_big.py").write_text(BIG_TEST_FILE)
        (tests / "test_small.py").write_text("import unittest\n\n\nclass SmallTest(unittest.TestCase):\n    def test_s(self):\n        pass\n")
        (tests / "test_fail.py").write_text(FAILING_TEST_FILE)
        (tests / "helper.py").write_text("")
        self.shards = {"x/tests/test_big.py": ["AlphaTest", "BetaTest"]}
        self.mapping = {"shards": self.shards, "serial": []}
        self.env = ws.child_env()

    def runner(self, **kwargs):
        logdir = self.repo / "logs"
        logdir.mkdir(exist_ok=True)
        return ws.Runner(self.env, logdir, repo=self.repo, **kwargs)

    def test_unsharded_file_is_one_target(self):
        (target,) = ws.expand_file("x/tests/test_small.py", self.shards)
        self.assertEqual(target.name, "x/tests/test_small.py")
        self.assertEqual(target.argv[1:], ["-m", "unittest", "discover", "-s", "x/tests", "-p", "test_small.py"])

    def test_sharded_file_is_one_target_per_class_plus_a_remainder(self):
        targets = ws.expand_file("x/tests/test_big.py", self.shards)
        self.assertEqual([t.name for t in targets], ["x/tests/test_big.py::AlphaTest", "x/tests/test_big.py::BetaTest", "x/tests/test_big.py::(rest)"])
        alpha, beta, rest = targets
        self.assertEqual(alpha.argv[-2:], ["-k", "*.AlphaTest.*"])
        self.assertEqual(beta.argv[-2:], ["-k", "*.BetaTest.*"])
        self.assertEqual(rest.argv[1], "-c")
        self.assertEqual(rest.argv[3:], ["x/tests", "test_big.py", "AlphaTest,BetaTest"])
        self.assertTrue(rest.allow_empty)
        self.assertFalse(alpha.allow_empty)
        self.assertTrue(all(t.file == "x/tests/test_big.py" for t in targets))

    def test_directory_expands_to_test_files_only(self):
        names = [t.name for t in ws.expand_spec("x/tests", self.mapping, self.repo)]
        self.assertEqual(names, ["x/tests/test_big.py::AlphaTest", "x/tests/test_big.py::BetaTest", "x/tests/test_big.py::(rest)",
                                 "x/tests/test_fail.py", "x/tests/test_small.py"])

    def test_explicit_class_target_runs_only_that_class(self):
        (target,) = ws.expand_spec("x/tests/test_big.py::GammaTest", self.mapping, self.repo)
        self.assertEqual(target.name, "x/tests/test_big.py::GammaTest")
        self.assertEqual(target.argv[-2:], ["-k", "*.GammaTest.*"])

    def test_file_with_shards_given_as_target_expands_to_the_shards(self):
        names = [t.name for t in ws.expand_spec("x/tests/test_big.py", self.mapping, self.repo)]
        self.assertEqual(len(names), 3)

    def test_unknown_targets_are_usage_errors(self):
        for spec in ("x/tests/test_missing.py", "x/nowhere", "x/tests/test_missing.py::A", "step:nope"):
            with self.assertRaises(ws.UsageError, msg=spec):
                ws.expand_spec(spec, self.mapping, self.repo)

    def test_duplicates_are_removed(self):
        targets = ws.resolve(["x/tests/test_small.py", "x/tests", "x/tests/test_small.py"], self.mapping, self.repo)
        names = [t.name for t in targets]
        self.assertEqual(len(names), len(set(names)))

    def test_shards_and_remainder_run_every_test_exactly_once(self):
        runner = self.runner()
        alpha, beta, rest = (runner.run_target(t) for t in ws.expand_file("x/tests/test_big.py", self.shards))
        for outcome in (alpha, beta, rest):
            self.assertEqual(outcome.result, "PASS", outcome.note)
        self.assertEqual(alpha.ran, 2)  # AlphaTestExtra is not matched by the class AlphaTest
        self.assertEqual(beta.ran, 1)
        self.assertEqual((rest.ran, rest.skipped), (3, 1))  # AlphaTestExtra (1) + GammaTest (2, one skipped)
        self.assertEqual(alpha.ran + beta.ran + rest.ran, 6)

    def test_remainder_that_runs_nothing_passes_but_an_empty_class_shard_fails(self):
        runner = self.runner()
        everything = ["AlphaTest", "AlphaTestExtra", "BetaTest", "GammaTest"]
        rest = runner.run_target(ws.remainder_target("x/tests/test_big.py", everything))
        self.assertEqual((rest.result, rest.ran), ("PASS", 0))
        stale = runner.run_target(ws.unit_target("x/tests/test_big.py", "NoSuchTest"))
        self.assertEqual(stale.result, "FAIL")

    def test_failing_target_keeps_its_log(self):
        runner = self.runner()
        outcome = runner.run_target(ws.unit_target("x/tests/test_fail.py"))
        self.assertEqual((outcome.result, outcome.ran, outcome.failures, outcome.errors), ("FAIL", 2, 1, 0))
        self.assertIn("on purpose", pathlib.Path(outcome.log).read_text())

    def test_passing_target_removes_its_log(self):
        runner = self.runner()
        target = ws.unit_target("x/tests/test_small.py")
        outcome = runner.run_target(target)
        self.assertEqual(outcome.result, "PASS")
        self.assertIsNone(outcome.log)
        self.assertFalse(runner.log_path(target).exists())

    def test_children_run_with_the_ledger_off_and_the_block_java(self):
        env = ws.child_env({"PATH": "/usr/bin"}, home="/home/someone")
        self.assertEqual(env["PBA_LEDGER"], "off")
        self.assertEqual(env["JAVA_HOME"], "/home/someone/.local/share/mise/installs/java/temurin-17")
        self.assertTrue(env["PATH"].startswith("/home/someone/.local/share/mise/installs/java/temurin-17/bin:"))


class OrderTest(unittest.TestCase):
    def test_longest_first_with_ledger_over_seed_and_shard_shares(self):
        shards = {"F": ["X", "Y"]}
        a = ws.Target("A", ["true"], "step")
        b = ws.Target("B", ["true"], "step")
        x = ws.Target("F::X", ["true"], "unit", file="F")
        rest = ws.Target("F::(rest)", ["true"], "unit", file="F")
        unknown = ws.Target("U", ["true"], "step")
        ordered = ws.order_targets([a, unknown, x, b, rest], known={"B": 50.0}, shards=shards, seed={"A": 10, "B": 1, "F": 90})
        self.assertEqual([t.name for t in ordered], ["B", "F::(rest)", "F::X", "A", "U"])
        self.assertEqual([t.est for t in ordered], [50.0, 30.0, 30.0, 10.0, ws.UNKNOWN_SECONDS])

    def test_shard_ledger_row_beats_the_file_share(self):
        x = ws.Target("F::X", ["true"], "unit", file="F")
        self.assertEqual(ws.estimate(x, {"F::X": 7.0, "F": 90.0}, {"F": ["X"]}, seed={}), 7.0)

    def test_last_known_seconds_takes_the_latest_passing_wscheck_row(self):
        rows = [
            {"backend": "ws", "runner": "wscheck", "task": "t", "result": "PASS", "seconds": 10},
            {"backend": "ws", "runner": "wscheck", "task": "t", "result": "FAIL", "seconds": 999},
            {"backend": "ws", "runner": "wscheck", "task": "t", "result": "PASS", "seconds": 12.5},
            {"backend": "app", "runner": "run_suite", "task": "t", "result": "PASS", "seconds": 1},
            {"backend": "ws", "runner": "wscheck", "task": "u", "result": "PASS", "seconds": None},
        ]
        self.assertEqual(ws.last_known_seconds(rows), {"t": 12.5})

    def test_seed_table_names_real_files(self):
        for name in ws.SEED_SECONDS:
            if name.startswith("step:"):
                self.assertIn(name[len("step:"):], ws.STEP_NAMES)
            else:
                self.assertTrue((ws.REPO / name).is_file(), name)

    def test_serial_matching(self):
        target = ws.Target("lab/client/tests/test_client.py::(rest)", ["true"], "unit", file="lab/client/tests/test_client.py")
        self.assertTrue(ws.is_serial(target, ["lab/client/tests/test_client.py"]))
        self.assertTrue(ws.is_serial(target, ["lab/client/tests"]))
        self.assertTrue(ws.is_serial(target, ["lab/client/tests/test_client.py::(rest)"]))
        self.assertFalse(ws.is_serial(target, ["lab/client/tests/test_cli.py", "lab/tests", "step:go-vet"]))


class MappingTest(unittest.TestCase):
    def test_missing_file_gives_empty_shards_and_serial(self):
        self.assertEqual(ws.load_mapping("/nonexistent/test_mapping.json"), {"shards": {}, "serial": []})

    def test_shards_and_serial_are_read_and_normalised(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "m.json"
            path.write_text(json.dumps({"rules": [], "shards": {"a/./b/test_x.py": ["C"]}, "serial": ["a//b/test_y.py", "step:go-vet", "a/b/test_z.py::D"]}))
            mapping = ws.load_mapping(path)
        self.assertEqual(mapping["shards"], {"a/b/test_x.py": ["C"]})
        self.assertEqual(mapping["serial"], ["a/b/test_y.py", "step:go-vet", "a/b/test_z.py::D"])

    def test_malformed_shards_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "m.json"
            path.write_text(json.dumps({"shards": {"a.py": "C"}}))
            with self.assertRaises(ws.UsageError):
                ws.load_mapping(path)

    def test_repo_mapping_loads_when_present(self):
        mapping = ws.load_mapping()
        for file, classes in mapping["shards"].items():
            self.assertTrue((ws.REPO / file).is_file(), file)
            self.assertTrue(classes)


class BlockTest(unittest.TestCase):
    def test_block_has_every_step_and_every_test_file_of_the_block_dirs(self):
        names = {t.name for t in ws.block_targets({"shards": {}, "serial": []})}
        for step in ws.STEP_NAMES:
            self.assertIn(f"step:{step}", names)
        for directory in ws.BLOCK_TEST_DIRS:
            for path in (ws.REPO / directory).glob("test_*.py"):
                self.assertIn(str(path.relative_to(ws.REPO)), names)

    def test_py_compile_step_is_one_process_over_tracked_python_files(self):
        target = ws.step_target("py-compile")
        self.assertEqual(target.argv[1], "-c")
        self.assertIn("scripts/tests/test_tablet.py", target.argv[3:])
        self.assertTrue(all(pathlib.Path(ws.REPO, f).exists() for f in target.argv[3:]))

    def test_py_compile_step_fails_on_source_that_parses_but_does_not_compile(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = pathlib.Path(tmp, "good.py")
            good.write_text("x = 1\n")
            for name, source in (("return_at_module_level.py", "return 1\n"), ("nonlocal_at_module_level.py", "nonlocal x\n"), ("plain_syntax_error.py", "def (:\n")):
                bad = pathlib.Path(tmp, name)
                bad.write_text(source)
                if name != "plain_syntax_error.py":
                    ast.parse(source)  # ast.parse accepts it, so only compile() can reject it
                run = subprocess.run([sys.executable, "-c", ws.PY_COMPILE_CODE, str(good), str(bad)], capture_output=True, text=True)
                self.assertEqual(run.returncode, 1, name)
                self.assertIn(str(bad), run.stderr)
                self.assertNotIn("good.py", run.stderr)
            self.assertEqual(subprocess.run([sys.executable, "-c", ws.PY_COMPILE_CODE, str(good)], capture_output=True).returncode, 0)
            self.assertEqual(sorted(os.listdir(tmp)), ["good.py", "nonlocal_at_module_level.py", "plain_syntax_error.py", "return_at_module_level.py"])  # no __pycache__

    def test_redactor_step_compiles_into_a_temp_dir_and_runs_both_checks(self):
        script = ws.step_target("redactor").argv[-1]
        self.assertIn("mktemp -d", script)
        self.assertIn("RedactorCheck", script)
        self.assertIn("RedactorFuzz", script)

    def test_list_prints_targets_and_runs_nothing(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"PBA_LEDGER": str(pathlib.Path(tmp) / "ledger.jsonl")}):
            with contextlib.redirect_stdout(out):
                status = ws.main(["--list", "--target", "scripts/tests/test_tablet.py", "--target", "step:go-vet"])
        self.assertEqual(status, 0)
        self.assertIn("scripts/tests/test_tablet.py", out.getvalue())
        self.assertIn("step:go-vet", out.getvalue())

    def test_unknown_target_exits_2(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(ws.main(["--target", "scripts/tests/test_nothing_here.py"]), 2)
        self.assertIn("unknown target", err.getvalue())


class FakeProc:
    """A directory shaped like /proc: <pid>/cmdline, <pid>/stat and <pid>/environ."""

    def __init__(self, root):
        self.root = pathlib.Path(root)

    def add(self, pid, ppid, cmdline, environ=None, start=1000, state="S"):
        directory = self.root / str(pid)
        directory.mkdir()
        (directory / "cmdline").write_bytes(b"\0".join(part.encode() for part in cmdline.split(" ")) + b"\0")
        fields = [state, str(ppid)] + ["0"] * 17 + [str(start)] + ["0"] * 5  # fields 3.. of /proc/<pid>/stat: state, ppid, ..., field 22 = start time
        (directory / "stat").write_text(f"{pid} (comm with ) paren) " + " ".join(fields) + "\n")
        (directory / "environ").write_bytes(b"".join(f"{key}={value}".encode() + b"\0" for key, value in (environ or {}).items()))


class OrphanTest(unittest.TestCase):
    LISTING = [
        (1, 0, "init"),
        (100, 1, "bash -c scripts/wscheck --all  # mentions fake_acp_agent.py"),
        (200, 100, "python3 scripts/wscheck --all"),
        (300, 200, "python3 lab/client/tests/workstation_agentd.py --port 1"),
        (400, 1, "python3 lab/client/tests/fake_acp_agent.py"),
        (500, 1, "java -cp /tmp/x com.vokativ.phoneagent.authlab.AcpServe 8080"),
        (600, 100, "python3 workstation_agentd.py"),
        (700, 1, "python3 unrelated.py"),
    ]

    def test_finds_marker_processes_that_are_not_part_of_this_run(self):
        found = ws.find_orphans(self.LISTING, self_pid=200)
        self.assertEqual([pid for pid, _, _ in found], [400, 500, 600])

    def test_own_descendants_are_not_orphans(self):
        self.assertNotIn(300, [pid for pid, _, _ in ws.find_orphans(self.LISTING, self_pid=200)])

    def test_nothing_alive_is_clean(self):
        self.assertEqual(ws.find_orphans([(1, 0, "init"), (2, 1, "python3 x.py")], self_pid=2), [])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fake = FakeProc(self.tmp.name)
        self.fake.add(1, 0, "init")
        self.fake.add(200, 1, "python3 scripts/wscheck --all", start=7000)  # the wscheck process of these tests
        self.killed = []
        self.out = io.StringIO()

    def preflight(self, kill_orphans=False, alive=lambda pid: False):
        return ws.preflight(kill_orphans=kill_orphans, listing=ws.read_proc_listing(self.tmp.name), proc=self.tmp.name, self_pid=200,
                            kill=lambda pid, sig: self.killed.append((pid, sig)), alive=alive, wait=0.2, out=self.out, scope_list=[])

    def scope_preflight(self, rows, kill_orphans=False, left=()):
        """preflight with the given scope rows and a contain function that only records the units it is asked to end."""
        stopped = []

        def contain(unit):
            stopped.append(unit)
            return list(left)

        status = ws.preflight(kill_orphans=kill_orphans, listing=ws.read_proc_listing(self.tmp.name), proc=self.tmp.name, self_pid=200,
                              kill=lambda pid, sig: self.killed.append((pid, sig)), alive=lambda pid: False, wait=0.2, out=self.out,
                              scope_list=rows, contain=contain)
        return status, stopped

    GONE_RUN = ("wscheck-999-5000-0", 999, 5000, 0)  # no pid 999 in the fake /proc
    OTHER_START = ("wscheck-200-6000-1", 200, 6000, 1)  # pid 200 exists but started at 7000
    LIVE_RUN = ("wscheck-200-7000-2", 200, 7000, 2)

    def test_scopes_of_a_gone_run_or_another_start_time_are_listed_and_refused_without_kill_orphans(self):
        status, stopped = self.scope_preflight([self.GONE_RUN, self.OTHER_START, self.LIVE_RUN])
        self.assertEqual((status, stopped), (2, []))
        text = self.out.getvalue()
        self.assertIn("wscheck-999-5000-0.scope", text)
        self.assertIn("wscheck-200-6000-1.scope", text)
        self.assertNotIn("wscheck-200-7000-2", text)
        self.assertIn("--kill-orphans", text)

    def test_kill_orphans_ends_the_stale_scopes_and_never_the_live_one(self):
        status, stopped = self.scope_preflight([self.GONE_RUN, self.OTHER_START, self.LIVE_RUN], kill_orphans=True)
        self.assertEqual(status, 0, self.out.getvalue())
        self.assertEqual(stopped, ["wscheck-999-5000-0", "wscheck-200-6000-1"])

    def test_a_stale_scope_that_cannot_be_emptied_refuses_the_run(self):
        status, stopped = self.scope_preflight([self.GONE_RUN], kill_orphans=True, left=[77])
        self.assertEqual((status, stopped), (2, ["wscheck-999-5000-0"]))
        self.assertIn("77", self.out.getvalue().splitlines()[-1])

    def test_only_live_scopes_are_a_clean_preflight(self):
        self.assertEqual(self.scope_preflight([self.LIVE_RUN], kill_orphans=True), (0, []))
        self.assertEqual(self.out.getvalue(), "")

    def test_active_sibling_session_is_ignored_and_never_killed(self):
        self.fake.add(900, 1, "python3 scripts/wscheck --all", start=5000)
        self.fake.add(910, 900, "java -cp /tmp/x com.vokativ.phoneagent.authlab.AcpServe 8080", environ={ws.MARKER_VAR: "900:5000:3"})
        self.assertEqual(self.preflight(kill_orphans=True), 0, self.out.getvalue())
        self.assertEqual(self.killed, [])
        self.assertEqual(self.out.getvalue(), "")

    def test_stale_marker_is_killed_even_when_the_command_line_has_no_server_name(self):
        self.fake.add(400, 1, "java -cp /tmp/x com.vokativ.phoneagent.authlab.AcpServe 8080", environ={ws.MARKER_VAR: "999:5000:1"})  # wscheck 999 is gone
        self.fake.add(410, 1, "sleep 300", environ={ws.MARKER_VAR: "999:5000:2"})
        self.assertEqual(self.preflight(kill_orphans=True), 0)
        self.assertEqual(sorted(self.killed), [(400, ws.signal.SIGTERM), (410, ws.signal.SIGTERM)])

    def test_marker_of_a_wscheck_pid_that_now_has_another_start_time_is_stale(self):
        self.fake.add(900, 1, "python3 something-else.py", start=6000)
        self.fake.add(400, 1, "python3 fake_acp_agent.py", environ={ws.MARKER_VAR: "900:5000:1"})
        self.assertEqual(self.preflight(kill_orphans=True), 0)
        self.assertEqual(self.killed, [(400, ws.signal.SIGTERM)])

    def test_marker_of_a_zombie_wscheck_is_stale(self):
        self.fake.add(900, 1, "python3 scripts/wscheck --all", start=5000, state="Z")
        self.fake.add(400, 1, "python3 fake_acp_agent.py", environ={ws.MARKER_VAR: "900:5000:1"})
        self.assertEqual(self.preflight(kill_orphans=True), 0)
        self.assertEqual(self.killed, [(400, ws.signal.SIGTERM)])

    def test_stale_orphans_without_kill_orphans_are_listed_and_refused(self):
        self.fake.add(400, 1, "python3 fake_acp_agent.py", environ={ws.MARKER_VAR: "999:5000:1"})
        self.assertEqual(self.preflight(), 2)
        self.assertEqual(self.killed, [])
        self.assertIn("pid 400", self.out.getvalue())
        self.assertIn("--kill-orphans", self.out.getvalue())

    def test_substring_match_without_a_marker_is_reported_and_not_killed_even_with_kill_orphans(self):
        self.fake.add(400, 1, "python3 lab/client/tests/fake_acp_agent.py")
        self.assertEqual(self.preflight(kill_orphans=True), 2)
        self.assertEqual(self.killed, [])
        self.assertIn("pid 400", self.out.getvalue())
        self.assertIn("no wscheck marker", self.out.getvalue())

    def test_a_stale_orphan_is_killed_but_a_substring_only_match_next_to_it_is_not(self):
        self.fake.add(400, 1, "python3 fake_acp_agent.py", environ={ws.MARKER_VAR: "999:5000:1"})
        self.fake.add(500, 1, "python3 workstation_agentd.py")
        self.assertEqual(self.preflight(kill_orphans=True), 2)
        self.assertEqual(self.killed, [(400, ws.signal.SIGTERM)])

    def test_a_live_run_and_a_live_parent_never_block_but_a_lost_parent_does(self):
        self.fake.add(50, 1, "/usr/lib/systemd/systemd --user")  # the user's manager: where an orphan of a user's session lands
        self.fake.add(800, 50, "python3 -m unittest discover -s lab/client/tests")  # someone's plain test run, alive
        self.fake.add(900, 1, "python3 scripts/wscheck --all", start=5000)  # a second session's wscheck, alive
        self.fake.add(910, 900, "java -cp /tmp/x com.vokativ.phoneagent.authlab.AcpServe 8080", environ={ws.MARKER_VAR: "900:5000:3"})  # (a)
        self.fake.add(920, 1, "python3 workstation_agentd.py /tmp/d", environ={ws.MARKER_VAR: "900:5000:4"})  # (a) even when reparented
        self.fake.add(930, 800, "python3 lab/client/tests/workstation_agentd.py /tmp/e")  # (b) no marker, live parent
        self.fake.add(940, 800, "python3 fake_acp_agent.py")  # (b)
        self.assertEqual(self.preflight(kill_orphans=True), 0, self.out.getvalue())
        self.assertEqual((self.killed, self.out.getvalue()), ([], ""))
        self.fake.add(950, 50, "python3 lab/client/tests/fake_acp_agent.py")  # (c) reparented to the user manager
        self.fake.add(960, 1, "java -cp /tmp/x com.vokativ.phoneagent.authlab.AcpServe 9090")  # (c) reparented to pid 1
        self.assertEqual(self.preflight(kill_orphans=True), 2)
        text = self.out.getvalue()
        self.assertEqual(self.killed, [])
        for pid in (950, 960):
            self.assertIn(f"pid {pid}", text)
        for pid in (910, 920, 930, 940):
            self.assertNotIn(f"pid {pid}", text)
        self.assertIn("the user manager", text)

    def test_a_stale_marker_blocks_even_with_a_live_parent_and_a_lost_parent_without_marker_is_never_signalled(self):
        self.fake.add(800, 50, "bash")
        self.fake.add(50, 1, "/usr/lib/systemd/systemd --user")
        self.fake.add(400, 800, "python3 fake_acp_agent.py", environ={ws.MARKER_VAR: "999:5000:1"})  # stale marker: an orphan wherever its parent is
        self.fake.add(500, 50, "python3 workstation_agentd.py")  # lost parent, no marker
        self.assertEqual(self.preflight(kill_orphans=True), 2)
        self.assertEqual(self.killed, [(400, ws.signal.SIGTERM)])

    def test_systemd_user_managers_are_found_by_their_command_line(self):
        listing = [(1, 0, "/sbin/init"), (50, 1, "/usr/lib/systemd/systemd --user"), (51, 1, "systemd --user"), (52, 1, "/usr/lib/systemd/systemd --system"),
                   (53, 1, "python3 systemd-user-notes.py --user"), (54, 1, "/usr/lib/systemd/systemd-journald")]
        self.assertEqual(ws.user_managers(listing), {50, 51})

    def test_marker_text_in_an_argument_or_another_variable_does_not_count(self):
        self.fake.add(400, 1, "python3 fake_acp_agent.py WSCHECK_RUN=999:5000:1")  # in an argument of a server-named process
        self.fake.add(410, 1, "sleep 300", environ={"NOTE": "WSCHECK_RUN=999:5000:1"})  # inside another variable's value
        self.fake.add(420, 1, "echo WSCHECK_RUN=999:5000:1")  # in an argument of a process without a server name
        self.assertEqual(self.preflight(kill_orphans=True), 2)
        self.assertEqual(self.killed, [])
        self.assertIn("pid 400", self.out.getvalue())
        self.assertNotIn("pid 410", self.out.getvalue())
        self.assertNotIn("pid 420", self.out.getvalue())

    def test_environ_is_read_again_right_before_signalling(self):
        self.fake.add(400, 1, "python3 fake_acp_agent.py", environ={ws.MARKER_VAR: "999:5000:1"})
        with mock.patch.object(ws, "marker_is_stale", side_effect=[True, False]):  # stale when classified, not any more at the signal
            self.assertEqual(self.preflight(kill_orphans=True, alive=lambda pid: True), 2)
        self.assertEqual(self.killed, [])
        self.assertIn("no longer carries the marker", self.out.getvalue())

    def test_kill_orphans_refuses_when_one_survives(self):
        self.fake.add(400, 1, "python3 fake_acp_agent.py", environ={ws.MARKER_VAR: "999:5000:1"})
        self.assertEqual(self.preflight(kill_orphans=True, alive=lambda pid: pid == 400), 2)
        self.assertIn("400", self.out.getvalue().splitlines()[-1])

    def test_clean_machine_passes_preflight(self):
        self.assertEqual(ws.preflight(listing=[(1, 0, "init"), (os.getpid(), 1, "python3 wscheck")], out=io.StringIO(), scope_list=[]), 0)

    def test_real_proc_listing_contains_this_process(self):
        listing = ws.read_proc_listing()
        mine = [row for row in listing if row[0] == os.getpid()]
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0][1], os.getppid())


class MarkerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        (self.dir / "logs").mkdir()

    def test_start_ticks_are_field_22_of_proc_stat(self):
        FakeProc(self.dir).add(300, 1, "x", start=4242)
        self.assertEqual(ws.proc_start_ticks(300, self.dir), 4242)
        self.assertIsNone(ws.proc_start_ticks(301, self.dir))

    def test_run_identity_is_pid_and_start_ticks_of_this_process(self):
        pid, ticks = ws.run_identity().split(":")
        self.assertEqual(int(pid), os.getpid())
        self.assertEqual(int(ticks), ws.proc_start_ticks(os.getpid()))

    def test_parse_marker(self):
        self.assertEqual(ws.parse_marker("12:3456:7"), (12, 3456, 7))
        for bad in ("", "1:2", "1:2:3:4", "a:b:c", "1:2:3\n", "-1:2:3", " 1:2:3"):
            self.assertIsNone(ws.parse_marker(bad), repr(bad))

    def test_only_a_whole_environ_entry_is_a_marker(self):
        fake = FakeProc(self.dir)
        fake.add(300, 1, "x", environ={"A": "1", ws.MARKER_VAR: "10:20:30"})
        fake.add(301, 1, "x", environ={"X" + ws.MARKER_VAR: "10:20:30", "B": ws.MARKER_VAR + "=10:20:30"})
        self.assertEqual(ws.read_marker(300, self.dir), (10, 20, 30))
        self.assertIsNone(ws.read_marker(301, self.dir))
        self.assertIsNone(ws.read_marker(302, self.dir))

    def test_every_target_child_gets_its_own_marker_in_its_environment(self):
        runner = ws.Runner(dict(os.environ), self.dir / "logs", timeout=30, repo=self.dir, grace=1.0)
        seen = []
        for name in ("one", "two"):
            target = ws.Target(name, ["bash", "-c", f'printf %s "$WSCHECK_RUN" > {self.dir}/{name}.marker'], "step")
            self.assertEqual(runner.run_target(target).result, "PASS")
            seen.append((self.dir / f"{name}.marker").read_text())
        for index, value in enumerate(seen):
            self.assertEqual(value, f"{os.getpid()}:{ws.proc_start_ticks(os.getpid())}:{index}")
        self.assertEqual(len(set(seen)), 2)


class RealOrphanTest(unittest.TestCase):
    """preflight against real processes and the real /proc."""

    def spawn(self, marker, name="fake_acp_agent.py"):
        env = dict(os.environ)
        env.pop(ws.MARKER_VAR, None)
        if marker:
            env[ws.MARKER_VAR] = marker
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)", name], env=env, start_new_session=True)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        return child

    def rows(self, child):
        return [row for row in ws.read_proc_listing() if row[0] == child.pid]

    def test_a_process_of_a_live_wscheck_is_ignored_and_not_killed(self):
        child = self.spawn(f"{ws.run_identity()}:0")  # this test process stands in for a live wscheck
        out = io.StringIO()
        self.assertEqual(ws.preflight(kill_orphans=True, listing=self.rows(child), self_pid=-1, out=out, scope_list=[]), 0, out.getvalue())
        self.assertEqual(out.getvalue(), "")
        time.sleep(0.3)
        self.assertIsNone(child.poll(), out.getvalue())

    def test_a_server_named_process_of_a_live_parent_is_ignored_and_not_killed(self):
        child = self.spawn(None)  # started by this test process, which is alive and neither pid 1 nor a user manager
        out = io.StringIO()
        self.assertEqual(ws.preflight(kill_orphans=True, listing=self.rows(child), self_pid=-1, out=out, scope_list=[]), 0, out.getvalue())
        time.sleep(0.3)
        self.assertIsNone(child.poll())

    def test_a_server_named_process_that_lost_its_parent_blocks_and_is_not_killed(self):
        script = f"{sys.executable} -c 'import time; time.sleep(300)' fake_acp_agent.py >/dev/null 2>&1 & echo $!"
        env = {k: v for k, v in os.environ.items() if k != ws.MARKER_VAR}
        shell = subprocess.run(["sh", "-c", script], capture_output=True, text=True, env=env)  # the shell exits at once: the child is reparented
        pid = int(shell.stdout)
        self.addCleanup(lambda: os.kill(pid, 9) if ws.process_alive(pid) else None)
        everything = ws.read_proc_listing()
        (row,) = [r for r in everything if r[0] == pid]
        reaper = [r for r in everything if r[0] == row[1]]  # the process that adopted it
        if row[1] > 1 and row[1] not in ws.user_managers(reaper):
            self.skipTest(f"the orphan was adopted by pid {row[1]}, a subreaper that is neither pid 1 nor a user systemd manager")
        out = io.StringIO()
        self.assertEqual(ws.preflight(listing=[row] + reaper, self_pid=-1, out=out, scope_list=[]), 2)
        self.assertIn(f"pid {pid}", out.getvalue())
        self.assertIn("never signals them", out.getvalue())
        time.sleep(0.3)
        self.assertTrue(ws.process_alive(pid))

    def test_a_process_of_a_finished_wscheck_is_killed(self):
        gone = subprocess.Popen(["true"])
        gone.wait()
        child = self.spawn(f"{gone.pid}:1:0")
        out = io.StringIO()
        self.assertEqual(ws.preflight(kill_orphans=True, listing=self.rows(child), self_pid=-1, out=out, scope_list=[]), 0, out.getvalue())
        self.assertEqual(child.wait(5), -ws.signal.SIGTERM)


class ProcessGroupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        self.pids = []
        self.addCleanup(self.reap_strays)

    def reap_strays(self):
        for pid in self.pids:
            try:
                os.kill(pid, 9)
            except OSError:
                pass

    def tree_target(self, name="tree"):
        """A shell that starts two long sleeps in the background (their pids go to files) and waits for them."""
        script = f"sleep 300 & echo $! > {self.dir}/a.pid; sleep 300 & echo $! > {self.dir}/b.pid; wait"
        return ws.Target(name, ["bash", "-c", script], "step")

    def child_pids(self):
        self.assertTrue(wait_until(lambda: (self.dir / "a.pid").exists() and (self.dir / "b.pid").exists() and (self.dir / "b.pid").read_text().strip()))
        pids = [int((self.dir / f"{n}.pid").read_text()) for n in "ab"]
        self.pids += pids
        return pids

    def runner(self, **kwargs):
        logdir = self.dir / "logs"
        logdir.mkdir(exist_ok=True)
        return ws.Runner(dict(os.environ), logdir, repo=self.dir, grace=1.0, **kwargs)

    def test_timeout_kills_the_whole_process_tree(self):
        started = time.monotonic()
        outcome = self.runner(timeout=1.0).run_target(self.tree_target())
        self.assertEqual(outcome.result, "TIMEOUT")
        self.assertLess(time.monotonic() - started, 20)
        for pid in self.child_pids():
            self.assertTrue(wait_until(lambda: not ws.process_alive(pid)), f"pid {pid} survived the timeout")

    def test_kill_all_ends_every_live_group(self):
        runner = self.runner(timeout=300)
        outcomes = []
        thread = threading.Thread(target=lambda: outcomes.append(runner.run_target(self.tree_target())))
        thread.start()
        pids = self.child_pids()
        self.assertEqual(runner.kill_all(), 1)
        thread.join(15)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcomes[0].result, "CANCELLED")
        for pid in pids:
            self.assertTrue(wait_until(lambda: not ws.process_alive(pid)), f"pid {pid} survived kill_all")

    def test_a_child_left_behind_by_a_finished_target_is_killed(self):
        target = ws.Target("leaver", ["bash", "-c", f"sleep 300 & echo $! > {self.dir}/a.pid; echo hi"], "step")
        outcome = self.runner(timeout=30).run_target(target)
        self.assertEqual(outcome.result, "PASS")
        pid = int((self.dir / "a.pid").read_text())
        self.pids.append(pid)
        self.assertTrue(wait_until(lambda: not ws.process_alive(pid)))

    def test_nonzero_exit_of_a_step_is_a_failure(self):
        outcome = self.runner(timeout=30).run_target(ws.Target("bad", ["bash", "-c", "echo oops; exit 3"], "step"))
        self.assertEqual((outcome.result, outcome.rc), ("FAIL", 3))
        self.assertIn("oops", pathlib.Path(outcome.log).read_text())

    def test_serial_targets_start_after_the_pool_has_finished(self):
        events = self.dir / "events.txt"

        def step(name, seconds):
            script = f"echo start {name} >> {events}; sleep {seconds}; echo end {name} >> {events}"
            return ws.Target(name, ["bash", "-c", script], "step")

        recorded = []
        run = ws.Run(self.runner(timeout=30), jobs=2, serial=["alone"], record=recorded.append, say=lambda *a, **k: None)
        outcomes = run.execute([step("alone", 0.1), step("p1", 0.4), step("p2", 0.4), step("p3", 0.1)])
        self.assertEqual(sorted(o.target.name for o in outcomes), ["alone", "p1", "p2", "p3"])
        self.assertTrue(all(o.result == "PASS" for o in outcomes))
        self.assertEqual(len(recorded), 4)
        lines = events.read_text().splitlines()
        self.assertEqual(lines[-2:], ["start alone", "end alone"])

    def test_pool_runs_targets_in_parallel(self):
        def step(name):
            return ws.Target(name, ["bash", "-c", "sleep 1"], "step")

        run = ws.Run(self.runner(timeout=30), jobs=4, serial=[], record=lambda o: None, say=lambda *a, **k: None)
        started = time.monotonic()
        run.execute([step(f"s{i}") for i in range(4)])
        self.assertLess(time.monotonic() - started, 3.5)

    def escaping_target(self, name="escaper", linger=True):
        """A python target that starts a bash in a new session (own process group), which starts a sleep and waits; the pids go to mid.pid and deep.pid."""
        inner = f"echo $$ > {self.dir}/mid.pid; sleep 300 & echo $! > {self.dir}/deep.pid; wait"
        wait_for_pid_file = f"while not (os.path.exists({str(self.dir / 'deep.pid')!r}) and os.path.getsize({str(self.dir / 'deep.pid')!r})):\n    time.sleep(0.05)\n"
        code = ("import os, subprocess, time\n"
                f"subprocess.Popen(['bash', '-c', {inner!r}], start_new_session=True)\n"
                + ("time.sleep(300)\n" if linger else wait_for_pid_file))
        return ws.Target(name, [sys.executable, "-c", code], "step")

    def escaped_pids(self):
        self.assertTrue(wait_until(lambda: (self.dir / "deep.pid").exists() and (self.dir / "deep.pid").read_text().strip(), 10))
        pids = [int((self.dir / name).read_text()) for name in ("mid.pid", "deep.pid")]
        self.pids += pids
        return pids

    def assert_nothing_of_the_run_survives(self, runner, pids):
        for pid in pids:
            self.assertTrue(wait_until(lambda: not ws.process_alive(pid)), f"pid {pid} survived")
        self.assertEqual(ws.scan_markers(lambda marker: marker[:2] == runner.run_key), [])

    def test_a_sessionized_child_tree_does_not_survive_a_timeout(self):
        runner = self.runner(timeout=3.0)
        outcome = runner.run_target(self.escaping_target())
        self.assertEqual(outcome.result, "TIMEOUT")
        self.assert_nothing_of_the_run_survives(runner, self.escaped_pids())

    def test_a_sessionized_child_tree_of_a_passing_target_is_ended(self):
        runner = self.runner(timeout=30)
        outcome = runner.run_target(self.escaping_target(linger=False))
        self.assertEqual(outcome.result, "PASS", (outcome.note, outcome.rc, outcome.log and pathlib.Path(outcome.log).read_text()[-2000:]))
        self.assert_nothing_of_the_run_survives(runner, self.escaped_pids())

    def test_kill_all_ends_a_sessionized_child_tree(self):
        runner = self.runner(timeout=300)
        outcomes = []
        thread = threading.Thread(target=lambda: outcomes.append(runner.run_target(self.escaping_target())))
        thread.start()
        pids = self.escaped_pids()
        runner.kill_all()
        thread.join(20)
        self.assertFalse(thread.is_alive())
        self.assert_nothing_of_the_run_survives(runner, pids)

    def test_sweep_ends_only_this_runs_markers(self):
        runner = self.runner(timeout=30)

        def spawn(marker):
            env = dict(os.environ)
            env.pop(ws.MARKER_VAR, None)
            if marker:
                env[ws.MARKER_VAR] = marker
            child = subprocess.Popen(["sleep", "300"], env=env, start_new_session=True)
            self.pids.append(child.pid)
            self.addCleanup(child.wait)
            self.addCleanup(child.kill)
            return child

        other_run, other_target, unmarked = spawn("1:1:0"), spawn(f"{runner.run_id}:99"), spawn(None)
        self.assertEqual(runner.run_target(ws.Target("quick", ["true"], "step")).result, "PASS")  # sweeps target index 0 only
        time.sleep(0.3)
        self.assertTrue(all(c.poll() is None for c in (other_run, other_target, unmarked)))
        runner.sweep()  # every target of this run
        self.assertEqual(other_target.wait(5), -ws.signal.SIGTERM)
        time.sleep(0.3)
        self.assertIsNone(other_run.poll())
        self.assertIsNone(unmarked.poll())


class SweepSurvivorTest(unittest.TestCase):
    def test_sweep_markers_returns_the_pids_that_survive_sigkill(self):
        marker = f"{os.getpid()}:{ws.proc_start_ticks(os.getpid())}:77"
        env = dict(os.environ)
        env[ws.MARKER_VAR] = marker
        child = subprocess.Popen(["sleep", "300"], env=env, start_new_session=True)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        match = lambda m: m == ws.parse_marker(marker)
        with mock.patch.object(ws, "KILL_WAIT", 0.2):
            left = ws.sweep_markers(match, grace=0.2, kill=lambda pid, sig: None)  # signals that do nothing: the process cannot be ended
        self.assertEqual(left, [child.pid])
        self.assertEqual(ws.sweep_markers(match, grace=1.0), [])
        self.assertEqual(child.wait(5), -ws.signal.SIGTERM)

    def test_sweep_markers_returns_nothing_when_nothing_carries_the_marker(self):
        self.assertEqual(ws.sweep_markers(lambda m: m[0] == -1, grace=0.1), [])


class CgroupReadTest(unittest.TestCase):
    def test_a_cgroup_that_systemd_removes_while_it_is_read_is_gone_not_unverifiable(self):
        """Under load a scope's cgroup disappeared between systemctl stop and the last read: open/read of cgroup.procs failed with
        ENODEV ([Errno 19] No such device), which made contain_scope report `not verifiable` and failed a passing target."""
        for code in (errno.ENODEV, errno.ENOENT):
            with mock.patch("builtins.open", side_effect=OSError(code, os.strerror(code))):
                self.assertEqual(ws.cgroup_pids("/user.slice/x.scope"), [], os.strerror(code))

    def test_other_read_errors_still_reach_the_caller(self):
        with mock.patch("builtins.open", side_effect=PermissionError(13, "Permission denied")):
            with self.assertRaises(OSError):
                ws.cgroup_pids("/user.slice/x.scope")

    def test_a_scope_whose_cgroup_vanishes_mid_read_is_empty_after_contain_scopes(self):
        with mock.patch.object(ws, "scope_cgroup", return_value="/user.slice/x.scope"), \
                mock.patch.object(ws, "_run_tool", return_value=None), \
                mock.patch("builtins.open", side_effect=OSError(errno.ENODEV, "No such device")):
            self.assertEqual(ws.contain_scopes(["x"], grace=0.1), [])


class ScopeBase(unittest.TestCase):
    """Real processes in real transient systemd user scopes."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        self.logs = self.dir / "logs"
        self.logs.mkdir()
        self.pids = []
        self.addCleanup(self.reap_strays)

    def reap_strays(self):
        for pid in self.pids:
            try:
                os.kill(pid, 9)
            except OSError:
                pass

    def runner(self, **kwargs):
        return ws.Runner(dict(os.environ), self.logs, repo=self.dir, grace=1.0, scopes=True, **kwargs)

    def start(self, runner, target):
        """run_target in a thread: (thread, outcomes)."""
        outcomes = []
        thread = threading.Thread(target=lambda: outcomes.append(runner.run_target(target)))
        thread.start()
        self.addCleanup(thread.join, 30)
        return thread, outcomes

    def start_scope(self, unit):
        """`sleep 300` as the same process inside a scope named unit; stopped again at the end of the test."""
        child = subprocess.Popen(ws.scope_argv(unit, ["sleep", "300"]), start_new_session=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self.stop_scope, unit, child)
        self.assertTrue(wait_until(lambda: child.pid in ws.scope_members(unit), 10), f"{unit} never got its process")
        return child

    @staticmethod
    def stop_scope(unit, child):
        child.kill()
        child.wait()
        ws.contain_scope(unit, grace=1.0)

    def env_clearing_target(self, name="clearing", linger=True):
        """A python target that starts `env -i setsid sh -c 'exec sleep 300'` (no WSCHECK_RUN, own session, own group) and waits for its pid in deep.pid."""
        pidfile = str(self.dir / "deep.pid")
        script = f"echo $$ > {pidfile}; exec {shutil.which('sleep')} 300"
        code = ("import os, subprocess, time\n"
                f"subprocess.Popen([{shutil.which('env')!r}, '-i', {shutil.which('setsid')!r}, {shutil.which('sh')!r}, '-c', {script!r}])\n"
                f"while not (os.path.exists({pidfile!r}) and os.path.getsize({pidfile!r})):\n    time.sleep(0.05)\n"
                + ("time.sleep(300)\n" if linger else ""))
        return ws.Target(name, [sys.executable, "-c", code], "step")

    def deep_pid(self):
        pidfile = self.dir / "deep.pid"
        self.assertTrue(wait_until(lambda: pidfile.exists() and pidfile.read_text().strip(), 10))
        pid = int(pidfile.read_text())
        self.pids.append(pid)
        self.assertTrue(ws.process_alive(pid))
        self.assertIsNone(ws.read_marker(pid), "the child must not carry WSCHECK_RUN (that is the case under test)")
        return pid


@needs_scopes
class ScopeContainmentTest(ScopeBase):
    def test_an_environment_cleared_setsid_child_does_not_survive_a_timeout(self):
        runner = self.runner(timeout=3.0)
        target = self.env_clearing_target()
        thread, outcomes = self.start(runner, target)
        pid = self.deep_pid()
        thread.join(30)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcomes[0].result, "TIMEOUT")
        self.assertNotIn("survived", outcomes[0].note)
        self.assertTrue(wait_until(lambda: not ws.process_alive(pid)), f"pid {pid} survived the timeout")
        self.assertEqual(ws.scope_members(runner.unit(target)), [])

    def test_an_environment_cleared_setsid_child_does_not_survive_an_interrupt(self):
        runner = self.runner(timeout=300)
        target = self.env_clearing_target()
        thread, outcomes = self.start(runner, target)
        pid = self.deep_pid()
        runner.kill_all()  # what Ctrl-C, SIGTERM and SIGHUP end up calling
        thread.join(30)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcomes[0].result, "CANCELLED")
        self.assertEqual(runner.survivors, [])
        self.assertTrue(wait_until(lambda: not ws.process_alive(pid)), f"pid {pid} survived kill_all")
        self.assertEqual(ws.scope_members(runner.unit(target)), [])

    def test_an_environment_cleared_child_of_a_passing_target_is_ended(self):
        runner = self.runner(timeout=30)
        target = self.env_clearing_target(linger=False)
        outcome = runner.run_target(target)
        self.assertEqual((outcome.result, outcome.note), ("PASS", ""))
        pid = int((self.dir / "deep.pid").read_text())  # deep_pid() would insist the child is still alive
        self.pids.append(pid)
        self.assertTrue(wait_until(lambda: not ws.process_alive(pid)), f"pid {pid} survived a passing target")

    def test_a_process_outside_the_scope_without_a_marker_is_untouched(self):
        bystanders = []
        for kwargs in ({}, {"env": {}}):  # a plain one and one with a cleared environment, both in their own session
            child = subprocess.Popen(["sleep", "300"], start_new_session=True, **kwargs)
            self.addCleanup(child.wait)
            self.addCleanup(child.kill)
            bystanders.append(child)
        runner = self.runner(timeout=2.0)
        thread, outcomes = self.start(runner, self.env_clearing_target())
        pid = self.deep_pid()
        thread.join(30)
        self.assertEqual(outcomes[0].result, "TIMEOUT")
        self.assertTrue(wait_until(lambda: not ws.process_alive(pid)))
        runner.kill_all()
        time.sleep(0.3)
        self.assertTrue(all(child.poll() is None for child in bystanders))

    def test_the_target_is_the_same_process_in_a_scope_named_by_run_pid_ticks_and_index(self):
        out = self.dir / "identity.txt"
        code = ("import os\n"
                f"out = {str(out)!r}\n"
                "with open(out, 'w') as f:\n"
                "    f.write('%d %d %d %s' % (os.getpid(), os.getpgrp(), os.getsid(0), open('/proc/self/cgroup').read()))\n")
        runner = self.runner(timeout=30)
        target = ws.Target("identity", [sys.executable, "-c", code], "step")
        self.assertEqual(runner.run_target(target).result, "PASS")
        pid, pgid, sid, cgroup = out.read_text().split(None, 3)
        self.assertEqual((pid, sid), (pgid, pgid))  # start_new_session still makes the target the leader of its group and session
        unit = f"wscheck-{os.getpid()}-{ws.proc_start_ticks(os.getpid())}-0"
        self.assertEqual(runner.unit(target), unit)
        self.assertTrue(cgroup.strip().endswith("/" + unit + ".scope"), cgroup)

    def test_dollar_signs_in_the_command_line_reach_the_target_unchanged(self):
        out = self.dir / "dollars.txt"
        script = f"printf '%s|%s|%s' \"$$\" '${{HOME}}' '$HOME' > {out}"  # systemd-run would expand these without --expand-environment=no
        outcome = self.runner(timeout=30).run_target(ws.Target("dollars", ["bash", "-c", script], "step"))
        self.assertEqual(outcome.result, "PASS")
        pid, braces, plain = out.read_text().split("|")
        self.assertTrue(pid.isdigit())
        self.assertEqual((braces, plain), ("${HOME}", "$HOME"))

    def test_a_missing_executable_is_still_a_could_not_start_failure(self):
        outcome = self.runner(timeout=30).run_target(ws.Target("missing", ["wscheck-test-no-such-binary"], "step"))
        self.assertEqual(outcome.result, "FAIL")
        self.assertIn("could not start", outcome.note)
        self.assertIn("wscheck-test-no-such-binary", outcome.note)

    def test_a_scope_whose_processes_cannot_be_killed_reports_them_as_survivors(self):
        unit = f"wscheck-{os.getpid()}-{ws.proc_start_ticks(os.getpid())}-41"
        child = self.start_scope(unit)
        real = ws._run_tool

        def no_kill(argv, timeout=ws.SCOPE_CALL_TIMEOUT):
            if "kill" in argv or "stop" in argv:
                return subprocess.CompletedProcess(argv, 0, "", "")
            return real(argv, timeout)

        with mock.patch.object(ws, "_run_tool", no_kill), mock.patch.object(ws, "KILL_WAIT", 0.2):
            self.assertEqual(ws.contain_scope(unit, grace=0.3), [child.pid])
        self.assertEqual(ws.contain_scope(unit, grace=1.0), [])  # now for real
        self.assertEqual(child.wait(10), -ws.signal.SIGTERM)

    def test_a_scope_that_is_gone_has_nothing_alive(self):
        self.assertEqual(ws.contain_scope(f"wscheck-{os.getpid()}-1-98"), [])


@needs_scopes
class StaleScopePreflightTest(ScopeBase):
    def gone_pid(self):
        child = subprocess.Popen(["true"])
        child.wait()
        return child.pid

    @staticmethod
    def rows(unit):
        return [row for row in ws.list_scopes() if row[0] == unit]  # only this test's scope: other runs on this machine are not ours here

    def preflight(self, unit, kill_orphans, out):
        return ws.preflight(kill_orphans=kill_orphans, listing=[], self_pid=-1, out=out, scope_list=self.rows(unit))

    def test_a_scope_of_a_gone_wscheck_is_listed_and_refused_without_kill_orphans(self):
        unit = f"wscheck-{self.gone_pid()}-1-0"
        child = self.start_scope(unit)
        self.assertEqual(len(self.rows(unit)), 1)
        out = io.StringIO()
        self.assertEqual(self.preflight(unit, False, out), 2)
        self.assertIn(unit + ".scope", out.getvalue())
        self.assertIn(str(child.pid), out.getvalue())
        self.assertIn("--kill-orphans", out.getvalue())
        time.sleep(0.3)
        self.assertIsNone(child.poll())

    def test_kill_orphans_stops_a_scope_of_a_gone_wscheck(self):
        unit = f"wscheck-{self.gone_pid()}-1-0"
        child = self.start_scope(unit)
        out = io.StringIO()
        self.assertEqual(self.preflight(unit, True, out), 0, out.getvalue())
        self.assertEqual(child.wait(10), -ws.signal.SIGTERM)
        self.assertTrue(wait_until(lambda: not self.rows(unit)), "the scope is still loaded")

    def test_a_scope_of_a_wscheck_pid_with_another_start_time_is_stale(self):
        unit = f"wscheck-{os.getpid()}-{ws.proc_start_ticks(os.getpid()) + 1}-0"
        child = self.start_scope(unit)
        out = io.StringIO()
        self.assertEqual(self.preflight(unit, True, out), 0, out.getvalue())
        self.assertEqual(child.wait(10), -ws.signal.SIGTERM)

    def test_a_scope_of_a_live_run_is_never_touched(self):
        unit = f"wscheck-{os.getpid()}-{ws.proc_start_ticks(os.getpid())}-5"  # this test process stands in for the live wscheck
        child = self.start_scope(unit)
        for kill_orphans in (False, True):
            out = io.StringIO()
            self.assertEqual(self.preflight(unit, kill_orphans, out), 0, out.getvalue())
        time.sleep(0.3)
        self.assertIsNone(child.poll())
        self.assertEqual(ws.scope_members(unit), [child.pid])

    def test_a_unit_of_a_launcher_of_a_gone_wscheck_is_stale_and_one_of_a_live_run_or_another_name_is_not(self):
        gone = f"agentd-wsc{self.gone_pid()}x5000x0xab12-acp-0123456789abcdef-1"
        live = f"agentd-wsc{os.getpid()}x{ws.proc_start_ticks(os.getpid())}x5xab12-job-0123456789abcdef"  # this test process stands in for the live wscheck
        other = f"agentd-ws{secrets.token_hex(4)}-job-0123456789abcdef"  # another session's launcher: never listed, never touched
        children = {unit: self.start_scope(unit) for unit in (gone, live, other)}
        self.assertEqual([row[0] for row in self.rows(gone)], [gone])
        self.assertEqual(self.rows(other), [])
        for kill_orphans in (False, True):
            out = io.StringIO()
            rows = self.rows(gone) + self.rows(live) + self.rows(other)
            status = ws.preflight(kill_orphans=kill_orphans, listing=[], self_pid=-1, out=out, scope_list=rows)
            self.assertEqual(status, 0 if kill_orphans else 2, out.getvalue())
            self.assertIn(gone + ".scope", out.getvalue())
            self.assertNotIn(live, out.getvalue())
            self.assertNotIn(other, out.getvalue())
        self.assertEqual(children[gone].wait(10), -ws.signal.SIGTERM)
        time.sleep(0.3)
        self.assertIsNone(children[live].poll())
        self.assertIsNone(children[other].poll())


class NestedUnitNameTest(unittest.TestCase):
    """The names of the units of a workstation launcher (lab/client/tests/workstation_agentd.py owned_tag) and how wscheck finds them."""

    @staticmethod
    def listing(*lines):
        return subprocess.CompletedProcess([], 0, "".join(line + "\n" for line in lines), "")

    def test_the_pattern_is_exact_per_target_and_per_run(self):
        self.assertEqual(ws.nested_pattern((12, 345), 6), "agentd-wsc12x345x6x*")  # x6x never matches index 60
        self.assertEqual(ws.nested_pattern((12, 345)), "agentd-wsc12x345x*")

    def test_listing_keeps_only_the_names_of_wscheck_scopes_and_launcher_units(self):
        text = self.listing(
            "wscheck-10-20-3.scope loaded active running [systemd-run] x",
            "agentd-wsc10x20x3xab12-acp-0123456789abcdef-1.scope loaded active running [systemd-run] y",
            "● agentd-wsc11x21x0xab12-job-0123456789abcdef.scope loaded failed failed z",
            "agentd-ws1234abcd-job-0123456789abcdef.scope loaded active running other launcher",
            "agentd-wsc10x20x3.scope loaded active running no tag",
            "agentd-wscxyx1x2xab.scope loaded active running not numbers")
        with mock.patch.object(ws, "_run_tool", return_value=text):
            self.assertEqual(ws.list_scopes(), [("wscheck-10-20-3", 10, 20, 3), ("agentd-wsc10x20x3xab12-acp-0123456789abcdef-1", 10, 20, 3),
                                                ("agentd-wsc11x21x0xab12-job-0123456789abcdef", 11, 21, 0)])

    def test_nested_units_are_selected_by_run_and_index(self):
        text = self.listing(*(f"{name}.scope loaded active running x" for name in (
            "agentd-wsc10x20x3xab-job-a", "agentd-wsc10x20x30xab-job-b", "agentd-wsc10x20x4xab-job-c", "agentd-wsc10x21x3xab-job-d", "agentd-wsc11x20x3xab-job-e")))
        with mock.patch.object(ws, "_run_tool", return_value=text):
            self.assertEqual(ws.nested_units((10, 20), 3), ["agentd-wsc10x20x3xab-job-a"])
            self.assertEqual(ws.nested_units((10, 20)), ["agentd-wsc10x20x3xab-job-a", "agentd-wsc10x20x30xab-job-b", "agentd-wsc10x20x4xab-job-c"])

    def test_a_unit_list_that_cannot_be_read_is_a_survivor_not_a_pass(self):
        with mock.patch.object(ws, "_run_tool", return_value=None):
            self.assertIsNone(ws.nested_units((10, 20), 3))
            self.assertEqual(ws.contain_nested((10, 20), 3), ["agentd-wsc10x20x3x* (not listable)"])

    def test_a_unit_that_is_not_gone_after_the_stop_is_a_survivor(self):
        unit = "agentd-wsc10x20x3xab-job-a"
        listed = self.listing(f"{unit}.scope loaded active running x")
        with mock.patch.object(ws, "_run_tool", return_value=listed), \
                mock.patch.object(ws, "contain_scopes", side_effect=lambda units, grace: [4242] if units == [unit] else []) as contain:
            self.assertEqual(ws.contain_nested((10, 20), 3), [4242])
        self.assertEqual([call.args[0] for call in contain.call_args_list], [[unit], []])  # the second call is the listing after the stop: nothing new

    def test_the_runner_stops_the_target_scope_before_its_units_and_the_markers_last(self):
        order = []
        runner = ws.Runner({}, "/nonexistent", repo=".", run_id="10:20", scopes=True)
        target = ws.Target("t", ["true"], "step")
        with mock.patch.object(ws, "contain_scopes", side_effect=lambda units, grace: order.append(("scope", units)) or []), \
                mock.patch.object(ws, "contain_nested", side_effect=lambda key, index, grace: order.append(("nested", key, index)) or []), \
                mock.patch.object(ws, "sweep_markers", side_effect=lambda match, grace: order.append(("markers",)) or []):
            self.assertEqual(runner.sweep(target), [])
            self.assertEqual(runner.sweep(), [])
        self.assertEqual(order, [("scope", ["wscheck-10-20-0"]), ("nested", (10, 20), 0), ("markers",),
                                 ("scope", []), ("nested", (10, 20), None), ("markers",)])


@needs_scopes
class NestedUnitContainmentTest(ScopeBase):
    """A target that starts a systemd unit of its own, like the workstation launcher does for an ACP adapter: the process is outside the
    target's scope and, with its environment cleared, without the marker; wscheck must still end it by the unit's name."""

    def unit(self, runner, index, kind="job"):
        return f"agentd-wsc{runner.run_id.replace(':', 'x')}x{index}x{secrets.token_hex(2)}-{kind}-{secrets.token_hex(4)}"

    def launching_target(self, name="launcher", linger=True):
        """Starts `systemd-run --scope --unit=agentd-wsc<its marker>x<tag>-job-… -- env -i sh -c 'echo $$ > pidfile; exec sleep 300'` and waits for the pid.
        The pid is written by the shell that `env -i` started, so the file never names a process that still has the marker (a shell that wrote
        the pid first and cleared its environment by exec afterwards was observed with the marker under load)."""
        pidfile = str(self.dir / "unit.pid")
        script = f"echo $$ > {pidfile}; exec {shutil.which('sleep')} 300"
        code = ("import os, subprocess, time\n"
                "unit = 'agentd-wsc' + os.environ['WSCHECK_RUN'].replace(':', 'x') + 'xab12-job-0123456789abcdef'\n"
                "subprocess.Popen(['systemd-run', '--user', '--scope', '--quiet', '--collect', '--expand-environment=no', '--unit=' + unit,\n"
                f"                  '--', {shutil.which('env')!r}, '-i', {shutil.which('sh')!r}, '-c', {script!r}], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, start_new_session=True)\n"
                f"while not (os.path.exists({pidfile!r}) and os.path.getsize({pidfile!r})):\n    time.sleep(0.05)\n"
                + ("time.sleep(300)\n" if linger else ""))
        return ws.Target(name, [sys.executable, "-c", code], "step")

    def unit_pid(self, runner, target):
        pidfile = self.dir / "unit.pid"
        self.assertTrue(wait_until(lambda: pidfile.exists() and pidfile.read_text().strip(), 10))
        pid = int(pidfile.read_text())
        self.pids.append(pid)
        self.assertTrue(ws.process_alive(pid))
        self.assertIsNone(ws.read_marker(pid), "the process must not carry WSCHECK_RUN (that is the case under test)")
        self.assertNotIn(pid, ws.scope_members(runner.unit(target)), "the process must be outside the target's scope")
        self.assertEqual(len(ws.nested_units(runner.run_key, runner.target_index(target))), 1)
        return pid

    def test_a_unit_started_by_a_target_does_not_survive_a_timeout(self):
        runner = self.runner(timeout=3.0)
        target = self.launching_target()
        thread, outcomes = self.start(runner, target)
        pid = self.unit_pid(runner, target)
        thread.join(30)
        self.assertEqual(outcomes[0].result, "TIMEOUT", outcomes[0].note)
        self.assertNotIn("survived", outcomes[0].note)
        self.assertTrue(wait_until(lambda: not ws.process_alive(pid)), f"pid {pid} survived the timeout")
        self.assertEqual(ws.nested_units(runner.run_key), [])

    def test_a_unit_started_by_a_passing_target_is_ended(self):
        runner = self.runner(timeout=30)
        target = self.launching_target(linger=False)
        outcome = runner.run_target(target)
        self.assertEqual((outcome.result, outcome.note), ("PASS", ""))
        pid = int((self.dir / "unit.pid").read_text())
        self.pids.append(pid)
        self.assertFalse(ws.process_alive(pid), f"pid {pid} outlived its target")
        self.assertEqual(ws.nested_units(runner.run_key), [])

    def test_a_unit_started_by_a_target_does_not_survive_an_interrupt(self):
        runner = self.runner(timeout=300)
        target = self.launching_target()
        thread, outcomes = self.start(runner, target)
        pid = self.unit_pid(runner, target)
        runner.kill_all()
        thread.join(30)
        self.assertEqual((runner.survivors, outcomes[0].result), ([], "CANCELLED"))
        self.assertTrue(wait_until(lambda: not ws.process_alive(pid)), f"pid {pid} survived kill_all")
        self.assertEqual(ws.nested_units(runner.run_key), [])

    def test_a_target_sweep_ends_only_its_own_units_and_a_run_sweep_ends_every_target_of_the_run(self):
        runner = self.runner(timeout=30)
        first, second = ws.Target("first", ["true"], "step"), ws.Target("second", ["true"], "step")
        runner.target_index(first), runner.target_index(second)
        mine, sibling = self.unit(runner, 0), self.unit(runner, 1)
        other_run = f"agentd-wsc{os.getpid()}x{ws.proc_start_ticks(os.getpid()) + 1}x0xab12-job-0123456789abcdef"  # same pid, another start time
        stranger = f"agentd-ws{secrets.token_hex(4)}-job-0123456789abcdef"  # another session's launcher
        children = {unit: self.start_scope(unit) for unit in (mine, sibling, other_run, stranger)}
        self.assertEqual(runner.sweep(first), [])
        self.assertEqual(children[mine].wait(10), -ws.signal.SIGTERM)
        time.sleep(0.3)
        for unit in (sibling, other_run, stranger):
            self.assertIsNone(children[unit].poll(), unit)
        self.assertEqual(runner.sweep(), [])
        self.assertEqual(children[sibling].wait(10), -ws.signal.SIGTERM)
        time.sleep(0.3)
        for unit in (other_run, stranger):
            self.assertIsNone(children[unit].poll(), unit)

    def test_units_that_ignore_sigterm_are_killed_together(self):
        runner = self.runner(timeout=30)
        target = ws.Target("t", ["true"], "step")
        units = [self.unit(runner, runner.target_index(target)) for _ in range(2)]
        trap = "trap '' TERM; while :; do sleep 1; done"
        for unit in units:
            child = subprocess.Popen(ws.scope_argv(unit, ["sh", "-c", trap]), start_new_session=True,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.addCleanup(self.stop_scope, unit, child)
            self.assertTrue(wait_until(lambda: child.pid in ws.scope_members(unit), 10))
        started = time.monotonic()
        self.assertEqual(ws.contain_nested(runner.run_key, 0, grace=1.0), [])
        self.assertLess(time.monotonic() - started, 6, "both units are ended together, not one after the other")
        self.assertEqual(ws.nested_units(runner.run_key), [])


class FailClosedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        self.logs = self.dir / "logs"
        self.logs.mkdir()

    def runner(self, logdir=None, cls=ws.Runner):
        return cls(dict(os.environ), logdir or self.logs, timeout=30, repo=self.dir, grace=1.0)

    def run_of(self, runner, jobs=2, serial=(), record=None):
        return ws.Run(runner, jobs, list(serial), record or (lambda outcome: None), say=lambda *a, **k: None)

    @staticmethod
    def step(name, command=("true",)):
        return ws.Target(name, list(command), "step")

    def test_missing_executable_is_a_fail_outcome(self):
        outcome = self.runner().run_target(self.step("step:go-vet", ["wscheck-test-no-such-binary", "vet"]))
        self.assertEqual(outcome.result, "FAIL")
        self.assertIn("could not start", outcome.note)
        self.assertIn("wscheck-test-no-such-binary", outcome.note)
        self.assertIsNone(outcome.log)

    def test_unwritable_log_dir_is_a_fail_outcome(self):
        outcome = self.runner(self.dir / "no-such-dir").run_target(self.step("quick"))
        self.assertEqual(outcome.result, "FAIL")
        self.assertIn("could not start", outcome.note)

    def test_a_log_dir_that_is_a_file_is_a_fail_outcome(self):
        (self.dir / "file").write_text("x")
        outcome = self.runner(self.dir / "file").run_target(self.step("quick"))
        self.assertEqual(outcome.result, "FAIL")

    def test_the_only_parallel_target_failing_to_start_still_gives_one_fail_outcome(self):
        targets = [self.step("step:go-vet", ["wscheck-test-no-such-binary"])]
        recorded = []
        outcomes = self.run_of(self.runner(), record=recorded.append).execute(targets)
        self.assertEqual([(o.target.name, o.result) for o in outcomes], [("step:go-vet", "FAIL")])
        self.assertEqual(len(recorded), 1)
        self.assertEqual(ws.account(targets, outcomes), [])

    def test_launch_failures_leave_every_other_target_running(self):
        targets = [self.step("bad", ["wscheck-test-no-such-binary"]), self.step("good1"), self.step("good2"), self.step("alone")]
        outcomes = self.run_of(self.runner(), jobs=1, serial=["alone"]).execute(targets)
        self.assertEqual({o.target.name: o.result for o in outcomes}, {"bad": "FAIL", "good1": "PASS", "good2": "PASS", "alone": "PASS"})
        self.assertEqual(ws.account(targets, outcomes), [])

    def test_a_serial_target_that_cannot_start_is_a_fail_outcome(self):
        targets = [self.step("p"), self.step("alone", ["wscheck-test-no-such-binary"])]
        outcomes = self.run_of(self.runner(), serial=["alone"]).execute(targets)
        self.assertEqual({o.target.name: o.result for o in outcomes}, {"p": "PASS", "alone": "FAIL"})

    def test_a_worker_exception_becomes_a_fail_outcome_and_the_queue_continues(self):
        class Boom(ws.Runner):
            def run_target(self, target):
                if target.name.startswith("boom"):
                    raise RuntimeError("kaboom")
                return super().run_target(target)

        targets = [self.step("boom1"), self.step("ok1"), self.step("boom2"), self.step("ok2"), self.step("alone")]
        outcomes = self.run_of(self.runner(cls=Boom), jobs=1, serial=["alone"]).execute(targets)
        self.assertEqual({o.target.name: o.result for o in outcomes}, {"boom1": "FAIL", "ok1": "PASS", "boom2": "FAIL", "ok2": "PASS", "alone": "PASS"})
        self.assertIn("kaboom", next(o for o in outcomes if o.target.name == "boom1").note)
        self.assertEqual(ws.account(targets, outcomes), [])

    def test_a_ledger_or_print_failure_does_not_lose_the_outcome(self):
        def record(outcome):
            raise RuntimeError("ledger broke")

        err = io.StringIO()
        targets = [self.step("a"), self.step("b")]
        with contextlib.redirect_stderr(err):
            outcomes = self.run_of(self.runner(), record=record).execute(targets)
        self.assertEqual(sorted(o.target.name for o in outcomes), ["a", "b"])
        self.assertIn("ledger broke", err.getvalue())
        self.assertEqual(ws.account(targets, outcomes), [])

    def test_an_incomplete_queue_is_reported_with_the_missing_targets(self):
        class StopsAfterFirst(ws.Runner):
            def run_target(self, target):
                outcome = super().run_target(target)
                self.cancelled.set()
                return outcome

        targets = [self.step("t1"), self.step("t2"), self.step("t3")]
        outcomes = self.run_of(self.runner(cls=StopsAfterFirst), jobs=1).execute(targets)
        self.assertEqual(len(outcomes), 1)
        problems = ws.account(targets, outcomes)
        self.assertEqual(len(problems), 1)
        self.assertIn("2 selected target(s) have no outcome", problems[0])
        self.assertTrue(all(name in problems[0] for name in ("t2", "t3")))

    def test_account_names_missing_repeated_and_unselected_targets(self):
        def outcome(name):
            return ws.Outcome(self.step(name), "PASS")

        targets = [self.step("a"), self.step("b"), self.step("c")]
        self.assertEqual(ws.account(targets, [outcome("a"), outcome("b"), outcome("c")]), [])
        problems = "\n".join(ws.account(targets, [outcome("a"), outcome("a"), outcome("zzz")]))
        self.assertIn("no outcome (not run): b, c", problems)
        self.assertIn("more than one outcome for: a", problems)
        self.assertIn("not selected: zzz", problems)

    def main_with(self, targets, execute=None):
        out, err = io.StringIO(), io.StringIO()
        patches = [mock.patch.dict(os.environ, {"PBA_LEDGER": "off"}), mock.patch.object(ws, "select_targets", return_value=targets),
                   mock.patch.object(ws, "preflight", return_value=0), mock.patch.object(ws.tempfile, "mkdtemp", return_value=str(self.logs))]
        if execute:
            patches.append(mock.patch.object(ws.Run, "execute", execute))
        with contextlib.ExitStack() as stack, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            for patch in patches:
                stack.enter_context(patch)
            status = ws.main(["--jobs", "2"])
        return status, out.getvalue(), err.getvalue()

    def test_main_exits_1_and_names_targets_without_an_outcome(self):
        targets = [self.step("a"), self.step("b"), self.step("c")]
        status, _, err = self.main_with(targets, execute=lambda run, selected: [ws.Outcome(selected[0], "PASS")])
        self.assertEqual(status, 1)
        self.assertIn("INCOMPLETE RUN", err)
        self.assertIn("b, c", err)

    def test_main_exits_1_when_the_only_target_cannot_start(self):
        status, out, err = self.main_with([self.step("step:go-vet", ["wscheck-test-no-such-binary"])])
        self.assertEqual(status, 1)
        self.assertIn("could not start", out)
        self.assertIn("no log", out)

    def test_main_exits_0_when_every_target_passes(self):
        status, _, err = self.main_with([self.step("a"), self.step("b")])
        self.assertEqual(status, 0)
        self.assertNotIn("INCOMPLETE", err)

    def survivor_runner(self, pids):
        class Stuck(ws.Runner):
            def sweep(self, target=None):  # the cleanup could not end these
                return list(pids)

        return Stuck(dict(os.environ), self.logs, timeout=30, repo=self.dir, grace=1.0, scopes=False)

    def test_survivors_turn_a_passing_target_into_a_failure(self):
        outcome = self.survivor_runner([4242, 4243]).run_target(self.step("a"))
        self.assertEqual((outcome.result, outcome.rc), ("FAIL", 0))
        self.assertEqual(outcome.note, "processes survived cleanup: 4242, 4243")
        self.assertTrue(pathlib.Path(outcome.log).exists())  # a failing target keeps its log

    def test_survivors_are_added_to_the_note_of_a_target_that_already_failed(self):
        outcome = self.survivor_runner([7]).run_target(self.step("bad", ["bash", "-c", "exit 3"]))
        self.assertEqual((outcome.result, outcome.rc), ("FAIL", 3))
        self.assertEqual(outcome.note, "processes survived cleanup: 7")

    def test_survivors_do_not_hide_a_timeout(self):
        runner = self.survivor_runner([7])
        runner.timeout = 0.5
        outcome = runner.run_target(self.step("slow", ["sleep", "30"]))
        self.assertEqual(outcome.result, "TIMEOUT")
        self.assertIn("processes survived cleanup: 7", outcome.note)

    def test_no_survivors_leave_a_passing_target_passing(self):
        outcome = self.survivor_runner([]).run_target(self.step("a"))
        self.assertEqual((outcome.result, outcome.note), ("PASS", ""))

    def test_main_exits_1_when_cleanup_leaves_survivors(self):
        with mock.patch.object(ws.Runner, "sweep", lambda self, target=None: [99]):
            status, out, _ = self.main_with([self.step("a")])
        self.assertEqual(status, 1)
        self.assertIn("processes survived cleanup: 99", out)


HOLDER_CHILD = """\
import fcntl, os, sys, time
path = sys.argv[1]
fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
fcntl.flock(fd, fcntl.LOCK_EX)
open(path + ".holder", "w").write("pid=%d\\nwho=tester@box\\ncwd=/some/where\\nstarted_utc=2026-11-05T01:02:03Z\\n" % os.getpid())
print("ready", flush=True)
time.sleep(600)
"""


class FullRunLockTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="wscheck-lock-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.lock = self.tmp / "all.lock"
        self.holder_file = self.tmp / "all.lock.holder"
        env = mock.patch.dict(os.environ, {"WSCHECK_LOCK": str(self.lock), "PBA_LEDGER": "off"})
        env.start()
        self.addCleanup(env.stop)
        self.children = []
        self.addCleanup(self.reap_children)
        self.started = []

    def reap_children(self):
        for child in self.children:
            if child.poll() is None:
                child.kill()
            child.wait()
            child.stdout.close()

    def hold(self):
        child = subprocess.Popen([sys.executable, "-c", HOLDER_CHILD, str(self.lock)], stdout=subprocess.PIPE, text=True)
        self.children.append(child)
        self.assertEqual(child.stdout.readline().strip(), "ready")
        return child

    def run_main(self, args, lock_wait=None):
        def execute(run, selected):
            self.started.extend(t.name for t in selected)
            return [ws.Outcome(t, "PASS") for t in selected]

        targets = [ws.Target("a", ["true"], "step")]
        out, err = io.StringIO(), io.StringIO()
        extra = {"WSCHECK_LOCK_WAIT": str(lock_wait)} if lock_wait is not None else {}
        (self.tmp / "logs").mkdir(exist_ok=True)
        with contextlib.ExitStack() as stack, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            stack.enter_context(mock.patch.dict(os.environ, extra))
            stack.enter_context(mock.patch.object(ws, "select_targets", return_value=targets))
            stack.enter_context(mock.patch.object(ws, "preflight", return_value=0))
            stack.enter_context(mock.patch.object(ws, "LOCK_POLL", 0.02))
            stack.enter_context(mock.patch.object(ws.tempfile, "mkdtemp", return_value=str(self.tmp / "logs")))
            stack.enter_context(mock.patch.object(ws.Run, "execute", execute))
            status = ws.main(args)
        return status, out.getvalue(), err.getvalue()

    def lock_status_first_line(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(ws.main(["--lock-status"]), 0)
        return out.getvalue().splitlines()[0]

    def test_a_second_full_run_waits_for_the_holder_and_runs_after_release(self):
        child = self.hold()
        seen_before_release = []

        def release():
            seen_before_release.extend(self.started)
            child.kill()

        timer = threading.Timer(0.6, release)
        begun = time.monotonic()
        timer.start()
        self.addCleanup(timer.cancel)
        status, out, _ = self.run_main(["--all"], lock_wait=30)
        timer.join()
        self.assertGreaterEqual(time.monotonic() - begun, 0.5)
        self.assertEqual(seen_before_release, [])
        self.assertEqual(status, 0)
        self.assertEqual(self.started, ["a"])
        self.assertEqual(out.count("full run busy"), 1)
        self.assertIn(f"pid {child.pid}", out)
        self.assertIn("tester@box", out)
        self.assertIn("/some/where", out)
        self.assertIn("waiting up to 30 s", out)

    def test_timeout_exits_75_and_runs_nothing(self):
        self.hold()
        status, out, _ = self.run_main(["--all"], lock_wait=1)
        self.assertEqual(status, 75)
        self.assertEqual(self.started, [])
        self.assertEqual(out.count("full run busy"), 1)

    def test_a_bare_run_is_a_full_run(self):
        self.hold()
        status, _, _ = self.run_main([], lock_wait=0.2)
        self.assertEqual(status, 75)
        self.assertEqual(self.started, [])

    def test_changed_and_target_do_not_take_the_lock(self):
        self.hold()
        for args in (["--target", "a"], ["--changed"]):
            self.started.clear()
            status, out, _ = self.run_main(args, lock_wait=0.2)
            self.assertEqual(status, 0, args)
            self.assertEqual(self.started, ["a"])
            self.assertNotIn("busy", out)

    def test_list_does_not_take_the_lock(self):
        self.hold()
        status, out, _ = self.run_main(["--list"], lock_wait=0.2)
        self.assertEqual(status, 0)
        self.assertNotIn("busy", out)

    def test_lock_status_free_then_busy_with_holder_fields(self):
        self.assertEqual(self.lock_status_first_line(), "free")
        child = self.hold()
        line = self.lock_status_first_line()
        self.assertTrue(line.startswith("busy "), line)
        for field in (f"pid {child.pid}", "tester@box", "/some/where", "2026-11-05T01:02:03Z"):
            self.assertIn(field, line)
        child.kill()
        child.wait()
        self.assertEqual(self.lock_status_first_line(), "free")

    def test_lock_status_via_the_script(self):
        proc = subprocess.run([sys.executable, str(WSCHECK_PATH), "--lock-status"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout.splitlines()[0], "free")

    def test_the_holder_file_is_written_during_the_run_and_gone_afterwards(self):
        seen = {}

        def execute(run, selected):
            seen["holder"] = self.holder_file.read_text()
            seen["status"] = self.lock_status_first_line()
            return [ws.Outcome(t, "PASS") for t in selected]

        (self.tmp / "logs").mkdir()
        targets = [ws.Target("a", ["true"], "step")]
        with contextlib.ExitStack() as stack, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            stack.enter_context(mock.patch.object(ws.Run, "execute", execute))
            stack.enter_context(mock.patch.object(ws, "select_targets", return_value=targets))
            stack.enter_context(mock.patch.object(ws, "preflight", return_value=0))
            stack.enter_context(mock.patch.object(ws.tempfile, "mkdtemp", return_value=str(self.tmp / "logs")))
            self.assertEqual(ws.main(["--all"]), 0)
        self.assertIn(f"pid={os.getpid()}", seen["holder"])
        for key in ("who=", "cwd=", "started_utc="):
            self.assertIn(key, seen["holder"])
        self.assertTrue(seen["status"].startswith("busy"), seen["status"])
        self.assertFalse(self.holder_file.exists())
        self.assertEqual(self.lock_status_first_line(), "free")

    def test_the_lock_is_released_when_the_holder_is_killed(self):
        child = self.hold()
        os.kill(child.pid, signal.SIGKILL)
        child.wait()
        status, _, _ = self.run_main(["--all"], lock_wait=0.5)
        self.assertEqual(status, 0)
        self.assertEqual(self.started, ["a"])

    def test_a_bad_lock_wait_exits_2_before_waiting_or_running(self):
        self.hold()
        for value in ("nan", "NaN", "inf", "-inf", "-1", "-0.5", "abc", ""):
            self.started.clear()
            begun = time.monotonic()
            status, out, err = self.run_main(["--all"], lock_wait=value)
            self.assertEqual(status, 2, value)
            self.assertLess(time.monotonic() - begun, 5, value)
            self.assertEqual(self.started, [], value)
            self.assertNotIn("busy", out, value)
            self.assertIn("WSCHECK_LOCK_WAIT", err, value)

    def test_a_lock_wait_of_zero_tries_once(self):
        self.hold()
        status, out, _ = self.run_main(["--all"], lock_wait=0)
        self.assertEqual(status, 75)
        self.assertEqual(self.started, [])
        self.assertEqual(out.count("full run busy"), 1)

    # lock handoff: a parent that holds the lock starts wscheck with the locked fd inherited and WSCHECK_LOCK_FD
    TAKE_CHILD = """\\
import importlib.machinery, importlib.util, sys
loader = importlib.machinery.SourceFileLoader("wscheck_under_test", sys.argv[1])
spec = importlib.util.spec_from_loader("wscheck_under_test", loader)
ws = importlib.util.module_from_spec(spec)
loader.exec_module(ws)
ws.LOCK_POLL = 0.02
lock = []
status = ws.take_full_lock(lock)
print("status", status, "owns", len(lock), flush=True)
sys.exit(status)
"""

    def take_in_child(self, fd=None, pass_fds=(), lock_wait="0.5"):
        env = dict(os.environ, WSCHECK_LOCK_WAIT=lock_wait)
        env.pop("WSCHECK_LOCK_FD", None)
        if fd is not None:
            env["WSCHECK_LOCK_FD"] = str(fd)
        begun = time.monotonic()
        proc = subprocess.run([sys.executable, "-c", self.TAKE_CHILD, str(WSCHECK_PATH)], env=env, pass_fds=pass_fds,
                              capture_output=True, text=True, timeout=60)
        return proc, time.monotonic() - begun

    def test_a_verified_inherited_lock_fd_runs_at_once_without_taking_or_releasing(self):
        fd = os.open(self.lock, os.O_RDWR | os.O_CREAT, 0o666)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.holder_file.write_text("pid=1\nwho=parent@box\ncwd=/x\nstarted_utc=t\n")
        proc, seconds = self.take_in_child(fd, pass_fds=(fd,), lock_wait="30")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("status 0 owns 0", proc.stdout)
        self.assertNotIn("busy", proc.stdout)
        self.assertLess(seconds, 10)
        self.assertTrue(self.holder_file.exists())
        self.assertTrue(self.lock_status_first_line().startswith("busy"))

    def test_a_forged_fd_of_another_file_is_ignored_and_the_run_waits(self):
        self.hold()
        other = self.tmp / "other"
        other.write_text("x")
        fd = os.open(other, os.O_RDWR)
        self.addCleanup(os.close, fd)
        proc, _ = self.take_in_child(fd, pass_fds=(fd,))
        self.assertEqual(proc.returncode, 75, proc.stderr)
        self.assertEqual(proc.stdout.count("full run busy"), 1)

    def test_a_lock_file_fd_of_a_process_that_does_not_hold_the_lock_is_ignored(self):
        self.hold()
        fd = os.open(self.lock, os.O_RDWR)
        self.addCleanup(os.close, fd)
        proc, _ = self.take_in_child(fd, pass_fds=(fd,))
        self.assertEqual(proc.returncode, 75, proc.stderr)
        self.assertEqual(proc.stdout.count("full run busy"), 1)

    def test_a_variable_naming_a_closed_or_malformed_fd_is_ignored(self):
        self.hold()
        for value in ("987", "-1", "abc", "99999999999999999999"):
            proc, _ = self.take_in_child(value, lock_wait="0.2")
            self.assertEqual(proc.returncode, 75, (value, proc.stderr))

    def test_a_stale_variable_with_a_free_lock_takes_it_normally(self):
        proc, _ = self.take_in_child(987, lock_wait="0.2")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("owns 1", proc.stdout)


class NestedRunTest(unittest.TestCase):
    """This file runs as a target below a batch check that holds the real lock: it must neither wait for it nor pass its fd on."""

    def test_a_target_environment_has_no_lock_fd_even_when_wscheck_was_started_with_one(self):
        with mock.patch.dict(os.environ, {"WSCHECK_LOCK_FD": "7"}):
            self.assertNotIn("WSCHECK_LOCK_FD", ws.child_env())
        self.assertNotIn("WSCHECK_LOCK_FD", ws.child_env({"WSCHECK_LOCK_FD": "7", "PATH": "/usr/bin"}))

    def test_full_run_tests_do_not_wait_while_another_process_holds_the_default_lock(self):
        with tempfile.TemporaryDirectory(prefix="wscheck-xdg-") as xdg:
            default = os.path.join(xdg, "phone-agent-wscheck-all.lock")
            holder = subprocess.Popen([sys.executable, "-c", HOLDER_CHILD, default], stdout=subprocess.PIPE, text=True)
            self.addCleanup(holder.stdout.close)
            self.addCleanup(holder.wait)
            self.addCleanup(holder.kill)
            self.assertEqual(holder.stdout.readline().strip(), "ready")
            env = dict(os.environ, XDG_RUNTIME_DIR=xdg, WSCHECK_LOCK_WAIT="3600")
            env.pop("WSCHECK_LOCK", None)
            env.pop("WSCHECK_LOCK_FD", None)
            begun = time.monotonic()
            proc = subprocess.run([sys.executable, "-m", "unittest", "test_wscheck.FailClosedTest", "test_wscheck.FullRunLockTest"],
                                  cwd=str(pathlib.Path(__file__).resolve().parent), env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertLess(time.monotonic() - begun, 60)


class TableTest(unittest.TestCase):
    def test_table_is_sorted_by_seconds_and_totals_count_skips_and_failures(self):
        def outcome(name, result, seconds, ran, skipped, failures, errors):
            return ws.Outcome(ws.Target(name, [], "unit"), result, seconds=seconds, ran=ran, skipped=skipped, failures=failures, errors=errors)

        outcomes = [outcome("quick", "PASS", 1.0, 5, 1, 0, 0), outcome("slow", "FAIL", 90.0, 10, 2, 1, 1), outcome("mid", "PASS", 30.0, 3, 0, 0, 0)]
        lines = ws.format_table(outcomes)
        self.assertEqual([line.split()[-1] for line in lines[1:]], ["slow", "mid", "quick"])
        totals = ws.format_totals(outcomes, wall=95.0, jobs=4)
        self.assertIn("3 targets: 2 passed, 1 not passed", totals)
        self.assertIn("tests run 18, skipped 3, failures 1, errors 1", totals)
        self.assertIn("wall 95.0s", totals)


if __name__ == "__main__":
    unittest.main()
