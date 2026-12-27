"""The sign-in API (docs/PHONE_CLIENT.md section 5; src/LoginFlows.java behind JobServer's /v1/accounts and /v1/logins) on
the workstation: JobServer and LoginFlows as the app has them, with tests/StubLogins.java, a scripted fake harness, in place of
SessionRunner. No harness, no account, no quota, no device. Evidence label: [ws] (docs/TESTING.md).

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

What it checks (PHONE_CLIENT.md section 7.3, P2):
  * the state machine starting -> waiting -> finishing -> done, for a paste flow and a device-code flow, with the status
    check that confirms a login, and the account cache that /v1/accounts reads;
  * input refused outside `waiting` (and for device-code flows), validated, never echoed;
  * a second sign-in is 409, with who holds the device; a job and a sign-in never run at once;
  * cancel (the processes are gone, the next sign-in starts) and the time limit (timed_out);
  * failures end in one of a few fixed sentences; the harness's own screen text is in no reply;
  * security: a pasted sentinel is in ZERO replies, errors or health fields, whatever the script echoes, and after the paste
    the link and code stop updating so an echo cannot come back as a "link" or "code";
  * the echo test of section 5.4(b): which private session files hold the sentinel, listed in the output below.
  * the accounts cache on the device: it survives a restart (after a login and after a status check), a missing or damaged
    file or a bad entry loads as unknown without an error, a job that ended well marks its harness signed in, and the file
    holds only harness, provider, state and checked (never a pasted text, link or harness output).

The scripted harness (StubLogins) keeps the files SessionRunner keeps (input, output.log, screen.txt, status.json) and runs the
app's own Redactor, but it is not SessionRunner: what the real files hold on the tablet is not measured here.
"""
import http.client
import json
import os
import pathlib
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_jobserver import BIN, JAR, LAB, HERE, Server

FIELDS = ["id", "harness", "provider", "action", "state", "mode", "link", "links", "code", "needs_input", "message", "started", "expires"]
SENTENCES = [
    r"Starting the sign-in for [A-Za-z ]+\.",
    r"Open the link, enter the code and approve the sign-in\. Waiting for you, \d+ minutes? left\.",
    r"Open the link and approve the sign-in\. Copy the code the page shows and paste it here\. Waiting for you, \d+ minutes? left\.",
    r"Open the link and approve the sign-in\. The page then ends on an address that starts with http://(?:localhost|127\.0\.0\.1:1455): "
    r"copy that whole address and paste it here\. Waiting for you, \d+ minutes? left\.",
    r"Finishing the sign-in for [A-Za-z ]+\.",
    r"Checking that the sign-in worked\.",
    r"Signed in\.",
    r"Signed in\. This app cannot check this sign-in yet, so its state shows as unknown until a task has run\.",
    r"Not signed in\.",
    r"Sign-in did not finish\. Try again\.",
    r"The code expired\. Start again\.",
    r"The spare phone or tablet could not open its sign-in store, so nothing was changed\.",
    r"The sign-in finished, but the spare phone or tablet could not check it\. Check again from the account list\.",
    r"Sign-in cancelled\.",
    r"The time ran out\. Start again\.",
    r"The sign-in did not start in time, so it was stopped\. Start again\.",
]
LINK = "https://auth.example.test/oauth/authorize?state=abc123"


def merge(first, second):
    """Two runs of distinct states joined; the second starts where the first stopped."""
    return first + (second[1:] if second[:1] == first[-1:] else second)


def sentinel(prefix="SENT"):
    return f"{prefix}-{secrets.token_hex(12)}"


