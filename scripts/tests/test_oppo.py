"""Tests for scripts/oppo with a fake adb: it is scripts/tablet and scripts/install-and-test pointed at the OPPO (its own
serial and lock file), ignores a caller's tablet variables, does not share a lock with the tablet, and honours OPPO_SERIAL.

Run: python3 -m unittest discover -s scripts/tests
"""
import subprocess
import unittest

from common import INSTALL_AND_TEST, REPO, TABLET, FakeAdbCase, wait_for

OPPO = REPO / "scripts" / "oppo"
OPPO_SERIAL = "OPPOSERIAL000001"
TABLET_SERIAL = "TABLETSERIAL01"


class OppoTest(FakeAdbCase):
    def setUp(self):
        super().setUp()
        self.oppo_lock = self.dir / "oppo.lock"
        self.env["OPPO_LOCK"] = str(self.oppo_lock)
        self.env["OPPO_LOCK_LOG"] = str(self.dir / "oppo-lock.log")
        self.env["OPPO_LEDGER"] = str(self.dir / "ledger-oppo.jsonl")
        self.env.pop("TABLET_SERIAL")  # the base class sets a test serial; the wrapper must supply its own

    def oppo(self, *args, env=None):
        return subprocess.run([str(OPPO), *args], env={**self.env, **(env or {})}, capture_output=True, text=True, timeout=30)

    def popen_oppo(self, *args, env=None):
        process = subprocess.Popen([str(OPPO), *args], env={**self.env, **(env or {})}, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.reap, process)
        return process

    def reap(self, process):
        if process.poll() is None:
            (self.dir / "release").touch()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        for stream in (process.stdout, process.stderr):
            if stream:
                stream.close()

    def hold(self, script_path, env=None, wrapper=None):
        """Start `wrapper bash -c <loop>` holding its lock until the file `release` appears."""
        started, release = self.dir / "started", self.dir / "release"
        started.unlink(missing_ok=True)
        script = f"touch {started}; while [ ! -e {release} ]; do sleep 0.05; done"
        process = subprocess.Popen([str(wrapper), "bash", "-c", script], env={**self.env, **(env or {})},
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.reap, process)
        wait_for(started.exists, message="the holder never started")
        return process

    def test_command_sees_the_oppo_serial_and_the_oppo_lock(self):
        result = self.oppo("bash", "-c", 'echo "$ANDROID_SERIAL|$TABLET_LOCK|$TABLET_LOCK_LOG|$PBA_LEDGER"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"{OPPO_SERIAL}|{self.oppo_lock}|{self.dir}/oppo-lock.log|{self.dir}/ledger-oppo.jsonl")
        self.assertTrue(self.oppo_lock.exists())
        self.assertFalse(self.lock.exists(), "the tablet lock must not be touched")

    def test_a_callers_tablet_variables_are_ignored(self):
        result = self.oppo("bash", "-c", 'echo "$ANDROID_SERIAL|$TABLET_LOCK|$PBA_LEDGER"', env={
            "TABLET_SERIAL": TABLET_SERIAL, "TABLET_LOCK": str(self.lock), "TABLET_LOCK_LOG": str(self.dir / "tablet-lock.log"),
            "PBA_LEDGER": str(self.dir / "ledger-tablet.jsonl"), "ANDROID_SERIAL": TABLET_SERIAL})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"{OPPO_SERIAL}|{self.oppo_lock}|{self.dir}/ledger-oppo.jsonl")
        self.assertFalse(self.lock.exists())
        self.assertFalse((self.dir / "tablet-lock.log").exists())

    def test_the_oppo_and_the_tablet_locks_are_independent(self):
        tablet_holder = self.hold(None, wrapper=TABLET)
        self.assertEqual(self.oppo("--status").stdout.splitlines()[0], "free")
        result = self.oppo("true", env={"TABLET_LOCK_WAIT": "2"})
        self.assertEqual(result.returncode, 0, result.stderr)
        (self.dir / "release").touch()
        tablet_holder.wait(timeout=10)
        (self.dir / "release").unlink()
        oppo_holder = self.hold(None, wrapper=OPPO)
        self.assertTrue(self.oppo("--status").stdout.startswith("held"))
        status = subprocess.run([str(TABLET), "--status"], env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(status.stdout.splitlines()[0], "free")
        result = subprocess.run([str(TABLET), "true"], env={**self.env, "TABLET_LOCK_WAIT": "2"}, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        # While the OPPO is held, a second OPPO call is busy (exit 75) and does not run.
        busy = self.oppo("true", env={"TABLET_LOCK_WAIT": "1"})
        self.assertEqual(busy.returncode, 75, busy.stderr)
        (self.dir / "release").touch()
        oppo_holder.wait(timeout=10)

    def test_both_locks_are_held_at_the_same_time(self):
        tablet_holder = self.hold(None, wrapper=TABLET)
        started = self.dir / "started"
        started.unlink()
        oppo_holder = self.hold(None, wrapper=OPPO)
        self.assertIsNone(tablet_holder.poll())
        self.assertIsNone(oppo_holder.poll())

    def test_install_and_test_runs_for_the_oppo(self):
        apk = self.dir / "auth-lab.apk"
        apk.write_bytes(b"apk")
        self.put("device_apk", b"apk")
        out = self.dir / "serial.txt"
        env = {"INSTALL_FORCE": "1"}
        result = subprocess.run([str(OPPO), "install-and-test", "--apk", str(apk), "--", "bash", "-c", f'echo "$ANDROID_SERIAL" > {out}'],
                                env={**self.env, **env}, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(out.read_text().strip(), OPPO_SERIAL)
        self.assertTrue(any(line.startswith("install -r") for line in self.adb_log()), self.adb_log())
        self.assertTrue(self.oppo_lock.exists())
        self.assertFalse(self.lock.exists())

    def test_install_and_test_usage_error_comes_from_the_script(self):
        result = self.oppo("install-and-test", "--bogus")
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage: scripts/install-and-test", result.stderr)

    def test_oppo_serial_override(self):
        result = self.oppo("bash", "-c", 'echo "$ANDROID_SERIAL"', env={"OPPO_SERIAL": "OTHERSERIAL"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "OTHERSERIAL")

    def test_no_arguments_is_a_usage_error(self):
        result = self.oppo()
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage: scripts/oppo", result.stderr)

    def test_exit_code_is_the_commands(self):
        self.assertEqual(self.oppo("bash", "-c", "exit 7").returncode, 7)


if __name__ == "__main__":
    unittest.main()
