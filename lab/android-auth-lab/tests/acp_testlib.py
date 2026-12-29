"""Shared plumbing of the app broker's tests (test_acp_broker.py): finding the JDK 17 and android-36 android.jar, compiling the
broker the way the app does (Java 8 source against android.jar) and the test classes with JDK 17, starting AcpServe with the fake
ACP agent, and a small HTTP client for /v1/acp that does not depend on lab/client/acpclient.py (so the broker is tested on its own).
"""
import atexit
import fcntl
import hashlib
import http.client
import json
import os
import pathlib
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
REPO = LAB.parent.parent
FAKE_AGENT = REPO / "lab/client/tests/fake_acp_agent.py"
RULES_FILE = REPO / "lab/shared/acp_redaction_rules.json"  # the credential key names both brokers load (tests/AcpRulesFile.java reads it from ACP_REDACTION_RULES)
PACKAGE = "com.vokativ.phoneagent.authlab"
TOKEN = "t" * 64
BROKER_SOURCES = ("AcpBroker", "AcpLimits", "AcpTable", "AcpImportable", "AcpUploads", "AcpUri", "AcpWorkFiles", "AcpSession", "AcpNative", "AcpAsks", "AcpLifecycle", "AcpLog", "AcpTranscript", "AcpFrames", "AcpOutputImages", "AcpJson", "AcpValues", "AcpElicit", "AcpAdapters", "JobServer", "HarnessModules", "Json", "Wire",
                  "LoginFlows", "LoginLinkChannel", "AgyLogin", "PasteShape", "Redactor", "WakeOwner", "AcpPreview", "AcpPreviewFiles", "AcpBrowserLive", "BrowserRules", "BrowserHold")


def java_bin():
    for home in (os.environ.get("JAVA_HOME"), pathlib.Path.home() / ".local/share/mise/installs/java/temurin-17"):
        if home and (pathlib.Path(home) / "bin/javac").is_file():
            return pathlib.Path(home) / "bin"
    javac = shutil.which("javac")
    return pathlib.Path(javac).parent if javac else None


def android_jar():
    for sdk in (os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"), pathlib.Path.home() / "Android/Sdk"):
        if sdk and (pathlib.Path(sdk) / "platforms/android-36/android.jar").is_file():
            return pathlib.Path(sdk) / "platforms/android-36/android.jar"
    return None


BIN = java_bin()
JAR = android_jar()


JAVAC_FLAGS = ("broker: -encoding UTF-8 -source 8 -target 8 -Xlint:-options -nowarn -bootclasspath android-36", "tests: -encoding UTF-8 --release 17")
# Where the compiled classes are shared between test processes. Fixed when this module is imported: test_acp_suite points tempfile at a private
# directory of its own while its tests run, and a cache in there would be per process.
CACHE_ROOT = pathlib.Path(tempfile.gettempdir())


def classes_cache_key(tests):
    """sha256 over everything the classes depend on: the broker and test sources (name and bytes), the flags, javac's path, android.jar's path and size."""
    digest = hashlib.sha256()
    digest.update(repr((JAVAC_FLAGS, str(BIN / "javac"), str(JAR), JAR.stat().st_size)).encode())
    for path in [*(LAB / f"src/{name}.java" for name in BROKER_SOURCES), *(HERE / f"{name}.java" for name in tests)]:
        digest.update(b"\0" + str(path.relative_to(LAB)).encode() + b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()


def compile_into(build, tests):
    subprocess.run([BIN / "javac", "-encoding", "UTF-8", "-source", "8", "-target", "8", "-Xlint:-options", "-nowarn", "-bootclasspath", JAR,
                    "-d", build, *[LAB / f"src/{name}.java" for name in BROKER_SOURCES]], check=True)
    subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "17", "-cp", build, "-d", build, *[HERE / f"{name}.java" for name in tests]], check=True)