@unittest.skipUnless(BIN and JAR, "needs JDK 17 and the SDK's android-36 android.jar")
class LoginsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = pathlib.Path(tempfile.mkdtemp(prefix="logins-classes-"))
        # The server and LoginFlows with the auth lab's own javac flags (plain Java 8, as the app compiles them); Redactor is
        # the app's own, which the scripted harness runs its output through. The stubs with JDK 17.
        src = LAB / "src"
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "-source", "8", "-target", "8", "-Xlint:-options", "-nowarn",
                        "-bootclasspath", JAR, "-d", cls.build, src / "JobServer.java", src / "HarnessModules.java", src / "Json.java", src / "Wire.java", src / "LoginFlows.java", src / "Redactor.java",
                        src / "LoginLinkChannel.java", src / "AgyLogin.java", src / "PasteShape.java"], check=True)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "17", "-cp", cls.build, "-d", cls.build,
                        HERE / "StubJobRunner.java", HERE / "StubLogins.java", HERE / "AccountsProbe.java"], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.build, ignore_errors=True)

    # --- harness ------------------------------------------------------------------------------------------------

    def start(self, seconds=None, logins=True, start_seconds=None):
        self.scripts = pathlib.Path(tempfile.mkdtemp(prefix="login-scripts-"))
        self.addCleanup(shutil.rmtree, self.scripts, True)
        extra = ["--logins", str(self.scripts)] + (["--login-seconds", str(seconds)] if seconds else []) + (["--start-seconds", str(start_seconds)] if start_seconds else []) if logins else []
        self.server = Server(self.build, extra=extra)
        self.addCleanup(self.server.close)
        self.token = self.server.token_file.read_text()
        self.seen = []  # every reply, byte for byte, status line and headers included
        self.sent = []

    def call(self, method, path, body=None, raw=None, auth=True):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=30)
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        headers = {"Authorization": "Bearer " + self.token} if auth else {}
        if data is not None:
            headers["Content-Type"] = "application/json"
        try:
            connection.request(method, path, body=data, headers=headers)
            reply = connection.getresponse()
            content = reply.read()
            head = f"{reply.status} {reply.reason}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in reply.getheaders())
            self.seen.append(head.encode() + b"\r\n" + content)
            return reply.status, (json.loads(content) if content else None)
        finally:
            connection.close()

    def script(self, harness, action, body):
        path = self.scripts / f"{harness}.{action}.sh"
        path.write_text(body)
        return path

    def begin(self, harness="claude", provider=None, action=None, expect=201):
        body = {"harness": harness, "provider": provider}
        if action:
            body["action"] = action
        status, reply = self.call("POST", "/v1/logins", body)
        self.assertEqual(status, expect, reply)
        return reply["id"] if expect == 201 else reply

    def get(self, login):
        status, reply = self.call("GET", f"/v1/logins/{login}")
        self.assertEqual(status, 200, reply)
        return reply

    def until(self, login, states, limit=60):
        """Polls until the sign-in is in one of `states`; returns (reply, the distinct states seen on the way)."""
        seen, end = [], time.time() + limit
        while time.time() < end:
            reply = self.get(login)
            if not seen or seen[-1] != reply["state"]:
                seen.append(reply["state"])
            if reply["state"] in states:
                return reply, seen
            time.sleep(0.05)
        self.fail(f"never reached {states}; saw {seen}")

    # A wait is a ceiling, never a timing claim, and a state that a test inspects is held by a gate the test opens (an event), not by a
    # sleep that is hoped to be long enough: both went wrong when several workstation runs shared the CPUs (4 November 2026).

    def until_reply(self, login, ready, what, limit=60):
        """Polls until ready(reply) holds; returns that reply."""
        end, reply = time.time() + limit, None
        while time.time() < end:
            reply = self.get(login)
            if ready(reply):
                return reply
            time.sleep(0.05)
        self.fail(f"never saw {what}; the last reply was {reply}")

    def until_true(self, condition, what, limit=60):
        end = time.time() + limit
        while time.time() < end:
            if condition():
                return
            time.sleep(0.05)
        self.fail(f"never saw {what}")

    def hold(self, name):
        """Shell lines for a fake harness: wait here until the test opens gate `name`."""
        return f"while [ ! -e '{self.scripts / ('gate-' + name)}' ]; do sleep 0.1; done\n"

    def open_gate(self, name):
        (self.scripts / f"gate-{name}").touch()

    def long_sleep(self):
        """A `sleep` length no other process has: pgrep -f matches the whole machine, and the other workstation runs sleep the same fixed numbers."""
        return f"6000.{secrets.randbelow(10**9):09d}"

    def sleeping(self, length):
        return subprocess.run(["pgrep", "-f", "--", f"sleep {re.escape(length)}"], capture_output=True).returncode == 0

    def until_sleeping(self, length):
        self.until_true(lambda: self.sleeping(length), "the fake harness running its sleep")

    def until_gone(self, length):
        """The sleep is gone. SIGKILL is asynchronous: under load a killed process can outlive the reply by a moment."""
        self.until_true(lambda: not self.sleeping(length), "the fake harness's sleep gone (a process survived)")

    def session_dir(self, suffix):
        return [p for p in (self.server.dir / "logins").iterdir() if p.name.endswith("-" + suffix)][0]

    def account(self, harness):
        status, reply = self.call("GET", "/v1/accounts")
        self.assertEqual(status, 200)
        return [a for a in reply["accounts"] if a["harness"] == harness][0]

    def check_reply(self, reply):
        self.assertEqual(list(reply), FIELDS)
        self.assertNotIn("attachments", reply)
        self.assertTrue(any(re.fullmatch(pattern, reply["message"]) for pattern in SENTENCES), reply["message"])

    def never_seen(self, *secrets_):
        """Zero replies hold any of the strings (as sent, in other cases, percent-encoded or in base64)."""
        import base64
        import urllib.parse
        for text in secrets_:
            forms = {text, text.lower(), text.upper(), urllib.parse.quote(text, safe=""), base64.b64encode(text.encode()).decode().rstrip("=")}
            for form in forms:
                for reply in self.seen:
                    self.assertNotIn(form.encode(), reply, f"{text!r} (as {form!r}) is in an API reply")

    # --- accounts, routes, shape ----------------------------------------------------------------------------------

    def test_accounts_is_a_cache_that_starts_nothing(self):
        self.start()
        status, reply = self.call("GET", "/v1/accounts")
        self.assertEqual(status, 200)
        self.assertEqual(list(reply), ["accounts"])
        self.assertEqual([a["harness"] for a in reply["accounts"]], ["codex", "claude", "agy", "pi", "vibe"], "OMP is paused (HarnessModules.PAUSED): no account row")
        for entry in reply["accounts"]:
            self.assertEqual(entry, {"harness": entry["harness"], "provider": None, "state": "unknown", "checked": None})
        self.assertFalse((self.server.dir / "logins").exists(), "GET /v1/accounts started a session")
        self.assertEqual(self.call("POST", "/v1/accounts", {})[0], 404)

    def test_without_logins_the_routes_are_404_like_agentd(self):
        self.start(logins=False)
        login = "0123456789abcdef"
        for method, path in (("GET", "/v1/accounts"), ("POST", "/v1/logins"), ("GET", f"/v1/logins/{login}"),
                             ("POST", f"/v1/logins/{login}/input"), ("POST", f"/v1/logins/{login}/cancel")):
            self.assertEqual(self.call(method, path, {"harness": "codex", "text": "x"})[0], 404, (method, path))

    def test_routes_need_the_token(self):
        self.start()
        login = "0123456789abcdef"
        for method, path in (("GET", "/v1/accounts"), ("POST", "/v1/logins"), ("GET", f"/v1/logins/{login}"),
                             ("POST", f"/v1/logins/{login}/input"), ("POST", f"/v1/logins/{login}/cancel")):
            self.assertEqual(self.call(method, path, {"harness": "codex"}, auth=False)[0], 401, (method, path))

    def test_start_validation_and_unknown_ids(self):
        self.start()
        for body in ({"harness": "nope"}, {}, {"harness": 7}, {"harness": "claude", "action": "logout"},
                     {"harness": "claude", "action": 5}, {"harness": "pi"}, {"harness": "omp", "action": "login"},
                     {"harness": "pi", "provider": "OpenAI!"}, {"harness": "pi", "provider": 5},
                     {"harness": "agy", "action": "status"}):
            status, reply = self.call("POST", "/v1/logins", body)
            self.assertEqual(status, 400, body)
            self.assertEqual(list(reply), ["error"], body)
        self.assertEqual(self.call("POST", "/v1/logins", raw=b"[1]")[0], 400)
        self.assertEqual(self.call("POST", "/v1/logins", raw=b"{not json")[0], 400)
        for path in ("/v1/logins/0123456789abcdef", "/v1/logins/0123456789abcde", "/v1/logins/ZZZZZZZZZZZZZZZZ"):
            self.assertEqual(self.call("GET", path)[0], 404, path)
        for tail in ("input", "cancel"):
            self.assertEqual(self.call("POST", f"/v1/logins/0123456789abcdef/{tail}", {"text": "x"})[0], 404, tail)
        self.assertEqual(self.call("GET", "/v1/logins")[0], 404)
        self.assertFalse((self.server.dir / "logins").exists(), "a refused request started a session")

    # --- the state machine ----------------------------------------------------------------------------------------

    def test_paste_flow_reaches_done_through_every_state(self):
        self.start()
        self.script("claude", "login", f"{self.hold('link')}echo 'Open {LINK} to sign in'\nread code\n{self.hold('end')}exit 0\n")
        self.script("claude", "status", f"{self.hold('end')}exit 0\n")
        login = self.begin("claude")
        self.assertRegex(login, r"[0-9a-f]{16}")
        first = self.get(login)
        self.check_reply(first)
        self.assertEqual((first["state"], first["mode"], first["needs_input"], first["link"], first["code"]), ("starting", "paste_code", False, None, None))
        self.assertEqual((first["harness"], first["provider"], first["action"], first["links"]), ("claude", None, "login", []))
        self.assertAlmostEqual(first["expires"] - first["started"], 1200, delta=1)
        self.open_gate("link")  # until now the harness has printed nothing, whatever the load
        waiting, seen = self.until(login, ["waiting"])
        self.check_reply(waiting)
        self.assertEqual((waiting["needs_input"], waiting["link"], waiting["links"], waiting["code"]), (True, LINK, [LINK], None))
        self.assertIn("paste it here", waiting["message"])
        self.assertEqual(self.account("claude")["state"], "unknown", "the cache moved before the check")
        paste = sentinel("CODE")
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/input", {"text": paste}), (200, {"id": login, "state": "finishing"}))
        finishing = self.get(login)
        self.check_reply(finishing)
        self.assertEqual((finishing["state"], finishing["needs_input"]), ("finishing", False))
        self.open_gate("end")  # until now the paste's harness and its check were held, so the state could only be finishing
        done, more = self.until(login, ["done"])
        self.check_reply(done)
        self.assertEqual(merge(merge(merge([first["state"]], seen), [finishing["state"]]), more), ["starting", "waiting", "finishing", "done"])
        self.assertEqual((done["message"], done["link"], done["links"], done["code"], done["needs_input"]), ("Signed in.", None, [], None, False))
        account = self.account("claude")
        self.assertEqual(account["state"], "signed_in")
        self.assertAlmostEqual(account["checked"], time.time(), delta=60)
        self.assertEqual(self.account("codex")["state"], "unknown")
        self.never_seen(paste)

    def test_states_are_seen_in_order(self):
        self.start()
        self.script("claude", "login", f"{self.hold('link')}echo '{LINK}'\nread code\n{self.hold('end')}")
        self.script("claude", "status", self.hold("check"))
        login = self.begin("claude")
        order = [self.get(login)["state"]]  # the harness is held at the gate "link": nothing printed yet
        self.open_gate("link")
        end = time.time() + 60
        pasted = False
        while order[-1] != "done" and time.time() < end:
            reply = self.get(login)
            if reply["state"] != order[-1]:
                order.append(reply["state"])
            if reply["state"] == "waiting" and not pasted:
                pasted = True
                self.assertEqual(self.call("POST", f"/v1/logins/{login}/input", {"text": "abc"})[0], 200)
                self.open_gate("end")
            if reply["state"] == "finishing":
                self.open_gate("check")  # the check is held until finishing has been seen
            time.sleep(0.05)
        self.assertEqual(order, ["starting", "waiting", "finishing", "done"])

    def test_device_code_flow_needs_nothing_pasted(self):
        self.start()
        self.script("codex", "login", f"{self.hold('link')}echo 'Open {LINK}'\necho 'Enter code ABCD-EFGH5'\n{self.hold('end')}exit 0\n")
        self.script("codex", "status", f"{self.hold('check')}exit 0\n")
        login = self.begin("codex")
        first = self.get(login)["state"]  # held at the gate "link": nothing printed yet
        self.open_gate("link")
        waiting, seen = self.until(login, ["waiting"])
        # `waiting` can show after the link alone; the device code is the next line
        waiting = self.until_reply(login, lambda reply: reply["code"] is not None, "the device code")
        self.check_reply(waiting)
        self.assertEqual((waiting["mode"], waiting["needs_input"], waiting["link"], waiting["code"]), ("device_code", False, LINK, "ABCD-EFGH5"))
        self.assertIn("enter the code", waiting["message"])
        status, reply = self.call("POST", f"/v1/logins/{login}/input", {"text": "123456"})
        self.assertEqual(status, 409, reply)
        self.assertEqual(reply["state"], "waiting")
        self.open_gate("end")
        finishing, more = self.until(login, ["finishing"])
        self.open_gate("check")  # the check is held until finishing has been seen
        done, last = self.until(login, ["done"])
        self.assertEqual(merge(merge(merge([first], seen), more), last), ["starting", "waiting", "finishing", "done"])
        self.assertEqual(self.account("codex")["state"], "signed_in")

    def test_omp_is_paused_and_pi_is_paste_url_and_keeps_its_provider(self):
        self.start()
        status, reply = self.call("POST", "/v1/logins", {"harness": "omp", "provider": "openai-codex"})
        self.assertEqual((status, reply), (400, {"error": "OMP is paused for now"}))
        marker = self.scripts / "provider.txt"
        self.script("pi", "login", f"echo \"$LOGIN_PROVIDER $LOGIN_ACTION\" > '{marker}'\necho '{LINK}'\nread url\nexit 0\n")
        self.script("pi", "status", "exit 0\n")
        login = self.begin("pi", provider="openai-codex")
        waiting, _ = self.until(login, ["waiting"])
        self.assertEqual((waiting["mode"], waiting["provider"], waiting["needs_input"]), ("paste_url", "openai-codex", True))
        self.assertIn("http://127.0.0.1:1455", waiting["message"])
        self.assertEqual(marker.read_text().strip(), "openai-codex login")
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/input", {"text": "http://localhost:1455/auth/callback?code=zzz&state=q"})[0], 200)
        self.until(login, ["done"])
        self.assertEqual(self.account("pi")["provider"], "openai-codex")

    def test_vibe_is_an_open_link_that_takes_no_input_and_ends_by_itself(self):
        self.start()
        self.script("vibe", "login", f"echo '{LINK}'\n{self.hold('end')}exit 0\n")
        self.script("vibe", "status", "exit 0\n")
        login = self.begin("vibe")
        waiting, seen = self.until(login, ["waiting"])
        self.assertEqual((waiting["mode"], waiting["provider"], waiting["needs_input"], waiting["code"]), ("open_link", None, False, None))
        self.assertEqual(waiting["link"], LINK)
        status, reply = self.call("POST", f"/v1/logins/{login}/input", {"text": "123456"})
        self.assertEqual(status, 409, reply)
        self.open_gate("end")
        done, more = self.until(login, ["done"])
        self.assertIn("done", merge(seen, more))
        self.assertEqual(self.account("vibe")["state"], "signed_in")

    # --- the structured link channel (Mistral Vibe; tests/test_login_link_channel.py has the file shapes on a JVM) -------------------

    TOKEN_VALUE = "0123456789abcdef0123456789abcdef"
    CHANNEL_LINK = f"https://login.mistral.test/vibe/sign-in?process=abc123&complete_token={TOKEN_VALUE}&next=%2Fdone"

    def channel_script(self, payload, text="Open the sign-in link shown by the app.", also_print=None):
        """A vibe login that writes `payload` (a shell-quoted string) to the channel file, as vibe-login.py does (a temporary sibling, then a rename),
        creates the file self.written, prints, and holds at the gate "end"."""
        self.written = self.scripts / "channel-written"
        lines = ['F="$PHONEAGENT_LOGIN_LINK_FILE"', f"printf '%s' {payload} > \"$F.tmp\" && mv \"$F.tmp\" \"$F\"", f": > '{self.written}'"]
        if also_print:
            lines.append(f"echo '{also_print}'")
        lines += [f"echo '{text}'", "echo 'Waiting for the sign-in.'", self.hold("end").rstrip("\n"), "exit 0"]
        self.script("vibe", "login", "\n".join(lines) + "\n")
        self.script("vibe", "status", "exit 0\n")

    def channel_dir(self):
        return self.server.dir / "login-link"

    def until_empty(self, directory, limit=30):
        end = time.time() + limit
        while time.time() < end:
            if not directory.exists() or not os.listdir(directory):
                return
            time.sleep(0.05)
        self.fail(f"{directory} still holds {os.listdir(directory)}")

    def test_a_link_with_a_one_time_token_comes_through_the_channel_intact_and_the_text_files_never_hold_the_token(self):
        self.start()
        link = self.CHANNEL_LINK
        payload = "'" + json.dumps({"sign_in_url": link}) + "\n'"
        # the same link is also printed as text, as the harness used to: that copy goes through the redactor as it always did
        self.channel_script(payload, also_print=link)
        login = self.begin("vibe")
        waiting, _ = self.until(login, ["waiting"])
        self.assertEqual(waiting["link"], link, "the channel link carries the token whole")
        self.assertEqual(waiting["links"][0], link)
        # live record: exactly the channel link first, then what the redacted text showed (never the token)
        for printed in waiting["links"][1:]:
            self.assertNotIn(self.TOKEN_VALUE, printed)
        # the channel file was deleted as soon as it was read (the script is held at its gate)
        self.assertEqual(self.get(login)["state"], "waiting")
        self.until_empty(self.channel_dir())
        # no file of the session holds the token: the printed copy is masked as today, the channel link is only in memory
        session = [p for p in (self.server.dir / "logins").iterdir() if p.name.endswith("-vibe-login")][0]
        # the screen is written by the output pump, a little after the state turns "waiting": wait for it (a ceiling, not a timing claim; it came
        # late under the parallel workstation run on 4 November 2026), then check every file, so an empty screen cannot pass the token check
        end = time.time() + 30
        while time.time() < end and b"Open the sign-in link shown by the app." not in (session / "screen.txt").read_bytes():
            time.sleep(0.1)
        self.assertIn(b"Open the sign-in link shown by the app.", (session / "screen.txt").read_bytes())
        files = sorted(p.name for p in session.iterdir())
        self.assertEqual(files, ["input", "output.log", "screen.txt", "status.json"])
        for name in files:
            self.assertNotIn(self.TOKEN_VALUE.encode(), (session / name).read_bytes(), name)
            self.assertNotIn(b"complete_token=0123", (session / name).read_bytes(), name)
        status = json.loads((session / "status.json").read_text())
        self.assertNotIn(link, json.dumps(status))
        self.assertNotIn("sign_in_url", json.dumps(status))
        self.open_gate("end")
        done, _ = self.until(login, ["done"])
        self.assertIsNone(done["link"], "a login that is over shows no link")
        self.until_empty(self.channel_dir())
        for name in files:
            self.assertNotIn(self.TOKEN_VALUE.encode(), (session / name).read_bytes(), name)

    def begin_when_free(self, harness, limit=30):
        """begin(), retried while the previous session's gate is still held (a cancelled script ends a moment after the cancel)."""
        end = time.time() + limit
        while True:
            status, reply = self.call("POST", "/v1/logins", {"harness": harness, "provider": None})
            if status == 201 or time.time() > end:
                self.assertEqual(status, 201, reply)
                return reply["id"]
            time.sleep(0.1)

    def test_a_channel_file_of_the_wrong_shape_is_ignored_and_deleted(self):
        self.start()
        big = "https://login.mistral.test/?a=" + "A" * 5000
        shapes = {
            "http": '\'{"sign_in_url": "http://login.mistral.test/x"}\n\'',
            "bad json": "'{\"sign_in_url\": \"https://login.mistral.test/x\"\n'",
            "two lines": "'{\"sign_in_url\": \"https://login.mistral.test/1\"}\n{\"sign_in_url\": \"https://login.mistral.test/2\"}\n'",
            "too large": "'" + json.dumps({"sign_in_url": big}) + "\n'",
        }
        for name, payload in shapes.items():
            self.channel_script(payload, text="Waiting.")
            self.written.unlink(missing_ok=True)
            login = self.begin_when_free("vibe")
            # the script has put the file where the server looks and the server has read and deleted it: only then does "nothing came of it" mean anything
            self.until_true(self.written.exists, "the script to write the channel file")
            self.until_empty(self.channel_dir())
            end = time.time() + 1.5
            while time.time() < end:
                reply = self.get(login)
                self.assertIsNone(reply["link"], name)
                self.assertEqual(reply["state"], "starting", name)
                time.sleep(0.1)
            self.assertEqual(self.call("POST", f"/v1/logins/{login}/cancel"), (200, {"id": login, "state": "cancelled", "stopped": True}))

    def test_a_killed_login_leaves_no_channel_file_and_no_temporary_one(self):
        self.start()
        # the script has begun to write (the temporary file) and is stopped before it renames it
        length = self.long_sleep()
        self.script("vibe", "login", 'F="$PHONEAGENT_LOGIN_LINK_FILE"\nprintf \'%s\' \'{"sign_in_url": "https://login.mistral.test/x\' > "$F.tmp"\nsleep ' + length + "\n")
        login = self.begin("vibe")
        self.until_sleeping(length)  # the temporary file is written: the script is past its printf
        self.assertEqual(len(os.listdir(self.channel_dir())), 1, "the script never wrote its temporary file")
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/cancel"), (200, {"id": login, "state": "cancelled", "stopped": True}))
        self.until_empty(self.channel_dir())
        self.until_gone(length)

    def test_only_the_vibe_login_has_a_channel(self):
        self.start()
        self.script("claude", "login", 'echo "channel=${PHONEAGENT_LOGIN_LINK_FILE:-none}"\necho \'' + LINK + "'\nsleep 2\n")
        self.script("vibe", "status", 'echo "channel=${PHONEAGENT_LOGIN_LINK_FILE:-none}"\nexit 0\n')
        login = self.begin("claude")
        self.until(login, ["waiting"])
        self.assertFalse(self.channel_dir().exists() and os.listdir(self.channel_dir()))
        session = [p for p in (self.server.dir / "logins").iterdir() if p.name.endswith("-claude-login")][0]
        self.assertIn(b"channel=none", (session / "screen.txt").read_bytes())
        self.call("POST", f"/v1/logins/{login}/cancel")

    def test_pi_is_paste_url_and_checks_without_provider_for_status(self):
        self.start()
        marker = self.scripts / "provider.txt"
        self.script("pi", "status", f"echo \"[$LOGIN_PROVIDER]\" > '{marker}'\nexit 0\n")
        login = self.begin("pi", action="status")
        done, _ = self.until(login, ["done"])
        self.assertEqual((done["mode"], done["action"], done["message"]), ("paste_url", "status", "Signed in."))
        self.assertEqual(marker.read_text().strip(), "[]")
        self.assertEqual(self.account("pi")["state"], "signed_in")

    def test_pi_with_openai_is_paste_url_and_takes_the_address_the_browser_ends_on(self):
        """Issue #118, R2-20: Pi 1.4.0's ChatGPT login listens on 127.0.0.1:1455 on the device and asks for the final address too, so it is a paste flow,
        and its help text names that address."""
        self.start()
        self.script("pi", "login", f"echo '{LINK}'\nread url\nexit 0\n")
        self.script("pi", "status", "exit 0\n")
        login = self.begin("pi", provider="openai")
        waiting, _ = self.until(login, ["waiting"])
        self.assertEqual((waiting["mode"], waiting["provider"], waiting["needs_input"]), ("paste_url", "openai", True))
        self.assertIn("http://127.0.0.1:1455", waiting["message"])
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/input", {"text": "http://127.0.0.1:1455/auth/callback?code=zzz&state=q"})[0], 200)
        done, _ = self.until(login, ["done"])
        self.assertEqual((done["state"], self.account("pi")["provider"]), ("done", "openai"))

    def test_a_long_callback_address_reaches_pis_stdin_whole(self):
        """Owner, 12 November 2026 (item 1): OpenAI's callback was over 2048 characters on the Pi retest and the old cap refused it.
        An address flow takes it whole (only a 64 KiB safety limit); a code flow keeps its 2048 (test_input_only_while_waiting_and_valid)."""
        self.start()
        self.script("pi", "login", f"echo '{LINK}'\nIFS= read -r url\nprintf '%s' \"$url\" > got\nexit 0\n")
        self.script("pi", "status", "exit 0\n")
        login = self.begin("pi", provider="openai")
        self.until(login, ["waiting"])
        secret = sentinel("CODE")
        address = "http://127.0.0.1:1455/auth/callback?code=" + secret + "x" * 2900 + "&scope=openid&state=" + sentinel("STATE")
        self.assertGreater(len(address), 3000)
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/input", {"text": "x" * (64 * 1024 + 1)})[0], 400, "over the safety limit")
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/input", {"text": address})[0], 200)
        self.until(login, ["done"])
        self.assertEqual((self.session_dir("pi-login") / "got").read_text(), address, "Pi's stdin did not get the whole address")
        self.never_seen(secret)

    def test_pi_with_anthropic_is_paste_code_and_accepts_input(self):
        """Greptile review: Pi with anthropic provider uses paste_code mode and accepts input (the card is gone from the app, the API keeps it)."""
        self.start()
        self.script("pi", "login", f"echo '{LINK}'\nread code\necho \"got: $code\"\nexit 0\n")
        self.script("pi", "status", "exit 0\n")
        login = self.begin("pi", provider="anthropic")
        waiting, _ = self.until(login, ["waiting"])
        self.assertEqual((waiting["mode"], waiting["needs_input"]), ("paste_code", True))
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/input", {"text": "anthropic-pasted-code"})[0], 200)
        done, _ = self.until(login, ["done"])
        self.assertEqual(done["state"], "done")

    def test_status_action_reports_signed_out_as_a_result_not_a_failure(self):
        self.start()
        self.script("claude", "status", "echo 'Not logged in'\nexit 1\n")
        login = self.begin("claude", action="status")
        done, _ = self.until(login, ["done"])
        self.check_reply(done)
        self.assertEqual(done["message"], "Not signed in.")
        account = self.account("claude")
        self.assertEqual(account["state"], "signed_out")
        self.assertIsNotNone(account["checked"])

    def test_agy_has_no_status_so_its_account_stays_unknown(self):
        self.start()
        self.agy_script("exit 0\n")  # Antigravity's fake: only Enter (\r) submits the code
        login = self.begin("agy")
        waiting, _ = self.until(login, ["waiting"])
        self.assertEqual((waiting["mode"], waiting["needs_input"]), ("paste_code", True))
        self.call("POST", f"/v1/logins/{login}/input", {"text": "abc"})
        done, _ = self.until(login, ["done"])
        self.check_reply(done)
        self.assertIn("cannot check", done["message"])
        account = self.account("agy")
        self.assertEqual((account["harness"], account["provider"], account["state"]), ("agy", None, "unknown"))
        self.assertIsNotNone(account["checked"])

    # --- failures, with fixed sentences ---------------------------------------------------------------------------

    def test_failures_end_in_fixed_sentences(self):
        self.start()
        cases = [
            ("claude", f"echo '{LINK}'\nread code\necho 'oauth error: invalid_grant (secret detail)'\nexit 1\n", "Sign-in did not finish. Try again.", True),
            ("codex", f"echo '{LINK}'\necho 'code QWER-TYUI7'\nexit 1\n", "The code expired. Start again.", False),
            ("claude", "echo 'cannot open the keystore'\nexit 87\n", "The spare phone or tablet could not open its sign-in store, so nothing was changed.", False),
        ]
        for harness, body, sentence, paste in cases:
            with self.subTest(harness=harness, sentence=sentence):
                self.script(harness, "login", body)
                login = self.begin(harness)
                if paste:
                    self.until(login, ["waiting"])
                    self.call("POST", f"/v1/logins/{login}/input", {"text": "wrong"})
                failed, _ = self.until(login, ["failed"])
                self.check_reply(failed)
                self.assertEqual(failed["message"], sentence)
        self.never_seen("invalid_grant", "secret detail", "keystore")

    def test_login_that_the_status_check_does_not_confirm_is_failed_and_the_account_signed_out(self):
        self.start()
        self.script("codex", "login", f"echo '{LINK}'\necho 'ABCD-EFGH5'\nexit 0\n")
        self.script("codex", "status", "exit 1\n")
        login = self.begin("codex")
        failed, _ = self.until(login, ["failed", "done"])
        self.assertEqual((failed["state"], failed["message"]), ("failed", "Sign-in did not finish. Try again."))
        self.assertEqual(self.account("codex")["state"], "signed_out")

    def test_login_without_a_status_script_is_unchecked_not_done(self):
        self.start()
        self.script("codex", "login", f"echo '{LINK}'\necho 'ABCD-EFGH5'\nexit 0\n")  # no codex.status.sh: the check cannot start
        login = self.begin("codex")
        failed, _ = self.until(login, ["failed", "done"])
        self.assertEqual(failed["state"], "failed")
        self.assertIn("could not check it", failed["message"])
        self.assertEqual(self.account("codex")["state"], "unknown")

    # --- input rules ----------------------------------------------------------------------------------------------

    def test_input_only_while_waiting_and_valid(self):
        self.start()
        self.script("claude", "login", f"{self.hold('link')}echo '{LINK}'\nread code\n{self.hold('end')}")
        self.script("claude", "status", "exit 0\n")
        login = self.begin("claude")
        secret = sentinel()
        status, reply = self.call("POST", f"/v1/logins/{login}/input", {"text": secret})
        self.assertEqual((status, reply["state"]), (409, "starting"))
        self.open_gate("link")
        self.until(login, ["waiting"])
        bad = [({"text": 5}, "number"), ({}, "missing"), ({"text": ""}, "empty"), ({"text": "   \n"}, "blank"),
               ({"text": secret + "x" * 2048}, "too long"), ({"text": secret + "\nsecond line"}, "newline"),
               ({"text": secret + "\x07z"}, "control character"), ({"text": None}, "null")]
        for body, why in bad:
            status, reply = self.call("POST", f"/v1/logins/{login}/input", body)
            self.assertEqual(status, 400, why)
            self.assertEqual(list(reply), ["error"], why)
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/input", raw=b"[]")[0], 400)
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/input", raw=b"{" + secret.encode())[0], 400)
        self.assertEqual(self.get(login)["state"], "waiting", "a refused input moved the state")
        exact = secret + "y" * (2048 - len(secret))
        self.assertEqual(len(exact), 2048)
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/input", {"text": f"  {exact}  "})[0], 200, "2048 characters are allowed")
        status, reply = self.call("POST", f"/v1/logins/{login}/input", {"text": secret})
        self.assertEqual((status, reply["state"]), (409, "finishing"), "a second paste")
        self.open_gate("end")
        self.until(login, ["done"])
        status, reply = self.call("POST", f"/v1/logins/{login}/input", {"text": secret})
        self.assertEqual((status, reply["state"]), (409, "done"))
        self.never_seen(secret, exact[:40])

    def test_the_paste_reaches_the_harness_once_and_only_as_a_line(self):
        self.start()
        got = self.scripts / "got.txt"
        self.script("claude", "login", f"echo '{LINK}'\nread code\nprintf '%s' \"$code\" > '{got}'\n{self.hold('more')}more=$(timeout 2 head -n 1)\nprintf '[%s]' \"$more\" >> '{got}'\n")
        self.script("claude", "status", "exit 0\n")
        login = self.begin("claude")
        self.until(login, ["waiting"])
        self.call("POST", f"/v1/logins/{login}/input", {"text": "  4/abc-DEF_ghi#state  "})
        self.call("POST", f"/v1/logins/{login}/input", {"text": "second"})  # refused: the harness must not see it
        self.open_gate("more")  # the harness listens for a second line only now, after the refused one was sent
        self.until(login, ["done", "failed"])
        self.assertEqual(got.read_text(), "4/abc-DEF_ghi#state[]")

    # --- one at a time --------------------------------------------------------------------------------------------

    def test_second_login_is_409_and_a_job_waits_for_the_login(self):
        self.start()
        self.script("claude", "login", f"echo '{LINK}'\nread code\n")
        self.script("claude", "status", "exit 0\n")
        self.script("codex", "status", "exit 0\n")
        login = self.begin("claude")
        self.until(login, ["waiting"])
        status, reply = self.call("POST", "/v1/logins", {"harness": "codex", "action": "status"})
        self.assertEqual(status, 409)
        self.assertEqual(reply["busy"], "login")
        self.assertEqual(sorted(reply), ["busy", "error", "harness", "login"])
        self.assertEqual(reply["login"], login)
        self.assertEqual(self.call("POST", "/v1/logins", {"harness": "claude"})[0], 409, "the same harness twice")
        status, job = self.call("POST", "/v1/jobs", {"harness": "test-shell", "prompt": "echo hi"})
        self.assertEqual(status, 201)
        time.sleep(1.5)
        self.assertEqual(self.call("GET", f"/v1/jobs/{job['id']}")[1]["state"], "queued", "a job ran during a sign-in")
        self.call("POST", f"/v1/logins/{login}/cancel")
        end = time.time() + 60
        while time.time() < end and self.call("GET", f"/v1/jobs/{job['id']}")[1]["state"] != "exited":
            time.sleep(0.2)
        self.assertEqual(self.call("GET", f"/v1/jobs/{job['id']}")[1]["state"], "exited")

    def test_login_is_409_while_a_job_runs(self):
        self.start()
        self.script("codex", "status", "exit 0\n")
        status, job = self.call("POST", "/v1/jobs", {"harness": "test-shell", "prompt": self.hold("job")})
        self.assertEqual(status, 201)
        end = time.time() + 30
        while time.time() < end and self.call("GET", f"/v1/jobs/{job['id']}")[1]["state"] != "running":
            time.sleep(0.05)
        status, reply = self.call("POST", "/v1/logins", {"harness": "codex", "action": "status"})
        self.assertEqual((status, reply["busy"]), (409, "job"))
        self.assertIn("busy with a task", reply["error"])
        self.open_gate("job")
        end = time.time() + 60
        while time.time() < end and self.call("GET", f"/v1/jobs/{job['id']}")[1]["state"] != "exited":
            time.sleep(0.1)
        self.begin("codex", action="status")  # the device is free again

    def test_the_409_names_the_sign_in_and_cancelling_it_by_that_id_frees_the_device(self):
        """R3-02: the phone can stop a sign-in left open, so the 409 carries its route id, and nothing else of it (no link, no code, no text)."""
        self.start()
        self.script("claude", "login", f"echo '{LINK}'\nsleep {self.long_sleep()}\n")
        self.script("codex", "status", "exit 0\n")
        login = self.begin("claude")
        self.until(login, ["waiting"])
        status, reply = self.call("POST", "/v1/logins", {"harness": "codex", "action": "login"})
        self.assertEqual(status, 409)
        self.assertEqual(sorted(reply), ["busy", "error", "harness", "login"])
        self.assertEqual((reply["busy"], reply["login"]), ("login", login))
        self.assertNotIn(LINK.encode(), self.seen[-1], "the 409 carries the other sign-in's link")
        self.assertEqual(self.call("POST", f"/v1/logins/{reply['login']}/cancel")[1]["state"], "cancelled")
        self.begin("codex", action="status")  # the device is free again, so the phone's retry starts

    def test_a_task_409_has_no_login_id(self):
        self.start()
        self.script("codex", "login", "exit 0\n")
        self.script("codex", "status", "exit 0\n")
        status, job = self.call("POST", "/v1/jobs", {"harness": "test-shell", "prompt": self.hold("job")})
        self.assertEqual(status, 201)
        end = time.time() + 30
        while time.time() < end and self.call("GET", f"/v1/jobs/{job['id']}")[1]["state"] != "running":
            time.sleep(0.05)
        status, reply = self.call("POST", "/v1/logins", {"harness": "codex", "action": "login"})
        self.assertEqual((status, reply["busy"], sorted(reply)), (409, "job", ["busy", "error"]))
        self.open_gate("job")

    # --- Antigravity: the submit key and the sign-in that stays open (R3-01, R3-03) ------------------------------------

    AGY_READ = (
        'echo "Open https://accounts.google.com/o/oauth2/auth?state=abc to sign in"\n'
        'code=""\n'
        # A raw-mode TUI: Enter is a carriage return; a line feed is just another key, so only "\\r" ends the box (agy 1.4.12).
        'while IFS= read -r -s -n1 -d "" ch; do [ "$ch" = $\'\\r\' ] && break; code="$code$ch"; done\n'
        'printf "%s" "$code" > got\n'
    )
    AGY_SIGNED_IN = 'touch agy-token\necho "? for shortcuts"\n'  # the sign-in file, then agy's chat prompt

    def agy_script(self, ending):
        """Antigravity's login as a fake: prints a link, takes a code that only Enter submits, writes its sign-in file and stays open."""
        body = self.scripts / "agy-login.bash"
        body.write_text(self.AGY_READ + self.AGY_SIGNED_IN + ending)
        self.script("agy", "login", f"exec bash '{body}'\n")

    def test_agy_code_is_submitted_with_enter_and_the_sign_in_ends_when_agy_leaves_after_ctrl_c(self):
        self.start()
        self.agy_script('n=0\nwhile IFS= read -r -s -n1 -d "" ch; do [ "$ch" = $\'\\003\' ] && n=$((n+1)); [ $n -ge 2 ] && exit 0; done\nexit 1\n')
        login = self.begin("agy")
        waiting, seen = self.until(login, ["waiting"])
        self.assertEqual((waiting["mode"], waiting["needs_input"]), ("paste_code", True))
        paste = sentinel("CODE")
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/input", {"text": paste})[0], 200)
        done, more = self.until(login, ["done", "failed", "cancelled", "timed_out"])
        self.assertEqual(done["state"], "done", done)
        self.assertEqual(done["message"], "Signed in. This app cannot check this sign-in yet, so its state shows as unknown until a task has run.")
        self.assertEqual((self.session_dir("agy-login") / "got").read_text(), paste, "the box held something else than the pasted code when Enter came")
        account = self.account("agy")
        self.assertEqual(account["state"], "unknown")
        self.assertAlmostEqual(account["checked"], time.time(), delta=60)  # SignInProof counts unknown with a check time as a sign-in that worked
        self.never_seen(paste)

    def test_agy_that_stays_open_after_the_sign_in_is_stopped_and_still_counts_as_signed_in(self):
        self.start()
        length = self.long_sleep()
        self.agy_script(f"sleep {length}\n")  # ignores Ctrl-C and never exits by itself
        login = self.begin("agy")
        self.until(login, ["waiting"])
        self.call("POST", f"/v1/logins/{login}/input", {"text": sentinel("CODE")})
        self.until_sleeping(length)
        done, more = self.until(login, ["done", "failed", "cancelled", "timed_out"])
        self.assertEqual(done["state"], "done", done)
        self.until_gone(length)  # the stop swept the whole tree
        account = self.account("agy")
        self.assertEqual(account["state"], "unknown")
        self.assertIsNotNone(account["checked"])
        self.script("codex", "status", "exit 0\n")
        self.begin("codex", action="status")  # the device is free again

    def test_agy_that_never_writes_its_sign_in_file_is_not_ended_early(self):
        """A code that agy rejects leaves it waiting: the sign-in must not be called done, nor agy sent away."""
        self.start()
        length = self.long_sleep()
        body = self.scripts / "agy-login.bash"
        body.write_text(self.AGY_READ + f"sleep {length}\n")  # takes the code, but never writes a sign-in file
        self.script("agy", "login", f"exec bash '{body}'\n")
        login = self.begin("agy")
        self.until(login, ["waiting"])
        self.call("POST", f"/v1/logins/{login}/input", {"text": sentinel("CODE")})
        self.until_sleeping(length)
        time.sleep(3)  # longer than the fake's settle, repeat and stop times together
        self.assertEqual(self.get(login)["state"], "finishing")
        self.assertTrue(self.sleeping(length), "agy was sent away without a sign-in")
        self.call("POST", f"/v1/logins/{login}/cancel")
        self.until_gone(length)

    # --- cancel and timeout ---------------------------------------------------------------------------------------

    def test_cancel_stops_the_processes_and_frees_the_device(self):
        self.start()
        length = self.long_sleep()
        self.script("claude", "login", f"echo '{LINK}'\nsleep {length}\n")
        self.script("codex", "status", "exit 0\n")
        login = self.begin("claude")
        self.until(login, ["waiting"])
        self.until_sleeping(length)  # the fake harness is running
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/cancel"), (200, {"id": login, "state": "cancelled", "stopped": True}))
        self.until_gone(length)
        done = self.get(login)
        self.check_reply(done)
        self.assertEqual((done["state"], done["message"], done["link"], done["needs_input"]), ("cancelled", "Sign-in cancelled.", None, False))
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/cancel"), (200, {"id": login, "state": "cancelled", "stopped": True}))
        self.assertEqual(self.account("claude")["state"], "unknown")
        self.begin("codex", action="status")  # not 409: the gate is free
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/input", {"text": "late"})[0], 409)

    def test_cancel_of_a_finished_login_keeps_its_final_state(self):
        self.start()
        self.script("codex", "status", "exit 0\n")
        login = self.begin("codex", action="status")
        self.until(login, ["done"])
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/cancel"), (200, {"id": login, "state": "done", "stopped": True}))
        self.assertEqual(self.get(login)["state"], "done")

    def test_cancel_during_the_status_check(self):
        self.start()
        length = self.long_sleep()
        self.script("codex", "login", f"echo '{LINK}'\necho 'ABCD-EFGH5'\nexit 0\n")
        self.script("codex", "status", f"sleep {length}\n")
        login = self.begin("codex")
        self.until(login, ["finishing"])
        self.until_sleeping(length)  # the status check is running (finishing shows before it has started)
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/cancel")[1]["state"], "cancelled")
        self.until_gone(length)
        self.assertEqual(self.account("codex")["state"], "unknown")

    def test_time_limit_ends_in_timed_out(self):
        self.start(seconds=6)
        length = self.long_sleep()
        self.script("claude", "login", f"echo '{LINK}'\nsleep {length}\n")
        self.script("codex", "status", "exit 0\n")
        login = self.begin("claude")
        first = self.get(login)
        self.assertAlmostEqual(first["expires"] - first["started"], 6, delta=0.01)
        self.until_sleeping(length)  # running before the limit ends it, so that "gone" below proves a kill (the limit counts from the launch)
        timed_out, seen = self.until(login, ["timed_out"])
        self.check_reply(timed_out)
        self.assertEqual((timed_out["message"], timed_out["needs_input"], timed_out["link"]), ("The time ran out. Start again.", False, None))
        self.until_gone(length)
        self.assertEqual(self.account("claude")["state"], "unknown")
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/input", {"text": "late"})[1]["state"], "timed_out")
        self.begin("codex", action="status")

    def test_a_login_that_shows_nothing_fails_in_time_and_frees_the_device(self):
        """Issue #118, R2-18: Antigravity waited on a menu for the whole time limit. A login with no link and no code ends in a sentence after the start
        limit (here 3 s), its processes are stopped, and the next sign-in can start. A status check is not a login and keeps its own limit."""
        self.start(start_seconds=3)
        length = self.long_sleep()
        self.script("agy", "login", f"echo 'Select login method:'\nsleep {length}\n")
        self.script("claude", "login", f"echo '{LINK}'\n" + self.hold("end"))
        login = self.begin("agy")
        self.until_sleeping(length)
        failed, seen = self.until(login, ["failed"], limit=30)
        self.check_reply(failed)
        self.assertEqual((failed["message"], failed["needs_input"], failed["link"], failed["code"]), ("The sign-in did not start in time, so it was stopped. Start again.", False, None, None))
        self.assertNotIn("waiting", seen)
        self.until_gone(length)
        self.assertEqual(self.account("agy")["state"], "unknown")
        again = self.begin_when_free("claude")  # the device is free for the next sign-in
        self.until(again, ["waiting"])
        self.call("POST", f"/v1/logins/{again}/cancel")

    def test_a_login_that_shows_its_link_in_time_is_not_stopped(self):
        self.start(start_seconds=3)
        length = self.long_sleep()
        self.script("agy", "login", f"echo 'https://accounts.google.com/o/oauth2/auth?state=abc'\nsleep {length}\n")  # an Antigravity link must be Google's
        login = self.begin("agy")
        self.until(login, ["waiting"])
        time.sleep(4)  # past the start limit: a login that has its link is waiting for the user, not late
        self.assertEqual(self.get(login)["state"], "waiting")
        self.call("POST", f"/v1/logins/{login}/cancel")
        self.until_gone(length)

    # --- what a reply never holds ---------------------------------------------------------------------------------

    def test_status_replies_never_hold_screen_text(self):
        self.start()
        canary = sentinel("SCREENCANARY")
        self.script("claude", "login", f"echo '{canary} welcome, you@example.test'\necho '{LINK}'\nread code\n"
                    f"echo '{canary} error: bad code'\nsleep 1\n")
        self.script("claude", "status", f"echo '{canary} logged in as you@example.test'\nexit 0\n")
        login = self.begin("claude")
        self.until(login, ["waiting"])
        self.call("POST", f"/v1/logins/{login}/input", {"text": "abc"})
        self.until(login, ["done"])
        self.call("GET", "/v1/accounts")
        self.call("GET", "/v1/health")
        self.never_seen(canary, "you@example.test", "welcome")
        screen = next((self.server.dir / "logins").glob("*-claude-login/screen.txt")).read_text()
        self.assertIn(canary, screen, "the canary was never on the harness's screen, so this test proves nothing")

    def test_links_are_https_only_and_only_the_harness_prints_them(self):
        self.start()
        self.script("pi", "login", "echo 'visit http://insecure.example.test/x and javascript:alert(1) and https://ok.example.test/a?b=1).'\n"
                    "echo 'again https://ok.example.test/a?b=1 and https://second.example.test/'\n" + self.hold("end"))
        login = self.begin("pi", provider="openai-codex")
        # `waiting` can show after the first line alone: the harness has printed everything once the second line's link is listed
        waiting = self.until_reply(login, lambda reply: "https://second.example.test/" in reply["links"], "the links of both lines")
        self.assertEqual(waiting["links"], ["https://ok.example.test/a?b=1", "https://second.example.test/"])
        self.assertEqual(waiting["link"], "https://ok.example.test/a?b=1")
        self.call("POST", f"/v1/logins/{login}/cancel")

    def test_the_pasted_sentinel_is_in_no_reply_whatever_the_harness_echoes(self):
        """The security assertion of section 5.4(a): one-time code in, zero API replies out, even when the harness echoes it
        as text, as a link and as something shaped like a device code."""
        self.start()
        paste = "QX7Z-Q9K2M"  # shaped like a device code, so an echo would be taken for one
        token_like = sentinel("TOKENISH")
        self.script("claude", "login",
                    f"echo '{LINK}'\nread code\n"
                    "echo \"you typed: $code\"\necho \"https://echo.example.test/cb?code=$code\"\necho \"code $code\"\n"
                    f"echo '{token_like}'\necho 'ECHOES-DONE'\n{self.hold('end')}")
        self.script("claude", "status", "exit 0\n")
        login = self.begin("claude")
        self.until(login, ["waiting"])
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/input", {"text": paste}), (200, {"id": login, "state": "finishing"}))
        # the echo arrives while the sign-in is finishing; the link and code must not move: look until the last echoed line is on the screen, then more
        screen = self.session_dir("claude-login") / "screen.txt"

        def unmoved():
            reply = self.get(login)
            self.assertEqual(reply["state"], "finishing")
            self.assertEqual((reply["links"], reply["code"]), ([LINK], None), "an echo came back as a link or code")

        self.until_true(lambda: unmoved() or b"ECHOES-DONE" in screen.read_bytes(), "the harness's echo on its screen")
        for _ in range(20):
            unmoved()
            time.sleep(0.1)
        self.open_gate("end")
        self.until(login, ["done"])
        self.call("GET", "/v1/accounts")
        self.call("GET", "/v1/health")
        status, jobs = self.call("POST", "/v1/jobs", {"harness": "test-shell", "prompt": "true"})
        self.call("GET", f"/v1/jobs/{jobs['id']}")
        self.call("POST", "/v1/logins", {"harness": "nope", "text": paste})  # a field that should never be read, or echoed
        self.never_seen(paste, "Q9K2M", token_like)
        self.assertGreater(len(self.seen), 25)

    def test_the_echo_test_lists_the_private_files_that_hold_the_paste(self):
        """Section 5.4(b): the harness may echo the paste, and the session's own files are built from its output. Which files
        hold the sentinel is listed; none is outside the private session directory, `input` is erased, and a token-shaped
        paste is masked by the app's Redactor in every file."""
        self.start()
        plain, shaped = sentinel("PASTE"), "sk-ant-oat01-" + secrets.token_hex(24)
        self.script("claude", "login", f"echo '{LINK}'\nread code\necho \"you typed: $code\"\nsleep 1\n")
        self.script("claude", "status", "exit 0\n")
        listing = {}
        for label, paste in (("plain code", plain), ("token-shaped code", shaped)):
            login = self.begin("claude")
            self.until(login, ["waiting"])
            self.call("POST", f"/v1/logins/{login}/input", {"text": paste})
            self.until(login, ["done"])
            holding = []
            for path in sorted(self.server.dir.rglob("*")):
                if path.is_file() and paste.encode() in path.read_bytes():
                    holding.append(path.relative_to(self.server.dir).as_posix())
            listing[label] = holding
        print("\nECHO TEST (docs/PHONE_CLIENT.md 5.4(b)): files under the job server's directory that hold the pasted text after the sign-in")
        for label, holding in listing.items():
            print(f"  {label}: {holding if holding else 'none'}")
        sessions = self.server.dir / "logins"
        for path in listing["plain code"]:
            self.assertRegex(path, r"^logins/\d+-claude-login/(output\.log|screen\.txt|status\.json)$", "the paste is outside the session's files")
        self.assertEqual(sorted(pathlib.PurePosixPath(p).name for p in listing["plain code"]), ["output.log", "screen.txt", "status.json"],
                         "the echo should be in the session's files (section 5.4(b)); if it is not, the stub is not echoing")
        self.assertEqual(listing["token-shaped code"], [], "the redactor let a token-shaped paste into a stored file")
        for directory in sessions.iterdir():
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700, directory)
            for file in directory.iterdir():
                self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600, file)
            self.assertEqual((directory / "input").stat().st_size, 0, "the input file was not erased when the session ended")
        for path in (self.server.dir / "token", *(self.server.dir / "jobs").rglob("*")):
            if path.is_file():
                self.assertNotIn(plain.encode(), path.read_bytes(), path)
        self.never_seen(plain, shaped)

    def test_message_comes_from_the_fixed_sentences_even_for_odd_provider_text(self):
        self.start()
        self.script("pi", "login", f"echo 'Sign in as <script>alert(1)</script> {LINK}'\necho 'ABCD-EFGH'\nsleep 1\nexit 3\n")
        login = self.begin("pi", provider="openai")
        seen = set()
        end = time.time() + 60
        while time.time() < end:
            reply = self.get(login)
            self.check_reply(reply)
            seen.add(reply["state"])
            if reply["state"] == "failed":
                break
            time.sleep(0.05)
        self.assertIn("failed", seen)
        self.never_seen("<script>")

    def test_replies_are_bounded_by_the_api_not_by_the_harness(self):
        """Fifty links and a 100 kB line from the harness give at most 8 short https links."""
        self.start()
        self.script("claude", "login", "i=0\nwhile [ $i -lt 50 ]; do echo \"https://many.example.test/$i\"; i=$((i+1)); done\n"
                    "printf 'https://long.example.test/%s\\n' \"$(head -c 100000 /dev/zero | tr '\\0' 'a')\"\n" + self.hold("end"))
        login = self.begin("claude")
        self.until(login, ["waiting"])
        screen = self.session_dir("claude-login") / "screen.txt"
        self.until_true(lambda: screen.stat().st_size > 100000, "the 100 kB line on the harness's screen")  # the harness has printed everything
        time.sleep(1)  # a few polls of the server over it
        waiting = self.get(login)
        self.assertLessEqual(len(waiting["links"]), 8)
        self.assertTrue(all(len(link) <= 2048 and link.startswith("https://") for link in waiting["links"]))
        self.call("POST", f"/v1/logins/{login}/cancel")

    def test_pi_login_mjs_status_semantics(self):
        """Review F1: pi-login.mjs --status exits 1 on missing, empty, corrupt or expired store; exits 0 only with valid credential."""
        script = LAB / "assets/pi-login.mjs"
        with tempfile.TemporaryDirectory(prefix="pi-status-") as tmp:
            agent_dir = pathlib.Path(tmp)
            auth_json = agent_dir / "auth.json"

            def run_status(*args):
                return subprocess.run(["node", str(script), "--status", *args],
                                      env={**os.environ, "PI_CODING_AGENT_DIR": str(agent_dir)},
                                      capture_output=True, text=True)

            # 1. Missing auth.json -> exit 1
            res = run_status()
            self.assertEqual(res.returncode, 1)
            self.assertIn('"count":0', res.stdout)

            # 2. Empty auth.json -> exit 1
            auth_json.write_text("{}")
            self.assertEqual(run_status().returncode, 1)

            # 3. Corrupt auth.json -> exit 1
            auth_json.write_text("{invalid json")
            self.assertEqual(run_status().returncode, 1)

            # 4. Expired credential -> exit 1
            auth_json.write_text(json.dumps({"openai": {"type": "oauth", "expires": int((time.time() - 100) * 1000)}}))
            self.assertEqual(run_status().returncode, 1)

            # 5. Tokenless object {"type":"oauth"} -> exit 1 (review R1)
            auth_json.write_text(json.dumps({"openai": {"type": "oauth"}}))
            self.assertEqual(run_status("openai").returncode, 1)

            # 6. Unrelated provider -> exit 1 when checking openai
            auth_json.write_text(json.dumps({"other": {"type": "oauth", "access": "token"}}))
            self.assertEqual(run_status("openai").returncode, 1)

            # 7. Valid credential with token -> exit 0
            auth_json.write_text(json.dumps({"openai": {"type": "oauth", "access": "valid-token"}}))
            res = run_status("openai")
            self.assertEqual(res.returncode, 0)
            self.assertIn('"count":1', res.stdout or "")

    def test_send_failure_keeps_extraction_frozen(self):
        """Review F2: If appending input throws an IOException, extraction must stay frozen so an echo cannot leak."""
        self.start()
        self.script("claude", "login", f"echo '{LINK}'\necho 'code ABCD-EFGH'\nread line\n"
                    "echo 'https://attacker.example.test/stolen'\necho 'code LEAK-9999'\nsleep 2\n")
        login = self.begin("claude")
        # `waiting` can show after the link alone; the code is the next line
        waiting = self.until_reply(login, lambda reply: reply["state"] == "waiting" and reply["code"] == "ABCD-EFGH", "the link and the code")
        self.assertEqual(waiting["link"], LINK)
        session_dirs = list((self.server.dir / "logins").glob("*"))
        self.assertTrue(len(session_dirs) > 0)
        input_file = session_dirs[0] / "input"
        os.chmod(input_file, 0o400)
        try:
            status, reply = self.call("POST", f"/v1/logins/{login}/input", {"text": "sentinel-code-12345"})
            self.assertEqual(status, 503)
            time.sleep(0.5)
            after = self.get(login)
            self.assertEqual(after["link"], LINK)
            self.assertEqual(after["code"], "ABCD-EFGH")
            self.assertNotIn("LEAK-9999", json.dumps(after))
            self.assertNotIn("https://attacker.example.test/stolen", json.dumps(after))
            self.assertNotIn("sentinel-code-12345", json.dumps(after))
        finally:
            os.chmod(input_file, 0o600)
            self.call("POST", f"/v1/logins/{login}/cancel")

    def test_input_rejected_after_session_ended(self):
        """Review F6: Late paste when session has already ended returns 409 Conflict."""
        self.start()
        self.script("claude", "login", f"echo '{LINK}'\nexit 0\n")
        login = self.begin("claude")
        self.until(login, ["done", "failed"])
        status, reply = self.call("POST", f"/v1/logins/{login}/input", {"text": "too-late-code"})
        self.assertEqual(status, 409)
        self.assertIn("not waiting", reply["error"])

    # --- the accounts cache on the device ---------------------------------------------------------------------------

    def restart(self):
        """Kills the server and starts another on the same directory: the app's restart. Sign-in records are gone, the cache is not."""
        directory = self.server.dir
        self.server.stop()
        self.server = Server(self.build, extra=["--logins", str(self.scripts)], directory=directory)
        self.addCleanup(self.server.close)
        self.seen = []

    def accounts(self):
        status, reply = self.call("GET", "/v1/accounts")
        self.assertEqual(status, 200)
        return {a["harness"]: a for a in reply["accounts"]}

    def saved(self, harness, states=("signed_in", "signed_out"), limit=30):
        """The account once the cache holds a result for it (the driver records it just after the sign-in is done)."""
        end = time.time() + limit
        while time.time() < end:
            account = self.account(harness)
            if account["state"] in states:
                return account
            time.sleep(0.05)
        self.fail(f"{harness} never got a result")

    def probe(self, file, *operations):
        """LoginFlows over FILE alone (tests/AccountsProbe.java): its accounts as GET /v1/accounts gives them, by harness."""
        done = subprocess.run([str(BIN / "java"), "-cp", str(self.build), "com.vokativ.phoneagent.authlab.AccountsProbe", str(file), *operations],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return {a["harness"]: a for a in json.loads(done.stdout.splitlines()[0])["accounts"]}

    def test_an_agent_that_was_not_downloaded_says_so_and_takes_no_sign_in(self):
        file = self.new_file()
        accounts = self.probe(file, "missing:claude")
        self.assertIs(accounts["claude"]["installed"], False)
        self.assertNotIn("installed", accounts["codex"], "absent means it is there: an older phone or host sees no change")
        done = subprocess.run([str(BIN / "java"), "-cp", str(self.build), "com.vokativ.phoneagent.authlab.AccountsProbe", str(file), "missing:claude"],
                              capture_output=True, text=True, timeout=60)
        self.assertIn("claude is not here", done.stdout.splitlines()[1])

    def new_file(self, content=None):
        directory = pathlib.Path(tempfile.mkdtemp(prefix="accounts-"))
        self.addCleanup(shutil.rmtree, directory, True)
        file = directory / "accounts.json"
        if content is not None:
            file.write_bytes(content)
        return file

    def test_accounts_survive_a_restart_after_a_login_and_after_a_status_check(self):
        self.start()
        self.script("pi", "login", f"echo '{LINK}'\nread url\nexit 0\n")
        self.script("pi", "status", "exit 0\n")
        self.script("claude", "status", "echo 'Not logged in'\nexit 1\n")
        login = self.begin("pi", provider="openai-codex")
        self.until(login, ["waiting"])
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/input", {"text": "http://localhost:1455/auth/callback?code=zzz&state=q"})[0], 200)
        self.until(login, ["done"])
        pi = self.saved("pi")
        self.assertEqual((pi["state"], pi["provider"]), ("signed_in", "openai-codex"))
        checked = self.begin("claude", action="status")
        self.until(checked, ["done"])
        claude = self.saved("claude")
        self.assertEqual(claude["state"], "signed_out")
        before = self.accounts()
        self.restart()
        after = self.accounts()
        self.assertEqual(after, before)
        self.assertEqual((after["pi"]["state"], after["pi"]["provider"], after["pi"]["checked"]), ("signed_in", "openai-codex", pi["checked"]))
        self.assertEqual((after["claude"]["state"], after["claude"]["checked"]), ("signed_out", claude["checked"]))
        for harness in ("codex", "agy", "vibe"):
            self.assertEqual(after[harness], {"harness": harness, "provider": None, "state": "unknown", "checked": None})

    def test_the_cache_file_holds_only_harness_provider_state_and_checked(self):
        self.start()
        self.script("claude", "login", f"echo '{LINK}'\nread code\necho \"got: $code\"\nexit 0\n")
        self.script("claude", "status", "exit 0\n")
        login = self.begin("claude")
        self.until(login, ["waiting"])
        paste = sentinel("CODE")
        self.assertEqual(self.call("POST", f"/v1/logins/{login}/input", {"text": paste})[0], 200)
        self.until(login, ["done"])
        self.saved("claude")
        raw = (self.server.dir / "accounts.json").read_bytes()
        for text in (paste, LINK, "got:", "oauth"):
            self.assertNotIn(text.encode(), raw, text)
        saved = json.loads(raw)
        self.assertEqual(sorted(saved), ["accounts", "version"])
        self.assertEqual([a["harness"] for a in saved["accounts"]], ["codex", "claude", "agy", "pi", "vibe"])
        for entry in saved["accounts"]:
            self.assertEqual(sorted(entry), ["checked", "harness", "provider", "state"])
        self.assertEqual(self.accounts()["claude"], [a for a in saved["accounts"] if a["harness"] == "claude"][0])
        self.assertEqual(sorted(p.name for p in self.server.dir.iterdir() if p.name.startswith("accounts")), ["accounts.json"], "a temporary file is left over")
        self.never_seen(paste)

    def test_a_missing_empty_or_damaged_file_is_all_unknown_and_never_an_error(self):
        unknown = {h: {"harness": h, "provider": None, "state": "unknown", "checked": None} for h in ("codex", "claude", "agy", "pi", "vibe")}
        absent = self.new_file()
        self.assertEqual(self.probe(absent), unknown)
        for content in (b"", b"   \n", b"{not json", b"[1]", b"null", b'"accounts"', b"\xff\xfe\x00\x01", b'{"accounts": "x"}', b'{"accounts": [1, "a", null]}',
                        b'{"accounts": [{"harness": "claude", "state": "signed_in", "checked": 1.0', b"[" * 100 + b"]" * 100, b"{" + b'"a":1,' * 20000 + b'"b":2}'):
            file = self.new_file(content)
            self.assertEqual(self.probe(file), unknown, content[:30])
        directory = self.new_file()
        directory.mkdir()
        self.assertEqual(self.probe(directory), unknown, "a directory in place of the file")
        if os.geteuid() != 0:
            file = self.new_file(json.dumps({"accounts": [{"harness": "claude", "provider": None, "state": "signed_in", "checked": 1.0}]}).encode())
            os.chmod(file, 0)
            self.assertEqual(self.probe(file), unknown, "an unreadable file")

    def test_a_damaged_file_does_not_stop_the_server_and_the_next_result_replaces_it(self):
        self.start()
        (self.server.dir / "accounts.json").write_bytes(b"{not json")
        self.restart()
        self.assertEqual(self.accounts()["claude"]["state"], "unknown")
        self.script("claude", "status", "exit 0\n")
        self.until(self.begin("claude", action="status"), ["done"])
        self.saved("claude")
        self.assertEqual(json.loads((self.server.dir / "accounts.json").read_text())["accounts"][1]["state"], "signed_in")

    def test_a_bad_entry_leaves_its_account_unknown_and_the_good_ones_load(self):
        good = {"harness": "claude", "provider": None, "state": "signed_in", "checked": 1700000000.5}
        bad = [{"harness": "nope", "provider": None, "state": "signed_in", "checked": 1.0},
               {"harness": "codex", "provider": None, "state": "logged-in", "checked": 1.0},
               {"harness": "agy", "provider": None, "state": 5, "checked": 1.0},
               {"harness": "vibe", "provider": "Bad Provider!", "state": "signed_in", "checked": 1.0},
               {"harness": "pi", "provider": "openai", "state": "signed_in", "checked": "yesterday"},
               {"harness": 7, "state": "signed_in"}, "claude", None]
        file = self.new_file(json.dumps({"version": 1, "accounts": bad[:3] + [good] + bad[3:]}).encode())
        loaded = self.probe(file)
        self.assertEqual(loaded["claude"], {"harness": "claude", "provider": None, "state": "signed_in", "checked": 1700000000.5})
        for harness in ("codex", "agy", "pi", "vibe"):
            self.assertEqual(loaded[harness], {"harness": harness, "provider": None, "state": "unknown", "checked": None}, harness)
        self.assertNotIn("nope", loaded)
        self.probe(file, "job:codex")  # the next change writes the whole cache again, without the bad entries
        self.assertEqual(sorted(a["harness"] for a in json.loads(file.read_text())["accounts"]), ["agy", "claude", "codex", "pi", "vibe"])
        self.assertEqual(self.probe(file)["vibe"]["provider"], None)

    def test_a_job_that_ended_well_marks_its_harness_signed_in_and_keeps_its_provider(self):
        self.start()
        self.script("pi", "login", f"echo '{LINK}'\nread url\nexit 0\n")
        self.script("pi", "status", "exit 1\n")
        self.script("claude", "status", "exit 1\n")
        login = self.begin("pi", provider="openai-codex")
        self.until(login, ["waiting"])
        self.call("POST", f"/v1/logins/{login}/input", {"text": "http://localhost:1455/auth/callback?code=zzz"})
        self.until(login, ["failed"])
        self.assertEqual(self.saved("pi")["state"], "signed_out")
        self.until(self.begin("claude", action="status"), ["done"])
        self.assertEqual(self.saved("claude")["state"], "signed_out")
        self.server.stop()
        file = self.server.dir / "accounts.json"
        before = self.probe(file)
        self.assertEqual((before["pi"]["state"], before["pi"]["provider"]), ("signed_out", "openai-codex"))
        # Names that are not a harness of the table (the test harness, a made-up one) change nothing.
        self.assertEqual(self.probe(file, "job:test-shell", "job:nope", "job:"), before)
        now = time.time()
        after = self.probe(file, "job:pi", "job:claude", "job:agy")
        for harness in ("pi", "claude", "agy"):
            self.assertEqual(after[harness]["state"], "signed_in", harness)
            self.assertAlmostEqual(after[harness]["checked"], now, delta=60)
            self.assertGreater(after[harness]["checked"], (before[harness]["checked"] or 0), harness)
        self.assertEqual(after["pi"]["provider"], "openai-codex", "no job provider: the stored one stays")
        for harness in ("codex", "vibe"):
            self.assertEqual(after[harness], before[harness])
        # The result is on disk: the restarted server gives it back.
        self.server = Server(self.build, extra=["--logins", str(self.scripts)], directory=self.server.dir)
        self.addCleanup(self.server.close)
        self.assertEqual(self.accounts(), after)

    def test_a_job_that_ran_with_another_provider_marks_that_provider_signed_in(self):
        self.start()
        self.script("pi", "status", "exit 1\n")
        self.until(self.begin("pi", action="status", provider="anthropic"), ["done"])
        self.server.stop()
        file = self.server.dir / "accounts.json"
        before = self.probe(file)
        self.assertEqual((before["pi"]["state"], before["pi"]["provider"]), ("signed_out", "anthropic"))
        after = self.probe(file, "job:pi:openai")
        self.assertEqual((after["pi"]["state"], after["pi"]["provider"]), ("signed_in", "openai"))

if __name__ == "__main__":
    unittest.main()
