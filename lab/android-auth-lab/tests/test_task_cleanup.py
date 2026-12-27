"""The per-task clean-up (docs/ACP.md 9.6, 27 November 2026): the ptyrun keeper and ProcessSupervisor.stopTask, on a real Linux kernel.

    python3 -m unittest lab/android-auth-lab/tests/test_task_cleanup.py -v

  * native/ptyrun (-setsid -keep), built for this machine: it runs a command as its child, reaps every orphan (it is a child subreaper), closes
    its streams when the command has gone, exits with the command's status once nothing is left, and passes SIGTERM on;
  * tests/TaskCleanupCheck.java: the real ProcessSupervisor (a Linux shim for its kernel calls) and that keeper run two tasks that leave the
    awkward processes a harness's tools leave (a SIGTERM-proof session leader, an environment-less daemon with no marker, a double-fork orphan, a
    process that forks when told to stop) and a bystander; stopping A ends all of A and none of B or the bystander; and an adapter that dies first.
    The same scenario (src/TaskCleanupScenario.java) runs on the tablet through the real adapter launch (cancel_test.py --test neighbour).
Evidence label [ws]: Linux, not Android; the Android kernel and seccomp are the device runs'.
"""
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
COMMON = LAB.parent / "android-lab-common/src/com/vokativ/phoneagent/lab"
PTYRUN = LAB / "native/ptyrun"
sys.path.insert(0, str(HERE))
from test_jobserver import BIN, JAR  # noqa: E402

PACKAGE = "com.vokativ.phoneagent.authlab"
GO = shutil.which("go") or str(pathlib.Path.home() / ".local/share/mise/installs/go/1.27.4/bin/go")
LINUX = sys.platform.startswith("linux") and all(shutil.which(tool) for tool in ("setsid", "env", "sleep", "kill", "sh"))


def process_alive(pid):
    try:
        with open(f"/proc/{pid}/stat") as stat:
            return stat.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


