"""Tests for scripts/review-capture with a fake adb and a stub scrcpy: the output directory name and that nothing is overwritten, the
serial choice, session.json, the clock anchor as an ESTIMATE (the arrival of scrcpy's own 'Recording started' line, with a stated error bound, never a claim of exactness; and the timestamped
scrcpy.log), the tablet lock held for the whole run (holder record, waiter record, lock log, exit 75), show_touches put back (also when
scrcpy dies), the artifacts pulled and listed, that nothing it reads from a device is printed, and that no destructive adb call is made
and the tablet is only read.

Run: python3 -m unittest discover -s scripts/tests
"""
import datetime
import fcntl
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import time
import unittest

from common import REPO, FakeAdbCase, wait_for

REVIEW_CAPTURE = REPO / "scripts" / "review-capture"
PACKAGE = "com.vokativ.phoneagent.authlab"
SESSIONS = f"data/{PACKAGE}/files/jobserver/acp/sessions"
PHONE_APK = b"pretend this is the phone's APK"
TABLET_APK = b"pretend this is the tablet's APK"
SENTINEL = "SENTINEL-OWNER-WORDS-4711"

STUB_SCRCPY = """#!/usr/bin/env bash
# A stand-in for scrcpy 5.0.1: records its arguments, writes a dummy recording where --record says, prints the recorder-start line
# (after $SCRCPY_MARKER_DELAY seconds; never with $SCRCPY_NO_MARKER), then runs until it is signalled and prints the complete line.
printf '%s\\n' "$*" > "${SCRCPY_ARGS_FILE:?}"
record=""; previous=""
for arg in "$@"; do [[ "$previous" == --record ]] && record="$arg"; previous="$arg"; done
printf 'dummy mkv' > "$record"
printf 'INFO: scrcpy 5.0.1 <https://github.com/Genymobile/scrcpy>\\n'
[[ -n "${SCRCPY_MARKER_DELAY:-}" ]] && sleep "$SCRCPY_MARKER_DELAY"
[[ -n "${SCRCPY_NO_MARKER:-}" ]] || printf 'INFO: Recording started to matroska file: %s\\n' "$record"
[[ -n "${SCRCPY_EXIT:-}" ]] && exit "$SCRCPY_EXIT"
trap 'printf "INFO: Recording complete to matroska file: %s\\n" "$record"; exit 0' INT TERM
while :; do sleep 0.1; done
"""


