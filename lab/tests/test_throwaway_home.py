"""lab/throwaway_home.py: the command sees a 0700 throwaway HOME with a reflink copy of the harness cache, and the home is gone after a
normal exit, a failing command, SIGTERM, SIGHUP and two SIGTERMs in a row (the command is stopped first, then the home is deleted); a
command killed by a signal gives 128 + the signal; sweep_stale removes only old homes of dead pids. `ThrowawayHomeTest` uses the real
~/.phone-agent-harness-cache read-only (a reflink copy; nothing is written to it) and skips where that is missing or cannot be reflinked;
`IsolatedTest` uses a small fake HOME and a `cp` shim that copies plainly, so it runs anywhere. Run: python3 -m unittest lab/tests/test_throwaway_home.py
"""
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest

LAB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(LAB))
import throwaway_home  # noqa: E402

SCRIPT = LAB / "throwaway_home.py"
CACHE = Path.home() / ".phone-agent-harness-cache"
PROBE = "import os,stat,sys;h=os.environ['HOME'];open(sys.argv[1],'w').write(h+' '+oct(stat.S_IMODE(os.stat(h).st_mode))+' '+str(os.path.isdir(h+'/.phone-agent-harness-cache')))"
# the script with a one-second grace period instead of ten, so a command that ignores SIGTERM does not make a test wait 10 s
SHORT_GRACE = f"import sys; sys.path.insert(0, {str(LAB)!r}); import throwaway_home; throwaway_home.GRACE = 1; sys.exit(throwaway_home.main(sys.argv[1:]))"


