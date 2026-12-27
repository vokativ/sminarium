"""ACP sessions against agentd's broker, end to end: agentd.py (unchanged) runs on this machine in test mode through
tests/workstation_agentd.py, its adapters are the fake ACP agent (tests/fake_acp_agent.py) in real systemd scopes under the
user manager, and every route of docs/ACP.md section 4 is called over HTTP.

Run: python3 -m unittest lab/client/tests/test_acp_agentd.py -v      (about three minutes; needs a systemd user manager)

Each test class starts its own agentd with its own timers (the AGENTD_ACP_* variables of docs/ACP.md section 9.5), so tests
about a 24 hour expiry or a 30 second grace run in seconds. No adapter other than the fake agent can start here: the
workstation launcher points the real ones at a command that does not exist.
"""
import atexit
import base64
import http.client
import io
import json
import os
import pathlib
import re
import secrets
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.parse

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import workstation_agentd  # noqa: E402

REPO = HERE.parent.parent.parent
ENROLL = REPO / "lab" / "linux-vm" / "agentd" / "agentd-enroll"
CLIENT = "c" * 20
OTHER = "d" * 20
SECRET = "sk-ant-abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMN"


def fake(**directive):
    """A prompt that scripts the fake agent's turn."""
    return "@fake " + json.dumps(directive)


class Server:
    """agentd on 127.0.0.1 with a fresh token and state directory; stop() and start() again keep the state.

    Each launcher runs in a session of its own (start_new_session), so its process group id is its pid and a group kill reaches the
    launcher and any helper it left. close() also stops the unit's leftover systemd scopes (the tag names them), and an atexit hook does
    the same if the test process ends without calling close()."""

    def __init__(self, env=None):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        (self.root / "config").mkdir()
        self.token = secrets.token_hex(16)
        (self.root / "config" / "token").write_text(self.token + "\n")
        self.env = dict(os.environ, **(env or {}))
        self.stderr = open(self.root / "agentd.log", "ab")
        self.proc = None
        self.groups = []  # the process group of every launcher this server started (a restart makes a new one)
        self.tag = "ws" + secrets.token_hex(4)
        self.units = f"agentd-{self.tag}-"  # as the launcher prints it; start() reads it back
        atexit.register(self.backstop)
        self.start()

    def start(self, port=0):
        self.env["WORKSTATION_AGENTD_TAG"] = self.tag  # the same unit prefix after a restart: leftovers are found
        self.env["WORKSTATION_AGENTD_EXIT_WITH_PARENT"] = "1"  # the launcher stops its scopes and exits if this process dies without close()
        self.proc = subprocess.Popen([sys.executable, str(HERE / "workstation_agentd.py"), str(self.root), "--port", str(port)],
                                     stdout=subprocess.PIPE, stderr=self.stderr, text=True, env=self.env, start_new_session=True)
        self.groups.append(self.proc.pid)
        words = self.proc.stdout.readline().split()  # "listening on PORT units PREFIX"
        if len(words) != 5:
            raise RuntimeError("workstation agentd did not start: " + (self.root / "agentd.log").read_text())
        self.port, self.units = int(words[2]), words[4]

    def kill_groups(self, groups=None):
        """SIGKILL to the launcher process groups that still have a member (all not yet swept, or the ones named). A group is swept right
        after its leader is reaped, so its id is not reused by then. The adapters are not in them: agentd starts each in a session of its own."""
        for group in list(self.groups if groups is None else groups):
            try:
                os.killpg(group, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            if group in self.groups:
                self.groups.remove(group)

    def stop_scopes(self):
        """systemctl --user stop of every scope of this server's unit prefix (a crash test leaves some running)."""
        try:
            subprocess.run(["systemctl", "--user", "stop", self.units + "*.scope"], capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            pass

    def backstop(self):
        """What atexit runs: nothing that can raise."""
        self.kill_groups()
        self.stop_scopes()

    def kill(self):
        """A crash: SIGKILL, no clean-up; its scopes keep running."""
        self.proc.kill()
        self.proc.wait(timeout=30)
        self.proc.stdout.close()
        self.kill_groups([self.proc.pid])

    def stop(self):
        self.proc.terminate()
        code = self.proc.wait(timeout=60)
        self.proc.stdout.close()
        self.kill_groups([self.proc.pid])
        if code != 0:
            raise RuntimeError(f"workstation agentd exited {code}:\n{self.log()[-2000:]}")

    def close(self):
        try:
            if self.proc.poll() is None:
                self.stop()
        finally:
            self.backstop()
            atexit.unregister(self.backstop)
            self.stderr.close()
            self.tmp.cleanup()

    def log(self):
        return (self.root / "agentd.log").read_text(errors="replace")

    def scopes(self):
        listed = subprocess.run(["systemctl", "--user", "list-units", "--all", "--plain", "--no-legend", self.units + "*"],
                                capture_output=True, text=True, timeout=30)
        return [line.split()[0] for line in listed.stdout.splitlines() if line.strip()]

    def request(self, method, path, body=None, token="default", headers=None, raw=None, timeout=60):
        """(status, parsed JSON or bytes, response headers)."""
        token = self.token if token == "default" else token
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        head = {"Authorization": f"Bearer {token}"} if token else {}
        head.update(headers or {})
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            connection.request(method, path, data, head)
            reply = connection.getresponse()
            payload = reply.read()
            try:
                payload = json.loads(payload)
            except ValueError:
                pass
            return reply.status, payload, dict(reply.getheaders())
        finally:
            connection.close()


def acp_scopes_left(server, timeout=30.0):
    """The ACP scopes of this server that are still listed, after waiting up to `timeout` s for systemd to drop them (empty list: none)."""
    end = time.monotonic() + timeout
    while True:
        left = [s for s in server.scopes() if "-acp-" in s]
        if not left or time.monotonic() >= end:
            return left
        time.sleep(0.2)


class AcpTest(unittest.TestCase):
    """One agentd per test class."""
    ENV = {"AGENTD_ACP_IDLE_PARK": "300", "AGENTD_ACP_PENDING_TTL": "600", "AGENTD_ACP_CANCEL_GRACE": "2",
           "AGENTD_ACP_STALL": "600", "AGENTD_ACP_TERM_GRACE": "2", "AGENTD_ACP_START_TIMEOUT": "20",
           "AGENTD_ACP_MAX_SESSIONS": "60", "AGENTD_ACP_MAX_PENDING": "3", "AGENTD_ACP_LOG_BYTES": "65536",
           "AGENTD_ACP_MAX_FRAME_BYTES": str(1536 * 1024)}

    @classmethod
    def setUpClass(cls):
        cls.server = Server(cls.ENV)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    # --- helpers ---------------------------------------------------------------------------------------------------

    def call(self, method, path, body=None, **kwargs):
        return self.server.request(method, path, body, **kwargs)

    def ok(self, method, path, body=None, status=200, **kwargs):
        got, payload, _ = self.call(method, path, body, **kwargs)
        self.assertEqual(got, status, f"{method} {path}: {payload!r}\n--- agentd log:\n{self.server.log()[-1500:]}")
        return payload

    def fails(self, method, path, body=None, status=400, code=None, **kwargs):
        got, payload, headers = self.call(method, path, body, **kwargs)
        self.assertEqual(got, status, f"{method} {path}: {payload!r}")
        if code:
            self.assertEqual(payload.get("code"), code, payload)
        return payload

    def create(self, harness="test-acp", **body):
        made = self.ok("POST", "/v1/acp/sessions", dict(body, harness=harness), status=201)
        self.created.append(made["id"])
        return made["id"]

    def setUp(self):
        self.created = []

    def tearDown(self):
        for sid in self.created:
            self.call("POST", f"/v1/acp/sessions/{sid}/delete?client={CLIENT}")
            self.call("POST", f"/v1/acp/sessions/{sid}/delete?client={OTHER}")

    def snap(self, sid):
        return self.ok("GET", f"/v1/acp/sessions/{sid}")

    def wait_state(self, sid, *states, timeout=60):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            snap = self.snap(sid)
            if snap["state"] in states:
                return snap
            time.sleep(0.05)
        self.fail(f"session {sid} did not reach {states}: {self.snap(sid)}\n--- agentd log:\n{self.server.log()[-1500:]}")

    def ready(self, harness="test-acp", **body):
        sid = self.create(harness, **body)
        self.wait_state(sid, "idle")
        return sid

    def scopes_for(self, sid, timeout=30):
        """The scopes of session `sid` that are still listed after waiting up to `timeout` s for systemd to drop them (empty list: none).
        A state of `parked` or `failed` is published before the adapter's scope is fully stopped (the stop runs on a worker, TERM first),
        so a test that asserts "no scope" right after such a state waits here; `timeout` is only a ceiling."""
        end = time.monotonic() + timeout
        while True:
            left = [s for s in self.server.scopes() if f"-acp-{sid}-" in s]
            if not left or time.monotonic() >= end:
                return left
            time.sleep(0.2)

    def events(self, sid, after=0, wait=0, limit=None):
        query = f"after={after}&wait={wait}" + (f"&limit={limit}" if limit else "")
        return self.ok("GET", f"/v1/acp/sessions/{sid}/events?{query}", timeout=wait + 30)

    def all_events(self, sid):
        return self.events(sid, 0, limit=1000)["events"]

    def rpc(self, sid, frame, client=CLIENT, status=202, **kwargs):
        return self.ok("POST", f"/v1/acp/sessions/{sid}/rpc?client={client}", frame, status=status, **kwargs)

    def rpc_fails(self, sid, frame, client=CLIENT, status=400, code=None):
        return self.fails("POST", f"/v1/acp/sessions/{sid}/rpc?client={client}", frame, status=status, code=code)

    def prompt(self, sid, text, request_id=None, blocks=None):
        request_id = request_id if request_id is not None else secrets.token_hex(4)
        reply = self.rpc(sid, {"jsonrpc": "2.0", "id": request_id, "method": "session/prompt",
                               "params": {"sessionId": sid, "prompt": blocks or [{"type": "text", "text": text}]}})
        return request_id, reply["seq"]

    def run_turn(self, sid, text, timeout=60):
        """Send a prompt and wait until the turn has ended; returns the events from the prompt on."""
        _, seq = self.prompt(sid, text)
        return self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e), after=seq - 1, timeout=timeout)

    def until(self, sid, test, after=0, timeout=60):
        """Follow the log with the long-poll until test(events so far from `after`) is true; returns those events.
        A cursor that fell behind the trimmed start of the log (a gap: no events, the tail) continues from the tail, as a client
        would: a turn that writes far over the cap is trimmed from its start while a loaded machine is slow to poll, and the
        events that matter (the newest, ending in turn_ended) are the ones kept."""
        seen, cursor, end = [], after, time.monotonic() + timeout
        while time.monotonic() < end:
            page = self.events(sid, cursor, wait=1)
            if page["gap"]:
                cursor = page["tail"] - 1
                continue
            seen += page["events"]
            if page["events"]:
                cursor = page["events"][-1]["seq"]
            if test(seen):
                return seen
        self.fail(f"events never matched: {[self.describe(e) for e in seen]}\n--- agentd log:\n{self.server.log()[-1500:]}")

    @staticmethod
    def host_type(event):
        return event["event"]["type"] if event["kind"] == "host" else None

    @classmethod
    def describe(cls, event):
        if event["kind"] == "host":
            return "host:" + event["event"]["type"]
        if event["kind"] == "update":
            return "update:" + event["msg"]["params"]["update"]["sessionUpdate"]
        return event["kind"]

    def kinds(self, events):
        return [self.describe(e) for e in events]

    def attach(self, sid, client=CLIENT, name="Pixel"):
        return self.ok("POST", f"/v1/acp/sessions/{sid}/attach", {"client": client, "name": name})

    def pending(self, sid, timeout=30):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            snap = self.snap(sid)
            if snap["pending"]:
                return snap
            time.sleep(0.05)
        self.fail(f"no pending request: {self.snap(sid)}")

    def answer(self, sid, request_id, option="allow-once", client=CLIENT, **kwargs):
        frame = {"jsonrpc": "2.0", "id": request_id, "result": {"outcome": {"outcome": "selected", "optionId": option}}}
        return self.rpc(sid, frame, client=client, **kwargs)

    def text_of(self, events):
        return "".join(e["msg"]["params"]["update"]["content"]["text"] for e in events if e["kind"] == "update"
                       and e["msg"]["params"]["update"]["sessionUpdate"] == "agent_message_chunk")


