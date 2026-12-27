"""Tests for scripts/install-and-test with a fake adb: wrong signer, install failure, hash mismatch, hash read failure,
CRLF and quoted paths, the test command's exit code, INSTALLED_APK_SHA256, no uninstall / pm clear, the tablet lock (taken by the script
itself; refused inside scripts/tablet or with TABLET_LOCK_HELD set; flock errors; mutual exclusion).

Run: python3 -m unittest discover -s scripts/tests
"""
import hashlib
import os
import signal
import subprocess
import time
import unittest

from common import INSTALL_AND_TEST, REPO, TABLET, FakeAdbCase, wait_for

APK_BYTES = b"pretend this is the built APK"
OTHER_BYTES = b"pretend this is a different APK"


class InstallAndTestTest(FakeAdbCase):
    def setUp(self):
        super().setUp()
        self.apk = self.dir / "auth-lab.apk"
        self.apk.write_bytes(APK_BYTES)
        self.sha = hashlib.sha256(APK_BYTES).hexdigest()
        self.put("device_apk", APK_BYTES)
        self.ran = self.dir / "ran.txt"
        self.env["INSTALL_FORCE"] = "1"  # the older tests exercise the install path; the skip tests clear it

    def run_it(self, *args, env=None, **kwargs):
        """install-and-test --apk <apk> [args] -- <test command: records the hash and its stdin>."""
        command = ["bash", "-c", f'echo "$INSTALLED_APK_SHA256 $TABLET_LOCK_HELD" > {self.ran}; cat >> {self.ran}; exit ${{TEST_EXIT:-0}}']
        if "input" not in kwargs:
            kwargs["stdin"] = subprocess.DEVNULL
        return subprocess.run([str(INSTALL_AND_TEST), "--apk", str(self.apk), *args, "--", *command], env={**self.env, **(env or {})},
                              capture_output=True, text=True, timeout=60, **kwargs)

    def assert_no_destructive_calls(self):
        log = "\n".join(self.adb_log())
        self.assertNotIn("uninstall", log)
        self.assertNotIn("pm clear", log)

    def assert_not_run(self, result, code=1):
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertFalse(self.ran.exists(), "the test command must not run")
        self.assert_no_destructive_calls()

    def test_success_exports_the_verified_hash_and_runs_the_test(self):
        result = self.run_it(input="from stdin\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        # INSTALLED_APK_SHA256 and TABLET_LOCK_HELD=1 (a refusal signal for nested calls) reach the test command, and so
        # does the caller's stdin.
        self.assertEqual(self.ran.read_text(), f"{self.sha} 1\nfrom stdin\n")
        log = self.adb_log()
        order = [next(i for i, line in enumerate(log) if marker in line) for marker in ("install -r", "pm path com.vokativ.phoneagent.authlab", "sha256sum")]
        self.assertEqual(order, sorted(order))  # install, then the device's hash
        self.assertIn(f"install -r {self.apk}", log)
        self.assert_no_destructive_calls()
        self.assertIn(f"sha256 {self.sha}", result.stderr)

    def test_test_command_exit_code_is_propagated(self):
        result = self.run_it(env={"TEST_EXIT": "9"})
        self.assertEqual(result.returncode, 9)
        self.assertTrue(self.ran.exists())
        self.assertIn("test command exited 9", result.stderr)

    def test_a_package_mismatch_in_the_apk_refuses_before_any_adb_call(self):
        result = self.run_it(env={"FAKE_AAPT2_PACKAGE": "com.example.evil"})
        self.assert_not_run(result)
        self.assertIn("com.example.evil", result.stderr)
        self.assertIn("com.vokativ.phoneagent.authlab", result.stderr)
        self.assertEqual(self.adb_log(), [])  # no install, no lock-holding adb call at all

    def test_a_matching_package_in_the_apk_proceeds(self):
        result = self.run_it(env={"FAKE_AAPT2_PACKAGE": "com.vokativ.phoneagent.authlab"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(line.startswith("install -r") for line in self.adb_log()))

    def test_no_aapt2_fails_closed_before_any_adb_call(self):
        result = self.run_it(env={"AAPT2": ""})  # HOME is empty, ANDROID_HOME unset: nothing to find
        self.assert_not_run(result)
        self.assertIn("no aapt2 found", result.stderr)
        self.assertEqual(self.adb_log(), [])

    def test_aapt2_is_found_under_android_home(self):
        tool = self.dir / "sdk" / "build-tools" / "35.0.0" / "aapt2"
        tool.parent.mkdir(parents=True)
        tool.write_text('#!/usr/bin/env bash\necho "package: name=\'com.example.other\' versionCode=\'1\'"\n')
        tool.chmod(0o755)
        result = self.run_it("--package", "com.example.other", env={"AAPT2": "", "ANDROID_HOME": str(self.dir / "sdk")})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_aapt2_is_found_under_android_sdk_root_first(self):
        # The builders' precedence (sdk_directory in the lab build.py files): ANDROID_SDK_ROOT, then ANDROID_HOME, then ~/Android/Sdk.
        root = self.dir / "sdkroot" / "build-tools" / "36.0.0" / "aapt2"
        root.parent.mkdir(parents=True)
        root.write_text('#!/usr/bin/env bash\necho "package: name=\'com.example.other\' versionCode=\'1\'"\n')
        root.chmod(0o755)
        result = self.run_it("--package", "com.example.other",
                             env={"AAPT2": "", "ANDROID_SDK_ROOT": str(self.dir / "sdkroot"), "ANDROID_HOME": str(self.dir / "nosuch")})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_wrong_signer_stops_with_a_clear_message(self):
        self.put("install.out", "Performing Streamed Install\nadb: failed to install x.apk: Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE: Existing package signatures do not match]\n")
        self.put("install.rc", "1")
        result = self.run_it()
        self.assert_not_run(result)
        self.assertIn("INSTALL_FAILED_UPDATE_INCOMPATIBLE", result.stderr)
        self.assertIn("different debug keystore", result.stderr)
        self.assertIn("must not be installed over the owner's sign-ins", result.stderr)
        self.assertFalse(any("pm path" in line for line in self.adb_log()))  # it stopped before the device checks

    def test_wrong_signer_message_even_if_adb_exits_zero(self):
        self.put("install.out", "Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]\r\n")
        self.assertIn("different debug keystore", self.run_it().stderr)

    def test_install_failure(self):
        self.put("install.out", "Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE]\n")
        self.put("install.rc", "1")
        result = self.run_it()
        self.assert_not_run(result)
        self.assertIn("adb install failed", result.stderr)

    def test_install_that_prints_no_success_is_a_failure(self):
        self.put("install.out", "Performing Streamed Install\n")
        self.assert_not_run(self.run_it())

    def test_hash_mismatch(self):
        self.put("device_apk", OTHER_BYTES)
        result = self.run_it()
        self.assert_not_run(result)
        self.assertIn("not the one given", result.stderr)
        self.assertIn(hashlib.sha256(OTHER_BYTES).hexdigest(), result.stderr)

    def test_hash_read_failure(self):
        self.put("sha.out", "sha256sum: /data/app/x/base.apk: Permission denied\n")
        self.put("sha.rc", "1")
        result = self.run_it()
        self.assert_not_run(result)
        self.assertIn("reading the installed APK's sha256 failed", result.stderr)

    def test_hash_output_that_is_not_a_hash(self):
        self.put("sha.out", "something unexpected\n")
        result = self.run_it()
        self.assert_not_run(result)
        self.assertIn("printed no hash", result.stderr)

    def test_pm_path_failure_and_missing_package(self):
        self.put("pm_path.out", "")
        self.put("pm_path.rc", "1")
        self.assertIn("pm path", self.run_it().stderr)
        self.assertFalse(self.ran.exists())
        self.put("pm_path.rc", "0")
        result = self.run_it()
        self.assert_not_run(result)
        self.assertIn("no base.apk", result.stderr)

    def test_crlf_split_apks_and_quoted_path(self):
        # Split APKs list the base APK on any line; CRLF line ends; the path has ~~, == and a space, and is quoted.
        self.put("pm_path.out", 'package:/data/app/~~a b==/com.x-1==/split_config.arm64.apk\r\npackage:"/data/app/~~a b==/com.x-1==/base.apk"\r\n')
        result = self.run_it()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("shell sha256sum '/data/app/~~a b==/com.x-1==/base.apk'", self.adb_log())
        self.assertEqual(self.ran.read_text().split()[0], self.sha)

    def test_hash_case_and_crlf_in_the_device_output(self):
        self.put("sha.out", f"{self.sha.upper()}  /data/app/x/base.apk\r\n")
        self.assertEqual(self.run_it().returncode, 0)

    def test_package_from_the_apk_name_or_flag_and_nothing_else(self):
        self.run_it()
        self.assertTrue(any("pm path com.vokativ.phoneagent.authlab" in line for line in self.adb_log()))
        tools = self.dir / "tools-lab.apk"
        tools.write_bytes(APK_BYTES)
        self.apk = tools
        self.run_it()
        self.assertTrue(any("pm path com.vokativ.phoneagent.toolslab" in line for line in self.adb_log()))
        other = self.dir / "mystery.apk"
        other.write_bytes(APK_BYTES)
        self.apk = other
        result = self.run_it()
        self.assertEqual(result.returncode, 2)
        self.assertIn("pass --package", result.stderr)
        self.assertEqual(self.run_it("--package", "com.example.other").returncode, 0)
        self.assertTrue(any("pm path com.example.other" in line for line in self.adb_log()))

    def test_bad_arguments_exit_2_before_touching_the_tablet(self):
        for args in ([], ["--apk", str(self.apk)], ["--apk", str(self.dir / "missing.apk"), "--", "true"], ["--bogus"]):
            with self.subTest(args=args):
                result = subprocess.run([str(INSTALL_AND_TEST), *args], env=self.env, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.adb_log(), [])

    def test_waits_after_the_install_before_checking(self):
        started = time.monotonic()
        self.assertEqual(self.run_it(env={"INSTALL_SETTLE_SECONDS": "1"}).returncode, 0)
        self.assertGreaterEqual(time.monotonic() - started, 1)

    def test_takes_the_tablet_lock_and_does_not_install_when_it_cannot(self):
        holder = subprocess.Popen(["flock", str(self.lock), "sleep", "30"], start_new_session=True)
        self.addCleanup(os.killpg, holder.pid, signal.SIGKILL)
        wait_for(lambda: self.lock.exists() and subprocess.run(["flock", "-n", str(self.lock), "true"]).returncode != 0)
        result = self.run_it(env={"TABLET_LOCK_WAIT": "1"})
        self.assert_not_run(result, 75)
        self.assertFalse(any(line.startswith("install") for line in self.adb_log()))

    def test_refuses_when_the_tablet_lock_marker_is_set_and_touches_nothing(self):
        for held in (False, True):
            if held:
                holder = subprocess.Popen(["flock", str(self.lock), "sleep", "30"], start_new_session=True)
                self.addCleanup(os.killpg, holder.pid, signal.SIGKILL)
                wait_for(lambda: self.lock.exists() and subprocess.run(["flock", "-n", str(self.lock), "true"]).returncode != 0)
            for marker in ("1", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "x"):
                with self.subTest(lock_held=held, marker=marker):
                    result = self.run_it(env={"TABLET_LOCK_HELD": marker, "TABLET_LOCK_WAIT": "1"})
                    self.assert_not_run(result, 2)  # a stale marker is a refusal, never a bypass and never a wait
                    self.assertIn("Do not wrap install-and-test in scripts/tablet", result.stderr)
                    self.assertEqual(self.adb_log(), [])

    def test_wrapping_it_in_scripts_tablet_is_refused(self):
        result = subprocess.run([str(TABLET), str(INSTALL_AND_TEST), "--apk", str(self.apk), "--", "bash", "-c", f"touch {self.ran}"],
                                env={**self.env, "TABLET_LOCK_WAIT": "2"}, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("takes the lock itself", result.stderr)
        self.assertFalse(self.ran.exists())
        self.assertFalse(any(line.startswith("install") for line in self.adb_log()))
        self.assertEqual(subprocess.run([str(TABLET), "--status"], env=self.env, capture_output=True, text=True).stdout.splitlines()[0], "free")

    def test_holds_the_lock_while_it_runs_and_records_only_its_own_name(self):
        status = self.dir / "status.txt"
        result = self.run_it_with(f"{TABLET} --status > {status}; echo \"$TABLET_LOCK_HELD\" >> {status}; "
                                  f"if [ -e /proc/self/fd/9 ]; then echo FD9OPEN >> {status}; fi")
        self.assertEqual(result.returncode, 0, result.stderr)
        text = status.read_text()
        self.assertTrue(text.startswith("held: tester@"), text)  # it took the lock itself, with who and pid
        self.assertIn("  command: install-and-test\n", text)
        self.assertNotIn("auth-lab.apk", text)  # no argument is recorded
        self.assertTrue(text.rstrip().endswith("1"), text)
        self.assertNotIn("FD9OPEN", text)  # the test command does not inherit the lock
        self.assertEqual(subprocess.run([str(TABLET), "--status"], env=self.env, capture_output=True, text=True).stdout.splitlines()[0], "free")

    def run_it_with(self, script, **kwargs):
        return subprocess.run([str(INSTALL_AND_TEST), "--apk", str(self.apk), "--", "bash", "-c", script], env={**self.env, **kwargs.pop("env", {})},
                              capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL, **kwargs)

    def test_two_concurrent_install_and_test_calls_and_a_tablet_call_exclude_each_other(self):
        trace = self.dir / "trace"
        script = f"echo start >> {trace}; sleep 0.5; echo end >> {trace}"
        env = {**self.env, "TABLET_LOCK_WAIT": "30"}
        commands = [[str(INSTALL_AND_TEST), "--apk", str(self.apk), "--", "bash", "-c", script],
                    [str(INSTALL_AND_TEST), "--apk", str(self.apk), "--", "bash", "-c", script],
                    [str(TABLET), "bash", "-c", script]]
        processes = [subprocess.Popen(c, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for c in commands]
        for process in processes:
            self.assertEqual(process.wait(timeout=60), 0)
        self.assertEqual(trace.read_text().split(), ["start", "end"] * 3)

    def assert_sleeps_last(self):
        log = self.adb_log()
        self.assertEqual(log[-1], "-s TESTSERIAL shell input keyevent KEYCODE_SLEEP")
        self.assertEqual(sum("KEYCODE_SLEEP" in line for line in log), 1)
        self.assertEqual((self.fake / "sleep.lock").read_text().strip(), "held")  # the lock was still ours

    def assert_no_sleep(self):
        self.assertFalse(any("KEYCODE_SLEEP" in line for line in self.adb_log()))

    def test_the_screen_is_turned_off_last_after_success_and_the_test_exit_code_is_kept(self):
        result = self.run_it()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_sleeps_last()

    def test_the_screen_is_turned_off_after_a_failing_test(self):
        result = self.run_it(env={"TEST_EXIT": "9"})
        self.assertEqual(result.returncode, 9)
        self.assert_sleeps_last()

    def test_the_screen_is_turned_off_after_a_hash_mismatch(self):
        self.put("device_apk", OTHER_BYTES)
        self.assert_not_run(self.run_it())
        self.assert_sleeps_last()

    def test_the_screen_is_turned_off_after_a_failed_install(self):
        self.put("install.out", "Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE]\n")
        self.put("install.rc", "1")
        self.assert_not_run(self.run_it())
        self.assert_sleeps_last()

    def test_an_interrupted_test_command_is_not_followed_by_a_sleep(self):
        for code in (130, 143):
            with self.subTest(code):
                (self.fake / "log").unlink(missing_ok=True)
                self.assertEqual(self.run_it(env={"TEST_EXIT": str(code)}).returncode, code)
                self.assert_no_sleep()
        self.assertEqual(self.run_it(env={"TEST_EXIT": "1"}).returncode, 1)  # an ordinary failure still sleeps
        self.assert_sleeps_last()

    def test_keep_awake_skips_the_sleep(self):
        for kwargs in ({"args": ("--keep-awake",)}, {"env": {"TABLET_KEEP_AWAKE": "1"}}):
            with self.subTest(kwargs):
                (self.fake / "log").unlink(missing_ok=True)
                result = self.run_it(*kwargs.get("args", ()), env=kwargs.get("env"))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assert_no_sleep()

    def test_a_failing_or_hanging_sleep_call_changes_no_exit_code(self):
        self.put("sleep.rc", "1")
        self.assertEqual(self.run_it().returncode, 0)
        self.assertEqual(self.run_it(env={"TEST_EXIT": "9"}).returncode, 9)
        (self.fake / "sleep.rc").unlink()
        self.put("sleep.hang", "")
        started = time.time()
        result = self.run_it(env={"TEST_EXIT": "9", "TABLET_SLEEP_TIMEOUT": "1"})
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertLess(time.time() - started, 20)  # cut by the timeout, not the fake's 30 s

    def test_no_sleep_when_the_package_check_refuses_before_the_tablet(self):
        self.assert_not_run(self.run_it(env={"FAKE_AAPT2_PACKAGE": "com.example.evil"}))
        self.assertEqual(self.adb_log(), [])

    def test_no_sleep_when_the_tablet_is_not_connected(self):
        self.put("no_device", "")
        self.assert_not_run(self.run_it(), 69)
        self.assert_no_sleep()

    def test_a_flock_error_is_an_error_and_installs_nothing(self):
        fake_bin = self.dir / "flockbin"
        fake_bin.mkdir()
        (fake_bin / "flock").write_text("#!/bin/bash\nexit 1\n")
        (fake_bin / "flock").chmod(0o755)
        result = self.run_it(env={"PATH": f"{fake_bin}:{self.env['PATH']}"})
        self.assert_not_run(result, 70)
        self.assertIn("flock error", result.stderr)
        self.assertEqual(self.adb_log(), [])

    def installs(self):
        return [line for line in self.adb_log() if " install " in f" {line} " or line.startswith("install ")]

    def test_the_same_apk_already_installed_skips_the_install_and_still_runs_the_test(self):
        result = self.run_it(input="from stdin\n", env={"INSTALL_FORCE": "", "INSTALL_SETTLE_SECONDS": "30"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.installs(), [])
        self.assertIn(f"same APK already installed ({self.sha[:12]}): install skipped", result.stderr)
        self.assertEqual(self.ran.read_text(), f"{self.sha} 1\nfrom stdin\n")  # INSTALLED_APK_SHA256 still exported
        self.assert_no_destructive_calls()

    def test_a_different_apk_on_the_device_is_installed(self):
        self.put("device_apk", OTHER_BYTES)
        result = self.run_it(env={"INSTALL_FORCE": ""})
        # The fake keeps the old device file after the install, so the final check fails; the install call is the point.
        self.assertEqual(len(self.installs()), 1)
        self.assertNotIn("install skipped", result.stderr)

    def test_an_unreadable_device_copy_means_install(self):
        self.put("sha.rc", "1")
        self.run_it(env={"INSTALL_FORCE": ""})
        self.assertEqual(len(self.installs()), 1)
        (self.fake / "log").unlink()
        (self.fake / "sha.rc").unlink()
        self.put("sha.out", "\n")
        self.run_it(env={"INSTALL_FORCE": ""})
        self.assertEqual(len(self.installs()), 1)

    def test_force_install_installs_even_when_the_same_apk_is_there(self):
        for args, env in ((("--force-install",), {"INSTALL_FORCE": ""}), ((), {"INSTALL_FORCE": "1"})):
            with self.subTest(args=args, env=env):
                (self.fake / "log").unlink(missing_ok=True)
                result = self.run_it(*args, env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(len(self.installs()), 1)
                self.assertNotIn("install skipped", result.stderr)

    def test_the_lock_log_has_one_acquired_and_one_released_line(self):
        log = self.dir / "lock.log"
        self.assertEqual(self.run_it(env={"TABLET_LOCK_LOG": str(log)}).returncode, 0)
        lines = log.read_text().splitlines()
        self.assertEqual([line.split()[1] for line in lines], ["acquired", "released"], lines)
        for line in lines:
            self.assertTrue(line.endswith(" cmd=install-and-test auth-lab.apk bash -c"), line)

    def run_command(self, command, apk=None, env=None, **kwargs):
        return subprocess.run([str(INSTALL_AND_TEST), "--apk", str(apk or self.apk), "--package", "com.vokativ.phoneagent.authlab", "--", *command],
                              env={**self.env, "FAKE_AAPT2_PACKAGE": "com.vokativ.phoneagent.authlab", **(env or {})},
                              capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              timeout=kwargs.pop("timeout", 60), **kwargs)

    def test_the_lock_log_cmd_is_only_the_apk_name_and_the_safe_identifier_of_the_test_command(self):
        fake_bin = self.dir / "bin"
        fake_bin.mkdir()
        for name in ("curl", "python3"):
            (fake_bin / name).write_text("#!/bin/bash\nexit 0\n")
            (fake_bin / name).chmod(0o755)
        env = {"PATH": f"{fake_bin}:{self.env['PATH']}"}
        secret_apk = self.dir / "token=SENTINEL5.apk"
        secret_apk.write_bytes(APK_BYTES)
        cases = (
            (["curl", "--token", "SENTINEL1"], None, "install-and-test auth-lab.apk curl"),
            (["curl", "--token=SENTINEL2", "https://example.test/x?key=SENTINEL3"], None, "install-and-test auth-lab.apk curl"),
            (["env", "FOO=SENTINEL4", "true"], None, "install-and-test auth-lab.apk env"),
            (["bash", "-c", "curl -H 'Authorization: Bearer SENTINEL6' https://example.test/ job.sh"], None, "install-and-test auth-lab.apk bash -c"),
            (["python3", "lab/android-auth-lab/run_suite.py", "--output", "SENTINEL7.jsonl"], None,
             "install-and-test auth-lab.apk python3 lab/android-auth-lab/run_suite.py"),
            (["python3", "-c", "print('SENTINEL8')"], None, "install-and-test auth-lab.apk python3 -c"),
            (["FOO=SENTINEL9", "curl"], None, "install-and-test auth-lab.apk unknown"),
            (["curl"], secret_apk, "install-and-test unknown curl"),  # an APK name that is not plain letters and digits
        )
        for command, apk, expected in cases:
            with self.subTest(command=command, apk=apk):
                log = self.dir / "lock.log"
                log.unlink(missing_ok=True)
                self.run_command(command, apk=apk, env={**env, "TABLET_LOCK_LOG": str(log)}, cwd=REPO)
                lines = log.read_text().splitlines()
                self.assertEqual([line.split()[1] for line in lines], ["acquired", "released"], lines)
                for line in lines:
                    self.assertNotIn("SENTINEL", line)
                    self.assertTrue(line.endswith(f" cmd={expected}"), line)

    def test_the_lock_log_cmd_is_cut_at_120_characters_on_one_line(self):
        log = self.dir / "lock.log"
        long_apk = self.dir / ("a" * 100 + ".apk")
        long_apk.write_bytes(APK_BYTES)
        self.run_command(["bash", "-c", "exit 0"], apk=long_apk, env={"TABLET_LOCK_LOG": str(log)})
        lines = log.read_text().splitlines()
        self.assertEqual(len(lines), 2, lines)
        for line in lines:
            self.assertEqual(len(line.split(" cmd=", 1)[1]), 120, line)

    def test_a_fifo_as_the_lock_log_is_skipped_without_blocking_the_run(self):
        fifo = self.dir / "lock.fifo"
        os.mkfifo(fifo)  # nobody reads it: opening it for writing would block forever
        started = time.monotonic()
        result = self.run_command(["bash", "-c", f"touch {self.ran}; exit 4"], env={"TABLET_LOCK_LOG": str(fifo)}, timeout=30)
        self.assertLess(time.monotonic() - started, 25)
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertTrue(self.ran.exists())
        self.assertEqual(result.stderr.count("cannot write the lock log"), 1, result.stderr)

    def test_a_busy_lock_exits_75_promptly_when_the_lock_log_is_a_fifo(self):
        fifo = self.dir / "lock.fifo"
        os.mkfifo(fifo)
        holder = subprocess.Popen(["flock", str(self.lock), "sleep", "30"], start_new_session=True)
        self.addCleanup(os.killpg, holder.pid, signal.SIGKILL)
        wait_for(lambda: self.lock.exists() and subprocess.run(["flock", "-n", str(self.lock), "true"]).returncode != 0)
        started = time.monotonic()
        result = self.run_command(["bash", "-c", f"touch {self.ran}"], env={"TABLET_LOCK_LOG": str(fifo), "TABLET_LOCK_WAIT": "1"}, timeout=15)
        self.assertLess(time.monotonic() - started, 12)
        self.assert_not_run(result, 75)
        self.assertEqual(result.stderr.count("cannot write the lock log"), 1, result.stderr)


if __name__ == "__main__":
    unittest.main()