def compile_classes(extra_tests=()):
    """The broker with the app's javac flags (Java 8 source, android-36 bootclasspath: it cannot use anything the app lacks), then the
    test classes (JDK 17). Returns a classes directory that is the caller's own (it may delete it or compile more into it).

    The compile happens once per source state on the machine: the result is kept in CACHE_ROOT/acp-classes-cache-<first 16 hex of the key>,
    built in a temporary directory beside it and renamed into place (atomic: a cache directory that exists is complete), under an flock on
    acp-classes-cache-<key>.lock so that processes starting together wait for the first one's compile instead of each running javac. Every
    caller gets a copy of the cached classes: the callers delete their directory (tearDownModule) or add classes to it (acp_e2e_support)."""
    tests = ["StubJobRunner", "StubLogins", "StubAcpLauncher", "AcpRulesFile", "AcpServe", *extra_tests]
    name = "acp-classes-cache-" + classes_cache_key(tests)[:16]
    cached = CACHE_ROOT / name
    if not cached.is_dir():
        with open(CACHE_ROOT / (name + ".lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # released when the file closes
            if not cached.is_dir():  # another process may have built it while this one waited
                build = pathlib.Path(tempfile.mkdtemp(prefix="acp-classes-build-", dir=CACHE_ROOT))
                try:
                    compile_into(build, tests)
                    os.rename(build, cached)
                except BaseException:
                    shutil.rmtree(build, ignore_errors=True)
                    raise
    private = pathlib.Path(tempfile.mkdtemp(prefix="acp-classes-"))
    atexit.register(shutil.rmtree, private, True)  # gone at exit even when the caller's tearDownModule never runs (a failed setUpModule)
    shutil.copytree(cached, private, dirs_exist_ok=True)
    return private


class ApiError(Exception):
    def __init__(self, status, body):
        Exception.__init__(self, f"{status} {body}")
        self.status, self.body = status, body


class Server:
    """One AcpServe process. restart() kills it and starts it again on the same root and port (the sessions stay).

    AcpServe runs in its own session with a stdin pipe this object keeps open and passes --exit-on-stdin-eof: if the test process dies without
    close(), the pipe closes and the JVM exits (the fake agents exit when the JVM's pipes close). kill() ends the JVM only, so what a crash
    leaves behind (a command the fake agent started) stays, as the restart tests expect; close() also kills the JVM's whole process group."""

    DEFAULT = ("--idle-park", "600", "--pending-ttl", "600", "--cancel-grace", "2", "--stall", "600", "--term-grace", "1",
               "--max-sessions", "60", "--log-bytes", str(8 << 20), "--max-pending", "64")

    def __init__(self, classes, args=None, env=None, token=TOKEN, fsize_limit=None):
        self.classes = classes
        self.args = list(self.DEFAULT if args is None else args)
        self.env = env
        self.token = token
        self.fsize_limit = fsize_limit  # bytes: the JVM's soft RLIMIT_FSIZE, so its write of a bigger file fails with EFBIG (the JVM ignores SIGXFSZ) while deletes work; the fake agent lifts it again
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="acpserve-"))
        (self.dir / "token").write_text(token)
        self.port = 0
        self.process = None
        self.start()

    def start(self):
        env = dict(os.environ)
        env.setdefault("ACP_REDACTION_RULES", str(RULES_FILE))
        env.update(self.env or {})
        limit, agent = self.fsize_limit, f"python3 {FAKE_AGENT}"
        if limit:  # the soft limit only: the fake agent (which keeps its sessions in a file as big as a picture) starts through a script that lifts it
            wrapper = self.dir / "agent.sh"
            wrapper.write_text(f'#!/bin/sh\nulimit -f unlimited\nexec python3 "{FAKE_AGENT}" "$@"\n')
            wrapper.chmod(0o700)
            agent = str(wrapper)
        resource = __import__("resource")
        self.process = subprocess.Popen(
            [str(BIN / "java"), "-cp", str(self.classes), f"{PACKAGE}.AcpServe", str(self.dir), "--agent", agent,
             "--port", str(self.port), "--exit-on-stdin-eof", *self.args],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, start_new_session=True,
            preexec_fn=(lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (limit, resource.RLIM_INFINITY))) if limit else None)
        line = self.process.stdout.readline()
        if not line.startswith("listening on "):
            rest = self.process.stdout.read()
            self.kill()
            raise RuntimeError(f"AcpServe did not start: {line!r}{rest}")
        self.port = int(line.split()[-1])
        self.log = []
        self.drain = threading.Thread(target=self._drain, daemon=True)
        self.drain.start()

    def _drain(self):
        try:
            for line in self.process.stdout:
                self.log.append(line)
        except ValueError:
            pass

    def kill(self):
        if self.process and self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        for stream in (self.process.stdin, self.process.stdout) if self.process else ():
            if stream:
                try:
                    stream.close()
                except OSError:
                    pass

    def _kill_group(self):
        """SIGKILL to every process left in the JVM's session (it is the group leader: its pid is the group id), then to any process whose directory is under this root."""
        if self.process:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        root = str(self.dir)
        for entry in pathlib.Path("/proc").iterdir():
            if not entry.name.isdigit() or int(entry.name) == os.getpid():
                continue
            try:
                cwd = os.readlink(entry / "cwd")
            except OSError:
                continue
            if cwd == root or cwd.startswith(root + "/"):
                try:
                    os.kill(int(entry.name), signal.SIGKILL)
                except OSError:
                    pass

    def restart(self):
        self.kill()
        self.start()

    def close(self):
        self.kill()
        self._kill_group()
        subprocess.run(["chmod", "-R", "u+rwX", str(self.dir)], check=False)
        shutil.rmtree(self.dir, ignore_errors=True)

    # --- HTTP --------------------------------------------------------------------------------------------------------

    def request(self, method, path, body=None, headers=None, raw=None, token="default", timeout=60):
        """(status, parsed JSON or bytes, response headers). body: an object (sent as JSON) or raw bytes."""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            send = {"Authorization": "Bearer " + (self.token if token == "default" else token)} if token is not None else {}
            send.update(headers or {})
            data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
            connection.request(method, path, body=data, headers=send)
            response = connection.getresponse()
            payload = response.read()
            kind = response.getheader("Content-Type") or ""
            parsed = json.loads(payload) if kind.startswith("application/json") and payload else payload
            return response.status, parsed, dict(response.getheaders())
        finally:
            connection.close()

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)[:2]

    def post(self, path, body=None, **kwargs):
        return self.request("POST", path, body=body, **kwargs)[:2]

    def ok(self, status_body, want=(200,)):
        status, body = status_body
        if status not in want:
            raise ApiError(status, body)
        return body