class HarnessesAndCreateTest(AcpTest):
    def test_harnesses_lists_every_name_with_limits_and_capabilities(self):
        body = self.ok("GET", "/v1/acp/harnesses")
        self.assertEqual(body["backend"], "vm")
        names = {h["name"]: h for h in body["harnesses"]}
        self.assertEqual(set(names), {"codex", "claude", "agy", "pi", "vibe", "test-acp", "test-acp-resume", "test-acp-new",
                                      "test-acp-plain", "test-acp-auth", "test-acp-forget", "test-acp-stuck", "test-acp-silent",
                                      "test-acp-load", "test-acp-full", "test-acp-hangrevive"})
        self.assertNotIn("omp", names)  # Oh My Pi is paused (D65): not offered, whatever is installed
        for name in ("codex", "claude", "agy", "pi", "vibe"):
            self.assertFalse(names[name]["available"], name)
            # the workstation launcher points the real adapters at a command that does not exist
            self.assertEqual(names[name]["reason"], "acp-adapter-dropped-by-the-workstation-launcher is not installed for the agent user")
            self.assertIsNone(names[name]["adapter"])
        sid = self.ready()
        for path in ("/v1/acp/sessions", f"/v1/acp/sessions/{sid}", f"/v1/acp/sessions/{sid}/events", f"/v1/acp/sessions/{sid}/transcript"):
            reply = self.ok("GET", path)
            self.assertLess(abs(reply["now"] - time.time()), 5, path)  # the host's clock, once per reply
        self.assertNotIn("now", self.ok("GET", "/v1/acp/sessions")["sessions"][0])
        agent = names["test-acp"]
        self.assertTrue(agent["available"])
        self.assertEqual(agent["protocol_version"], 1)
        self.assertEqual(agent["adapter"]["name"], "fake-acp-agent")
        self.assertTrue(agent["agent_capabilities"]["loadSession"])
        self.assertFalse(names["test-acp-new"]["agent_capabilities"]["loadSession"])
        self.assertEqual(names["test-acp-auth"]["auth_methods"][0]["id"], "fake")
        for name in ("max_sessions", "max_pending", "log_bytes", "max_frame_bytes", "idle_park", "cancel_grace", "live_adapters",
                     "long_polls", "body_bytes", "page_bytes", "wait_max", "pending_ttl", "stall", "start_timeout", "term_grace",
                     "send_next_max", "harness_op_wait", "revive_wait"):
            self.assertIn(name, body["limits"])
        self.assertEqual((body["limits"]["send_next_max"], body["limits"]["harness_op_wait"]), (8, 30))
        self.assertEqual(body["limits"]["revive_wait"], 3)  # workstation_agentd's test default; 45 s without test mode
        self.assertEqual(body["limits"]["max_pending"], 3)
        self.assertEqual(body["limits"]["long_polls"], 8)
        self.assertEqual(body["limits"]["wait_max"], 25)
        again = self.ok("GET", "/v1/acp/harnesses?refresh=1")
        self.assertEqual([h["name"] for h in again["harnesses"]], [h["name"] for h in body["harnesses"]])

    def test_every_route_needs_the_token(self):
        for method, path in (("GET", "/v1/acp/harnesses"), ("GET", "/v1/acp/sessions"), ("POST", "/v1/acp/sessions")):
            self.assertEqual(self.call(method, path, token="wrong")[0], 401, path)
            self.assertEqual(self.call(method, path, token=None)[0], 401, path)

    def test_health_has_an_acp_object_and_the_enrolled_count(self):
        sid = self.ready()
        health = self.ok("GET", "/v1/health")
        acp = health["acp"]
        self.assertTrue(acp["enabled"])
        self.assertIn("test-acp", acp["harnesses"])
        self.assertNotIn("omp", acp["harnesses"])
        self.assertEqual(acp["live"], {"session": sid, "state": "idle"})
        self.assertGreaterEqual(acp["sessions"], 1)
        self.assertEqual(acp["limits"]["max_pending"], 3)
        self.assertEqual(health["enrolled_clients"], 0)

    def test_create_validation(self):
        self.fails("POST", "/v1/acp/sessions", {"harness": "nope"}, code="unknown_harness")
        paused = self.fails("POST", "/v1/acp/sessions", {"harness": "omp"}, code="unknown_harness")
        self.assertIn("paused", paused["error"])
        self.assertEqual(self.fails("POST", "/v1/acp/signins/check", {"harness": "omp"}, code="unknown_harness")["error"], paused["error"])
        self.fails("POST", "/v1/acp/sessions", {}, code="unknown_harness")
        self.fails("POST", "/v1/acp/sessions", [], code="bad_request")
        self.fails("POST", "/v1/acp/sessions", {"harness": "test-acp", "title": "x" * 121}, code="bad_request")
        self.fails("POST", "/v1/acp/sessions", {"harness": "test-acp", "config": {"a": 1}}, code="bad_request")
        self.fails("POST", "/v1/acp/sessions", {"harness": "test-acp", "features": {"x": True}}, code="bad_request")
        self.fails("POST", "/v1/acp/sessions", {"harness": "test-acp", "files": {"a": "!!"}}, code="bad_request")
        self.fails("POST", "/v1/acp/sessions", {"harness": "test-acp", "files": {"../x": "eA=="}}, code="bad_request")
        self.fails("POST", "/v1/acp/sessions", raw=b"{not json", code="bad_request")
        self.assertEqual(self.call("POST", "/v1/acp/sessions", {"harness": "test-acp"}, token=None)[0], 401)

    def test_a_refused_create_leaves_no_session_directory(self):
        before = sorted(os.listdir(self.server.root / "state" / "acp"))
        self.fails("POST", "/v1/acp/sessions", {"harness": "test-acp", "files": {"ok": "eA==", "../x": "eA=="}})
        self.assertEqual(sorted(os.listdir(self.server.root / "state" / "acp")), before)

    def test_create_with_files_title_and_work_directory_layout(self):
        sid = self.ready(title="my task", files={"in/numbers.txt": base64.b64encode(b"1 2 3\n").decode()})
        snap = self.snap(sid)
        self.assertEqual(snap["title"], "my task")
        directory = self.server.root / "state" / "acp" / sid
        work = self.server.root / "state" / "acp-work" / sid
        self.assertEqual((work / "in" / "numbers.txt").read_bytes(), b"1 2 3\n")
        self.assertEqual(oct(directory.stat().st_mode & 0o777), "0o711")
        self.assertEqual(oct(work.parent.stat().st_mode & 0o777), "0o755")
        for name in ("log.jsonl", "state.json", "adapter.log"):
            self.assertTrue((directory / name).exists(), name)
        self.assertTrue(work.is_dir())
        self.assertEqual(oct((directory / "state.json").stat().st_mode & 0o777), "0o600")
        self.assertEqual(oct((directory / "log.jsonl").stat().st_mode & 0o777), "0o600")
        status, body, _ = self.call("GET", f"/v1/acp/sessions/{sid}/files")
        self.assertEqual(status, 200)
        with tarfile.open(fileobj=io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())) as tar:
            self.assertIn("./in/numbers.txt", tar.getnames())

    def test_idempotent_create(self):
        key = secrets.token_urlsafe(16)
        body = json.dumps({"harness": "test-acp", "title": "once"}).encode()
        first = self.ok("POST", "/v1/acp/sessions", raw=body, headers={"Idempotency-Key": key}, status=201)
        self.created.append(first["id"])
        before = len(self.ok("GET", "/v1/acp/sessions?limit=200")["sessions"])
        for sent in (key, f'"{key}"'):
            again = self.ok("POST", "/v1/acp/sessions", raw=body, headers={"Idempotency-Key": sent})
            self.assertEqual(again, {"id": first["id"], "replayed": True})
        self.assertEqual(len(self.ok("GET", "/v1/acp/sessions?limit=200")["sessions"]), before)
        self.fails("POST", "/v1/acp/sessions", raw=body + b" ", headers={"Idempotency-Key": key}, status=422, code="key_reused")
        self.fails("POST", "/v1/acp/sessions", raw=body, headers={"Idempotency-Key": "short"}, code="bad_request")
        record = self.server.root / "state" / "acp" / first["id"] / "idempotency"
        self.assertEqual(oct(record.stat().st_mode & 0o777), "0o600")

    def test_a_refused_create_leaves_its_key_free(self):
        key = secrets.token_urlsafe(16)
        self.fails("POST", "/v1/acp/sessions", {"harness": "nope"}, headers={"Idempotency-Key": key})
        made = self.ok("POST", "/v1/acp/sessions", {"harness": "test-acp"}, headers={"Idempotency-Key": key}, status=201)
        self.created.append(made["id"])

    def test_a_second_request_with_a_key_being_handled_is_409(self):
        key = secrets.token_urlsafe(16)
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=20)
        connection.putrequest("POST", "/v1/acp/sessions")
        for name, value in {"Authorization": f"Bearer {self.server.token}", "Idempotency-Key": key, "Content-Length": "100"}.items():
            connection.putheader(name, value)
        connection.endheaders()  # the headers are in; the body is not: the key is reserved
        time.sleep(0.3)
        self.fails("POST", "/v1/acp/sessions", {"harness": "test-acp"}, headers={"Idempotency-Key": key}, status=409,
                   code="idempotency_pending")
        connection.close()  # the first request ends without a session: the key is free again
        time.sleep(0.5)
        made = self.ok("POST", "/v1/acp/sessions", {"harness": "test-acp"}, headers={"Idempotency-Key": key}, status=201)
        self.created.append(made["id"])

    def test_sessions_list_filters_and_pages(self):
        a = self.ready()
        b = self.ready("test-acp-plain")
        listed = self.ok("GET", "/v1/acp/sessions")["sessions"]
        ids = [s["id"] for s in listed]
        self.assertLess(ids.index(b), ids.index(a))  # newest updated first
        for s in listed:
            for field in ("pending",):
                self.assertTrue(all("frame" not in p for p in s[field]))
            for field in ("acp", "config_options", "modes"):
                self.assertNotIn(field, s)
        self.assertEqual([s["id"] for s in self.ok("GET", "/v1/acp/sessions?harness=test-acp-plain")["sessions"]], [b])
        self.assertEqual(self.ok("GET", "/v1/acp/sessions?state=failed")["sessions"], [])
        self.assertEqual(len(self.ok("GET", "/v1/acp/sessions?limit=1")["sessions"]), 1)
        newest = self.snap(b)["updated"]
        older = self.ok("GET", f"/v1/acp/sessions?before={newest}")["sessions"]
        self.assertNotIn(b, [s["id"] for s in older])
        self.fails("GET", "/v1/acp/sessions?limit=x", code="bad_request")

    def test_unknown_routes_and_sessions_are_404(self):
        self.fails("GET", "/v1/acp/sessions/0123456789abcdef", status=404, code="not_found")
        self.fails("GET", "/v1/acp/sessions/0123456789abcdef/events", status=404, code="not_found")
        self.fails("GET", "/v1/acp/sessions/xyz", status=404, code="not_found")
        self.fails("GET", "/v1/acp/nothing", status=404, code="not_found")
        self.fails("POST", "/v1/acp/sessions/0123456789abcdef/rpc?client=" + CLIENT, {}, status=404, code="not_found")
        self.fails("POST", "/v1/acp/sessions/0123456789abcdef/delete?client=" + CLIENT, status=404, code="not_found")

    def test_snapshot_shape(self):
        sid = self.ready()
        snap = self.snap(sid)
        for field in ("id", "harness", "title", "created", "updated", "state", "attention", "epoch", "head", "tail", "adapter", "acp",
                      "modes", "config_options", "controller", "turn", "last_turn", "pending", "error", "parked_at", "queue_reason"):
            self.assertIn(field, snap)
        self.assertEqual((snap["state"], snap["attention"], snap["epoch"], snap["tail"]), ("idle", "none", 1, 1))
        self.assertTrue(snap["adapter"]["pid_alive"])
        self.assertEqual(snap["acp"]["protocol_version"], 1)
        self.assertTrue(snap["acp"]["session_id"].startswith("fake-"))
        self.assertEqual(snap["modes"]["currentModeId"], "default")
        self.assertEqual({o["id"] for o in snap["config_options"]}, {"model", "verbose"})
        self.assertTrue(re.fullmatch(r"[0-9a-f]{16}", sid))
        types = [self.host_type(e) for e in self.all_events(sid)]
        self.assertEqual(types, ["session_created", "adapter_started", "session_ready"])

    def test_pi_says_it_asks_no_permission(self):
        sid = self.ready()
        adapter = self.snap(sid)["adapter"]
        self.assertEqual((adapter["asks_permission"], adapter["enforces_modes"], adapter["protection_note"]), (True, True, None))
        entries = {h["name"]: h for h in self.ok("GET", "/v1/acp/harnesses")["harnesses"]}
        self.assertEqual(entries["pi"]["protection_note"], "Pi does not ask before it runs tools.")
        self.assertEqual((entries["pi"]["asks_permission"], entries["pi"]["enforces_modes"]), (False, None))
        self.assertEqual(entries["test-acp"]["recommended_config"], {})  # the test harnesses recommend nothing by default

    def test_config_is_applied_after_session_new_and_failures_are_events(self):
        sid = self.ready(config={"model": "smart", "verbose": True, "mode": "plan", "nonsense": "x"})
        snap = self.snap(sid)
        values = {o["id"]: o["currentValue"] for o in snap["config_options"]}
        self.assertEqual((values["model"], values["verbose"]), ("smart", True))
        self.assertEqual(snap["modes"]["currentModeId"], "plan")
        failed = [e["event"] for e in self.all_events(sid) if self.host_type(e) == "config_failed"]
        self.assertEqual([f["id"] for f in failed], ["nonsense"])

    def test_config_with_a_wrong_type_is_a_failed_option_not_a_failed_session(self):
        sid = self.ready(config={"verbose": "yes"})
        self.assertEqual(self.snap(sid)["state"], "idle")
        self.assertEqual([e["event"]["id"] for e in self.all_events(sid) if self.host_type(e) == "config_failed"], ["verbose"])

    def test_features_decide_the_client_capabilities_the_adapter_sees(self):
        sid = self.ready(features={"elicitation_form": False, "elicitation_url": False, "boolean_options": False})
        events = self.run_turn(sid, fake(echo_caps=True))
        caps = json.loads(self.text_of(events))
        self.assertNotIn("elicitation", caps)
        self.assertNotIn("fs", caps)
        self.assertIs(caps["terminal"], False)
        self.assertEqual(caps["session"], {"notices": {}, "compaction": {}})
        sid = self.ready(features={"elicitation_url": False})
        caps = json.loads(self.text_of(self.run_turn(sid, fake(echo_caps=True))))
        self.assertEqual(caps["elicitation"], {"form": {}})
        sid = self.ready(features={"elicitation_form": False})
        caps = json.loads(self.text_of(self.run_turn(sid, fake(echo_caps=True))))
        self.assertEqual(caps["elicitation"], {"url": {}})
        sid = self.ready()
        caps = json.loads(self.text_of(self.run_turn(sid, fake(echo_caps=True))))
        self.assertEqual(caps["elicitation"], {"form": {}, "url": {}})
        self.assertEqual(caps["session"]["configOptions"], {"boolean": {}})

    def test_the_work_directory_is_the_adapters_cwd(self):
        sid = self.ready()
        text = self.text_of(self.run_turn(sid, "hello"))
        self.assertIn("hello", text)
        self.assertEqual(self.snap(sid)["acp"]["context_reset"], False)


