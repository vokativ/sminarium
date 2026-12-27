"""lab/client/phonelink.py (the workstation as a paired phone) against the real Java listener (PhoneListener), over real TLS 1.3.

The point is the cross-implementation check: the pin the Python client computes from the server's certificate (openssl) must equal
the pin the Java side computes (Tls.pin), or no handshake would pass. Also the bridge: the existing jobclient's `health` call goes
plain HTTP to the bridge and reaches the stub job server through the listener, with the job token added by the listener and the
client's own token never forwarded.

    python3 -m unittest discover -s lab/client/tests -v

Needs JDK 17, openssl and Python's ssl with TLS 1.3. No device. Not covered: the Android Keystore key (the emulator run did that).
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
CLIENT = HERE.parent
LAB = CLIENT.parent / "android-auth-lab"
sys.path.insert(0, str(CLIENT))
import phonelink  # noqa: E402
import jobclient  # noqa: E402

PACKAGE = "com.vokativ.phoneagent.authlab"
SOURCES = [LAB / "src" / name for name in ("Identity.java", "Tls.java", "PairingStore.java", "Spake2.java", "ShortCode.java", "PhoneListener.java", "PhoneLink.java",
                                           "Addresses.java", "JobServer.java", "HarnessModules.java", "Json.java", "Wire.java")]


def java_bin():
    for home in (os.environ.get("JAVA_HOME"), pathlib.Path.home() / ".local/share/mise/installs/java/temurin-17"):
        if home and (pathlib.Path(home) / "bin/javac").is_file():
            return pathlib.Path(home) / "bin"
    javac = shutil.which("javac")
    return pathlib.Path(javac).parent if javac else None


BIN = java_bin()


class Server:
    """The Java listener as a subprocess, driven by lines on its standard input."""

    def __init__(self, classes):
        self.process = subprocess.Popen([BIN / "java", "-cp", classes, f"{PACKAGE}.PhoneListenerServe"], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, text=True, bufsize=1)
        self.info = json.loads(self.process.stdout.readline())

    def ask(self, line):
        self.process.stdin.write(line + "\n")
        self.process.stdin.flush()
        return json.loads(self.process.stdout.readline())

    def close(self):
        try:
            self.process.stdin.close()
            self.process.wait(timeout=10)
        except Exception:
            self.process.kill()


class PairReplyDeadlineTest(unittest.TestCase):
    """phonelink._post_json, the short code's reads (review of #162): the total deadline holds on a blocking read, and an end of the reply that
    arrives after it is not accepted. A fake socket stands in for TLS: no JDK needed."""

    class Peer:
        def __init__(self, chunks, wait):
            self.chunks, self.wait, self.timeouts = list(chunks), wait, []

        def sendall(self, data):
            pass

        def settimeout(self, seconds):
            self.timeouts.append(seconds)

        def recv(self, size):
            import socket
            import time
            if self.wait is None:  # silent: sleeps the whole timeout it was given, as a blocking read would
                time.sleep(self.timeouts[-1])
                raise socket.timeout("timed out")
            time.sleep(self.wait)
            return self.chunks.pop(0) if self.chunks else b""

    def test_a_silent_peer_is_given_up_on_at_the_deadline_not_at_the_socket_timeout(self):
        import time
        with mock.patch.object(phonelink, "PAIR_REPLY_SECONDS", 0.3):
            started = time.monotonic()
            with self.assertRaises(phonelink.LinkError) as caught:
                phonelink._post_json(self.Peer([], None), "/gw/v1/pair/code/begin", {"x": "00"})
            self.assertLess(time.monotonic() - started, 1.5)
        self.assertIn("too long", str(caught.exception))

    def test_a_reply_that_ends_after_the_deadline_is_refused(self):
        whole = b'HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\n{}'
        with mock.patch.object(phonelink, "PAIR_REPLY_SECONDS", 0.3):
            with self.assertRaises(phonelink.LinkError):
                phonelink._post_json(self.Peer([whole], 0.4), "/gw/v1/pair/code/begin", {"x": "00"})
            self.assertEqual(phonelink._post_json(self.Peer([whole], 0.0), "/gw/v1/pair/code/begin", {"x": "00"}), (200, {}))


@unittest.skipUnless(BIN and shutil.which("openssl"), "needs JDK 17 and openssl")
class PhoneLinkPythonTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.classes = tempfile.mkdtemp(prefix="phonelink-py-classes-")
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "8", "-Xlint:-options", "-d", cls.classes, *SOURCES,
                        LAB / "tests/TestIdentity.java", LAB / "tests/PhoneLinkCheck.java", LAB / "tests/PhoneListenerServe.java"], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.classes, ignore_errors=True)

    def setUp(self):
        self.server = Server(self.classes)
        self.state = tempfile.mkdtemp(prefix="phonelink-py-state-")
        self.phone = phonelink.Phone(self.state)
        self.addCleanup(shutil.rmtree, self.state, True)
        self.addCleanup(self.server.close)

    def pair(self, name="Workstation"):
        offer = self.server.ask("offer")
        parsed = phonelink.parse_offer(offer["offer"])
        return phonelink.pair(self.phone, parsed, name, host="127.0.0.1", port=self.server.info["port"], pairing_port=offer["pairing_port"])

    def test_the_pin_python_computes_equals_the_pin_java_computes(self):
        self.pair()
        # If the two hashes differed, the handshake's pin check would have refused the device and pairing would have failed.
        self.assertEqual(self.phone.pairing()["device_pin"], self.server.info["pin"])

    def test_pairing_then_a_call_reaches_the_job_server_with_the_job_token(self):
        self.pair()
        status, _, body = phonelink.request(self.phone, self.phone.pairing(), "GET", "/v1/health")
        self.assertEqual(status, 200)
        self.assertIn(b'"ok":true', body)
        self.server.ask("heads")
        heads = pathlib.Path(self.server.info["stub_heads_file"]).read_text()
        self.assertIn("Authorization: Bearer tok-", heads)

    def test_python_spake2_matches_the_rfc_9382_vectors(self):
        # RFC 9382 appendix B, P256-SHA256-HKDF-HMAC, vectors 1 and 4 (the Java side checks all four): w, x, pA, y, pB, TT, A conf, B conf
        vectors = [
            (b"server", b"client", "2ee57912099d31560b3a44b1184b9b4866e904c49d12ac5042c97dca461b1a5f", "43dd0fd7215bdcb482879fca3220c6a968e66d70b1356cac18bb26c84a78d729",
             "04a56fa807caaa53a4d28dbb9853b9815c61a411118a6fe516a8798434751470f9010153ac33d0d5f2047ffdb1a3e42c9b4e6be662766e1eeb4116988ede5f912c",
             "dcb60106f276b02606d8ef0a328c02e4b629f84f89786af5befb0bc75b6e66be",
             "0406557e482bd03097ad0cbaa5df82115460d951e3451962f1eaf4367a420676d09857ccbc522686c83d1852abfa8ed6e4a1155cf8f1543ceca528afb591a1e0b7",
             "58ad4aa88e0b60d5061eb6b5dd93e80d9c4f00d127c65b3b35b1b5281fee38f0", "d3e2e547f1ae04f2dbdbf0fc4b79f8ecff2dff314b5d32fe9fcef2fb26dc459b"),
            (b"", b"", "7bf46c454b4c1b25799527d896508afd5fc62ef4ec59db1efb49113063d70cca", "8cef65df64bb2d0f83540c53632de911b5b24b3eab6cc74a97609fd659e95473",
             "04a65b367a3f613cf9f0654b1b28a1e3a8a40387956c8ba6063e8658563890f46ca1ef6a676598889fc28de2950ab8120b79a5ef1ea4c9f44bc98f585634b46d66",
             "d7a66f64074a84652d8d623a92e20c9675c61cb5b4f6a0063e4648a2fdc02d53",
             "04589f13218822710d98d8b2123a079041052d9941b9cf88c6617ddb2fcc0494662eea8ba6b64692dc318250030c6af045cb738bc81ba35b043c3dcb46adf6f58d",
             "dfb4db8d48ae5a675963ea5e6c19d98d4ea028d8e898dad96ea19a80ade95dca", "d0f0609d1613138d354f7e95f19fb556bf52d751947241e8c7118df5ef0ae175"),
        ]
        for identity_a, identity_b, w, x, p_a, y, p_b, confirm_a, confirm_b in vectors:
            w, x, y = int(w, 16), int(x, 16), int(y, 16)
            self.assertEqual(phonelink.spake2_message(True, w, x).hex(), p_a)
            self.assertEqual(phonelink.spake2_message(False, w, y).hex(), p_b)
            from_a = phonelink.spake2_keys(True, w, x, bytes.fromhex(p_b), identity_a, identity_b)
            from_b = phonelink.spake2_keys(False, w, y, bytes.fromhex(p_a), identity_a, identity_b)
            for keys in (from_a, from_b):
                self.assertEqual((keys["confirm_a"].hex(), keys["confirm_b"].hex()), (confirm_a, confirm_b))

    def test_a_short_code_pairs_a_python_phone_with_the_java_listener(self):
        offer = self.server.ask("offer")
        record = phonelink.pair_with_code(self.phone, offer["short_code"].lower(), "127.0.0.1", offer["code_port"], "Typed", port=self.server.info["port"])
        self.assertEqual(record["device_pin"], self.server.info["pin"])  # the pin came from the device's own handshake, bound by the code
        self.assertEqual(self.phone.pairing()["device_pin"], self.server.info["pin"])
        self.assertEqual(phonelink.request(self.phone, self.phone.pairing(), "GET", "/v1/health")[0], 200)
        ids = self.server.ask("phones")["phones"]
        self.assertEqual(len(ids), 1)
        other = phonelink.Phone(tempfile.mkdtemp(prefix="phonelink-py-other-"))
        self.addCleanup(shutil.rmtree, str(other.dir), True)
        with self.assertRaises(phonelink.LinkError):
            phonelink.pair_with_code(other, offer["short_code"], "127.0.0.1", offer["code_port"], "Two")  # one use
        self.assertIsNone(other.pairing())

    def test_a_wrong_short_code_pairs_nothing_and_the_right_one_still_works(self):
        offer = self.server.ask("offer")
        wrong = ("3" if offer["short_code"][0] == "2" else "2") + offer["short_code"][1:]
        with self.assertRaises(phonelink.LinkError) as caught:
            phonelink.pair_with_code(self.phone, wrong, "127.0.0.1", offer["code_port"], "Typed")
        self.assertIn("did not match", str(caught.exception))
        self.assertIsNone(self.phone.pairing())
        self.assertEqual(self.server.ask("phones")["phones"], [])
        phonelink.pair_with_code(self.phone, offer["short_code"], "127.0.0.1", offer["code_port"], "Typed")
        self.assertEqual(len(self.server.ask("phones")["phones"]), 1)

    def test_a_short_code_is_six_ascii_digits(self):
        """Owner, 24 November 2026 (D75). Spaces and hyphens are ignored; nothing else is taken or corrected."""
        for typed in ("482913", "482 913", " 482-913\n", "048 291"):
            self.assertEqual(phonelink.short_code_normalise(typed), typed.replace(" ", "").replace("-", "").strip())
        for bad in ("", "48291", "4829130", "48291O", "ABC 913", "\u0664\u0668\u0662 913", "482 91x"):
            with self.assertRaises(phonelink.LinkError):
                phonelink.short_code_normalise(bad)

    def test_a_code_works_once(self):
        offer = self.server.ask("offer")
        parsed = phonelink.parse_offer(offer["offer"])
        phonelink.pair(self.phone, parsed, "One", host="127.0.0.1", port=self.server.info["port"], pairing_port=offer["pairing_port"])
        other = phonelink.Phone(tempfile.mkdtemp(prefix="phonelink-py-other-"))
        self.addCleanup(shutil.rmtree, str(other.dir), True)
        with self.assertRaises(phonelink.LinkError):
            phonelink.pair(other, parsed, "Two", host="127.0.0.1", port=self.server.info["port"], pairing_port=offer["pairing_port"])
        self.assertIsNone(other.pairing())

    def test_an_unpaired_key_is_refused_and_a_wrong_pin_is_not_trusted(self):
        self.pair()
        stranger = phonelink.Phone(tempfile.mkdtemp(prefix="phonelink-py-stranger-"))
        self.addCleanup(shutil.rmtree, str(stranger.dir), True)
        stranger.ensure_identity()
        record = dict(self.phone.pairing())
        with self.assertRaises(phonelink.NotPaired):
            phonelink.request(stranger, record, "GET", "/v1/health")
        record["device_pin"] = "A" * 43
        with self.assertRaises(phonelink.LinkError) as caught:
            phonelink.request(self.phone, record, "GET", "/v1/health")
        self.assertNotIsInstance(caught.exception, phonelink.NotPaired)

    def test_revoked_by_the_device_means_the_next_request_is_refused(self):
        self.pair()
        self.assertEqual(phonelink.request(self.phone, self.phone.pairing(), "GET", "/v1/health")[0], 200)
        ids = self.server.ask("phones")["phones"]
        self.assertEqual(len(ids), 1)
        self.assertTrue(self.server.ask("unpair " + ids[0])["unpaired"])
        with self.assertRaises(phonelink.NotPaired):
            phonelink.request(self.phone, self.phone.pairing(), "GET", "/v1/health")

    def test_the_bridge_lets_the_existing_job_client_run_through_the_listener(self):
        self.pair()
        bridge = phonelink.Bridge(("127.0.0.1", 0), phonelink.make_handler(self.phone))
        threading.Thread(target=bridge.serve_forever, daemon=True).start()
        self.addCleanup(bridge.shutdown)
        token = pathlib.Path(self.state) / "any-token"
        token.write_text("not-the-job-token\n")
        os.chmod(token, 0o600)
        client = jobclient.JobClient(f"http://127.0.0.1:{bridge.server_address[1]}", token_file=str(token))
        health = client.health()
        self.assertTrue(health["ok"])
        self.server.ask("heads")
        heads = pathlib.Path(self.server.info["stub_heads_file"]).read_text()
        self.assertNotIn("not-the-job-token", heads, "the client's own token must never reach the job server")

    def test_bridge_answers_403_after_the_phone_is_unpaired(self):
        self.pair()
        ids = self.server.ask("phones")["phones"]
        bridge = phonelink.Bridge(("127.0.0.1", 0), phonelink.make_handler(self.phone))
        threading.Thread(target=bridge.serve_forever, daemon=True).start()
        self.addCleanup(bridge.shutdown)
        self.server.ask("unpair " + ids[0])
        import http.client
        connection = http.client.HTTPConnection("127.0.0.1", bridge.server_address[1], timeout=20)
        connection.request("GET", "/v1/health")
        self.assertEqual(connection.getresponse().status, 403)


if __name__ == "__main__":
    unittest.main()


def android_jar():
    for sdk in (os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"), pathlib.Path.home() / "Android/Sdk"):
        if sdk:
            for jar in sorted(pathlib.Path(sdk).glob("platforms/android-*/android.jar"), reverse=True):
                return jar
    return None


JAR = android_jar()


@unittest.skipUnless(BIN and shutil.which("openssl") and JAR, "needs JDK 17, openssl and the SDK's android.jar")
class ConformanceThroughTheListenerTest(unittest.TestCase):
    """The 13 checks of conformance.py, against the app's JobServer (run by StubJobRunner), through the listener and the bridge.
    The client sends a token of its own that the job server never sees; the listener adds the real one."""

    @classmethod
    def setUpClass(cls):
        cls.classes = tempfile.mkdtemp(prefix="phonelink-conf-classes-")
        # The server with the app's own javac flags (build.py), then everything else on JDK 17, as test_jobserver.py does.
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "-source", "8", "-target", "8", "-Xlint:-options", "-nowarn",
                        "-bootclasspath", str(JAR), "-d", cls.classes, LAB / "src/JobServer.java", LAB / "src/HarnessModules.java", LAB / "src/Json.java", LAB / "src/Wire.java",
                        LAB / "src/LoginFlows.java", LAB / "src/Redactor.java", LAB / "src/LoginLinkChannel.java", LAB / "src/AgyLogin.java", LAB / "src/PasteShape.java"], check=True)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "17", "-Xlint:-options", "-cp", cls.classes, "-d", cls.classes,
                        *[s for s in SOURCES if s.name not in ("JobServer.java", "HarnessModules.java", "Json.java", "Wire.java")], LAB / "tests/StubJobRunner.java", LAB / "tests/StubLogins.java",
                        LAB / "tests/TestIdentity.java", LAB / "tests/PhoneLinkCheck.java", LAB / "tests/PhoneListenerServe.java"], check=True)
        cls.directory = pathlib.Path(tempfile.mkdtemp(prefix="phonelink-conf-job-"))
        (cls.directory / "token").write_text("job-token-" + "j" * 54)
        cls.job = subprocess.Popen([BIN / "java", "-cp", cls.classes, f"{PACKAGE}.StubJobRunner", str(cls.directory), "--test-mode"],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        line = cls.job.stdout.readline()
        if not line.startswith("listening on "):
            raise RuntimeError(f"StubJobRunner did not start: {line!r}")
        cls.job_port = int(line.split()[-1])
        cls.listener = subprocess.Popen([BIN / "java", "-cp", cls.classes, f"{PACKAGE}.PhoneListenerServe", "--job-port", str(cls.job_port),
                                         "--token-file", str(cls.directory / "token")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        cls.info = json.loads(cls.listener.stdout.readline())

    @classmethod
    def tearDownClass(cls):
        for process in (cls.listener, cls.job):
            process.kill()
            process.wait()
            if process.stdout:
                process.stdout.close()
        cls.listener.stdin.close()
        subprocess.run(["chmod", "-R", "u+rwX", str(cls.directory)], check=False)
        shutil.rmtree(cls.directory, ignore_errors=True)
        shutil.rmtree(cls.classes, ignore_errors=True)

    def test_eleven_of_thirteen_checks_pass_through_the_listener_and_two_differ_by_design(self):
        self.listener.stdin.write("offer\n")
        self.listener.stdin.flush()
        offer = json.loads(self.listener.stdout.readline())
        state = tempfile.mkdtemp(prefix="phonelink-conf-state-")
        self.addCleanup(shutil.rmtree, state, True)
        phone = phonelink.Phone(state)
        phonelink.pair(phone, phonelink.parse_offer(offer["offer"]), "Conformance", host="127.0.0.1", port=self.info["port"],
                       pairing_port=offer["pairing_port"])
        bridge = phonelink.Bridge(("127.0.0.1", 0), phonelink.make_handler(phone))
        threading.Thread(target=bridge.serve_forever, daemon=True).start()
        self.addCleanup(bridge.shutdown)
        token = pathlib.Path(state) / "any-token"
        token.write_text("a-token-the-job-server-never-sees\n")
        os.chmod(token, 0o600)
        import conformance
        client = jobclient.JobClient(f"http://127.0.0.1:{bridge.server_address[1]}", token_file=str(token))
        results = conformance.run(conformance.Context(client))
        self.assertEqual([r["check"] for r in results], [f.__name__ for f in conformance.CHECKS])
        self.assertEqual(len(results), 13)
        # Eleven pass. `auth` sends GET /v1/health with no Authorization header and expects 401, the job server's bearer
        # rule. The listener is the front door: it authenticates the phone by its key and adds the job token itself, so
        # that header means nothing on this path and the request is served. The rule is intact behind the door: see the control
        # test below, where the same client token is a 401 straight at the job server. `idempotency` passes every step
        # but its last: it needs a request the job server has begun to read and not finished (a held-back body), and the
        # bridge reads a whole body before it forwards it, so the server never sees the key as being handled and the second
        # request is not a 409. (The 409 itself is tested straight at the job server, in test_jobserver.py.) Any other
        # failure, or either check passing, is a change worth stopping for.
        failed = {r["check"]: r["detail"] for r in results if r["result"] != "PASS"}
        self.assertEqual(sorted(failed), ["auth", "idempotency"], failed)
        self.assertIn("with no header: HTTP 200", failed["auth"])
        self.assertIn("a key still being handled should be 409", failed["idempotency"])

    def test_the_job_server_itself_refuses_the_clients_token(self):
        """Control for the test above: straight at the job server, the client's own token is a 401, so a pass through the
        bridge really does depend on the listener's token swap."""
        token = pathlib.Path(tempfile.mkdtemp(prefix="phonelink-conf-ctl-")) / "t"
        self.addCleanup(shutil.rmtree, str(token.parent), True)
        token.write_text("a-token-the-job-server-never-sees\n")
        os.chmod(token, 0o600)
        client = jobclient.JobClient(f"http://127.0.0.1:{self.job_port}", token_file=str(token))
        with self.assertRaises(jobclient.ApiError) as caught:
            client.health()
        self.assertEqual(caught.exception.status, 401)


