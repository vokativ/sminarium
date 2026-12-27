"""split_device_check.sh on the workstation, against a fake `adb` (a Python script that keeps the tablet's state in a folder: which APK is
installed, as a single file or as the base+split pair) and a fake run_suite.py. They show the ORDER and the fail-closed rules the real run
depends on: the rollback APK is checked before any adb call; the task runs only after the install, the split list, both installed APK
hashes and the library listing and hashes are proven; every adb call's exit status counts even when its output looks right; the full APK
is put back on every way out, also after SIGINT/SIGTERM sent to the whole process group, including while the restore itself runs; a failed
restore is a failure.
Not covered, on purpose: that a real tablet's `dumpsys` and `ls -l` print what the fake prints (the real run of 28 October 2026 did, and
exited 0), SIGKILL, an unplugged tablet, and anything about Android itself (docs/PLAY_MODULES.md section 4).

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import hashlib
import json
import os
import pathlib
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "split_device_check.sh"
PKG = "com.vokativ.phoneagent.authlab"
LIBS = {"libomp_exec.so": b"exec-bytes" * 5, "libomp_natives.so": b"natives" * 7}

FAKE_ADB = """#!{python}
import hashlib, json, os, sys, time, zipfile
state = os.environ["FAKE_STATE"]
args = sys.argv[1:]
with open(os.path.join(state, "log"), "a") as log:
    log.write(" ".join(args) + "\\n")
def get(name, default=""):
    p = os.path.join(state, name)
    return open(p).read().strip() if os.path.exists(p) else default
def put(name, text):
    open(os.path.join(state, name), "w").write(text)
def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()
cfg = json.load(open(os.path.join(state, "cfg.json")))
installed = get("installed", "single")  # "single" (an APK file, named in single_apk), "pair" or "sticky_pair"
single = get("single_apk", cfg["full"])
restored = os.path.exists(os.path.join(state, "restored"))
root = "/data/app/~~abc==/{pkg}-xyz=="
native = root + "/lib"
pair = installed in ("pair", "sticky_pair")
def flag(name):
    return name in cfg["flags"]
def code(cmd):
    # "<cmd>_status1" always, "pair_<cmd>_status1" while the pair is installed, "restored_<cmd>_status1" after the restore: the command
    # prints what a healthy device prints and exits 1.
    on = flag(cmd + "_status1") or (pair and flag("pair_" + cmd + "_status1")) or (restored and flag("restored_" + cmd + "_status1"))
    return 1 if on else 0
if args[0] == "install-multiple":
    if flag("install_fails"):
        print("Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]"); sys.exit(1)
    put("installed", "pair"); print("Performing Streamed Install\\nSuccess"); sys.exit(code("install_multiple"))
if args[0] == "install":
    if flag("restore_fails"):
        print("Failure [INSTALL_FAILED_INTERNAL_ERROR]"); sys.exit(1)
    if flag("restore_slow"):
        put("restore_started", "1")
        time.sleep(2)
    put("installed", "sticky_pair" if flag("restore_keeps_split") else "single")
    put("single_apk", cfg["base"] if flag("restore_installs_base") else args[-1])
    put("restored", "1"); print("Success"); sys.exit(1 if flag("restore_install_status1") else 0)
assert args[0] == "shell", args
cmd = args[1:]
joined = " ".join(cmd)
if cmd[0] == "dumpsys":
    splits = "splits=[base, harness_omp]" if pair and not flag("no_splits") else "splits=[base]"
    print("Packages:\\n  Package [{pkg}]\\n    " + splits + "\\n    legacyNativeLibraryDir=" + native + "\\n    primaryCpuAbi=arm64-v8a")
    sys.exit(code("dumpsys"))
elif cmd[0] == "pm":
    print("package:" + root + "/base.apk")
    if pair:
        print("package:" + root + "/split_harness_omp.apk")
    sys.exit(code("pm"))