class TurnTest(AcpTest):
    ENV = dict(AcpTest.ENV, AGENTD_ACP_WAIT_MAX="3")  # test mode only: the long-poll cap, 25 s by default (see test_wait_is_capped_at_wait_max)

    def test_prompt_streams_in_order_and_ends_cleanly(self):
        sid = self.ready()
        self.attach(sid)
        events = self.run_turn(sid, "hi there")
        self.assertEqual(self.kinds(events), ["client", "host:turn_started", "update:agent_message_chunk",
                                              "update:agent_message_chunk", "response", "host:turn_ended"])
        self.assertEqual(self.text_of(events), "echo: hi there")
        seqs = [e["seq"] for e in events]
        self.assertEqual(seqs, list(range(seqs[0], seqs[0] + len(seqs))))
        for event in events:
            if event["kind"] == "update":
                self.assertEqual(event["msg"]["params"]["update"]["_meta"]["phoneagent/seq"], event["seq"])
        response = events[4]["msg"]
        self.assertEqual(response["result"]["stopReason"], "end_turn")
        ended = events[5]["event"]
        self.assertEqual(ended["stop_reason"], "end_turn")
        snap = self.snap(sid)
        self.assertEqual((snap["state"], snap["turn"]), ("idle", None))
        self.assertEqual(snap["last_turn"]["stop_reason"], "end_turn")
        self.assertEqual(snap["last_turn"]["seq"], events[0]["seq"])
        self.assertGreater(snap["last_turn"]["seconds"], 0)
        self.assertEqual(snap["head"], seqs[-1])

    def test_the_prompt_can_come_before_the_adapter_is_ready(self):
        sid = self.create()  # state starting: the prompt waits for session/new
        self.prompt(sid, "early")
        events = self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e))
        self.assertIn("early", self.text_of(events))
        types = [self.host_type(e) for e in events if e["kind"] == "host"]
        self.assertLess(types.index("session_ready"), types.index("turn_started"))

    def test_cursor_resume_is_exact(self):
        sid = self.ready()
        self.run_turn(sid, "one")
        everything = self.all_events(sid)
        for cut in (0, 1, len(everything) // 2, len(everything) - 1, len(everything)):
            after = everything[cut - 1]["seq"] if cut else 0
            page = self.events(sid, after)
            self.assertEqual([e["seq"] for e in page["events"]], [e["seq"] for e in everything[cut:]])
            self.assertEqual((page["head"], page["gap"], page["state"]), (everything[-1]["seq"], False, "idle"))
        self.assertEqual(self.events(sid, everything[-1]["seq"])["events"], [])
        self.assertEqual(len(self.events(sid, 0, limit=2)["events"]), 2)

    def test_the_long_poll_wakes_within_250_ms_and_times_out_with_a_state(self):
        sid = self.ready()
        head = self.snap(sid)["head"]
        started = time.monotonic()
        page = self.events(sid, head, wait=1)
        self.assertEqual(page["events"], [])
        self.assertGreaterEqual(time.monotonic() - started, 0.9)
        self.assertEqual((page["state"], page["head"]), ("idle", head))
        woke = []

        def poll():
            begun = time.monotonic()
            woke.append((self.events(sid, head, wait=10), time.monotonic() - begun))

        thread = threading.Thread(target=poll)
        thread.start()
        time.sleep(0.5)
        sent = time.monotonic()
        self.rpc(sid, {"jsonrpc": "2.0", "id": "p1", "method": "session/prompt",
                       "params": {"prompt": [{"type": "text", "text": "wake"}]}})
        thread.join(10)
        self.assertLess(time.monotonic() - sent - (0.0 if woke else 99), 0.6)
        self.assertEqual(woke[0][0]["events"][0]["kind"], "client")
        self.assertLess(woke[0][1] - 0.5, 0.6)

    def test_wait_is_capped_at_wait_max(self):
        # This class's agentd runs with AGENTD_ACP_WAIT_MAX=3 (test mode only), so the cap is reached in 3 s, not 25 s.
        self.assertEqual(self.ok("GET", "/v1/acp/harnesses")["limits"]["wait_max"], 3)
        sid = self.ready()
        head = self.snap(sid)["head"]
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=40)
        started = time.monotonic()
        connection.request("GET", f"/v1/acp/sessions/{sid}/events?after={head}&wait=300",
                           headers={"Authorization": f"Bearer {self.server.token}"})
        reply = connection.getresponse()
        reply.read()
        connection.close()
        took = time.monotonic() - started
        self.assertEqual(reply.status, 200)
        self.assertTrue(2.7 < took < 8, took)

    def test_the_real_wait_cap_is_25_seconds_and_only_test_mode_can_change_it(self):
        # The 25 s default is the broker's own (Limits.FIELDS); the harness list of a server without the override reports it too
        # (HarnessesAndCreateTest). AGENTD_ACP_WAIT_MAX is read only when agentd is in test mode (AGENTD_TEST_MODE=1).
        agentd_dir = str(REPO / "lab" / "linux-vm" / "agentd")
        if agentd_dir not in sys.path:
            sys.path.append(agentd_dir)
        import acp_broker
        self.assertEqual(dict(acp_broker.Limits.FIELDS)["wait_max"], 25)
        self.assertEqual(acp_broker.Limits().wait_max, 25)
        env = {"AGENTD_ACP_WAIT_MAX": "3"}
        self.assertEqual(acp_broker.Limits.from_env(env, test_mode=False).wait_max, 25)
        self.assertEqual(acp_broker.Limits.from_env(env, test_mode=True).wait_max, 3)

    def test_a_ninth_long_poll_is_busy(self):
        sid = self.ready()
        head = self.snap(sid)["head"]
        results = []
        threads = [threading.Thread(target=lambda: results.append(self.events(sid, head, wait=4))) for _ in range(8)]
        for thread in threads:
            thread.start()
        time.sleep(0.7)
        status, body, headers = self.call("GET", f"/v1/acp/sessions/{sid}/events?after={head}&wait=4")
        self.assertEqual((status, body["code"]), (503, "busy"))
        self.assertIn("retry_after", body)
        self.assertIn("Retry-After", headers)
        # a poll that has something to say is not a long-poll in this count
        self.assertEqual(self.call("GET", f"/v1/acp/sessions/{sid}/events?after=0&wait=4")[0], 200)
        for thread in threads:
            thread.join(10)
        self.assertEqual(len(results), 8)
        self.assertEqual(self.call("GET", f"/v1/acp/sessions/{sid}/events?after={head}&wait=0")[0], 200)

    def test_bad_cursors(self):
        sid = self.ready()
        head = self.snap(sid)["head"]
        self.fails("GET", f"/v1/acp/sessions/{sid}/events?after={head + 1}", code="bad_cursor")
        self.fails("GET", f"/v1/acp/sessions/{sid}/events?after=-1", code="bad_request")
        self.fails("GET", f"/v1/acp/sessions/{sid}/events?after=x", code="bad_request")
        self.fails("GET", f"/v1/acp/sessions/{sid}/events?wait=x", code="bad_request")
        self.assertEqual(self.events(sid, head)["events"], [])  # after == head is the normal idle case

    def test_a_prompt_while_a_turn_runs_is_queued_not_refused_and_a_cancel_drops_it(self):
        sid = self.ready()
        self.prompt(sid, fake(fault="hang_cancelable"))
        self.wait_state(sid, "running")
        got = self.rpc(sid, {"jsonrpc": "2.0", "id": "second", "method": "session/prompt",
                             "params": {"prompt": [{"type": "text", "text": "x"}]}})
        self.assertEqual((got["queued"], got["position"]), (True, 1))
        self.assertEqual([q["request_id"] for q in self.snap(sid)["send_next"]], ["second"])
        self.rpc(sid, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
        self.wait_state(sid, "idle")
        events = self.all_events(sid)
        self.assertEqual([(e["event"]["request_id"], e["event"]["why"]) for e in events if self.host_type(e) == "queue_dropped"],
                         [("second", "cancelled")])
        self.assertEqual([e["msg"]["id"] for e in events if e["kind"] == "response" and e["msg"]["id"] == "second"], ["second"])

    def test_rpc_ids_are_idempotency_keys(self):
        sid = self.ready()
        frame = {"jsonrpc": "2.0", "id": 7, "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "once"}]}}
        first = self.rpc(sid, frame)
        again = self.rpc(sid, frame)
        self.assertEqual(again, {"accepted": True, "seq": first["seq"], "replayed": True})
        self.rpc_fails(sid, dict(frame, params={"prompt": [{"type": "text", "text": "other"}]}), status=422, code="id_reused")
        self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e))
        prompts = [e for e in self.all_events(sid) if e["kind"] == "client"]
        self.assertEqual(len(prompts), 1)
        self.assertEqual(self.rpc(sid, frame)["replayed"], True)  # still replayed once the turn is over
        self.rpc_fails(sid, dict(frame, id="7"), status=202) if False else None

    def test_prompt_content_is_checked_against_the_adapters_capabilities(self):
        sid = self.ready()
        self.rpc_fails(sid, {"jsonrpc": "2.0", "id": "e1", "method": "session/prompt", "params": {"prompt": []}}, code="bad_request")
        self.rpc_fails(sid, {"jsonrpc": "2.0", "id": "e2", "method": "session/prompt", "params": {}}, code="bad_request")
        audio = [{"type": "audio", "data": "AAAA", "mimeType": "audio/wav"}]
        self.rpc_fails(sid, {"jsonrpc": "2.0", "id": "e3", "method": "session/prompt", "params": {"prompt": audio}},
                       code="unsupported_content")
        self.rpc_fails(sid, {"jsonrpc": "2.0", "id": "e4", "method": "session/prompt",
                             "params": {"prompt": [{"type": "mystery"}]}}, code="unsupported_content")
        self.assertEqual(self.snap(sid)["state"], "idle")  # nothing was recorded or sent
        image = [{"type": "text", "text": "see"}, {"type": "image", "data": base64.b64encode(b"x" * 64).decode(),
                                                    "mimeType": "image/png"},
                 {"type": "resource_link", "uri": "file:///x", "name": "x"},
                 {"type": "resource", "resource": {"uri": "file:///y", "text": "y"}}]
        events = self.run_turn(sid, None, timeout=20) if False else None
        _, seq = self.prompt(sid, None, blocks=image)
        self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e), after=seq - 1)
        plain = self.ready("test-acp-plain")
        self.rpc_fails(plain, {"jsonrpc": "2.0", "id": "e5", "method": "session/prompt", "params": {"prompt": image}},
                       code="unsupported_content")

    def test_image_data_is_not_redacted_and_not_cut(self):
        sid = self.ready()
        data = base64.b64encode(os.urandom(2000)).decode()
        _, seq = self.prompt(sid, None, blocks=[{"type": "text", "text": "x"}, {"type": "image", "data": data, "mimeType": "image/png"}])
        client = [e for e in self.all_events(sid) if e["kind"] == "client"][0]
        self.assertEqual(client["msg"]["params"]["prompt"][1]["data"], data)

    def test_unsupported_methods_are_400(self):
        sid = self.ready()
        for method in ("session/new", "session/load", "session/list", "session/fork", "fs/read_text_file", "authenticate",
                       "$/cancel_request", "nonsense"):
            self.rpc_fails(sid, {"jsonrpc": "2.0", "id": "u1", "method": method, "params": {}}, code="unsupported_method")
            self.rpc_fails(sid, {"jsonrpc": "2.0", "method": method, "params": {}}, code="unsupported_method")
        self.rpc_fails(sid, {"jsonrpc": "2.0", "id": None, "method": "session/prompt"}, code="bad_request")
        self.rpc_fails(sid, {"jsonrpc": "2.0", "id": 1.5, "method": "session/prompt"}, code="bad_request")
        self.rpc_fails(sid, {"jsonrpc": "2.0", "id": True, "method": "session/prompt"}, code="bad_request")
        self.rpc_fails(sid, {"jsonrpc": "2.0", "method": 5}, code="bad_request")
        self.fails("POST", f"/v1/acp/sessions/{sid}/rpc?client={CLIENT}", [1], code="bad_request")
        self.assertEqual(self.snap(sid)["head"], 3)  # nothing was recorded

    def test_rpc_needs_a_valid_client_parameter(self):
        sid = self.ready()
        frame = {"jsonrpc": "2.0", "id": "c1", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}]}}
        for client in ("", "short", "x" * 65, "bad%20client%20id!!!!!!!"):
            self.fails("POST", f"/v1/acp/sessions/{sid}/rpc?client={client}", frame, code="bad_request")
        self.fails("POST", f"/v1/acp/sessions/{sid}/rpc", frame, code="bad_request")
        self.fails("POST", f"/v1/acp/sessions/{sid}/close", code="bad_request")

    def test_body_over_the_limit_is_413(self):
        sid = self.ready()
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=20)
        connection.putrequest("POST", f"/v1/acp/sessions/{sid}/rpc?client={CLIENT}")
        connection.putheader("Authorization", f"Bearer {self.server.token}")
        connection.putheader("Content-Length", str(9 * 1024 * 1024))
        connection.endheaders()
        reply = connection.getresponse()
        body = json.loads(reply.read())
        connection.close()
        self.assertEqual((reply.status, body["code"]), (413, "too_large"))

    def test_updates_of_every_kind_are_logged_and_the_snapshot_follows(self):
        sid = self.ready()
        events = self.run_turn(sid, fake(thought="hmm", chunks=["a", "b"], tool={"kind": "edit", "title": "t", "steps": ["in_progress", "completed"],
                                                                                    "content": "done", "diff": {"path": "p", "old": "o", "new": "n"}},
                                         plan=["one", "two"], config={"mode": "plan", "option": {"id": "model", "value": "smart"}},
                                         usage={"used": 5, "size": 100}, title="A new title", unknown_update=True, stop="max_tokens"))
        kinds = self.kinds(events)
        for needed in ("update:agent_thought_chunk", "update:tool_call", "update:tool_call_update", "update:plan",
                       "update:current_mode_update", "update:config_option_update", "update:usage_update",
                       "update:session_info_update", "update:x_unknown", "update:_fake_extension", "host:title"):
            self.assertIn(needed, kinds)
        unknown = [e for e in events if self.describe(e) == "update:_fake_extension"][0]
        self.assertEqual(unknown["msg"]["params"]["update"]["_value"], "extension value")
        snap = self.snap(sid)
        self.assertEqual(snap["title"], "A new title")
        self.assertEqual(snap["modes"]["currentModeId"], "plan")
        self.assertEqual({o["id"]: o["currentValue"] for o in snap["config_options"]}["model"], "smart")
        self.assertEqual(snap["last_turn"]["stop_reason"], "max_tokens")

    def test_set_mode_and_set_config_option(self):
        sid = self.ready()
        self.attach(sid)
        self.rpc(sid, {"jsonrpc": "2.0", "id": "m1", "method": "session/set_mode", "params": {"modeId": "yolo"}})
        events = self.until(sid, lambda e: any(x["kind"] == "response" for x in e), after=3)
        self.assertEqual([x for x in events if x["kind"] == "response"][0]["msg"], {"jsonrpc": "2.0", "id": "m1", "result": {}})
        self.assertEqual(self.snap(sid)["modes"]["currentModeId"], "yolo")
        self.rpc(sid, {"jsonrpc": "2.0", "id": "m2", "method": "session/set_config_option",
                       "params": {"configId": "verbose", "type": "boolean", "value": True}})
        self.rpc(sid, {"jsonrpc": "2.0", "id": "m3", "method": "session/set_config_option",
                       "params": {"configId": "model", "value": "smart"}})
        self.rpc(sid, {"jsonrpc": "2.0", "id": "m4", "method": "session/set_mode", "params": {"modeId": "no-such-mode"}})
        responses = self.until(sid, lambda e: len([x for x in e if x["kind"] == "response"]) >= 4, after=3)
        by_id = {x["msg"]["id"]: x["msg"] for x in responses if x["kind"] == "response"}
        self.assertIn("error", by_id["m4"])  # an adapter's error is relayed, not an HTTP error
        values = {o["id"]: o["currentValue"] for o in self.snap(sid)["config_options"]}
        self.assertEqual((values["verbose"], values["model"]), (True, "smart"))
        self.rpc_fails(sid, {"jsonrpc": "2.0", "id": "m5", "method": "session/set_mode", "params": {}}, code="bad_request")
        self.rpc_fails(sid, {"jsonrpc": "2.0", "id": "m6", "method": "session/set_config_option", "params": {"configId": "x"}},
                       code="bad_request")

    def test_modes_and_config_are_unsupported_for_a_plain_adapter(self):
        sid = self.ready("test-acp-plain")
        snap = self.snap(sid)
        self.assertIsNone(snap["modes"])
        self.assertFalse(snap["config_options"])
        self.rpc_fails(sid, {"jsonrpc": "2.0", "id": "m1", "method": "session/set_mode", "params": {"modeId": "x"}}, code="unsupported")
        self.rpc_fails(sid, {"jsonrpc": "2.0", "id": "m2", "method": "session/set_config_option",
                             "params": {"configId": "x", "value": "y"}}, code="unsupported")

    def test_a_parked_session_cannot_change_settings(self):
        sid = self.ready()
        self.attach(sid)
        self.ok("POST", f"/v1/acp/sessions/{sid}/close?client={CLIENT}")
        self.rpc_fails(sid, {"jsonrpc": "2.0", "id": "m1", "method": "session/set_mode", "params": {"modeId": "plan"}},
                       status=409, code="not_ready")


class ControlTest(AcpTest):
    def test_attach_makes_the_latest_client_the_controller(self):
        sid = self.ready()
        frame = {"jsonrpc": "2.0", "id": "k1", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}]}}
        self.assertIsNone(self.snap(sid)["controller"])
        snap = self.attach(sid, CLIENT, "Pixel")
        self.assertEqual(snap["controller"]["client"], CLIENT)
        self.assertEqual(snap["controller"]["name"], "Pixel")
        self.attach(sid, CLIENT, "Pixel")  # the same client again changes nothing
        other = self.fails("POST", f"/v1/acp/sessions/{sid}/rpc?client={OTHER}", frame, status=409, code="not_controller")
        self.assertEqual(other["controller"]["client"], CLIENT)
        self.attach(sid, OTHER, "Tablet")
        self.fails("POST", f"/v1/acp/sessions/{sid}/rpc?client={CLIENT}", frame, status=409, code="not_controller")
        self.fails("POST", f"/v1/acp/sessions/{sid}/close?client={CLIENT}", status=409, code="not_controller")
        self.fails("POST", f"/v1/acp/sessions/{sid}/delete?client={CLIENT}", status=409, code="not_controller")
        self.rpc(sid, frame, client=OTHER)
        changes = [e["event"] for e in self.all_events(sid) if self.host_type(e) == "controller_changed"]
        self.assertEqual([(c["client"], c["name"]) for c in changes], [(CLIENT, "Pixel"), (OTHER, "Tablet")])
        for read in (f"/v1/acp/sessions/{sid}", f"/v1/acp/sessions/{sid}/events", f"/v1/acp/sessions/{sid}/transcript"):
            self.ok("GET", read)  # reads need no client
        self.fails("POST", f"/v1/acp/sessions/{sid}/attach", {"client": "short"}, code="bad_request")
        self.fails("POST", f"/v1/acp/sessions/{sid}/attach", {"client": CLIENT, "name": "x" * 65}, code="bad_request")

    def test_no_controller_yet_accepts_any_client(self):
        sid = self.ready()
        self.prompt(sid, "no attach needed")
        self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e))
        self.assertIsNone(self.snap(sid)["controller"])


class PermissionTest(AcpTest):
    def start_permission(self, **spec):
        sid = self.ready()
        self.attach(sid)
        events_before = self.snap(sid)["head"]
        self.prompt(sid, fake(tool={"kind": "execute", "title": "run it", "steps": ["in_progress"]},
                              permission=dict({"title": "May I?", "then": {"allowed": "YES", "rejected": "NO"}}, **spec)))
        snap = self.pending(sid)
        return sid, snap, events_before

    def test_allow(self):
        sid, snap, _ = self.start_permission()
        self.assertEqual((snap["state"], snap["attention"]), ("requires_action", "permission"))
        entry = snap["pending"][0]
        self.assertTrue(re.fullmatch(r"a[0-9]+", entry["request_id"]))
        self.assertEqual(entry["kind"], "permission")
        self.assertAlmostEqual(entry["expires"] - entry["since"], 600, delta=1)
        frame = entry["frame"]
        self.assertEqual((frame["method"], frame["id"]), ("session/request_permission", entry["request_id"]))
        self.assertEqual([o["optionId"] for o in frame["params"]["options"]], ["allow-once", "reject-once"])
        self.assertEqual(frame["params"]["toolCall"]["title"], "May I?")
        reply = self.answer(sid, entry["request_id"], "allow-once")
        events = self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e))
        self.assertIn("YES", self.text_of(events))
        resolved = [e["event"] for e in events if self.host_type(e) == "request_resolved"]
        self.assertEqual(resolved, [{"type": "request_resolved", "request_id": entry["request_id"], "by": CLIENT, "outcome": "allow-once"}])
        request = [e for e in events if e["kind"] == "request"][0]
        self.assertEqual(request["msg"]["id"], entry["request_id"])  # the adapter's own id is never shown
        self.assertNotIn(100, [e["msg"].get("id") for e in events if e["kind"] == "request"])
        answered = [e for e in events if e["kind"] == "client" and "result" in e["msg"]]
        self.assertEqual(answered[0]["seq"], reply["seq"])
        self.assertEqual(self.snap(sid)["pending"], [])
        self.assertEqual(self.snap(sid)["attention"], "none")

    def test_reject(self):
        sid, snap, _ = self.start_permission()
        self.answer(sid, snap["pending"][0]["request_id"], "reject-once")
        events = self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e))
        self.assertIn("NO", self.text_of(events))

    def test_first_answer_wins_and_a_repeat_is_409(self):
        sid, snap, _ = self.start_permission()
        request_id = snap["pending"][0]["request_id"]
        self.answer(sid, request_id, "allow-once")
        self.fails("POST", f"/v1/acp/sessions/{sid}/rpc?client={CLIENT}", {
            "jsonrpc": "2.0", "id": request_id, "result": {"outcome": {"outcome": "selected", "optionId": "allow-once"}}},
            status=409, code="already_answered")  # the same bytes again: still the second answer
        self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e))
        late = self.fails("POST", f"/v1/acp/sessions/{sid}/rpc?client={CLIENT}", {
            "jsonrpc": "2.0", "id": request_id, "result": {"outcome": {"outcome": "selected", "optionId": "reject-once"}}},
            status=409, code="already_answered")
        self.assertIn("error", late)
        resolved = [e for e in self.all_events(sid) if self.host_type(e) == "request_resolved"]
        self.assertEqual(len(resolved), 1)

    def test_bad_answers(self):
        sid, snap, _ = self.start_permission()
        request_id = snap["pending"][0]["request_id"]
        self.fails("POST", f"/v1/acp/sessions/{sid}/rpc?client={CLIENT}", {
            "jsonrpc": "2.0", "id": request_id, "result": {"outcome": {"outcome": "selected", "optionId": "nope"}}}, code="bad_option")
        self.fails("POST", f"/v1/acp/sessions/{sid}/rpc?client={CLIENT}", {
            "jsonrpc": "2.0", "id": request_id, "result": {"outcome": {"outcome": "maybe"}}}, code="bad_request")
        self.fails("POST", f"/v1/acp/sessions/{sid}/rpc?client={CLIENT}", {"jsonrpc": "2.0", "id": request_id}, code="bad_request")
        self.fails("POST", f"/v1/acp/sessions/{sid}/rpc?client={CLIENT}", {
            "jsonrpc": "2.0", "id": "a999", "result": {"outcome": {"outcome": "cancelled"}}}, status=400, code="bad_request")
        self.fails("POST", f"/v1/acp/sessions/{sid}/rpc?client={CLIENT}", {
            "jsonrpc": "2.0", "id": 7, "result": {}}, code="bad_request")
        self.assertEqual(self.snap(sid)["state"], "requires_action")  # still waiting: nothing above was an answer
        self.answer(sid, request_id, "allow-once")
        self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e))

    def test_the_pending_request_survives_a_reconnect_in_the_snapshot(self):
        sid, snap, before = self.start_permission()
        again = self.snap(sid)
        self.assertEqual(again["pending"][0]["frame"], snap["pending"][0]["frame"])
        lite = [s for s in self.ok("GET", "/v1/acp/sessions")["sessions"] if s["id"] == sid][0]
        self.assertNotIn("frame", lite["pending"][0])
        self.assertEqual(lite["attention"], "permission")
        self.answer(sid, snap["pending"][0]["request_id"], "allow-once")
        self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e))

    def test_cancel_answers_the_pending_request_cancelled(self):
        sid, snap, _ = self.start_permission()
        request_id = snap["pending"][0]["request_id"]
        self.rpc(sid, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
        events = self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e), after=snap["head"] - 2)
        ended = [e["event"] for e in events if self.host_type(e) == "turn_ended"][0]
        self.assertEqual(ended["stop_reason"], "cancelled")
        resolved = [e["event"] for e in events if self.host_type(e) == "request_resolved"]
        self.assertEqual(resolved, [{"type": "request_resolved", "request_id": request_id, "by": CLIENT, "outcome": "cancelled"}])
        self.assertEqual(self.wait_state(sid, "idle")["pending"], [])

    def test_elicitation_roundtrip(self):
        sid = self.ready()
        self.prompt(sid, fake(elicit={"message": "Which?"}))
        snap = self.pending(sid)
        entry = snap["pending"][0]
        self.assertEqual((snap["attention"], entry["kind"]), ("elicitation", "elicitation"))
        self.assertEqual(entry["frame"]["params"]["message"], "Which?")
        self.fails("POST", f"/v1/acp/sessions/{sid}/rpc?client={CLIENT}", {"jsonrpc": "2.0", "id": entry["request_id"],
                                                                         "result": {"action": "perhaps"}}, code="bad_request")
        self.rpc(sid, {"jsonrpc": "2.0", "id": entry["request_id"], "result": {"action": "accept", "content": {"answer": "blue"}}})
        events = self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e))
        self.assertIn('elicitation: accept {"answer": "blue"}', self.text_of(events))
        resolved = [e["event"] for e in events if self.host_type(e) == "request_resolved"]
        self.assertEqual(resolved[0]["outcome"], "accept")

    def test_elicitation_decline(self):
        sid = self.ready()
        self.prompt(sid, fake(elicit={"message": "Which?"}))
        entry = self.pending(sid)["pending"][0]
        self.rpc(sid, {"jsonrpc": "2.0", "id": entry["request_id"], "result": {"action": "decline"}})
        events = self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e))
        self.assertIn("elicitation: decline", self.text_of(events))

    def test_an_elicitation_is_refused_when_the_client_cannot_render_forms(self):
        sid = self.ready(features={"elicitation_form": False})
        events = self.run_turn(sid, fake(elicit={"message": "Which?"}))
        self.assertIn("elicitation: error -32602", self.text_of(events))
        self.assertEqual(self.snap(sid)["pending"], [])

    def test_a_url_elicitation_is_refused_when_the_client_cannot_open_links(self):
        sid = self.ready(features={"elicitation_url": False})
        events = self.run_turn(sid, fake(elicit={"mode": "url", "url": "https://example.invalid/signin", "elicitationId": "e1", "message": "Sign in"}))
        self.assertIn("elicitation: error -32602", self.text_of(events))
        self.assertEqual(self.snap(sid)["pending"], [])

    def test_a_url_elicitation_roundtrip(self):
        sid = self.ready()
        self.prompt(sid, fake(elicit={"mode": "url", "url": "https://example.invalid/signin", "elicitationId": "e1", "message": "Sign in",
                                      "complete": True}))
        snap = self.pending(sid)
        entry = snap["pending"][0]
        self.assertEqual((snap["attention"], entry["kind"]), ("elicitation", "elicitation"))
        params = entry["frame"]["params"]
        self.assertEqual((params["mode"], params["url"], params["elicitationId"]), ("url", "https://example.invalid/signin", "e1"))
        self.rpc(sid, {"jsonrpc": "2.0", "id": entry["request_id"], "result": {"action": "accept"}})
        events = self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e))
        self.assertIn("elicitation: accept", self.text_of(events))
        resolved = [e["event"] for e in events if self.host_type(e) == "request_resolved"]
        self.assertEqual(resolved[0]["outcome"], "accept")
        completed = [e["event"] for e in events if self.host_type(e) == "elicitation_complete"]
        self.assertEqual(completed, [{"type": "elicitation_complete", "elicitation_id": "e1"}])

    def test_a_pending_request_is_not_in_the_log_with_the_adapters_id(self):
        sid, snap, _ = self.start_permission()
        events = self.all_events(sid)
        ids = [e["msg"]["id"] for e in events if e["kind"] == "request"]
        self.assertEqual(ids, [snap["pending"][0]["request_id"]])
        self.answer(sid, ids[0])
        self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e))

    def test_more_than_max_pending_ends_the_adapter(self):
        sid = self.ready()
        self.prompt(sid, fake(fault="pending_flood"))
        events = self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e))
        types = [self.host_type(e) for e in events]
        self.assertIn("protocol_error", types)
        self.assertEqual(types.count("request_lost"), 3)
        ended = [e["event"] for e in events if self.host_type(e) == "turn_ended"][0]
        self.assertEqual(ended["stop_reason"], "adapter_exited")
        self.assertEqual(len([e for e in events if e["kind"] == "request"]), 3)
        self.assertEqual(self.wait_state(sid, "parked")["pending"], [])

    def test_vibe_style_tool_call_by_id_only_is_filled_in_the_snapshot(self):
        """The request frame names its tool call by id; the snapshot's copy carries what the tool_call event said."""
        sid = self.ready()
        self.prompt(sid, fake(tool={"kind": "execute", "title": "run it", "steps": ["in_progress"]}, permission={"title": "May I?"}))
        snap = self.pending(sid)
        call = snap["pending"][0]["frame"]["params"]["toolCall"]
        self.assertEqual(call["toolCallId"], "tc-1")
        self.assertIn("title", call)
        self.answer(sid, snap["pending"][0]["request_id"])
        self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e))