class FakeDevice:
    """A TLS 1.3 server in Python with its own self-signed key, listening on one port at both 127.0.0.1 and 127.0.0.2 (both
    loopback), that counts every request it receives and answers each with a chosen, usually broken, reply. It stands in for a
    device whose listener accepted a POST and then failed to answer properly (review N1 and N6)."""

    def __init__(self, directory, reply):
        import socket
        import ssl
        self.reply = reply
        self.requests = []
        key, cert = pathlib.Path(directory) / "dev.key", pathlib.Path(directory) / "dev.crt"
        subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(key)], check=True, capture_output=True)
        subprocess.run(["openssl", "req", "-new", "-x509", "-key", str(key), "-out", str(cert), "-days", "3650", "-subj", "/CN=fake"],
                       check=True, capture_output=True)
        self.pin = phonelink.pin_of_der_certificate(ssl.PEM_cert_to_DER_cert(cert.read_text()))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.load_cert_chain(str(cert), str(key))
        # No client certificate is asked for: Python's server cannot "request but not validate" one, and a CERT_OPTIONAL server would
        # reset the phone's self-signed certificate. This fake does not identify the phone; the real listener's check is tested elsewhere.
        context.verify_mode = ssl.CERT_NONE
        context.check_hostname = False
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("0.0.0.0", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.context = context
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                raw, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.handle, args=(raw,), daemon=True).start()

    def handle(self, raw):
        try:
            with self.context.wrap_socket(raw, server_side=True) as tls:
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = tls.recv(4096)
                    if not chunk:
                        return
                    data += chunk
                self.requests.append(data.split(b"\r\n", 1)[0])
                tls.sendall(self.reply)
        except OSError:
            pass

    def close(self):
        self.sock.close()


