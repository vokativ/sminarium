#!/usr/bin/env python3
"""Tests of fake_acp_agent.py, driven through its real stdio by a small ACP client (docs/ACP.md section 14).

Every frame the agent writes is checked against a subset of the pinned ACP v1.28.0 schema (acp_schema_v1_subset.json, the
definitions the agent emits) by a hand-written structural checker: required fields, const, enum, types, one-of branches.
A test fails if any frame did not validate or any stdout line was not a JSON-RPC object (the `garbage` fault excepted).

    python3 -m unittest discover -s lab/client/tests -p 'test_fake_acp_agent.py' -v
"""
import base64
import json
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = os.path.join(HERE, "fake_acp_agent.py")
SCHEMA = os.path.join(HERE, "acp_schema_v1_subset.json")
FIXTURES = os.path.join(HERE, "acp_redaction_fixtures.json")
sys.path.insert(0, HERE)
import fake_acp_agent  # noqa: E402  (the constants and capability builder are checked directly)

CLIENT_CAPS = {"terminal": False, "auth": {"terminal": False}, "elicitation": {"form": {}},
               "session": {"configOptions": {"boolean": {}}, "notices": {}, "compaction": {}}}

UNKNOWN_UPDATES = ("x_unknown", "_fake_extension")  # what the `unknown_update` directive sends


# -- a small JSON Schema checker (enough for the ACP schema) ----------------------------------------------------------

class Schema:
    def __init__(self, path=SCHEMA):
        with open(path, encoding="utf-8") as handle:
            self.defs = json.load(handle)["$defs"]
        self.responses, self.requests = {}, {}
        for name, definition in self.defs.items():
            method = definition.get("x-method")
            if method is None:
                continue
            (self.responses if name.endswith("Response") else self.requests)[(definition.get("x-side"), method)] = name

    def check(self, name, value):
        return self.errors(self.defs[name], value, name)

    def errors(self, schema, value, path):
        if schema is True or schema == {}:
            return []
        if "$ref" in schema:
            return self.errors(self.defs[schema["$ref"].split("/")[-1]], value, path)
        found = []
        for sub in schema.get("allOf", []):
            found += self.errors(sub, value, path)
        if "anyOf" in schema:
            branches = [self.errors(sub, value, path) for sub in schema["anyOf"]]
            if not any(not branch for branch in branches):
                found.append("%s: no anyOf branch matches (closest: %s)" % (path, "; ".join(min(branches, key=len)[:3])))
        if "oneOf" in schema:  # exactly one branch: none is a miss, two or more is ambiguous
            branches = [self.errors(sub, value, path) for sub in schema["oneOf"]]
            matching = sum(1 for branch in branches if not branch)
            if matching == 0:
                found.append("%s: no oneOf branch matches (closest: %s)" % (path, "; ".join(min(branches, key=len)[:3])))
            elif matching > 1:
                found.append("%s: %d oneOf branches match, exactly one may" % (path, matching))
        if "not" in schema and not self.errors(schema["not"], value, path):
            found.append("%s: matches a schema it must not match" % path)
        if "const" in schema and value != schema["const"]:
            found.append("%s: %r is not the constant %r" % (path, value, schema["const"]))
        if "enum" in schema and value not in schema["enum"]:
            found.append("%s: %r not in enum" % (path, value))
        if "type" in schema:
            types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
            if not any(self.is_type(value, kind) for kind in types):
                return found + ["%s: %s is not %s" % (path, type(value).__name__, "/".join(types))]
        if isinstance(value, dict):
            for name in schema.get("required", []):
                if name not in value:
                    found.append("%s: required field %r missing" % (path, name))
            for name, sub in schema.get("properties", {}).items():
                if name in value:
                    found += self.errors(sub, value[name], path + "." + name)
            extra = schema.get("additionalProperties")
            if isinstance(extra, dict):
                for name, item in value.items():
                    if name not in schema.get("properties", {}):
                        found += self.errors(extra, item, path + "." + name)
        if isinstance(value, list) and "items" in schema:
            for index, item in enumerate(value):
                found += self.errors(schema["items"], item, "%s[%d]" % (path, index))
        if isinstance(value, (int, float)) and not isinstance(value, bool) and "minimum" in schema and value < schema["minimum"]:
            found.append("%s: %r below the minimum" % (path, value))
        if isinstance(value, (int, float)) and not isinstance(value, bool) and "maximum" in schema and value > schema["maximum"]:
            found.append("%s: %r above the maximum" % (path, value))
        if isinstance(value, str) and "minLength" in schema and len(value) < schema["minLength"]:
            found.append("%s: shorter than %d" % (path, schema["minLength"]))
        return found

    @staticmethod
    def is_type(value, kind):
        if kind == "null":
            return value is None
        if kind == "boolean":
            return isinstance(value, bool)
        if kind == "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        if kind == "number":
            return isinstance(value, (int, float)) and not isinstance(value, bool)
        return {"string": str, "object": dict, "array": list}[kind] is not None and isinstance(value, {"string": str, "object": dict, "array": list}[kind])


SCHEMA_CHECKER = Schema()


# -- the test client ------------------------------------------------------------------------------------------------

class Peer:
    """The fake agent as a subprocess, with a reader per pipe. `log` holds every frame in arrival order."""

    def __init__(self, args=(), env=None, store=None, stdout_raw=False):
        environment = dict(os.environ)
        for name in ("FAKE_ACP_AUTH", "FAKE_ACP_STORE", "FAKE_ACP_FAULT", "FAKE_ACP_LIST_PAGE", "FAKE_ACP_SLOW_START_SECONDS"):
            environment.pop(name, None)
        environment.update(env or {})
        arguments = list(args) + (["--store", store] if store else [])
        self.proc = subprocess.Popen([sys.executable, AGENT] + arguments, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, env=environment)
        self.cond = threading.Condition()
        self.log = []  # parsed frames
        self.bad_lines = []  # stdout lines that are not a JSON-RPC object
        self.schema_errors = []
        self.stderr_lines = []
        self.reads = []  # (monotonic time, bytes) of each raw read when stdout_raw
        self.next_id = 0
        self.methods = {}  # request id -> method, to find the response schema
        self.stdout_raw = stdout_raw
        self.handled = set()
        threading.Thread(target=self.read_stdout, daemon=True).start()
        threading.Thread(target=self.read_stderr, daemon=True).start()

    # -- readers

    def read_stdout(self):
        if self.stdout_raw:
            self.read_stdout_raw()
            return
        for line in self.proc.stdout:
            self.take(line)

    def read_stdout_raw(self):
        buffer = b""
        raw = self.proc.stdout.raw
        while True:
            data = raw.read(65536)
            if not data:
                break
            self.reads.append((time.monotonic(), data))
            buffer += data
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                self.take(line + b"\n")

    def read_stderr(self):
        for line in self.proc.stderr:
            self.stderr_lines.append(line)

    def take(self, line):
        try:
            frame = json.loads(line)
            if not isinstance(frame, dict) or frame.get("jsonrpc") != "2.0" or not ("method" in frame or "id" in frame):
                raise ValueError("not a JSON-RPC frame")
        except ValueError:
            with self.cond:
                self.bad_lines.append(line)
                self.cond.notify_all()
            return
        self.validate(frame)
        with self.cond:
            self.log.append(frame)
            self.cond.notify_all()

    def validate(self, frame):
        checker = SCHEMA_CHECKER
        found = []
        if frame.get("method") == "session/update" and frame["params"]["update"].get("sessionUpdate") in UNKNOWN_UPDATES:
            return  # unknown update types are outside the schema by design (docs/ACP.md section 13.2 rule 6)
        if "method" in frame:
            side_method = ("client", frame["method"])
            if frame["method"] == "session/update":
                found = checker.check("SessionNotification", frame.get("params"))
            elif side_method in checker.requests:
                found = checker.check(checker.requests[side_method], frame.get("params"))
            else:
                found = ["unexpected method %r from the agent" % frame["method"]]
        elif "error" in frame:
            found = checker.check("Error", frame["error"])
        elif frame.get("id") in self.methods and self.methods[frame["id"]].startswith("_"):
            return  # extension methods (`_session/steering`) are outside the schema by design (ACP extensibility)
        elif frame.get("id") in self.methods:
            name = checker.responses.get(("agent", self.methods[frame["id"]]))
            found = checker.check(name, frame.get("result")) if name else ["no response schema for " + self.methods[frame["id"]]]
        for message in found:
            self.schema_errors.append("%s: %s" % (json.dumps(frame)[:200], message))

    # -- sending

    def send(self, frame):
        self.proc.stdin.write(json.dumps(frame).encode() + b"\n")
        self.proc.stdin.flush()

    def send_raw(self, data):
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def start(self, method, params=None):
        self.next_id += 1
        request_id = self.next_id
        self.methods[request_id] = method
        self.send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params if params is not None else {}})
        return request_id

    def notify(self, method, params=None):
        self.send({"jsonrpc": "2.0", "method": method, "params": params if params is not None else {}})

    def answer(self, request, result=None, error=None):
        frame = {"jsonrpc": "2.0", "id": request["id"]}
        if error is not None:
            frame["error"] = error
        else:
            frame["result"] = result
        self.send(frame)

    # -- waiting

    def wait_for(self, predicate, timeout=10.0, what="a frame"):
        deadline = time.monotonic() + timeout
        with self.cond:
            while True:
                for index, frame in enumerate(self.log):
                    if predicate(frame, index):
                        return index
                left = deadline - time.monotonic()
                if left <= 0:
                    raise AssertionError("timed out waiting for %s; log tail: %s" % (what, json.dumps(self.log[-4:])[:600]))
                self.cond.wait(left)

    def response(self, request_id, timeout=10.0):
        index = self.wait_for(lambda frame, _: frame.get("id") == request_id and "method" not in frame, timeout,
                              "the response to %s" % self.methods.get(request_id))
        return self.log[index]

    def call(self, method, params=None, timeout=10.0):
        return self.response(self.start(method, params), timeout)

    def ok(self, method, params=None, timeout=10.0):
        frame = self.call(method, params, timeout)
        assert "error" not in frame, "%s failed: %s" % (method, frame)
        return frame["result"]

    def fails(self, method, params=None, timeout=10.0):
        frame = self.call(method, params, timeout)
        assert "error" in frame, "%s unexpectedly succeeded: %s" % (method, frame)
        return frame["error"]

    def agent_request(self, method, timeout=10.0):
        index = self.wait_for(lambda frame, i: frame.get("method") == method and "id" in frame and i not in self.handled, timeout,
                              "an agent request " + method)
        self.handled.add(index)
        return self.log[index]

    # -- ACP helpers

    def initialize(self, caps=CLIENT_CAPS):
        return self.ok("initialize", {"protocolVersion": 1, "clientCapabilities": caps,
                                      "clientInfo": {"name": "fake-test-client", "version": "0"}})

    def new(self, cwd="/tmp/work"):
        result = self.ok("session/new", {"cwd": cwd, "mcpServers": []})
        return result["sessionId"]

    def ready(self, **kwargs):
        self.initialize()
        return self.new()

    @staticmethod
    def blocks(what):
        if isinstance(what, dict):
            what = "@fake " + json.dumps(what)
        return [{"type": "text", "text": what}] if isinstance(what, str) else what

    def start_prompt(self, sid, what):
        return self.start("session/prompt", {"sessionId": sid, "prompt": self.blocks(what)})

    def prompt(self, sid, what, timeout=10.0):
        """Run a turn to its answer; returns (stopReason, updates, index of the answer in the log)."""
        mark = len(self.log)
        request_id = self.start_prompt(sid, what)
        answer = self.response(request_id, timeout)
        assert "error" not in answer, answer
        index = self.log.index(answer)
        updates = [frame["params"]["update"] for frame in self.log[mark:index]
                   if frame.get("method") == "session/update" and frame["params"]["sessionId"] == sid]
        return answer["result"]["stopReason"], updates, index

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        for pipe in (self.proc.stdout, self.proc.stderr):
            pipe.close()
        return self.proc.returncode

    def kill(self):
        self.proc.kill()
        self.proc.wait()