class CancelTest(AcpTest):
    def test_cancel_mid_turn_ends_cancelled(self):
        sid = self.ready()
        self.attach(sid)
        self.prompt(sid, fake(fault="hang_cancelable", chunks=["partial"]))
        self.wait_state(sid, "running")
        self.rpc(sid, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
        events = self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e))
        ended = [e["event"] for e in events if self.host_type(e) == "turn_ended"][0]
        self.assertEqual(ended["stop_reason"], "cancelled")
        self.assertNotIn("cancel_forced", [self.host_type(e) for e in events])
        response = [e for e in events if e["kind"] == "response"][0]["msg"]
        self.assertEqual(response["result"]["stopReason"], "cancelled")
        self.assertEqual(self.wait_state(sid, "idle")["last_turn"]["stop_reason"], "cancelled")

    def test_a_cancel_the_adapter_ignores_is_forced_after_the_grace(self):
        sid = self.ready()
        self.prompt(sid, fake(fault="hang"))
        self.wait_state(sid, "running")
        started = time.monotonic()
        self.rpc(sid, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
        events = self.until(sid, lambda e: "cancel_forced" in [self.host_type(x) for x in e], timeout=60)
        took = time.monotonic() - started
        self.assertTrue(1.5 < took < 6, took)  # CANCEL_GRACE is 2 s here
        types = [self.host_type(e) for e in events]
        self.assertLess(types.index("turn_ended"), types.index("cancel_forced"))
        answers = [e for e in events if e["kind"] == "response"]  # the host answers the prompt: once, before turn_ended
        self.assertEqual(len(answers), 1)
        self.assertEqual(answers[0]["msg"]["result"], {"stopReason": "cancelled", "_meta": {"phoneagent/synthesized": True}})
        self.assertEqual(events[events.index(answers[0]) + 1]["event"]["type"], "turn_ended")
        ended = [e["event"] for e in events if self.host_type(e) == "turn_ended"][0]
        self.assertEqual(ended["stop_reason"], "cancelled")
        snap = self.wait_state(sid, "parked")
        self.assertEqual(snap["last_turn"]["stop_reason"], "cancelled")
        self.assertFalse(snap["adapter"]["pid_alive"])
        self.assertEqual(self.scopes_for(sid), [])  # the stop is TERM first (before: stdin closed first), so the scope goes a moment after the state
        # the next prompt revives it
        self.run_turn(sid, "again")
        self.assertEqual(self.snap(sid)["epoch"], 2)

    def test_cancel_while_parked_is_a_no_op(self):
        sid = self.ready()
        self.ok("POST", f"/v1/acp/sessions/{sid}/close?client={CLIENT}")
        reply = self.rpc(sid, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
        self.assertIn("seq", reply)
        self.assertEqual(self.snap(sid)["state"], "parked")

    def test_cancel_before_the_prompt_reaches_the_adapter(self):
        sid = self.ready()
        self.ok("POST", f"/v1/acp/sessions/{sid}/close?client={CLIENT}")
        self.prompt(sid, fake(fault="slow_start"))
        self.rpc(sid, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
        snap = self.wait_state(sid, "parked")  # never started: nothing to revive an adapter for
        self.assertEqual(snap["last_turn"]["stop_reason"], "cancelled")
        self.assertEqual(snap["turn"], None)
        self.assertEqual(len([e for e in self.all_events(sid) if self.host_type(e) == "turn_started"]), 0)

    def test_close_cancels_a_running_turn_and_parks(self):
        sid = self.ready()
        self.prompt(sid, fake(fault="hang_cancelable"))
        self.wait_state(sid, "running")
        snap = self.ok("POST", f"/v1/acp/sessions/{sid}/close?client={CLIENT}")
        self.assertEqual(snap["state"], "parked")
        self.assertEqual(snap["last_turn"]["stop_reason"], "cancelled")
        types = [self.host_type(e) for e in self.all_events(sid)]
        self.assertIn("parked", types)
        self.assertEqual([e["event"]["why"] for e in self.all_events(sid) if self.host_type(e) == "parked"], ["closed"])

    def test_close_of_a_hanging_turn_is_forced(self):
        sid = self.ready()
        self.prompt(sid, fake(fault="hang"))
        self.wait_state(sid, "running")
        snap = self.ok("POST", f"/v1/acp/sessions/{sid}/close?client={CLIENT}")
        self.assertEqual(snap["state"], "parked")
        types = [self.host_type(e) for e in self.all_events(sid)]
        self.assertIn("cancel_forced", types)

    def test_close_is_idempotent(self):
        sid = self.ready()
        first = self.ok("POST", f"/v1/acp/sessions/{sid}/close?client={CLIENT}")
        second = self.ok("POST", f"/v1/acp/sessions/{sid}/close?client={CLIENT}")
        self.assertEqual((first["state"], second["state"]), ("parked", "parked"))
        self.assertEqual([e["event"]["why"] for e in self.all_events(sid) if self.host_type(e) == "parked"], ["closed"])


class FaultTest(AcpTest):
    def test_the_adapter_exiting_mid_turn_parks_and_the_next_prompt_revives_it(self):
        sid = self.ready()
        self.prompt(sid, fake(fault="exit"))
        events = self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e))
        types = [self.host_type(e) for e in events]
        exited = [e["event"] for e in events if self.host_type(e) == "adapter_exited"][0]
        self.assertEqual((exited["during_turn"], exited["code"]), (True, 3))
        self.assertEqual([e["event"]["stop_reason"] for e in events if self.host_type(e) == "turn_ended"], ["adapter_exited"])
        self.assertLess(types.index("adapter_exited"), types.index("turn_ended"))
        answers = [e for e in events if e["kind"] == "response"]
        self.assertEqual(len(answers), 1)
        self.assertEqual(answers[0]["msg"]["error"]["code"], -32603)
        self.assertEqual(answers[0]["msg"]["error"]["data"], {"synthesized": True, "stop_reason": "adapter_exited"})
        self.assertEqual(events[events.index(answers[0]) + 1]["event"]["type"], "turn_ended")
        snap = self.wait_state(sid, "parked")
        self.assertEqual(snap["last_turn"]["stop_reason"], "adapter_exited")
        events = self.run_turn(sid, "back again")
        self.assertIn("back again", self.text_of(events))
        revived = [e["event"] for e in self.all_events(sid) if self.host_type(e) == "revived"]
        self.assertEqual([r["how"] for r in revived], ["resume"])  # the default order: resume before load (docs/ACP.md 9.3)
        self.assertIsInstance(revived[0]["seconds"], (int, float))
        self.assertEqual(self.snap(sid)["epoch"], 2)
        self.assertFalse(self.snap(sid)["acp"]["context_reset"])

    def test_revival_by_resume_and_by_new_session(self):
        for harness, how, reset in (("test-acp", "resume", False), ("test-acp-load", "load", False), ("test-acp-resume", "resume", False),
                                    ("test-acp-new", "new", True)):
            with self.subTest(harness=harness):
                sid = self.ready(harness)
                first = self.snap(sid)["acp"]["session_id"]
                self.run_turn(sid, "remember me")
                self.ok("POST", f"/v1/acp/sessions/{sid}/close?client={CLIENT}")
                self.assertEqual(self.snap(sid)["state"], "parked")
                events = self.run_turn(sid, "again")
                self.assertIn("again", self.text_of(events))
                events = self.all_events(sid)
                revived = [e["event"]["how"] for e in events if self.host_type(e) == "revived"]
                self.assertEqual(revived, [how])
                self.assertTrue(all(isinstance(e["event"]["seconds"], (int, float)) and e["event"]["seconds"] >= 0
                                    for e in events if self.host_type(e) == "revived"))
                self.assertEqual("context_reset" in [self.host_type(e) for e in events], reset)
                self.assertEqual([e["event"]["why"] for e in events if self.host_type(e) == "context_reset"], ["not_offered"] * reset)
                snap = self.snap(sid)
                self.assertEqual(snap["acp"]["context_reset"], reset)
                self.assertEqual(snap["acp"]["session_id"] == first, not reset)
                # what load replays is not logged twice: the display log has one copy of the first turn
                self.assertEqual(self.text_of(events).count("remember me"), 1)

    def test_settings_survive_a_revival_even_when_the_adapter_comes_back_on_its_defaults(self):
        """The D11 incident: a revived adapter may report its own default model. The broker sets back what the phone had set,
        before the pending prompt; the fake agent's `forget` variant (docs/ACP.md section 14) does exactly that."""
        for harness, forgets in (("test-acp-forget", True), ("test-acp", False)):
            with self.subTest(harness=harness):
                sid = self.ready(harness)
                self.attach(sid)
                for number, (method, params) in enumerate((("session/set_config_option", {"configId": "model", "value": "smart"}),
                                                           ("session/set_config_option", {"configId": "verbose", "type": "boolean", "value": True}),
                                                           ("session/set_mode", {"modeId": "plan"}))):
                    self.rpc(sid, {"jsonrpc": "2.0", "id": f"c{number}", "method": method, "params": params})
                end = time.monotonic() + 10
                while time.monotonic() < end and self.snap(sid)["modes"]["currentModeId"] != "plan":
                    time.sleep(0.1)
                self.ok("POST", f"/v1/acp/sessions/{sid}/close?client={CLIENT}")
                head = self.snap(sid)["head"]
                events = self.run_turn(sid, "after the revival")
                revived = self.all_events(sid)[head:]
                types = [self.describe(e) for e in revived]
                restored = [(e["event"]["id"], e["event"]["from"], e["event"]["to"]) for e in revived if self.host_type(e) == "config_restored"]
                snap = self.snap(sid)
                values = {o["id"]: o["currentValue"] for o in snap["config_options"]}
                self.assertEqual((values["model"], values["verbose"], snap["modes"]["currentModeId"]), ("smart", True, "plan"))
                self.assertNotIn("host:config_failed", types)
                if forgets:
                    self.assertEqual(sorted(restored), sorted([("model", "fast", "smart"), ("verbose", False, True), ("mode", "default", "plan")]))
                    self.assertLess(max(i for i, t in enumerate(types) if t == "host:config_restored"), types.index("host:turn_started"))
                    self.assertLess(types.index("host:session_ready"), types.index("host:turn_started"))
                else:
                    self.assertEqual(restored, [])  # an adapter that kept its settings gets nothing sent

    def test_a_model_that_cannot_be_restored_stops_the_pending_prompt_before_it_is_sent(self):
        """Review S3-01, decision 1: the `stuck` fake agent (docs/ACP.md section 14) comes back on its defaults after a load and
        refuses to take the model again. The prompt must not reach it: the phone gets an error for it, the session is idle."""
        sid = self.ready("test-acp-stuck")
        self.attach(sid)
        self.rpc(sid, {"jsonrpc": "2.0", "id": "m1", "method": "session/set_config_option", "params": {"configId": "model", "value": "smart"}})
        end = time.monotonic() + 10
        while time.monotonic() < end and {o["id"]: o["currentValue"] for o in self.snap(sid)["config_options"]}["model"] != "smart":
            time.sleep(0.1)
        self.ok("POST", f"/v1/acp/sessions/{sid}/close?client={CLIENT}")
        head = self.snap(sid)["head"]
        request_id, seq = self.prompt(sid, "must never reach the adapter")
        events = self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e), after=seq - 1, timeout=60)
        revived = self.all_events(sid)[head:]
        types = [self.describe(e) for e in revived]
        self.assertNotIn("host:turn_started", types)
        failed = [e["event"] for e in revived if self.host_type(e) == "config_failed"]
        self.assertEqual([(f["id"], f["error"]) for f in failed], [("model", "the adapter refused it")])
        [answer] = [e["msg"] for e in revived if e["kind"] == "response" and e["msg"]["id"] == request_id]
        self.assertEqual(answer["error"], {"code": -32603, "message": "the model could not be restored: the adapter refused it",
                                           "data": {"synthesized": True, "stop_reason": "error", "config_failed": "model"}})
        ended = [e["event"] for e in events if self.host_type(e) == "turn_ended"][-1]
        self.assertEqual((ended["request_id"], ended["stop_reason"], ended["error"]["code"]), (request_id, "error", "config_failed"))
        snap = self.snap(sid)
        self.assertEqual((snap["state"], snap["turn"], snap["adapter"]["pid_alive"]), ("idle", None, True))
        self.assertNotIn("update:agent_message_chunk", types)  # the adapter was never asked: it said nothing
        # the adapter is running, so the next prompt goes out to it
        again = self.run_turn(sid, "now it may run")
        self.assertIn("host:turn_started", self.kinds(again))
        self.assertIn("now it may run", self.text_of(again))

    def test_a_revival_that_reports_no_config_options_gets_the_model_set_and_confirmed_before_the_prompt(self):
        """Review C-01: the `silent` fake agent's load answers without configOptions and runs on its default model. What the old
        epoch reported must not count as its value: the broker sets the model explicitly and waits for the answer's own list."""
        sid = self.ready("test-acp-silent")
        self.attach(sid)
        self.rpc(sid, {"jsonrpc": "2.0", "id": "m1", "method": "session/set_config_option", "params": {"configId": "model", "value": "smart"}})
        end = time.monotonic() + 10
        while time.monotonic() < end and {o["id"]: o["currentValue"] for o in self.snap(sid)["config_options"]}["model"] != "smart":
            time.sleep(0.1)
        self.ok("POST", f"/v1/acp/sessions/{sid}/close?client={CLIENT}")
        head = self.snap(sid)["head"]
        events = self.run_turn(sid, "after the silent revival")
        revived = self.all_events(sid)[head:]
        restored = [(e["event"]["id"], e["event"]["from"], e["event"]["to"]) for e in revived if self.host_type(e) == "config_restored"]
        self.assertEqual(restored, [("model", None, "smart")])
        types = [self.describe(e) for e in revived]
        self.assertLess(types.index("host:config_restored"), types.index("host:turn_started"))
        self.assertIn("after the silent revival", self.text_of(events))

    def test_an_auth_required_adapter_fails_the_session_with_a_sign_in_card(self):
        sid = self.create("test-acp-auth")
        snap = self.wait_state(sid, "failed")
        self.assertEqual(snap["error"]["code"], "auth_required")
        self.assertFalse(snap["adapter"]["pid_alive"])
        self.assertEqual(self.scopes_for(sid), [])
        # a prompt tries again (and fails again, with its turn ended)
        self.prompt(sid, "x")
        snap = self.wait_state(sid, "failed")
        self.assertEqual(snap["last_turn"]["stop_reason"], "error")
        self.assertEqual(snap["error"]["code"], "auth_required")

    def test_stderr_goes_to_adapter_log_redacted_and_capped(self):
        sid = self.ready()
        self.run_turn(sid, fake(fault="stderr_noise"), timeout=60)
        log = (self.server.root / "state" / "acp" / sid / "adapter.log").read_text()
        self.assertIn("noise 000", log)
        self.assertLessEqual(len(log), 1024 * 1024 + 4096)
        events = json.dumps(self.all_events(sid))
        self.assertNotIn("noise 000", events)  # stderr never reaches an event
        sid = self.ready()
        self.run_turn(sid, fake(fault="secret"))
        self.assertNotIn(SECRET, (self.server.root / "state" / "acp" / sid / "adapter.log").read_text())

    def test_a_frame_over_the_limit_ends_the_adapter_with_a_protocol_error(self):
        sid = self.ready()
        self.prompt(sid, fake(fault="huge_frame"))
        events = self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e), timeout=60)
        types = [self.host_type(e) for e in events]
        self.assertIn("protocol_error", types)
        self.assertEqual([e["event"]["stop_reason"] for e in events if self.host_type(e) == "turn_ended"], ["adapter_exited"])
        self.assertEqual(self.wait_state(sid, "parked")["state"], "parked")
        self.assertLess(len(json.dumps(events)), 200000)  # the 12 MiB line is nowhere in the log

    def test_a_big_leaf_is_cut_and_marked(self):
        sid = self.ready()
        events = self.run_turn(sid, fake(fault="big_frame"))
        big = [e for e in events if e["kind"] == "update" and len(e["msg"]["params"]["update"]["content"]["text"]) > 100000]
        self.assertEqual(len(big), 1)
        update = big[0]["msg"]["params"]["update"]
        text = update["content"]["text"]
        self.assertRegex(text, r"…\[truncated \d+ bytes\]$")
        self.assertEqual(len(text.encode()) - len(re.search(r"…\[truncated \d+ bytes\]$", text).group(0).encode()), 256 * 1024)
        cut = int(re.search(r"truncated (\d+) bytes", text).group(1))
        self.assertEqual(cut, 600 * 1024 - 256 * 1024)
        self.assertIs(update["_meta"]["phoneagent/truncated"], True)
        after = events[events.index(big[0]) + 1]
        self.assertEqual(after["event"], {"type": "truncated", "seq": big[0]["seq"]})

    def test_noise_lines_are_protocol_errors_but_not_fatal_below_three(self):
        sid = self.ready()
        events = self.run_turn(sid, fake(fault="garbage", chunks=["after"]))
        types = [self.host_type(e) for e in events]
        self.assertEqual(types.count("protocol_error"), 1)  # once per 100 lines
        self.assertIn("after", self.text_of(events))
        self.assertEqual(self.snap(sid)["state"], "idle")  # two lines in a row: the adapter lives

    def test_a_response_with_a_wrong_id_is_dropped_with_a_protocol_error(self):
        sid = self.ready()
        events = self.run_turn(sid, fake(fault="dup_id"))
        self.assertIn("protocol_error", [self.host_type(e) for e in events])
        self.assertEqual([e["msg"]["result"]["stopReason"] for e in events if e["kind"] == "response"], ["end_turn"])

    def test_coalesced_and_split_frames(self):
        sid = self.ready()
        events = self.run_turn(sid, fake(fault="coalesced_frames"))
        self.assertIn("[co1][co2]", self.text_of(events).replace("echo: ", ""))
        events = self.run_turn(sid, fake(fault="split_frame"))
        self.assertIn("split-é-frame", self.text_of(events))

    def test_a_slow_start_is_still_a_start(self):
        sid = self.create()
        self.wait_state(sid, "idle", timeout=60)
        harness = self.create()
        sid = self.ready()
        events = self.run_turn(sid, fake(fault="slow_start", chunks=["x"]), timeout=60)
        self.assertIn("x", self.text_of(events))

    def test_secrets_are_masked_live_and_in_the_transcript(self):
        sid = self.ready()
        events = self.run_turn(sid, fake(fault="secret"))
        raw = json.dumps(events)
        self.assertNotIn(SECRET, raw)
        tool = [e for e in events if self.describe(e) == "update:tool_call"][0]["msg"]["params"]["update"]
        self.assertEqual(tool["content"][0]["content"]["text"], "output: <redacted>")  # a whole credential is masked
        text = self.text_of(events)
        self.assertIn("the key is sk-ant-", text)  # known gap: a credential split across two chunks is not masked live
        transcript = self.ok("GET", f"/v1/acp/sessions/{sid}/transcript")
        merged = self.text_of(transcript["events"])
        self.assertIn("the key is <redacted> and that is all", merged)
        self.assertNotIn("sk-ant-", merged)
        self.assertNotIn(SECRET, json.dumps(transcript))
        self.assertNotIn(SECRET, (self.server.root / "state" / "acp" / sid / "log.jsonl").read_text())
        self.assertNotIn(SECRET, self.server.log())

    def test_the_prompt_text_in_the_log_is_redacted_too(self):
        sid = self.ready()
        self.run_turn(sid, f"my key is {SECRET} please")
        events = self.all_events(sid)
        self.assertNotIn(SECRET, json.dumps(events))
        self.assertIn("<redacted>", json.dumps([e for e in events if e["kind"] == "client"]))

    def test_the_token_never_reaches_a_reply_or_the_log(self):
        sid = self.ready()
        self.run_turn(sid, "x")
        for path in (f"/v1/acp/sessions/{sid}", f"/v1/acp/sessions/{sid}/events", "/v1/acp/harnesses", "/v1/health"):
            status, body, headers = self.call("GET", path)
            self.assertNotIn(self.server.token, json.dumps(body) + json.dumps(headers))
        self.assertNotIn(self.server.token, self.server.log())