@unittest.skipUnless(shutil.which("openssl"), "needs openssl")
class PythonClientSendsOnceTest(unittest.TestCase):
    """Review N1 and N6: a request that was sent is never sent again by a fallback to another address, and a reply that is cut
    short is a failure, not a success with part of the data."""

    BAD_REPLIES = {
        "empty": b"",
        "not http": b"hello, this is not http\r\n\r\n",
        "no end of head": b"HTTP/1.0 200 OK\r\nContent-Type: application/json",
        "short body": b"HTTP/1.0 200 OK\r\nContent-Length: 1000\r\nConnection: close\r\n\r\n0123456789",
    }

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="phonelink-once-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def phone_for(self, device):
        phone = phonelink.Phone(pathlib.Path(self.dir) / "phone")
        phone.ensure_identity()
        # Two addresses that reach the same fake device, and the port the device is on.
        record = {"device_name": "fake", "device_pin": device.pin, "addresses": ["127.0.0.1", "127.0.0.2"], "last_port": device.port}
        return phone, record

    def test_a_broken_reply_after_the_request_was_sent_is_never_followed_by_a_second_delivery(self):
        for name, reply in self.BAD_REPLIES.items():
            with self.subTest(reply=name):
                device = FakeDevice(self.dir, reply)
                self.addCleanup(device.close)
                phone, record = self.phone_for(device)
                with self.assertRaises(phonelink.LinkError):
                    phonelink.request(phone, record, "POST", "/v1/jobs", b'{"harness":"codex","prompt":"x"}', {"Content-Type": "application/json"})
                # Both 127.0.0.1 and 127.0.0.2 reach the device, so a client that fell through to the next address would have
                # delivered the POST again. Wait for any late arrival.
                import time
                time.sleep(0.5)
                self.assertEqual(len(device.requests), 1, f"{name}: the POST arrived {len(device.requests)} times")

    def test_a_reply_shorter_than_its_content_length_is_a_failure_even_when_streamed(self):
        device = FakeDevice(self.dir, self.BAD_REPLIES["short body"])
        self.addCleanup(device.close)
        phone, record = self.phone_for(device)
        with tempfile.TemporaryFile() as spool, self.assertRaises(phonelink.LinkError) as caught:
            phonelink.request(phone, record, "GET", "/v1/jobs/0123456789abcdef/files", stream=spool)
        self.assertIn("cut short", str(caught.exception))

    def test_a_complete_reply_still_succeeds(self):
        """Control: the same fake device with a good reply works, so the failures above come from the replies, not the fixture."""
        good = b"HTTP/1.0 200 OK\r\nContent-Type: application/json\r\nContent-Length: 11\r\nConnection: close\r\n\r\n{\"ok\":true}"
        device = FakeDevice(self.dir, good)
        self.addCleanup(device.close)
        phone, record = self.phone_for(device)
        status, _, body = phonelink.request(phone, record, "GET", "/v1/health")
        self.assertEqual((status, body), (200, b'{"ok":true}'))
        self.assertEqual(len(device.requests), 1)

    def test_header_limit_counts_header_bytes_only_N8(self):
        """Review N8: drives read_reply with scripted chunks, so the segmentation is exact and not left to TLS records. A head of 65,530
        bytes (under the 65,536 limit) whose last ten bytes arrive in one chunk together with 200 body bytes must be accepted, though
        the buffer is then over the limit. The first version counted the whole buffer and refused it."""
        prefix = b"HTTP/1.0 200 OK\r\nContent-Length: 200\r\nX-Pad: "
        head = prefix + b"a" * (65_530 - len(prefix))
        self.assertEqual(len(head), 65_530)
        wire = head + b"\r\n\r\n" + b"b" * 200
        chunks = [wire[:65_520], wire[65_520:]]  # the end of the head and the body share the second chunk
        self.assertGreater(len(chunks[0]) + len(chunks[1]), 65_536)

        class Scripted:
            def __init__(self, parts):
                self.parts = list(parts)

            def recv(self, n):
                return self.parts.pop(0) if self.parts else b""

        status, _, data = phonelink.read_reply(Scripted(chunks))
        self.assertEqual((status, data), (200, b"b" * 200))

    def test_a_head_over_the_limit_is_still_refused(self):
        """Control for the test above: a head that really is over 65,536 bytes is a failure, however it is segmented."""
        head = b"HTTP/1.0 200 OK\r\nX-Pad: " + b"a" * 70_000
        wire = head + b"\r\n\r\nbody"

        class Scripted:
            def __init__(self, parts):
                self.parts = list(parts)

            def recv(self, n):
                return self.parts.pop(0) if self.parts else b""

        with self.assertRaises(phonelink.LinkError) as caught:
            phonelink.read_reply(Scripted([wire[:30_000], wire[30_000:60_000], wire[60_000:]]))
        self.assertIn("too large", str(caught.exception))