@unittest.skipUnless(LINUX and pathlib.Path(GO).is_file(), "needs Linux and Go")
class KeeperTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = pathlib.Path(tempfile.mkdtemp(prefix="ptyrun-keeper-"))
        cls.keeper = cls.build / "ptyrun"
        subprocess.run([GO, "-C", str(PTYRUN), "build", "-trimpath", "-o", str(cls.keeper), "."], check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.build, True)

    def keep(self, script, **kwargs):
        # The keeper calls setsid(): it must not be a process group leader, as the app's children are not (subprocess starts it so).
        return subprocess.Popen([str(self.keeper), "-setsid", "-keep", "--", "/bin/sh", "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)

    def test_the_commands_exit_status_is_the_keepers(self):
        for script, want in (("exit 0", 0), ("exit 3", 3), ("kill -TERM $$", 143), ("kill -KILL $$", 137)):
            keeper = self.keep(script)
            keeper.communicate(timeout=20)
            self.assertEqual(keeper.returncode, want, script)

    def test_the_commands_exit_status_is_in_the_status_file_while_a_reader_stalls(self):
        status = self.build / "status-exit"
        status.unlink(missing_ok=True)
        # The command writes more than the app-side pipe takes in one go (the rest waits in the relay) and exits 7; nobody reads: the keeper is stuck draining, yet the status file already carries the status ("exit 7", then "done 7" once nothing of the task is left).
        keeper = subprocess.Popen([str(self.keeper), "-setsid", "-keep", "-status", str(status), "--", "/bin/sh", "-c", "head -c 100000 /dev/zero; exit 7"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = time.time() + 10
            text = ""
            while time.time() < deadline and text.split(" ")[-1].strip() != "7":
                text = status.read_text() if status.exists() else ""
                time.sleep(0.05)
            self.assertIn(text.strip(), ("exit 7", "done 7"), text)
            self.assertIsNone(keeper.poll(), "the keeper is still relaying to a reader that reads nothing")
        finally:
            keeper.kill()
            keeper.communicate()

    def test_only_a_drained_stdout_is_marked(self):
        status = self.build / "status-cut"
        for f in (status, pathlib.Path(str(status) + ".drained")):
            f.unlink(missing_ok=True)
        # More than the pipes hold, nobody reads: after the 10 s stall the keeper closes stdout, and the ".cut" mark is written before the close.
        keeper = subprocess.Popen([str(self.keeper), "-setsid", "-keep", "-status", str(status), "--", "/bin/sh", "-c", "(head -c 2000000 /dev/zero &); exit 0"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:  # the command exits at once; its orphan keeps writing into a relay nobody reads
            deadline = time.time() + 30
            while time.time() < deadline and not status.exists():
                time.sleep(0.2)
            time.sleep(12)  # past the 10 s stall: the stream was cut
            self.assertFalse(pathlib.Path(str(status) + ".drained").exists(), "a cut stdout has no drained mark")
            clean = self.build / "status-clean"
            done = subprocess.run([str(self.keeper), "-setsid", "-keep", "-status", str(clean), "--", "/bin/sh", "-c", "echo hi"], capture_output=True, timeout=20)
            self.assertEqual(done.stdout, b"hi\n")
            self.assertTrue(pathlib.Path(str(clean) + ".drained").exists(), "a drained stdout is marked")
        finally:
            keeper.kill()
            keeper.communicate()

    def test_a_command_that_cannot_start_exits_127_and_a_missing_setsid_flag_is_refused(self):
        done = subprocess.run([str(self.keeper), "-setsid", "-keep", "--", "/no/such/program"], capture_output=True, text=True, timeout=20)
        self.assertEqual(done.returncode, 127)
        self.assertIn("exec", done.stderr)
        done = subprocess.run([str(self.keeper), "-keep", "--", "/bin/true"], capture_output=True, text=True, timeout=20)
        self.assertEqual(done.returncode, 2)

    def test_the_command_runs_in_a_session_of_its_own_below_a_keeper_of_its_own(self):
        keeper = self.keep("ps -o pid=,ppid=,pgid=,sid= -p $$; sleep 0")
        out, _ = keeper.communicate(timeout=20)
        pid, ppid, pgid, sid = (int(field) for field in out.split())
        self.assertEqual(ppid, keeper.pid)
        self.assertEqual((pgid, sid), (pid, pid))
        self.assertNotEqual(os.getpgid(keeper.pid) if process_alive(keeper.pid) else keeper.pid, os.getpgid(0))

    def test_an_orphan_with_no_environment_and_a_session_of_its_own_stays_below_the_keeper(self):
        keeper = self.keep("setsid env -i /usr/bin/sleep 61 </dev/null >/dev/null 2>&1 & exit 7")
        try:
            end = keeper.stdout.read()  # the keeper closed its streams when the command exited: the end of the stream comes at once
            self.assertEqual(end, b"")
            time.sleep(0.3)
            self.assertIsNone(keeper.poll(), "the keeper stays while an orphan runs")
            children = subprocess.run(["pgrep", "-P", str(keeper.pid)], capture_output=True, text=True).stdout.split()
            self.assertEqual(len(children), 1, children)
            self.assertIn("sleep", pathlib.Path(f"/proc/{children[0]}/cmdline").read_bytes().decode())
            os.kill(int(children[0]), signal.SIGKILL)
            keeper.wait(timeout=10)
            self.assertEqual(keeper.returncode, 7, "the keeper exits with the command's status once nothing is left")
        finally:
            self.kill_owned(keeper)

    def test_sigterm_goes_to_the_commands_group_and_the_keeper_follows(self):
        keeper = self.keep("/usr/bin/sleep 62 & wait")
        try:
            time.sleep(0.5)
            keeper.send_signal(signal.SIGTERM)
            keeper.wait(timeout=10)
            self.assertEqual(keeper.returncode, 143)
        finally:
            self.kill_owned(keeper)

    def test_a_refused_subreaper_never_starts_the_command(self):
        done = subprocess.run([GO, "-C", str(PTYRUN), "test", "-run", "TestRefusedSubreaperNeverStartsTheCommand", "-count=1", "."], capture_output=True, text=True, timeout=300)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    @staticmethod
    def kill_owned(keeper):
        """Ends the keeper this test started through its own Popen handle, and nothing else."""
        # Only the Popen handle this test owns is signalled (no pid is looked up): the short sleeps the tests leave end by themselves.
        if keeper.poll() is None:
            keeper.kill()
        keeper.wait()
        for stream in (keeper.stdout, keeper.stderr):
            if stream:
                stream.close()


@unittest.skipUnless(LINUX and pathlib.Path(GO).is_file() and BIN and JAR, "needs Linux, Go, JDK 17 and the SDK's android-36 android.jar")
class StopTaskTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = pathlib.Path(tempfile.mkdtemp(prefix="task-cleanup-"))
        cls.keeper = cls.build / "ptyrun"
        subprocess.run([GO, "-C", str(PTYRUN), "build", "-trimpath", "-o", str(cls.keeper), "."], check=True, capture_output=True)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "-source", "8", "-target", "8", "-Xlint:-options", "-nowarn", "-bootclasspath", JAR,
                        "-d", cls.build, COMMON / "ProcessSupervisor.java", COMMON / "LabFiles.java", LAB / "src/TaskCleanupScenario.java"], check=True)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "17", "-cp", cls.build, "-d", cls.build, HERE / "TaskCleanupCheck.java"], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.build, True)

    def test_stopping_one_task_ends_all_of_it_and_nothing_else(self):
        done = subprocess.run([BIN / "java", "-cp", self.build, f"{PACKAGE}.TaskCleanupCheck", self.keeper], capture_output=True, text=True, timeout=300)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ALL PASS", done.stdout)
        self.assertGreaterEqual(done.stdout.count("PASS "), 17, done.stdout)


if __name__ == "__main__":
    unittest.main()
