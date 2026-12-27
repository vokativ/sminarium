"""acp_suite.py (the tablet runner for ACP sessions) against the fake backends on the workstation: the app's AcpServe (JDK 17 and the
android-36 android.jar) and the workstation agentd (a systemd user manager), harness `test-acp`, with the adb and ssh hooks replaced by
ones that restart the fake server and scan this machine's processes. No tablet, no quota.

    python3 -m unittest discover -s lab/android-auth-lab/tests -p 'test_acp_suite.py' -v

The fake agent cannot run tools, so the suite's fake prompt style (@fake directives, with the suite-only keys of fake_acp_agent.py) makes
it do what the real prompts ask of a harness: write the files, keep a word, start `sleep`. The checks are the real ones: files read from
the /files archive, host events, the process table. What only the tablet can show is listed in the report that came with the suite.
"""
import contextlib
import io
import json
import os
import pathlib
import random
import re
import secrets
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
CLIENT_TESTS = LAB.parent / "client" / "tests"
for path in (LAB, HERE, LAB.parent / "client", CLIENT_TESTS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
import acp_suite  # noqa: E402
import fake_acp_agent  # noqa: E402
import acp_testlib as lib  # noqa: E402
from acp_stub import Stub  # noqa: E402

FIXTURES = LAB.parent / "client" / "tests" / "acp_redaction_fixtures.json"
CLASSES = None
READY = bool(lib.BIN and lib.JAR)


# What this test run owns: a private temporary directory (every server, work directory and result file of the run lives under it, children
# included, so a process whose working directory is inside it was started here), or a mark in the environment (children inherit it; the escaping
# fake starts with an empty one). A test stops a command only when one of these identifies it,
# never by command text, so another run's or the user's `sleep` with the same number is never touched.
OWNER_ENV = "ACP_SUITE_TEST_OWNER"
OWNER = f"{os.getpid()}-{secrets.token_hex(8)}"
os.environ[OWNER_ENV] = OWNER
OWN_ROOT = os.path.realpath(tempfile.mkdtemp(prefix="acpst-"))
# The temporary directory of the process points into OWN_ROOT only while this module's tests run (setUpModule to tearDownModule): under
# `unittest discover` every test module shares the process, and a later module must not get a directory that this one deletes at its end.
SAVED_TEMP = (tempfile.tempdir, os.environ.get("TMPDIR"))
SAVED_LEDGER = os.environ.get("PBA_LEDGER")
SEED = int(OWNER.replace("-", "")[:12], 16) % 1_000_000 + 2  # the suite's tags come from its seed: one per test run, so two runs never share a command number


def owned_processes(pattern):
    """[(pid, command line)] of processes whose command line matches `pattern` AND that this run owns (see above)."""
    found = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            command = pathlib.Path(f"/proc/{entry}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            if not pattern.search(command):
                continue
            try:
                inside = (os.path.realpath(f"/proc/{entry}/cwd") + os.sep).startswith(OWN_ROOT + os.sep)
            except OSError:
                inside = False
            if inside or f"{OWNER_ENV}={OWNER}".encode() in pathlib.Path(f"/proc/{entry}/environ").read_bytes().split(b"\0"):
                found.append((int(entry), command.strip()))
        except OSError:
            continue  # gone, or somebody else's
    return found


def processes_with(pattern):
    """The command lines of this run's own processes that match `pattern` (a compiled regex), like Hooks.survivors on a device. Another run's
    or the user's process with the same command is not this run's and is never listed."""
    return [command for _, command in owned_processes(pattern)]


def stop_owned(tag):
    """Kills the long commands with this number that this test run started; nothing else."""
    for pid, _ in owned_processes(acp_suite.tag_pattern(tag)):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


LONG_COMMANDS = re.compile(r"(?:^|\s)(?:sleep|timeout) \d+|heartbeat\.tmp")


def stop_leftover_commands():
    """Kills every long command (`sleep N`, the cancel task's `timeout N sh -c` heartbeat loop) that this test run still has. Called between the tests
    of AppBackendTest, whose tests all look for such commands by a number that two tests can draw alike (one seed): a command that an earlier test
    left, or that a server still stopping has not yet ended, must not be taken for this test's."""
    for pid, _ in owned_processes(LONG_COMMANDS):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def setUpModule():
    global CLASSES
    tempfile.tempdir = OWN_ROOT
    os.environ["TMPDIR"] = OWN_ROOT
    os.environ["PBA_LEDGER"] = "off"  # no test of this file writes a row into the real results ledger
    if READY:
        CLASSES = lib.compile_classes()


def tearDownModule():
    tempfile.tempdir = SAVED_TEMP[0]
    if SAVED_LEDGER is None:
        os.environ.pop("PBA_LEDGER", None)
    else:
        os.environ["PBA_LEDGER"] = SAVED_LEDGER
    if SAVED_TEMP[1] is None:
        os.environ.pop("TMPDIR", None)
    else:
        os.environ["TMPDIR"] = SAVED_TEMP[1]
    shutil.rmtree(OWN_ROOT, ignore_errors=True)
    if CLASSES:
        shutil.rmtree(CLASSES, ignore_errors=True)


class OwnershipIsolationTest(unittest.TestCase):
    """What the cleanup stops is only what this run started (S6-05): another process of the same user with the very same command text stays."""

    def start(self, **kwargs):
        process = subprocess.Popen(["sleep", str(self.tag)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)
        self.addCleanup(lambda: (process.kill(), process.wait()))
        return process

    def wait_exec(self, process):
        """Until the child shows its own command line (before the exec it is a copy of this process)."""
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                if pathlib.Path(f"/proc/{process.pid}/cmdline").read_bytes().startswith(b"sleep\0"):
                    return
            except OSError:
                pass
            time.sleep(0.02)
        self.fail("the child never became `sleep`")

    def test_the_cleanup_stops_the_owned_command_and_leaves_an_unrelated_one_with_the_same_text(self):
        self.tag = 800000 + secrets.randbelow(190000)
        stranger_env = {key: value for key, value in os.environ.items() if key != OWNER_ENV}
        stranger = self.start(env=stranger_env, cwd="/")  # the same user, the same command line, no mark and a working directory outside this run's root
        owned = self.start()  # started by this run: inherits its mark
        self.wait_exec(stranger)
        self.wait_exec(owned)
        pattern = acp_suite.tag_pattern(self.tag)
        self.assertEqual([pid for pid, _ in owned_processes(pattern)], [owned.pid], "only the owned one is identified")
        stop_owned(self.tag)
        self.assertEqual(owned.wait(timeout=10), -signal.SIGKILL, "the owned one is stopped")
        self.assertIsNone(stranger.poll(), "the unrelated one is still running")

    def test_a_command_started_in_this_runs_private_directory_is_owned_even_without_the_mark(self):
        self.tag = 800000 + secrets.randbelow(190000)
        work = tempfile.mkdtemp(dir=OWN_ROOT)
        unmarked = self.start(env={key: value for key, value in os.environ.items() if key != OWNER_ENV}, cwd=work)
        self.wait_exec(unmarked)
        stop_owned(self.tag)
        self.assertEqual(unmarked.wait(timeout=10), -signal.SIGKILL)


class LocalHooks(acp_suite.Hooks):
    """Hooks for a fake backend running here: restart kills and restarts it, survivors reads the process table. A restart also ends the
    commands the suite looked for, as the app's force-stop ends every process of the package (kill_commands=False: a host whose restart
    leaves them running)."""

    def __init__(self, restart, can_restart=True, can_look=True, kill_commands=True, store_root=None):
        self.restart, self.can_restart, self.can_look, self.kill_commands = restart, can_restart, can_look, kill_commands
        self.store_root = store_root  # where the fake agent keeps its sessions: the stand-in for the harness's own store
        self.restarts = []
        self.setups = 0
        self.tags = set()

    def setup(self):
        self.setups += 1

    def check_restart(self):
        if not self.can_restart:
            raise acp_suite.Unavailable("no sudo here")

    def restart_server(self, unproven=False, start_intent=None):
        self.check_restart()
        self.restarts.append({"unproven": unproven, "start_intent": start_intent})
        # The server goes down FIRST, the commands after it. The fake agent's turn waits on its `sleep`: killing the sleep while the server still
        # runs ends that turn by itself (end_turn, answered to the live server) as soon as the fake notices (50 ms), and a restart that is slow
        # because the machine is busy then lands after the turn instead of in it (restart_mid_turn: FAIL with stopReason end_turn, 4 November 2026).
        # Once the server is dead the turn can no longer be answered, whatever the commands do; the app's force-stop kills both at once.
        try:
            self.restart()
        finally:
            if self.kill_commands:
                for tag in self.tags:
                    stop_owned(tag)
        return "restarted the fake server"

    def survivors(self, tag):
        if not self.can_look:
            raise acp_suite.Unavailable("cannot look at processes")
        self.tags.add(tag)
        return processes_with(acp_suite.tag_pattern(tag))

    def harness_store(self, harness, needles):
        if self.store_root is None:
            raise acp_suite.Unavailable("no store here")
        return sorted(str(p) for needle in needles for p in pathlib.Path(self.store_root).rglob(f"*{needle}*.json") if "store" in p.parent.name)


class Harness:
    """What a test needs around one backend: its URL, a token file, a place for results, and the suite's entry point."""

    def __init__(self, test, url, token, restart, backend):
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="acp-suite-test-"))
        test.addCleanup(shutil.rmtree, str(self.dir), True)
        self.url, self.token, self.backend = url, token, backend
        self.token_file = self.dir / "token"
        self.token_file.write_text(token + "\n")
        self.restart = restart
        self.number = 0
        self.test = test

    def run(self, *args, hooks=None, harness="test-acp", expect=None, env=None):
        """The suite's main() as the tablet runner calls it. Returns (exit code, rows, log lines, output path)."""
        self.number += 1
        output = self.dir / f"results-{self.number}.jsonl"
        lines = []
        hooks = hooks if hooks is not None else LocalHooks(self.restart)
        argv = ["--backend", self.backend, "--harness", harness, "--url", self.url, "--token-file", str(self.token_file), "--output", str(output),
                "--seed", str(SEED), "--turn-timeout", "60", "--start-timeout", "60", *args]
        environment = {"INSTALLED_APK_SHA256": "ab12cd34" + "0" * 56}
        environment.update(env or {})
        err = io.StringIO()
        with mock.patch.dict(os.environ, environment), mock.patch("sys.stderr", err):
            code = acp_suite.main(argv, hooks=hooks, log=lines.append)
        rows = [json.loads(line) for line in output.read_text().splitlines()] if output.exists() else []
        self.test.assertEqual([json.loads(line) for line in lines], rows, "the log and the file hold the same rows")
        self.test.assertNotIn(self.token, "\n".join(lines) + err.getvalue() + (output.read_text() if output.exists() else ""),
                              "the token must never be printed or written")
        if expect is not None:
            self.test.assertEqual(code, expect, f"results: {json.dumps(results(rows))}\n" + "\n".join(lines)[-3000:] + err.getvalue())
        return code, rows, lines, output


def by_task(rows):
    return {row["task"]: row for row in rows}


def results(rows):
    return {row["task"]: row["result"] for row in rows}


def clean_sessions(url, token):
    """Deletes every session a backend still holds, for the classes whose tests share one backend: a test that kept a session (--keep) or stopped
    before its clean-up must not leave it to the next test."""
    directory = pathlib.Path(tempfile.mkdtemp(prefix="acp-suite-clean-"))
    try:
        token_file = directory / "token"
        token_file.write_text(token + "\n")
        client = acp_suite.AcpClient(url, token_file=str(token_file), client_id=secrets.token_urlsafe(18), auto_attach=True)
        for _ in range(5):
            held = client.sessions()
            if not held:
                return
            for session in held:
                client.delete(session["id"])
        raise AssertionError(f"the backend still holds sessions after five sweeps: {client.sessions()}")
    finally:
        shutil.rmtree(directory, ignore_errors=True)


# The cancel and restart tasks of acp_suite wait for a command to go away with fixed lengths (the cancel task: 10 s after the cancel, then 20 s after
# the close; the restart task: 10 s after the restart; the cancel task without a process hook: 20 s before it cancels; 6 s or 10 s of a tool in progress
# before the fallback cancel). A test of a failure path that has a command survive, or that has no way to look, waits them out although what it asserts
# is the verdict. These context managers shorten those waits for such tests only; the tests of the passing paths and one test per wait value keep the
# real lengths (the passing cancel and restart tests, and VmBackendTest's escape test).

@contextlib.contextmanager
def cancel_waits_cut(looks=None):
    """Run.task_cancel looks at the command once per wait: after the cancel (the 10 s settle) and, if it is still there, after the close (the 20 s wait).
    The clock of the Run jumps 40 s after each of the first `looks` looks (all of them when None), so a command that is still there ends that wait
    at once. A command that is gone ends it earlier anyway. looks=1 cuts the settle only: the close wait, where a command that the close stops must
    be seen to go, keeps its length."""
    real_now, real_looking = acp_suite.Run.now, acp_suite.Run.still_running

    def now(run):
        return real_now(run) + run.__dict__.get("test_skew", 0.0)

    def still_running(run, tag, script, process_seen=True):
        try:
            return real_looking(run, tag, script, process_seen)
        finally:
            looked = run.__dict__.get("test_looks", 0) + 1
            run.test_looks = looked
            if looks is None or looked <= looks:
                run.test_skew = run.__dict__.get("test_skew", 0.0) + 40.0

    with mock.patch.object(acp_suite.Run, "now", now), mock.patch.object(acp_suite.Run, "still_running", still_running):
        yield


@contextlib.contextmanager
def restart_settle_cut(seconds=1):
    """Run.survivors_after (10 s by default, called by the restart task) waits `seconds` at most."""
    real = acp_suite.Run.survivors_after

    def survivors_after(run, tag, settle=10):
        return real(run, tag, min(settle, seconds))

    with mock.patch.object(acp_suite.Run, "survivors_after", survivors_after):
        yield


class _CappedEvent(threading.Event):
    cap = 4.0

    def wait(self, timeout=None):
        return super().wait(timeout if timeout is None or timeout <= 5 else self.cap)


class _ThreadingWithCappedEvents:
    """acp_suite's `threading`, with an Event whose waits longer than 5 s last 4 s (the cancel task's 20 s wait for a process hook that is not there)."""
    Event = _CappedEvent

    def __getattr__(self, name):
        return getattr(threading, name)


def long_event_waits_capped():
    return mock.patch.object(acp_suite, "threading", _ThreadingWithCappedEvents())


@contextlib.contextmanager
def scaled_clock(factor):
    """The Run's clock runs `factor` times faster than the wall clock, for a test whose real events are quick and whose wait is a fixed length of that
    clock (the 6 s and 10 s of a tool in progress before the fallback cancel). Durations the row reports are in that clock."""
    real, start = acp_suite.Run.now, time.monotonic()

    def now(run):
        return start + (real(run) - start) * factor

    with mock.patch.object(acp_suite.Run, "now", now):
        yield


# -- the pure parts ----------------------------------------------------------------------------------------------------------

class PureTest(unittest.TestCase):
    def test_every_masked_fixture_is_flagged_before_masking_and_clean_after(self):
        data = json.loads(FIXTURES.read_text())
        checked = 0
        for case in data["cases"]:
            if not case["name"].startswith(("token ", "field ", "fake agent secret, whole", "fake agent secret, merged")):
                continue
            checked += 1
            with self.subTest(case["name"]):
                self.assertTrue(acp_suite.scan_credentials(case["input"]), "the scan misses a credential the Redactor masks")
                masked = case["input"]
                for secret in case["must_not_contain"]:
                    masked = masked.replace(secret, "<redacted>")
                self.assertEqual(acp_suite.scan_credentials(masked), [])
        self.assertGreaterEqual(checked, 15)

    def test_text_the_redactor_keeps_is_not_flagged(self):
        data = json.loads(FIXTURES.read_text())
        for case in data["cases"]:
            if case["name"].startswith("kept "):
                with self.subTest(case["name"]):
                    self.assertEqual(acp_suite.scan_credentials(case["input"]), [])
        for text in ('{"max_tokens": 4096, "input_tokens": 123456789}', "tokens used 3,589", "the next_token(stream) function", "Bearer <redacted>",
                     "x-api-key: <redacted>", "password: <redacted>"):
            self.assertEqual(acp_suite.scan_credentials(text), [], text)

    def test_the_scan_reports_names_and_places_never_the_text(self):
        text = "a sk-ant-" + "q" * 20 + " b"
        self.assertEqual(acp_suite.scan_credentials(text), [("anthropic", 2)])

    def test_event_summary_keeps_structure_and_never_text(self):
        secret = "PRIVATE-SENTINEL-7"
        events = [{"seq": 1, "kind": "update", "msg": {"params": {"update": {"sessionUpdate": "tool_call", "status": "in_progress", "title": secret}}}},
                  {"seq": 2, "kind": "request", "msg": {"method": "session/request_permission", "params": {"toolCall": {"title": secret}}}},
                  {"seq": 3, "kind": "response", "msg": {"error": {"code": -32603, "message": secret}}},
                  {"seq": 4, "kind": "response", "msg": {"result": {"stopReason": "cancelled"}}},
                  {"seq": 5, "kind": "host", "event": {"type": "turn_ended", "stop_reason": "cancelled", "by": secret}},
                  {"seq": 6, "kind": "client", "msg": {"method": "session/prompt", "params": {"prompt": [{"type": "text", "text": secret}]}}}]
        lines = [acp_suite.event_summary(e) for e in events]
        self.assertEqual(lines, ["1 update tool_call in_progress", "2 request session/request_permission", "3 response error -32603",
                                 "4 response result cancelled", "5 host turn_ended cancelled", "6 client session/prompt"])
        self.assertNotIn(secret, " ".join(lines))

    def bare_run(self, **attributes):
        run = object.__new__(acp_suite.Run)
        for name, value in attributes.items():
            setattr(run, name, value)
        return run

    def test_a_cancel_whose_stop_cannot_be_observed_is_not_shown_as_stopped(self):
        # R3B-01: no process hook and an unreadable heartbeat is no evidence of a stop
        class Blind(acp_suite.Hooks):
            def survivors(self, tag):
                raise acp_suite.Unsupported("no ps")
        run = self.bare_run(hooks=Blind())
        run.moving = lambda window=2.5: None
        with self.assertRaises(acp_suite.Unsupported):
            run.still_running(5, True)
        self.assertIsNone(run.heartbeat_after)

    def test_an_unreadable_heartbeat_with_a_working_process_hook_is_judged_by_the_process(self):
        class Sees(acp_suite.Hooks):
            def survivors(self, tag):
                return []
        run = self.bare_run(hooks=Sees())
        run.moving = lambda window=2.5: None
        self.assertEqual(run.still_running(5, True), [])
        self.assertIsNone(run.heartbeat_after)

    def test_an_empty_process_hook_that_never_saw_the_command_does_not_show_a_stop(self):
        # R4 S6-02: only the heartbeat showed the command running; the hook answers [] throughout and the heartbeat is unreadable after the cancel
        class Sees(acp_suite.Hooks):
            def survivors(self, tag):
                return []
        run = self.bare_run(hooks=Sees())
        run.moving = lambda window=2.5: None
        with self.assertRaises(acp_suite.Unsupported):
            run.still_running(5, True, process_seen=False)
        run.moving = lambda window=2.5: False  # a readable, stopped heartbeat is the proof
        self.assertEqual(run.still_running(5, True, process_seen=False), [])

    def test_a_heartbeat_that_still_advances_is_a_survivor_even_without_a_process_hook(self):
        class Blind(acp_suite.Hooks):
            def survivors(self, tag):
                raise acp_suite.Unsupported("no ps")
        run = self.bare_run(hooks=Blind())
        run.moving = lambda window=2.5: True
        self.assertEqual(run.still_running(5, True), ["heartbeat advancing"])
        self.assertIs(run.heartbeat_after, True)

    def test_a_single_failed_heartbeat_sample_is_tried_again(self):
        class Blind(acp_suite.Hooks):
            def survivors(self, tag):
                raise acp_suite.Unsupported("no ps")
        answers = iter([None, False])
        run = self.bare_run(hooks=Blind())
        run.moving = lambda window=2.5: next(answers)
        self.assertEqual(run.still_running(5, True), [])
        self.assertIs(run.heartbeat_after, False)

    def test_restore_mode_says_so_when_the_snapshot_does_not_show_the_old_value(self):
        # R3B-02
        run = self.bare_run(session_id="s", client=mock.Mock())
        run.set_and_wait = lambda send, timeout=30: None
        run.snapshot_shows = lambda kind, name, value, timeout=10: False
        with self.assertRaises(acp_suite.TaskError) as caught:
            run.restore_mode("mode", (None, "default"))
        self.assertIn("could not be put back", str(caught.exception))
        run.snapshot_shows = lambda kind, name, value, timeout=10: True
        run.restore_mode("mode", (None, "default"))

    def test_a_mode_change_whose_answer_is_lost_is_put_back_before_the_error_goes_on(self):
        calls = []
        run = self.bare_run(session_id="s", client=mock.Mock(), args=mock.Mock())
        run.refresh = lambda: {"modes": {"currentModeId": "default", "availableModes": [{"id": "default"}, {"id": "plan"}]}, "config_options": []}

        def set_and_wait(send, timeout=30):
            calls.append("send")
            if len(calls) == 1:
                raise acp_suite.TaskError("no answer to the change")
        run.set_and_wait = set_and_wait
        run.snapshot_shows = lambda kind, name, value, timeout=10: True
        with self.assertRaises(acp_suite.TaskError) as caught:
            run.switch_to_ask_mode("plan")
        self.assertEqual(str(caught.exception), "no answer to the change")
        self.assertEqual(calls, ["send", "send"], "the old mode was sent back")

    def test_pick_option(self):
        options = [{"optionId": "a", "kind": "allow_always"}, {"optionId": "b", "kind": "reject_once"}, {"optionId": "c", "kind": "allow_once"},
                   {"optionId": "d", "kind": "reject_always"}, "junk", {"kind": "allow_once"}]
        self.assertEqual(acp_suite.pick_option(options, "allow"), "c")
        self.assertEqual(acp_suite.pick_option(options, "reject"), "b")
        self.assertEqual(acp_suite.pick_option(options[:1], "allow"), "a")
        self.assertIsNone(acp_suite.pick_option(options[:1], "reject"))
        self.assertIsNone(acp_suite.pick_option(None, "allow"))

    def test_flatten_and_modes(self):
        grouped = [{"value": "a", "name": "A"}, {"group": "g", "name": "G", "options": [{"value": "b", "name": "B"}, {"value": "c"}]}]
        self.assertEqual(acp_suite.flatten_options(grouped), [("a", "A"), ("b", "B"), ("c", "c")])
        modes = {"currentModeId": "default", "availableModes": [{"id": "default", "name": "Default"}, {"id": "bypass", "name": "Bypass permissions"},
                                                              {"id": "plan", "name": "Plan"}]}
        self.assertEqual(acp_suite.pick_other_mode(modes), "plan")
        only_danger = {"currentModeId": "default", "availableModes": [{"id": "default", "name": "D"}, {"id": "yolo", "name": "Y"}]}
        self.assertEqual(acp_suite.pick_other_mode(only_danger), "yolo")
        self.assertIsNone(acp_suite.pick_other_mode({"currentModeId": "a", "availableModes": [{"id": "a", "name": "A"}]}))
        self.assertIsNone(acp_suite.pick_other_mode(None))

    def test_tag_pattern_matches_one_word_only(self):
        pattern = acp_suite.tag_pattern(482917)
        self.assertTrue(pattern.search("u0_a86 sleep 482917"))
        self.assertTrue(pattern.search("/system/bin/sleep   482917 "))
        self.assertFalse(pattern.search("sleep 4829170"))
        self.assertFalse(pattern.search("sleep 1482917"))
        self.assertFalse(pattern.search("pgrep -af [s]leep 482917"))  # the looking command is not found by its own pattern

    def test_selected_tasks_keep_the_suite_order(self):
        self.assertEqual(acp_suite.selected(None), acp_suite.TASKS)
        self.assertEqual(acp_suite.selected(["cancel", "create_file"]), ["create_file", "cancel"])
        with self.assertRaises(ValueError):
            acp_suite.selected(["nope"])

    def test_read_tar_reads_and_never_unpacks(self):
        import tarfile
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp, "w.tar")
            with tarfile.open(path, "w") as archive:
                for name, data in (("./product.txt", b"42\n"), ("sub/../x", b"x"), ("./big.bin", b"z" * 3000)):
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))
                link = tarfile.TarInfo("./link")
                link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
                archive.addfile(link)
            files = acp_suite.read_tar(path)
        self.assertEqual(files["product.txt"], b"42\n")
        self.assertNotIn("link", files)
        self.assertEqual(acp_suite.Run.small(files, "product.txt"), "42")
        self.assertEqual(acp_suite.Run.small({"w": b"x" * 100}, "w"), "<100 bytes>")
        self.assertIsNone(acp_suite.Run.small(files, "missing"))

    def test_start_intent(self):
        self.assertEqual(acp_suite.default_start_intent(False), "am start -n com.vokativ.phoneagent.authlab/.AuthLabActivity --es action jobserver")
        self.assertEqual(acp_suite.default_start_intent(True),
                         "am start -n com.vokativ.phoneagent.authlab/.AuthLabActivity --es action jobserver --es test_mode 1 --es acp_unproven 1")

    def test_arguments(self):
        args = acp_suite.parse_args(["--backend", "app", "--harness", "omp", "--output", "x.jsonl"])
        self.assertEqual((args.url, args.prompt_style, args.permissions), ("http://127.0.0.1:8766", "real", "allow"))
        self.assertTrue(args.token_file.endswith("app/jobserver-token"))
        args = acp_suite.parse_args(["--backend", "vm", "--harness", "test-acp-resume", "--output", "x.jsonl", "--fake-extra", '{"a": 1}'])
        self.assertEqual((args.url, args.prompt_style, args.fake_extra), ("http://127.0.0.1:8765", "fake", {"a": 1}))
        self.assertTrue(args.token_file.endswith("vm/agentd-token"))
        with self.assertRaises(SystemExit), mock.patch("sys.stderr", io.StringIO()):
            acp_suite.parse_args(["--backend", "app", "--harness", "omp", "--output", "x", "--prompt-style", "fake"])
        with self.assertRaises(SystemExit), mock.patch("sys.stderr", io.StringIO()):
            acp_suite.parse_args(["--backend", "app", "--harness", "omp", "--output", "x", "--task", "bogus"])

    def test_the_model_argument_is_auto_or_the_exact_d10_model_and_nothing_else(self):
        for harness, model in (("omp", "auto"), ("omp", "openai-codex/gpt-6-luna"), ("claude", "claude-haiku-5-5"), ("claude", "haiku"),
                               ("codex", "gpt-6-luna"), ("test-acp", "auto")):
            self.assertIsNone(acp_suite.model_refusal(harness, model), (harness, model))
        refused = (("claude", "none"), ("omp", "none"), ("codex", "none"), ("claude", "claude-opus-5"), ("codex", "gpt-6"),
                   ("omp", "anthropic/claude-haiku-5-5"), ("pi", "openai/gpt-7"), ("test-acp", "fast"), ("newharness", "anything"))
        for harness, model in refused:
            with self.subTest(harness=harness, model=model):
                self.assertIsNotNone(acp_suite.model_refusal(harness, model))
                err = io.StringIO()
                with self.assertRaises(SystemExit) as caught, mock.patch("sys.stderr", err):
                    acp_suite.parse_args(["--backend", "app", "--harness", harness, "--output", "x", "--model", model])
                self.assertEqual(caught.exception.code, 2)
                self.assertIn("--model", err.getvalue())
        args = acp_suite.parse_args(["--backend", "app", "--harness", "claude", "--output", "x", "--model", "haiku"])
        self.assertEqual(args.model, "haiku")
        self.assertEqual(acp_suite.parse_args(["--backend", "app", "--harness", "claude", "--output", "x"]).model, "auto")

    def test_exit_code_needs_every_selected_task_and_treats_pass_partial_as_incomplete(self):
        def rows(**results):
            return [{"task": task, "result": result} for task, result in results.items()]

        names = acp_suite.TASKS
        full = {task: "PASS" for task in names}
        self.assertEqual(acp_suite.exit_code(rows(**full, cleanup="PASS"), names)[0], 0)
        self.assertEqual(acp_suite.exit_code([], names)[0], 1, "nothing ran: the old all([]) was green")
        missing = dict(full)
        del missing["modes"]
        code, why = acp_suite.exit_code(rows(**missing), names)
        self.assertEqual(code, 1)
        self.assertIn("modes", why[0])
        code, why = acp_suite.exit_code(rows(**dict(full, cancel="PASS_PARTIAL")), names)
        self.assertEqual(code, 3)
        self.assertIn("cancel: PASS_PARTIAL", why[0])
        for bad in ("PASS_FORCED", "PASS_NO_MEMORY", "FAIL", "ERROR", "INCONCLUSIVE"):
            self.assertEqual(acp_suite.exit_code(rows(**dict(full, cancel=bad)), names)[0], 1, bad)
        code, why = acp_suite.exit_code(rows(create_file="PASS", memory="PASS"), ["create_file", "memory"])
        self.assertEqual((code, why), (3, ["only some tasks were selected"]))
        self.assertNotIn("PASS_PARTIAL", acp_suite.GOOD)

    def test_not_asked_is_not_green_it_exits_3_with_the_reason(self):
        # C-02: a harness that advertises permission requests and asks none gave no permission coverage; the old suite exited 0.
        self.assertNotIn("NOT_ASKED", acp_suite.GOOD)
        names = acp_suite.TASKS
        rows = [{"task": task, "result": "NOT_ASKED" if task == "permission_allow" else "PASS"} for task in names]
        code, why = acp_suite.exit_code(rows, names)
        self.assertEqual(code, 3)
        self.assertIn("permission_allow: NOT_ASKED", why[0])
        self.assertIn("no evidence", why[0])

    # -- the capability proofs (3 November 2026): the parts that need no backend ------------------------------------------------------

    def test_the_capability_tasks_are_opt_in_isolated_and_selected_as_a_group(self):
        caps = acp_suite.CAPABILITY_TASKS
        self.assertEqual(len(set(caps)), 13)
        self.assertFalse(set(caps) & set(acp_suite.TASKS), "none is in the default run")
        for name in caps:
            self.assertIn(name, acp_suite.OPT_IN_TASKS)
            self.assertIn(name, acp_suite.ISOLATED, "each runs in a session of its own")
            self.assertTrue(callable(getattr(acp_suite.Run, "task_" + name)), name)
        self.assertEqual(acp_suite.selected(["capabilities"]), caps)
        self.assertEqual(acp_suite.selected(["cap_usage", "memory", "capabilities"]), ["memory", *caps])
        self.assertEqual(acp_suite.selected(None), acp_suite.TASKS)
        args = acp_suite.parse_args(["--backend", "app", "--harness", "omp", "--output", "x.jsonl", "--task", "capabilities"])
        self.assertEqual(args.task, ["capabilities"])

    def test_not_seen_is_not_green_and_opt_in_tasks_alone_never_make_a_complete_run(self):
        self.assertNotIn("NOT_SEEN", acp_suite.GOOD)
        names = acp_suite.CAPABILITY_TASKS
        rows = [{"task": task, "result": "NOT_SEEN" if task == "cap_plan" else "PASS"} for task in names]
        code, why = acp_suite.exit_code(rows, names)
        self.assertEqual(code, 3)
        self.assertTrue(any("cap_plan: NOT_SEEN" in line and "should have" in line for line in why), why)
        code, why = acp_suite.exit_code([dict(row, result="PASS") for row in rows], names)
        self.assertEqual((code, why), (3, ["only some tasks were selected"]), "thirteen opt-in tasks are more than the eight of the suite, and still not it")
        everything = list(acp_suite.TASKS) + list(names)
        self.assertEqual(acp_suite.exit_code([{"task": task, "result": "PASS"} for task in everything], everything), (0, []))

    def test_unverified_rows_make_a_complete_selection_exit_3_and_optional_tasks_never_stand_in_for_standard_ones(self):
        self.assertNotIn("UNVERIFIED", acp_suite.GOOD)
        self.assertNotIn("SKIPPED", acp_suite.INCOMPLETE)
        names = list(acp_suite.TASKS)
        green = [{"task": task, "result": "PASS"} for task in names]
        self.assertEqual(acp_suite.exit_code(green, names), (0, []))
        code, why = acp_suite.exit_code([dict(r, result="UNVERIFIED") if r["task"] == "restart_mid_turn" else r for r in green], names)
        self.assertEqual(code, 3, why)
        code, why = acp_suite.exit_code(green + [{"task": "cleanup", "result": "UNVERIFIED"}], names)
        self.assertEqual(code, 3, why)
        for optional in (["send_next"], acp_suite.CAPABILITY_TASKS, acp_suite.OPT_IN_TASKS):
            chosen = [t for t in names if t != "transcript_redaction"] + list(optional)
            code, why = acp_suite.exit_code([{"task": t, "result": "PASS"} for t in chosen], chosen)
            self.assertEqual(code, 3, (optional, why))

    @staticmethod
    def read_png(png):
        """(chunks by type, width, height, bit depth, colour type, raw scanlines) of a PNG, every chunk's CRC checked."""
        assert png[:8] == b"\x89PNG\r\n\x1a\n"
        position, chunks = 8, {}
        while position < len(png):
            length, kind = struct.unpack(">I4s", png[position:position + 8])
            body = png[position + 8:position + 8 + length]
            (crc,) = struct.unpack(">I", png[position + 8 + length:position + 12 + length])
            assert crc == zlib.crc32(kind + body) & 0xFFFFFFFF, kind
            chunks.setdefault(kind, []).append(body)
            position += 12 + length
        width, height, depth, colour = struct.unpack(">IIBB", chunks[b"IHDR"][0][:10])
        return chunks, width, height, depth, colour, zlib.decompress(b"".join(chunks[b"IDAT"]))

    def test_the_png_is_the_word_in_black_on_white_and_carries_the_fake_word_only_when_asked(self):
        word = "MNRWZ"
        chunks, width, height, depth, colour, raw = self.read_png(acp_suite.render_word_png(word))
        self.assertEqual((depth, colour, list(chunks)), (8, 2, [b"IHDR", b"IDAT", b"IEND"]), "8-bit RGB, no tEXt chunk for a real run")
        self.assertEqual((width, height), (2 * 90 + 5 * 120 + 4 * 60, 360), "letters 180 pixels high, 120 wide, 60 apart, 90 of margin")
        rows = [raw[y * (3 * width + 1):(y + 1) * (3 * width + 1)] for y in range(height)]
        self.assertEqual({row[0] for row in rows}, {0}, "filter type none on every scanline")
        pixels = [tuple(row[1 + 3 * x:4 + 3 * x]) for row in rows for x in range(width)]
        self.assertTrue(all(r == g == b for r, g, b in pixels), "grey levels only: black strokes, white ground, grey edges")
        dark = sum(1 for r, _, _ in pixels if r == 0)
        self.assertGreater(dark, width * height // 20, "thick strokes")
        for edge in (rows[0], rows[-1]):
            self.assertEqual(set(edge[1:]), {255}, "a white margin")
        self.assertEqual({row[1] for row in rows} | {row[-1] for row in rows}, {255}, "a white margin left and right")
        chunks = self.read_png(acp_suite.render_word_png(word, fake_word=word))[0]
        self.assertEqual(chunks[b"tEXt"], [b"phoneagent-fake-word\0" + word.encode()])
        self.assertEqual(acp_suite.FAKE_WORD_KEY, fake_acp_agent.PNG_WORD_KEY)

    def test_the_stroke_font_has_distinct_glyphs_for_letters_that_are_not_confusable_and_the_words_use_only_them(self):
        self.assertEqual(acp_suite.IMAGE_LETTERS, "ABCDEFGHJKMNPRTUVWXYZ")
        self.assertFalse(set("ILOQS") & set(acp_suite.IMAGE_LETTERS))
        for letter, lines in acp_suite.FONT.items():
            for line in lines:
                self.assertGreaterEqual(len(line), 2, letter)
                self.assertTrue(all(0 <= x <= 4 and 0 <= y <= 6 for x, y in line), letter)
        self.assertEqual(len(set(acp_suite.FONT.values())), len(acp_suite.FONT))
        for word in acp_suite.IMAGE_WORDS:
            self.assertTrue(set(word) <= set(acp_suite.IMAGE_LETTERS) and 4 <= len(word) <= 5, word)

    def test_the_pdf_is_valid_with_the_text_in_a_tj(self):
        pdf = acp_suite.make_pdf("Invoice total: 4821 EUR (net)")
        self.assertTrue(pdf.startswith(b"%PDF-1.4\n") and pdf.rstrip().endswith(b"%%EOF"))
        self.assertEqual(pdf[int(re.search(rb"startxref\n(\d+)\n", pdf).group(1)):][:4], b"xref")
        offsets = re.findall(rb"(\d{10}) 00000 n \n", pdf)
        self.assertEqual(len(offsets), 5)
        for number, offset in enumerate(offsets, 1):
            self.assertTrue(pdf[int(offset):].startswith(b"%d 0 obj\n" % number), number)
        length = int(re.search(rb"/Length (\d+) >>\nstream\n", pdf).group(1))
        start = pdf.index(b"stream\n") + len(b"stream\n")
        self.assertEqual(pdf[start + length:start + length + len(b"\nendstream")], b"\nendstream", "the stream length is right")
        self.assertIn(b"/BaseFont /Helvetica", pdf)
        self.assertEqual(fake_acp_agent.pdf_text(pdf), "Invoice total: 4821 EUR (net)")
        if shutil.which("qpdf"):
            with tempfile.TemporaryDirectory() as tmp:
                path = pathlib.Path(tmp, "invoice.pdf")
                path.write_bytes(pdf)
                self.assertEqual(subprocess.run(["qpdf", "--check", str(path)], capture_output=True).returncode, 0)

    def test_choice_fields_read_enum_oneof_and_anyof_single_and_multiple(self):
        colours = [{"const": "red", "title": "Red"}, {"const": "blue", "title": "Blue"}]
        schema = {"type": "object", "properties": {
            "a": {"type": "string", "enum": ["red", "blue"], "enumNames": ["Red!"]}, "b": {"type": "string", "oneOf": colours},
            "c": {"type": "array", "items": {"anyOf": colours}}, "d": {"type": "array", "items": {"type": "string", "enum": ["x", "y"]}},
            "e": {"type": "string"}, "f": {"type": "boolean"}, "g": "not a schema"}}
        fields = acp_suite.choice_fields(schema)
        self.assertEqual([(name, kind) for name, kind, _ in fields], [("a", "one"), ("b", "one"), ("c", "many"), ("d", "many")])
        self.assertEqual(fields[0][2], [("red", "Red!"), ("blue", "blue")])
        self.assertEqual(fields[1][2], [("red", "Red"), ("blue", "Blue")])
        self.assertEqual(fields[3][2], [("x", "x"), ("y", "y")])
        self.assertEqual(acp_suite.choice_fields(None), [])
        self.assertEqual(acp_suite.choice_fields({"properties": {"x": {"type": "array", "items": {"type": "string"}}}}), [])

    def test_the_update_census_lists_the_types_and_those_acp_v1_does_not_know(self):
        def event(kind):
            return {"kind": "update", "msg": {"params": {"update": {"sessionUpdate": kind}}}}
        events = [event("agent_message_chunk"), event("plan"), event("plan"), event("x_unknown"), event("compaction_update"), event("_fake_extension"),
                  {"kind": "host", "event": {"type": "turn_ended"}}, {"kind": "update", "msg": {}}]
        self.assertEqual(acp_suite.update_census(events), {"update_types": ["_fake_extension", "agent_message_chunk", "compaction_update", "plan", "x_unknown"],
                                                           "unknown_update_types": ["_fake_extension", "x_unknown"]})
        self.assertEqual(acp_suite.update_census([]), {"update_types": [], "unknown_update_types": []})

    def test_each_harness_compaction_needs_its_own_marker_and_a_model_claim_is_none(self):
        def update(**fields):
            return {"kind": "update", "msg": {"params": {"update": fields}}}
        verdict = acp_suite.compaction_verdict
        # Claude and Codex (and the fake): compaction_update
        self.assertEqual(verdict("codex", [update(sessionUpdate="compaction_update", status="completed")], "")[0], "completed")
        self.assertEqual(verdict("claude", [update(sessionUpdate="compaction_update", status="failed")], "")[0], "failed")
        self.assertIsNone(verdict("test-acp", [], "I compacted the conversation.")[0])
        # Pi: pi-acp's own header; OMP: its command handler's line
        self.assertEqual(verdict("pi", [], "Compaction completed.\nTokens before: 48404\n\n## Goal\n...")[0], "completed")
        self.assertEqual(verdict("pi", [], "pi compact failed: Nothing to compact (session too small)")[0], "failed")
        self.assertIsNone(verdict("pi", [], "I have compacted our conversation. Compaction completed.")[0], "a model's words are no marker")
        self.assertEqual(verdict("omp", [], "Compaction complete. Tokens: 30000 -> 4000 (saved 26000).")[0], "completed")
        self.assertEqual(verdict("omp", [], "Compaction failed: Nothing to compact (session too small)")[0], "failed")
        self.assertIsNone(verdict("omp", [], "Sure, the conversation is compacted.")[0])
        # Vibe: its compaction tool call
        start = update(sessionUpdate="tool_call", toolCallId="c1", title="Compacting conversation history...", status="in_progress")
        self.assertEqual(verdict("vibe", [start, update(sessionUpdate="tool_call_update", toolCallId="c1", title="Compacted conversation history", status="completed")], "")[0], "completed")
        self.assertEqual(verdict("vibe", [start, update(sessionUpdate="tool_call_update", toolCallId="c1", title="Compaction failed", status="failed")], "")[0], "failed")
        self.assertIsNone(verdict("vibe", [start], "Compacted conversation history")[0], "the title in the message text is no marker")
        self.assertIsNone(verdict("nobody", [], "Compaction complete.")[0])
        # agy: only the context it reports; its summary text proves nothing
        self.assertEqual(verdict("agy", [], "### Context Summary", before=30000, after=4000)[0], "completed")
        self.assertIsNone(verdict("agy", [], "### Context Summary", before=30000, after=29000)[0])
        self.assertIsNone(verdict("agy", [], "### Context Summary")[0], "no usage reported: not proved")
        turn = {"response": {"result": {"stopReason": "end_turn", "usage": {"inputTokens": 120, "cachedReadTokens": 30000, "outputTokens": 9}}}}
        self.assertEqual(acp_suite.context_tokens(turn), 30120)
        self.assertIsNone(acp_suite.context_tokens({"response": {"result": {}}}))

    def test_usage_is_seen_in_a_usage_update_in_the_result_or_in_its_meta_and_only_with_numbers(self):
        def update(**fields):
            return {"kind": "update", "msg": {"params": {"update": dict(fields, sessionUpdate="usage_update")}}}
        seen = acp_suite.Run.usage_seen({"events": [update(used=10, size=200, cost={"amount": 0.5, "currency": "USD"})],
                                        "response": {"result": {"stopReason": "end_turn", "usage": {"inputTokens": 3, "note": "x"}, "_meta": {"cost_usd": {"total": 1.5}, "other": 5}}}})
        self.assertEqual([item["where"] for item in seen], ["usage_update", "result.usage", "result._meta.cost_usd"])
        self.assertEqual((seen[0]["used"], seen[0]["size"], seen[0]["cost"]["amount"], seen[1]["fields"]), (10, 200, 0.5, ["inputTokens"]))
        self.assertEqual(acp_suite.Run.usage_seen({"events": [update(cost={"amount": 2, "currency": "EUR"})], "response": None})[0]["where"], "usage_update.cost")
        for events, response in (([update(used="1", size="2")], {"result": {"usage": {"a": "x"}}}), ([update(used=True, size=1)], {"result": {"_meta": {"usage": {}}}}), ([], None)):
            self.assertEqual(acp_suite.Run.usage_seen({"events": events, "response": response}), [], (events, response))

    def test_every_slash_reply_of_the_fake_matches_the_regex_of_its_command(self):
        self.assertEqual({name for name, _ in acp_suite.SLASH_SAFE}, set(fake_acp_agent.SLASH_REPLIES))
        for name, pattern in acp_suite.SLASH_SAFE:
            self.assertRegex(fake_acp_agent.SLASH_REPLIES[name], "(?i)" + pattern)

    def test_the_matrix_tables_skip_only_where_matrix_says_the_harness_has_no_such_feature(self):
        self.assertEqual(sorted(acp_suite.NO_PLAN), ["agy", "pi"])
        self.assertEqual(sorted(acp_suite.NO_FORM_ELICITATION), ["pi"])
        self.assertEqual(acp_suite.COMPACT_HARNESSES, ("claude", "codex"))
        for reason in (*acp_suite.NO_PLAN.values(), *acp_suite.NO_FORM_ELICITATION.values()):
            self.assertIn("MATRIX", reason, "each entry cites its MATRIX row")
        for harness in ("pi", "agy"):  # SKIPPED before a session exists: no prompt, no quota
            with self.assertRaises(acp_suite.Unsupported) as caught:
                self.bare_run(harness=harness).task_cap_plan()
            self.assertIn("plan", str(caught.exception))
        for task in ("task_cap_elicitation", "task_cap_elicitation_multi"):
            with self.assertRaises(acp_suite.Unsupported) as caught:
                getattr(self.bare_run(harness="pi"), task)()
            self.assertIn("MATRIX 2.5", str(caught.exception))

    def test_each_harness_is_told_to_use_its_own_question_tool(self):
        for harness, lead in (("claude", "Use the AskUserQuestion tool"), ("vibe", "Use your ask_user_question tool"), ("omp", "Use your ask tool")):
            self.assertTrue(self.bare_run(harness=harness).ask_prompt(False).startswith(lead), harness)
        generic = self.bare_run(harness="codex").ask_prompt(True)
        self.assertIn("interactive question tool", generic)
        self.assertIn("allow choosing several", generic)
        self.assertNotIn("allow choosing several", self.bare_run(harness="codex").ask_prompt(False))
        self.assertIn("red, green and blue", generic)

    def config_run(self, turn):
        """A bare Run for config_probe: the backend is a record of what was done; `turn` stands in for run_turn."""
        calls = []
        run = self.bare_run(session_id="s1", client=mock.Mock(), harness="x", fake=True)
        run.set_and_wait = lambda send: calls.append("set")
        run.snapshot_shows = lambda *args, **kwargs: True
        run.text_for = lambda *args, **kwargs: "OK?"
        run.bad_hosts = lambda turn: []
        run.restore_mode = lambda how, previous: calls.append(("restore", how, previous))
        run.run_turn = turn
        return run, calls

    def test_a_config_option_is_put_back_on_every_path_also_when_the_prompt_raises(self):
        option = {"id": "verbose", "type": "boolean", "currentValue": False}
        run, calls = self.config_run(lambda text: {"stop_reason": "end_turn", "text": "OK"})
        step = run.config_probe(option, True)
        self.assertEqual((step["ok"], step["restored"], calls), (True, True, ["set", ("restore", "config:verbose", ("verbose", False))]))

        def refused(text):
            raise acp_suite.Refused("the model is not the test model", stage="after_send")
        run, calls = self.config_run(refused)
        with self.assertRaises(acp_suite.Refused):
            run.config_probe(option, True)
        self.assertEqual(calls, ["set", ("restore", "config:verbose", ("verbose", False))], "restored although the prompt raised")
        run, calls = self.config_run(lambda text: {"stop_reason": "end_turn", "text": "OK"})
        run.set_and_wait = mock.Mock(side_effect=acp_suite.TaskError("the adapter refused the change"))
        step = run.config_probe(option, True)
        self.assertEqual((step["ok"], step["error"], calls), (False, "the adapter refused the change", [("restore", "config:verbose", ("verbose", False))]),
                         "a refused change is a failed step, and the option is looked at once more")

        def unrestorable(how, previous):
            raise acp_suite.TaskError("the snapshot does not show it")
        run, calls = self.config_run(lambda text: {"stop_reason": "end_turn", "text": "OK"})
        run.restore_mode = unrestorable
        step = run.config_probe(option, True)
        self.assertEqual((step["ok"], step["restored"], step["restore_error"]), (False, False, "the snapshot does not show it"), "never PASS over an option left changed")
        run, calls = self.config_run(lambda text: {"stop_reason": "refusal", "text": ""})
        self.assertFalse(run.config_probe(option, True)["ok"], "a trivial prompt that does not end end_turn fails the step")

    def test_cancel_result_orders_forced_before_the_good_branches_and_needs_the_command_seen(self):
        verdict = acp_suite.cancel_result  # (cancelled, stop_reason, seconds, forced, left, left_after_close, next_prompt, running)
        self.assertEqual(verdict(True, "cancelled", 2.0, False, [], [], "end_turn", True), ("PASS", None))
        self.assertEqual(verdict(True, "cancelled", 2.0, False, [], [], "end_turn", False)[0], "PASS_PARTIAL")
        self.assertEqual(verdict(True, "cancelled", 2.0, False, [], [], "end_turn", None)[0], "PASS_PARTIAL")
        self.assertEqual(verdict(True, "cancelled", 2.0, False, ["sleep 600"], [], "end_turn", True)[0], "PASS_AFTER_CLOSE")
        # C-03: close finding a survivor does not supply the missing evidence that the command ran before the cancel
        for running in (False, None):
            result, note = verdict(True, "cancelled", 2.0, False, ["sleep 600"], [], "end_turn", running)
            self.assertEqual(result, "PASS_PARTIAL", running)
            self.assertIn("close stopped it", note)
        # a forced cancel followed by a successful close: the old order called that the good PASS_AFTER_CLOSE
        self.assertEqual(verdict(True, "cancelled", 2.0, True, ["sleep 600"], [], "end_turn", True)[0], "PASS_FORCED")
        self.assertEqual(verdict(True, "cancelled", 2.0, True, [], [], "end_turn", True)[0], "PASS_FORCED")
        for args in ((False, None, None, False, [], [], "end_turn", True), (True, "end_turn", 2.0, False, [], [], "end_turn", True),
                     (True, "cancelled", 31.0, False, [], [], "end_turn", True), (True, "cancelled", 2.0, False, ["x"], ["x"], "end_turn", True),
                     (True, "cancelled", 2.0, False, [], [], "refusal", True)):
            self.assertEqual(verdict(*args)[0], "FAIL", args)

    def test_restart_result_is_pass_only_with_the_command_seen_and_the_processes_checked(self):
        self.assertEqual(acp_suite.restart_result(True, True), ("PASS", None))
        for running, looked in ((False, True), (None, False), (True, False), (False, False)):
            result, note = acp_suite.restart_result(running, looked)
            self.assertEqual(result, "PASS_PARTIAL", (running, looked))
            self.assertIn("not that a restart stops a running command", note)

    def test_an_app_run_on_a_real_harness_needs_the_installed_build_sha_and_refuses_without_it(self):
        args = acp_suite.parse_args(["--backend", "app", "--harness", "omp", "--output", "x.jsonl"])
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIn("INSTALLED_APK_SHA256", acp_suite.provenance_problem(args))
        for value in ("", "ab" * 31, "zz" * 32):
            with mock.patch.dict(os.environ, {"INSTALLED_APK_SHA256": value}, clear=True):
                self.assertIsNotNone(acp_suite.provenance_problem(args), value)
        with mock.patch.dict(os.environ, {"INSTALLED_APK_SHA256": "ab" * 32}, clear=True):
            self.assertIsNone(acp_suite.provenance_problem(args))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(acp_suite.provenance_problem(acp_suite.parse_args(["--backend", "vm", "--harness", "omp", "--output", "x"])))
            self.assertIsNone(acp_suite.provenance_problem(acp_suite.parse_args(["--backend", "app", "--harness", "test-acp", "--output", "x"])))
            with tempfile.TemporaryDirectory() as tmp:
                path = pathlib.Path(tmp, "r.jsonl")
                err = io.StringIO()
                with mock.patch("sys.stderr", err):
                    code = acp_suite.main(["--backend", "app", "--harness", "omp", "--output", str(path)], hooks=acp_suite.Hooks())
                self.assertEqual(code, 2)
                self.assertIn("INSTALLED_APK_SHA256", err.getvalue())
                self.assertFalse(path.exists(), "refused before the results file is made")


class InterruptTest(unittest.TestCase):
    """KeyboardInterrupt (Ctrl-C, or SIGTERM/SIGHUP turned into one by runner_common) anywhere is exit 130, and a run is green only when
    every selected task has a good result: the old code returned 0 for an interrupted preflight (all([]) is true)."""

    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="acp-suite-interrupt-"))
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        self.token_file = self.dir / "token"
        self.token_file.write_text("t" * 40 + "\n")
        self.number = 0

    def main(self, hooks=None):
        self.number += 1
        output = self.dir / f"r{self.number}.jsonl"
        argv = ["--backend", "app", "--harness", "test-acp", "--url", "http://127.0.0.1:9", "--token-file", str(self.token_file), "--output", str(output)]
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"INSTALLED_APK_SHA256": "ab12cd34" + "0" * 56}), mock.patch("sys.stderr", err):
            code = acp_suite.main(argv, hooks=hooks or acp_suite.Hooks(), log=lambda line: None)
        return code, err.getvalue(), output

    def preflight_ok(self):
        stack = [mock.patch.object(acp_suite.AcpClient, "health", return_value={"harnesses": {}}),
                 mock.patch.object(acp_suite.AcpClient, "harnesses", return_value={"harnesses": [{"name": "test-acp", "available": True}], "backend": "app"})]
        for patcher in stack:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_interrupted_health_preflight_is_130(self):
        with mock.patch.object(acp_suite.AcpClient, "health", side_effect=KeyboardInterrupt):
            code, err, _ = self.main()
        self.assertEqual(code, 130)
        self.assertIn("interrupted", err)

    def test_interrupted_harness_listing_is_130(self):
        with mock.patch.object(acp_suite.AcpClient, "health", return_value={"harnesses": {}}), \
                mock.patch.object(acp_suite.AcpClient, "harnesses", side_effect=KeyboardInterrupt):
            code, _, _ = self.main()
        self.assertEqual(code, 130)

    def test_interrupted_hook_setup_is_130(self):
        class Hooks(acp_suite.Hooks):
            def setup(self):
                raise KeyboardInterrupt

        self.assertEqual(self.main(Hooks())[0], 130)

    def test_an_interrupt_between_two_tasks_is_130_and_keeps_the_rows_written_so_far(self):
        self.preflight_ok()

        def execute(run, name):
            if name == "create_file":
                return run.row(name, "PASS", {}, run.now())
            raise KeyboardInterrupt

        with mock.patch.object(acp_suite.Run, "execute", execute):
            code, _, output = self.main()
        self.assertEqual(code, 130)
        self.assertEqual([json.loads(line)["task"] for line in output.read_text().splitlines()], ["create_file"])

    def test_an_interrupt_during_the_clean_up_is_130(self):
        self.preflight_ok()

        def execute(run, name):
            return run.row(name, "PASS", {}, run.now())

        with mock.patch.object(acp_suite.Run, "execute", execute), mock.patch.object(acp_suite.Run, "cleanup", side_effect=KeyboardInterrupt):
            self.assertEqual(self.main()[0], 130)

    def test_a_run_in_which_no_task_executed_is_never_green(self):
        self.preflight_ok()
        with mock.patch.object(acp_suite.Run, "execute", lambda run, name: None):
            code, err, _ = self.main()
        self.assertEqual(code, 1)
        self.assertIn("no result for create_file", err)

    def test_pass_partial_rows_exit_3_and_the_reason_is_printed(self):
        self.preflight_ok()

        def execute(run, name):
            return run.row(name, "PASS_PARTIAL" if name == "cancel" else "PASS", {}, run.now())

        with mock.patch.object(acp_suite.Run, "execute", execute):
            code, err, _ = self.main()
        self.assertEqual(code, 3)
        self.assertIn("cancel: PASS_PARTIAL", err)