class _TimeoutSpy:
    """The connection open_connection returned, recording every settimeout: what a caller really asked of the socket."""

    def __init__(self, tls, seen):
        self.tls, self.seen = tls, seen

    def settimeout(self, value):
        self.seen.append(value)
        return self.tls.settimeout(value)

    def __enter__(self):
        self.tls.__enter__()
        return self

    def __exit__(self, *exc):
        return self.tls.__exit__(*exc)

    def __getattr__(self, name):
        return getattr(self.tls, name)


@unittest.skipUnless(shutil.which("openssl"), "needs openssl")
class ReadTimeoutOnEveryRequestPathTest(unittest.TestCase):
    """FC4-2-03: the route's read timeout is applied by `request` itself, so a direct Python call and the command line get it as the
    bridge does. The expected values are written out here (180 s for an import or a fork, 300 s for an archive, wait + 35 s for a held
    events request, 60 s otherwise), not taken from the selector, and what is checked is what the socket was told."""

    ID = "0123456789abcdef"
    GOOD = b"HTTP/1.0 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="phonelink-timeout-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.device = FakeDevice(self.dir, self.GOOD)
        self.addCleanup(self.device.close)
        self.phone = phonelink.Phone(pathlib.Path(self.dir) / "phone")
        self.phone.ensure_identity()
        self.record = {"device_name": "fake", "device_pin": self.device.pin, "addresses": ["127.0.0.1"], "last_port": self.device.port}
        self.phone.save(self.record)
        self.seen = []
        real = phonelink.open_connection

        def spying(phone, pairing):
            tls, address, port = real(phone, pairing)
            return _TimeoutSpy(tls, self.seen), address, port
        patch = mock.patch.object(phonelink, "open_connection", spying)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_direct_request_gets_the_timeout_of_its_route(self):
        i = self.ID
        cases = [("POST", "/v1/acp/sessions/import", 180), ("POST", "/vm/v1/acp/sessions/import", 180),
                 ("POST", f"/v1/acp/sessions/{i}/fork?client=c0123456789abcdef", 180),
                 ("POST", f"/vm/v1/acp/sessions/{i}/fork?client=c0123456789abcdef", 180),
                 ("GET", f"/v1/acp/sessions/{i}/files", 300), ("GET", f"/v1/acp/sessions/{i}/events?after=0&wait=25", 60),
                 ("GET", f"/v1/acp/sessions/{i}/events?after=0&wait=1", 60), ("GET", "/v1/health", 60),
                 ("POST", f"/v1/acp/sessions/{i}/rpc?client=c0123456789abcdef", 60), ("POST", "/v1/acp/sessions", 60)]
        for method, path, expected in cases:
            with self.subTest(method=method, path=path):
                self.seen.clear()
                status, _, _ = phonelink.request(self.phone, self.record, method, path, b"{}" if method == "POST" else None)
                self.assertEqual(status, 200)
                self.assertEqual(self.seen, [expected])

    def test_an_explicit_read_timeout_still_wins(self):
        phonelink.request(self.phone, self.record, "POST", "/v1/acp/sessions/import", b"{}", read_timeout=7)
        self.assertEqual(self.seen, [7])

    def test_the_command_line_call_gets_the_timeout_of_its_route(self):
        import contextlib
        import io
        for path, expected in (("/v1/acp/sessions/import", 180), (f"/v1/acp/sessions/{self.ID}/fork?client=c0123456789abcdef", 180),
                               ("/v1/health", 60)):
            with self.subTest(path=path):
                self.seen.clear()
                method = "GET" if path == "/v1/health" else "POST"
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    phonelink.main(["--dir", str(self.phone.dir), "call", method, path] + (["--body", "{}"] if method == "POST" else []))
                self.assertTrue(out.getvalue().startswith("200"), out.getvalue())
                self.assertEqual(self.seen, [expected])


