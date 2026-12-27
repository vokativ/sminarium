"""runner_common.py: adb that fails loudly, and a child that is stopped so that its own clean-up runs (subprocess.run would SIGKILL it
on a timeout and skip it). Real short-lived Python children, no adb.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import contextlib
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import runner_common as rc  # noqa: E402

# The ready file is written inside the try: a SIGINT after it always runs the finally. The parent waits for it (see started) instead of sleeping a
# guessed time, because under load the interpreter may need seconds to get here.
# The children idle in short sleeps (IDLE), never one long time.sleep(60): CPython runs a Python signal handler only at the next bytecode check or
# when a blocking call is interrupted (EINTR). A signal that arrives after the last check but before the long sleep has entered its syscall (the
# parent signals the moment it has read 'ready', and under CPU load the child is often preempted exactly there) interrupts nothing, the handler
# does not run, and the child sleeps on until SIGTERM (observed: 32 of 60 stops lost under load; SigPnd empty, handler not entered). A short sleep
# returns within 50 ms and the next bytecode check runs the handler. This is a property of the child's interpreter, not of stop_child.
IDLE = "while True:\n    time.sleep(0.05)\n"
CHILD = """
import pathlib, signal, sys, time
signal.signal(signal.SIGINT, signal.default_int_handler)
marker = pathlib.Path(sys.argv[1])
try:
    pathlib.Path(sys.argv[1] + ".ready").touch()
    while True:
        time.sleep(0.05)
finally:
    marker.write_text("restored")