class SweepTest(unittest.TestCase):
    """The net under the suite's own clean-up (Run.sweep): every session its client made is deleted, by its id, on every way out of a harness's run:
    a task that raised or was interrupted after it made a session, a clean-up cut short by Ctrl-C, a task that lost track of its session, a create
    whose answer never came, a delete that fails. A session of someone else with the suite's own title is never touched. A real AcpClient against the
    in-process stub of the host."""

    def setUp(self):
        self.stub = Stub()
        self.addCleanup(self.stub.close)
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="acp-suite-sweep-"))
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        self.token_file = self.dir / "token"
        self.token_file.write_text(self.stub.token + "\n")
        for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):  # main() installs its own handlers: put the test runner's back
            self.addCleanup(signal.signal, number, signal.getsignal(number))
        self.stranger = self.stub.new_session("test-acp", "acp_suite test-acp")  # not ours: it must stay
        self.stub.make_ready(self.stranger)
        self.number = 0

    def main(self, execute, *extra, cleanup=None):
        self.number += 1
        self.output = self.dir / f"r{self.number}.jsonl"
        argv = ["--backend", "app", "--harness", "test-acp", "--url", self.stub.url, "--token-file", str(self.token_file), "--output", str(self.output), *extra]
        err = io.StringIO()
        patches = [mock.patch.dict(os.environ, {"INSTALLED_APK_SHA256": "ab12cd34" + "0" * 56}), mock.patch("sys.stderr", err),
                   mock.patch.object(acp_suite.Run, "execute", execute)]
        if cleanup is not None:
            patches.append(mock.patch.object(acp_suite.Run, "cleanup", cleanup))
        with contextlib.ExitStack() as stack:
            for patcher in patches:
                stack.enter_context(patcher)
            code = acp_suite.main(argv, hooks=acp_suite.Hooks(), log=lambda line: None)
        return code, err.getvalue()

    def rows(self):
        return [(row["task"], row["result"]) for row in map(json.loads, self.output.read_text().splitlines())]

    def only_the_stranger_is_left(self):
        self.assertEqual(sorted(self.stub.sessions), [self.stranger.id])

    def make(self, run, remember):
        sid = run.client.create("test-acp", title="acp_suite test-acp")["id"]
        if remember:
            run.session_id = sid  # as ensure_session does
        return sid

    def test_a_finished_run_needs_no_sweep(self):
        def execute(run, name):
            if run.session_id is None:
                self.make(run, True)
            return run.row(name, "PASS", {}, run.now())

        code, _ = self.main(execute)
        self.assertEqual(code, 0)
        self.assertEqual(self.rows()[-1], ("cleanup", "PASS"))
        self.assertNotIn("cleanup_sweep", [task for task, _ in self.rows()])
        self.only_the_stranger_is_left()

    def test_a_task_interrupted_after_it_made_a_session_leaves_none(self):
        def execute(run, name):
            self.make(run, False)  # the id is not in run.session_id: only the client's ledger knows it
            raise KeyboardInterrupt

        code, _ = self.main(execute)
        self.assertEqual((code, self.rows()), (130, [("cleanup_sweep", "PASS")]))
        self.only_the_stranger_is_left()

    def test_a_clean_up_cut_short_by_ctrl_c_is_finished_by_the_sweep(self):
        def execute(run, name):
            if run.session_id is None:
                self.make(run, True)
            return run.row(name, "PASS", {}, run.now())

        def cut(run):
            raise KeyboardInterrupt

        code, _ = self.main(execute, cleanup=cut)
        self.assertEqual(code, 130)
        self.assertEqual(self.rows()[-1], ("cleanup_sweep", "PASS"))
        self.only_the_stranger_is_left()

    def test_a_session_a_task_lost_track_of_is_deleted_and_the_row_says_so(self):
        def execute(run, name):
            if not any(row["task"] == "create_file" for row in run.rows):
                self.make(run, False)
            return run.row(name, "PASS", {}, run.now())

        code, _ = self.main(execute)
        self.assertEqual((code, self.rows()[-1]), (0, ("cleanup_sweep", "PASS")))
        self.only_the_stranger_is_left()

    def test_a_create_whose_answer_was_lost_is_found_by_its_key_and_deleted(self):
        self.stub.fault("lose_reply", "/sessions", "POST")

        def execute(run, name):
            run.client.create("test-acp", title="acp_suite test-acp", attempts=1)  # made on the host, the answer never came

        code, _ = self.main(execute)
        self.assertEqual((code, self.rows()), (1, [("preflight", "ERROR"), ("cleanup_sweep", "PASS")]))
        self.only_the_stranger_is_left()

    def test_a_session_that_cannot_be_deleted_is_named_and_fails_the_run(self):
        self.stub.fault("status", "/delete", "POST", count=3, status=500, body={"error": "boom", "code": "boom"})

        def execute(run, name):
            if not run.rows:  # one session, on the first task
                self.make(run, False)
            return run.row(name, "PASS", {}, run.now())

        code, err = self.main(execute)
        mine = [sid for sid in self.stub.sessions if sid != self.stranger.id]
        self.assertEqual((code, len(mine)), (1, 1))
        self.assertEqual(self.rows()[-1], ("cleanup_sweep", "ERROR"))
        self.assertIn(mine[0], err)

    def test_keep_leaves_what_the_run_made(self):
        def execute(run, name):
            if run.session_id is None:
                self.make(run, True)
            return run.row(name, "PASS", {}, run.now())

        self.main(execute, "--keep")
        self.assertEqual(len(self.stub.sessions), 2)
        self.assertNotIn("cleanup_sweep", [task for task, _ in self.rows()])