def load_module():
    loader = importlib.machinery.SourceFileLoader("review_capture", str(REVIEW_CAPTURE))
    spec = importlib.util.spec_from_loader("review_capture", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


rc = load_module()


class PureTest(FakeAdbCase):
    def test_the_output_directory_is_date_device_and_the_first_free_number(self):
        day = datetime.date(2026, 11, 12)
        first = rc.make_output_dir(self.dir / "reviews", day, "phone")
        self.assertEqual(first.name, "2026-11-12-phone-1")
        self.assertEqual(rc.make_output_dir(self.dir / "reviews", day, "phone").name, "2026-11-12-phone-2")
        self.assertEqual(rc.make_output_dir(self.dir / "reviews", day, "tablet").name, "2026-11-12-tablet-1")
        (self.dir / "reviews" / "2026-11-12-phone-2").rmdir()
        self.assertEqual(rc.make_output_dir(self.dir / "reviews", day, "phone").name, "2026-11-12-phone-2")  # the first free one
        self.assertEqual(first.stat().st_mode & 0o777, 0o700)

    def test_an_existing_directory_is_never_reused(self):
        existing = self.dir / "mine"
        existing.mkdir()
        (existing / "keep.txt").write_text("kept")
        with self.assertRaises(FileExistsError):
            rc.make_named_dir(existing)
        self.assertEqual((existing / "keep.txt").read_text(), "kept")
        self.assertEqual(rc.make_named_dir(self.dir / "new" / "deeper").name, "deeper")

    def test_parse_devices_keeps_only_ready_devices(self):
        text = "List of devices attached\nPHONE1\tdevice\nTAB\tdevice\nOLD\toffline\nNEW\tunauthorized\n\n"
        self.assertEqual(rc.parse_devices(text), ["PHONE1", "TAB"])

    def test_choose_serial(self):
        choose = rc.choose_serial
        self.assertEqual(choose("phone", "A", "B", [], "TAB"), ("A", None))  # --serial beats ANDROID_SERIAL
        self.assertEqual(choose("phone", None, "B", [], "TAB"), ("B", None))
        self.assertEqual(choose("phone", None, None, ["TAB", "PHONE1"], "TAB"), ("PHONE1", None))  # the tablet does not count
        self.assertEqual(choose("tablet", None, None, ["TAB", "PHONE1"], "TAB"), ("TAB", None))
        for connected in ([], ["TAB"], ["P1", "P2", "TAB"]):
            serial, why = choose("phone", None, None, connected, "TAB")
            self.assertIsNone(serial, connected)
            self.assertTrue(why, connected)
        self.assertIn("--serial", choose("phone", None, None, ["P1", "P2"], "TAB")[1])
        self.assertIsNone(choose("phone", "TAB", None, [], "TAB")[0])  # the tablet is not the phone
        self.assertIsNone(choose("phone", None, "TAB", [], "TAB")[0])
        self.assertIsNone(choose("tablet", None, None, ["PHONE1"], "TAB")[0])

    def test_screenshots_since_keeps_only_the_window(self):
        d = rc.SCREENSHOT_DIR
        text = (f"1000 {d}/Screenshot_before.png\r\n1005 {d}/Screenshot_20261112-101500.png\n1100 {d}/Screenshot_late (1).png\n"
                f"1007 {d}/Screenshot_b.jpg\n1008 {d}/notashot.png\n1009 {d}/Screenshot_$(rm).png\nstat: no such file\n")
        self.assertEqual(rc.screenshots_since(text, 1005),
                         [(f"{d}/Screenshot_20261112-101500.png", 1005), (f"{d}/Screenshot_b.jpg", 1007)])

    def test_list_artifacts_names_sizes_and_counts_never_contents(self):
        out = self.dir / "review"
        (out / "screenshots").mkdir(parents=True)
        (out / "host-events").mkdir()
        (out / "screen.mkv").write_bytes(b"x" * 2048)
        (out / "phone-logcat.txt").write_text(SENTINEL)
        (out / "screenshots" / "Screenshot_a.png").write_bytes(b"png")
        text = "\n".join(rc.list_artifacts(out))
        self.assertIn("screen.mkv 2.0 KB", text)
        self.assertIn("phone-logcat.txt 25 B", text)
        self.assertIn("screenshots/ 1 file(s): Screenshot_a.png", text)
        self.assertIn("host-events/ 0 file(s)", text)
        self.assertNotIn(SENTINEL, text)

    def stub_clock(self, *epochs):
        """Makes review-capture's now() return these epochs in turn."""
        ticks, original = iter(epochs), rc.now
        rc.now = lambda: next(ticks)
        self.addCleanup(setattr, rc, "now", original)

    def read_scrcpy(self, output, *epochs):
        """What ScrcpyReader makes of `output` (bytes) when its lines arrive at `epochs`: (reader, the lines of the log it wrote)."""
        self.stub_clock(*epochs)
        log_path = self.dir / "scrcpy.log"
        reader = rc.ScrcpyReader(io.BytesIO(output), open(log_path, "w", encoding="utf-8"))
        reader.run()
        return reader, log_path.read_text().splitlines()

    def test_scrcpy_messages_arrive_while_it_runs_not_when_it_exits(self):
        # scrcpy 5.0.1 prints with C stdio, which block-buffers on a pipe. GNU sed does the same, so a pipeline that feeds it one line and
        # then idles stands in for it: unbuffered the line is read at once; buffered, it would arrive only when the idling ends.
        script = '(echo "Recording started to matroska file: x"; sleep 8) | sed "s/^/INFO: /"'
        proc, reader = rc.start_scrcpy(["bash", "-c", script], self.dir / "scrcpy.log")
        try:
            begun = time.monotonic()
            while reader.started_epoch is None and time.monotonic() - begun < 4:
                time.sleep(0.05)
            self.assertIsNotNone(reader.started_epoch, "the recording-start line did not arrive while the child was still running")
            self.assertIsNone(proc.poll())
        finally:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()

    def test_scrcpy_log_lines_carry_their_arrival_epoch(self):
        output = (b"INFO: scrcpy 5.0.1 <https://github.com/Genymobile/scrcpy>\r\n"
                  b"INFO: Recording started to matroska file: /tmp/x/screen.mkv\n"
                  b"INFO: Recording complete to matroska file: /tmp/x/screen.mkv")  # the last line has no newline
        _, lines = self.read_scrcpy(output, 1000.1234, 1001.5, 1009.0)
        self.assertEqual(lines, ["1000.123 INFO: scrcpy 5.0.1 <https://github.com/Genymobile/scrcpy>",
                                 "1001.500 INFO: Recording started to matroska file: /tmp/x/screen.mkv",
                                 "1009.000 INFO: Recording complete to matroska file: /tmp/x/screen.mkv"])

    def test_the_recording_start_line_gives_the_epoch_it_arrived_at(self):
        output = (b"INFO: scrcpy 5.0.1\n"
                  b"INFO: Recording started to matroska file: /tmp/x/screen.mkv\n"
                  b"INFO: Recording started to matroska file: /tmp/again.mkv\n")
        reader, _ = self.read_scrcpy(output, 1000.0, 1001.5, 1002.5)
        self.assertEqual(reader.started_epoch, 1001.5)  # the first one counts
        reader, _ = self.read_scrcpy(b"INFO: scrcpy 5.0.1\nINFO: Recording complete to matroska file: /tmp/x/screen.mkv\n", 1000.0, 1001.0)
        self.assertIsNone(reader.started_epoch)
        reader, _ = self.read_scrcpy(b"")
        self.assertIsNone(reader.started_epoch)

    def test_the_marker_is_found_case_insensitively_and_with_any_path(self):
        for line in ("INFO: Recording started to matroska file: /tmp/x/screen.mkv",
                     "info: RECORDING STARTED TO matroska file: /home/me/it's a path/screen.mkv",
                     "[scrcpy] recording started to mp4 file: C:\\Users\\me\\screen.mp4",
                     "INFO: Recording started to matroska file: "):
            self.assertTrue(rc.is_recording_start(line), line)
        for line in ("INFO: Recording complete to matroska file: /tmp/x/screen.mkv", "INFO: scrcpy 5.0.1", "INFO: Recording started",
                     "WARN: recording not started to anything", ""):
            self.assertFalse(rc.is_recording_start(line), line)

    def test_a_marker_line_at_a_known_epoch_is_the_best_estimate_with_a_stated_bound(self):
        session = {"anchor_epoch": 1000.0, "shade_epoch": 1004.2}
        note = rc.estimate_anchor(session, 1001.5)
        self.assertNotIn("anchor_calibrated", session)
        self.assertEqual(session["anchor_epoch"], 1001.5)
        self.assertEqual(session["anchor_epoch_launch"], 1000.0)  # the launch estimate is kept
        self.assertEqual(session["anchor_error_bound_s"], rc.ANCHOR_ERROR_BOUND_S)
        self.assertEqual(session["shade_epoch"], 1004.2)  # the shade plays no part
        self.assertIn("Recording started", note)
        self.assertIn("estimate", note)
        self.assertIn(f"+/-{rc.ANCHOR_ERROR_BOUND_S:g} s", note)
        self.assertIn("+1.5 s", note)
        self.assertFalse(note.startswith("warning:"))
        self.assertNotRegex(note, r"(?i)calibrat|measured:|exact")

    def test_no_marker_keeps_the_launch_estimate_with_a_warning_and_the_same_bound(self):
        session = {"anchor_epoch": 1000.0, "shade_epoch": 1004.2}
        note = rc.estimate_anchor(session, None)
        self.assertNotIn("anchor_calibrated", session)
        self.assertEqual(session["anchor_epoch"], 1000.0)
        self.assertEqual(session["anchor_epoch_launch"], 1000.0)
        self.assertEqual(session["anchor_error_bound_s"], rc.ANCHOR_ERROR_BOUND_S)
        self.assertTrue(note.startswith("warning:"))
        self.assertIn("Recording started", note)
        self.assertIn("launch time", note)
        self.assertIn("estimate", note)

    def test_the_stated_bound_is_two_seconds(self):
        self.assertEqual(rc.ANCHOR_ERROR_BOUND_S, 2.0)


class ReviewCaptureTest(FakeAdbCase):
    PHONE, TABLET = "PHONE1", "TESTSERIAL"  # TESTSERIAL is the tablet serial FakeAdbCase sets as TABLET_SERIAL

    def setUp(self):
        super().setUp()
        self.parent = self.dir / "owner-review"
        self.args_file = self.dir / "scrcpy.args"
        self.scrcpy = self.dir / "scrcpy-stub"
        self.scrcpy.write_text(STUB_SCRCPY)
        self.scrcpy.chmod(0o755)
        self.env.pop("ANDROID_SERIAL", None)
        self.env.update({"SCRCPY_BIN": str(self.scrcpy), "SCRCPY_ARGS_FILE": str(self.args_file), "OWNER_REVIEW_DIR": str(self.parent),
                         "REVIEW_CAPTURE_ANCHOR_DELAY": "0.3", "TABLET_WHO": "reviewer@tests"})
        self.put("devices", f"{self.PHONE}\tdevice\n{self.TABLET}\tdevice\n")
        self.put(f"device_apk.{self.PHONE}", PHONE_APK)
        self.put(f"device_apk.{self.TABLET}", TABLET_APK)
        self.put(f"logcat.{self.PHONE}", "1762940000.100 I phone line\n")
        self.put(f"logcat.{self.TABLET}", "1762940000.200 I tablet line\n")
        self.put(f"device_now.{self.PHONE}", "1000\n")
        self.put(f"device_now.{self.TABLET}", "2000\n")
        self.put(f"show_touches.{self.PHONE}", "0\n")
        d = rc.SCREENSHOT_DIR
        self.put(f"stat.out.{self.PHONE}", f"990 {d}/Screenshot_old.png\n1004 {d}/Screenshot_new.png\n")
        self.put("device_files" + d + "/Screenshot_old.png", "old")
        self.put("device_files" + d + "/Screenshot_new.png", "new")
        self.session("old-session", 1500)
        self.session("new-session", 2003)

    def session(self, name, created):
        self.put(f"{SESSIONS}/{name}/state.json", json.dumps({"id": name, "created": created}))
        self.put(f"{SESSIONS}/{name}/log.jsonl", json.dumps({"seq": 1, "t": created, "kind": "host", "words": SENTINEL}) + "\n")

    def start(self, *args, env=None):
        return subprocess.Popen([str(REVIEW_CAPTURE), *args], env={**self.env, **(env or {})}, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def run_until_stopped(self, *args, env=None, sig=signal.SIGINT, proc=None):
        """Runs the script (or takes the one already started), waits until the anchor is in session.json, notes the lock's state, signals
        it, returns (process, stdout, stderr, output dir)."""
        known = set(self.parent.glob("*"))  # directories of earlier runs
        proc = proc or self.start(*args, env=env)
        try:
            def anchored():
                for path in self.parent.glob("*/session.json"):
                    if path.parent in known:
                        continue
                    if json.loads(path.read_text()).get("shade_epoch"):
                        return path.parent
            out = wait_for(anchored, 20, "no clock anchor written")
            self.lock_seen = {"held": self.lock_is_held(), "holder": rc.read_record(f"{self.lock}.holder"), "waiters": self.waiter_files()}
            proc.send_signal(sig)
            stdout, stderr = proc.communicate(timeout=30)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
        return proc, stdout, stderr, out

    # --- the tablet lock, seen from outside ---
    def lock_is_held(self):
        fd = os.open(self.lock, os.O_WRONLY | os.O_CREAT, 0o666)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True
        finally:
            os.close(fd)  # closing also drops a lock this probe just took

    def waiter_files(self):
        waiters = pathlib.Path(f"{self.lock}.waiters")
        return sorted(path.name for path in waiters.iterdir()) if waiters.is_dir() else []

    def lock_log_lines(self):
        log = self.dir / ".phone-based-agent-android-lab-auth" / "results" / "tablet-lock.log"  # under the test's HOME
        return log.read_text().splitlines() if log.exists() else []

    def hold_lock(self):
        """The test plays another session: takes the lock and writes its holder record. Returns the function that lets go."""
        fd = os.open(self.lock, os.O_WRONLY | os.O_CREAT, 0o666)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pathlib.Path(f"{self.lock}.holder").write_text("who=someone@else\nwhy=other work\nsince=2026-11-12T10:00:00Z\npid=1\ncmd=install-and-test\n")
        state = {"fd": fd}

        def release():
            if state["fd"] is not None:
                os.close(state["fd"])
                state["fd"] = None
        self.addCleanup(release)
        return release

    def assert_lock_was_held_for_the_run(self, proc, device):
        seen = self.lock_seen
        self.assertTrue(seen["held"], "the lock was not held while recording")
        holder = seen["holder"]
        self.assertEqual((holder["who"], holder["why"], holder["pid"], holder["cmd"]),
                         ("reviewer@tests", f"owner review capture ({device})", str(proc.pid), "review-capture"))
        self.assertRegex(holder["since"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(seen["waiters"], [])
        self.assertFalse(pathlib.Path(f"{self.lock}.holder").exists(), "the holder record was left behind")
        self.assertFalse(self.lock_is_held(), "the lock was not released")
        self.assertEqual(self.waiter_files(), [])
        lines = self.lock_log_lines()
        self.assertEqual([line.split()[1] for line in lines], ["acquired", "released"], lines)
        for line in lines:
            self.assertRegex(line, rf"^\d{{4}}-\d\d-\d\dT\d\d:\d\d:\d\dZ (acquired|released) holder=reviewer@tests pid={proc.pid} waited_s=\d+ held_s=\d+ cmd=review-capture$")

    def assert_no_destructive_calls(self):
        log = "\n".join(self.adb_log())
        for word in ("uninstall", "pm clear", "install ", "force-stop", "settings delete", "rm ", "reboot", "svc ", "input ", "am start", "forward"):
            self.assertNotIn(word, log)

    def assert_tablet_only_read(self):
        """Every call on the tablet is one of the reads (state, logcat, pm path, sha256sum, the clock, run-as ls, cat, stat and tail), or the
        debug property of the app (read, set to 1 for the run, put back): nothing else is changed there."""
        for line in self.adb_log():
            if not line.startswith(f"-s {self.TABLET} "):
                continue
            call = line.split(" ", 2)[2]
            self.assertTrue(call == "get-state" or call.startswith(("logcat ", "shell pm path ", "shell sha256sum ", "shell date +%s",
                                                                    "shell getprop debug.pba.debuglog", "shell setprop debug.pba.debuglog ",
                                                                    "exec-out run-as com.vokativ.phoneagent.authlab ls ",
                                                                    "exec-out run-as com.vokativ.phoneagent.authlab stat -c ",
                                                                    "exec-out run-as com.vokativ.phoneagent.authlab tail -c ",
                                                                    "exec-out run-as com.vokativ.phoneagent.authlab cat ")), line)

    def test_a_phone_review_end_to_end(self):
        before = time.time()
        proc, stdout, stderr, out = self.run_until_stopped("--device", "phone")
        after = time.time()
        self.assertEqual(proc.returncode, 0, stderr)
        self.assertEqual(out.name, f"{datetime.date.today().isoformat()}-phone-1")
        session = json.loads((out / "session.json").read_text())
        self.assertEqual(session["serial"], self.PHONE)
        self.assertEqual(session["device"], "phone")
        self.assertEqual(session["installed_apk_sha256"], hashlib.sha256(PHONE_APK).hexdigest())
        self.assertEqual(session["host_serial"], self.TABLET)
        self.assertEqual(session["host_apk_sha256"], hashlib.sha256(TABLET_APK).hexdigest())
        self.assertRegex(session["started_utc"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        scrcpy_args = (self.args_file.read_text().split())
        self.assertEqual(session["scrcpy_args"], ["-s", self.PHONE, "--record", str(out / "screen.mkv"), "--audio-source=mic", "--no-playback",
                                                  "--no-window", "--no-control", "--video-codec=h265", "--video-bit-rate=1M", "--max-fps=10",
                                                  "--max-size=1600"])
        self.assertEqual(scrcpy_args, session["scrcpy_args"])
        # the clock anchor: the shade was opened, then collapsed, and its epoch is in session.json, in the window and after the start
        log = self.adb_log()
        expand = next(i for i, line in enumerate(log) if line == f"-s {self.PHONE} shell cmd statusbar expand-notifications")
        collapse = next(i for i, line in enumerate(log) if line == f"-s {self.PHONE} shell cmd statusbar collapse")
        self.assertLess(expand, collapse)
        self.assertTrue(before <= session["anchor_epoch"] <= session["shade_epoch"] <= after, session)
        self.assertGreaterEqual(session["shade_epoch"] - session["record_started_epoch"], 0.3)
        # the anchor is scrcpy's 'Recording started' line, timestamped on arrival: the best estimate, with a stated bound
        self.assertNotIn("anchor_calibrated", session)
        self.assertEqual(session["anchor_error_bound_s"], rc.ANCHOR_ERROR_BOUND_S)
        log_lines = (out / "scrcpy.log").read_text().splitlines()
        for line in log_lines:
            self.assertRegex(line, r"^\d+\.\d{3} \S")
        epoch, _, text = next(line for line in log_lines if "Recording started to" in line).partition(" ")
        self.assertEqual(text, f"INFO: Recording started to matroska file: {out / 'screen.mkv'}")
        self.assertAlmostEqual(session["anchor_epoch"], float(epoch), delta=0.001)
        self.assertLessEqual(session["anchor_epoch_launch"], session["anchor_epoch"])
        self.assertEqual(session["anchor_epoch_launch"], session["record_started_epoch"])
        self.assertIn("Recording complete to matroska file", log_lines[-1])  # drained until scrcpy exited
        self.assertIn("clock anchor is an estimate", stdout)
        self.assertIn(f"+/-{rc.ANCHOR_ERROR_BOUND_S:g} s", stdout)
        # show_touches: read, switched on, put back to what it was
        touches = [line for line in log if "show_touches" in line]
        self.assertEqual(touches, [f"-s {self.PHONE} shell settings get system show_touches", f"-s {self.PHONE} shell settings put system show_touches 1",
                                   f"-s {self.PHONE} shell settings put system show_touches 0"])
        self.assertEqual((self.fake / f"show_touches.{self.PHONE}").read_text().strip(), "0")
        self.assertEqual((session["show_touches_before"], session["show_touches_restored_to"]), ("0", "0"))
        # artifacts
        self.assertEqual((out / "screen.mkv").read_bytes(), b"dummy mkv")
        self.assertIn("phone line", (out / "phone-logcat.txt").read_text())
        self.assertIn("tablet line", (out / "tablet-logcat.txt").read_text())
        self.assertIn(f"-s {self.PHONE} logcat -v threadtime -v epoch", log)
        self.assertIn(f"-s {self.TABLET} logcat -v threadtime -v epoch", log)
        self.assertEqual(sorted(p.name for p in (out / "screenshots").iterdir()), ["Screenshot_new.png"])  # taken in the window only
        self.assertEqual(sorted(p.name for p in (out / "host-events").iterdir()), ["new-session.jsonl"])
        self.assertEqual(session["screenshots"], ["Screenshot_new.png"])
        self.assertEqual(session["host_event_sessions"], ["new-session"])
        for line in ("review-capture: screen.mkv 9 B", "review-capture: phone-logcat.txt", "review-capture: tablet-logcat.txt",
                     "review-capture: screenshots/ 1 file(s): Screenshot_new.png", "review-capture: host-events/ 1 file(s): new-session.jsonl",
                     "review-capture: session.json"):
            self.assertIn(line, stdout)
        self.assertNotIn(SENTINEL, stdout + stderr)  # nothing read from a device is printed
        self.assertNotIn("pba://", stdout + stderr)
        self.assert_no_destructive_calls()
        self.assert_tablet_only_read()
        self.assertNotIn(f"-s {self.TABLET} shell settings", "\n".join(log))  # show_touches only on the reviewed device
        self.assert_lock_was_held_for_the_run(proc, "phone")

    def test_the_anchor_is_the_arrival_of_the_marker_not_the_launch_estimate(self):
        proc, stdout, stderr, out = self.run_until_stopped("--device", "phone", env={"SCRCPY_MARKER_DELAY": "0.15"})
        self.assertEqual(proc.returncode, 0, stderr)
        session = json.loads((out / "session.json").read_text())
        self.assertNotIn("anchor_calibrated", session)
        self.assertEqual(session["anchor_error_bound_s"], rc.ANCHOR_ERROR_BOUND_S)
        self.assertGreaterEqual(session["anchor_epoch"] - session["anchor_epoch_launch"], 0.1)  # the marker came after the launch
        self.assertEqual(session["anchor_epoch_launch"], session["record_started_epoch"])
        self.assertLess(session["anchor_epoch"], session["shade_epoch"])
        self.assertIn("clock anchor is an estimate", stdout)

    def test_the_launch_estimate_stays_when_scrcpy_never_prints_the_marker(self):
        proc, stdout, stderr, out = self.run_until_stopped("--device", "phone", env={"SCRCPY_NO_MARKER": "1"})
        self.assertEqual(proc.returncode, 0, stderr)
        session = json.loads((out / "session.json").read_text())
        self.assertNotIn("anchor_calibrated", session)
        self.assertEqual(session["anchor_error_bound_s"], rc.ANCHOR_ERROR_BOUND_S)
        self.assertEqual(session["anchor_epoch"], session["anchor_epoch_launch"])
        self.assertIn("warning: scrcpy never printed its 'Recording started' line", stdout)

    def test_a_busy_lock_is_waited_for_and_then_given_up_with_75_before_anything_is_touched(self):
        self.hold_lock()
        holder_before = pathlib.Path(f"{self.lock}.holder").read_text()
        proc = self.start("--device", "phone", env={"TABLET_LOCK_WAIT": "1"})
        stdout, stderr = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 75, stderr)
        self.assertIn("tablet busy (someone@else, pid 1, since 2026-11-12T10:00:00Z); waiting up to 1s", stderr)
        self.assertIn("giving up", stderr)
        self.assertEqual(self.adb_log(), [])
        self.assertFalse(self.parent.exists())
        self.assertFalse(self.args_file.exists())  # scrcpy never started
        self.assertEqual(self.waiter_files(), [])
        self.assertEqual(pathlib.Path(f"{self.lock}.holder").read_text(), holder_before)  # the other session's record is not ours to touch
        lines = self.lock_log_lines()
        self.assertEqual([line.split()[1] for line in lines], ["gave-up"], lines)
        self.assertIn("cmd=review-capture", lines[0])

    def test_it_waits_in_the_queue_and_records_once_the_lock_is_free(self):
        release = self.hold_lock()
        proc = self.start("--device", "phone")
        waiter = pathlib.Path(f"{self.lock}.waiters") / str(proc.pid)
        wait_for(waiter.exists, 20, "no waiter record")
        record = rc.read_record(waiter)
        self.assertEqual((record["who"], record["pid"]), ("reviewer@tests", str(proc.pid)))
        self.assertEqual(self.adb_log(), [])  # nothing touched while queued
        release()
        proc, stdout, stderr, out = self.run_until_stopped(proc=proc)
        self.assertEqual(proc.returncode, 0, stderr)
        self.assertIn("tablet busy (someone@else", stderr)
        self.assert_lock_was_held_for_the_run(proc, "phone")

    def test_a_signal_while_queued_ends_the_wait_and_cleans_up(self):
        self.hold_lock()
        proc = self.start("--device", "phone")
        wait_for(lambda: self.waiter_files() == [str(proc.pid)], 20, "no waiter record")
        proc.send_signal(signal.SIGTERM)
        _, stderr = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 143, stderr)
        self.assertEqual(self.waiter_files(), [])
        self.assertEqual(self.adb_log(), [])
        self.assertFalse(self.parent.exists())
        self.assertIn("someone@else", pathlib.Path(f"{self.lock}.holder").read_text())
        self.assertEqual(self.lock_log_lines(), [])

    def test_it_refuses_inside_scripts_tablet(self):
        proc = self.start("--device", "phone", env={"TABLET_LOCK_HELD": "1"})
        _, stderr = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("TABLET_LOCK_HELD", stderr)
        self.assertEqual(self.adb_log(), [])
        self.assertFalse(self.lock.exists())

    def test_a_lock_file_that_cannot_be_opened_is_an_error_not_a_busy_tablet(self):
        proc = self.start("--device", "phone", env={"TABLET_LOCK": str(self.dir / "no-such-dir" / "lock")})
        _, stderr = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 70)
        self.assertIn("flock error, not a busy tablet", stderr)
        self.assertEqual(self.adb_log(), [])
        self.assertFalse(self.parent.exists())

    def test_a_holder_record_that_cannot_be_written_does_not_stop_the_capture(self):
        pathlib.Path(f"{self.lock}.holder").mkdir()  # the record cannot replace a directory
        proc, _, stderr, out = self.run_until_stopped("--device", "phone")
        self.assertEqual(proc.returncode, 0, stderr)
        self.assertIn("cannot write", stderr)
        self.assertTrue((out / "session.json").exists())
        self.assertEqual([path.name for path in self.lock.parent.glob("tablet.lock.holder.*")], [])  # no temporary file left behind

    def test_a_second_run_gets_the_next_number_and_the_first_is_untouched(self):
        _, _, _, first = self.run_until_stopped("--device", "phone")
        marker = first / "session.json"
        content = marker.read_text()
        _, _, _, second = self.run_until_stopped("--device", "phone")
        self.assertEqual((first.name[-1], second.name[-1]), ("1", "2"))
        self.assertEqual(marker.read_text(), content)

    def test_out_names_the_directory_and_an_existing_one_is_refused(self):
        target = self.dir / "chosen"
        proc = self.start("--device", "phone", "--out", str(target))
        try:
            wait_for(lambda: (target / "session.json").exists() and json.loads((target / "session.json").read_text()).get("shade_epoch"), 20)
            proc.send_signal(signal.SIGINT)
            proc.communicate(timeout=30)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(self.parent.exists())
        content = (target / "session.json").read_text()
        again = self.start("--device", "phone", "--out", str(target))
        _, stderr = again.communicate(timeout=30)
        self.assertEqual(again.returncode, 2)
        self.assertIn("exists", stderr)
        self.assertEqual((target / "session.json").read_text(), content)

    def test_a_tablet_review_reads_the_host_events_from_the_reviewed_device(self):
        self.put(f"show_touches.{self.TABLET}", "1\n")
        proc, stdout, stderr, out = self.run_until_stopped("--device", "tablet")
        self.assertEqual(proc.returncode, 0, stderr)
        self.assertEqual(out.name, f"{datetime.date.today().isoformat()}-tablet-1")
        session = json.loads((out / "session.json").read_text())
        self.assertEqual(session["serial"], self.TABLET)
        self.assertNotIn("host_apk_sha256", session)  # the tablet is the host: nothing separate to record
        self.assertTrue((out / "tablet-logcat.txt").exists())
        self.assertFalse((out / "phone-logcat.txt").exists())
        self.assertFalse(any(line.startswith(f"-s {self.PHONE} ") for line in self.adb_log()))
        self.assertEqual((self.fake / f"show_touches.{self.TABLET}").read_text().strip(), "1")  # put back to 1
        self.assertEqual(sorted(p.name for p in (out / "host-events").iterdir()), ["new-session.jsonl"])
        self.assertNotIn(SENTINEL, stdout + stderr)
        self.assert_no_destructive_calls()
        self.assert_lock_was_held_for_the_run(proc, "tablet")

    def test_show_touches_that_was_never_set_is_put_back_to_off(self):
        (self.fake / f"show_touches.{self.PHONE}").write_text("null\n")
        proc, _, stderr, _ = self.run_until_stopped("--device", "phone")
        self.assertEqual(proc.returncode, 0, stderr)
        self.assertEqual((self.fake / f"show_touches.{self.PHONE}").read_text().strip(), "0")
        self.assertNotIn("settings delete", "\n".join(self.adb_log()))

    def test_sigterm_stops_it_cleanly_too(self):
        proc, _, stderr, out = self.run_until_stopped("--device", "phone", sig=signal.SIGTERM)
        self.assertEqual(proc.returncode, 0, stderr)
        self.assertEqual((out / "screen.mkv").read_bytes(), b"dummy mkv")
        self.assertEqual((self.fake / f"show_touches.{self.PHONE}").read_text().strip(), "0")
        self.assert_lock_was_held_for_the_run(proc, "phone")  # SIGTERM still released the lock and removed the holder record

    def test_scrcpy_dying_early_is_reported_and_show_touches_is_still_put_back(self):
        proc = self.start("--device", "phone", env={"SCRCPY_EXIT": "3"})
        stdout, stderr = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 1, stderr)
        self.assertIn("scrcpy ended on its own (exit 3)", stdout)
        self.assertEqual((self.fake / f"show_touches.{self.PHONE}").read_text().strip(), "0")
        self.assertTrue(any("show_touches 1" in line for line in self.adb_log()))
        self.assert_no_destructive_calls()

    def test_scrcpy_dying_before_the_marker_leaves_the_launch_estimate(self):
        proc = self.start("--device", "phone", env={"SCRCPY_EXIT": "3", "SCRCPY_NO_MARKER": "1"})
        stdout, stderr = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 1, stderr)
        (session_path,) = self.parent.glob("*/session.json")
        session = json.loads(session_path.read_text())
        self.assertNotIn("anchor_calibrated", session)
        self.assertEqual(session["anchor_error_bound_s"], rc.ANCHOR_ERROR_BOUND_S)
        self.assertEqual(session["anchor_epoch"], session["anchor_epoch_launch"])
        self.assertIn("warning: scrcpy never printed", stdout)
        self.assertRegex(stdout, r"review-capture:   \d+\.\d{3} INFO: scrcpy 5\.0\.1")  # the last lines it showed carry their epochs

    def test_a_missing_scrcpy_bin_refuses_before_any_adb_call(self):
        proc = self.start("--device", "phone", env={"SCRCPY_BIN": str(self.dir / "missing-scrcpy")})
        _, stderr = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("SCRCPY_BIN", stderr)
        self.assertEqual(self.adb_log(), [])
        self.assertFalse(self.parent.exists())

    def test_find_scrcpy_order(self):
        empty = self.dir / "empty-path"
        empty.mkdir()
        env = {"PATH": str(empty), "HOME": str(self.dir)}
        path, why = rc.find_scrcpy(env)
        self.assertIsNone(path)
        self.assertIn("~/.local/bin/scrcpy", why)
        self.assertIn("SCRCPY_BIN", why)
        installed = self.dir / ".local" / "bin" / "scrcpy"
        installed.parent.mkdir(parents=True)
        installed.write_text("#!/bin/sh\n")
        installed.chmod(0o755)
        self.assertEqual(rc.find_scrcpy(env), (str(installed), None))  # the install path, when PATH does not have it
        on_path = empty / "scrcpy"
        on_path.write_text("#!/bin/sh\n")
        on_path.chmod(0o755)
        self.assertEqual(rc.find_scrcpy(env), (str(on_path), None))
        self.assertEqual(rc.find_scrcpy({**env, "SCRCPY_BIN": str(installed)}), (str(installed), None))  # the override wins

    def test_two_phones_are_refused_and_nothing_is_created(self):
        self.put("devices", f"{self.PHONE}\tdevice\nOTHER\tdevice\n{self.TABLET}\tdevice\n")
        proc = self.start("--device", "phone")
        _, stderr = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--serial", stderr)
        self.assertFalse(self.parent.exists())
        self.assertFalse(self.args_file.exists())  # scrcpy never started
        self.assertFalse(any("settings" in line for line in self.adb_log()))

    def test_the_tablet_serial_is_refused_for_a_phone_review(self):
        proc = self.start("--device", "phone", "--serial", self.TABLET)
        _, stderr = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("tablet", stderr)
        self.assertFalse(self.parent.exists())

    def test_an_unreachable_device_is_refused(self):
        self.put("no_device", "")
        proc = self.start("--device", "phone", "--serial", self.PHONE)
        _, stderr = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 2)
        self.assertIn(self.PHONE, stderr)
        self.assertFalse(self.parent.exists())

    # --- the app's debug output, followed live on both sides --------------------------------------------------------

    CODE = "4/0AeaYSHDxyz1234567890abcdefABCDEFG-hij"  # what a pasted Google authorization code looks like
    HOST = f"data/{PACKAGE}/files"

    def prop(self, serial):
        path = self.fake / f"prop.debug.pba.debuglog.{serial}"
        return path.read_text().strip() if path.exists() else None

    def wait_live(self, out, needle, seconds=20):
        return wait_for(lambda: needle in (out / "live.log").read_text() if (out / "live.log").exists() else False, seconds, f"{needle!r} never reached live.log")

    def started(self, *args, env=None):
        """Starts the capture and waits until it is recording (the shade anchor is in session.json). (process, output dir)."""
        known = set(self.parent.glob("*"))
        proc = self.start(*args, env={"REVIEW_CAPTURE_FOLLOW_INTERVAL": "0.2", **(env or {})})

        def anchored():
            for path in self.parent.glob("*/session.json"):
                if path.parent not in known and json.loads(path.read_text()).get("shade_epoch"):
                    return path.parent
        try:
            return proc, wait_for(anchored, 20, "no clock anchor written")
        except AssertionError:
            proc.kill()
            raise

    def stop(self, proc, sig=signal.SIGINT):
        proc.send_signal(sig)
        try:
            stdout, stderr = proc.communicate(timeout=30)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
        return stdout, stderr

    def test_the_debug_flag_is_on_for_both_devices_during_the_run_and_put_back_after(self):
        self.put(f"prop.debug.pba.debuglog.{self.TABLET}", "7\n")  # an earlier value is restored, not cleared
        proc, _, stderr, out = self.run_until_stopped("--device", "phone")
        self.assertEqual(proc.returncode, 0, stderr)
        log = self.adb_log()
        for serial, before in ((self.PHONE, '""'), (self.TABLET, "7")):
            calls = [line for line in log if line.startswith(f"-s {serial} shell setprop debug.pba.debuglog")]
            self.assertEqual(calls, [f"-s {serial} shell setprop debug.pba.debuglog 1", f"-s {serial} shell setprop debug.pba.debuglog {before}"])
        self.assertEqual((self.prop(self.PHONE), self.prop(self.TABLET)), ("", "7"))
        session = json.loads((out / "session.json").read_text())
        self.assertEqual(sorted(session["debug_log"]["flag_set_on"]), sorted([self.PHONE, self.TABLET]))
        self.assertEqual(sorted(session["debug_log"]["flag_restored"]), sorted([self.PHONE, self.TABLET]))
        self.assertTrue(session["debug_log"]["follows_host_files"])

    def test_the_debug_flag_is_put_back_when_scrcpy_dies(self):
        proc = self.start("--device", "phone", env={"SCRCPY_EXIT": "3"})
        proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual((self.prop(self.PHONE), self.prop(self.TABLET)), ("", ""))

    def test_the_debug_flag_is_put_back_after_sigterm(self):
        proc, _, _, _ = self.run_until_stopped("--device", "phone", sig=signal.SIGTERM)
        self.assertEqual((self.prop(self.PHONE), self.prop(self.TABLET)), ("", ""))

    def test_a_tablet_review_sets_the_flag_once_on_the_tablet(self):
        proc, _, stderr, _ = self.run_until_stopped("--device", "tablet")
        self.assertEqual(proc.returncode, 0, stderr)
        sets = [line for line in self.adb_log() if "setprop debug.pba.debuglog 1" in line]
        self.assertEqual(sets, [f"-s {self.TABLET} shell setprop debug.pba.debuglog 1"])
        self.assertEqual(self.prop(self.TABLET), "")

    def test_the_logcat_files_are_redacted_and_the_apps_lines_reach_the_live_view(self):
        epoch = time.time()
        self.put(f"logcat.{self.PHONE}",
                 f"{epoch:.3f}  100  100 I PbaDebug: link POST /v1/logins/ab12../input -> 409 41ms in=44B out=60B\n"
                 f"{epoch:.3f}  100  100 D Other: callback http://localhost:1455/auth/callback?code={self.CODE}&state=abc ok\n"
                 f"{epoch:.3f}  100  100 D Other: the user pasted {self.CODE}\n")
        self.put(f"logcat.{self.TABLET}", f"{epoch:.3f}  200  200 I PbaDebug: host GET /v1/accounts -> 200 3ms\n")
        proc, out = self.started("--device", "phone")
        self.wait_live(out, "link POST /v1/logins/ab12../input -> 409")
        self.wait_live(out, "host GET /v1/accounts -> 200")
        stdout, stderr = self.stop(proc)
        self.assertEqual(proc.returncode, 0, stderr)
        live = (out / "live.log").read_text()
        body = [line for line in live.splitlines() if not line.startswith("#")]
        phone = [line for line in body if " phone " in line]
        tablet = [line for line in body if " tablet " in line]
        self.assertRegex(phone[0], r"^\d\d:\d\d:\d\d\.\d{3}  v~[-\d:.]+ +phone +link POST /v1/logins/ab12../input -> 409 41ms")
        self.assertRegex(tablet[0], r"^\d\d:\d\d:\d\d\.\d{3}  v~[-\d:.]+ +tablet +host GET /v1/accounts -> 200 3ms")
        text = "".join(path.read_text() for path in out.glob("*") if path.is_file() and path.suffix in (".txt", ".log", ".jsonl", ".json"))
        self.assertNotIn(self.CODE, text + stdout + stderr)
        self.assertNotIn("0AeaYSHDxyz1234567890", text)
        logcat = (out / "phone-logcat.txt").read_text()
        self.assertIn("code=<redacted>", logcat)
        self.assertIn("link POST /v1/logins/ab12../input -> 409", logcat)  # the rest of the line stays readable

    def test_each_devices_logcat_is_put_on_the_workstations_clock_in_the_live_view_and_the_file_keeps_its_own(self):
        self.put(f"clock_skew.{self.PHONE}", "-1.5")  # the phone's clock is 1.5 s behind
        epoch = time.time() - 1.5
        self.put(f"logcat.{self.PHONE}", f"{epoch:.3f}  100  100 I PbaDebug: link GET /v1/accounts -> 200 3ms in=0B out=10B\n")
        proc, out = self.started("--device", "phone")
        self.wait_live(out, "link GET /v1/accounts")
        self.stop(proc)
        session = json.loads((out / "session.json").read_text())
        offsets = session["debug_log"]["clock_offsets"]
        self.assertAlmostEqual(offsets["phone"]["offset_s"], 1.5, delta=0.3)
        self.assertAlmostEqual(offsets["tablet"]["offset_s"], 0.0, delta=0.3)
        self.assertLess(offsets["phone"]["uncertainty_s"], 1.0)
        line = next(l for l in (out / "live.log").read_text().splitlines() if "link GET /v1/accounts" in l)
        shown = rc.tl.clock_text(round(float(f"{epoch:.3f}") + offsets["phone"]["offset_s"], 3))  # logcat's three decimals, moved by the offset
        self.assertTrue(line.startswith(shown), (line, shown))
        self.assertIn(f"{epoch:.3f}", (out / "phone-logcat.txt").read_text())  # the file keeps the device's own time

    def test_the_hosts_session_files_are_followed_with_a_timestamp_per_chunk_and_redacted(self):
        sid = "2026111201234567"
        proc, out = self.started("--device", "phone")
        before = time.time()
        self.put(f"{self.HOST}/sessions/{sid}/status.json", json.dumps({"id": sid, "state": "running", "harness": "agy", "action": "login",
                                                                        "links": ["https://accounts.google.com/o/oauth2/auth?client_id=x&state=y"],
                                                                        "screen_tail": "Paste code here " + self.CODE, "argv": ["agy", "login"]}))
        self.put(f"{self.HOST}/sessions/{sid}/output.log", "\x1b[32mOpen this link\x1b[0m\nPaste code here if prompted > ")
        self.put(f"{self.HOST}/sessions/{sid}/input", SENTINEL + self.CODE)  # what was pasted: never read, never shown
        self.wait_live(out, "Open this link")
        self.wait_live(out, "[no newline] Paste code here if prompted >")  # the prompt has no newline: shown once it has stayed the same for a poll
        with open(self.fake / self.HOST / "sessions" / sid / "output.log", "a") as handle:
            handle.write(self.CODE + "\nSigned in as someone\n")
        self.wait_live(out, "Signed in as someone")
        self.put(f"{self.HOST}/sessions/{sid}/status.json", json.dumps({"id": sid, "state": "done", "harness": "agy", "action": "login", "exit_code": 0}))
        self.wait_live(out, "state=done")
        stdout, stderr = self.stop(proc)
        self.assertEqual(proc.returncode, 0, stderr)
        events = [json.loads(line) for line in (out / "debug-events.jsonl").read_text().splitlines()]
        pty = [e for e in events if e["src"] == "login pty"]
        self.assertEqual([e["text"] for e in pty][:2], ["01234567| Open this link", "01234567| [no newline] Paste code here if prompted >"])
        self.assertTrue(all(before - 1 <= e["t"] <= time.time() + 1 for e in events if "acp" not in e["text"]), events)  # (the acp ones are the baseline)
        state = [e["text"] for e in events if e["src"] == "host state" and e["text"].startswith("session ")]
        self.assertIn("session 01234567: state=running harness=agy action=login links_seen=1", state[0])
        self.assertTrue(any("state=done" in line and "exit_code=0" in line for line in state), state)
        everything = "".join(path.read_text() for path in out.glob("*") if path.is_file() and path.suffix in (".txt", ".log", ".jsonl", ".json")) + stdout + stderr
        self.assertNotIn(self.CODE, everything)
        self.assertNotIn("0AeaYSHDxyz1234567890", everything)
        self.assertNotIn("accounts.google.com", everything)  # the link is not even counted, only how many there are
        self.assertNotIn(SENTINEL, everything)
        self.assertFalse(any(f"{sid}/input" in line for line in self.adb_log()), "the pasted text's file was read")
        self.assertFalse(any(" cat " in line and "token" in line for line in self.adb_log()))
        self.assert_tablet_only_read()

    def test_acp_session_state_and_events_are_followed_without_their_text(self):
        proc, out = self.started("--device", "phone")
        now = time.time()
        base = f"{self.HOST}/jobserver/acp/sessions/live1"
        self.put(f"{base}/state.json", json.dumps({"id": "live1", "harness": "claude", "state": "running", "turn": {"seq": 2}, "pending": ["a"]}))
        self.put(f"{base}/log.jsonl", json.dumps({"seq": 7, "t": now, "kind": "agent_message", "text": SENTINEL + " private words"}) + "\n")
        self.wait_live(out, "agent_message")
        self.put(f"{base}/state.json", json.dumps({"id": "live1", "harness": "claude", "state": "idle", "turn": None, "pending": []}))
        self.wait_live(out, "state=idle")
        stdout, stderr = self.stop(proc)
        live = (out / "live.log").read_text()
        self.assertIn("acp live1: harness=claude state=running turn=2 pending=1", live)
        self.assertIn("acp live1 #7 agent_message text_len=", live)
        self.assertNotIn(SENTINEL, live + stdout + stderr)

    def test_accounts_and_the_last_error_are_followed(self):
        self.put(f"{self.HOST}/jobserver/accounts.json", json.dumps({"version": 1, "accounts": [{"harness": "agy", "provider": None, "state": "unknown", "checked": None}]}))
        proc, out = self.started("--device", "phone")
        self.wait_live(out, "accounts at start: agy=unknown")
        self.put(f"{self.HOST}/jobserver/accounts.json", json.dumps({"version": 1, "accounts": [{"harness": "agy", "provider": None, "state": "signed_in", "checked": 5.0}]}))
        self.put(f"{self.HOST}/sessions/last-error.json", json.dumps({"action": "login", "harness": "agy", "error": "java.io.IOException: boom", "time_utc": "x"}))
        self.wait_live(out, "account agy: unknown -> signed_in")
        self.wait_live(out, "last error: action=login harness=agy error=java.io.IOException: boom")
        self.stop(proc)

    def test_sessions_that_existed_before_the_capture_are_not_replayed(self):
        self.put(f"{self.HOST}/sessions/oldold0000000001/status.json", json.dumps({"state": "done"}))
        self.put(f"{self.HOST}/sessions/oldold0000000001/output.log", "yesterday's output\n")
        os.utime(self.fake / self.HOST / "sessions" / "oldold0000000001" / "status.json", (1000, 1000))
        proc, out = self.started("--device", "phone")
        time.sleep(0.8)
        self.stop(proc)
        self.assertNotIn("yesterday", (out / "live.log").read_text())
        self.assertFalse(any("oldold0000000001/status.json" in line and " cat " in line for line in self.adb_log()))

    def test_follow_prints_the_live_view_to_the_terminal(self):
        epoch = time.time()
        self.put(f"logcat.{self.TABLET}", f"{epoch:.3f}  200  200 I PbaDebug: host POST /v1/logins -> 409 7ms busy=job\n")
        proc, out = self.started("--device", "phone", "--follow")
        self.wait_live(out, "busy=job")
        stdout, _ = self.stop(proc)
        self.assertRegex(stdout, r"\d\d:\d\d:\d\d\.\d{3}  v~\S+ +tablet +host POST /v1/logins -> 409 7ms busy=job")

    def test_without_follow_the_live_view_stays_in_its_file(self):
        epoch = time.time()
        self.put(f"logcat.{self.TABLET}", f"{epoch:.3f}  200  200 I PbaDebug: host POST /v1/logins -> 409 7ms busy=job\n")
        proc, out = self.started("--device", "phone")
        self.wait_live(out, "busy=job")
        stdout, _ = self.stop(proc)
        self.assertNotIn("busy=job", stdout)

    def test_unreadable_host_files_stop_the_following_with_a_warning_and_the_recording_goes_on(self):
        self.put("run_as.fail", "")
        proc, out = self.started("--device", "phone")
        stdout, stderr = self.stop(proc)
        self.assertEqual(proc.returncode, 0, stderr)
        self.assertIn("following the tablet's app files stopped", stdout)
        self.assertFalse(json.loads((out / "session.json").read_text())["debug_log"]["follows_host_files"])
        self.assertEqual((out / "screen.mkv").read_bytes(), b"dummy mkv")

    def test_a_command_runs_while_recording_and_ends_the_capture(self):
        marker = self.dir / "child.txt"
        proc = self.start("--device", "phone", "--", "bash", "-c", f'echo "$ANDROID_SERIAL $TABLET_LOCK_HELD" > {marker}')
        stdout, stderr = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 0, stderr)
        self.assertEqual(marker.read_text().strip(), f"{self.PHONE} 1")
        (session_path,) = self.parent.glob("*/session.json")
        session = json.loads(session_path.read_text())
        self.assertEqual(session["command_exit_code"], 0)
        self.assertEqual(session_path.parent.joinpath("screen.mkv").read_bytes(), b"dummy mkv")
        self.assertEqual((self.prop(self.PHONE), self.prop(self.TABLET)), ("", ""))

    def test_a_fake_host_log_is_the_tablets_source_and_nothing_on_the_tablet_is_touched_or_locked(self):
        host_log = self.dir / "fake-host.log"
        host_log.write_text("")
        known = set(self.parent.glob("*"))
        proc = self.start("--device", "phone", "--serial", self.PHONE, "--host-log", str(host_log), env={"REVIEW_CAPTURE_FOLLOW_INTERVAL": "0.2"})
        out = wait_for(lambda: next((p.parent for p in self.parent.glob("*/session.json") if p.parent not in known and json.loads(p.read_text()).get("shade_epoch")), None),
                       20, "no clock anchor written")
        held = self.lock_is_held()
        with open(host_log, "a") as handle:
            handle.write(f"PbaDebug host POST /v1/logins/ab12../input -> 409 5ms busy=job\nPbaDebug host callback code={self.CODE}\n")
        self.wait_live(out, "busy=job")
        stdout, stderr = self.stop(proc)
        self.assertEqual(proc.returncode, 0, stderr)
        self.assertFalse(held, "no tablet lock is taken for a fake host")
        self.assertFalse(any(line.startswith(f"-s {self.TABLET} ") for line in self.adb_log()), "the tablet was touched")
        self.assertFalse((out / "tablet-logcat.txt").exists())
        live = (out / "live.log").read_text()
        self.assertRegex(live, r"\d\d:\d\d:\d\d\.\d{3}  v~\S+ +tablet +host POST /v1/logins/ab12../input -> 409 5ms busy=job")
        self.assertNotIn(self.CODE, live + (out / "debug-events.jsonl").read_text() + stdout)
        events = [json.loads(line) for line in (out / "debug-events.jsonl").read_text().splitlines()]
        self.assertEqual({e["src"] for e in events}, {"tablet"})
        session = json.loads((out / "session.json").read_text())
        self.assertEqual(session["debug_log"]["host_log"], "fake-host.log")
        self.assertNotIn("host_serial", session)
        self.assertEqual((self.prop(self.PHONE), self.prop(self.TABLET)), ("", None))  # the flag only on the phone

    def test_a_host_log_is_for_a_phone_review_only(self):
        proc = self.start("--device", "tablet", "--host-log", str(self.dir / "x.log"))
        _, stderr = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--host-log", stderr)

    def test_a_commands_background_descendants_are_stopped_before_the_lock_is_released(self):
        pidfile = self.dir / "bg.pid"
        proc = self.start("--device", "phone", "--", "bash", "-c", f"sleep 300 & echo $! > {pidfile}; exit 0")
        proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 0)
        pid = int(pidfile.read_text())
        alive = True
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            alive = False
        self.assertFalse(alive, "the command's background process outlived the capture")

    def test_group_alive_ignores_zombies_and_sees_live_members(self):
        live = subprocess.Popen(["sleep", "30"], start_new_session=True)
        self.addCleanup(live.kill)
        self.assertTrue(rc.group_alive(live.pid))
        zombie = subprocess.Popen(["true"], start_new_session=True)
        wait_for(lambda: pathlib.Path(f"/proc/{zombie.pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z", 5, "no zombie")
        self.assertFalse(rc.group_alive(zombie.pid), "a zombie has no work outstanding")
        zombie.wait()
        self.assertTrue(rc.stop_group(live.pid))
        live.wait()

    def test_a_failing_command_gives_its_exit_code(self):
        proc = self.start("--device", "phone", "--", "bash", "-c", "exit 7")
        proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 7)

    def test_it_refuses_to_start_when_the_redaction_rules_cannot_be_loaded(self):
        class Broken:
            def __init__(self):
                raise rc.tl.RedactionUnavailable("the redaction rules cannot be loaded (test)")
        real, rc.tl.Redactor = rc.tl.Redactor, Broken
        self.addCleanup(setattr, rc.tl, "Redactor", real)
        code = rc.main(["--device", "phone"], {**self.env})
        self.assertEqual(code, 2)
        self.assertFalse(self.parent.exists())
        self.assertEqual(self.adb_log(), [])

    # --- the sign-in screenshots (docs/OWNER_REVIEW.md "Sign-in screenshots") ---

    def with_screen(self):
        from test_review_shots import make_png
        self.png = make_png()
        self.put(f"screencap.png.{self.PHONE}", self.png)
        self.put(f"window_focus.{self.PHONE}", "mCurrentFocus=Window{a u0 com.android.chrome/Main}\nmFocusedApp=ActivityRecord{1 u0 com.android.chrome/Main t2}\nmInputShown=false\n")

    def test_shots_save_the_ring_and_leave_the_recording_untouched(self):
        self.with_screen()
        proc, stdout, stderr, out = self.run_until_stopped("--device", "phone", "--shots", "--shot-interval", "0.5")
        self.assertEqual(proc.returncode, 0, stderr)
        session = json.loads((out / "session.json").read_text())
        self.assertEqual(session["scrcpy_args"], ["-s", self.PHONE, "--record", str(out / "screen.mkv"), "--audio-source=mic", "--no-playback", "--no-window",
                                                  "--no-control", "--video-codec=h265", "--video-bit-rate=1M", "--max-fps=10", "--max-size=1600"])  # the same recorder as without --shots
        self.assertEqual(self.args_file.read_text().split(), session["scrcpy_args"])
        frames = sorted((out / "shots" / "ring").glob("*.png"))
        self.assertEqual(len(frames), 1)  # a static screen is one file
        self.assertEqual(frames[0].read_bytes(), self.png)
        self.assertGreaterEqual(session["shots"]["ring"]["seen"], 1)
        self.assertEqual(session["shots"]["ring"]["failed"], 0)
        self.assertEqual(session["shots"]["voice"], "off (add --voice for the beep)")
        self.assertTrue((out / "shots" / "ring" / "ring.jsonl").read_text().strip())
        focus = [json.loads(line) for line in (out / "shots" / "ring" / "focus.jsonl").read_text().splitlines()]
        self.assertEqual(focus[0]["package"], "com.android.chrome")
        self.assertEqual(session["screenshot_times"], {"Screenshot_new.png": 1004})  # the device's own mtime of the key screenshot, for review-shots
        self.assert_lock_was_held_for_the_run(proc, "phone")
        self.assert_tablet_only_read()
        self.assert_no_destructive_calls()
        for call in self.adb_log():
            self.assertNotIn("uiautomator", call)
        self.assertTrue((out / "screen.mkv").is_file())

    def test_without_the_flag_no_shots_are_taken(self):
        self.with_screen()
        proc, _, stderr, out = self.run_until_stopped("--device", "phone")
        self.assertEqual(proc.returncode, 0, stderr)
        self.assertFalse((out / "shots").exists())
        self.assertNotIn("shots", json.loads((out / "session.json").read_text()))
        self.assertFalse([c for c in self.adb_log() if "screencap" in c])

    def test_a_failing_screencap_never_stops_the_recording(self):
        proc, stdout, stderr, out = self.run_until_stopped("--device", "phone", "--shots", "--shot-interval", "0.5")  # no screencap.png: the fake fails
        self.assertEqual(proc.returncode, 0, stderr)
        self.assertIn("warning: shot ring: screencap failed", stdout)
        session = json.loads((out / "session.json").read_text())
        self.assertGreaterEqual(session["shots"]["ring"]["failed"], 1)
        self.assertEqual(list((out / "shots" / "ring").glob("*.png")), [])
        self.assertTrue((out / "screen.mkv").is_file())

    def test_voice_without_shots_is_refused(self):
        proc = self.start("--device", "phone", "--voice")
        _, stderr = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--voice needs --shots", stderr)
        self.assertEqual(self.adb_log(), [])

    def test_a_shot_interval_below_half_a_second_is_refused(self):
        proc = self.start("--device", "phone", "--shots", "--shot-interval", "0.1")
        _, stderr = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("at least 0.5", stderr)

    @unittest.skipIf(importlib.util.find_spec("faster_whisper"), "this python has faster-whisper: the tap would really start")
    def test_voice_that_cannot_start_leaves_the_recorder_as_it_was_and_the_ring_running(self):
        self.with_screen()
        env = {"WHISPER_PYTHON": str(self.dir / "no-such-python")}
        proc, stdout, stderr, out = self.run_until_stopped("--device", "phone", "--shots", "--voice", "--shot-interval", "0.5", env=env)
        self.assertEqual(proc.returncode, 0, stderr)
        self.assertIn("NO BEEP this run", stdout)
        session = json.loads((out / "session.json").read_text())
        self.assertIn("--no-playback", session["scrcpy_args"])  # the recorder keeps its proven options
        self.assertTrue(session["shots"]["voice"].startswith("unavailable"))
        self.assertGreaterEqual(session["shots"]["ring"]["seen"], 1)

    def test_the_ring_has_ended_before_the_screenshots_are_pulled_and_the_lock_is_released(self):
        self.with_screen()
        proc, stdout, stderr, out = self.run_until_stopped("--device", "phone", "--shots", "--shot-interval", "0.5")
        self.assertEqual(proc.returncode, 0, stderr)
        log = self.adb_log()
        last_screencap = max(i for i, c in enumerate(log) if "screencap" in c)
        first_pull = min(i for i, c in enumerate(log) if " pull " in c)
        self.assertLess(last_screencap, first_pull)
        self.assertFalse(self.lock_is_held())

    def test_the_timeline_knows_the_shot_source(self):
        self.assertIn("shot", rc.tl.SOURCES)


if __name__ == "__main__":
    unittest.main()
