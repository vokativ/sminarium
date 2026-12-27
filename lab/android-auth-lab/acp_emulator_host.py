"""A workstation host for the ACP client screens on an emulator (docs/ACP.md section 15.2, docs/TESTING.md): the app's own broker with the fake
ACP agent (tests/AcpServe.java, test mode) behind the real PhoneListener (tests/PhoneListenerServe.java), pairable from the phone role of the
lab APK. Nothing here is shipped and nothing downloaded runs: the Java is the repo's, the agent is lab/client/tests/fake_acp_agent.py.

    host = Host(state_dir)                 # compiles, starts AcpServe and the listener
    uri = host.offer()                     # a pairing offer (a secret for five minutes: type it into the phone, never log it)
    host.listener_stop() / host.listener_start()    # an outage of the device, same address and key
    host.close()

    Host(state_dir, agentd=FakeAgentd(...)) puts a made-up Linux-mode agentd behind /vm/v1 and enrols the phone side with it (the token file is
    written for the listener): the gateway then offers both backends. FakeAgentd answers the harness list and POST /v1/acp/signins/check from a
    table, so the Linux-mode screens (the "i", the Check buttons) can be seen on an emulator with no VM and no model.

The listener tells the phone the addresses given as `addresses` (the emulator reaches the workstation at 10.0.2.2; a real device on USB at its own
127.0.0.1, after host.reverse(serial, *ports) made `adb reverse` of the listener's, the pairing and the short code's ports, which close() removes) and listens on every
interface of the workstation, on a port kept in state_dir so a restarted listener is found where the phone remembers it.
"""
import http.server
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "tests"))
sys.path.insert(0, str(HERE.parent / "client" / "tests"))
import acp_testlib as lib  # noqa: E402
import acp_e2e_support as support  # noqa: E402


def free_port():
    with socket.socket() as probe:
        probe.bind(("0.0.0.0", 0))
        return probe.getsockname()[1]


