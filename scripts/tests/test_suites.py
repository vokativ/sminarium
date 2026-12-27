"""Tests for the result classes of lab/android-auth-lab/run_suite.py and lab/linux-vm/vm_suite.py: QUOTA vs FAIL, the
summary line and exit code, and the first row's INSTALLED_APK_SHA256 (and VM harness versions). The app runner is
driven through a fake adb; the VM runner through a fake SSH object. No device, no VM.

Run: python3 -m unittest discover -s scripts/tests
"""
import argparse
import contextlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from common import REPO, FakeAdbCase

sys.path.insert(0, str(REPO / "lab" / "android-auth-lab"))
sys.path.insert(0, str(REPO / "lab" / "linux-vm"))
import run_suite  # noqa: E402
import vm_suite  # noqa: E402
results_ledger = run_suite.results_ledger


def setUpModule():
    """The runners are driven in-process here: no fake run may reach the real ledger. Tests that look at the ledger point it at a temporary file."""
    patcher = mock.patch.dict(os.environ, {"PBA_LEDGER": "off"})
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


SESSION = "20261020T100010Z-codex-edit"
QUOTA_TEXTS = ["You've hit your usage limit. Try again at 3:40 PM.", "Error: rate limit reached for gpt-6-luna", "rate limit exceeded",
               "quota exceeded for this project", "status: RESOURCE_EXHAUSTED", "usage_limit_reached", "insufficient_quota",
               "Error: 429 Too Many Requests", "You have reached your usage limits.", "ERROR: You've hit your usage limit. Try again later.",
               "You exceeded your current quota", "status 429",
               # Genuine messages from the saved suite results (suite-main75-testmodels-2026-10-19.jsonl): Pi and OMP.
               "The ChatGPT user has reached their Subscription Sharing usage limit. Ask the user to try again after their usage limit resets or use an API key instead.\n",
               "Working...\nCodex error event: The usage limit has been reached (code=usage_limit_reached)\n"]
COUNTEREXAMPLES = ["Fetched page: HTTP Too Many Requests\nDONE", "Fetched page: HTTP 429 Too Many Requests\nDONE",
                   "Traceback (most recent call last):\nKeyError: usage limit", "KeyError: usage limit reached",
                   "Exception: quota exceeded", "HTTP/1.1 429 Too Many Requests",
                   "usage limit reached; panic: broken", "usage limit reached; RuntimeException: broken", "usage limit reached; KeyError: broken"]
NOT_QUOTA_TEXTS = ["curl: (22) The requested URL returned error: 429", "Processed 429 files, 3 failed", "429", "quota", "the rate of change",
                   "limit", "Traceback: KeyError 'result'", "connection reset by peer", "The task has no usage limitation.", "usage limit", "rate limit",
                   "Too Many Requests", "too many requests are handled by this server"]


def app_status(tail, **fields):
    return {"state": "exited", "result": "FAIL", "exit_code": 1, "verify": {"pass": False}, "screen_tail": tail,
            "started_utc": "2026-10-20T10:00:10Z", "finished_utc": "2026-10-20T10:01:10Z", **fields}