class AllowListTest(unittest.TestCase):
    """phonelink.route_allowed, the bridge's fail-closed table (the listener's, plus the ACP routes). No Java needed; the parity test
    below compares it with the real PhoneListener.allowed."""

    ID = "0123456789abcdef"
    CLIENT = "client-0123456789ab"

    def test_the_acp_routes_of_section_4_are_allowed(self):
        i, c = self.ID, self.CLIENT
        allowed = [("GET", "/v1/acp/harnesses"), ("GET", "/v1/acp/harnesses?refresh=1"), ("POST", "/v1/acp/sessions"),
                   ("GET", "/v1/acp/sessions"), ("GET", "/v1/acp/sessions?harness=omp&state=idle&limit=20&before=1790000000.5"),
                   ("GET", f"/v1/acp/sessions/{i}"), ("GET", f"/v1/acp/sessions/{i}/events"),
                   ("GET", f"/v1/acp/sessions/{i}/events?after=412&wait=25&limit=200"), ("GET", f"/v1/acp/sessions/{i}/events?wait=0.5"),
                   ("GET", f"/v1/acp/sessions/{i}/transcript"), ("GET", f"/v1/acp/sessions/{i}/transcript?before=90&limit=200"),
                   ("GET", f"/v1/acp/sessions/{i}/files"), ("POST", f"/v1/acp/sessions/{i}/attach"),
                   ("POST", f"/v1/acp/sessions/{i}/rpc?client={c}"), ("POST", f"/v1/acp/sessions/{i}/close?client={c}"),
                   ("POST", f"/v1/acp/sessions/{i}/files?client={c}"),
                   ("POST", f"/v1/acp/sessions/{i}/delete?client={c}"), ("POST", f"/v1/acp/sessions/{i}/fork?client={c}"),
                   ("POST", "/v1/acp/sessions/import"), ("GET", "/v1/acp/harness-sessions?harness=omp"),
                   ("GET", "/v1/acp/harness-sessions?harness=codex&cwd=/home/u/my%20project&cursor=abc.DEF_1"), ("GET", "/v1/health"), ("GET", "/v1/health?refresh=1&x=y"),
                   ("POST", "/v1/jobs"), ("GET", f"/v1/jobs/{i}/files"), ("POST", f"/v1/jobs/{i}/cancel"), ("GET", "/v1/accounts"),
                   ("POST", "/v1/logins"), ("POST", f"/v1/logins/{i}/input"), ("GET", "/gw/v1/info")]
        for method, target in allowed:
            self.assertTrue(phonelink.route_allowed(method, target), (method, target))
            if "/gw/" not in target and "logins" not in target and "accounts" not in target:
                self.assertTrue(phonelink.route_allowed(method, "/vm" + target), ("vm", method, target))

    def test_linux_mode_has_no_sign_in_or_account_routes(self):
        i = self.ID
        for method, target in (("GET", "/vm/v1/accounts"), ("POST", "/vm/v1/logins"), ("GET", f"/vm/v1/logins/{i}"),
                               ("POST", f"/vm/v1/logins/{i}/cancel"), ("GET", "/vm/gw/v1/info"), ("GET", "/vm/v1/acp")):
            self.assertFalse(phonelink.route_allowed(method, target), (method, target))

    def test_everything_else_is_refused(self):
        i, c = self.ID, self.CLIENT
        refused = [("POST", "/v1/acp/harnesses"), ("GET", "/v1/acp/sessions/" + i + "/rpc"), ("PUT", "/v1/acp/sessions"),
                   ("DELETE", f"/v1/acp/sessions/{i}"), ("GET", f"/v1/acp/sessions/{i}/"), ("GET", f"/v1/acp/sessions/{i.upper()}"),
                   ("GET", f"/v1/acp/sessions/{i[:-1]}"), ("GET", f"/v1/acp/sessions/{i}0"), ("GET", f"/v1/acp//sessions"),
                   ("GET", f"/v1/acp/sessions/{i}/../{i}"), ("GET", f"/v1/acp/sessions/%30{i[1:]}"), ("GET", "/v1/acp/sessions/"),
                   ("GET", f"/v1/acp/sessions/{i}/events/"), ("GET", f"/v1/acp/sessions/{i}/adapter.log"), ("GET", "/v1/acp"),
                   ("GET", "/v1/ACP/harnesses"), ("GET", "v1/acp/harnesses"), ("GET", "/v1/acp/harnesses#x"),
                   ("POST", "/gw/v1/unpair"), ("POST", "/gw/v1/pair"), ("GET", "/gw/v1/info?x=1"), ("GET", "/v1/jobs"),
                   ("GET", "/vm/vm/v1/health"), ("GET", "/vmv1/health"), ("GET", ""), ("GET", "/"), ("", "/v1/health")]
        for method, target in refused:
            self.assertFalse(phonelink.route_allowed(method, target), (method, target))
        self.assertTrue(phonelink.route_allowed("POST", f"/v1/acp/sessions/{i}/rpc?client={c}"))

    def test_query_rules(self):
        i, c = self.ID, self.CLIENT
        events = f"/v1/acp/sessions/{i}/events"
        for query in ("after=-1", "after=1&after=2", "after=1&", "&after=1", "after", "=1", "after=", "bogus=1", "after=1&bogus=1",
                      "after=1.5", "wait=100", "wait=25.1234", "wait=", "limit=abc", "after=1000000000000000000000", "AFTER=1", "after=%31",
                      "after=1 ", "after=١"):
            self.assertFalse(phonelink.route_allowed("GET", events + "?" + query), query)
        self.assertFalse(phonelink.route_allowed("GET", events + "?"))  # a bare '?' on a route with fixed keys
        for query in ("", "after=0", "after=999999999999999999", "after=1&wait=25&limit=1000", "limit=1&after=1"):
            self.assertTrue(phonelink.route_allowed("GET", events + ("?" + query if query else "")), query)
        upload = f"/v1/acp/sessions/{i}/files"
        for prefix in ("", "/vm"):
            self.assertTrue(phonelink.route_allowed("POST", prefix + upload + "?client=" + c))
            for query in ("client=short", "client=" + "x" * 65, "client=has space 0123456789", "client=" + c + "&client=" + c, "x=1", "client=" + c + "&x=1", "Client=" + c, ""):
                self.assertFalse(phonelink.route_allowed("POST", prefix + upload + "?" + query), (prefix, query))
            self.assertFalse(phonelink.route_allowed("GET", prefix + upload + "?client=" + c))  # GET files takes no query
            self.assertFalse(phonelink.route_allowed("POST", prefix + upload + "/?client=" + c))
        rpc = f"/v1/acp/sessions/{i}/rpc"
        for query in ("client=short", "client=" + "x" * 65, "client=has space 0123456789", "client=" + c + "&client=" + c, "x=1", "client=" + c + "&x=1"):
            self.assertFalse(phonelink.route_allowed("POST", rpc + "?" + query), query)
        self.assertTrue(phonelink.route_allowed("POST", rpc + "?client=" + "x" * 64))
        self.assertFalse(phonelink.route_allowed("GET", "/v1/acp/harnesses?refresh=2"))
        # list, import and fork (docs/ACP.md 6.7, 6.8): the cwd is an absolute printable-ASCII path with no "..", the cursor an opaque token
        lister = "/v1/acp/harness-sessions"
        for prefix in ("", "/vm"):
            for query in ("harness=omp", "harness=omp&cwd=/", "harness=omp&cwd=/a/b.c/d", "harness=omp&cwd=/a%20b%26c", "harness=omp&cursor=eyJwIjoyfQ==", "cwd=/x&cursor=1", ""):
                self.assertTrue(phonelink.route_allowed("GET", prefix + lister + ("?" + query if query else "")), (prefix, query))
            for query in ("harness=omp&cwd=relative", "harness=omp&cwd=", "harness=omp&cwd=/a/../b", "harness=omp&cwd=/..", "harness=omp&cwd=/a%2e%2e", "harness=omp&cwd=/a%2fb",
                          "harness=omp&cwd=/a%25b", "harness=omp&cwd=/a%0d%0ab", "harness=omp&cwd=/a%7fb", "harness=omp&cwd=/" + "a" * 1024, "harness=omp&cursor=",
                          "harness=omp&cursor=" + "c" * 257, "harness=omp&cursor=a%0ab", "harness=omp&cwd=/a&cwd=/b", "harness=OMP", "harness=omp&x=1", "?"):
                self.assertFalse(phonelink.route_allowed("GET", prefix + lister + "?" + query), (prefix, query))
            self.assertTrue(phonelink.route_allowed("GET", prefix + lister + "?harness=omp&cwd=/" + "a" * 1023))
            self.assertTrue(phonelink.route_allowed("GET", prefix + lister + "?harness=omp&cursor=" + "c" * 256))
            self.assertFalse(phonelink.route_allowed("POST", prefix + lister + "?harness=omp"))
            self.assertTrue(phonelink.route_allowed("POST", prefix + "/v1/acp/sessions/import"))
            for target in ("/v1/acp/sessions/import?x=1", "/v1/acp/sessions/import?client=" + c, "/v1/acp/sessions/import/"):
                self.assertFalse(phonelink.route_allowed("POST", prefix + target), (prefix, target))
            self.assertFalse(phonelink.route_allowed("GET", prefix + "/v1/acp/sessions/import"))
            fork = f"/v1/acp/sessions/{i}/fork"
            self.assertTrue(phonelink.route_allowed("POST", prefix + fork + "?client=" + c))
            for query in ("client=short", "client=" + c + "&client=" + c, "x=1", "client=" + c + "&x=1"):
                self.assertFalse(phonelink.route_allowed("POST", prefix + fork + "?" + query), (prefix, query))
            self.assertFalse(phonelink.route_allowed("GET", prefix + fork + "?client=" + c))
        # the job API's routes took any query before the ACP routes were added, and still do
        self.assertTrue(phonelink.route_allowed("GET", "/v1/health?anything=at&all"))
        self.assertTrue(phonelink.route_allowed("POST", "/v1/jobs?x=1"))

    def test_read_timeout_is_longer_than_the_long_poll(self):
        i = self.ID
        for wait in (0, 1, 25, 25.5):
            target = f"/v1/acp/sessions/{i}/events?after=1&wait={wait}"
            self.assertGreaterEqual(phonelink.read_timeout_for("GET", target), min(wait, 25) + 35)
        self.assertGreaterEqual(phonelink.read_timeout_for("GET", f"/v1/acp/sessions/{i}/events"), 60)
        self.assertGreaterEqual(phonelink.read_timeout_for("GET", f"/vm/v1/acp/sessions/{i}/events?wait=25"), 60)
        self.assertEqual(phonelink.read_timeout_for("GET", f"/v1/acp/sessions/{i}/files"), phonelink.FILES_TIMEOUT)
        self.assertEqual(phonelink.read_timeout_for("POST", f"/v1/acp/sessions/{i}/rpc?client=x"), phonelink.READ_TIMEOUT)
        self.assertEqual(phonelink.read_timeout_for("GET", "/v1/health"), phonelink.READ_TIMEOUT)
        for prefix in ("/v1", "/vm/v1"):  # an import or a fork may take up to 180 s end to end (S3-07, S4-15, FC4-2-03); other POSTs keep 60 s
            self.assertEqual(phonelink.read_timeout_for("POST", f"{prefix}/acp/sessions/import"), 180)
            self.assertEqual(phonelink.read_timeout_for("POST", f"{prefix}/acp/sessions/{i}/fork?client=c0123456789abcdef"), 180)
        self.assertEqual(phonelink.read_timeout_for("POST", f"/v1/acp/sessions/{i}/delete?client=x"), phonelink.READ_TIMEOUT)


