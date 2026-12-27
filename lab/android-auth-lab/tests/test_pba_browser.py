"""pba-browser, the agents' browser (D77, docs/BROWSER.md): the rules on a JVM and the command-line client against a fake host.

    python3 -m unittest lab/android-auth-lab/tests/test_pba_browser.py -v

What runs here [ws]:
  * tests/BrowserRulesCheck.java: blocked addresses, URL kinds, preview files (no `..`, no symlink out), output paths, tiles;
  * tests/OriginInventoryCheck.java: the origin inventory's cap under its lock (two callbacks at 299), an over-cap file loaded whole;
  * tests/BrowserHoldCheck.java: the gate a phone's hold puts before the agents' calls, on a fake clock: lease, renewal, the 10-minute cap, one holder,
    waiting calls, the 20 s keep-alive slices, a session that ends;
  * assets/pba-browser.py: argument parsing, the request it sends over a real Unix socket, and how it prints every kind of answer.
BrowserHost itself (the WebView, the socket's peer check) is Android code: lab/android-auth-lab/browser_test.py runs it on emulators.
"""
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(HERE))
from test_jobserver import BIN, JAR  # noqa: E402

spec = importlib.util.spec_from_file_location("pba_browser", LAB / "assets" / "pba-browser.py")
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)


@unittest.skipUnless(BIN and JAR, "needs JDK 17 and the SDK's android-36 android.jar")
class Rules(unittest.TestCase):
    def test_rules_on_a_jvm(self):
        build = pathlib.Path(tempfile.mkdtemp(prefix="browser-rules-"))
        self.addCleanup(shutil.rmtree, build, True)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "-source", "8", "-target", "8", "-Xlint:-options", "-nowarn", "-bootclasspath", JAR,
                        "-d", build, LAB / "src/BrowserRules.java"], check=True)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "17", "-cp", build, "-d", build, HERE / "BrowserRulesCheck.java"], check=True)
        done = subprocess.run([BIN / "java", "-cp", build, "com.vokativ.phoneagent.authlab.BrowserRulesCheck"], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ALL PASS", done.stdout)
        self.assertGreaterEqual(done.stdout.count("PASS "), 70)

    def test_origin_inventory_on_a_jvm(self):
        build = pathlib.Path(tempfile.mkdtemp(prefix="browser-origins-"))
        self.addCleanup(shutil.rmtree, build, True)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "-source", "8", "-target", "8", "-Xlint:-options", "-nowarn", "-bootclasspath", JAR,
                        "-d", build, LAB / "src/OriginInventory.java"], check=True)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "17", "-cp", build, "-d", build, HERE / "OriginInventoryCheck.java"], check=True)
        done = subprocess.run([BIN / "java", "-cp", build, "com.vokativ.phoneagent.authlab.OriginInventoryCheck"], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ALL PASS", done.stdout)
        self.assertGreaterEqual(done.stdout.count("PASS "), 18)

    def test_browser_hold_on_a_jvm(self):
        build = pathlib.Path(tempfile.mkdtemp(prefix="browser-hold-"))
        self.addCleanup(shutil.rmtree, build, True)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "-source", "8", "-target", "8", "-Xlint:-options", "-nowarn", "-bootclasspath", JAR,
                        "-d", build, LAB / "src/BrowserHold.java"], check=True)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "17", "-cp", build, "-d", build, HERE / "BrowserHoldCheck.java"], check=True)
        done = subprocess.run([BIN / "java", "-cp", build, "com.vokativ.phoneagent.authlab.BrowserHoldCheck"], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ALL PASS", done.stdout)
        self.assertGreaterEqual(done.stdout.count("PASS "), 50)


class Parse(unittest.TestCase):
    def setUp(self):
        self.cwd = tempfile.mkdtemp(prefix="pba-cli-")
        self.addCleanup(shutil.rmtree, self.cwd, True)
        old = os.getcwd()
        os.chdir(self.cwd)
        self.addCleanup(os.chdir, old)

    def test_shot_with_options(self):
        req = client.parse(["shot", "report.html", "-o", "out.png", "--width", "1280", "--desktop", "--full"])
        self.assertEqual(req["cmd"], "shot")
        self.assertEqual(req["target"], "report.html")
        self.assertEqual(req["out"], os.path.join(os.getcwd(), "out.png"))
        self.assertEqual((req["width"], req["desktop"], req["full"]), (1280, True, True))
        self.assertEqual(req["cwd"], os.getcwd())

    def test_shot_gets_a_default_output_and_may_use_the_open_page(self):
        req = client.parse(["shot"])
        self.assertNotIn("target", req)
        self.assertTrue(req["out"].endswith(".png") and os.path.isabs(req["out"]))

    def test_click_fill_text_snapshot(self):
        self.assertEqual(client.parse(["click", "3.12"])["handle"], "3.12")
        fill = client.parse(["fill", "1.2", "hello world"])
        self.assertEqual((fill["handle"], fill["value"]), ("1.2", "hello world"))
        self.assertEqual(client.parse(["text", "https://example.com/"])["target"], "https://example.com/")
        self.assertNotIn("target", client.parse(["snapshot"]))

    def test_bad_arguments(self):
        for argv in (["pdf", "x.html"], ["click"], ["fill", "1.2"], ["shot", "a", "b"], ["shot", "--width"], ["shot", "--width", "x"],
                     ["shot", "--zoom"], ["open", "x"]):
            with self.assertRaises(ValueError, msg=argv):
                client.parse(argv)
        self.assertIsNone(client.parse([]))
        self.assertIsNone(client.parse(["--help"]))


class FakeHost:
    """A Unix socket that answers one JSON line per connection with a canned answer and records the requests."""

    def __init__(self, answer, start=True):
        self.dir = tempfile.mkdtemp(prefix="pba-sock-")
        self.path = os.path.join(self.dir, "browser.sock")
        self.answer, self.requests = answer, []
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(self.path)
        self.server.listen(1)
        self.thread = threading.Thread(target=self.serve, daemon=True)
        if start:
            self.thread.start()

    def serve(self):
        conn, _ = self.server.accept()
        with conn:
            data = b""
            while not data.endswith(b"\n"):
                data += conn.recv(4096)
            self.requests.append(json.loads(data))
            if self.answer is not None:
                conn.sendall((json.dumps(self.answer) + "\n").encode())

    def close(self):
        self.server.close()
        shutil.rmtree(self.dir, True)


class EndToEnd(unittest.TestCase):
    def run_client(self, argv, answer):
        host = FakeHost(answer)
        self.addCleanup(host.close)
        out, err = io.StringIO(), io.StringIO()
        with unittest.mock.patch.dict(os.environ, {"PBA_BROWSER_SOCKET": host.path}), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = client.main(argv)
        host.thread.join(5)
        return code, out.getvalue(), err.getvalue(), host.requests

    def test_shot_prints_every_file(self):
        code, out, _, requests = self.run_client(["shot", "r.html", "--full", "-o", "/tmp/r.png"], {
            "ok": True, "title": "Report", "url": "/data/x/r.html", "files": ["/tmp/r-1.png", "/tmp/r-2.png"], "width_px": 780,
            "css_width": 390, "page_css_height": 2400, "truncated": False})
        self.assertEqual(code, 0)
        self.assertEqual(requests[0]["cmd"], "shot")
        self.assertIn("page: Report (/data/x/r.html)", out)
        self.assertIn("2 picture(s), 780 px wide", out)
        self.assertIn("/tmp/r-1.png\n/tmp/r-2.png", out)

    def test_snapshot_lists_handles(self):
        code, out, _, _ = self.run_client(["snapshot"], {"ok": True, "title": "T", "url": "u", "elements": [
            {"handle": "1.1", "tag": "a", "type": "", "label": "Home", "href": "/"}, {"handle": "1.2", "tag": "input", "type": "text", "label": "q"}]})
        self.assertEqual(code, 0)
        self.assertIn("1.1  a  'Home' -> /", out)
        self.assertIn("1.2  input[text]  'q'", out)

    def test_text_and_blocked(self):
        code, out, _, _ = self.run_client(["text"], {"ok": True, "title": "T", "url": "u", "text": "hello", "blocked": "https://10.0.0.1/"})
        self.assertEqual(code, 0)
        self.assertIn("hello", out)
        self.assertIn("refused: https://10.0.0.1/", out)

    def test_errors_go_to_stderr_with_status_1(self):
        code, out, err, _ = self.run_client(["click", "9.9"], {"ok": False, "error": "No element 9.9 on the page now"})
        self.assertEqual((code, out), (1, ""))
        self.assertIn("No element 9.9", err)

    def test_a_host_that_closes_without_answering(self):
        code, _, err, _ = self.run_client(["text"], None)
        self.assertEqual(code, 1)
        self.assertIn("did not answer", err)

    def test_outside_a_task(self):
        err = io.StringIO()
        with unittest.mock.patch.dict(os.environ, {}, clear=True), contextlib.redirect_stderr(err):
            self.assertEqual(client.main(["text"]), 1)
        self.assertIn("only inside an agent's task", err.getvalue())


class HeldPage(unittest.TestCase):
    """A phone holds the page: the host sends a space every 0.2 s (docs/BROWSER.md); the client waits a bounded time."""

    BUSY = ("pba-browser: the user is using this page on their phone right now and will give it back. Nothing was done. "
            "This is not an error: run the same command again to keep waiting, and do not end your turn or give up on the task.\n")

    def start_host(self, answer_after):
        host = FakeHost(None, start=False)  # its canned thread is never started: this test serves the socket itself
        host.closed = threading.Event()

        def serve():
            conn, _ = host.server.accept()
            with conn:
                data = b""
                while not data.endswith(b"\n"):
                    data += conn.recv(4096)
                try:
                    waited = 0.0
                    while answer_after is None or waited < answer_after:
                        conn.sendall(b" ")
                        time.sleep(0.2)
                        waited += 0.2
                    conn.sendall((json.dumps({"ok": True, "title": "T", "url": "u", "text": "hello"}) + "\n").encode())
                except OSError:
                    host.closed.set()
                    return
                if answer_after is None:
                    return

        host.thread = threading.Thread(target=serve, daemon=True)
        host.thread.start()
        self.addCleanup(host.close)
        return host

    def run_client(self, host):
        out, err = io.StringIO(), io.StringIO()
        env = {"PBA_BROWSER_SOCKET": host.path, "PBA_BROWSER_WAIT_SECONDS": "10", "PBA_BROWSER_WAIT_TEST_SECONDS": "1.0"}
        with unittest.mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            started = time.monotonic()
            code = client.main(["text"])
            took = time.monotonic() - started
        return code, out.getvalue(), err.getvalue(), took

    def test_gives_up_with_75_and_closes_the_socket(self):
        host = self.start_host(None)
        code, out, err, took = self.run_client(host)
        self.assertEqual((code, out, err), (75, "", self.BUSY))
        self.assertLess(took, 12)
        self.assertGreaterEqual(took, 1.0)
        self.assertTrue(host.closed.wait(3), "the host should see the socket close")

    def test_an_answer_before_the_limit_prints_normally(self):
        host = self.start_host(0.4)
        code, out, err, _ = self.run_client(host)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("hello", out)

    def test_wait_limit_falls_back_on_junk(self):
        for value in ("junk", "", "4", "591", "-5", "1.5"):
            self.assertEqual(client.wait_limit({"PBA_BROWSER_WAIT_SECONDS": value}), 100, value)
        self.assertEqual(client.wait_limit({}), 100)
        self.assertEqual(client.wait_limit({"PBA_BROWSER_WAIT_SECONDS": "5"}), 5)
        self.assertEqual(client.wait_limit({"PBA_BROWSER_WAIT_SECONDS": "8"}), 8)
        self.assertEqual(client.wait_limit({"PBA_BROWSER_WAIT_SECONDS": "590"}), 590)
        self.assertEqual(client.wait_limit({"PBA_BROWSER_WAIT_TEST_SECONDS": "0.5"}), 0.5)


class StartedCall(unittest.TestCase):
    """The host writes one TAB when it admits a call that waited (docs/BROWSER.md): from then on the call runs, and the client's wait limit no longer applies."""

    ANSWER = (json.dumps({"ok": True, "title": "T", "url": "u", "text": "hello"}) + "\n").encode()

    def serve(self, script):
        """A host that reads the request, runs `script(conn)` on it and closes. Returns (socket path, host state)."""
        host = FakeHost(None, start=False)
        self.addCleanup(host.close)
        host.conn = None

        def run():
            conn, _ = host.server.accept()
            host.conn = conn
            with conn:
                data = b""
                while not data.endswith(b"\n"):
                    data += conn.recv(4096)
                try:
                    script(conn)
                except OSError:
                    pass

        host.thread = threading.Thread(target=run, daemon=True)
        host.thread.start()
        return host

    def run_client(self, host, patches=None):
        out, err = io.StringIO(), io.StringIO()
        env = {"PBA_BROWSER_SOCKET": host.path, "PBA_BROWSER_WAIT_SECONDS": "10", "PBA_BROWSER_WAIT_TEST_SECONDS": "1.0"}
        with unittest.mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            started = time.monotonic()
            if patches:
                with patches:
                    code = client.main(["text"])
            else:
                code = client.main(["text"])
            took = time.monotonic() - started
        return code, out.getvalue(), err.getvalue(), took

    def test_keeps_waiting_after_a_tab_past_the_limit(self):
        def script(conn):
            conn.sendall(b" ")
            time.sleep(0.3)
            conn.sendall(b"\t")  # admitted: the command runs, and takes longer than the client's 1 s limit
            time.sleep(2.0)
            conn.sendall(self.ANSWER)

        code, out, err, took = self.run_client(self.serve(script))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("hello", out)
        self.assertGreaterEqual(took, 2.0)

    def test_a_tab_in_the_final_read_prevents_exit_75(self):
        host = None
        calls = []

        def clock():
            calls.append(1)
            if len(calls) == 2:  # the limit check of the second loop: the TAB is written just before the limit is found reached
                host.conn.sendall(b"\t")
                tab_sent.set()
            return 0.0 if len(calls) < 2 else 100.0

        tab_sent = threading.Event()

        def script(conn):
            conn.sendall(b" ")
            tab_sent.wait(5)
            time.sleep(0.2)
            conn.sendall(self.ANSWER)

        host = self.serve(script)
        fake_time = types.SimpleNamespace(monotonic=clock, strftime=time.strftime)
        code, out, err, _ = self.run_client(host, unittest.mock.patch.object(client, "time", fake_time))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("hello", out)

    def test_nothing_in_the_final_read_exits_75_and_shuts_the_host_out(self):
        mine, theirs = socket.socketpair()
        self.addCleanup(mine.close)
        self.addCleanup(theirs.close)
        with self.assertRaises(client.PageBusy):
            client._limit_reached(mine)
        with self.assertRaises(OSError):  # the host's TAB after the client gave up: EPIPE, so the host drops the call
            theirs.sendall(b"\t")

    def test_a_tab_queued_before_the_final_read_is_returned(self):
        mine, theirs = socket.socketpair()
        self.addCleanup(mine.close)
        self.addCleanup(theirs.close)
        theirs.sendall(b"\t")
        self.assertEqual(client._limit_reached(mine), b"\t")

    def test_a_tab_between_the_look_and_the_shutdown_is_not_reported_as_nothing_done(self):
        mine, theirs = socket.socketpair()
        self.addCleanup(mine.close)
        self.addCleanup(theirs.close)

        class Racy:
            """The host's TAB lands right after the first non-blocking look found nothing."""

            def __init__(self):
                self.first = True

            def settimeout(self, value):
                mine.settimeout(value)

            def recv(self, size):
                if self.first:
                    self.first = False
                    theirs.sendall(b"\t")
                    raise BlockingIOError()
                return mine.recv(size)

            def shutdown(self, how):
                mine.shutdown(how)

        with self.assertRaises(OSError) as raised:
            client._limit_reached(Racy())
        self.assertNotIsInstance(raised.exception, client.PageBusy)


import unittest.mock  # noqa: E402

if __name__ == "__main__":
    unittest.main()