"""


@contextlib.contextmanager
def started(marker, interrupt=False):
    """The first Popen.communicate of the block (run_child's) first waits until the CHILD of `marker` has entered its try block (60 s at most: an
    upper bound, the wait ends when the file appears), then goes on as it would: its own timeout counts from there. With interrupt it raises
    KeyboardInterrupt instead, as a SIGTERM of the parent does."""
    real_communicate = subprocess.Popen.communicate
    calls = []
    ready = pathlib.Path(str(marker) + ".ready")

    def communicate(self, *args, **kwargs):
        if not calls:
            calls.append(1)
            deadline = time.monotonic() + 60
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            if interrupt:
                raise KeyboardInterrupt("SIGTERM")
        return real_communicate(self, *args, **kwargs)

    with mock.patch.object(subprocess.Popen, "communicate", communicate):
        yield


class Adb(unittest.TestCase):
    def completed(self, code, out="", err=""):
        return subprocess.CompletedProcess([], code, out, err)

    def test_a_failing_command_is_an_error_not_an_empty_answer(self):
        with mock.patch.object(rc.subprocess, "run", return_value=self.completed(1, "", "device offline")):
            with self.assertRaises(rc.AdbError):
                rc.adb("s", "shell", "getprop", "x")
            self.assertEqual(rc.adb("s", "shell", "getprop", "x", check=False), "")

    def test_a_timeout_is_an_error(self):
        with mock.patch.object(rc.subprocess, "run", side_effect=subprocess.TimeoutExpired("adb", 5)):
            with self.assertRaises(rc.AdbError):
                rc.adb("s", "shell", "getprop", "x", timeout=5)

    def test_success_returns_stdout(self):
        with mock.patch.object(rc.subprocess, "run", return_value=self.completed(0, "false\n")):
            self.assertEqual(rc.adb("s", "shell", "getprop", "x"), "false\n")


class Child(unittest.TestCase):
    def run_child(self, timeout):
        with tempfile.TemporaryDirectory() as tmp:
            marker = pathlib.Path(tmp) / "marker"
            started_at = time.time()
            with started(marker):
                result = rc.run_child([sys.executable, "-c", CHILD, str(marker)], tmp, timeout)
            return result, marker.exists() and marker.read_text(), time.time() - started_at

    def test_a_child_that_times_out_gets_to_run_its_cleanup(self):
        (code, out, err, timed_out), marker, seconds = self.run_child(1)
        self.assertTrue(timed_out)
        self.assertEqual(marker, "restored")  # subprocess.run would have killed it first
        self.assertLess(seconds, 60)  # nothing hangs; the child's start-up under load counts here too

    def test_a_child_that_finishes_is_returned_as_is(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err, timed_out = rc.run_child([sys.executable, "-c", "print('hi'); raise SystemExit(3)"], tmp, 30)
        self.assertEqual((code, out.strip(), timed_out), (3, "hi", False))

    def test_an_interrupt_of_the_parent_stops_the_child_with_its_cleanup_and_is_raised_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = pathlib.Path(tmp) / "marker"
            with started(marker, interrupt=True):
                with self.assertRaises(KeyboardInterrupt):
                    rc.run_child([sys.executable, "-c", CHILD, str(marker)], tmp, 30)
            self.assertEqual(marker.read_text(), "restored")


class Escalation(unittest.TestCase):
    """stop_child with short graces against children that behave in the ways the fix check named."""

    def start(self, body, tmp):
        marker = pathlib.Path(tmp) / "marker"
        script = ("import pathlib, signal, sys, time\nmarker = pathlib.Path(sys.argv[1])\n" + body +
                  "\nprint('ready', flush=True)\n" + IDLE)
        proc = subprocess.Popen([sys.executable, "-c", script, str(marker)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(proc.stdout.readline().strip(), "ready")
        return proc, marker

    def test_a_slow_cleanup_inside_the_grace_finishes(self):
        with tempfile.TemporaryDirectory() as tmp:
            # A cleanup of 1.5 s against a grace of 60 s: the grace is only the upper bound before SIGTERM (a passing run takes the cleanup's 1.5 s), so a
            # machine that stalls for tens of seconds still leaves the cleanup inside it, and the gap (58 s) is what the property needs.
            proc, marker = self.start("def stop(*a):\n    time.sleep(1.5)\n    marker.write_text('restored')\n    raise SystemExit(0)\n"
                                      "signal.signal(signal.SIGINT, stop)", tmp)
            rc.stop_child(proc, graces=(60, 30))
            self.assertEqual(marker.read_text(), "restored")

    def test_a_child_that_ignores_sigint_is_stopped_by_sigterm_and_its_handler_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc, marker = self.start("signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
                                      "def term(*a):\n    marker.write_text('terminated')\n    raise SystemExit(0)\n"
                                      "signal.signal(signal.SIGTERM, term)", tmp)
            rc.stop_child(proc, graces=(0.5, 60))  # the 0.5 s is the SIGINT grace that this test lets run out; the second one is an upper bound
            self.assertEqual(marker.read_text(), "terminated")

    def test_a_child_that_ignores_both_is_killed_and_nothing_hangs(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc, marker = self.start("signal.signal(signal.SIGINT, signal.SIG_IGN)\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)", tmp)
            started = time.time()
            rc.stop_child(proc, graces=(0.5, 0.5))
            self.assertEqual(proc.returncode, -9)
            self.assertLess(time.time() - started, 30)
            self.assertFalse(marker.exists())

    def test_a_cleanup_cut_short_by_the_escalation_is_the_documented_limit(self):
        # the cleanup starts on SIGINT but takes longer than the grace: SIGTERM ends it before it finishes
        with tempfile.TemporaryDirectory() as tmp:
            proc, marker = self.start("def stop(*a):\n    time.sleep(30)\n    marker.write_text('restored')\nsignal.signal(signal.SIGINT, stop)", tmp)
            rc.stop_child(proc, graces=(0.5, 5))
            self.assertFalse(marker.exists())


class Paths(unittest.TestCase):
    def test_a_relative_name_becomes_absolute_in_the_callers_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            here = os.getcwd()
            os.chdir(tmp)
            try:
                self.assertEqual(rc.resolve_output("out.jsonl"), os.path.join(os.path.realpath(tmp), "out.jsonl"))
                os.mkdir("results")
                self.assertEqual(rc.resolve_output("results/out.jsonl"), os.path.join(os.path.realpath(tmp), "results", "out.jsonl"))
            finally:
                os.chdir(here)

    def test_a_missing_directory_a_directory_name_and_a_symlink_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            for bad in (os.path.join(tmp, "nope", "out.jsonl"), tmp + "/", tmp):
                with self.assertRaises(ValueError, msg=bad):
                    rc.resolve_output(bad)
            os.symlink(os.path.join(tmp, "elsewhere"), os.path.join(tmp, "dangling.jsonl"))  # dangling: still a redirect
            with self.assertRaises(ValueError):
                rc.resolve_output(os.path.join(tmp, "dangling.jsonl"))

    def test_a_symlinked_directory_is_followed_so_children_and_parent_agree(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.mkdir(os.path.join(tmp, "real"))
            os.symlink(os.path.join(tmp, "real"), os.path.join(tmp, "link"))
            self.assertEqual(rc.resolve_output(os.path.join(tmp, "link", "out.jsonl")), os.path.join(os.path.realpath(tmp), "real", "out.jsonl"))

    def test_only_a_terminal_jsonl_is_replaced(self):
        self.assertEqual(rc.sibling("/d/out.jsonl", "-A-suite.jsonl"), "/d/out-A-suite.jsonl")
        self.assertEqual(rc.sibling("/d/out", "-A-suite.jsonl"), "/d/out-A-suite.jsonl")
        self.assertEqual(rc.sibling("/d/out.txt", "-A.jsonl"), "/d/out.txt-A.jsonl")
        self.assertEqual(rc.sibling("/runs.jsonl.d/my.jsonl.copy.jsonl", "-x.jsonl"), "/runs.jsonl.d/my.jsonl.copy-x.jsonl")

    def test_a_reserved_file_is_new_and_a_second_reservation_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "child.jsonl")
            rc.reserve_new(path)
            self.assertEqual(os.path.getsize(path), 0)
            with self.assertRaises(FileExistsError):
                rc.reserve_new(path)


class Handlers(unittest.TestCase):
    def test_sigterm_and_sighup_become_keyboard_interrupt_so_finally_blocks_run(self):
        import signal
        old = {n: signal.getsignal(n) for n in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
        try:
            rc.install_termination_handlers()
            for signum in (signal.SIGTERM, signal.SIGHUP):
                with self.assertRaises(KeyboardInterrupt):
                    os.kill(os.getpid(), signum)
                    time.sleep(1)
            self.assertIs(signal.getsignal(signal.SIGINT), signal.default_int_handler)
        finally:
            for signum, handler in old.items():
                signal.signal(signum, handler)


if __name__ == "__main__":
    unittest.main()