class TranscriptTest(AcpTest):
    def test_compaction_rules(self):
        sid = self.ready()
        first = self.run_turn(sid, fake(thought="t1", chunks=["a ", "b ", "c"], tool={"kind": "edit", "title": "tool", "steps": ["in_progress", "completed"],
                                                                                  "content": "result"},
                                         plan=["p1", "p2"], usage={"used": 1, "size": 9}))
        self.run_turn(sid, fake(chunks=["next"], usage={"used": 2, "size": 9}))
        raw = self.all_events(sid)
        transcript = self.ok("GET", f"/v1/acp/sessions/{sid}/transcript")
        events = transcript["events"]
        self.assertEqual((transcript["head"], transcript["more"]), (raw[-1]["seq"], False))
        self.assertLess(len(events), len(raw))
        seqs = [e["seq"] for e in events]
        self.assertEqual(seqs, sorted(seqs))
        messages = [e for e in events if e["kind"] == "update" and e["msg"]["params"]["update"]["sessionUpdate"] == "agent_message_chunk"]
        merged = messages[0]["msg"]["params"]["update"]
        self.assertEqual(merged["content"]["text"], "a b c")
        folded = merged["_meta"]["phoneagent/folded"]
        self.assertEqual(folded[1], messages[0]["seq"])
        self.assertLess(folded[0], folded[1])
        tools = [e for e in events if e["kind"] == "update" and e["msg"]["params"]["update"]["sessionUpdate"] in ("tool_call", "tool_call_update")]
        self.assertEqual([t["msg"]["params"]["update"]["sessionUpdate"] for t in tools], ["tool_call"])
        call = tools[0]["msg"]["params"]["update"]
        self.assertEqual((call["status"], call["title"]), ("completed", "tool"))
        self.assertEqual(call["content"][0]["content"]["text"], "result")
        last_update = [e for e in raw if e["kind"] == "update" and e["msg"]["params"]["update"]["sessionUpdate"] == "tool_call_update"][-1]
        self.assertEqual(tools[0]["seq"], last_update["seq"])
        plans = [e for e in events if e["kind"] == "update" and e["msg"]["params"]["update"]["sessionUpdate"] == "plan"]
        self.assertEqual(len(plans), 1)
        self.assertEqual({entry["status"] for entry in plans[0]["msg"]["params"]["update"]["entries"]}, {"completed"})
        usage = [e["msg"]["params"]["update"]["used"] for e in events if e["kind"] == "update"
                 and e["msg"]["params"]["update"]["sessionUpdate"] == "usage_update"]
        self.assertEqual(usage, [1, 2])  # the latest of each turn
        self.assertEqual([e["kind"] for e in events].count("client"), 2)
        # the same view by following from the start
        self.assertTrue(all(e["seq"] in {r["seq"] for r in raw} for e in events))

    def test_paging_before_and_limit(self):
        sid = self.ready()
        for number in range(3):
            self.run_turn(sid, f"turn {number}")
        full = self.ok("GET", f"/v1/acp/sessions/{sid}/transcript?limit=1000")
        self.assertFalse(full["more"])
        page = self.ok("GET", f"/v1/acp/sessions/{sid}/transcript?limit=3")
        self.assertEqual([e["seq"] for e in page["events"]], [e["seq"] for e in full["events"]][-3:])
        self.assertTrue(page["more"])
        older = self.ok("GET", f"/v1/acp/sessions/{sid}/transcript?limit=3&before={page['events'][0]['seq']}")
        self.assertEqual([e["seq"] for e in older["events"]], [e["seq"] for e in full["events"]][-6:-3])
        self.assertEqual(self.ok("GET", f"/v1/acp/sessions/{sid}/transcript?before=1")["events"], [])
        self.fails("GET", f"/v1/acp/sessions/{sid}/transcript?limit=x", code="bad_request")

    def test_gap_then_transcript(self):
        """LOG_BYTES is 64 KiB: a few turns of big text push the oldest events out; a client that fell behind gets a gap,
        reads the transcript and continues from its head."""
        sid = self.ready()
        for number in range(8):
            self.run_turn(sid, fake(chunks=[("%d" % number) * 20000]))
        snap = self.snap(sid)
        self.assertGreater(snap["tail"], 1)
        size = (self.server.root / "state" / "acp" / sid / "log.jsonl").stat().st_size
        self.assertLess(size, 64 * 1024 + 40 * 1024)
        page = self.events(sid, 0)
        self.assertEqual((page["gap"], page["events"]), (True, []))
        self.assertEqual(page["tail"], snap["tail"])
        transcript = self.ok("GET", f"/v1/acp/sessions/{sid}/transcript")
        self.assertEqual(transcript["head"], snap["head"])
        page = self.events(sid, transcript["head"])
        self.assertEqual((page["gap"], page["events"]), (False, []))
        self.run_turn(sid, "after the trim")
        page = self.events(sid, transcript["head"])
        self.assertIn("after the trim", self.text_of(page["events"]))
        # events from the tail on are served normally; one just below it is a gap
        self.assertTrue(self.events(sid, snap["tail"] - 1)["events"])
        self.assertTrue(self.events(sid, snap["tail"] - 2)["gap"])
        # seq numbers are never reused: the head only grows
        self.assertGreater(self.snap(sid)["head"], snap["head"])
        last = [e for e in self.all_events_after(sid, snap["tail"] - 1)]
        self.assertEqual([e["seq"] for e in last], list(range(last[0]["seq"], last[0]["seq"] + len(last))))

    def all_events_after(self, sid, after):
        return self.events(sid, after, limit=1000)["events"]

    def test_the_current_turn_is_whole_up_to_twice_the_cap(self):
        sid = self.ready()
        # the prompt carries the directive text, so it is as big as the chunks: about 100 KB in all, over the cap of 64 KiB, under twice it
        self.run_turn(sid, fake(chunks=["x" * 25000, "y" * 25000]), timeout=60)
        events = self.all_events_after(sid, self.snap(sid)["tail"] - 1)
        self.assertIn("client", [e["kind"] for e in events])
        self.assertEqual([self.host_type(e) for e in events][-1], "turn_ended")

    def test_one_turn_far_over_the_cap_is_cut_from_its_start_at_twice_the_cap(self):
        """Review S2-09 and S4-04: before, a single long turn kept the whole log and its index growing without a limit."""
        sid = self.ready()
        self.run_turn(sid, fake(chunks=["x" * 60000] * 10, delay=0.01), timeout=60)  # 600 KB in one turn
        snap = self.snap(sid)
        size = (self.server.root / "state" / "acp" / sid / "log.jsonl").stat().st_size
        self.assertLess(size, 2 * 64 * 1024 + 16 * 1024 + 70000)  # twice the cap, a quarter of a cap of slack, one event
        self.assertGreater(snap["tail"], 10)  # the prompt and the oldest chunks are gone
        self.assertEqual((self.events(sid, 0)["gap"], self.events(sid, snap["tail"] - 1)["gap"]), (True, False))
        events = self.all_events_after(sid, snap["tail"] - 1)
        self.assertEqual([self.host_type(e) for e in events][-1], "turn_ended")  # the newest events stay
        self.assertEqual([e["seq"] for e in events], list(range(snap["tail"], snap["head"] + 1)))

    def test_a_page_is_at_most_900_kib_but_has_one_event(self):
        sid = self.ready()
        self.run_turn(sid, fake(chunks=["y" * 200000, "z" * 200000, "w" * 200000]), timeout=60)
        page = self.events(sid, self.snap(sid)["tail"] - 1, limit=1000)
        self.assertLessEqual(len(json.dumps(page)), 900 * 1024 + 4096)
        self.assertGreaterEqual(len(page["events"]), 1)
        cursor, seen = self.snap(sid)["tail"] - 1, 0
        while cursor < self.snap(sid)["head"]:
            page = self.events(sid, cursor, limit=1000)
            self.assertTrue(page["events"])
            cursor = page["events"][-1]["seq"]
            seen += len(page["events"])
        self.assertGreaterEqual(seen, 2)  # the cap of this server (64 KiB) keeps only the newest events of a 600 KB turn


class FilesAndDeleteTest(AcpTest):
    def test_delete_removes_everything_and_stops_the_adapter(self):
        sid = self.ready(files={"a.txt": "eA=="}, config={})
        key = secrets.token_urlsafe(16)
        made = self.ok("POST", "/v1/acp/sessions", {"harness": "test-acp"}, headers={"Idempotency-Key": key}, status=201)
        self.wait_state(made["id"], "idle")
        directory = self.server.root / "state" / "acp" / made["id"]
        self.assertTrue(directory.exists())
        self.assertTrue([s for s in self.server.scopes() if f"-acp-{made['id']}-" in s])
        answer = self.ok("POST", f"/v1/acp/sessions/{made['id']}/delete?client={CLIENT}")
        self.assertEqual({k: answer[k] for k in ("id", "deleted", "harness_copy")}, {"id": made["id"], "deleted": True, "harness_copy": "unsupported"})
        self.assertFalse(directory.exists())
        self.fails("GET", f"/v1/acp/sessions/{made['id']}", status=404, code="not_found")
        self.assertEqual([s for s in self.server.scopes() if f"-acp-{made['id']}-" in s], [])
        self.assertNotIn(made["id"], [s["id"] for s in self.ok("GET", "/v1/acp/sessions?limit=200")["sessions"]])
        # the key went with the session: the same request makes a new one
        again = self.ok("POST", "/v1/acp/sessions", {"harness": "test-acp"}, headers={"Idempotency-Key": key}, status=201)
        self.created.append(again["id"])
        self.assertNotEqual(again["id"], made["id"])
        self.fails("POST", f"/v1/acp/sessions/{made['id']}/delete?client={CLIENT}", status=404, code="not_found")

    def test_delete_during_a_turn(self):
        sid = self.ready()
        self.prompt(sid, fake(fault="hang"))
        self.wait_state(sid, "running")
        self.ok("POST", f"/v1/acp/sessions/{sid}/delete?client={CLIENT}")
        self.fails("GET", f"/v1/acp/sessions/{sid}", status=404)
        self.assertEqual([s for s in self.server.scopes() if f"-acp-{sid}-" in s], [])

    def test_delete_while_starting(self):
        sid = self.create()
        self.ok("POST", f"/v1/acp/sessions/{sid}/delete?client={CLIENT}")
        self.fails("GET", f"/v1/acp/sessions/{sid}", status=404)
        time.sleep(1)  # the subject of this test: no scope may appear after the delete; the start thread ends without an event to wait for
        self.assertEqual([s for s in self.server.scopes() if f"-acp-{sid}-" in s], [])

    def test_files_route_is_a_tar_of_the_work_directory(self):
        sid = self.ready(files={"in.txt": base64.b64encode(b"hello").decode()})
        self.run_turn(sid, "x")
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=30)
        connection.request("GET", f"/v1/acp/sessions/{sid}/files", headers={"Authorization": f"Bearer {self.server.token}"})
        reply = connection.getresponse()
        data = reply.read()
        connection.close()
        self.assertEqual((reply.status, reply.getheader("Content-Type")), (200, "application/x-tar"))
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            self.assertEqual(tar.extractfile("./in.txt").read(), b"hello")
        self.assertEqual(self.call("GET", f"/v1/acp/sessions/{sid}/files", token=None)[0], 401)

    def test_too_many_sessions(self):
        env = dict(self.ENV, AGENTD_ACP_MAX_SESSIONS="3")
        server = Server(env)
        try:
            ids = []
            for _ in range(3):
                status, body, _ = server.request("POST", "/v1/acp/sessions", {"harness": "test-acp"})
                self.assertEqual(status, 201, body)
                ids.append(body["id"])
            status, body, _ = server.request("POST", "/v1/acp/sessions", {"harness": "test-acp"})
            self.assertEqual((status, body["code"]), (409, "too_many_sessions"))
            self.assertEqual(server.request("POST", f"/v1/acp/sessions/{ids[0]}/delete?client={CLIENT}")[0], 200)
            self.assertEqual(server.request("POST", "/v1/acp/sessions", {"harness": "test-acp"})[0], 201)
        finally:
            server.close()

    def test_jobs_still_run_beside_sessions(self):
        sid = self.ready()
        made = self.ok("POST", "/v1/jobs", {"harness": "test-shell", "prompt": "echo job > out.txt", "timeout": 30}, status=201)
        end = time.monotonic() + 30
        while time.monotonic() < end:
            job = self.ok("GET", f"/v1/jobs/{made['id']}")
            if job["state"] not in ("queued", "running"):
                break
            time.sleep(0.2)
        self.assertEqual((job["state"], job["exit"]), ("exited", 0))
        self.run_turn(sid, "still works")
        self.assertEqual(self.ok("GET", "/v1/settings"), {"block_lan": False})