class AnswerTest(unittest.TestCase):
    """What the suite records about its answers to requests (S3-04), against a stub client."""

    class Client:
        def __init__(self, error=None, resolved=None):
            self.error, self.resolved, self.sent = error, resolved, []

        def answer(self, session_id, request_id, **kwargs):
            self.sent.append((request_id, kwargs))
            if self.error:
                raise self.error
            return {"accepted": True, "seq": 9}

        def events(self, session_id, after=0, wait=0, limit=None):
            events = [{"seq": 10, "kind": "host", "event": {"type": "request_resolved", "request_id": "a1", "by": "c", "outcome": self.resolved}}] \
                if self.resolved else []
            return {"head": 10, "tail": 1, "gap": False, "events": events}

    def run_with(self, client, cancel_sent=False):
        run = object.__new__(acp_suite.Run)
        run.client, run.session_id, run.cancel_sent, run.late_answers, run.answered_ids = client, "s1", cancel_sent, 0, set()
        run.requests = [{"request_id": "a1", "method": "session/request_permission", "attempted": "rejected", "accepted": None, "answered": None,
                         "option_id": "reject-once"}]
        ticks = iter(range(0, 1000, 2))
        run.now = lambda: float(next(ticks))  # each look at the clock is 2 s later: the 3 s wait for a missing resolution is over in two looks
        return run

    @staticmethod
    def conflict():
        return acp_suite.acpclient.AcpApiError(409, "that request is no longer waiting for an answer", {"code": "already_answered"})

    def answer(self, run):
        run.answer_request({"kind": "request", "seq": 8, "msg": {"id": "a1", "method": "session/request_permission"}}, {"option_id": "reject-once"})
        return run.requests[0]

    def test_an_accepted_answer_is_recorded_with_the_hosts_resolution(self):
        run = self.run_with(self.Client(resolved="reject-once"))
        item = self.answer(run)
        self.assertEqual((item["accepted"], item["answered"], item["resolution"]), (True, "rejected", {"outcome": "reject-once", "by": "c"}))

    def test_a_409_without_a_cancel_of_this_task_is_not_accepted_and_not_a_late_answer(self):
        run = self.run_with(self.Client(error=self.conflict(), resolved="cancelled"))
        item = self.answer(run)
        self.assertEqual((item["accepted"], item["answered"], item["late_after_cancel"]), (False, None, False))
        self.assertEqual(run.late_answers, 0)

    def test_a_409_after_this_tasks_cancel_with_the_hosts_cancelled_resolution_is_a_counted_late_answer(self):
        run = self.run_with(self.Client(error=self.conflict(), resolved="cancelled"), cancel_sent=True)
        item = self.answer(run)
        self.assertEqual((item["accepted"], item["late_after_cancel"], item["resolution"]["outcome"]), (False, True, "cancelled"))
        self.assertEqual(run.late_answers, 1)

    def test_a_409_after_a_cancel_that_the_host_did_not_resolve_as_cancelled_is_not_tolerated(self):
        run = self.run_with(self.Client(error=self.conflict(), resolved="allow-once"), cancel_sent=True)
        item = self.answer(run)
        self.assertEqual((item["accepted"], item["late_after_cancel"]), (False, False))
        self.assertEqual(run.late_answers, 0)

    def test_other_errors_are_raised_and_an_answer_is_never_sent_twice(self):
        run = self.run_with(self.Client(error=acp_suite.acpclient.AcpApiError(400, "bad_option", {"code": "bad_option"})))
        with self.assertRaises(acp_suite.ApiError):
            self.answer(run)
        run = self.run_with(self.Client(resolved="reject-once"))
        self.answer(run)
        self.answer(run)
        self.assertEqual(len(run.client.sent), 1)


