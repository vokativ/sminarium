"""Tests for scripts/tablet with a fake adb: contention, --status (holder, waiters, OMP review lock), the wait timeout
(exit 75, command not run), stale and half-written waiter records, signals, FD 9 and stdin, TABLET_LOCK_HELD as a
refusal signal only (no nesting), flock errors, mutual exclusion, and that the holder's command is the executable's
name alone.

Run: python3 -m unittest discover -s scripts/tests
"""
import os
import re
import signal
import subprocess
import time
import unittest

from common import REPO, TABLET, FakeAdbCase, wait_for


class TabletTest(FakeAdbCase):
    def tablet(self, *args, env=None, **kwargs):
        kwargs.setdefault("timeout", 30)
        return subprocess.run([str(TABLET), *args], env={**self.env, **(env or {})}, capture_output=True, text=True, **kwargs)

    def popen(self, *args, env=None, **kwargs):
        process = subprocess.Popen([str(TABLET), *args], env={**self.env, **(env or {})}, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, **kwargs)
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

    def start_holder(self, who="alice", why="nightly run", **kwargs):
        """A tablet call that holds the lock until the file `release` appears. Returns the process."""
        started, release = self.dir / "started", self.dir / "release"
        # The script text carries a fake secret: --status must not show it.
        script = f"touch {started}; while [ ! -e {release} ]; do sleep 0.05; done; : SECRETXYZ"
        process = self.popen("bash", "-c", script, env={"TABLET_WHO": who, "TABLET_WHY": why}, **kwargs)
        wait_for(started.exists, message="the holder never started")
        return process

    def waiters_dir(self):
        return self.dir / "tablet.lock.waiters"

    def wait_for_waiters(self, count):
        wait_for(lambda: self.waiters_dir().is_dir() and len(list(self.waiters_dir().iterdir())) >= count,
                 message="the waiter did not register")

    def test_free(self):
        result = self.tablet("--status")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.splitlines()[0], "free")
        self.assertIn("waiting: nobody", result.stdout)
        self.assertIn("OMP review lock: free", result.stdout)

    def test_runs_and_propagates_exit_code_and_cleans_up(self):
        result = self.tablet("bash", "-c", "echo ran; exit 7")
        self.assertEqual((result.returncode, result.stdout), (7, "ran\n"))
        self.assertFalse((self.dir / "tablet.lock.holder").exists())
        self.assertEqual(self.tablet("--status").stdout.splitlines()[0], "free")
        # The wake command went to the tablet's serial, without eating stdin (see test_stdin_is_not_swallowed).
        self.assertTrue(any("-s TESTSERIAL shell input keyevent KEYCODE_WAKEUP" in line for line in self.adb_log()))

    def test_not_connected_exits_69_without_running(self):
        (self.fake / "no_device").touch()
        result = self.tablet("bash", "-c", f"touch {self.dir / 'ran'}")
        self.assertEqual(result.returncode, 69)
        self.assertFalse((self.dir / "ran").exists())
        self.assertFalse((self.dir / "tablet.lock.holder").exists())

    def test_status_shows_holder_waiters_and_omp_lock(self):
        holder = self.start_holder()
        waiter = self.popen("echo", "hello", env={"TABLET_WHO": "bob@other"})
        self.wait_for_waiters(1)
        omp = subprocess.Popen(["flock", str(self.omp_lock), "sleep", "30"], start_new_session=True)
        self.addCleanup(os.killpg, omp.pid, signal.SIGKILL)  # flock runs sleep as a child: kill both
        wait_for(lambda: self.omp_lock.exists() and subprocess.run(["flock", "-n", str(self.omp_lock), "true"]).returncode != 0,
                 message="the OMP lock holder did not start")
        status = self.tablet("--status").stdout
        self.assertTrue(status.startswith("held: alice, pid "), status)
        self.assertIn(f"pid {holder.pid}", status)
        self.assertIn("purpose: nightly run", status)
        self.assertIn("command: bash\n", status + "\n")  # the program's name and nothing else
        self.assertNotIn("SECRETXYZ", status)
        self.assertIn("waiting:\n  bob@other, pid", status)
        self.assertIn("OMP review lock: held", status)
        # Release: the waiter runs its command, then everything is clean again.
        (self.dir / "release").touch()
        out, _ = waiter.communicate(timeout=20)
        self.assertEqual((waiter.returncode, out), (0, "hello\n"))
        holder.wait(timeout=10)
        self.assertEqual(list(self.waiters_dir().iterdir()), [])
        after = self.tablet("--status").stdout
        self.assertEqual(after.splitlines()[0], "free")
        self.assertIn("waiting: nobody", after)

    def test_command_summary_is_only_the_executable_name(self):
        release, started = self.dir / "release", self.dir / "started"
        fake_bin = self.dir / "bin"
        fake_bin.mkdir()
        for name in ("sleep", "python3", "curl"):  # stand-ins that hold the lock until `release` appears
            (fake_bin / name).write_text(f"#!/bin/bash\ntouch {started}\nwhile [ ! -e {release} ]; do /bin/sleep 0.05; done\n")
            (fake_bin / name).chmod(0o755)
        cases = (
            (["sleep", "30", "--token=SECRET1"], "command: sleep"),
            (["env", "TOKEN=SECRET2", "sleep", "30"], "command: env"),
            (["python3", "-c", "print('SECRET3')"], "command: python3"),
            (["python3", "lab/android-auth-lab/run_suite.py", "--output", "x"], "command: python3"),
            (["curl", "--user", "owner:FAKEPASSWORD", "https://example.test/x"], "command: curl"),
            (["curl", "-u", "owner:FAKEPASSWORD", "--header", "Authorization: Bearer SECRET4"], "command: curl"),
            (["curl", "https://owner:FAKEPASSWORD@example.test/x?api_key=SECRET5"], "command: curl"),
            (["curl", "--url=https://example.test/?token=SECRET6", "--data", "SECRET7"], "command: curl"),
            ([str(fake_bin / "curl"), "--password", "SECRET8"], "command: curl"),
        )
        for argv, expected in cases:
            with self.subTest(argv=argv):
                started.unlink(missing_ok=True)
                release.unlink(missing_ok=True)
                process = self.popen(*argv, env={"PATH": f"{fake_bin}:{self.env['PATH']}"})
                wait_for(started.exists)
                status = self.tablet("--status").stdout
                holder_file = (self.dir / "tablet.lock.holder").read_text()
                release.touch()
                process.wait(timeout=10)
                self.assertIn("  " + expected, status.splitlines())
                for text in (status, holder_file):  # not in the status, and not in the holder file either
                    self.assertNotRegex(text, "SECRET|FAKEPASSWORD|owner|example|Bearer|--user|--url|run_suite")
                self.assertIn(f"cmd={expected.split()[-1]}\n", holder_file)

    def test_timeout_exits_75_and_does_not_run_the_command(self):
        holder = self.start_holder()
        result = self.tablet("bash", "-c", f"touch {self.dir / 'ran'}", env={"TABLET_LOCK_WAIT": "1"})
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertIn("giving up without running the command", result.stderr)
        self.assertFalse((self.dir / "ran").exists())
        self.assertEqual(list(self.waiters_dir().iterdir()), [])  # its waiter entry is gone
        self.assertIsNone(holder.poll())  # the holder was not disturbed, and its details are intact
        self.assertIn("held: alice", self.tablet("--status").stdout)

    def test_stale_waiter_is_ignored(self):
        dead = subprocess.Popen(["true"])
        dead.wait()
        self.waiters_dir().mkdir()
        (self.waiters_dir() / str(dead.pid)).write_text(f"who=ghost\nsince=2026-10-20T08:00:00Z\npid={dead.pid}\n")
        status = self.tablet("--status").stdout
        self.assertNotIn("ghost", status)
        self.assertIn("waiting: nobody", status)

    def test_waiter_records_are_published_atomically_and_status_never_deletes_an_incomplete_one(self):
        self.waiters_dir().mkdir()
        incomplete = self.waiters_dir() / "424242"  # no pid line yet: another process is still writing it
        incomplete.write_text("who=half\nsince=2026-10-20T08:00:00Z\n")
        temp = self.waiters_dir() / ".777.tmp"
        temp.write_text("who=temp\nsince=2026-10-20T08:00:00Z\npid=1\n")
        status = self.tablet("--status").stdout
        self.assertTrue(incomplete.exists() and temp.exists(), "status must not delete another process's unfinished record")
        self.assertNotIn("half", status)
        self.assertNotIn("temp", status)
        self.assertIn("waiting: nobody", status)
        holder = self.start_holder()
        waiter = self.popen("echo", "hi", env={"TABLET_WHO": "carol"})
        wait_for(lambda: (self.waiters_dir() / str(waiter.pid)).exists(), message="the waiter did not register")
        record = (self.waiters_dir() / str(waiter.pid)).read_text()
        self.assertIn(f"pid={waiter.pid}", record)  # complete the moment it is visible under its final name
        self.assertFalse((self.waiters_dir() / f".{waiter.pid}.tmp").exists())
        (self.dir / "release").touch()
        waiter.communicate(timeout=20)
        holder.wait(timeout=10)

    def test_status_first_line_is_free_or_held(self):
        holder = self.start_holder()
        lines = self.tablet("--status").stdout.splitlines()
        self.assertTrue(lines[0].startswith("held: "))
        self.assertGreater(len(lines), 1)  # the later lines differ; loops read the first only

    def test_signal_during_the_wait_cleans_up_and_does_not_run(self):
        holder = self.start_holder()
        waiter = self.popen("bash", "-c", f"touch {self.dir / 'ran'}", env={"TABLET_WHO": "bob"})
        self.wait_for_waiters(1)
        waiter.send_signal(signal.SIGTERM)
        waiter.wait(timeout=10)  # at once: not after the 5 s wait
        self.assertEqual(waiter.returncode, 143)
        self.assertEqual(list(self.waiters_dir().iterdir()), [])
        self.assertFalse((self.dir / "ran").exists())
        self.assertIsNone(holder.poll())
        self.assertIn("held: alice", self.tablet("--status").stdout)
        # The lock was not leaked to a leftover flock process: it is free once the holder ends.
        (self.dir / "release").touch()
        holder.wait(timeout=10)
        self.assertEqual(self.tablet("--status").stdout.splitlines()[0], "free")

    def test_signal_to_the_process_group_while_running_cleans_up_the_holder_file(self):
        holder = self.start_holder(start_new_session=True)
        self.assertTrue((self.dir / "tablet.lock.holder").exists())
        os.killpg(holder.pid, signal.SIGTERM)  # the command and the wrapper both get it
        holder.wait(timeout=10)
        self.assertEqual(holder.returncode, 143)
        self.assertFalse((self.dir / "tablet.lock.holder").exists())
        self.assertEqual(self.tablet("--status").stdout.splitlines()[0], "free")

    def test_fd_9_is_not_inherited_by_the_command(self):
        result = self.tablet("bash", "-c", "if [ -e /proc/self/fd/9 ]; then echo OPEN; else echo CLOSED; fi")
        self.assertEqual(result.stdout.strip(), "CLOSED")

    def test_stdin_is_not_swallowed(self):
        result = self.tablet("cat", input="payload\n")
        self.assertEqual((result.returncode, result.stdout), (0, "payload\n"))

    def test_exports_lock_held_only_as_a_refusal_signal_and_the_serial(self):
        result = self.tablet("bash", "-c", 'echo "$TABLET_LOCK_HELD $ANDROID_SERIAL"')
        self.assertEqual(result.stdout.strip(), "1 TESTSERIAL")

    def test_a_tablet_call_inside_a_tablet_call_is_refused_not_nested(self):
        result = self.tablet("bash", "-c", f"{TABLET} echo inner; echo \"inner exit $?\"; echo outer", env={"TABLET_LOCK_WAIT": "2"})
        self.assertEqual(result.stdout, "inner exit 2\nouter\n", result.stderr)
        self.assertIn("Do not wrap tablet in scripts/tablet", result.stderr)

    def test_any_lock_held_marker_is_refused_whether_the_lock_is_free_or_held(self):
        holder = None
        for state in ("free", "held"):
            if state == "held":
                holder = self.start_holder("bob")
            for marker in ("1", "11111111-2222-3333-4444-555555555555", "garbage"):
                with self.subTest(state=state, marker=marker):
                    (self.dir / "ran").unlink(missing_ok=True)
                    result = self.tablet("bash", "-c", f"touch {self.dir / 'ran'}", env={"TABLET_LOCK_HELD": marker, "TABLET_LOCK_WAIT": "1"})
                    self.assertEqual(result.returncode, 2, result.stderr)  # refused: never a bypass, never a wait
                    self.assertFalse((self.dir / "ran").exists(), "the command must not run on the strength of a marker")
        self.assertIsNone(holder.poll())
        self.assertIn("held: bob", self.tablet("--status").stdout)

    def test_status_is_not_refused_by_the_marker(self):
        self.assertEqual(self.tablet("--status", env={"TABLET_LOCK_HELD": "1"}).stdout.splitlines()[0], "free")

    def test_two_concurrent_calls_exclude_each_other(self):
        trace = self.dir / "trace"
        script = f"echo start >> {trace}; sleep 0.6; echo end >> {trace}"
        first, second = self.popen("bash", "-c", script), self.popen("bash", "-c", script)
        for process in (first, second):
            process.communicate(timeout=30)
            self.assertEqual(process.returncode, 0)
        self.assertEqual(trace.read_text().split(), ["start", "end", "start", "end"])  # never start, start

    def fake_flock(self, body):
        """A fake `flock` first on PATH. `body` is the bash that decides its exit code from "$*"."""
        fake_bin = self.dir / "flockbin"
        fake_bin.mkdir(exist_ok=True)
        (fake_bin / "flock").write_text("#!/bin/bash\n" + body + "\n")
        (fake_bin / "flock").chmod(0o755)
        return {"PATH": f"{fake_bin}:{self.env['PATH']}"}

    def test_a_flock_error_is_an_error_not_contention_or_ownership(self):
        ran = self.dir / "ran"
        for body, what in (("exit 1", "flock error on the first try"), ("exit 127", "flock missing"),
                           ('case "$*" in *-w*) exit 5 ;; *) exit 99 ;; esac', "busy, then a flock error while waiting")):
            with self.subTest(what=what):
                result = self.tablet("bash", "-c", f"touch {ran}", env={**self.fake_flock(body), "TABLET_LOCK_WAIT": "1"})
                self.assertEqual(result.returncode, 70, result.stderr)
                self.assertIn("flock error", result.stderr)
                self.assertFalse(ran.exists())
                self.assertFalse((self.dir / "tablet.lock.holder").exists())
                self.assertEqual(list(self.waiters_dir().iterdir()) if self.waiters_dir().exists() else [], [])
        status = self.tablet("--status", env=self.fake_flock("exit 1")).stdout
        self.assertTrue(status.splitlines()[0].startswith("unknown: flock failed"), status)

    def test_sleep_after_turns_the_screen_off_last_and_keeps_the_exit_code(self):
        for args, env in ((("--sleep-after",), None), ((), {"TABLET_SLEEP_AFTER": "1"})):
            with self.subTest(args=args, env=env):
                (self.fake / "log").unlink(missing_ok=True)
                result = self.tablet(*args, "bash", "-c", "exit 7", env=env)
                self.assertEqual(result.returncode, 7)
                self.assertEqual(self.adb_log()[-1], "-s TESTSERIAL shell input keyevent KEYCODE_SLEEP")
                self.assertEqual((self.fake / "sleep.lock").read_text().strip(), "held")

    def test_sleep_after_runs_only_after_the_command_ended(self):
        marker = self.dir / "marker"
        result = self.tablet("--sleep-after", "bash", "-c", f"touch {marker}")
        self.assertEqual(result.returncode, 0)
        self.assertTrue(marker.exists())
        self.assertNotIn("KEYCODE_SLEEP", "\n".join(self.adb_log()[:-1]))

    def test_a_failing_sleep_call_changes_no_exit_code(self):
        self.put("sleep.rc", "1")
        self.assertEqual(self.tablet("--sleep-after", "bash", "-c", "exit 0").returncode, 0)
        self.assertEqual(self.tablet("--sleep-after", "bash", "-c", "exit 7").returncode, 7)

    def test_sleep_after_is_skipped_when_the_command_was_interrupted_and_kept_for_an_ordinary_failure(self):
        for command, code in (("exit 130", 130), ("kill -TERM $$", 143), ("exit 143", 143)):
            with self.subTest(command):
                (self.fake / "log").unlink(missing_ok=True)
                self.assertEqual(self.tablet("--sleep-after", "bash", "-c", command).returncode, code)
                self.assertFalse(any("KEYCODE_SLEEP" in line for line in self.adb_log()))
        (self.fake / "log").unlink(missing_ok=True)
        self.assertEqual(self.tablet("--sleep-after", "bash", "-c", "exit 1").returncode, 1)
        self.assertEqual(self.adb_log()[-1], "-s TESTSERIAL shell input keyevent KEYCODE_SLEEP")

    def test_without_sleep_after_the_screen_is_left_alone(self):
        self.assertEqual(self.tablet("bash", "-c", "exit 0").returncode, 0)
        self.assertFalse(any("KEYCODE_SLEEP" in line for line in self.adb_log()))

    def test_sleep_after_is_not_asked_of_a_missing_tablet(self):
        self.put("no_device", "")
        self.assertEqual(self.tablet("--sleep-after", "bash", "-c", "exit 0").returncode, 69)
        self.assertFalse(any("KEYCODE_SLEEP" in line for line in self.adb_log()))

    def test_usage(self):
        self.assertEqual(self.tablet().returncode, 2)

    LOG_LINE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ (acquired|released|gave-up) holder=\S+ pid=\d+ waited_s=\d+ held_s=\d+ cmd=.*$")

    def test_the_lock_log_has_an_acquired_and_a_released_line(self):
        log = self.dir / "lock.log"
        result = self.tablet("bash", "-c", "sleep 1", env={"TABLET_LOCK_LOG": str(log), "TABLET_WHO": "alice smith"})
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = log.read_text().splitlines()
        self.assertEqual([line.split()[1] for line in lines], ["acquired", "released"], lines)
        for line in lines:
            self.assertRegex(line, self.LOG_LINE)
            self.assertIn("holder=alice_smith ", line)
            self.assertTrue(line.endswith("cmd=bash -c"), line)
        self.assertRegex(lines[1], r"held_s=[1-9]\d* ")
        self.assertRegex(lines[0], r"waited_s=[01] held_s=0 ")

    def test_the_lock_log_default_path_is_under_home_and_its_directory_is_created(self):
        self.assertEqual(self.tablet("bash", "-c", "exit 0").returncode, 0)
        log = self.dir / ".phone-based-agent-android-lab-auth" / "results" / "tablet-lock.log"
        self.assertEqual(len(log.read_text().splitlines()), 2)

    def test_a_waiter_logs_how_long_it_waited_and_a_timeout_logs_gave_up(self):
        log = self.dir / "lock.log"
        holder = self.start_holder()
        gave_up = self.tablet("bash", "-c", "exit 0", env={"TABLET_LOCK_LOG": str(log), "TABLET_LOCK_WAIT": "1"})
        self.assertEqual(gave_up.returncode, 75)
        waiter = self.popen("bash", "-c", "exit 0", env={"TABLET_LOCK_LOG": str(log)})
        self.wait_for_waiters(1)
        time.sleep(1.2)
        (self.dir / "release").touch()
        holder.wait(timeout=10)
        waiter.wait(timeout=10)
        lines = log.read_text().splitlines()
        self.assertEqual([line.split()[1] for line in lines], ["gave-up", "acquired", "released"], lines)
        for line in lines:
            self.assertRegex(line, self.LOG_LINE)
        self.assertRegex(lines[0], r"waited_s=[1-9]\d* held_s=0 ")
        self.assertRegex(lines[1], r"waited_s=[1-9]\d* held_s=0 ")

    def make_stand_ins(self):
        """A bin directory whose curl and python3 do nothing: the logged command ran, with no side effects."""
        fake_bin = self.dir / "bin"
        fake_bin.mkdir(exist_ok=True)
        for name in ("curl", "python3"):
            (fake_bin / name).write_text("#!/bin/bash\nexit 0\n")
            (fake_bin / name).chmod(0o755)
        return {"PATH": f"{fake_bin}:{self.env['PATH']}"}

    def test_the_lock_log_cmd_is_only_the_safe_identifier(self):
        env = self.make_stand_ins()
        outside = self.dir / "job.sh"
        outside.write_text("exit 0\n")
        cases = (
            (["curl", "--token", "SENTINEL1"], "curl"),
            (["curl", "--token=SENTINEL2"], "curl"),
            (["curl", "https://example.test/x?api_key=SENTINEL3"], "curl"),
            (["curl", "-H", "Authorization: Bearer SENTINEL4"], "curl"),
            (["env", "FOO=SENTINEL5", "true"], "env"),
            (["FOO=SENTINEL6", "curl"], "unknown"),  # not a program: the shell cannot run it (exit 127), the log still must not show it
            (["https://example.test/?token=SENTINEL7"], "unknown"),
            (["bash", "-c", "curl https://example.test/?t=SENTINEL8 job.sh"], "bash -c"),
            (["bash", "-lc", "curl --token SENTINEL9; exit 0"], "bash -c"),
            (["python3", "-c", "print('SENTINEL10 x.py')"], "python3 -c"),
            (["python3", "lab/android-auth-lab/run_suite.py", "--token", "SENTINEL11"], "python3 lab/android-auth-lab/run_suite.py"),
            (["python3", "-u", "-W", "SENTINEL12", "lab/x.py"], "python3"),  # a flag value in front of the script ends the search
            (["python3", "-m", "SENTINEL13.py"], "python3"),
            (["bash", str(outside), "--password", "SENTINEL14"], "bash job.sh"),  # an absolute path elsewhere: basename only
            (["bash", str(REPO / "scripts" / "tablet-lock.sh"), "--password", "SENTINEL15"], "bash scripts/tablet-lock.sh"),
            (["bash", "../SENTINEL16/up.sh"], "bash up.sh"),
            (["bash", "https://example.test/?token=SENTINEL17.sh"], "bash"),
        )
        for argv, expected in cases:
            with self.subTest(argv=argv):
                log = self.dir / "lock.log"
                log.unlink(missing_ok=True)
                self.tablet(*argv, env={**env, "TABLET_LOCK_LOG": str(log)}, cwd=REPO)
                lines = log.read_text().splitlines()
                self.assertEqual([line.split()[1] for line in lines], ["acquired", "released"], lines)
                for line in lines:
                    self.assertRegex(line, self.LOG_LINE)
                    self.assertNotIn("SENTINEL", line)
                    self.assertTrue(line.endswith(f" cmd={expected}"), line)

    def test_the_lock_log_shows_a_relative_script_path_from_the_current_directory(self):
        log = self.dir / "lock.log"
        self.tablet("bash", "./scripts/tablet-lock.sh", env={"TABLET_LOCK_LOG": str(log)}, cwd=REPO)
        for line in log.read_text().splitlines():
            self.assertTrue(line.endswith(" cmd=bash scripts/tablet-lock.sh"), line)

    def test_the_holder_record_and_status_show_unknown_for_a_program_name_that_is_not_one(self):
        release, started = self.dir / "release", self.dir / "started"
        fake_bin = self.dir / "bin"
        fake_bin.mkdir()
        program = fake_bin / "TOKEN=SENTINEL18"  # runnable by path; its basename looks like an environment assignment
        program.write_text(f"#!/bin/bash\ntouch {started}\nwhile [ ! -e {release} ]; do /bin/sleep 0.05; done\n")
        program.chmod(0o755)
        process = self.popen(str(program))
        wait_for(started.exists)
        status = self.tablet("--status").stdout
        holder_file = (self.dir / "tablet.lock.holder").read_text()
        release.touch()
        process.wait(timeout=10)
        self.assertIn("  command: unknown", status.splitlines())
        self.assertIn("cmd=unknown\n", holder_file)
        self.assertNotIn("SENTINEL", status + holder_file)

    def test_a_long_script_path_is_cut_at_100_characters_on_one_line(self):
        log = self.dir / "lock.log"
        directory = self.dir / ("d" * 60)
        directory.mkdir()
        script = directory / ("x" * 60 + ".sh")
        script.write_text("exit 0\n")
        relative = f"{directory.name}/{script.name}"
        self.tablet("bash", relative, env={"TABLET_LOCK_LOG": str(log)}, cwd=self.dir)
        lines = log.read_text().splitlines()
        self.assertEqual(len(lines), 2, lines)
        for line in lines:
            self.assertEqual(line.split(" cmd=", 1)[1], "bash " + relative[:100], line)

    def test_an_unwritable_lock_log_never_stops_the_command(self):
        blocker = self.dir / "blocker"
        blocker.write_text("a file, not a directory")
        ran = self.dir / "ran"
        result = self.tablet("bash", "-c", f"touch {ran}; exit 5", env={"TABLET_LOCK_LOG": str(blocker / "sub" / "lock.log")})
        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertTrue(ran.exists())
        self.assertEqual(result.stderr.count("cannot write the lock log"), 1)

    def fifo_log(self):
        fifo = self.dir / "lock.fifo"
        os.mkfifo(fifo)  # nobody reads it: opening it for writing would block forever
        return fifo

    def test_a_fifo_as_the_lock_log_is_skipped_without_blocking(self):
        fifo = self.fifo_log()
        ran = self.dir / "ran"
        for log in (fifo, self.dir / "link-to-fifo"):
            with self.subTest(log=log.name):
                if log != fifo:
                    log.symlink_to(fifo)
                ran.unlink(missing_ok=True)
                started = time.monotonic()
                result = self.tablet("bash", "-c", f"touch {ran}; exit 5", env={"TABLET_LOCK_LOG": str(log)}, timeout=10)
                self.assertLess(time.monotonic() - started, 8)
                self.assertEqual(result.returncode, 5, result.stderr)
                self.assertTrue(ran.exists())
                self.assertEqual(result.stderr.count("cannot write the lock log"), 1, result.stderr)
                self.assertFalse((self.dir / "tablet.lock.holder").exists())  # released: the trap ran to the end

    def test_a_busy_lock_still_exits_75_promptly_when_the_lock_log_is_a_fifo(self):
        fifo = self.fifo_log()
        holder = self.start_holder()
        started = time.monotonic()
        result = self.tablet("bash", "-c", f"touch {self.dir / 'ran'}", env={"TABLET_LOCK_LOG": str(fifo), "TABLET_LOCK_WAIT": "1"}, timeout=10)
        self.assertLess(time.monotonic() - started, 8)
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertFalse((self.dir / "ran").exists())
        self.assertEqual(result.stderr.count("cannot write the lock log"), 1, result.stderr)
        (self.dir / "release").touch()
        holder.wait(timeout=10)

    def test_a_directory_as_the_lock_log_is_skipped(self):
        directory = self.dir / "logdir"
        directory.mkdir()
        result = self.tablet("bash", "-c", "exit 0", env={"TABLET_LOCK_LOG": str(directory)}, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.count("cannot write the lock log"), 1, result.stderr)
        self.assertEqual(list(directory.iterdir()), [])

    def test_a_symlink_to_a_regular_file_is_still_written(self):
        target = self.dir / "real.log"
        target.write_text("")
        link = self.dir / "link.log"
        link.symlink_to(target)
        self.assertEqual(self.tablet("bash", "-c", "exit 0", env={"TABLET_LOCK_LOG": str(link)}).returncode, 0)
        self.assertEqual(len(target.read_text().splitlines()), 2)

    def append_helper(self, path, line="x", timeout=10):
        """Runs lock_log_append from tablet-lock.sh alone; returns (exit status, seconds taken)."""
        started = time.monotonic()
        result = subprocess.run(["bash", "-c", 'source "$1"; lock_log_append "$2" "$3"', "bash", str(REPO / "scripts" / "tablet-lock.sh"),
                                 str(path), line], capture_output=True, text=True, timeout=timeout)
        return result.returncode, time.monotonic() - started

    def test_the_append_helper_fstat_refuses_a_fifo_opened_non_blocking_and_writes_a_regular_file(self):
        fifo = self.fifo_log()
        status, seconds = self.append_helper(fifo)
        self.assertNotEqual(status, 0)
        self.assertLess(seconds, 5)
        log = self.dir / "sub" / "a.log"  # the directory is created, the file appended to
        self.assertEqual(self.append_helper(log, "one")[0], 0)
        self.assertEqual(self.append_helper(log, "two")[0], 0)
        self.assertEqual(log.read_text(), "one\ntwo\n")
        self.assertNotEqual(self.append_helper(self.dir)[0], 0)  # a directory is refused too

    def test_the_append_helper_refuses_a_fifo_that_has_a_reader_because_it_is_not_a_regular_file(self):
        fifo = self.fifo_log()
        reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)  # a writer can now open it: only the fstat check refuses it
        try:
            self.assertNotEqual(self.append_helper(fifo, "secret")[0], 0)
            self.assertEqual(os.read(reader, 100), b"")  # no writer is left and nothing was written
        finally:
            os.close(reader)

    def test_a_stalled_log_write_is_cut_off_and_never_holds_the_lock_descriptor(self):
        fake_bin = self.dir / "stall-bin"
        fake_bin.mkdir()
        seen = self.dir / "fd9-seen"
        (fake_bin / "python3").write_text(f'#!/bin/bash\n[ -e /proc/self/fd/9 ] && touch {seen}\nexec sleep 30\n')
        (fake_bin / "python3").chmod(0o755)
        env = {"PATH": f"{fake_bin}:{self.env['PATH']}", "TABLET_LOCK_LOG": str(self.dir / "stalled.log"),
               "TABLET_LOCK_PYTHON": str(fake_bin / "python3")}
        ran = self.dir / "ran"
        started = time.monotonic()
        result = self.tablet("bash", "-c", f"touch {ran}; exit 6", env=env, timeout=40)
        self.assertLess(time.monotonic() - started, 15)  # two writes, each cut off after about 3 s
        self.assertEqual(result.returncode, 6, result.stderr)
        self.assertTrue(ran.exists())
        self.assertEqual(result.stderr.count("cannot write the lock log"), 1, result.stderr)
        self.assertFalse(seen.exists())
        holder = self.start_holder()
        started = time.monotonic()
        busy = self.tablet("bash", "-c", "exit 0", env={**env, "TABLET_LOCK_WAIT": "1"}, timeout=40)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(busy.returncode, 75, busy.stderr)
        (self.dir / "release").touch()
        holder.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