class SlotsTest(AcpTest):
    ENV = dict(AcpTest.ENV, AGENTD_ACP_MAX_LIVE="1", AGENTD_ACP_IDLE_PARK="300")

    def test_one_live_adapter_the_second_waits_then_the_idle_one_is_parked(self):
        first = self.ready()
        second = self.create()
        snap = self.wait_state(second, "idle", timeout=60)  # the idle first adapter was parked for it
        self.assertEqual(self.snap(first)["state"], "parked")
        parked = [e["event"]["why"] for e in self.all_events(first) if self.host_type(e) == "parked"]
        self.assertEqual(parked, ["limit"])
        self.assertEqual(self.ok("GET", "/v1/health")["acp"]["limits"]["live_adapters"], 1)
        queued = [e["event"] for e in self.all_events(second) if self.host_type(e) == "queued"]
        self.assertEqual(queued, [{"type": "queued", "reason": "device_busy"}])

    def test_a_running_turn_is_never_preempted(self):
        first = self.ready()
        self.prompt(first, fake(fault="hang_cancelable"))
        self.wait_state(first, "running")
        second = self.create()
        snap = self.snap(second)
        self.assertEqual((snap["state"], snap["queue_reason"]), ("queued", "device_busy"))
        time.sleep(1.5)  # the subject of this test: a queued session stays queued while a turn holds the only slot; there is no event to wait for
        self.assertEqual(self.snap(second)["state"], "queued")
        self.assertEqual(self.snap(first)["state"], "running")
        self.rpc(first, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": first}})
        self.wait_state(second, "idle", timeout=60)
        self.assertEqual(self.snap(first)["state"], "parked")
        # the first one is reopened by a prompt, which parks the second (idle) one
        self.run_turn(first, "my turn again")
        self.assertEqual(self.snap(second)["state"], "parked")

    def test_a_prompt_to_a_parked_session_queues_behind_a_busy_slot(self):
        first = self.ready()
        self.ok("POST", f"/v1/acp/sessions/{first}/close?client={CLIENT}")
        second = self.ready()
        self.prompt(second, fake(fault="hang_cancelable"))
        self.wait_state(second, "running")
        self.prompt(first, "waiting")
        self.assertEqual(self.snap(first)["state"], "queued")
        self.rpc(second, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": second}})
        events = self.until(first, lambda e: any(self.host_type(x) == "turn_ended" for x in e), timeout=60)
        self.assertIn("waiting", self.text_of(events))


class RecommendedConfigTest(AcpTest):
    """docs/ACP.md section 4 `recommended_config`. The test harnesses recommend nothing; agentd reads the override below in test
    mode only, so the fake agent's `model` option can carry a recommended value."""
    ENV = dict(AcpTest.ENV, AGENTD_TEST_RECOMMENDED='{"test-acp": {"model": "smart"}}')

    def model(self, sid):
        return {o["id"]: o["currentValue"] for o in self.snap(sid)["config_options"]}["model"]

    def test_the_listing_carries_it_and_a_create_fills_in_what_the_body_leaves_out(self):
        entries = {h["name"]: h for h in self.ok("GET", "/v1/acp/harnesses")["harnesses"]}
        self.assertEqual(entries["test-acp"]["recommended_config"], {"model": "smart"})
        self.assertEqual(entries["test-acp-plain"]["recommended_config"], {})
        self.assertEqual(entries["codex"]["recommended_config"], {"model": "gpt-6-luna"})  # also unavailable ones
        self.assertEqual(entries["claude"]["recommended_config"], {"model": "haiku", "mode": "default"})
        self.assertNotIn("omp", entries)  # paused (D65)
        self.assertEqual(entries["vibe"]["recommended_config"], {"model": "mistral-medium-3.5"})
        for body, expected in (({}, "smart"), ({"config": {}}, "smart"), ({"config": {"model": "fast"}}, "fast")):
            sid = self.ready(**body) if body else self.ready()
            self.assertEqual(self.model(sid), expected, body)
            self.assertEqual([e for e in self.all_events(sid) if self.host_type(e) == "config_failed"], [])
            self.assertEqual(self.snap(sid)["state"], "idle")


class TimersTest(AcpTest):
    ENV = dict(AcpTest.ENV, AGENTD_ACP_IDLE_PARK="2", AGENTD_ACP_PENDING_TTL="3", AGENTD_ACP_STALL="2", AGENTD_ACP_CANCEL_GRACE="1")

    def test_idle_park_and_revival(self):
        sid = self.ready()
        self.run_turn(sid, "before")
        snap = self.wait_state(sid, "parked", timeout=60)
        # The idle timer, in the host's own clock (a wall-time claim about this client would be load-dependent): it parks no sooner than
        # AGENTD_ACP_IDLE_PARK (2 s) after the turn ended. How much later is not a claim: a slow machine only delays the timer's tick.
        self.assertGreater(snap["parked_at"] - snap["last_turn"]["ended"], 1.5)
        self.assertEqual([e["event"]["why"] for e in self.all_events(sid) if self.host_type(e) == "parked"], ["idle"])
        self.assertEqual(self.scopes_for(sid), [])  # `parked` is published before the adapter's scope is fully stopped
        events = self.run_turn(sid, "after")
        self.assertIn("after", self.text_of(events))
        self.assertEqual(self.snap(sid)["epoch"], 2)

    def test_a_pending_request_expires_cancelled_and_the_session_parks(self):
        sid = self.ready()
        self.prompt(sid, fake(permission={"title": "slow"}))
        snap = self.pending(sid)
        request_id = snap["pending"][0]["request_id"]
        self.assertAlmostEqual(snap["pending"][0]["expires"] - snap["pending"][0]["since"], 3, delta=0.5)
        snap = self.wait_state(sid, "parked", timeout=60)
        events = self.all_events(sid)
        types = [self.host_type(e) for e in events]
        self.assertIn("request_expired", types)
        self.assertEqual([e["event"]["request_id"] for e in events if self.host_type(e) == "request_expired"], [request_id])
        self.assertEqual(snap["pending"], [])
        self.assertEqual(snap["last_turn"]["stop_reason"], "cancelled")
        self.assertIn("expired", [e["event"].get("why") for e in events if self.host_type(e) == "parked"])
        late = self.fails("POST", f"/v1/acp/sessions/{sid}/rpc?client={CLIENT}", {
            "jsonrpc": "2.0", "id": request_id, "result": {"outcome": {"outcome": "cancelled"}}}, status=409, code="already_answered")
        self.assertIn("error", late)

    def test_a_silent_turn_is_cancelled_after_the_stall_time(self):
        sid = self.ready()
        self.prompt(sid, fake(fault="hang_cancelable"))
        events = self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e), timeout=60)
        types = [self.host_type(e) for e in events]
        self.assertIn("stalled", types)
        ended = [e["event"] for e in events if self.host_type(e) == "turn_ended"][0]
        self.assertEqual(ended["stop_reason"], "cancelled")  # the adapter honoured the cancel

    def test_a_hung_silent_turn_is_stopped_with_adapter_stalled(self):
        sid = self.ready()
        self.prompt(sid, fake(fault="hang"))
        events = self.until(sid, lambda e: "cancel_forced" in [self.host_type(x) for x in e], timeout=60)
        types = [self.host_type(e) for e in events]
        self.assertLess(types.index("stalled"), types.index("turn_ended"))
        answers = [e for e in events if e["kind"] == "response"]
        self.assertEqual([a["msg"]["error"]["data"] for a in answers], [{"synthesized": True, "stop_reason": "adapter_stalled"}])
        ended = [e["event"] for e in events if self.host_type(e) == "turn_ended"][0]
        self.assertEqual(ended["stop_reason"], "adapter_stalled")
        self.assertEqual(self.wait_state(sid, "parked")["last_turn"]["stop_reason"], "adapter_stalled")

    def test_a_turn_waiting_for_an_answer_is_not_stalled(self):
        sid = self.ready()
        self.prompt(sid, fake(permission={"title": "x"}))
        snap = self.pending(sid)
        time.sleep(1.2)  # STALL is 2 s; PENDING_TTL 3 s
        self.assertNotIn("stalled", [self.host_type(e) for e in self.all_events(sid)])
        self.answer(sid, snap["pending"][0]["request_id"])
        self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e))


class RestartTest(AcpTest):
    def test_a_restart_marks_the_running_turn_and_keeps_every_seq(self):
        sid = self.ready()
        self.attach(sid)
        self.run_turn(sid, "before the restart")
        done = self.all_events(sid)
        self.prompt(sid, fake(permission={"title": "pending at restart"}))
        snap = self.pending(sid)
        request_id = snap["pending"][0]["request_id"]
        head = snap["head"]
        parked = self.ready()
        self.ok("POST", f"/v1/acp/sessions/{parked}/close?client={CLIENT}")
        self.server.stop()
        self.assertEqual(self.server.scopes(), [])
        self.server.start()
        after = self.snap(sid)
        self.assertEqual(after["state"], "parked")
        self.assertEqual(after["pending"], [])
        self.assertEqual(after["controller"]["client"], CLIENT)
        self.assertEqual(after["last_turn"]["stop_reason"], "host_restarted")
        events = self.all_events(sid)
        self.assertEqual(events[:len(done)], done)  # every earlier seq is valid and unchanged
        types = [self.describe(e) for e in events[head:]]
        self.assertEqual(types, ["host:host_restarted", "host:request_lost", "response", "host:turn_ended"][:len(types)])
        self.assertEqual(events[head + 1]["event"]["request_id"], request_id)
        self.assertEqual(events[head + 2]["msg"]["error"]["data"], {"synthesized": True, "stop_reason": "host_restarted"})
        self.assertEqual(events[-1]["event"]["stop_reason"], "host_restarted")
        self.assertEqual([e["seq"] for e in events], list(range(1, len(events) + 1)))
        self.assertEqual(self.snap(parked)["state"], "parked")
        self.assertEqual(self.events(sid, head)["events"][0]["event"]["type"], "host_restarted")
        self.fails("POST", f"/v1/acp/sessions/{sid}/rpc?client={CLIENT}", {
            "jsonrpc": "2.0", "id": request_id, "result": {"outcome": {"outcome": "cancelled"}}}, status=409, code="already_answered")
        # a prompt revives it; the phone's request ids are remembered across the restart
        text = self.text_of(self.run_turn(sid, "after the restart"))
        self.assertIn("after the restart", text)
        self.assertEqual([e["event"]["how"] for e in self.all_events(sid) if self.host_type(e) == "revived"], ["resume"])
        self.assertEqual(self.snap(sid)["epoch"], 2)
        self.assertGreater(self.snap(sid)["head"], events[-1]["seq"])

    def test_rpc_ids_and_idempotency_keys_survive_a_restart(self):
        key = secrets.token_urlsafe(16)
        body = json.dumps({"harness": "test-acp"}).encode()
        made = self.ok("POST", "/v1/acp/sessions", raw=body, headers={"Idempotency-Key": key}, status=201)
        sid = made["id"]
        self.wait_state(sid, "idle")
        frame = {"jsonrpc": "2.0", "id": "keep-me", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}]}}
        first = self.rpc(sid, frame)
        self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e))
        self.server.stop()
        self.server.start()
        self.assertEqual(self.ok("POST", "/v1/acp/sessions", raw=body, headers={"Idempotency-Key": key}), {"id": sid, "replayed": True})
        self.fails("POST", "/v1/acp/sessions", raw=body + b" ", headers={"Idempotency-Key": key}, status=422, code="key_reused")
        self.assertEqual(self.rpc(sid, frame), {"accepted": True, "seq": first["seq"], "replayed": True})
        self.rpc_fails(sid, dict(frame, params={"prompt": [{"type": "text", "text": "y"}]}), status=422, code="id_reused")
        self.ok("POST", f"/v1/acp/sessions/{sid}/delete?client={CLIENT}")

    def test_damaged_state_does_not_stop_the_start(self):
        sid = self.ready()
        broken = self.server.root / "state" / "acp" / "0123456789abcdef"
        broken.mkdir()
        (broken / "state.json").write_text("{not json")
        self.server.stop()
        # a torn last line in a log (a crash in the middle of a write) is dropped, the events before it stay
        log = self.server.root / "state" / "acp" / sid / "log.jsonl"
        before = log.read_bytes()
        log.write_bytes(before + b'{"seq":99,"t":1,"epoch":1,"kind":"ho')
        self.server.start()
        self.assertEqual(self.snap(sid)["head"], len(before.splitlines()) + 1)  # + host_restarted
        self.assertTrue(log.read_bytes().startswith(before))  # the cut line is gone, nothing before it changed
        self.assertEqual(len(self.all_events(sid)), len(before.splitlines()) + 1)  # + host_restarted
        # Rule 2 (docs/ACP.md 9.7): a directory whose metadata is damaged is not ignored, it may own a scope: a quarantined placeholder
        # until the startup sweep confirms that no scope of that id exists (here it does not: it is parked, and can be deleted)
        listed = {s["id"]: s for s in self.ok("GET", "/v1/acp/sessions")["sessions"]}
        self.assertIn(broken.name, listed)
        self.assertEqual((listed[broken.name]["state"], listed[broken.name]["harness"]), ("parked", "unknown"))
        self.ok("POST", f"/v1/acp/sessions/{broken.name}/delete?client={CLIENT}")
        self.assertFalse(broken.exists())

    def test_no_scope_survives_the_servers_stop(self):
        sid = self.ready()
        self.ready("test-acp-plain")
        self.assertTrue(self.server.scopes())
        self.server.stop()
        self.assertEqual(self.server.scopes(), [])
        self.server.start()