elif cmd[0].startswith("sha256sum"):
    path = joined.split("'")[1]
    if path.endswith("/base.apk"):
        print(sha(cfg["base"] if pair else single) + "  " + path)
    elif path.endswith("/split_harness_omp.apk"):
        print(("0" * 64 if flag("bad_split_sha") else sha(cfg["split"])) + "  " + path)
    sys.exit(code("sha"))
elif cmd[0].startswith("run-as"):
    path = joined.split("'")[1]
    if joined.startswith("run-as {pkg} ls -l"):
        if path != native + "/arm64" or not pair or flag("no_libs"):
            print("ls: " + path + ": No such file or directory"); sys.exit(1)
        print("total 2")
        for name, data in cfg["libs"].items():
            print("-rwx------ 1 u0_a99 u0_a99 " + str(len(data)) + " 2026-10-28 14:35 " + name)
        sys.exit(code("ls"))
    elif " sha256sum " in joined:
        name = path.rsplit("/", 1)[1]
        print(hashlib.sha256(cfg["libs"][name].encode("latin1")).hexdigest() + "  " + path)
        sys.exit(code("run_as_sha"))
"""

FAKE_SUITE = """import os, sys, time
state = os.environ["FAKE_STATE"]
with open(os.path.join(state, "log"), "a") as log:
    log.write("RUN_SUITE " + " ".join(sys.argv[1:]) + " INSTALLED_APK_SHA256=" + os.environ.get("INSTALLED_APK_SHA256", "") + "\\n")
if os.path.exists(os.path.join(state, "suite_sleep")):
    open(os.path.join(state, "suite_started"), "w").write("1")
    time.sleep(30)
