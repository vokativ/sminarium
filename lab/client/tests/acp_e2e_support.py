"""Support for test_acp_end_to_end.py: the whole chain of docs/ACP.md section 2, built on the workstation and torn down again.

    client (acpclient / acp_conformance)  --HTTP-->  phonelink.py bridge (a subprocess)  --TLS 1.3, pinned-->  PhoneListener
        (the real Java class, run by tests/PhoneListenerServe.java)  --HTTP-->  [HeadProxy]  --HTTP-->  the real backend

The backend is the app's broker (AcpServe: JobServer + AcpBroker + the fake agent) or agentd's Python broker (workstation_agentd.py,
the fake agent in a systemd user scope). HeadProxy is a transparent TCP relay that only records what the backend is sent (the
request heads) and how many connections were open at once; it is the "stub head record" that tells what reached the backend.

Every process, port and temporary directory a chain makes is registered, and `Chain.close()` followed by `Chain.leaks()` says what
is left (nothing, when all is well).
"""
import atexit
import json
import os
import pathlib
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import hashlib

HERE = pathlib.Path(__file__).resolve().parent
CLIENT = HERE.parent
LAB = CLIENT.parent / "android-auth-lab"
REPO = CLIENT.parent.parent
for path in (HERE, CLIENT, LAB / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import acp_testlib as lib  # noqa: E402
import phonelink  # noqa: E402
from test_acp_agentd import ENROLL, Server as AgentdServer  # noqa: E402

PACKAGE = lib.PACKAGE
READY = bool(lib.BIN and lib.JAR and subprocess.run(["which", "openssl"], capture_output=True).returncode == 0)
LISTENER_SOURCES = ("Identity", "Tls", "PairingStore", "Spake2", "ShortCode", "PhoneListener", "PhoneLink", "Addresses", "AgentdEnrollment")
LISTENER_TESTS = ("TestIdentity", "PhoneLinkCheck", "PhoneListenerServe")
_classes = None


def classes():
    """The broker as the app compiles it, the listener and the test servers (compiled once per run)."""
    global _classes
    if _classes is None:
        build = lib.compile_classes()
        subprocess.run([str(lib.BIN / "javac"), "-encoding", "UTF-8", "--release", "17", "-Xlint:-options", "-nowarn", "-cp", str(build), "-d", str(build),
                        *[str(LAB / "src" / f"{name}.java") for name in LISTENER_SOURCES], *[str(LAB / "tests" / f"{name}.java") for name in LISTENER_TESTS]], check=True)
        _classes = build
    return _classes


def forget_classes():
    global _classes
    if _classes is not None:
        shutil.rmtree(_classes, ignore_errors=True)
        _classes = None


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def port_open(port):
    with socket.socket() as probe:
        probe.settimeout(2)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def processes_holding(markers):
    """(pid, command) of the live processes whose command line or working directory mentions one of the markers (paths)."""
    found = []
    for entry in pathlib.Path("/proc").iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            command = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            cwd = os.readlink(entry / "cwd")
        except OSError:
            continue
        if any(marker in command or cwd.startswith(marker) for marker in markers):
            try:
                if (entry / "stat").read_text().split(") ", 1)[1].split()[0] == "Z":
                    continue  # a zombie no longer holds anything
            except (OSError, IndexError):
                pass
            found.append((int(entry.name), command[:160]))
    return found


def split_head(text):
    """A request head (as the proxy recorded it) -> (request line, {header name: [values]})."""
    lines = text.split("\r\n")
    headers = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        headers.setdefault(name.strip(), []).append(value.strip())
    return lines[0], headers


class HeadProxy:
    """A transparent TCP relay in front of a backend that records every request head and the connections open at once. A connection
    the client closes closes the backend's side too (as the listener's own relay does when a phone has gone)."""

    def __init__(self, target_port):
        self.target = target_port
        self.lock = threading.Lock()
        self.records = []  # {"head": text, "start": monotonic, "end": monotonic or None, "connection": n}
        self.live = self.max_live = self.total = 0
        self.sockets = set()
        self.closed = False
        self.server = socket.socket()
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(128)
        self.port = self.server.getsockname()[1]
        self.thread = threading.Thread(target=self._accept, daemon=True)
        self.thread.start()

    def _accept(self):
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            with self.lock:
                self.total += 1
                number = self.total
            threading.Thread(target=self._serve, args=(client, number), daemon=True).start()

    def _serve(self, client, number):
        try:
            up = socket.create_connection(("127.0.0.1", self.target), timeout=30)  # a ceiling: a loaded workstation can be slow to accept
        except OSError:
            client.close()
            return
        up.settimeout(None)
        record = {"head": None, "start": time.monotonic(), "end": None, "connection": number}
        with self.lock:
            self.sockets.update((client, up))
            self.live += 1
            self.max_live = max(self.max_live, self.live)

        def close_both():
            for sock in (client, up):
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        def to_backend():
            buffered = b""
            try:
                while True:
                    data = client.recv(65536)
                    if not data:
                        break
                    if record["head"] is None:
                        buffered += data
                        if b"\r\n\r\n" in buffered:
                            record["head"] = buffered.split(b"\r\n\r\n", 1)[0].decode("latin-1")
                            with self.lock:
                                self.records.append(record)
                    up.sendall(data)
            except OSError:
                pass
            close_both()

        thread = threading.Thread(target=to_backend, daemon=True)
        thread.start()
        try:
            while True:
                data = up.recv(65536)
                if not data:
                    break
                client.sendall(data)
        except OSError:
            pass
        close_both()
        thread.join(10)
        record["end"] = time.monotonic()
        with self.lock:
            self.live -= 1
            self.sockets.discard(client)
            self.sockets.discard(up)
        client.close()
        up.close()

    def heads(self):
        with self.lock:
            return [r["head"] for r in self.records]

    def pause(self):
        """Stops listening, as a backend that is down does: a connect to this port is refused. Connections already open stay."""
        for step in (lambda: self.server.shutdown(socket.SHUT_RDWR), self.server.close):
            try:
                step()
            except OSError:
                pass
        self.thread.join(5)

    def resume(self):
        server = socket.socket()
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", self.port))
        server.listen(128)
        self.server = server
        self.thread = threading.Thread(target=self._accept, daemon=True)
        self.thread.start()

    def count(self):
        with self.lock:
            return len(self.records)

    def since(self, count):
        with self.lock:
            return list(self.records[count:])

    def open_request(self, mark, needle):
        """The record, among those since `mark`, of a request whose head contains `needle` and whose connection is still open (else None).
        It names one connection, which the live counter cannot: that counts connections a finished request is still winding down as well."""
        with self.lock:
            for record in self.records[mark:]:
                if needle in record["head"] and record["end"] is None:
                    return record
        return None

    def close(self):
        self.closed = True
        for step in (lambda: self.server.shutdown(socket.SHUT_RDWR), self.server.close):  # shutdown first: close alone leaves a blocked accept listening
            try:
                step()
            except OSError:
                pass
        with self.lock:
            sockets = list(self.sockets)
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class Subprocess:
    """A child that is killed (SIGKILL) or stopped (SIGTERM) and waited for; its standard error goes to a file."""

    def __init__(self, argv, root, name, **kwargs):
        self.argv, self.name = argv, name
        self.err_path = pathlib.Path(root) / f"{name}.err"
        self.err = open(self.err_path, "ab")
        self.process = subprocess.Popen(argv, stderr=self.err, **kwargs)

    def kill(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=30)
        for stream in (self.process.stdin, self.process.stdout):
            if stream:
                try:
                    stream.close()
                except OSError:
                    pass
        self.err.close()

    def stop(self):
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
        self.process.wait(timeout=30)
        for stream in (self.process.stdin, self.process.stdout):
            if stream:
                try:
                    stream.close()
                except OSError:
                    pass
        self.err.close()

    def stderr_text(self):
        return self.err_path.read_text(errors="replace") if self.err_path.exists() else ""


class Listener:
    """The real PhoneListener (tests/PhoneListenerServe.java), driven by lines on its standard input. restart() kills it and starts
    another process on the same state directory (the same key, the same paired phones) and the same port."""

    def __init__(self, root, args):
        self.root = pathlib.Path(root)
        self.state = self.root / "listener"
        self.args = list(args)
        self.port = 0
        self.info = None
        self.sub = None
        self.lock = threading.Lock()
        self.start()

    def start(self):
        argv = [str(lib.BIN / "java"), "-cp", str(classes()), f"{PACKAGE}.PhoneListenerServe", *self.args, "--state-dir", str(self.state),
                "--port", str(self.port)]
        self.sub = Subprocess(argv, self.root, "listener", stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        line = self.sub.process.stdout.readline()
        if not line.startswith("{"):
            text = self.sub.stderr_text()
            self.sub.kill()
            raise RuntimeError(f"PhoneListenerServe did not start: {line!r} {text[-2000:]}")
        self.info = json.loads(line)
        self.port = self.info["port"]

    def ask(self, line):
        with self.lock:
            self.sub.process.stdin.write(line + "\n")
            self.sub.process.stdin.flush()
            return json.loads(self.sub.process.stdout.readline())

    def kill(self):
        self.sub.kill()

    def restart(self):
        self.kill()
        self.start()

    def close(self):
        try:
            self.sub.process.stdin.close()
            self.sub.process.wait(timeout=20)
        except Exception:
            pass
        self.sub.kill()


class BridgeProcess:
    """`phonelink.py bridge` as a process of its own (the real command), on a fixed port so that a restart is found again."""

    def __init__(self, root, phone_dir):
        self.root, self.phone_dir = root, phone_dir
        self.port = free_port()
        self.sub = None
        self.start()

    def start(self):
        argv = [sys.executable, str(CLIENT / "phonelink.py"), "--dir", str(self.phone_dir), "bridge", "--listen", str(self.port)]
        self.sub = Subprocess(argv, self.root, "bridge", stdout=subprocess.PIPE, text=True)
        line = self.sub.process.stdout.readline()
        if not line.startswith("bridge on "):
            text = self.sub.stderr_text()
            self.sub.kill()
            raise RuntimeError(f"the bridge did not start: {line!r} {text[-2000:]}")

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def kill(self):
        self.sub.kill()

    def restart(self):
        self.kill()
        self.start()

    def close(self):
        self.sub.kill()


class Chain:
    """One whole chain. Subclasses make the backend. `prefix` is "" (the app) or "/vm" (Linux mode)."""
    prefix = ""
    name = "chain"

    def __init__(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix=f"acp-e2e-{self.name}-"))
        self.phone_dir = self.root / "phone"
        self.errors = []
        self.known_tokens = set()  # every bearer token the listener may legitimately have sent to the backend
        self.pieces = []  # closed in reverse order
        self.markers = [str(self.root)]
        self.dirs = [self.root]
        self.ports = []
        self.token_file = self.root / "any-token"
        self.token_file.write_text("a-token-the-backend-must-never-see\n")
        os.chmod(self.token_file, 0o600)
        atexit.register(self.close)  # a backstop for a run that ends without tearDownClass (an interrupt): close() is safe to call twice
        try:
            self.build()
        except BaseException:
            self.close()
            raise

    # -- building -----------------------------------------------------------------------------------------------------

    def build(self):
        raise NotImplementedError

    def pair(self, listener, name="E2E phone"):
        """Pairs the workstation phone with the listener through the real command line (phonelink.py pair)."""
        offer = listener.ask("offer")
        offer_file = self.root / "offer.txt"
        offer_file.write_text(offer["offer"] + "\n")
        os.chmod(offer_file, 0o600)
        done = subprocess.run([sys.executable, str(CLIENT / "phonelink.py"), "--dir", str(self.phone_dir), "pair", "--offer-file", str(offer_file),
                               "--name", name, "--host", "127.0.0.1", "--port", str(listener.port), "--pairing-port", str(offer["pairing_port"])],
                              capture_output=True, text=True, timeout=60)
        offer_file.unlink()
        if done.returncode != 0:
            raise RuntimeError(f"pairing failed: {done.stdout}{done.stderr}")
        self.phone = phonelink.Phone(self.phone_dir)

    def adopt(self, piece, close):
        self.pieces.append((piece, close))
        return piece

    # -- using --------------------------------------------------------------------------------------------------------

    @property
    def url(self):
        return self.bridge.url

    def acp(self, client_id=None):
        """An AcpClient (lab/client/acpclient.py) pointed at the bridge."""
        import acpclient
        return acpclient.AcpClient(self.url, token_file=str(self.token_file), client_id=client_id, prefix=self.prefix)

    def direct(self, method, path, body=None, headers=None, phone=None, pairing=None, read_timeout=None):
        """One request straight to the listener over TLS as `phone` (default: the paired workstation), no bridge: (status, parsed or text)."""
        phone = phone or self.phone
        data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
        send = dict(headers or {})
        if data and "Content-Type" not in send:
            send["Content-Type"] = "application/json"
        status, _, payload = phonelink.request(phone, pairing or self.phone.pairing(), method, path, data, send, read_timeout=read_timeout)
        try:
            return status, json.loads(payload)
        except ValueError:
            return status, payload.decode("utf-8", "replace")

    def stranger(self):
        """A second identity that was never paired: (its Phone, the paired phone's record, to knock at the same device)."""
        directory = pathlib.Path(tempfile.mkdtemp(prefix="acp-e2e-stranger-", dir=self.root))
        phone = phonelink.Phone(directory)
        phone.ensure_identity()
        return phone, dict(self.phone.pairing())

    def wait_ready(self, timeout=60.0):
        """Waits until a request through the whole chain is answered 200."""
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            try:
                status, body = self.through_bridge("GET", f"{self.prefix}/v1/health")
                if status == 200:
                    return
                last = (status, body)
            except OSError as error:
                last = error
            time.sleep(0.3)
        raise AssertionError(f"the chain does not answer: {last!r}")

    def through_bridge(self, method, path, body=None, headers=None, timeout=60):
        import http.client
        connection = http.client.HTTPConnection("127.0.0.1", self.bridge.port, timeout=timeout)
        try:
            data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
            send = dict(headers or {})
            if data:
                send.setdefault("Content-Type", "application/json")
            connection.request(method, path, body=data, headers=send)
            reply = connection.getresponse()
            payload = reply.read()
            try:
                return reply.status, json.loads(payload)
            except ValueError:
                return reply.status, payload
        finally:
            connection.close()

    # -- faults -------------------------------------------------------------------------------------------------------

    def restart_listener(self):
        self.listener.restart()

    def restart_bridge(self):
        self.bridge.restart()

    def restart_backend(self, kill=True, while_down=None):
        """Stops the backend (SIGKILL when `kill`), runs `while_down()` if given (the backend is dead: nothing can answer), then starts it again on the same root and port."""
        raise NotImplementedError

    def revive_backend(self):
        raise NotImplementedError

    def ensure_up(self):
        """Brings back whatever an earlier test left dead (listener, bridge, backend) and waits until the whole chain answers."""
        if self.listener.sub.process.poll() is not None:
            self.listener.start()
        if self.bridge.sub.process.poll() is not None:
            self.bridge.start()
        self.revive_backend()
        self.wait_ready()

    # -- the end ------------------------------------------------------------------------------------------------------

    def close(self):
        atexit.unregister(self.close)
        for piece, close in reversed(self.pieces):
            try:
                close()
            except BaseException as error:  # keep closing; the problem is reported
                self.errors.append(f"closing {type(piece).__name__}: {error!r}")
        self.pieces.clear()
        subprocess.run(["chmod", "-R", "u+rwX", str(self.root)], check=False)
        shutil.rmtree(self.root, ignore_errors=True)

    def leaks(self):
        """What is left after close(): problems as text, [] when the machine is as it was."""
        problems = list(self.errors)
        time.sleep(0.5)
        for pid, command in processes_holding(self.markers):
            problems.append(f"process {pid} still runs: {command}")
        for directory in self.dirs:
            if pathlib.Path(directory).exists():
                problems.append(f"directory {directory} still exists")
        for port in self.ports:
            if port_open(port):
                problems.append(f"port {port} still accepts connections")
        problems.extend(self.extra_leaks())
        return problems

    def extra_leaks(self):
        return []


class AppChain(Chain):
    """AcpServe (JobServer + AcpBroker + the fake agent) <- listener <- bridge. The listener's job token is AcpServe's own file token."""
    name = "app"
    prefix = ""

    def __init__(self, server_args=()):
        self.server_args = list(server_args)
        super().__init__()

    def build(self):
        self.backend = lib.Server(classes(), args=self.server_args)
        self.markers.append(str(self.backend.dir))
        self.dirs.append(self.backend.dir)
        self.adopt(self.backend, self.backend.close)
        self.ports.append(self.backend.port)
        self.proxy = self.adopt(HeadProxy(self.backend.port), lambda: self.proxy.close())
        self.ports.append(self.proxy.port)
        self.backend_token = self.backend.token
        self.known_tokens.add(self.backend.token)
        self.listener = Listener(self.root, ["--job-port", str(self.proxy.port), "--token-file", str(self.backend.dir / "token")])
        self.adopt(self.listener, self.listener.close)
        self.ports.append(self.listener.port)
        self.pair(self.listener)
        self.bridge = BridgeProcess(self.root, self.phone_dir)
        self.adopt(self.bridge, self.bridge.close)
        self.ports.append(self.bridge.port)
        self.wait_ready()

    LONG = ["--idle-park", "600", "--pending-ttl", "600", "--cancel-grace", "2", "--stall", "600", "--term-grace", "1", "--max-sessions", "20",
            "--log-bytes", "65536", "--max-pending", "8"]
    MODES = {"short": [], "long": LONG, "pool": LONG + ["--long-polls", "24"]}
    mode = "short"

    def configure(self, mode):
        """"short": the test-mode timers of docs/ACP.md 9.5 that the conformance run expects; "long": nothing expires in a test that
        waits; "pool": long, with the broker's long-poll cap raised so that 16 held polls can be held at once."""
        if mode != self.mode:
            self.backend.args = list(self.MODES[mode])
            self.mode = mode
            self.restart_backend()
            self.wait_ready()

    def restart_backend(self, kill=True, while_down=None):
        self.backend.kill()  # SIGKILL, then start again on the same root and port: the sessions stay
        if while_down:
            while_down()
        self.backend.start()

    def backend_log(self):
        return "".join(self.backend.log)

    def backend_log_tail(self):
        return "--- AcpServe log:\n" + self.backend_log()[-3000:]

    def revive_backend(self):
        if self.backend.process.poll() is not None:
            self.backend.start()

    def set_backend_args(self, args):
        self.backend.args = list(args)


class VmChain(Chain):
    """workstation agentd <- (enrolled token) listener <- bridge, prefix /vm."""
    name = "vm"
    prefix = "/vm"

    def build(self):
        self.agentd = AgentdServer({})
        self.markers.append(str(self.agentd.root))
        self.dirs.append(self.agentd.root)
        self.adopt(self.agentd, self.agentd.close)
        self.ports.append(self.agentd.port)
        self.root_token = self.agentd.token
        self.proxy = self.adopt(HeadProxy(self.agentd.port), lambda: self.proxy.close())
        self.ports.append(self.proxy.port)
        self.token_dir = self.root / "listener" / "linuxmode"
        self.token_path = self.token_dir / "agentd-token"
        self.listener = Listener(self.root, ["--agentd-port", str(self.proxy.port), "--agentd-token-file", str(self.token_path)])
        self.adopt(self.listener, self.listener.close)
        self.ports.append(self.listener.port)
        self.pair(self.listener)
        self.bridge = BridgeProcess(self.root, self.phone_dir)
        self.adopt(self.bridge, self.bridge.close)
        self.ports.append(self.bridge.port)
        self.enroll()
        self.wait_ready()

    # -- agentd's own enrollment ----------------------------------------------------------------------------------------

    def agentd_enroll_cli(self, *args):
        """sudo agentd-enroll, as the user runs it in the Terminal app (test mode of the script, config and runtime in the temp tree)."""
        env = dict(os.environ, AGENTD_TEST_MODE="1", AGENTD_CONFIG=str(self.agentd.root / "config"), AGENTD_RUNTIME=str(self.agentd.root / "runtime"))
        return subprocess.run([sys.executable, str(ENROLL), *args], capture_output=True, text=True, env=env, timeout=30)

    def new_offer(self):
        done = self.agentd_enroll_cli()
        found = re.search(r"Enrollment code: ([A-Z2-9]{12})\b", done.stdout)
        if done.returncode != 0 or not found:
            raise RuntimeError(f"agentd-enroll: {done.stdout}{done.stderr}")
        return found.group(1)

    def enroll(self, name="E2E phone"):
        """The app's own AgentdEnrollment (run by the listener process) enrolls with a fresh offer of the real agentd-enroll. Returns the id."""
        code = self.new_offer()
        answer = self.listener.ask(f"enroll {code} {name}")
        if not answer.get("enrolled"):
            raise RuntimeError(f"enrollment failed: {answer}")
        self.enrolled_id = answer["id"]
        self.known_tokens.add(self.enrolled_token())
        return answer["id"]

    def enrolled_token(self):
        return self.token_path.read_text().strip()

    def revoke(self, client_id):
        return self.agentd_enroll_cli("--revoke", client_id)

    LONG = {"AGENTD_ACP_IDLE_PARK": "600", "AGENTD_ACP_PENDING_TTL": "600", "AGENTD_ACP_STALL": "600", "AGENTD_ACP_MAX_SESSIONS": "20",
            "AGENTD_ACP_MAX_PENDING": "8"}
    MODES = {"short": {}, "long": LONG, "pool": LONG}  # agentd's long-poll cap is not a setting, so "pool" runs on the env of "long"
    mode = "short"

    def configure(self, mode):
        """As AppChain.configure, with agentd's AGENTD_ACP_* variables (the workstation launcher keeps what the caller sets). agentd is
        restarted only when the variables it would run with change: "long" and "pool" have the same ones, so going between them does not."""
        if mode != self.mode:
            changed = {key: self.MODES[mode].get(key) for key in self.LONG} != {key: self.agentd.env.get(key) for key in self.LONG}
            self.mode = mode
            if changed:
                for key in self.LONG:
                    self.agentd.env.pop(key, None)
                self.agentd.env.update(self.MODES[mode])
                self.restart_backend(kill=False)
                self.wait_ready()

    def revive_backend(self):
        if self.agentd.proc.poll() is not None:
            self.agentd.start(self.agentd.port)

    def backend_log_tail(self):
        return "--- agentd log:\n" + self.agentd.log()[-3000:]

    def restart_backend(self, kill=True, while_down=None):
        port = self.agentd.port
        if kill:
            self.agentd.kill()
        else:
            self.agentd.stop()
        if while_down:
            while_down()
        self.agentd.start(port)

    def extra_leaks(self):
        problems = []
        try:
            listed = subprocess.run(["systemctl", "--user", "list-units", "--all", "--plain", "--no-legend", self.agentd.units + "*"],
                                    capture_output=True, text=True, timeout=30)
            problems += [f"systemd scope {line.split()[0]} is left" for line in listed.stdout.splitlines() if line.strip()]
        except (OSError, subprocess.TimeoutExpired) as error:
            problems.append(f"could not list scopes: {error!r}")
        return problems