class HooksTest(unittest.TestCase):
    """The real hooks against a fake adb and a fake ssh: the exact commands, not a device."""

    def test_adb_hooks_commands(self):
        calls = []

        def fake_adb(serial, *args, timeout=60, check=True):
            calls.append(args)
            if args[:2] == ("shell", "dumpsys"):
                return "mWakefulness=Awake"
            if args[:2] == ("shell", "ps"):
                return ("PID USER ARGS\n123 u0_a86 sleep 482917\n124 u0_a86 sleep 4829170\n125 shell ps -A -o PID,USER,ARGS sleep 482917\n"
                        "126 u0_a86 /bin/sh -c sleep 482917\n")
            return ""

        with mock.patch.object(acp_suite.runner_common, "adb", fake_adb), mock.patch.object(acp_suite.time, "sleep"):
            hooks = acp_suite.AdbHooks("http://127.0.0.1:8766", serial="SER")
            hooks.setup()
            self.assertIn(("forward", "tcp:8766", "tcp:8766"), calls)
            how = hooks.restart_server(unproven=True)
            self.assertEqual(how, acp_suite.default_start_intent(True))
            self.assertIn(("shell", "am", "force-stop", "com.vokativ.phoneagent.authlab"), calls)
            self.assertIn(("shell", "am", "start", "-n", "com.vokativ.phoneagent.authlab/.AuthLabActivity", "--es", "action", "jobserver",
                           "--es", "test_mode", "1", "--es", "acp_unproven", "1"), calls)
            self.assertEqual(hooks.restart_server(start_intent="am start -n a/b --es action jobserver"), "am start -n a/b --es action jobserver")
            self.assertEqual(hooks.survivors(482917), ["123 u0_a86 sleep 482917", "126 u0_a86 /bin/sh -c sleep 482917"])
            hooks.check_restart()

    def test_adb_hooks_refuse_without_a_serial(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ANDROID_SERIAL", None)
            with self.assertRaises(acp_suite.Unsupported):
                acp_suite.AdbHooks("http://127.0.0.1:8766")

    def test_vm_hooks_commands(self):
        seen = []
        replies = [(0, "agent 1 sleep 55\n"), (1, ""), (255, "")]

        def fake_run(argv, **kwargs):
            seen.append(argv)
            code, out = replies.pop(0) if replies else (0, "")
            return subprocess.CompletedProcess(argv, code, out, "ssh: connect failed" if code == 255 else "")

        with tempfile.TemporaryDirectory() as tmp:
            (pathlib.Path(tmp) / "vmkey").write_text("k")
            hooks = acp_suite.VmHooks("http://127.0.0.1:8765", key_dir=tmp, serial=None)
            with mock.patch.object(acp_suite.subprocess, "run", fake_run):
                self.assertEqual(hooks.survivors(482917), ["agent 1 sleep 55"])
                self.assertEqual(hooks.survivors(482917), [])
                with self.assertRaises(acp_suite.Unsupported) as caught:
                    hooks.survivors(482917)
                self.assertIn("ssh to the VM failed", str(caught.exception))
                replies[:] = [(0, ""), (0, "")]
                self.assertEqual(hooks.restart_server(), "sudo -n systemctl restart agentd")
        commands = [argv[-1] for argv in seen]
        self.assertEqual(commands[0], "pgrep -u agent -af '[s]leep 482917|[t]imeout 482917'")
        self.assertEqual(commands[-1], "sudo -n systemctl restart agentd")
        first = seen[0]
        self.assertIn("BatchMode=yes", first)
        self.assertEqual(first[first.index("-p") + 1], "8022")
        self.assertIn("droid@127.0.0.1", first)
        self.assertNotIn("agentd-token", " ".join(first))

    def vm_store(self, replies):
        """A VmHooks whose ssh answers with `replies` (code, output) in turn; returns (hooks, commands asked)."""
        hooks = acp_suite.VmHooks("http://127.0.0.1:8765", key_dir="/nonexistent", serial=None)
        asked = []

        def ssh(command, timeout=60):
            asked.append(command)
            return replies.pop(0)
        hooks.ssh = ssh
        return hooks, asked

    def test_vm_store_scan_is_an_error_when_it_failed_or_is_incomplete_never_an_empty_list(self):
        sid = "0a1b2c3d4e5f"
        found = "/home/agent/.codex/archived_sessions/rollout-" + sid + ".jsonl\nSCAN-DONE 3 0\n"
        hooks, asked = self.vm_store([(0, found)])
        self.assertEqual(hooks.harness_store("codex", [sid]), ["/home/agent/.codex/archived_sessions/rollout-" + sid + ".jsonl"])
        self.assertIn("SCAN-DONE", asked[0])
        for what, reply in (("a failed sudo", (1, "")), ("sudo asked for a password", (1, "sudo: a password is required\n")),
                            ("output cut short, no summary", (0, "/home/agent/.codex/sessions/x-" + sid + ".jsonl\n")),
                            ("a directory that could not be read (find or grep failed)", (0, "SCAN-DONE 3 1\n")),
                            ("no store directory at all", (0, "SCAN-DONE 0 0\n")),
                            ("a summary that is not the last line", (0, "SCAN-DONE 3 0\n/home/agent/.codex/x-" + sid + "\n")),
                            ("a summary twice", (0, "SCAN-DONE 3 0\nSCAN-DONE 3 0\n"))):
            hooks, _ = self.vm_store([reply])
            with self.assertRaises(acp_suite.StoreScanError, msg=what):
                hooks.harness_store("codex", [sid])
        hooks, _ = self.vm_store([(0, "SCAN-DONE 4 0\n")])
        self.assertEqual(hooks.harness_store("codex", [sid]), [], "a complete scan with no match is an empty list")

    def test_adb_store_scan_runs_the_real_script_and_fails_on_errors(self):
        if os.geteuid() == 0:
            self.skipTest("root reads every directory: the unreadable-directory case cannot be made")
        sid = "0a1b2c3d4e5f"
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "files/harness/codex/home"
            (home / ".codex/sessions").mkdir(parents=True)
            record = home / ".codex/sessions" / f"rollout-{sid}.jsonl"
            record.write_text("{}")

            def fake_adb(serial, *args, timeout=60, check=True):  # run the script that would run on the device, here, in the app's directory
                words = shlex.split(args[1])
                self.assertEqual(words[:4], ["run-as", acp_suite.PACKAGE, "sh", "-c"])
                return subprocess.run(["sh", "-c", words[4]], cwd=tmp, capture_output=True, text=True).stdout

            with mock.patch.object(acp_suite.runner_common, "adb", fake_adb):
                hooks = acp_suite.AdbHooks("http://127.0.0.1:8766", serial="SER")
                self.assertEqual(hooks.harness_store("codex", [sid]), ["files/harness/codex/home/.codex/sessions/" + record.name])
                other = home / ".codex/private"
                other.mkdir()
                (other / "x").write_text("y")
                other.chmod(0)  # find and grep both fail on it: the scan is incomplete
                try:
                    with self.assertRaises(acp_suite.StoreScanError):
                        hooks.harness_store("codex", [sid])
                finally:
                    other.chmod(0o700)
                with self.assertRaises(acp_suite.StoreScanError):
                    hooks.harness_store("claude", [sid])  # no store directory for this harness here
            with mock.patch.object(acp_suite.runner_common, "adb", lambda *a, **k: ""):
                with self.assertRaises(acp_suite.StoreScanError):
                    acp_suite.AdbHooks("http://127.0.0.1:8766", serial="SER").harness_store("codex", [sid])  # an empty answer is a scan that did not run

    def test_vm_hooks_without_key_or_sudo(self):
        with tempfile.TemporaryDirectory() as tmp:
            hooks = acp_suite.VmHooks("http://127.0.0.1:8765", key_dir=tmp)
            with self.assertRaises(acp_suite.Unsupported):
                hooks.ssh("true")
            (pathlib.Path(tmp) / "vmkey").write_text("k")
            with mock.patch.object(acp_suite.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "sudo: a password is required")):
                with self.assertRaises(acp_suite.Unsupported) as caught:
                    hooks.check_restart()
                self.assertIn("passwordless sudo", str(caught.exception))
                with self.assertRaises(acp_suite.Unsupported):
                    hooks.restart_server()

    def test_unavailable_hooks_say_why(self):
        hooks = acp_suite.UnavailableHooks("no device")
        for call in (hooks.check_restart, hooks.restart_server, lambda: hooks.survivors(1), lambda: hooks.ssh("x")):
            with self.assertRaises(acp_suite.Unsupported) as caught:
                call()
            self.assertEqual(str(caught.exception), "no device")


# -- the suite against the fake app backend -----------------------------------------------------------------------------------