class FakeAgentd:
    """The few routes of agentd's ACP broker that New task reads, on 127.0.0.1. `results` maps an agent to what its check says (signed_in,
    signed_out or unknown); `delay` is how long a check takes (the real ones take about a second)."""
    NAMES = ("codex", "claude", "agy", "pi", "omp", "vibe")
    TOKEN = "fake-agentd-token-0123456789abcdef"

    def __init__(self, results=None, delay=1.5):
        self.results = dict(results or {})
        self.delay = delay
        self.checked = {}  # agent -> (state, wall time)
        self.calls = []
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def authorized(self):
                if self.headers.get("Authorization") == "Bearer " + owner.TOKEN:
                    return True
                self.send(401, {"error": "unauthorized"})
                return False

            def do_GET(self):
                if not self.authorized():
                    return
                path = self.path.partition("?")[0]
                owner.calls.append(("GET", path))
                if path == "/v1/acp/harnesses":
                    entries = []
                    for name in owner.NAMES:
                        state, at = owner.checked.get(name, (None, None))
                        entries.append({"name": name, "available": True, "adapter": {"name": name, "version": "1"}, "recommended_config": {},
                                        "signed_in": {"signed_in": True, "signed_out": False}.get(state),
                                        "signed_in_checked_at": at, "signed_in_checked_ago": None if at is None else int(time.time() - at)})
                    return self.send(200, {"backend": "vm", "limits": {}, "harnesses": entries})
                if path == "/v1/acp/sessions":
                    return self.send(200, {"sessions": []})
                if path == "/v1/acp/importable":
                    return self.send(200, {"count": 0, "more": False, "harnesses": {}, "scanned_at": None})
                if path == "/v1/health":
                    return self.send(200, {"ok": True})
                self.send(404, {"error": "not found", "code": "not_found"})

            def do_POST(self):
                if not self.authorized():
                    return
                path = self.path.partition("?")[0]
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                owner.calls.append(("POST", path, body.get("harness")))
                if path == "/v1/acp/signins/check" and body.get("harness") in owner.NAMES:
                    time.sleep(owner.delay)
                    state = owner.results.get(body["harness"], "unknown")
                    now = time.time()
                    if state != "unknown":
                        owner.checked[body["harness"]] = (state, now)
                    return self.send(200, {"harness": body["harness"], "state": state, "checked_at": now, "how": "a made-up check"})
                self.send(404, {"error": "not found", "code": "not_found"})

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Host:
    def __init__(self, state_dir, addresses=("10.0.2.2",), agent_args=(), serve_args=None, agentd=None):
        self.state = pathlib.Path(state_dir)
        self.state.mkdir(parents=True, exist_ok=True)
        self.addresses = list(addresses)
        self.classes = support.classes()
        self.server = lib.Server(self.classes, args=serve_args, env=None)
        if agent_args:
            raise ValueError("pass agent arguments through serve_args")
        (self.state / "job-token").write_text(lib.TOKEN)
        port_file = self.state / "listener-port"
        self.port = int(port_file.read_text()) if port_file.exists() else free_port()
        port_file.write_text(str(self.port))
        self.agentd = agentd
        if agentd is not None:
            (self.state / "agentd-token").write_text(agentd.TOKEN)  # the listener reads it on each request: this phone side is enrolled
        self.reversed = []  # (serial, port) of every `adb reverse` made by reverse(): removed again by close()
        self.cleanup_failures = []  # what close() could not undo
        self.listener = None
        self.info = None
        self.listener_start()

    def reverse(self, serial, *ports):
        """A real device on USB reaches this workstation only through `adb reverse`: its 127.0.0.1:<port> then arrives at the same port here.
        `--no-rebind`: a device-side port another workflow already forwards fails here and stays as it was. Only a mapping this call made is recorded;
        close() removes exactly those."""
        for port in ports:
            done = subprocess.run(["adb", "-s", serial, "reverse", "--no-rebind", f"tcp:{port}", f"tcp:{port}"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
            if done.returncode != 0:
                raise RuntimeError(f"adb reverse tcp:{port} failed on {serial} (a mapping that exists is left alone): {(done.stdout + done.stderr).strip()[:200]}")
            self.reversed.append((serial, port))

    def listener_start(self):
        command = [str(lib.BIN / "java"), "-cp", str(self.classes), f"{lib.PACKAGE}.PhoneListenerServe", "--job-port", str(self.server.port),
                   "--token-file", str(self.state / "job-token"), "--state-dir", str(self.state / "device"), "--port", str(self.port)]
        if self.agentd is not None:
            command += ["--agentd-port", str(self.agentd.port), "--agentd-token-file", str(self.state / "agentd-token")]
        for address in self.addresses:
            command += ["--address", address]
        self.listener = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.info = json.loads(self.listener.stdout.readline())
        return self.info

    def listener_stop(self):
        if self.listener and self.listener.poll() is None:
            self.listener.kill()
            self.listener.wait()

    def _ask(self, line):
        self.listener.stdin.write(line + "\n")
        self.listener.stdin.flush()
        return json.loads(self.listener.stdout.readline())

    def offer(self):
        """A pairing offer: pba://pair/1?... (valid once, five minutes). Also the pairing port, which a tunnel must carry."""
        answer = self._ask("offer")
        self.pairing_port = answer["pairing_port"]
        return answer["offer"]

    def short_offer(self):
        """A new offer's short code as shown (`482 913`, a secret for five minutes) and the port the code is typed against."""
        answer = self._ask("offer")
        self.pairing_port = answer["pairing_port"]
        return answer["short_code"], answer["code_port"]

    def phones(self):
        return self._ask("phones")["phones"]

    def close(self):
        """Removes every mapping this host made, tries all of them, and always stops the host's processes; the failures are kept in `cleanup_failures` (a list of
        sentences) and the first one is raised after everything has been stopped, so a scenario cannot report PASS over a tunnel left behind."""
        self.cleanup_failures = []
        try:
            for serial, port in self.reversed:
                try:
                    done = subprocess.run(["adb", "-s", serial, "reverse", "--remove", f"tcp:{port}"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
                    if done.returncode != 0:
                        self.cleanup_failures.append(f"adb reverse --remove tcp:{port} on {serial} failed: {(done.stdout + done.stderr).strip()[:200]}")
                except (subprocess.SubprocessError, OSError) as error:
                    self.cleanup_failures.append(f"adb reverse --remove tcp:{port} on {serial}: {type(error).__name__}")
            self.reversed = []
        finally:
            try:
                self.listener_stop()
            finally:
                try:
                    self.server.close()
                finally:
                    if self.agentd is not None:
                        self.agentd.close()
        if self.cleanup_failures:
            raise RuntimeError("; ".join(self.cleanup_failures))
