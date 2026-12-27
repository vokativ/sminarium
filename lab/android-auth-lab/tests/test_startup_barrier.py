"""The startup sweep's verdict as the admission of every local session (src/StartupBarrier.java), and the clearing of the login-link files
a dead app left (src/LoginLinkChannel.java), before any broker is bound.

    python3 -m unittest lab/android-auth-lab/tests/test_startup_barrier.py -v

  * tests/StartupBarrierCheck.java: a finished sweep with survivors or a failed clearing admits nothing, a confirmed one does, a later
    clean sweep confirms, a failing one never undoes it;
  * a host-death restart: the files the real vibe-login.py leaves (the renamed channel file, a half-written .tmp sibling) in a directory
    are gone when a new process's sweep has settled, and only then does the admission open.
No device. The Android entry points (AuthLabActivity, JobSessions, SessionRunner) call AuthLabApplication.awaitStartupContained(), which
is this barrier (evidence label [ws]).
"""
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(HERE))
from test_jobserver import BIN, JAR  # noqa: E402

LOGIN = LAB / "assets" / "vibe-login.py"
CHECK = "com.vokativ.phoneagent.authlab.StartupBarrierCheck"


@unittest.skipUnless(BIN and JAR, "needs JDK 17 and the SDK's android-36 android.jar")
class StartupBarrierTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = pathlib.Path(tempfile.mkdtemp(prefix="startup-barrier-"))
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "-source", "8", "-target", "8", "-Xlint:-options", "-nowarn", "-bootclasspath", JAR,
                        "-d", cls.build, LAB / "src/StartupBarrier.java", LAB / "src/LoginLinkChannel.java", LAB / "src/Json.java"], check=True)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "17", "-cp", cls.build, "-d", cls.build, HERE / "StartupBarrierCheck.java"], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.build, True)

    def run_check(self, *args):
        return subprocess.run([BIN / "java", "-cp", self.build, CHECK, *args], capture_output=True, text=True, timeout=120)

    def test_a_local_admission_needs_a_confirmed_sweep_with_no_broker_bound(self):
        done = self.run_check()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ALL PASS", done.stdout)
        self.assertGreaterEqual(done.stdout.count("PASS "), 15)

    def test_the_link_files_of_a_dead_app_are_gone_before_the_next_harness_is_admitted(self):
        spec = importlib.util.spec_from_file_location("vibe_login_for_barrier", LOGIN)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        directory = pathlib.Path(tempfile.mkdtemp(prefix="login-link-"))
        self.addCleanup(shutil.rmtree, directory, True)
        channel = directory / "20261102T000000Z-vibe"
        old = os.environ.get("PHONEAGENT_LOGIN_LINK_FILE")
        os.environ["PHONEAGENT_LOGIN_LINK_FILE"] = str(channel)
        try:
            self.assertTrue(module.hand_over("https://login.mistral.test/vibe/sign-in?process=abc&complete_token=0123456789abcdef"))
        finally:
            if old is None:
                os.environ.pop("PHONEAGENT_LOGIN_LINK_FILE")
            else:
                os.environ["PHONEAGENT_LOGIN_LINK_FILE"] = old
        (directory / "20261102T000100Z-vibe.tmp").write_text(json.dumps({"sign_in_url": "https://login.mistral.test/y?complete_token=fedcba"}))
        self.assertEqual(len(list(directory.iterdir())), 2)  # what the app's death left: the link of one session, the half-written one of another
        done = self.run_check(str(directory))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("contained=true left=0", done.stdout)
        self.assertEqual(list(directory.iterdir()), [])

    def test_only_the_binding_waits_for_the_sweep_alone(self):
        """The Android entry points cannot run on the workstation. What they call is read from the source: a local admission asks for a confirmed sweep,
        and only the server's and the broker's binding (JobSessions.ensureServer and start) takes a finished one."""
        for name in ("AuthLabActivity", "SessionRunner"):
            self.assertNotIn("awaitStartupSweep(", (LAB / f"src/{name}.java").read_text(), name)
            self.assertIn("awaitStartupContained(", (LAB / f"src/{name}.java").read_text(), name)
        jobs = (LAB / "src/JobSessions.java").read_text()
        self.assertEqual(jobs.count("awaitStartupSweep("), 2, "ensureServer and start")
        self.assertEqual(jobs.count("awaitStartupContained("), 2, "a sign-in and a job")


if __name__ == "__main__":
    unittest.main()