class SharedHelpersTest(unittest.TestCase):
    def test_pattern_matches_quota_phrases_only(self):
        for text in QUOTA_TEXTS:
            self.assertEqual(run_suite.classify_quota("FAIL", text, True, 1), ("QUOTA", True), text)
        for text in NOT_QUOTA_TEXTS:
            self.assertEqual(run_suite.classify_quota("FAIL", text, True, 1), ("FAIL", False), text)

    def test_quota_text_is_not_a_quota_result_unless_the_run_is_clean_or_it_failed(self):
        self.assertEqual(run_suite.classify_quota("FAIL", "usage limit reached", False, 1), ("FAIL", True))
        self.assertEqual(run_suite.classify_quota("PASS", "usage limit reached", True, 1), ("PASS", False))
        self.assertEqual(run_suite.classify_quota("ERROR", "usage limit reached", True, 1), ("ERROR", False))

    def test_quota_needs_a_normal_exit_code(self):
        for code in (0, 1, 2, 127):
            self.assertEqual(run_suite.classify_quota("FAIL", "usage limit reached", True, code), ("QUOTA", True), code)
        for code in (128, 130, 137, 139, 255, -1, None, True, "1"):  # a crash or kill, an unknown code
            self.assertEqual(run_suite.classify_quota("FAIL", "earlier: usage limit reached\nSegmentation fault", True, code), ("FAIL", True), code)

    def test_quota_text_must_end_the_output_with_nothing_crash_like_after_it(self):
        provider = "You've hit your usage limit. Upgrade to Pro or try again at 3:40 PM."
        counterexamples = (
            "Fetched documentation: HTTP Too Many Requests\nTraceback: KeyError: result",  # a page, then a real failure
            "The task has no usage limitation.\nTraceback: KeyError: result",  # not a quota phrase at all
            "rate limit exceeded\nTraceback (most recent call last):\n  File x\nKeyError: 'result'",
            "usage limit reached\nthread 'main' panicked\npanic: runtime error: index out of range",
            "quota exceeded\njava.lang.NullPointerException: x",
            "error: 429 Too Many Requests (a fetched page)\n" + "ordinary output line\n" * 3,  # earlier than the last 3 lines
        )
        for text in counterexamples:
            self.assertEqual(run_suite.classify_quota("FAIL", text, True, 1)[0], "FAIL", text)
        self.assertEqual(run_suite.classify_quota("FAIL", "The task has no usage limitation.\nTraceback: KeyError: result", True, 1), ("FAIL", False))
        self.assertEqual(run_suite.classify_quota("FAIL", "Fetched documentation: HTTP Too Many Requests\nTraceback: KeyError: result", True, 1), ("FAIL", False))
        genuine = (provider, "starting\n" + provider, "log\n" * 10 + provider + "\nsession ended\nbye\n\n",
                   "ERROR: RateLimit\nstatus: RESOURCE_EXHAUSTED", "java.lang.IllegalStateException: boom\n" + "x\n" * 5 + provider)
        for text in genuine:
            self.assertEqual(run_suite.classify_quota("FAIL", text, True, 1), ("QUOTA", True), text)

    def test_task_content_and_exception_text_are_never_quota(self):
        for exit_code in (0, 1):
            for text in COUNTEREXAMPLES:
                self.assertEqual(run_suite.classify_quota("FAIL", text, True, exit_code)[0], "FAIL", text)
                self.assertFalse(run_suite.quota_ends_the_output(text), text)

    def test_soak_uses_the_same_pattern(self):
        soak = (REPO / "lab" / "linux-vm" / "soak.py").read_text()
        self.assertIn('QUOTA_PATTERN = re.compile(r"' + run_suite.QUOTA_PATTERN.pattern + '", re.I)', soak)

    def test_summary_line(self):
        rows = [{"result": r} for r in ("PASS", "PASS", "FAIL", "QUOTA", "NOT_STARTED")]
        self.assertEqual(run_suite.summary_line(rows), "PASS 2  FAIL 1  QUOTA 1  ERROR 0  NOT_STARTED 1  (QUOTA = not tested)")
        self.assertEqual(run_suite.summary_line([]), "PASS 0  FAIL 0  QUOTA 0  ERROR 0  (QUOTA = not tested)")

    def test_vm_suite_shares_the_app_runners_helpers(self):
        self.assertIs(vm_suite.run_suite.QUOTA_PATTERN, run_suite.QUOTA_PATTERN)