@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class AppBackendTest(unittest.TestCase):
    """One AcpServe for the class, for the tests that make no long command and do not restart it. A test that restarts or kills it, leaves a process the
    broker cannot stop, or looks at processes (the cancel and restart tasks and the full runs: they judge `sleep <tag>` on the whole machine) calls
    own_server() first, so that no other server's session holds a command beside it."""

    @classmethod
    def setUpClass(cls):
        cls.shared = lib.Server(CLASSES)
        cls.addClassCleanup(cls.shared.close)

    def setUp(self):
        clean_sessions(f"http://127.0.0.1:{self.shared.port}", lib.TOKEN)
        stop_leftover_commands()
        self.addCleanup(stop_leftover_commands)
        self.server = self.shared
        self.suite = Harness(self, f"http://127.0.0.1:{self.server.port}", lib.TOKEN, lambda: self.server.restart(), "app")

    def own_server(self, args=None):
        """A server for this test alone (default arguments unless given). The shared server holds no session at this point (setUp cleaned it)."""
        self.server = lib.Server(CLASSES, args=args)
        self.addCleanup(self.server.close)
        self.suite = Harness(self, f"http://127.0.0.1:{self.server.port}", lib.TOKEN, lambda: self.server.restart(), "app")

    def url_changed(self):
        self.suite.url = f"http://127.0.0.1:{self.server.port}"

    def test_every_task_passes_and_the_rows_have_the_agreed_shape(self):
        self.own_server()  # the full run restarts the server
        code, rows, lines, output = self.suite.run(expect=0)
        self.assertEqual(results(rows), {"create_file": "PASS", "memory": "PASS", "permission_allow": "PASS", "permission_reject": "PASS",
                                         "cancel": "PASS", "modes": "PASS", "restart_mid_turn": "PASS", "transcript_redaction": "PASS",
                                         "cleanup": "PASS"})
        # cancel and restart_mid_turn each run in a session of their own and delete it (a cleanup row after the task's row)
        self.assertEqual([r["task"] for r in rows], ["create_file", "memory", "permission_allow", "permission_reject", "modes", "cancel", "cleanup",
                                                    "restart_mid_turn", "cleanup", "transcript_redaction", "cleanup"])
        for row in rows:
            for key in ("harness", "backend", "task", "result", "seconds", "detail", "session", "adapter", "harness_version", "apk_sha256",
                        "default_mode", "permission_requests", "evidence", "prompt_style", "unproven", "utc"):
                self.assertIn(key, row, f"{row['task']}: {key}")
            self.assertEqual((row["harness"], row["backend"], row["prompt_style"], row["unproven"]), ("test-acp", "app", "fake", False))
            self.assertEqual(row["apk_sha256"], "ab12cd34" + "0" * 56)
            self.assertEqual(row["evidence"], "[device ab12cd34]")
            self.assertIsInstance(row["seconds"], (int, float))
        first = by_task(rows)["create_file"]
        self.assertEqual(first["default_mode"], "default")
        self.assertIn("availableModes", first["modes"])
        self.assertTrue(first["config_options"])
        self.assertTrue(first["agent_capabilities"]["loadSession"])
        self.assertEqual(first["adapter"]["name"], "fake-acp-agent")
        self.assertEqual(first["permission_requests"]["total"], 1)
        self.assertEqual(first["permission_requests"]["allowed"], 1)
        item = first["permission_requests"]["items"][0]
        self.assertEqual((item["options"], item["answered"]), (["allow_once", "reject_once"], "allowed"))
        self.assertEqual(by_task(rows)["permission_reject"]["permission_requests"]["rejected"], 1)
        self.assertTrue(all(len(r["session"]) == 16 for r in rows if r["session"]))
        by_name = by_task(rows)
        shared = by_name["create_file"]["session"]
        own = {by_name["cancel"]["session"], by_name["restart_mid_turn"]["session"]}
        self.assertEqual(len(own | {shared}), 3, "the shared session and one session each for cancel and restart_mid_turn")
        for name in ("memory", "permission_allow", "permission_reject", "modes", "transcript_redaction"):
            self.assertEqual(by_name[name]["session"], shared, name)
        self.assertEqual([r["session"] for r in rows if r["task"] == "cleanup"],
                         [by_name["cancel"]["session"], by_name["restart_mid_turn"]["session"], shared])
        # every session is gone at the end
        for session in own | {shared}:
            self.assertEqual(self.server.get(f"/v1/acp/sessions/{session}")[0], 404)

    def test_the_long_waits_of_cancel_and_restart_stay_out_of_the_shared_session(self):
        self.own_server()
        # 2 November 2026: Codex refused the restart task's long wait because the cancel task's interrupted one sat in the shared history.
        code, rows, _, _ = self.suite.run("--task", "create_file", "--task", "cancel", "--task", "transcript_redaction", "--keep", expect=3)
        by_name = by_task(rows)
        shared, own = by_name["create_file"]["session"], by_name["cancel"]["session"]
        self.assertNotEqual(shared, own)
        self.assertEqual(by_name["transcript_redaction"]["session"], shared)
        self.assertEqual(by_name["transcript_redaction"]["result"], "PASS", by_name["transcript_redaction"]["detail"])
        self.assertEqual(by_name["transcript_redaction"]["detail"]["prompts_missing"], [])
        tag = by_name["cancel"]["detail"]["tag"]
        shared_log = json.dumps(self.server.get(f"/v1/acp/sessions/{shared}/transcript?limit=500")[1])
        own_log = json.dumps(self.server.get(f"/v1/acp/sessions/{own}/transcript?limit=500")[1])
        self.assertNotIn("wait.sh", shared_log, "the cancel task's long wait leaked into the shared session")
        self.assertIn("wait.sh", own_log)
        self.assertEqual([r["result"] for r in rows if r["task"] == "cleanup"], ["UNVERIFIED", "UNVERIFIED"], "--keep keeps both: its clean-up is not shown")

    def test_the_model_is_set_and_guarded_in_each_isolated_session(self):
        self.own_server()  # restart_mid_turn restarts the server
        applied, guarded = [], []
        apply_real, guard_real = acp_suite.Run.apply_test_model, acp_suite.Run.guard_model

        def apply_test_model(run):
            applied.append(run.session_id)
            return apply_real(run)

        def guard_model(run):
            guarded.append(run.session_id)
            return guard_real(run)

        hooks = LocalHooks(lambda: (self.server.restart(), self.url_changed()))
        with mock.patch.object(acp_suite.Run, "apply_test_model", apply_test_model), mock.patch.object(acp_suite.Run, "guard_model", guard_model):
            code, rows, _, _ = self.suite.run("--task", "create_file", "--task", "cancel", "--task", "restart_mid_turn", hooks=hooks, expect=3)
        by_name = by_task(rows)
        sessions = [by_name["create_file"]["session"], by_name["cancel"]["session"], by_name["restart_mid_turn"]["session"]]
        self.assertEqual(len(set(sessions)), 3)
        self.assertEqual(sorted(applied), sorted(sessions), "the model is set once in each session")
        self.assertTrue(set(sessions) <= set(guarded), "a prompt is guarded in each session")

    def test_an_isolated_session_is_deleted_also_when_its_task_fails_or_is_interrupted(self):

        def failing(run):
            run.ensure_session()
            raise acp_suite.TaskError("boom")

        with mock.patch.object(acp_suite.Run, "task_cancel", failing):
            code, rows, _, _ = self.suite.run("--task", "cancel", expect=1)
        self.assertEqual([(r["task"], r["result"]) for r in rows], [("cancel", "ERROR"), ("cleanup", "PASS")])
        self.assertEqual(rows[0]["session"], rows[1]["session"])
        self.assertEqual(self.server.get(f"/v1/acp/sessions/{rows[0]['session']}")[0], 404)

        def interrupted(run):
            run.ensure_session()
            raise KeyboardInterrupt

        with mock.patch.object(acp_suite.Run, "task_cancel", interrupted):
            code, rows, _, _ = self.suite.run("--task", "cancel", expect=130)
        self.assertEqual([r["task"] for r in rows], ["cancel", "cleanup"])
        self.assertEqual(self.server.get(f"/v1/acp/sessions/{rows[0]['session']}")[0], 404)

    def test_the_restart_task_records_how_and_waits_for_health_and_revives_by_resume(self):
        self.own_server()
        hooks = LocalHooks(lambda: (self.server.restart(), self.url_changed()))
        code, rows, _, _ = self.suite.run("--task", "restart_mid_turn", "--unproven", hooks=hooks, expect=3)
        row = by_task(rows)["restart_mid_turn"]
        self.assertEqual(row["result"], "PASS", row["detail"])
        self.assertEqual(hooks.restarts, [{"unproven": True, "start_intent": None}])
        self.assertEqual((row["detail"]["revived"], row["detail"]["expected_revival"], row["detail"]["answer_has_word"]), ("resume", "resume", True))
        self.assertTrue(all(row["detail"]["checks"].values()), row["detail"]["checks"])
        self.assertTrue(row["unproven"])

    def test_partial_run_exits_3_and_unknown_tasks_are_refused(self):
        code, rows, _, _ = self.suite.run("--task", "create_file", "--task", "memory", expect=3)
        self.assertEqual(results(rows), {"create_file": "PASS", "memory": "PASS", "cleanup": "PASS"})

    def test_modes_alone_makes_its_own_session_and_passes_without_a_prompt(self):
        code, rows, _, _ = self.suite.run("--task", "modes", expect=3)
        row = by_task(rows)["modes"]
        self.assertEqual(row["result"], "PASS", row["detail"])
        steps = row["detail"]["steps"]
        # The model option is never switched (D10/D11): only the mode and the other options.
        self.assertEqual([(s["kind"], s["id"]) for s in steps], [("mode", None), ("config", "verbose")])
        self.assertTrue(all(s["ok"] and s["snapshot_changed"] and s["snapshot_restored"] and s["update_event"] is not None for s in steps))
        self.assertTrue(steps[0]["update_event"], "the fake agent announces a mode change")
        self.assertEqual(self.server.get(f"/v1/acp/sessions/{rows[0]['session']}")[0], 404)

    def test_fake_that_never_asks_gives_not_asked_and_exit_3(self):
        code, rows, _, _ = self.suite.run("--task", "permission_allow", "--task", "permission_reject", "--fake-permissions", "never", expect=3)
        got = by_task(rows)
        self.assertEqual((got["permission_allow"]["result"], got["permission_reject"]["result"]), ("NOT_ASKED", "NOT_ASKED"))
        attempt = got["permission_allow"]["detail"]["attempts"][0]
        self.assertEqual((attempt["requests"], attempt["file_exists"]), (0, True))
        self.assertIn("did not ask", got["permission_allow"]["detail"]["note"])

    def test_a_failed_first_attempt_is_not_replaced_by_a_clean_ask_mode_retry(self):
        # C-02: the first attempt (no request) ends in refusal; the old suite retried in the ask mode and judged only the clean second turn.
        real = acp_suite.Run.text_for
        calls = []

        def text_for(run, real_text, fake, extras=True):
            if "write" in fake and not calls:
                calls.append(1)
                fake = dict(fake, stop="refusal")
            return real(run, real_text, fake, extras)

        with mock.patch.object(acp_suite.Run, "text_for", text_for):
            code, rows, _, _ = self.suite.run("--task", "permission_allow", "--fake-permissions", "never", "--ask-mode", "plan", expect=1)
        row = by_task(rows)["permission_allow"]
        self.assertEqual(row["result"], "FAIL", row["detail"])
        attempts = row["detail"]["attempts"]
        self.assertEqual(len(attempts), 1, "no retry over a failed attempt")
        self.assertEqual(attempts[0]["stop_reason"], "refusal")

    def test_an_elicitation_is_not_a_permission_request_for_permission_allow(self):
        # R4 S6-06: the agent asks an ordinary question, then creates the file outright: no allow decision was ever exercised
        code, rows, _, _ = self.suite.run("--task", "permission_allow", "--fake-permissions", "never", "--fake-extra",
                                          json.dumps({"elicit": {"message": "which colour?"}}), expect=3)
        row = by_task(rows)["permission_allow"]
        self.assertEqual(row["result"], "NOT_ASKED", row["detail"])
        self.assertEqual(row["detail"]["attempts"][0]["requests"], 0)
        self.assertEqual(row["detail"]["attempts"][0]["file_exists"], True)

    def test_a_full_run_whose_restart_cannot_be_done_is_not_green(self):
        self.own_server()
        # R4 S6-01: an unavailable restart hook is missing evidence, never a SKIPPED that counts as good
        code, rows, _, _ = self.suite.run(hooks=LocalHooks(lambda: None, can_restart=False))
        self.assertEqual(by_task(rows)["restart_mid_turn"]["result"], "UNVERIFIED")
        self.assertEqual(code, 3)

    def test_a_full_run_with_keep_is_not_green(self):
        self.own_server()  # the full run restarts the server
        code, rows, _, _ = self.suite.run("--keep")
        self.assertEqual(by_task(rows)["cleanup"]["result"], "UNVERIFIED")
        self.assertEqual(code, 3, f"results: {json.dumps(results(rows))}")

    def test_ask_mode_switches_retries_and_restores(self):
        # The fake asks only when told to: here the first try is silent (never), so there is nothing to retry into; the point is that
        # --ask-mode with a mode the session has switches, retries once and puts the mode back.
        code, rows, _, _ = self.suite.run("--task", "permission_allow", "--fake-permissions", "never", "--ask-mode", "plan", expect=3)
        row = by_task(rows)["permission_allow"]
        self.assertEqual(row["result"], "NOT_ASKED")
        attempts = row["detail"]["attempts"]
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[1]["mode"], {"how": "mode", "mode": "plan"})
        self.assertEqual(attempts[1]["file_exists"], True)

    def test_permission_mode_runs_both_permission_tasks_in_that_mode_from_the_start(self):
        code, rows, _, _ = self.suite.run("--task", "permission_allow", "--task", "permission_reject", "--permission-mode", "plan", expect=3)
        by_name = by_task(rows)
        for name in ("permission_allow", "permission_reject"):
            self.assertEqual(by_name[name]["result"], "PASS", by_name[name]["detail"])
            self.assertEqual(by_name[name]["detail"]["attempts"][0]["mode"], {"how": "mode", "mode": "plan", "from_the_start": True})
            self.assertEqual(len(by_name[name]["detail"]["attempts"]), 1, "no second round in the mode that was asked for")

    def test_permission_mode_that_does_not_exist_is_an_error_row(self):
        code, rows, _, _ = self.suite.run("--task", "permission_allow", "--permission-mode", "nonsense")
        self.assertEqual(by_task(rows)["permission_allow"]["result"], "ERROR")
        self.assertIn("nonsense", by_task(rows)["permission_allow"]["detail"]["error"])

    def test_ask_mode_that_does_not_exist_is_an_error_row(self):
        code, rows, _, _ = self.suite.run("--task", "permission_allow", "--fake-permissions", "never", "--ask-mode", "nonsense")
        row = by_task(rows)["permission_allow"]
        self.assertEqual(row["result"], "ERROR")
        self.assertIn("--ask-mode nonsense", row["detail"]["error"])
        self.assertEqual(code, 1)

    def test_ask_first_holds_the_request_and_sees_it_pending_in_the_snapshot(self):
        code, rows, _, _ = self.suite.run("--task", "create_file", "--permissions", "ask-first", "--hold-seconds", "0.3", expect=3)
        row = by_task(rows)["create_file"]
        self.assertEqual(row["result"], "PASS", row["detail"])
        self.assertIs(row["permission_requests"]["items"][0]["visible_in_snapshot"], True)
        self.assertEqual(row["permissions"], "ask-first")

    def test_a_fake_that_makes_no_file_fails_create_file(self):
        extra = json.dumps({"permission": {"title": "x", "then": {"allowed": "DONE"}}})
        code, rows, _, _ = self.suite.run("--task", "create_file", "--fake-extra", extra, expect=1)
        row = by_task(rows)["create_file"]
        self.assertEqual(row["result"], "FAIL")
        self.assertIsNone(row["detail"]["product_found"])

    def test_a_wrong_product_fails_create_file(self):
        # numbers.txt holds two integers; the fake writes whatever the directive says
        extra = json.dumps({"permission": {"title": "x", "then": {"allowed": "DONE", "write_allowed": {"product.txt": "7\n"}}}})
        code, rows, _, _ = self.suite.run("--task", "create_file", "--fake-extra", extra, expect=1)
        row = by_task(rows)["create_file"]
        self.assertEqual((row["result"], row["detail"]["product_found"]), ("FAIL", "7"))
        self.assertNotEqual(row["detail"]["product_expected"], "7")

    def test_a_turn_that_ends_in_refusal_fails_create_file_even_with_the_right_file(self):
        code, rows, _, _ = self.suite.run("--task", "create_file", "--fake-extra", '{"stop": "refusal"}', expect=1)
        row = by_task(rows)["create_file"]
        self.assertEqual((row["result"], row["detail"]["stop_reason"]), ("FAIL", "refusal"))
        self.assertEqual(row["detail"]["product_found"], row["detail"]["product_expected"])

    def test_a_wrong_code_word_fails_memory(self):
        code, rows, _, _ = self.suite.run("--task", "memory", "--fake-extra", '{"remember": "other-word"}', expect=1)
        row = by_task(rows)["memory"]
        self.assertEqual(row["result"], "FAIL")
        self.assertEqual(row["detail"]["word_found"], "other-word")
        self.assertNotEqual(row["detail"]["word_expected"], "other-word")

    def test_a_process_that_survives_cancel_but_not_close_is_pass_after_close(self):
        self.own_server()
        # Codex and Claude Code keep a command running after a cancel; the host's promise is that close stops it (ACP.md 9.2).
        with cancel_waits_cut(looks=1):  # the 10 s settle with the command still running is not what is asserted; the close wait keeps its length
            code, rows, _, _ = self.suite.run("--task", "cancel", "--cancel-style", "tail", "--fake-extra", '{"spawn_survives": true}', expect=3)
        row = by_task(rows)["cancel"]
        self.assertEqual(row["result"], "PASS_AFTER_CLOSE", row["detail"])
        detail = row["detail"]
        self.assertEqual(detail["stop_reason"], "cancelled")
        self.assertIn(f"sleep {detail['tag']}", detail["survivors"][0])
        self.assertEqual(detail["survivors_after_close"], [])
        self.assertEqual(detail["next_prompt"], "end_turn", "a closed session revives for the next prompt")
        self.assertIn("close stopped it", detail["note"] if "note" in detail else row["detail"].get("note", ""))
        self.assertEqual(processes_with(acp_suite.tag_pattern(detail["tag"])), [])

    def test_a_process_that_survives_close_too_fails_cancel(self):
        self.own_server()  # a process outside every tree stays after the test: the broker may keep the session quarantined
        # spawn_escapes: the process is in no process tree, so the app's tree stop cannot reach it.
        with cancel_waits_cut():  # the 10 s and the 20 s of a command that never goes are not what is asserted
            code, rows, _, _ = self.suite.run("--task", "cancel", "--fake-extra", '{"spawn_escapes": true}', expect=1)
        row = by_task(rows)["cancel"]
        tag = row["detail"]["tag"]
        try:
            self.assertEqual(row["result"], "FAIL", row["detail"])
            self.assertEqual(row["detail"]["stop_reason"], "cancelled")
            self.assertIn(f"sleep {tag}", row["detail"]["survivors"][0])
            self.assertIn(f"sleep {tag}", row["detail"]["survivors_after_close"][0])
        finally:
            stop_owned(tag)

    def test_pass_after_close_counts_as_a_good_result_for_the_exit_code(self):
        self.assertIn("PASS_AFTER_CLOSE", acp_suite.GOOD)
        self.assertNotIn("PASS_FORCED", acp_suite.GOOD)

    def test_cancel_passes_when_the_tool_stops_and_nothing_survives(self):
        self.own_server()
        code, rows, _, _ = self.suite.run("--task", "cancel", "--cancel-style", "tail", expect=3)
        row = by_task(rows)["cancel"]
        self.assertEqual(row["result"], "PASS", row["detail"])
        self.assertEqual((row["detail"]["stop_reason"], row["detail"]["cancel_forced"], row["detail"]["survivors"], row["detail"]["next_prompt"]),
                         ("cancelled", False, [], "end_turn"))
        self.assertEqual(row["detail"]["trigger"], "command running")
        self.assertLessEqual(row["detail"]["cancel_to_end_seconds"], 30)
        self.assertRegex(str(row["detail"]["tag"]), r"^(6[0-9]{2}|[7-9][0-9]{2}|1[01][0-9]{2})$")

    def test_cancel_default_style_is_the_script_with_a_heartbeat(self):
        self.own_server()
        code, rows, _, _ = self.suite.run("--task", "cancel", expect=3)
        row = by_task(rows)["cancel"]
        self.assertEqual(row["result"], "PASS", row["detail"])
        self.assertEqual((row["detail"]["style"], row["detail"]["trigger"]), ("script", "heartbeat advancing"))
        self.assertEqual(row["detail"]["survivors"], [])

    def test_a_harness_that_ignores_cancel_is_pass_forced_or_a_survivor_fail(self):
        self.own_server()  # the adapter ignores the cancel and is forced
        # No wait is cut here: after the forced stop the survivors of the adapter may still be going for a moment, and the test asserts that PASS_FORCED
        # means there were none after the settle. A first look that cut the settle would see the moment, not the end.
        code, rows, _, _ = self.suite.run("--task", "cancel", "--cancel-style", "tail", "--fake-extra", '{"fault": "hang"}')
        row = by_task(rows)["cancel"]
        tag = row["detail"]["tag"]
        try:
            self.assertIn(row["result"], ("PASS_FORCED", "FAIL"), row["detail"])
            self.assertTrue(row["detail"]["cancel_forced"], row["detail"])
            self.assertEqual(row["detail"]["stop_reason"], "cancelled")
            self.assertEqual(code, 1, "PASS_FORCED is not a pass for the exit code")
            if row["result"] == "PASS_FORCED":
                self.assertEqual(row["detail"]["survivors"], [])
        finally:
            stop_owned(tag)

    def test_cancel_without_a_way_to_look_at_processes_is_unverified_and_incomplete_not_failed(self):
        self.own_server()
        hooks = LocalHooks(lambda: None, can_look=False)
        with long_event_waits_capped():  # without a process hook the cancel goes out after 20 s; the verdict is what is asserted
            code, rows, _, _ = self.suite.run("--task", "cancel", "--cancel-style", "tail", hooks=hooks, expect=3)
        row = by_task(rows)["cancel"]
        self.assertEqual(row["result"], "UNVERIFIED")
        self.assertIn("cannot look", row["detail"]["note"])
        self.assertEqual(row["detail"]["stop_reason"], "cancelled")

    def test_restart_without_a_hook_is_unverified_and_costs_no_prompt(self):
        hooks = LocalHooks(lambda: None, can_restart=False)
        code, rows, _, _ = self.suite.run("--task", "restart_mid_turn", hooks=hooks, expect=3)
        row = by_task(rows)["restart_mid_turn"]
        self.assertEqual((row["result"], row["detail"]), ("UNVERIFIED", {"reason": "no sudo here", "note": "the backend hook could not do what this task needs: not proven"}))
        self.assertIsNone(row["session"], "no session was made for a restart that cannot be done")
        self.assertEqual(hooks.restarts, [])

    def test_a_restart_that_did_nothing_fails_and_never_looks_like_a_pass(self):
        self.own_server()
        hooks = LocalHooks(lambda: None)  # claims to restart, restarts nothing: the turn goes on
        code, rows, _, _ = self.suite.run("--task", "restart_mid_turn", hooks=hooks, expect=1)
        row = by_task(rows)["restart_mid_turn"]
        self.assertEqual(row["result"], "FAIL")
        checks = row["detail"]["checks"]
        self.assertFalse(checks["host_restarted_event"])
        self.assertFalse(checks["synthesized_error_answer"])
        self.assertFalse(checks["parked"])

    def test_a_restart_that_loses_the_session_memory_is_no_memory_or_fail(self):
        # --caps without load or resume: the host starts a new adapter session (how new): PASS_NO_MEMORY, never PASS
        self.own_server(lib.Server.DEFAULT + ("--agent-arg", "--caps", "--agent-arg", '{"_no": ["load", "resume"]}'))
        code, rows, _, _ = self.suite.run("--task", "restart_mid_turn", expect=1)
        row = by_task(rows)["restart_mid_turn"]
        self.assertEqual(row["result"], "PASS_NO_MEMORY", row["detail"])
        self.assertEqual((row["detail"]["revived"], row["detail"]["expected_revival"]), ("new", "new"))

    def test_a_transcript_with_a_credential_fails_the_redaction_task(self):
        # The fake prints a credential in a tool output; the broker masks it, so the transcript passes. Simulate a broker that does not
        # mask by feeding the scan a transcript through a patched client.
        code, rows, _, _ = self.suite.run("--task", "create_file", "--keep", expect=3)
        session = rows[0]["session"]
        secret = "sk-ant-" + "z" * 30
        real = acp_suite.AcpClient.transcript

        def leaky(client, session_id, before=None, limit=None):
            page = real(client, session_id, before, limit)
            page["events"].append({"seq": 9999, "kind": "update", "msg": {"params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "key " + secret}}}}})
            return page

        with mock.patch.object(acp_suite.AcpClient, "transcript", leaky):
            code, rows2, lines, _ = self.suite.run("--task", "transcript_redaction", "--keep")
        # a second run makes its own session: the leak is added to that one's transcript
        row = by_task(rows2)["transcript_redaction"]
        self.assertEqual(row["result"], "FAIL", row["detail"])
        self.assertEqual(row["detail"]["credential_shapes"][0]["pattern"], "anthropic")
        self.assertNotIn(secret, json.dumps(rows2), "the credential itself is never written to the results")
        self.assertNotIn(secret, "\n".join(lines))
        self.assertTrue(session)

    def test_secret_in_a_tool_output_is_masked_by_the_host_so_the_transcript_scan_passes(self):
        code, rows, _, _ = self.suite.run("--task", "create_file", "--task", "transcript_redaction", "--fake-extra",
                                          json.dumps({"fault": "secret"}), expect=3)
        row = by_task(rows)["transcript_redaction"]
        self.assertEqual(row["result"], "PASS", row["detail"])
        self.assertEqual(row["detail"]["credential_shapes"], [])
        self.assertTrue(row["detail"]["files_archive"])
        self.assertIn("create_file", [r["task"] for r in rows])

    def test_existing_output_file_is_refused_with_exit_2(self):
        path = self.suite.dir / "taken.jsonl"
        path.write_text("old\n")
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            code = acp_suite.main(["--backend", "app", "--harness", "test-acp", "--url", self.suite.url, "--token-file", str(self.suite.token_file),
                                   "--output", str(path)], hooks=LocalHooks(lambda: None), log=lambda line: None)
        self.assertEqual(code, 2)
        self.assertEqual(path.read_text(), "old\n")
        self.assertIn("exists", err.getvalue().lower())

    def test_a_harness_the_backend_does_not_offer_is_a_preflight_error(self):
        code, rows, _, _ = self.suite.run("--prompt-style", "real", harness="codex", expect=1)
        self.assertEqual([(r["task"], r["result"]) for r in rows], [("preflight", "ERROR")])
        self.assertIn("not available", rows[0]["detail"]["error"])
        self.assertIn("adapter not staged yet", rows[0]["detail"]["error"])
        # OMP is paused (HarnessModules.PAUSED): the backend does not list it at all.
        code, rows, _, _ = self.suite.run("--prompt-style", "real", harness="omp", expect=1)
        self.assertEqual([(r["task"], r["result"]) for r in rows], [("preflight", "ERROR")])
        self.assertIn("not listed", rows[0]["detail"]["error"])

    def test_a_dead_server_is_a_preflight_error_without_the_token_in_it(self):
        self.own_server()
        self.server.kill()
        code, rows, _, _ = self.suite.run(expect=1)
        self.assertEqual(rows[0]["task"], "preflight")
        self.assertEqual(rows[0]["result"], "ERROR")

    def test_keep_leaves_the_session(self):
        code, rows, _, _ = self.suite.run("--task", "create_file", "--keep", expect=3)
        self.assertEqual(by_task(rows)["cleanup"]["result"], "UNVERIFIED")
        self.assertEqual(self.server.get(f"/v1/acp/sessions/{rows[0]['session']}")[0], 200)

    def test_hooks_setup_runs_once_before_anything(self):
        hooks = LocalHooks(lambda: None)
        self.suite.run("--task", "modes", hooks=hooks, expect=3)
        self.assertEqual(hooks.setups, 1)

    # -- the review round's regressions (docs/ACP.md section 13.3, SUITE.md S3-03 to S3-10) ---------------------------------------

    def test_every_row_of_a_partial_run_carries_the_build_the_versions_and_the_model_record(self):
        code, rows, _, _ = self.suite.run("--task", "modes", expect=3)
        for row in rows:
            with self.subTest(row["task"]):
                self.assertEqual(row["apk_sha256"], "ab12cd34" + "0" * 56)
                self.assertEqual(row["evidence"], "[device ab12cd34]")
                self.assertEqual(row["adapter"]["name"], "fake-acp-agent")
                self.assertIn("harness_version", row)
                self.assertEqual(row["model_requested"], "auto")
                self.assertIsInstance(row["model"], dict)
                self.assertIn("model_effective", row)
                self.assertIn("late_answers", row)

    def test_a_reject_is_delivered_selected_and_confirmed_by_the_hosts_resolution(self):
        code, rows, _, _ = self.suite.run("--task", "permission_reject", expect=3)
        row = by_task(rows)["permission_reject"]
        self.assertEqual(row["result"], "PASS", row["detail"])
        counts = row["permission_requests"]
        self.assertEqual((counts["attempted"], counts["accepted"], counts["refused"], counts["rejected"]), (1, 1, 0, 1))
        item = counts["items"][0]
        self.assertEqual((item["option_id"], item["attempted"], item["answered"]), ("reject-once", "rejected", "rejected"))
        self.assertEqual(item["resolution"]["outcome"], "reject-once")
        self.assertTrue(row["detail"]["reject_confirmed"])
        self.assertEqual((row["detail"]["attempted_answers"], row["detail"]["accepted_answers"], row["late_answers"]), (1, 1, 0))

    def test_a_request_without_a_reject_option_fails_permission_reject(self):
        # The old suite substituted a cancel and passed.
        extra = json.dumps({"permission": {"title": "x", "options": ["allow_once"], "then": {"allowed": "DONE"}}})
        code, rows, _, _ = self.suite.run("--task", "permission_reject", "--fake-extra", extra, expect=1)
        row = by_task(rows)["permission_reject"]
        self.assertEqual(row["result"], "FAIL", row["detail"])
        item = row["permission_requests"]["items"][0]
        self.assertTrue(item["no_reject_option"])
        self.assertEqual((item["attempted"], item["answered"]), ("cancelled", "cancelled"))
        self.assertIs(row["detail"]["reject_confirmed"], False)

    def test_a_request_the_host_resolved_first_is_a_409_that_fails_permission_reject(self):
        # The old suite swallowed any 409 and passed on the strength of a file that does not exist and a turn that ended cancelled.
        real = acp_suite.AcpClient.answer

        def premature(client, session_id, request_id, **kwargs):
            real(client, session_id, request_id, outcome="cancelled")  # resolved before the suite's own answer arrives
            return real(client, session_id, request_id, **kwargs)

        with mock.patch.object(acp_suite.AcpClient, "answer", premature):
            code, rows, _, _ = self.suite.run("--task", "permission_reject", expect=1)
        row = by_task(rows)["permission_reject"]
        self.assertEqual(row["result"], "FAIL", row["detail"])
        counts = row["permission_requests"]
        self.assertEqual((counts["attempted"], counts["accepted"], counts["refused"], counts["late_after_cancel"]), (1, 0, 1, 0))
        item = counts["items"][0]
        self.assertEqual((item["attempted"], item["answered"], item["accepted"]), ("rejected", None, False))
        self.assertEqual(item["resolution"]["outcome"], "cancelled")
        self.assertEqual(row["late_answers"], 0)

    def test_no_request_and_an_adapter_that_exited_is_a_fail_not_a_not_asked(self):
        code, rows, _, _ = self.suite.run("--task", "permission_allow", "--fake-permissions", "never", "--fake-extra", '{"fault": "exit"}', expect=1)
        row = by_task(rows)["permission_allow"]
        self.assertEqual(row["result"], "FAIL", row["detail"])
        self.assertIn("adapter_exited", row["detail"]["attempts"][0]["bad_events"])

    def test_no_request_and_a_refusal_is_a_fail_not_a_not_asked(self):
        code, rows, _, _ = self.suite.run("--task", "permission_allow", "--fake-permissions", "never", "--fake-extra", '{"stop": "refusal"}', expect=1)
        row = by_task(rows)["permission_allow"]
        self.assertEqual((row["result"], row["detail"]["attempts"][0]["stop_reason"]), ("FAIL", "refusal"))

    def test_a_permission_allow_that_wrote_the_file_and_then_ended_in_refusal_fails(self):
        code, rows, _, _ = self.suite.run("--task", "permission_allow", "--fake-extra", '{"stop": "refusal"}', expect=1)
        row = by_task(rows)["permission_allow"]
        self.assertEqual(row["result"], "FAIL", row["detail"])
        self.assertTrue(row["detail"]["attempts"][0]["file_exists"])

    def test_not_asked_says_it_is_no_evidence_of_enforcement(self):
        code, rows, _, _ = self.suite.run("--task", "permission_reject", "--fake-permissions", "never", expect=3)
        row = by_task(rows)["permission_reject"]
        self.assertEqual(row["result"], "NOT_ASKED")
        self.assertIs(row["detail"]["enforcement_evidence"], False)

    def test_a_cancel_whose_target_command_never_ran_is_pass_partial_and_exits_3(self):
        self.own_server()
        # Only an unrelated process runs (`sleep 1`, not the suite's tagged command): the turn is cancelled by the fallback trigger. The old
        # suite called that PASS with a note.
        extra = json.dumps({"spawn": 1, "fault": "hang_cancelable"})
        with scaled_clock(4):  # the suite waits 6 s of a tool in progress before this fallback cancel; the verdict is what is asserted
            code, rows, _, _ = self.suite.run("--task", "cancel", "--cancel-style", "tail", "--fake-extra", extra, expect=3)
        row = by_task(rows)["cancel"]
        self.assertEqual(row["result"], "PASS_PARTIAL", row["detail"])
        self.assertIs(row["detail"]["command_running_at_cancel"], False)
        self.assertIn("evidence of the turn cancel only", row["detail"]["note"])
        self.assertNotIn("PASS_PARTIAL", acp_suite.GOOD)

    def test_a_restart_that_leaves_the_command_running_fails_even_with_the_right_host_events(self):
        self.own_server()  # the restart leaves the old command running: the fake agent is told not to end it when its stdin closes (spawn_outlives_agent)
        hooks = LocalHooks(lambda: (self.server.restart(), self.url_changed()), kill_commands=False)
        with restart_settle_cut():  # the 10 s wait for the survivor to go: it stays, and that is asserted from the first look
            code, rows, _, _ = self.suite.run("--task", "restart_mid_turn", "--fake-extra", '{"spawn_outlives_agent": true}', hooks=hooks, expect=1)
        row = by_task(rows)["restart_mid_turn"]
        tag = row["detail"]["tag"]
        try:
            self.assertEqual(row["result"], "FAIL", row["detail"])
            self.assertTrue(row["detail"]["checks"]["host_restarted_event"])
            self.assertTrue(row["detail"]["checks"]["synthesized_error_answer"])
            self.assertIs(row["detail"]["checks"]["no_command_survives_restart"], False)
            self.assertIs(row["detail"]["command_running_at_restart"], True)
            self.assertIn(f"sleep {tag}", row["detail"]["survivors_after_restart"][0])
        finally:
            stop_owned(tag)

    def test_a_restart_without_a_way_to_look_at_the_command_is_pass_partial(self):
        self.own_server()
        hooks = LocalHooks(lambda: (self.server.restart(), self.url_changed()), can_look=False)
        code, rows, _, _ = self.suite.run("--task", "restart_mid_turn", hooks=hooks, expect=3)
        row = by_task(rows)["restart_mid_turn"]
        try:
            self.assertEqual(row["result"], "PASS_PARTIAL", row["detail"])
            self.assertIn("not that a restart stops a running command", row["detail"]["note"])
            self.assertIs(row["detail"]["processes_checked"], False)
        finally:
            stop_owned(row['detail']['tag'])


class ModelGuardTest(unittest.TestCase):
    """D10 and D11: the suite sets the harness's test model through the `model` option and REFUSES (sends no prompt) when it cannot, and
    for OMP or Pi on an Anthropic route, which the owner keeps off (docs/DECISIONS.md D11)."""

    class Client:
        def __init__(self, options, refuse=False):
            self.options, self.refuse, self.calls = options, refuse, []

        def set_config_option(self, session_id, option_id, value):
            self.calls.append((option_id, value))
            if not self.refuse:
                for option in self.options:
                    if option["id"] == option_id:
                        option["currentValue"] = value
            return {"id": "x"}

    @staticmethod
    def options(current, values):
        return [{"id": "model", "type": "select", "category": "model", "currentValue": current,
                 "options": [{"value": v, "name": v} for v in values]}]

    def run_for(self, harness, options, model="auto", refuse=False):
        run = object.__new__(acp_suite.Run)
        run.args = type("A", (), {"model": model})()
        run.harness, run.fake, run.created_row, run.session_id = harness, False, {}, "s1"
        run.client = self.Client(options, refuse)
        run.state = "idle"
        run.snap = {"state": "idle", "config_options": options}
        run.refresh = lambda: setattr(run, "snap", {"state": run.state, "config_options": options}) or run.snap
        run.set_and_wait = lambda send: send()
        return run

    class TurnClient(Client):
        """The calls run_turn makes: the prompts it receives are what the adapter would receive."""

        def __init__(self, options, events, after_turn):
            super().__init__(options)
            self.prompts, self.events, self.after_turn = [], events, after_turn

        def snapshot(self, session_id):
            return {"head": 5, "state": "idle"}

        def prompt(self, session_id, text):
            self.prompts.append(text)
            return {"id": "p1", "seq": 6}

        def follow(self, session_id, after, **kwargs):
            client = self

            class Follower:
                state = "idle"

                def __iter__(self):
                    for event in client.events:
                        if event.get("kind") == "host" and client.after_turn:
                            client.after_turn()  # what changed while the turn ran, seen by the check right after it
                        yield event

            return Follower()

    def run_for_turns(self, harness, options, events=None, after_turn=None):
        run = self.run_for(harness, options)
        run.args = type("A", (), {"model": "auto", "turn_timeout": 5})()
        run.sent = []
        run.client = self.TurnClient(options, events or [
            {"seq": 6, "kind": "response", "msg": {"jsonrpc": "2.0", "id": "p1", "result": {"stopReason": "end_turn"}}},
            {"seq": 7, "kind": "host", "event": {"type": "turn_ended", "request_id": "p1", "stop_reason": "end_turn"}}], after_turn)
        return run

    def test_omp_is_set_to_the_chatgpt_route_and_kept_there(self):
        options = self.options("anthropic/claude-opus-5-5", ["anthropic/claude-opus-5-5", "openai-codex/gpt-6-luna"])
        run = self.run_for("omp", options)
        run.apply_test_model()
        self.assertEqual(options[0]["currentValue"], "openai-codex/gpt-6-luna")
        self.assertEqual(run.created_row["model"], {"wanted": "openai-codex/gpt-6-luna", "set": "openai-codex/gpt-6-luna", "was": "anthropic/claude-opus-5-5"})
        options[0]["currentValue"] = "anthropic/claude-opus-5-5"   # an adapter revived after a restart comes back on its own default
        run.guard_model()
        self.assertEqual(options[0]["currentValue"], "openai-codex/gpt-6-luna")

    def test_a_value_ending_in_the_model_name_is_found(self):
        options = self.options("a", ["a", "openai/gpt-6-luna"])
        run = self.run_for("pi", options)
        run.apply_test_model()
        self.assertEqual(options[0]["currentValue"], "openai/gpt-6-luna")

    def test_refused_when_the_model_option_lacks_the_value(self):
        run = self.run_for("omp", self.options("anthropic/claude-opus-5-5", ["anthropic/claude-opus-5-5"]))
        with self.assertRaises(acp_suite.Refused) as why:
            run.apply_test_model()
        self.assertIn("no value for openai-codex/gpt-6-luna", str(why.exception))
        self.assertEqual(run.client.calls, [])

    def test_refused_when_there_is_no_model_option(self):
        run = self.run_for("claude", [{"id": "mode", "type": "select", "currentValue": "default", "options": []}])
        with self.assertRaises(acp_suite.Refused):
            run.apply_test_model()

    def test_refused_when_the_adapter_will_not_change_the_model(self):
        options = self.options("anthropic/claude-opus-5-5", ["anthropic/claude-opus-5-5", "openai-codex/gpt-6-luna"])
        with self.assertRaises(acp_suite.Refused) as why:
            self.run_for("omp", options, refuse=True).apply_test_model()
        self.assertIn("not openai-codex/gpt-6-luna", str(why.exception))

    def test_omp_and_pi_never_run_on_their_own_default_or_a_claude_route(self):
        for harness in ("omp", "pi"):
            for model in ("none", "anthropic/claude-haiku-5-5", "claude-haiku-5-5"):
                run = self.run_for(harness, self.options("x", ["x", "openai/gpt-6-luna"]), model=model)
                with self.assertRaises(acp_suite.Refused, msg=f"{harness} {model}"):
                    run.apply_test_model()

    def test_guard_refuses_a_session_that_is_on_a_claude_route_without_a_pick(self):
        run = self.run_for("omp", self.options("anthropic/claude-opus-5-5", ["anthropic/claude-opus-5-5"]))
        with self.assertRaises(acp_suite.Refused):
            run.guard_model()

    def test_a_parked_session_that_remembers_another_model_is_refused_before_any_prompt(self):
        # S3-01: the old guard left a parked session alone and caught the wrong model only after the turn had run on it.
        options = self.options("anthropic/claude-opus-5-5", ["anthropic/claude-opus-5-5", "openai-codex/gpt-6-luna"])
        run = self.run_for_turns("omp", options)
        run.apply_test_model()
        options[0]["currentValue"] = "anthropic/claude-opus-5-5"
        run.state = "parked"  # no adapter: the host would restore the REMEMBERED model, which is the wrong one
        with self.assertRaises(acp_suite.Refused) as why:
            run.run_turn("hello")
        self.assertEqual(why.exception.stage, "before_send")
        self.assertIn("remembers the model anthropic/claude-opus-5-5", str(why.exception))
        self.assertEqual(run.client.prompts, [], "the adapter must receive zero prompts")

    def test_a_parked_session_without_a_remembered_model_option_is_refused_before_any_prompt(self):
        options = self.options("anthropic/claude-opus-5-5", ["anthropic/claude-opus-5-5", "openai-codex/gpt-6-luna"])
        run = self.run_for_turns("omp", options)
        run.apply_test_model()
        options.clear()  # the snapshot of the parked session shows no model option: the revival cannot be checked
        run.state = "parked"
        with self.assertRaises(acp_suite.Refused) as why:
            run.run_turn("hello")
        self.assertEqual(why.exception.stage, "before_send")
        self.assertEqual(run.client.prompts, [])

    def test_a_state_that_cannot_be_checked_is_refused_before_any_prompt(self):
        options = self.options("openai-codex/gpt-6-luna", ["anthropic/claude-opus-5-5", "openai-codex/gpt-6-luna"])
        run = self.run_for_turns("omp", options)
        run.apply_test_model()
        for state in ("starting", "queued", "failed", "running"):
            run.state = state
            with self.assertRaises(acp_suite.Refused, msg=state):
                run.run_turn("hello")
        self.assertEqual(run.client.prompts, [])

    def test_a_parked_session_that_remembers_the_pick_goes_on_and_the_turn_is_checked_after_it(self):
        options = self.options("anthropic/claude-opus-5-5", ["anthropic/claude-opus-5-5", "openai-codex/gpt-6-luna"])
        run = self.run_for_turns("omp", options)
        run.apply_test_model()
        run.state = "parked"
        turn = run.run_turn("hello")
        self.assertEqual(turn["stop_reason"], "end_turn")
        self.assertEqual(len(run.client.prompts), 1)
        self.assertEqual(run.model_effective, "openai-codex/gpt-6-luna")

    def test_a_turn_found_on_the_wrong_model_afterwards_is_an_after_send_finding(self):
        options = self.options("anthropic/claude-opus-5-5", ["anthropic/claude-opus-5-5", "openai-codex/gpt-6-luna"])
        run = self.run_for_turns("omp", options, after_turn=lambda: options[0].update(currentValue="anthropic/claude-opus-5-5"))
        run.apply_test_model()
        with self.assertRaises(acp_suite.Refused) as why:
            run.run_turn("hello")
        self.assertEqual(why.exception.stage, "after_send")
        self.assertIn("that turn may have run on it", str(why.exception))
        self.assertEqual(len(run.client.prompts), 1)

    def test_the_hosts_refusal_to_send_after_a_failed_model_restore_is_a_before_send_refusal(self):
        # docs/ACP.md 9.3 (decision of the review round): the host sends nothing and answers the prompt with config_failed `model`.
        options = self.options("openai-codex/gpt-6-luna", ["anthropic/claude-opus-5-5", "openai-codex/gpt-6-luna"])
        error = {"code": -32603, "message": "the model could not be restored: the option is no longer offered",
                 "data": {"synthesized": True, "config_failed": "model"}}
        run = self.run_for_turns("omp", options, events=[
            {"seq": 6, "kind": "response", "msg": {"jsonrpc": "2.0", "id": "p1", "error": error}},
            {"seq": 7, "kind": "host", "event": {"type": "turn_ended", "request_id": "p1", "stop_reason": "error"}}])
        run.apply_test_model()
        run.state = "parked"
        with self.assertRaises(acp_suite.Refused) as why:
            run.run_turn("hello")
        self.assertEqual(why.exception.stage, "before_send")
        self.assertIn("the host did not send the prompt", str(why.exception))
        self.assertIn("could not be restored", str(why.exception))

    def test_none_and_other_models_are_refused_for_every_harness(self):
        # D10: the old code let claude, codex and agy run `--model none` (their own, expensive default) or any model they offered.
        for harness, model in (("claude", "none"), ("codex", "none"), ("agy", "none"), ("claude", "claude-opus-5"), ("codex", "gpt-6-sol")):
            run = self.run_for(harness, self.options("claude-opus-5", ["claude-opus-5", "claude-haiku-5-5", "gpt-6-sol", "gpt-6-luna"]), model=model)
            with self.assertRaises(acp_suite.Refused, msg=(harness, model)) as why:
                run.apply_test_model()
            self.assertIn("--model", str(why.exception))
            self.assertEqual(run.client.calls, [], "nothing is set when the argument is refused")

    def test_the_alias_of_the_test_model_is_accepted_and_resolved_to_the_offered_value(self):
        options = self.options("opus", ["opus", "sonnet", "haiku"])
        run = self.run_for("claude", options, model="haiku")
        run.apply_test_model()
        self.assertEqual(options[0]["currentValue"], "haiku")
        self.assertEqual(run.created_row["model"]["wanted"], "claude-haiku-5-5")

    def test_every_real_harness_has_a_test_model_and_the_forbidden_routes_are_not_among_them(self):
        self.assertEqual(sorted(acp_suite.TEST_MODELS), ["agy", "claude", "codex", "omp", "pi", "vibe"])
        for harness, forbidden in acp_suite.FORBIDDEN_MODELS.items():
            model = acp_suite.TEST_MODELS[harness].lower()
            self.assertFalse(any(piece in model for piece in forbidden), harness)


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class UsageErrorTest(unittest.TestCase):
    def test_a_task_name_that_is_not_one_is_a_usage_error(self):
        with mock.patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit) as caught:
            acp_suite.main(["--backend", "app", "--harness", "x", "--output", "/tmp/never-made.jsonl", "--task", "nonsense"])
        self.assertEqual(caught.exception.code, 2)


# -- the suite against the workstation agentd (the VM backend) -----------------------------------------------------------------------

class VmBackendTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if subprocess.run(["systemd-run", "--user", "--version"], capture_output=True).returncode != 0:
            raise unittest.SkipTest("needs a systemd user manager")
        from test_acp_agentd import Server as AgentdServer
        cls.AgentdServer = AgentdServer

    def setUp(self):
        self.server = self.AgentdServer(env={"AGENTD_ACP_CANCEL_GRACE": "3", "AGENTD_ACP_TERM_GRACE": "1"})
        self.addCleanup(self.server.close)

        def restart():
            self.server.kill()  # a crash, like a power loss: the host must mark the turn host_restarted
            self.server.start(port=self.server.port)

        self.suite = Harness(self, f"http://127.0.0.1:{self.server.port}", self.server.token, restart, "vm")

    def test_every_task_passes_against_agentd(self):
        code, rows, _, _ = self.suite.run(expect=0)
        self.assertEqual(results(rows), {"create_file": "PASS", "memory": "PASS", "permission_allow": "PASS", "permission_reject": "PASS",
                                         "cancel": "PASS", "modes": "PASS", "restart_mid_turn": "PASS", "transcript_redaction": "PASS",
                                         "cleanup": "PASS"})
        for row in rows:
            self.assertEqual(row["backend"], "vm")
            self.assertEqual(row["evidence"], "[vm]")
        self.assertEqual(by_task(rows)["restart_mid_turn"]["detail"]["revived"], "resume")

    def test_a_process_in_no_process_tree_is_stopped_by_agentd_s_scope(self):
        # What the app's tree stop cannot do (see the app test of spawn_escapes), agentd's scope does: the cgroup holds every process.
        # agentd stops it a little after the cancel (the suite saw it once or twice), so the result is PASS, or PASS_AFTER_CLOSE if the
        # suite's 10 s settle ran out first; never FAIL.
        code, rows, _, _ = self.suite.run("--task", "cancel", "--cancel-style", "tail", "--fake-extra", '{"spawn_escapes": true}', expect=3)
        row = by_task(rows)["cancel"]
        tag = row["detail"]["tag"]
        survivors = processes_with(acp_suite.tag_pattern(tag))
        stop_owned(tag)
        self.assertIn(row["result"], ("PASS", "PASS_AFTER_CLOSE"), row["detail"])
        self.assertEqual(survivors, [])
        if row["result"] == "PASS_AFTER_CLOSE":
            self.assertEqual(row["detail"]["survivors_after_close"], [])


class GapTasksMixin:
    """The opt-in tasks of the host-side gaps (docs/ACP.md 5.4, 6.4 to 6.8) against the fake agent on a backend; `make_suite` is the backend's."""

    FAST = ["--fake-extra", '{"spawn": 3}']  # the long first turn of a task lasts 3 s instead of 25

    def run_task(self, name, harness="test-acp-full", *extra):
        hooks = LocalHooks(self.restart_server, store_root=self.store_root)
        code, rows, lines, _ = self.suite.run("--task", name, *self.FAST, *extra, harness=harness, hooks=hooks)
        row = by_task(rows)[name]
        if row["result"] in ("PASS", "SKIPPED"):  # an opt-in task alone is an incomplete run (exit 3); a failing row is shown by its test
            self.assertEqual(code, 3, "\n".join(lines)[-2000:])
        return row

    def test_send_next_queues_and_sends_after_the_first_turn(self):
        row = self.run_task("send_next")
        self.assertEqual(row["result"], "PASS", row["detail"])

    def test_queue_control_dequeue_and_stop_drop_what_is_queued(self):
        row = self.run_task("queue_control")
        self.assertEqual(row["result"], "PASS", row["detail"])
        self.assertEqual(row["detail"]["dequeue"]["dropped_b"]["why"], "dequeued")
        self.assertEqual(row["detail"]["stop"]["dropped_d"]["why"], "cancelled")

    def test_steering_is_injected_and_refused_when_idle(self):
        row = self.run_task("steering")
        self.assertEqual(row["result"], "PASS", row["detail"])
        self.assertEqual(row["detail"]["answer"]["result"]["outcome"], "injected")

    def test_steering_is_skipped_where_the_adapter_does_not_announce_it(self):
        row = self.run_task("steering", "test-acp")
        self.assertEqual(row["result"], "SKIPPED", row["detail"])

    def test_terminal_output_live_chunks_and_the_transcript_agree(self):
        row = self.run_task("terminal_output")
        self.assertEqual(row["result"], "PASS", row["detail"])
        self.assertEqual(row["detail"]["live_chunks"], 6)

    def test_delete_copy_parked_and_live_remove_the_harness_copy(self):
        for name in ("delete_copy", "delete_copy_live"):
            row = self.run_task(name)
            self.assertEqual(row["result"], "PASS", row["detail"])
            self.assertEqual((len(row["detail"]["record_before"]), row["detail"]["record_after"]), (1, []), row["detail"])
            self.assertEqual(row["detail"]["reply"]["harness_copy"], "deleted")

    def test_delete_copy_of_an_adapter_without_delete_keeps_the_copy_and_says_unsupported(self):
        row = self.run_task("delete_copy", "test-acp")
        self.assertEqual(row["result"], "PASS", row["detail"])
        self.assertEqual(row["detail"]["reply"]["harness_copy"], "unsupported")
        self.assertEqual(len(row["detail"]["record_after"]), 1, row["detail"])

    def test_delete_copy_without_a_store_hook_is_partial_not_green(self):
        hooks = LocalHooks(self.restart_server)
        code, rows, _, _ = self.suite.run("--task", "delete_copy", harness="test-acp-full", hooks=hooks)
        row = by_task(rows)["delete_copy"]
        self.assertEqual(row["result"], "PASS_PARTIAL", row["detail"])

    def test_delete_copy_is_inconclusive_when_the_scan_after_the_delete_fails(self):
        """The baseline scan finds the record; the scan after the delete fails (no sudo, unreadable directory): the empty list is not proof of deletion."""
        class Failing(LocalHooks):
            scans = 0

            def harness_store(self, harness, needles):
                type(self).scans += 1
                if type(self).scans > 1:
                    raise acp_suite.StoreScanError("find or grep reported errors while scanning the store")
                return super().harness_store(harness, needles)

        hooks = Failing(self.restart_server, store_root=self.store_root)
        code, rows, _, _ = self.suite.run("--task", "delete_copy", *self.FAST, harness="test-acp-full", hooks=hooks)
        row = by_task(rows)["delete_copy"]
        self.assertEqual(row["result"], "INCONCLUSIVE", row["detail"])
        self.assertIn("could not be scanned after the delete", row["detail"]["note"])
        self.assertTrue(row["detail"]["record_before"], "the baseline was complete")

    def test_delete_copy_is_partial_not_green_when_the_baseline_scan_fails(self):
        class Failing(LocalHooks):
            def harness_store(self, harness, needles):
                raise acp_suite.StoreScanError("the store scan exited 1")

        code, rows, _, _ = self.suite.run("--task", "delete_copy", *self.FAST, harness="test-acp-full", hooks=Failing(self.restart_server, store_root=self.store_root))
        self.assertEqual(by_task(rows)["delete_copy"]["result"], "PASS_PARTIAL")

    def test_list_import_brings_back_a_session_the_host_deleted_and_keeps_its_memory(self):
        row = self.run_task("list_import")
        self.assertEqual(row["result"], "PASS", row["detail"])
        self.assertEqual(row["detail"]["delete_reply"]["harness_copy"], "kept")
        self.assertGreaterEqual(row["detail"]["imported_user_messages"], 1)

    def test_fork_makes_a_session_that_remembers_and_leaves_the_source_working(self):
        row = self.run_task("fork")
        self.assertEqual(row["result"], "PASS", row["detail"])

    def fork_with_failing_delete(self, failure):
        forks = []
        fork_real, delete_real = acp_suite.AcpClient.fork, acp_suite.AcpClient.delete

        def fork(client, session_id, *args, **kwargs):
            reply = fork_real(client, session_id, *args, **kwargs)
            forks.append(reply["id"])
            return reply

        def delete(client, session_id, *args, **kwargs):
            if session_id in forks:
                return failure()
            return delete_real(client, session_id, *args, **kwargs)

        hooks = LocalHooks(self.restart_server, store_root=self.store_root)
        with mock.patch.object(acp_suite.AcpClient, "fork", fork), mock.patch.object(acp_suite.AcpClient, "delete", delete):
            code, rows, _, _ = self.suite.run("--task", "fork", *self.FAST, harness="test-acp-full", hooks=hooks)
        return code, rows, forks

    def test_a_fork_whose_delete_is_refused_is_an_error_row_and_the_run_is_not_green(self):
        code, rows, forks = self.fork_with_failing_delete(lambda: {"deleted": False})
        failed = [r for r in rows if r["task"] == "cleanup_fork"]
        self.assertTrue(failed and all(r["result"] == "ERROR" and r["detail"]["session"] == forks[0] for r in failed), rows)
        self.assertEqual(code, 1)

    def test_a_fork_whose_delete_answer_is_lost_is_an_error_row_and_the_run_is_not_green(self):
        def lost():
            raise TimeoutError("no answer")
        code, rows, forks = self.fork_with_failing_delete(lost)
        self.assertIn("ERROR", [r["result"] for r in rows if r["task"] == "cleanup_fork"])
        self.assertEqual(code, 1)

    def test_fork_is_skipped_without_the_hosts_flag(self):
        # a second server, started without the flag (the first one has it on)
        server = self.make_suite(unstable=False)
        hooks = LocalHooks(self.restart_server, store_root=self.store_root)
        code, rows, _, _ = server.run("--task", "fork", harness="test-acp-full", hooks=hooks)
        self.assertEqual(by_task(rows)["fork"]["result"], "SKIPPED")

    # -- the cancel task's `script` style (wait.sh with a heartbeat) ---------------------------------------------------------------

    def cancel_script(self, *extra, hooks=None):
        hooks = hooks or LocalHooks(self.restart_server, store_root=self.store_root)
        code, rows, lines, _ = self.suite.run("--task", "cancel", "--cancel-style", "script", *extra, harness="test-acp-full", hooks=hooks)
        row = by_task(rows)["cancel"]
        self.addCleanup(stop_owned, row['detail'].get('tag'))
        return row

    def test_cancel_script_style_sees_the_heartbeat_advance_and_stop(self):
        row = self.cancel_script()
        detail = row["detail"]
        self.assertEqual(row["result"], "PASS", detail)
        self.assertEqual((detail["style"], detail["trigger"], detail["command_running_at_cancel"]), ("script", "heartbeat advancing", True))
        self.assertGreaterEqual(len(detail["heartbeats_before_cancel"]), 2)
        self.assertEqual((detail["survivors"], detail["stop_reason"], detail["next_prompt"]), ([], "cancelled", "end_turn"))
        self.assertEqual(processes_with(acp_suite.tag_pattern(detail["tag"])), [])

    def test_cancel_script_style_proves_it_by_the_heartbeat_where_no_process_can_be_looked_at(self):
        # OMP runs commands inside its own process: the tail style could only say PASS_PARTIAL there
        row = self.cancel_script(hooks=LocalHooks(self.restart_server, can_look=False, store_root=self.store_root))
        self.assertEqual(row["result"], "PASS", row["detail"])
        self.assertFalse(row["detail"]["process_seen_before_cancel"])
        self.assertEqual(row["detail"]["trigger"], "heartbeat advancing")


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class AppGapTasksTest(GapTasksMixin, unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.shared = lib.Server(CLASSES, args=list(lib.Server.DEFAULT) + ["--unstable", "fork"])
        cls.addClassCleanup(cls.shared.close)

    def make_suite(self, unstable=True):
        if unstable:
            server = self.shared  # one server for the class, with the fork flag on
        else:
            server = lib.Server(CLASSES, args=list(lib.Server.DEFAULT))
            self.addCleanup(server.close)
        self.servers.append(server)
        return Harness(self, f"http://127.0.0.1:{server.port}", lib.TOKEN, lambda: server.restart(), "app")

    def setUp(self):
        clean_sessions(f"http://127.0.0.1:{self.shared.port}", lib.TOKEN)
        stop_leftover_commands()
        self.addCleanup(stop_leftover_commands)
        self.servers = []
        self.suite = self.make_suite()
        self.store_root = self.servers[0].dir / "fake-agent-store"
        self.restart_server = lambda: self.servers[0].restart()

    # The two cases below need the app's behaviour: agentd's scope ends a command that survives a cancel (so it is PASS there), and its test-mode
    # stall timer (4 s) cancels the turn before the task's 10 s of looking for a script that never starts.
    def test_cancel_script_style_a_command_that_survives_the_cancel_is_stopped_by_close(self):
        with cancel_waits_cut(looks=1):  # the 10 s settle with the command still running is not what is asserted; the close wait keeps its length
            row = self.cancel_script("--fake-extra", '{"spawn_survives": true}')
        detail = row["detail"]
        self.assertEqual(row["result"], "PASS_AFTER_CLOSE", detail)
        self.assertIn("heartbeat advancing", detail["survivors"])
        self.assertEqual(detail["survivors_after_close"], [])

    def test_cancel_script_style_without_a_running_script_and_without_a_process_hook_is_unverified(self):
        # the fake runs `sleep` instead of wait.sh (no `script` key): no heartbeat ever appears, the tool is in progress, and nothing can look at
        # processes. After the cancel the suite has no channel left that shows the command stopped (R3B-01): never green, and an incomplete proof
        # (exit 3), not a failed run (FC4-3-05).
        hooks = LocalHooks(self.restart_server, can_look=False, store_root=self.store_root)
        with scaled_clock(5):  # the 10 s of a tool in progress without a heartbeat before the fallback cancel: the verdict is what is asserted
            code, rows, lines, _ = self.suite.run("--task", "cancel", "--cancel-style", "script", "--fake-extra", '{"script": null}', harness="test-acp-full", hooks=hooks, expect=3)
        row = by_task(rows)["cancel"]
        self.addCleanup(stop_owned, row['detail'].get('tag'))
        self.assertEqual(row["result"], "UNVERIFIED", row["detail"])
        self.assertIn("heartbeat", row["detail"]["note"])
        self.assertFalse(row["detail"]["command_running_at_cancel"])


class VmGapTasksTest(GapTasksMixin, unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if subprocess.run(["systemd-run", "--user", "--version"], capture_output=True).returncode != 0:
            raise unittest.SkipTest("needs a systemd user manager")
        from test_acp_agentd import Server as AgentdServer
        cls.AgentdServer = AgentdServer
        cls.shared = AgentdServer(env={"AGENTD_ACP_CANCEL_GRACE": "3", "AGENTD_ACP_TERM_GRACE": "1", "AGENTD_ACP_UNSTABLE": "fork"})
        cls.addClassCleanup(cls.shared.close)

    def make_suite(self, unstable=True):
        if unstable:
            server = self.shared  # one agentd for the class, with the fork flag on
        else:
            server = self.AgentdServer(env={"AGENTD_ACP_CANCEL_GRACE": "3", "AGENTD_ACP_TERM_GRACE": "1"})
            self.addCleanup(server.close)
        self.servers.append(server)
        return Harness(self, f"http://127.0.0.1:{server.port}", server.token, lambda: None, "vm")

    def setUp(self):
        clean_sessions(f"http://127.0.0.1:{self.shared.port}", self.shared.token)
        self.servers = []
        self.suite = self.make_suite()
        self.store_root = self.servers[0].root
        self.restart_server = lambda: None

    def test_a_harness_the_host_says_cannot_import_or_fork_is_skipped_with_its_note(self):
        server = self.AgentdServer(env={"AGENTD_ACP_UNSTABLE": "fork", "AGENTD_ACP_CWD_BOUND": "test-acp-full"})
        self.addCleanup(server.close)
        suite = Harness(self, f"http://127.0.0.1:{server.port}", server.token, lambda: None, "vm")
        for name in ("list_import", "fork"):
            code, rows, _, _ = suite.run("--task", name, harness="test-acp-full", hooks=LocalHooks(lambda: None, store_root=server.root))
            row = by_task(rows)[name]
            self.assertEqual(row["result"], "SKIPPED", row["detail"])
            self.assertIn("directory it was recorded with", row["detail"]["reason"])


class CapabilityTasksMixin:
    """The capability proofs (`--task capabilities`, 3 November 2026) against the fake agent on a backend: its PASS paths, and the SKIPPED, NOT_SEEN and
    FAIL paths that are cheap. The fake runs no model: its `read_images`, `read_files` and slash prompts read what the suite put in the input, so a PASS
    is the suite's input reaching the agent (a PNG's text chunk, a PDF in the work directory, an embedded text, a form's answer) and nothing else."""

    EXIT = {"PASS": 3, "SKIPPED": 3, "NOT_SEEN": 3, "FAIL": 1}  # an opt-in task alone is an incomplete run; a NOT_SEEN is never green

    def run_cap(self, name, *extra, harness="test-acp-full"):
        code, rows, lines, _ = self.suite.run("--task", name, *extra, harness=harness)
        row = by_task(rows)[name]
        self.assertEqual(code, self.EXIT[row["result"]], "\n".join(lines)[-2000:])
        return row

    def passes(self, name, *extra, harness="test-acp-full"):
        row = self.run_cap(name, *extra, harness=harness)
        self.assertEqual(row["result"], "PASS", row["detail"])
        self.assertTrue(row["detail"]["update_types"], "every capability row lists the update types its turns carried")
        return row["detail"]

    def test_the_group_runs_every_task_in_order_each_in_a_session_of_its_own_and_all_pass(self):
        code, rows, lines, _ = self.suite.run("--task", "capabilities", harness="test-acp-full")
        tasks = [row for row in rows if row["task"] != "cleanup"]
        self.assertEqual([row["task"] for row in tasks], acp_suite.CAPABILITY_TASKS)
        self.assertEqual({row["task"]: row["result"] for row in tasks}, {task: "PASS" for task in acp_suite.CAPABILITY_TASKS},
                         [(row["task"], row["detail"]) for row in tasks if row["result"] != "PASS"])
        self.assertEqual(code, 3, "only some tasks were selected: an incomplete run\n" + "\n".join(lines)[-1500:])
        self.assertEqual(len({row["session"] for row in tasks}), len(acp_suite.CAPABILITY_TASKS))
        self.assertEqual(sum(1 for row in rows if row["task"] == "cleanup"), len(acp_suite.CAPABILITY_TASKS), "every session is deleted")
        for row in tasks:
            self.assertIn("agent_message_chunk", row["detail"]["update_types"], row["task"])
            self.assertEqual(row["detail"]["unknown_update_types"], [], row["task"])

    def test_image_passes_only_if_the_word_in_the_picture_reaches_the_agent(self):
        detail = self.passes("cap_image")
        self.assertIn(detail["expected"], acp_suite.IMAGE_WORDS)
        self.assertIn(f"The word in the image is {detail['expected']}", detail["reply"])
        self.assertGreater(detail["png_bytes"], 100)
        row = self.run_cap("cap_image", "--fake-extra", '{"read_images": false}')
        self.assertEqual((row["result"], row["detail"]["found"]), ("FAIL", False), "an agent that did not read the picture is not a PASS")

    def test_image_colour_passes_only_if_the_colour_of_the_picture_reaches_the_agent(self):
        detail = self.passes("cap_image_colour")
        self.assertIn(detail["expected"], [name for name, _ in acp_suite.IMAGE_COLOURS])
        row = self.run_cap("cap_image_colour", "--fake-extra", '{"read_images": false}')
        self.assertEqual(row["result"], "FAIL", row["detail"])
        self.assertEqual(self.run_cap("cap_image_colour", harness="test-acp-plain")["result"], "SKIPPED")

    def test_image_is_skipped_where_the_adapter_advertises_no_image(self):
        row = self.run_cap("cap_image", harness="test-acp-plain")
        self.assertEqual(row["result"], "SKIPPED", row["detail"])
        self.assertIn("promptCapabilities.image", row["detail"]["reason"])

    def test_pdf_is_uploaded_named_by_a_link_and_read_by_its_name(self):
        detail = self.passes("cap_pdf")
        self.assertRegex(detail["uploaded"][0]["name"], r"^invoice-\d+\.pdf$")
        self.assertRegex(detail["expected"], r"^\d{4}$")
        self.assertIn(f"Invoice total: {detail['expected']} EUR", detail["reply"])
        row = self.run_cap("cap_pdf", "--fake-extra", '{"read_files": false}')
        self.assertEqual((row["result"], row["detail"]["found"]), ("FAIL", False))

    def test_text_link_is_uploaded_and_read(self):
        detail = self.passes("cap_text_link", harness="test-acp")
        self.assertRegex(detail["uploaded"][0]["name"], r"^codeword-\d+\.txt$")
        self.assertIn(f"The code word is {detail['expected']}.", detail["reply"])
        self.assertEqual(self.run_cap("cap_text_link", "--fake-extra", '{"read_files": false}')["result"], "FAIL")

    def test_text_embedded_gives_the_word_only_in_the_resource_block(self):
        detail = self.passes("cap_text_embedded")
        self.assertRegex(detail["uri"], r"^file:///.*/codeword-\d+\.txt$")
        self.assertIn(f"the embedded {detail['uri']} says: The code word is {detail['expected']}.", detail["reply"])
        self.assertEqual(self.run_cap("cap_text_embedded", "--fake-extra", '{"read_files": false}')["result"], "FAIL")

    def test_text_embedded_is_skipped_without_embedded_context(self):
        row = self.run_cap("cap_text_embedded", harness="test-acp-plain")
        self.assertEqual(row["result"], "SKIPPED", row["detail"])
        self.assertIn("promptCapabilities.embeddedContext", row["detail"]["reason"])

    def test_mention_names_a_file_made_with_the_session_by_its_work_directory_uri(self):
        detail = self.passes("cap_mention")
        self.assertRegex(detail["uri"], r"^file:///.*/notes-\d+\.txt$")
        self.assertIn(f"The code word is {detail['expected']}.", detail["reply"])
        self.assertEqual(self.run_cap("cap_mention", "--fake-extra", '{"read_files": false}')["result"], "FAIL")

    def test_slash_sends_the_first_harmless_advertised_command_and_matches_its_answer(self):
        detail = self.passes("cap_slash")
        self.assertEqual((detail["command"], detail["expected_pattern"]), ("context", "token"))
        self.assertEqual(detail["advertised"], ["context", "compact", "review"])
        self.assertIn("tokens", detail["reply"])
        self.assertIn("available_commands_update", detail["update_types"], "the advertisement is among the update types")

    def test_slash_picks_by_the_allow_list_order_and_is_skipped_when_no_advertised_command_is_harmless(self):
        detail = self.passes("cap_slash", "--fake-extra", '{"commands": [{"name": "help"}, {"name": "/status"}, {"name": "init"}]}')
        self.assertEqual(detail["command"], "status", "status comes before help in the allow-list; a leading slash is ignored")
        row = self.run_cap("cap_slash", "--fake-extra", '{"commands": [{"name": "review"}, {"name": "init"}]}')
        self.assertEqual(row["result"], "SKIPPED", row["detail"])
        self.assertIn("review, init", row["detail"]["reason"])

    def test_slash_is_not_seen_when_the_harness_advertises_no_command(self):
        row = self.run_cap("cap_slash", "--fake-extra", '{"commands": []}')
        self.assertEqual(row["result"], "NOT_SEEN", row["detail"])
        self.assertIn("no command", row["detail"]["reason"])

    def test_plan_needs_a_plan_of_three_entries_and_the_three_files(self):
        detail = self.passes("cap_plan")
        self.assertEqual((detail["plan_sizes"], detail["files"]), ([3, 3], {"a.txt": "a", "b.txt": "b", "c.txt": "c"}))
        row = self.run_cap("cap_plan", "--fake-extra", '{"plan": []}')
        self.assertEqual(row["result"], "NOT_SEEN", row["detail"])
        self.assertEqual(row["detail"]["files"]["a.txt"], "a", "the work was done, the plan was not seen")
        row = self.run_cap("cap_plan", "--fake-extra", '{"plan": ["only one"]}')
        self.assertEqual((row["result"], row["detail"]["plan_sizes"]), ("NOT_SEEN", [1, 1]))
        row = self.run_cap("cap_plan", "--fake-extra", '{"write": {"a.txt": "x"}}')
        self.assertEqual((row["result"], row["detail"]["files"]["b.txt"]), ("FAIL", None), "a plan without the files is a FAIL")

    def test_a_harness_the_matrix_says_has_no_plans_is_skipped_before_a_session_exists(self):
        with mock.patch.dict(acp_suite.NO_PLAN, {"test-acp-full": "MATRIX 2.4, `plan` row: a test harness without plans"}):
            row = self.run_cap("cap_plan")
        self.assertEqual((row["result"], row["session"]), ("SKIPPED", None), row["detail"])
        self.assertIn("MATRIX 2.4", row["detail"]["reason"])

    def test_usage_is_a_usage_update_with_numbers_or_usage_on_the_result(self):
        detail = self.passes("cap_usage")
        self.assertEqual([item["where"] for item in detail["usage"]], ["usage_update", "result.usage"])
        self.assertEqual((detail["usage"][0]["used"], detail["usage"][0]["size"], detail["usage"][0]["cost"]["amount"]), (1234, 200000, 0.01))
        row = self.run_cap("cap_usage", "--fake-extra", '{"usage": {"used": "x", "size": "y"}, "turn_usage": {"inputTokens": "n"}}')
        self.assertEqual(row["result"], "NOT_SEEN", row["detail"])
        self.assertEqual(row["detail"]["usage"], [])

    def test_config_flips_the_boolean_and_the_thought_level_and_puts_both_back(self):
        detail = self.passes("cap_config")
        steps = detail["steps"]
        self.assertEqual([(s["id"], s["category"], s["from"], s["to"]) for s in steps], [("verbose", "other", False, True), ("effort", "thought_level", "medium", "low")])
        for step in steps:
            self.assertEqual((step["snapshot_changed"], step["turn"], step["restored"], step["ok"]), (True, "end_turn", True, True), step)

    def test_config_on_a_session_with_only_a_boolean_flips_only_that(self):
        steps = self.passes("cap_config", harness="test-acp")["steps"]
        self.assertEqual([s["id"] for s in steps], ["verbose"])

    def test_config_is_skipped_where_there_is_no_option_to_flip(self):
        row = self.run_cap("cap_config", harness="test-acp-plain")
        self.assertEqual(row["result"], "SKIPPED", row["detail"])
        self.assertIn("no boolean config option", row["detail"]["reason"])

    def test_config_fails_when_the_prompt_after_the_change_does_not_end_normally_and_the_option_is_still_put_back(self):
        row = self.run_cap("cap_config", "--fake-extra", '{"stop": "refusal"}')
        self.assertEqual(row["result"], "FAIL", row["detail"])
        for step in row["detail"]["steps"]:
            self.assertEqual((step["turn"], step["restored"], step["ok"]), ("refusal", True, False), step)

    def test_elicitation_is_answered_by_its_schema_and_the_reply_names_the_choice(self):
        detail = self.passes("cap_elicitation")
        self.assertEqual(len(detail["chosen"]), 1)
        self.assertIn(detail["chosen"][0]["value"], acp_suite.COLOURS)
        self.assertEqual(detail["asked"][0]["fields"], [["colour", "one", ["red", "green", "blue"]]])
        request = detail["requests"][0]
        self.assertEqual((request["attempted"], request["accepted"], request["resolution"]["outcome"]), ("allowed", True, "accept"))
        self.assertTrue(detail["request_resolved_accept"] and all(detail["reply_names_choice"]))
        self.assertIn(detail["chosen"][0]["value"], detail["reply"])

    def test_elicitation_multi_answers_an_array_of_two_choices(self):
        detail = self.passes("cap_elicitation_multi")
        values = [c["value"] for c in detail["chosen"]]
        self.assertEqual((len(values), len(set(values)), set(values) <= set(acp_suite.COLOURS)), (2, 2, True))
        self.assertEqual(detail["asked"][0]["fields"], [["colours", "many", ["red", "green", "blue"]]])
        self.assertTrue(all(detail["reply_names_choice"]) and all(value in detail["reply"] for value in values))

    def test_elicitation_answers_every_choice_field_but_checks_the_first_and_never_picks_outside_the_colours(self):
        schema = {"type": "object", "properties": {"colour": {"type": "string", "enum": ["other", "red", "green", "blue"]},
                                                      "extra": {"type": "array", "items": {"anyOf": [{"const": "x", "title": "X"}, {"const": "y", "title": "Y"}]}}}}
        detail = self.passes("cap_elicitation", "--fake-extra", json.dumps({"elicit": {"message": "two fields", "schema": schema}}))
        self.assertIn(detail["chosen"][0]["value"], acp_suite.COLOURS)
        self.assertIn('"extra": ["x"]', detail["reply"])

    def test_elicitation_is_not_seen_when_the_form_is_not_the_kind_asked_for(self):
        array = {"type": "object", "properties": {"c": {"type": "array", "items": {"enum": ["red", "blue"]}}}}
        single = {"type": "object", "properties": {"c": {"type": "string", "enum": ["red", "blue"]}}}
        for task, schema, word in (("cap_elicitation", array, "single-choice"), ("cap_elicitation_multi", single, "multi-select")):
            row = self.run_cap(task, "--fake-extra", json.dumps({"elicit": {"message": "m", "schema": schema}}))
            self.assertEqual(row["result"], "NOT_SEEN", row["detail"])
            self.assertIn(word, row["detail"]["reason"])
            self.assertEqual(row["detail"]["requests"][0]["attempted"], "rejected", "declined, never answered with a guess")

    def test_a_harness_the_matrix_says_has_no_form_elicitation_is_skipped_before_a_session_exists(self):
        with mock.patch.dict(acp_suite.NO_FORM_ELICITATION, {"test-acp-full": "MATRIX 2.5, `elicitation/create` form row: a test harness without forms"}):
            for task in ("cap_elicitation", "cap_elicitation_multi"):
                row = self.run_cap(task)
                self.assertEqual((row["result"], row["session"]), ("SKIPPED", None), row["detail"])
                self.assertIn("MATRIX 2.5", row["detail"]["reason"])

    def test_compaction_remembers_the_word_and_records_the_updates_seen_during_it(self):
        detail = self.passes("cap_compaction")
        self.assertTrue(detail["recall_has_word"])
        self.assertIn(detail["word"], detail["reply"])
        self.assertEqual(detail["stop_reasons"], ["end_turn"] * 3)
        self.assertEqual(detail["compaction_updates"], ["compaction_summary_chunk", "compaction_update"])
        self.assertIn("agent_message_chunk", detail["compact_update_types"])
        self.assertEqual(detail["compact_unknown_update_types"], [])

    def compact_turn_as(self, edit):
        """The /compact turn as an adapter that did less than the fake: `edit(turn)` changes what the suite sees of it (every other turn is untouched)."""
        real = acp_suite.Run.run_turn

        def run_turn(run, text, *args, **kwargs):
            turn = real(run, text, *args, **kwargs)
            return edit(dict(turn)) if text == "/compact" else turn
        return mock.patch.object(acp_suite.Run, "run_turn", run_turn)

    def test_compaction_is_not_proved_by_the_recall_alone_a_no_op_or_refused_compact_is_not_seen(self):
        def without_markers(turn):
            turn["events"] = [e for e in turn["events"] if not str(acp_suite.update_of(e).get("sessionUpdate")).startswith("compaction")]
            return turn

        def refused(turn):
            turn = without_markers(turn)
            turn["response"] = {"error": {"code": -32000, "message": "Nothing to compact (session too small)"}}
            return turn

        def never_finished(turn):
            turn["events"] = [e for e in turn["events"] if acp_suite.update_of(e).get("status") != "completed"]
            return turn
        for name, edit in (("an adapter that does nothing and ends normally", without_markers), ("a refusal that still ends the turn", refused),
                           ("a compaction that began and never completed", never_finished)):
            with self.compact_turn_as(edit):
                row = self.run_cap("cap_compaction")
            self.assertEqual(row["result"], "NOT_SEEN", f"{name}: {row['detail']}")
            self.assertTrue(row["detail"]["recall_has_word"], "the word still comes back: that is exactly why recall proves nothing")
            self.assertNotIn("completed", row["detail"]["compaction_statuses"])

    def test_a_compaction_the_adapter_reports_as_failed_is_a_failure_not_a_pass(self):
        def failed(turn):
            for event in turn["events"]:
                if acp_suite.update_of(event).get("status") == "completed":
                    acp_suite.update_of(event)["status"] = "failed"
            return turn
        with self.compact_turn_as(failed):
            row = self.run_cap("cap_compaction")
        self.assertEqual(row["result"], "FAIL", row["detail"])
        self.assertEqual(row["detail"]["compaction_statuses"][-1], "failed")

    def test_compaction_is_skipped_without_a_compact_command_and_not_seen_where_the_harness_has_one(self):
        extra = ("--fake-extra", '{"commands": [{"name": "context"}]}')
        row = self.run_cap("cap_compaction", *extra)
        self.assertEqual(row["result"], "SKIPPED", row["detail"])
        self.assertIn("context", row["detail"]["reason"])
        with mock.patch.object(acp_suite, "COMPACT_HARNESSES", ("test-acp-full",)):
            row = self.run_cap("cap_compaction", *extra)
        self.assertEqual(row["result"], "NOT_SEEN", row["detail"])
        self.assertEqual(row["detail"]["advertised"], ["context"])


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class AppCapabilityTasksTest(CapabilityTasksMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shared = lib.Server(CLASSES)
        cls.addClassCleanup(cls.shared.close)

    def setUp(self):
        clean_sessions(f"http://127.0.0.1:{self.shared.port}", lib.TOKEN)
        self.suite = Harness(self, f"http://127.0.0.1:{self.shared.port}", lib.TOKEN, lambda: self.shared.restart(), "app")


class VmCapabilityTasksTest(CapabilityTasksMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if subprocess.run(["systemd-run", "--user", "--version"], capture_output=True).returncode != 0:
            raise unittest.SkipTest("needs a systemd user manager")
        from test_acp_agentd import Server as AgentdServer
        cls.AgentdServer = AgentdServer
        cls.shared = AgentdServer(env={"AGENTD_ACP_CANCEL_GRACE": "3", "AGENTD_ACP_TERM_GRACE": "1"})
        cls.addClassCleanup(cls.shared.close)

    def setUp(self):
        clean_sessions(f"http://127.0.0.1:{self.shared.port}", self.shared.token)
        self.suite = Harness(self, f"http://127.0.0.1:{self.shared.port}", self.shared.token, lambda: None, "vm")


class R5SixFixesTest(unittest.TestCase):
    def test_cancel_with_unobservable_stop_fails_on_a_protocol_failure_and_is_unverified_otherwise(self):
        verdict = acp_suite.cancel_unobserved  # (cancelled, stop_reason, seconds, forced, next_prompt)
        self.assertEqual(verdict(True, "end_turn", 40.0, False, "end_turn"), "FAIL")
        self.assertEqual(verdict(True, "cancelled", 40.0, False, "end_turn"), "FAIL")
        self.assertEqual(verdict(True, "cancelled", 2.0, False, "refusal"), "FAIL")
        self.assertEqual(verdict(True, "cancelled", 2.0, False, "end_turn"), "UNVERIFIED")

    def test_an_elicitation_reply_that_echoes_the_prompts_options_is_not_an_answer(self):
        def option(name):
            return {"value": name, "title": name.capitalize()}
        chosen, rest = [option("red")], [option("green"), option("blue")]
        self.assertEqual(acp_suite.reply_names_only("You chose Red.", chosen, rest), ([True], []))
        self.assertEqual(acp_suite.reply_names_only("Options: red, green and blue", chosen, rest), ([True], ["green", "blue"]))
        self.assertEqual(acp_suite.reply_names_only("reddish", chosen, rest), ([False], []))


class StubCancelRun(acp_suite.Run):
    """Run.task_cancel as it is, with the session, the turn and the process view stubbed: the hook cannot look at processes, the heartbeat
    advances, and the first turn ends the way the test says once the cancel has gone out."""

    def __init__(self, stop_reason, forced):
        self.args = mock.Mock(cancel_style="script", turn_timeout=60)
        self.rng, self.harness, self.session_id = random.Random(1), "test-acp", "s-1"
        self.hooks, self.client = LocalHooks(lambda: None, can_look=False), mock.Mock()
        self.heartbeat_after, self.extra_files, self.cancel_sent = None, {}, False
        self.stop_reason, self.forced, self.sent, self.turns = stop_reason, forced, threading.Event(), 0
        self.beat = 0

    def ensure_session(self):
        pass

    def attach(self):
        pass

    def text_for(self, real, fake, extras=True):
        return real

    def heartbeat(self):
        self.beat += 1
        return self.beat

    def send_cancel(self):
        self.cancel_sent = True
        self.sent.set()

    def still_running(self, tag, script, process_seen=True):
        raise acp_suite.Unavailable("cannot look at processes")

    def run_turn(self, text, hold_first=False, on_event=None, timeout=None, policy="allow", on_start=None, elicit=None):
        self.turns += 1
        if self.turns == 1:
            on_start()
            assert self.sent.wait(15), "the task never sent its cancel"
            events = [{"kind": "host", "event": {"type": "cancel_forced"}}] if self.forced else []
            return {"events": events, "stop_reason": self.stop_reason, "response": None, "text": ""}
        return {"events": [], "stop_reason": "end_turn", "response": None, "text": "OK"}


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class R5bSuiteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shared = lib.Server(CLASSES)
        cls.addClassCleanup(cls.shared.close)

    def setUp(self):
        clean_sessions(f"http://127.0.0.1:{self.shared.port}", lib.TOKEN)
        self.suite = Harness(self, f"http://127.0.0.1:{self.shared.port}", lib.TOKEN, lambda: self.shared.restart(), "app")

    def cancel(self, stop_reason, forced):
        result, detail, _ = StubCancelRun(stop_reason, forced).task_cancel()
        return result, detail

    def test_cancel_without_a_process_view_keeps_fail_and_pass_forced_and_is_unverified_only_without_a_protocol_fact_for_a_stop(self):
        self.assertEqual(self.cancel("end_turn", False)[0], "FAIL", "the turn ended normally after the cancel went out")
        self.assertEqual(self.cancel("cancelled", True)[0], "PASS_FORCED", "forcing the cancel is a protocol fact, no process view needed")
        result, detail = self.cancel("cancelled", False)
        self.assertEqual(result, "UNVERIFIED")
        self.assertIn("cannot look", detail["note"])
        self.assertEqual(acp_suite.cancel_unobserved(True, "cancelled", 2.0, True, "refusal"), "FAIL")
        self.assertNotIn("PASS_FORCED", acp_suite.GOOD)

    def elicit(self, task, options, reply=None):
        node = ({"type": "array", "title": "Colours", "items": {"anyOf": options}} if task.endswith("multi")
                else {"type": "string", "title": "Colour", "oneOf": options})
        extra = {"elicit": {"message": "m", "schema": {"type": "object", "properties": {"c": node}}}}
        if reply:
            extra["chunks"] = [reply]
        code, rows, _, _ = self.suite.run("--task", task, "--fake-extra", json.dumps(extra), harness="test-acp-full")
        return by_task(rows)[task]["result"], by_task(rows)[task]["detail"]

    @staticmethod
    def colours(*names, label=None):
        return [{"const": c, "title": (label if label and c == "red" else c.capitalize())} for c in names]

    def test_elicitation_three_colours_two_option_multi_and_singleton_pass_with_an_answer(self):
        for task, names in (("cap_elicitation", ("red", "green", "blue")), ("cap_elicitation_multi", ("red", "green", "blue")),
                            ("cap_elicitation_multi", ("red", "green")), ("cap_elicitation", ("red",))):
            result, detail = self.elicit(task, self.colours(*names))
            self.assertEqual(result, "PASS", (task, names, detail))

    def test_elicitation_reply_that_only_echoes_the_prompts_option_list_does_not_pass_even_when_every_option_is_chosen(self):
        echo = "The options were red, green and blue."
        for task, names in (("cap_elicitation", ("red", "green", "blue")), ("cap_elicitation_multi", ("red", "green", "blue")),
                            ("cap_elicitation_multi", ("red", "green")), ("cap_elicitation", ("red",))):
            result, detail = self.elicit(task, self.colours(*names), echo)
            self.assertEqual(result, "FAIL", (task, names, detail))

    def test_elicitation_selected_label_holding_an_unchosen_token_is_the_answer(self):
        label = "Red (not green or blue)"
        result, detail = self.elicit("cap_elicitation", self.colours("red", label=label), f"You chose {label}. ")
        self.assertEqual(result, "PASS", detail)
        result, detail = self.elicit("cap_elicitation", self.colours("red", label=label), "Green and blue. ")
        self.assertEqual(result, "FAIL", detail)


if __name__ == "__main__":
    unittest.main()