sys.exit(int(open(os.path.join(state, "suite_rc")).read()))
"""


def sha(data):
    return hashlib.sha256(data).hexdigest()


class DeviceCheckTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = self.root = pathlib.Path(self.directory.name)
        self.state_dir = root / "state"
        self.state_dir.mkdir()
        (root / "bin").mkdir()
        (root / "lab").mkdir()
        adb = root / "bin" / "adb"
        adb.write_text(FAKE_ADB.format(python=sys.executable, pkg=PKG))
        adb.chmod(stat.S_IRWXU)
        shutil.copy(SCRIPT, root / "lab" / SCRIPT.name)
        (root / "lab" / "run_suite.py").write_text(FAKE_SUITE)
        self.base, self.split, self.full = root / "base.apk", root / "split.apk", root / "full.apk"
        with zipfile.ZipFile(self.base, "w") as z:  # the lab APK without the module's libraries
            z.writestr("AndroidManifest.xml", b"m")
            z.writestr("lib/arm64-v8a/libomp_compat.so", b"compat")
        with zipfile.ZipFile(self.split, "w") as z:
            z.writestr("AndroidManifest.xml", b"m")
            for name, data in LIBS.items():
                z.writestr("lib/arm64-v8a/" + name, data)
        with zipfile.ZipFile(self.full, "w") as z:  # the monolithic APK: the base's files and the module's libraries
            z.writestr("AndroidManifest.xml", b"m")
            z.writestr("lib/arm64-v8a/libomp_compat.so", b"compat")
            for name, data in LIBS.items():
                z.writestr("lib/arm64-v8a/" + name, data)
        self.output, self.record = root / "result.jsonl", root / "record.txt"
        self.configure()
        (self.state_dir / "suite_rc").write_text("0")

    def configure(self, *flags):
        (self.state_dir / "cfg.json").write_text(json.dumps({
            "flags": list(flags), "base": str(self.base), "split": str(self.split), "full": str(self.full),
            "libs": {n: d.decode("latin1") for n, d in LIBS.items()}}))

    def environment(self, env=None, lock=True):
        environment = {**os.environ, "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}", "FAKE_STATE": str(self.state_dir),
                       "INSTALL_SETTLE_SECONDS": "0"}
        environment.pop("TABLET_LOCK_HELD", None)
        environment.pop("ANDROID_SERIAL", None)
        if lock:
            environment.update({"TABLET_LOCK_HELD": "1", "ANDROID_SERIAL": "fake"})
        environment.update(env or {})
        return environment

    def command(self, extra=(), **paths):
        arguments = ["--base", paths.get("base", self.base), "--split", paths.get("split", self.split), "--full", paths.get("full", self.full),
                     "--output", self.output, "--record", self.record, *extra]
        return ["bash", str(self.root / "lab" / SCRIPT.name), *map(str, arguments)]

    def prepare(self, flags, suite_rc):
        """A fresh tablet (the full APK installed) and a fresh record for every run, also inside one test."""
        for leftover in ("installed", "single_apk", "restored", "log", "restore_started", "suite_started"):
            (self.state_dir / leftover).unlink(missing_ok=True)
        self.record.unlink(missing_ok=True)
        self.configure(*flags)
        (self.state_dir / "suite_rc").write_text(str(suite_rc))

    def read_state(self):
        log = self.state_dir / "log"
        self.log = log.read_text().splitlines() if log.exists() else []
        installed, single = self.state_dir / "installed", self.state_dir / "single_apk"
        self.state = installed.read_text() if installed.exists() else "single"
        self.single = single.read_text() if single.exists() else str(self.full)

    def run_script(self, *flags, suite_rc=0, env=None, extra=(), lock=True, **paths):
        self.prepare(flags, suite_rc)
        done = subprocess.run(self.command(extra, **paths), capture_output=True, text=True, env=self.environment(env, lock), timeout=60)
        self.read_state()
        return done

    def start_script(self, *flags, suite_rc=0):
        """The script as the leader of its own process group, so a signal can be sent to the whole group as a terminal or a supervisor would."""
        self.prepare(flags, suite_rc)
        return subprocess.Popen(self.command(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.environment(),
                                start_new_session=True)

    def wait_for(self, name, seconds=30):
        end = time.time() + seconds
        while time.time() < end:
            if (self.state_dir / name).exists():
                return
            time.sleep(0.05)
        self.fail(f"{name} never appeared")

    def suite_runs(self):
        return [line for line in self.log if line.startswith("RUN_SUITE")]

    def restored(self):
        """The full APK, the given file, is what is installed, as a single APK."""
        return any(line.startswith("install -r ") for line in self.log) and self.state == "single" and self.single == str(self.full)

    def assert_stopped_before_the_task(self, done):
        self.assertNotEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.suite_runs(), [], done.stderr)
        if any(line.startswith("install-multiple") for line in self.log):
            self.assertTrue(self.restored(), self.log)

    def test_the_whole_sequence_in_order_then_the_full_apk_goes_back(self):
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        steps = [line.split()[0] for line in self.log]
        self.assertLess(steps.index("install-multiple"), steps.index("RUN_SUITE"))
        self.assertLess(steps.index("RUN_SUITE"), len(steps) - 1 - steps[::-1].index("install"))
        self.assertEqual(self.suite_runs(), [f"RUN_SUITE --harness omp --task edit --output {self.output} INSTALLED_APK_SHA256={sha(self.base.read_bytes())}"])
        self.assertTrue(self.restored())
        self.assertIn(f"install-multiple -r {self.base} {self.split}", self.log)
        self.assertIn(f"install -r {self.full}", self.log)

    def test_the_record_has_what_the_device_showed(self):
        self.assertEqual(self.run_script().returncode, 0)
        text = self.record.read_text()
        for expected in ("splits=[base, harness_omp]", "native library folder from dumpsys: /data/app/~~abc==/" + PKG,
                         "ls -l /data/app/~~abc==/" + PKG + "-xyz==/lib/arm64 (exit 0):", "libomp_exec.so", str(len(LIBS["libomp_natives.so"])),
                         "restore: done, splits=[base]"):
            self.assertIn(expected, text)

    def test_harness_and_task_are_passed_on(self):
        self.assertEqual(self.run_script(extra=("--harness", "omp", "--task", "shell")).returncode, 0)
        self.assertIn("--task shell", self.suite_runs()[0])

    def test_a_failed_install_stops_before_the_task_and_still_restores(self):
        done = self.run_script("install_fails")
        self.assert_stopped_before_the_task(done)
        self.assertIn("install-multiple failed: Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]", done.stderr)

    def test_a_missing_split_in_dumpsys_stops_before_the_task(self):
        done = self.run_script("no_splits")
        self.assert_stopped_before_the_task(done)
        self.assertIn("does not list splits=[base, harness_omp]", done.stderr)

    def test_an_installed_split_that_is_not_the_given_file_stops_before_the_task(self):
        done = self.run_script("bad_split_sha")
        self.assert_stopped_before_the_task(done)
        self.assertIn("installed split APK is not split.apk", done.stderr)

    def test_libraries_missing_from_the_native_folder_stop_before_the_task(self):
        done = self.run_script("no_libs")
        self.assert_stopped_before_the_task(done)
        self.assertIn("not in the app's native library folder", done.stderr)

    # An adb call that prints what a healthy device prints but exits nonzero is a failure, whichever step it is.
    def test_a_nonzero_status_with_valid_output_stops_before_the_task_at_every_step(self):
        for flag, message in (("install_multiple_status1", "install-multiple failed"),
                              ("pair_dumpsys_status1", "dumpsys package failed"),
                              ("pair_pm_status1", "pm path failed"),
                              ("pair_sha_status1", "could not read the installed base APK's sha256"),
                              ("pair_ls_status1", "not in the app's native library folder"),
                              ("pair_run_as_sha_status1", "run-as sha256sum of")):
            with self.subTest(flag):
                (self.state_dir / "log").unlink(missing_ok=True)
                for leftover in ("installed", "single_apk", "restored"):
                    (self.state_dir / leftover).unlink(missing_ok=True)
                done = self.run_script(flag)
                self.assert_stopped_before_the_task(done)
                self.assertIn(message, done.stderr)

    def test_a_nonzero_status_before_the_install_refuses_without_touching_the_tablet(self):
        done = self.run_script("pm_status1")
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("pm path", done.stderr)
        self.assertEqual([line for line in self.log if line.startswith("install")], [])

    def test_the_tasks_own_exit_code_is_kept_and_the_restore_still_runs(self):
        done = self.run_script(suite_rc=7)
        self.assertEqual(done.returncode, 7, done.stderr)
        self.assertTrue(self.restored())

    def test_a_failed_restore_fails_the_script_even_after_a_pass(self):
        done = self.run_script("restore_fails")
        self.assertEqual(done.returncode, 4, done.stderr)
        self.assertIn("RESTORE FAILED", done.stderr)
        self.assertEqual(len(self.suite_runs()), 1)

    def test_a_restore_that_leaves_the_split_installed_is_a_failure(self):
        done = self.run_script("restore_keeps_split")
        self.assertEqual(done.returncode, 4, done.stderr)
        self.assertIn("expected splits=[base]", done.stderr)

    def test_a_restore_that_installs_another_apk_is_a_failure(self):
        done = self.run_script("restore_installs_base")
        self.assertEqual(done.returncode, 4, done.stderr)
        self.assertIn("is not the full APK", done.stderr)

    def test_a_restore_step_with_a_nonzero_status_and_valid_output_is_a_failure(self):
        for flag in ("restore_install_status1", "restored_dumpsys_status1", "restored_pm_status1", "restored_sha_status1"):
            with self.subTest(flag):
                for leftover in ("installed", "single_apk", "restored", "log"):
                    (self.state_dir / leftover).unlink(missing_ok=True)
                done = self.run_script(flag)
                self.assertEqual(done.returncode, 4, done.stderr)
                self.assertIn("RESTORE FAILED", done.stderr)
                self.assertEqual(len(self.suite_runs()), 1)

    def test_a_failed_restore_does_not_hide_the_tasks_failure(self):
        done = self.run_script("restore_fails", suite_rc=7)
        self.assertEqual(done.returncode, 7, done.stderr)
        self.assertIn("RESTORE FAILED", done.stderr)

    # The rollback APK must be the monolithic one, proven before any adb call.
    def test_the_base_given_as_the_full_apk_is_refused_before_any_adb_call(self):
        done = self.run_script(full=self.base)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertEqual(self.log, [])
        self.assertIn("refused before touching the tablet", done.stderr)

    def test_a_full_apk_without_the_modules_libraries_is_refused_before_any_adb_call(self):
        stripped = self.root / "stripped.apk"
        with zipfile.ZipFile(stripped, "w") as z:
            z.writestr("AndroidManifest.xml", b"other")
            z.writestr("lib/arm64-v8a/libomp_compat.so", b"compat")
        done = self.run_script(full=stripped)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertEqual(self.log, [])

    def test_a_full_apk_with_a_different_library_is_refused_before_any_adb_call(self):
        other = self.root / "other.apk"
        with zipfile.ZipFile(other, "w") as z:
            z.writestr("AndroidManifest.xml", b"other")
            for name in LIBS:
                z.writestr("lib/arm64-v8a/" + name, b"not the split's bytes")
        done = self.run_script(full=other)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertEqual(self.log, [])

    def test_a_base_that_still_holds_the_libraries_is_refused_before_any_adb_call(self):
        fat = self.root / "fat-base.apk"
        shutil.copy(self.full, fat)
        done = self.run_script(base=fat)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertEqual(self.log, [])
        self.assertIn("still holds", done.stderr)

    # Signals. Each is sent to the whole process group.
    def test_a_signal_to_the_process_group_during_the_restore_does_not_cut_it_short(self):
        for sent in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            with self.subTest(sent.name):
                for leftover in ("installed", "single_apk", "restored", "log", "restore_started"):
                    (self.state_dir / leftover).unlink(missing_ok=True)
                self.record.unlink(missing_ok=True)
                process = self.start_script("restore_slow")
                self.wait_for("restore_started")
                os.killpg(process.pid, sent)
                os.killpg(process.pid, signal.SIGTERM)  # and a second one, as an impatient operator would
                out, err = process.communicate(timeout=60)
                self.read_state()
                self.assertEqual(process.returncode, 0, err)  # the run itself had passed
                self.assertTrue(self.restored(), self.log)
                self.assertIn("restore: done, splits=[base]", err)
                self.assertNotIn("RESTORE FAILED", err)

    def test_a_signal_to_the_process_group_during_the_task_restores_and_reports_the_signal(self):
        for sent, code in ((signal.SIGTERM, 143), (signal.SIGINT, 130), (signal.SIGHUP, 129)):
            with self.subTest(sent.name):
                for leftover in ("installed", "single_apk", "restored", "log", "suite_started"):
                    (self.state_dir / leftover).unlink(missing_ok=True)
                self.record.unlink(missing_ok=True)
                (self.state_dir / "suite_sleep").write_text("1")
                self.addCleanup((self.state_dir / "suite_sleep").unlink, missing_ok=True)
                process = self.start_script()
                self.wait_for("suite_started")
                os.killpg(process.pid, sent)
                out, err = process.communicate(timeout=60)
                self.read_state()
                self.assertEqual(process.returncode, code, err)
                self.assertTrue(self.restored(), self.log)
                self.assertIn("restore: done, splits=[base]", err)
                (self.state_dir / "suite_sleep").unlink()

    def test_without_the_tablet_lock_nothing_runs(self):
        done = self.run_script(lock=False)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertEqual(self.log, [])

    def test_an_existing_result_file_is_refused_before_any_adb_call(self):
        self.output.write_text("old")
        done = self.run_script()
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertEqual(self.log, [])
        self.assertEqual(self.output.read_text(), "old")

    def test_a_split_without_libraries_is_refused_before_any_adb_call(self):
        with zipfile.ZipFile(self.split, "w") as z:
            z.writestr("AndroidManifest.xml", b"m")
        done = self.run_script()
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertEqual(self.log, [])


if __name__ == "__main__":
    unittest.main()
