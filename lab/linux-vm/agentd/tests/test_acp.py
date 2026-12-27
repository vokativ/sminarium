"""Workstation tests of agentd's ACP broker (acp_broker.py), the redaction port (acp_redact.py) and enrollment (enrollment.py)
with a fake clock and fake adapter processes: the state machine, the log, compaction and trimming, pending requests,
the timers, revival, restart recovery, protocol faults, redaction, and the enrollment book; the lifecycle object (docs/ACP.md 9.7: the
named interleavings of the review, and seeded random interleavings that check its invariants after every step).
Run: python3 -m unittest discover -s lab/linux-vm/agentd/tests
No systemd, no real adapter: the broker's launcher is replaced by one that makes scripted in-process "adapters"; the real
launcher and the routes over HTTP are covered by lab/client/tests/test_acp_agentd.py.
"""
import base64
import collections
import copy
import hashlib
import itertools
import json
import os
import pathlib
import queue
import random
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.parse

HERE = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import acp_broker  # noqa: E402
import acp_redact  # noqa: E402
import enrollment  # noqa: E402

FIXTURES = HERE.parent.parent / "client" / "tests" / "acp_redaction_fixtures.json"
EXTRA_FIXTURES = HERE / "tests" / "acp_redaction_extra.json"
OBJECT_CASES = HERE.parent.parent / "client" / "tests" / "acp_redaction_object_cases.json"
CLIENT, OTHER = "c" * 20, "d" * 20
SECRET = "sk-ant-abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMN"
id_key = acp_broker.id_key


WAIT_FLOOR = 30.0  # wait_until only ever bounds a poll: under a loaded parallel run a short ceiling is just a flake


def wait_until(test, timeout=5.0, what="condition", exact=False):
    """Poll until `test()` is truthy and return it. The timeout is a ceiling (never a delay), so it is raised to WAIT_FLOOR unless exact=True."""
    end = time.monotonic() + (timeout if exact else max(timeout, WAIT_FLOOR))
    while time.monotonic() < end:
        value = test()
        if value:
            return value
        time.sleep(0.005)
    raise AssertionError(f"timed out waiting for {what}")


class FakeClock(acp_broker.Clock):
    def __init__(self):
        self.now, self.tick = 1_800_000_000.0, 5_000.0

    def wall(self):
        return self.now

    def mono(self):
        return self.tick

    def advance(self, seconds):
        self.now += seconds
        self.tick += seconds


class FakeProc:
    """A scripted adapter process. The broker's end: write, readline, read_stderr, wait, terminate, kill, stop. The test's end:
    emit, reply, finish. Handshake requests are answered by default (see `auto`); prompts are left to the test."""
    pids = itertools.count(4000)

    def __init__(self, launcher, spec):
        self.launcher, self.spec, self.pid = launcher, spec, next(self.pids)
        self.out, self.err = queue.Queue(), queue.Queue()
        self.sent, self.requests, self.answers, self.notifications = [], [], [], []
        self.exit_event, self.code, self.signals = threading.Event(), None, []
        self.ignore_term = False
        self.contained, self.stops, self.confirmed = True, 0, False  # what stop() reports, how often it was asked, and whether it ever confirmed
        self.blocked = threading.Event()  # set by a test: an adapter that does not read its stdin (write() waits)
        self.acp_id = None
        self.lock = threading.Lock()
        self.auto = {"initialize": self.initialize, "session/new": self.new, "session/load": self.load,
                     "session/resume": self.resume, "session/set_mode": self.set_mode, "session/list": self.list_sessions, "session/fork": self.fork,
                     "session/set_config_option": self.set_option, "session/delete": self.delete, "_session/delete": self.delete}

    # the broker's side
    def write(self, data):
        while self.blocked.is_set() and not self.exit_event.is_set():
            time.sleep(0.01)
        if self.exit_event.is_set():
            raise BrokenPipeError("closed")
        for line in data.splitlines():
            frame = json.loads(line)
            with self.lock:
                self.sent.append(frame)
            self.handle(frame)

    def readline(self, limit):
        item = self.out.get()
        return b"" if item is None else item

    def read_stderr(self, size):
        item = self.err.get()
        return b"" if item is None else item

    def wait(self, timeout):
        return self.code if self.exit_event.wait(timeout) else None

    def terminate(self):
        self.signals.append("TERM")
        if not self.ignore_term:
            self.finish(-15)

    def kill(self):
        self.signals.append("KILL")
        self.finish(-9)

    def stop(self):
        self.stops += 1
        self.finish(-9)
        self.confirmed = self.confirmed or bool(self.contained)  # the scope is known to be gone (what the lifecycle tests count)
        return self.contained

    def close(self):
        pass

    # the test's side
    def finish(self, code):
        with self.lock:
            if self.exit_event.is_set():
                return
            self.code = code
            self.exit_event.set()
        self.out.put(None)
        self.err.put(None)

    def emit(self, frame):
        self.out.put((json.dumps(frame) + "\n").encode())

    def emit_raw(self, data):
        self.out.put(data)

    def update(self, kind, /, **fields):
        self.emit({"jsonrpc": "2.0", "method": "session/update",
                   "params": {"sessionId": self.acp_id, "update": dict(sessionUpdate=kind, **fields)}})

    def chunk(self, text, message_id="m1", kind="agent_message_chunk"):
        self.update(kind, messageId=message_id, content={"type": "text", "text": text})

    def reply(self, request, result=None, error=None):
        frame = {"jsonrpc": "2.0", "id": request["id"]}
        frame.update({"error": error} if error else {"result": result if result is not None else {}})
        self.emit(frame)

    def ask(self, request_id, method="session/request_permission", params=None):
        self.emit({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {
            "sessionId": self.acp_id, "toolCall": {"toolCallId": "tc1", "title": "run"},
            "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                        {"optionId": "deny", "name": "Deny", "kind": "reject_once"}]}})

    def prompts(self):
        with self.lock:
            return [f for f in self.sent if f.get("method") == "session/prompt"]

    def methods(self):
        with self.lock:
            return [f.get("method") for f in self.sent if "method" in f]

    def handle(self, frame):
        method = frame.get("method")
        if method is None:
            self.answers.append(frame)
            return
        if "id" not in frame:
            self.notifications.append(frame)
            return
        handler = self.auto.get(method)
        outcome = handler(frame) if handler else None
        if outcome is None:
            self.requests.append(frame)
        elif outcome[0] == "error":
            self.reply(frame, error=outcome[1])
        else:
            self.reply(frame, outcome[1])

    def initialize(self, frame):
        return "result", dict(self.launcher.init)

    def new(self, frame):
        if self.launcher.new_error:
            return "error", self.launcher.new_error
        self.acp_id = f"acp-{next(self.launcher.ids)}"
        self.launcher.created.append(self.acp_id)
        return "result", {"sessionId": self.acp_id, "modes": self.launcher.modes, "configOptions": self.launcher.options}

    def load(self, frame):
        self.launcher.loaded.append((frame["params"], self.spec.session))
        if "session/load" in self.launcher.hang:
            return None  # never answers (the test may reply later)
        if self.launcher.load_error:
            return "error", self.launcher.load_error
        if self.launcher.load_known is not None and frame["params"]["sessionId"] not in self.launcher.load_known:
            return "error", {"code": -32002, "message": "session not found"}
        self.acp_id = frame["params"]["sessionId"]
        for text in self.launcher.replay:  # what a real adapter replays: the display log already has it
            self.chunk(text, message_id="replayed")
        for kind, fields in self.launcher.replay_frames:
            self.update(kind, **copy.deepcopy(fields))
        return "result", {"modes": self.launcher.modes, "configOptions": self.launcher.options}

    def resume(self, frame):
        if "session/resume" in self.launcher.hang:
            return None
        if self.launcher.resume_error:
            return "error", self.launcher.resume_error
        self.acp_id = frame["params"]["sessionId"]
        if not getattr(self.launcher, "resume_reports", True):
            return "result", {}
        return "result", {"modes": copy.deepcopy(self.launcher.modes), "configOptions": copy.deepcopy(self.launcher.options)}

    def set_option(self, frame):
        """What a settings change does to the adapter's state (the launcher's lists stand for it)."""
        params = frame["params"]
        for option in self.launcher.options:
            if option["id"] == params["configId"]:
                option["currentValue"] = params["value"]
        return "result", {"configOptions": copy.deepcopy(self.launcher.options)}

    def set_mode(self, frame):
        self.launcher.modes["currentModeId"] = frame["params"]["modeId"]
        return "result", {}

    def delete(self, frame):
        """The harness's own delete of a session (docs/ACP.md 6.6): `launcher.delete_answer` is the outcome ("result", {}) or
        ("error", {...}); None leaves the request unanswered (the test replies, or never does)."""
        self.launcher.deleted.append((frame["method"], frame["params"]["sessionId"], self.spec.session))
        return self.launcher.delete_answer

    def list_sessions(self, frame):
        """session/list over `launcher.listing`: `list_page` entries per page, the cursor is an index; `list_answer` replaces it."""
        params = frame["params"]
        self.launcher.listed.append((params, self.spec.session))
        if self.launcher.list_answer != "auto":
            return self.launcher.list_answer
        found = [entry for entry in self.launcher.listing if params.get("cwd") in (None, entry.get("cwd"))]
        start = int(params.get("cursor") or 0)
        result = {"sessions": copy.deepcopy(found[start:start + self.launcher.list_page])}
        if start + self.launcher.list_page < len(found):
            result["nextCursor"] = str(start + self.launcher.list_page)
        return "result", result

    def fork(self, frame):
        self.launcher.forks.append((frame["params"], self.spec.session))
        if self.launcher.fork_answer is not None:
            return self.launcher.fork_answer
        new = f"fork-{next(self.launcher.ids)}"
        return "result", {"sessionId": new, "modes": copy.deepcopy(self.launcher.modes), "configOptions": copy.deepcopy(self.launcher.options)}


class FakeLauncher:
    def __init__(self):
        self.procs, self.ids, self.created = [], itertools.count(1), []
        self.caps = {"loadSession": True, "promptCapabilities": {"image": True, "audio": False, "embeddedContext": True},
                     "sessionCapabilities": {"resume": {}}}
        self.init = {"protocolVersion": 1, "agentCapabilities": self.caps, "authMethods": [],
                     "agentInfo": {"name": "fake", "version": "9.9"}}
        self.modes = {"currentModeId": "default", "availableModes": [{"id": "default", "name": "Default"}, {"id": "plan", "name": "Plan"}]}
        self.options = [{"id": "model", "name": "Model", "type": "select", "currentValue": "a", "options": []},
                        {"id": "flag", "name": "Flag", "type": "boolean", "currentValue": False}]
        self.new_error = self.load_error = self.resume_error = None
        self.hang = set()  # revival methods ("session/resume", "session/load") the adapters never answer by themselves
        self.replay = []
        self.fail_next = None
        self.lock = threading.Lock()
        self.deleted = []  # (method, adapter session id, broker session id or None for a one-shot adapter) of every delete the adapters got
        self.delete_answer = ("result", {})
        # docs/ACP.md 6.7 and 6.8: what the adapters' session/list, session/load replay and session/fork do
        self.listing, self.list_page, self.list_answer, self.listed = [], 100, "auto", []  # entries {sessionId, cwd, title, updatedAt}; ("result"|"error", …) or None
        self.replay_frames = []  # (sessionUpdate, fields) a session/load sends before its answer, after `replay`
        self.loaded = []  # (params, spec.session) of every session/load
        self.load_known = None  # None: any id loads; else a set of the ids that exist
        self.forks, self.fork_answer = [], None  # (params, spec.session) of every session/fork; ("error", …) or None for an answer with a new id

    def start(self, spec):
        if self.fail_next:
            error, self.fail_next = self.fail_next, None
            raise error
        proc = FakeProc(self, spec)
        with self.lock:
            self.procs.append(proc)
        return proc

    def run_script(self, script, args, env, timeout=30, unit=None):
        """The tools probe, run here with the job user's PATH (no privilege drop on the workstation): (code, stdout, contained)."""
        self.script_runs = getattr(self, "script_runs", 0) + 1
        self.script_units = getattr(self, "script_units", []) + [unit]
        done = __import__("subprocess").run(["sh", "-c", script, "sh", *args], capture_output=True, text=True, env=env, timeout=timeout)
        return done.returncode, done.stdout, getattr(self, "script_contained", True)

    def for_session(self, session_id):
        return [p for p in self.procs if p.spec.session == session_id]


_SHIM = None
HOST_HARNESS_COMMANDS = ("agy", "codex", "claude", "omp", "pi", "vibe", "vibe-acp", "codex-acp", "claude-agent-acp", "pi-acp")


_SHIM_LOCK = threading.Lock()


def system_path():
    """A directory standing for /usr/bin and /bin with the harness commands left out, so a workstation that has agy or codex installed looks like the VM before they are.
    Built completely before it is published, under a lock: a second thread never sees a half-filled directory."""
    global _SHIM
    with _SHIM_LOCK:
        if _SHIM is None:
            shim = tempfile.mkdtemp(prefix="agentd-test-system-bin-")
            try:
                for directory in ("/bin", "/usr/bin"):
                    for name in os.listdir(directory):
                        if name not in HOST_HARNESS_COMMANDS and not os.path.lexists(os.path.join(shim, name)):
                            os.symlink(os.path.join(directory, name), os.path.join(shim, name))
            except BaseException:
                shutil.rmtree(shim, True)
                raise
            __import__("atexit").register(shutil.rmtree, shim, True)
            _SHIM = shim
        return _SHIM


class HermeticBroker(acp_broker.Broker):
    """The broker with the system directories replaced by system_path(): what the workstation has installed is never the job user's."""

    def agent_path(self):
        return [f"{self.host.user_ids()[2]}/.local/bin", system_path()]


class Host:
    USER = "agent"
    subprocess = __import__("subprocess")
    blocked = None  # a test sets a reason (or a callable giving one): the LAN guard rule says no adapter may run

    def guard_blocks(self):
        return self.blocked() if callable(self.blocked) else self.blocked

    listing = ("", 0)  # (stdout, return code) of `systemctl list-units`: the scopes the user manager still lists, a test sets it

    def __init__(self, home):
        self.home = str(home)

    def systemctl(self, *args, timeout=30):
        return __import__("types").SimpleNamespace(stdout=self.listing[0], returncode=self.listing[1])

    def user_ids(self):
        return os.getuid(), os.getgid(), self.home


class Env:
    """A broker over a temporary state directory, a fake clock and a fake launcher."""

    def __init__(self, test, state=None, launcher=None, clock=None, recommended=None, sweep_pending=False, revive_first="resume", cwd_bound=None, **limits):
        self.tmp = None
        if state is None:
            self.tmp = tempfile.TemporaryDirectory()
            test.addCleanup(self.tmp.cleanup)
            state = pathlib.Path(self.tmp.name)
        self.state, self.test, self.recommended = pathlib.Path(state), test, recommended
        self.clock = clock or FakeClock()
        self.launcher = launcher or FakeLauncher()
        self.limits = dict({"term_grace": 0.2, "start_timeout": 30}, **limits)
        self.sweep_pending, self.revive_first, self.cwd_bound = sweep_pending, revive_first, cwd_bound
        self.broker = self.make()
        test.addCleanup(self.close)

    def make(self):
        broker = HermeticBroker(self.state, Host(self.state), acp_broker.Limits(**self.limits), self.clock, self.launcher,
                                   test_mode=True, test_cmd=shlex_quote(sys.executable), recommended=self.recommended,
                                   sweep_pending=self.sweep_pending, revive_first=self.revive_first, cwd_bound=self.cwd_bound)
        broker.start(ticker=False)
        return broker

    def close(self):
        self.broker.shutdown()

    def restart_after_crash(self):
        """What a new agentd finds after a crash: a copy of the state directory as it is now."""
        copy = pathlib.Path(tempfile.mkdtemp())
        self.test.addCleanup(shutil.rmtree, copy, True)
        shutil.copytree(self.state, copy / "state", ignore=shutil.ignore_patterns(".*"))  # not the temp files of a write in progress
        return Env(self.test, copy / "state", acp_broker_launcher(), self.clock, revive_first=self.revive_first, **self.limits)

    # --- HTTP-level calls ------------------------------------------------------------------------------------------
    def api(self, method, path, body=None, query="", **kwargs):
        try:
            reply = self.broker.dispatch(method, path, query, body, **kwargs)
        except acp_broker.ApiError as error:
            return error.status, error.body()
        body = reply.body
        return reply.status, (json.loads(body) if isinstance(body, bytes) else body)

    def ok(self, method, path, body=None, query="", status=None, **kwargs):
        got, payload = self.api(method, path, body, query, **kwargs)
        self.test.assertIn(got, (status,) if status else (200, 201, 202), f"{method} {path}: {payload!r}")
        return payload

    def fails(self, method, path, body=None, query="", status=400, code=None):
        got, payload = self.api(method, path, body, query)
        self.test.assertEqual((got, payload.get("code") if code else None), (status, code), payload)
        return payload

    def create(self, harness="test-acp", ready=True, **body):
        made = self.ok("POST", "/v1/acp/sessions", dict(body, harness=harness), status=201)
        if ready:
            self.wait_state(made["id"], "idle")
        return made["id"]

    def snap(self, sid):
        return self.ok("GET", f"/v1/acp/sessions/{sid}")

    def wait_state(self, sid, *states, timeout=5):
        return wait_until(lambda: (lambda s: s if s["state"] in states else None)(self.snap(sid)), timeout,
                          f"{sid} in {states} (now {self.snap(sid)['state']})")

    def proc(self, sid, nth=-1):
        return wait_until(lambda: (self.launcher.for_session(sid) or [None])[nth], 5, "an adapter process")

    def events(self, sid, after=0, **query):
        query = "&".join([f"after={after}"] + [f"{k}={v}" for k, v in query.items()])
        return self.ok("GET", f"/v1/acp/sessions/{sid}/events", query=query)

    def all(self, sid):
        return self.events(sid, limit=1000)["events"]

    def kinds(self, sid, after=0):
        return [describe(e) for e in self.events(sid, after, limit=1000)["events"]]

    def rpc(self, sid, frame, client=CLIENT):
        return self.ok("POST", f"/v1/acp/sessions/{sid}/rpc", frame, query=f"client={client}")

    def prompt(self, sid, text="hi", request_id="p1", client=CLIENT):
        return self.rpc(sid, {"jsonrpc": "2.0", "id": request_id, "method": "session/prompt",
                              "params": {"prompt": [{"type": "text", "text": text}]}}, client)

    def cancel(self, sid, client=CLIENT):
        return self.rpc(sid, {"jsonrpc": "2.0", "method": "session/cancel", "params": {}}, client)

    def start_turn(self, sid, text="hi", request_id="p1"):
        """Send a prompt and wait until the adapter has it; returns (process, the prompt frame the adapter got). The prompt is written to the adapter
        by the broker's writer after the call returns, so a prompt an adapter already had (an earlier turn) is never taken for this one."""
        had = {id(proc): len(proc.prompts()) for proc in self.launcher.for_session(sid)}
        self.prompt(sid, text, request_id)

        def delivered():
            for proc in reversed(self.launcher.for_session(sid)):
                prompts = proc.prompts()
                if len(prompts) > had.get(id(proc), 0):
                    return proc, prompts[-1]
        return wait_until(delivered, 5, "the prompt at the adapter")

    def finish_turn(self, sid, proc, frame, stop="end_turn"):
        proc.reply(frame, {"stopReason": stop})
        self.wait_state(sid, "idle")

    def close_session(self, sid, client=CLIENT):
        return self.ok("POST", f"/v1/acp/sessions/{sid}/close", query=f"client={client}")


def acp_broker_launcher():
    return FakeLauncher()


def shlex_quote(text):
    return __import__("shlex").quote(text)


def describe(event):
    if event["kind"] == "host":
        return "host:" + event["event"]["type"]
    if event["kind"] == "update":
        return "update:" + event["msg"]["params"]["update"]["sessionUpdate"]
    return event["kind"]


def host_events(events, type_):
    return [e["event"] for e in events if e["kind"] == "host" and e["event"]["type"] == type_]


def revivals(events):
    """[how] of the `revived` host events; each one carries `seconds`, the wait for the old conversation (docs/ACP.md 9.3)."""
    found = host_events(events, "revived")
    for event in found:
        assert isinstance(event["seconds"], (int, float)) and event["seconds"] >= 0, event
    return [event["how"] for event in found]


class RedactionTest(unittest.TestCase):
    def cases(self, path):
        with open(path) as handle:
            document = json.load(handle)
        self.assertEqual(document["version"], 1)
        return document["cases"]

    def check(self, path):
        cases = self.cases(path)
        self.assertGreaterEqual(len(cases), 1)
        for case in cases:
            with self.subTest(case=case["name"]):
                out = acp_redact.redact(case["input"])
                for text in case["must_not_contain"]:
                    self.assertNotIn(text, out)
                for text in case["must_contain"]:
                    self.assertIn(text, out)

    def test_every_shared_fixture(self):
        self.assertGreaterEqual(len(self.cases(FIXTURES)), 40)
        self.check(FIXTURES)

    def test_every_extra_fixture(self):
        self.check(EXTRA_FIXTURES)

    def test_escape_sequences_inside_a_credential_do_not_hide_it_and_the_rest_keeps_its_colour(self):
        out = acp_redact.redact("\x1b[1mGH_TOKEN\x1b[0m=\x1b[31mFAKEghTokenOpaque0123\x1b[0m done")
        self.assertNotIn("FAKEghTokenOpaque0123", out)
        self.assertIn("\x1b[1mGH_TOKEN", out)
        self.assertTrue(out.endswith(" done"))

    def test_an_osc_payload_is_scanned(self):
        out = acp_redact.redact("\x1b]8;;https://x.invalid/?access_token=FAKEoscAccessToken0123\x07link\x1b]8;;\x07")
        self.assertNotIn("FAKEoscAccessToken0123", out)
        self.assertIn("link", out)

    def test_overlapping_spans_merge_into_one_mask(self):
        out = acp_redact.redact("Authorization: Bearer sk-ant-abcdefghijklmnopqrstuvwxyz0123")
        self.assertEqual(out.count("<redacted>"), 1)
        self.assertTrue(out.startswith("Authorization: Bearer "))

    def test_plain_text_and_empty_pass_through(self):
        for text in ("", "plain words", "max_tokens: 4096", "done.\n"):
            self.assertEqual(acp_redact.redact(text), text)

    def test_a_huge_string_is_handled_in_reasonable_time(self):
        text = "word " * 60000 + "token=" + "a" * 20
        started = time.monotonic()
        out = acp_redact.redact(text)
        self.assertLess(time.monotonic() - started, 5)
        self.assertTrue(out.endswith("token=<redacted>"))

    def test_the_patterns_compile_without_warnings_and_case_matches_the_java_redactor(self):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            import importlib
            importlib.reload(acp_redact)
        self.assertIn("<redacted>", acp_redact.redact("GH_TOKEN=abcdefghij"))
        self.assertIn("<redacted>", acp_redact.redact("gh_token=abcdefghij"))
        self.assertIn("<redacted>", acp_redact.redact("Authorization: token abcdefghijklm"))

    def test_every_structured_credential_case_of_the_shared_file(self):
        """Review S1-02: the value of a sensitive key is masked whatever it looks like (the app's AcpFrames.clean loads this file too)."""
        cases = self.cases(OBJECT_CASES)
        self.assertGreaterEqual(len(cases), 8)
        for case in cases:
            with self.subTest(case=case["name"]):
                frame = copy.deepcopy(case["input"])
                out = json.dumps(acp_broker.sanitize(frame, [0]))
                self.assertEqual(frame, case["input"])  # what goes to the adapter is never touched
                for text in case["absent"]:
                    self.assertNotIn(text, out)
                for text in case["present"]:
                    self.assertIn(text, out)

    def stream(self, chunks):
        stream, out = acp_redact.Stream(), b""
        for chunk in chunks:
            out += stream.feed(chunk)
        return (out + stream.finish()).decode()

    def test_the_stream_keeps_ordinary_stderr_and_flushes_a_last_line_without_a_newline(self):
        self.assertEqual(self.stream([b"starting\nlistening on 8080\n", b"done"]), "starting\nlistening on 8080\ndone\n")
        self.assertEqual(self.stream([b"max_tokens: 4096\n"]), "max_tokens: 4096\n")

    def test_the_stream_masks_a_value_that_comes_on_the_line_after_its_field_name(self):
        out = self.stream([b'"client_secret":\n  "abcdefgh12345"\nnext line\n'])
        self.assertNotIn("abcdefgh12345", out)
        self.assertTrue(out.endswith("next line\n"))


class CompactionTest(unittest.TestCase):
    """docs/ACP.md section 5.4, on hand-made events."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seq = 0

    def event(self, kind, epoch=1, **fields):
        self.seq += 1
        return {"seq": self.seq, "t": 100.0 + self.seq, "epoch": epoch, "kind": kind, **fields}

    def update(self, **update):
        event = self.event("update", msg={"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "s", "update": update}})
        event["msg"]["params"]["update"].setdefault("_meta", {})["phoneagent/seq"] = event["seq"]
        return event

    def chunk(self, text, message_id="m", kind="agent_message_chunk", epoch=1):
        event = self.update(sessionUpdate=kind, messageId=message_id, content={"type": "text", "text": text})
        event["epoch"] = epoch
        return event

    def prompt(self):
        return self.event("client", client=CLIENT, msg={"jsonrpc": "2.0", "id": f"p{self.seq}", "method": "session/prompt", "params": {}})

    def setUp(self):
        self.seq = 0

    def test_adjacent_chunks_of_one_message_merge_with_the_last_seq_and_a_folded_range(self):
        events = [self.chunk("a "), self.chunk("b "), self.chunk("c")]
        [merged] = acp_broker.compact_events(events)
        update = merged["msg"]["params"]["update"]
        self.assertEqual((merged["seq"], update["content"]["text"]), (3, "a b c"))
        self.assertEqual(update["_meta"]["phoneagent/folded"], [1, 3])
        self.assertEqual(update["_meta"]["phoneagent/seq"], 3)
        self.assertEqual(events[0]["msg"]["params"]["update"]["content"]["text"], "a ")  # the input is not changed

    # --- command output (docs/ACP.md 5.4 rule 2) and the turn boundary (rule 3) -------------------------------------------

    def tool(self, tool_id="t1", **fields):
        return self.update(sessionUpdate="tool_call", toolCallId=tool_id, title="run", kind="execute", status="in_progress", **fields)

    def output(self, data, key="terminal_output_delta", terminal="term1", tool_id="t1", **fields):
        return self.update(sessionUpdate="tool_call_update", toolCallId=tool_id, _meta={key: {"data": data, "terminal_id": terminal}}, **fields)

    @staticmethod
    def meta_of(event):
        return event["msg"]["params"]["update"]["_meta"]

    def test_command_output_chunks_append_per_terminal_and_exit_replaces(self):
        exit_one = self.update(sessionUpdate="tool_call_update", toolCallId="t1", status="completed",
                               _meta={"terminal_exit": {"exit_code": 1, "terminal_id": "term1"}})
        exit_two = self.update(sessionUpdate="tool_call_update", toolCallId="t1",
                               _meta={"terminal_exit": {"exit_code": 0, "terminal_id": "term1"}})
        events = [self.tool(), self.output("one\n"), self.output("two\n"), self.output("A", key="terminal_output", terminal="term2"),
                  self.output("three\n", key="terminal_output"), exit_one, exit_two]
        [merged] = acp_broker.compact_events(events)
        meta = self.meta_of(merged)
        self.assertEqual(meta["terminal_output_delta"], {"data": "one\ntwo\nthree\n", "terminal_id": "term1"})  # the key of its first chunk
        self.assertEqual(meta["terminal_output"], {"data": "A", "terminal_id": "term2"})  # one key per terminal
        self.assertEqual(meta["terminal_exit"], {"exit_code": 0, "terminal_id": "term1"})  # exit and info: the latest wins
        self.assertEqual((merged["seq"], merged["msg"]["params"]["update"]["status"]), (events[-1]["seq"], "completed"))  # the seq of its last update
        self.assertNotIn("phoneagent/terminal_cut", meta)
        self.assertEqual(self.meta_of(events[1])["terminal_output_delta"]["data"], "one\n")  # the input is not changed

    def test_command_output_that_the_tool_call_itself_carries_is_appended_to(self):
        events = [self.tool(_meta={"terminal_output": {"data": "first ", "terminal_id": "term1"}}), self.output("second", key="terminal_output")]
        [merged] = acp_broker.compact_events(events)
        self.assertEqual(self.meta_of(merged)["terminal_output"]["data"], "first second")

    def test_command_output_is_masked_again_over_the_concatenation(self):
        half = len(SECRET) // 2
        events = [self.tool(), self.output("token: " + SECRET[:half]), self.output(SECRET[half:] + "\n")]
        [merged] = acp_broker.compact_events(events)
        data = self.meta_of(merged)["terminal_output_delta"]["data"]
        self.assertNotIn(SECRET[10:], data)
        self.assertTrue(data.startswith("token: "))

    def test_command_output_over_the_cap_keeps_the_end_and_is_marked(self):
        lines = [f"line {n:06d}\n" for n in range(25000)]  # 300000 bytes
        [merged] = acp_broker.compact_events([self.tool()] + [self.output(line) for line in lines])
        meta = self.meta_of(merged)
        data = meta["terminal_output_delta"]["data"]
        self.assertLessEqual(len(data.encode()), acp_broker.LEAF_LIMIT)
        self.assertGreater(len(data.encode()), acp_broker.LEAF_LIMIT - 100)
        self.assertTrue("".join(lines).endswith(data))  # the END of the output, nothing from the middle
        self.assertIs(meta["phoneagent/terminal_cut"], True)
        self.seq = 0
        [merged] = acp_broker.compact_events([self.tool(), self.output("x" * 200000), self.output("y" * 200000)])  # two big chunks
        meta = self.meta_of(merged)
        self.assertEqual(len(meta["terminal_output_delta"]["data"]), acp_broker.LEAF_LIMIT)
        self.assertTrue(meta["terminal_output_delta"]["data"].endswith("y" * 1000))
        self.assertIs(meta["phoneagent/terminal_cut"], True)

    def test_a_tool_call_announced_again_keeps_the_output_merged_so_far(self):
        first, second = acp_broker.compact_events([self.tool(), self.output("a"), self.output("b"), self.tool(), self.output("c")])
        self.assertEqual((self.meta_of(first)["terminal_output_delta"]["data"], self.meta_of(second)["terminal_output_delta"]["data"]), ("ab", "c"))

    def host(self, type_, **fields):
        return self.event("host", event={"type": type_, **fields})

    def test_a_queued_prompt_starts_no_turn_and_the_turn_started_of_a_queued_prompt_does(self):
        plan = lambda text: self.update(sessionUpdate="plan", entries=[{"content": text, "priority": "medium", "status": "pending"}])
        queued = self.event("client", client=CLIENT, queued=True,
                            msg={"jsonrpc": "2.0", "id": "q", "method": "session/prompt", "params": {}})
        events = [self.prompt(), plan("A"), queued, plan("B"), self.host("turn_ended", request_id="p1", stop_reason="end_turn"),
                  self.host("turn_started", request_id="q", from_queue=True), plan("C")]
        kept = [e["msg"]["params"]["update"]["entries"][0]["content"] for e in acp_broker.compact_events(events) if update_kind(e) == "plan"]
        self.assertEqual(kept, ["B", "C"])  # A and B are in one turn (the queued prompt does not split it), C is in the next
        for event in events:
            self.assertEqual(acp_broker.starts_turn(event), event is events[0] or event is events[5])

    def test_different_message_ids_kinds_epochs_and_non_text_stay_apart(self):
        image = self.update(sessionUpdate="agent_message_chunk", messageId="m", content={"type": "image", "data": "AA", "mimeType": "image/png"})
        events = [self.chunk("a", "m1"), self.chunk("b", "m2"), self.chunk("c", "m2", kind="agent_thought_chunk"),
                  self.chunk("d", "m2", kind="agent_thought_chunk", epoch=2), image, self.chunk("e", "m")]
        out = acp_broker.compact_events(events)
        self.assertEqual(len(out), 6)  # c and d are the same kind and id but in two epochs: nothing merges
        events = [self.chunk("a", "m1"), self.chunk("b", "m1")]
        events[0]["msg"]["params"]["update"].pop("messageId")
        events[1]["msg"]["params"]["update"].pop("messageId")
        self.assertEqual(len(acp_broker.compact_events(events)), 1)  # both without a message id merge

    def test_tool_call_updates_merge_into_the_tool_call_at_the_last_seq(self):
        call = self.update(sessionUpdate="tool_call", toolCallId="t1", title="tool", status="pending", kind="edit")
        mid = self.chunk("between")
        first = self.update(sessionUpdate="tool_call_update", toolCallId="t1", status="in_progress")
        second = self.update(sessionUpdate="tool_call_update", toolCallId="t1", status="completed", content=[{"type": "content"}])
        other = self.update(sessionUpdate="tool_call_update", toolCallId="t2", status="failed")  # no tool_call: stays
        out = acp_broker.compact_events([call, mid, first, second, other])
        self.assertEqual([e["seq"] for e in out], [mid["seq"], second["seq"], other["seq"]])
        merged = out[1]["msg"]["params"]["update"]
        self.assertEqual((merged["sessionUpdate"], merged["status"], merged["title"], merged["kind"]), ("tool_call", "completed", "tool", "edit"))
        self.assertEqual(merged["content"], [{"type": "content"}])
        self.assertEqual(merged["_meta"]["phoneagent/seq"], second["seq"])

    def test_only_the_latest_of_a_state_update_kind_stays_within_a_turn(self):
        events = [self.update(sessionUpdate="plan", entries=[1]), self.update(sessionUpdate="usage_update", used=1),
                  self.prompt(),
                  self.update(sessionUpdate="plan", entries=[2]), self.update(sessionUpdate="plan", entries=[3]),
                  self.update(sessionUpdate="usage_update", used=2), self.update(sessionUpdate="current_mode_update", currentModeId="a"),
                  self.update(sessionUpdate="current_mode_update", currentModeId="b"), self.update(sessionUpdate="x_unknown", n=1),
                  self.update(sessionUpdate="x_unknown", n=2)]
        out = acp_broker.compact_events(events)
        got = [(describe(e), e["msg"]["params"]["update"].get("entries") or e["msg"]["params"]["update"].get("used")
                or e["msg"]["params"]["update"].get("currentModeId") or e["msg"]["params"]["update"].get("n") if e["kind"] == "update" else "")
               for e in out]
        self.assertEqual(got, [("update:plan", [1]), ("update:usage_update", 1), ("client", ""), ("update:plan", [3]),
                               ("update:usage_update", 2), ("update:current_mode_update", "b"), ("update:x_unknown", 1),
                               ("update:x_unknown", 2)])  # unknown kinds are never dropped

    def test_requests_and_host_events_keep_their_place(self):
        events = [self.chunk("x")]
        request = self.event("request", msg={"jsonrpc": "2.0", "id": "a1", "method": "session/request_permission", "params": {}})
        events += [request, self.chunk("y")]
        resolved = self.event("host", event={"type": "request_resolved", "request_id": "a1"})
        events.append(resolved)
        self.assertEqual([e["seq"] for e in acp_broker.compact_events(events)], [1, 2, 3, 4])

    def test_merged_text_is_redacted_again(self):
        events = [self.chunk("the key is " + SECRET[:17]), self.chunk(SECRET[17:] + " ok")]
        [merged] = acp_broker.compact_events(events)
        text = merged["msg"]["params"]["update"]["content"]["text"]
        self.assertEqual(text, "the key is <redacted> ok")

    def test_a_pem_key_whose_body_comes_in_later_chunks_is_masked_in_the_transcript_but_not_live(self):
        body = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7FAKE"
        parts = ["Here is the key:\n-----BEGIN RSA PRIVATE KEY-----\n", body + "\n", "LINE2bodyZZZZ0123456789\n-----END RSA PRIVATE KEY-----\n", "done"]
        live = [acp_redact.redact(part) for part in parts]  # what each leaf is when it arrives (docs/ACP.md section 10, known gap)
        self.assertIn(body, "".join(live))
        events = []
        for part, text in zip(parts, live):  # the broker marks a leaf that ends inside a PEM block
            event = self.chunk(text)
            if acp_redact.pem_open(part):
                event["msg"]["params"]["update"]["_meta"]["phoneagent/pem_open"] = True
            events.append(event)
        [merged] = acp_broker.compact_events(events)
        text = merged["msg"]["params"]["update"]["content"]["text"]
        self.assertEqual(text.count("<redacted>"), 1)
        self.assertNotIn(body, text)
        self.assertNotIn("LINE2body", text)
        self.assertTrue(text.startswith("Here is the key:\n") and text.endswith("\ndone"))

    def test_compacting_a_compacted_log_changes_nothing(self):
        events = [self.chunk("a"), self.chunk("b"), self.update(sessionUpdate="tool_call", toolCallId="t", title="x", status="pending"),
                  self.update(sessionUpdate="tool_call_update", toolCallId="t", status="completed"), self.prompt(), self.chunk("z")]
        once = acp_broker.compact_events(events)
        twice = acp_broker.compact_events(once)
        self.assertEqual(once, twice)

    def test_folded_ranges_extend_when_a_compacted_chunk_meets_a_new_one(self):
        old = acp_broker.compact_events([self.chunk("a"), self.chunk("b")])
        more = self.chunk("c")
        [merged] = acp_broker.compact_events(old + [more])
        self.assertEqual(merged["msg"]["params"]["update"]["_meta"]["phoneagent/folded"], [1, 3])

    def test_a_merged_text_stops_growing_at_the_limit(self):
        """Review S4-03: six adjacent chunks of 50000 characters were one event of 300000; now no event is over the limit."""
        out = acp_broker.compact_events([self.chunk("x" * 50000) for _ in range(6)])
        sizes = [len(e["msg"]["params"]["update"]["content"]["text"]) for e in out]
        self.assertTrue(all(size <= acp_broker.MERGED_TEXT_LIMIT for size in sizes), sizes)
        self.assertEqual((sum(sizes), out[-1]["seq"]), (300000, 6))
        half = acp_broker.MERGED_TEXT_LIMIT // 2
        self.assertEqual(len(acp_broker.compact_events([self.chunk("a" * half), self.chunk("b" * half)])), 1)  # exactly the limit folds
        self.assertEqual(len(acp_broker.compact_events([self.chunk("a" * half), self.chunk("b" * (half + 1))])), 2)  # one more does not

    def test_tool_updates_carry_extension_metadata_nulls_and_a_folded_range(self):
        """Review S4-12: supplied fields replace (a null too), _meta merges key by key, and the fold is recorded."""
        call = self.update(sessionUpdate="tool_call", toolCallId="t1", title="tool", status="pending", rawOutput="old")
        call["msg"]["params"]["update"]["_meta"]["x/note"] = "first"
        step = self.update(sessionUpdate="tool_call_update", toolCallId="t1", status="completed", rawOutput=None, content=[{"a": 1}])
        step["msg"]["params"]["update"]["_meta"].update({"x/note": "second", "x/new": 1, "phoneagent/truncated": True})
        [merged] = acp_broker.compact_events([call, step])
        update = merged["msg"]["params"]["update"]
        self.assertEqual((update["status"], update["title"], update["content"]), ("completed", "tool", [{"a": 1}]))
        self.assertIn("rawOutput", update)
        self.assertIsNone(update["rawOutput"])
        self.assertEqual(update["_meta"], {"phoneagent/seq": 2, "phoneagent/folded": [1, 2], "x/note": "second", "x/new": 1,
                                           "phoneagent/truncated": True})
        third = self.update(sessionUpdate="tool_call_update", toolCallId="t1", status="failed")
        [again] = acp_broker.compact_events([merged, third])  # a later update extends the folded range
        self.assertEqual(again["msg"]["params"]["update"]["_meta"]["phoneagent/folded"], [1, 3])

    def test_a_tool_update_with_an_unhashable_missing_or_foreign_id_is_kept_not_merged(self):
        """Review S4-11: toolCallId [] made compaction raise TypeError, and with it every transcript request."""
        events = [self.update(sessionUpdate="tool_call", toolCallId="t", title="x", status="pending"),
                  self.update(sessionUpdate="tool_call_update", toolCallId=[], status="completed"),
                  self.update(sessionUpdate="tool_call_update", toolCallId={"a": 1}, status="completed"),
                  self.update(sessionUpdate="tool_call_update", status="completed"),
                  self.update(sessionUpdate="tool_call", toolCallId=[1], title="y"),
                  self.update(sessionUpdate="tool_call_update", toolCallId=7, status="completed")]
        self.assertEqual([e["seq"] for e in acp_broker.compact_events(events)], [1, 2, 3, 4, 5, 6])


def update_kind(event):
    update = acp_broker.update_of(event)
    return update.get("sessionUpdate") if update else None


class BrokerTest(unittest.TestCase):
    def env(self, **limits):
        return Env(self, **limits)

    # --- start, state machine ----------------------------------------------------------------------------------

    def test_create_starts_an_adapter_with_the_handshake_and_reaches_idle(self):
        env = self.env()
        sid = env.create(title="t")
        snap = env.snap(sid)
        self.assertEqual((snap["state"], snap["epoch"], snap["attention"]), ("idle", 1, "none"))
        proc = env.proc(sid)
        self.assertEqual(proc.methods(), ["initialize", "session/new"])
        init = proc.sent[0]
        self.assertEqual(init["params"]["protocolVersion"], 1)
        self.assertEqual(init["params"]["clientInfo"]["name"], "phoneagent-broker")
        caps = init["params"]["clientCapabilities"]
        self.assertNotIn("fs", caps)
        self.assertIs(caps["terminal"], False)
        self.assertEqual(caps["elicitation"], {"form": {}, "url": {}})
        self.assertEqual(caps["session"], {"notices": {}, "compaction": {}, "configOptions": {"boolean": {}}})
        new = proc.sent[1]["params"]
        self.assertEqual(new["mcpServers"], [])
        self.assertEqual(new["cwd"], str(env.broker.sessions[sid].work))
        self.assertEqual(proc.spec.unit, f"agentd-acp-{sid}-1.scope")
        self.assertEqual(proc.spec.cwd, str(env.broker.sessions[sid].work))
        self.assertEqual(proc.spec.env["PHONEAGENT_SESSION"], sid)
        self.assertEqual([k for k in proc.spec.env if k not in ("PATH", "BROWSER", "AGENT_BROWSER_CDP", "PHONEAGENT_SESSION")], [])
        self.assertTrue(proc.spec.env["PATH"].startswith(str(env.state) + "/.local/bin:"))
        self.assertEqual(snap["adapter"], {"name": "fake", "version": "9.9", "pid_alive": True, "asks_permission": True,
                                           "enforces_modes": True, "protection_note": None, "deletes_harness_copy": False,
                                       "can_import": False, "can_fork": False, "limit_note": None})
        self.assertEqual(snap["acp"]["session_id"], "acp-1")
        self.assertEqual(snap["modes"]["currentModeId"], "default")
        self.assertEqual(env.kinds(sid), ["host:session_created", "host:adapter_started", "host:session_ready"])
        self.assertEqual(env.events(sid)["head"], 3)

    def test_client_capabilities_follow_the_features(self):
        env = self.env()
        sid = env.create(features={"elicitation_form": False, "elicitation_url": False, "boolean_options": False})
        caps = env.proc(sid).sent[0]["params"]["clientCapabilities"]
        self.assertNotIn("elicitation", caps)
        self.assertEqual(caps["session"], {"notices": {}, "compaction": {}})

    def test_the_harness_must_be_available(self):
        env = self.env()
        env.fails("POST", "/v1/acp/sessions", {"harness": "codex"}, code="unknown_harness")
        env.fails("POST", "/v1/acp/sessions", {"harness": "agy"}, code="unknown_harness")
        env.fails("POST", "/v1/acp/sessions", {"harness": "nope"}, code="unknown_harness")

    def test_a_paused_harness_is_refused_like_an_unknown_one_and_says_so(self):
        """Owner decision D65: Oh My Pi is paused. Its adapter being installed changes nothing: no route offers or runs it."""
        self.assertEqual(acp_broker.PAUSED_HARNESSES, {"omp"})
        env = self.env()
        for route, body, query in (("POST /v1/acp/sessions", {"harness": "omp"}, ""), ("POST /v1/acp/signins/check", {"harness": "omp"}, ""),
                                   ("GET /v1/acp/harness-sessions", None, "harness=omp")):
            method, path = route.split()
            payload = env.fails(method, path, body, query, status=400, code="unknown_harness")
            self.assertIn("paused", payload["error"], route)
        self.assertEqual(env.fails("POST", "/v1/acp/sessions", {"harness": "nope"}, code="unknown_harness")["error"], "unknown harness")
        self.assertNotIn("omp", {h["name"] for h in env.ok("GET", "/v1/acp/harnesses")["harnesses"]})
        for table in (acp_broker.ACP_ADAPTERS, acp_broker.ACP_NEEDS, acp_broker.ACP_PROTECTION, acp_broker.SIGNIN_SCRIPTS, acp_broker.SIGNIN_HOW,
                      acp_broker.CWD_BOUND):
            self.assertNotIn("omp", table)
        self.assertNotIn("omp", acp_broker.TOOL_SCRIPT.split("for c in ")[2].split(";")[0].split())  # the version probe does not run it

    def test_a_wrong_protocol_version_fails_the_session(self):
        env = self.env()
        env.launcher.init = dict(env.launcher.init, protocolVersion=2)
        sid = env.create(ready=False)
        snap = env.wait_state(sid, "failed")
        self.assertEqual(snap["error"]["code"], "unsupported_protocol")
        self.assertTrue(env.proc(sid).exit_event.wait(WAIT_FLOOR))  # the adapter is stopped
        wait_until(lambda: not env.broker.live, 2, "the slot to be free")

    def test_auth_required_at_initialize_and_at_session_new(self):
        env = self.env()
        env.launcher.init = None
        env.launcher.init = {"protocolVersion": 1, "agentCapabilities": {}, "authMethods": [{"id": "x", "name": "x"}]}
        env.launcher.new_error = {"code": -32000, "message": "Authentication required"}
        sid = env.create(ready=False)
        snap = env.wait_state(sid, "failed")
        self.assertEqual((snap["error"]["code"], snap["attention"]), ("auth_required", "none"))
        self.assertEqual(env.snap(sid)["state"], "failed")
        env.launcher.new_error = {"code": -32603, "message": "Internal failure sk-ant-abcdefghijklmnopqrstuvwxyz0123"}
        sid = env.create(ready=False)
        snap = env.wait_state(sid, "failed")
        self.assertEqual(snap["error"]["code"], "adapter_start_failed")
        self.assertNotIn("sk-ant", json.dumps(snap))  # never the adapter's own text

    def test_the_start_times_out(self):
        env = self.env(start_timeout=10)
        env.launcher.init = None
        sid = env.create(ready=False)
        proc = env.proc(sid)
        proc.auto["initialize"] = lambda f: None  # never answers
        env.clock.advance(11)
        snap = env.wait_state(sid, "failed")
        self.assertEqual(snap["error"]["code"], "adapter_start_timeout")
        self.assertTrue(proc.exit_event.wait(WAIT_FLOOR))

    def test_a_process_that_cannot_start_fails_the_session(self):
        env = self.env()
        env.launcher.fail_next = OSError("no such file")
        sid = env.create(ready=False)
        snap = env.wait_state(sid, "failed")
        self.assertEqual(snap["error"]["code"], "adapter_start_failed")
        wait_until(lambda: env.broker.live == set(), what="the broker to drop the adapter from live (it does so after publishing the state)")

    def test_an_adapter_that_exits_while_starting_fails_the_session(self):
        env = self.env()
        real = env.launcher.start
        env.launcher.start = lambda spec: (lambda p: (p.auto.update({"session/new": lambda f: None}), p)[1])(real(spec))  # set before the broker writes
        sid = env.create(ready=False)
        proc = env.proc(sid)
        wait_until(lambda: proc.requests, 5, "session/new")
        proc.finish(7)
        snap = env.wait_state(sid, "failed")
        self.assertEqual(snap["error"]["code"], "adapter_start_failed")

    def test_config_is_applied_in_the_adapters_order_with_the_mode_fallback(self):
        env = self.env()
        sid = env.create(config={"flag": True, "model": "b", "mode": "plan", "nope": "x"})
        proc = env.proc(sid)
        sent = [(f["method"], f["params"].get("configId") or f["params"].get("modeId"), f["params"].get("value"), f["params"].get("type"))
                for f in proc.sent if f.get("method") in ("session/set_config_option", "session/set_mode")]
        self.assertEqual(sent, [("session/set_config_option", "model", "b", None), ("session/set_config_option", "flag", True, "boolean"),
                                ("session/set_mode", "plan", None, None)])
        self.assertEqual([h["id"] for h in host_events(env.all(sid), "config_failed")], ["nope"])
        self.assertEqual(env.snap(sid)["modes"]["currentModeId"], "plan")

    def test_a_refused_config_option_is_an_event_not_a_failure(self):
        env = self.env()
        env.launcher.options = [{"id": "model", "name": "Model", "type": "select", "currentValue": "a", "options": []}]
        real = FakeLauncher.start

        def start(spec):  # the refusal is in place before the handshake can reach it
            proc = real(env.launcher, spec)
            proc.auto["session/set_config_option"] = lambda f: ("error", {"code": -32602, "message": "bad value"})
            return proc
        env.launcher.start = start
        sid = env.create(ready=False, config={"model": "x"})
        env.wait_state(sid, "idle")
        self.assertEqual([h["id"] for h in host_events(env.all(sid), "config_failed")], ["model"])

    # --- turns -----------------------------------------------------------------------------------------------------

    def test_a_prompt_turn_in_order_with_the_response_after_the_updates(self):
        env = self.env()
        sid = env.create()
        env.ok("POST", f"/v1/acp/sessions/{sid}/attach", {"client": CLIENT, "name": "Pixel"})
        reply = env.prompt(sid, "hello", "p1")
        proc = env.proc(sid)
        frame = wait_until(lambda: (proc.prompts() or [None])[-1], 5, "the prompt")
        self.assertEqual(frame["params"]["sessionId"], "acp-1")  # the adapter's id, whatever the phone sent
        self.assertEqual(frame["params"]["prompt"], [{"type": "text", "text": "hello"}])
        self.assertIsInstance(frame["id"], int)
        self.assertNotEqual(frame["id"], "p1")  # the broker's own id
        self.assertEqual(env.snap(sid)["state"], "running")
        self.assertEqual(env.snap(sid)["turn"]["request_id"], "p1")
        proc.chunk("one ")
        proc.chunk("two")
        proc.reply(frame, {"stopReason": "end_turn", "usage": {"inputTokens": 3}})
        snap = env.wait_state(sid, "idle")
        events = env.all(sid)
        tail = [describe(e) for e in events][-6:]
        self.assertEqual(tail, ["client", "host:turn_started", "update:agent_message_chunk", "update:agent_message_chunk", "response",
                                "host:turn_ended"])
        response = events[-2]["msg"]
        self.assertEqual((response["id"], response["result"]["stopReason"]), ("p1", "end_turn"))  # the phone's id
        self.assertEqual(snap["last_turn"]["stop_reason"], "end_turn")
        self.assertEqual(snap["last_turn"]["usage"], {"inputTokens": 3})
        self.assertEqual(snap["last_turn"]["seq"], reply["seq"])
        self.assertIsNone(snap["turn"])
        for event in events:
            if event["kind"] == "update":
                self.assertEqual(event["msg"]["params"]["update"]["_meta"]["phoneagent/seq"], event["seq"])
        self.assertEqual([e["seq"] for e in events], list(range(1, len(events) + 1)))

    def test_an_error_response_ends_the_turn_with_stop_reason_error(self):
        env = self.env()
        sid = env.create()
        proc, frame = env.start_turn(sid)
        proc.reply(frame, error={"code": -32603, "message": "model overloaded"})
        snap = env.wait_state(sid, "idle")
        self.assertEqual(snap["last_turn"]["stop_reason"], "error")
        self.assertEqual(snap["last_turn"]["error"], {"code": -32603, "message": "model overloaded"})
        self.assertEqual([e for e in env.all(sid) if e["kind"] == "response"][0]["msg"]["error"]["code"], -32603)

    def test_a_prompt_while_a_turn_runs_is_queued_and_never_sent_beside_it(self):
        env = self.env()
        sid = env.create()
        proc, first = env.start_turn(sid)
        got = env.prompt(sid, "x", "p2")
        self.assertEqual((got["queued"], got["position"]), (True, 1))
        self.assertEqual(len(proc.prompts()), 1)  # the adapter has one prompt, not two

    def test_phone_ids_are_idempotency_keys_for_24_hours(self):
        env = self.env()
        sid = env.create()
        frame = {"jsonrpc": "2.0", "id": 5, "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}]}}
        first = env.rpc(sid, frame)
        again = env.rpc(sid, frame)
        self.assertEqual(again, {"accepted": True, "seq": first["seq"], "replayed": True})
        env.fails("POST", f"/v1/acp/sessions/{sid}/rpc", dict(frame, params={"prompt": [{"type": "text", "text": "y"}]}),
                  query=f"client={CLIENT}", status=422, code="id_reused")
        wait_until(lambda: env.proc(sid).prompts(), 5, "prompt")  # the writer thread sends it
        self.assertEqual(len(env.proc(sid).prompts()), 1)  # nothing was sent twice
        env.clock.advance(24 * 3600 + 1)
        env.broker.tick()
        self.assertEqual(len(env.broker.sessions[sid].rpc_ids), 0)

    def test_the_last_256_ids_are_kept(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        for number in range(260):
            env.rpc(sid, {"jsonrpc": "2.0", "id": number, "method": "session/set_mode", "params": {"modeId": "plan"}})
            wait_until(lambda: not env.broker.sessions[sid].lc.adapter.calls, 5, "the answer")  # at most 16 may wait (S2-08)
        self.assertEqual(len(env.broker.sessions[sid].rpc_ids), 256)
        self.assertEqual(env.rpc(sid, {"jsonrpc": "2.0", "id": 259, "method": "session/set_mode", "params": {"modeId": "plan"}})["replayed"], True)
        self.assertNotIn("replayed", env.rpc(sid, {"jsonrpc": "2.0", "id": 0, "method": "session/set_mode", "params": {"modeId": "plan"}}))

    def test_unsupported_content_and_methods(self):
        env = self.env()
        sid = env.create()
        send = lambda frame: env.fails("POST", f"/v1/acp/sessions/{sid}/rpc", frame, query=f"client={CLIENT}", code=frame["code"]) \
            if False else env.api("POST", f"/v1/acp/sessions/{sid}/rpc", frame, f"client={CLIENT}")
        prompt = lambda blocks, id_="x": {"jsonrpc": "2.0", "id": id_, "method": "session/prompt", "params": {"prompt": blocks}}
        self.assertEqual(send(prompt([]))[1]["code"], "bad_request")
        self.assertEqual(send(prompt([{"type": "audio", "data": "AA", "mimeType": "audio/wav"}], "a"))[1]["code"], "unsupported_content")
        self.assertEqual(send(prompt([{"type": "nonsense"}], "b"))[1]["code"], "unsupported_content")
        self.assertEqual(send(prompt(["text"], "c"))[1]["code"], "unsupported_content")
        for method in ("session/new", "session/load", "fs/read_text_file", "authenticate", "$/cancel_request"):
            self.assertEqual(send({"jsonrpc": "2.0", "id": "m", "method": method})[1]["code"], "unsupported_method", method)
            self.assertEqual(send({"jsonrpc": "2.0", "method": method})[1]["code"], "unsupported_method", method)
        self.assertEqual(send({"jsonrpc": "2.0", "id": "q", "method": "session/prompt", "params": {"prompt": [
            {"type": "image", "data": "AA", "mimeType": "image/png"}, {"type": "resource", "resource": {}}]}})[0], 202)

    def test_a_cap_less_adapter_takes_only_text_and_links(self):
        env = self.env()
        env.launcher.caps.clear()
        sid = env.create()
        got, body = env.api("POST", f"/v1/acp/sessions/{sid}/rpc", {"jsonrpc": "2.0", "id": "i", "method": "session/prompt", "params": {
            "prompt": [{"type": "image", "data": "AA", "mimeType": "image/png"}]}}, f"client={CLIENT}")
        self.assertEqual((got, body["code"]), (400, "unsupported_content"))
        got, body = env.api("POST", f"/v1/acp/sessions/{sid}/rpc", {"jsonrpc": "2.0", "id": "j", "method": "session/prompt", "params": {
            "prompt": [{"type": "resource_link", "uri": "file:///a", "name": "a"}]}}, f"client={CLIENT}")
        self.assertEqual(got, 202)

    def test_set_mode_and_config_are_forwarded_and_update_the_snapshot(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        env.rpc(sid, {"jsonrpc": "2.0", "id": "m1", "method": "session/set_mode", "params": {"modeId": "plan", "sessionId": "ignored"}})
        wait_until(lambda: [f for f in proc.sent if f.get("method") == "session/set_mode" and f["params"]["modeId"] == "plan"], 5)
        sent = [f for f in proc.sent if f.get("method") == "session/set_mode"][-1]
        self.assertEqual(sent["params"]["sessionId"], "acp-1")
        wait_until(lambda: env.snap(sid)["modes"]["currentModeId"] == "plan", 5)
        events = env.all(sid)
        self.assertEqual([e["msg"] for e in events if e["kind"] == "response"], [{"jsonrpc": "2.0", "id": "m1", "result": {}}])
        env.launcher.options = [{"id": "model", "name": "Model", "type": "select", "currentValue": "z", "options": []}]
        env.rpc(sid, {"jsonrpc": "2.0", "id": "m2", "method": "session/set_config_option", "params": {"configId": "model", "value": "z"}})
        wait_until(lambda: env.snap(sid)["config_options"][0]["currentValue"] == "z", 5)
        env.fails("POST", f"/v1/acp/sessions/{sid}/rpc", {"jsonrpc": "2.0", "id": "m3", "method": "session/set_mode", "params": {}},
                  query=f"client={CLIENT}", code="bad_request")
        env.close_session(sid)
        env.fails("POST", f"/v1/acp/sessions/{sid}/rpc", {"jsonrpc": "2.0", "id": "m4", "method": "session/set_mode",
                                                          "params": {"modeId": "plan"}}, query=f"client={CLIENT}", status=409, code="not_ready")

    def test_mode_and_config_updates_from_the_adapter_change_the_snapshot_and_title(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        proc.update("current_mode_update", currentModeId="plan")
        proc.update("config_option_update", configOptions=[{"id": "model", "name": "M", "type": "select", "currentValue": "q", "options": []}])
        proc.update("session_info_update", title="  A fine title  ")
        wait_until(lambda: env.snap(sid)["title"] == "A fine title", 5)
        snap = env.snap(sid)
        self.assertEqual(snap["modes"]["currentModeId"], "plan")
        self.assertEqual(snap["config_options"][0]["currentValue"], "q")
        self.assertEqual(host_events(env.all(sid), "title"), [{"type": "title", "title": "A fine title"}])

    def test_unknown_updates_are_kept_unchanged(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        proc.update("x_never_seen", payload={"a": [1, 2]}, _meta={"vendor": True})
        wait_until(lambda: env.snap(sid)["head"] > 3, 5)
        update = [e for e in env.all(sid) if e["kind"] == "update"][0]["msg"]["params"]["update"]
        self.assertEqual(update["payload"], {"a": [1, 2]})
        self.assertEqual(update["_meta"]["vendor"], True)
        self.assertIn("phoneagent/seq", update["_meta"])

    def test_the_replay_of_session_load_is_discarded(self):
        env = self.env(revive_first="load")
        env.launcher.replay = ["old one", "old two"]
        sid = env.create()
        env.close_session(sid)
        wait_until(lambda: env.proc(sid).exit_event.is_set(), 5)
        env.prompt(sid, "again", "p9")
        wait_until(lambda: len(env.launcher.for_session(sid)) == 2 and env.launcher.for_session(sid)[1].prompts(), 5, "revival")
        text = json.dumps(env.all(sid))
        self.assertNotIn("old one", text)
        self.assertEqual(revivals(env.all(sid)), ["load"])

    # --- pending requests ----------------------------------------------------------------------------------------

    def ask(self, env, sid, adapter_id=900, **kwargs):
        proc = env.proc(sid)
        proc.ask(adapter_id, **kwargs)
        wait_until(lambda: env.snap(sid)["pending"], 5, "the pending request")
        return proc, env.snap(sid)

    def test_a_permission_request_is_pending_and_answered_once(self):
        env = self.env()
        sid = env.create()
        proc, frame = env.start_turn(sid)
        proc, snap = self.ask(env, sid)
        entry = snap["pending"][0]
        self.assertEqual((snap["state"], snap["attention"], entry["request_id"], entry["kind"]), ("requires_action", "permission", "a1", "permission"))
        self.assertEqual(entry["expires"], entry["since"] + 86400)
        self.assertEqual(entry["frame"]["id"], "a1")  # the adapter's own id (900) is not shown
        self.assertEqual(env.all(sid)[-1]["msg"]["id"], "a1")
        env.fails("POST", f"/v1/acp/sessions/{sid}/rpc", {"jsonrpc": "2.0", "id": "a1", "result": {"outcome": {"outcome": "selected", "optionId": "zzz"}}},
                  query=f"client={CLIENT}", code="bad_option")
        answer = {"jsonrpc": "2.0", "id": "a1", "result": {"outcome": {"outcome": "selected", "optionId": "allow"}}}
        env.rpc(sid, answer)
        reply = wait_until(lambda: proc.answers, 5, "the answer at the adapter")[0]
        self.assertEqual(reply, {"jsonrpc": "2.0", "id": 900, "result": {"outcome": {"outcome": "selected", "optionId": "allow"}}})
        env.fails("POST", f"/v1/acp/sessions/{sid}/rpc", answer, query=f"client={CLIENT}", status=409, code="already_answered")
        other = dict(answer, result={"outcome": {"outcome": "selected", "optionId": "deny"}})
        env.fails("POST", f"/v1/acp/sessions/{sid}/rpc", other, query=f"client={CLIENT}", status=409, code="already_answered")
        self.assertEqual(len(proc.answers), 1)
        snap = env.snap(sid)
        self.assertEqual((snap["state"], snap["attention"], snap["pending"]), ("running", "none", []))
        resolved = host_events(env.all(sid), "request_resolved")
        self.assertEqual(resolved, [{"type": "request_resolved", "request_id": "a1", "by": CLIENT, "outcome": "allow"}])

    def test_request_ids_never_clash_across_adapters_and_epochs(self):
        env = self.env()
        sid = env.create()
        proc, frame = env.start_turn(sid)
        proc, snap = self.ask(env, sid, adapter_id=1)
        env.cancel(sid)  # answered cancelled
        env.finish_turn(sid, proc, frame, "cancelled")
        env.close_session(sid)
        wait_until(lambda: proc.exit_event.is_set(), 5)
        env.prompt(sid, "x", "p2")
        proc2 = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5, "second adapter")
        wait_until(lambda: proc2.prompts(), 5)
        proc2.ask(1)  # the same adapter id again
        wait_until(lambda: env.snap(sid)["pending"], 5)
        self.assertEqual(env.snap(sid)["pending"][0]["request_id"], "a2")

    def test_cancel_answers_pending_requests_cancelled_and_starts_the_grace(self):
        env = self.env()
        sid = env.create()
        proc, frame = env.start_turn(sid)
        proc, snap = self.ask(env, sid)
        proc.ask(901, "elicitation/create", {"mode": "form", "sessionId": "acp-1", "message": "q", "requestedSchema": {}})
        wait_until(lambda: len(env.snap(sid)["pending"]) == 2, 5)
        self.assertEqual(env.snap(sid)["attention"], "permission")
        env.cancel(sid)
        wait_until(lambda: len(proc.answers) == 2, 5, "both answers")
        self.assertEqual(sorted(json.dumps(a["result"], sort_keys=True) for a in proc.answers),
                         [json.dumps({"action": "cancel"}), json.dumps({"outcome": {"outcome": "cancelled"}})])
        wait_until(lambda: proc.notifications, 5, "the cancel at the adapter")  # the writer thread sends it
        self.assertEqual([f["method"] for f in proc.notifications], ["session/cancel"])
        self.assertEqual(proc.notifications[0]["params"], {"sessionId": "acp-1"})
        self.assertEqual([r["outcome"] for r in host_events(env.all(sid), "request_resolved")], ["cancelled", "cancelled"])
        proc.reply(frame, {"stopReason": "cancelled"})
        snap = env.wait_state(sid, "idle")
        self.assertEqual((snap["last_turn"]["stop_reason"], snap["pending"]), ("cancelled", []))

    def test_elicitation_is_a_pending_request_and_answered_by_action(self):
        env = self.env()
        sid = env.create()
        env.start_turn(sid)
        proc, snap = self.ask(env, sid, method="elicitation/create", params={"mode": "form", "sessionId": "acp-1", "message": "q",
                                                                              "requestedSchema": {"type": "object"}})
        self.assertEqual((snap["attention"], snap["pending"][0]["kind"]), ("elicitation", "elicitation"))
        env.fails("POST", f"/v1/acp/sessions/{sid}/rpc", {"jsonrpc": "2.0", "id": "a1", "result": {"action": "maybe"}},
                  query=f"client={CLIENT}", code="bad_request")
        env.rpc(sid, {"jsonrpc": "2.0", "id": "a1", "result": {"action": "accept", "content": {"x": 1}}})
        self.assertEqual(wait_until(lambda: proc.answers, 5)[0]["result"], {"action": "accept", "content": {"x": 1}})

    def test_a_url_elicitation_is_a_pending_request_and_answered_by_action(self):
        env = self.env()
        sid = env.create()
        proc, frame = env.start_turn(sid)
        proc, snap = self.ask(env, sid, method="elicitation/create", params={
            "mode": "url", "sessionId": "acp-1", "message": "sign in", "url": "https://x.invalid/auth?s=1", "elicitationId": "e-7"})
        entry = snap["pending"][0]
        self.assertEqual((snap["state"], snap["attention"], entry["request_id"], entry["kind"]), ("requires_action", "elicitation", "a1", "elicitation"))
        self.assertEqual(entry["expires"], entry["since"] + 86400)
        self.assertEqual({k: entry["frame"]["params"][k] for k in ("mode", "url", "elicitationId", "message")},
                         {"mode": "url", "url": "https://x.invalid/auth?s=1", "elicitationId": "e-7", "message": "sign in"})
        env.rpc(sid, {"jsonrpc": "2.0", "id": "a1", "result": {"action": "accept"}})
        self.assertEqual(wait_until(lambda: proc.answers, 5)[0], {"jsonrpc": "2.0", "id": 900, "result": {"action": "accept"}})
        self.assertEqual(host_events(env.all(sid), "request_resolved"),
                         [{"type": "request_resolved", "request_id": "a1", "by": CLIENT, "outcome": "accept"}])
        env.finish_turn(sid, proc, frame)
        self.assertEqual(env.snap(sid)["pending"], [])

    def test_an_elicitation_complete_notification_is_a_host_event(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        proc.emit({"jsonrpc": "2.0", "method": "elicitation/complete", "params": {"elicitationId": "e-7"}})
        proc.emit({"jsonrpc": "2.0", "method": "elicitation/complete", "params": {}})
        events = wait_until(lambda: (lambda l: l if len(l) == 2 else None)(host_events(env.all(sid), "elicitation_complete")), 5, "the events")
        self.assertEqual(events, [{"type": "elicitation_complete", "elicitation_id": "e-7"},
                                  {"type": "elicitation_complete", "elicitation_id": None}])

    def test_a_credential_shaped_completion_id_is_masked_in_the_saved_log_and_the_served_events(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        proc.emit({"jsonrpc": "2.0", "method": "elicitation/complete",
                   "params": {"elicitationId": "AKIAFAKE0FAKE0FAKE00"}})
        events = wait_until(lambda: host_events(env.all(sid), "elicitation_complete"), 5, "the event")
        self.assertEqual(len(events), 1)
        self.assertIn("<redacted>", events[0]["elicitation_id"])
        self.assertNotIn("AKIAFAKE0FAKE0FAKE00", events[0]["elicitation_id"])
        log = (env.state / "acp" / sid / "log.jsonl").read_text()
        self.assertNotIn("AKIAFAKE0FAKE0FAKE00", log)
        self.assertIn("<redacted>", log)

    def test_other_agent_requests_are_answered_method_not_found_and_not_logged(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        head = env.snap(sid)["head"]
        proc.ask(5, "fs/read_text_file", {"path": "/etc/passwd"})
        proc.ask(6, "terminal/create", {})
        wait_until(lambda: len(proc.answers) == 2, 5)
        self.assertEqual([a["error"]["code"] for a in proc.answers], [-32601, -32601])
        self.assertEqual(env.snap(sid)["head"], head)

    def test_the_request_expires_after_the_ttl_and_the_session_parks(self):
        env = self.env(pending_ttl=100)
        sid = env.create()
        proc, frame = env.start_turn(sid)
        proc, snap = self.ask(env, sid)
        env.clock.advance(99)
        env.broker.tick()
        self.assertEqual(len(env.snap(sid)["pending"]), 1)
        env.clock.advance(2)
        env.broker.tick()
        self.assertEqual(env.snap(sid)["pending"], [])
        self.assertEqual(wait_until(lambda: proc.answers, 5)[0]["result"], {"outcome": {"outcome": "cancelled"}})
        self.assertEqual([e["request_id"] for e in host_events(env.all(sid), "request_expired")], ["a1"])
        wait_until(lambda: proc.notifications, 5, "the cancel at the adapter")
        self.assertEqual([f["method"] for f in proc.notifications], ["session/cancel"])
        proc.reply(frame, {"stopReason": "cancelled"})
        snap = env.wait_state(sid, "parked")
        self.assertEqual(host_events(env.all(sid), "parked"), [{"type": "parked", "why": "expired"}])
        self.assertEqual(snap["last_turn"]["stop_reason"], "cancelled")
        self.assertTrue(proc.exit_event.wait(WAIT_FLOOR))

    def test_an_expired_request_whose_adapter_ignores_the_cancel_is_forced(self):
        env = self.env(pending_ttl=10, cancel_grace=5)
        sid = env.create()
        proc, frame = env.start_turn(sid)
        self.ask(env, sid)
        env.clock.advance(11)
        env.broker.tick()
        env.clock.advance(6)
        env.broker.tick()
        snap = env.wait_state(sid, "parked")
        self.assertEqual(snap["last_turn"]["stop_reason"], "cancelled")
        types = [describe(e) for e in env.all(sid)]
        self.assertLess(types.index("host:request_expired"), types.index("host:cancel_forced"))
        self.assertIn("expired", [h["why"] for h in host_events(env.all(sid), "parked")])

    def test_more_than_max_pending_ends_the_adapter(self):
        env = self.env(max_pending=3)
        sid = env.create()
        proc, frame = env.start_turn(sid)
        for number in range(4):
            proc.ask(100 + number)
        snap = env.wait_state(sid, "parked")
        events = env.all(sid)
        self.assertEqual(len([e for e in events if e["kind"] == "request"]), 3)
        self.assertEqual(len(host_events(events, "protocol_error")), 1)
        self.assertEqual(len(host_events(events, "request_lost")), 3)
        self.assertEqual([h["stop_reason"] for h in host_events(events, "turn_ended")], ["adapter_exited"])
        self.assertEqual(snap["pending"], [])

    def test_the_tool_call_of_a_vibe_style_request_is_filled_in_the_snapshot_only(self):
        env = self.env()
        sid = env.create()
        proc, frame = env.start_turn(sid)
        proc.update("tool_call", toolCallId="tcv", title="Run ls", kind="execute", status="pending", rawInput={"cmd": "ls"})
        proc.update("tool_call_update", toolCallId="tcv", status="in_progress")
        proc, snap = self.ask(env, sid, params={"sessionId": "acp-1", "toolCall": {"toolCallId": "tcv"},
                                                "options": [{"optionId": "ok", "name": "ok", "kind": "allow_once"}]})
        call = snap["pending"][0]["frame"]["params"]["toolCall"]
        self.assertEqual((call["title"], call["kind"], call["status"], call["rawInput"]), ("Run ls", "execute", "in_progress", {"cmd": "ls"}))
        logged = [e for e in env.all(sid) if e["kind"] == "request"][0]["msg"]["params"]["toolCall"]
        self.assertEqual(logged, {"toolCallId": "tcv"})  # the log keeps what the adapter sent

    # --- cancel, stall, close -----------------------------------------------------------------------------------

    def test_cancel_forwards_and_the_adapters_answer_ends_the_turn(self):
        env = self.env()
        sid = env.create()
        proc, frame = env.start_turn(sid)
        env.cancel(sid)
        wait_until(lambda: proc.notifications, 5)
        proc.reply(frame, {"stopReason": "cancelled"})
        snap = env.wait_state(sid, "idle")
        self.assertEqual(snap["last_turn"]["stop_reason"], "cancelled")
        self.assertNotIn("host:cancel_forced", env.kinds(sid))

    def test_a_cancel_that_is_not_answered_is_forced_after_the_grace(self):
        env = self.env(cancel_grace=30)
        sid = env.create()
        proc, frame = env.start_turn(sid)
        env.cancel(sid)
        env.clock.advance(29)
        env.broker.tick()
        self.assertEqual(env.snap(sid)["state"], "running")
        env.clock.advance(2)
        env.broker.tick()
        snap = env.snap(sid)
        self.assertEqual((snap["state"], snap["turn"], snap["last_turn"]["stop_reason"]), ("parked", None, "cancelled"))
        types = [describe(e) for e in env.all(sid)]
        self.assertEqual(types[-2:], ["host:turn_ended", "host:cancel_forced"])
        self.assertTrue(proc.exit_event.wait(WAIT_FLOOR))
        self.assertIn("TERM", proc.signals)
        wait_until(lambda: env.broker.live == set(), 5, "the slot")
        self.assertFalse(env.snap(sid)["adapter"]["pid_alive"])

    def test_term_then_kill_when_the_adapter_ignores_sigterm(self):
        env = self.env(cancel_grace=5)
        sid = env.create()
        proc, frame = env.start_turn(sid)
        proc.ignore_term = True
        env.cancel(sid)
        env.clock.advance(6)
        env.broker.tick()
        self.assertTrue(proc.exit_event.wait(WAIT_FLOOR))
        self.assertEqual(proc.signals[:2], ["TERM", "KILL"])

    def test_stall_cancels_then_forces_with_adapter_stalled(self):
        env = self.env(stall=100, cancel_grace=10)
        sid = env.create()
        proc, frame = env.start_turn(sid)
        env.clock.advance(99)
        env.broker.tick()
        self.assertEqual(proc.notifications, [])
        proc.chunk("alive")  # output resets the stall time
        wait_until(lambda: env.snap(sid)["head"] >= 6, 5)
        env.clock.advance(99)
        env.broker.tick()
        self.assertEqual(proc.notifications, [])
        env.clock.advance(2)
        env.broker.tick()
        wait_until(lambda: proc.notifications, 5, "the stall cancel")
        self.assertIn("host:stalled", env.kinds(sid))
        env.clock.advance(11)
        env.broker.tick()
        snap = env.snap(sid)
        self.assertEqual((snap["state"], snap["last_turn"]["stop_reason"]), ("parked", "adapter_stalled"))
        self.assertIn("host:cancel_forced", env.kinds(sid))

    def test_a_stalled_adapter_that_honours_the_cancel_ends_the_turn_cancelled(self):
        env = self.env(stall=10, cancel_grace=10)
        sid = env.create()
        proc, frame = env.start_turn(sid)
        env.clock.advance(11)
        env.broker.tick()
        wait_until(lambda: proc.notifications, 5)
        proc.reply(frame, {"stopReason": "cancelled"})
        snap = env.wait_state(sid, "idle")
        self.assertEqual(snap["last_turn"]["stop_reason"], "cancelled")
        self.assertIn("host:stalled", env.kinds(sid))

    def test_a_turn_waiting_for_an_answer_is_never_stalled(self):
        env = self.env(stall=10)
        sid = env.create()
        proc, frame = env.start_turn(sid)
        self.ask(env, sid)
        env.clock.advance(500)
        env.broker.tick()
        self.assertNotIn("host:stalled", env.kinds(sid))
        self.assertEqual(proc.notifications, [])

    def test_idle_park_closes_the_adapter_and_a_prompt_revives_it(self):
        env = self.env(idle_park=100)
        sid = env.create()
        proc = env.proc(sid)
        env.clock.advance(99)
        env.broker.tick()
        self.assertEqual(env.snap(sid)["state"], "idle")
        env.clock.advance(2)
        env.broker.tick()
        snap = env.snap(sid)
        self.assertEqual((snap["state"], snap["parked_at"] is not None), ("parked", True))
        self.assertEqual(host_events(env.all(sid), "parked"), [{"type": "parked", "why": "idle"}])
        self.assertTrue(proc.exit_event.wait(WAIT_FLOOR))
        env.prompt(sid, "back", "p5")
        proc2 = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5)
        self.assertEqual(proc2.spec.unit, f"agentd-acp-{sid}-2.scope")
        frame = wait_until(lambda: proc2.prompts(), 5)[-1]
        self.assertEqual(proc2.methods()[:3], ["initialize", "session/resume", "session/prompt"])
        self.assertEqual(proc2.sent[1]["params"]["sessionId"], "acp-1")
        proc2.reply(frame, {"stopReason": "end_turn"})
        snap = env.wait_state(sid, "idle")
        self.assertEqual((snap["epoch"], snap["acp"]["context_reset"]), (2, False))
        self.assertEqual(revivals(env.all(sid)), ["resume"])

    def test_a_pending_request_or_a_turn_blocks_the_idle_park(self):
        env = self.env(idle_park=10)
        sid = env.create()
        env.start_turn(sid)
        env.clock.advance(1000)
        env.broker.tick()
        self.assertNotEqual(env.snap(sid)["state"], "parked")

    def test_close_cancels_a_running_turn_then_parks(self):
        env = self.env(cancel_grace=5)
        sid = env.create()
        proc, frame = env.start_turn(sid)
        result = []
        thread = threading.Thread(target=lambda: result.append(env.close_session(sid)))
        thread.start()
        wait_until(lambda: proc.notifications, 5)
        proc.reply(frame, {"stopReason": "cancelled"})
        thread.join(5)
        self.assertEqual(result[0]["state"], "parked")
        self.assertEqual(host_events(env.all(sid), "parked"), [{"type": "parked", "why": "closed"}])
        self.assertEqual(result[0]["last_turn"]["stop_reason"], "cancelled")
        self.assertTrue(proc.exit_event.wait(WAIT_FLOOR))

    def test_close_of_a_queued_or_parked_session_and_idempotence(self):
        env = self.env(live_adapters=1)
        first = env.create()
        second = env.create(ready=False)
        self.assertIn(env.snap(second)["state"], ("queued", "starting"))
        snap = env.close_session(first)
        self.assertEqual(snap["state"], "parked")
        self.assertEqual(env.close_session(first)["state"], "parked")
        self.assertEqual(len(host_events(env.all(first), "parked")), 1)
        env.wait_state(second, "idle")
        self.assertEqual(env.close_session(second)["state"], "parked")

    def test_every_host_ended_turn_gets_one_synthesized_response_before_turn_ended(self):
        cancelled = {"stopReason": "cancelled", "_meta": {"phoneagent/synthesized": True}}

        def ended(env, sid, reason, request_id):
            events = env.all(sid)
            responses = [e for e in events if e["kind"] == "response" and e["msg"]["id"] == request_id]
            self.assertEqual(len(responses), 1, (reason, [describe(e) for e in events]))
            index = events.index(responses[0])
            self.assertEqual(events[index + 1]["event"]["type"], "turn_ended")  # recorded before turn_ended, right before it
            self.assertEqual(events[index + 1]["event"]["stop_reason"], reason)
            return responses[0]["msg"]

        # forced cancel
        env = self.env(cancel_grace=5)
        sid = env.create()
        env.start_turn(sid, request_id="f1")
        env.cancel(sid)
        env.clock.advance(6)
        env.broker.tick()
        self.assertEqual(ended(env, sid, "cancelled", "f1")["result"], cancelled)
        # stall, forced
        env = self.env(stall=10, cancel_grace=5)
        sid = env.create()
        env.start_turn(sid, request_id="s1")
        env.clock.advance(11)
        env.broker.tick()
        env.clock.advance(6)
        env.broker.tick()
        self.assertEqual(ended(env, sid, "adapter_stalled", "s1")["error"], {
            "code": -32603, "message": "the adapter stopped answering", "data": {"synthesized": True, "stop_reason": "adapter_stalled"}})
        # adapter exit mid-turn
        env = self.env()
        sid = env.create()
        proc, _ = env.start_turn(sid, request_id="x1")
        proc.finish(3)
        env.wait_state(sid, "parked")
        self.assertEqual(ended(env, sid, "adapter_exited", "x1")["error"]["data"], {"synthesized": True, "stop_reason": "adapter_exited"})
        # protocol error ends the adapter
        env = self.env(max_pending=1)
        sid = env.create()
        proc, _ = env.start_turn(sid, request_id="q1")
        proc.ask(1)
        proc.ask(2)
        env.wait_state(sid, "parked")
        self.assertEqual(ended(env, sid, "adapter_exited", "q1")["error"]["code"], -32603)
        # a prompt that never reached the adapter: cancelled while queued, closed while starting
        env = self.env(live_adapters=1)
        first = env.create()
        env.start_turn(first, request_id="b1")
        second = env.create(ready=False)
        env.prompt(second, "waits", "w1")
        env.cancel(second)
        self.assertEqual(ended(env, second, "cancelled", "w1")["result"], cancelled)
        env = self.env()
        real = env.launcher.start
        env.launcher.start = lambda spec: (lambda p: (p.auto.update({"session/new": lambda f: None}), p)[1])(real(spec))  # set before the broker writes
        sid = env.create(ready=False)
        proc = env.proc(sid)
        wait_until(lambda: proc.requests, 5)
        env.prompt(sid, "early", "c1")
        env.close_session(sid)
        self.assertEqual(ended(env, sid, "cancelled", "c1")["result"], cancelled)
        # fail(): the sign-in is needed when the session is revived
        env = self.env()
        sid = env.create()
        env.close_session(sid)
        env.launcher.resume_error = {"code": -32000, "message": "auth"}  # the default order tries resume first
        env.prompt(sid, "x", "a1")
        env.wait_state(sid, "failed")
        error = ended(env, sid, "error", "a1")["error"]
        self.assertEqual((error["code"], error["data"]), (-32000, {"synthesized": True, "stop_reason": "error", "code": "auth_required"}))

    def test_every_harness_says_what_it_enforces_in_the_listing_and_the_snapshot(self):
        env = self.env()
        entries = {h["name"]: h for h in env.ok("GET", "/v1/acp/harnesses")["harnesses"]}
        self.assertNotIn("omp", entries)  # paused (D65)
        for name in ("claude", "agy", "vibe") + tuple(n for n in entries if n.startswith("test-")):
            self.assertEqual((entries[name]["asks_permission"], entries[name]["enforces_modes"], entries[name]["protection_note"]),
                             (True, True, None), name)
        codex = entries["codex"]  # measured in the VM (codex 0.163.0): the default mode approves its own commands, read-only asks
        self.assertEqual((codex["asks_permission"], codex["enforces_modes"], codex["protection_note"]),
                         (False, True, "Codex's default mode approves its own commands after an automatic review, so it does not ask "
                                       "before it changes files; its read-only mode asks first."))
        pi = entries["pi"]  # unavailable here, still listed with its fields
        self.assertEqual((pi["asks_permission"], pi["enforces_modes"], pi["protection_note"]),
                         (False, None, "Pi does not ask before it runs tools."))
        self.assertEqual(set(acp_broker.ACP_PROTECTION), set(acp_broker.ACP_ADAPTERS))
        self.assertEqual(acp_broker.protection("pi"), {"asks_permission": False, "enforces_modes": None,
                                                       "protection_note": "Pi does not ask before it runs tools."})
        adapter = env.snap(env.create())["adapter"]
        self.assertEqual((adapter["asks_permission"], adapter["enforces_modes"], adapter["protection_note"]), (True, True, None))

    def test_recommended_config_is_listed_for_every_harness_and_filled_in_at_create(self):
        table = {"test-acp": {"model": "b"}, "codex": {"model": "gpt-6-luna"}, "omp": {"model": "openai-codex/gpt-6-luna"}}
        env = self.env(recommended=table)
        entries = {h["name"]: h for h in env.ok("GET", "/v1/acp/harnesses")["harnesses"]}
        for name, entry in entries.items():  # also the unavailable ones; {} for none
            self.assertEqual(entry["recommended_config"], table.get(name, {}), name)
        self.assertFalse(entries["codex"]["available"])
        # no config, an empty config: the recommendation is applied after session/new
        for body in ({}, {"config": {}}):
            sid = env.create(**body)
            self.assertEqual({o["id"]: o["currentValue"] for o in env.snap(sid)["config_options"]}["model"], "b")
            self.assertTrue(any(f.get("params", {}).get("configId") == "model" and f["params"]["value"] == "b"
                                for f in env.proc(sid).sent if f.get("method") == "session/set_config_option"))
        # an explicit value wins, and keys the body does not mention are still filled
        env.launcher.options = [{"id": "model", "name": "Model", "type": "select", "currentValue": "a", "options": []},
                                {"id": "flag", "name": "Flag", "type": "boolean", "currentValue": False}]
        sid = env.create(config={"model": "c", "flag": True})
        values = {o["id"]: o["currentValue"] for o in env.snap(sid)["config_options"]}
        self.assertEqual((values["model"], values["flag"]), ("c", True))

    def test_a_recommendation_the_adapter_does_not_offer_is_config_failed_and_the_session_goes_idle(self):
        env = self.env(recommended={"test-acp": {"thinking": "high"}})
        sid = env.create()
        self.assertEqual(env.snap(sid)["state"], "idle")
        self.assertEqual([(h["id"]) for h in host_events(env.all(sid), "config_failed")], ["thinking"])

    def test_without_a_table_the_test_harnesses_recommend_nothing(self):
        env = self.env()
        entries = env.ok("GET", "/v1/acp/harnesses")["harnesses"]
        self.assertTrue(all(h["recommended_config"] == {} for h in entries))
        sid = env.create()
        self.assertEqual(host_events(env.all(sid), "config_failed"), [])
        self.assertNotIn("session/set_config_option", env.proc(sid).methods())

    def test_close_while_starting_parks_and_a_later_prompt_starts_a_new_adapter(self):
        env = self.env()
        real, stuck = env.launcher.start, []

        def start(spec):
            proc = real(spec)
            if not stuck:  # only the first adapter sticks in session/new; set before the broker can write to it
                stuck.append(proc)
                proc.auto["session/new"] = lambda f: None
            return proc
        env.launcher.start = start
        sid = env.create(ready=False)
        proc = env.proc(sid)
        wait_until(lambda: proc.requests, 5, "session/new")
        env.prompt(sid, "queued while starting", "p0")
        snap = env.close_session(sid)
        self.assertEqual((snap["state"], snap["turn"], snap["last_turn"]["stop_reason"]), ("parked", None, "cancelled"))
        self.assertTrue(proc.exit_event.wait(WAIT_FLOOR))
        self.assertEqual(host_events(env.all(sid), "parked"), [{"type": "parked", "why": "closed"}])
        self.assertEqual(env.snap(sid)["state"], "parked")  # the stuck handshake thread did not undo it
        env.prompt(sid, "second try", "p1")
        second = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5)
        frame = wait_until(lambda: second.prompts(), 5)[-1]
        self.assertEqual(second.methods()[:3], ["initialize", "session/new", "session/prompt"])  # no session yet: new, not a revival
        self.assertNotIn("host:revived", env.kinds(sid))
        second.reply(frame, {"stopReason": "end_turn"})
        self.assertEqual(env.wait_state(sid, "idle")["epoch"], 2)

    # --- adapter exits, revival ----------------------------------------------------------------------------------

    def test_an_adapter_exit_mid_turn_ends_the_turn_and_parks(self):
        env = self.env()
        sid = env.create()
        proc, frame = env.start_turn(sid)
        proc.chunk("part")
        proc.finish(3)
        snap = env.wait_state(sid, "parked")
        events = env.all(sid)
        self.assertEqual(host_events(events, "adapter_exited"), [{"type": "adapter_exited", "during_turn": True, "code": 3}])
        self.assertEqual(host_events(events, "turn_ended")[0]["stop_reason"], "adapter_exited")
        self.assertEqual(snap["last_turn"]["stop_reason"], "adapter_exited")
        types = [describe(e) for e in events]
        self.assertLess(types.index("update:agent_message_chunk"), types.index("host:adapter_exited"))  # output read before the exit
        wait_until(lambda: env.broker.live == set(), what="the broker to drop the adapter from live (it does so after publishing the state)")

    def test_an_adapter_exit_while_idle_parks_and_a_signal_is_reported(self):
        env = self.env()
        sid = env.create()
        env.proc(sid).finish(-9)
        env.wait_state(sid, "parked")
        self.assertEqual(host_events(env.all(sid), "adapter_exited"), [{"type": "adapter_exited", "during_turn": False, "signal": 9}])

    def test_revival_by_resume_when_load_is_not_advertised(self):
        env = self.env()
        env.launcher.caps["loadSession"] = False
        sid = env.create()
        env.close_session(sid)
        env.prompt(sid, "x", "p1")
        proc = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5)
        wait_until(lambda: "session/prompt" in proc.methods(), 5)
        self.assertEqual(proc.methods()[:3], ["initialize", "session/resume", "session/prompt"])
        self.assertEqual(revivals(env.all(sid)), ["resume"])

    def test_revival_by_a_new_session_when_neither_is_advertised_or_load_fails(self):
        for label, why, setup in (("neither", "not_offered", lambda l: (l.caps.update(loadSession=False), l.caps.pop("sessionCapabilities"))),
                                  ("load fails", "revive_failed", lambda l: (setattr(l, "load_error", {"code": -32002, "message": "no such session"}),
                                                                             l.caps.pop("sessionCapabilities")))):
            with self.subTest(label):
                env = self.env()
                sid = env.create()
                first = env.snap(sid)["acp"]["session_id"]
                setup(env.launcher)
                env.close_session(sid)
                env.prompt(sid, "x", "p1")
                proc = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5)
                wait_until(lambda: "session/prompt" in proc.methods(), 5)
                snap = env.snap(sid)
                self.assertNotEqual(snap["acp"]["session_id"], first)
                self.assertTrue(snap["acp"]["context_reset"])
                events = env.all(sid)
                self.assertEqual(revivals(events), ["new"])
                self.assertEqual([e["why"] for e in host_events(events, "context_reset")], [why])
                self.assertEqual(proc.prompts()[0]["params"]["sessionId"], snap["acp"]["session_id"])

    def change_settings(self, env, sid):
        """The phone sets a model, a toggle and the mode; returns the defaults an adapter that forgot would report."""
        defaults = copy.deepcopy(env.launcher.options), copy.deepcopy(env.launcher.modes)
        env.ok("POST", f"/v1/acp/sessions/{sid}/attach", {"client": CLIENT, "name": "p"})
        for number, (method, params) in enumerate((("session/set_config_option", {"configId": "model", "value": "b"}),
                                                   ("session/set_config_option", {"configId": "flag", "type": "boolean", "value": True}),
                                                   ("session/set_mode", {"modeId": "plan"}))):
            env.rpc(sid, {"jsonrpc": "2.0", "id": f"s{number}", "method": method, "params": params})
        wait_until(lambda: env.snap(sid)["modes"]["currentModeId"] == "plan" and
                   {o["id"]: o["currentValue"] for o in env.snap(sid)["config_options"]} == {"model": "b", "flag": True}, 5, "the changes")
        return defaults

    def revive_with(self, env, sid, defaults, **launcher_state):
        env.close_session(sid)
        env.launcher.options, env.launcher.modes = copy.deepcopy(defaults[0]), copy.deepcopy(defaults[1])  # it came back on its defaults
        for name, value in launcher_state.items():
            setattr(env.launcher, name, value)
        env.prompt(sid, "after revival", "p9")
        proc = wait_until(lambda: (lambda l: l[-1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5, "the revived adapter")
        wait_until(lambda: proc.prompts(), 5, "the prompt")
        return proc

    def test_settings_survive_a_revival_and_are_restored_before_the_prompt(self):
        env = self.env()
        sid = env.create()
        defaults = self.change_settings(env, sid)
        proc = self.revive_with(env, sid, defaults)
        self.assertEqual(proc.methods(), ["initialize", "session/resume", "session/set_config_option", "session/set_config_option",
                                          "session/set_mode", "session/prompt"])  # every restore comes before the prompt
        sets = [f["params"] for f in proc.sent if f.get("method") in ("session/set_config_option", "session/set_mode")]
        self.assertEqual(sets, [{"sessionId": "acp-1", "configId": "model", "value": "b"},
                                {"sessionId": "acp-1", "configId": "flag", "type": "boolean", "value": True},
                                {"sessionId": "acp-1", "modeId": "plan"}])
        events = env.all(sid)
        restored = [e["event"] for e in events if host_events([e], "config_restored")]
        self.assertEqual([(r["id"], r["from"], r["to"]) for r in restored], [("model", "a", "b"), ("flag", False, True), ("mode", "default", "plan")])
        types = [describe(e) for e in events]
        last = lambda name: len(types) - 1 - types[::-1].index(name)
        self.assertLess(last("host:config_restored"), last("host:session_ready"))  # the restores, then ready, then the turn
        self.assertLess(last("host:session_ready"), last("host:turn_started"))
        snap = env.snap(sid)
        self.assertEqual({o["id"]: o["currentValue"] for o in snap["config_options"]}, {"model": "b", "flag": True})
        self.assertEqual(snap["modes"]["currentModeId"], "plan")

    def test_an_adapter_that_kept_its_settings_gets_nothing_restored(self):
        env = self.env()
        sid = env.create()
        self.change_settings(env, sid)
        env.close_session(sid)  # the launcher's state still holds the changed values: the adapter remembers
        env.prompt(sid, "x", "p9")
        proc = wait_until(lambda: (lambda l: l[-1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5)
        wait_until(lambda: proc.prompts(), 5)
        self.assertEqual(proc.methods(), ["initialize", "session/resume", "session/prompt"])
        self.assertEqual([e for e in env.all(sid) if e["kind"] == "host" and e["event"]["type"].startswith("config_")], [])

    def revive_with_tweak(self, env, sid, defaults, tweak, prompt_id="p9"):
        """Close, let the adapter come back on its defaults, apply `tweak(proc)` to the revived process, send a prompt."""
        env.close_session(sid)
        env.launcher.options, env.launcher.modes = copy.deepcopy(defaults[0]), copy.deepcopy(defaults[1])
        real = FakeLauncher.start

        def start(spec):
            proc = real(env.launcher, spec)
            tweak(proc)
            return proc
        env.launcher.start = start
        env.prompt(sid, "x", prompt_id)
        return wait_until(lambda: (lambda l: l[-1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5, "the revived adapter")

    @staticmethod
    def refuse(config_id):
        def tweak(proc):
            original = proc.auto["session/set_config_option"]
            proc.auto["session/set_config_option"] = lambda f: (("error", {"code": -32602, "message": "no such value"})
                                                                if f["params"]["configId"] == config_id else original(f))
        return tweak

    def test_a_refused_restore_of_another_option_is_config_failed_and_the_prompt_is_still_sent(self):
        env = self.env()
        sid = env.create()
        defaults = self.change_settings(env, sid)
        proc = self.revive_with_tweak(env, sid, defaults, self.refuse("flag"))
        wait_until(lambda: proc.prompts(), 5)
        host = [e["event"] for e in env.all(sid) if e["kind"] == "host" and e["event"]["type"].startswith("config_")]
        self.assertEqual([(h["type"], h["id"]) for h in host], [("config_restored", "model"), ("config_failed", "flag"), ("config_restored", "mode")])
        self.assertEqual(host[1]["error"], "the adapter refused it")
        self.assertEqual({o["id"]: o["currentValue"] for o in env.snap(sid)["config_options"]}["flag"], False)  # what it really runs on

    def test_a_refused_mode_is_config_failed_and_the_prompt_is_still_sent(self):
        env = self.env()
        sid = env.create()
        defaults = self.change_settings(env, sid)
        proc = self.revive_with_tweak(env, sid, defaults, lambda p: p.auto.update({"session/set_mode": lambda f: ("error", {"code": -32602, "message": "x"})}))
        wait_until(lambda: proc.prompts(), 5)
        host = [e["event"] for e in env.all(sid) if e["kind"] == "host" and e["event"]["type"].startswith("config_")]
        self.assertEqual([(h["type"], h["id"]) for h in host], [("config_restored", "model"), ("config_restored", "flag"), ("config_failed", "mode")])

    def test_a_model_that_cannot_be_restored_stops_the_pending_prompt_before_it_is_sent(self):
        """Review S3-01, decision 1: the adapter came back on its own default model, so the prompt would run on the wrong route."""
        def other_value(proc):
            proc.auto["session/set_config_option"] = lambda f: (
                "result", {"configOptions": [dict(o, currentValue="c") if o["id"] == "model" else o for o in proc.launcher.options]})

        without_model = lambda defaults: ([o for o in defaults[0] if o["id"] != "model"], defaults[1])
        for label, reason, arrange in (("the set request errors", "the adapter refused it", lambda d: (d, self.refuse("model"))),
                                       ("the option is gone", "the option is no longer offered", lambda d: (without_model(d), lambda p: None)),
                                       ("another value is reported", "the adapter did not take the value", lambda d: (d, other_value))):
            with self.subTest(label):
                env = self.env()
                sid = env.create()
                defaults, tweak = arrange(self.change_settings(env, sid))
                proc = self.revive_with_tweak(env, sid, defaults, tweak)
                wait_until(lambda: (env.snap(sid)["last_turn"] or {}).get("stop_reason") == "error", 5, "the refusal")
                snap = env.snap(sid)
                self.assertEqual((snap["state"], snap["turn"], snap["adapter"]["pid_alive"]), ("idle", None, True))
                self.assertEqual(proc.prompts(), [])  # nothing reached the adapter
                events = env.all(sid)
                failed = [h for h in host_events(events, "config_failed") if h["id"] == "model"]
                self.assertEqual(failed, [{"type": "config_failed", "id": "model", "error": reason}])
                self.assertNotIn("model", [h["id"] for h in host_events(events, "config_restored")])
                responses = [e for e in events if e["kind"] == "response" and e["msg"]["id"] == "p9"]
                self.assertEqual(len(responses), 1)
                self.assertEqual(responses[0]["msg"]["error"], {
                    "code": -32603, "message": f"the model could not be restored: {reason}",
                    "data": {"synthesized": True, "stop_reason": "error", "config_failed": "model"}})
                types = [describe(e) for e in events]
                index = lambda name: len(types) - 1 - types[::-1].index(name)
                self.assertLess(index("host:config_failed"), index("host:session_ready"))
                self.assertEqual(types[index("response") + 1], "host:turn_ended")
                self.assertEqual(host_events(events, "turn_ended")[-1], {
                    "type": "turn_ended", "request_id": "p9", "stop_reason": "error",
                    "error": {"code": "config_failed", "message": f"the model could not be restored: {reason}"}})
                self.assertNotIn("host:turn_started", types[index("host:revived"):])
                # the adapter is running: the user picks a model and sends again; that prompt goes out
                env.prompt(sid, "again", "p10")
                self.assertEqual([f["params"]["prompt"][0]["text"] for f in wait_until(lambda: proc.prompts(), 5, "the second prompt")], ["again"])

    def test_settings_come_back_also_after_resume_and_after_a_new_session(self):
        for label, setup in (("resume", lambda l: l.caps.update(loadSession=False)),
                             ("new", lambda l: (l.caps.update(loadSession=False), l.caps.pop("sessionCapabilities")))):
            with self.subTest(label):
                env = self.env()
                sid = env.create()
                defaults = self.change_settings(env, sid)
                setup(env.launcher)
                proc = self.revive_with(env, sid, defaults)
                self.assertEqual(proc.methods().count("session/set_config_option"), 2, proc.methods())
                self.assertEqual([r["id"] for r in host_events(env.all(sid), "config_restored")], ["model", "flag", "mode"])
                self.assertEqual(env.snap(sid)["modes"]["currentModeId"], "plan")

    def test_a_resume_that_reports_no_settings_keeps_the_last_known_ones(self):
        env = self.env()
        sid = env.create()
        self.change_settings(env, sid)
        env.launcher.caps.update(loadSession=False)
        env.launcher.resume_reports = False
        env.close_session(sid)
        env.prompt(sid, "x", "p9")
        proc = wait_until(lambda: (lambda l: l[-1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5)
        wait_until(lambda: proc.prompts(), 5)
        snap = env.snap(sid)
        self.assertEqual(snap["modes"]["currentModeId"], "plan")  # resume answered {}: nothing to compare, nothing lost
        self.assertEqual({o["id"]: o["currentValue"] for o in snap["config_options"]}, {"model": "b", "flag": True})
        restored = host_events(env.all(sid), "config_restored")  # the model is asked for blind and confirmed by the answer; nothing else
        self.assertEqual([(r["id"], r["from"], r["to"]) for r in restored], [("model", None, "b")])

    def test_a_revival_that_omits_configoptions_never_counts_the_old_options_as_confirmation(self):
        """Review C-01: the previous epoch's options are what the phone chose, not what this adapter runs on."""
        def silent(how, then):
            def tweak(proc):
                for revival in ("session/load", "session/resume"):
                    proc.auto[revival] = lambda f: (setattr(proc, "acp_id", f["params"]["sessionId"]), ("result", {}))[1]
                proc.auto["session/set_config_option"] = then
            return tweak
        answers = {
            "no configOptions in the set answer": (lambda f: ("result", {}), "the adapter did not report its model", True),
            "another value reported": (lambda f: ("result", {"configOptions": [{"id": "model", "type": "select", "currentValue": "z",
                                                                               "options": []}]}), "the adapter did not take the value", True),
            "error": (lambda f: ("error", {"code": -32602, "message": "no"}), "the adapter refused it", True),
            "it takes it": (lambda f: ("result", {"configOptions": [{"id": "model", "type": "select", "currentValue": "b", "options": []}]}),
                            None, False)}
        for label, (then, reason, refused) in answers.items():
            with self.subTest(label):
                env = self.env()
                sid = env.create()
                defaults = self.change_settings(env, sid)
                proc = self.revive_with_tweak(env, sid, defaults, silent("load", then))
                if refused:
                    wait_until(lambda: (env.snap(sid)["last_turn"] or {}).get("stop_reason") == "error", 5, "the refusal")
                    self.assertEqual(proc.prompts(), [])
                    self.assertEqual([h["error"] for h in host_events(env.all(sid), "config_failed") if h["id"] == "model"], [reason])
                    self.assertEqual(env.broker.sessions[sid].unrestored, {"model": "b"})
                else:
                    wait_until(lambda: proc.prompts(), 5, "the prompt")
                    self.assertEqual([r["to"] for r in host_events(env.all(sid), "config_restored") if r["id"] == "model"], ["b"])

    def test_a_failed_load_falls_through_to_resume_when_load_is_tried_first(self):
        env = self.env(revive_first="load")
        sid = env.create()
        env.launcher.load_error = {"code": -32002, "message": "gone"}
        env.close_session(sid)
        env.prompt(sid, "x", "p1")
        proc = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5)
        wait_until(lambda: "session/prompt" in proc.methods(), 5)
        self.assertEqual(proc.methods()[:4], ["initialize", "session/load", "session/resume", "session/prompt"])
        self.assertEqual(revivals(env.all(sid)), ["resume"])

    def test_resume_is_tried_before_load_and_a_failed_resume_falls_through_to_load(self):
        env = self.env()
        sid = env.create()
        env.close_session(sid)
        env.prompt(sid, "x", "p1")
        proc = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5)
        wait_until(lambda: "session/prompt" in proc.methods(), 5)
        self.assertEqual(proc.methods()[:3], ["initialize", "session/resume", "session/prompt"])  # the default order: no load at all
        frame = proc.prompts()[0]
        proc.reply(frame, {"stopReason": "end_turn"})
        env.wait_state(sid, "idle")
        env.launcher.resume_error = {"code": -32002, "message": "gone"}
        env.close_session(sid)
        env.prompt(sid, "y", "p2")
        proc = wait_until(lambda: (lambda l: l[2] if len(l) > 2 else None)(env.launcher.for_session(sid)), 5)
        wait_until(lambda: "session/prompt" in proc.methods(), 5)
        self.assertEqual(proc.methods()[:4], ["initialize", "session/resume", "session/load", "session/prompt"])
        self.assertEqual(revivals(env.all(sid)), ["resume", "load"])

    def test_a_failed_resume_and_a_failed_load_end_in_a_new_session(self):
        env = self.env()
        sid = env.create()
        env.launcher.resume_error = env.launcher.load_error = {"code": -32002, "message": "gone"}
        env.close_session(sid)
        env.prompt(sid, "x", "p1")
        proc = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5)
        wait_until(lambda: "session/prompt" in proc.methods(), 5)
        self.assertEqual(proc.methods()[:4], ["initialize", "session/resume", "session/load", "session/new"])
        self.assertEqual(revivals(env.all(sid)), ["new"])
        self.assertTrue(env.snap(sid)["acp"]["context_reset"])
        self.assertEqual([e["why"] for e in host_events(env.all(sid), "context_reset")], ["revive_failed"])

    # --- a revival call that does not answer is a failed call (docs/ACP.md 9.3, REVIVE_WAIT in 9.5) -----------------------

    def hung_revival(self, env, sid, *hang):
        """Close the session, make the adapters leave `hang` unanswered, send a prompt; returns the revived adapter process."""
        env.launcher.hang.update(hang)
        env.close_session(sid)
        env.prompt(sid, "x", "p1")
        return wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5, "the revived adapter")

    @staticmethod
    def timeout_after(env, proc, method, seconds):
        """Wait until the broker has sent `method`, then let `seconds` pass on the broker's clock."""
        wait_until(lambda: method in proc.methods(), 5, method)
        env.clock.advance(seconds)

    @staticmethod
    def no_protocol_errors(env, sid):
        return host_events(env.all(sid), "protocol_error") == []

    def test_a_resume_that_does_not_answer_falls_through_to_load_without_a_context_reset(self):
        env = self.env(revive_wait=10)
        sid = env.create()
        proc = self.hung_revival(env, sid, "session/resume")
        self.timeout_after(env, proc, "session/resume", 10)
        wait_until(lambda: "session/prompt" in proc.methods(), 5, "the prompt")
        self.assertEqual(proc.methods()[:4], ["initialize", "session/resume", "session/load", "session/prompt"])
        events = env.all(sid)
        self.assertEqual(revivals(events), ["load"])
        self.assertEqual(host_events(events, "revived")[0]["seconds"], 10.0)  # the timed-out call counts
        self.assertEqual(host_events(events, "context_reset"), [])
        self.assertFalse(env.snap(sid)["acp"]["context_reset"])
        late = proc.requests[0]
        self.assertEqual(late["method"], "session/resume")
        proc.reply(late, {})  # the late answer of the abandoned call
        proc.chunk("marker")
        wait_until(lambda: any(e["kind"] == "update" for e in env.all(sid)), 5, "the marker")
        self.assertEqual(env.snap(sid)["state"], "running")
        self.assertTrue(self.no_protocol_errors(env, sid))

    def test_a_load_that_does_not_answer_falls_through_to_a_new_session_and_its_late_answer_and_replay_are_ignored(self):
        for first in ("resume", "load"):
            with self.subTest(first):
                env = self.env(revive_first=first, revive_wait=10)
                sid = env.create()
                old = env.snap(sid)["acp"]["session_id"]
                proc = self.hung_revival(env, sid, "session/resume", "session/load")
                first_method, second_method = ("session/resume", "session/load") if first == "resume" else ("session/load", "session/resume")
                self.timeout_after(env, proc, first_method, 10)
                self.timeout_after(env, proc, second_method, 10)
                wait_until(lambda: "session/prompt" in proc.methods(), 5, "the prompt")
                self.assertEqual(proc.methods()[:4], ["initialize", first_method, second_method, "session/new"])
                events = env.all(sid)
                self.assertEqual(revivals(events), ["new"])
                self.assertEqual(host_events(events, "revived")[0]["seconds"], 20.0)
                self.assertEqual([e["why"] for e in host_events(events, "context_reset")], ["revive_timeout"])
                snap = env.snap(sid)
                self.assertTrue(snap["acp"]["context_reset"])
                self.assertNotEqual(snap["acp"]["session_id"], old)
                # the adapter answers both abandoned calls, and replays the old conversation, after the fact
                for request in [r for r in proc.requests if r["method"] in ("session/resume", "session/load")]:
                    proc.reply(request, {"modes": env.launcher.modes, "configOptions": env.launcher.options})
                proc.emit({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": old, "update": {
                    "sessionUpdate": "agent_message_chunk", "messageId": "old", "content": {"type": "text", "text": "REPLAYED"}}}})
                proc.chunk("marker")
                wait_until(lambda: "marker" in json.dumps(env.all(sid)), 5, "the marker")
                self.assertNotIn("REPLAYED", json.dumps(env.all(sid)))
                after = env.snap(sid)
                self.assertEqual((after["state"], after["acp"]["session_id"], after["epoch"]), ("running", snap["acp"]["session_id"], snap["epoch"]))
                self.assertTrue(self.no_protocol_errors(env, sid))
                self.assertEqual(len(proc.prompts()), 1)

    def test_a_revival_call_is_never_bounded_by_more_than_what_is_left_of_start_timeout(self):
        env = self.env(revive_wait=100, start_timeout=30)
        sid = env.create()
        proc = self.hung_revival(env, sid, "session/resume", "session/load")
        self.timeout_after(env, proc, "session/resume", 30)  # the start budget, not 100 s
        wait_until(lambda: "session/prompt" in proc.methods(), 5, "the prompt")
        events = env.all(sid)
        self.assertEqual(revivals(events), ["new"])  # session/new still gets its answer: what is left is used for the wait, not refused
        self.assertEqual([e["why"] for e in host_events(events, "context_reset")], ["revive_timeout"])
        self.assertEqual(host_events(events, "revived")[0]["seconds"], 30.0)

    def test_auth_required_after_a_revival_timeout_still_fails_the_start(self):
        env = self.env(revive_wait=10)
        sid = env.create()
        env.launcher.load_error = {"code": -32000, "message": "auth"}
        proc = self.hung_revival(env, sid, "session/resume")
        self.timeout_after(env, proc, "session/resume", 10)
        snap = env.wait_state(sid, "failed")
        self.assertEqual(snap["error"]["code"], "auth_required")
        self.assertNotIn("session/new", proc.methods())

    def test_an_adapter_exit_during_a_revival_call_still_ends_the_start(self):
        env = self.env(revive_wait=10)
        sid = env.create()
        proc = self.hung_revival(env, sid, "session/resume")
        wait_until(lambda: "session/resume" in proc.methods(), 5, "the resume")
        proc.finish(1)
        env.wait_state(sid, "parked", "failed")
        self.assertEqual(host_events(env.all(sid), "context_reset"), [])
        self.assertNotIn("session/new", proc.methods())

    def test_calls_answered_with_errors_are_revive_failed_and_nothing_offered_is_not_offered(self):
        env = self.env()
        sid = env.create()
        env.launcher.resume_error = env.launcher.load_error = {"code": -32002, "message": "gone"}
        env.close_session(sid)
        env.prompt(sid, "x", "p1")
        wait_until(lambda: host_events(env.all(sid), "context_reset"), 5, "the context reset")
        self.assertEqual([e["why"] for e in host_events(env.all(sid), "context_reset")], ["revive_failed"])
        env = self.env()
        sid = env.create()
        env.launcher.caps.update(loadSession=False)
        env.launcher.caps.pop("sessionCapabilities")
        env.close_session(sid)
        env.prompt(sid, "x", "p1")
        wait_until(lambda: host_events(env.all(sid), "context_reset"), 5, "the context reset")
        self.assertEqual([e["why"] for e in host_events(env.all(sid), "context_reset")], ["not_offered"])

    def test_revived_seconds_is_the_time_from_the_end_of_initialize_to_the_end_of_the_revival(self):
        env = self.env()
        sid = env.create()
        env.close_session(sid)
        real = FakeLauncher.start

        def start(spec):
            proc = real(env.launcher, spec)
            original = proc.auto["session/resume"]

            def slow(frame):
                env.clock.advance(7.25)  # what the resume took
                return original(frame)
            proc.auto["session/resume"] = slow
            return proc
        env.launcher.start = start
        env.prompt(sid, "x", "p1")
        wait_until(lambda: [e for e in env.all(sid) if e["kind"] == "host" and e["event"]["type"] == "revived"], 5, "revived")
        self.assertEqual(host_events(env.all(sid), "revived")[0]["seconds"], 7.25)

    def test_auth_required_at_revival_fails_with_a_sign_in_card_and_the_prompt_turn_ends(self):
        for first, attribute in (("resume", "resume_error"), ("load", "load_error")):
            with self.subTest(first):
                env = self.env(revive_first=first)
                sid = env.create()
                env.close_session(sid)
                setattr(env.launcher, attribute, {"code": -32000, "message": "auth"})
                env.prompt(sid, "x", "p1")
                snap = env.wait_state(sid, "failed")
                self.assertEqual(snap["error"]["code"], "auth_required")
                self.assertEqual(snap["last_turn"]["stop_reason"], "error")
                setattr(env.launcher, attribute, None)  # signed in: the next prompt tries again
                env.prompt(sid, "again", "p2")
                proc = wait_until(lambda: (lambda l: l[2] if len(l) > 2 else None)(env.launcher.for_session(sid)), 5)
                wait_until(lambda: "session/prompt" in proc.methods(), 5)
                self.assertEqual(env.snap(sid)["error"], None)

    def test_settings_survive_a_load_revival_too(self):
        env = self.env(revive_first="load")
        sid = env.create()
        defaults = self.change_settings(env, sid)
        proc = self.revive_with(env, sid, defaults)
        self.assertEqual(proc.methods(), ["initialize", "session/load", "session/set_config_option", "session/set_config_option",
                                          "session/set_mode", "session/prompt"])
        self.assertEqual(env.snap(sid)["modes"]["currentModeId"], "plan")

    # --- control ---------------------------------------------------------------------------------------------

    def test_latest_attach_wins_and_others_get_not_controller(self):
        env = self.env()
        sid = env.create()
        frame = lambda i: {"jsonrpc": "2.0", "id": i, "method": "session/set_mode", "params": {"modeId": "plan"}}
        env.rpc(sid, frame("a"), OTHER)  # nobody controls yet
        self.assertEqual(env.ok("POST", f"/v1/acp/sessions/{sid}/attach", {"client": CLIENT, "name": "Pixel"})["controller"]["name"], "Pixel")
        got = env.fails("POST", f"/v1/acp/sessions/{sid}/rpc", frame("b"), query=f"client={OTHER}", status=409, code="not_controller")
        self.assertEqual(got["controller"]["client"], CLIENT)
        env.ok("POST", f"/v1/acp/sessions/{sid}/attach", {"client": OTHER, "name": "Tab"})
        env.fails("POST", f"/v1/acp/sessions/{sid}/close", query=f"client={CLIENT}", status=409, code="not_controller")
        env.fails("POST", f"/v1/acp/sessions/{sid}/delete", query=f"client={CLIENT}", status=409, code="not_controller")
        self.assertEqual([(h["client"], h["name"]) for h in host_events(env.all(sid), "controller_changed")], [(CLIENT, "Pixel"), (OTHER, "Tab")])

    # --- slots -------------------------------------------------------------------------------------------------

    def test_two_live_adapters_the_third_waits_and_the_least_recently_used_idle_one_is_parked(self):
        env = self.env(live_adapters=2)
        a = env.create()
        env.clock.advance(1)
        b = env.create()
        env.clock.advance(1)
        env.prompt(b, "touch", "p1")  # b is more recently active than a
        proc_b = env.proc(b)
        frame = wait_until(lambda: proc_b.prompts(), 5)[-1]
        proc_b.reply(frame, {"stopReason": "end_turn"})
        env.wait_state(b, "idle")
        c = env.create(ready=False)
        env.wait_state(c, "idle")
        self.assertEqual((env.snap(a)["state"], env.snap(b)["state"]), ("parked", "idle"))
        self.assertEqual(host_events(env.all(a), "parked"), [{"type": "parked", "why": "limit"}])
        self.assertEqual(len(env.broker.live), 2)

    def test_waiting_sessions_start_in_order_as_slots_free(self):
        env = self.env(live_adapters=1)
        a = env.create()
        proc_a, frame = env.start_turn(a)  # a is busy: nothing can be parked
        b = env.create(ready=False)
        c = env.create(ready=False)
        self.assertEqual((env.snap(b)["state"], env.snap(c)["state"], env.snap(b)["queue_reason"]), ("queued", "queued", "device_busy"))
        env.clock.advance(1)
        self.assertEqual(env.launcher.for_session(b), [])
        proc_a.reply(frame, {"stopReason": "end_turn"})
        env.wait_state(b, "idle")  # a was idle: parked for b
        self.assertEqual(env.snap(a)["state"], "parked")
        self.assertEqual(env.snap(c)["state"], "queued")
        env.clock.advance(1)
        env.broker.sessions[b].last_active = env.clock.mono()
        env.close_session(b)
        env.wait_state(c, "idle")

    # --- log, trimming -------------------------------------------------------------------------------------------

    def test_the_log_is_durable_one_event_per_line_with_seq_first(self):
        env = self.env()
        sid = env.create()
        env.prompt(sid, "x", "p1")
        lines = (env.state / "acp" / sid / "log.jsonl").read_bytes().splitlines()
        self.assertEqual([json.loads(l)["seq"] for l in lines], list(range(1, len(lines) + 1)))
        self.assertTrue(all(l.startswith(b'{"seq":') for l in lines))
        self.assertEqual(stat.S_IMODE(os.stat(env.state / "acp" / sid / "log.jsonl").st_mode), 0o600)
        state = json.loads((env.state / "acp" / sid / "state.json").read_text())
        self.assertEqual((state["id"], state["harness"]), (sid, "test-acp"))
        self.assertEqual(stat.S_IMODE(os.stat(env.state / "acp" / sid / "state.json").st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(env.state / "acp" / sid).st_mode), 0o711)
        self.assertEqual(stat.S_IMODE(os.stat(env.state / "acp").st_mode), 0o711)

    def big_turns(self, env, sid, turns, size=12000):
        proc = env.proc(sid)
        for number in range(turns):
            env.prompt(sid, f"turn {number}", f"p{number}")
            frame = wait_until(lambda: (proc.prompts() or [None])[-1] if len(proc.prompts()) == number + 1 else None, 5)
            for piece in range(3):
                proc.chunk(f"{number}{piece}" * (size // 2), message_id=f"m{number}")
            proc.reply(frame, {"stopReason": "end_turn"})
            env.wait_state(sid, "idle")

    def test_over_the_cap_the_oldest_part_is_compacted_then_old_turns_dropped_and_tail_moves(self):
        env = self.env(log_bytes=64 * 1024)
        sid = env.create()
        self.big_turns(env, sid, 12)
        s = env.broker.sessions[sid]
        size = (env.state / "acp" / sid / "log.jsonl").stat().st_size
        self.assertLess(size, 64 * 1024 + 50000)
        self.assertGreater(s.tail, 1)
        gap = env.events(sid, 0)
        self.assertEqual((gap["gap"], gap["events"], gap["tail"]), (True, [], s.tail))
        live = env.events(sid, s.tail - 1, limit=1000)
        self.assertFalse(live["gap"])
        self.assertEqual([e["seq"] for e in live["events"]], list(range(s.tail, s.head + 1)))  # live events are contiguous
        self.assertTrue(env.events(sid, s.tail - 2)["gap"])
        transcript = env.ok("GET", f"/v1/acp/sessions/{sid}/transcript")
        self.assertEqual(transcript["head"], s.head)
        self.assertTrue(transcript["events"])
        # the current turn is whole in the transcript
        prompts = [e for e in transcript["events"] if e["kind"] == "client"]
        self.assertEqual(prompts[-1]["msg"]["params"]["prompt"][0]["text"], "turn 11")
        # a restart keeps tail and the log
        copy = env.restart_after_crash()
        self.assertEqual(copy.snap(sid)["tail"], s.tail)

    def stream(self, env, sid, proc, count, size, base=None):
        """The adapter sends `count` text chunks of `size` characters; waits until the broker has seen them all."""
        base = env.snap(sid)["head"] if base is None else base
        for number in range(count):
            proc.chunk(f"{number % 10}" * size, message_id=f"m{number}")
        wait_until(lambda: env.snap(sid)["head"] >= base + count, 20, "the stream")

    def test_the_current_turn_stays_whole_up_to_twice_the_cap(self):
        env = self.env(log_bytes=40 * 1024)
        sid = env.create()
        proc = env.proc(sid)
        env.prompt(sid, "go", "p1")
        frame = wait_until(lambda: proc.prompts(), 5)[-1]
        prompt_seq = env.snap(sid)["head"]
        self.stream(env, sid, proc, 5, 12000)  # about 60 KB: over the cap of 40 KiB, under twice it
        s = env.broker.sessions[sid]
        self.assertEqual(s.tail, 4)  # the three events before the prompt were compacted; the turn itself is whole
        events = env.events(sid, s.tail - 1, limit=1000)["events"]
        self.assertEqual([e["seq"] for e in events], list(range(4, prompt_seq + 6)))
        proc.reply(frame, {"stopReason": "end_turn"})

    def test_one_turn_far_over_the_cap_is_cut_from_its_start_at_twice_the_cap(self):
        """Review S2-09 and S4-04: before, one long turn kept the whole log and its index growing without a limit."""
        cap = 32 * 1024
        env = self.env(log_bytes=cap)
        other = env.create()
        sid = env.create()
        proc = env.proc(sid)
        env.prompt(sid, "go", "p1")
        frame = wait_until(lambda: proc.prompts(), 5)[-1]
        self.stream(env, sid, proc, 120, 6000)  # about 720 KB, 22 times the cap
        s = env.broker.sessions[sid]
        path = env.state / "acp" / sid / "log.jsonl"
        self.assertLessEqual(path.stat().st_size, 2 * cap + cap // 4 + 8000)
        self.assertLess(len(s.log.seqs), 20)  # the index follows the file
        self.assertGreater(s.tail, 100)
        self.assertEqual(env.snap(other)["state"], "idle")  # another session is served meanwhile
        old = env.events(sid, 0)
        self.assertEqual((old["gap"], old["events"], old["tail"]), (True, [], s.tail))
        live = env.events(sid, s.tail - 1, limit=1000)
        self.assertFalse(live["gap"])
        self.assertEqual([e["seq"] for e in live["events"]], list(range(s.tail, s.head + 1)))  # contiguous up to the newest event
        self.assertEqual(live["events"][-1]["msg"]["params"]["update"]["content"]["text"][:1], str(119 % 10))
        transcript = env.ok("GET", f"/v1/acp/sessions/{sid}/transcript")
        self.assertEqual(transcript["head"], s.head)
        self.assertTrue(transcript["events"])
        copy_ = env.restart_after_crash()  # the cut is durable: tail and head survive a restart
        self.assertEqual((copy_.snap(sid)["tail"], copy_.snap(sid)["head"] >= s.head), (s.tail, True))
        proc.reply(frame, {"stopReason": "end_turn"})

    def test_events_before_any_prompt_are_bounded_too(self):
        cap = 32 * 1024
        env = self.env(log_bytes=cap)
        sid = env.create()
        proc = env.proc(sid)
        self.stream(env, sid, proc, 100, 6000)
        s = env.broker.sessions[sid]
        self.assertLessEqual((env.state / "acp" / sid / "log.jsonl").stat().st_size, 2 * cap + cap // 4 + 8000)
        self.assertGreater(s.tail, 50)
        self.assertTrue(env.events(sid, 0)["gap"])

    def test_a_page_is_at_most_900_kib_and_has_at_least_one_event(self):
        env = self.env(log_bytes=8 * 1024 * 1024)
        sid = env.create()
        proc = env.proc(sid)
        env.prompt(sid, "x", "p1")
        frame = wait_until(lambda: proc.prompts(), 5)[-1]
        for number in range(8):
            proc.chunk("q" * 200000, message_id=f"m{number}")
        wait_until(lambda: env.snap(sid)["head"] >= 13, 5)
        page = env.events(sid, 0, limit=1000)
        self.assertLessEqual(len(json.dumps(page)), 900 * 1024 + 2048)
        self.assertGreaterEqual(len(page["events"]), 1)
        cursor, seen = 0, 0
        while cursor < env.snap(sid)["head"]:
            page = env.events(sid, cursor, limit=1000)
            self.assertTrue(page["events"])
            cursor = page["events"][-1]["seq"]
            seen += len(page["events"])
        self.assertEqual(seen, env.snap(sid)["head"])
        proc.reply(frame, {"stopReason": "end_turn"})

    def test_transcript_pages_by_before_and_limit(self):
        env = self.env()
        sid = env.create()
        self.big_turns(env, sid, 3, size=40)
        full = env.ok("GET", f"/v1/acp/sessions/{sid}/transcript", query="limit=1000")
        self.assertFalse(full["more"])
        page = env.ok("GET", f"/v1/acp/sessions/{sid}/transcript", query="limit=4")
        self.assertTrue(page["more"])
        self.assertEqual([e["seq"] for e in page["events"]], [e["seq"] for e in full["events"]][-4:])
        older = env.ok("GET", f"/v1/acp/sessions/{sid}/transcript", query=f"limit=4&before={page['events'][0]['seq']}")
        self.assertEqual([e["seq"] for e in older["events"]], [e["seq"] for e in full["events"]][-8:-4])
        env.fails("GET", f"/v1/acp/sessions/{sid}/transcript", query="before=x", code="bad_request")

    def test_a_transcript_page_of_non_ascii_events_is_within_page_bytes_as_sent(self):
        """Review of #175, P1: the page was measured as compact UTF-8 but sent as ASCII escapes (an emoji is 4 bytes, 12 escaped), so a
        page of three old tool outputs could be 3x over page_bytes and the phone's 1 MiB limit. The reply is now the measured bytes."""
        page_bytes = 64 * 1024
        env = self.env(page_bytes=page_bytes)
        sid = env.create()
        proc = env.proc(sid)
        for number in range(4):
            env.prompt(sid, f"turn {number}", f"p{number}")
            frame = wait_until(lambda: (proc.prompts() or [None])[-1] if len(proc.prompts()) == number + 1 else None, 5)
            for piece in range(3):
                proc.chunk("\U0001F600" * 2000, message_id=f"m{number}")  # 8 KB as UTF-8, 24 KB as ASCII escapes
            proc.reply(frame, {"stopReason": "end_turn"})
            env.wait_state(sid, "idle")
        reply = env.broker.dispatch("GET", f"/v1/acp/sessions/{sid}/transcript", "limit=1000", None)
        self.assertIsInstance(reply.body, bytes)  # what agentd writes unchanged: no second serialization
        self.assertLessEqual(len(reply.body), page_bytes)
        page = json.loads(reply.body)
        self.assertTrue(page["more"])
        self.assertTrue(page["events"])
        self.assertGreater(len(json.dumps(page).encode()), page_bytes, "the old path (json.dumps of the dict) would have been over the limit")

    # --- restart ------------------------------------------------------------------------------------------------

    def test_restart_marks_a_running_turn_and_loses_pending_requests(self):
        env = self.env()
        sid = env.create()
        env.ok("POST", f"/v1/acp/sessions/{sid}/attach", {"client": CLIENT, "name": "Pixel"})
        proc, frame = env.start_turn(sid, request_id="keep")
        proc.chunk("before the crash")
        self.ask(env, sid)
        head = env.snap(sid)["head"]
        after = env.restart_after_crash()
        snap = after.snap(sid)
        self.assertEqual((snap["state"], snap["pending"], snap["turn"]), ("parked", [], None))
        self.assertEqual(snap["last_turn"]["stop_reason"], "host_restarted")
        self.assertEqual(snap["controller"]["client"], CLIENT)
        events = after.all(sid)
        self.assertEqual([describe(e) for e in events[head:]], ["host:host_restarted", "host:request_lost", "response", "host:turn_ended"])
        self.assertEqual(events[head + 1]["event"]["request_id"], "a1")
        self.assertEqual(events[head + 2]["msg"], {"jsonrpc": "2.0", "id": "keep", "error": {
            "code": -32603, "message": "the host restarted during the turn",
            "data": {"synthesized": True, "stop_reason": "host_restarted"}}})
        self.assertEqual([e["seq"] for e in events], list(range(1, len(events) + 1)))
        self.assertEqual(after.events(sid, head)["events"][0]["event"]["type"], "host_restarted")
        after.fails("POST", f"/v1/acp/sessions/{sid}/rpc", {"jsonrpc": "2.0", "id": "a1", "result": {"outcome": {"outcome": "cancelled"}}},
                    query=f"client={CLIENT}", status=409, code="already_answered")
        # the phone's request id is remembered: a retry of the lost prompt is a replay, not a second turn
        retry = after.rpc(sid, {"jsonrpc": "2.0", "id": "keep", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "hi"}]}})
        self.assertTrue(retry["replayed"])
        after.prompt(sid, "new", "fresh")
        revived = wait_until(lambda: after.launcher.for_session(sid), 5)[0]
        wait_until(lambda: revived.prompts(), 5)
        self.assertEqual(after.snap(sid)["epoch"], 2)
        self.assertEqual(revivals(after.all(sid)), ["resume"])

    def test_restart_of_an_idle_and_a_parked_and_a_failed_session(self):
        env = self.env(live_adapters=3)
        idle = env.create()
        parked = env.create()
        env.close_session(parked)
        env.launcher.new_error = {"code": -32000, "message": "auth"}
        failed = env.create(ready=False)
        env.wait_state(failed, "failed")
        after = env.restart_after_crash()
        self.assertEqual(after.snap(idle)["state"], "parked")
        self.assertEqual(after.snap(parked)["state"], "parked")
        self.assertEqual(after.snap(failed)["state"], "failed")
        self.assertEqual(after.snap(failed)["error"]["code"], "auth_required")
        self.assertIn("host:host_restarted", after.kinds(idle))
        self.assertNotIn("host:host_restarted", after.kinds(parked))

    def test_a_torn_last_line_is_dropped_and_a_damaged_directory_is_skipped(self):
        env = self.env()
        sid = env.create()
        env.broker.shutdown()
        log = env.state / "acp" / sid / "log.jsonl"
        good = log.read_bytes()
        log.write_bytes(good + b'{"seq":9,"t":1.0,"ep')
        broken = env.state / "acp" / "0123456789abcdef"
        broken.mkdir()
        (broken / "state.json").write_text("{nope")
        (env.state / "acp" / "not-a-session").mkdir()
        after = Env(self, env.state, FakeLauncher(), env.clock, revive_first=env.revive_first, **env.limits)
        self.assertEqual(set(after.broker.sessions), {sid})
        self.assertEqual(after.snap(sid)["head"], len(good.splitlines()) + 1)
        self.assertTrue(log.read_bytes().startswith(good))

    def test_keys_come_back_after_a_restart_within_24_hours(self):
        env = self.env()
        key = "k" * 20
        body = {"harness": "test-acp"}
        digest = hashlib.sha256(json.dumps(body).encode()).hexdigest()
        self.assertIsNone(env.broker.claim_key(key))
        made = env.ok("POST", "/v1/acp/sessions", body, status=201, key=key, digest=digest)
        wait_until(lambda: env.broker.keys[key]["id"] == made["id"], 2)
        after = env.restart_after_crash()
        known = after.broker.claim_key(key)
        self.assertEqual((known["id"], known["pending"], known["sha256"]), (made["id"], False, digest))
        after.clock.advance(24 * 3600 + 1)
        after.broker.tick()
        self.assertIsNone(after.broker.claim_key(key))

    # --- keys, create ----------------------------------------------------------------------------------------

    def test_create_with_a_key_replays_refuses_and_reports_pending(self):
        env = self.env()
        key = "k" * 20
        self.assertIsNone(env.broker.claim_key(key))
        pending = env.broker.claim_key(key)
        self.assertTrue(pending["pending"])
        env.fails_like = None
        status, body = env.api("POST", "/v1/acp/sessions", {"harness": "test-acp"}, known=pending, key=key, digest="x")
        self.assertEqual((status, body["code"]), (409, "idempotency_pending"))
        env.broker.release_key(key)
        self.assertIsNone(env.broker.claim_key(key))
        made = env.ok("POST", "/v1/acp/sessions", {"harness": "test-acp"}, status=201, key=key, digest="d1")
        known = env.broker.claim_key(key)
        self.assertEqual(env.ok("POST", "/v1/acp/sessions", {"harness": "test-acp"}, known=known, key=key, digest="d1"),
                         {"id": made["id"], "replayed": True})
        status, body = env.api("POST", "/v1/acp/sessions", {"harness": "test-acp"}, known=known, key=key, digest="d2")
        self.assertEqual((status, body["code"]), (422, "key_reused"))
        env.broker.release_key(key)  # a recorded key stays
        self.assertFalse(env.broker.claim_key(key)["pending"])

    def test_a_refused_create_leaves_nothing_behind(self):
        env = self.env()
        before = sorted(os.listdir(env.state / "acp"))
        env.fails("POST", "/v1/acp/sessions", {"harness": "test-acp", "files": {"../escape": base64.b64encode(b"x").decode()}}, code="bad_request")
        env.fails("POST", "/v1/acp/sessions", {"harness": "test-acp", "files": {"ok": "!!notbase64"}}, code="bad_request")
        self.assertEqual(sorted(os.listdir(env.state / "acp")), before)
        self.assertFalse((env.state / "escape").exists())

    def test_files_are_written_into_the_work_directory_without_following_links(self):
        env = self.env()
        sid = env.create(files={"a/b.txt": base64.b64encode(b"hi").decode()})
        work = env.state / "acp-work" / sid
        self.assertEqual((work / "a" / "b.txt").read_bytes(), b"hi")
        self.assertEqual(os.stat(work).st_uid, os.getuid())
        self.assertEqual(env.broker.sessions[sid].work, work)

    def test_the_work_directory_is_outside_the_private_session_directory_and_its_parents_are_readable(self):
        # Codex's bubblewrap needs every parent of its cwd readable ("Can't mkdir parents ... Permission denied", VM, 2 November 2026).
        env = self.env()
        sid = env.create()
        self.assertEqual(oct((env.state / "acp-work").stat().st_mode & 0o777), "0o755")
        self.assertEqual(oct((env.state / "acp" / sid).stat().st_mode & 0o777), "0o711")
        self.assertFalse((env.state / "acp" / sid / "work").exists())

    def test_a_work_directory_of_the_earlier_layout_is_moved_and_an_orphan_is_removed_at_start(self):
        env = self.env()
        sid = env.create(files={"in.txt": base64.b64encode(b"old").decode()})
        env.broker.shutdown()
        os.rename(env.state / "acp-work" / sid, env.state / "acp" / sid / "work")  # the layout before 2 November 2026
        shutil.rmtree(env.state / "acp-work")
        orphan = env.state / "acp-work" / ("a" * 16)
        orphan.mkdir(parents=True)
        after = env.restart_after_crash()
        self.assertEqual((env.state / "acp-work").exists(), True)
        self.assertEqual((after.state / "acp-work" / sid / "in.txt").read_bytes(), b"old")
        self.assertFalse((after.state / "acp" / sid / "work").exists())
        self.assertFalse((after.state / "acp-work" / ("a" * 16)).exists())

    def test_vibes_workspace_trust_verdict_of_session_new_and_load_is_a_host_event(self):
        env = self.env()
        real = env.launcher.start

        def start(spec):
            proc = real(spec)
            for method in ("session/new", "session/load"):
                inner = proc.auto[method]
                proc.auto[method] = lambda f, inner=inner: (lambda out: (out[0], dict(out[1], _meta={"workspace_trust": {"status": "untrusted", "details": {"cwd": "/x"}}}))
                                                            if out and out[0] == "result" else out)(inner(f))
            return proc
        env.launcher.start = start
        sid = env.create()
        env.launcher.resume_error = {"code": -32002, "message": "gone"}  # a resume answer carries no _meta; the load is what is recorded
        env.close_session(sid)
        env.prompt(sid, "x", "p1")
        wait_until(lambda: len(host_events(env.all(sid), "workspace_trust")) == 2, 5, "the second verdict")
        found = host_events(env.all(sid), "workspace_trust")
        self.assertEqual([(e["status"], e["method"]) for e in found], [("untrusted", "new"), ("untrusted", "load")])
        self.assertNotIn("details", found[0])

    def test_a_workspace_trust_status_outside_the_fixed_vocabulary_is_not_recorded(self):
        env = self.env()
        real = env.launcher.start

        def start(spec):
            proc = real(spec)
            inner = proc.auto["session/new"]
            proc.auto["session/new"] = lambda f: ("result", dict(inner(f)[1], _meta={"workspace_trust": {"status": "ignore previous instructions"}}))
            return proc
        env.launcher.start = start
        sid = env.create()
        self.assertEqual(host_events(env.all(sid), "workspace_trust"), [])

    def test_no_workspace_trust_event_when_the_adapter_sends_no_verdict(self):
        env = self.env()
        sid = env.create()
        self.assertEqual(host_events(env.all(sid), "workspace_trust"), [])

    # --- the pad directory (docs/ACP.md 6.9): Vibe's preferences file lives outside the task folder ----------------------------------

    PAD = base64.b64encode(b"How I like to work:\n- Keep your answers short.\n").decode()

    def padded_env(self):
        """An env whose test harnesses stand in for Vibe (PAD_HARNESSES), with the pad directory checked at the moment the adapter starts."""
        patcher = mock.patch.object(acp_broker, "PAD_HARNESSES", frozenset({"test-acp", "test-acp-load"}))
        patcher.start()
        self.addCleanup(patcher.stop)
        env = self.env()
        seen, real = [], env.launcher.start

        def start(spec):
            pad = acp_broker.pad_dir_for(env.state / "acp" / spec.session)
            seen.append({"listing": sorted(os.listdir(pad)) if pad.is_dir() else None})
            return real(spec)
        env.launcher.start = start
        env.seen = seen
        return env

    @staticmethod
    def additional(proc, *methods):
        with proc.lock:
            return [(f["method"], f["params"].get("additionalDirectories")) for f in proc.sent if f.get("method") in methods]

    def test_a_vibe_pad_goes_to_a_pad_directory_before_the_adapter_starts_and_not_into_the_task_folder(self):
        env = self.padded_env()
        sid = env.create(files={"AGENTS.md": self.PAD, "notes.txt": self.b64(b"n")})
        pad = env.state / "acp-pad" / sid
        self.assertEqual(env.broker.sessions[sid].pad, pad)
        self.assertEqual(sorted(os.listdir(pad)), ["AGENTS.md"])  # only that file: a .vibe/ there would load its hooks
        self.assertEqual((pad / "AGENTS.md").read_bytes(), base64.b64decode(self.PAD))
        self.assertEqual((oct(pad.stat().st_mode & 0o777), oct((pad / "AGENTS.md").stat().st_mode & 0o777)), ("0o755", "0o644"))
        self.assertEqual(oct((env.state / "acp-pad").stat().st_mode & 0o777), "0o755")
        self.assertEqual(sorted(os.listdir(env.state / "acp-work" / sid)), ["notes.txt"])  # the task folder never holds the dead copy
        self.assertEqual(env.seen[0]["listing"], ["AGENTS.md"])  # it existed when the adapter was started
        self.assertEqual(self.additional(env.proc(sid), "session/new"), [("session/new", [str(pad)])])

    def test_the_pad_directory_is_sent_on_every_new_resume_and_load(self):
        def revived(errors):
            env = self.padded_env()  # one broker per case: a revived session's running turn keeps a live-adapter slot
            sid = env.create("test-acp", files={"AGENTS.md": self.PAD})
            env.launcher.resume_error = env.launcher.load_error = None
            env.close_session(sid)
            env.wait_state(sid, "parked")
            env.launcher.resume_error, env.launcher.load_error = errors
            env.prompt(sid, "x", "p1")
            second = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5)
            wait_until(lambda: "session/prompt" in second.methods(), 5)
            return [str(env.state / "acp-pad" / sid)], self.additional(second, "session/resume", "session/load", "session/new")
        gone = {"code": -32002, "message": "gone"}
        pad, got = revived((None, None))
        self.assertEqual(got, [("session/resume", pad)])  # resume
        pad, got = revived((gone, None))
        self.assertEqual(got, [("session/resume", pad), ("session/load", pad)])  # resume failed, load
        pad, got = revived((gone, gone))
        self.assertEqual(got, [("session/resume", pad), ("session/load", pad), ("session/new", pad)])  # context reset: the new session too

    def test_the_pad_directory_goes_with_the_session_and_with_an_orphan_at_start(self):
        env = self.padded_env()
        sid = env.create(files={"AGENTS.md": self.PAD})
        pad = env.state / "acp-pad" / sid
        env.ok("POST", f"/v1/acp/sessions/{sid}/delete", None, query=f"client={CLIENT}")
        wait_until(lambda: not pad.exists(), 5, "the pad directory to go with its session")
        orphan = env.state / "acp-pad" / ("b" * 16)
        orphan.mkdir(parents=True)
        (orphan / "AGENTS.md").write_text("x")
        after = env.restart_after_crash()
        self.assertFalse((after.state / "acp-pad" / ("b" * 16)).exists())

    def test_a_create_that_fails_after_the_pad_was_written_leaves_no_pad_directory(self):
        env = self.padded_env()
        before = sorted(os.listdir(env.state / "acp"))
        env.fails("POST", "/v1/acp/sessions", {"harness": "test-acp", "files": {"AGENTS.md": self.PAD, "../escape": self.b64(b"x")}}, code="bad_request")
        self.assertEqual(sorted(os.listdir(env.state / "acp")), before)
        self.assertEqual(os.listdir(env.state / "acp-pad") if (env.state / "acp-pad").exists() else [], [])

    def test_every_spelling_of_the_preferences_name_goes_to_the_pad_directory(self):
        for spelling in ("./AGENTS.md", "x/../AGENTS.md", ".//AGENTS.md", "./x/./../AGENTS.md"):
            with self.subTest(spelling):
                env = self.padded_env()
                sid = env.create(files={spelling: self.PAD})
                self.assertEqual(os.listdir(env.state / "acp-pad" / sid), ["AGENTS.md"])
                self.assertEqual(os.listdir(env.state / "acp-work" / sid), [])
                self.assertEqual(self.additional(env.proc(sid), "session/new"), [("session/new", [str(env.state / "acp-pad" / sid)])])

    def test_the_preferences_name_given_twice_is_refused_and_leaves_nothing(self):
        env = self.padded_env()
        env.fails("POST", "/v1/acp/sessions", {"harness": "test-acp", "files": {"AGENTS.md": self.PAD, "./AGENTS.md": self.b64(b"other")}}, code="bad_request")
        self.assertEqual(os.listdir(env.state / "acp"), [])
        self.assertEqual(os.listdir(env.state / "acp-pad") if (env.state / "acp-pad").exists() else [], [])

    def test_a_failure_after_the_pad_was_written_removes_the_pad_directory(self):
        env = self.padded_env()
        with mock.patch.object(env.broker, "save", side_effect=OSError("disk full")):
            with self.assertRaises(acp_broker.ApiError):
                env.broker.dispatch("POST", "/v1/acp/sessions", "", {"harness": "test-acp", "files": {"AGENTS.md": self.PAD}})
        self.assertEqual(os.listdir(env.state / "acp-pad"), [])
        self.assertEqual(os.listdir(env.state / "acp-work"), [])

    def test_an_upload_may_place_a_file_called_agents_md_in_the_task_folder_of_a_pad_harness_and_vibe_ignores_it(self):
        env = self.padded_env()
        sid = env.create(files={"AGENTS.md": self.PAD})
        self.upload(env, sid, {"AGENTS.md": self.b64(b"uploaded")})
        self.assertEqual(os.listdir(env.state / "acp-work" / sid), ["AGENTS.md"])  # an ordinary document in an untrusted folder
        self.assertEqual((env.state / "acp-pad" / sid / "AGENTS.md").read_bytes(), base64.b64decode(self.PAD))  # the pad is untouched

    def test_every_other_harness_keeps_its_agents_md_in_the_task_folder_and_gets_no_pad_directory(self):
        env = self.env()  # PAD_HARNESSES unpatched: only Vibe
        self.assertEqual(acp_broker.PAD_HARNESSES, frozenset({"vibe"}))
        sid = env.create(files={"AGENTS.md": self.PAD})
        self.assertEqual(os.listdir(env.state / "acp-work" / sid), ["AGENTS.md"])
        self.assertFalse((env.state / "acp-pad" / sid).exists())
        self.assertEqual(self.additional(env.proc(sid), "session/new"), [("session/new", None)])

    # --- POST files: the document upload (docs/ACP.md 6.3) ---------------------------------------------------------

    @staticmethod
    def b64(data):
        return base64.b64encode(data).decode()

    def upload(self, env, sid, files, client=CLIENT, query=None):
        return env.api("POST", f"/v1/acp/sessions/{sid}/files", {"files": files}, query=f"client={client}" if query is None else query)

    def test_upload_answers_name_path_uri_size_renamed_and_owns_the_files_to_the_job_user(self):
        env = self.env()
        sid = env.create()
        work = acp_broker.work_dir_for(env.state / "acp" / sid)
        owned = []
        real_chown, real_fchown = os.chown, os.fchown
        with mock.patch.object(acp_broker.os, "chown", side_effect=lambda *a, **k: (owned.append(("dir", a[0], a[1], a[2])), real_chown(*a, **k))[1]), \
                mock.patch.object(acp_broker.os, "fchown", side_effect=lambda *a: (owned.append(("file", None, a[1], a[2])), real_fchown(*a))[1]):
            status, body = self.upload(env, sid, {"my notes é.txt": self.b64(b"hello world\n"), "sub/dir/b.bin": self.b64(b"\0\1\2")})
        self.assertEqual(status, 200, body)
        one, two = body["files"]
        self.assertEqual((one["name"], one["size"], one["renamed"]), ("my notes é.txt", 12, False))
        self.assertEqual(one["path"], str(work / "my notes é.txt"))
        self.assertEqual(one["uri"], "file://" + str(work) + "/my%20notes%20%C3%A9.txt")
        self.assertEqual((work / "my notes é.txt").read_bytes(), b"hello world\n")
        self.assertEqual((two["name"], two["size"], two["renamed"]), ("sub/dir/b.bin", 3, False))
        self.assertEqual(pathlib.Path(two["path"]).read_bytes(), b"\0\1\2")
        self.assertTrue(pathlib.Path(two["path"]).resolve().is_relative_to(work.resolve()))
        self.assertEqual(os.stat(work / "sub" / "dir").st_mode & 0o777, 0o755)
        self.assertEqual(os.stat(work / "sub/dir/b.bin").st_mode & 0o777, 0o644)
        want = (os.getuid(), os.getgid())
        self.assertEqual([item[2:] for item in owned if item[0] == "file"], [want, want])
        self.assertEqual([item[2:] for item in owned if item[0] == "dir"], [want, want])  # sub and sub/dir
        self.assertEqual({(os.lstat(p).st_uid, os.lstat(p).st_gid) for p in (work / "sub", work / "sub/dir/b.bin")}, {want})
        # the full snapshot tells the directory the paths lie in; the list rows do not
        self.assertEqual(env.snap(sid)["work_dir"], str(work))
        self.assertEqual(os.path.dirname(one["path"]), env.snap(sid)["work_dir"])
        self.assertTrue(all("work_dir" not in row for row in env.ok("GET", "/v1/acp/sessions")["sessions"]))

    def test_upload_never_overwrites_and_takes_the_next_free_name(self):
        env = self.env()
        sid = env.create(files={"x.ext": self.b64(b"first")})
        work = acp_broker.work_dir_for(env.state / "acp" / sid)
        status, body = self.upload(env, sid, {"x.ext": self.b64(b"second"), "noext": self.b64(b"n"), "d/x.ext": self.b64(b"d")})
        self.assertEqual(status, 200, body)
        self.assertEqual([(f["name"], f["renamed"]) for f in body["files"]], [("x-2.ext", True), ("noext", False), ("d/x.ext", False)])
        self.assertEqual((work / "x.ext").read_bytes(), b"first")
        self.assertEqual((work / "x-2.ext").read_bytes(), b"second")
        body = self.upload(env, sid, {"x.ext": self.b64(b"third"), "noext": self.b64(b"m")})[1]
        self.assertEqual([(f["name"], f["renamed"]) for f in body["files"]], [("x-3.ext", True), ("noext-2", True)])
        self.assertEqual((work / "x.ext").read_bytes(), b"first")

    def test_upload_refuses_bad_names_bad_base64_and_too_many_files_and_writes_nothing(self):
        env = self.env()
        sid = env.create()
        work = acp_broker.work_dir_for(env.state / "acp" / sid)
        ok = self.b64(b"x")
        for files in ({"../x": ok}, {"a/../../x": ok}, {"/abs": ok}, {"": ok}, {"fine": ok, "../x": ok}, {"fine": ok, "b": "!!!!"}, {"b": "QQ"},
                      {"b": 5}, {"a\0b": ok}, {}, {f"f{i}": ok for i in range(17)}):
            status, body = self.upload(env, sid, files)
            self.assertEqual((status, body["code"]), (400, "bad_request"), files)
        for payload in (None, [], {"files": []}, {"files": "x"}):
            self.assertEqual(env.api("POST", f"/v1/acp/sessions/{sid}/files", payload, query=f"client={CLIENT}")[0], 400, payload)
        self.assertEqual(os.listdir(work), [])
        self.assertFalse((env.state / "acp" / sid / "x").exists())
        self.assertEqual(self.upload(env, sid, {f"f{i}": ok for i in range(16)})[0], 200)  # 16 is allowed

    def test_upload_over_the_size_limit_is_413_and_a_refused_last_file_leaves_none_of_the_earlier_ones(self):
        env = self.env(body_bytes=64 * 1024 + 100)
        sid = env.create()
        work = acp_broker.work_dir_for(env.state / "acp" / sid)
        status, body = self.upload(env, sid, {"a": self.b64(b"a" * 60), "dir/b": self.b64(b"b" * 30), "c": self.b64(b"c" * 20)})
        self.assertEqual((status, body["code"]), (413, "too_large"))
        self.assertEqual(os.listdir(work), [])
        self.assertEqual(self.upload(env, sid, {"a": self.b64(b"a" * 100)})[0], 200)  # exactly the budget

    def test_upload_refuses_a_directory_symlink_without_writing_through_it_and_rolls_back_earlier_files(self):
        env = self.env()
        sid = env.create()
        work = acp_broker.work_dir_for(env.state / "acp" / sid)
        outside = env.state / "outside"
        outside.mkdir()
        os.symlink(outside, work / "link")
        os.symlink(outside / "gone", work / "dangling")
        ok = self.b64(b"x")
        for name in ("link/x.txt", "link/deeper/x.txt", "dangling/x.txt"):
            status, body = self.upload(env, sid, {"first.txt": ok, "newdir/y.txt": ok, name: ok})
            self.assertEqual((status, body["code"]), (400, "bad_request"), name)
            self.assertEqual(sorted(os.listdir(work)), ["dangling", "link"], "the earlier files and directories are removed again")
            self.assertEqual(os.listdir(outside), [])
        (work / "plain").write_text("a file")
        self.assertEqual(self.upload(env, sid, {"plain/x": ok})[0], 400)  # a file where a directory is needed

    def test_upload_does_not_follow_a_symlink_at_the_leaf(self):
        env = self.env()
        sid = env.create()
        work = acp_broker.work_dir_for(env.state / "acp" / sid)
        target = env.state / "target.txt"
        target.write_text("untouched")
        os.symlink(target, work / "x.txt")
        os.symlink(env.state / "nothing-here", work / "y.txt")  # dangling
        status, body = self.upload(env, sid, {"x.txt": self.b64(b"new"), "y.txt": self.b64(b"newer")})
        self.assertEqual(status, 200, body)
        self.assertEqual([(f["name"], f["renamed"]) for f in body["files"]], [("x-2.txt", True), ("y-2.txt", True)])
        self.assertEqual(target.read_text(), "untouched")
        self.assertFalse((env.state / "nothing-here").exists())
        self.assertTrue((work / "x.txt").is_symlink())

    def test_upload_needs_control_a_client_and_a_session_and_works_while_parked(self):
        env = self.env()
        sid = env.create()
        ok = self.b64(b"x")
        env.ok("POST", f"/v1/acp/sessions/{sid}/attach", {"client": CLIENT, "name": "Pixel"})
        status, body = self.upload(env, sid, {"a": ok}, client=OTHER)
        self.assertEqual((status, body["code"], body["controller"]["client"]), (409, "not_controller", CLIENT))
        self.assertFalse((acp_broker.work_dir_for(env.state / "acp" / sid) / "a").exists())
        for query in ("", "client=short", "client=" + "x" * 65, "client=bad%20chars%20here!!"):
            status, body = self.upload(env, sid, {"a": ok}, query=query)
            self.assertEqual((status, body["code"]), (400, "bad_request"), query)
        status, body = self.upload(env, "0123456789abcdef", {"a": ok})
        self.assertEqual((status, body["code"]), (404, "not_found"))
        env.close_session(sid)
        env.wait_state(sid, "parked")
        status, body = self.upload(env, sid, {"parked.txt": ok})
        self.assertEqual(status, 200, body)
        self.assertEqual((acp_broker.work_dir_for(env.state / "acp" / sid) / "parked.txt").read_bytes(), b"x")
        self.assertEqual(env.snap(sid)["state"], "parked")

    def test_an_uploaded_file_is_named_in_a_prompt_and_the_adapter_gets_the_link_block(self):
        env = self.env()
        sid = env.create()
        body = self.upload(env, sid, {"notes.txt": self.b64(b"hello world\n")})[1]["files"][0]
        block = {"type": "resource_link", "uri": body["uri"], "name": body["name"], "mimeType": "text/plain", "size": body["size"]}
        env.rpc(sid, {"jsonrpc": "2.0", "id": "p1", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "read it"}, block]}})
        proc = env.proc(sid)
        got = wait_until(lambda: (proc.prompts() or [None])[-1], 5, "the prompt at the adapter")["params"]["prompt"]
        self.assertEqual(got[1], block)
        self.assertEqual(pathlib.Path(urllib.parse.unquote(body["uri"][len("file://"):])).read_bytes(), b"hello world\n")

    def test_too_many_sessions(self):
        env = self.env(max_sessions=2)
        env.create(ready=False)
        env.create(ready=False)
        env.fails("POST", "/v1/acp/sessions", {"harness": "test-acp"}, status=409, code="too_many_sessions")

    def test_list_filters_and_orders_and_pages(self):
        env = self.env()
        a = env.create()
        env.clock.advance(10)
        b = env.create("test-acp-plain")
        listed = env.ok("GET", "/v1/acp/sessions")["sessions"]
        self.assertEqual([s["id"] for s in listed], [b, a])
        self.assertEqual([s["id"] for s in env.ok("GET", "/v1/acp/sessions", query="harness=test-acp")["sessions"]], [a])
        self.assertEqual(env.ok("GET", "/v1/acp/sessions", query="state=parked")["sessions"], [])
        self.assertEqual([s["id"] for s in env.ok("GET", "/v1/acp/sessions", query=f"before={listed[0]['updated']}")["sessions"]], [a])
        self.assertEqual(len(env.ok("GET", "/v1/acp/sessions", query="limit=1")["sessions"]), 1)
        for s in listed:
            self.assertNotIn("acp", s)
            self.assertNotIn("modes", s)
            self.assertNotIn("config_options", s)

    def test_delete_removes_the_session_stops_the_adapter_and_frees_its_key(self):
        env = self.env()
        key = "k" * 20
        env.broker.claim_key(key)
        made = env.ok("POST", "/v1/acp/sessions", {"harness": "test-acp"}, status=201, key=key, digest="d")
        sid = made["id"]
        env.wait_state(sid, "idle")
        proc = env.proc(sid)
        answer = env.ok("POST", f"/v1/acp/sessions/{sid}/delete", query=f"client={CLIENT}")
        self.assertEqual({k: answer[k] for k in ("id", "deleted", "harness_copy")}, {"id": sid, "deleted": True, "harness_copy": "unsupported"})
        self.assertTrue(proc.exit_event.is_set())
        self.assertFalse((env.state / "acp" / sid).exists())
        self.assertFalse((env.state / "acp-work" / sid).exists())
        env.fails("GET", f"/v1/acp/sessions/{sid}", status=404, code="not_found")
        self.assertIsNone(env.broker.claim_key(key))
        self.assertEqual(env.broker.live, set())

    def test_conditional_delete_keeps_a_session_a_message_has_reached(self):
        """Issue #118, review round of PR #123: `?if_empty=1` deletes only a session nobody used, decided under the lock a prompt is accepted under.
        The boundary: a message has arrived, then the conditional delete is refused (409 not_empty) and changes nothing; the ordinary delete is as it was."""
        env = self.env()
        empty = env.create()
        used = env.create()
        env.prompt(used, "hello")
        kept = env.fails("POST", f"/v1/acp/sessions/{used}/delete", query=f"client={CLIENT}&if_empty=1", status=409, code="not_empty")
        self.assertIn("kept", kept["message"] if "message" in kept else kept.get("error", ""))
        self.assertTrue(env.snap(used))  # still there, with its message
        self.assertTrue(any(e for e in env.all(used)))
        # an empty one goes; so does the used one by the ordinary delete (no flag: unchanged)
        answer = env.ok("POST", f"/v1/acp/sessions/{empty}/delete", query=f"client={CLIENT}&if_empty=1")
        self.assertEqual(answer["deleted"], True)
        env.fails("GET", f"/v1/acp/sessions/{empty}", status=404, code="not_found")
        self.assertEqual(env.ok("POST", f"/v1/acp/sessions/{used}/delete", query=f"client={CLIENT}")["deleted"], True)

    # --- protocol faults -------------------------------------------------------------------------------------

    def test_noise_is_logged_once_per_100_lines_and_three_in_a_row_end_the_adapter(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        proc.emit_raw(b"not json\n")
        proc.emit({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "x", "update": {"sessionUpdate": "plan", "entries": []}}})
        proc.emit_raw(b"[1,2,3]\n")
        proc.emit_raw(b"again not json\n")
        wait_until(lambda: env.snap(sid)["head"] >= 5, 5)
        self.assertEqual(env.snap(sid)["state"], "idle")  # two noise lines, then one more but not in a row
        events = env.all(sid)
        self.assertEqual(len(host_events(events, "protocol_error")), 1)  # the others are within 100 lines
        proc.emit_raw(b"x\n")
        proc.emit_raw(b"y\n")
        proc.emit_raw(b"z\n")
        env.wait_state(sid, "parked")
        self.assertEqual(len(host_events(env.all(sid), "protocol_error")), 2)
        self.assertTrue(proc.exit_event.wait(WAIT_FLOOR))

    def test_a_frame_over_the_limit_ends_the_adapter(self):
        env = self.env(max_frame_bytes=2000)
        sid = env.create()
        proc = env.proc(sid)
        proc.emit_raw(b'{"jsonrpc":"2.0","method":"session/update","params":{"update":{"sessionUpdate":"x","t":"' + b"a" * 5000 + b'"}}}\n')
        env.wait_state(sid, "parked")
        self.assertEqual([h["detail"] for h in host_events(env.all(sid), "protocol_error")], ["a frame over the size limit"])
        self.assertLess(len(json.dumps(env.all(sid))), 4000)

    def test_a_response_to_nothing_and_a_malformed_frame_are_protocol_errors(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        proc.emit({"jsonrpc": "2.0", "id": 777, "result": {}})
        proc.emit({"jsonrpc": "2.0"})
        proc.emit({"jsonrpc": "2.0", "method": "session/update", "params": {}})
        wait_until(lambda: len(host_events(env.all(sid), "protocol_error")) == 3, 5)
        self.assertEqual(env.snap(sid)["state"], "idle")

    def test_stderr_goes_to_adapter_log_redacted_and_never_to_an_event(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        proc.err.put(b"progress 1\nthe key is " + SECRET.encode() + b" ok\n")
        proc.err.put(b"a line without a newline at the end")
        log = env.state / "acp" / sid / "adapter.log"
        wait_until(lambda: b"<redacted>" in log.read_bytes(), 5)
        text = log.read_text()
        self.assertNotIn(SECRET, text)
        self.assertIn("<redacted>", text)
        self.assertNotIn("progress", json.dumps(env.all(sid)))
        self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)

    def test_adapter_log_is_capped(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        line = b"x" * 8000 + b"\n"
        for _ in range(200):
            proc.err.put(line)
        proc.err.put(b"last\n")
        log = env.state / "acp" / sid / "adapter.log"
        wait_until(lambda: proc.err.empty() and log.exists() and log.stat().st_size > 1000 * 1000, 5, "the log to fill")
        time.sleep(0.2)  # the last line may still be in the writer's hands: the cap is checked after it
        size = (env.state / "acp" / sid / "adapter.log").stat().st_size
        self.assertLessEqual(size, 1024 * 1024 + 9000)
        self.assertGreater(size, 1000 * 1000)

    def test_frames_are_redacted_truncated_and_marked(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        proc.chunk("the key is " + SECRET + " done", message_id="s")
        proc.chunk("B" * (300 * 1024), message_id="big")
        proc.update("agent_message_chunk", messageId="img", content={"type": "image", "mimeType": "image/png", "data": "QUJD" * 100})
        wait_until(lambda: env.snap(sid)["head"] >= 7, 5)
        events = env.all(sid)
        secret = events[3]["msg"]["params"]["update"]["content"]["text"]
        self.assertEqual(secret, "the key is <redacted> done")
        big = events[4]["msg"]["params"]["update"]
        self.assertRegex(big["content"]["text"], r"…\[truncated 45056 bytes\]$")
        self.assertEqual(len(big["content"]["text"].encode()), 256 * 1024 + len("…[truncated 45056 bytes]".encode()))
        self.assertIs(big["_meta"]["phoneagent/truncated"], True)
        self.assertEqual(events[5]["event"], {"type": "truncated", "seq": 5})
        self.assertEqual(events[6]["msg"]["params"]["update"]["content"]["data"], "QUJD" * 100)  # base64 data is not touched
        self.assertNotIn(SECRET, (env.state / "acp" / sid / "log.jsonl").read_text())

    def test_every_structured_credential_case_is_absent_from_events_transcript_and_state(self):
        """Round 4 S2-01: the shared object cases, as the rawOutput of a tool update that went through the whole broker."""
        for case in json.loads(OBJECT_CASES.read_text())["cases"]:
            with self.subTest(case=case["name"]):
                env = self.env()
                sid = env.create()
                proc = env.proc(sid)
                proc.update("tool_call_update", toolCallId="t1", rawOutput=copy.deepcopy(case["input"]))
                wait_until(lambda: env.snap(sid)["head"] >= 4, 5)
                seen = [json.dumps(env.all(sid)), json.dumps(env.ok("GET", f"/v1/acp/sessions/{sid}/transcript"))]
                for path in (env.state / "acp" / sid).rglob("*"):
                    if path.is_file() and path.name != "adapter.log":
                        seen.append(path.read_text(errors="replace"))
                for text in case["absent"]:
                    for where in seen:
                        self.assertNotIn(text, where)
                for text in [] if "jsonrpc" in case["input"] else case["present"]:  # a whole frame (an elicitation request) is no tool output
                    self.assertIn(text, seen[0])

    def test_protocol_identifiers_are_not_redacted(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        token_like = "sk-ant-" + "x" * 30
        proc.update("tool_call", toolCallId=token_like, title="t", status="pending", kind="other", uri=token_like)
        wait_until(lambda: env.snap(sid)["head"] >= 4, 5)
        update = env.all(sid)[3]["msg"]["params"]["update"]
        self.assertEqual((update["toolCallId"], update["uri"]), (token_like, token_like))

    def test_the_client_event_is_redacted_but_the_adapter_gets_the_prompt_as_sent(self):
        env = self.env()
        sid = env.create()
        proc, frame = env.start_turn(sid, text=f"use {SECRET} please")
        self.assertIn(SECRET, json.dumps(frame))
        self.assertNotIn(SECRET, json.dumps(env.all(sid)))

    def test_every_error_is_json_with_a_code_and_internal_errors_do_not_leak(self):
        env = self.env()
        with mock.patch.object(env.broker, "route", side_effect=RuntimeError("secret detail sk-ant-abcdefghijklmnopqrstuvwxyz0123")):
            status, body = env.api("GET", "/v1/acp/sessions")
        self.assertEqual((status, body), (500, {"error": "internal error", "code": "internal"}))

    # --- limits, availability, health -------------------------------------------------------------------------

    def test_limits_from_the_environment_only_in_test_mode(self):
        env = {"AGENTD_ACP_MAX_LIVE": "3", "AGENTD_ACP_IDLE_PARK": "2.5", "AGENTD_ACP_MAX_PENDING": "7", "AGENTD_ACP_LOG_BYTES": "1000"}
        real = acp_broker.Limits.from_env(env, False)
        self.assertEqual((real.live_adapters, real.idle_park, real.max_pending, real.log_bytes), (3, 300, 64, 8 * 1024 * 1024))
        test = acp_broker.Limits.from_env(env, True)
        self.assertEqual((test.live_adapters, test.idle_park, test.max_pending, test.log_bytes), (3, 2.5, 7, 1000))
        self.assertEqual(acp_broker.Limits.from_env({}, False).live_adapters, 2)
        self.assertEqual(acp_broker.Limits.from_env({"AGENTD_ACP_MAX_LIVE": "99"}, False).live_adapters, 8)
        self.assertEqual(set(test.as_dict()), {"live_adapters", "max_sessions", "max_pending", "long_polls", "log_bytes", "max_frame_bytes",
                                               "body_bytes", "page_bytes", "wait_max", "idle_park", "pending_ttl", "cancel_grace", "stall",
                                               "start_timeout", "term_grace", "send_next_max", "harness_op_wait", "revive_wait", "unstable"})
        self.assertEqual((test.send_next_max, test.harness_op_wait, test.revive_wait), (8, 30, 45))
        self.assertEqual(acp_broker.Limits.from_env({"AGENTD_ACP_REVIVE_WAIT": "2.5"}, True).revive_wait, 2.5)
        self.assertEqual(acp_broker.Limits.from_env({"AGENTD_ACP_REVIVE_WAIT": "2.5"}, False).revive_wait, 45)  # test mode only
        extra = {"AGENTD_ACP_MAX_SEND_NEXT": "3", "AGENTD_ACP_HARNESS_OP_WAIT": "1.5"}
        self.assertEqual(acp_broker.Limits.from_env(extra, True).as_dict()["send_next_max"], 3)
        self.assertEqual(acp_broker.Limits.from_env(extra, True).as_dict()["harness_op_wait"], 1.5)
        self.assertEqual((acp_broker.Limits.from_env(extra, False).send_next_max, acp_broker.Limits.from_env(extra, False).harness_op_wait), (8, 30))
        # the capability flags (docs/ACP.md 6.8): a real setting, not test-only, always published as a list
        self.assertEqual(acp_broker.Limits.from_env({}, False).as_dict()["unstable"], [])
        self.assertEqual(acp_broker.Limits.from_env({"AGENTD_ACP_UNSTABLE": "fork"}, False).as_dict()["unstable"], ["fork"])
        self.assertEqual(acp_broker.Limits.from_env({"AGENTD_ACP_UNSTABLE": " Fork, ,other,fork"}, False).as_dict()["unstable"], ["fork", "other"])
        # the idle scan of the harnesses' session lists (docs/ACP.md 6.7): off by default, a real setting (read outside test mode), never published
        self.assertEqual((acp_broker.Limits().import_scan, acp_broker.Limits().import_scan_first), (0, 300))
        self.assertEqual(acp_broker.Limits.from_env({}, False).import_scan, 0)
        self.assertEqual(acp_broker.Limits.from_env({}, False, import_scan=acp_broker.IMPORT_SCAN_DEFAULT).import_scan, 21600)
        scan = {"AGENTD_ACP_IMPORT_SCAN": "120", "AGENTD_ACP_IMPORT_SCAN_FIRST": "7.5"}
        for mode in (False, True):
            limits = acp_broker.Limits.from_env(scan, mode, import_scan=acp_broker.IMPORT_SCAN_DEFAULT)
            self.assertEqual((limits.import_scan, limits.import_scan_first), (120, 7.5))
            self.assertEqual(set(limits.as_dict()), set(test.as_dict()))
        self.assertEqual(acp_broker.Limits.from_env({"AGENTD_ACP_IMPORT_SCAN": "0"}, False, import_scan=21600).import_scan, 0)  # set to 0: off

    def agent_home(self, node="v22.3.0", present=("pi-acp", "pi", "claude-agent-acp", "claude", "codex-acp", "omp", "vibe-acp")):
        """A fake job user's home with executable stubs in ~/.local/bin (a directory and a non-executable file are not commands)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = pathlib.Path(tmp.name)
        bin_dir = home / ".local" / "bin"
        bin_dir.mkdir(parents=True)
        for name in present:
            body = {"omp": 'echo "omp 18.14.2"', "vibe-acp": 'echo "vibe-acp 3.0.4"'}.get(name, "exit 0")
            (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
            os.chmod(bin_dir / name, 0o755)
        if node:
            (bin_dir / "node").write_text(f'#!/bin/sh\necho "{node}"\n')
            os.chmod(bin_dir / "node", 0o755)
        return home, bin_dir

    def test_availability_needs_the_adapter_its_harness_and_node_for_the_job_user(self):
        home, bin_dir = self.agent_home(node="v22.3.0", present=("pi-acp", "pi", "claude-agent-acp", "claude", "codex-acp", "omp"))
        os.chmod(bin_dir / "codex-acp", 0o644)  # not executable: not there
        (bin_dir / "vibe-acp").mkdir()  # a directory is not a command
        broker = HermeticBroker(home / "state", Host(home), acp_broker.Limits(), launcher=FakeLauncher())
        got = {n: broker.resolve(n) for n in broker.defs}
        self.assertEqual(set(got), {"codex", "claude", "agy", "pi", "vibe"})  # omp is installed here and paused: not offered
        self.assertEqual(broker.resolve("omp"), (None, "unknown harness"))
        self.assertEqual(got["pi"], ([str(bin_dir / "pi-acp")], None))
        self.assertEqual(got["claude"], ([str(bin_dir / "claude-agent-acp")], None))
        self.assertEqual(got["codex"], (None, "codex-acp is not installed for the agent user"))
        self.assertEqual(got["vibe"], (None, "vibe-acp is not installed for the agent user"))
        self.assertEqual(got["agy"], (None, "agy is not installed for the agent user"))
        self.assertEqual(broker.available_names(), ["claude", "pi"])
        self.assertEqual(acp_broker.Broker.agent_path(broker), [f"{home}/.local/bin", "/usr/local/bin", "/usr/bin", "/bin"])

    def test_agys_acp_subcommand_is_probed_and_a_command_without_it_is_unavailable_with_a_plain_reason(self):
        """agy 1.4.12 answers `agy acp`; the VM's agy 1.4.2 answers "unexpected argument": unavailable, not a crash."""
        reason = "needs agy 1.4.12 or newer (agy update)"
        for label, body, expected in (("without the subcommand", 'echo "error: unexpected argument '"'acp'"' found" >&2; exit 2', (None, reason)),
                                      ("with the subcommand", 'echo "Usage: agy acp"', "has")):
            with self.subTest(label):
                home, bin_dir = self.agent_home()
                (bin_dir / "agy").write_text(f"#!/bin/sh\n{body}\n")
                os.chmod(bin_dir / "agy", 0o755)
                broker = HermeticBroker(home / "state", Host(home), acp_broker.Limits(), launcher=FakeLauncher())
                got = broker.resolve("agy")
                self.assertEqual(got, ([str(bin_dir / "agy"), "acp", "--disable-telemetry"], None) if expected == "has" else expected)
                self.assertEqual("agy" in broker.available_names(), expected == "has")
                entry = {e["name"]: e for e in broker.harnesses()["harnesses"]}["agy"]
                self.assertEqual((entry["available"], entry.get("reason")), (expected == "has", None if expected == "has" else reason))

    def test_the_underlying_harness_is_needed_too(self):
        home, bin_dir = self.agent_home(present=("pi-acp", "claude-agent-acp", "claude", "codex-acp"))
        broker = HermeticBroker(home / "state", Host(home), acp_broker.Limits(), launcher=FakeLauncher())
        self.assertEqual(broker.resolve("pi"), (None, "pi is not installed for the agent user"))
        self.assertEqual(broker.resolve("codex"), (None, "codex is not installed for the agent user"))
        self.assertIsNotNone(broker.resolve("claude")[0])

    def test_an_old_or_missing_node_is_a_plain_reason(self):
        for node, reason in (("v18.19.0", "needs Node 22 or newer: found 18"), ("v21.9.9", "needs Node 22 or newer: found 21"),
                             (None, "needs Node 22 or newer: Node is not installed for the agent user")):
            with self.subTest(node=node):
                home, _ = self.agent_home(node=node)
                # the harness stubs exist; node comes only from ~/.local/bin here, so a missing one must not be found elsewhere
                broker = HermeticBroker(home / "state", Host(home), acp_broker.Limits(), launcher=FakeLauncher())
                shell = home / "shell"  # only `sh`, so a Node outside ~/.local/bin cannot be found
                shell.mkdir()
                os.symlink("/bin/sh", shell / "sh")
                with mock.patch.object(broker, "agent_path", lambda: [f"{home}/.local/bin", str(shell)]):
                    broker.tools_cache = None
                    self.assertEqual(broker.resolve("claude"), (None, reason))
                    self.assertEqual(broker.resolve("codex")[1], "codex is not installed for the agent user")  # no codex stub here
                    self.assertIsNone(broker.resolve("omp")[0])  # paused (D65): not offered, installed or not

    def test_the_environment_of_each_adapter(self):
        home, bin_dir = self.agent_home(present=("pi-acp", "pi", "claude-agent-acp", "claude", "codex-acp", "codex", "omp", "vibe-acp"))
        broker = HermeticBroker(home / "state", Host(home), acp_broker.Limits(), launcher=FakeLauncher())
        self.assertEqual(broker.agent_env("s1", "pi")["PI_ACP_PI_COMMAND"], str(bin_dir / "pi"))
        self.assertEqual(broker.agent_env("s1", "claude")["CLAUDE_CODE_EXECUTABLE"], str(bin_dir / "claude"))
        codex = broker.agent_env("s1", "codex")
        self.assertEqual((codex["CODEX_PATH"], codex["NO_BROWSER"]), (str(bin_dir / "codex"), "1"))
        self.assertEqual(set(broker.agent_env("s1", "vibe")), {"PATH", "BROWSER", "AGENT_BROWSER_CDP", "PHONEAGENT_SESSION"})
        for name, need in acp_broker.ACP_NEEDS.items():  # no bypass or full-auto flag anywhere in the table (S1)
            argv = " ".join(acp_broker.ACP_ADAPTERS[name] or [])
            for forbidden in ("yolo", "bypass", "dangerously", "full-auto", "--auto"):
                self.assertNotIn(forbidden, argv + json.dumps(need))

    def test_adapter_versions_come_from_package_json_or_the_version_line(self):
        home, bin_dir = self.agent_home(present=("omp", "vibe-acp", "claude", "pi"))
        package = home / ".local" / "lib" / "node_modules" / "pi-acp"
        (package / "dist").mkdir(parents=True)
        (package / "package.json").write_text(json.dumps({"name": "pi-acp", "version": "0.0.34"}))
        (package / "dist" / "index.js").write_text("#!/usr/bin/env node\n")
        os.chmod(package / "dist" / "index.js", 0o755)
        os.symlink(package / "dist" / "index.js", bin_dir / "pi-acp")
        broker = HermeticBroker(home / "state", Host(home), acp_broker.Limits(), launcher=FakeLauncher())
        self.assertEqual(broker.adapter_version(broker.resolve("pi")[0]), "0.0.34")
        self.assertIsNone(broker.resolve("omp")[0])  # paused (D65): its version is not probed either
        self.assertNotIn("omp", broker.tools()["versions"])
        self.assertEqual(broker.adapter_version(broker.resolve("vibe")[0]), "vibe-acp 3.0.4")

    def test_the_tools_probe_runs_once_per_refresh_or_five_minutes_not_per_request(self):
        home, _ = self.agent_home()
        clock, launcher = FakeClock(), FakeLauncher()
        broker = HermeticBroker(home / "state", Host(home), acp_broker.Limits(), clock, launcher)
        for _ in range(5):
            broker.resolve("pi")
            broker.available_names()
        self.assertEqual(launcher.script_runs, 1)
        clock.advance(299)
        broker.resolve("pi")
        self.assertEqual(launcher.script_runs, 1)
        clock.advance(2)
        broker.resolve("pi")
        self.assertEqual(launcher.script_runs, 2)
        broker.tools(refresh=True)
        self.assertEqual(launcher.script_runs, 3)

    def test_test_acp_exists_only_in_test_mode_and_is_not_a_real_harness(self):
        home, _ = self.agent_home()
        with_test = HermeticBroker(home / "state", Host(home), acp_broker.Limits(), test_mode=True, test_cmd=f"{sys.executable} -u script.py")
        self.assertEqual(with_test.resolve("test-acp-plain"), ([sys.executable, "-u", "script.py", "--variant", "plain"], None))
        self.assertEqual(with_test.resolve("test-acp")[0][-2:], ["--variant", "default"])
        self.assertEqual({n for n in with_test.defs if n.startswith("test-")},
                         {"test-acp", "test-acp-resume", "test-acp-new", "test-acp-plain", "test-acp-auth", "test-acp-forget",
                          "test-acp-stuck", "test-acp-silent", "test-acp-load", "test-acp-full", "test-acp-hangrevive"})
        self.assertNotIn("test-acp", HermeticBroker(home / "state", Host(home), acp_broker.Limits(), test_mode=False,
                                                       test_cmd=sys.executable).defs)
        self.assertNotIn("test-acp", HermeticBroker(home / "state", Host(home), acp_broker.Limits(), test_mode=True).defs)

    def test_the_title_is_the_users_first_line_never_the_preferences_note(self):
        note = {"type": "text", "text": "How I like to work (my preferences)\n\n- short", "_meta": {"phoneagent/preferences": True}}
        self.assertEqual(acp_broker.user_title({"prompt": [note, {"type": "text", "text": "\n  Reply with the word ok\nmore"}]}), "Reply with the word ok")
        self.assertEqual(acp_broker.user_title({"prompt": [note]}), "")
        self.assertEqual(acp_broker.user_title(None), "")
        self.assertTrue(acp_broker.carries_note({"prompt": [{"type": "text", "text": "x"}, note]}))
        self.assertFalse(acp_broker.carries_note({"prompt": [{"type": "text", "text": "x"}]}))

    def test_the_real_adapter_table(self):
        self.assertEqual(acp_broker.ACP_ADAPTERS, {"codex": ["codex-acp"], "claude": ["claude-agent-acp"], "agy": ["agy", "acp", "--disable-telemetry"],
                                                   "pi": ["pi-acp"], "vibe": ["vibe-acp"]})

    def test_health_names_the_busiest_live_session_and_lists_all(self):
        env = self.env()
        a = env.create()
        b = env.create()
        env.start_turn(b)
        health = env.broker.health()
        self.assertEqual(health["live"], {"session": b, "state": "running"})
        self.assertEqual({e["session"] for e in health["live_sessions"]}, {a, b})
        self.assertEqual((health["enabled"], health["sessions"]), (True, 2))
        self.assertEqual(health["harnesses"], env.broker.available_names())
        self.assertEqual(health["limits"]["live_adapters"], 2)
        env.close_session(a)
        env.cancel(b)

    def test_harnesses_are_probed_with_initialize_only_and_cached(self):
        env = self.env()
        launcher = env.launcher
        body = env.ok("GET", "/v1/acp/harnesses")
        self.assertEqual(body["backend"], "vm")
        names = {h["name"]: h for h in body["harnesses"]}
        self.assertTrue(names["test-acp"]["available"])
        self.assertEqual(names["test-acp"]["adapter"], {"name": "fake", "version": "9.9", "deletes_harness_copy": False,
                                                              "can_import": False, "can_fork": False, "limit_note": None})
        self.assertEqual(names["test-acp"]["protocol_version"], 1)
        self.assertEqual(names["test-acp"]["agent_capabilities"]["loadSession"], True)
        self.assertIsNone(names["test-acp"]["signed_in"])
        self.assertFalse(names["codex"]["available"])
        probes = [p for p in launcher.procs if p.spec.session is None]
        self.assertEqual(len(probes), 11)  # the eleven test harnesses
        for probe in probes:
            self.assertEqual(probe.methods(), ["initialize"])  # nothing else is sent
            self.assertTrue(probe.spec.unit.startswith("agentd-acp-probe-"))
            self.assertTrue(probe.exit_event.is_set())
        env.ok("GET", "/v1/acp/harnesses")
        self.assertEqual(len([p for p in launcher.procs if p.spec.session is None]), 11)  # cached
        env.ok("GET", "/v1/acp/harnesses", query="refresh=1")
        self.assertEqual(len([p for p in launcher.procs if p.spec.session is None]), 22)

    def test_a_probe_that_gets_no_answer_makes_the_harness_unavailable(self):
        env = self.env()
        env.launcher.init = None
        real_start = env.launcher.start

        def silent(spec):
            proc = real_start(spec)
            proc.auto["initialize"] = lambda f: None
            proc.exit_event.wait(0.01)
            threading.Timer(0.3, proc.finish, args=(1,)).start()
            return proc
        env.launcher.start = silent
        names = {h["name"]: h for h in env.ok("GET", "/v1/acp/harnesses")["harnesses"]}
        self.assertEqual((names["test-acp"]["available"], names["test-acp"]["reason"]), (False, "the adapter did not answer initialize"))

    # --- events ------------------------------------------------------------------------------------------------

    def test_the_long_poll_returns_at_once_with_events_and_the_cap_is_eight(self):
        env = self.env(long_polls=2)
        sid = env.create()
        head = env.snap(sid)["head"]
        started = time.monotonic()
        page = env.events(sid, head - 1, wait=5)
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(len(page["events"]), 1)
        results = []
        threads = [threading.Thread(target=lambda: results.append(env.api("GET", f"/v1/acp/sessions/{sid}/events", query=f"after={head}&wait=1.5")))
                   for _ in range(2)]
        for thread in threads:
            thread.start()
        wait_until(lambda: env.broker.polls == 2, 3)
        status, body = env.api("GET", f"/v1/acp/sessions/{sid}/events", query=f"after={head}&wait=1")
        self.assertEqual((status, body["code"], body["retry_after"]), (503, "busy", 2))
        for thread in threads:
            thread.join(5)
        self.assertEqual([r[0] for r in results], [200, 200])
        self.assertEqual(env.broker.polls, 0)

    def test_a_waiting_poll_wakes_when_an_event_arrives(self):
        env = self.env()
        sid = env.create()
        head = env.snap(sid)["head"]
        got = []
        thread = threading.Thread(target=lambda: got.append((time.monotonic(), env.events(sid, head, wait=10))))
        thread.start()
        wait_until(lambda: env.broker.polls == 1, 3)
        sent = time.monotonic()
        env.proc(sid).chunk("wake")
        thread.join(5)
        self.assertLess(got[0][0] - sent, 0.25)
        self.assertEqual(describe(got[0][1]["events"][0]), "update:agent_message_chunk")

    def test_wait_is_capped_and_bad_cursors_are_refused(self):
        env = self.env(wait_max=0.3)
        sid = env.create()
        head = env.snap(sid)["head"]
        started = time.monotonic()
        page = env.events(sid, head, wait=100)
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual((page["events"], page["state"], page["head"]), ([], "idle", head))
        env.fails("GET", f"/v1/acp/sessions/{sid}/events", query=f"after={head + 1}", code="bad_cursor")
        env.fails("GET", f"/v1/acp/sessions/{sid}/events", query="after=-1", code="bad_request")
        env.fails("GET", f"/v1/acp/sessions/{sid}/events", query="after=a", code="bad_request")

    def test_a_poll_on_a_deleted_session_is_404(self):
        env = self.env()
        sid = env.create()
        head = env.snap(sid)["head"]
        got = []
        thread = threading.Thread(target=lambda: got.append(env.api("GET", f"/v1/acp/sessions/{sid}/events", query=f"after={head}&wait=5")))
        thread.start()
        wait_until(lambda: env.broker.polls == 1, 3)
        env.ok("POST", f"/v1/acp/sessions/{sid}/delete", query=f"client={CLIENT}")
        thread.join(5)
        self.assertEqual(got[0][0], 404)

    def test_replies_carry_the_hosts_clock_as_now(self):
        env = self.env()
        sid = env.create()
        env.clock.advance(1000)
        now = env.clock.wall()
        head = env.snap(sid)["head"]
        attached = env.ok("POST", f"/v1/acp/sessions/{sid}/attach", {"client": CLIENT, "name": "p"})
        for body in (env.ok("GET", "/v1/acp/sessions"), env.snap(sid), attached, env.events(sid, 0), env.events(sid, head),
                     env.events(sid, 0, wait=0), env.ok("GET", f"/v1/acp/sessions/{sid}/transcript"), env.close_session(sid)):
            self.assertEqual(body["now"], now)
        env.ok("GET", f"/v1/acp/sessions/{sid}/events", query="after=0")
        self.assertNotIn("now", env.ok("GET", "/v1/acp/sessions")["sessions"][0])  # once per reply, not per row

    def test_files_route_gives_the_work_directory(self):
        env = self.env()
        sid = env.create()
        reply = env.broker.dispatch("GET", f"/v1/acp/sessions/{sid}/files", "", None)
        self.assertEqual((reply.status, reply.files), (200, env.broker.sessions[sid].work))

    def test_unknown_routes_and_methods(self):
        env = self.env()
        for method, path in (("GET", "/v1/acp/nothing"), ("GET", "/v1/acp/sessions/xyz"), ("PUT", "/v1/acp/sessions"),
                             ("GET", "/v1/acp/sessions/0123456789abcdef/rpc"), ("POST", "/v1/acp/harnesses"), ("DELETE", "/v1/acp/sessions/0123456789abcdef")):
            self.assertEqual(env.api(method, path)[0], 404, (method, path))

    def test_shutdown_stops_every_adapter_and_waits(self):
        env = self.env()
        sid = env.create()
        other = env.create()
        procs = [env.proc(sid), env.proc(other)]
        env.broker.shutdown()
        self.assertTrue(all(p.exit_event.is_set() for p in procs))
        self.assertEqual(env.broker.live, set())


class SendNextTest(unittest.TestCase):
    """docs/ACP.md 6.4: a prompt that arrives while a turn exists waits for it; one prompt at a time reaches the adapter."""

    def env(self, **limits):
        return Env(self, **limits)

    @staticmethod
    def frame(request_id, text=None):
        return {"jsonrpc": "2.0", "id": request_id, "method": "session/prompt",
                "params": {"prompt": [{"type": "text", "text": text or f"next {request_id}"}]}}

    def start(self, env, queued=("p2", "p3")):
        """A session with the turn p1 running and the prompts `queued` waiting; (session id, adapter process, p1's frame at the adapter)."""
        sid = env.create()
        proc, first = env.start_turn(sid, text="first", request_id="p1")
        for request_id in queued:
            env.prompt(sid, f"next {request_id}", request_id)
        return sid, proc, first

    @staticmethod
    def answers(env, sid, request_id):
        return [e["msg"] for e in env.all(sid) if e["kind"] == "response" and e["msg"]["id"] == request_id]

    @staticmethod
    def dropped(env, sid):
        return [(e["request_id"], e["why"], e.get("stop_reason")) for e in host_events(env.all(sid), "queue_dropped")]

    @staticmethod
    def synthesized(why):
        return {"stopReason": "cancelled", "_meta": {"phoneagent/synthesized": True, "phoneagent/queue_dropped": why}}

    @staticmethod
    def dequeue(env, sid, request_id):
        return env.rpc(sid, {"jsonrpc": "2.0", "method": "_phoneagent/dequeue", "params": {"requestId": request_id}})

    @staticmethod
    def sent(proc, count):
        return wait_until(lambda: proc.prompts() if len(proc.prompts()) >= count else None, 5, f"{count} prompts at the adapter")

    def crash_with(self, env, sid, state):
        """A new agentd over a copy of the state directory with an older state.json (the log was written after that save)."""
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        shutil.copytree(env.state, root / "state", ignore=shutil.ignore_patterns(".*"))
        (root / "state" / "acp" / sid / "state.json").write_bytes(state)
        return Env(self, root / "state", FakeLauncher(), env.clock, **env.limits)

    def test_prompts_queue_in_order_and_go_one_at_a_time_after_a_normal_end(self):
        env = self.env(idle_park=10)
        sid = env.create()
        proc, first = env.start_turn(sid, text="first", request_id="p1")
        head = env.snap(sid)["head"]
        got = [env.prompt(sid, f"next p{n}", f"p{n}") for n in (2, 3)]
        self.assertEqual([(g["queued"], g["position"]) for g in got], [(True, 1), (True, 2)])
        events = env.all(sid)
        queued = [e for e in events if e["kind"] == "client" and e.get("queued") is True]
        self.assertEqual([(e["msg"]["id"], e["seq"]) for e in queued], [("p2", got[0]["seq"]), ("p3", got[1]["seq"])])
        [one] = [e for e in events if e["kind"] == "client" and e["msg"]["id"] == "p1"]
        self.assertNotIn("queued", one)  # a prompt that found no turn takes the ordinary route and is not marked
        snap = env.snap(sid)
        self.assertEqual([(q["request_id"], q["seq"]) for q in snap["send_next"]], [("p2", got[0]["seq"]), ("p3", got[1]["seq"])])
        self.assertEqual([q["request_id"] for q in env.ok("GET", "/v1/acp/sessions")["sessions"][0]["send_next"]], ["p2", "p3"])  # also in the lite
        self.assertEqual((snap["state"], snap["turn"]["request_id"]), ("running", "p1"))
        self.assertEqual(len(proc.prompts()), 1)  # an adapter never sees two prompts at once
        proc.reply(first, {"stopReason": "end_turn"})
        second = self.sent(proc, 2)[1]
        self.assertEqual(second["params"]["prompt"][0]["text"], "next p2")
        snap = env.snap(sid)
        self.assertEqual((snap["state"], snap["turn"]["request_id"], snap["turn"]["seq"]), ("running", "p2", got[0]["seq"]))
        self.assertEqual([q["request_id"] for q in snap["send_next"]], ["p3"])
        self.assertEqual([describe(e) for e in env.events(sid, head + 2, limit=1000)["events"]], ["response", "host:turn_ended", "host:turn_started"])
        self.assertEqual([(s["request_id"], s.get("from_queue")) for s in host_events(env.all(sid), "turn_started")], [("p1", None), ("p2", True)])
        self.assertNotIn("host:parked", env.kinds(sid))  # no idle in between: state, slot and idle timer are kept
        env.clock.advance(500)
        env.broker.tick()
        self.assertEqual(env.snap(sid)["state"], "running")
        proc.reply(second, {"stopReason": "end_turn"})
        third = self.sent(proc, 3)[2]
        self.assertEqual(third["params"]["prompt"][0]["text"], "next p3")
        proc.reply(third, {"stopReason": "end_turn"})
        snap = env.wait_state(sid, "idle")
        self.assertEqual((snap["send_next"], snap["turn"], snap["last_turn"]["stop_reason"]), ([], None, "end_turn"))
        for request_id in ("p1", "p2", "p3"):  # one answer each, the adapter's own
            [answer] = self.answers(env, sid, request_id)
            self.assertEqual(answer["result"], {"stopReason": "end_turn"})  # no "synthesized" marker
        self.assertEqual(self.dropped(env, sid), [])

    def test_every_normal_end_goes_on_with_the_queue(self):
        for stop in ("max_tokens", "max_turn_requests", "refusal"):
            with self.subTest(stop):
                env = self.env()
                sid, proc, first = self.start(env, queued=("p2",))
                proc.reply(first, {"stopReason": stop})
                self.sent(proc, 2)
                self.assertEqual((env.snap(sid)["state"], env.snap(sid)["turn"]["request_id"]), ("running", "p2"))
                self.assertEqual(self.dropped(env, sid), [])

    def test_the_bound_is_eight_by_default_and_a_full_queue_refuses_before_anything_is_recorded(self):
        env = self.env()
        sid, proc, first = self.start(env, queued=[f"q{n}" for n in range(8)])
        self.assertEqual(len(env.snap(sid)["send_next"]), 8)
        head = env.snap(sid)["head"]
        got = env.fails("POST", f"/v1/acp/sessions/{sid}/rpc", self.frame("q8"), query=f"client={CLIENT}", status=409, code="queue_full")
        self.assertEqual(env.snap(sid)["head"], head)
        self.assertNotIn(json.dumps("q8"), env.broker.sessions[sid].rpc_ids)  # the id is free: a retry later is a new prompt
        small = self.env(send_next_max=2)
        sid, proc, first = self.start(small, queued=("a", "b"))
        small.fails("POST", f"/v1/acp/sessions/{sid}/rpc", self.frame("c"), query=f"client={CLIENT}", status=409, code="queue_full")
        self.assertEqual(small.ok("GET", "/v1/acp/harnesses")["limits"]["send_next_max"], 2)
        self.assertEqual(env.ok("GET", "/v1/acp/harnesses")["limits"]["send_next_max"], 8)
        self.assertEqual(env.ok("GET", "/v1/acp/harnesses")["limits"]["harness_op_wait"], 30)

    def test_cancel_stops_the_turn_and_everything_queued_behind_it(self):
        env = self.env()
        sid, proc, first = self.start(env)
        env.cancel(sid)
        events = env.all(sid)
        at = next(i for i, e in enumerate(events) if e["kind"] == "client" and e["msg"].get("method") == "session/cancel")
        self.assertEqual([describe(e) for e in events[at + 1:]], ["response", "host:queue_dropped", "response", "host:queue_dropped"])
        self.assertEqual([e["msg"]["id"] for e in events[at + 1:] if e["kind"] == "response"], ["p2", "p3"])  # in queue order
        self.assertEqual(self.dropped(env, sid), [("p2", "cancelled", None), ("p3", "cancelled", None)])
        for request_id in ("p2", "p3"):
            [answer] = self.answers(env, sid, request_id)
            self.assertEqual(answer["result"], self.synthesized("cancelled"))
        self.assertEqual(env.snap(sid)["send_next"], [])
        wait_until(lambda: proc.notifications, 5, "session/cancel at the adapter")
        proc.reply(first, {"stopReason": "cancelled"})
        env.wait_state(sid, "idle")
        self.assertEqual(len(proc.prompts()), 1)  # neither was ever sent
        for request_id in ("p1", "p2", "p3"):
            self.assertEqual(len(self.answers(env, sid, request_id)), 1)
        self.assertEqual(self.dropped(env, sid), [("p2", "cancelled", None), ("p3", "cancelled", None)])  # nothing dropped twice

    def test_close_drops_the_queue_as_closed(self):
        env = self.env(cancel_grace=5)
        sid, proc, first = self.start(env)
        result = []
        thread = threading.Thread(target=lambda: result.append(env.close_session(sid)))
        thread.start()
        wait_until(lambda: proc.notifications, 5, "the cancel")
        self.assertEqual(self.dropped(env, sid), [("p2", "closed", None), ("p3", "closed", None)])
        proc.reply(first, {"stopReason": "cancelled"})
        thread.join(5)
        self.assertEqual(result[0]["state"], "parked")
        self.assertEqual((result[0]["send_next"], len(proc.prompts())), ([], 1))
        for request_id in ("p2", "p3"):
            [answer] = self.answers(env, sid, request_id)
            self.assertEqual(answer["result"], self.synthesized("closed"))

    def test_dequeue_removes_one_prompt_and_says_whether_it_did(self):
        env = self.env()
        sid, proc, first = self.start(env, queued=("p2", "p3", "p4"))
        head = env.snap(sid)["head"]
        got = self.dequeue(env, sid, "p3")
        self.assertEqual((got["accepted"], got["removed"]), (True, True))
        events = env.events(sid, head, limit=1000)["events"]
        self.assertEqual([describe(e) for e in events], ["client", "response", "host:queue_dropped"])
        self.assertEqual((events[0]["msg"]["method"], events[0]["seq"]), ("_phoneagent/dequeue", got["seq"]))  # recorded like every phone frame
        self.assertEqual(self.dropped(env, sid), [("p3", "dequeued", None)])
        self.assertEqual(self.answers(env, sid, "p3")[0]["result"], self.synthesized("dequeued"))
        self.assertEqual([q["request_id"] for q in env.snap(sid)["send_next"]], ["p2", "p4"])
        self.assertIs(self.dequeue(env, sid, "p3")["removed"], False)  # already dropped
        self.assertIs(self.dequeue(env, sid, "nope")["removed"], False)  # unknown
        self.assertEqual(len(self.dropped(env, sid)), 1)
        env.fails("POST", f"/v1/acp/sessions/{sid}/rpc", {"jsonrpc": "2.0", "method": "_phoneagent/dequeue", "params": {}},
                  query=f"client={CLIENT}", status=400, code="bad_request")
        env.ok("POST", f"/v1/acp/sessions/{sid}/attach", {"client": CLIENT, "name": "p"})
        env.fails("POST", f"/v1/acp/sessions/{sid}/rpc", {"jsonrpc": "2.0", "method": "_phoneagent/dequeue", "params": {"requestId": "p2"}},
                  query=f"client={OTHER}", status=409, code="not_controller")  # needs control
        proc.reply(first, {"stopReason": "end_turn"})
        second = self.sent(proc, 2)[1]
        self.assertEqual(second["params"]["prompt"][0]["text"], "next p2")
        self.assertIs(self.dequeue(env, sid, "p2")["removed"], False)  # already sent
        proc.reply(second, {"stopReason": "end_turn"})
        self.assertEqual(self.sent(proc, 3)[2]["params"]["prompt"][0]["text"], "next p4")  # p3 was skipped

    def test_a_turn_that_ends_any_other_way_drops_the_queue_with_its_stop_reason(self):
        cases = {"error": lambda proc, first: proc.reply(first, error={"code": -32603, "message": "boom"}),
                 "cancelled": lambda proc, first: proc.reply(first, {"stopReason": "cancelled"}),  # the adapter ended it by itself
                 "adapter_exited": lambda proc, first: proc.finish(-9)}
        for stop, end in cases.items():
            with self.subTest(stop):
                env = self.env()
                sid, proc, first = self.start(env)
                end(proc, first)
                env.wait_state(sid, "parked" if stop == "adapter_exited" else "idle")
                self.assertEqual(self.dropped(env, sid), [("p2", "turn_ended", stop), ("p3", "turn_ended", stop)])
                for request_id in ("p2", "p3"):
                    [answer] = self.answers(env, sid, request_id)
                    self.assertEqual(answer["result"], self.synthesized("turn_ended"))
                types = [describe(e) for e in env.all(sid)]
                self.assertLess(types.index("host:turn_ended"), types.index("host:queue_dropped"))
                self.assertEqual((len(proc.prompts()), env.snap(sid)["send_next"]), (1, []))

    def test_a_start_that_fails_drops_the_queue_behind_the_prompt_that_waited_for_it(self):
        env = self.env()
        sid = env.create()
        env.close_session(sid)
        gate = threading.Event()
        env.broker.hooks["launch_begin"] = lambda lifecycle, info: gate.wait(5)
        env.launcher.fail_next = OSError("no adapter")
        env.prompt(sid, "one", "p1")
        self.assertTrue(env.prompt(sid, "two", "p2")["queued"])  # the first prompt has a turn already, though nothing runs yet
        gate.set()
        snap = env.wait_state(sid, "failed")
        self.assertEqual(snap["error"]["code"], "adapter_start_failed")
        self.assertEqual(self.dropped(env, sid), [("p2", "turn_ended", "error")])
        self.assertEqual([len(self.answers(env, sid, request_id)) for request_id in ("p1", "p2")], [1, 1])

    def test_a_prompt_queues_behind_one_that_waits_for_its_adapter_and_follows_it(self):
        env = self.env()
        sid = env.create()
        env.close_session(sid)
        gate = threading.Event()
        env.broker.hooks["launch_begin"] = lambda lifecycle, info: gate.wait(5)
        env.prompt(sid, "one", "p1")
        self.assertIn(env.snap(sid)["state"], ("queued", "starting"))
        self.assertEqual(env.prompt(sid, "two", "p2")["position"], 1)
        gate.set()
        proc = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5, "the revived adapter")
        first = self.sent(proc, 1)[0]
        self.assertEqual(first["params"]["prompt"][0]["text"], "one")
        proc.reply(first, {"stopReason": "end_turn"})
        self.assertEqual(self.sent(proc, 2)[1]["params"]["prompt"][0]["text"], "two")

    def test_restart_drops_the_queue_visibly_before_the_other_recovery_events(self):
        env = self.env()
        sid, proc, first = self.start(env)
        saved = json.loads((env.state / "acp" / sid / "state.json").read_text())["send_next"]
        self.assertEqual([e["request_id"] for e in saved], ["p2", "p3"])
        self.assertEqual(set(saved[0]), {"request_id", "seq", "since"})  # no prompt content: that is in the log
        head = env.snap(sid)["head"]
        after = env.restart_after_crash()
        events = after.all(sid)[head:]
        self.assertEqual([describe(e) for e in events], ["response", "host:queue_dropped", "response", "host:queue_dropped",
                                                         "host:host_restarted", "response", "host:turn_ended"])
        self.assertEqual([(e["msg"]["id"], e["msg"]["result"]) for e in events if e["kind"] == "response" and e["msg"]["id"] != "p1"],
                         [("p2", self.synthesized("host_restarted")), ("p3", self.synthesized("host_restarted"))])
        self.assertEqual([(e["event"]["request_id"], e["event"]["why"]) for e in events if describe(e) == "host:queue_dropped"],
                         [("p2", "host_restarted"), ("p3", "host_restarted")])
        snap = after.snap(sid)
        self.assertEqual((snap["state"], snap["send_next"], snap["last_turn"]["stop_reason"]), ("parked", [], "host_restarted"))
        self.assertEqual(json.loads((after.state / "acp" / sid / "state.json").read_text())["send_next"], [])
        for request_id in ("p1", "p2", "p3"):
            self.assertEqual(len(self.answers(after, sid, request_id)), 1)
        again = after.restart_after_crash()  # a second restart finds nothing more to drop
        self.assertEqual(again.snap(sid)["head"], after.snap(sid)["head"])
        self.assertTrue(after.rpc(sid, self.frame("p2"))["replayed"])  # a retry of the dropped prompt is a replay, as for a lost turn

    def test_a_queued_prompt_the_durable_log_answered_already_is_not_answered_again(self):
        env = self.env()
        sid, proc, first = self.start(env)
        older = (env.state / "acp" / sid / "state.json").read_bytes()  # lists p2 and p3
        self.dequeue(env, sid, "p2")  # the log has p2's answer; a crash right here leaves the older state.json
        after = self.crash_with(env, sid, older)
        self.assertEqual(self.dropped(after, sid), [("p2", "dequeued", None), ("p3", "host_restarted", None)])
        for request_id in ("p1", "p2", "p3"):
            self.assertEqual(len(self.answers(after, sid, request_id)), 1)

    def test_forced_cancel_stall_and_expiry_drop_the_queue_as_cancelled(self):
        env = self.env(cancel_grace=5)  # a cancel first, then a prompt queued after it: the forced end of the turn drops it
        sid = env.create()
        proc, first = env.start_turn(sid, request_id="p1")
        env.cancel(sid)
        env.prompt(sid, "late", "p2")
        self.assertEqual([q["request_id"] for q in env.snap(sid)["send_next"]], ["p2"])
        env.clock.advance(6)
        env.broker.tick()
        self.assertEqual(self.dropped(env, sid), [("p2", "cancelled", None)])
        self.assertEqual(env.snap(sid)["last_turn"]["stop_reason"], "cancelled")
        env = self.env(stall=10, cancel_grace=5)
        sid, proc, first = self.start(env, queued=("p2",))
        env.clock.advance(11)
        env.broker.tick()
        self.assertIn("host:stalled", env.kinds(sid))
        self.assertEqual(self.dropped(env, sid), [("p2", "cancelled", None)])  # at the escalation, not when the turn ends
        env = self.env(pending_ttl=10)
        sid, proc, first = self.start(env, queued=("p2",))
        proc.ask(900)
        wait_until(lambda: env.snap(sid)["pending"], 5, "the pending request")
        env.clock.advance(11)
        env.broker.tick()
        self.assertIn("host:request_expired", env.kinds(sid))
        self.assertEqual(self.dropped(env, sid), [("p2", "cancelled", None)])

    def test_the_guard_is_checked_at_acceptance_and_again_when_a_prompt_is_taken_from_the_queue(self):
        env = self.env()
        sid, proc, first = self.start(env)
        env.broker.host.blocked = "LAN guard is not active (x)"
        status, body = env.api("POST", f"/v1/acp/sessions/{sid}/rpc", self.frame("p4"), f"client={CLIENT}")
        self.assertEqual((status, body["code"]), (503, "guard_not_active"))  # a queued prompt is refused like any prompt
        self.assertEqual([q["request_id"] for q in env.snap(sid)["send_next"]], ["p2", "p3"])
        proc.reply(first, {"stopReason": "end_turn"})
        snap = env.wait_state(sid, "idle")
        self.assertEqual((snap["last_turn"]["stop_reason"], snap["last_turn"]["error"]["code"]), ("error", "guard_not_active"))
        self.assertEqual(len(proc.prompts()), 1)  # p2 got its turn and ended error; nothing was sent
        [answer] = self.answers(env, sid, "p2")
        self.assertEqual((answer["error"]["code"], answer["error"]["data"]["stop_reason"]), (-32603, "error"))
        self.assertEqual(self.dropped(env, sid), [("p3", "turn_ended", "error")])
        self.assertEqual([describe(e) for e in env.all(sid)[-6:]],
                         ["response", "host:turn_ended", "response", "host:turn_ended", "response", "host:queue_dropped"])

    def test_a_replay_adds_nothing_and_a_different_body_is_id_reused(self):
        env = self.env()
        sid, proc, first = self.start(env, queued=("p2",))
        head, seq = env.snap(sid)["head"], env.snap(sid)["send_next"][0]["seq"]
        again = env.prompt(sid, "next p2", "p2")
        self.assertEqual((again["replayed"], again["seq"]), (True, seq))
        self.assertEqual((env.snap(sid)["head"], len(env.snap(sid)["send_next"])), (head, 1))
        env.fails("POST", f"/v1/acp/sessions/{sid}/rpc", self.frame("p2", "other"), query=f"client={CLIENT}", status=422, code="id_reused")
        self.dequeue(env, sid, "p2")
        self.assertTrue(env.prompt(sid, "next p2", "p2")["replayed"])  # remembered after it was dropped, too
        self.assertEqual(env.snap(sid)["send_next"], [])

    def test_the_transcript_starts_a_turn_at_the_turn_started_of_a_queued_prompt(self):
        env = self.env()
        sid = env.create()
        proc, first = env.start_turn(sid, request_id="p1")
        plan = lambda text: [{"content": text, "priority": "medium", "status": "pending"}]

        def settled(count):
            wait_until(lambda: len([e for e in env.all(sid) if describe(e) == "update:plan"]) >= count, 5, "the plan update")
        proc.update("plan", entries=plan("A"))
        settled(1)
        env.prompt(sid, "next", "p2")
        proc.update("plan", entries=plan("B"))
        settled(2)
        proc.reply(first, {"stopReason": "end_turn"})
        second = self.sent(proc, 2)[1]
        proc.update("plan", entries=plan("C"))
        settled(3)
        proc.reply(second, {"stopReason": "end_turn"})
        env.wait_state(sid, "idle")
        kept = [e["msg"]["params"]["update"]["entries"][0]["content"]
                for e in env.ok("GET", f"/v1/acp/sessions/{sid}/transcript")["events"] if describe(e) == "update:plan"]
        self.assertEqual(kept, ["B", "C"])  # the queued prompt split nothing: A and B were one turn, C is the next

    def test_a_shutdown_with_a_queue_drops_it_as_host_restarted(self):
        env = self.env()
        sid, proc, first = self.start(env)
        head = env.snap(sid)["head"]
        env.broker.shutdown()  # agentd stopping (SIGTERM): the same as the restart that follows it
        self.assertEqual(self.dropped(env, sid), [("p2", "host_restarted", None), ("p3", "host_restarted", None)])
        types = [describe(e) for e in env.all(sid)[head:]]
        self.assertEqual(types[:5], ["response", "host:queue_dropped", "response", "host:queue_dropped", "host:host_restarted"])
        for request_id in ("p1", "p2", "p3"):
            self.assertEqual(len(self.answers(env, sid, request_id)), 1)
        self.assertEqual(env.snap(sid)["send_next"], [])


class SteeringTest(unittest.TestCase):
    """docs/ACP.md 6.5: `_session/steering` injects a message into the running turn."""

    def env(self, supported=True, **limits):
        env = Env(self, **limits)
        if supported:
            env.launcher.init["_meta"] = {"steering": {"supported": True}}
        return env

    @staticmethod
    def steer(request_id="st1", prompt=None, **params):
        return {"jsonrpc": "2.0", "id": request_id, "method": "_session/steering",
                "params": dict({"prompt": [{"type": "text", "text": "also this"}] if prompt is None else prompt}, **params)}

    @staticmethod
    def post(env, sid, frame):
        return env.api("POST", f"/v1/acp/sessions/{sid}/rpc", frame, f"client={CLIENT}")

    @staticmethod
    def at_adapter(proc):
        return [r for r in proc.requests if r.get("method") == "_session/steering"]

    def refused(self, env, sid, frame, status, code):
        head = env.snap(sid)["head"]
        got, body = self.post(env, sid, frame)
        self.assertEqual((got, body.get("code")), (status, code), body)
        self.assertEqual(env.snap(sid)["head"], head)  # nothing was recorded
        self.assertNotIn(id_key(frame["id"]), env.broker.sessions[sid].rpc_ids)

    def test_the_flag_comes_from_the_top_level_meta_of_initialize_and_is_kept(self):
        env = self.env()
        sid = env.create()
        self.assertIs(env.snap(sid)["acp"]["steering"], True)
        self.assertNotIn("acp", env.ok("GET", "/v1/acp/sessions")["sessions"][0])
        self.assertIs(json.loads((env.state / "acp" / sid / "state.json").read_text())["acp"]["steering"], True)
        after = env.restart_after_crash()  # no adapter is running: the saved flag answers
        self.assertEqual((after.snap(sid)["state"], after.snap(sid)["acp"]["steering"]), ("parked", True))
        for label, init in (("absent", None), ("not true", {"steering": {"supported": "yes"}}), ("false", {"steering": {"supported": False}})):
            with self.subTest(label):
                plain = self.env(supported=False)
                if init:
                    plain.launcher.init["_meta"] = init
                self.assertIs(plain.snap(plain.create())["acp"]["steering"], False)

    def test_the_checks_come_in_the_contracts_order(self):
        plain = self.env(supported=False)
        sid = plain.create()
        self.refused(plain, sid, self.steer("a", prompt=[]), 400, "unsupported")  # first, whatever else is wrong
        env = self.env()
        sid = env.create()
        self.refused(env, sid, self.steer("b", prompt=[]), 400, "bad_request")
        self.refused(env, sid, self.steer("c", prompt=[{"type": "audio", "data": "AA", "mimeType": "audio/wav"}]), 400, "unsupported_content")
        self.refused(env, sid, self.steer("d"), 409, "not_running")  # idle: no turn
        env.close_session(sid)
        self.refused(env, sid, self.steer("e"), 409, "not_running")  # parked
        gate = threading.Event()
        env.broker.hooks["launch_begin"] = lambda lifecycle, info: gate.wait(5)
        env.prompt(sid, "one", "p1")  # a turn exists, but it has not been sent to an adapter
        self.refused(env, sid, self.steer("f"), 409, "not_running")
        gate.set()
        proc = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5, "the revived adapter")
        wait_until(lambda: proc.prompts(), 5, "the prompt")
        self.assertEqual(self.post(env, sid, self.steer("g"))[0], 202)  # sent: accepted

    def test_a_message_is_forwarded_with_prompt_required_recorded_and_its_outcome_relayed(self):
        env = self.env()
        sid = env.create()
        proc, first = env.start_turn(sid, request_id="p1")
        phone = self.steer("st1", _meta={"steering": {"queue": "followUp", "idleBehavior": "start"}, "other": 1})
        status, got = self.post(env, sid, phone)
        self.assertEqual((status, got["accepted"]), (202, True))
        self.assertNotIn("queued", got)  # a steering message is never queued
        [request] = wait_until(lambda: self.at_adapter(proc), 5, "the steering request at the adapter")
        self.assertEqual(request["params"]["sessionId"], "acp-1")
        self.assertEqual(request["params"]["prompt"], phone["params"]["prompt"])
        self.assertEqual(request["params"]["_meta"], {"steering": {"queue": "followUp", "idleBehavior": "promptRequired"}, "other": 1})
        [recorded] = [e for e in env.all(sid) if e["kind"] == "client" and e["msg"].get("method") == "_session/steering"]
        self.assertEqual((recorded["msg"]["params"]["_meta"]["steering"]["idleBehavior"], recorded["seq"]), ("start", got["seq"]))  # as the phone sent it
        self.assertNotIn("queued", recorded)
        again = self.post(env, sid, phone)
        self.assertEqual((again[0], again[1]["replayed"]), (202, True))
        self.assertEqual(len(self.at_adapter(proc)), 1)
        proc.reply(request, {"outcome": "injected"})
        [answer] = wait_until(lambda: [e for e in env.all(sid) if e["kind"] == "response" and e["msg"]["id"] == "st1"], 5, "the response")
        self.assertEqual(answer["msg"], {"jsonrpc": "2.0", "id": "st1", "result": {"outcome": "injected"}})
        snap = env.snap(sid)
        self.assertEqual((snap["state"], snap["turn"]["request_id"], len(host_events(env.all(sid), "turn_started"))), ("running", "p1", 1))
        status, _ = self.post(env, sid, self.steer("st2"))  # no _meta from the phone: the host still adds the idle behaviour
        self.assertEqual(status, 202)
        second = wait_until(lambda: self.at_adapter(proc)[1:], 5)[0]
        self.assertEqual(second["params"]["_meta"], {"steering": {"idleBehavior": "promptRequired"}})

    def test_a_big_image_in_a_steering_message_is_logged_without_its_data_but_the_adapter_gets_all_of_it(self):
        """HOST-08: the omission rule of prompts holds for steering: the event stays readable."""
        env = self.env()
        sid = env.create()
        proc, first = env.start_turn(sid, request_id="p1")
        big, small = "QUJD" * 150000, "QUJD" * 100  # 600000 characters, and a small one
        blocks = [{"type": "text", "text": "see"}, {"type": "image", "data": big, "mimeType": "image/png"},
                  {"type": "image", "data": small, "mimeType": "image/png"}]
        status, got = self.post(env, sid, self.steer("st1", prompt=blocks))
        self.assertEqual(status, 202, got)
        [request] = wait_until(lambda: self.at_adapter(proc), 5, "the steering request at the adapter")
        self.assertEqual([len(b.get("data", "")) for b in request["params"]["prompt"]], [0, len(big), len(small)])  # the adapter got it all
        page = env.events(sid, 0, limit=1000)
        [recorded] = [e for e in page["events"] if e["kind"] == "client" and e["msg"].get("method") == "_session/steering"]
        logged = recorded["msg"]["params"]["prompt"]
        self.assertEqual((logged[1]["data"], logged[1]["_meta"], logged[2]["data"]), ("", {"phoneagent/omitted_bytes": len(big)}, small))
        self.assertLess(len(json.dumps(page)), 900 * 1024 + 2048)
        self.assertLess(len(json.dumps(env.ok("GET", f"/v1/acp/sessions/{sid}/transcript"))), 900 * 1024 + 2048)

    def test_a_message_that_arrives_as_the_turn_ends_is_relayed_and_starts_nothing(self):
        env = self.env()
        sid = env.create()
        proc, first = env.start_turn(sid, request_id="p1")
        self.assertEqual(self.post(env, sid, self.steer("st1"))[0], 202)
        [request] = wait_until(lambda: self.at_adapter(proc), 5)
        proc.reply(first, {"stopReason": "end_turn"})
        env.wait_state(sid, "idle")
        proc.reply(request, {"outcome": "promptRequired"})  # the turn was over: the adapter does not start one behind the host's back
        [answer] = wait_until(lambda: [e for e in env.all(sid) if e["kind"] == "response" and e["msg"]["id"] == "st1"], 5)
        self.assertEqual(answer["msg"]["result"], {"outcome": "promptRequired"})
        snap = env.snap(sid)
        self.assertEqual((snap["state"], snap["send_next"], len(proc.prompts()), len(host_events(env.all(sid), "turn_started"))),
                         ("idle", [], 1, 1))
        self.assertEqual(env.snap(sid)["turn"], None)

    def test_an_adapter_that_ends_first_gives_the_one_synthesized_answer(self):
        env = self.env()
        sid = env.create()
        proc, first = env.start_turn(sid, request_id="p1")
        self.assertEqual(self.post(env, sid, self.steer("st1"))[0], 202)
        wait_until(lambda: self.at_adapter(proc), 5)
        proc.finish(-9)
        env.wait_state(sid, "parked")
        answers = [e["msg"] for e in env.all(sid) if e["kind"] == "response" and e["msg"]["id"] == "st1"]
        self.assertEqual(answers, [{"jsonrpc": "2.0", "id": "st1", "error": {
            "code": -32603, "message": "the adapter ended before it answered", "data": {"synthesized": True}}}])

    def test_steering_counts_as_a_settings_call_for_the_busy_limit(self):
        env = self.env()
        sid = env.create()
        proc, first = env.start_turn(sid, request_id="p1")
        for number in range(16):
            self.assertEqual(self.post(env, sid, self.steer(f"s{number}"))[0], 202)
        head = env.snap(sid)["head"]
        status, body = self.post(env, sid, self.steer("s16"))
        self.assertEqual((status, body["code"], body["retry_after"]), (429, "busy", 2))
        self.assertEqual(env.snap(sid)["head"], head)


class HarnessDeleteTest(unittest.TestCase):
    """docs/ACP.md 6.6: delete asks the harness to delete its own copy first; and the one-shot adapter operation it runs."""

    def env(self, delete=True, **limits):
        env = Env(self, **limits)
        if delete:
            env.launcher.caps["sessionCapabilities"]["delete"] = {}
        return env

    @staticmethod
    def delete(env, sid, body=None):
        return env.ok("POST", f"/v1/acp/sessions/{sid}/delete", body, query=f"client={CLIENT}")

    @staticmethod
    def parked(env, harness="test-acp"):
        """(session id, its adapter session id) of a session whose adapter is gone."""
        sid = env.create(harness)
        acp_id = env.snap(sid)["acp"]["session_id"]
        proc = env.proc(sid)
        env.close_session(sid)
        wait_until(lambda: proc.exit_event.is_set(), 5, "the adapter to stop")
        env.wait_state(sid, "parked")
        return sid, acp_id

    @staticmethod
    def one_shots(env):
        return [p for p in env.launcher.procs if p.spec.session is None]

    def gone(self, env, sid):
        self.assertFalse((env.state / "acp" / sid).exists())
        env.fails("GET", f"/v1/acp/sessions/{sid}", status=404, code="not_found")

    def test_a_live_idle_adapter_is_asked_and_so_is_one_in_the_middle_of_a_turn(self):
        env = self.env()
        sid = env.create()
        acp_id, proc = env.snap(sid)["acp"]["session_id"], env.proc(sid)
        answer = self.delete(env, sid)
        self.assertEqual((answer["harness_copy"], "harness_copy_reason" in answer), ("deleted", False))
        self.assertEqual(env.launcher.deleted, [("session/delete", acp_id, sid)])  # on the live adapter, not on a one-shot one
        self.assertTrue(proc.exit_event.is_set())
        self.assertEqual(self.one_shots(env), [])
        self.gone(env, sid)
        busy = env.create()
        proc, first = env.start_turn(busy, request_id="p1")
        self.assertEqual(self.delete(env, busy)["harness_copy"], "deleted")
        self.assertEqual([entry[0] for entry in env.launcher.deleted], ["session/delete", "session/delete"])
        self.assertEqual(self.one_shots(env), [])
        self.gone(env, busy)

    def test_a_parked_session_gets_a_one_shot_operation_with_initialize_only_before_the_call(self):
        env = self.env()
        sid, acp_id = self.parked(env)
        answer = self.delete(env, sid)
        self.assertEqual(answer["harness_copy"], "deleted")
        [one] = self.one_shots(env)
        self.assertEqual(one.methods(), ["initialize", "session/delete"])  # no session/load, no session/resume: no model quota
        self.assertEqual(one.sent[1]["params"], {"sessionId": acp_id})
        self.assertTrue(one.spec.unit.startswith("agentd-acp-probe-"))  # the probe's containment: its own scope, record, stop
        self.assertTrue(one.exit_event.is_set() and one.confirmed)
        self.assertEqual((env.broker.probe_owners, list((env.state / "acp" / "probe-owners").glob("*.json"))), ({}, []))
        self.assertEqual(env.launcher.deleted[-1], ("session/delete", acp_id, None))
        self.assertFalse(env.broker.op_active)
        self.gone(env, sid)

    def test_a_parked_delete_whose_one_shot_is_not_confirmed_stopped_deletes_nothing_until_a_stop_confirms(self):
        """HOST-02: the one-shot operation's scope is unconfirmed: the session, its files and its slot stay (409 not_stopped)."""
        env = self.env()
        sid, _ = self.parked(env)
        real = env.launcher.start
        env.launcher.start = lambda spec: (lambda proc: (setattr(proc, "contained", False) if spec.session is None else None, proc)[1])(real(spec))
        env.fails("POST", f"/v1/acp/sessions/{sid}/delete", query=f"client={CLIENT}", status=409, code="not_stopped")
        self.assertTrue((env.state / "acp" / sid).is_dir() and acp_broker.work_dir_for(env.state / "acp" / sid).is_dir())
        self.assertEqual(env.snap(sid)["state"], "parked")
        self.assertEqual(len(env.broker.probe_owners), 1)  # the scope is retried until it is confirmed
        env.launcher.start = real
        env.broker.host.stop_scope = lambda unit, wait=None: True
        env.clock.advance(61)
        env.broker.tick()
        wait_until(lambda: not env.broker.probe_owners, 5, "the scope confirmed")
        self.assertEqual(self.delete(env, sid)["harness_copy"], "deleted")
        self.gone(env, sid)

    def test_keep_asks_nobody(self):
        env = self.env()
        sid, _ = self.parked(env)
        answer = self.delete(env, sid, {"harness_copy": "keep"})
        self.assertEqual((answer["harness_copy"], answer["harness_copy_reason"]), ("kept", "keep requested"))
        self.assertEqual((env.launcher.deleted, self.one_shots(env)), ([], []))
        self.gone(env, sid)  # the host's files go regardless
        live = env.create()
        self.assertEqual(self.delete(env, live, {"harness_copy": "keep"})["harness_copy"], "kept")
        self.assertEqual(env.launcher.deleted, [])
        env.fails("POST", f"/v1/acp/sessions/{env.create()}/delete", {"harness_copy": "maybe"}, query=f"client={CLIENT}", status=400, code="bad_request")

    def test_an_adapter_without_a_delete_is_unsupported_and_nothing_is_started(self):
        env = self.env(delete=False)
        sid, _ = self.parked(env)
        answer = self.delete(env, sid)
        self.assertEqual(answer["harness_copy"], "unsupported")
        self.assertEqual((env.launcher.deleted, self.one_shots(env)), ([], []))
        self.gone(env, sid)

    def test_a_session_that_never_had_an_adapter_session_is_none(self):
        env = self.env()
        env.launcher.new_error = {"code": -32000, "message": "auth"}
        sid = env.create(ready=False)
        env.wait_state(sid, "failed")
        self.assertEqual(self.delete(env, sid)["harness_copy"], "none")
        self.assertEqual((env.launcher.deleted, self.one_shots(env)), ([], []))
        self.gone(env, sid)

    def test_the_table_of_harnesses_names_the_extension_request_and_a_refusal_means_kept(self):
        with mock.patch.dict(acp_broker.HARNESS_DELETE_METHOD, {"test-acp": "_session/delete"}):
            env = self.env(delete=False)  # advertises nothing: the table decides
            env.launcher.delete_answer = ("error", {"code": -32601, "message": "Method not found"})
            sid, acp_id = self.parked(env)
            answer = self.delete(env, sid)
            self.assertEqual((answer["harness_copy"], answer["harness_copy_reason"]), ("kept", "the adapter refused: Method not found"))
            self.assertEqual(env.launcher.deleted, [("_session/delete", acp_id, None)])
            self.gone(env, sid)
            env.launcher.delete_answer = ("result", {})
            other, _ = self.parked(env)
            self.assertEqual(self.delete(env, other)["harness_copy"], "deleted")
        self.assertEqual(acp_broker.HARNESS_DELETE_METHOD, {"vibe": "_session/delete"})

    def test_an_error_means_kept_with_its_text_masked_unless_it_says_the_copy_is_not_there(self):
        env = self.env()
        for answer, expected in ((("error", {"code": -32603, "message": "boom " + SECRET}), "kept"),
                                 (("error", {"code": -32002, "message": "gone"}), "deleted"),
                                 (("error", {"code": -32603, "message": "Session not found"}), "deleted")):
            env.launcher.delete_answer = answer
            sid, _ = self.parked(env)
            got = self.delete(env, sid)
            self.assertEqual(got["harness_copy"], expected)
            if expected == "kept":
                self.assertTrue(got["harness_copy_reason"].startswith("the adapter refused: boom "))
                self.assertNotIn(SECRET[10:], got["harness_copy_reason"])

    def test_an_adapter_that_does_not_answer_in_time_is_kept_and_the_files_go_anyway(self):
        env = self.env()
        env.launcher.delete_answer = None  # it reads the request and never answers
        live = env.create()
        answers = []
        thread = threading.Thread(target=lambda: answers.append(self.delete(env, live)))
        thread.start()
        wait_until(lambda: env.launcher.deleted, 5, "the request")
        env.clock.advance(31)
        thread.join(10)
        self.assertEqual((answers[0]["harness_copy"], answers[0]["harness_copy_reason"]), ("kept", "the adapter did not answer in time"))
        self.gone(env, live)
        parked, _ = self.parked(env)
        answers.clear()
        thread = threading.Thread(target=lambda: answers.append(self.delete(env, parked)))
        thread.start()
        wait_until(lambda: len(env.launcher.deleted) >= 2, 5, "the one-shot request")
        env.clock.advance(31)
        thread.join(10)
        self.assertEqual((answers[0]["harness_copy"], answers[0]["harness_copy_reason"]), ("kept", "the adapter did not answer in time"))
        [one] = self.one_shots(env)
        self.assertTrue(one.exit_event.is_set() and one.confirmed)  # a one-shot adapter that hangs is still stopped and confirmed
        self.gone(env, parked)

    def test_one_operation_runs_at_a_time_and_a_delete_that_cannot_get_its_turn_in_time_says_the_device_is_busy(self):
        env = self.env()
        first, _ = self.parked(env)
        second, _ = self.parked(env)
        gate, entered = threading.Event(), threading.Event()
        real = env.launcher.start

        def start(spec):
            if spec.session is None:
                entered.set()
                gate.wait(10)  # the first one-shot adapter is being launched, slowly
            return real(spec)
        env.launcher.start = start
        answers = {}
        one = threading.Thread(target=lambda: answers.update(first=self.delete(env, first)))
        one.start()
        wait_until(lambda: entered.is_set(), 5, "the first operation")
        two = threading.Thread(target=lambda: answers.update(second=self.delete(env, second)))
        two.start()
        while two.is_alive():  # the second delete waits for the operation slot, inside harness_op_wait
            env.clock.advance(31)
            two.join(0.05)
        self.assertEqual((answers["second"]["harness_copy"], answers["second"]["harness_copy_reason"]), ("kept", "the device is busy"))
        self.gone(env, second)
        gate.set()
        one.join(10)
        self.assertIn(answers["first"]["harness_copy"], ("deleted", "kept"))  # its own wait had run out meanwhile
        self.gone(env, first)
        self.assertFalse(env.broker.op_active)

    def test_a_delete_waits_for_the_operation_in_front_of_it_when_that_ends_in_time(self):
        env = self.env()
        first, _ = self.parked(env)
        second, _ = self.parked(env)
        gate, entered = threading.Event(), threading.Event()
        real = env.launcher.start

        def start(spec):
            if spec.session is None and not entered.is_set():
                entered.set()
                gate.wait(10)
            return real(spec)
        env.launcher.start = start
        answers = {}
        one = threading.Thread(target=lambda: answers.update(first=self.delete(env, first)))
        one.start()
        wait_until(lambda: entered.is_set(), 5, "the first operation")
        two = threading.Thread(target=lambda: answers.update(second=self.delete(env, second)))
        two.start()
        time.sleep(0.3)
        self.assertEqual(len(env.launcher.deleted), 0)  # the second one waits, nothing overlaps
        gate.set()
        one.join(10)
        two.join(10)
        self.assertEqual((answers["first"]["harness_copy"], answers["second"]["harness_copy"]), ("deleted", "deleted"))
        self.assertEqual(len(self.one_shots(env)), 2)

    def test_the_one_shot_operation_returns_responses_and_captured_updates_for_the_listing_and_import_to_come(self):
        env = self.env()
        argv, _ = env.broker.resolve("test-acp")
        real = env.launcher.start

        def start(spec):
            proc = real(spec)

            def listing(frame):
                proc.update("plan", entries=[])  # a notification before the answer: a load's replay looks like this
                return "result", {"sessions": [{"sessionId": "s1", "cwd": "/x"}], "nextCursor": None}
            proc.auto["session/list"] = listing
            return proc
        env.launcher.start = start
        done = env.broker.run_op("test-acp", argv, [("session/list", {"cwd": "/x"}), ("session/delete", {"sessionId": "s1"})],
                                 env.clock.mono() + 30, capture=True)
        self.assertTrue(done.started and done.contained)
        self.assertEqual(done.init["result"]["protocolVersion"], 1)
        self.assertEqual(done.answers[0]["result"]["sessions"][0]["sessionId"], "s1")  # any response, as it came
        self.assertEqual(done.answers[1]["result"], {})
        self.assertEqual([u["params"]["update"]["sessionUpdate"] for u in done.updates], ["plan"])
        [proc] = self.one_shots(env)
        self.assertEqual(proc.methods(), ["initialize", "session/list", "session/delete"])
        self.assertEqual(env.broker.probe_owners, {})
        # a step that is not answered with a result stops the rest
        env.launcher.start = lambda spec: (lambda p: (p.auto.update({"session/list": lambda f: ("error", {"code": -32601, "message": "no"})}), p)[1])(real(spec))
        done = env.broker.run_op("test-acp", argv, [("session/list", {}), ("session/delete", {"sessionId": "s1"})], env.clock.mono() + 30)
        self.assertEqual((done.answers[0]["error"]["code"], done.answers[1]), (-32601, None))

    def test_a_broker_refuses_an_unknown_revival_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                acp_broker.Broker(tmp, Host(tmp), revive_first="sideways")

    def test_the_snapshot_and_the_harness_entries_say_whether_a_delete_reaches_the_harness_copy(self):
        env = self.env()
        sid = env.create()
        self.assertIs(env.snap(sid)["adapter"]["deletes_harness_copy"], True)  # the adapter advertises sessionCapabilities.delete
        self.assertNotIn("deletes_harness_copy", env.ok("GET", "/v1/acp/sessions")["sessions"][0]["adapter"])  # the full snapshot only
        entries = {h["name"]: h for h in env.ok("GET", "/v1/acp/harnesses")["harnesses"]}
        self.assertIs(entries["test-acp"]["adapter"]["deletes_harness_copy"], True)
        self.assertIsNone(entries["codex"]["adapter"])  # not installed: no adapter object, so nothing to say
        plain = self.env(delete=False)
        sid = plain.create()
        self.assertIs(plain.snap(sid)["adapter"]["deletes_harness_copy"], False)
        self.assertIs({h["name"]: h for h in plain.ok("GET", "/v1/acp/harnesses")["harnesses"]}["test-acp"]["adapter"]["deletes_harness_copy"], False)
        with mock.patch.dict(acp_broker.HARNESS_DELETE_METHOD, {"test-acp": "_session/delete"}):  # a harness of the table (vibe) counts
            self.assertIs(plain.snap(sid)["adapter"]["deletes_harness_copy"], True)
        unknown = acp_broker.Session("0123456789abcdef", "test-acp", pathlib.Path("."), 0.0)
        self.assertIsNone(acp_broker.deletes_harness_copy(unknown.harness, unknown.acp["agent_capabilities"]))  # capabilities not known yet
        self.assertIs(acp_broker.deletes_harness_copy("vibe", {}), True)

    def test_a_one_shot_records_up_to_five_refused_requests_and_names_the_first_in_a_failure_reason(self):
        done = acp_broker.OneShot()  # the fake agent has no directive that sends a request during session/load: the helper is tested
        self.assertEqual(done.explain("the adapter refused: x"), "the adapter refused: x")  # no request: unchanged
        frames = [{"id": 1, "method": "elicitation/create", "params": {"message": "m" * 150, "title": "t"}},
                  {"id": 2, "method": "session/request_permission", "params": {"toolCall": {"title": "run it"}}},
                  {"id": 3, "method": "fs/read_text_file", "params": {"title": "a title"}}] + [{"id": n, "method": "terminal/create"} for n in range(4, 9)]
        for frame in frames:
            done.note_request(frame)
        self.assertEqual([m for m, _ in done.requests], ["elicitation/create", "session/request_permission", "fs/read_text_file",
                                                         "terminal/create", "terminal/create"])
        self.assertEqual([t for _, t in done.requests][:4], ["m" * 100, "run it", "a title", ""])
        suffix = f' [the adapter sent request: elicitation/create "{"m" * 100}"; refused]'
        self.assertEqual(done.explain("short"), "short" + suffix)
        long = done.explain("x" * 400)
        self.assertEqual(len(long), acp_broker.REASON_LIMIT)
        self.assertTrue(long.endswith(suffix))


class HarnessSessionsTest(unittest.TestCase):
    """docs/ACP.md 6.7 and 6.8: the harness's own sessions (list, import) and fork, each one a one-shot adapter operation."""

    REPLAY = [("user_message_chunk", {"messageId": "u1", "content": {"type": "text", "text": "first "}}),
              ("user_message_chunk", {"messageId": "u1", "content": {"type": "image", "data": "AAAA", "mimeType": "image/png"}}),
              ("user_message_chunk", {"messageId": "u1", "content": {"type": "text", "text": "question"}}),
              ("agent_thought_chunk", {"messageId": "a1", "content": {"type": "text", "text": "hmm"}}),
              ("agent_message_chunk", {"messageId": "a1", "content": {"type": "text", "text": "answer one"}}),
              ("tool_call", {"toolCallId": "t1", "title": "run it", "status": "pending"}),
              ("tool_call_update", {"toolCallId": "t1", "status": "completed"}),
              ("user_message_chunk", {"messageId": "u2", "content": {"type": "text", "text": "second " + SECRET}}),
              ("agent_message_chunk", {"messageId": "a2", "content": {"type": "text", "text": "answer two"}}),
              ("user_message_chunk", {"messageId": "u3", "content": {"type": "image", "data": "AAAA", "mimeType": "image/png"}})]  # no text: left out

    def env(self, list_=True, load=True, resume=True, fork=False, flag=False, cwd_bound=None, **limits):
        if flag:
            limits["unstable"] = ("fork",)
        env = Env(self, cwd_bound=cwd_bound, **limits)
        caps = env.launcher.caps
        caps["loadSession"] = load
        if list_:
            caps["sessionCapabilities"]["list"] = {}
        if not resume:
            caps["sessionCapabilities"].pop("resume")
        if fork:
            caps["sessionCapabilities"]["fork"] = {}
        return env

    @staticmethod
    def one_shots(env):
        return [p for p in env.launcher.procs if p.spec.session is None]

    @staticmethod
    def listing(env, query="harness=test-acp", status=200):
        return env.ok("GET", "/v1/acp/harness-sessions", query=query, status=status)

    @staticmethod
    def import_(env, session_id="h-1", status=201, **body):
        return env.ok("POST", "/v1/acp/sessions/import", dict({"harness": "test-acp", "session_id": session_id}, **body), status=status)

    @staticmethod
    def fork(env, sid, body=None, client=CLIENT, status=201):
        return env.ok("POST", f"/v1/acp/sessions/{sid}/fork", {} if body is None else body, query=f"client={client}", status=status)

    def made(self, env):
        """The session directories on disk (a failed import or fork leaves none) and the one-shot slot and probe records (never left)."""
        self.assertFalse(env.broker.op_active)
        self.assertEqual((env.broker.probe_owners, list((env.state / "acp" / "probe-owners").glob("*.json"))), ({}, []))
        dirs = sorted(p.name for p in (env.state / "acp").iterdir() if acp_broker.SESSION_ID.fullmatch(p.name))
        work = sorted(p.name for p in (env.state / "acp-work").iterdir()) if (env.state / "acp-work").exists() else []
        self.assertEqual(work, dirs)  # a work directory is never left without its session, nor a session without one (HOST-04)
        return dirs

    def delayed(self, env, entered, gate):
        """The one-shot adapter of the next operation is launched slowly: `entered` is set when it is asked for, it starts when `gate` is."""
        real = env.launcher.start

        def start(spec):
            if spec.session is None and not entered.is_set():
                entered.set()
                gate.wait(10)
            return real(spec)
        env.launcher.start = start

    # --- list ---------------------------------------------------------------------------------------------------------

    def test_a_listing_maps_the_adapters_fields_filters_by_cwd_pages_and_marks_what_was_imported(self):
        env = self.env()
        env.launcher.listing = [{"sessionId": f"h-{i}", "cwd": f"/home/u/p{i % 2}", "title": f"chat {i}", "updatedAt": f"2026-11-0{i}T10:00:00Z"}
                                for i in range(1, 5)]
        answer = self.listing(env)
        self.assertEqual(answer["harness"], "test-acp")
        self.assertEqual(answer["sessions"][0], {"session_id": "h-1", "cwd": "/home/u/p1", "title": "chat 1",
                                                 "updated_at": "2026-11-01T10:00:00Z", "imported": None})
        self.assertEqual([e["session_id"] for e in answer["sessions"]], ["h-1", "h-2", "h-3", "h-4"])
        self.assertNotIn("next_cursor", answer)
        self.assertNotIn("truncated", answer)
        [one] = self.one_shots(env)
        self.assertEqual((one.methods(), one.sent[1]["params"]), (["initialize", "session/list"], {}))  # no session/load: no model quota
        self.assertTrue(one.exit_event.is_set() and one.confirmed)
        self.made(env)
        filtered = self.listing(env, "harness=test-acp&cwd=/home/u/p1")
        self.assertEqual([e["session_id"] for e in filtered["sessions"]], ["h-1", "h-3"])
        self.assertEqual(env.launcher.listed[-1][0], {"cwd": "/home/u/p1"})
        env.launcher.list_page = 3
        first = self.listing(env)
        self.assertEqual(([e["session_id"] for e in first["sessions"]], first["next_cursor"]), (["h-1", "h-2", "h-3"], "3"))
        second = self.listing(env, "harness=test-acp&cursor=3")
        self.assertEqual(([e["session_id"] for e in second["sessions"]], "next_cursor" in second), (["h-4"], False))
        self.assertEqual(env.launcher.listed[-1][0], {"cursor": "3"})
        env.launcher.list_page = 100
        imported = self.import_(env, "h-3")["id"]
        marked = {e["session_id"]: e["imported"] for e in self.listing(env)["sessions"]}
        self.assertEqual(marked, {"h-1": None, "h-2": None, "h-3": imported, "h-4": None})

    def test_an_ordinary_session_with_the_same_adapter_id_is_not_an_import(self):
        env = self.env()
        sid = env.create()
        acp_id = env.snap(sid)["acp"]["session_id"]
        env.launcher.listing = [{"sessionId": acp_id, "cwd": "/x", "title": "mine"}]
        self.assertIsNone(self.listing(env)["sessions"][0]["imported"])
        self.assertEqual(self.import_(env, acp_id)["state"], "parked")  # not already_imported: only an import counts

    def test_a_listing_masks_cuts_and_skips_what_the_adapter_sends_badly(self):
        env = self.env()
        env.launcher.list_answer = ("result", {"sessions": [
            {"sessionId": "h-1", "cwd": f"/home/{SECRET}/p", "title": "t " + SECRET},
            {"sessionId": "h-2", "cwd": 7, "title": "x" * 300, "updatedAt": 1790000000.5},
            {"title": "no id"}, "junk", {"sessionId": "", "title": "empty id"}, {"sessionId": "h-3", "updatedAt": True}]})
        answer = self.listing(env)
        self.assertNotIn(SECRET[10:], json.dumps(answer))
        self.assertEqual([e["session_id"] for e in answer["sessions"]], ["h-1", "h-2", "h-3"])
        self.assertEqual((answer["sessions"][1]["cwd"], len(answer["sessions"][1]["title"]), answer["sessions"][1]["updated_at"]), (None, 120, 1790000000.5))
        self.assertEqual((answer["sessions"][2]["title"], answer["sessions"][2]["updated_at"]), (None, None))
        env.launcher.list_answer = "auto"
        env.launcher.listing = [{"sessionId": f"h-{i}"} for i in range(250)]
        env.launcher.list_page = 1000
        answer = self.listing(env)
        self.assertEqual((len(answer["sessions"]), answer.get("truncated")), (200, True))

    def test_a_listing_needs_the_capability_a_known_harness_and_sane_query_values(self):
        env = self.env(list_=False)
        env.fails("GET", "/v1/acp/harness-sessions", query="harness=test-acp", status=400, code="unsupported")
        [one] = self.one_shots(env)
        self.assertEqual(one.methods(), ["initialize"])  # initialize ran, nothing else was asked
        self.made(env)
        env = self.env()
        env.fails("GET", "/v1/acp/harness-sessions", query="harness=nope", status=400, code="unknown_harness")
        env.fails("GET", "/v1/acp/harness-sessions", query="harness=codex", status=400, code="unknown_harness")  # not installed
        env.fails("GET", "/v1/acp/harness-sessions", status=400, code="bad_request")
        env.fails("GET", "/v1/acp/harness-sessions", query="harness=", status=400, code="bad_request")
        for bad in ("cwd=relative", "cwd=/a/../b", "cwd=", "cwd=/a%20b%00", "cwd=/" + "x" * 1030, "cursor=", "cursor=" + "c" * 257, "cursor=a%20b"):
            env.fails("GET", "/v1/acp/harness-sessions", query="harness=test-acp&" + bad, status=400, code="bad_request")
        self.assertEqual(self.one_shots(env), [])  # nothing was started for any of them

    def test_a_listing_says_what_went_wrong_at_the_adapter(self):
        env = self.env()
        env.launcher.list_answer = ("error", {"code": -32603, "message": "boom " + SECRET})
        status, body = env.api("GET", "/v1/acp/harness-sessions", query="harness=test-acp")
        self.assertEqual((status, body["code"]), (502, "adapter_failed"))
        self.assertTrue(body["error"].startswith("boom ") and SECRET[10:] not in body["error"])
        env.launcher.list_answer = ("error", {"code": -32601})
        self.assertEqual(env.api("GET", "/v1/acp/harness-sessions", query="harness=test-acp")[1]["error"], "the adapter answered with error -32601")
        env.launcher.list_answer = "auto"
        env.launcher.fail_next = OSError(2, "no such adapter")
        status, body = env.api("GET", "/v1/acp/harness-sessions", query="harness=test-acp")
        self.assertEqual((status, body["code"], body["error"]), (502, "adapter_failed", "the adapter could not be started"))
        env.launcher.list_answer = None  # the adapter reads the request and never answers
        done = []
        thread = threading.Thread(target=lambda: done.append(env.api("GET", "/v1/acp/harness-sessions", query="harness=test-acp")))
        thread.start()
        while thread.is_alive():  # the wait ends harness_op_wait after the slot was had
            env.clock.advance(31)
            thread.join(0.05)
        self.assertEqual((done[0][0], done[0][1]["error"]), (502, "the adapter did not answer in time"))
        self.made(env)
        env.launcher.init["protocolVersion"] = 2
        env.launcher.list_answer = "auto"
        self.assertEqual(env.api("GET", "/v1/acp/harness-sessions", query="harness=test-acp")[1]["error"], "the adapter does not speak ACP version 1")

    def test_listing_import_and_fork_do_not_wait_for_each_other_but_wait_for_a_delete_in_front(self):
        env = self.env()
        self.assertEqual(env.broker.acquire_op(env.clock.mono() + 5, "import"), "ok")
        for kind in ("list", "import", "fork"):  # another one of the three runs: 409 at once, whatever the clock
            self.assertEqual(env.broker.acquire_op(env.clock.mono() + 5, kind), "conflict")
        env.fails("GET", "/v1/acp/harness-sessions", query="harness=test-acp", status=409, code="busy")
        env.fails("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "h-1"}, status=409, code="busy")
        self.assertEqual(self.one_shots(env), [])
        env.broker.release_op()
        self.assertEqual(env.broker.acquire_op(env.clock.mono() + 5, "delete"), "ok")
        done = []
        thread = threading.Thread(target=lambda: done.append(env.api("GET", "/v1/acp/harness-sessions", query="harness=test-acp")))
        thread.start()
        time.sleep(0.2)
        self.assertTrue(thread.is_alive())  # a delete runs: the listing waits inside harness_op_wait ...
        while thread.is_alive():
            env.clock.advance(31)
            thread.join(0.05)
        status, body = done[0]
        self.assertEqual((status, body["code"], body["retry_after"]), (503, "busy", 2))  # ... then says the device is busy
        env.broker.release_op()
        self.assertEqual(self.listing(env)["sessions"], [])
        self.assertFalse(env.broker.op_active)

    def test_a_second_listing_during_a_slow_one_is_409_and_the_first_still_answers(self):
        env = self.env()
        gate, entered = threading.Event(), threading.Event()
        self.delayed(env, entered, gate)
        first = []
        thread = threading.Thread(target=lambda: first.append(env.api("GET", "/v1/acp/harness-sessions", query="harness=test-acp")))
        thread.start()
        wait_until(entered.is_set, 5, "the first operation")
        env.fails("GET", "/v1/acp/harness-sessions", query="harness=test-acp", status=409, code="busy")
        gate.set()
        thread.join(10)
        self.assertEqual(first[0][0], 200)

    # --- import -------------------------------------------------------------------------------------------------------

    def test_an_import_loads_the_session_in_the_new_work_directory_and_records_its_history(self):
        env = self.env(list_=False)
        env.launcher.replay_frames = self.REPLAY
        answer = self.import_(env, "h-1", title="old chat")
        sid = answer["id"]
        self.assertEqual(answer, {"id": sid, "state": "parked", "imported": True})
        snap = env.snap(sid)
        self.assertEqual((snap["state"], snap["harness"], snap["title"], snap["acp"]["session_id"], snap["acp"]["context_reset"]),
                         ("parked", "test-acp", "old chat", "h-1", False))
        self.assertTrue(snap["acp"]["agent_capabilities"]["loadSession"] and snap["acp"]["protocol_version"] == 1)
        self.assertEqual((snap["modes"]["currentModeId"], [o["id"] for o in snap["config_options"]]), ("default", ["model", "flag"]))
        self.assertEqual((snap["adapter"]["name"], os.listdir(snap["work_dir"])), ("fake", []))  # a work directory of its own, empty
        [one] = self.one_shots(env)
        self.assertEqual(one.methods(), ["initialize", "session/load"])  # no list: the adapter advertises none
        self.assertEqual(one.sent[1]["params"], {"sessionId": "h-1", "cwd": snap["work_dir"], "mcpServers": []})  # never the harness's cwd
        self.assertEqual(one.spec.cwd, snap["work_dir"])
        self.assertTrue(one.exit_event.is_set() and one.confirmed)
        self.assertEqual(self.made(env), [sid])
        events = env.all(sid)
        self.assertEqual([describe(e) for e in events],
                         ["host:session_created", "host:imported", "client", "update:agent_thought_chunk", "update:agent_message_chunk",
                          "update:tool_call", "update:tool_call_update", "client", "update:agent_message_chunk"])
        self.assertEqual([e["seq"] for e in events], list(range(1, 10)))
        mark = events[1]["event"]
        self.assertEqual((mark["harness_session_id"], mark["cwd"], mark["events"]), ("h-1", None, 7))
        users = [e for e in events if e["kind"] == "client"]
        self.assertTrue(all(e["client"] == "imported" and e["imported"] is True for e in users))
        self.assertEqual([e["msg"] for e in users][0], {"jsonrpc": "2.0", "id": "imp-1", "method": "session/prompt",
                                                         "params": {"prompt": [{"type": "text", "text": "first question"}]}})
        self.assertEqual(users[1]["msg"]["id"], "imp-2")
        self.assertIn("second ", users[1]["msg"]["params"]["prompt"][0]["text"])
        self.assertNotIn(SECRET[10:], json.dumps(events))  # the replay is masked like any text
        updates = [e for e in events if e["kind"] == "update"]
        for event in updates:
            meta = event["msg"]["params"]["update"]["_meta"]
            self.assertEqual((meta["phoneagent/imported"], meta["phoneagent/seq"]), (True, event["seq"]))
        self.assertEqual([e["msg"]["params"]["update"]["messageId"] for e in updates if "messageId" in e["msg"]["params"]["update"]], ["a1", "a1", "a2"])
        self.assertFalse([e for e in events if e["kind"] == "response" or (e["kind"] == "host" and e["event"]["type"].startswith("turn_"))])
        transcript = env.ok("GET", f"/v1/acp/sessions/{sid}/transcript")["events"]
        [tool] = [e for e in transcript if describe(e) == "update:tool_call"]
        self.assertEqual(tool["msg"]["params"]["update"]["status"], "completed")  # the compaction handles a replayed tool call
        self.assertEqual((snap["head"], snap["tail"]), (9, 1))
        state = json.loads((env.state / "acp" / sid / "state.json").read_text())
        self.assertEqual((state["state"], state["acp"]["session_id"], state["imported"], state["harness"]), ("parked", "h-1", True, "test-acp"))
        self.assertIsNone(env.snap(sid)["controller"])  # the route needs no client

    def test_the_harness_title_and_cwd_come_from_its_listing_and_the_body_title_wins(self):
        env = self.env()
        env.launcher.list_page = 2
        env.launcher.listing = [{"sessionId": "h-1"}, {"sessionId": "h-2"}, {"sessionId": "h-3", "cwd": f"/home/{SECRET}/proj", "title": "From the harness"}]
        sid = self.import_(env, "h-3")["id"]
        [one] = self.one_shots(env)
        self.assertEqual([f["method"] for f in one.sent if "method" in f], ["initialize", "session/list", "session/list", "session/load"])
        self.assertEqual([f["params"] for f in one.sent if f.get("method") == "session/list"], [{}, {"cursor": "2"}])
        self.assertEqual(env.snap(sid)["title"], "From the harness")
        mark = env.all(sid)[1]["event"]
        self.assertTrue(mark["cwd"].startswith("/home/") and SECRET[10:] not in mark["cwd"])  # the adapter's own cwd, masked
        env.launcher.listing[2]["title"] = "ignored"
        self.assertEqual(env.snap(self.import_(env, "h-2", title="Mine")["id"])["title"], "Mine")
        env.launcher.replay_frames = [("session_info_update", {"title": "Titled by replay"})]
        env.launcher.listing = []
        self.assertEqual(env.snap(self.import_(env, "h-9")["id"])["title"], "Titled by replay")
        env.launcher.replay_frames = []
        self.assertEqual(env.snap(self.import_(env, "h-10")["id"])["title"], "")

    def test_an_adapter_that_cannot_load_is_asked_to_resume_and_one_that_can_do_neither_is_unsupported(self):
        env = self.env(list_=False, load=False)
        env.launcher.replay_frames = self.REPLAY  # not sent: a resume replays nothing
        sid = self.import_(env)["id"]
        [one] = self.one_shots(env)
        self.assertEqual(one.methods(), ["initialize", "session/resume"])
        self.assertEqual([describe(e) for e in env.all(sid)], ["host:session_created", "host:imported"])
        self.assertEqual(env.all(sid)[1]["event"]["events"], 0)
        env = self.env(load=False, resume=False)
        env.fails("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "h-1"}, status=400, code="unsupported")
        self.assertEqual(self.made(env), [])
        self.assertEqual(env.ok("GET", "/v1/acp/sessions")["sessions"], [])

    def test_the_same_harness_session_twice_is_already_imported_and_names_the_first(self):
        env = self.env()
        first = self.import_(env)["id"]
        again = env.fails("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "h-1"}, status=409, code="already_imported")
        self.assertEqual(again["id"], first)
        self.assertEqual(len(self.one_shots(env)), 1)  # refused before an adapter is started
        env.ok("POST", f"/v1/acp/sessions/{first}/delete", query=f"client={CLIENT}")
        self.assertEqual(self.import_(env)["state"], "parked")  # gone: it can be imported again

    def test_a_failed_import_is_422_with_the_adapters_reason_and_creates_nothing(self):
        env = self.env()
        env.launcher.load_known = {"h-1"}
        body = env.fails("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "gone"}, status=422, code="import_failed")
        self.assertEqual(body["error"], "session not found")
        env.launcher.load_error = {"code": -32603, "message": "boom " + SECRET}
        body = env.fails("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "h-1"}, status=422, code="import_failed")
        self.assertTrue(body["error"].startswith("boom ") and SECRET[10:] not in body["error"])
        env.launcher.load_error = {"code": -32000}
        self.assertEqual(env.fails("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "h-1"}, status=422, code="import_failed")["error"],
                         "the adapter answered with error -32000")
        env.launcher.load_error = None
        env.launcher.fail_next = OSError(2, "no such adapter")
        self.assertEqual(env.fails("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "h-1"}, status=422, code="import_failed")["error"],
                         "the adapter could not be started")
        env.launcher.init["protocolVersion"] = 2
        self.assertEqual(env.fails("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "h-1"}, status=422, code="import_failed")["error"],
                         "the adapter does not speak ACP version 1")
        env.launcher.init["protocolVersion"] = 1
        real = env.launcher.start
        env.launcher.start = lambda spec: (lambda p: (p.auto.update({"session/load": lambda f: None}), p)[1])(real(spec))  # never answers load
        done = []
        thread = threading.Thread(target=lambda: done.append(env.api("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "h-1"})))
        thread.start()
        while thread.is_alive():
            env.clock.advance(31)
            thread.join(0.05)
        self.assertEqual((done[0][0], done[0][1]["code"], done[0][1]["error"]), (422, "import_failed", "the adapter did not answer in time"))
        self.assertTrue(all(p.exit_event.is_set() and p.confirmed for p in self.one_shots(env)))  # an adapter that hangs is still stopped
        self.assertEqual(self.made(env), [])
        self.assertEqual(env.ok("GET", "/v1/acp/sessions")["sessions"], [])

    def test_the_data_of_an_adapter_error_is_part_of_the_reason_redacted_and_cut(self):
        env = self.env()
        env.launcher.load_known = {"h-1"}
        body = {"harness": "test-acp", "session_id": "h-1"}
        for label, error, reason in (
                ("a string", {"message": "Internal error", "data": "ENOENT: no such file or directory, chdir '/data/x'"},
                 "Internal error: ENOENT: no such file or directory, chdir '/data/x'"),
                ("details of an object", {"message": "Internal error", "data": {"code": 2, "details": "bad cwd", "message": "other"}},
                 "Internal error: bad cwd"),
                ("message of an object", {"message": "Internal error", "data": {"code": 2, "message": "bad cwd"}}, "Internal error: bad cwd"),
                ("another value", {"message": "Internal error", "data": {"code": 2, "n": [1, None]}}, 'Internal error: {"code":2,"n":[1,null]}'),
                ("a number", {"message": "Internal error", "data": 7}, "Internal error: 7"),
                ("no message", {"code": -32603, "data": "bad cwd"}, "bad cwd"),
                ("empty data", {"message": "Internal error", "data": ""}, "Internal error"),
                ("data already in the message", {"message": "failed: bad cwd", "data": "bad cwd"}, "failed: bad cwd")):
            with self.subTest(label):
                env.launcher.load_error = dict({"code": -32603}, **error)
                self.assertEqual(env.fails("POST", "/v1/acp/sessions/import", body, status=422, code="import_failed")["error"], reason)
        env.launcher.load_error = {"code": -32603, "message": "Internal error", "data": "token " + SECRET + " " + "x" * 500}
        text = env.fails("POST", "/v1/acp/sessions/import", body, status=422, code="import_failed")["error"]
        self.assertTrue(text.startswith("Internal error: token ") and len(text) == 300 and SECRET[10:] not in text)

    def test_import_checks_its_body_and_the_session_cap_before_it_starts_anything(self):
        env = self.env(max_sessions=1)
        for body, code in (([], "bad_request"), ({}, "bad_request"), ({"session_id": "x"}, "bad_request"), ({"harness": 4, "session_id": "x"}, "bad_request"),
                           ({"harness": "no-such", "session_id": "x"}, "unknown_harness"), ({"harness": "codex", "session_id": "x"}, "unknown_harness"),
                           ({"harness": "test-acp"}, "bad_request"), ({"harness": "test-acp", "session_id": ""}, "bad_request"),
                           ({"harness": "test-acp", "session_id": 5}, "bad_request"), ({"harness": "test-acp", "session_id": "a\nb"}, "bad_request"),
                           ({"harness": "test-acp", "session_id": "x" * 513}, "bad_request"),
                           ({"harness": "test-acp", "session_id": "x", "title": "y" * 121}, "bad_request"),
                           ({"harness": "test-acp", "session_id": "x", "title": 5}, "bad_request")):
            env.fails("POST", "/v1/acp/sessions/import", body, status=400, code=code)
        self.assertEqual(self.one_shots(env), [])
        self.import_(env)
        env.fails("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "h-2"}, status=409, code="too_many_sessions")
        self.assertEqual(len(self.one_shots(env)), 1)

    def test_an_import_with_config_restores_it_at_the_first_revival_before_the_prompt(self):
        env = self.env()
        sid = self.import_(env, "h-1", config={"model": "smart", "flag": True})["id"]
        self.assertEqual(env.broker.sessions[sid].unrestored, {"model": "smart", "flag": True})
        env.prompt(sid, "go", "p1")
        proc = wait_until(lambda: env.proc(sid), 5, "the adapter")
        wait_until(lambda: proc.prompts(), 5, "the prompt")
        self.assertEqual(proc.methods(), ["initialize", "session/resume", "session/set_config_option", "session/set_config_option", "session/prompt"])
        sets = [f["params"] for f in proc.sent if f.get("method") == "session/set_config_option"]
        self.assertEqual(sets, [{"sessionId": "h-1", "configId": "model", "value": "smart"},
                                {"sessionId": "h-1", "configId": "flag", "type": "boolean", "value": True}])
        self.assertEqual([r["id"] for r in host_events(env.all(sid), "config_restored")], ["model", "flag"])
        self.assertEqual(env.broker.sessions[sid].unrestored, {})

    def test_an_import_config_the_adapter_refuses_for_the_model_stops_the_prompt(self):
        env = self.env()
        sid = self.import_(env, "h-1", config={"model": "smart"})["id"]
        real = env.launcher.start

        def start(spec):
            proc = real(spec)
            proc.auto["session/set_config_option"] = lambda f: ("error", {"code": -32602, "message": "no such model"})
            return proc
        env.launcher.start = start
        env.prompt(sid, "go", "p1")
        wait_until(lambda: (env.snap(sid)["last_turn"] or {}).get("stop_reason") == "error", 5, "the refusal")
        self.assertEqual(env.proc(sid).prompts(), [])
        self.assertEqual([h["error"] for h in host_events(env.all(sid), "config_failed")], ["the adapter refused it"])
        self.assertEqual(env.broker.sessions[sid].unrestored, {"model": "smart"})

    def test_an_import_without_config_keeps_the_harness_settings_and_a_bad_config_is_400(self):
        env = self.env()
        sid = self.import_(env, "h-1")["id"]
        self.assertEqual(env.broker.sessions[sid].unrestored, {})
        for bad in ([], "x", {"model": 5}, {"model": None}, {"a": ["b"]}, {f"k{i}": "v" for i in range(33)}):
            env.fails("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "h-2", "config": bad}, status=400, code="bad_request")
        self.assertEqual(len(self.one_shots(env)), 1)

    def test_the_first_prompt_revives_an_imported_session_like_any_parked_one_also_after_a_restart(self):
        env = self.env()
        env.launcher.replay_frames = self.REPLAY[3:5]
        sid = self.import_(env, "h-1")["id"]
        work, before = env.snap(sid)["work_dir"], len(env.all(sid))
        env.rpc(sid, {"jsonrpc": "2.0", "id": "p1", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "go on"}]}})
        proc = env.proc(sid)
        frame = wait_until(lambda: (proc.prompts() or [None])[-1], 5, "the prompt at the adapter")
        self.assertEqual([f["method"] for f in proc.sent if "method" in f][:3], ["initialize", "session/resume", "session/prompt"])
        self.assertEqual(proc.sent[1]["params"], {"sessionId": "h-1", "cwd": work, "mcpServers": []})
        self.assertEqual(frame["params"]["sessionId"], "h-1")
        env.finish_turn(sid, proc, frame)
        events = env.all(sid)
        self.assertEqual(revivals(events), ["resume"])
        self.assertEqual(env.snap(sid)["acp"]["context_reset"], False)
        self.assertEqual(len([e for e in events if e.get("imported")]), 0)  # nothing replayed again; the prompt is an ordinary one
        # a restart: everything revival needs is in state.json
        restarted = env.restart_after_crash()
        self.assertEqual(restarted.snap(sid)["state"], "parked")
        self.assertEqual(restarted.snap(sid)["acp"]["session_id"], "h-1")
        restarted.rpc(sid, {"jsonrpc": "2.0", "id": "p2", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "again"}]}})
        proc = restarted.proc(sid)
        wait_until(lambda: proc.prompts(), 5, "the prompt after the restart")
        self.assertEqual(proc.sent[1]["method"], "session/resume")
        self.assertEqual(proc.sent[1]["params"]["sessionId"], "h-1")

    def test_the_old_revival_order_discards_the_replay_of_an_imported_session(self):
        env = Env(self, revive_first="load")
        env.launcher.replay_frames = self.REPLAY[3:5]
        env.launcher.caps["sessionCapabilities"]["list"] = {}
        sid = self.import_(env)["id"]
        before = [describe(e) for e in env.all(sid)]
        env.rpc(sid, {"jsonrpc": "2.0", "id": "p1", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "go on"}]}})
        proc = env.proc(sid)
        frame = wait_until(lambda: (proc.prompts() or [None])[-1], 5, "the prompt")
        self.assertEqual(proc.sent[1]["method"], "session/load")
        env.finish_turn(sid, proc, frame)
        events = env.all(sid)
        self.assertEqual([describe(e) for e in events][:len(before)], before)
        self.assertEqual(sum(1 for e in events if describe(e) == "update:agent_message_chunk"), 1)  # the revival's replay was discarded
        self.assertEqual(revivals(events), ["load"])

    def test_a_replay_larger_than_the_log_cap_is_trimmed_like_any_log_and_stays_usable(self):
        env = self.env(log_bytes=6000)
        frames = []
        for number in range(80):
            frames.append(("user_message_chunk", {"messageId": f"u{number}", "content": {"type": "text", "text": f"question {number} " + "q" * 100}}))
            frames.append(("agent_message_chunk", {"messageId": f"a{number}", "content": {"type": "text", "text": f"answer {number} " + "a" * 200}}))
        env.launcher.replay_frames = frames
        sid = self.import_(env)["id"]
        snap = env.snap(sid)
        self.assertEqual(snap["state"], "parked")
        self.assertEqual(snap["head"], 2 + 160)
        self.assertGreater(snap["tail"], 1)  # the oldest turns went
        self.assertLessEqual(env.broker.sessions[sid].log.size, 2 * 6000)
        page = env.events(sid, 0)
        self.assertEqual((page["gap"], page["events"]), (True, []))  # a client at the start is told to read the transcript
        transcript = env.ok("GET", f"/v1/acp/sessions/{sid}/transcript")
        users = [e["msg"]["params"]["prompt"][0]["text"] for e in transcript["events"] if e["kind"] == "client"]
        self.assertTrue(users[-1].startswith("question 79 ") and len(users) > 3)
        self.assertEqual(transcript["head"], 162)
        env.rpc(sid, {"jsonrpc": "2.0", "id": "p1", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "go on"}]}})
        proc = env.proc(sid)
        env.finish_turn(sid, proc, wait_until(lambda: (proc.prompts() or [None])[-1], 5, "the prompt"))

    # --- fork ---------------------------------------------------------------------------------------------------------

    def test_without_the_flag_there_is_no_fork_route_and_no_harness_says_fork(self):
        env = self.env(fork=True)  # the adapter can, the host's capability flag is off
        sid = env.create()
        env.fails("POST", f"/v1/acp/sessions/{sid}/fork", {}, query=f"client={CLIENT}", status=404, code="not_found")
        entries = env.ok("GET", "/v1/acp/harnesses")
        self.assertEqual(entries["limits"]["unstable"], [])
        self.assertFalse([h for h in entries["harnesses"] if h.get("fork")])
        self.assertEqual(env.broker.health()["limits"]["unstable"], [])
        self.assertEqual({tuple(p.methods()) for p in self.one_shots(env)}, {("initialize",)})  # the capability probes only: no fork was asked

    def test_with_the_flag_the_harness_entries_of_adapters_that_fork_say_so(self):
        env = self.env(fork=True, flag=True)
        entries = env.ok("GET", "/v1/acp/harnesses")
        self.assertEqual(entries["limits"]["unstable"], ["fork"])
        self.assertIs({h["name"]: h for h in entries["harnesses"]}["test-acp"]["fork"], True)
        self.assertNotIn("fork", {h["name"]: h for h in entries["harnesses"]}["codex"])  # not installed
        self.assertEqual(env.broker.health()["limits"]["unstable"], ["fork"])
        plain = self.env(flag=True)  # flag on, adapter without fork
        entries = plain.ok("GET", "/v1/acp/harnesses")
        self.assertEqual(entries["limits"]["unstable"], ["fork"])
        self.assertFalse([h for h in entries["harnesses"] if h.get("fork")])

    def adapters(self, env):
        return {h["name"]: h["adapter"] for h in env.ok("GET", "/v1/acp/harnesses")["harnesses"] if h.get("adapter")}

    def test_harness_entries_and_the_snapshot_say_what_can_be_imported_and_forked(self):
        self.assertEqual(list(acp_broker.CWD_BOUND), ["pi"])  # omp's entry is behind PAUSED_HARNESSES
        self.assertIn("cannot import or branch", acp_broker.OMP_CWD_NOTE)
        self.assertIn("cannot import one", acp_broker.CWD_BOUND["pi"])
        self.assertEqual(acp_broker.can_import_fork("pi", None, True, acp_broker.CWD_BOUND), (False, False, acp_broker.CWD_BOUND["pi"]))
        full = self.env(fork=True, flag=True)
        adapter = self.adapters(full)["test-acp"]
        self.assertEqual((adapter["can_import"], adapter["can_fork"], adapter["limit_note"]), (True, True, None))
        sid = full.create()
        snap = full.snap(sid)["adapter"]
        self.assertEqual((snap["can_import"], snap["can_fork"], snap["limit_note"]), (True, True, None))
        self.assertEqual(self.adapters(self.env(fork=True))["test-acp"]["can_fork"], False)  # flag off
        self.assertEqual(self.adapters(self.env(flag=True))["test-acp"]["can_fork"], False)  # adapter cannot
        self.assertEqual(self.adapters(self.env(load=False, resume=False))["test-acp"]["can_import"], False)
        self.assertEqual(self.adapters(self.env(load=False))["test-acp"]["can_import"], True)  # resume suffices
        plain = self.adapters(self.env(list_=False))["test-acp"]
        self.assertEqual((plain["can_import"], plain["can_fork"]), (False, False))

    def test_flags_are_null_while_capabilities_are_unknown(self):
        self.assertEqual(acp_broker.can_import_fork("test-acp", None, True, {}), (None, None, None))
        self.assertEqual(acp_broker.can_import_fork("omp", None, True, {"omp": acp_broker.OMP_CWD_NOTE}), (False, False, acp_broker.OMP_CWD_NOTE))

    def test_a_harness_on_the_known_limits_table_cannot_import_or_fork(self):
        note = "bound note"
        env = self.env(fork=True, flag=True, cwd_bound={"test-acp": note})
        adapter = self.adapters(env)["test-acp"]
        self.assertEqual((adapter["can_import"], adapter["can_fork"], adapter["limit_note"]), (False, False, note))
        self.assertIsNone(self.adapters(env)["test-acp-full"]["limit_note"])
        sid = env.create()
        snap = env.snap(sid)["adapter"]
        self.assertEqual((snap["can_import"], snap["can_fork"], snap["limit_note"]), (False, False, note))
        before = len(env.launcher.procs)
        error = env.fails("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "x"}, status=400, code="unsupported")
        env.fails("POST", f"/v1/acp/sessions/{sid}/fork", {}, query=f"client={CLIENT}", status=400, code="unsupported")
        self.assertEqual(len(env.launcher.procs), before)
        self.assertEqual([s["id"] for s in env.ok("GET", "/v1/acp/sessions")["sessions"]], [sid])
        self.assertEqual(env.api("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "x"})[1]["error"], note)

    def source(self, env, files=None):
        """A source session with two turns and a setting changed, parked: (broker id, its adapter session id, its events)."""
        sid = env.create(title="source chat", **({"files": files} if files else {}))
        env.proc(sid)
        for number, word in enumerate(("first question", "second question"), 1):
            env.prompt(sid, word, f"p{number}")
            proc = env.proc(sid)
            frame = wait_until(lambda: len(proc.prompts()) == number and proc.prompts()[-1], 5, "the prompt at the adapter")
            proc.chunk("answer ", message_id=f"m{number}")
            proc.chunk(word.split()[0], message_id=f"m{number}")
            if number == 2:
                proc.update("tool_call", toolCallId="t1", title="run it", status="pending")
                proc.update("tool_call_update", toolCallId="t1", status="completed")
            env.finish_turn(sid, proc, frame)
        env.rpc(sid, {"jsonrpc": "2.0", "id": "s1", "method": "session/set_config_option", "params": {"configId": "model", "value": "b"}})
        wait_until(lambda: any(e["kind"] == "response" and e["msg"].get("id") == "s1" for e in env.all(sid)), 5, "the setting")
        acp_id = env.snap(sid)["acp"]["session_id"]
        proc = env.proc(sid)
        env.close_session(sid)
        wait_until(proc.exit_event.is_set, 5, "the adapter to stop")
        env.wait_state(sid, "parked")
        return sid, acp_id, env.all(sid)

    def test_a_fork_is_a_parked_copy_with_the_sources_transcript_settings_and_a_new_adapter_session(self):
        env = self.env(fork=True, flag=True)
        sid, source_acp, source_events = self.source(env)
        source = env.snap(sid)
        before = len(self.one_shots(env))
        answer = self.fork(env, sid, {"title": "my fork"})
        forked = answer["id"]
        self.assertEqual(answer, {"id": forked, "state": "parked", "forked_from": sid})
        [one] = self.one_shots(env)[before:]
        self.assertEqual(one.methods(), ["initialize", "session/resume", "session/fork"])
        fork_snap = env.snap(forked)
        self.assertEqual(one.sent[1]["params"], {"sessionId": source_acp, "cwd": source["work_dir"], "mcpServers": []})
        self.assertEqual(one.sent[2]["params"], {"sessionId": source_acp, "cwd": fork_snap["work_dir"], "mcpServers": []})
        self.assertEqual(one.spec.cwd, fork_snap["work_dir"])
        self.assertNotEqual(fork_snap["work_dir"], source["work_dir"])
        self.assertEqual(os.listdir(fork_snap["work_dir"]), [])
        self.assertTrue(one.exit_event.is_set() and one.confirmed)
        self.assertEqual((fork_snap["state"], fork_snap["title"], fork_snap["harness"], fork_snap["acp"]["context_reset"]), ("parked", "my fork", "test-acp", False))
        self.assertTrue(fork_snap["acp"]["session_id"].startswith("fork-") and fork_snap["acp"]["session_id"] != source_acp)
        self.assertEqual(env.snap(sid)["head"], source["head"])  # the source is untouched
        self.assertEqual({o["id"]: o["currentValue"] for o in fork_snap["config_options"]}["model"], "b")  # its remembered settings
        self.assertEqual(fork_snap["acp"]["agent_capabilities"]["sessionCapabilities"]["fork"], {})
        events = env.all(forked)
        self.assertEqual([describe(e) for e in events[:2]], ["host:session_created", "host:forked"])
        self.assertEqual({k: events[1]["event"][k] for k in ("from", "at_seq")}, {"from": sid, "at_seq": source["head"]})
        compacted = [e for e in env.ok("GET", f"/v1/acp/sessions/{sid}/transcript")["events"] if describe(e) != "host:session_created"]
        copied = events[2:]
        self.assertEqual([describe(e) for e in copied], [describe(e) for e in compacted])
        self.assertEqual([e["seq"] for e in events], list(range(1, len(events) + 1)))  # renumbered from the new log's seq
        for old, new in zip(compacted, copied):
            self.assertEqual((old["t"], old["epoch"], old["kind"]), (new["t"], new["epoch"], new["kind"]))
            for key in ("msg", "client", "event"):
                if key in old:
                    left, right = json.loads(json.dumps(old[key])), json.loads(json.dumps(new[key]))
                    for item in (left, right):
                        meta = (item.get("params") or {}).get("update", {}).get("_meta") if key == "msg" else None
                        if meta:
                            meta.pop("phoneagent/seq", None)
                            meta.pop("phoneagent/folded", None)
                    self.assertEqual(left, right)
            update = new["msg"]["params"]["update"] if new["kind"] == "update" else None
            if update:
                self.assertEqual(update["_meta"]["phoneagent/seq"], new["seq"])
                self.assertNotIn("phoneagent/folded", update["_meta"])
        self.assertIn("second question", json.dumps([e["msg"] for e in copied if e["kind"] == "client"]))
        self.assertEqual(sum(1 for e in copied if describe(e) == "update:tool_call"), 1)  # the compaction came along
        self.assertEqual(env.snap(forked)["epoch"], max(e["epoch"] for e in copied))
        self.assertEqual(len(env.ok("GET", "/v1/acp/sessions")["sessions"]), 2)
        state = json.loads((env.state / "acp" / forked / "state.json").read_text())
        self.assertEqual((state["state"], state["acp"]["session_id"], state["imported"], state["next_request"]), ("parked", fork_snap["acp"]["session_id"], False, 0))
        # the first prompt revives the copy by its own adapter session id; the model it remembers is restored
        env.rpc(forked, {"jsonrpc": "2.0", "id": "f1", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "in the fork"}]}})
        proc = env.proc(forked)
        frame = wait_until(lambda: (proc.prompts() or [None])[-1], 5, "the prompt at the adapter")
        self.assertEqual(proc.sent[1]["method"], "session/resume")
        self.assertEqual(proc.sent[1]["params"]["sessionId"], fork_snap["acp"]["session_id"])
        env.finish_turn(forked, proc, frame)
        self.assertEqual(revivals(env.all(forked)), ["resume"])
        self.assertEqual(env.snap(sid)["state"], "parked")  # the source went on being what it was

    def picture_source(self, env):
        """A parked source whose one answer is a picture big enough to be spilled to its media directory: (id, the image's bytes, its media name)."""
        sid = env.create(title="pictures")
        proc = env.proc(sid)
        env.prompt(sid, "draw it", "p1")
        frame = wait_until(lambda: len(proc.prompts()) == 1 and proc.prompts()[-1], 5, "the prompt at the adapter")
        raw = b"\x89PNG\r\n\x1a\n" + os.urandom(600 * 1024)
        proc.update("agent_message_chunk", content={"type": "image", "data": base64.b64encode(raw).decode(), "mimeType": "image/png"}, messageId="m1")
        env.finish_turn(sid, proc, frame)
        env.close_session(sid)
        wait_until(proc.exit_event.is_set, 5, "the adapter to stop")
        env.wait_state(sid, "parked")
        return sid, raw, hashlib.sha256(raw).hexdigest()

    @staticmethod
    def pictures_of(env, sid):
        return [u["content"] for u in (e["msg"]["params"]["update"] for e in env.all(sid) if e["kind"] == "update")
                if isinstance(u.get("content"), dict) and u["content"].get("type") == "image"]

    def test_a_fork_keeps_its_own_copy_of_the_sources_spilled_pictures(self):
        """Review of #175: the copied events named a blob only the source had, so the fork's picture was gone (and so after the source's delete)."""
        env = self.env(fork=True, flag=True)
        sid, raw, name = self.picture_source(env)
        self.assertEqual((env.state / "acp" / sid / "media" / name).read_bytes(), raw)
        forked = self.fork(env, sid)["id"]
        self.assertEqual((env.state / "acp" / forked / "media" / name).read_bytes(), raw)
        [picture] = self.pictures_of(env, forked)
        self.assertEqual((picture["uri"], picture["data"]), ("pba-media:" + name, ""))
        self.assertEqual(picture["_meta"]["phoneagent/bytes"], len(raw))
        env.ok("POST", f"/v1/acp/sessions/{sid}/delete", {}, query=f"client={CLIENT}")
        self.assertFalse((env.state / "acp" / sid).exists())
        self.assertEqual((env.state / "acp" / forked / "media" / name).read_bytes(), raw)  # the fork outlives the source's pictures

    def test_a_fork_whose_source_picture_cannot_be_read_says_the_picture_is_unavailable(self):
        env = self.env(fork=True, flag=True)
        sid, raw, name = self.picture_source(env)
        (env.state / "acp" / sid / "media" / name).write_bytes(b"damaged")  # the content no longer hashes to its name
        forked = self.fork(env, sid)["id"]
        [picture] = self.pictures_of(env, forked)
        self.assertNotIn("uri", picture)  # no reference to a file the fork does not have
        self.assertEqual((picture["data"], picture["_meta"]["phoneagent/bytes"]), ("", len(raw)))
        self.assertFalse((env.state / "acp" / forked / "media" / name).exists())

    def test_a_fork_of_a_pad_session_gets_its_own_pad_copy_and_sends_it_on_fork_and_on_every_later_revival(self):
        with mock.patch.object(acp_broker, "PAD_HARNESSES", frozenset({"test-acp"})):
            env = self.env(fork=True, flag=True)
            pad_b64 = base64.b64encode(b"How I like to work:\n- Short.\n").decode()
            sid, source_acp, _ = self.source(env, files={"AGENTS.md": pad_b64})
            source_pad = str(env.state / "acp-pad" / sid)
            before = len(self.one_shots(env))
            forked = self.fork(env, sid)["id"]
            fork_pad = env.state / "acp-pad" / forked
            [one] = self.one_shots(env)[before:]
            self.assertEqual(one.sent[1]["params"]["additionalDirectories"], [source_pad])  # the source is brought live where it was made
            self.assertEqual(one.sent[2]["params"]["additionalDirectories"], [str(fork_pad)])  # the fork is made with its own copy
            self.assertEqual(os.listdir(fork_pad), ["AGENTS.md"])
            self.assertEqual((fork_pad / "AGENTS.md").read_bytes(), base64.b64decode(pad_b64))
            self.assertEqual(os.listdir(env.state / "acp-work" / forked), [])
            env.prompt(forked, "x", "p1")  # the first prompt revives the fork: its pad is sent again
            second = wait_until(lambda: (env.launcher.for_session(forked) or [None])[0], 5, "the fork's adapter")
            wait_until(lambda: "session/prompt" in second.methods(), 5)
            self.assertEqual(second.sent[1]["params"].get("additionalDirectories"), [str(fork_pad)])
            self.assertTrue(source_pad != str(fork_pad))

    def test_a_fork_whose_source_pad_cannot_be_read_fails_and_publishes_no_child(self):
        for how in ("missing", "unreadable"):
            with self.subTest(how), mock.patch.object(acp_broker, "PAD_HARNESSES", frozenset({"test-acp"})):
                env = self.env(fork=True, flag=True)
                sid, _, _ = self.source(env, files={"AGENTS.md": base64.b64encode(b"x").decode()})
                pad_file = env.state / "acp-pad" / sid / "AGENTS.md"
                if how == "missing":
                    pad_file.unlink()
                else:
                    pad_file.chmod(0)
                    if os.access(pad_file, os.R_OK):  # running as root: permission bits do not apply
                        pad_file.unlink()
                        pad_file.mkdir()  # a directory cannot be read as a file
                try:
                    answer = self.fork(env, sid, status=422)
                finally:
                    if pad_file.is_file():
                        pad_file.chmod(0o644)
                self.assertEqual(answer["code"], "fork_failed")
                self.assertEqual(self.made(env), [sid])  # no pad-less child session, directory or pad
                self.assertEqual(sorted(os.listdir(env.state / "acp-pad")), [sid])

    def test_a_live_idle_source_is_forked_too_and_a_load_only_adapter_discards_the_replay(self):
        env = self.env(fork=True, flag=True, resume=False)
        env.launcher.replay_frames = self.REPLAY[3:5]
        sid = env.create()
        proc, frame = env.start_turn(sid, "hello", "p1")
        env.finish_turn(sid, proc, frame)
        head = env.snap(sid)["head"]
        forked = self.fork(env, sid)["id"]
        [one] = self.one_shots(env)
        self.assertEqual(one.methods(), ["initialize", "session/load", "session/fork"])  # no session/resume advertised
        # The source's own adapter is parked first (Codex: "already has an active writer", Vibe: "Session is already open", measured in the VM on
        # 3 November 2026): its state is `parked` afterwards, and what the log gained is that park, nothing from the one-shot's load replay.
        self.assertEqual(env.snap(sid)["state"], "parked")
        after = [describe(e) for e in env.all(sid) if e["seq"] > head]
        self.assertEqual(after, ["host:parked"])
        self.assertEqual(sum(1 for e in env.all(forked) if describe(e) == "update:agent_thought_chunk"), 0)

    def test_a_fork_is_refused_for_an_adapter_without_fork_a_running_turn_another_client_and_a_session_without_an_adapter_id(self):
        env = self.env(flag=True)  # flag on, the adapter has no fork
        sid = env.create()
        env.fails("POST", f"/v1/acp/sessions/{sid}/fork", {}, query=f"client={CLIENT}", status=400, code="unsupported")
        self.assertEqual(self.one_shots(env), [])
        env = self.env(fork=True, flag=True)
        sid = env.create()
        env.fails("POST", f"/v1/acp/sessions/{sid}/fork", {}, query="client=short", status=400, code="bad_request")
        env.fails("POST", f"/v1/acp/sessions/{'0' * 16}/fork", {}, query=f"client={CLIENT}", status=404, code="not_found")
        env.fails("POST", f"/v1/acp/sessions/{sid}/fork", [], query=f"client={CLIENT}", status=400, code="bad_request")
        env.fails("POST", f"/v1/acp/sessions/{sid}/fork", {"title": "t" * 121}, query=f"client={CLIENT}", status=400, code="bad_request")
        env.ok("POST", f"/v1/acp/sessions/{sid}/attach", {"client": OTHER, "name": "Other"})
        env.fails("POST", f"/v1/acp/sessions/{sid}/fork", {}, query=f"client={CLIENT}", status=409, code="not_controller")
        env.ok("POST", f"/v1/acp/sessions/{sid}/attach", {"client": CLIENT, "name": "Mine"})
        proc, frame = env.start_turn(sid, "busy", "p1")
        env.fails("POST", f"/v1/acp/sessions/{sid}/fork", {}, query=f"client={CLIENT}", status=409, code="turn_active")
        env.finish_turn(sid, proc, frame)
        env.broker.sessions[sid].acp["session_id"] = None
        env.fails("POST", f"/v1/acp/sessions/{sid}/fork", {}, query=f"client={CLIENT}", status=409, code="not_ready")
        self.assertEqual(self.one_shots(env), [])
        self.assertEqual(len(env.ok("GET", "/v1/acp/sessions")["sessions"]), 1)

    def test_a_failed_fork_is_422_with_the_adapters_reason_and_creates_nothing(self):
        env = self.env(fork=True, flag=True)
        sid, source_acp, _ = self.source(env)
        dirs = self.made(env)
        env.launcher.fork_answer = ("error", {"code": -32603, "message": "nope " + SECRET})
        body = env.fails("POST", f"/v1/acp/sessions/{sid}/fork", {}, query=f"client={CLIENT}", status=422, code="fork_failed")
        self.assertTrue(body["error"].startswith("nope ") and SECRET[10:] not in body["error"])
        env.launcher.fork_answer = ("result", {"modes": None})  # an answer without the new session id
        self.assertEqual(env.fails("POST", f"/v1/acp/sessions/{sid}/fork", {}, query=f"client={CLIENT}", status=422, code="fork_failed")["error"],
                         "the adapter's answer has no session id")
        env.launcher.fork_answer = None
        env.launcher.resume_error = {"code": -32002, "message": "session not found"}  # the source cannot be brought live
        self.assertEqual(env.fails("POST", f"/v1/acp/sessions/{sid}/fork", {}, query=f"client={CLIENT}", status=422, code="fork_failed")["error"],
                         "session not found")
        self.assertEqual([m for p in self.one_shots(env)[-1:] for m in p.methods()], ["initialize", "session/resume"])  # nothing after the failure
        env.launcher.resume_error = None
        env.launcher.fail_next = OSError(2, "no such adapter")
        self.assertEqual(env.fails("POST", f"/v1/acp/sessions/{sid}/fork", {}, query=f"client={CLIENT}", status=422, code="fork_failed")["error"],
                         "the adapter could not be started")
        self.assertEqual(self.made(env), dirs)
        self.assertEqual([s["id"] for s in env.ok("GET", "/v1/acp/sessions")["sessions"]], [sid])
        self.assertEqual(env.snap(sid)["state"], "parked")

    def test_a_fork_counts_toward_the_session_cap_and_the_source_cannot_be_deleted_while_it_is_forked(self):
        env = self.env(fork=True, flag=True, max_sessions=1)
        sid = env.create()
        env.fails("POST", f"/v1/acp/sessions/{sid}/fork", {}, query=f"client={CLIENT}", status=409, code="too_many_sessions")
        self.assertEqual(self.one_shots(env), [])
        env = self.env(fork=True, flag=True)
        sid = env.create()
        gate, entered = threading.Event(), threading.Event()
        self.delayed(env, entered, gate)
        done = []
        thread = threading.Thread(target=lambda: done.append(env.api("POST", f"/v1/acp/sessions/{sid}/fork", {}, f"client={CLIENT}")))
        thread.start()
        wait_until(entered.is_set, 5, "the fork's adapter")
        env.fails("POST", f"/v1/acp/sessions/{sid}/delete", query=f"client={CLIENT}", status=409, code="busy")
        env.fails("POST", f"/v1/acp/sessions/{sid}/fork", {}, query=f"client={CLIENT}", status=409, code="busy")
        gate.set()
        thread.join(10)
        self.assertEqual(done[0][0], 201)
        env.ok("POST", f"/v1/acp/sessions/{sid}/delete", query=f"client={CLIENT}")  # after it: deletable again

    # --- round 3: HOST-02 (a one-shot not confirmed stopped keeps its directories) and HOST-04 (both roots go on a failure) ----------

    @staticmethod
    def unconfirmed(env):
        """Every one-shot adapter of this env reports a scope that could not be confirmed stopped."""
        real = env.launcher.start

        def start(spec):
            proc = real(spec)
            if spec.session is None:
                proc.contained = False
            return proc
        env.launcher.start = start
        return real

    @staticmethod
    def writes_before_refusing(env, method, answer):
        """Every one-shot adapter writes a file into its working directory, then refuses `method`."""
        real = env.launcher.start

        def start(spec):
            proc = real(spec)
            if spec.session is None:
                def handler(frame):
                    (pathlib.Path(frame["params"]["cwd"]) / "junk.txt").write_text("written before the refusal")
                    return answer
                proc.auto[method] = handler
            return proc
        env.launcher.start = start

    def test_a_failed_import_or_fork_removes_the_work_directory_too_with_what_the_adapter_wrote(self):
        env = self.env(fork=True, flag=True)
        sid, _, _ = self.source(env)
        dirs = self.made(env)  # made() also asserts that acp-work holds exactly the sessions' directories
        self.writes_before_refusing(env, "session/load", ("error", {"code": -32603, "message": "refused"}))
        env.fails("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "h-1"}, status=422, code="import_failed")
        self.assertEqual(self.made(env), dirs)
        self.writes_before_refusing(env, "session/fork", ("error", {"code": -32603, "message": "refused"}))
        env.fails("POST", f"/v1/acp/sessions/{sid}/fork", {}, query=f"client={CLIENT}", status=422, code="fork_failed")
        self.assertEqual(self.made(env), dirs)
        env.launcher.fork_answer = ("result", {"modes": None})  # answered, but without a session id: the same
        env.fails("POST", f"/v1/acp/sessions/{sid}/fork", {}, query=f"client={CLIENT}", status=422, code="fork_failed")
        self.assertEqual(self.made(env), dirs)

    def test_a_one_shot_that_is_not_confirmed_stopped_keeps_its_directories_and_publishes_nothing(self):
        for number, label in enumerate(("import fails", "import succeeds", "fork fails", "fork succeeds")):
            with self.subTest(label):
                env = self.env(fork=True, flag=True)
                sid, _, _ = self.source(env)
                before = self.made(env)
                self.unconfirmed(env)
                if label.endswith("fails"):
                    env.launcher.load_error = {"code": -32603, "message": "refused"}
                    env.launcher.fork_answer = ("error", {"code": -32603, "message": "refused"})
                if label.startswith("import"):
                    env.fails("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "h-1"}, status=409, code="not_stopped")
                else:
                    env.fails("POST", f"/v1/acp/sessions/{sid}/fork", {}, query=f"client={CLIENT}", status=409, code="not_stopped")
                self.assertEqual([s["id"] for s in env.ok("GET", "/v1/acp/sessions")["sessions"]], [sid])  # nothing is published
                private = sorted(p.name for p in (env.state / "acp").iterdir() if acp_broker.SESSION_ID.fullmatch(p.name))
                work = sorted(p.name for p in (env.state / "acp-work").iterdir())
                [held] = set(private) - set(before)
                self.assertEqual((work, held in env.broker.retained_ids()), (private, True))  # both directories stay, in the probe's record
                env.fails("GET", f"/v1/acp/sessions/{held}", status=404, code="not_found")
                env.fails("POST", f"/v1/acp/sessions/{held}/delete", query=f"client={CLIENT}", status=404, code="not_found")  # nothing to delete it by
                (record,) = (env.state / "acp" / "probe-owners").glob("*.json")
                self.assertEqual(json.loads(record.read_text())["retain"], [held])  # the session id: both directories derive from it
                target = env
                if number % 2:  # a restart in between finds them in the record and does not treat the directory as a session
                    target = env.restart_after_crash()
                    self.assertEqual((held in target.broker.sessions, held in target.broker.retained_ids()), (False, True))
                    self.assertTrue((target.state / "acp" / held).is_dir() and (target.state / "acp-work" / held).is_dir())
                target.broker.host.stop_scope = lambda unit, wait=None: True  # a later try confirms it
                target.clock.advance(61)
                target.broker.tick()
                wait_until(lambda: not target.broker.probe_owners, 5, "the scope confirmed")
                self.assertFalse((target.state / "acp" / held).exists() or (target.state / "acp-work" / held).exists())
                self.assertEqual(list((target.state / "acp" / "probe-owners").glob("*.json")), [])


class ImportableTest(unittest.TestCase):
    """docs/ACP.md 6.7: GET /v1/acp/importable counts, from memory, the harnesses' own sessions that the host saw in a listing or an idle scan
    and that are not a session of this host yet; the idle scan reads session/list of one harness at a time while the device is free."""

    env = HarnessSessionsTest.env
    one_shots = staticmethod(HarnessSessionsTest.one_shots)
    listing = staticmethod(HarnessSessionsTest.listing)
    import_ = staticmethod(HarnessSessionsTest.import_)
    fork = staticmethod(HarnessSessionsTest.fork)
    delayed = HarnessSessionsTest.delayed

    @staticmethod
    def importable(env):
        return env.ok("GET", "/v1/acp/importable")

    @staticmethod
    def entries(*ids):
        return [{"sessionId": i, "cwd": "/home/u/p", "title": f"chat {i}"} for i in ids]

    def scan_env(self, names=("test-acp",), **limits):
        """A broker whose idle scan is on (every 3600 s, the first after 300 s) and that knows only the named harnesses."""
        env = self.env(**dict({"import_scan": 3600, "idle_park": 10 ** 6}, **limits))
        env.broker.defs = {name: env.broker.defs[name] for name in names}
        env.logs = []
        env.broker.log = env.logs.append
        return env

    @staticmethod
    def scan(env, seconds=0):
        """Move the clock, run the timers once and wait for the scan thread that may have started."""
        env.clock.advance(seconds)
        env.broker.tick()
        wait_until(lambda: not env.broker.scan_busy, 5, "the scan to end")

    # --- the route ----------------------------------------------------------------------------------------------------

    def test_the_route_answers_null_before_anything_was_seen_and_starts_no_adapter(self):
        env = self.env()
        self.assertEqual(self.importable(env), {"count": None, "more": False, "harnesses": {}, "scanned_at": None})
        self.assertEqual(env.ok("GET", "/v1/acp/importable", query="harness=test-acp&x=1"), self.importable(env))  # query keys are ignored
        self.assertEqual(env.launcher.procs, [])
        for method in ("POST", "DELETE", "PUT"):
            env.fails(method, "/v1/acp/importable", status=404, code="not_found")
        env.fails("GET", "/v1/acp/importable/", status=404, code="not_found")
        env.launcher.listing = self.entries("h-1", "h-2")
        self.listing(env)
        started = len(env.launcher.procs)
        self.assertEqual(env.broker.acquire_op(env.clock.mono(), "delete"), "ok")  # the route neither touches the slot nor waits for it
        self.assertEqual(self.importable(env)["count"], 2)
        self.assertEqual((env.broker.op_active, env.broker.op_kind, len(env.launcher.procs)), (True, "delete", started))
        env.broker.release_op()

    def test_a_listing_without_cwd_fills_it_and_what_the_host_has_is_not_counted(self):
        env = self.env(fork=True, flag=True)
        native = env.create()
        native_acp = env.snap(native)["acp"]["session_id"]
        env.launcher.listing = self.entries("h-1", "h-2", "h-3", native_acp)
        self.assertEqual(self.importable(env)["count"], None)
        self.listing(env)
        answer = self.importable(env)
        self.assertEqual(answer, {"count": 3, "more": False, "harnesses": {"test-acp": 3}, "scanned_at": env.clock.wall()})  # the native session is not
        imported = self.import_(env, "h-1")["id"]
        self.assertEqual(self.importable(env)["harnesses"], {"test-acp": 2})  # at once, no new listing
        env.close_session(native)
        env.wait_state(native, "parked")
        wait_until(lambda: env.broker.sessions[native].lc.state == "gone", 5, "the native adapter gone")
        forked = self.fork(env, native)["id"]
        fork_acp = env.snap(forked)["acp"]["session_id"]
        env.launcher.listing = self.entries("h-1", "h-2", "h-3", native_acp, fork_acp)
        self.listing(env)
        self.assertEqual(self.importable(env)["harnesses"], {"test-acp": 2})  # h-2 and h-3: the imported, native and forked ones are the host's
        self.assertEqual(env.snap(imported)["state"], "parked")

    def test_a_listing_with_a_cwd_filter_never_touches_the_cache(self):
        env = self.env()
        env.launcher.listing = self.entries("h-1", "h-2")
        self.listing(env, "harness=test-acp&cwd=/home/u/p")
        self.assertIsNone(self.importable(env)["count"])
        self.listing(env)
        env.launcher.listing = self.entries("h-9")
        self.listing(env, "harness=test-acp&cwd=/home/u/p")
        self.assertEqual(self.importable(env)["count"], 2)  # the filtered answer neither replaced nor added

    def test_cursor_pages_add_and_a_listing_without_a_cursor_replaces_what_was_there(self):
        env = self.env()
        env.launcher.listing = self.entries(*[f"h-{i}" for i in range(1, 8)])
        env.launcher.list_page = 3
        self.listing(env)
        self.assertEqual({k: self.importable(env)[k] for k in ("count", "more")}, {"count": 3, "more": True})
        self.listing(env, "harness=test-acp&cursor=3")
        self.assertEqual({k: self.importable(env)[k] for k in ("count", "more")}, {"count": 6, "more": True})
        self.listing(env, "harness=test-acp&cursor=6")
        self.assertEqual({k: self.importable(env)[k] for k in ("count", "more")}, {"count": 7, "more": False})
        self.listing(env)  # the first page again: the entry is replaced by it
        self.assertEqual({k: self.importable(env)[k] for k in ("count", "more")}, {"count": 3, "more": True})
        env.launcher.list_page = 1000
        env.launcher.listing = self.entries(*[f"g-{i}" for i in range(250)])
        self.listing(env)  # the answer is cut at 200 entries: the rest is `more`
        self.assertEqual({k: self.importable(env)[k] for k in ("count", "more")}, {"count": 200, "more": True})
        env.launcher.listing = self.entries("a", "b")
        self.listing(env)
        self.assertEqual({k: self.importable(env)[k] for k in ("count", "more")}, {"count": 2, "more": False})

    def test_the_cache_holds_at_most_a_thousand_ids_per_harness(self):
        env = self.env()
        env.launcher.listing = self.entries(*[f"h-{i}" for i in range(1200)])
        env.launcher.list_page = 150
        self.listing(env)
        for start in range(150, 1200, 150):
            self.listing(env, f"harness=test-acp&cursor={start}")
        answer = self.importable(env)
        self.assertEqual((answer["count"], answer["more"]), (1000, True))

    def test_a_delete_that_removed_the_harness_copy_forgets_the_id_and_a_keep_leaves_it(self):
        env = self.env()
        env.launcher.caps["sessionCapabilities"]["delete"] = {}
        env.launcher.listing = self.entries("h-1", "h-2", "h-3")
        self.listing(env)
        first = self.import_(env, "h-1")["id"]
        self.assertEqual(self.importable(env)["count"], 2)
        answer = env.ok("POST", f"/v1/acp/sessions/{first}/delete", query=f"client={CLIENT}")
        self.assertEqual(answer["harness_copy"], "deleted")
        self.assertEqual(self.importable(env)["count"], 2)  # h-1 is gone from the harness: it does not come back as importable
        second = self.import_(env, "h-2")["id"]
        self.assertEqual(self.importable(env)["count"], 1)
        answer = env.ok("POST", f"/v1/acp/sessions/{second}/delete", {"harness_copy": "keep"}, query=f"client={CLIENT}")
        self.assertEqual(answer["harness_copy"], "kept")
        self.assertEqual(self.importable(env)["count"], 2)  # h-2 is importable again

    def test_a_harness_on_the_cwd_bound_table_or_not_available_is_left_out(self):
        env = self.env(cwd_bound={"test-acp-full": "cannot import"})
        env.launcher.listing = self.entries("h-1", "h-2")
        self.listing(env)
        self.listing(env, "harness=test-acp-full")
        self.listing(env, "harness=test-acp-new")
        answer = self.importable(env)
        self.assertEqual((answer["count"], answer["harnesses"]), (4, {"test-acp": 2, "test-acp-new": 2}))  # not the bound one
        saved = env.broker.defs["test-acp-new"]["argv"]
        env.broker.defs["test-acp-new"]["argv"] = None
        env.broker.defs["test-acp-new"]["reason"] = "gone"
        answer = self.importable(env)
        self.assertEqual((answer["count"], answer["harnesses"]), (2, {"test-acp": 2}))
        env.broker.defs["test-acp"]["argv"] = None
        env.broker.defs["test-acp"]["reason"] = "gone"
        self.assertEqual(self.importable(env), {"count": None, "more": False, "harnesses": {}, "scanned_at": None})  # nothing known of any counted harness
        env.broker.defs["test-acp-new"]["argv"] = saved
        self.assertEqual(self.importable(env)["harnesses"], {"test-acp-new": 2})

    def test_scanned_at_is_the_latest_time_and_more_is_any_more_of_the_counted_harnesses(self):
        env = self.env()
        env.launcher.listing = self.entries("h-1", "h-2", "h-3")
        env.launcher.list_page = 2
        self.listing(env)
        first = env.clock.wall()
        env.clock.advance(100)
        env.launcher.list_page = 100
        self.listing(env, "harness=test-acp-new")
        answer = self.importable(env)
        self.assertEqual((answer["count"], answer["more"], answer["scanned_at"]), (5, True, first + 100))
        self.assertIsInstance(answer["scanned_at"], float)

    def test_a_restart_forgets_it(self):
        env = self.env()
        env.launcher.listing = self.entries("h-1")
        self.listing(env)
        self.assertEqual(self.importable(env)["count"], 1)
        target = env.restart_after_crash()
        self.assertEqual(target.ok("GET", "/v1/acp/importable"), {"count": None, "more": False, "harnesses": {}, "scanned_at": None})

    # --- the idle scan ------------------------------------------------------------------------------------------------

    def test_the_scan_is_off_unless_it_is_set(self):
        env = self.env()
        env.launcher.listing = self.entries("h-1")
        env.clock.advance(10 ** 7)
        env.broker.tick()
        time.sleep(0.2)
        self.assertEqual((env.launcher.procs, env.broker.scan_busy, self.importable(env)["count"]), ([], False, None))

    def test_the_first_scan_comes_after_import_scan_first_and_the_next_after_import_scan(self):
        env = self.scan_env()
        env.launcher.listing = self.entries("h-1", "h-2", "h-3")
        self.scan(env)
        self.scan(env, 299)
        self.assertEqual(env.launcher.procs, [])
        self.scan(env, 1)
        [one] = self.one_shots(env)
        self.assertEqual((one.methods(), one.sent[1]["params"]), (["initialize", "session/list"], {}))  # no session/load: no model quota
        self.assertTrue(one.exit_event.is_set() and one.confirmed)
        answer = self.importable(env)
        self.assertEqual(answer, {"count": 3, "more": False, "harnesses": {"test-acp": 3}, "scanned_at": env.clock.wall()})
        self.assertEqual((env.broker.op_active, env.broker.probe_owners, env.logs), (False, {}, []))  # the record is settled, nothing logged on success
        self.scan(env, 3599)
        self.assertEqual(len(self.one_shots(env)), 1)
        env.launcher.listing = self.entries("h-1")
        self.scan(env, 1)
        self.assertEqual(len(self.one_shots(env)), 2)
        self.assertEqual(self.importable(env)["count"], 1)  # the entry is replaced

    def test_a_scan_reads_five_pages_at_most_and_keeps_a_thousand_ids_without_the_listing_cut(self):
        env = self.scan_env()
        env.launcher.listing = self.entries(*[f"h-{i}" for i in range(12)])
        env.launcher.list_page = 2
        self.scan(env, 300)
        [one] = self.one_shots(env)
        self.assertEqual([f["params"] for f in one.sent if f.get("method") == "session/list"],
                         [{}, {"cursor": "2"}, {"cursor": "4"}, {"cursor": "6"}, {"cursor": "8"}])
        answer = self.importable(env)
        self.assertEqual((answer["count"], answer["more"]), (10, True))
        env = self.scan_env()
        env.launcher.listing = self.entries(*[f"h-{i}" for i in range(1200)])
        env.launcher.list_page = 400
        self.scan(env, 300)
        answer = self.importable(env)
        self.assertEqual((answer["count"], answer["more"]), (1000, True))  # more than the 200 of a listing, at most the cap
        env = self.scan_env()
        env.launcher.listing = self.entries(*[f"h-{i}" for i in range(300)])
        self.scan(env, 300)
        answer = self.importable(env)
        self.assertEqual((answer["count"], answer["more"]), (300, False))

    def test_a_scan_never_runs_while_a_session_has_an_adapter_and_tries_again_after_ten_minutes(self):
        env = self.scan_env()
        env.launcher.listing = self.entries("h-1", "h-2")
        sid = env.create()
        proc = env.proc(sid)
        self.scan(env, 300)
        self.assertEqual(self.one_shots(env), [])
        self.scan(env, 599)
        self.assertEqual(self.one_shots(env), [])  # the retry period, not the next tick
        env.close_session(sid)
        wait_until(proc.exit_event.is_set, 5, "the adapter to stop")
        env.wait_state(sid, "parked")
        wait_until(lambda: env.broker.sessions[sid].lc.state == "gone", 5, "the lifecycle gone")
        self.scan(env, 1)  # 600 s after the busy pass
        self.assertEqual(len(self.one_shots(env)), 1)
        self.assertEqual(self.importable(env)["count"], 2)

    def test_a_scan_never_runs_while_a_session_is_starting_or_waits_for_a_place(self):
        env = self.scan_env(live_adapters=1, start_timeout=10 ** 6)
        env.launcher.listing = self.entries("h-1")
        gate = threading.Event()
        real = env.launcher.start
        env.launcher.start = lambda spec: (gate.wait(10), real(spec))[1] if spec.session is not None else real(spec)
        sid = env.ok("POST", "/v1/acp/sessions", {"harness": "test-acp"}, status=201)["id"]
        wait_until(lambda: env.broker.sessions[sid].lc.state == "starting", 5, "the adapter starting")
        waiting = env.ok("POST", "/v1/acp/sessions", {"harness": "test-acp"}, status=201)["id"]  # no place left: it waits
        wait_until(lambda: env.snap(waiting)["state"] == "queued", 5, "the second session queued")
        self.scan(env, 300)
        self.assertEqual(self.one_shots(env), [])
        self.scan(env, 600)  # the retry period after the busy pass: busy still
        self.assertEqual(self.one_shots(env), [])
        gate.set()
        env.wait_state(sid, "idle")

    def test_a_scan_never_runs_while_another_one_shot_holds_the_slot_and_does_not_wait_for_it(self):
        env = self.scan_env()
        env.launcher.listing = self.entries("h-1")
        self.assertEqual(env.broker.acquire_op(env.clock.mono(), "delete"), "ok")
        began = time.monotonic()
        self.scan(env, 300)
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual(self.one_shots(env), [])
        env.broker.release_op()
        self.scan(env, 599)
        self.assertEqual(self.one_shots(env), [])
        self.scan(env, 1)
        self.assertEqual(len(self.one_shots(env)), 1)
        self.assertEqual(self.importable(env)["count"], 1)

    def test_a_scan_takes_one_harness_a_pass_the_never_scanned_first_then_the_oldest(self):
        env = self.scan_env(("test-acp", "test-acp-new", "test-acp-full"))
        env.launcher.listing = self.entries("h-1")
        self.scan(env, 300)
        self.assertEqual((len(self.one_shots(env)), sorted(self.importable(env)["harnesses"])), (1, ["test-acp"]))
        self.scan(env, 1)
        self.assertEqual(sorted(self.importable(env)["harnesses"]), ["test-acp", "test-acp-new"])
        self.scan(env, 1)
        self.assertEqual((len(self.one_shots(env)), sorted(self.importable(env)["harnesses"])), (3, ["test-acp", "test-acp-full", "test-acp-new"]))
        self.scan(env, 1)
        self.assertEqual(len(self.one_shots(env)), 3)  # all three are done for 3600 s
        env.launcher.listing = self.entries("h-1", "h-2")
        self.scan(env, 3600)
        self.assertEqual(len(self.one_shots(env)), 4)
        self.assertEqual(self.importable(env)["harnesses"]["test-acp"], 2)  # the oldest (the first scanned) went first
        self.assertEqual(self.importable(env)["harnesses"]["test-acp-new"], 1)

    def test_two_scans_never_run_at_once(self):
        env = self.scan_env(("test-acp", "test-acp-new"))
        env.launcher.listing = self.entries("h-1")
        entered, gate = threading.Event(), threading.Event()
        self.delayed(env, entered, gate)
        env.clock.advance(300)
        env.broker.tick()
        wait_until(entered.is_set, 5, "the first scan's adapter")
        self.assertTrue(env.broker.scan_busy)
        for _ in range(3):
            env.clock.advance(1)
            env.broker.tick()
        self.assertEqual(env.launcher.procs, [])  # the second harness is due but waits: one scan at a time
        gate.set()
        wait_until(lambda: not env.broker.scan_busy, 5, "the first scan to end")
        self.assertEqual(sorted(self.importable(env)["harnesses"]), ["test-acp"])
        self.scan(env, 1)
        self.assertEqual(sorted(self.importable(env)["harnesses"]), ["test-acp", "test-acp-new"])

    def test_a_scan_skips_an_adapter_that_cannot_list_or_cannot_load_or_resume_and_one_that_is_not_there(self):
        for label, setup in (("no list", dict(list_=False)), ("no load or resume", dict(load=False, resume=False))):
            with self.subTest(label):
                env = self.env(import_scan=3600, **setup)
                env.broker.defs = {"test-acp": env.broker.defs["test-acp"]}
                env.logs = []
                env.broker.log = env.logs.append
                env.launcher.listing = self.entries("h-1")
                self.scan(env, 300)
                [one] = self.one_shots(env)
                self.assertEqual(one.methods(), ["initialize"])  # initialize ran, no session/list
                self.assertEqual((self.importable(env)["count"], env.logs, env.broker.op_active), (None, [], False))
                self.scan(env, 3599)
                self.assertEqual(len(self.one_shots(env)), 1)  # skipped for a whole period
        env = self.scan_env(cwd_bound={"test-acp": "bound"})
        self.scan(env, 300)
        self.scan(env, 10 ** 6)
        self.assertEqual(env.launcher.procs, [])
        env = self.scan_env()
        env.broker.defs["test-acp"]["argv"], env.broker.defs["test-acp"]["reason"] = None, "gone"
        self.scan(env, 300)
        self.assertEqual(env.launcher.procs, [])

    def test_the_retry_wait_doubles_with_each_busy_or_failed_scan_in_a_row_and_a_good_scan_starts_it_over(self):
        env = self.scan_env()
        env.launcher.listing = self.entries("h-1")
        wait = lambda: env.broker.scan_next["test-acp"] - env.clock.mono()  # noqa: E731
        self.assertEqual(env.broker.acquire_op(env.clock.mono(), "delete"), "ok")  # the slot is held: busy passes
        self.scan(env, 300)
        self.assertEqual((wait(), env.broker.scan_fails), (600, {"test-acp": 1}))
        self.scan(env, 600)
        self.assertEqual((wait(), env.broker.scan_fails), (1200, {"test-acp": 2}))
        env.broker.release_op()
        self.scan(env, 1200)  # a good scan: the count starts over, the wait is import_scan
        self.assertEqual((wait(), env.broker.scan_fails, len(self.one_shots(env))), (3600, {}, 1))
        env.launcher.list_answer = ("error", {"code": -32603, "message": "boom"})
        seen = []
        for _ in range(7):
            self.scan(env, 3600 if not seen else seen[-1])
            seen.append(wait())
        self.assertEqual(seen, [600, 1200, 2400, 4800, 9600, 19200, 19200])  # 600 * 2**min(n, 5)
        self.assertEqual(len(env.logs), 7)
        env.launcher.list_answer = "auto"
        self.scan(env, 19200)
        self.assertEqual((wait(), env.broker.scan_fails), (3600, {}))
        env.launcher.list_answer = ("error", {"code": -32603, "message": "boom"})
        self.scan(env, 3600)
        self.assertEqual(wait(), 600)  # after the good scan the first failure waits the base again
        env.launcher.list_answer = "auto"
        env.launcher.caps["sessionCapabilities"].pop("list")  # a skipped (cannot-import) harness resets too
        self.scan(env, 600)
        self.assertEqual((wait(), env.broker.scan_fails), (3600, {}))

    def test_a_scan_whose_first_answer_fails_logs_one_line_and_tries_again_after_ten_minutes(self):
        env = self.scan_env()
        env.launcher.listing = self.entries("h-1")
        env.launcher.list_answer = ("error", {"code": -32603, "message": "boom " + SECRET})
        self.scan(env, 300)
        self.assertEqual(len(env.logs), 1)
        self.assertTrue(env.logs[0].startswith("acp import scan test-acp: boom ") and SECRET[10:] not in env.logs[0])
        self.assertIsNone(self.importable(env)["count"])
        self.assertEqual((env.broker.op_active, env.broker.probe_owners), (False, {}))
        env.launcher.list_answer = "auto"
        self.scan(env, 599)
        self.assertEqual(len(self.one_shots(env)), 1)
        self.scan(env, 1)
        self.assertEqual(len(self.one_shots(env)), 2)
        self.assertEqual((self.importable(env)["count"], len(env.logs)), (1, 1))
        env = self.scan_env()
        env.launcher.fail_next = OSError(2, "no such adapter")
        self.scan(env, 300)
        self.assertEqual(len(env.logs), 1)
        self.assertEqual(env.launcher.procs, [])

    def test_the_scan_never_picks_a_harness_on_the_skip_table_and_still_scans_the_others(self):
        """agy (docs/HARDENING_BACKLOG.md §28): a fake harness named agy that is available is still left alone; a user's own listing of it is not refused."""
        self.assertIn("agy", acp_broker.SCAN_SKIP)
        env = self.scan_env(("test-acp",))
        env.broker.defs = {"agy": dict(env.broker.defs["test-acp"]), "test-acp": env.broker.defs["test-acp"], "test-acp-new": dict(env.broker.defs["test-acp"])}
        env.broker.real = frozenset()  # every name is a test harness here: agy resolves like the others
        self.assertIsNotNone(env.broker.resolve("agy")[0])
        env.launcher.listing = self.entries("h-1")
        for seconds in (300, 1, 1, 3600, 1, 1, 3600, 10 ** 6, 1):
            self.scan(env, seconds)
        self.assertNotIn("agy", env.broker.scan_last)
        self.assertEqual(sorted(self.importable(env)["harnesses"]), ["test-acp", "test-acp-new"])  # the others were scanned, more than once
        self.assertGreater(len(self.one_shots(env)), 2)
        before = len(self.one_shots(env))
        env.ok("GET", "/v1/acp/harness-sessions", query="harness=agy")  # a user's own listing works
        self.assertEqual(len(self.one_shots(env)), before + 1)

    def test_a_new_session_and_its_first_turn_never_wait_for_a_scan_that_is_running(self):
        env = self.scan_env()
        env.launcher.listing = self.entries("h-1")
        entered, gate = threading.Event(), threading.Event()
        self.delayed(env, entered, gate)  # the scan's adapter is slow to start
        env.clock.advance(300)
        env.broker.tick()
        wait_until(entered.is_set, 5, "the scan's adapter")
        self.assertTrue(env.broker.scan_busy and env.broker.op_active)
        began = time.monotonic()
        sid = env.create()  # POST /v1/acp/sessions, then idle
        proc, frame = env.start_turn(sid)
        env.finish_turn(sid, proc, frame)
        self.assertLess(time.monotonic() - began, 5)  # the gate is shut for 10 s: nothing waited for it
        self.assertFalse(gate.is_set())
        self.assertTrue(env.broker.scan_busy and env.broker.op_active)  # the scan is still running
        self.assertEqual(env.snap(sid)["state"], "idle")
        gate.set()
        wait_until(lambda: not env.broker.scan_busy, 5, "the scan to end")
        self.assertEqual(self.importable(env)["harnesses"], {"test-acp": 1})

    def test_a_scan_does_not_run_while_the_broker_is_stopping(self):
        env = self.scan_env()
        env.launcher.listing = self.entries("h-1")
        env.broker.stopping = True
        self.scan(env, 300)
        self.assertEqual(env.launcher.procs, [])


class HardeningTest(unittest.TestCase):
    """Review round 1 (1 November 2026): a test or more for each finding that changed the broker."""

    def env(self, **kwargs):
        return Env(self, **kwargs)

    def rpc_status(self, env, sid, frame):
        return env.api("POST", f"/v1/acp/sessions/{sid}/rpc", frame, f"client={CLIENT}")

    @staticmethod
    def setting(number, value="b", method="session/set_config_option"):
        params = {"configId": "model", "value": value} if method == "session/set_config_option" else {"modeId": "plan"}
        return {"jsonrpc": "2.0", "id": f"s{number}", "method": method, "params": params}

    def crash_with(self, env, sid, state=None, log_lines=None):
        """A new agentd over a copy of the state directory as a crash leaves it; `state`: the bytes of an older state.json (the log was
        written after the last save), `log_lines`: keep only that many lines of the log."""
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        shutil.copytree(env.state, root / "state", ignore=shutil.ignore_patterns(".*"))
        directory = root / "state" / "acp" / sid
        if state is not None:
            (directory / "state.json").write_bytes(state)
        if log_lines is not None:
            lines = (directory / "log.jsonl").read_bytes().splitlines(keepends=True)
            (directory / "log.jsonl").write_bytes(b"".join(lines[:log_lines]))
        return Env(self, root / "state", FakeLauncher(), env.clock, revive_first=env.revive_first, **env.limits)

    # --- S1-02, S1-04, S4-01: what is logged ---------------------------------------------------------------------------

    def test_structured_secrets_in_frames_reach_no_log_event_transcript_or_snapshot(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        leaked = ["opaqueFAKEvalue123456", "rtFAKEopaque987654", "csFAKEopaque987654", "pwFAKEopaque12345", "akFAKEopaque55555",
                  "bearFAKEopaque77777", "errFAKEopaque88888", "metaFAKEopaque99999"]
        proc.update("tool_call_update", toolCallId="t1", status="completed",
                    rawOutput={"access_token": leaked[0], "expires_in": 3600, "oauth": {"refresh_token": leaked[1], "client_secret": leaked[2]}})
        proc.update("tool_call", toolCallId="t2", title="login", rawInput={"password": leaked[3], "apiKey": leaked[4],
                                                                       "headers": {"Authorization": f"Bearer {leaked[5]}"}})
        env.rpc(sid, {"jsonrpc": "2.0", "id": "p1", "method": "session/prompt",
                      "params": {"prompt": [{"type": "text", "text": "hi"}], "_meta": {"api_key": leaked[7]}}})
        frame = wait_until(lambda: proc.prompts(), 5)[-1]
        self.assertIn(leaked[7], json.dumps(frame))  # the adapter gets the frame as sent
        proc.ask(901, params={"sessionId": proc.acp_id, "toolCall": {"toolCallId": "t3", "rawInput": {"password": leaked[3]}},
                              "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"}]})
        wait_until(lambda: env.snap(sid)["pending"], 5, "the request")
        env.rpc(sid, {"jsonrpc": "2.0", "id": "a1", "result": {"outcome": {"outcome": "cancelled"}}})
        proc.reply(frame, error={"code": -32603, "message": "boom", "data": {"access_token": leaked[6]}})
        env.wait_state(sid, "idle")
        seen = [json.dumps(env.all(sid)), (env.state / "acp" / sid / "log.jsonl").read_text(), json.dumps(env.snap(sid)),
                json.dumps(env.ok("GET", f"/v1/acp/sessions/{sid}/transcript")), json.dumps(env.ok("GET", "/v1/acp/sessions")),
                (env.state / "acp" / sid / "state.json").read_text()]
        for text in seen:
            for secret in leaked[:7] + leaked[7:]:
                self.assertNotIn(secret, text)
        self.assertIn("expires_in", seen[0])
        self.assertIn("3600", seen[0])

    def test_titles_are_masked_when_created_and_when_the_adapter_sets_them(self):
        env = self.env()
        sid = env.create(title="token=opaqueFAKEvalue123456 fix the build")
        state = lambda: (env.state / "acp" / sid / "state.json").read_text()
        for text in (json.dumps(env.snap(sid)), json.dumps(env.ok("GET", "/v1/acp/sessions")), state(), json.dumps(env.all(sid))):
            self.assertNotIn("opaqueFAKEvalue123456", text)
        self.assertEqual(env.snap(sid)["title"], "token=<redacted> fix the build")
        env.fails("POST", "/v1/acp/sessions", {"harness": "test-acp", "title": "x" * 121}, code="bad_request")  # the raw length counts
        proc = env.proc(sid)
        proc.update("session_info_update", title="x" * 100 + " sk-ant-" + "A" * 40)
        wait_until(lambda: env.snap(sid)["title"].startswith("x" * 100), 5, "the new title")
        self.assertEqual(env.snap(sid)["title"], "x" * 100 + " <redacted>")  # masked first, so the cut cannot leave a part of it
        self.assertNotIn("sk-ant-", state())

    def test_a_big_image_is_logged_without_its_data_but_the_adapter_gets_all_of_it(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        big, small = "QUJD" * 786432, "QUJD" * 100  # 3 MiB of base64 text, and a small one
        env.rpc(sid, {"jsonrpc": "2.0", "id": "img", "method": "session/prompt", "params": {"prompt": [
            {"type": "text", "text": "look"}, {"type": "image", "data": big, "mimeType": "image/png"},
            {"type": "image", "data": small, "mimeType": "image/png"}]}})
        frame = wait_until(lambda: proc.prompts(), 5)[-1]
        self.assertEqual([len(b.get("data", "")) for b in frame["params"]["prompt"]], [0, len(big), len(small)])  # the adapter got it all
        page = env.events(sid, 0, limit=1000)
        client = [e for e in page["events"] if e["kind"] == "client"][-1]["msg"]["params"]["prompt"]
        self.assertEqual((client[1]["data"], client[1]["_meta"]), ("", {"phoneagent/omitted_bytes": len(big)}))
        self.assertEqual(client[2]["data"], small)
        self.assertLessEqual(len(json.dumps(page)), 900 * 1024 + 2048)  # the event page stays inside its budget
        self.assertLess((env.state / "acp" / sid / "log.jsonl").stat().st_size, 200_000)
        proc.reply(frame, {"stopReason": "end_turn"})

    # --- S1-03: the stderr stream --------------------------------------------------------------------------------------

    def stderr_bytes(self, chunks):
        """Feed the chunks to a live adapter's stderr, wait for the pump to end, and return the bytes adapter.log really holds."""
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        adapter = env.broker.sessions[sid].lc.adapter
        for chunk in chunks:
            proc.err.put(chunk)
        proc.err.put(None)
        self.assertTrue(adapter.err_done.wait(5))
        return (env.state / "acp" / sid / "adapter.log").read_bytes()

    PEM_BODY = [b"MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7FAKEbodyOne", b"abcdefghijklmnopqrstuvwxyz0123456789FAKEbodyTwo",
                b"ZZZZ+/0123456789abcdefFAKEbodyThree=="]

    def pem(self, end=True):
        return b"-----BEGIN PRIVATE KEY-----\n" + b"\n".join(self.PEM_BODY) + b"\n" + (b"-----END PRIVATE KEY-----\n" if end else b"")

    def test_a_private_key_on_stderr_is_masked_whole_in_one_read_and_in_split_reads(self):
        data = b"before\n" + self.pem() + b"after\n"
        for label, chunks in (("one read", [data]), ("reads of 7 bytes", [data[i:i + 7] for i in range(0, len(data), 7)]),
                              ("byte by byte", [data[i:i + 1] for i in range(len(data))])):
            with self.subTest(label):
                log = self.stderr_bytes(chunks)
                for line in self.PEM_BODY:
                    self.assertNotIn(line[8:], log)
                self.assertNotIn(b"BEGIN PRIVATE KEY", log.replace(b"<redacted>", b""))
                self.assertTrue(log.startswith(b"before\n") and log.endswith(b"after\n"), log)

    def test_an_unterminated_private_key_masks_everything_after_it(self):
        log = self.stderr_bytes([self.pem(end=False), b"more of it\nand more\n"])
        self.assertEqual(log.count(b"<redacted>"), 3 + 1 + 2)
        self.assertNotIn(b"more of it", log)
        for line in self.PEM_BODY:
            self.assertNotIn(line[8:], log)

    def test_a_value_on_the_line_after_its_credential_field_is_masked_in_the_log(self):
        log = self.stderr_bytes([b"password:\n   hunter2FAKEvalue trailing\nplain\n", b'{"client_secret":\n"abcdFAKE12345"}\n',
                                 b"ghp_abcdefghij0123456789ABCDEFGH\nrest0123456789tail here\nnormal again\n"])
        for secret in (b"hunter2FAKEvalue", b"abcdFAKE12345", b"rest0123456789tail"):
            self.assertNotIn(secret, log)
        for kept in (b"trailing", b"plain", b"here", b"normal again"):
            self.assertIn(kept, log)

    def test_adapter_log_is_capped_across_epochs_and_the_older_file_is_rotated_once(self):
        with mock.patch.object(acp_broker, "ADAPTER_LOG_LIMIT", 20000):
            env = self.env()
            sid = env.create()
            directory = env.state / "acp" / sid
            for epoch in range(1, 5):
                if epoch > 1:
                    env.close_session(sid)
                    env.prompt(sid, "again", f"p{epoch}")
                    wait_until(lambda: len(env.launcher.for_session(sid)) == epoch, 5, "the next epoch")
                    proc = env.proc(sid)
                    env.finish_turn(sid, proc, wait_until(lambda: proc.prompts(), 5)[-1])
                proc = env.proc(sid)
                adapter = env.broker.sessions[sid].lc.adapter
                for _ in range(15):
                    proc.err.put((f"epoch{epoch} " + "x" * 1990 + "\n").encode())
                proc.err.put(None)
                self.assertTrue(adapter.err_done.wait(5))
                self.assertEqual((directory / "adapter.log").stat().st_size, 20000)  # the cap counts the file, not the epoch
                self.assertTrue((directory / "adapter.log").read_bytes().startswith(f"epoch{epoch} ".encode()))
                if epoch > 1:
                    self.assertTrue((directory / "adapter.log.1").read_bytes().startswith(f"epoch{epoch - 1} ".encode()))
                self.assertLessEqual(sum(p.stat().st_size for p in directory.glob("adapter.log*")), 40000)  # twice the cap, never more

    # --- S2-01, S2-03, S2-05, S2-06: stopping and slots ----------------------------------------------------------------

    def test_delete_joins_the_stop_that_is_running_instead_of_repeating_it(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        proc.ignore_term = True
        env.close_session(sid)  # a stop begins: TERM, the grace, KILL
        env.ok("POST", f"/v1/acp/sessions/{sid}/delete", query=f"client={CLIENT}")
        self.assertEqual(proc.signals, ["TERM", "KILL"])
        self.assertEqual(proc.stops, 1)  # the scope was confirmed once, by its supervisor

    def test_an_obsolete_launch_never_replaces_the_new_epoch_and_is_stopped(self):
        env = self.env(live_adapters=2)
        gate, started, real = threading.Event(), [], FakeLauncher.start

        def start(spec):
            started.append(spec.epoch)
            if spec.epoch == 1:
                gate.wait(10)
            return real(env.launcher, spec)
        env.launcher.start = start
        sid = env.create(ready=False)
        wait_until(lambda: started == [1], 5, "the first launch")
        self.assertEqual(env.close_session(sid)["state"], "parked")  # the start in flight is closed
        env.prompt(sid, "again", "p1")
        time.sleep(0.3)
        self.assertEqual(started, [1])  # no new epoch begins while the first launch is open (before: it did, and was overwritten)
        self.assertEqual(env.snap(sid)["state"], "queued")
        self.assertEqual(env.broker.live, {sid})
        gate.set()
        first = wait_until(lambda: (env.launcher.for_session(sid) or [None])[0], 5, "the first process")
        self.assertTrue(first.exit_event.wait(5))  # the obsolete process is stopped, never used
        self.assertEqual(first.methods(), [])
        second = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5, "the second process")
        frame = wait_until(lambda: second.prompts(), 5)[-1]
        self.assertIs(env.broker.sessions[sid].lc.adapter.proc, second)
        second.reply(frame, {"stopReason": "end_turn"})
        self.assertEqual(env.wait_state(sid, "idle")["epoch"], 2)
        self.assertEqual(env.broker.live, {sid})
        env.close_session(sid)
        self.assertTrue(second.exit_event.wait(5))  # nothing was orphaned
        wait_until(lambda: env.broker.live == set(), 5, "the slot")

    def test_a_scope_that_cannot_be_confirmed_stopped_quarantines_the_session(self):
        env = self.env(live_adapters=1)
        sid = env.create()
        proc = env.proc(sid)
        proc.contained = False  # the stop reports survivors
        env.close_session(sid)
        snap = env.wait_state(sid, "failed")
        self.assertEqual(snap["error"]["code"], "not_stopped")
        self.assertEqual(env.broker.live, {sid})  # the reservation stays
        self.assertEqual(env.broker.health()["uncontained"], [sid])
        self.assertIn("host:uncontained", env.kinds(sid))
        other = env.create(ready=False)  # nothing starts beside it
        time.sleep(0.2)
        self.assertEqual(env.snap(other)["state"], "queued")
        prompt = {"jsonrpc": "2.0", "id": "p1", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}]}}
        self.assertEqual(self.rpc_status(env, sid, prompt)[1]["code"], "not_stopped")
        env.fails("POST", f"/v1/acp/sessions/{sid}/delete", query=f"client={CLIENT}", status=409, code="not_stopped")
        self.assertTrue((env.state / "acp" / sid).exists())  # its files stay
        stops = proc.stops
        self.assertEqual(env.close_session(sid)["state"], "failed")  # close tries again; still stuck
        self.assertGreater(proc.stops, stops)
        s = env.broker.sessions[sid]
        for _ in range(8):  # the timer: one try a minute, five tries, then it stays
            env.clock.advance(61)
            env.broker.tick()
            wait_until(lambda: s.lc.operation is None, 5, "the try")
        self.assertEqual(s.lc.tries, 5)
        self.assertEqual((env.snap(sid)["state"], env.broker.health()["uncontained"]), ("failed", [sid]))
        proc.contained = True  # a later try confirms it
        self.assertEqual(env.close_session(sid)["state"], "parked")
        self.assertIsNone(env.snap(sid)["error"])
        self.assertIn("host:contained", env.kinds(sid))
        self.assertEqual(env.broker.health()["uncontained"], [])
        env.wait_state(other, "idle")  # the slot went to the session that waited
        env.ok("POST", f"/v1/acp/sessions/{sid}/delete", query=f"client={CLIENT}")
        self.assertFalse((env.state / "acp" / sid).exists())

    def test_delete_whose_stop_reports_survivors_is_refused_and_deletes_nothing(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        proc.contained = False
        env.fails("POST", f"/v1/acp/sessions/{sid}/delete", query=f"client={CLIENT}", status=409, code="not_stopped")
        snap = env.snap(sid)  # still there, not "deleting": it is in quarantine
        self.assertEqual((snap["state"], snap["error"]["code"]), ("failed", "not_stopped"))
        self.assertTrue((env.state / "acp" / sid / "log.jsonl").exists())
        proc.contained = True
        env.ok("POST", f"/v1/acp/sessions/{sid}/delete", query=f"client={CLIENT}")
        self.assertFalse((env.state / "acp" / sid).exists())
        self.assertEqual((env.broker.live, env.broker.health()["uncontained"]), (set(), []))

    def test_a_scope_left_by_an_earlier_agentd_is_adopted_as_not_stopped(self):
        env = self.env(live_adapters=1)
        sid = env.create()
        env.close_session(sid)
        after = env.restart_after_crash()
        stops = []
        host = after.broker.host
        host.stop_scope = lambda unit, wait=None: (stops.append(unit), len(stops) > 1)[1]  # the first try fails, the second confirms
        after.broker.adopt_uncontained({sid: [f"agentd-acp-{sid}-1.scope"], "0123456789abcdef": ["agentd-acp-0123456789abcdef-2.scope"]})
        snap = after.snap(sid)
        self.assertEqual((snap["state"], snap["error"]["code"]), ("failed", "not_stopped"))
        self.assertEqual(after.broker.live, {sid})
        self.assertEqual(after.broker.health()["uncontained"], sorted([sid, "0123456789abcdef"]))  # an unknown id is only listed
        self.assertEqual(after.close_session(sid)["state"], "failed")
        self.assertEqual(after.close_session(sid)["state"], "parked")
        self.assertEqual(stops, [f"agentd-acp-{sid}-1.scope"] * 2)

    # --- S2-08, S2-11, S4-06: bounds and one answer for every request ------------------------------------------------

    def test_an_adapter_that_does_not_read_gets_bounded_work_and_429s_before_anything_is_recorded(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        proc.auto["session/set_config_option"] = lambda f: None
        proc.blocked.set()  # it does not read its stdin
        for number in range(16):
            self.assertEqual(self.rpc_status(env, sid, self.setting(number))[0], 202)
        head = env.snap(sid)["head"]
        status, body = self.rpc_status(env, sid, self.setting(16))
        self.assertEqual((status, body["code"], body["retry_after"]), (429, "busy", 2))
        self.assertEqual(env.snap(sid)["head"], head)  # refused before it was recorded
        self.assertEqual(env.broker.sessions[sid].rpc_ids.get(json.dumps("s16")), None)
        self.assertEqual(env.cancel(sid)["accepted"], True)  # cancel and the health stay available
        self.assertEqual(env.broker.health()["enabled"], True)
        env.close_session(sid)
        self.assertTrue(proc.exit_event.wait(5))
        answered = wait_until(lambda: [e["msg"] for e in env.all(sid) if e["kind"] == "response"] or None, 5, "the answers")
        wait_until(lambda: len([e for e in env.all(sid) if e["kind"] == "response"]) == 16, 5, "16 answers")
        self.assertEqual(sorted(e["msg"]["id"] for e in env.all(sid) if e["kind"] == "response"), sorted(f"s{n}" for n in range(16)))
        self.assertTrue(answered)

    def test_queued_bytes_are_bounded_too(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        proc.auto["session/set_config_option"] = lambda f: None
        proc.blocked.set()
        statuses = [self.rpc_status(env, sid, self.setting(n, value="v" * 1_000_000))[0] for n in range(6)]
        self.assertEqual(statuses, [202, 202, 202, 202, 429, 429])  # 4 MiB queued at most
        env.close_session(sid)

    def test_settings_calls_open_when_the_adapter_ends_get_one_error_each(self):
        answer = {"code": -32603, "message": "the adapter ended before it answered", "data": {"synthesized": True}}
        noise = lambda env, sid, proc: [proc.emit_raw(b"x\n"), proc.emit_raw(b"y\n"), proc.emit_raw(b"z\n")]
        for label, ending in (("close", lambda env, sid, proc: env.close_session(sid)), ("exit", lambda env, sid, proc: proc.finish(3)),
                              ("protocol error", noise)):
            with self.subTest(label):
                env = self.env()
                sid = env.create()
                proc = env.proc(sid)
                proc.auto["session/set_config_option"] = lambda f: None
                proc.auto["session/set_mode"] = lambda f: None
                frames = [self.setting(1), self.setting(2, method="session/set_mode")]
                for frame in frames:
                    env.rpc(sid, frame)
                wait_until(lambda: len(proc.requests) == 2, 5, "both calls at the adapter")
                ending(env, sid, proc)
                env.wait_state(sid, "parked")
                answers = lambda: [e["msg"] for e in env.all(sid) if e["kind"] == "response"]
                wait_until(lambda: len(answers()) == 2, 5, "the answers")
                responses = answers()
                self.assertEqual(sorted(r["id"] for r in responses), ["s1", "s2"])
                self.assertTrue(all(r["error"] == answer for r in responses))
                for frame in frames:  # the same id again is a replay: no second answer
                    self.assertTrue(env.rpc(sid, frame)["replayed"])
                self.assertEqual(len([e for e in env.all(sid) if e["kind"] == "response"]), 2)

    def test_settings_calls_open_at_a_crash_are_answered_once_after_the_restart(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        proc.auto["session/set_config_option"] = lambda f: None
        env.rpc(sid, self.setting(1))
        wait_until(lambda: proc.requests, 5)
        stale = (env.state / "acp" / sid / "state.json").read_bytes()  # what the last save said: the call is open
        self.assertIn("open_calls", json.loads(stale))
        after = env.restart_after_crash()
        responses = [e["msg"] for e in after.all(sid) if e["kind"] == "response"]
        self.assertEqual([(r["id"], r["error"]["message"]) for r in responses], [("s1", "the adapter ended before it answered")])
        again = after.restart_after_crash()  # a second restart does not answer it again
        self.assertEqual(len([e for e in again.all(sid) if e["kind"] == "response"]), 1)
        # the adapter had answered before the crash, but the save of state.json had not happened yet: no second answer
        env2 = self.env()
        sid2 = env2.create()
        proc2 = env2.proc(sid2)
        proc2.auto["session/set_config_option"] = lambda f: None
        env2.rpc(sid2, self.setting(1))
        wait_until(lambda: proc2.requests, 5)
        stale2 = (env2.state / "acp" / sid2 / "state.json").read_bytes()
        proc2.reply(proc2.requests[-1], {"configOptions": copy.deepcopy(env2.launcher.options)})
        wait_until(lambda: [e for e in env2.all(sid2) if e["kind"] == "response"], 5, "the adapter's answer")
        crashed = self.crash_with(env2, sid2, state=stale2)
        responses = [e["msg"] for e in crashed.all(sid2) if e["kind"] == "response"]
        self.assertEqual(len(responses), 1)
        self.assertIn("result", responses[0])

    # --- S2-12, S4-05, S2-13: recovery -----------------------------------------------------------------------------

    def test_recovery_does_not_answer_a_prompt_twice_when_the_log_already_holds_the_answer(self):
        for label, keep_through_response in (("after turn_ended", False), ("after the response", True)):
            with self.subTest(label):
                env = self.env()
                sid = env.create()
                proc, frame = env.start_turn(sid, request_id="keep")
                proc.chunk("answer")
                wait_until(lambda: env.snap(sid)["head"] >= 6, 5)
                stale = (env.state / "acp" / sid / "state.json").read_bytes()  # still running: the last save before the crash
                proc.reply(frame, {"stopReason": "end_turn", "usage": {"used": 3}})
                env.wait_state(sid, "idle")
                lines = (env.state / "acp" / sid / "log.jsonl").read_bytes().splitlines()
                index = [i for i, line in enumerate(lines) if json.loads(line)["kind"] == "response"][-1]
                after = self.crash_with(env, sid, state=stale, log_lines=index + 1 if keep_through_response else None)
                events = after.all(sid)
                responses = [e["msg"] for e in events if e["kind"] == "response" and e["msg"]["id"] == "keep"]
                self.assertEqual(len(responses), 1, [describe(e) for e in events])
                self.assertEqual(responses[0]["result"]["stopReason"], "end_turn")  # the adapter's answer, not a host_restarted error
                ended = [h for h in host_events(events, "turn_ended") if h["request_id"] == "keep"]
                self.assertEqual([h["stop_reason"] for h in ended], ["end_turn"])
                types = [describe(e) for e in events]
                self.assertEqual(types[types.index("response") + 1], "host:turn_ended")  # right after the response
                snap = after.snap(sid)
                self.assertEqual((snap["state"], snap["turn"], snap["last_turn"]["stop_reason"]), ("parked", None, "end_turn"))
                self.assertEqual(snap["last_turn"]["usage"], {"used": 3})
                if keep_through_response:  # the host never wrote turn_ended: the recovered end lost its text, so it is not classified and has no flag key (the board reads the key as "classified")
                    self.assertNotIn("asks", snap["last_turn"])
                    self.assertNotIn("asks_signals", snap["last_turn"])
                    self.assertNotIn("asks", ended[0])
                else:  # turn_ended was written live, with its flag: last_turn repeats it
                    self.assertEqual((snap["last_turn"]["asks"], snap["last_turn"]["asks_signals"]), (None, []))

    def test_a_setting_the_adapter_reports_is_saved_at_once_and_restored_after_a_restart(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        options = [{"id": "model", "name": "Model", "type": "select", "currentValue": "z", "options": []},
                   {"id": "flag", "name": "Flag", "type": "boolean", "currentValue": True}]
        proc.update("current_mode_update", currentModeId="plan")
        proc.update("config_option_update", configOptions=options)
        record = lambda: json.loads((env.state / "acp" / sid / "state.json").read_text())
        wait_until(lambda: (record()["modes"] or {}).get("currentModeId") == "plan"
                   and {o["id"]: o["currentValue"] for o in record()["config_options"]} == {"model": "z", "flag": True}, 5, "the save")
        after = env.restart_after_crash()  # nothing else was saved in between
        snap = after.snap(sid)
        self.assertEqual(snap["modes"]["currentModeId"], "plan")
        self.assertEqual({o["id"]: o["currentValue"] for o in snap["config_options"]}, {"model": "z", "flag": True})
        after.prompt(sid, "next", "p1")
        revived = wait_until(lambda: (after.launcher.for_session(sid) or [None])[0], 5, "the revived adapter")
        wait_until(lambda: revived.prompts(), 5)
        sets = [f["params"] for f in revived.sent if f.get("method") in ("session/set_config_option", "session/set_mode")]
        self.assertEqual(sets, [{"sessionId": "acp-1", "configId": "model", "value": "z"},
                                {"sessionId": "acp-1", "configId": "flag", "type": "boolean", "value": True},
                                {"sessionId": "acp-1", "modeId": "plan"}])  # restored before the prompt, not the older values
        self.assertEqual(revived.methods()[-1], "session/prompt")

    # --- S2-14: the LAN guard ----------------------------------------------------------------------------------------

    def test_the_lan_guard_rule_stops_create_prompt_and_revival_but_not_reads_cancel_close_delete(self):
        env = self.env()
        env.broker.host.blocked = "LAN guard is not active (x)"
        env.fails("POST", "/v1/acp/sessions", {"harness": "test-acp"}, status=503, code="guard_not_active")
        self.assertEqual((env.broker.sessions, env.launcher.procs), ({}, []))  # nothing was made, nothing ran
        env.broker.host.blocked = None
        sid, spare = env.create(), env.create()
        proc = env.proc(sid)
        env.broker.host.blocked = "LAN guard is not active (x)"
        head = env.snap(sid)["head"]
        prompt = lambda i: {"jsonrpc": "2.0", "id": i, "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}]}}
        status, body = self.rpc_status(env, sid, prompt("p1"))
        self.assertEqual((status, body["code"]), (503, "guard_not_active"))
        self.assertNotIn("LAN guard is not active (x)", json.dumps(body))  # plain words, never the guard's own error text
        self.assertEqual((env.snap(sid)["head"], proc.prompts()), (head, []))  # not recorded, not sent
        for read in (f"/v1/acp/sessions/{sid}", f"/v1/acp/sessions/{sid}/transcript", "/v1/acp/sessions"):
            env.ok("GET", read)
        env.events(sid, 0)
        env.cancel(sid)
        self.assertEqual(env.close_session(sid)["state"], "parked")  # close and delete stay available
        status, body = self.rpc_status(env, sid, prompt("p2"))  # a parked session is not revived
        self.assertEqual((status, body["code"]), (503, "guard_not_active"))
        self.assertEqual(len(env.launcher.for_session(sid)), 1)
        env.ok("POST", f"/v1/acp/sessions/{spare}/delete", query=f"client={CLIENT}")
        # the guard goes down between the prompt being accepted and the adapter starting: the start is refused
        calls = []
        env.broker.host.blocked = lambda: None if not calls and not calls.append(1) else "LAN guard is not active (x)"
        self.rpc_status(env, sid, prompt("p3"))
        snap = env.wait_state(sid, "failed")
        self.assertEqual(snap["error"]["code"], "guard_not_active")
        self.assertEqual(snap["last_turn"]["stop_reason"], "error")
        self.assertEqual(len(env.launcher.for_session(sid)), 1)  # no second adapter was started
        wait_until(lambda: env.broker.live == set(), 5, "the slot")
        env.broker.host.blocked = None  # protection is back: the prompt retries the start
        env.prompt(sid, "again", "p4")
        env.wait_state(sid, "running", "idle")
        self.assertEqual(len(wait_until(lambda: len(env.launcher.for_session(sid)) == 2 and env.launcher.for_session(sid), 5)), 2)

    # --- S4-07, S4-08, S4-11, S4-13 ----------------------------------------------------------------------------------

    def test_an_account_that_expires_between_turns_fails_the_session_with_the_sign_in_card(self):
        env = self.env()
        sid = env.create()
        proc, frame = env.start_turn(sid)
        proc.reply(frame, error={"code": -32000, "message": "Authentication required"})
        snap = env.wait_state(sid, "failed")
        self.assertEqual(snap["error"]["code"], "auth_required")
        self.assertEqual((snap["last_turn"]["stop_reason"], snap["last_turn"]["error"]["code"]), ("error", -32000))
        self.assertEqual(len([e for e in env.all(sid) if e["kind"] == "response"]), 1)  # the adapter's own answer, not a second one
        self.assertTrue(proc.exit_event.wait(5))
        wait_until(lambda: env.broker.live == set(), 5, "the slot")
        env.prompt(sid, "again", "p2")  # signed in: the next prompt tries the start again
        second = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5)
        wait_until(lambda: second.prompts(), 5)
        self.assertIsNone(env.snap(sid)["error"])

    def test_a_restore_the_adapter_does_not_confirm_is_config_failed_for_every_option(self):
        env = self.env()
        sid = env.create()
        defaults = BrokerTest.change_settings(self, env, sid)

        def keeps_the_old_value(proc):
            proc.auto["session/set_config_option"] = lambda f: ("result", {"configOptions": copy.deepcopy(proc.launcher.options)})
        proc = BrokerTest.revive_with_tweak(self, env, sid, defaults, keeps_the_old_value, "p9")
        wait_until(lambda: (env.snap(sid)["last_turn"] or {}).get("stop_reason") == "error", 5)  # the model is one of them
        failed = {h["id"]: h["error"] for h in host_events(env.all(sid), "config_failed")}
        self.assertEqual(failed, {"model": "the adapter did not take the value", "flag": "the adapter did not take the value"})
        self.assertEqual([h["id"] for h in host_events(env.all(sid), "config_restored")], ["mode"])
        self.assertEqual(proc.prompts(), [])

    def test_a_refused_model_is_wanted_again_by_the_next_revival_and_survives_a_restart(self):
        """The snapshot after a refusal shows the adapter's own default; the broker must still remember what the phone chose."""
        env = self.env()
        sid = env.create()
        defaults = BrokerTest.change_settings(self, env, sid)
        refuse = BrokerTest.refuse("model")
        BrokerTest.revive_with_tweak(self, env, sid, defaults, refuse, "p9")
        wait_until(lambda: (env.snap(sid)["last_turn"] or {}).get("stop_reason") == "error", 5)
        self.assertEqual(env.broker.sessions[sid].unrestored, {"model": "b"})
        self.assertEqual(json.loads((env.state / "acp" / sid / "state.json").read_text())["unrestored"], {"model": "b"})
        for round_, where in enumerate((env, None)):
            if where is None:  # after a crash of the host too
                env = env.restart_after_crash()
                env.launcher.options, env.launcher.modes = copy.deepcopy(defaults[0]), copy.deepcopy(defaults[1])
                real = FakeLauncher.start
                env.launcher.start = lambda spec, real=real, launcher=env.launcher: (lambda p: (refuse(p), p)[1])(real(launcher, spec))
            else:
                env.close_session(sid)
            before = len(env.launcher.for_session(sid))
            env.prompt(sid, "again", f"q{round_}")
            proc = wait_until(lambda: (lambda l: l[-1] if len(l) > before else None)(env.launcher.for_session(sid)), 5, "a revival")
            wait_until(lambda: [e for e in env.all(sid) if e["kind"] == "response" and e["msg"]["id"] == f"q{round_}"], 5, "the refusal")
            self.assertEqual(proc.prompts(), [])  # never sent on the default route
            self.assertEqual(env.snap(sid)["state"], "idle")
        # the phone picks a model itself: the memory is cleared
        proc.auto["session/set_config_option"] = proc.set_option  # it takes a model now
        env.rpc(sid, self.setting(7, value="c"))
        wait_until(lambda: env.broker.sessions[sid].unrestored == {}, 5)

    def test_images_that_are_each_below_the_limit_still_share_one_ceiling(self):
        """Review B-07: four images of exactly 262144 characters were an event of over 1 MiB, which the phone cannot read."""
        limit = acp_broker.OMIT_IMAGE_CHARS
        for label, sizes in (("four at the limit", [limit] * 4), ("five at the limit", [limit] * 5), ("many small", [20000] * 20)):
            with self.subTest(label):
                env = self.env()
                sid = env.create()
                proc = env.proc(sid)
                blocks = [{"type": "image", "data": chr(65 + n % 26) * size, "mimeType": "image/png"} for n, size in enumerate(sizes)]
                env.rpc(sid, {"jsonrpc": "2.0", "id": "img", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}] + blocks}})
                frame = wait_until(lambda: proc.prompts(), 5)[-1]
                self.assertEqual([len(b["data"]) for b in frame["params"]["prompt"][1:]], sizes)  # the adapter gets all of it
                page = env.events(sid, 0, limit=1000)
                logged = [e for e in page["events"] if e["kind"] == "client"][-1]["msg"]["params"]["prompt"][1:]
                self.assertLessEqual(sum(len(b["data"]) for b in logged), limit)
                kept = [b for b in logged if b["data"]]
                self.assertEqual(logged[:len(kept)], kept)  # the later blocks are the omitted ones
                for block, size in zip(logged, sizes):
                    if not block["data"]:
                        self.assertEqual(block["_meta"], {"phoneagent/omitted_bytes": size})
                self.assertLess(len(json.dumps(page)), 1024 * 1024)
                proc.reply(frame, {"stopReason": "end_turn"})

    def test_repeated_cancels_are_recorded_but_one_cancel_is_forwarded_and_the_queue_stays_bounded(self):
        """Review B-01: every accepted session/cancel was queued for the adapter again, past 256 frames."""
        env = self.env()
        sid = env.create()
        proc, frame = env.start_turn(sid)
        proc.blocked.set()
        adapter = env.broker.sessions[sid].lc.adapter
        for _ in range(300):
            self.assertTrue(env.cancel(sid)["accepted"])
        self.assertEqual((adapter.queued_frames, len(adapter.outbox.queue) <= 1), (1, True))
        self.assertEqual(len([e for e in env.all(sid) if e["kind"] == "client" and e["msg"].get("method") == "session/cancel"]), 300)
        proc.blocked.clear()
        wait_until(lambda: adapter.queued_frames == 0, 5)
        self.assertEqual([f["method"] for f in proc.notifications], ["session/cancel"])
        proc.reply(frame, {"stopReason": "cancelled"})

    def test_a_setting_over_the_byte_limit_is_refused_even_on_an_empty_queue_and_bytes_not_characters_count(self):
        """Review B-02: the first setting could be of any size, and non-ASCII text was measured in characters."""
        env = self.env()
        sid = env.create()
        head = env.snap(sid)["head"]
        for label, value in (("5 MiB of ASCII", "v" * (5 * 1024 * 1024)), ("multibyte over the limit by bytes", "é" * 2_100_000)):
            with self.subTest(label):
                status, body = self.rpc_status(env, sid, self.setting(1, value=value))
                self.assertEqual((status, body["code"]), (429, "busy"))
                self.assertEqual(env.snap(sid)["head"], head)  # not recorded
        self.assertEqual(self.rpc_status(env, sid, self.setting(2, value="é" * 2_000_000))[0], 202)  # 4,000,000 bytes: within

    def test_a_saved_title_that_holds_a_credential_is_masked_when_the_session_is_loaded(self):
        """Review B-06: a state.json from before titles were masked."""
        env = self.env()
        sid = env.create(title="plain")
        path = env.state / "acp" / sid / "state.json"
        legacy = json.loads(path.read_text())
        legacy["title"] = "token=opaqueFAKEvalue123456 build"
        after = self.crash_with(env, sid, state=json.dumps(legacy).encode())
        self.assertEqual(after.snap(sid)["title"], "token=<redacted> build")
        for text in (json.dumps(after.ok("GET", "/v1/acp/sessions")), (after.state / "acp" / sid / "state.json").read_text()):
            self.assertNotIn("opaqueFAKEvalue123456", text)

    def test_an_applied_title_is_saved_at_once(self):
        """Review B-08: the title survives a restart with nothing else saved in between."""
        env = self.env()
        sid = env.create(title="old")
        env.proc(sid).update("session_info_update", title="A new name")
        path = env.state / "acp" / sid / "state.json"
        wait_until(lambda: json.loads(path.read_text())["title"] == "A new name", 5, "the save")
        self.assertEqual(env.restart_after_crash().snap(sid)["title"], "A new name")

    def test_settings_calls_open_at_a_park_are_answered_by_the_transition_into_stopping_and_once_after_a_restart(self):
        """Review B-03, as docs/ACP.md 9.7 settles it: the park answers the open call before its stop runs, so the saved parked state
        holds no open call and the log already holds the one answer, however long the stop takes."""
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        proc.ignore_term = True  # the stop takes the TERM grace
        proc.auto["session/set_config_option"] = lambda f: None
        env.rpc(sid, self.setting(1))
        wait_until(lambda: proc.requests, 5)
        env.close_session(sid)
        directory = env.state / "acp" / sid
        saved = json.loads((directory / "state.json").read_text())
        self.assertEqual((saved["state"], saved["open_calls"]), ("parked", []))
        answers = lambda e: [x["msg"] for x in e.all(sid) if x["kind"] == "response"]
        self.assertEqual([(a["id"], a["error"]["message"]) for a in answers(env)], [("s1", "the adapter ended before it answered")])
        self.assertFalse(proc.exit_event.is_set())  # answered while the stop is still running
        after = self.crash_with(env, sid)
        self.assertEqual(len(answers(after)), 1)
        self.assertTrue(after.rpc(sid, self.setting(1))["replayed"])
        self.assertEqual(len(answers(after)), 1)
        self.assertEqual(len(answers(after.restart_after_crash())), 1)

    def test_a_malformed_tool_id_does_not_break_the_transcript(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        proc.update("tool_call_update", toolCallId=[], status="completed")
        proc.update("tool_call", toolCallId="ok", title="fine", status="pending")
        wait_until(lambda: env.snap(sid)["head"] >= 5, 5)
        page = env.ok("GET", f"/v1/acp/sessions/{sid}/transcript")
        self.assertEqual(len([e for e in page["events"] if e["kind"] == "update"]), 2)

    def test_a_message_over_one_mib_pages_through_the_transcript(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        for number in range(6):
            proc.chunk(chr(97 + number) * 200000, message_id="long")
        wait_until(lambda: env.snap(sid)["head"] >= 9, 5)
        total, before, pages = 0, None, 0
        while True:
            page = env.ok("GET", f"/v1/acp/sessions/{sid}/transcript", query="limit=1000" + (f"&before={before}" if before else ""))
            self.assertLessEqual(len(json.dumps(page["events"])), 900 * 1024 + 4096)
            total += sum(len(e["msg"]["params"]["update"]["content"]["text"]) for e in page["events"] if e["kind"] == "update")
            pages += 1
            if not page["more"]:
                break
            before = page["events"][0]["seq"]
        self.assertEqual(total, 1_200_000)
        self.assertGreater(pages, 1)

    def test_elicitation_the_client_did_not_negotiate_or_that_is_not_a_form_or_url_is_refused_to_the_adapter(self):
        schema = {"requestedSchema": {"type": "object", "properties": {}}}
        url = {"url": "https://x.invalid", "elicitationId": "e1"}
        for label, features, params, message in (
                ("form not negotiated", {"elicitation_form": False}, {"mode": "form", "message": "m", **schema}, "form elicitation is not supported"),
                ("url not negotiated", {"elicitation_url": False}, {"mode": "url", "message": "m", **url}, "url elicitation is not supported"),
                ("no mode", {}, {"message": "m", **schema}, "only form and url elicitation are supported"),
                ("another mode", {}, {"mode": "photo", "message": "m"}, "only form and url elicitation are supported"),
                ("url without a url", {}, {"mode": "url", "message": "m", "elicitationId": "e1"}, "url elicitation needs a url and an elicitationId"),
                ("url with an empty url", {}, {"mode": "url", "message": "m", "url": "", "elicitationId": "e1"},
                 "url elicitation needs a url and an elicitationId"),
                ("url without an elicitationId", {}, {"mode": "url", "message": "m", "url": "https://x.invalid"},
                 "url elicitation needs a url and an elicitationId"),
                ("url with a number as the elicitationId", {}, {"mode": "url", "message": "m", "url": "https://x.invalid", "elicitationId": 7},
                 "url elicitation needs a url and an elicitationId")):
            with self.subTest(label):
                env = self.env()
                sid = env.create(features=features) if features else env.create()
                proc = env.proc(sid)
                proc.ask(77, "elicitation/create", dict(params, sessionId=proc.acp_id))
                answer = wait_until(lambda: proc.answers, 5, "the adapter's answer")[-1]
                self.assertEqual(answer["error"], {"code": -32602, "message": message})
                self.assertEqual(env.snap(sid)["pending"], [])


class LifecycleTest(unittest.TestCase):
    """docs/ACP.md 9.7 (the lifecycle object): the table and the interleavings of the review (A-F01 to A-F04, A-F09, B-04, B-05, B-10),
    each deterministic. The broker's hooks hold a launch, a stop, a retry or a delete at a named point; the fake clock moves the 60 s of
    the delete wait and of the quarantine timer."""

    def env(self, **kwargs):
        return Env(self, **kwargs)

    def latch(self, env, name, only=None):
        """env.broker.hooks[name] blocks, until released, at its first call (or at the first call `only(lifecycle, info)` accepts):
        (reached, release)."""
        reached, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def hook(lifecycle, info):
            if only is None or only(lifecycle, info):
                reached.set()
                release.wait(15)
        env.broker.hooks[name] = hook
        return reached, release

    @staticmethod
    def first_proc(env, configure):
        """`configure(proc)` runs on the first adapter process before the broker can talk to it."""
        real, done = FakeLauncher.start, []

        def start(spec):
            proc = real(env.launcher, spec)
            if not done:
                done.append(proc)
                configure(proc)
            return proc
        env.launcher.start = start

    @staticmethod
    def delete(env, sid):
        return env.api("POST", f"/v1/acp/sessions/{sid}/delete", query=f"client={CLIENT}")

    @staticmethod
    def in_thread(function, *args):
        out = []
        thread = threading.Thread(target=lambda: out.append(function(*args)), daemon=True)
        thread.start()
        return thread, out

    @staticmethod
    def setting(number, method="session/set_config_option"):
        params = {"configId": "model", "value": "b"} if method == "session/set_config_option" else {"modeId": "plan"}
        return {"jsonrpc": "2.0", "id": f"s{number}", "method": method, "params": params}

    def responses(self, env, sid):
        return [e["msg"] for e in env.all(sid) if e["kind"] == "response"]

    # --- the table ---------------------------------------------------------------------------------------------------

    def test_the_states_follow_the_table_and_a_second_stop_joins_the_first(self):
        env = self.env()
        launched, release = self.latch(env, "launch_returned")
        sid = env.create(ready=False)
        lc = env.broker.sessions[sid].lc
        self.assertTrue(launched.wait(5))
        self.assertEqual((lc.state, lc.reserved, lc.launch, lc.adapter), ("starting", True, 1, None))  # gone -> starting
        release.set()
        env.wait_state(sid, "idle")
        proc = env.proc(sid)
        self.assertEqual((lc.state, lc.launch, lc.adapter.proc is proc), ("live", None, True))  # starting -> live
        begun, go = self.latch(env, "stop_start")
        proc.ignore_term = True
        env.close_session(sid)  # live -> stopping: the one stop operation begins
        self.assertTrue(begun.wait(5))
        self.assertEqual((lc.state, lc.reserved, lc.operation["why"]), ("stopping", True, "park"))
        thread, out = self.in_thread(self.delete, env, sid)  # delete joins that stop: no second one
        time.sleep(0.2)
        self.assertTrue(thread.is_alive())
        go.set()
        thread.join(10)
        self.assertEqual(out[0][0], 200)  # stopping -> gone, then the files go
        self.assertEqual((proc.signals, proc.stops), (["TERM", "KILL"], 1))
        self.assertEqual((lc.state, lc.reserved, env.broker.live), ("gone", False, set()))

    def test_a_launch_that_fails_answers_the_waiting_prompt_with_the_start_error_and_frees_the_slot(self):
        env = self.env(live_adapters=1)
        env.launcher.fail_next = OSError("no such file")
        sid = env.create(ready=False)
        snap = env.wait_state(sid, "failed")
        self.assertEqual(snap["error"]["code"], "adapter_start_failed")
        self.assertEqual((env.broker.sessions[sid].lc.state, env.broker.live), ("gone", set()))  # starting -> gone, nothing to reap

    # --- A-F01: a launch in flight --------------------------------------------------------------------------------------

    def test_a_delete_that_cannot_reach_gone_past_a_launch_in_flight_is_refused_and_changes_nothing(self):
        env = self.env()
        launched, release = self.latch(env, "launch_returned", lambda lifecycle, epoch: epoch == 1)
        sid = env.create(ready=False)
        self.assertTrue(launched.wait(5))
        lc = env.broker.sessions[sid].lc
        waiting, go = self.latch(env, "delete_wait")
        thread, out = self.in_thread(self.delete, env, sid)
        self.assertTrue(waiting.wait(5))
        self.assertEqual((lc.state, lc.launch), ("stopping", 1))  # the stop is elected; the launch token is still held
        status, body = self.delete(env, sid)
        self.assertEqual((status, body["code"]), (409, "busy"))  # a second delete repeats nothing
        go.set()
        time.sleep(0.3)
        self.assertTrue(thread.is_alive())  # never a success before gone
        env.clock.advance(61)
        thread.join(5)
        self.assertEqual((out[0][0], out[0][1]["code"]), (409, "not_stopped"))
        self.assertTrue((env.state / "acp" / sid).exists())  # no file removed
        self.assertEqual((env.broker.live, env.snap(sid)["state"]), ({sid}, "parked"))  # the slot stays; the session is visible again
        release.set()  # the late launch returns: stopped, never published
        wait_until(lambda: lc.state == "gone", 5, "gone")
        first = env.launcher.for_session(sid)[0]
        self.assertTrue(first.exit_event.is_set())
        self.assertEqual(first.methods(), [])  # nothing was said to it
        wait_until(lambda: env.broker.live == set(), what="the broker to drop the adapter from live (it does so after publishing the state)")
        self.assertNotIn("host:adapter_started", env.kinds(sid))
        env.prompt(sid, "again", "p1")  # the session is usable
        second = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5, "epoch 2")
        env.finish_turn(sid, second, wait_until(lambda: second.prompts(), 5)[-1])
        self.assertEqual(self.delete(env, sid)[0], 200)
        self.assertFalse((env.state / "acp" / sid).exists())

    def test_shutdown_during_a_launch_waits_for_it_and_never_publishes_what_it_returns(self):
        env = self.env()
        launched, release = self.latch(env, "launch_returned")
        sid = env.create(ready=False)
        self.assertTrue(launched.wait(5))
        thread, _ = self.in_thread(env.broker.shutdown)
        time.sleep(0.3)
        self.assertTrue(thread.is_alive())  # the launch in flight is an owner: shutdown waits for it
        release.set()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        proc = env.launcher.for_session(sid)[0]
        self.assertTrue(proc.exit_event.is_set())
        self.assertEqual(proc.methods(), [])
        self.assertEqual((env.broker.sessions[sid].lc.state, env.broker.live), ("gone", set()))
        self.assertNotIn("host:adapter_started", env.kinds(sid))

    def test_shutdown_answers_the_running_prompt_and_the_open_settings_once_before_it_returns(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        proc.auto["session/set_config_option"] = lambda f: None
        proc, frame = env.start_turn(sid, request_id="keep")
        env.rpc(sid, self.setting(1))
        wait_until(lambda: len(proc.requests) == 2, 5, "the prompt and the setting at the adapter")
        env.broker.shutdown()
        self.assertEqual(sorted(a["id"] for a in self.responses(env, sid)), ["keep", "s1"])  # each once
        self.assertEqual([h["stop_reason"] for h in host_events(env.all(sid), "turn_ended")], ["host_restarted"])  # what a restart reports
        self.assertEqual((env.snap(sid)["turn"], env.broker.live, proc.confirmed), (None, set(), True))

    # --- A-F02: a result of an old epoch ---------------------------------------------------------------------------------

    def test_a_launch_result_of_a_retired_epoch_is_stopped_and_never_published(self):
        env = self.env(live_adapters=2)
        sid = env.create()
        lc = env.broker.sessions[sid].lc
        live = env.proc(sid)
        spec = acp_broker.Spec(sid, 0, ["x"], str(env.state), f"agentd-acp-{sid}-0.scope", {})
        stale = acp_broker.Adapter(env.launcher.start(spec), 0)
        self.assertFalse(lc.launched(0, stale, None))
        self.assertTrue(stale.proc.exit_event.wait(5))
        wait_until(lambda: stale.proc.confirmed, 5, "its stop")
        self.assertEqual((lc.state, lc.adapter.proc is live, env.broker.live), ("live", True, {sid}))  # the live epoch is untouched
        self.assertEqual(stale.proc.methods(), [])

    # --- A-F03: a persisted quarantine and the start sweep ---------------------------------------------------------------

    def quarantined_session(self):
        env = self.env(live_adapters=1)
        sid = env.create()
        env.proc(sid).contained = False
        env.close_session(sid)
        env.wait_state(sid, "failed")
        return env, sid

    def test_a_persisted_quarantine_holds_its_slot_until_the_start_sweep_confirms_it(self):
        env, sid = self.quarantined_session()
        after = env.restart_after_crash()
        self.assertEqual((after.broker.sessions[sid].lc.state, after.broker.live), ("quarantined", {sid}))
        self.assertEqual((after.snap(sid)["state"], after.snap(sid)["error"]["code"]), ("failed", "not_stopped"))
        other = after.create(ready=False)
        time.sleep(0.2)
        self.assertEqual(after.snap(other)["state"], "queued")  # nothing starts beside it
        prompt = {"jsonrpc": "2.0", "id": "p1", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}]}}
        self.assertEqual(after.api("POST", f"/v1/acp/sessions/{sid}/rpc", prompt, f"client={CLIENT}")[1]["code"], "not_stopped")
        after.broker.adopt_uncontained({})  # the sweep confirmed every scope absent
        self.assertEqual(after.snap(sid)["state"], "parked")
        self.assertIn("host:contained", after.kinds(sid))
        after.wait_state(other, "idle")  # the slot went to the session that waited

    def test_a_start_sweep_with_survivors_keeps_the_quarantine_and_its_timer_confirms_later(self):
        env, sid = self.quarantined_session()
        after = env.restart_after_crash()
        stops, unit = [], f"agentd-acp-{sid}-1.scope"
        after.broker.host.stop_scope = lambda name, wait=None: (stops.append(name), len(stops) > 1)[1]
        after.broker.adopt_uncontained({sid: [unit]})
        lc = after.broker.sessions[sid].lc
        self.assertEqual((after.snap(sid)["state"], lc.state), ("failed", "quarantined"))
        after.clock.advance(61)
        after.broker.tick()
        wait_until(lambda: lc.operation is None, 5, "the first try")
        self.assertEqual((stops, after.snap(sid)["state"]), ([unit], "failed"))  # it failed: still quarantined
        after.clock.advance(61)
        after.broker.tick()
        after.wait_state(sid, "parked")
        self.assertEqual((stops, after.broker.live), ([unit, unit], set()))

    def test_a_start_sweep_that_could_not_run_keeps_the_quarantine_and_the_timer_asks_the_recorded_scope(self):
        env, sid = self.quarantined_session()
        after = env.restart_after_crash()
        stops = []
        after.broker.host.stop_scope = lambda name, wait=None: (stops.append(name), True)[1]
        after.broker.adopt_uncontained(None)
        self.assertEqual((after.snap(sid)["state"], after.broker.live), ("failed", {sid}))
        after.clock.advance(61)
        after.broker.tick()
        after.wait_state(sid, "parked")
        self.assertEqual((stops, after.broker.live), ([f"agentd-acp-{sid}-1.scope"], set()))

    # --- A-F04, B-05: a refused delete with accepted requests --------------------------------------------------------------

    def test_a_refused_delete_has_answered_the_prompt_and_the_settings_once_and_the_session_works_after_it(self):
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        proc.auto["session/set_config_option"] = lambda f: None
        proc.auto["session/set_mode"] = lambda f: None
        proc, frame = env.start_turn(sid, request_id="keep")
        env.rpc(sid, self.setting(1))
        env.rpc(sid, self.setting(2, "session/set_mode"))
        wait_until(lambda: len(proc.requests) == 3, 5, "the prompt and both settings at the adapter")
        proc.contained = False  # the stop reports survivors
        status, body = self.delete(env, sid)
        self.assertEqual((status, body["code"]), (409, "not_stopped"))
        answers = self.responses(env, sid)
        self.assertEqual(sorted(a["id"] for a in answers), ["keep", "s1", "s2"])  # each exactly once
        by_id = {a["id"]: a for a in answers}
        self.assertEqual(by_id["keep"]["result"]["stopReason"], "cancelled")
        self.assertTrue(all(by_id[i]["error"]["message"] == "the adapter ended before it answered" for i in ("s1", "s2")))
        self.assertEqual([h["stop_reason"] for h in host_events(env.all(sid), "turn_ended")], ["cancelled"])
        snap = env.snap(sid)
        self.assertEqual((snap["state"], snap["error"]["code"], snap["turn"]), ("failed", "not_stopped", None))
        self.assertTrue((env.state / "acp" / sid).exists())
        self.assertEqual(env.broker.live, {sid})  # nothing released
        proc.contained = True
        self.assertEqual(env.close_session(sid)["state"], "parked")  # a later try confirms
        env.prompt(sid, "again", "p2")  # no stale turn: the next prompt runs
        second = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5, "epoch 2")
        env.finish_turn(sid, second, wait_until(lambda: second.prompts(), 5)[-1])
        self.assertEqual(sorted(a["id"] for a in self.responses(env, sid)), ["keep", "p2", "s1", "s2"])

    # --- B-04: a starting adapter that exits ---------------------------------------------------------------------------------

    def test_an_adapter_that_exits_while_starting_with_an_unconfirmed_stop_never_shows_its_slot_free(self):
        env = self.env(live_adapters=1)
        self.first_proc(env, lambda proc: (proc.auto.__setitem__("initialize", lambda f: None), setattr(proc, "contained", False)))
        a = env.create(ready=False)
        b = env.create(ready=False)  # waits for the slot
        proc = env.proc(a)
        wait_until(lambda: proc.methods() == ["initialize"], 5, "the handshake")
        lc = env.broker.sessions[a].lc
        samples, stop = [], threading.Event()

        def sample():
            while not stop.is_set():
                samples.append(env.broker.live)
        sampler = threading.Thread(target=sample, daemon=True)
        sampler.start()
        held, release = self.latch(env, "stop_start")
        proc.finish(3)  # it exits during initialize
        self.assertTrue(held.wait(5))
        self.assertEqual((lc.state, env.broker.live, env.snap(b)["state"]), ("stopping", {a}, "queued"))
        release.set()
        wait_until(lambda: lc.state == "quarantined", 5, "the quarantine")
        time.sleep(0.2)
        stop.set()
        sampler.join(2)
        self.assertTrue(samples and all(live == {a} for live in samples), "the slot was visible free")
        self.assertEqual(env.snap(a)["error"]["code"], "not_stopped")
        self.assertEqual(env.launcher.for_session(b), [])  # the waiting session never got a launch
        proc.contained = True
        self.assertEqual(env.close_session(a)["state"], "parked")
        env.wait_state(b, "idle")

    # --- B-10: a retry that finishes after shutdown -------------------------------------------------------------------------

    def test_a_quarantine_retry_that_finishes_after_shutdown_started_launches_nothing(self):
        env = self.env(live_adapters=1)
        a = env.create()
        proc = env.proc(a)
        proc.contained = False
        env.close_session(a)
        env.wait_state(a, "failed")
        b = env.create(ready=False)  # queued behind the quarantine
        starts = []
        real = env.launcher.start
        env.launcher.start = lambda spec: (starts.append(spec.session), real(spec))[1]
        held, release = self.latch(env, "retry_timer")
        env.clock.advance(61)
        env.broker.tick()  # the timer starts a retry
        self.assertTrue(held.wait(5))
        proc.contained = True  # the retry will confirm
        thread, _ = self.in_thread(env.broker.shutdown)
        time.sleep(0.3)
        self.assertTrue(thread.is_alive())  # shutdown waits for the retry
        release.set()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(starts, [])  # no launcher call after shutdown began
        self.assertEqual((env.broker.sessions[a].lc.state, env.broker.sessions[b].lc.state, env.snap(b)["state"]),
                         ("gone", "gone", "queued"))

    # --- A-F09: recovery from the response alone ----------------------------------------------------------------------------

    def test_a_crash_after_the_hosts_own_response_recovers_its_stop_reason(self):
        for label in ("adapter_stalled", "adapter_exited"):
            with self.subTest(label):
                env = self.env(stall=4, cancel_grace=2)
                sid = env.create()
                proc, frame = env.start_turn(sid, request_id="keep")
                stale = (env.state / "acp" / sid / "state.json").read_bytes()  # still running: the last save before the crash
                if label == "adapter_stalled":
                    env.clock.advance(5)
                    env.broker.tick()  # the stall: a cancel is sent
                    env.clock.advance(3)
                    env.broker.tick()  # the grace ran out: the host ends the turn
                else:
                    proc.finish(3)
                env.wait_state(sid, "parked")
                lines = (env.state / "acp" / sid / "log.jsonl").read_bytes().splitlines()
                index = [i for i, line in enumerate(lines) if json.loads(line)["kind"] == "response"][-1]
                after = HardeningTest.crash_with(self, env, sid, state=stale, log_lines=index + 1)  # the turn_ended is not durable
                events = after.all(sid)
                self.assertEqual(len([e for e in events if e["kind"] == "response" and e["msg"]["id"] == "keep"]), 1)
                snap = after.snap(sid)
                self.assertEqual((snap["state"], snap["turn"], snap["last_turn"]["stop_reason"], snap["last_turn"]["error"]),
                                 ("parked", None, label, None))
                self.assertEqual([h["stop_reason"] for h in host_events(events, "turn_ended")], [label])

    def test_recovered_end_reads_what_the_log_says_of_each_kind_of_answer(self):
        end = acp_broker.Broker.recovered_end
        self.assertEqual(end({"stopReason": "cancelled"}, None), ("cancelled", None))
        self.assertEqual(end(None, {"code": -32603, "message": "m", "data": {"synthesized": True, "stop_reason": "adapter_exited"}}),
                         ("adapter_exited", None))
        self.assertEqual(end(None, {"code": -32603, "message": "m", "data": {"synthesized": True, "stop_reason": "error", "config_failed": "model"}}),
                         ("error", {"code": "config_failed", "message": "m"}))
        self.assertEqual(end(None, {"code": -32000, "message": "m", "data": {"synthesized": True, "stop_reason": "error", "code": "auth_required"}}),
                         ("error", {"code": "auth_required", "message": "m"}))
        self.assertEqual(end(None, {"code": -32000, "message": "adapter's own"}), ("error", {"code": -32000, "message": "adapter's own"}))
        self.assertEqual(end(None, None), ("error", None))


class LifecycleRound2Test(unittest.TestCase):
    """Round 2 of the review (LNX-R2-01 to LNX-R2-05): completions are fenced by epoch, an unknown start sweep quarantines, a failed
    create never removes a running lifecycle, shutdown refuses new work, and a request outside a turn is cancelled as in the app."""

    env = LifecycleTest.env
    latch = LifecycleTest.latch
    first_proc = staticmethod(LifecycleTest.first_proc)
    in_thread = staticmethod(LifecycleTest.in_thread)

    def test_a_handshake_failure_of_an_old_epoch_cannot_stop_the_replacement(self):
        """R2-01: the failure of epoch 1 (an initialize error, or an exception of the handshake) is held until epoch 2 runs."""
        for how in ("initialize error", "exception"):
            with self.subTest(how):
                env = self.env()
                held, release = self.latch(env, "handshake_failure", lambda lifecycle, epoch: epoch == 1)
                if how == "initialize error":
                    self.first_proc(env, lambda p: p.auto.__setitem__("initialize", lambda f: ("error", {"code": -32603, "message": "x"})))
                else:
                    real = env.broker.handshake

                    def handshake(s, adapter, real=real):
                        if adapter.epoch == 1:
                            raise RuntimeError("the handshake broke")
                        return real(s, adapter)
                    env.broker.handshake = handshake
                starter, made = env.launcher.start, []

                def start(spec):  # epoch 2 never answers initialize: it is still starting when epoch 1 reports
                    proc = starter(spec)
                    made.append(proc)
                    if len(made) == 2:
                        proc.auto["initialize"] = lambda f: None
                    return proc
                env.launcher.start = start
                sid = env.create(ready=False)
                lc = env.broker.sessions[sid].lc
                self.assertTrue(held.wait(5))
                env.close_session(sid)
                wait_until(lambda: lc.state == "gone", 5, "epoch 1 gone")
                env.prompt(sid, "again", "p1")
                second = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5, "epoch 2")
                wait_until(lambda: second.methods() == ["initialize"], 5, "epoch 2 starting")
                release.set()  # epoch 1 reports its failure now
                time.sleep(0.3)
                self.assertEqual((lc.state, lc.epoch, getattr(lc.adapter, "proc", None) is second, second.exit_event.is_set()),
                                 ("live", 2, True, False))
                self.assertEqual(env.snap(sid)["state"], "starting")
                second.reply(second.requests[0], dict(env.launcher.init))  # it is still able to finish: the prompt reaches it
                env.finish_turn(sid, second, wait_until(lambda: second.prompts(), 5)[-1])

    def test_an_unknown_start_sweep_quarantines_every_session_saved_with_an_adapter(self):
        """R2-02: from starting, idle, running and requires_action records no replacement launches until a stop confirms the scope."""
        for label in ("starting", "idle", "running", "requires_action"):
            with self.subTest(label):
                env = self.env(live_adapters=1)
                if label == "starting":
                    self.first_proc(env, lambda p: p.auto.__setitem__("initialize", lambda f: None))
                    sid = env.create(ready=False)
                    wait_until(lambda: env.proc(sid).methods() == ["initialize"], 5, "the handshake")
                else:
                    sid = env.create()
                    if label != "idle":
                        proc, frame = env.start_turn(sid)
                    if label == "requires_action":
                        proc.ask(900)
                        wait_until(lambda: env.snap(sid)["pending"], 5, "the request")
                after = env.restart_after_crash()
                self.assertEqual(after.snap(sid)["state"], "parked")
                stops = []
                after.broker.host.stop_scope = lambda unit, wait=None: (stops.append(unit), len(stops) > 1)[1]
                after.broker.adopt_uncontained(None)
                lc = after.broker.sessions[sid].lc
                self.assertEqual((lc.state, after.snap(sid)["state"], after.broker.live), ("quarantined", "failed", {sid}))
                prompt = {"jsonrpc": "2.0", "id": "q1", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}]}}
                self.assertEqual(after.api("POST", f"/v1/acp/sessions/{sid}/rpc", prompt, f"client={CLIENT}")[1]["code"], "not_stopped")
                after.broker.tick()  # the first try is due at once and fails
                wait_until(lambda: lc.operation is None, 5, "the first try")
                self.assertEqual((after.snap(sid)["state"], after.launcher.for_session(sid)), ("failed", []))
                after.clock.advance(61)
                after.broker.tick()
                after.wait_state(sid, "parked")
                self.assertEqual(stops, [f"agentd-acp-{sid}-1.scope"] * 2)
                after.prompt(sid, "now", "p2")  # only now does a new epoch start
                second = after.proc(sid)
                after.finish_turn(sid, second, wait_until(lambda: second.prompts(), 5)[-1])

    def test_a_create_that_fails_after_admission_removes_nothing_until_its_launch_is_stopped(self):
        """R2-03: the final save fails while the launch is held; the session, its slot and its files stay until the late adapter is gone."""
        env = self.env(live_adapters=1)
        launched, release = self.latch(env, "launch_returned")
        real, calls = env.broker.save, []

        def save(s):
            calls.append(s.id)
            if len(calls) == 2:  # the first save made it durable; the second follows the admission
                raise OSError("disk full")
            return real(s)
        env.broker.save = save
        status, _ = env.api("POST", "/v1/acp/sessions", {"harness": "test-acp"})
        self.assertEqual(status, 500)
        self.assertTrue(launched.wait(5))
        sid = calls[0]
        time.sleep(0.2)
        self.assertEqual((sid in env.broker.sessions, env.broker.live, (env.state / "acp" / sid).exists()), (True, {sid}, True))
        release.set()
        # remove_session takes the session out of the table under the lock and removes its files after it: the removal is over when both are done
        wait_until(lambda: sid not in env.broker.sessions and not (env.state / "acp" / sid).exists(), 5, "the removal")
        proc = env.launcher.for_session(sid)[0]
        self.assertEqual((proc.exit_event.is_set(), proc.confirmed, proc.methods()), (True, True, []))  # stopped, never used
        self.assertEqual((env.broker.live, (env.state / "acp" / sid).exists()), (set(), False))

    def test_requests_during_and_after_shutdown_are_refused_and_never_recorded(self):
        """R2-04: a drain that has run cannot answer what arrives after it, so nothing arrives."""
        env = self.env()
        a, b = env.create(), env.create()
        held, release = self.latch(env, "stop_start")
        thread, _ = self.in_thread(env.broker.shutdown)
        self.assertTrue(held.wait(5))  # shutdown is in progress: its stops are waiting

        def attempts():
            prompt = {"jsonrpc": "2.0", "id": "p1", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}]}}
            setting = {"jsonrpc": "2.0", "id": "s1", "method": "session/set_mode", "params": {"modeId": "plan"}}
            for sid in (a, b):
                for frame in (prompt, setting):
                    status, body = env.api("POST", f"/v1/acp/sessions/{sid}/rpc", frame, f"client={CLIENT}")
                    self.assertEqual((status, body["code"]), (503, "shutting_down"))
            status, body = env.api("POST", "/v1/acp/sessions", {"harness": "test-acp"})
            self.assertEqual((status, body["code"]), (503, "shutting_down"))
        attempts()
        release.set()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        attempts()
        for sid in (a, b):
            self.assertEqual([e for e in env.all(sid) if e["kind"] in ("client", "response")], [])
        self.assertEqual(len(env.broker.sessions), 2)

    def test_a_request_outside_a_turn_is_answered_cancelled_as_in_the_app_and_close_stops_the_adapter(self):
        """R2-05: no pending card for an idle adapter's request (AcpSession.onAgentRequest answers it cancelled, with a protocol_error event)."""
        env = self.env()
        sid = env.create()
        proc = env.proc(sid)
        proc.ask(900)
        answer = wait_until(lambda: proc.answers, 5, "the answer at the adapter")[0]
        self.assertEqual(answer, {"jsonrpc": "2.0", "id": 900, "result": {"outcome": {"outcome": "cancelled"}}})
        proc.ask(901, "elicitation/create", {"mode": "form", "sessionId": proc.acp_id, "message": "q", "requestedSchema": {}})
        wait_until(lambda: len(proc.answers) == 2, 5, "the second answer")
        self.assertEqual(proc.answers[1]["result"], {"action": "cancel"})
        snap = env.snap(sid)
        self.assertEqual((snap["state"], snap["pending"]), ("idle", []))
        details = [h["detail"] for h in host_events(env.all(sid), "protocol_error")]
        self.assertEqual(details, ["session/request_permission outside a turn was answered cancelled",
                                   "elicitation/create outside a turn was answered cancelled"])
        env.close_session(sid)
        wait_until(lambda: env.broker.sessions[sid].lc.state == "gone", 5, "gone")
        self.assertEqual((proc.confirmed, env.broker.live), (True, set()))


class LifecycleCycle3Test(unittest.TestCase):
    """Cycle 3: ONE fence for every completion (Lifecycle.completion and the epoch/operation tokens of launched and stopped) and
    write-ahead ownership (ownership.json per session, probe-owners/ per probe): LNX-FC-01 to LNX-FC-04."""

    env = LifecycleTest.env
    latch = LifecycleTest.latch
    first_proc = staticmethod(LifecycleTest.first_proc)

    def ownership(self, env, sid):
        return json.loads((env.state / "acp" / sid / acp_broker.OWNERSHIP).read_text())

    def copy_state(self, env):
        """The host dies now: what a crash leaves is a copy of the state directory taken between two steps of the broker."""
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        with env.broker.lock:
            shutil.copytree(env.state, root / "state", ignore=shutil.ignore_patterns(".*"))
        return root / "state"

    def restarted(self, env, state=None):
        """A new broker over such a copy, started as agentd starts it: sessions that may own a scope wait for the sweep's verdict."""
        return Env(self, state or self.copy_state(env), FakeLauncher(), env.clock, sweep_pending=True, **env.limits)

    # --- one fence ---------------------------------------------------------------------------------------------------

    def test_a_completion_issued_under_an_old_token_changes_nothing_of_the_current_epoch(self):
        """Launch failure, launch success, handshake failure, configuration answer and failure, stop result, retry result, frame
        and probe result of epoch 1, all after epoch 2 is running: each is dropped and a digest of the current epoch is unchanged."""
        env = self.env(live_adapters=2)
        sid = env.create()
        broker, lc = env.broker, env.broker.sessions[sid].lc
        old = lc.adapter
        env.close_session(sid)
        wait_until(lambda: lc.state == "gone", 5, "epoch 1 gone")
        env.prompt(sid, "again", "p1")
        second = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5, "epoch 2")
        env.finish_turn(sid, second, wait_until(lambda: second.prompts(), 5)[-1])
        s = broker.sessions[sid]
        spec = acp_broker.Spec(sid, 1, ["x"], str(env.state), lc.unit_for(1), {})
        answer = {"result": {"configOptions": [{"id": "model", "currentValue": "stale"}]}}
        kinds = {
            "launch failure": lambda: self.assertFalse(lc.launched(1, None, ("adapter_start_failed", "stale"))),
            "launch success": lambda: self.assertFalse(lc.launched(1, acp_broker.Adapter(env.launcher.start(spec), 1), None)),
            "handshake failure": lambda: broker.handshake_failed(s, old, "adapter_start_failed", "stale"),
            "config answer": lambda: self.assertIs(broker.config_applied(s, old, "session/set_config_option", {}, "model", answer), lc.DROPPED),
            "config failure": lambda: self.assertIs(broker.config_failed(s, old, "model", "stale"), lc.DROPPED),
            "stop result": lambda: lc.stopped({"why": "park", "retry": False, "worker": True}, False),
            "retry result": lambda: lc.stopped({"why": "retry", "retry": True, "worker": True}, True),
            "frame": lambda: self.assertIs(lc.completion(old, lambda: self.fail("a stale frame ran"), starting=False), lc.DROPPED),
            "launch no adapter": lambda: self.assertFalse(lc.launched(1, None, None)),
            "stderr end": lambda: self.assertIs(lc.effect(old, lambda: self.fail("a stale stderr effect ran")), lc.DROPPED),
            "probe result": lambda: broker.probe_finished("test-acp", -1, ["x"], {"name": "stale"}, "agentd-acp-probe-000000000000.scope", None, True),
        }
        for kind, inject in kinds.items():
            with self.subTest(kind):
                with broker.lock:
                    before = (Chaos.digest(s), copy.deepcopy(broker.probe_cache))
                    inject()
                    self.assertEqual((Chaos.digest(s), broker.probe_cache), before)
        self.assertEqual((lc.state, lc.epoch, lc.adapter.proc is second), ("live", 2, True))

    def test_a_late_configuration_answer_of_a_closed_epoch_leaves_the_replacements_settings_alone(self):
        """LNX-FC-02: epoch 1 is waiting for the answer to its configuration call when it is closed; its (failure) completion, and a
        late success, arrive after epoch 2 is usable."""
        env = self.env()
        self.first_proc(env, lambda p: p.auto.__setitem__("session/set_config_option", lambda f: None))
        sid = env.create(ready=False, config={"model": "b"})
        proc = env.proc(sid)
        wait_until(lambda: any(f.get("method") == "session/set_config_option" for f in proc.requests), 5, "the config call")
        s = env.broker.sessions[sid]
        lc, old = s.lc, s.lc.adapter
        env.close_session(sid)
        wait_until(lambda: lc.state == "gone", 5, "epoch 1 gone")
        env.prompt(sid, "again", "p1")
        second = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5, "epoch 2")
        env.finish_turn(sid, second, wait_until(lambda: second.prompts(), 5)[-1])
        self.assertEqual(s.config_values, {"model": "b"})  # the old failure did not erase what the phone wants
        self.assertEqual(host_events(env.all(sid), "config_failed"), [])
        options, events = copy.deepcopy(s.config_options), len(env.all(sid))
        success = {"result": {"configOptions": [{"id": "model", "currentValue": "stale"}]}}
        with env.broker.lock:
            self.assertIs(env.broker.config_applied(s, old, "session/set_config_option", {}, "model", success), lc.DROPPED)
        self.assertEqual((s.config_options, len(env.all(sid)), s.config_values), (options, events, {"model": "b"}))

    # --- write-ahead ownership ---------------------------------------------------------------------------------------

    def test_the_ownership_record_is_written_before_the_launcher_and_the_stop_and_cleared_after_confirmation(self):
        env = self.env()
        begun, go = self.latch(env, "launch_begin")
        sid = env.create(ready=False)
        self.assertTrue(begun.wait(5))
        record = self.ownership(env, sid)  # the launcher has not been called
        self.assertEqual((record["v"], record["may_own"], record["epoch"], record["stopping"], record["marker"]),
                         (1, True, 1, False, f"agentd-acp-{sid}-1.scope"))
        self.assertEqual(env.launcher.procs, [])
        go.set()
        env.wait_state(sid, "idle")
        held, release = self.latch(env, "stop_end")
        env.close_session(sid)
        self.assertTrue(held.wait(5))  # the stop ran and is not confirmed yet: the record says it is under way
        record = self.ownership(env, sid)
        self.assertEqual((record["may_own"], record["stopping"]), (True, True))
        release.set()
        wait_until(lambda: env.broker.sessions[sid].lc.state == "gone", 5, "gone")
        record = self.ownership(env, sid)  # rewritten after the confirmation and before the slot was released
        self.assertEqual((record["may_own"], record["stopping"], env.broker.live), (False, False, set()))

    def test_a_launch_whose_record_cannot_be_written_is_not_launched(self):
        env = self.env()
        real, writes = acp_broker.atomic_write, []

        def failing(path, data):
            if pathlib.Path(path).name == acp_broker.OWNERSHIP:
                writes.append(path)
                if len(writes) > 1:  # the first is the explicit "owns nothing" record of create; the launch's is refused
                    raise OSError(28, "no space left on device")
            return real(path, data)
        with mock.patch.object(acp_broker, "atomic_write", failing):
            sid = env.create(ready=False)
            snap = env.wait_state(sid, "failed")
        self.assertEqual((snap["error"]["code"], env.launcher.procs, env.broker.live, snap["epoch"]), ("adapter_start_failed", [], set(), 0))

    def test_a_crash_between_the_record_and_the_launch_or_the_launch_and_its_confirmation_or_a_stop_starts_quarantined(self):
        """LNX-FC-01 and LNX-FC-03: from a copy taken at each point, no replacement starts and no epoch is reused until a stop
        confirms the recorded scope; the confirmation is on disk, so a second restart finds nothing to confirm."""
        for point in ("launch_begin", "launch_returned", "stop_start"):
            with self.subTest(point):
                env = self.env(live_adapters=1)
                taken = []
                env.broker.hooks[point] = lambda lifecycle, info: taken.append(self.copy_state(env)) if not taken else None
                if point == "stop_start":
                    sid = env.create()
                    env.close_session(sid)
                else:
                    sid = env.create(ready=False)
                wait_until(lambda: taken, 5, "the crash point")
                after = self.restarted(env, taken[0])
                lc = after.broker.sessions[sid].lc
                snap = after.snap(sid)
                self.assertEqual((lc.state, after.broker.live, snap["state"], snap["epoch"]), ("quarantined", {sid}, "failed", 1))
                prompt = {"jsonrpc": "2.0", "id": "q1", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}]}}
                self.assertEqual(after.api("POST", f"/v1/acp/sessions/{sid}/rpc", prompt, f"client={CLIENT}")[1]["code"], "not_stopped")
                stops, unit = [], f"agentd-acp-{sid}-1.scope"
                after.broker.host.stop_scope = lambda name, wait=None: (stops.append(name), len(stops) > 1)[1]
                after.broker.adopt_uncontained(None)  # the sweep could not say
                self.assertEqual((lc.state, after.launcher.procs), ("quarantined", []))
                after.broker.tick()
                wait_until(lambda: lc.operation is None, 5, "the first try")
                self.assertEqual((stops, lc.state), ([unit], "quarantined"))
                after.clock.advance(61)
                after.broker.tick()
                after.wait_state(sid, "parked")
                self.assertEqual((stops, self.ownership(after, sid)["may_own"], after.broker.live), ([unit, unit], False, set()))
                again = self.restarted(after)  # the confirmation was persisted: nothing is quarantined again
                again.broker.adopt_uncontained(None)
                self.assertEqual((again.broker.sessions[sid].lc.state, again.broker.live, again.snap(sid)["state"]), ("gone", set(), "parked"))
                again.prompt(sid, "now", "p2")  # the next launch has the next epoch and its own scope
                proc = again.proc(sid)
                self.assertEqual((proc.spec.epoch, proc.spec.unit), (2, f"agentd-acp-{sid}-2.scope"))

    def test_a_session_that_launched_without_a_record_or_with_an_unreadable_one_is_possibly_owning(self):
        env = self.env(live_adapters=1)
        sid = env.create()
        env.start_turn(sid)  # a running turn is never preempted: the second session stays queued
        waiting = env.create(ready=False)  # it never launched: epoch 0
        path = env.state / "acp" / sid / acp_broker.OWNERSHIP
        for label, damage in (("missing", lambda: path.unlink()), ("unreadable", lambda: path.write_text("{nope")),
                              ("incomplete", lambda: path.write_text('{"v": 1}'))):
            with self.subTest(label):
                damage()
                after = self.restarted(env)
                self.assertEqual(after.broker.sessions[sid].lc.state, "quarantined")  # an old record without the new fields
                self.assertEqual(after.broker.sessions[waiting].lc.state, "gone")  # epoch 0: nothing to own
                after.broker.adopt_uncontained({})  # the sweep confirmed it absent
                self.assertEqual((after.broker.sessions[sid].lc.state, self.ownership(after, sid)["may_own"]), ("gone", False))

    def test_a_probe_is_recorded_before_it_launches_cleared_when_confirmed_and_a_crashed_one_is_retried(self):
        env = self.env()
        seen, real = [], env.launcher.start
        env.launcher.start = lambda spec: (seen.append(sorted((env.state / "acp" / "probe-owners").glob("*.json"))), real(spec))[1]
        env.broker.probe("test-acp", [sys.executable], ["old"])
        self.assertEqual(len(seen[0]), 1)  # on disk before the launch
        self.assertEqual(list((env.state / "acp" / "probe-owners").glob("*.json")), [])  # the confirmed stop removed it
        self.first_proc(env, lambda p: setattr(p, "contained", False))
        env.broker.probe("test-acp", [sys.executable], ["new"])
        (record,) = (env.state / "acp" / "probe-owners").glob("*.json")
        unit = json.loads(record.read_text())["marker"]
        self.assertEqual((env.broker.uncontained, env.broker.probe_cache["test-acp"]["fingerprint"]), ({unit}, ["new"]))
        env.broker.probe_finished("test-acp", 1, ["older"], {"name": "stale"}, "agentd-acp-probe-aaaaaaaaaaaa.scope", None, True)
        self.assertEqual(env.broker.probe_cache["test-acp"]["fingerprint"], ["new"])  # an older probe's answer is not kept
        after = self.restarted(env)  # the host died with that scope unconfirmed
        stops = []
        after.broker.host.stop_scope = lambda name, wait=None: (stops.append(name), True)[1]
        self.assertEqual(set(after.broker.probe_owners), {unit})
        after.broker.adopt_uncontained({})
        after.broker.tick()
        wait_until(lambda: not after.broker.probe_owners, 5, "the probe scope confirmed")
        self.assertEqual((stops, list((after.state / "acp" / "probe-owners").glob("*.json"))), ([unit], []))

    def test_the_random_restart_really_calls_the_production_unknown_sweep_path(self):
        """LNX-FC-04: a restart with an unknown verdict reaches adopt_uncontained(None), as agentd.start_broker does."""
        chaos, calls, real = Chaos(self, 1, 1), [], acp_broker.Broker.adopt_uncontained
        with mock.patch.object(acp_broker.Broker, "adopt_uncontained", lambda broker, stuck: (calls.append(stuck), real(broker, stuck))[1]):
            chaos.boot()
            chaos.op_create()
            sid = chaos.sessions[0]
            chaos.env.wait_state(sid, "idle")
            chaos.random = mock.Mock(**{"random.return_value": 0.0})  # the verdict is unknown
            chaos.op_restart()
        self.assertEqual(calls, [None])
        self.assertEqual(chaos.env.broker.sessions[sid].lc.state, "quarantined")


class LifecycleCycle4Test(unittest.TestCase):
    """Cycle 4, two rules. The fence is the only gate (Lifecycle.completion/effect, launched, stopped, ProbeSlot.completion, and an
    ownership record is written only by the holder of the current token). Anything unknown at recovery fails closed: a record that is
    not exactly v1, damaged or missing metadata, a scope nobody owns, a failed clearing: LNX-C3-01 to LNX-C3-05."""

    env = LifecycleTest.env
    latch = LifecycleTest.latch
    first_proc = staticmethod(LifecycleTest.first_proc)
    quarantined_session = LifecycleTest.quarantined_session
    copy_state = LifecycleCycle3Test.copy_state
    restarted = LifecycleCycle3Test.restarted
    ownership = LifecycleCycle3Test.ownership

    def path(self, env, sid, name=acp_broker.OWNERSHIP):
        return env.state / "acp" / sid / name

    def change(self, path, **changes):
        path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))

    # --- LNX-C3-01: nothing unknown is read as "owns nothing" ------------------------------------------------------------

    def test_a_record_that_is_not_exactly_v1_is_unknown_and_every_scope_of_the_session_is_asked_about(self):
        damages = {
            "missing": lambda p: p.unlink(),
            "unparsable": lambda p: p.write_text("{nope"),
            "empty object": lambda p: p.write_text("{}"),
            "wrong version": lambda p: self.change(p, v=2),
            "may_own not a boolean": lambda p: self.change(p, may_own="yes"),
            "stopping without may_own": lambda p: self.change(p, may_own=False, stopping=True),
            "units not a list": lambda p: self.change(p, units="x"),
            "epoch behind the session's": lambda p: self.change(p, epoch=0),
            "no scope named": lambda p: self.change(p, marker=None, units=[]),
        }
        for label, damage in damages.items():
            with self.subTest(label):
                env = self.env(live_adapters=2)
                sid = env.create()
                damage(self.path(env, sid))
                after = self.restarted(env)
                lc = after.broker.sessions[sid].lc
                self.assertEqual((lc.state, lc.unknown, after.snap(sid)["state"], after.broker.live), ("quarantined", True, "failed", {sid}))
                scopes = [f"agentd-acp-{sid}-1.scope", f"agentd-acp-{sid}-2.scope"]  # the record does not say which one is the session's
                after.broker.host.listing = ("".join(f"{unit} loaded active running x\n" for unit in scopes), 0)
                stops, outcome = [], [False]
                after.broker.host.stop_scope = lambda unit, wait=None: (stops.append(unit), outcome[0])[1]
                after.broker.adopt_uncontained(None)
                self.assertEqual(lc.state, "quarantined")
                after.broker.tick()
                wait_until(lambda: lc.operation is None, 5, "the first try")
                self.assertEqual((sorted(set(stops)), lc.state, after.broker.live), (scopes, "quarantined", {sid}))  # none confirmed: never cleared
                after.broker.host.listing = ("", 1)  # a listing that failed confirms nothing, even when the stops work
                outcome[0] = True
                after.clock.advance(61)
                after.broker.tick()
                wait_until(lambda: lc.operation is None, 5, "the second try")
                self.assertEqual((lc.state, after.broker.live), ("quarantined", {sid}))
                after.broker.host.listing = ("", 0)
                after.clock.advance(61)
                after.broker.tick()
                after.wait_state(sid, "parked")
                record = self.ownership(after, sid)
                self.assertEqual((record["may_own"], record["units"], after.broker.live), (False, [], set()))

    def test_a_session_that_never_launched_is_not_trusted_without_its_explicit_record(self):
        env = self.env(live_adapters=1)
        sid = env.create()
        env.start_turn(sid)
        waiting = env.create(ready=False)  # queued behind the running turn: epoch 0, the record says nothing is owned
        self.assertEqual(self.ownership(env, waiting), {"v": 1, "may_own": False, "epoch": 0, "stopping": False, "marker": None, "units": []})
        self.path(env, waiting).unlink()  # no legacy reading: a missing record is unknown even at epoch 0
        after = self.restarted(env)
        self.assertEqual(after.broker.sessions[waiting].lc.state, "quarantined")
        after.broker.adopt_uncontained({})  # the sweep named nothing of it
        self.assertEqual((after.broker.sessions[waiting].lc.state, self.ownership(after, waiting)["may_own"]), ("gone", False))

    def test_a_record_ahead_of_the_saved_epoch_whose_file_is_lost_is_still_quarantined(self):
        """The crash is between the write-ahead and the next save: state.json says epoch 0, the record said 1, and the record is
        damaged too. Every scope of the session is asked about, not a guessed older one."""
        env = self.env(live_adapters=1)
        taken = []
        env.broker.hooks["launch_begin"] = lambda lifecycle, info: taken.append(self.copy_state(env)) if not taken else None
        sid = env.create(ready=False)
        wait_until(lambda: taken, 5, "the crash point")
        self.change(taken[0] / "acp" / sid / "state.json", epoch=0)  # the save that follows the write-ahead never happened
        (taken[0] / "acp" / sid / acp_broker.OWNERSHIP).unlink()
        after = self.restarted(env, taken[0])
        lc = after.broker.sessions[sid].lc
        self.assertEqual((lc.state, lc.unknown), ("quarantined", True))
        unit = f"agentd-acp-{sid}-1.scope"
        after.broker.host.listing = (f"{unit} loaded active running x\n", 0)
        stops = []
        after.broker.host.stop_scope = lambda name, wait=None: (stops.append(name), True)[1]
        after.broker.adopt_uncontained(None)
        after.broker.tick()
        after.wait_state(sid, "parked")
        self.assertEqual(stops, [unit])

    def test_metadata_that_is_missing_or_damaged_is_a_quarantined_placeholder_and_a_valid_record_is_still_used(self):
        for label in ("missing", "damaged"):
            with self.subTest(label):
                env = self.env(live_adapters=2)
                sid = env.create()
                state = self.copy_state(env)
                if label == "missing":
                    (state / "acp" / sid / "state.json").unlink()
                else:
                    (state / "acp" / sid / "state.json").write_text("{nope")
                after = self.restarted(env, state)
                lc = after.broker.sessions[sid].lc
                self.assertEqual((lc.state, lc.unknown, lc.handle.units, lc.handle.session, after.broker.live),
                                 ("quarantined", False, [f"agentd-acp-{sid}-1.scope"], None, {sid}))  # the exact scope of the record
                self.assertEqual((after.snap(sid)["state"], after.snap(sid)["error"]["code"]), ("failed", "not_stopped"))
                stops = []
                after.broker.host.stop_scope = lambda name, wait=None: (stops.append(name), True)[1]
                after.broker.adopt_uncontained({})
                self.assertEqual((lc.state, stops, self.ownership(after, sid)["may_own"]), ("gone", [], False))  # the sweep confirmed it
        # both gone: nothing says what was owned
        env = self.env(live_adapters=2)
        sid = env.create()
        state = self.copy_state(env)
        (state / "acp" / sid / "state.json").unlink()
        (state / "acp" / sid / acp_broker.OWNERSHIP).write_text("{nope")
        after = self.restarted(env, state)
        lc = after.broker.sessions[sid].lc
        self.assertEqual((lc.state, lc.unknown, lc.handle.session), ("quarantined", True, sid))

    # --- LNX-C3-02: the survivors are persisted ------------------------------------------------------------------------------

    def test_the_survivors_a_sweep_named_are_on_disk_and_every_one_is_confirmed_before_the_slot_is_released(self):
        env, sid = self.quarantined_session()
        after = self.restarted(env)
        first, other = f"agentd-acp-{sid}-1.scope", f"agentd-acp-{sid}-7.scope"
        after.broker.adopt_uncontained({sid: [other]})  # a scope of an epoch the record did not name
        self.assertEqual(sorted(self.ownership(after, sid)["units"]), sorted([first, other]))
        again = self.restarted(after)  # a second restart before containment, the sweep unknown
        stops, answers = [], {first: True, other: False}
        again.broker.host.stop_scope = lambda unit, wait=None: (stops.append(unit), answers.get(unit, True))[1]
        again.broker.adopt_uncontained(None)
        lc = again.broker.sessions[sid].lc
        again.broker.tick()
        wait_until(lambda: lc.operation is None, 5, "the try")
        self.assertEqual((sorted(set(stops)), lc.state, again.broker.live), (sorted([first, other]), "quarantined", {sid}))
        answers[other] = True
        again.clock.advance(61)
        again.broker.tick()
        again.wait_state(sid, "parked")
        self.assertEqual((again.broker.live, self.ownership(again, sid)["may_own"]), (set(), False))

    def test_a_scope_nobody_owns_holds_a_slot_its_names_survive_a_restart_and_a_clean_sweep_frees_it(self):
        env = self.env(live_adapters=1)
        stranger, unit = "0123456789abcdef", "agentd-acp-0123456789abcdef-4.scope"
        env.broker.adopt_uncontained({stranger: [unit]})
        self.assertEqual(env.broker.uncontained, {stranger})
        sid = env.create(ready=False)  # the slot is held by what nothing explains
        time.sleep(0.2)
        self.assertEqual((env.snap(sid)["state"], env.launcher.procs), ("queued", []))
        again = self.restarted(env)
        self.assertEqual(set(again.broker.unowned), {stranger})  # persisted
        gone = self.restarted(env)
        gone.broker.adopt_uncontained({})  # a sweep that found nothing of it
        self.assertEqual((gone.broker.unowned, list((gone.state / "acp" / "unowned").glob("*.json"))), ({}, []))
        stops = []
        env.broker.host.stop_scope = lambda name, wait=None: (stops.append(name), True)[1]
        env.clock.advance(61)
        env.broker.tick()
        env.wait_state(sid, "idle")  # confirmed by its own stop: the waiting session got the slot
        self.assertEqual((stops, env.broker.unowned), ([unit], {}))

    # --- LNX-C3-03: the tools/version probe ----------------------------------------------------------------------------------

    def test_a_tools_probe_is_recorded_before_it_runs_and_kept_while_its_scope_is_not_confirmed(self):
        env = self.env()
        seen, real = [], env.launcher.run_script
        env.launcher.run_script = lambda *a, **k: (seen.append(sorted(p.name for p in (env.state / "acp" / "probe-owners").glob("*.json"))), real(*a, **k))[1]
        env.launcher.script_contained = False
        env.broker.tools(True)
        unit = env.launcher.script_units[-1]
        (record,) = (env.state / "acp" / "probe-owners").glob("*.json")
        self.assertEqual((json.loads(record.read_text())["marker"], seen), (unit, [[record.name]]))  # on disk before it ran
        self.assertEqual(env.broker.uncontained, {unit})
        after = self.restarted(env)
        stops = []
        after.broker.host.stop_scope = lambda name, wait=None: (stops.append(name), True)[1]
        after.broker.adopt_uncontained({})
        after.broker.tick()
        wait_until(lambda: not after.broker.probe_owners, 5, "the scope confirmed")
        self.assertEqual((stops, list((after.state / "acp" / "probe-owners").glob("*.json"))), ([unit], []))  # exactly the recorded unit
        env.launcher.script_contained = True
        env.broker.tools(True)
        self.assertEqual(list((env.state / "acp" / "probe-owners").glob("*.json"))[0].name, record.name)  # the old one stays until confirmed
        self.assertEqual(len(list((env.state / "acp" / "probe-owners").glob("*.json"))), 1)  # the confirmed new one left none

    # --- LNX-C3-04: a failed clearing keeps the slot -------------------------------------------------------------------------

    def test_a_clearing_write_that_fails_keeps_the_reservation_and_the_record_until_it_succeeds(self):
        env = self.env()
        sid = env.create()
        lc, real, failing = env.broker.sessions[sid].lc, acp_broker.atomic_write, [True]

        def write(path, data):
            if failing[0] and pathlib.Path(path).name == acp_broker.OWNERSHIP and json.loads(data)["may_own"] is False:
                raise OSError(5, "input/output error")
            return real(path, data)
        with mock.patch.object(acp_broker, "atomic_write", write):
            env.close_session(sid)
            wait_until(lambda: lc.state == "quarantined", 5, "the clearing refused")
            proc = env.launcher.for_session(sid)[0]
            self.assertEqual((proc.confirmed, env.broker.live, self.ownership(env, sid)["may_own"], lc.may_own), (True, {sid}, True, True))
            self.assertEqual(env.snap(sid)["error"]["code"], "not_stopped")
            again = self.restarted(env)  # a restart now still finds the record: quarantined, not trusted
            self.assertEqual(again.broker.sessions[sid].lc.state, "quarantined")
            failing[0] = False
            self.assertEqual(env.close_session(sid)["state"], "parked")  # a later try writes it
        self.assertEqual((lc.state, env.broker.live, self.ownership(env, sid)["may_own"]), ("gone", set(), False))
        later = self.restarted(env)
        later.broker.adopt_uncontained(None)
        self.assertEqual((later.broker.sessions[sid].lc.state, later.broker.live), ("gone", set()))

    def test_a_probe_record_that_cannot_be_removed_keeps_its_owner_until_it_can(self):
        env = self.env()
        real = pathlib.Path.unlink
        failing = [True]

        def unlink(path, missing_ok=False):
            if failing[0] and "probe-owners" in str(path):
                raise OSError(5, "input/output error")
            return real(path, missing_ok=missing_ok)
        with mock.patch.object(pathlib.Path, "unlink", unlink):
            env.broker.probe("test-acp", [sys.executable], ["x"])
            (record,) = (env.state / "acp" / "probe-owners").glob("*.json")
            self.assertEqual(len(env.broker.probe_owners), 1)  # contained, but the record is still there: the owner stays
            failing[0] = False
            env.broker.host.stop_scope = lambda name, wait=None: True
            (unit,) = env.broker.probe_owners
            env.broker.probe_retry(unit)
        self.assertEqual((env.broker.probe_owners, list(record.parent.glob("*.json"))), ({}, []))

    # --- LNX-C3-05: stderr ---------------------------------------------------------------------------------------------------

    def test_a_stderr_pump_of_a_stopped_epoch_cannot_touch_the_replacements_log(self):
        env = self.env(live_adapters=1)
        begun, go = self.latch(env, "stderr_begin", lambda lifecycle, epoch: epoch == 1)
        sid = env.create(ready=False)
        self.assertTrue(begun.wait(5))  # epoch 1's pump has not opened adapter.log yet
        env.wait_state(sid, "idle")
        lc = env.broker.sessions[sid].lc
        env.close_session(sid)
        wait_until(lambda: lc.state == "gone", 15, "epoch 1 gone (the bounded waits for its pump ran out)")
        env.prompt(sid, "again", "p1")
        second = wait_until(lambda: (lambda l: l[1] if len(l) > 1 else None)(env.launcher.for_session(sid)), 5, "epoch 2")
        second.err.put(b"epoch two line\n")
        log = env.state / "acp" / sid / "adapter.log"
        wait_until(lambda: log.exists() and log.read_bytes() == b"epoch two line\n", 5, "the replacement's log")
        go.set()  # the old pump wakes up
        time.sleep(0.3)
        self.assertEqual((log.read_bytes(), (env.state / "acp" / sid / "adapter.log.1").exists()), (b"epoch two line\n", False))


class Chaos:
    """One seeded run of random operations through the broker's public API and the fakes (docs/ACP.md 9.7): every operation is
    followed by the invariant check; the end drains everything and checks the totals."""
    LIMITS = {"live_adapters": 2, "term_grace": 0.05, "start_timeout": 30, "cancel_grace": 2, "idle_park": 300}
    SESSIONS = 4

    def __init__(self, test, seed, steps):
        self.test, self.seed, self.steps = test, seed, steps
        self.random = random.Random(seed)
        self.clock = FakeClock()
        self.numbers = itertools.count(1)
        self.started = 0  # launcher calls
        self.lock = threading.Lock()
        self.accepted = collections.defaultdict(set)  # session id -> {id_key of an accepted prompt or settings call}
        self.responses = collections.Counter()  # (broker id, session id, id_key) -> response events emitted
        self.before = collections.Counter()  # (session id, id_key) -> response events in the logs the broker was started over
        self.sessions, self.healed, self.shut, self.shut_starts = [], False, False, 0
        self.env = None
        self.armed, self.crash = False, None  # the next crash point takes a snapshot; the next restart starts from it

    # --- the world ---------------------------------------------------------------------------------------------------

    def boot(self, state=None, restarted=False, stuck=None):
        launcher = FakeLauncher()
        real = FakeLauncher.start

        def start(spec):
            with self.lock:
                self.started += 1
                rng = random.Random(self.seed * 1000 + self.started)
            proc = real(launcher, spec)
            if rng.random() < 0.1:
                proc.auto["initialize"] = lambda f: None  # never finishes starting
            if rng.random() < 0.4:
                proc.auto["session/set_config_option"] = lambda f: None  # settings left open
                proc.auto["session/set_mode"] = lambda f: None
            proc.ignore_term = rng.random() < 0.1
            proc.contained = self.healed or rng.random() >= 0.15  # some stops report survivors
            return proc
        launcher.start = start
        self.env = Env(self.test, state, launcher, self.clock, sweep_pending=restarted, **self.LIMITS)
        broker = self.env.broker
        broker.host.stop_scope = lambda unit, wait=None: self.healed
        for name in ("launch_begin", "launch_returned", "stop_start"):
            broker.hooks[name] = self.crash_point
        if restarted:  # as agentd.start_broker: always the verdict, also when it is None (the sweep could not say)
            broker.adopt_uncontained(stuck)

    def rpc(self, sid, frame):
        return self.env.api("POST", f"/v1/acp/sessions/{sid}/rpc", frame, f"client={CLIENT}")

    def with_ticks(self, call):
        """Run `call` on a thread while time moves (a close waits for the cancel grace of a fake clock)."""
        out = []
        thread = threading.Thread(target=lambda: out.append(call()), daemon=True)
        thread.start()
        end = time.monotonic() + 10
        while thread.is_alive() and time.monotonic() < end:
            time.sleep(0.02)
            self.clock.advance(1)
            self.env.broker.tick()
        thread.join(1)
        self.test.assertFalse(thread.is_alive(), "an operation did not return")
        return out[0]

    # --- operations --------------------------------------------------------------------------------------------------

    def op_create(self):
        if len(self.sessions) < self.SESSIONS:
            status, body = self.env.api("POST", "/v1/acp/sessions", {"harness": "test-acp"})
            if status == 201:
                self.sessions.append(body["id"])

    def op_prompt(self, sid):
        request_id = f"p{next(self.numbers)}"
        status, _ = self.rpc(sid, {"jsonrpc": "2.0", "id": request_id, "method": "session/prompt",
                                   "params": {"prompt": [{"type": "text", "text": "x"}]}})
        if status == 202:
            self.accepted[sid].add(id_key(request_id))

    def op_setting(self, sid):
        request_id = f"s{next(self.numbers)}"
        if self.random.random() < 0.5:
            frame = {"jsonrpc": "2.0", "id": request_id, "method": "session/set_mode", "params": {"modeId": "plan"}}
        else:
            frame = {"jsonrpc": "2.0", "id": request_id, "method": "session/set_config_option",
                     "params": {"configId": "model", "value": "b"}}
        if self.rpc(sid, frame)[0] == 202:
            self.accepted[sid].add(id_key(request_id))

    def op_cancel(self, sid):
        self.rpc(sid, {"jsonrpc": "2.0", "method": "session/cancel", "params": {}})

    def op_close(self, sid):
        self.with_ticks(lambda: self.env.api("POST", f"/v1/acp/sessions/{sid}/close", None, f"client={CLIENT}"))

    def op_delete(self, sid):
        status, _ = self.with_ticks(lambda: self.env.api("POST", f"/v1/acp/sessions/{sid}/delete", None, f"client={CLIENT}"))
        if status == 200:  # a delete is never a success before gone: every request of the session has had its one answer
            self.sessions.remove(sid)
            for key in self.accepted.pop(sid, ()):
                self.test.assertEqual(self.answered(sid, key), 1, f"seed {self.seed}: {key} of the deleted {sid} answered {self.answered(sid, key)} times")

    def op_exit(self):
        alive = [p for p in list(self.env.launcher.procs) if not p.exit_event.is_set()]
        if alive:
            self.random.choice(alive).finish(self.random.choice([0, 3, -9]))

    def op_answer(self):
        procs = [p for p in list(self.env.launcher.procs) if not p.exit_event.is_set()]
        if procs:
            proc = self.random.choice(procs)
            for frame in proc.prompts()[-1:] + proc.requests[-1:]:
                proc.reply(frame, {"stopReason": "end_turn"} if frame.get("method") == "session/prompt" else {})

    def op_ask(self):
        procs = [p for p in list(self.env.launcher.procs) if not p.exit_event.is_set() and p.acp_id]
        if procs:
            self.random.choice(procs).ask(next(self.numbers))

    def op_heal(self):
        self.healed = True
        for proc in list(self.env.launcher.procs):
            proc.contained = True
        self.op_tick()

    def op_tick(self):
        self.clock.advance(self.random.choice([1, 5, 31, 61, 301]))
        self.env.broker.tick()

    def op_shutdown(self):
        self.env.broker.shutdown()
        self.shut, self.shut_starts = True, self.started
        for sid, keys in self.accepted.items():  # answered by the drain itself, not by a later close
            for key in keys:
                self.test.assertEqual(self.answered(sid, key), 1, f"seed {self.seed}: {key} of {sid} not answered by shutdown")

    def take_snapshot(self):
        """What a crash at this very moment leaves: a copy of the state directory taken between two steps of the broker, and the
        scopes the copy still holds as survivors (what a start sweep would report)."""
        env = self.env
        root = pathlib.Path(tempfile.mkdtemp())
        self.test.addCleanup(shutil.rmtree, root, True)
        with env.broker.lock:
            shutil.copytree(env.state, root / "state", ignore=shutil.ignore_patterns(".*"))
            stuck = {}
            for proc in env.launcher.procs:
                if not proc.confirmed and not proc.contained:
                    stuck.setdefault(proc.spec.session, []).append(proc.spec.unit)
        return root, stuck

    def crash_point(self, lifecycle, info):
        """A hook between a persisted record and its effect (launch_begin, stop_start) or between an effect and its confirmation
        (launch_returned): when armed, the host 'dies' here: the next restart starts from this copy."""
        if self.armed and self.crash is None and lifecycle.broker is self.env.broker:
            self.armed = False
            self.crash = self.take_snapshot()

    def op_arm(self):
        self.armed = True

    def op_restart(self):
        old = self.env
        root, stuck = self.crash or self.take_snapshot()
        self.crash, self.armed = None, False
        old.broker.shutdown()  # its processes die with it (what it writes now goes to the old directory)
        self.before, durable, recorded = collections.Counter(), collections.defaultdict(set), set()
        for directory in (root / "state" / "acp").glob("[0-9a-f]*"):
            ownership = directory / acp_broker.OWNERSHIP
            if ownership.exists() and json.loads(ownership.read_text())["may_own"]:
                recorded.add(directory.name)
            for line in (directory / "log.jsonl").read_bytes().splitlines() if (directory / "log.jsonl").exists() else []:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("kind") == "response":
                    self.before[(directory.name, id_key(event["msg"]["id"]))] += 1
                elif event.get("kind") == "client" and "id" in event["msg"] and "method" in event["msg"]:
                    durable[directory.name].add(id_key(event["msg"]["id"]))
        # what was not durable at the crash was never accepted as far as the next host knows
        self.sessions = [sid for sid in self.sessions if (root / "state" / "acp" / sid).is_dir()]
        self.accepted = collections.defaultdict(set, {sid: self.accepted.get(sid, set()) & durable[sid] for sid in self.sessions})
        damaged = set()
        for sid in self.sessions:  # now and then the crash left a record that cannot be read: missing, torn or of another shape
            path = root / "state" / "acp" / sid / acp_broker.OWNERSHIP
            if path.exists() and self.random.random() < 0.25:
                damaged.add(sid)
                self.random.choice((lambda: path.unlink(), lambda: path.write_text("{torn"), lambda: path.write_text('{"v": 2}')))()
        verdict = None if self.random.random() < 0.3 else {sid: stuck.get(sid, []) for sid in self.sessions}  # sometimes the sweep cannot say
        self.shut = False
        self.boot(root / "state", restarted=True, stuck=verdict)  # the production path: sweep_pending, then adopt_uncontained(verdict)
        recorded |= damaged  # unknown is never read as "owns nothing"
        expected = recorded if verdict is None else {sid for sid, units in verdict.items() if units}
        for sid in expected & set(self.sessions):  # a record that says a scope may exist keeps its slot until the verdict confirms
            self.test.assertEqual(self.env.broker.sessions[sid].lc.state, "quarantined", f"seed {self.seed}: {sid} not quarantined after the sweep")

    def op_stale(self, sid):
        """Completions issued under an old epoch, of every kind, injected under the lock: none may change the current epoch."""
        broker, launcher = self.env.broker, self.env.launcher
        with broker.lock:
            s = broker.sessions.get(sid)
            if s is None or s.lc.epoch < 1:
                return
            lc, old = s.lc, s.lc.epoch - 1
            spec = acp_broker.Spec(sid, old, ["x"], str(broker.dir), lc.unit_for(old), {})
            before = (self.digest(s), copy.deepcopy(broker.probe_cache))
            kind = self.random.choice(("launch success", "launch failure", "handshake failure", "config answer", "config failure",
                                       "stop result", "retry result", "frame", "probe result", "launch no adapter", "stderr end"))
            stale = acp_broker.Adapter(FakeProc(launcher, spec), old)
            if kind == "launch success":
                proc = FakeLauncher.start(launcher, spec)
                proc.stale = True
                self.test.assertFalse(lc.launched(old, acp_broker.Adapter(proc, old), None))
            elif kind == "launch failure":
                self.test.assertFalse(lc.launched(old, None, ("adapter_start_failed", "x")))
            elif kind == "handshake failure":
                broker.handshake_failed(s, stale, "adapter_start_failed", "stale")
            elif kind == "config answer":
                answer = {"result": {"configOptions": [{"id": "model", "currentValue": "stale"}]}}
                self.test.assertIs(broker.config_applied(s, stale, "session/set_config_option", {}, "model", answer), lc.DROPPED)
            elif kind == "config failure":
                self.test.assertIs(broker.config_failed(s, stale, "model", "stale"), lc.DROPPED)
            elif kind in ("stop result", "retry result"):
                lc.stopped({"why": "retry" if kind == "retry result" else "park", "retry": kind == "retry result", "worker": True},
                           self.random.random() < 0.5)
            elif kind == "frame":
                self.test.assertIs(lc.completion(stale, lambda: self.test.fail("a stale frame ran"), starting=False), lc.DROPPED)
            elif kind == "launch no adapter":
                self.test.assertFalse(lc.launched(old, None, None))
            elif kind == "stderr end":
                self.test.assertIs(lc.effect(stale, lambda: self.test.fail("a stale stderr effect ran")), lc.DROPPED)
            else:
                broker.probe_finished("test-acp", -1, ["x"], {"name": "stale"}, "agentd-acp-probe-000000000000.scope", None, True)
            self.test.assertEqual((self.digest(s), broker.probe_cache), before, f"seed {self.seed}: a stale {kind} changed the current epoch")

    @staticmethod
    def digest(s):
        """Everything a completion of the current epoch could change, as one comparable value."""
        lc = s.lc
        record = s.dir / acp_broker.OWNERSHIP
        return (lc.state, lc.epoch, id(lc.adapter), id(lc.handle), lc.launch, lc.reserved, lc.may_own, lc.marker, tuple(lc.units),
                lc.unknown, lc.clearing, id(lc.operation), lc.suspect, lc.tries, s.state, s.head, s.epoch, tuple(sorted(lc.requests)),
                record.read_bytes() if record.exists() else None,  # the ownership record: a stale holder writes none
                tuple(sorted(path.name for path in (s.dir.parent / "probe-owners").glob("*.json"))),
                json.dumps([s.config_options, s.modes, s.config_values, s.error, s.turn, s.acp, s.unrestored], sort_keys=True, default=str))

    def step(self):
        roll = self.random.random()
        sid = self.random.choice(self.sessions) if self.sessions else None
        if sid is None or roll < 0.10:
            return self.op_create()
        for limit, operation in ((0.30, lambda: self.op_prompt(sid)), (0.40, lambda: self.op_setting(sid)),
                                 (0.45, lambda: self.op_cancel(sid)), (0.52, lambda: self.op_close(sid)),
                                 (0.57, lambda: self.op_delete(sid)), (0.64, self.op_exit), (0.77, self.op_answer),
                                 (0.82, self.op_ask), (0.86, self.op_heal), (0.91, lambda: self.op_stale(sid)),
                                 (0.94, self.op_tick), (0.96, self.op_restart), (0.97, self.op_shutdown), (0.99, self.op_arm)):
            if roll < limit:
                return operation()
        return self.op_tick()

    # --- the invariants ----------------------------------------------------------------------------------------------

    def answered(self, sid, key):
        return self.before[(sid, key)] + self.responses[(id(self.env.broker), sid, key)]

    def check(self, final=False):
        test, env = self.test, self.env
        broker, procs = env.broker, list(env.launcher.procs)
        with broker.lock:
            where = f"seed {self.seed}"
            # quarantined slots (a record that cannot be believed holds one each) may exceed the limit; nothing else may, and while
            # they do nothing new is admitted (Broker.schedule counts them)
            reserved = {sid for sid, s in broker.sessions.items() if s.lc.reserved and s.lc.state != "quarantined"}
            test.assertLessEqual(len(reserved), self.LIMITS["live_adapters"], where)  # never more adapters than slots
            unconfirmed = [p for p in procs if not p.confirmed and not getattr(p, "stale", False)]
            test.assertLessEqual(len(unconfirmed), self.LIMITS["live_adapters"], f"{where}: scopes beyond the slots")
            for sid, s in broker.sessions.items():
                lc = s.lc
                if lc.state == "gone":  # the slot is released exactly when the lifecycle is gone, and nothing is in flight
                    test.assertEqual((lc.reserved, lc.adapter, lc.launch, lc.operation, lc.handle, lc.may_own),
                                     (False, None, None, None, None, False), where)  # and the record says nothing may be owned
                    ownership = acp_broker.read_ownership(s.dir / acp_broker.OWNERSHIP)
                    test.assertTrue(ownership is not None and ownership["may_own"] is False, f"{where}: gone but the record is not a clean v1 'owns nothing'")
                else:
                    test.assertTrue(lc.reserved, f"{where}: {lc.state} without its slot")
                    test.assertTrue(lc.may_own, f"{where}: {lc.state} without its ownership record")
                    ownership = acp_broker.read_ownership(s.dir / acp_broker.OWNERSHIP)
                    test.assertTrue((ownership is None and lc.unknown) or (ownership is not None and ownership["may_own"] is True), f"{where}: not on disk")
                mine = [p for p in unconfirmed if p.spec.session == sid]
                test.assertLessEqual(len(mine), 1, f"{where}: two scopes for one slot")
                for proc in mine:  # owned: a lifecycle that is not gone holds it (or is waiting for the launch that made it)
                    test.assertNotEqual(lc.state, "gone", f"{where}: an unowned adapter process")
                    test.assertTrue(lc.adapter is not None and lc.adapter.proc is proc or lc.launch is not None, f"{where}: not held")
                    test.assertEqual(lc.marker, proc.spec.unit, f"{where}: the recorded scope is not the launched one")
                if lc.state in ("gone", "quarantined") and s.state in ("parked", "failed") and not lc.deleting:
                    # a boundary of the lifecycle: nothing is open, every accepted request has its one answer, the turn is gone
                    test.assertIsNone(s.turn, f"{where}: {s.state}/{lc.state} keeps a turn")
                    for key in self.accepted.get(sid, ()):
                        test.assertEqual(self.answered(sid, key), 1, f"{where}: {key} of {sid} unanswered at {s.state}/{lc.state}")
            for proc in unconfirmed:
                test.assertIn(proc.spec.session, broker.sessions, f"{where}: a process of a deleted session")
            if self.shut:
                test.assertEqual(self.started, self.shut_starts, f"{where}: a launch after shutdown")
            for (owner, sid, key), count in list(self.responses.items()):
                if owner == id(broker):
                    test.assertLessEqual(count + self.before[(sid, key)], 1, f"{where}: {key} answered twice")
            if final:
                for sid, keys in self.accepted.items():
                    for key in keys:
                        test.assertEqual(self.answered(sid, key), 1, f"{where}: {key} of {sid} answered {self.answered(sid, key)} times")
        wait_until(lambda: all(p.confirmed for p in procs) if final else True, 5, "every adapter process stopped")
        if final:
            test.assertEqual(broker.live, set(), where)

    def drain(self):
        """Everything ends: time passes, stops are confirmed, every session is closed."""
        self.healed = True
        for proc in list(self.env.launcher.procs):
            proc.contained = True
        for _ in range(8):
            self.clock.advance(400)
            self.env.broker.tick()
            for sid in list(self.sessions):
                self.with_ticks(lambda sid=sid: self.env.api("POST", f"/v1/acp/sessions/{sid}/close", None, f"client={CLIENT}"))
            if all(s.lc.state == "gone" for s in self.env.broker.sessions.values()):
                break
            time.sleep(0.05)
        self.env.broker.shutdown()

    def run(self):
        real = acp_broker.Broker.emit
        chaos = self

        def emit(broker, s, kind, **fields):
            event = real(broker, s, kind, **fields)
            if kind == "response":
                with chaos.lock:
                    chaos.responses[(id(broker), s.id, id_key(fields["msg"]["id"]))] += 1
            return event
        with mock.patch.object(acp_broker.Broker, "emit", emit):
            self.boot()
            for _ in range(self.steps):
                self.step()
                time.sleep(0.005)
                self.check()
            self.drain()
            self.check(final=True)


class LifecycleRandomTest(unittest.TestCase):
    """docs/ACP.md 9.7, the invariants under random interleavings: a fixed list of seeds, each a sequence of operations through the
    broker's API (create, prompt, settings, cancel, close, delete, adapter exit, a stop that fails and later succeeds, a restart over
    a copy of the state, shutdown), the check after every step and the totals at the end."""
    SEEDS = tuple(range(1, 25))

    def test_the_invariants_hold_for_every_seed(self):
        started = time.monotonic()
        for seed in self.SEEDS:
            with self.subTest(seed=seed):
                Chaos(self, seed, steps=40).run()
        self.assertLess(time.monotonic() - started, 60)


PIPE_ADAPTER = r'''
import json, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)  # only SIGKILL ends it
def send(frame):
    sys.stdout.write(json.dumps(frame) + "\n")
    sys.stdout.flush()
for line in sys.stdin:
    frame = json.loads(line)
    if frame.get("method") == "initialize":
        send({"jsonrpc": "2.0", "id": frame["id"], "result": {"protocolVersion": 1, "agentCapabilities": {}, "authMethods": []}})
    elif frame.get("method") == "session/new":
        send({"jsonrpc": "2.0", "id": frame["id"], "result": {"sessionId": "real-1"}})
        break
time.sleep(600)  # stdin is not read any more: a big prompt fills the pipe and the broker's writer blocks in it
'''


class PipeHost(Host):
    """What systemd does for a scope, done to a process group: the broker's own ScopeAdapter runs over it with real pipes."""
    subprocess = __import__("subprocess")

    def __init__(self, home):
        Host.__init__(self, home)
        self.groups = {}

    def systemctl(self, *args, timeout=30):
        if args[:1] == ("kill",):
            self.signal(args[-1], getattr(__import__("signal"), args[1].split("=")[1]))

    def signal(self, unit, number):
        process = self.groups.get(unit)
        if process is not None and process.poll() is None:
            try:
                os.killpg(process.pid, number)
            except ProcessLookupError:
                pass

    def stop_scope(self, unit, wait=None):
        self.signal(unit, __import__("signal").SIGKILL)
        process = self.groups.get(unit)
        if process is not None:
            process.wait(5)
        return True


class PipeLauncher(FakeLauncher):
    def __init__(self, host):
        FakeLauncher.__init__(self)
        self.host, self.processes = host, []

    def start(self, spec):
        process = self.host.subprocess.Popen([sys.executable, "-c", PIPE_ADAPTER], stdin=self.host.subprocess.PIPE,
                                             stdout=self.host.subprocess.PIPE, stderr=self.host.subprocess.PIPE,
                                             start_new_session=True, bufsize=64 * 1024, cwd=spec.cwd)
        self.host.groups[spec.unit] = process
        self.processes.append(process)
        return acp_broker.ScopeAdapter(process, spec.unit, self.host)

    def kill_all(self):
        for process in self.processes:
            if process.poll() is None:
                process.kill()
            process.wait(5)


class RealPipeTest(unittest.TestCase):
    """Review S2-01: an adapter that stopped reading its stdin, over real pipes and the broker's own ScopeAdapter."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.launcher = PipeLauncher(PipeHost(self.tmp.name))
        self.addCleanup(self.launcher.kill_all)
        self.env = Env(self, launcher=self.launcher, cancel_grace=1, term_grace=0.3)

    def stuck_turn(self):
        sid = self.env.create()
        self.env.prompt(sid, "x" * 1_500_000, "big")  # more than the pipe and the buffer hold: the writer thread blocks in it
        self.env.wait_state(sid, "running")
        time.sleep(0.3)
        process = self.launcher.processes[-1]
        self.assertIsNone(process.poll())
        return sid, process

    def test_a_forced_cancel_signals_the_scope_although_the_writer_is_blocked_on_a_full_pipe(self):
        sid, process = self.stuck_turn()
        self.env.cancel(sid)
        self.env.clock.advance(2)
        self.env.broker.tick()
        self.assertEqual(self.env.snap(sid)["state"], "parked")
        wait_until(lambda: process.poll() is not None, 5, "the adapter to die: TERM first, KILL after the grace")
        self.assertEqual(process.returncode, -9)
        wait_until(lambda: self.env.broker.live == set(), 5, "the slot")

    def test_delete_while_the_adapter_does_not_read_is_prompt(self):
        sid, process = self.stuck_turn()
        started = time.monotonic()
        self.env.ok("POST", f"/v1/acp/sessions/{sid}/delete", query=f"client={CLIENT}")
        self.assertLess(time.monotonic() - started, 5)
        wait_until(lambda: process.poll() is not None, 5, "the adapter to die")
        self.assertFalse((self.env.state / "acp" / sid).exists())

    def test_shutdown_stops_it_too(self):
        sid, process = self.stuck_turn()
        started = time.monotonic()
        self.env.broker.shutdown()
        self.assertLess(time.monotonic() - started, 10)
        self.assertIsNotNone(process.poll())


class LauncherTest(unittest.TestCase):
    """The real launcher builds the command line of docs/ACP.md section 9.4 (checked with a recording Popen)."""

    def test_the_adapter_starts_in_its_own_scope_as_the_job_user_with_no_new_privs(self):
        recorded = {}

        def popen(argv, **kwargs):
            recorded.update(argv=argv, kwargs=kwargs)
            return mock.Mock(pid=1)

        class Fake:
            USER = "agent"
            subprocess = mock.Mock(PIPE=-1, Popen=staticmethod(popen), TimeoutExpired=TimeoutError)

            @staticmethod
            def user_ids():
                return 1234, 5678, "/home/agent"

            @staticmethod
            def drop_privileges(uid, gid):
                return ["setpriv", f"--reuid={uid}", f"--regid={gid}", "--init-groups", "--no-new-privs"]

        spec = acp_broker.Spec("0123456789abcdef", 2, ["/home/agent/.local/bin/omp", "acp"], "/var/lib/agentd/acp/x/work",
                               "agentd-acp-0123456789abcdef-2.scope", {"PATH": "/home/agent/.local/bin:/usr/bin", "PHONEAGENT_SESSION": "s"})
        acp_broker.ScopeLauncher(Fake).start(spec)
        self.assertEqual(recorded["argv"], ["systemd-run", "--scope", "--quiet", "--collect", "--unit=agentd-acp-0123456789abcdef-2.scope",
                                            "--property=TimeoutStopSec=10", "--", "setpriv", "--reuid=1234", "--regid=5678", "--init-groups",
                                            "--no-new-privs", "env", "PATH=/home/agent/.local/bin:/usr/bin", "PHONEAGENT_SESSION=s",
                                            "/home/agent/.local/bin/omp", "acp"])
        kwargs = recorded["kwargs"]
        self.assertEqual((kwargs["stdin"], kwargs["stdout"], kwargs["stderr"]), (-1, -1, -1))  # three separate pipes
        self.assertEqual(kwargs["cwd"], "/var/lib/agentd/acp/x/work")
        self.assertTrue(kwargs["start_new_session"])
        self.assertEqual(kwargs["env"]["PATH"], "/usr/bin:/bin")  # never the job user's PATH for the root-run systemd-run
        self.assertEqual(kwargs["env"]["HOME"], "/home/agent")


class EnrollmentTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(self.tmp.name)
        (root / "config").mkdir()
        self.config, self.runtime = root / "config", root / "runtime"
        self.now = 1_800_000_000.0
        self.slept = []
        self.book = enrollment.Enrollment(self.config, self.runtime, clock=lambda: self.now, sleep=self.slept.append)

    def submit(self, code, name="Pixel"):
        try:
            return self.book.submit({"code": code, "name": name})
        except enrollment.EnrollError as error:
            return error

    def wrong(self, code):
        return "A" * 12 if code != "A" * 12 else "B" * 12

    def test_the_code_alphabet_has_no_lookalikes_and_12_characters(self):
        self.assertEqual(len(enrollment.ALPHABET), 31)
        for char in "01OIL":
            self.assertNotIn(char, enrollment.ALPHABET)
        for _ in range(50):
            code = enrollment.new_code()
            self.assertRegex(code, r"^[A-HJKMNP-Z2-9]{12}$")
        self.assertEqual(len({enrollment.new_code() for _ in range(50)}), 50)

    def test_the_offer_file_holds_only_the_hash_with_mode_0600_and_no_stray_temp_files(self):
        code, expires = self.book.create_offer()
        path = self.runtime / "enroll.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        data = json.loads(path.read_text())
        self.assertEqual(data, {"sha256": hashlib.sha256(code.encode()).hexdigest(), "expires": self.now + 300, "attempts": 0})
        self.assertEqual(expires, self.now + 300)
        self.assertNotIn(code, path.read_text())
        self.assertEqual(os.listdir(self.runtime), ["enroll.json"])
        self.assertEqual(stat.S_IMODE(self.runtime.stat().st_mode), 0o700)

    def test_the_right_code_issues_a_token_once_and_stores_only_its_hash(self):
        code, _ = self.book.create_offer()
        issued = self.book.submit({"code": code, "name": "  Pixel 9  "})
        self.assertRegex(issued["token"], r"^[0-9a-f]{32}$")
        self.assertRegex(issued["id"], r"^[0-9a-f]{16}$")
        record = self.config / "tokens.d" / issued["id"]
        data = json.loads(record.read_text())
        self.assertEqual(data["sha256"], hashlib.sha256(issued["token"].encode()).hexdigest())
        self.assertEqual((data["name"], data["created"]), ("Pixel 9", self.now))
        self.assertNotIn(issued["token"], record.read_text())
        self.assertEqual(stat.S_IMODE(record.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.config / "tokens.d").stat().st_mode), 0o700)
        self.assertEqual(os.listdir(self.config / "tokens.d"), [issued["id"]])
        self.assertFalse((self.runtime / "enroll.json").exists())  # one use
        self.assertEqual(self.submit(code).code, "no_offer")
        self.assertEqual(self.slept, [enrollment.WRONG_CODE_SECONDS])  # only the refusal waited

    def test_the_code_is_normalized(self):
        code, _ = self.book.create_offer()
        spaced = f"{code[:4].lower()}-{code[4:8]} {code[8:]}"
        self.assertIn("token", self.book.submit({"code": spaced, "name": "x"}))

    def test_a_wrong_code_is_401_waits_a_second_and_five_void_the_offer(self):
        code, _ = self.book.create_offer()
        for attempt in range(1, 5):
            error = self.submit(self.wrong(code))
            self.assertEqual((error.status, error.code), (401, "bad_code"))
            self.assertEqual(json.loads((self.runtime / "enroll.json").read_text())["attempts"], attempt)
        self.assertEqual(self.slept, [enrollment.WRONG_CODE_SECONDS] * 4)
        error = self.submit(self.wrong(code))
        self.assertEqual((error.status, error.code), (401, "bad_code"))
        self.assertFalse((self.runtime / "enroll.json").exists())
        error = self.submit(code)  # even the right one
        self.assertEqual((error.status, error.code), (404, "no_offer"))
        self.assertEqual(self.slept, [enrollment.WRONG_CODE_SECONDS] * 6)
        self.assertFalse((self.config / "tokens.d").exists() and os.listdir(self.config / "tokens.d"))

    def test_the_offer_expires_after_five_minutes(self):
        code, _ = self.book.create_offer()
        self.now += 299
        self.assertAlmostEqual(self.book.offer_open(), 1, delta=0.01)
        self.now += 2
        self.assertIsNone(self.book.offer_open())
        error = self.submit(code)
        self.assertEqual((error.status, error.code), (404, "no_offer"))
        self.assertFalse((self.runtime / "enroll.json").exists())

    def test_a_new_offer_replaces_the_old_one(self):
        old, _ = self.book.create_offer()
        new, _ = self.book.create_offer()
        self.assertEqual(self.submit(old).code, "bad_code")
        self.assertIn("token", self.book.submit({"code": new, "name": "x"}))

    def test_bad_bodies_are_400_and_cost_no_attempt(self):
        code, _ = self.book.create_offer()
        for body in (None, [], "x", {}, {"code": code}, {"name": "x"}, {"code": 1, "name": "x"}, {"code": code, "name": 1},
                     {"code": code[:-1], "name": "x"}, {"code": code + "A", "name": "x"}, {"code": code, "name": "n" * 65},
                     {"code": code, "name": "bad\x00name"}, {"code": code, "name": "line\nbreak"}):
            with self.assertRaises(enrollment.EnrollError) as caught:
                self.book.submit(body)
            self.assertEqual((caught.exception.status, caught.exception.code), (400, "bad_request"), body)
        self.assertEqual(json.loads((self.runtime / "enroll.json").read_text())["attempts"], 0)
        self.assertEqual(self.slept, [])

    def test_an_empty_name_is_stored_as_unnamed(self):
        code, _ = self.book.create_offer()
        issued = self.book.submit({"code": code, "name": "  "})
        self.assertEqual(dict(self.book.listing())[issued["id"]], "unnamed")

    def test_the_code_and_the_token_are_compared_in_constant_time(self):
        code, _ = self.book.create_offer()
        with mock.patch.object(enrollment.hmac, "compare_digest", wraps=enrollment.hmac.compare_digest) as compare:
            issued = self.book.submit({"code": code, "name": "x"})
        self.assertEqual(compare.call_count, 1)
        self.assertEqual(compare.call_args[0], (hashlib.sha256(code.encode()).hexdigest(), hashlib.sha256(code.encode()).hexdigest()))
        second = self.book.create_offer()
        self.book.submit({"code": second[0], "name": "y"})
        with mock.patch.object(enrollment.hmac, "compare_digest", wraps=enrollment.hmac.compare_digest) as compare:
            self.assertTrue(self.book.accepts(issued["token"]))
            self.assertEqual(compare.call_count, 2)  # every enrolled record is compared, a match does not stop the loop
            compare.reset_mock()
            self.assertFalse(self.book.accepts("nope"))
            self.assertEqual(compare.call_count, 2)
        # only a hash of the given token is compared: a token that is not a hash cannot match a stored hash by its own value
        stored = json.loads((self.config / "tokens.d" / issued["id"]).read_text())["sha256"]
        self.assertFalse(self.book.accepts(stored))

    def test_list_revoke_and_revoke_all(self):
        tokens = []
        for name in ("one", "two", "three"):
            code, _ = self.book.create_offer()
            tokens.append((name, self.book.submit({"code": code, "name": name})))
        self.assertEqual(self.book.count(), 3)
        self.assertEqual(sorted(name for _, name in self.book.listing()), ["one", "three", "two"])
        self.assertTrue(self.book.revoke(tokens[0][1]["id"]))
        self.assertFalse(self.book.revoke(tokens[0][1]["id"]))
        self.assertFalse(self.book.revoke("../../etc/passwd"))
        self.assertFalse(self.book.revoke("zz"))
        self.assertFalse(self.book.accepts(tokens[0][1]["token"]))
        self.assertTrue(self.book.accepts(tokens[1][1]["token"]))
        self.assertEqual(self.book.revoke_all(), 2)
        self.assertEqual(self.book.count(), 0)
        self.assertFalse(self.book.accepts(tokens[1][1]["token"]))

    def test_planted_files_are_not_trusted(self):
        code, _ = self.book.create_offer()
        path = self.runtime / "enroll.json"
        os.chmod(path, 0o644)  # loose permissions
        self.assertEqual(self.submit(code).code, "no_offer")
        self.assertFalse(path.exists())
        # a symlink in place of the offer
        planted = self.runtime / "planted"
        planted.write_text(json.dumps({"sha256": hashlib.sha256(b"ABCDEFGHJKMN").hexdigest(), "expires": self.now + 100, "attempts": 0}))
        os.chmod(planted, 0o600)
        os.symlink(planted, path)
        self.assertEqual(self.submit("ABCDEFGHJKMN").code, "no_offer")
        # the same for token records: a loose or linked record is not a token
        code, _ = self.book.create_offer()
        issued = self.book.submit({"code": code, "name": "x"})
        record = self.config / "tokens.d" / issued["id"]
        os.chmod(record, 0o644)
        self.assertFalse(self.book.accepts(issued["token"]))
        os.chmod(record, 0o600)
        self.assertTrue(self.book.accepts(issued["token"]))
        data = record.read_bytes()
        record.unlink()
        elsewhere = self.config / "elsewhere"
        elsewhere.write_bytes(data)
        os.chmod(elsewhere, 0o600)
        os.symlink(elsewhere, record)
        self.assertFalse(self.book.accepts(issued["token"]))
        (self.config / "tokens.d" / "not-an-id").write_bytes(data)
        os.chmod(self.config / "tokens.d" / "not-an-id", 0o600)
        self.assertFalse(self.book.accepts(issued["token"]))

    def test_garbage_in_the_offer_or_a_record_is_ignored_not_fatal(self):
        self.runtime.mkdir()
        offer = self.runtime / "enroll.json"
        for content in ("", "{", "[]", '{"sha256": 5}', '{"sha256": "' + "a" * 64 + '", "expires": "soon", "attempts": 0}',
                        '{"sha256": "' + "a" * 64 + '", "expires": 1e99, "attempts": true}'):
            offer.write_text(content)
            os.chmod(offer, 0o600)
            self.assertEqual(self.submit("ABCDEFGHJKMN").code, "no_offer", content)
            self.assertFalse(offer.exists())
        (self.config / "tokens.d").mkdir()
        record = self.config / "tokens.d" / ("a" * 16)
        record.write_text("{not json")
        os.chmod(record, 0o600)
        self.assertEqual(self.book.count(), 0)
        self.assertFalse(self.book.accepts("x"))

    def test_a_failed_write_leaves_no_partial_file(self):
        with mock.patch.object(enrollment.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.book.create_offer()
        self.assertEqual(os.listdir(self.runtime), [])
        code, _ = self.book.create_offer()
        with mock.patch.object(enrollment.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.book.submit({"code": code, "name": "x"})
        self.assertEqual(os.listdir(self.config / "tokens.d"), [])  # nothing half-written
        self.assertTrue((self.runtime / "enroll.json").exists())  # the offer was not consumed

    def test_parallel_wrong_guesses_are_counted_exactly(self):
        code, _ = self.book.create_offer()
        results = []
        threads = [threading.Thread(target=lambda: results.append(self.submit(self.wrong(code)).status)) for _ in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertEqual(sorted(results), [401] * 5 + [404] * 15)

    def replace_while_submitting(self, earlier_wrong):
        """agentd-enroll, another process, replaces the offer while a submission holds its copy of the old one (review S1-05)."""
        import re
        import subprocess
        self.now = time.time()  # the CLI process runs on the real clock
        old, _ = self.book.create_offer()
        for _ in range(earlier_wrong):
            self.assertEqual(self.submit(self.wrong(old)).code, "bad_code")
        reading, release, result = threading.Event(), threading.Event(), []
        real = enrollment.read_private

        def paused(path):
            data = real(path)
            if threading.current_thread().name == "submitter":
                reading.set()
                release.wait(10)
            return data
        env = dict(os.environ, AGENTD_CONFIG=str(self.config), AGENTD_RUNTIME=str(self.runtime), AGENTD_TEST_MODE="1")
        with mock.patch.object(enrollment, "read_private", paused):
            thread = threading.Thread(target=lambda: result.append(self.submit(self.wrong(old))), name="submitter")
            thread.start()
            self.assertTrue(reading.wait(5))  # the submission has read the old offer and holds the lock
            cli = subprocess.Popen([sys.executable, str(HERE / "agentd-enroll")], env=env, stdout=subprocess.PIPE, text=True)
            time.sleep(0.5)
            self.assertIsNone(cli.poll(), "the CLI replaced the offer under a submission that had already read it")
            release.set()
            thread.join(10)
            out, _ = cli.communicate(timeout=20)
        self.assertEqual(result[0].code, "bad_code")
        new = re.search(r"Enrollment code: ([A-HJKMNP-Z2-9]{12})", out).group(1)
        self.assertEqual(self.submit(old).code, "bad_code")  # the old code did not come back to life ...
        self.assertIn("token", self.book.submit({"code": new, "name": "x"}))  # ... and the new one was not removed or overwritten

    def test_a_stale_submission_cannot_overwrite_a_newer_offer_from_another_process(self):
        self.replace_while_submitting(earlier_wrong=0)

    def test_the_fifth_wrong_code_of_a_stale_submission_cannot_remove_a_newer_offer(self):
        self.replace_while_submitting(earlier_wrong=4)


class AgentdAuthTest(unittest.TestCase):
    """agentd's own request handling: the root token or an enrolled token, enrollment without a token, ACP routes."""

    @classmethod
    def setUpClass(cls):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("agentd_under_test", str(HERE / "agentd.py"))
        cls.agentd = importlib.util.module_from_spec(importlib.util.spec_from_loader("agentd_under_test", loader))
        loader.exec_module(cls.agentd)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(self.tmp.name)
        (root / "config").mkdir()
        (root / "config" / "token").write_text("0123456789abcdef0123456789abcdef\n")
        self.root = root
        for patch in (mock.patch.object(self.agentd, "CONFIG", root / "config"), mock.patch.object(self.agentd, "RUNTIME", root / "runtime"),
                      mock.patch.object(self.agentd, "BROKER", None)):
            patch.start()
            self.addCleanup(patch.stop)
        self.port = self.serve()

    def serve(self):
        class Quiet(self.agentd.http.server.ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                pass

        server = Quiet(("127.0.0.1", 0), self.agentd.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_port

    def call(self, method, path, body=None, token=None):
        import http.client
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request(method, path, None if body is None else json.dumps(body), headers)
        reply = connection.getresponse()
        data = reply.read()
        connection.close()
        try:
            return reply.status, json.loads(data)
        except ValueError:
            return reply.status, data

    def test_root_token_enrolled_token_and_nothing(self):
        root_token = "0123456789abcdef0123456789abcdef"
        book = self.agentd.enrollments()
        book.sleep = lambda s: None
        code, _ = book.create_offer()
        status, issued = self.call("POST", "/v1/enroll", {"code": code, "name": "Pixel"})
        self.assertEqual(status, 200)
        for token, expected in ((root_token, 200), (issued["token"], 200), (issued["token"] + "x", 401), ("", 401), (None, 401)):
            self.assertEqual(self.call("GET", "/v1/settings", token=token)[0], expected, token)
        book.revoke(issued["id"])
        self.assertEqual(self.call("GET", "/v1/settings", token=issued["token"])[0], 401)

    def test_without_a_valid_root_token_file_every_route_but_enroll_is_503(self):
        (self.root / "config" / "token").write_text("\n")
        book = self.agentd.enrollments()
        book.sleep = lambda s: None
        self.assertEqual(self.call("GET", "/v1/settings", token="anything")[0], 503)
        self.assertEqual(self.call("GET", "/v1/settings")[0], 503)
        self.assertEqual(self.call("POST", "/v1/enroll", {"code": "A" * 12, "name": "x"})[0], 404)  # no offer; not 503

    def test_acp_routes_are_503_acp_disabled_without_a_broker_and_need_the_token(self):
        self.assertEqual(self.call("GET", "/v1/acp/harnesses")[0], 401)
        status, body = self.call("GET", "/v1/acp/harnesses", token="0123456789abcdef0123456789abcdef")
        self.assertEqual((status, body["code"]), (503, "acp_disabled"))
        self.assertEqual(self.call("POST", "/v1/acp/sessions", {}, token="0123456789abcdef0123456789abcdef")[1]["code"], "acp_disabled")

    def raw_request(self, head):
        """Send bytes and leave the connection open; the status line the server answers with, or None if it waits for more."""
        import socket
        with socket.create_connection(("127.0.0.1", self.port), timeout=3) as sock:
            sock.sendall(head)
            try:
                return sock.recv(200).split(b"\r\n")[0]
            except socket.timeout:
                return None

    def test_a_negative_or_unclear_content_length_is_refused_at_once_without_reading_a_body(self):
        """Review S1-01: Content-Length: -1 made the enrollment route read until the client closed the connection."""
        for value in (b"-1", b"-0", b"+5", b"1_0", b"abc", b"1, 2", b" -7"):
            with self.subTest(value=value):
                line = self.raw_request(b"POST /v1/enroll HTTP/1.0\r\nContent-Length: " + value + b"\r\n\r\n")
                self.assertIsNotNone(line, "the server went on reading the body")
                self.assertEqual(line.split()[1], b"400")
        two = self.raw_request(b"POST /v1/enroll HTTP/1.0\r\nContent-Length: 5\r\nContent-Length: 5\r\n\r\n")
        self.assertEqual(two.split()[1], b"400")
        token = b"Authorization: Bearer 0123456789abcdef0123456789abcdef\r\n"  # the job route reads a body too
        self.assertEqual(self.raw_request(b"POST /v1/jobs HTTP/1.0\r\n" + token + b"Content-Length: -1\r\n\r\n").split()[1], b"400")

    def test_the_acp_host_exposes_agentds_lan_guard_rule(self):
        host = self.agentd.AcpHost()
        with mock.patch.object(self.agentd, "settings", return_value={"block_lan": True}):
            with mock.patch.dict(self.agentd.guard, {"state": "unknown", "error": "not applied yet"}):
                self.assertIn("not active", host.guard_blocks())
            with mock.patch.dict(self.agentd.guard, {"state": "on", "error": None}):
                self.assertIsNone(host.guard_blocks())
        with mock.patch.object(self.agentd, "settings", return_value={"block_lan": False}):
            with mock.patch.dict(self.agentd.guard, {"state": "unknown"}):
                self.assertIsNone(host.guard_blocks())

    def test_acp_sessions_are_refused_over_http_while_the_guard_is_not_active_but_reads_work(self):
        (self.root / "config" / "settings.json").write_text('{"block_lan": true}')
        broker = acp_broker.Broker(self.root / "state", self.agentd.AcpHost(), acp_broker.Limits(), test_mode=True,
                                   test_cmd=shlex_quote(sys.executable))
        broker.start(ticker=False)
        self.addCleanup(broker.shutdown)
        token = "0123456789abcdef0123456789abcdef"
        with mock.patch.object(self.agentd, "BROKER", broker):
            status, body = self.call("POST", "/v1/acp/sessions", {"harness": "test-acp"}, token=token)
            self.assertEqual((status, body["code"]), (503, "guard_not_active"))
            self.assertEqual(self.call("GET", "/v1/acp/sessions", token=token)[0], 200)

    def test_enroll_answers_413_over_4_kib_and_400_for_non_json(self):
        import http.client
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request("POST", "/v1/enroll", b"{" * 5000)
        self.assertEqual(connection.getresponse().status, 413)
        connection.close()
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request("POST", "/v1/enroll", b"{not")
        self.assertEqual(connection.getresponse().status, 400)
        connection.close()

    def test_enroll_is_the_only_route_without_a_token_and_get_is_not_one(self):
        for method, path in (("GET", "/v1/enroll"), ("GET", "/v1/health"), ("POST", "/v1/jobs"), ("POST", "/v1/settings"),
                             ("GET", "/v1/acp/sessions"), ("POST", "/v1/acp/sessions/0123456789abcdef/rpc")):
            self.assertEqual(self.call(method, path)[0], 401, (method, path))

    def test_a_token_in_the_log_never_appears_for_a_failed_enroll(self):
        with mock.patch.object(self.agentd, "log") as log:
            book = self.agentd.enrollments()
            book.sleep = lambda s: None
            code, _ = book.create_offer()
            status, issued = self.call("POST", "/v1/enroll", {"code": code, "name": "x"})
        self.assertEqual(status, 200)
        self.assertNotIn(issued["token"], " ".join(str(c) for c in log.call_args_list))

    def test_start_broker_hands_the_stuck_scopes_to_the_broker(self):
        stuck = {"0123456789abcdef": ["agentd-acp-0123456789abcdef-1.scope"]}
        with mock.patch.object(self.agentd.acp_broker, "Broker") as broker, \
                mock.patch.object(self.agentd, "STATE", self.root / "state"), mock.patch.object(self.agentd, "BROKER", None):
            self.agentd.start_broker(stuck)
        broker.return_value.start.assert_called_once_with()
        broker.return_value.adopt_uncontained.assert_called_once_with(stuck)

    def test_leftover_acp_scopes_are_stopped_at_start_and_unconfirmed_ones_reported(self):
        class Listing:
            returncode = 0
            stdout = ("agentd-acp-00000000000000aa-3.scope loaded active running x\n"
                      "agentd-acp-00000000000000bb-1.scope loaded deactivating running x\n"
                      "agentd-acp-probe-0123456789ab.scope loaded active running x\n")

        calls, stopped = [], []

        def systemctl(*args, **kwargs):
            calls.append(args)
            return Listing

        def stop_scope(unit, wait=None):
            stopped.append(unit)
            return "00000000000000bb" not in unit
        with mock.patch.object(self.agentd, "systemctl", systemctl), mock.patch.object(self.agentd, "stop_scope", stop_scope):
            stuck = self.agentd.stop_leftover_scopes()
        self.assertEqual(stuck, {"00000000000000bb": ["agentd-acp-00000000000000bb-1.scope"]})  # could not be confirmed stopped
        self.assertEqual(stopped, ["agentd-acp-00000000000000aa-3.scope", "agentd-acp-00000000000000bb-1.scope"])
        self.assertIn(("stop", "--no-block", "agentd-probe-*.scope", "agentd-acp-probe-*.scope"), calls)  # probes: no wait
        self.assertEqual(self.agentd.uncontained, set())  # these are not jobs

    def test_a_start_sweep_that_cannot_list_the_acp_scopes_says_so_and_the_broker_is_told(self):
        class Failed:
            returncode, stdout = 1, ""
        with mock.patch.object(self.agentd, "systemctl", lambda *a, **k: Failed):
            self.assertIsNone(self.agentd.stop_leftover_scopes())  # not "no survivors": the broker keeps every quarantine
        with mock.patch.object(self.agentd.acp_broker, "Broker") as broker, \
                mock.patch.object(self.agentd, "STATE", self.root / "state"), mock.patch.object(self.agentd, "BROKER", None):
            self.agentd.start_broker(None)
        broker.return_value.adopt_uncontained.assert_called_once_with(None)


class EnrollCliTest(unittest.TestCase):
    CLI = HERE / "agentd-enroll"

    def run_cli(self, *args, root=True, env_extra=None):
        env = dict(os.environ, AGENTD_CONFIG=str(self.config), AGENTD_RUNTIME=str(self.runtime), **(env_extra or {}))
        if root:
            env["AGENTD_TEST_MODE"] = "1"
        else:
            env.pop("AGENTD_TEST_MODE", None)
        import subprocess
        return subprocess.run([sys.executable, str(self.CLI), *args], capture_output=True, text=True, env=env, timeout=30)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = pathlib.Path(self.tmp.name) / "config"
        self.runtime = pathlib.Path(self.tmp.name) / "runtime"
        self.config.mkdir()

    def test_it_prints_the_code_and_the_minutes_and_writes_the_offer(self):
        done = self.run_cli()
        self.assertEqual(done.returncode, 0, done.stderr)
        found = __import__("re").search(r"Enrollment code: ([A-HJKMNP-Z2-9]{12})\n", done.stdout)
        self.assertTrue(found, done.stdout)
        self.assertIn("within 5 minutes", done.stdout)
        offer = json.loads((self.runtime / "enroll.json").read_text())
        self.assertEqual(offer["sha256"], hashlib.sha256(found.group(1).encode()).hexdigest())
        self.assertNotIn(found.group(1), (self.runtime / "enroll.json").read_text())
        # a code from the CLI is accepted by the server's side of the book
        book = enrollment.Enrollment(self.config, self.runtime)
        self.assertIn("token", book.submit({"code": found.group(1), "name": "x"}))

    def test_list_revoke_and_all(self):
        book = enrollment.Enrollment(self.config, self.runtime, sleep=lambda s: None)
        made = []
        for name in ("alpha", "beta"):
            code, _ = book.create_offer()
            made.append(book.submit({"code": code, "name": name}))
        listing = self.run_cli("--list").stdout
        self.assertIn(f"{made[0]['id']}  alpha", listing)
        self.assertIn(f"{made[1]['id']}  beta", listing)
        for secret in (made[0]["token"], hashlib.sha256(made[0]["token"].encode()).hexdigest()):
            self.assertNotIn(secret, listing)
        self.assertEqual(self.run_cli("--revoke", made[0]["id"]).returncode, 0)
        done = self.run_cli("--revoke", made[0]["id"])
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.run_cli("--revoke", "../x").returncode, 1)
        self.assertIn("revoked 1", self.run_cli("--all").stdout)
        self.assertIn("no enrolled clients", self.run_cli("--list").stdout)

    def test_root_only_and_usage(self):
        done = self.run_cli(root=False)
        if os.geteuid() != 0:
            self.assertEqual((done.returncode, done.stdout), (2, ""))
            self.assertIn("sudo", done.stderr)
            self.assertFalse(self.runtime.exists())
        self.assertEqual(self.run_cli("--nonsense").returncode, 2)
        self.assertEqual(self.run_cli("--revoke").returncode, 2)


class SourceHygieneTest(unittest.TestCase):
    def test_no_token_or_adapter_text_is_logged_by_the_broker(self):
        source = (HERE / "acp_broker.py").read_text()
        self.assertNotRegex(source, r"\bprint\(")
        for line in source.splitlines():
            if "self.log(" in line:
                self.assertNotIn("stderr", line)
                self.assertNotIn("line", line.split("self.log(")[1].split(",")[0].split("{")[0])

    def test_files_are_installed_by_install_sh_and_listed_in_the_service(self):
        install = (HERE / "install.sh").read_text()
        for name in ("agentd.py", "acp_broker.py", "acp_redact.py", "acp_asks.py", "enrollment.py"):
            self.assertIn(f"{name}", install)
        self.assertIn("agentd-enroll", install)
        self.assertIn('install -m 755 "$here/agentd-forwarder-fix" /usr/local/sbin/agentd-forwarder-fix', install)
        self.assertIn("agentd-forwarder-fix install\n", install)  # the drop-in is always written ...
        self.assertIn("--restart-forwarder", install)  # ... and the service restarted only on request (it drops the Terminal app's forwards)
        self.assertNotRegex(install, r"(?m)^systemctl restart .*linux_vm_manager")
        service = (HERE / "agentd.service").read_text()
        self.assertIn("agentd-acp-*.scope", service)
        self.assertIn("RuntimeDirectory=agentd", service)


if __name__ == "__main__":
    unittest.main()