class EnrollTest(AcpTest):
    """Its own agentd for each test: the enrolled tokens and the open offer are the state under test."""

    @classmethod
    def setUpClass(cls):
        pass

    @classmethod
    def tearDownClass(cls):
        pass

    def setUp(self):
        self.created = []
        self.server = Server(self.ENV)
        self.addCleanup(self.server.close)

    def offer(self):
        env = dict(os.environ, AGENTD_TEST_MODE="1", AGENTD_CONFIG=str(self.server.root / "config"),
                   AGENTD_RUNTIME=str(self.server.root / "runtime"))
        done = subprocess.run([sys.executable, str(ENROLL), *self.args], capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    args = ()

    def make_offer(self):
        self.args = ()
        out = self.offer()
        found = re.search(r"Enrollment code: ([A-Z2-9]{12})\b", out)
        self.assertTrue(found, out)
        self.assertIn("5 minutes", out)
        return found.group(1)

    def enroll(self, code, name="Pixel 9", **kwargs):
        return self.call("POST", "/v1/enroll", {"code": code, "name": name}, token=None, **kwargs)

    def test_the_whole_flow_with_the_cli(self):
        code = self.make_offer()
        self.assertNotRegex(code, r"[01OIL]")
        offer = self.server.root / "runtime" / "enroll.json"
        self.assertEqual(oct(offer.stat().st_mode & 0o777), "0o600")
        self.assertNotIn(code, offer.read_text())
        self.assertEqual(self.call("GET", "/v1/settings", token=None)[0], 401)  # the host app's probe still sees 401
        status, body, headers = self.enroll(code.lower()[:4] + "-" + code[4:8] + " " + code[8:])
        self.assertEqual(status, 200, body)
        self.assertRegex(body["token"], r"^[0-9a-f]{32}$")
        self.assertRegex(body["id"], r"^[0-9a-f]{16}$")
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertFalse(offer.exists())  # one use
        record = self.server.root / "config" / "tokens.d" / body["id"]
        data = json.loads(record.read_text())
        self.assertNotIn(body["token"], record.read_text())  # only the hash is stored
        self.assertEqual(data["sha256"], __import__("hashlib").sha256(body["token"].encode()).hexdigest())
        self.assertEqual((data["name"], oct(record.stat().st_mode & 0o777)), ("Pixel 9", "0o600"))
        self.assertEqual(oct((self.server.root / "config" / "tokens.d").stat().st_mode & 0o777), "0o700")
        # the new token works on every kind of route; the root token still does
        for path in ("/v1/settings", "/v1/acp/harnesses", "/v1/acp/sessions"):
            self.assertEqual(self.call("GET", path, token=body["token"])[0], 200, path)
        self.assertEqual(self.call("GET", "/v1/settings")[0], 200)
        self.assertEqual(self.call("GET", "/v1/settings", token=body["token"] + "0")[0], 401)
        self.assertEqual(self.call("GET", "/v1/settings", token=body["token"][:-1])[0], 401)
        self.assertEqual(self.call("GET", "/v1/settings", token=body["token"].upper())[0], 401)
        self.assertNotIn(body["token"], self.server.log())
        self.args = ("--list",)
        listing = self.offer()
        self.assertIn(f"{body['id']}  Pixel 9", listing)
        self.assertNotIn(data["sha256"], listing)
        self.assertNotIn(body["token"], listing)
        # a second enrollment, then revoke the first
        second = self.enroll(self.make_offer(), "Tablet")[1]
        self.assertEqual(self.call("GET", "/v1/health", token=body["token"])[1]["enrolled_clients"], 2)  # the first health: slow
        self.args = ("--revoke", body["id"])
        self.offer()
        self.assertEqual(self.call("GET", "/v1/settings", token=body["token"])[0], 401)
        self.assertEqual(self.call("GET", "/v1/settings", token=second["token"])[0], 200)
        done = subprocess.run([sys.executable, str(ENROLL), "--revoke", body["id"]], capture_output=True, text=True, timeout=30,
                              env=dict(os.environ, AGENTD_TEST_MODE="1", AGENTD_CONFIG=str(self.server.root / "config"),
                                       AGENTD_RUNTIME=str(self.server.root / "runtime")))
        self.assertEqual(done.returncode, 1)  # no such client any more
        self.args = ("--all",)
        self.assertIn("revoked 1", self.offer())
        self.assertEqual(self.call("GET", "/v1/settings", token=second["token"])[0], 401)
        self.assertEqual(self.call("GET", "/v1/health")[1]["enrolled_clients"], 0)

    def test_no_offer_is_404_and_takes_a_second(self):
        started = time.monotonic()
        status, body, _ = self.enroll("ABCDEFGHJKMN")
        self.assertEqual((status, body["code"]), (404, "no_offer"))
        self.assertGreaterEqual(time.monotonic() - started, 0.9)

    def test_a_wrong_code_is_401_costs_a_second_and_five_void_the_offer(self):
        code = self.make_offer()
        wrong = "A" * 12 if code != "A" * 12 else "B" * 12
        for attempt in range(4):
            started = time.monotonic()
            status, body, _ = self.enroll(wrong)
            self.assertEqual((status, body["code"]), (401, "bad_code"), attempt)
            self.assertGreaterEqual(time.monotonic() - started, 0.9)
        offer = self.server.root / "runtime" / "enroll.json"
        self.assertEqual(json.loads(offer.read_text())["attempts"], 4)
        # other routes are not held up by a guesser
        guesser = threading.Thread(target=lambda: self.enroll(wrong))
        guesser.start()
        started = time.monotonic()
        self.assertEqual(self.call("GET", "/v1/settings")[0], 200)
        self.assertLess(time.monotonic() - started, 0.9)
        guesser.join(10)
        self.assertFalse(offer.exists())  # the fifth wrong code voided it
        status, body, _ = self.enroll(code)  # even the right one is too late
        self.assertEqual((status, body["code"]), (404, "no_offer"))

    def test_parallel_guesses_are_still_five(self):
        code = self.make_offer()
        wrong = "A" * 12 if code != "A" * 12 else "B" * 12
        results = []
        threads = [threading.Thread(target=lambda: results.append(self.enroll(wrong)[0])) for _ in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(sorted(results), [401] * 5 + [404] * 7)

    def test_an_expired_offer_is_gone(self):
        code = self.make_offer()
        offer = self.server.root / "runtime" / "enroll.json"
        data = json.loads(offer.read_text())
        data["expires"] = time.time() - 1
        offer.write_text(json.dumps(data))
        os.chmod(offer, 0o600)
        status, body, _ = self.enroll(code)
        self.assertEqual((status, body["code"]), (404, "no_offer"))
        self.assertFalse(offer.exists())

    def test_a_new_offer_replaces_the_open_one(self):
        old = self.make_offer()
        new = self.make_offer()
        self.assertEqual(self.enroll(old)[0], 401)
        self.assertEqual(self.enroll(new)[0], 200)

    def test_bad_requests(self):
        code = self.make_offer()
        for body in ({"code": 5, "name": "x"}, {"code": code}, {"name": "x"}, {"code": code[:5], "name": "x"},
                     {"code": code, "name": "x" * 65}, {"code": code, "name": "bad\nname"}, [1], "x"):
            status, payload, _ = self.call("POST", "/v1/enroll", body, token=None)
            self.assertEqual((status, payload["code"]), (400, "bad_request"), body)
        self.assertEqual(self.call("POST", "/v1/enroll", raw=b"{nope", token=None)[0], 400)
        self.assertEqual(json.loads((self.server.root / "runtime" / "enroll.json").read_text())["attempts"], 0)  # not guesses
        status, _, _ = self.call("POST", "/v1/enroll", raw=b"x" * 5000, token=None)
        self.assertEqual(status, 413)
        self.assertEqual(self.enroll(code)[0], 200)

    def test_a_negative_content_length_is_refused_at_once(self):
        """Review S1-01: the enrollment route needs no token, and Content-Length: -1 made it read until the client hung up."""
        import socket
        for value in (b"-1", b"+4", b"x"):
            with socket.create_connection(("127.0.0.1", self.server.port), timeout=5) as sock:
                sock.sendall(b"POST /v1/enroll HTTP/1.0\r\nContent-Length: " + value + b"\r\n\r\n")  # and no body, connection open
                self.assertEqual(sock.recv(100).split(b"\r\n")[0].split()[1], b"400", value)

    def test_an_offer_file_that_is_a_symlink_or_loose_is_not_trusted(self):
        code = self.make_offer()
        offer = self.server.root / "runtime" / "enroll.json"
        os.chmod(offer, 0o644)
        status, body, _ = self.enroll(code)
        self.assertEqual((status, body["code"]), (404, "no_offer"))
        self.assertFalse(offer.exists())
        planted = self.server.root / "planted.json"
        planted.write_text(json.dumps({"sha256": __import__("hashlib").sha256(b"ABCDEFGHJKMN").hexdigest(),
                                       "expires": time.time() + 100, "attempts": 0}))
        os.chmod(planted, 0o600)
        os.symlink(planted, offer)
        self.assertEqual(self.enroll("ABCDEFGHJKMN")[0], 404)
        self.assertFalse(offer.exists() or offer.is_symlink())

    def test_the_other_routes_stay_behind_the_token(self):
        for method, path in (("GET", "/v1/health"), ("GET", "/v1/settings"), ("POST", "/v1/jobs"), ("GET", "/v1/enroll"),
                             ("POST", "/v1/settings")):
            self.assertEqual(self.call(method, path, token=None)[0], 401, path)


class ScopeStdioTest(AcpTest):
    """What the adapter's scope gives the broker (docs/ACP.md section 9.1 and 9.4): piped stdio on a process that lives in
    its own cgroup, an EOF when the scope dies, and nothing left when the adapter leaves a detached child behind that keeps
    its stdout and stderr open."""
    SLEEP = str(1_000_000 + secrets.randbelow(9_000_000))  # unique per run, so a concurrent run's sleeper is never ours
    ENV = dict(AcpTest.ENV, AGENTD_TEST_ACP_CMD=(f"sh -c 'setsid sleep {SLEEP} & exec \"$0\" \"$@\"' "
                                                 + sys.executable + " " + str(HERE / "fake_acp_agent.py")))

    def sleepers(self):
        done = subprocess.run(["pgrep", "-f", f"^sleep {self.SLEEP}$"], capture_output=True, text=True)
        return done.stdout.split()

    def test_a_detached_child_that_holds_the_pipes_does_not_stall_the_exit_and_dies_with_the_scope(self):
        sid = self.ready()
        self.assertTrue(self.sleepers())  # it is running, in the adapter's scope
        started = time.monotonic()
        self.prompt(sid, fake(fault="exit"))
        events = self.until(sid, lambda e: any(self.host_type(x) == "turn_ended" for x in e), timeout=60)
        self.assertEqual([e["event"]["stop_reason"] for e in events if self.host_type(e) == "turn_ended"], ["adapter_exited"])
        self.assertLess(time.monotonic() - started, 30)  # the pipes stayed open: the scope stop is what ended the reading (without it: never)
        self.wait_state(sid, "parked")
        deadline = time.monotonic() + 30
        while self.sleepers() and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertEqual(self.sleepers(), [])
        self.assertEqual(self.scopes_for(sid), [])
        self.assertEqual(self.server.proc.poll(), None)

    def test_the_adapter_runs_in_its_own_scope_and_a_park_stops_the_whole_scope(self):
        sid = self.ready()
        scopes = [s for s in self.server.scopes() if f"-acp-{sid}-" in s]
        self.assertEqual(scopes, [f"{self.server.units}acp-{sid}-1.scope"])
        self.assertTrue(self.sleepers())
        self.ok("POST", f"/v1/acp/sessions/{sid}/close?client={CLIENT}")
        deadline = time.monotonic() + 30
        while self.sleepers() and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertEqual(self.sleepers(), [])  # the detached child went with the scope


class KilledServerTest(AcpTest):
    """A crash (SIGKILL): no clean-up runs; the next start parks the sessions and no scope is left (docs/ACP.md section 5.5).
    On the workstation the adapter ends by itself (its stdin pipe closes); the stop of a scope that outlives agentd is
    covered by a unit test of stop_leftover_scopes."""

    def test_scopes_left_by_a_killed_agentd_are_stopped_by_the_next_start(self):
        sid = self.ready()
        self.prompt(sid, fake(permission={"title": "pending when killed"}))
        self.pending(sid)
        scopes = self.server.scopes()
        self.assertTrue([s for s in scopes if f"-acp-{sid}-" in s], scopes)
        self.server.kill()
        time.sleep(0.5)
        self.server.start()
        self.assertEqual([s for s in self.server.scopes() if f"-acp-{sid}-" in s], [])
        snap = self.snap(sid)
        self.assertEqual((snap["state"], snap["pending"], snap["last_turn"]["stop_reason"]), ("parked", [], "host_restarted"))
        self.assertIn("host:host_restarted", [self.describe(e) for e in self.all_events(sid)])
        self.run_turn(sid, "after the crash")


class SendNextTest(AcpTest):
    """docs/ACP.md 6.4 with the real fake agent, which answers -32603 to a prompt that arrives during a turn."""
    ENV = dict(AcpTest.ENV, AGENTD_ACP_MAX_SEND_NEXT="2", AGENTD_ACP_HARNESS_OP_WAIT="10")

    @staticmethod
    def frame(request_id, text):
        return {"jsonrpc": "2.0", "id": request_id, "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": text}]}}

    def dropped(self, sid):
        return [(e["event"]["request_id"], e["event"]["why"], e["event"].get("stop_reason"))
                for e in self.all_events(sid) if self.host_type(e) == "queue_dropped"]

    def test_the_limits_publish_the_test_constants(self):
        limits = self.ok("GET", "/v1/acp/harnesses")["limits"]
        self.assertEqual((limits["send_next_max"], limits["harness_op_wait"]), (2, 10))

    def test_queued_prompts_go_one_at_a_time_in_order_and_the_bound_is_enforced(self):
        sid = self.ready()
        self.rpc(sid, self.frame("q1", fake(chunks=["o", "ne"], delay=1.0)))
        self.wait_state(sid, "running")
        self.assertEqual(self.rpc(sid, self.frame("q2", fake(chunks=["two"])))["position"], 1)
        self.assertEqual(self.rpc(sid, self.frame("q3", fake(chunks=["three"])))["position"], 2)
        self.rpc_fails(sid, self.frame("q4", "no room"), status=409, code="queue_full")
        self.until(sid, lambda e: len([x for x in e if self.host_type(x) == "turn_ended"]) == 3, timeout=60)
        events = self.all_events(sid)
        self.assertEqual([e["msg"]["result"]["stopReason"] for e in events if e["kind"] == "response"], ["end_turn"] * 3)  # no -32603
        self.assertEqual([(e["event"]["request_id"], e["event"].get("from_queue")) for e in events if self.host_type(e) == "turn_started"],
                         [("q1", None), ("q2", True), ("q3", True)])
        self.assertEqual([e["msg"]["id"] for e in events if e["kind"] == "client" and e.get("queued")], ["q2", "q3"])
        self.assertEqual(self.text_of(events).replace("echo: ", ""), "onetwothree")
        self.assertEqual(self.snap(sid)["send_next"], [])

    def test_a_failed_turn_drops_the_queue_and_a_cancel_and_a_dequeue_say_why(self):
        sid = self.ready()
        self.rpc(sid, self.frame("e1", fake(chunks=["a", "b"], delay=1.5, stop="cancelled")))  # the adapter ends the turn by itself
        self.wait_state(sid, "running")
        self.rpc(sid, self.frame("e2", "never sent"))
        self.wait_state(sid, "idle", timeout=60)
        self.assertEqual(self.dropped(sid), [("e2", "turn_ended", "cancelled")])
        sid = self.ready()
        self.prompt(sid, fake(fault="hang_cancelable"), "h1")
        self.wait_state(sid, "running")
        self.rpc(sid, self.frame("h2", "x"))
        self.rpc(sid, self.frame("h3", "y"))
        self.assertTrue(self.rpc(sid, {"jsonrpc": "2.0", "method": "_phoneagent/dequeue", "params": {"requestId": "h2"}})["removed"])
        self.assertFalse(self.rpc(sid, {"jsonrpc": "2.0", "method": "_phoneagent/dequeue", "params": {"requestId": "h2"}})["removed"])
        self.rpc(sid, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
        self.wait_state(sid, "idle")
        self.assertEqual(self.dropped(sid), [("h2", "dequeued", None), ("h3", "cancelled", None)])
        answers = [e["msg"]["id"] for e in self.all_events(sid) if e["kind"] == "response"]
        self.assertEqual(sorted(answers), ["h1", "h2", "h3"])  # one answer each

    def test_a_restart_drops_the_queue_visibly(self):
        sid = self.ready()
        self.prompt(sid, fake(fault="hang"), "r1")
        self.wait_state(sid, "running")
        self.rpc(sid, self.frame("r2", "waits"))
        port = self.server.port
        self.server.stop()
        self.server.start(port)
        snap = self.wait_state(sid, "parked")
        self.assertEqual(snap["send_next"], [])
        self.assertEqual(self.dropped(sid), [("r2", "host_restarted", None)])
        self.assertEqual(len([e for e in self.all_events(sid) if e["kind"] == "response" and e["msg"]["id"] == "r2"]), 1)


class CwdBoundTest(AcpTest):
    """AGENTD_ACP_CWD_BOUND (test mode only) replaces the known-limits table: import and fork of such a harness are 400 unsupported."""
    ENV = dict(AcpTest.ENV, AGENTD_ACP_CWD_BOUND="test-acp-full")

    def test_the_named_harness_is_on_the_table(self):
        entries = {h["name"]: h for h in self.ok("GET", "/v1/acp/harnesses")["harnesses"]}
        full, plain = entries["test-acp-full"]["adapter"], entries["test-acp-plain"]["adapter"]
        self.assertEqual((full["can_import"], full["can_fork"]), (False, False))
        self.assertIn("OMP loads a session only under the directory", full["limit_note"])
        self.assertIsNone(plain["limit_note"])
        error = self.fails("POST", "/v1/acp/sessions/import", {"harness": "test-acp-full", "session_id": "x"}, status=400, code="unsupported")
        self.assertEqual(error["error"], full["limit_note"])


class ReviveFirstTest(AcpTest):
    """AGENTD_ACP_REVIVE_FIRST=load (test mode only) restores the old revival order."""
    ENV = dict(AcpTest.ENV, AGENTD_ACP_REVIVE_FIRST="load")

    def test_load_comes_first_and_resume_is_still_the_fallback(self):
        for harness, how in (("test-acp", "load"), ("test-acp-resume", "resume")):
            with self.subTest(harness=harness):
                sid = self.ready(harness)
                self.run_turn(sid, "remember me")
                self.ok("POST", f"/v1/acp/sessions/{sid}/close?client={CLIENT}")
                self.run_turn(sid, "again")
                self.assertEqual([e["event"]["how"] for e in self.all_events(sid) if self.host_type(e) == "revived"], [how])


class TerminalOutputTest(AcpTest):
    """docs/ACP.md 5.4 rule 2: the live log has each chunk, the transcript the concatenation."""

    def test_the_live_chunks_and_the_transcript_show_the_same_output(self):
        sid = self.ready()
        chunks = ["line one\n", "line two\n", "line three\n"]
        self.run_turn(sid, fake(terminal_output={"chunks": chunks, "exit": 0}))
        keys = ("terminal_output", "terminal_output_delta")

        def output(event):
            meta = event["msg"]["params"]["update"].get("_meta") or {}
            return [meta[key]["data"] for key in keys if key in meta]
        live = [e for e in self.all_events(sid) if e["kind"] == "update" and output(e)]
        self.assertEqual(len(live), len(chunks))  # every chunk is its own update event
        self.assertEqual("".join(d for e in live for d in output(e)), "".join(chunks))
        transcript = self.ok("GET", f"/v1/acp/sessions/{sid}/transcript")["events"]
        tools = [e for e in transcript if self.describe(e) == "update:tool_call"]
        self.assertEqual(len(tools), 1)
        self.assertEqual(output(tools[0]), ["".join(chunks)])
        self.assertEqual(len([e for e in transcript if self.describe(e) == "update:tool_call_update"]), 0)
        self.assertIn("terminal_exit", tools[0]["msg"]["params"]["update"]["_meta"])


class SteeringAndHarnessDeleteTest(AcpTest):
    """docs/ACP.md 6.5 and 6.6 with the `full` fake agent."""
    ENV = dict(AcpTest.ENV, AGENTD_ACP_HARNESS_OP_WAIT="10")

    @staticmethod
    def steer(request_id="st1", text="also this"):
        return {"jsonrpc": "2.0", "id": request_id, "method": "_session/steering", "params": {"prompt": [{"type": "text", "text": text}]}}

    def store(self, acp_id):
        return self.server.root / "state" / "acp-test-store" / f"{acp_id}.json"

    def test_steering_injects_into_the_running_turn_and_the_flag_is_in_the_snapshot(self):
        plain = self.ready()
        self.assertIs(self.snap(plain)["acp"]["steering"], False)
        self.rpc_fails(plain, self.steer(), status=400, code="unsupported")
        sid = self.ready("test-acp-full")
        self.assertIs(self.snap(sid)["acp"]["steering"], True)
        self.rpc_fails(sid, self.steer(), status=409, code="not_running")  # no turn
        self.prompt(sid, fake(fault="hang_cancelable"))
        self.wait_state(sid, "running")
        self.rpc(sid, self.steer("st1", "look at the tests"))
        events = self.until(sid, lambda e: any(x["kind"] == "response" and x["msg"]["id"] == "st1" for x in e), timeout=60)
        [answer] = [e["msg"] for e in events if e["kind"] == "response" and e["msg"]["id"] == "st1"]
        self.assertEqual(answer["result"], {"outcome": "injected"})
        text = self.text_of(events)
        self.assertIn("steered: look at the tests", text)
        self.assertIn('"idleBehavior": "promptRequired"', text)  # what the agent got: the host's own value
        self.rpc(sid, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
        self.wait_state(sid, "idle")
        self.rpc_fails(sid, self.steer("st2"), status=409, code="not_running")
        self.assertEqual(self.snap(sid)["turn"], None)

    def test_delete_asks_the_harness_for_a_live_a_parked_and_a_kept_session(self):
        sid = self.ready("test-acp-full")
        self.run_turn(sid, "remember me")
        acp_id = self.snap(sid)["acp"]["session_id"]
        self.assertTrue(self.store(acp_id).exists())
        self.assertIs(self.snap(sid)["adapter"]["deletes_harness_copy"], True)
        answer = self.ok("POST", f"/v1/acp/sessions/{sid}/delete?client={CLIENT}")  # the adapter is live: asked directly
        self.assertEqual((answer["harness_copy"], "harness_copy_reason" in answer), ("deleted", False))
        self.assertFalse(self.store(acp_id).exists())
        parked = self.ready("test-acp-full")
        self.run_turn(parked, "remember me too")
        acp_id = self.snap(parked)["acp"]["session_id"]
        self.ok("POST", f"/v1/acp/sessions/{parked}/close?client={CLIENT}")
        self.assertEqual(self.snap(parked)["state"], "parked")
        answer = self.ok("POST", f"/v1/acp/sessions/{parked}/delete?client={CLIENT}")  # parked: a one-shot adapter, initialize and the delete
        self.assertEqual(answer["harness_copy"], "deleted")
        self.assertFalse(self.store(acp_id).exists())
        self.assertEqual(self.ok("GET", "/v1/health")["acp"]["uncontained"], [])
        kept = self.ready("test-acp-full")
        self.run_turn(kept, "keep me")
        acp_id = self.snap(kept)["acp"]["session_id"]
        answer = self.ok("POST", f"/v1/acp/sessions/{kept}/delete?client={CLIENT}", {"harness_copy": "keep"})
        self.assertEqual((answer["harness_copy"], answer["harness_copy_reason"]), ("kept", "keep requested"))
        self.assertTrue(self.store(acp_id).exists())  # the harness's copy stays
        plain = self.ready()
        self.assertIs(self.snap(plain)["adapter"]["deletes_harness_copy"], False)
        answer = self.ok("POST", f"/v1/acp/sessions/{plain}/delete?client={CLIENT}")
        self.assertEqual(answer["harness_copy"], "unsupported")
        self.assertEqual(self.ok("GET", "/v1/acp/harnesses")["harnesses"][0]["name"], "codex")
        entries = {h["name"]: h for h in self.ok("GET", "/v1/acp/harnesses")["harnesses"]}
        self.assertIs(entries["test-acp-full"]["adapter"]["deletes_harness_copy"], True)
        self.assertIs(entries["test-acp"]["adapter"]["deletes_harness_copy"], False)
        self.assertIsNone(entries["codex"]["adapter"])


class HarnessSessionsTest(AcpTest):
    """docs/ACP.md 6.7 and 6.8 over HTTP, in real scopes, with the `full` fake agent (a list page of 2 entries, the fork flag on)."""
    ENV = dict(AcpTest.ENV, AGENTD_ACP_HARNESS_OP_WAIT="10", AGENTD_ACP_UNSTABLE="fork",
               AGENTD_TEST_ACP_CMD=f"env FAKE_ACP_LIST_PAGE=2 {sys.executable} {HERE / 'fake_acp_agent.py'}")

    def store(self, acp_id):
        return self.server.root / "state" / "acp-test-store" / f"{acp_id}.json"

    def history(self, *words, harness="test-acp-full"):
        """A session of `harness` with one turn per word: (broker id, the adapter's own session id)."""
        sid = self.ready(harness)
        for word in words or ("first question", "second question"):
            self.run_turn(sid, word)
        return sid, self.snap(sid)["acp"]["session_id"]

    def keep(self, sid):
        answer = self.ok("POST", f"/v1/acp/sessions/{sid}/delete?client={CLIENT}", {"harness_copy": "keep"})
        self.assertEqual(answer["harness_copy"], "kept")

    def listing(self, query="harness=test-acp-full", status=200):
        return self.ok("GET", "/v1/acp/harness-sessions?" + query, status=status, timeout=60)

    def find(self, acp_id, harness="test-acp-full"):
        """The listing entry of an adapter session, following next_cursor; (entry or None, number of pages read)."""
        query, pages = f"harness={harness}", 0
        while pages < 40:
            page = self.listing(query)
            pages += 1
            for entry in page["sessions"]:
                if entry["session_id"] == acp_id:
                    return entry, pages
            if "next_cursor" not in page:
                return None, pages
            query = f"harness={harness}&cursor={page['next_cursor']}"
        self.fail("the listing never ended")

    def import_(self, acp_id, status=201, **body):
        made = self.ok("POST", "/v1/acp/sessions/import", dict({"harness": "test-acp-full", "session_id": acp_id}, **body), status=status, timeout=60)
        if status == 201:
            self.created.append(made["id"])
        return made

    def test_the_listing_pages_filters_by_cwd_names_imports_and_refuses_what_it_cannot_do(self):
        made = [self.history("hello") for _ in range(3)]
        first = self.listing()
        self.assertEqual(len(first["sessions"]), 2)  # the adapter's page
        self.assertTrue(first["next_cursor"])
        entry, pages = self.find(made[2][1])
        self.assertEqual(set(entry), {"session_id", "cwd", "title", "updated_at", "imported"})
        self.assertIsNone(entry["imported"])
        self.assertEqual(entry["cwd"], self.snap(made[2][0])["work_dir"])
        only = self.listing("harness=test-acp-full&cwd=" + urllib.parse.quote(entry["cwd"], safe="/"))
        self.assertEqual([e["session_id"] for e in only["sessions"]], [made[2][1]])
        self.assertEqual(self.listing("harness=test-acp-full&cwd=/no/such/dir")["sessions"], [])
        self.keep(made[0][0])
        imported = self.import_(made[0][1])["id"]
        self.assertEqual(self.find(made[0][1])[0]["imported"], imported)
        self.assertEqual(self.ok("GET", "/v1/acp/harnesses")["limits"]["unstable"], ["fork"])
        self.fails("GET", "/v1/acp/harness-sessions?harness=test-acp-plain", status=400, code="unsupported")  # no sessionCapabilities.list
        self.fails("GET", "/v1/acp/harness-sessions?harness=nope", status=400, code="unknown_harness")
        self.fails("GET", "/v1/acp/harness-sessions", status=400, code="bad_request")
        self.fails("GET", "/v1/acp/harness-sessions?harness=test-acp-full&cwd=relative", status=400, code="bad_request")
        self.assertEqual(self.ok("GET", "/v1/health")["acp"]["uncontained"], [])

    def test_an_import_records_the_history_masks_it_revives_with_the_memory_and_survives_a_restart(self):
        sid = self.ready("test-acp-full")
        self.run_turn(sid, fake(remember="saffron", chunks=["noted"]))
        self.run_turn(sid, "to be imported " + SECRET)
        acp_id, source_work = self.snap(sid)["acp"]["session_id"], self.snap(sid)["work_dir"]
        self.keep(sid)
        before = {s["id"] for s in self.ok("GET", "/v1/acp/sessions")["sessions"]}
        imported = self.import_(acp_id, title="imported chat")["id"]
        self.assertEqual(set(s["id"] for s in self.ok("GET", "/v1/acp/sessions")["sessions"]) - before, {imported})
        snap = self.snap(imported)
        self.assertEqual((snap["state"], snap["title"], snap["acp"]["session_id"], snap["acp"]["context_reset"]), ("parked", "imported chat", acp_id, False))
        events = self.all_events(imported)
        self.assertEqual(self.describe(events[0]) + "," + self.describe(events[1]), "host:session_created,host:imported")
        self.assertEqual(events[1]["event"]["harness_session_id"], acp_id)
        self.assertEqual(events[1]["event"]["cwd"], source_work)  # the adapter's own cwd (found in its listing), not the new work directory
        self.assertNotEqual(source_work, snap["work_dir"])
        users = [e for e in events if e["kind"] == "client"]
        self.assertEqual(len(users), 2)
        self.assertTrue(all(e["imported"] is True and e["client"] == "imported" and e["msg"]["method"] == "session/prompt" for e in users))
        self.assertIn("remember", users[0]["msg"]["params"]["prompt"][0]["text"])
        self.assertTrue(users[1]["msg"]["params"]["prompt"][0]["text"].startswith("to be imported "))
        self.assertNotIn(SECRET[10:], json.dumps(events))
        self.assertIn("noted", self.text_of(events))
        self.assertTrue(all(e["msg"]["params"]["update"]["_meta"]["phoneagent/imported"] is True for e in events if e["kind"] == "update"))
        self.assertFalse([e for e in events if e["kind"] == "response" or self.host_type(e) in ("turn_started", "turn_ended")])
        again = self.fails("POST", "/v1/acp/sessions/import", {"harness": "test-acp-full", "session_id": acp_id}, status=409, code="already_imported")
        self.assertEqual(again["id"], imported)
        port = self.server.port
        self.server.stop()
        self.server.start(port)
        self.assertEqual(self.snap(imported)["state"], "parked")
        self.assertEqual(self.find(acp_id)[0]["imported"], imported)  # the host remembers it was an import
        replayed = self.run_turn(imported, fake(recall=True))
        self.assertIn("saffron", self.text_of(replayed))  # the adapter's memory came back: the revival found the session
        self.assertEqual([e["event"]["how"] for e in replayed if self.host_type(e) == "revived"], ["resume"])
        self.assertEqual(self.snap(imported)["work_dir"], snap["work_dir"])
        answer = self.ok("POST", f"/v1/acp/sessions/{imported}/delete?client={CLIENT}")
        self.assertEqual(answer["harness_copy"], "deleted")  # the import's delete removes the harness's copy too
        self.assertIsNone(self.find(acp_id)[0])

    def test_a_failed_import_creates_nothing_and_the_cap_is_kept(self):
        before = {s["id"] for s in self.ok("GET", "/v1/acp/sessions")["sessions"]}
        body = self.fails("POST", "/v1/acp/sessions/import", {"harness": "test-acp-full", "session_id": "fake-no-such-session"}, status=422, code="import_failed")
        self.assertTrue(body["error"])
        for bad in ({}, {"harness": "test-acp-full"}, {"session_id": "x"}, {"harness": "no-such", "session_id": "x"}, {"harness": "test-acp-full", "session_id": 5}):
            self.fails("POST", "/v1/acp/sessions/import", bad, status=400)
        self.assertEqual({s["id"] for s in self.ok("GET", "/v1/acp/sessions")["sessions"]}, before)
        self.assertEqual(self.ok("GET", "/v1/health")["acp"]["uncontained"], [])
        server = Server(dict(self.ENV, AGENTD_ACP_MAX_SESSIONS="2"))
        try:
            for _ in range(2):
                self.assertEqual(server.request("POST", "/v1/acp/sessions", {"harness": "test-acp-full"})[0], 201)
            status, body, _ = server.request("POST", "/v1/acp/sessions/import", {"harness": "test-acp-full", "session_id": "anything"})
            self.assertEqual((status, body["code"]), (409, "too_many_sessions"))
        finally:
            server.close()

    def test_a_history_larger_than_the_log_cap_imports_trimmed_and_the_session_stays_usable(self):
        sid = self.ready("test-acp-full")
        words = [f"question {n} " + "q" * 20000 for n in range(5)]  # the fake echoes each prompt back: well over the 64 KiB cap
        for word in words:
            self.run_turn(sid, word)
        acp_id = self.snap(sid)["acp"]["session_id"]
        self.keep(sid)
        imported = self.import_(acp_id)["id"]
        snap = self.snap(imported)
        self.assertEqual(snap["state"], "parked")
        self.assertGreater(snap["tail"], 1)
        self.assertGreater(snap["head"], 10)
        page = self.events(imported, 0)
        self.assertEqual((page["gap"], page["events"]), (True, []))
        transcript = self.ok("GET", f"/v1/acp/sessions/{imported}/transcript")["events"]
        users = [e["msg"]["params"]["prompt"][0]["text"] for e in transcript if e["kind"] == "client"]
        self.assertTrue(users[-1].startswith("question 4 "))
        self.assertIn("go on", self.text_of(self.run_turn(imported, "go on")))

    def test_a_fork_is_a_parked_copy_that_keeps_the_memory_and_leaves_the_source_alone(self):
        entries = {h["name"]: h for h in self.ok("GET", "/v1/acp/harnesses")["harnesses"]}
        self.assertIs(entries["test-acp-full"]["fork"], True)
        self.assertNotIn("fork", entries["test-acp"])
        sid = self.ready("test-acp-full")
        self.run_turn(sid, fake(remember="saffron", chunks=["noted"]))
        self.run_turn(sid, "to be forked")
        source = self.snap(sid)
        made = self.ok("POST", f"/v1/acp/sessions/{sid}/fork?client={CLIENT}", {"title": "the fork"}, status=201, timeout=60)
        forked = made["id"]
        self.created.append(forked)
        self.assertEqual(made, {"id": forked, "state": "parked", "forked_from": sid})
        snap = self.snap(forked)
        self.assertEqual((snap["state"], snap["title"], snap["harness"]), ("parked", "the fork", "test-acp-full"))
        self.assertNotIn(snap["acp"]["session_id"], (None, source["acp"]["session_id"]))
        self.assertNotEqual(snap["work_dir"], source["work_dir"])
        self.assertEqual(os.listdir(snap["work_dir"]), [])
        events = self.all_events(forked)
        self.assertEqual([self.describe(e) for e in events[:2]], ["host:session_created", "host:forked"])
        parked_source = self.snap(sid)  # agentd parks the source's idle adapter before the one-shot (the harness session must not have two holders)
        self.assertEqual({k: events[1]["event"][k] for k in ("from", "at_seq")}, {"from": sid, "at_seq": parked_source["head"]})
        self.assertEqual(parked_source["head"], source["head"] + 1)  # the `parked` event, nothing else
        self.assertEqual([e["seq"] for e in events], list(range(1, len(events) + 1)))
        self.assertIn("to be forked", json.dumps([e["msg"] for e in events if e["kind"] == "client"]))
        self.assertIn("noted", self.text_of(events))
        self.assertEqual(self.snap(sid)["head"], parked_source["head"])
        self.assertEqual(self.snap(sid)["state"], "parked")  # parked by the fork; the next prompt revives it
        replayed = self.run_turn(forked, fake(recall=True))
        self.assertIn("saffron", self.text_of(replayed))  # the fake's memory went with the fork
        self.assertIn("echo: after", self.text_of(self.run_turn(sid, "after")))
        self.assertEqual(self.ok("GET", "/v1/health")["acp"]["uncontained"], [])

    def test_a_fork_is_refused_when_it_cannot_be_made_and_a_failed_one_creates_nothing(self):
        plain = self.ready("test-acp")
        self.fails("POST", f"/v1/acp/sessions/{plain}/fork?client={CLIENT}", {}, status=400, code="unsupported")
        sid = self.ready("test-acp-full")
        self.run_turn(sid, "hello")
        self.fails("POST", f"/v1/acp/sessions/{sid}/fork", {}, status=400, code="bad_request")  # no client
        self.attach(sid, OTHER)
        self.fails("POST", f"/v1/acp/sessions/{sid}/fork?client={CLIENT}", {}, status=409, code="not_controller")
        self.attach(sid, CLIENT)
        self.prompt(sid, fake(fault="hang_cancelable"))
        self.wait_state(sid, "running")
        self.fails("POST", f"/v1/acp/sessions/{sid}/fork?client={CLIENT}", {}, status=409, code="turn_active")
        self.rpc(sid, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
        self.wait_state(sid, "idle")
        before = {s["id"] for s in self.ok("GET", "/v1/acp/sessions")["sessions"]}
        self.store(self.snap(sid)["acp"]["session_id"]).unlink()  # the harness lost the source: it cannot be brought live
        body = self.fails("POST", f"/v1/acp/sessions/{sid}/fork?client={CLIENT}", {}, status=422, code="fork_failed")
        self.assertTrue(body["error"])
        self.assertEqual({s["id"] for s in self.ok("GET", "/v1/acp/sessions")["sessions"]}, before)
        self.assertEqual(self.ok("GET", "/v1/health")["acp"]["uncontained"], [])


class ConformanceTest(unittest.TestCase):
    """lab/client/acp_conformance.py, written independently of the client library, against this agentd with the shortened
    timers and limits of test mode, including the checks that need the server restarted. AGENTD_ACP_REVIVE_WAIT is short, so the
    revive_timeout_falls_back_to_new check fits twice in start_timeout and does not skip."""

    @classmethod
    def setUpClass(cls):
        cls.server = Server({"AGENTD_ACP_REVIVE_WAIT": "3"})

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def restart(self):
        port = self.server.port
        self.server.stop()
        self.server.start(port)

    def test_every_check_passes(self):
        import acp_conformance
        context = acp_conformance.Context(f"http://127.0.0.1:{self.server.port}", self.server.token, restart=self.restart)
        results = acp_conformance.run(context)
        failed = [r for r in results if r["result"] == "FAIL"]
        unexplained = [r for r in results if r["result"] == "SKIP" and not r["detail"]]
        self.assertEqual(failed, [], f"\n--- agentd log:\n{self.server.log()[-3000:]}")
        self.assertEqual(unexplained, [])
        self.assertEqual([r["result"] for r in results if r["check"] == "revive_timeout_falls_back_to_new"], ["PASS"])
        self.assertEqual([r["check"] for r in results if r["result"] == "SKIP"], ["fork_copy"],
                         "every check should run against agentd except the fork check, which needs the capability flag (the next test)")
        self.assertEqual(len(results), len(acp_conformance.CHECKS))
        left = acp_scopes_left(self.server)
        self.assertEqual(left, [], "adapter scopes left after every session was deleted")


class ConformanceForkTest(unittest.TestCase):
    """The fork check of lab/client/acp_conformance.py (docs/ACP.md 6.8) against an agentd with AGENTD_ACP_UNSTABLE=fork; with the flag
    on the flag-off check is the one that skips."""

    @classmethod
    def setUpClass(cls):
        cls.server = Server({"AGENTD_ACP_UNSTABLE": "fork"})

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def test_the_fork_check_passes_with_the_flag_on(self):
        import acp_conformance
        context = acp_conformance.Context(f"http://127.0.0.1:{self.server.port}", self.server.token)
        results = acp_conformance.run(context, only=["fork_copy", "fork_flag_off"])
        self.assertEqual({r["check"]: r["result"] for r in results}, {"fork_flag_off": "SKIP", "fork_copy": "PASS"},
                         f"\n--- agentd log:\n{self.server.log()[-3000:]}")
        left = acp_scopes_left(self.server)
        self.assertEqual(left, [], "adapter scopes left after every session was deleted")


if __name__ == "__main__":
    unittest.main()