def texts(updates, kind="agent_message_chunk"):
    return "".join(update["content"]["text"] for update in updates if update["sessionUpdate"] == kind)


def kinds(updates):
    return [update["sessionUpdate"] for update in updates]


class AgentCase(unittest.TestCase):
    """A base class that tracks the peers a test starts and checks the framing and schema rules when the test ends."""

    def setUp(self):
        self.peers = []
        self.dir = tempfile.mkdtemp(prefix="fake-acp-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def peer(self, *args, check_stdout=True, **kwargs):
        peer = Peer(*args, **kwargs)
        peer.check_stdout = check_stdout
        self.peers.append(peer)
        self.addCleanup(self.finish, peer)
        return peer

    def finish(self, peer):
        if peer.proc.poll() is None:
            peer.close()
        else:
            peer.close()
        time.sleep(0.05)
        if peer.check_stdout:
            self.assertEqual(peer.bad_lines, [], "stdout carried lines that are not JSON-RPC frames")
        self.assertEqual(peer.schema_errors, [], "frames that do not fit the ACP v1 schema")


# -- tests ------------------------------------------------------------------------------------------------------------

class Handshake(AgentCase):
    def test_initialize_default(self):
        peer = self.peer()
        result = peer.initialize()
        self.assertEqual(result["protocolVersion"], 1)
        self.assertEqual(result["agentInfo"]["name"], "fake-acp-agent")
        self.assertEqual(result["authMethods"], [])
        caps = result["agentCapabilities"]
        self.assertTrue(caps["loadSession"])
        self.assertEqual(caps["promptCapabilities"], {"image": True, "audio": False, "embeddedContext": True})
        self.assertEqual(sorted(caps["sessionCapabilities"]), ["close", "list", "resume"])
        self.assertNotIn("_no", caps)

    def test_name_flag(self):
        peer = self.peer(["--name", "other"])
        self.assertEqual(peer.initialize()["agentInfo"]["name"], "other")

    def test_caps_merge_and_removal(self):
        peer = self.peer(["--caps", json.dumps({"promptCapabilities": {"audio": True}, "mcpCapabilities": {"http": True},
                                                "_no": ["resume", "list"]})])
        caps = peer.initialize()["agentCapabilities"]
        self.assertTrue(caps["promptCapabilities"]["audio"])
        self.assertTrue(caps["promptCapabilities"]["image"])  # deep merge keeps the rest
        self.assertTrue(caps["mcpCapabilities"]["http"])
        self.assertEqual(sorted(caps["sessionCapabilities"]), ["close"])
        self.assertEqual(peer.fails("session/list", {})["code"], -32601)
        self.assertEqual(peer.fails("session/resume", {"sessionId": "x", "cwd": "/"})["code"], -32601)

    def test_every_feature_can_be_removed(self):
        peer = self.peer(["--caps", json.dumps({"_no": list(fake_acp_agent.NO_FEATURES)})])
        caps = peer.initialize()["agentCapabilities"]
        self.assertFalse(caps["loadSession"])
        self.assertEqual(caps["sessionCapabilities"], {})
        created = peer.ok("session/new", {"cwd": "/tmp", "mcpServers": []})
        self.assertNotIn("modes", created)
        self.assertNotIn("configOptions", created)
        sid = created["sessionId"]
        for method, params in (("session/load", {"sessionId": sid, "cwd": "/", "mcpServers": []}),
                               ("session/resume", {"sessionId": sid, "cwd": "/"}), ("session/list", {}),
                               ("session/close", {"sessionId": sid}),
                               ("session/set_mode", {"sessionId": sid, "modeId": "plan"}),
                               ("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "smart"})):
            self.assertEqual(peer.fails(method, params)["code"], -32601, method)

    def test_unknown_feature_in_caps_is_refused(self):
        process = subprocess.run([sys.executable, AGENT, "--caps", '{"_no": ["flying"]}'], capture_output=True, timeout=10)
        self.assertEqual(process.returncode, 2)
        self.assertEqual(process.stdout, b"")
        process = subprocess.run([sys.executable, AGENT, "--caps", "[1]"], capture_output=True, timeout=10)
        self.assertEqual(process.returncode, 2)
        process = subprocess.run([sys.executable, AGENT, "--caps", "{oops"], capture_output=True, timeout=10)
        self.assertEqual(process.returncode, 2)

    def test_variants(self):
        expected = {
            "default": (True, ["close", "list", "resume"], True, True),
            "resume": (False, ["close", "list", "resume"], True, True),
            "new": (False, ["close", "list"], True, True),
            "plain": (True, [], False, False),
            "auth": (True, ["close", "list", "resume"], True, True),
            "forget": (True, ["close", "list", "resume"], True, True),
            "stuck": (True, ["close", "list", "resume"], True, True),
            "silent": (True, ["close", "list", "resume"], True, True),
            "load": (True, ["close", "list"], True, True),
            "full": (True, ["close", "delete", "fork", "list", "resume"], True, True),
            "hangrevive": (True, ["close", "list", "resume"], True, True),
        }
        for variant, (load, session_caps, modes, image) in expected.items():
            with self.subTest(variant=variant):
                peer = self.peer(["--variant", variant])
                result = peer.initialize()
                caps = result["agentCapabilities"]
                self.assertEqual(caps["loadSession"], load)
                self.assertEqual(sorted(caps["sessionCapabilities"]), session_caps)
                self.assertEqual(caps["promptCapabilities"]["image"], image)
                self.assertEqual(bool(result["authMethods"]), variant == "auth")
                if variant == "auth":
                    self.assertEqual(peer.fails("session/new", {"cwd": "/tmp", "mcpServers": []})["code"], -32000)
                    continue
                created = peer.ok("session/new", {"cwd": "/tmp", "mcpServers": []})
                self.assertEqual("modes" in created, modes)
                self.assertEqual("configOptions" in created, modes)
                if not modes:
                    self.assertEqual(peer.fails("session/set_mode", {"sessionId": created["sessionId"], "modeId": "plan"})["code"], -32601)

    def test_variant_new_and_resume_refuse_load(self):
        for variant, resume in (("new", False), ("resume", True)):
            peer = self.peer(["--variant", variant])
            peer.initialize()
            sid = peer.new()
            self.assertEqual(peer.fails("session/load", {"sessionId": sid, "cwd": "/", "mcpServers": []})["code"], -32601)
            if resume:
                peer.ok("session/resume", {"sessionId": sid, "cwd": "/"})
            else:
                self.assertEqual(peer.fails("session/resume", {"sessionId": sid, "cwd": "/"})["code"], -32601)

    def test_request_before_initialize(self):
        peer = self.peer()
        self.assertEqual(peer.fails("session/new", {"cwd": "/tmp", "mcpServers": []})["code"], -32600)
        peer.initialize()
        peer.new()

    def test_unknown_method_and_bad_params(self):
        peer = self.peer()
        peer.initialize()
        self.assertEqual(peer.fails("no/such")["code"], -32601)
        self.assertEqual(peer.fails("session/new", {})["code"], -32602)  # cwd missing
        peer.send({"jsonrpc": "2.0", "id": 900, "method": "session/new", "params": [1]})
        self.assertEqual(peer.response(900)["error"]["code"], -32602)
        # a notification the agent does not know gets no answer and does not stop it
        peer.notify("$/cancel_request", {"requestId": 1})
        peer.notify("x/unknown")
        peer.ok("session/new", {"cwd": "/tmp", "mcpServers": []})

    def test_parse_error_and_batch(self):
        peer = self.peer()
        peer.initialize()
        peer.send_raw(b"not json\n")
        peer.send_raw(b"[1,2]\n")
        peer.send_raw(b"\n   \n")  # blank lines are ignored
        peer.wait_for(lambda f, _: f.get("error", {}).get("code") == -32700, what="the parse error")
        peer.wait_for(lambda f, _: f.get("error", {}).get("code") == -32600, what="the invalid request error")
        self.assertEqual(peer.log[-1]["id"], None)
        peer.new()  # still alive

    def test_stdin_eof_ends_the_process_even_while_a_turn_hangs(self):
        peer = self.peer()
        sid = peer.ready()
        peer.start_prompt(sid, {"fault": "hang"})
        time.sleep(0.2)
        started = time.monotonic()
        self.assertEqual(peer.close(), 0)
        self.assertLess(time.monotonic() - started, 5)

    def test_auth_env_flow(self):
        peer = self.peer(env={"FAKE_ACP_AUTH": "1"})
        result = peer.initialize()
        self.assertEqual(result["authMethods"][0]["id"], "fake")
        error = peer.fails("session/new", {"cwd": "/tmp", "mcpServers": []})
        self.assertEqual(error["code"], -32000)
        self.assertEqual(peer.fails("authenticate", {"methodId": "other"})["code"], -32602)
        peer.ok("authenticate", {"methodId": "fake"})
        peer.new()

    def test_authenticate_without_auth_is_unknown(self):
        peer = self.peer()
        peer.initialize()
        self.assertEqual(peer.fails("authenticate", {"methodId": "fake"})["code"], -32601)

    def test_client_capabilities_are_echoed(self):
        peer = self.peer()
        peer.initialize(CLIENT_CAPS)
        sid = peer.new()
        stop, updates, _ = peer.prompt(sid, {"echo_caps": True})
        self.assertEqual(stop, "end_turn")
        self.assertEqual(json.loads(texts(updates)), CLIENT_CAPS)
        other = self.peer()
        other.initialize({})
        stop, updates, _ = other.prompt(other.new(), {"echo_caps": True})
        self.assertEqual(json.loads(texts(updates)), {})


class Sessions(AgentCase):
    def test_new_session_state(self):
        peer = self.peer()
        peer.initialize()
        created = peer.ok("session/new", {"cwd": "/tmp/a", "mcpServers": []})
        self.assertTrue(created["sessionId"].startswith("fake-"))
        self.assertEqual(created["modes"]["currentModeId"], "default")
        self.assertEqual([mode["id"] for mode in created["modes"]["availableModes"]], ["default", "plan", "yolo"])
        options = {option["id"]: option for option in created["configOptions"]}
        self.assertEqual(options["model"]["type"], "select")
        self.assertEqual(options["model"]["currentValue"], "fast")
        self.assertEqual(options["verbose"]["type"], "boolean")
        self.assertIs(options["verbose"]["currentValue"], False)
        other = peer.new()
        self.assertNotEqual(other, created["sessionId"])

    def test_set_mode(self):
        peer = self.peer()
        sid = peer.ready()
        self.assertEqual(peer.ok("session/set_mode", {"sessionId": sid, "modeId": "plan"}), {})
        update = peer.log[peer.wait_for(lambda f, _: f.get("params", {}).get("update", {}).get("sessionUpdate") == "current_mode_update")]
        self.assertEqual(update["params"]["update"]["currentModeId"], "plan")
        self.assertEqual(peer.fails("session/set_mode", {"sessionId": sid, "modeId": "nope"})["code"], -32602)
        self.assertEqual(peer.fails("session/set_mode", {"sessionId": "missing", "modeId": "plan"})["code"], -32002)

    def test_set_config_option(self):
        peer = self.peer()
        sid = peer.ready()
        result = peer.ok("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "smart"})
        self.assertEqual({o["id"]: o["currentValue"] for o in result["configOptions"]}, {"model": "smart", "verbose": False})
        result = peer.ok("session/set_config_option", {"sessionId": sid, "configId": "verbose", "type": "boolean", "value": True})
        self.assertEqual({o["id"]: o["currentValue"] for o in result["configOptions"]}, {"model": "smart", "verbose": True})
        self.assertEqual(peer.fails("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "huge"})["code"], -32602)
        self.assertEqual(peer.fails("session/set_config_option", {"sessionId": sid, "configId": "verbose", "value": "yes"})["code"], -32602)
        self.assertEqual(peer.fails("session/set_config_option", {"sessionId": sid, "configId": "nope", "value": "x"})["code"], -32602)

    def test_close_then_session_is_not_loaded(self):
        peer = self.peer()
        sid = peer.ready()
        self.assertEqual(peer.ok("session/close", {"sessionId": sid}), {})
        self.assertEqual(peer.fails("session/prompt", {"sessionId": sid, "prompt": peer.blocks("hi")})["code"], -32002)
        self.assertEqual(peer.fails("session/close", {"sessionId": sid})["code"], -32002)
        peer.ok("session/resume", {"sessionId": sid, "cwd": "/tmp"})  # the store still has it
        self.assertEqual(peer.prompt(sid, "again")[0], "end_turn")

    def test_prompt_validation(self):
        peer = self.peer()
        sid = peer.ready()
        self.assertEqual(peer.fails("session/prompt", {"sessionId": sid})["code"], -32602)
        self.assertEqual(peer.fails("session/prompt", {"sessionId": "nope", "prompt": []})["code"], -32002)

    def test_second_prompt_while_a_turn_runs_is_refused(self):
        peer = self.peer()
        sid = peer.ready()
        first = peer.start_prompt(sid, {"fault": "hang_cancelable"})
        time.sleep(0.2)
        self.assertEqual(peer.fails("session/prompt", {"sessionId": sid, "prompt": peer.blocks("x")})["code"], -32603)
        peer.notify("session/cancel", {"sessionId": sid})
        self.assertEqual(peer.response(first)["result"]["stopReason"], "cancelled")

    def test_two_sessions_run_independently(self):
        peer = self.peer()
        peer.initialize()
        one, two = peer.new(), peer.new()
        first = peer.start_prompt(one, {"fault": "hang_cancelable"})
        stop, updates, _ = peer.prompt(two, "second")
        self.assertEqual((stop, texts(updates)), ("end_turn", "echo: second"))
        peer.notify("session/cancel", {"sessionId": one})
        self.assertEqual(peer.response(first)["result"]["stopReason"], "cancelled")


class Prompts(AgentCase):
    def test_default_script(self):
        peer = self.peer()
        sid = peer.ready()
        stop, updates, index = peer.prompt(sid, "hello world")
        self.assertEqual(stop, "end_turn")
        self.assertEqual(kinds(updates), ["agent_message_chunk", "agent_message_chunk"])
        self.assertEqual(texts(updates), "echo: hello world")
        self.assertEqual(len({update["messageId"] for update in updates}), 1)
        self.assertEqual(index, len(peer.log) - 1)  # the answer is the last frame: every update came before it

    def test_two_turns_use_different_message_ids(self):
        peer = self.peer()
        sid = peer.ready()
        first = peer.prompt(sid, "a")[1]
        second = peer.prompt(sid, "b")[1]
        self.assertNotEqual(first[0]["messageId"], second[0]["messageId"])

    def test_text_blocks_are_joined_and_other_blocks_are_accepted(self):
        peer = self.peer()
        sid = peer.ready()
        blocks = [{"type": "text", "text": "one"}, {"type": "resource_link", "uri": "file:///x", "name": "x"},
                  {"type": "image", "data": "AAAA", "mimeType": "image/png"}, {"type": "text", "text": "two"}]
        stop, updates, _ = peer.prompt(sid, blocks)
        self.assertEqual((stop, texts(updates)), ("end_turn", "echo: one\ntwo\nresource_link: x file:///x None None"))

    def test_directive_with_empty_object_emits_nothing(self):
        peer = self.peer()
        sid = peer.ready()
        self.assertEqual(peer.prompt(sid, "@fake {}")[:2], ("end_turn", []))

    def test_text_that_merely_mentions_fake_is_not_a_directive(self):
        peer = self.peer()
        sid = peer.ready()
        stop, updates, _ = peer.prompt(sid, 'say @fake {"stop":"refusal"}')
        self.assertEqual((stop, texts(updates)), ("end_turn", 'echo: say @fake {"stop":"refusal"}'))

    def test_bad_directives_are_invalid_params(self):
        peer = self.peer()
        sid = peer.ready()
        for text in ("@fake {oops", "@fake [1]", '@fake {"fault": "no-such-fault"}'):
            error = peer.fails("session/prompt", {"sessionId": sid, "prompt": peer.blocks(text)})
            self.assertEqual(error["code"], -32602, text)
        self.assertEqual(peer.prompt(sid, "fine")[0], "end_turn")  # the session is not stuck

    def test_chunks_list_and_count(self):
        peer = self.peer()
        sid = peer.ready()
        stop, updates, _ = peer.prompt(sid, {"chunks": ["a", "b", "c"], "delay": 0.01})
        self.assertEqual(texts(updates), "abc")
        self.assertEqual(len({update["messageId"] for update in updates}), 1)
        stop, updates, _ = peer.prompt(sid, {"chunks": 3, "delay": 0.01})
        self.assertEqual(texts(updates), "c1 c2 c3 ")

    def test_thought_is_its_own_message(self):
        peer = self.peer()
        sid = peer.ready()
        stop, updates, _ = peer.prompt(sid, {"thought": "hmm", "chunks": ["x"], "delay": 0.01})
        self.assertEqual(kinds(updates), ["agent_thought_chunk", "agent_message_chunk"])
        self.assertNotEqual(updates[0]["messageId"], updates[1]["messageId"])
        self.assertEqual(updates[0]["content"], {"type": "text", "text": "hmm"})

    def test_tool_call_steps_diff_locations(self):
        peer = self.peer()
        sid = peer.ready()
        stop, updates, _ = peer.prompt(sid, {"delay": 0.01, "tool": {
            "kind": "edit", "title": "edit x", "steps": ["in_progress", "failed"], "content": "boom",
            "diff": {"path": "/tmp/x", "old": "a", "new": "b"}, "locations": [{"path": "/tmp/x", "line": 3}]}})
        self.assertEqual(kinds(updates), ["tool_call", "tool_call_update", "tool_call_update"])
        call = updates[0]
        self.assertEqual((call["kind"], call["title"], call["status"]), ("edit", "edit x", "pending"))
        self.assertEqual(call["content"], [{"type": "diff", "path": "/tmp/x", "oldText": "a", "newText": "b"}])
        self.assertEqual(call["locations"], [{"path": "/tmp/x", "line": 3}])
        self.assertEqual([update["status"] for update in updates[1:]], ["in_progress", "failed"])
        self.assertEqual({update["toolCallId"] for update in updates}, {call["toolCallId"]})
        self.assertEqual(updates[2]["content"], [{"type": "content", "content": {"type": "text", "text": "boom"}}])

    def test_tool_default_steps(self):
        peer = self.peer()
        sid = peer.ready()
        updates = peer.prompt(sid, {"delay": 0.01, "tool": {"kind": "execute", "title": "run"}})[1]
        self.assertEqual([u.get("status") for u in updates], ["pending", "in_progress", "completed"])
        second = peer.prompt(sid, {"delay": 0.01, "tool": {"kind": "read", "title": "r"}})[1]
        self.assertEqual({u["toolCallId"] for u in second}, {second[0]["toolCallId"]})

    def test_plan_first_in_progress_then_all_completed_after_other_effects(self):
        peer = self.peer()
        sid = peer.ready()
        updates = peer.prompt(sid, {"delay": 0.01, "plan": ["one", "two", "three"], "chunks": ["x"]})[1]
        self.assertEqual(kinds(updates), ["agent_message_chunk", "plan", "plan"])
        self.assertEqual([entry["status"] for entry in updates[1]["entries"]], ["in_progress", "pending", "pending"])
        self.assertEqual([entry["status"] for entry in updates[2]["entries"]], ["completed"] * 3)
        self.assertEqual([entry["content"] for entry in updates[2]["entries"]], ["one", "two", "three"])

    def test_effects_run_in_the_documented_order(self):
        peer = self.peer()
        sid = peer.ready()
        directive = {"stop": "max_tokens", "unknown_update": True, "title": "T", "usage": {"used": 5, "size": 100},
                     "config": {"mode": "plan"}, "plan": ["p"], "tool": {"kind": "other", "title": "t", "steps": ["completed"]},
                     "chunks": ["c"], "echo_caps": True, "thought": "th", "delay": 0.01}
        stop, updates, _ = peer.prompt(sid, directive)
        self.assertEqual(stop, "max_tokens")
        self.assertEqual(kinds(updates), ["agent_thought_chunk", "agent_message_chunk", "agent_message_chunk", "tool_call",
                                          "tool_call_update", "plan", "current_mode_update", "usage_update",
                                          "session_info_update", "x_unknown", "_fake_extension", "plan"])

    def test_usage_title_config_unknown(self):
        peer = self.peer()
        sid = peer.ready()
        updates = peer.prompt(sid, {"delay": 0.01, "usage": {"used": 12, "size": 200, "cost": 0.5}, "title": "My title",
                                    "config": {"mode": "yolo", "option": {"id": "model", "value": "smart"}}, "unknown_update": True})[1]
        usage = updates[kinds(updates).index("usage_update")]
        self.assertEqual((usage["used"], usage["size"], usage["cost"]), (12, 200, {"amount": 0.5, "currency": "USD"}))
        info = updates[kinds(updates).index("session_info_update")]
        self.assertEqual(info["title"], "My title")
        self.assertEqual(updates[kinds(updates).index("current_mode_update")]["currentModeId"], "yolo")
        options = updates[kinds(updates).index("config_option_update")]["configOptions"]
        self.assertEqual({o["id"]: o["currentValue"] for o in options}["model"], "smart")
        unknown = [u for u in updates if u["sessionUpdate"] in ("x_unknown", "_fake_extension")]
        self.assertEqual(len(unknown), 2)
        self.assertTrue(any(key.startswith("_") for key in unknown[1]))
        # the new mode and option are the session's state afterwards
        self.assertEqual(peer.ok("session/set_mode", {"sessionId": sid, "modeId": "plan"}), {})

    def test_stop_reasons(self):
        peer = self.peer()
        sid = peer.ready()
        for reason in ("max_tokens", "max_turn_requests", "refusal", "cancelled", "end_turn"):
            self.assertEqual(peer.prompt(sid, {"stop": reason})[0], reason)

    def test_delay_paces_updates(self):
        peer = self.peer()
        sid = peer.ready()
        started = time.monotonic()
        peer.prompt(sid, {"chunks": 5, "delay": 0.1})
        self.assertGreaterEqual(time.monotonic() - started, 0.45)
        started = time.monotonic()
        peer.prompt(sid, {"chunks": 5, "delay": 0})
        self.assertLess(time.monotonic() - started, 0.4)

    def test_updates_come_before_the_answer_in_every_turn(self):
        peer = self.peer()
        sid = peer.ready()
        for number in range(15):
            _, updates, index = peer.prompt(sid, {"chunks": 3, "delay": 0, "plan": ["a"]})
            self.assertEqual(index, len(peer.log) - 1)
            self.assertEqual(len(updates), 5)


class Permissions(AgentCase):
    def run_permission(self, peer, sid, spec, choose):
        request_id = peer.start_prompt(sid, {"delay": 0.01, "chunks": ["before "], "permission": spec})
        request = peer.agent_request("session/request_permission")
        choose(request)
        return request, peer.response(request_id)

    def test_request_shape_and_allow(self):
        peer = self.peer()
        sid = peer.ready()
        mark = len(peer.log)
        request, answer = self.run_permission(peer, sid, {"title": "Delete it?", "then": {"allowed": "deleted", "rejected": "kept"}},
                                              lambda r: peer.answer(r, {"outcome": {"outcome": "selected", "optionId": "allow-once"}}))
        params = request["params"]
        self.assertEqual(params["sessionId"], sid)
        self.assertEqual(params["toolCall"]["title"], "Delete it?")
        self.assertEqual([(o["optionId"], o["kind"]) for o in params["options"]], [("allow-once", "allow_once"), ("reject-once", "reject_once")])
        self.assertEqual(answer["result"]["stopReason"], "end_turn")
        chunks = [f["params"]["update"]["content"]["text"] for f in peer.log[mark:] if f.get("method") == "session/update"]
        self.assertEqual(chunks, ["before ", "deleted"])

    def test_reject(self):
        peer = self.peer()
        sid = peer.ready()
        mark = len(peer.log)
        _, answer = self.run_permission(peer, sid, {"then": {"allowed": "deleted", "rejected": "kept"}},
                                        lambda r: peer.answer(r, {"outcome": {"outcome": "selected", "optionId": "reject-once"}}))
        self.assertEqual(answer["result"]["stopReason"], "end_turn")
        self.assertEqual(texts([f["params"]["update"] for f in peer.log[mark:] if f.get("method") == "session/update"]), "before kept")

    def test_custom_options_and_allow_always(self):
        peer = self.peer()
        sid = peer.ready()
        spec = {"options": ["allow_always", "reject_always", {"optionId": "x1", "name": "Custom", "kind": "allow_once"}]}
        request, answer = self.run_permission(peer, sid, spec, lambda r: peer.answer(r, {"outcome": {"outcome": "selected", "optionId": "x1"}}))
        self.assertEqual([o["optionId"] for o in request["params"]["options"]], ["allow-always", "reject-always", "x1"])
        self.assertEqual(texts([f["params"]["update"] for f in peer.log if f.get("method") == "session/update"]), "before allowed")

    def test_cancelled_outcome_ends_the_turn_cancelled(self):
        peer = self.peer()
        sid = peer.ready()
        _, answer = self.run_permission(peer, sid, {}, lambda r: peer.answer(r, {"outcome": {"outcome": "cancelled"}}))
        self.assertEqual(answer["result"]["stopReason"], "cancelled")

    def test_session_cancel_while_waiting_ends_the_turn_cancelled_and_a_late_answer_is_harmless(self):
        peer = self.peer()
        sid = peer.ready()
        request_id = peer.start_prompt(sid, {"permission": {}})
        request = peer.agent_request("session/request_permission")
        peer.notify("session/cancel", {"sessionId": sid})
        self.assertEqual(peer.response(request_id)["result"]["stopReason"], "cancelled")
        peer.answer(request, {"outcome": {"outcome": "cancelled"}})  # what a spec client sends: late, for a finished turn
        self.assertEqual(peer.prompt(sid, "next")[0], "end_turn")  # the late answer did not confuse the next turn

    def test_cancel_order_answer_first_then_cancel(self):
        peer = self.peer()
        sid = peer.ready()
        request_id = peer.start_prompt(sid, {"permission": {}})
        request = peer.agent_request("session/request_permission")
        peer.answer(request, {"outcome": {"outcome": "cancelled"}})
        peer.notify("session/cancel", {"sessionId": sid})
        self.assertEqual(peer.response(request_id)["result"]["stopReason"], "cancelled")

    def test_error_answer_is_reported_and_the_turn_goes_on(self):
        peer = self.peer()
        sid = peer.ready()
        mark = len(peer.log)
        _, answer = self.run_permission(peer, sid, {}, lambda r: peer.answer(r, error={"code": -32601, "message": "no"}))
        self.assertEqual(answer["result"]["stopReason"], "end_turn")
        self.assertIn("permission: error -32601", texts([f["params"]["update"] for f in peer.log[mark:] if f.get("method") == "session/update"]))

    def test_permission_references_the_tool_of_the_turn(self):
        peer = self.peer()
        sid = peer.ready()
        request_id = peer.start_prompt(sid, {"delay": 0.01, "tool": {"kind": "execute", "title": "rm", "steps": ["pending"]}, "permission": {}})
        request = peer.agent_request("session/request_permission")
        call = [f["params"]["update"] for f in peer.log if f.get("method") == "session/update"][0]
        self.assertEqual(request["params"]["toolCall"]["toolCallId"], call["toolCallId"])
        peer.answer(request, {"outcome": {"outcome": "cancelled"}})
        peer.response(request_id)

    def test_the_read_loop_stays_free_while_waiting(self):
        peer = self.peer()
        sid = peer.ready()
        request_id = peer.start_prompt(sid, {"permission": {}})
        request = peer.agent_request("session/request_permission")
        other = peer.new()
        self.assertEqual(peer.prompt(other, "meanwhile")[0], "end_turn")
        self.assertEqual(peer.ok("session/set_mode", {"sessionId": sid, "modeId": "plan"}), {})
        peer.answer(request, {"outcome": {"outcome": "selected", "optionId": "allow-once"}})
        self.assertEqual(peer.response(request_id)["result"]["stopReason"], "end_turn")

    def test_pending_flood(self):
        peer = self.peer()
        sid = peer.ready()
        request_id = peer.start_prompt(sid, {"fault": "pending_flood", "delay": 0})
        peer.wait_for(lambda f, _: f.get("id") == 1099 and f.get("method") == "session/request_permission", what="request 1099")
        requests = [f for f in peer.log if f.get("method") == "session/request_permission"]
        self.assertEqual([f["id"] for f in requests], list(range(1000, 1100)))
        time.sleep(0.2)
        self.assertFalse(any(f.get("id") == request_id for f in peer.log), "answered before any permission was")
        for request in requests:
            peer.answer(request, {"outcome": {"outcome": "selected", "optionId": "allow-once"}})
        self.assertEqual(peer.response(request_id)["result"]["stopReason"], "end_turn")

    def test_pending_flood_cancel(self):
        peer = self.peer()
        sid = peer.ready()
        request_id = peer.start_prompt(sid, {"fault": "pending_flood", "delay": 0})
        peer.wait_for(lambda f, _: f.get("id") == 1099 and f.get("method") == "session/request_permission", what="request 1099")
        peer.notify("session/cancel", {"sessionId": sid})
        self.assertEqual(peer.response(request_id)["result"]["stopReason"], "cancelled")


class Elicitation(AgentCase):
    def ask(self, peer, sid, spec=None):
        request_id = peer.start_prompt(sid, {"delay": 0.01, "elicit": spec or {"message": "Your name?"}})
        return request_id, peer.agent_request("elicitation/create")

    def echo(self, peer, mark):
        return texts([f["params"]["update"] for f in peer.log[mark:] if f.get("method") == "session/update"])

    def test_form_request_and_accept(self):
        peer = self.peer()
        sid = peer.ready()
        mark = len(peer.log)
        request_id, request = self.ask(peer, sid)
        params = request["params"]
        self.assertEqual((params["mode"], params["message"], params["sessionId"]), ("form", "Your name?", sid))
        self.assertEqual(params["requestedSchema"]["type"], "object")
        self.assertIn("answer", params["requestedSchema"]["properties"])
        peer.answer(request, {"action": "accept", "content": {"answer": "Ada"}})
        self.assertEqual(peer.response(request_id)["result"]["stopReason"], "end_turn")
        self.assertEqual(self.echo(peer, mark), 'elicitation: accept {"answer": "Ada"}')

    def test_custom_schema_and_decline(self):
        peer = self.peer()
        sid = peer.ready()
        schema = {"type": "object", "properties": {"ok": {"type": "boolean", "title": "OK?"}}}
        mark = len(peer.log)
        request_id, request = self.ask(peer, sid, {"message": "m", "schema": schema})
        self.assertEqual(request["params"]["requestedSchema"], schema)
        peer.answer(request, {"action": "decline"})
        peer.response(request_id)
        self.assertEqual(self.echo(peer, mark), "elicitation: decline")

    def test_cancel_action_alone_goes_on_after_a_second(self):
        peer = self.peer()
        sid = peer.ready()
        mark = len(peer.log)
        request_id, request = self.ask(peer, sid)
        peer.answer(request, {"action": "cancel"})
        self.assertEqual(peer.response(request_id)["result"]["stopReason"], "end_turn")
        self.assertEqual(self.echo(peer, mark), "elicitation: cancel")

    def test_cancel_action_with_session_cancel_in_either_order(self):
        for cancel_first in (True, False):
            with self.subTest(cancel_first=cancel_first):
                peer = self.peer()
                sid = peer.ready()
                request_id, request = self.ask(peer, sid)
                if cancel_first:
                    peer.notify("session/cancel", {"sessionId": sid})
                    peer.answer(request, {"action": "cancel"})
                else:
                    peer.answer(request, {"action": "cancel"})
                    peer.notify("session/cancel", {"sessionId": sid})
                self.assertEqual(peer.response(request_id)["result"]["stopReason"], "cancelled")

    def test_error_answer(self):
        peer = self.peer()
        sid = peer.ready()
        mark = len(peer.log)
        request_id, request = self.ask(peer, sid)
        peer.answer(request, error={"code": -32601, "message": "no forms here"})
        peer.response(request_id)
        self.assertEqual(self.echo(peer, mark), "elicitation: error -32601")

    URL_SPEC = {"mode": "url", "url": "https://example.invalid/signin", "elicitationId": "e1", "message": "Sign in"}

    def completions(self, peer):
        return [f for f in peer.log if f.get("method") == "elicitation/complete"]

    def test_url_request_and_accept(self):
        peer = self.peer()
        sid = peer.ready()
        mark = len(peer.log)
        request_id, request = self.ask(peer, sid, self.URL_SPEC)
        params = request["params"]
        self.assertEqual((params["mode"], params["message"], params["sessionId"]), ("url", "Sign in", sid))
        self.assertEqual((params["url"], params["elicitationId"]), ("https://example.invalid/signin", "e1"))
        self.assertNotIn("requestedSchema", params)
        peer.answer(request, {"action": "accept"})
        self.assertEqual(peer.response(request_id)["result"]["stopReason"], "end_turn")
        self.assertEqual(self.echo(peer, mark), "elicitation: accept")
        self.assertEqual(self.completions(peer), [])  # only with the directive's `complete`

    def test_url_accept_with_complete_sends_the_notification(self):
        peer = self.peer()
        sid = peer.ready()
        request_id, request = self.ask(peer, sid, dict(self.URL_SPEC, complete=True))
        peer.answer(request, {"action": "accept"})
        peer.response(request_id)
        self.assertEqual(self.completions(peer), [{"jsonrpc": "2.0", "method": "elicitation/complete", "params": {"elicitationId": "e1"}}])

    def test_url_decline_sends_no_notification(self):
        peer = self.peer()
        sid = peer.ready()
        mark = len(peer.log)
        request_id, request = self.ask(peer, sid, dict(self.URL_SPEC, complete=True))
        peer.answer(request, {"action": "decline"})
        peer.response(request_id)
        self.assertEqual(self.echo(peer, mark), "elicitation: decline")
        self.assertEqual(self.completions(peer), [])


class Cancel(AgentCase):
    def test_cancel_mid_turn_sends_what_was_emitted_then_cancelled(self):
        peer = self.peer()
        sid = peer.ready()
        request_id = peer.start_prompt(sid, {"chunks": 20, "delay": 0.1})
        peer.wait_for(lambda f, _: f.get("method") == "session/update", what="the first chunk")
        peer.notify("session/cancel", {"sessionId": sid})
        answer = peer.response(request_id)
        self.assertEqual(answer["result"]["stopReason"], "cancelled")
        updates = [f for f in peer.log if f.get("method") == "session/update"]
        self.assertTrue(1 <= len(updates) < 20)
        self.assertEqual(peer.log[-1], answer)  # nothing after the answer, every update before it
        time.sleep(0.4)
        self.assertEqual(peer.log[-1], answer)  # the turn really stopped

    def test_cancel_when_idle_is_ignored(self):
        peer = self.peer()
        sid = peer.ready()
        peer.notify("session/cancel", {"sessionId": sid})
        peer.notify("session/cancel", {"sessionId": "unknown"})
        peer.notify("session/cancel", {})
        peer.notify("session/cancel", [])
        stop, updates, _ = peer.prompt(sid, "after the cancel")
        self.assertEqual((stop, texts(updates)), ("end_turn", "echo: after the cancel"))

    def test_cancel_of_one_session_leaves_the_other(self):
        peer = self.peer()
        peer.initialize()
        one, two = peer.new(), peer.new()
        first = peer.start_prompt(one, {"chunks": 30, "delay": 0.05})
        second = peer.start_prompt(two, {"chunks": 3, "delay": 0.05})
        peer.notify("session/cancel", {"sessionId": one})
        self.assertEqual(peer.response(first)["result"]["stopReason"], "cancelled")
        self.assertEqual(peer.response(second)["result"]["stopReason"], "end_turn")

    def test_hang_cancelable_and_no_answer_answer_cancelled(self):
        for fault in ("hang_cancelable", "no_answer"):
            with self.subTest(fault=fault):
                peer = self.peer()
                sid = peer.ready()
                request_id = peer.start_prompt(sid, {"fault": fault, "chunks": ["partial"], "delay": 0.01})
                peer.wait_for(lambda f, _: f.get("method") == "session/update", what="the chunk")
                time.sleep(0.3)
                self.assertFalse(any(f.get("id") == request_id for f in peer.log), "answered before the cancel")
                peer.notify("session/cancel", {"sessionId": sid})
                self.assertEqual(peer.response(request_id)["result"]["stopReason"], "cancelled")
                self.assertEqual(peer.prompt(sid, "again")[0], "end_turn")

    def test_hang_ignores_cancel_and_never_answers(self):
        peer = self.peer()
        sid = peer.ready()
        request_id = peer.start_prompt(sid, {"fault": "hang", "chunks": ["partial"], "delay": 0.01})
        peer.wait_for(lambda f, _: f.get("method") == "session/update", what="the chunk")
        peer.notify("session/cancel", {"sessionId": sid})
        time.sleep(0.6)
        self.assertFalse(any(f.get("id") == request_id for f in peer.log))
        other = peer.new()  # the read loop is alive
        self.assertEqual(peer.prompt(other, "still here")[0], "end_turn")

    def test_cancel_races_never_break_the_framing_or_the_session(self):
        peer = self.peer()
        sid = peer.ready()
        outcomes = set()
        for number in range(25):
            request_id = peer.start_prompt(sid, {"chunks": 4, "delay": 0.002})
            time.sleep(0.001 * (number % 7))
            peer.notify("session/cancel", {"sessionId": sid})
            answer = peer.response(request_id)
            self.assertIn(answer["result"]["stopReason"], ("end_turn", "cancelled"))
            outcomes.add(answer["result"]["stopReason"])
            self.assertEqual(peer.log[-1], answer, "an update came after the answer")
        self.assertEqual(peer.prompt(sid, "last")[0], "end_turn")

    def test_close_cancels_the_running_turn(self):
        peer = self.peer()
        sid = peer.ready()
        request_id = peer.start_prompt(sid, {"chunks": 50, "delay": 0.1})
        peer.wait_for(lambda f, _: f.get("method") == "session/update", what="the first chunk")
        peer.ok("session/close", {"sessionId": sid})
        self.assertEqual(peer.response(request_id)["result"]["stopReason"], "cancelled")


class Faults(AgentCase):
    def test_stderr_noise(self):
        peer = self.peer()
        sid = peer.ready()
        stop, updates, _ = peer.prompt(sid, {"fault": "stderr_noise", "chunks": ["x"], "delay": 0.01})
        self.assertEqual((stop, texts(updates)), ("end_turn", "x"))
        time.sleep(0.2)
        noise = [line for line in peer.stderr_lines if line.startswith(b"noise ")]
        self.assertEqual(len(noise), 200)
        self.assertTrue(all(len(line) >= 1000 for line in noise))

    def test_big_frame(self):
        peer = self.peer(stdout_raw=False)
        sid = peer.ready()
        stop, updates, _ = peer.prompt(sid, {"fault": "big_frame", "chunks": ["a"], "delay": 0.01}, timeout=30)
        big = [u for u in updates if len(u["content"]["text"]) > 1000]
        self.assertEqual((stop, len(big), len(big[0]["content"]["text"])), ("end_turn", 1, 600 * 1024))

    def test_huge_frame(self):
        peer = self.peer()
        sid = peer.ready()
        stop, updates, _ = peer.prompt(sid, {"fault": "huge_frame", "delay": 0.01}, timeout=60)
        self.assertEqual(stop, "end_turn")
        self.assertEqual(len(updates[0]["content"]["text"]), 12 * 1024 * 1024)

    def test_coalesced_frames_arrive_in_one_write(self):
        peer = self.peer(stdout_raw=True)
        sid = peer.ready()
        stop, updates, _ = peer.prompt(sid, {"fault": "coalesced_frames", "delay": 0.01, "chunks": ["a"]})
        self.assertEqual(texts(updates), "a[co1][co2][co3]")
        reads = [data for _, data in peer.reads]
        self.assertTrue(any(b"[co1]" in data and b"[co2]" in data for data in reads), "the two frames were written separately")
        self.assertTrue(any(b"[co3]" in data and b'"stopReason"' in data for data in reads), "the last update and the answer were separate writes")

    def test_split_frame_arrives_in_three_writes_inside_a_character(self):
        peer = self.peer(stdout_raw=True)
        sid = peer.ready()
        stop, updates, _ = peer.prompt(sid, {"fault": "split_frame", "delay": 0.01})
        self.assertEqual(texts(updates), "split-é-frame")
        cut = [i for i, (_, data) in enumerate(peer.reads) if data.endswith(b"\xc3")]
        self.assertTrue(cut, "no read ended inside the two-byte character; reads: %r" % [d[-12:] for _, d in peer.reads])
        # the frame arrives as three separate reads with pauses between them: up to the first byte of é, the middle, the end
        first = cut[0]
        self.assertLess(first + 2, len(peer.reads) + 1)
        middle, last = peer.reads[first + 1], peer.reads[first + 2]
        self.assertFalse(middle[1].endswith(b"\n"))
        self.assertTrue(last[1].endswith(b"\n"))
        self.assertGreaterEqual(middle[0] - peer.reads[first][0], 0.03)
        self.assertGreaterEqual(last[0] - middle[0], 0.03)

    def test_exit_after_one_chunk_with_code_three(self):
        peer = self.peer()
        sid = peer.ready()
        request_id = peer.start_prompt(sid, {"fault": "exit", "chunks": ["never"]})
        self.assertEqual(peer.proc.wait(10), 3)
        time.sleep(0.1)
        updates = [f for f in peer.log if f.get("method") == "session/update"]
        self.assertEqual([u["params"]["update"]["content"]["text"] for u in updates], ["about to exit"])
        self.assertFalse(any(f.get("id") == request_id for f in peer.log))

    def test_dup_id_sends_a_wrong_id_answer_first(self):
        peer = self.peer()
        sid = peer.ready()
        request_id = peer.start_prompt(sid, {"fault": "dup_id", "chunks": ["x"], "delay": 0.01})
        answer = peer.response(request_id)
        wrong = [f for f in peer.log if "method" not in f and f.get("id") not in (request_id, 1, 2) and "result" in f]
        self.assertEqual(len(wrong), 1)
        self.assertNotEqual(wrong[0]["id"], request_id)
        self.assertLess(peer.log.index(wrong[0]), peer.log.index(answer))
        self.assertEqual(answer["result"]["stopReason"], "end_turn")

    def test_garbage_lines_and_nothing_else_invalid(self):
        peer = self.peer(check_stdout=False)
        sid = peer.ready()
        stop, updates, _ = peer.prompt(sid, {"fault": "garbage", "chunks": ["x"], "delay": 0.01})
        self.assertEqual(stop, "end_turn")
        self.assertEqual(peer.bad_lines, [b"this line is not json\n", b'["a","json","array","not","a","frame"]\n'])

    def test_slow_start_by_environment(self):
        peer = self.peer(env={"FAKE_ACP_FAULT": "slow_start", "FAKE_ACP_SLOW_START_SECONDS": "0.8"})
        started = time.monotonic()
        peer.initialize()
        self.assertGreaterEqual(time.monotonic() - started, 0.75)
        self.assertEqual(peer.prompt(peer.new(), "x")[0], "end_turn")

    def test_slow_start_default_is_three_seconds(self):
        peer = self.peer(env={"FAKE_ACP_FAULT": "slow_start"})
        started = time.monotonic()
        peer.initialize()
        self.assertGreaterEqual(time.monotonic() - started, 2.9)

    def test_slow_start_directive_delays_the_turn(self):
        peer = self.peer()
        sid = peer.ready()
        started = time.monotonic()
        peer.prompt(sid, {"fault": "slow_start", "chunks": ["x"], "delay": 0})
        self.assertGreaterEqual(time.monotonic() - started, 2.9)

    def test_secret_split_across_chunks_and_whole_in_a_tool_output(self):
        peer = self.peer()
        sid = peer.ready()
        stop, updates, _ = peer.prompt(sid, {"fault": "secret", "delay": 0.01})
        chunks = [u for u in updates if u["sessionUpdate"] == "agent_message_chunk"]
        self.assertEqual(len(chunks), 2)
        self.assertEqual(chunks[0]["messageId"], chunks[1]["messageId"])
        token = fake_acp_agent.SECRET_TOKEN
        self.assertTrue(token.startswith("sk-ant-") and len(token) == len("sk-ant-") + 40 and token[7:].isalpha())
        self.assertNotIn(token, chunks[0]["content"]["text"])
        self.assertNotIn(token, chunks[1]["content"]["text"])
        for chunk in chunks:  # neither half alone reaches the 16 characters the Redactor needs after "sk-ant-"
            tail = chunk["content"]["text"]
            self.assertLess(len(tail.split("sk-ant-")[-1].split()[0]) if "sk-ant-" in tail else 0, 16)
        self.assertIn(token, texts(updates))
        tool = [u for u in updates if u["sessionUpdate"] == "tool_call"][0]
        self.assertIn(token, tool["content"][0]["content"]["text"])

    def test_unknown_fault_is_refused_before_any_update(self):
        peer = self.peer()
        sid = peer.ready()
        mark = len(peer.log)
        peer.fails("session/prompt", {"sessionId": sid, "prompt": peer.blocks('@fake {"fault":"explode"}')})
        self.assertFalse([f for f in peer.log[mark:] if f.get("method") == "session/update"])

    def test_every_documented_fault_is_known(self):
        documented = {"stderr_noise", "big_frame", "huge_frame", "coalesced_frames", "split_frame", "hang", "hang_cancelable", "exit",
                      "no_answer", "dup_id", "garbage", "slow_start", "secret", "pending_flood"}
        self.assertEqual(set(fake_acp_agent.FAULTS), documented)

    def test_raw_output_directive_sends_the_object_as_rawoutput_of_a_completed_tool_call(self):
        peer = self.peer()
        sid = peer.ready()
        value = {"access_token": "opaqueFAKEvalue123456", "nested": {"refresh_token": "opaqueFAKEvalue654321"}, "exit_code": 0}
        _, updates, _ = peer.prompt(sid, {"delay": 0.01, "raw_output": value})
        calls = [u for u in updates if u["sessionUpdate"] == "tool_call" and "rawOutput" in u]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["rawOutput"], value)
        self.assertEqual(calls[0]["status"], "completed")


class Store(AgentCase):
    def run_agent(self, store, *args, **kwargs):
        peer = self.peer(list(args), store=store, **kwargs)
        peer.initialize()
        return peer

    def test_load_replays_history_after_a_restart(self):
        store = os.path.join(self.dir, "store")
        first = self.run_agent(store)
        sid = first.new("/work/a")
        first.prompt(sid, "first question")
        first.prompt(sid, {"delay": 0.01, "thought": "pondering", "chunks": ["alpha ", "beta"], "plan": ["s1", "s2"],
                           "tool": {"kind": "edit", "title": "edit", "content": "done", "diff": {"path": "/a", "old": "x", "new": "y"}},
                           "title": "T", "usage": {"used": 1, "size": 2}, "config": {"mode": "plan"}})
        first.close()
        second = self.run_agent(store)
        mark = len(second.log)
        loaded = second.ok("session/load", {"sessionId": sid, "cwd": "/work/b", "mcpServers": []})
        self.assertEqual(loaded["modes"]["currentModeId"], "plan")  # state, not replayed
        replay = [f["params"]["update"] for f in second.log[mark:] if f.get("method") == "session/update"]
        self.assertEqual(kinds(replay), ["user_message_chunk", "agent_message_chunk", "agent_message_chunk", "user_message_chunk",
                                         "agent_thought_chunk", "agent_message_chunk", "agent_message_chunk", "tool_call",
                                         "tool_call_update", "tool_call_update", "plan", "plan"])
        self.assertEqual(texts(replay, "user_message_chunk"), "first question@fake " + json.dumps({
            "delay": 0.01, "thought": "pondering", "chunks": ["alpha ", "beta"], "plan": ["s1", "s2"],
            "tool": {"kind": "edit", "title": "edit", "content": "done", "diff": {"path": "/a", "old": "x", "new": "y"}},
            "title": "T", "usage": {"used": 1, "size": 2}, "config": {"mode": "plan"}}))
        self.assertEqual(texts(replay[:3]), "echo: first question")
        self.assertTrue(all(u.get("messageId") for u in replay if u["sessionUpdate"].endswith("_chunk")))
        self.assertEqual(replay[1]["messageId"], replay[2]["messageId"])
        self.assertNotEqual(replay[1]["messageId"], replay[5]["messageId"])
        # the replay is complete before the load answer, which is the last frame
        self.assertEqual(second.log[-1].get("result"), loaded)
        # the loaded session is live: a prompt works and it is stored again
        self.assertEqual(second.prompt(sid, "third")[0], "end_turn")

    def test_resume_does_not_replay_and_not_loaded_before(self):
        store = os.path.join(self.dir, "store")
        first = self.run_agent(store)
        sid = first.new()
        first.prompt(sid, "hello")
        first.close()
        second = self.run_agent(store)
        self.assertEqual(second.fails("session/prompt", {"sessionId": sid, "prompt": second.blocks("x")})["code"], -32002)
        mark = len(second.log)
        second.ok("session/resume", {"sessionId": sid, "cwd": "/tmp"})
        self.assertFalse([f for f in second.log[mark:] if f.get("method") == "session/update"])
        self.assertEqual(second.prompt(sid, "x")[0], "end_turn")

    def test_load_unknown_session_and_path_tricks(self):
        store = os.path.join(self.dir, "store")
        peer = self.run_agent(store)
        for bad in ("missing", "../etc/passwd", "", ".hidden", "a/b"):
            error = peer.fails("session/load", {"sessionId": bad, "cwd": "/tmp", "mcpServers": []})
            self.assertEqual(error["code"], -32002 if bad else -32002, bad)

    def test_list_pages_filters_and_orders(self):
        store = os.path.join(self.dir, "store")
        peer = self.run_agent(store, env={"FAKE_ACP_LIST_PAGE": "2"})
        ids = []
        for number in range(5):
            ids.append(peer.ok("session/new", {"cwd": "/w/%d" % (number % 2), "mcpServers": []})["sessionId"])
        seen, cursor = [], None
        while True:
            page = peer.ok("session/list", {"cursor": cursor} if cursor else {})
            self.assertLessEqual(len(page["sessions"]), 2)
            seen += [item["sessionId"] for item in page["sessions"]]
            cursor = page.get("nextCursor")
            if not cursor:
                break
        self.assertEqual(sorted(seen), sorted(ids))
        self.assertEqual(len(set(seen)), 5)
        only = peer.ok("session/list", {"cwd": "/w/1"})
        self.assertEqual({item["cwd"] for item in only["sessions"]}, {"/w/1"})
        self.assertEqual(len(only["sessions"]), 2)
        self.assertEqual(peer.fails("session/list", {"cursor": "junk"})["code"], -32602)
        self.assertEqual(peer.fails("session/list", {"cursor": "-1"})["code"], -32602)

    def test_list_shows_the_title_and_survives_restart(self):
        store = os.path.join(self.dir, "store")
        first = self.run_agent(store)
        sid = first.new("/w")
        first.prompt(sid, {"title": "Named"})
        first.close()
        second = self.run_agent(store)
        items = second.ok("session/list", {})["sessions"]
        self.assertEqual([(i["sessionId"], i["title"]) for i in items], [(sid, "Named")])
        self.assertRegex(items[0]["updatedAt"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_mode_and_options_persist(self):
        store = os.path.join(self.dir, "store")
        first = self.run_agent(store)
        sid = first.new()
        first.ok("session/set_mode", {"sessionId": sid, "modeId": "yolo"})
        first.ok("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "smart"})
        first.close()
        second = self.run_agent(store)
        state = second.ok("session/resume", {"sessionId": sid, "cwd": "/tmp"})
        self.assertEqual(state["modes"]["currentModeId"], "yolo")
        self.assertEqual({o["id"]: o["currentValue"] for o in state["configOptions"]}["model"], "smart")

    def test_forget_variant_brings_back_defaults_but_still_replays_the_conversation(self):
        store = os.path.join(self.dir, "store")
        first = self.run_agent(store, "--variant", "forget")
        sid = first.new()
        first.ok("session/set_mode", {"sessionId": sid, "modeId": "yolo"})
        first.ok("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "smart"})
        first.ok("session/set_config_option", {"sessionId": sid, "configId": "verbose", "type": "boolean", "value": True})
        self.assertEqual(first.prompt(sid, "remember me")[0], "end_turn")
        first.close()
        for how in ("load", "resume"):
            second = self.run_agent(store, "--variant", "forget")
            mark = len(second.log)
            if how == "load":
                state = second.ok("session/load", {"sessionId": sid, "cwd": "/tmp", "mcpServers": []})
                replay = [f["params"]["update"] for f in second.log[mark:] if f.get("method") == "session/update"]
                self.assertEqual(texts(replay), "echo: remember me")  # the conversation store still replays
                self.assertEqual(texts(replay, "user_message_chunk"), "remember me")
            else:
                state = second.ok("session/resume", {"sessionId": sid, "cwd": "/tmp"})
            self.assertEqual(state["modes"]["currentModeId"], "default", how)
            self.assertEqual({o["id"]: o["currentValue"] for o in state["configOptions"]}, {"model": "fast", "verbose": False}, how)
            # setting still works normally afterwards, and a replacement session/new is at the defaults too
            second.ok("session/set_mode", {"sessionId": sid, "modeId": "plan"})
            result = second.ok("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "smart"})
            self.assertEqual({o["id"]: o["currentValue"] for o in result["configOptions"]}["model"], "smart")
            fresh = second.ok("session/new", {"cwd": "/tmp", "mcpServers": []})
            self.assertEqual(fresh["modes"]["currentModeId"], "default")
            second.close()

    def test_stuck_variant_takes_a_model_on_a_new_session_then_refuses_it_after_a_revival(self):
        store = os.path.join(self.dir, "store")
        first = self.run_agent(store, "--variant", "stuck")
        sid = first.new()
        first.ok("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "smart"})
        first.ok("session/set_mode", {"sessionId": sid, "modeId": "yolo"})
        first.close()
        for how in ("load", "resume"):
            second = self.run_agent(store, "--variant", "stuck")
            params = {"sessionId": sid, "cwd": "/tmp", "mcpServers": []}
            state = second.ok("session/" + how, params)
            self.assertEqual({o["id"]: o["currentValue"] for o in state["configOptions"]}["model"], "fast", how)  # back at the default
            error = second.fails("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "smart"})
            self.assertEqual(error["code"], -32603, how)
            # the other settings still work
            second.ok("session/set_mode", {"sessionId": sid, "modeId": "plan"})
            second.ok("session/set_config_option", {"sessionId": sid, "configId": "verbose", "type": "boolean", "value": True})
            # a session created by session/new in the revived process still takes a model
            fresh = second.new()
            second.ok("session/set_config_option", {"sessionId": fresh, "configId": "model", "value": "smart"})
            second.close()

    def test_silent_variant_reports_no_modes_and_no_config_options_after_load_or_resume_but_takes_a_model(self):
        store = os.path.join(self.dir, "store")
        first = self.run_agent(store, "--variant", "silent")
        sid = first.new()
        created = first.ok("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "smart"})
        self.assertEqual({o["id"]: o["currentValue"] for o in created["configOptions"]}["model"], "smart")
        first.close()
        for how in ("load", "resume"):
            second = self.run_agent(store, "--variant", "silent")
            mark = len(second.log)
            state = second.ok("session/" + how, {"sessionId": sid, "cwd": "/tmp", "mcpServers": []})
            self.assertNotIn("configOptions", state, how)
            self.assertNotIn("modes", state, how)
            self.assertFalse([f for f in second.log[mark:] if f.get("method") == "session/update"
                              and f["params"]["update"]["sessionUpdate"] in ("config_option_update", "current_mode_update")], how)
            # the agent really runs on its default; an explicit set works and its result confirms the value
            result = second.ok("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "smart"})
            self.assertEqual({o["id"]: o["currentValue"] for o in result["configOptions"]}["model"], "smart", how)
            self.assertEqual(second.fails("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "nope"})["code"], -32602)
            fresh = second.new()  # a session/new reports as default does
            self.assertIn("configOptions", second.ok("session/new", {"cwd": "/tmp", "mcpServers": []}))
            self.assertTrue(fresh)
            second.close()

    def test_the_default_variant_takes_a_model_after_a_revival_unlike_stuck(self):
        store = os.path.join(self.dir, "store")
        first = self.run_agent(store)
        sid = first.new()
        first.close()
        again = self.run_agent(store)
        again.ok("session/resume", {"sessionId": sid, "cwd": "/tmp"})
        again.ok("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "smart"})

    def test_the_default_variant_keeps_what_was_set_unlike_forget(self):
        store = os.path.join(self.dir, "store")
        first = self.run_agent(store, "--variant", "forget")
        sid = first.new()
        first.ok("session/set_mode", {"sessionId": sid, "modeId": "yolo"})
        first.close()
        again = self.run_agent(store)  # no --variant forget
        self.assertEqual(again.ok("session/resume", {"sessionId": sid, "cwd": "/tmp"})["modes"]["currentModeId"], "yolo")

    def test_store_from_environment_and_temporary_default(self):
        store = os.path.join(self.dir, "env-store")
        first = self.peer(env={"FAKE_ACP_STORE": store})
        first.initialize()
        sid = first.new()
        first.close()
        self.assertTrue(os.path.exists(os.path.join(store, sid + ".json")))
        second = self.peer(env={"FAKE_ACP_STORE": store})
        second.initialize()
        second.ok("session/resume", {"sessionId": sid, "cwd": "/"})
        # without a store, sessions do not outlive the process, and the temporary directory is removed
        third = self.peer()
        third.initialize()
        gone = third.new()
        third.close()
        fourth = self.peer()
        fourth.initialize()
        self.assertEqual(fourth.fails("session/resume", {"sessionId": gone, "cwd": "/"})["code"], -32002)

    def test_turn_in_flight_when_killed_leaves_its_prompt_in_the_store(self):
        store = os.path.join(self.dir, "store")
        first = self.run_agent(store)
        sid = first.new()
        first.start_prompt(sid, {"fault": "hang", "chunks": ["partial"], "delay": 0.01})
        first.wait_for(lambda f, _: f.get("method") == "session/update", what="the chunk")
        first.kill()
        second = self.run_agent(store)
        mark = len(second.log)
        second.ok("session/load", {"sessionId": sid, "cwd": "/", "mcpServers": []})
        replay = [f["params"]["update"] for f in second.log[mark:] if f.get("method") == "session/update"]
        self.assertEqual(kinds(replay), ["user_message_chunk"])

    def test_exit_fault_stores_the_chunk_it_sent(self):
        store = os.path.join(self.dir, "store")
        first = self.run_agent(store)
        sid = first.new()
        first.start_prompt(sid, {"fault": "exit"})
        self.assertEqual(first.proc.wait(10), 3)
        second = self.run_agent(store)
        mark = len(second.log)
        second.ok("session/load", {"sessionId": sid, "cwd": "/", "mcpServers": []})
        replay = [f["params"]["update"] for f in second.log[mark:] if f.get("method") == "session/update"]
        self.assertEqual(texts(replay), "about to exit")

    def test_big_chunks_are_not_stored(self):
        store = os.path.join(self.dir, "store")
        first = self.run_agent(store)
        sid = first.new()
        first.prompt(sid, {"fault": "big_frame", "chunks": ["small"], "delay": 0.01}, timeout=30)
        first.close()
        self.assertLess(os.path.getsize(os.path.join(store, sid + ".json")), 20000)

    def test_variant_with_load_removed_still_keeps_the_store_for_resume(self):
        store = os.path.join(self.dir, "store")
        first = self.run_agent(store, "--variant", "resume")
        sid = first.new()
        first.close()
        second = self.run_agent(store, "--variant", "resume")
        second.ok("session/resume", {"sessionId": sid, "cwd": "/"})

    def test_corrupt_store_file_is_not_a_session(self):
        store = os.path.join(self.dir, "store")
        os.makedirs(store)
        with open(os.path.join(store, "fake-bad.json"), "w") as handle:
            handle.write("{not json")
        peer = self.run_agent(store)
        self.assertEqual(peer.fails("session/load", {"sessionId": "fake-bad", "cwd": "/", "mcpServers": []})["code"], -32002)
        self.assertEqual(peer.ok("session/list", {})["sessions"], [])


class ConstantsAndFixtures(unittest.TestCase):
    def test_fixtures_file_is_well_formed(self):
        with open(FIXTURES, encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertEqual(data["version"], 1)
        cases = data["cases"]
        self.assertGreaterEqual(len(cases), 40)
        self.assertEqual(len({case["name"] for case in cases}), len(cases), "case names must be unique")
        for case in cases:
            self.assertEqual(set(case), {"name", "input", "must_not_contain", "must_contain"}, case["name"])
            self.assertIsInstance(case["input"], str)
            self.assertTrue(all(isinstance(x, str) and x for x in case["must_not_contain"] + case["must_contain"]), case["name"])
            for secret in case["must_not_contain"]:
                self.assertIn(secret, case["input"], "%s: the secret must occur in the input" % case["name"])
        masked = [c for c in cases if c["must_not_contain"]]
        kept = [c for c in cases if not c["must_not_contain"]]
        self.assertGreaterEqual(len(masked), 20)
        self.assertGreaterEqual(len(kept), 10)
        joined = " ".join(c["input"] for c in cases)
        self.assertIn(fake_acp_agent.SECRET_TOKEN, joined)  # the fault `secret` token is covered by a case

    def test_schema_checker_catches_what_it_should(self):
        checker = SCHEMA_CHECKER
        good = {"sessionId": "s", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "x"}}}
        self.assertEqual(checker.check("SessionNotification", good), [])
        for broken in ({"sessionId": "s"},
                       {"sessionId": "s", "update": {"sessionUpdate": "agent_message_chunk"}},
                       {"sessionId": "s", "update": {"sessionUpdate": "tool_call", "toolCallId": "t"}},
                       {"sessionId": "s", "update": {"sessionUpdate": "plan", "entries": [{"content": "x", "priority": "urgent", "status": "pending"}]}},
                       {"sessionId": 5, "update": good["update"]}):
            self.assertTrue(checker.check("SessionNotification", broken), broken)
        self.assertTrue(checker.check("PromptResponse", {"stopReason": "done"}))
        self.assertEqual(checker.check("PromptResponse", {"stopReason": "refusal"}), [])

    def test_schema_checker_applies_not_and_exact_one_of(self):
        checker = SCHEMA_CHECKER
        base = {"message": "q", "sessionId": "s"}
        self.assertEqual(checker.check("CreateElicitationRequest", {**base, "mode": "form", "requestedSchema": {"type": "object", "properties": {}}}), [])
        # a known mode with its required field missing must not slip through the fallback branch (whose `not` excludes the known modes)
        self.assertTrue(checker.check("CreateElicitationRequest", {**base, "mode": "form"}))
        self.assertTrue(checker.check("CreateElicitationRequest", {**base, "mode": "url"}))
        self.assertEqual(checker.check("CreateElicitationRequest", {**base, "mode": "future-mode"}), [])
        schema = {"oneOf": [{"type": "string"}, {"type": "string", "minLength": 2}, {"type": "integer", "maximum": 3}]}
        self.assertEqual(checker.errors(schema, 3, "v"), [])
        self.assertEqual(checker.errors(schema, "a", "v"), [])
        self.assertTrue(checker.errors(schema, "ab", "v"), "two branches match: not exactly one")
        self.assertTrue(checker.errors(schema, 4, "v"), "no branch matches")
        self.assertTrue(checker.errors({"not": {"type": "string"}}, "x", "v"))
        self.assertEqual(checker.errors({"not": {"type": "string"}}, 1, "v"), [])


class GapFeatures(AgentCase):
    """Variants `load` and `full` and the directive `terminal_output` (docs/ACP.md section 14, added 2 November 2026)."""

    def test_load_variant_refuses_resume(self):
        peer = self.peer(["--variant", "load"])
        peer.initialize()
        sid = peer.new()
        self.assertEqual(peer.fails("session/resume", {"sessionId": sid, "cwd": "/tmp"})["code"], -32601)
        peer.ok("session/load", {"sessionId": sid, "cwd": "/tmp", "mcpServers": []})

    def test_steering_is_announced_only_by_full(self):
        for variant, announced in (("default", False), ("full", True)):
            with self.subTest(variant=variant):
                peer = self.peer(["--variant", variant])
                result = peer.initialize()
                self.assertEqual(((result.get("_meta") or {}).get("steering") or {}).get("supported", False), announced)

    def test_steering_inside_a_turn_and_after_it(self):
        peer = self.peer(["--variant", "full"])
        sid = peer.ready()
        first = peer.start_prompt(sid, {"fault": "hang_cancelable"})
        time.sleep(0.2)
        steer = {"sessionId": sid, "prompt": peer.blocks("go left"), "_meta": {"steering": {"idleBehavior": "promptRequired"}}}
        self.assertEqual(peer.ok("_session/steering", steer), {"outcome": "injected"})
        said = texts([frame["params"]["update"] for frame in peer.log if frame.get("method") == "session/update"])
        self.assertIn('steered: go left | meta: {"steering": {"idleBehavior": "promptRequired"}}', said)
        peer.notify("session/cancel", {"sessionId": sid})
        self.assertEqual(peer.response(first)["result"]["stopReason"], "cancelled")
        self.assertEqual(peer.ok("_session/steering", steer)["outcome"], "promptRequired")
        self.assertEqual(peer.ok("_session/steering", {"sessionId": sid, "prompt": peer.blocks("x")})["outcome"], "startedNewTurn")
        self.assertEqual(peer.fails("_session/steering", {"sessionId": sid, "prompt": []})["code"], -32602)
        self.assertEqual(peer.fails("_session/steering", {"sessionId": "nope", "prompt": peer.blocks("x")})["code"], -32002)

    def test_default_has_no_steering_delete_or_fork(self):
        peer = self.peer()
        sid = peer.ready()
        for method in ("_session/steering", "session/delete", "session/fork"):
            self.assertEqual(peer.fails(method, {"sessionId": sid, "prompt": peer.blocks("x"), "cwd": "/tmp"})["code"], -32601)

    def test_delete_removes_the_stored_copy_and_is_idempotent(self):
        peer = self.peer(["--variant", "full"], store=self.dir)
        sid = peer.ready()
        peer.prompt(sid, "remember me")
        self.assertIn(sid, [item["sessionId"] for item in peer.ok("session/list", {})["sessions"]])
        self.assertEqual(peer.ok("session/delete", {"sessionId": sid}), {})
        self.assertNotIn(sid, [item["sessionId"] for item in peer.ok("session/list", {})["sessions"]])
        self.assertEqual(peer.fails("session/load", {"sessionId": sid, "cwd": "/tmp", "mcpServers": []})["code"], -32002)
        self.assertEqual(peer.ok("session/delete", {"sessionId": sid}), {})
        self.assertFalse(os.path.exists(os.path.join(self.dir, sid + ".json")))

    def test_fork_copies_history_memory_and_options(self):
        peer = self.peer(["--variant", "full"], store=self.dir)
        sid = peer.ready()
        peer.prompt(sid, {"remember": "saffron", "chunks": ["noted"]})
        peer.ok("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "smart"})
        forked = peer.ok("session/fork", {"sessionId": sid, "cwd": "/tmp/forked", "mcpServers": []})
        self.assertNotEqual(forked["sessionId"], sid)
        self.assertEqual([o["currentValue"] for o in forked["configOptions"] if o["id"] == "model"], ["smart"])
        stop, updates, _ = peer.prompt(forked["sessionId"], {"recall": True})
        self.assertEqual((stop, texts(updates)), ("end_turn", "saffron"))
        self.assertEqual(peer.fails("session/fork", {"sessionId": "nope", "cwd": "/tmp"})["code"], -32002)

    def test_terminal_output_directive(self):
        peer = self.peer()
        sid = peer.ready()
        stop, updates, _ = peer.prompt(sid, {"delay": 0.01, "terminal_output": {"chunks": ["a", "b"], "exit": 2, "terminal_id": "t9"}})
        self.assertEqual(stop, "end_turn")
        self.assertEqual(kinds(updates), ["tool_call", "tool_call_update", "tool_call_update", "tool_call_update"])
        call = updates[0]
        self.assertEqual((call["kind"], call["content"]), ("execute", [{"type": "terminal", "terminalId": "t9"}]))
        self.assertEqual(call["_meta"]["terminal_info"]["terminal_id"], "t9")
        self.assertEqual([u["_meta"]["terminal_output_delta"] for u in updates[1:3]],
                         [{"terminal_id": "t9", "data": "a"}, {"terminal_id": "t9", "data": "b"}])
        self.assertEqual(updates[3]["status"], "completed")
        self.assertEqual(updates[3]["_meta"]["terminal_exit"], {"terminal_id": "t9", "exit_code": 2, "signal": None})
        stop, updates, _ = peer.prompt(sid, {"delay": 0.01, "terminal_output": {"chunks": ["x"], "key": "terminal_output"}})
        self.assertEqual(updates[1]["_meta"], {"terminal_output": {"terminal_id": "t1", "data": "x"}})
        self.assertEqual(peer.fails("session/prompt", {"sessionId": sid, "prompt": peer.blocks({"terminal_output": {"key": "other"}})})["code"], -32602)


class CapabilityDirectives(AgentCase):
    """`read_images`, `read_files`, slash prompts and the `full` variant's thought-level option (docs/ACP.md section 14, 3 November 2026)."""

    @staticmethod
    def png_with_text(word, keyword="phoneagent-fake-word"):
        raw = base64.b64decode(fake_acp_agent.TINY_PNG)
        body = keyword.encode() + b"\0" + word.encode()
        chunk = struct.pack(">I", len(body)) + b"tEXt" + body + struct.pack(">I", zlib.crc32(b"tEXt" + body) & 0xFFFFFFFF)
        return base64.b64encode(raw[:33] + chunk + raw[33:]).decode()  # after IHDR: 8 signature + 4 length + 4 type + 13 data + 4 crc bytes

    def session_in(self, work, variant="default"):
        peer = self.peer(["--variant", variant])
        peer.initialize()
        return peer, peer.new(work)

    def say(self, peer, sid, what, blocks=()):
        text = what if isinstance(what, str) else "@fake " + json.dumps(what)
        stop, updates, _ = peer.prompt(sid, [{"type": "text", "text": text}, *blocks])
        return stop, updates, texts(updates)

    def test_read_images_tells_the_word_of_the_text_chunk_and_admits_a_picture_it_cannot_read(self):
        peer, sid = self.session_in(self.dir)
        image = lambda data: {"type": "image", "mimeType": "image/png", "data": data}
        self.assertEqual(self.say(peer, sid, {"read_images": True}, [image(self.png_with_text("MNRWZ"))])[2], "The word in the image is MNRWZ.")
        self.assertEqual(self.say(peer, sid, {"read_images": True}, [image(fake_acp_agent.TINY_PNG)])[2], "I cannot read this image.")
        self.assertEqual(self.say(peer, sid, {"read_images": True}, [image(self.png_with_text("MNRWZ", "other"))])[2], "I cannot read this image.")
        self.assertEqual(self.say(peer, sid, {"read_images": True})[2], "There is no image in this message.")
        self.assertEqual(self.say(peer, sid, {"read_images": False, "chunks": ["x"]}, [image(self.png_with_text("MNRWZ"))])[2], "x")

    def test_read_files_reads_links_by_name_from_the_working_directory_and_tells_embedded_text(self):
        with open(os.path.join(self.dir, "invoice-1.pdf"), "wb") as handle:
            handle.write(b"%PDF-1.4\n4 0 obj\n<< /Length 50 >>\nstream\nBT /F1 24 Tf 72 720 Td (Invoice total: 4821 \\(net\\) EUR) Tj ET\nendstream\n")
        with open(os.path.join(self.dir, "codeword-7.txt"), "w") as handle:
            handle.write("The code word is saffron.\n")
        peer, sid = self.session_in(self.dir)
        link = lambda name, uri="file:///elsewhere/not-this.txt": {"type": "resource_link", "uri": uri, "name": name, "mimeType": "text/plain"}
        embedded = lambda uri, **inner: {"type": "resource", "resource": dict({"uri": uri, "mimeType": "text/plain"}, **inner)}
        said = self.say(peer, sid, {"read_files": True}, [link(os.path.join(self.dir, "invoice-1.pdf")), link("codeword-7.txt"), link("missing.txt"),
                                                          link("../outside.txt"), embedded("file:///w/e.txt", text="The code word is walrus."),
                                                          embedded("file:///w/b.bin", blob="AAAA")])[2]
        self.assertIn("invoice-1.pdf says: Invoice total: 4821 (net) EUR", said)
        self.assertIn("codeword-7.txt says: The code word is saffron.", said)
        self.assertIn("cannot read missing.txt", said)
        self.assertIn("cannot read outside.txt", said)
        self.assertIn("the embedded file:///w/e.txt says: The code word is walrus.", said)
        self.assertIn("cannot read the embedded resource file:///w/b.bin", said)
        self.assertNotIn("not-this", said, "the uri is never what is read")

    def test_write_makes_text_and_copied_binary_files_with_utf8_names(self):
        source = os.path.join(self.dir, "source.png")
        with open(source, "wb") as handle:
            handle.write(base64.b64decode(fake_acp_agent.TINY_PNG))
        work = os.path.join(self.dir, "work")
        os.mkdir(work)
        peer, sid = self.session_in(work)
        self.say(peer, sid, {"write": {"a.txt": "text", "notes/\u62a5\u544a \u00e9.txt": "utf8", "chart.png": {"copy": source}}, "chunks": ["ok"]})
        with open(os.path.join(work, "chart.png"), "rb") as handle:
            self.assertEqual(handle.read(), base64.b64decode(fake_acp_agent.TINY_PNG))
        with open(os.path.join(work, "a.txt"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "text")
        with open(os.path.join(work, "notes", "\u62a5\u544a \u00e9.txt"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "utf8")

    def test_slash_prompts_answer_like_a_harness_and_other_names_are_echoed(self):
        peer, sid = self.session_in(self.dir)
        for name, word in (("context", "tokens"), ("cost", "cost"), ("usage", "limit"), ("status", "model"), ("help", "commands")):
            stop, updates, said = self.say(peer, sid, "/" + name)
            self.assertEqual(stop, "end_turn")
            self.assertIn(word, said.lower(), name)
        stop, updates, said = self.say(peer, sid, "/compact")
        self.assertEqual((stop, kinds(updates)[0], kinds(updates)[-2:]), ("end_turn", "compaction_update", ["compaction_update", "agent_message_chunk"]))
        self.assertEqual([u["status"] for u in updates if u["sessionUpdate"] == "compaction_update"], ["in_progress", "completed"])
        self.assertIn("compacted", said)
        self.assertEqual(self.say(peer, sid, "/nonsense")[2], "echo: /nonsense")
        self.assertEqual(self.say(peer, sid, "not a command")[2], "echo: not a command")

    def test_a_compaction_keeps_what_the_session_remembers(self):
        peer, sid = self.session_in(self.dir)
        self.say(peer, sid, {"remember": "saffron", "chunks": ["OK"]})
        self.say(peer, sid, "/compact")
        self.assertEqual(self.say(peer, sid, {"recall": True})[2], "saffron")

    def test_only_the_full_variant_has_a_thought_level_option(self):
        for variant, ids in (("default", ["model", "verbose"]), ("full", ["model", "verbose", "effort"])):
            with self.subTest(variant=variant):
                peer = self.peer(["--variant", variant])
                peer.initialize()
                options = peer.ok("session/new", {"cwd": self.dir, "mcpServers": []})["configOptions"]
                self.assertEqual([o["id"] for o in options], ids)
        effort = options[2]
        self.assertEqual((effort["category"], effort["type"], effort["currentValue"], [o["value"] for o in effort["options"]]),
                         ("thought_level", "select", "medium", ["low", "medium", "high"]))
        sid = peer.ok("session/new", {"cwd": self.dir, "mcpServers": []})["sessionId"]
        changed = peer.ok("session/set_config_option", {"sessionId": sid, "configId": "effort", "value": "high"})["configOptions"]
        self.assertEqual({o["id"]: o["currentValue"] for o in changed}["effort"], "high")
        self.assertEqual(peer.fails("session/set_config_option", {"sessionId": sid, "configId": "effort", "value": "extreme"})["code"], -32602)
        default = self.peer()
        default.initialize()
        other = default.new()
        self.assertEqual(default.fails("session/set_config_option", {"sessionId": other, "configId": "effort", "value": "high"})["code"], -32602)


class StalledRevival(AgentCase):
    """Variant `hangrevive` (docs/ACP.md 9.3): load and resume are not answered; session/new still is."""

    def stalled(self, variant):
        peer = self.peer(["--variant", variant], store=self.dir)
        sid = peer.ready()
        peer.prompt(sid, {"remember": "saffron", "chunks": ["noted"]})
        peer.ok("session/close", {"sessionId": sid})
        return peer, sid

    def test_hangrevive_never_answers_but_session_new_does(self):
        peer, sid = self.stalled("hangrevive")
        call = peer.start("session/resume", {"sessionId": sid, "cwd": "/tmp", "mcpServers": []})
        other = peer.start("session/load", {"sessionId": sid, "cwd": "/tmp", "mcpServers": []})
        peer.notify("session/cancel", {"sessionId": sid})  # a cancel does not help in this variant
        self.assertTrue(peer.new())  # the read loop is free
        time.sleep(0.4)
        self.assertFalse([f for f in peer.log if f.get("id") in (call, other)], "a stalled revival call was answered")



def processes_running(tag):
    """Pids of live processes whose command line is `sleep <tag>` (a zombie has an empty command line and does not count)."""
    wanted = b"sleep\0" + str(tag).encode() + b"\0"
    found = []
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                with open("/proc/%s/cmdline" % name, "rb") as handle:
                    if handle.read().startswith(wanted):
                        found.append(int(name))
            except OSError:
                pass
    return found


def wait_until(condition, what, timeout=8.0):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting for " + what)
        time.sleep(0.05)


class ChildContainment(AgentCase):
    """The agent's own exit (stdin closed, SIGTERM) ends every process its `spawn` directive started, including one in a process
    group of its own; a cancel and the end of a `spawn_survives` turn leave a survivor alone, and a `spawn_escapes` process
    outlives the agent (the suite's cancel task needs that)."""

    def setUp(self):
        AgentCase.setUp(self)
        # Sleep lengths no other test process uses (shards run at the same time), so a command line names this test's process alone.
        base = 700000 + 10 * random.randrange(10000)
        self.PLAIN, self.SCRIPTED, self.ESCAPED, self.OUTLIVES = base + 1, base + 2, base + 3, base + 4
        self.addCleanup(self.kill_leftovers)

    def kill_leftovers(self):
        for tag in (self.PLAIN, self.SCRIPTED, self.ESCAPED, self.OUTLIVES):
            for pid in processes_running(tag):
                try:
                    os.kill(pid, 9)
                except OSError:
                    pass

    def started(self, directive):
        peer = self.peer()
        peer.initialize()
        sid = peer.new(self.dir)
        return peer, sid, peer.start_prompt(sid, directive)

    def scripted_directive(self):
        """`sh wait.sh` in a group of its own, with a second process (`sleep 302`) in that group."""
        with open(os.path.join(self.dir, "wait.sh"), "w", encoding="utf-8") as handle:
            handle.write("sleep %d &\nwait\n" % self.SCRIPTED)
        return {"spawn": self.SCRIPTED, "script": "wait.sh"}

    def test_stdin_closing_ends_a_plain_spawned_process(self):
        peer, sid, _ = self.started({"spawn": self.PLAIN})
        wait_until(lambda: processes_running(self.PLAIN), "the spawned sleep")
        peer.proc.stdin.close()
        peer.proc.wait(10)
        wait_until(lambda: not processes_running(self.PLAIN), "the sleep to be gone after the agent exited")

    def test_stdin_closing_ends_a_process_group_of_its_own(self):
        peer, sid, _ = self.started(self.scripted_directive())
        wait_until(lambda: processes_running(self.SCRIPTED), "the script's sleep")
        peer.proc.stdin.close()
        peer.proc.wait(10)
        wait_until(lambda: not processes_running(self.SCRIPTED), "the group of the script to be gone after the agent exited")

    def test_sigterm_ends_both_kinds_and_the_agent_exits(self):
        peer, sid, _ = self.started(dict(self.scripted_directive(), spawn_survives=True))
        other = peer.new(self.dir)
        peer.start_prompt(other, {"spawn": self.PLAIN})
        wait_until(lambda: processes_running(self.SCRIPTED) and processes_running(self.PLAIN), "both spawned processes")
        peer.proc.send_signal(15)
        peer.proc.wait(10)
        wait_until(lambda: not processes_running(self.SCRIPTED) and not processes_running(self.PLAIN), "both gone after SIGTERM")

    def test_a_cancel_leaves_a_surviving_process_and_the_exit_ends_it(self):
        peer, sid, request_id = self.started({"spawn": self.PLAIN, "spawn_survives": True})
        wait_until(lambda: processes_running(self.PLAIN), "the spawned sleep")
        peer.notify("session/cancel", {"sessionId": sid})
        self.assertEqual(peer.response(request_id)["result"]["stopReason"], "cancelled")
        time.sleep(0.3)
        self.assertTrue(processes_running(self.PLAIN), "a spawn_survives process outlives the cancel")
        peer.proc.stdin.close()
        peer.proc.wait(10)
        wait_until(lambda: not processes_running(self.PLAIN), "the survivor to be gone after the agent exited")

    def test_a_cancel_still_ends_a_process_that_does_not_survive(self):
        peer, sid, request_id = self.started({"spawn": self.PLAIN})
        wait_until(lambda: processes_running(self.PLAIN), "the spawned sleep")
        peer.notify("session/cancel", {"sessionId": sid})
        self.assertEqual(peer.response(request_id)["result"]["stopReason"], "cancelled")
        wait_until(lambda: not processes_running(self.PLAIN), "the cancelled sleep to be gone")

    def test_a_spawn_escapes_process_outlives_the_agent(self):
        peer, sid, _ = self.started({"spawn": self.ESCAPED, "spawn_escapes": True})
        wait_until(lambda: processes_running(self.ESCAPED), "the escaped sleep")
        peer.proc.stdin.close()
        peer.proc.wait(10)
        time.sleep(1.5)  # longer than the agent's SIGTERM-to-SIGKILL grace
        self.assertTrue(processes_running(self.ESCAPED), "the escaped process is in no tree of the agent and stays")

    def test_a_spawn_outlives_agent_process_stays_when_stdin_closes(self):
        peer, sid, _ = self.started({"spawn": self.OUTLIVES, "spawn_outlives_agent": True})
        wait_until(lambda: processes_running(self.OUTLIVES), "the spawned sleep")
        peer.proc.stdin.close()
        peer.proc.wait(10)
        time.sleep(1.5)  # longer than the agent's SIGTERM-to-SIGKILL grace
        self.assertTrue(processes_running(self.OUTLIVES), "the host-crash stand-in leaves the command running")


if __name__ == "__main__":
    unittest.main()