class _AcpPair:
    """One paired workstation in front of a running PhoneListenerServe, and a loopback bridge."""

    def __init__(self, test, server):
        self.server = server
        self.state = tempfile.mkdtemp(prefix="phonelink-acp-state-")
        test.addCleanup(shutil.rmtree, self.state, True)
        self.phone = phonelink.Phone(self.state)
        offer = server.ask("offer")
        phonelink.pair(self.phone, phonelink.parse_offer(offer["offer"]), "Acp", host="127.0.0.1", port=server.info["port"],
                       pairing_port=offer["pairing_port"])
        self.bridge = phonelink.Bridge(("127.0.0.1", 0), phonelink.make_handler(self.phone))
        threading.Thread(target=self.bridge.serve_forever, daemon=True).start()
        test.addCleanup(self.bridge.server_close)  # cleanups run last-in first-out: shutdown, then close the socket
        test.addCleanup(self.bridge.shutdown)
        self.port = self.bridge.server_address[1]

    def get(self, path, method="GET", body=None, timeout=30):
        import http.client
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        connection.request(method, path, body=body, headers={"Content-Type": "application/json"} if body else {})
        reply = connection.getresponse()
        data = reply.read()
        connection.close()
        return reply.status, reply.getheader("Content-Type"), data


PROBE = """package com.vokativ.phoneagent.authlab;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;

/** Test-only: prints PhoneListener.allowed for each "METHOD TARGET" line, as the listener splits a target at the first '?'. */
public final class AllowedProbe {
    public static void main(String[] args) throws Exception {
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        StringBuilder out = new StringBuilder();
        String line;
        while ((line = in.readLine()) != null) {
            int space = line.indexOf(' ');
            String method = line.substring(0, space), target = line.substring(space + 1);
            int question = target.indexOf('?');
            String path = question < 0 ? target : target.substring(0, question), query = question < 0 ? null : target.substring(question + 1);
            out.append(PhoneListener.allowed(method, path, query) ? '1' : '0');
        }
        System.out.println(out);
    }
}
"""