class AppRunnerTest(FakeAdbCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, self.env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        sleeper = mock.patch.object(run_suite.time, "sleep")
        sleeper.start()
        self.addCleanup(sleeper.stop)
        self.sessions = f"data/{run_suite.PACKAGE}/files/sessions"
        self.put(f"{self.sessions}/latest", "20261020T090000Z-old")

    def launch_creates(self, status):
        self.put("new_status.json", json.dumps(status))
        hook = self.put("on_launch", f"""#!/bin/bash
S="$FAKE_ADB_DIR/{self.sessions}"
mkdir -p "$S/{SESSION}"
cp "$FAKE_ADB_DIR/new_status.json" "$S/{SESSION}/status.json"
printf '%s' "{SESSION}" > "$S/latest"
""")
        hook.chmod(0o755)

    def run_task(self, status):
        self.launch_creates(status)
        return run_suite.run_task("codex", {"model": "m"}, "edit", 5)

    def test_quota_text_in_a_cleanly_ended_failure_is_quota(self):
        row = self.run_task(app_status("... You've hit your usage limit. Upgrade or try again later.\n"))
        self.assertEqual(row["result"], "QUOTA")
        self.assertTrue(row["quota_text"])
        self.assertEqual((row["session"], row["exit"], row["seconds"]), (SESSION, 1, 60))

    def test_quota_text_in_the_error_field_is_quota_too(self):
        self.assertEqual(self.run_task(app_status("", error="429 Too Many Requests"))["result"], "QUOTA")

    def test_ordinary_failure_stays_fail(self):
        row = self.run_task(app_status("Traceback (most recent call last): KeyError\n"))
        self.assertEqual(row["result"], "FAIL")
        self.assertNotIn("quota_text", row)

    def test_bare_429_in_unrelated_text_stays_fail(self):
        row = self.run_task(app_status("curl: (22) The requested URL returned error: 429\nprocessed 429 files\n"))
        self.assertEqual(row["result"], "FAIL")
        self.assertNotIn("quota_text", row)

    def test_quota_text_with_a_timeout_a_survivor_or_a_verify_error_stays_fail(self):
        for extra in ({"timed_out": True}, {"surviving_processes": ["123 sleep"]}, {"verify": {"pass": False, "error": "cannot read the files"}},
                      {"state": "failed"}):
            with self.subTest(extra=extra):
                self.put(f"{self.sessions}/latest", "20261020T090000Z-old")
                row = self.run_task(app_status("usage limit reached", **extra))
                self.assertEqual(row["result"], "FAIL")
                self.assertTrue(row["quota_text"])

    def test_quota_text_with_a_crash_or_kill_exit_stays_fail(self):
        for code in (139, 137, 134, -1):
            with self.subTest(exit_code=code):
                self.put(f"{self.sessions}/latest", "20261020T090000Z-old")
                row = self.run_task(app_status("usage limit reached earlier\nSegmentation fault", exit_code=code))
                self.assertEqual(row["result"], "FAIL")
                self.assertTrue(row["quota_text"])
                self.assertEqual(row["exit"], code)

    def test_task_content_and_exception_text_stay_fail(self):
        for text in COUNTEREXAMPLES:
            with self.subTest(text=text):
                self.put(f"{self.sessions}/latest", "20261020T090000Z-old")
                self.assertEqual(self.run_task(app_status(text, exit_code=0))["result"], "FAIL")

    def test_quota_lookalikes_followed_by_a_real_failure_stay_fail(self):
        for tail in ("Fetched documentation: HTTP Too Many Requests\nTraceback: KeyError: result", "The task has no usage limitation.\nTraceback: KeyError: result"):
            with self.subTest(tail=tail):
                self.put(f"{self.sessions}/latest", "20261020T090000Z-old")
                self.assertEqual(self.run_task(app_status(tail))["result"], "FAIL")

    def test_a_pass_stays_a_pass(self):
        row = self.run_task(app_status("the docs mention a usage limit", result="PASS", exit_code=0, verify={"pass": True}))
        self.assertEqual(row["result"], "PASS")

    def run_all(self, outcomes, **env):
        output = self.dir / "results.jsonl"
        arguments = argparse.Namespace(harness=["codex"], task=["edit", "shell", "search"], timeout=5, output=str(output))
        rows = []
        with mock.patch.dict(os.environ, env), mock.patch.object(run_suite, "run_task", side_effect=outcomes), contextlib.redirect_stdout(io.StringIO()):
            run_suite.run_all(arguments, rows)
        return [json.loads(line) for line in output.read_text().splitlines()]

    def test_first_row_carries_the_verified_apk_hash_and_only_the_first(self):
        outcomes = [{"result": "PASS", "seconds": 1}] * 3
        rows = self.run_all(outcomes, INSTALLED_APK_SHA256="ab" * 32)
        self.assertEqual([r.get("installed_apk_sha256") for r in rows], ["ab" * 32, None, None])
        # The existing keys are all still there.
        self.assertEqual({"harness", "label", "task", "result", "seconds"} - set(rows[0]), set())

    def test_no_hash_key_when_the_variable_is_not_set(self):
        os.environ.pop("INSTALLED_APK_SHA256", None)
        rows = self.run_all([{"result": "PASS"}] * 3)
        self.assertTrue(all("installed_apk_sha256" not in r for r in rows))

    def test_every_row_has_utc_and_goes_to_the_ledger_with_the_apk_sha(self):
        ledger = self.dir / "ledger.jsonl"
        outcomes = [{"result": "PASS", "seconds": 1}, {"result": "FAIL", "seconds": 2}, {"result": "PASS", "seconds": 3}]
        rows = self.run_all(outcomes, PBA_LEDGER=str(ledger), INSTALLED_APK_SHA256="ab" * 32)
        entries = results_ledger.read(ledger)
        self.assertEqual(len(entries), 3)
        for row, entry, (result, seconds) in zip(rows, entries, (("PASS", 1), ("FAIL", 2), ("PASS", 3))):
            self.assertRegex(row["utc"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
            self.assertEqual((entry["backend"], entry["runner"], entry["harness"], entry["task"], entry["result"], entry["seconds"]),
                             ("app", "run_suite", "codex", row["task"], result, seconds))
            self.assertEqual(entry["build"], {"apk_sha256": "ab" * 32}, "every ledger row names the build, not only the first result row")
            self.assertEqual((entry["file"], entry["utc"]), (str(self.dir / "results.jsonl"), row["utc"]))

    def test_the_ledger_build_is_empty_without_the_verified_hash(self):
        ledger = self.dir / "ledger.jsonl"
        os.environ.pop("INSTALLED_APK_SHA256", None)
        self.run_all([{"result": "PASS"}] * 3, PBA_LEDGER=str(ledger))
        self.assertEqual([e["build"] for e in results_ledger.read(ledger)], [{}, {}, {}])

    def test_ledger_off_writes_nothing_but_the_rows_still_have_utc(self):
        default = self.dir / "default-ledger.jsonl"
        with mock.patch.object(results_ledger, "DEFAULT", default):
            rows = self.run_all([{"result": "PASS"}] * 3, PBA_LEDGER="off")
        self.assertFalse(default.exists())
        self.assertTrue(all(r["utc"] for r in rows))

    def test_a_ledger_error_is_a_warning_and_never_changes_the_exit_code(self):
        (self.dir / "file").write_text("x")
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"PBA_LEDGER": str(self.dir / "file" / "ledger.jsonl")}), mock.patch("sys.stderr", err):
            code, out = self.main(["PASS", "PASS"])
        self.assertEqual(code, 0)
        self.assertIn("warning: ledger:", err.getvalue())

    def main(self, results):
        with mock.patch.object(sys, "argv", ["run_suite.py", "--output", str(self.dir / "o.jsonl"), "--harness", "codex", "--task", "edit", "--task", "shell"]), \
             mock.patch.object(run_suite, "keep_awake", return_value={}), mock.patch.object(run_suite, "restore"), \
             mock.patch.object(run_suite, "run_task", side_effect=[{"result": r} for r in results]), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            code = run_suite.main()
        return code, out.getvalue()

    def test_main_exit_code_and_summary(self):
        code, out = self.main(["PASS", "PASS"])
        self.assertEqual(code, 0)
        self.assertIn("PASS 2  FAIL 0  QUOTA 0  ERROR 0  (QUOTA = not tested)", out)
        for results in (["PASS", "QUOTA"], ["PASS", "FAIL"], ["PASS", "NOT_STARTED"]):
            code, out = self.main(results)
            self.assertEqual(code, 1, results)
        code, out = self.main(["PASS", "QUOTA"])
        self.assertIn("PASS 1  FAIL 0  QUOTA 1  ERROR 0  (QUOTA = not tested)", out)


class FakeVM:
    """Stands in for vm_suite.VM: serves the harness log and an empty work directory, and the --version call."""
    user = "agent"

    def __init__(self, log="", versions=""):
        self.log, self.versions, self.calls = log, versions, []

    def run(self, command, stdin=None, timeout=None):
        self.calls.append(command)
        out = b""
        if command.startswith("tail -c"):
            out = self.log.encode()
        elif command.startswith("tar -C"):
            out = vm_suite.tar_bytes({})
        elif "--version" in command:
            out = self.versions.encode()
        return mock.Mock(returncode=0, stdout=out, stderr=b"")


class VmRunnerTest(unittest.TestCase):
    def run_one(self, log, *, exit_code=1, timed_out=False, survivors=(), cleanup="none", verify=None):
        verdict = verify if verify is not None else {"pass": False}
        with mock.patch.object(vm_suite, "make_task", return_value=("prompt", {}, lambda work: verdict)), \
             mock.patch.object(vm_suite, "run_scoped", return_value=(exit_code, timed_out, list(survivors), cleanup, None)):
            return vm_suite.run_one(FakeVM(log), "codex", "edit", 60, None)

    def test_quota_text_is_quota(self):
        record = self.run_one("ERROR: You've hit your usage limit. Try again later.\n")
        self.assertEqual(record["result"], "QUOTA")
        self.assertTrue(record["quota_text"])
        self.assertIn("usage limit", record["log_tail"])

    def test_ordinary_failure_stays_fail(self):
        record = self.run_one("Traceback: something broke\n")
        self.assertEqual(record["result"], "FAIL")
        self.assertNotIn("quota_text", record)
        self.assertIn("something broke", record["log_tail"])

    def test_bare_429_in_unrelated_text_stays_fail(self):
        record = self.run_one("found 429 matches; GET /x returned 429\n")
        self.assertEqual(record["result"], "FAIL")
        self.assertNotIn("quota_text", record)

    def test_quota_text_with_an_unclean_run_stays_fail(self):
        for kwargs in ({"timed_out": True}, {"survivors": ["12 sleep"], "cleanup": "killed"}, {"cleanup": "unlisted"},
                       {"verify": {"pass": False, "error": "fetching failed"}}):
            with self.subTest(kwargs=kwargs):
                record = self.run_one("rate limit exceeded", **kwargs)
                self.assertEqual(record["result"], "FAIL")
                self.assertTrue(record["quota_text"])

    def test_quota_text_with_a_crash_or_kill_exit_stays_fail(self):
        for code in (139, 137, 134, -1):
            with self.subTest(exit_code=code):
                record = self.run_one("rate limit exceeded\nSegmentation fault (core dumped)\n", exit_code=code)
                self.assertEqual(record["result"], "FAIL")
                self.assertTrue(record["quota_text"])
                self.assertEqual(record["exit"], code)

    def test_quota_text_from_a_page_early_in_the_log_stays_fail(self):
        record = self.run_one("fetched: HTTP 429 Too Many Requests\n" + "ordinary output line\n" * 100)
        self.assertEqual(record["result"], "FAIL")
        self.assertTrue(record["quota_text"])

    def test_task_content_and_exception_text_stay_fail(self):
        for text in COUNTEREXAMPLES:
            for exit_code in (0, 1):
                with self.subTest(text=text, exit_code=exit_code):
                    self.assertEqual(self.run_one(text + "\n", exit_code=exit_code)["result"], "FAIL")

    def test_quota_lookalikes_followed_by_a_real_failure_stay_fail(self):
        for log in ("Fetched documentation: HTTP Too Many Requests\nTraceback: KeyError: result\n", "The task has no usage limitation.\nTraceback: KeyError: result\n"):
            with self.subTest(log=log):
                self.assertEqual(self.run_one(log, exit_code=1)["result"], "FAIL")

    def test_a_pass_does_not_read_the_log(self):
        vm = FakeVM("usage limit")
        with mock.patch.object(vm_suite, "make_task", return_value=("p", {}, lambda work: {"pass": True})), \
             mock.patch.object(vm_suite, "run_scoped", return_value=(0, False, [], "none", None)):
            record = vm_suite.run_one(vm, "codex", "edit", 60, None)
        self.assertEqual(record["result"], "PASS")
        self.assertFalse(any(c.startswith("tail -c") for c in vm.calls))

    def test_keys_stay_backward_compatible(self):
        record = self.run_one("x")
        self.assertEqual({"id", "harness", "task", "result", "exit", "timed_out", "survivors", "cleanup", "seconds", "verify"} - set(record), set())

    def probe(self, stdout, returncode=0):
        return vm_suite.harness_version(mock.Mock(run=mock.Mock(return_value=mock.Mock(returncode=returncode, stdout=stdout.encode(), stderr=b""))), "codex")

    def test_harness_version_is_read_only_from_a_clean_probe(self):
        self.assertEqual(vm_suite.harness_version(FakeVM(versions="RC=0\ncodex-cli 1.2.3\n"), "codex"), ("codex-cli 1.2.3", None))
        self.assertEqual(self.probe("RC=0\n2.0.1 (Claude Code)\n"), ("2.0.1 (Claude Code)", None))
        # the probe's script captures its exit status before anything is piped
        script = FakeVM(versions="RC=0\nx 1.0\n")
        vm_suite.harness_version(script, "codex")
        self.assertIn("rc=$?", script.calls[0])

    def test_harness_version_missing_command_is_null_with_a_reason(self):
        version, reason = self.probe("RC=127\nbash: codex: command not found 1.0\n")
        self.assertIsNone(version)
        self.assertIn("127", reason)

    def test_harness_version_nonzero_probe_exit_with_partial_stdout(self):
        version, reason = self.probe("RC=1\ncodex 1.2.3 then it crashed\n")
        self.assertIsNone(version)
        self.assertIn("exited with 1", reason)

    def test_harness_version_timeout_message_is_not_a_version(self):
        version, reason = self.probe("RC=124\nTerminated\n")
        self.assertIsNone(version)
        self.assertIn("124", reason)

    def test_harness_version_ssh_failure_with_partial_output(self):
        version, reason = self.probe("RC=0\ncodex 1.2.3\n", returncode=255)
        self.assertIsNone(version)
        self.assertIn("ssh exited 255", reason)
        for error in (OSError, subprocess.TimeoutExpired("ssh", 60)):
            failed = vm_suite.harness_version(mock.Mock(run=mock.Mock(side_effect=error)), "codex")
            self.assertEqual(failed[0], None)
            self.assertIn("over SSH failed", failed[1])

    def test_harness_version_that_looks_like_no_version_is_null(self):
        for stdout in ("RC=0\n", "RC=0\ncodex: something went wrong\n", "", "RC=0\n" + "1.0 " * 40 + "\n"):
            with self.subTest(stdout):
                self.assertIsNone(self.probe(stdout)[0])

    def main(self, results, **env):
        output = self.out = self.tmp / "vm.jsonl"
        queue = [{"harness": "codex", "task": "edit", "result": r, "cleanup": "none"} for r in results]
        fake = FakeVM(versions="RC=0\ncodex 1.0\n")
        argv = ["vm_suite.py", "--key", "k", "--output", str(output), "--harness", "codex", "--task", "edit", "--task", "shell"]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(vm_suite, "VM", return_value=fake), \
             mock.patch.object(vm_suite, "run_one", side_effect=queue), mock.patch.dict(os.environ, env), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            code = vm_suite.main()
        return code, out.getvalue(), [json.loads(line) for line in output.read_text().splitlines()]

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="vm-suite-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_main_summary_exit_code_and_first_row_context(self):
        code, out, rows = self.main(["PASS", "PASS"], INSTALLED_APK_SHA256="cd" * 32)
        self.assertEqual(code, 0)
        self.assertIn("PASS 2  FAIL 0  QUOTA 0  ERROR 0  (QUOTA = not tested)", out)
        self.assertEqual(rows[0]["installed_apk_sha256"], "cd" * 32)
        for row in rows:  # the versions are on every row, not only the first
            self.assertEqual(row["harness_version"], "codex 1.0")
            self.assertNotIn("harness_version_reason", row)
            self.assertIsNone(row["agentd_version"])
            self.assertIn("no agentd version", row["agentd_version_reason"])
        self.assertNotIn("installed_apk_sha256", rows[1])
        for results in (["PASS", "QUOTA"], ["PASS", "FAIL"], ["PASS", "ERROR"]):
            self.assertEqual(self.main(results)[0], 1, results)
        self.assertIn("QUOTA 1", self.main(["PASS", "QUOTA"])[1])

    def test_rows_have_utc_and_reach_the_ledger_with_the_harness_version(self):
        ledger = self.tmp / "ledger.jsonl"
        code, out, rows = self.main(["PASS", "FAIL"], PBA_LEDGER=str(ledger))
        entries = results_ledger.read(ledger)
        self.assertEqual([r["result"] for r in rows], ["PASS", "FAIL"])
        self.assertTrue(all(r["utc"] for r in rows))
        self.assertEqual([(e["backend"], e["runner"], e["harness"], e["result"], e["build"], e["file"], e["utc"]) for e in entries],
                         [("vm", "vm_suite", "codex", r["result"], {"harness_version": "codex 1.0"}, str(self.out), r["utc"]) for r in rows])

    def test_a_dead_forwarder_stops_the_run_with_a_forwarder_error_row(self):
        class Down(FakeVM):
            def run(self, command, stdin=None, timeout=None):
                if command == "true":
                    return mock.Mock(returncode=255, stdout=b"", stderr=b"Connection refused")
                return super().run(command, stdin, timeout)
        output = self.tmp / "down.jsonl"
        argv = ["vm_suite.py", "--key", "k", "--output", str(output), "--harness", "codex", "--task", "edit", "--task", "shell"]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(vm_suite, "VM", return_value=Down()), \
             mock.patch.object(vm_suite, "PROBE_RETRY_WAIT", 0), mock.patch.object(vm_suite, "run_one") as run_one, \
             contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(SystemExit, "does not answer before codex edit"):
            vm_suite.main()
        run_one.assert_not_called()
        rows = [json.loads(line) for line in output.read_text().splitlines()]
        self.assertEqual([(r["task"], r["result"], r["error"]) for r in rows], [("edit", "ERROR", "forwarder: ssh exited 255: Connection refused")])

    def test_the_version_is_read_before_each_task_so_an_update_between_tasks_shows(self):
        class Updating(FakeVM):
            def run(self, command, stdin=None, timeout=None):
                result = super().run(command, stdin, timeout)
                if "--version" in command:
                    result.stdout = f"RC=0\ncodex 1.{sum('--version' in c for c in self.calls)}\n".encode()
                return result
        output = self.tmp / "vm.jsonl"
        queue = [{"harness": "codex", "task": "edit", "result": "PASS", "cleanup": "none"} for _ in range(2)]
        argv = ["vm_suite.py", "--key", "k", "--output", str(output), "--harness", "codex", "--task", "edit", "--task", "shell"]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(vm_suite, "VM", return_value=Updating()), \
             mock.patch.object(vm_suite, "run_one", side_effect=queue), contextlib.redirect_stdout(io.StringIO()):
            vm_suite.main()
        self.assertEqual([json.loads(l)["harness_version"] for l in output.read_text().splitlines()], ["codex 1.1", "codex 1.2"])


    def test_failed_fetch_is_an_error_and_never_quota(self):
        class NoTar(FakeVM):
            def run(self, command, stdin=None, timeout=None):
                result = super().run(command, stdin, timeout)
                return mock.Mock(returncode=2, stdout=b"", stderr=b"tar: cannot open") if command.startswith("tar -C") else result
        for log in ("ordinary failure\n", "ERROR: You've hit your usage limit. Try again later.\n"):
            with mock.patch.object(vm_suite, "make_task", return_value=("p", {}, lambda work: {"pass": False})), \
                 mock.patch.object(vm_suite, "run_scoped", return_value=(1, False, [], "none", None)):
                record = vm_suite.run_one(NoTar(log), "codex", "edit", 60, None)
            self.assertEqual(record["result"], "FAIL", log)
            self.assertIn("tar exited 2", record["verify"]["error"])

    def provider_main(self, outcomes, harnesses, tasks=("edit", "shell", "search")):
        """outcomes: {(harness, task): result}; returns (exit code, output, rows, started cells)."""
        output, started = self.tmp / "p.jsonl", []
        def run_one(vm, harness, task, timeout, rng):
            started.append((harness, task))
            return {"harness": harness, "task": task, "result": outcomes.get((harness, task), "PASS"), "cleanup": "none", "seconds": 1.0}
        argv = ["vm_suite.py", "--key", "k", "--output", str(output)] + [a for h in harnesses for a in ("--harness", h)] + [a for t in tasks for a in ("--task", t)]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(vm_suite, "VM", return_value=FakeVM()), \
             mock.patch.object(vm_suite, "run_one", side_effect=run_one), contextlib.redirect_stdout(io.StringIO()) as out:
            code = vm_suite.main()
        return code, out.getvalue(), [json.loads(line) for line in output.read_text().splitlines()], started

    def test_provider_of_the_harnesses(self):
        self.assertEqual({h: run_suite.provider_of(c) for h, (_, c) in vm_suite.HARNESSES.items()},
                         {"codex": "chatgpt", "pi": "chatgpt", "claude": "claude", "agy": "google", "vibe": "mistral"})

    def test_quota_skips_the_rest_of_that_provider_only(self):
        code, out, rows, started = self.provider_main({("codex", "edit"): "QUOTA"}, ["codex", "pi", "claude"])
        self.assertEqual([h for h, _ in started if h in ("codex", "pi")], ["codex"])
        self.assertEqual([t for h, t in started if h == "claude"], ["edit", "shell", "search"])
        skipped = [r for r in rows if r.get("skipped")]
        self.assertEqual([(r["harness"], r["task"]) for r in skipped],
                         [("codex", "shell"), ("codex", "search"), ("pi", "edit"), ("pi", "shell"), ("pi", "search")])
        self.assertTrue(all(r["result"] == "QUOTA" and r["skipped"] == "provider exhausted" for r in skipped))
        self.assertEqual(len(rows), 9)
        self.assertEqual({"id", "harness", "task", "result", "exit", "timed_out", "survivors", "cleanup", "seconds", "verify"} - set(skipped[0]), set())
        self.assertIn("PASS 3  FAIL 0  QUOTA 6  ERROR 0  (QUOTA = not tested)", out)
        self.assertEqual(code, 1)

    def test_ordinary_failure_does_not_skip(self):
        code, out, rows, started = self.provider_main({("codex", "edit"): "FAIL"}, ["codex", "pi"])
        self.assertEqual(len(started), 6)
        self.assertFalse(any(r.get("skipped") for r in rows))
        self.assertEqual(code, 1)


class AppPausedTest(unittest.TestCase):
    """Owner decision D65: OMP is paused. The defaults list five harnesses, no OMP route is selectable, and naming one is refused."""

    def test_the_default_harnesses_are_the_five_without_omp(self):
        self.assertEqual(list(run_suite.HARNESSES), ["codex", "claude", "agy", "pi", "vibe"])
        self.assertEqual(run_suite.OPT_IN, {})
        self.assertEqual(run_suite.PAUSED_HARNESSES, {"omp"})
        self.assertEqual({v[1] for v in run_suite.DECLARED_HARNESSES.values()} - {v[1] for v in run_suite.HARNESSES.values()}, {"omp"})

    def test_naming_an_omp_route_is_a_clear_error_and_nothing_runs(self):
        for key in ("omp", "omp-claude", "omp-google"):
            with mock.patch.object(sys, "argv", ["run_suite.py", "--harness", key, "--output", "x.jsonl"]), \
                 mock.patch.object(run_suite, "keep_awake") as awake, contextlib.redirect_stderr(io.StringIO()) as err:
                with self.assertRaises(SystemExit) as stopped:
                    run_suite.main()
            self.assertEqual(stopped.exception.code, 2)
            self.assertIn("OMP is paused", err.getvalue())
            awake.assert_not_called()

    def test_run_all_refuses_an_omp_route_before_the_first_cell(self):
        arguments = argparse.Namespace(harness=["codex", "omp"], task=["edit"], timeout=5, output=os.devnull)
        with mock.patch.object(run_suite, "run_task") as run_task, self.assertRaisesRegex(ValueError, "OMP is paused"):
            run_suite.run_all(arguments, [])
        run_task.assert_not_called()

    def test_an_unknown_name_is_still_an_unknown_choice(self):
        with mock.patch.object(sys, "argv", ["run_suite.py", "--harness", "nope", "--output", "x.jsonl"]), \
             contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            run_suite.main()
        self.assertIn("invalid choice", err.getvalue())


class AppProviderSkipTest(unittest.TestCase):
    def setUp(self):
        # OMP is paused (D65): its routes are declared but in no table. The provider-skip logic is generic, so these tests put the OMP
        # routes back; AppPausedTest runs on the real tables.
        for name, tables in (("HARNESSES", run_suite.DECLARED_HARNESSES), ("OPT_IN", run_suite.DECLARED_OPT_IN)):
            patcher = mock.patch.object(run_suite, name, tables)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(run_suite, "PAUSED_HARNESSES", set())
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_all(self, outcomes, harnesses, tasks=("edit", "shell")):
        started = []
        def run_task(harness, extras, task, timeout):
            sent = lambda k, v: {**v[2], "model": run_suite.RUN_MODELS[k]} if k in run_suite.RUN_MODELS else v[2]   # the model the cell actually sends
            key = next(k for k, v in {**run_suite.HARNESSES, **run_suite.OPT_IN}.items() if v[1] == harness and sent(k, v) == extras)
            started.append((key, task))
            return {"session": "s", "result": outcomes.get((key, task), "PASS"), "exit": 0, "seconds": 1, "verify": None, "error": None, "tail": ""}
        directory = pathlib.Path(tempfile.mkdtemp(prefix="app-suite-test-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        output, rows = directory / "r.jsonl", []
        arguments = argparse.Namespace(harness=harnesses, task=list(tasks), timeout=5, output=str(output))
        with mock.patch.object(run_suite, "run_task", side_effect=run_task), contextlib.redirect_stdout(io.StringIO()):
            run_suite.run_all(arguments, rows)
        return [json.loads(line) for line in output.read_text().splitlines()], started, rows

    def test_provider_of_the_routes(self):
        routes = {**run_suite.DECLARED_HARNESSES, **run_suite.DECLARED_OPT_IN}
        self.assertEqual({k: run_suite.provider_of(v[2]["model"]) for k, v in routes.items()},
                         {"codex": "chatgpt", "pi": "chatgpt", "omp": "chatgpt", "claude": "claude", "agy": "google", "vibe": "mistral",
                          "omp-claude": "claude", "omp-google": "google"})

    def test_quota_skips_the_rest_of_that_provider_only_and_is_written(self):
        written, started, rows = self.run_all({("codex", "edit"): "QUOTA"}, ["codex", "omp-claude", "pi", "claude", "agy"])
        self.assertEqual([c for c in started if c[0] in ("codex", "pi")], [("codex", "edit")])
        self.assertEqual([c for c in started if c[0] in ("omp-claude", "claude", "agy")],
                         [("omp-claude", "edit"), ("omp-claude", "shell"), ("claude", "edit"), ("claude", "shell"), ("agy", "edit"), ("agy", "shell")])
        skipped = [r for r in written if r.get("skipped")]
        self.assertEqual([(r["harness"], r["task"]) for r in skipped], [("codex", "shell"), ("pi", "edit"), ("pi", "shell")])
        self.assertTrue(all(r["result"] == "QUOTA" and r["skipped"] == "provider exhausted" for r in skipped))
        self.assertEqual(set(skipped[0]) - {"skipped"}, set(written[0]))
        self.assertEqual(written, rows)

    def test_claude_quota_skips_the_claude_route_of_omp(self):
        written, started, _ = self.run_all({("claude", "edit"): "QUOTA"}, ["claude", "omp-claude", "agy"])
        self.assertEqual(started, [("claude", "edit"), ("agy", "edit"), ("agy", "shell")])

    def test_ordinary_failure_does_not_skip(self):
        written, started, _ = self.run_all({("codex", "edit"): "FAIL"}, ["codex", "pi"])
        self.assertEqual(len(started), 4)
        self.assertFalse(any(r.get("skipped") for r in written))

    def test_skipped_quota_rows_reach_the_ledger_too(self):
        ledger = pathlib.Path(tempfile.mkdtemp(prefix="app-ledger-test-")) / "ledger.jsonl"
        self.addCleanup(shutil.rmtree, ledger.parent, ignore_errors=True)
        with mock.patch.dict(os.environ, {"PBA_LEDGER": str(ledger)}):
            written, started, rows = self.run_all({("codex", "edit"): "QUOTA"}, ["codex", "pi"])
        entries = results_ledger.read(ledger)
        self.assertEqual([(e["harness"], e["task"], e["result"], e["seconds"]) for e in entries],
                         [("codex", "edit", "QUOTA", 1), ("codex", "shell", "QUOTA", None), ("pi", "edit", "QUOTA", None), ("pi", "shell", "QUOTA", None)])
        self.assertEqual(len(entries), len(written))
        self.assertTrue(all(w["utc"] for w in written))

    def test_summary_counts_skipped_and_exit_code_is_nonzero(self):
        outcomes = [{"result": "QUOTA"}] + [{"result": "PASS"}] * 5
        with mock.patch.object(sys, "argv", ["run_suite.py", "--output", os.devnull, "--harness", "codex", "--harness", "claude",
                                             "--task", "edit", "--task", "shell", "--task", "search"]), \
             mock.patch.object(run_suite, "keep_awake", return_value={}), mock.patch.object(run_suite, "restore"), \
             mock.patch.object(run_suite, "run_task", side_effect=outcomes), contextlib.redirect_stdout(io.StringIO()) as out:
            code = run_suite.main()
        self.assertEqual(code, 1)
        self.assertIn("PASS 3  FAIL 0  QUOTA 3  ERROR 0  (QUOTA = not tested)", out.getvalue())


if __name__ == "__main__":
    unittest.main()