@unittest.skipUnless(CACHE.is_dir(), "no harness cache on this machine")
class ThrowawayHomeTest(unittest.TestCase):
    def run_script(self, *command, parent=None, **kwargs):
        option = ["--parent", parent] if parent else []
        return subprocess.run([sys.executable, str(SCRIPT), *option, "--", *command], capture_output=True, text=True, **kwargs)

    def skip_without_reflink(self, done):
        if done.returncode == 2 and "reflink" in done.stderr:
            self.skipTest("no reflinks on this filesystem: " + done.stderr.strip())

    def test_the_command_sees_a_private_home_with_the_cache_and_it_is_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            done = self.run_script(sys.executable, "-c", PROBE, str(out))
            self.skip_without_reflink(done)
            self.assertEqual(done.returncode, 0, done.stderr)
            home, mode, has_cache = out.read_text().split()
            self.assertEqual((mode, has_cache), ("0o700", "True"))
            self.assertNotEqual(home, str(Path.home()))
            self.assertFalse(os.path.exists(home))

    def test_the_command_status_is_passed_on_and_the_home_is_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            done = self.run_script("sh", "-c", f'echo $HOME > {out}; exit 7')
            self.skip_without_reflink(done)
            self.assertEqual(done.returncode, 7)
            self.assertFalse(os.path.exists(out.read_text().strip()))

    def test_a_command_that_cannot_start_leaves_nothing(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as parent:  # a --parent on the cache's filesystem, so the home can only be in here
            done = self.run_script("/nonexistent/command", parent=parent)
            self.skip_without_reflink(done)
            self.assertEqual(done.returncode, 127)
            self.assertEqual(os.listdir(parent), [], "the throwaway home was left behind")

    def terminate_midrun(self, number):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            process = subprocess.Popen([sys.executable, str(SCRIPT), "--", "sh", "-c", f'echo $HOME > {out}.tmp; mv {out}.tmp {out}; mkdir -p $HOME/ro; touch $HOME/ro/f; chmod a-w $HOME/ro; sleep 60'],
                                       stderr=subprocess.PIPE, text=True)
            for _ in range(200):
                if out.exists() or process.poll() is not None:
                    break
                time.sleep(0.1)
            if process.poll() is not None:
                self.skip_without_reflink(subprocess.CompletedProcess([], process.returncode, "", process.stderr.read()))
                self.fail(process.stderr.read())
            time.sleep(0.3)
            home = out.read_text().strip()
            self.assertTrue(os.path.isdir(home))
            process.send_signal(number)
            self.assertEqual(process.wait(timeout=30), 128 + number)
            process.stderr.close()
            self.assertFalse(os.path.exists(home))

    def test_sigterm_midrun_deletes_the_home_even_with_read_only_directories(self):
        self.terminate_midrun(signal.SIGTERM)

    def test_sighup_midrun_deletes_the_home(self):
        self.terminate_midrun(signal.SIGHUP)

    def test_sigint_midrun_deletes_the_home(self):
        self.terminate_midrun(signal.SIGINT)


class IsolatedTest(unittest.TestCase):
    """The script against a fake HOME with a tiny cache; `cp --reflink=always` is a shim that copies plainly (no reflink filesystem needed)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home, self.parent = self.root / "home", self.root / "parent"
        (self.home / ".phone-agent-harness-cache" / "harnesses").mkdir(parents=True)
        (self.home / ".phone-agent-harness-cache" / "harnesses" / "harnesses.json").write_text("{}")
        self.parent.mkdir()
        shim = self.root / "bin"
        shim.mkdir()
        (shim / "cp").write_text(f'#!/bin/sh\nexec {shutil.which("cp")} -a "$3" "$4"\n')  # cp -a --reflink=always SRC DST
        (shim / "cp").chmod(0o755)
        self.env = {**os.environ, "HOME": str(self.home), "PATH": f"{shim}:{os.environ['PATH']}", "XDG_RUNTIME_DIR": str(self.root / "runtime")}

    def start(self, *command, short_grace=False):
        base = [sys.executable, "-c", SHORT_GRACE] if short_grace else [sys.executable, str(SCRIPT)]
        return subprocess.Popen([*base, "--parent", str(self.parent), "--", *command], env=self.env, stderr=subprocess.PIPE, text=True)

    def run_script(self, *command):
        process = self.start(*command)
        _, errors = process.communicate(timeout=60)
        return process.returncode, errors

    def test_a_command_that_cannot_start_leaves_nothing(self):
        status, errors = self.run_script("/nonexistent/command")
        self.assertEqual(status, 127, errors)
        self.assertEqual(os.listdir(self.parent), [], "the throwaway home was left behind")

    def test_a_command_killed_by_a_signal_gives_128_plus_the_signal_and_leaves_nothing(self):
        status, errors = self.run_script("sh", "-c", "kill -TERM $$")
        self.assertEqual(status, 128 + signal.SIGTERM, errors)  # not 256 - 15 = 241
        self.assertEqual(os.listdir(self.parent), [])
        status, _ = self.run_script("sh", "-c", "kill -KILL $$")
        self.assertEqual(status, 128 + signal.SIGKILL)

    def test_the_status_of_a_normal_command_is_passed_on(self):
        status, errors = self.run_script("sh", "-c", "exit 7")
        self.assertEqual(status, 7, errors)
        self.assertEqual(os.listdir(self.parent), [])

    def test_two_sigterms_in_a_row_stop_the_command_before_the_home_is_deleted(self):
        """The review's reproduction: a command that ignores SIGTERM and keeps writing into HOME, two SIGTERMs 0.3 s apart. The second one
        used to abort the wait before the SIGKILL, and the home was deleted under the live command."""
        pidfile, homefile, beat = self.root / "pid", self.root / "home-seen", self.root / "beat"
        body = f'trap "" TERM; echo $$ > {pidfile}; echo $HOME > {homefile}; while :; do echo x >> "$HOME/log"; echo y >> {beat}; sleep 0.1; done'
        process = self.start("sh", "-c", body, short_grace=True)
        self.addCleanup(process.stderr.close)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        for _ in range(300):
            if (beat.exists() and beat.stat().st_size and homefile.exists()) or process.poll() is not None:
                break
            time.sleep(0.1)
        self.assertIsNone(process.poll(), process.stderr.read() if process.poll() is not None else "")
        home, pid = Path(homefile.read_text().strip()), int(pidfile.read_text())
        self.assertTrue(home.is_dir())
        self.addCleanup(lambda: os.path.exists(f"/proc/{pid}") and os.kill(pid, signal.SIGKILL))
        process.send_signal(signal.SIGTERM)
        time.sleep(0.3)
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.wait(timeout=60), 128 + signal.SIGTERM)
        self.assertFalse(os.path.exists(f"/proc/{pid}"), "the command outlived the script")
        self.assertFalse(home.exists(), "the home was not deleted")
        size = beat.stat().st_size
        time.sleep(0.5)
        self.assertEqual(beat.stat().st_size, size, "the command was still writing after the script exited")

    def test_a_background_child_that_outlives_the_command_is_stopped_before_the_home_is_deleted(self):
        """The review's reproduction: the command exits 0 at once, but a child it left in the background would create $HOME after 2 s.
        The group used to be stopped only on a signal, so the home was deleted and then recreated by the straggler."""
        pidfile, homefile = self.root / "pid", self.root / "home-seen"
        body = f'echo $$ > {pidfile}; echo $HOME > {homefile}; (sleep 2; mkdir -p "$HOME"; echo result > "$HOME/result") >/dev/null 2>&1 &'
        process = self.start("sh", "-c", body, short_grace=True)
        self.addCleanup(process.stderr.close)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        _, errors = process.communicate(timeout=60)
        self.assertEqual(process.returncode, 0, errors)
        home, pgid = Path(homefile.read_text().strip()), int(pidfile.read_text())
        self.addCleanup(lambda: throwaway_home.group_gone(pgid) or os.killpg(pgid, signal.SIGKILL))
        self.assertFalse(home.exists(), "the home was not deleted")
        self.assertTrue(throwaway_home.group_gone(pgid), "a process of the command's group is still alive")
        time.sleep(3)
        self.assertFalse(home.exists(), "a leftover child recreated the home after it was deleted")
        self.assertEqual(os.listdir(self.parent), [])


class RemoveTreeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_read_only_and_unreadable_directories_are_removed(self):
        home = self.root / "home"
        (home / "ro" / "deeper").mkdir(parents=True)
        (home / "none").mkdir()
        for path in (home / "ro" / "f", home / "ro" / "deeper" / "g", home / "none" / "f"):
            path.write_text("x")
        (home / "ro" / "deeper").chmod(0o500)
        (home / "ro").chmod(0o500)
        (home / "none").chmod(0o000)
        self.assertTrue(throwaway_home.remove_tree(home))
        self.assertFalse(home.exists())

    def test_a_symlinked_root_is_unlinked_and_its_target_is_untouched(self):
        target = self.root / "target"
        (target / "sub").mkdir(parents=True)
        (target / "sub" / "f").write_text("keep")
        target.chmod(0o500)
        (target / "sub").chmod(0o500)
        self.addCleanup(target.chmod, 0o700)
        self.addCleanup((target / "sub").chmod, 0o700)
        link = self.root / "home"
        link.symlink_to(target)
        throwaway_home.make_removable(link)  # the walker itself refuses a symlink
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o500)
        self.assertEqual(stat.S_IMODE((target / "sub").stat().st_mode), 0o500)
        self.assertTrue(throwaway_home.remove_tree(link))
        self.assertFalse(os.path.lexists(link))
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o500)
        self.assertEqual(stat.S_IMODE((target / "sub").stat().st_mode), 0o500)
        self.assertEqual((target / "sub" / "f").read_text(), "keep")

    def test_the_parent_of_the_home_is_never_chmodded(self):
        """A top-level failure used to chmod the throwaway's parent (/tmp: EPERM traceback; a user's own directory: its mode silently changed)."""
        parent = self.root / "parent"
        home = parent / "home"
        (home / "sub").mkdir(parents=True)
        (home / "sub" / "f").write_text("x")
        parent.chmod(0o500)  # the home itself cannot be unlinked now
        self.addCleanup(parent.chmod, 0o700)
        self.assertFalse(throwaway_home.remove_tree(home))  # reported, not raised
        self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o500)


class SweepStaleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.parent = Path(self.tmp.name)
        finished = subprocess.Popen(["true"])
        finished.wait()
        self.dead = finished.pid  # a pid that has just ended

    def make(self, name, age=7200):
        path = self.parent / name
        path.mkdir()
        (path / "f").write_text("x")
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
        return path

    def test_an_old_home_of_a_dead_script_is_removed_read_only_directories_included(self):
        stale = self.make(f"pba-home-{self.dead}-abcd")
        (stale / "ro").mkdir()
        (stale / "ro" / "f").write_text("x")
        (stale / "ro").chmod(0o500)
        stamp = time.time() - 7200  # adding "ro" changed the home's mtime
        os.utime(stale, (stamp, stamp))
        self.assertEqual(throwaway_home.sweep_stale([self.parent]), [str(stale)])
        self.assertFalse(stale.exists())

    def test_everything_that_is_not_certainly_stale_stays(self):
        keep = [
            self.make(f"pba-home-{os.getpid()}-live"),            # the script is alive
            self.make(f"pba-home-{self.dead}-young", age=60),     # dead pid, but maybe mid-creation or in use: under an hour old
            self.make("pba-home-notapid-abcd"),                   # not a pid
            self.make("pba-home-99999999999999999999-big"),       # a pid no kernel has
            self.make("pba-home--empty"),
            self.make("other-dir"),
        ]
        elsewhere = self.make("elsewhere")
        (self.parent / f"pba-home-{self.dead}-link").symlink_to(elsewhere)  # a symlink is never followed or removed
        (self.parent / f"pba-home-{self.dead}-file").write_text("x")       # nor is a plain file
        stamp = time.time() - 7200
        os.utime(self.parent / f"pba-home-{self.dead}-file", (stamp, stamp))
        self.assertEqual(throwaway_home.sweep_stale([self.parent]), [])
        for path in keep + [elsewhere, self.parent / f"pba-home-{self.dead}-link", self.parent / f"pba-home-{self.dead}-file"]:
            self.assertTrue(os.path.lexists(path), path)
        self.assertTrue((elsewhere / "f").exists())

    def test_the_age_limit_is_a_parameter(self):
        young = self.make(f"pba-home-{self.dead}-young", age=120)
        self.assertEqual(throwaway_home.sweep_stale([self.parent], min_age=60), [str(young)])

    def test_errors_are_skipped_not_raised(self):
        stale = self.make(f"pba-home-{self.dead}-abcd")
        locked = self.parent / "locked"
        locked.mkdir()
        (locked / f"pba-home-{self.dead}-inner").mkdir()
        locked.chmod(0o000)
        self.addCleanup(locked.chmod, 0o700)
        removed = throwaway_home.sweep_stale([self.parent / "missing", self.parent / "pba-home-x" / "nope", locked, self.parent])
        self.assertEqual(removed, [str(stale)])


if __name__ == "__main__":
    unittest.main()