@unittest.skipUnless(BIN and shutil.which("openssl"), "needs JDK 17 and openssl")
class AcpThroughTheListenerTest(unittest.TestCase):
    """The ACP routes through the bridge and the real PhoneListener (TLS 1.3): the long-poll with its query string, both backends
    ("/v1" the stub job server, "/vm/v1" the stub agentd), the refusals, and the allow-list's parity with the Java table."""

    @classmethod
    def setUpClass(cls):
        cls.classes = tempfile.mkdtemp(prefix="phonelink-acp-classes-")
        probe = pathlib.Path(cls.classes) / "AllowedProbe.java"
        probe.write_text(PROBE)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "8", "-Xlint:-options", "-d", cls.classes, *SOURCES,
                        LAB / "tests/TestIdentity.java", LAB / "tests/PhoneLinkCheck.java", LAB / "tests/PhoneListenerServe.java", str(probe)],
                       check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.classes, ignore_errors=True)

    def setUp(self):
        self.server = Server(self.classes)
        self.addCleanup(self.server.close)
        self.link = _AcpPair(self, self.server)

    def heads(self, command="heads"):
        """What the job server stub ("heads") or the agentd stub ("agentd_heads") has been sent so far, one request head per line."""
        self.server.ask(command)
        path = pathlib.Path(self.server.info["stub_heads_file"])
        return (path if command == "heads" else path.with_name("agentd_heads.txt")).read_text()

    def test_a_long_poll_with_its_query_goes_through_and_is_held_for_its_wait(self):
        import time
        target = "/v1/acp/sessions/0123456789abcdef/events?after=3&wait=2&limit=50"
        started = time.monotonic()
        status, kind, body = self.link.get(target)
        elapsed = time.monotonic() - started
        self.assertEqual((status, kind), (200, "application/json"))
        self.assertEqual(json.loads(body)["events"], [])
        self.assertGreaterEqual(elapsed, 1.8)
        self.assertIn(f"GET {target} HTTP/1.0", self.heads())
        self.assertIn("Authorization: Bearer tok-", self.heads())

    def test_the_bridge_gives_the_socket_the_read_timeout_of_each_route(self):
        seen = []
        real = phonelink.open_connection

        def spying(phone, pairing):
            tls, address, port = real(phone, pairing)
            return _TimeoutSpy(tls, seen), address, port

        with mock.patch.object(phonelink, "open_connection", spying):
            self.link.get("/v1/acp/sessions/0123456789abcdef/events?after=0&wait=1")
            self.link.get("/v1/health")
        self.assertEqual(seen, [60, 60])  # wait=1 and an ordinary call: the 60 s floor
        self.assertTrue(all(isinstance(value, (int, float)) and value >= 60 for value in seen), seen)

    def test_unlisted_requests_are_refused_by_the_bridge_and_never_reach_the_backend(self):
        before = self.heads().count("\n")
        for method, path in (("GET", "/v1/acp/sessions/0123456789abcdef/events?after=1&bogus=1"), ("GET", "/v1/acp/nothing"),
                             ("POST", "/gw/v1/unpair"), ("GET", "/v1/jobs"), ("POST", "/v1/acp/sessions/0123456789abcdef/rpc?client=short"),
                             ("GET", "/v1/acp/sessions/0123456789ABCDEF")):
            status, kind, body = self.link.get(path, method, b"{}" if method == "POST" else None)
            self.assertEqual(status, 404, (method, path))
            self.assertEqual(json.loads(body), {"error": "not found", "code": "not_found"})
        self.assertEqual(self.heads().count("\n"), before, "a refused request reached the job server")

    def test_a_body_over_8_mib_is_refused_before_it_is_read(self):
        import socket
        with socket.create_connection(("127.0.0.1", self.link.port), timeout=10) as sock:
            sock.sendall(b"POST /v1/acp/sessions HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n{}" % (phonelink.MAX_BODY + 1))
            data = b""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
        self.assertIn(b" 413 ", data.split(b"\r\n", 1)[0])
        self.assertIn(b'"code": "too_large"', data)

    def test_linux_mode_is_not_enrolled_until_the_listener_has_a_token_then_reaches_agentd(self):
        status, kind, body = self.link.get("/vm/v1/acp/harnesses")
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["code"], "not_enrolled")
        pathlib.Path(self.server.info["agentd_token_file"]).write_text("root-token-0123456789abcdef0123456789abcdef")  # AgentdStub.ROOT
        status, kind, body = self.link.get("/vm/v1/acp/harnesses?refresh=1")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True, "backend": "agentd"})
        self.assertIn("GET /v1/acp/harnesses?refresh=1 HTTP/1.0", self.heads("agentd_heads"))  # "/vm" taken off
        self.assertNotIn("/vm", self.heads("agentd_heads"))
        self.assertEqual(self.link.get("/vm/v1/accounts")[0], 404)  # app-only

    def test_a_long_poll_to_linux_mode_is_held_too(self):
        import time
        pathlib.Path(self.server.info["agentd_token_file"]).write_text("root-token-0123456789abcdef0123456789abcdef")
        started = time.monotonic()
        status, _, body = self.link.get("/vm/v1/acp/sessions/0123456789abcdef/events?after=0&wait=2")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(time.monotonic() - started, 1.8)
        self.assertEqual(json.loads(body)["events"], [])

    def test_the_acp_client_follows_through_the_bridge_and_stops_at_its_deadline(self):
        import time
        import acpclient
        token = pathlib.Path(self.link.state) / "any-token"
        token.write_text("a-token-the-job-server-never-sees\n")
        os.chmod(token, 0o600)
        client = acpclient.AcpClient(f"http://127.0.0.1:{self.link.port}", token_file=str(token), client_id="bridge-client-0123456789")
        page = client.events("0123456789abcdef", after=0, wait=1)
        self.assertEqual((page["events"], page["state"]), ([], "idle"))
        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            list(client.follow("0123456789abcdef", 0, wait=1, deadline=time.monotonic() + 3.5))
        self.assertLess(time.monotonic() - started, 6)
        polls = [h for h in self.heads().split("\n") if "/events" in h]
        self.assertGreaterEqual(len(polls), 3)
        self.assertNotIn("a-token-the-job-server-never-sees", self.heads())

    def test_the_python_table_gives_the_same_answers_as_phone_listener_allowed(self):
        ids = ["0123456789abcdef", "0123456789ABCDEF", "0123456789abcde", "0123456789abcdef0", "%30123456789abcde", "..", ""]
        tails = ["", "/", "/events", "/events/", "/transcript", "/files", "/attach", "/rpc", "/close", "/delete", "/fork", "/cancel", "/input", "/files/x",
                 "/browser/frame", "/browser/hold", "/browser/release", "/browser/input"]
        paths = ["/v1/health", "/v1/settings", "/v1/accounts", "/v1/jobs", "/v1/logins", "/v1/acp", "/v1/acp/harnesses", "/v1/acp/sessions",
                 "/v1/acp/harness-sessions", "/v1/acp/harness-sessions/", "/v1/acp/sessions/import", "/v1/acp/sessions/import/", "/v1/acp/sessions/", "//v1/health", "/v1/health/", "/V1/health", "/v2/health", "/vm/v1/health"]
        for id_ in ids:
            for tail in tails:
                paths += [f"/v1/acp/sessions/{id_}{tail}", f"/v1/jobs/{id_}{tail}", f"/v1/logins/{id_}{tail}"]
        client = "client-0123456789ab"
        queries = [None, "", "after=1", "after=1&wait=25&limit=10", "after=1&after=2", "after=-1", "after=1&", "&after=1", "after", "=1", "after=",
                   "wait=25.123", "wait=25.1234", "wait=100", "limit=1000000000000000000", "limit=10000000000000000000", "before=1.5",
                   "before=1.5.5", "refresh=1", "refresh=0", "refresh=2", "harness=test-acp", "harness=Test", "state=idle", "state=IDLE",
                   f"client={client}", "client=short", f"client={client}&client={client}", f"client={client}&x=1", "x=1", "a=b&c=d", "after=%31",
                   "after=1#frag", "after=\u0661", "harness=omp&cwd=/a/b", "harness=omp&cwd=/a%20b%26", "cwd=/a/../b", "cwd=relative", "cwd=/a%2e%2e", "cwd=/a%2fb",
                   "cwd=/a%0d%0ab", "cwd=/" + "a" * 1024, "cwd=/" + "a" * 1023, "cursor=abc", "cursor=", "cursor=" + "c" * 257, "cursor=" + "c" * 256, "cursor=a%0ab",
                   "harness=omp&cursor=a.b-c_d~e+f/g=h:i@j,k", "since=0", f"since=7&client={client}", "since="]
        targets = []
        for path in paths:
            for prefix in ("", "/vm"):
                for method in ("GET", "POST", "PUT", "DELETE"):
                    for query in queries:
                        targets.append((method, prefix + path + ("" if query is None else "?" + query)))
        targets = [t for t in targets if " " not in t[1] and "\n" not in t[1] and "\r" not in t[1]]
        process = subprocess.run([BIN / "java", "-cp", self.classes, f"{PACKAGE}.AllowedProbe"], input="\n".join(f"{m} {t}" for m, t in targets) + "\n",
                                 capture_output=True, text=True, timeout=120, check=True)
        java = process.stdout.strip()
        self.assertEqual(len(java), len(targets))
        different = [(m, t) for (m, t), flag in zip(targets, java) if (flag == "1") != phonelink.route_allowed(m, t)]
        self.assertEqual(different, [], f"{len(different)} of {len(targets)} targets differ between PhoneListener.allowed and phonelink.route_allowed")
        self.assertGreater(java.count("1"), 100)  # a parity test on an all-refused table would prove nothing
