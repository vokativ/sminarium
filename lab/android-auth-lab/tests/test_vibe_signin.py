"""vibe_signin.py on the workstation: a fake job server over real HTTP (the routes and answers of docs/JOB_API.md `/v1/logins`), the adb
calls replaced. Nothing touches a device and no sign-in is made.

Not covered, on purpose: that the real app's job server answers like this one (tests/test_logins.py runs the real LoginFlows over a
scripted harness; the tablet run waits for the owner), that `am start` brings the server up, that Mistral's server accepts the link.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import contextlib
import http.server
import io
import json
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import vibe_signin as vs  # noqa: E402

LINK = "https://console.example/vibe/sign-in/0123abcd"
TOKEN = "ab" * 32
DIGEST = "cd" * 32


class FakeServer(http.server.ThreadingHTTPServer):
    def __init__(self, steps, accounts, harnesses=None, busy=False, token=TOKEN):
        super().__init__(("127.0.0.1", 0), Handler)
        self.steps, self.accounts, self.busy, self.token = list(steps), accounts, busy, token
        self.harnesses = {"vibe": "3.0.4"} if harnesses is None else harnesses
        self.calls, self.polls = [], 0
        threading.Thread(target=self.serve_forever, daemon=True).start()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_any(self, method):
        server = self.server
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        if self.headers.get("Authorization") != "Bearer " + server.token:
            return self.reply(401, {"error": "unauthorized"})
        server.calls.append((method, self.path, body))
        if self.path == "/v1/health":
            return self.reply(200, {"harnesses": server.harnesses})
        if self.path == "/v1/accounts":
            return self.reply(200, {"accounts": [{"harness": "vibe", "provider": None, "state": server.accounts["state"], "checked": 1}]})
        if (method, self.path) == ("POST", "/v1/logins"):
            if server.busy:
                return self.reply(409, {"error": "another sign-in or job is running", "busy": "job"})
            return self.reply(201, {"id": "0123456789abcdef"})
        if self.path == "/v1/logins/0123456789abcdef" and method == "GET":
            server.polls += 1
            step = server.steps[min(server.polls - 1, len(server.steps) - 1)]
            if step["state"] == "done":
                server.accounts["state"] = "signed_in"
            return self.reply(200, step)
        if self.path == "/v1/logins/0123456789abcdef/cancel":
            return self.reply(200, {"state": "cancelled"})
        return self.reply(404, {"error": "no such route"})

    def do_GET(self):
        self.handle_any("GET")

    def do_POST(self):
        self.handle_any("POST")


WAITING = {"state": "waiting", "mode": "open_link", "link": LINK, "code": None, "needs_input": False, "message": "Open the link."}
FINISHING = {"state": "finishing", "mode": "open_link", "link": LINK, "code": None, "needs_input": False, "message": "Checking."}
DONE = {"state": "done", "mode": "open_link", "link": LINK, "code": None, "needs_input": False, "message": "Signed in."}
FAILED = {"state": "failed", "mode": "open_link", "link": LINK, "code": None, "needs_input": False, "message": "The sign-in did not work."}


class SignInTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = pathlib.Path(self.directory.name)
        self.token_file = self.root / "token"
        self.token_file.write_text(TOKEN + "\n")
        self.output = self.root / "out.jsonl"
        self.said = []
        self.servers = []
        for patcher in (mock.patch.object(vs, "POLL_SECONDS", 0.01),
                        mock.patch.object(vs.rc, "adb", side_effect=self.fake_adb),
                        mock.patch.object(vs, "wake"),
                        mock.patch.dict(vs.os.environ, {"TABLET_LOCK_HELD": "1", "ANDROID_SERIAL": "TABLETSERIAL"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def fake_adb(self, serial, *args, **keywords):
        self.assertIn(serial, ("TABLETSERIAL", "emulator-5554"))
        if args[:3] == ("shell", "pm", "path"):
            return "package:/data/app/x/base.apk\n"
        if args[:2] == ("shell", "sha256sum"):
            return DIGEST + "  /data/app/x/base.apk\n"
        return ""

    def server(self, steps, state="signed_out", **keywords):
        server = FakeServer(steps, {"state": state}, **keywords)
        self.servers.append(server)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        return server

    def run_main(self, server, *extra, opener=None):
        url = f"http://127.0.0.1:{server.server_address[1]}"
        with mock.patch.object(vs.subprocess, "run") as run, contextlib.redirect_stderr(io.StringIO()):
            code = vs.main(["--url", url, "--token-file", str(self.token_file), "--output", str(self.output), *extra], say=self.said.append)
        return code, run

    def row(self):
        return json.loads(self.output.read_text().splitlines()[-1])

    def test_the_link_is_shown_once_to_the_owner_only_and_the_run_ends_when_signed_in(self):
        server = self.server([WAITING, WAITING, FINISHING, DONE])
        code, run = self.run_main(server)
        self.assertEqual(code, 0)
        self.assertEqual([line for line in self.said if LINK in line], [LINK])  # once
        self.assertNotIn(TOKEN, "\n".join(self.said))
        self.assertEqual(server.calls[[c[:2] for c in server.calls].index(("POST", "/v1/logins"))][2],
                         {"harness": "vibe", "provider": None, "action": "login"})
        row = self.row()
        self.assertEqual((row["result"], row["login_end"], row["account_before"], row["account_after"], row["apk_sha256"]),
                         ("PASS", "done", "signed_out", "signed_in", DIGEST))
        self.assertNotIn("link", row)
        self.assertNotIn(LINK, self.output.read_text())
        self.assertNotIn(TOKEN, self.output.read_text())
        run.assert_not_called()  # no browser without --open

    def test_open_hands_the_https_link_to_the_workstations_browser(self):
        server = self.server([WAITING, DONE])
        code, run = self.run_main(server, "--open")
        self.assertEqual(code, 0)
        run.assert_called_once_with(["xdg-open", LINK], check=False)

    def test_a_failed_login_is_a_fail_with_the_servers_own_sentence(self):
        server = self.server([WAITING, FAILED])
        code, _ = self.run_main(server)
        self.assertEqual(code, 1)
        self.assertEqual((self.row()["result"], self.row()["login_end"], self.row()["account_after"]), ("FAIL", "failed", "signed_out"))
        self.assertIn("Sign-in ended: failed. The sign-in did not work.", self.said)

    def test_an_account_that_is_already_signed_in_starts_no_login(self):
        server = self.server([DONE], state="signed_in")
        code, _ = self.run_main(server)
        self.assertEqual(code, 0)
        self.assertNotIn(("POST", "/v1/logins"), [c[:2] for c in server.calls])
        again = self.server([WAITING, DONE], state="signed_in")
        self.assertEqual(self.run_main(again, "--again")[0], 0)
        self.assertIn(("POST", "/v1/logins"), [c[:2] for c in again.calls])

    def test_check_looks_but_signs_nothing_in(self):
        server = self.server([WAITING])
        code, _ = self.run_main(server, "--check")
        self.assertEqual(code, 0)
        self.assertNotIn("POST", [c[0] for c in server.calls])
        self.assertIn("Ready: job server answers, build has Vibe 3.0.4, account state: signed_out.", self.said)

    def test_a_build_without_vibe_is_refused_before_anything_is_started(self):
        server = self.server([WAITING], harnesses={"codex": "0.163.0"})
        code, _ = self.run_main(server)
        self.assertEqual(code, 2)
        self.assertNotIn("POST", [c[0] for c in server.calls])
        self.assertEqual(self.row()["error"], "build without vibe")

    def test_a_busy_tablet_is_exit_3_and_nothing_is_left_running(self):
        server = self.server([WAITING], busy=True)
        code, _ = self.run_main(server)
        self.assertEqual(code, 3)
        self.assertEqual(self.row()["error"], "busy")

    def test_an_interrupt_cancels_the_login(self):
        server = self.server([WAITING])
        with mock.patch.object(vs.time, "sleep", side_effect=KeyboardInterrupt):
            code, _ = self.run_main(server)
        self.assertEqual(code, 130)
        self.assertIn(("POST", "/v1/logins/0123456789abcdef/cancel"), [c[:2] for c in server.calls])

    def test_a_link_that_is_not_https_is_never_shown_and_cancels_the_login(self):
        server = self.server([{**WAITING, "link": "http://console.example/x"}])
        code, run = self.run_main(server, "--open")
        self.assertEqual(code, 2)
        self.assertFalse([line for line in self.said if "console.example" in line])
        run.assert_not_called()
        self.assertIn(("POST", "/v1/logins/0123456789abcdef/cancel"), [c[:2] for c in server.calls])

    def test_a_token_from_an_earlier_install_is_read_again_from_the_device_once(self):
        server = self.server([WAITING, DONE])
        self.token_file.write_text("00" * 32 + "\n")

        def fetch(serial, token_file):
            pathlib.Path(token_file).write_text(TOKEN + "\n")
        with mock.patch.object(vs, "fetch_token", side_effect=fetch) as fetched:
            code, _ = self.run_main(server)
        self.assertEqual(code, 0)
        fetched.assert_called_once()
        self.assertNotIn(TOKEN, "\n".join(self.said))

    def test_the_lock_is_required_for_a_real_tablet_but_not_for_an_emulator(self):
        with mock.patch.dict(vs.os.environ, clear=False):
            vs.os.environ.pop("TABLET_LOCK_HELD")
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                vs.main(["--check"])
            with mock.patch.object(vs, "start_server", side_effect=vs.rc.AdbError("no emulator here")):
                self.assertEqual(vs.main(["--serial", "emulator-5554", "--check"], say=self.said.append), 2)
        self.assertIn("Not usable: no emulator here", self.said)


if __name__ == "__main__":
    unittest.main()
