"""Tests for lab/android-tools-lab/run_selftest.sh with a fake adb: a launch that is dropped must not show the previous
run's result as this one's; only a NEW run id that ends passing exits 0.

Run: python3 -m unittest discover -s scripts/tests
"""
import json
import subprocess
import unittest

from common import FAKES, RUN_SELFTEST, FakeAdbCase

PACKAGE = "com.vokativ.phoneagent.toolslab"
OLD_ID, NEW_ID = "20261020T090000Z-selftest", "20261020T100005Z-selftest"
EXITED = {"id": NEW_ID, "state": "exited", "timed_out": False, "exit_code": 0, "survivors": 0}
PASS_LOG = "RESULT\tbase\tbash\tPASS\t0.1\t\nRESULT\tpython\tpip\tPASS\t0.2\t\n"


class RunSelftestTest(FakeAdbCase):
    def setUp(self):
        super().setUp()
        self.runs = f"data/{PACKAGE}/files/runs"
        self.env.update({"SELFTEST_POLL_SECONDS": "0.05", "SELFTEST_START_POLLS": "4", "SELFTEST_FINISH_POLLS": "6"})
        # A previous run, passed, is already on the device: it is what a dropped launch would leave as "latest".
        self.put(f"{self.runs}/latest", OLD_ID)
        self.put(f"{self.runs}/{OLD_ID}/status.json", json.dumps({**EXITED, "id": OLD_ID}))
        self.put(f"{self.runs}/{OLD_ID}/output.log", "RESULT\tbase\tbash\tPASS\t0.1\t\nRESULT\tbase\told-only-line\tPASS\t0.1\t\n")
        self.log = self.dir / ".phone-based-agent-android-lab-tools" / "last-selftest.log"

    def launch_creates(self, status, log=PASS_LOG, run_id=NEW_ID):
        """The fake `am start` creates a new run with this status.json text and output.log, and makes it `latest`."""
        self.put("new_status.json", status if isinstance(status, str) else json.dumps(status))
        self.put("new_output.log", log)
        hook = self.put("on_launch", f"""#!/bin/bash
R="$FAKE_ADB_DIR/{self.runs}"
mkdir -p "$R/{run_id}"
cp "$FAKE_ADB_DIR/new_status.json" "$R/{run_id}/status.json"
cp "$FAKE_ADB_DIR/new_output.log" "$R/{run_id}/output.log"
printf '%s' "{run_id}" > "$R/latest"
""")
        hook.chmod(0o755)

    def run_it(self, *args):
        return subprocess.run(["bash", str(RUN_SELFTEST), *args], env=self.env, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)

    def test_unchanged_latest_run_id_fails_and_does_not_show_the_old_result(self):
        result = self.run_it()  # the launch is dropped: no new run
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("no new run started", result.stderr)
        self.assertIn(OLD_ID, result.stderr)
        self.assertNotIn("PASS:", result.stdout)  # nothing about the old run is presented as a result
        self.assertNotIn("exit_code", result.stdout)
        self.assertFalse(self.log.exists() and "old-only-line" in self.log.read_text())

    def test_new_run_id_that_passes(self):
        self.launch_creates(EXITED)
        result = self.run_it()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PASS: 2", result.stdout)
        self.assertIn(f"run {NEW_ID}: all checks passed", result.stdout)
        self.assertEqual(self.log.read_text(), PASS_LOG)  # the new run's log, not the old one's

    def test_first_ever_run_with_no_previous_id(self):
        (self.fake / self.runs / "latest").unlink()
        self.launch_creates(EXITED)
        self.assertEqual(self.run_it().returncode, 0)

    def test_new_run_with_a_failed_check_exits_non_zero_and_lists_it(self):
        self.launch_creates(EXITED, PASS_LOG + "RESULT\tbase\ttar\tFAIL(2)\t0.3\tno such file\n")
        result = self.run_it()
        self.assertEqual(result.returncode, 1)
        self.assertIn("PASS: 2", result.stdout)
        self.assertIn("FAIL(2)", result.stdout)
        self.assertIn("not every check passed", result.stderr)

    def test_new_run_with_a_non_zero_exit_code_or_timeout_fails(self):
        for patch in ({"exit_code": 1}, {"timed_out": True, "exit_code": -1}):
            with self.subTest(patch=patch):
                self.put(f"{self.runs}/latest", OLD_ID)  # back to the state before the launch
                self.launch_creates({**EXITED, **patch})
                result = self.run_it()
                self.assertEqual(result.returncode, 1)
                self.assertIn("exit_code is not 0 or it timed out", result.stderr)

    def test_new_run_with_surviving_processes_or_no_valid_survivor_count_fails(self):
        positive = [{"survivors": 1}, {"survivors": 3}]
        invalid = [{"survivors": "0"}, {"survivors": None}, {"survivors": False}, {"survivors": 0.5}, {"survivors": -1}, {"survivors": [0]}]
        for patch in positive + invalid + ["missing"]:
            with self.subTest(patch=patch):
                status = {k: v for k, v in EXITED.items() if k != "survivors"} if patch == "missing" else {**EXITED, **patch}
                self.launch_creates(status)  # exit_code 0, not timed out, every check PASS: only the survivor count is wrong
                self.put(f"{self.runs}/latest", OLD_ID)
                result = self.run_it()
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("surviving processes", result.stderr)
                self.assertNotIn("all checks passed", result.stdout)

    def test_zero_survivors_with_a_normal_exit_passes(self):
        self.launch_creates({**EXITED, "survivors": 0})
        self.assertEqual(self.run_it().returncode, 0)

    def test_unreadable_baseline_fails_closed_and_launches_nothing(self):
        self.put("latest.fail", "")
        self.launch_creates(EXITED)
        result = self.run_it()
        self.assertEqual(result.returncode, 6, result.stderr)
        self.assertIn("cannot read the run id", result.stderr)
        self.assertNotIn("all checks passed", result.stdout)
        self.assertFalse(any("am start" in line for line in self.adb_log()))

    def test_transient_baseline_read_failure_with_a_dropped_launch_is_not_a_stale_pass(self):
        # The first read fails; the launch is dropped (no new run); the later reads show the OLD passing run as latest.
        # The old script took the failed read for "no earlier run" and passed that old run as the new one.
        self.put("latest.fail_count", "1")
        result = self.run_it()
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("all checks passed", result.stdout)
        self.assertNotIn("old-only-line", result.stdout)

    def test_baseline_that_is_not_a_run_id_fails_closed(self):
        self.put(f"{self.runs}/latest", "two words")
        self.assertEqual(self.run_it().returncode, 6)

    def test_the_run_id_is_read_with_one_plain_cat_and_no_remote_shell_script(self):
        # On the tablet (Android 17) run-as runs its argument directly: a quoted compound `sh -c` script is taken as one
        # command name and fails. The fake refuses such a call; here the log must hold only the plain read.
        self.launch_creates(EXITED)
        self.assertEqual(self.run_it().returncode, 0)
        reads = [line for line in self.adb_log() if "files/runs/latest" in line]
        self.assertTrue(reads)
        self.assertTrue(all(line == f"exec-out run-as {PACKAGE} cat files/runs/latest" for line in reads), reads)
        self.assertFalse(any("sh -c" in line for line in self.adb_log()))

    def test_a_compound_remote_script_is_refused_by_the_fake_like_the_device(self):
        result = subprocess.run(["adb", "exec-out", "run-as", PACKAGE, "sh", "-c", "'if [ -e files/runs/latest ]; then echo PRESENT; fi'"],
                                env=self.env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("inaccessible or not found", result.stderr)

    def test_a_missing_latest_file_is_confirmed_absent_and_the_first_run_goes_ahead(self):
        (self.fake / self.runs / "latest").unlink()
        self.launch_creates(EXITED)
        result = self.run_it()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any("am start" in line for line in self.adb_log()))

    def test_any_other_read_error_is_unreadable_not_absent(self):
        # A failure that does not say "No such file or directory" (a refused run-as, a package that is not debuggable,
        # a failed adb call) must stop with exit 6 before the launch.
        for text, code in (("run-as: package not debuggable: com.x", 1), ("error: closed", 1), ("", 1), ("run-as: Permission denied", 0)):
            with self.subTest(text=text, code=code):
                (self.fake / "log").unlink(missing_ok=True)
                result = self.run_it_with_wrapper(text, code)
                self.assertEqual(result.returncode, 6, result.stderr)
                self.assertFalse(any("am start" in line for line in self.adb_log()))

    def run_it_with_wrapper(self, text, code):
        """run_selftest.sh with an `adb` in front of the fake that answers the run-as read of latest with `text` and `code`."""
        wrapper_dir = self.dir / "wrapper"
        wrapper_dir.mkdir(exist_ok=True)
        wrapper = wrapper_dir / "adb"
        wrapper.write_text(f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_ADB_DIR/log"
if [[ "$*" == *"run-as {PACKAGE} cat files/runs/latest" ]]; then printf '%s' {json.dumps(text)} >&2; exit {code}; fi
exec "{FAKES}/adb" "$@"
""")
        wrapper.chmod(0o755)
        env = {**self.env, "PATH": f"{wrapper_dir}:{self.env['PATH']}"}
        return subprocess.run(["bash", str(RUN_SELFTEST)], env=env, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)

    def test_new_run_with_no_pass_line_fails(self):
        self.launch_creates(EXITED, "nothing useful\n")
        result = self.run_it()
        self.assertEqual(result.returncode, 1)
        self.assertIn("no PASS line", result.stderr)

    def test_perpetually_running_fails(self):
        self.launch_creates({"id": NEW_ID, "state": "running"})
        result = self.run_it()
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertIn("did not exit", result.stderr)
        self.assertIn("running", result.stderr)

    def test_malformed_status_fails(self):
        self.launch_creates("{this is not json")
        result = self.run_it()
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertIn("unreadable status", result.stderr)
        self.assertNotIn("all checks passed", result.stdout)

    def test_status_without_a_state_fails(self):
        self.launch_creates({"id": NEW_ID, "exit_code": 0})
        self.assertEqual(self.run_it().returncode, 4)

    def test_failed_install_does_not_launch(self):
        self.put("install.out", "Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]\n")
        self.put("install.rc", "1")
        self.launch_creates(EXITED)
        apk = self.dir / "tools-lab.apk"
        apk.write_bytes(b"x")
        result = self.run_it(str(apk))
        self.assertEqual(result.returncode, 1)
        self.assertIn("install failed", result.stderr)
        self.assertFalse(any("am start" in line for line in self.adb_log()))

    def test_groups_argument_is_passed_on(self):
        self.launch_creates(EXITED)
        self.assertEqual(self.run_it("", "base,python").returncode, 0)
        self.assertTrue(any("--es groups base,python" in line for line in self.adb_log()))


if __name__ == "__main__":
    unittest.main()