def cid(name="phone"):
    """A client id of the contract's shape (16-64 of A-Za-z0-9_-), stable per name."""
    return (name + "-" + "0" * 16)[:24].replace(" ", "_")


def wait_for(condition, timeout=15.0, interval=0.05, what="condition"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = condition()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"timed out waiting for {what} (last: {last!r})")


class Handle:
    """One session on a server, with helpers for the phone's side of it."""

    def __init__(self, server, session_id, client=None):
        self.server, self.id = server, session_id
        self.client = client or cid("phone")
        self.base = f"/v1/acp/sessions/{session_id}"
        self.counter = 0

    # reads
    def snapshot(self):
        return self.server.ok(self.server.get(self.base))

    def state(self):
        return self.snapshot()["state"]

    def events(self, after=0, wait=0, limit=None):
        query = f"?after={after}&wait={wait}" + (f"&limit={limit}" if limit else "")
        return self.server.ok(self.server.get(self.base + "/events" + query, timeout=60))

    def all_events(self):
        body = self.events(0)
        assert not body["gap"], body
        events, head = list(body["events"]), body["head"]
        while events and events[-1]["seq"] < head:
            more = self.events(events[-1]["seq"])
            events += more["events"]
        return events

    def transcript(self, before=None, limit=None):
        query = "?" + "&".join(part for part in (f"before={before}" if before else "", f"limit={limit}" if limit else "") if part)
        return self.server.ok(self.server.get(self.base + "/transcript" + (query if len(query) > 1 else "")))

    def host_types(self):
        return [e["event"]["type"] for e in self.all_events() if e["kind"] == "host"]

    def wait_state(self, *states, timeout=15):
        return wait_for(lambda: (lambda s: s if s["state"] in states else None)(self.snapshot()), timeout, what=f"{self.id} state in {states}")

    def wait_event(self, predicate, after=0, timeout=15, what="an event"):
        seen = {"after": after}

        def look():
            body = self.events(seen["after"])
            if body["gap"]:  # the events asked for were trimmed: continue from the transcript, as the contract tells a client
                transcript = self.transcript(limit=1000)
                seen["after"] = transcript["head"]
                for event in transcript["events"]:
                    if event["seq"] > after and predicate(event):
                        return event
                return None
            for event in body["events"]:
                seen["after"] = event["seq"]
                if predicate(event):
                    return event
            return None
        return wait_for(look, timeout, what=what)

    def wait_host(self, kind, after=0, timeout=15):
        return self.wait_event(lambda e: e["kind"] == "host" and e["event"]["type"] == kind, after, timeout, what=f"host {kind}")

    # writes
    def attach(self, client=None, name="Test phone"):
        return self.server.post(self.base + "/attach", {"client": client or self.client, "name": name})

    def rpc(self, frame, client=None):
        return self.server.post(self.base + f"/rpc?client={client or self.client}", frame)

    def prompt(self, text, rpc_id=None, client=None, blocks=None):
        self.counter += 1
        frame = {"jsonrpc": "2.0", "id": rpc_id or f"p{self.counter}", "method": "session/prompt",
                 "params": {"sessionId": self.id, "prompt": blocks or [{"type": "text", "text": text}]}}
        return self.rpc(frame, client)

    def say(self, text, **kwargs):
        """Prompt (must be accepted), return the seq of its client event."""
        status, body = self.prompt(text, **kwargs)
        assert status == 202, (status, body)
        return body["seq"]

    def fake(self, directive, **kwargs):
        return self.say("@fake " + json.dumps(directive), **kwargs)

    def cancel(self, client=None):
        return self.rpc({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": self.id}}, client)

    def answer(self, request_id, option=None, result=None, client=None):
        result = result or {"outcome": {"outcome": "selected", "optionId": option}}
        return self.rpc({"jsonrpc": "2.0", "id": request_id, "result": result}, client)

    def close(self, client=None):
        return self.server.post(self.base + f"/close?client={client or self.client}", {})

    def delete(self, client=None):
        return self.server.post(self.base + f"/delete?client={client or self.client}", {})

    def end_turn(self, text="hi", timeout=15):
        """Run an ordinary turn to its end; returns the events from the prompt on."""
        seq = self.say(text)
        self.wait_event(lambda e: e["kind"] == "host" and e["event"]["type"] == "turn_ended", seq, timeout)
        return [e for e in self.all_events() if e["seq"] >= seq]


def new_session(server, harness="test-acp", wait="idle", **body):
    status, created = server.post("/v1/acp/sessions", dict(body, harness=harness))
    assert status == 201, (status, created)
    handle = Handle(server, created["id"])
    if wait:
        handle.wait_state(wait if isinstance(wait, str) else wait[0], *(wait if not isinstance(wait, str) else ()))
    return handle


def texts(events):
    """The message text of agent_message_chunk updates, in order."""
    out = []
    for e in events:
        if e["kind"] == "update":
            update = e["msg"]["params"]["update"]
            if update.get("sessionUpdate") == "agent_message_chunk":
                out.append(update["content"].get("text"))
    return out


def uid():
    return uuid.uuid4().hex
