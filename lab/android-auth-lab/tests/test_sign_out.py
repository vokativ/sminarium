"""Sign out of one agent (docs/PHONE_CLIENT.md section 5.5; owner, 23 November 2026, design in private-artifacts/owner-review/2026-11-23-signout/) on
the workstation, with planted fakes only. Evidence label: [ws] (docs/TESTING.md). No harness, no account, no quota, no device.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Two parts:
  * tests/SignOutFilesCheck.java runs src/SignOutFiles.java, the app's own file step, on a temporary directory planted with a fake at every
    credential path of Vault.CREDENTIALS: Codex, Claude Code and Antigravity lose exactly their files, everything else stays byte for byte, and Codex
    and Pi (both on ChatGPT) stay independent; Pi and Vibe are never deleted by file.
  * POST /v1/accounts/<agent>/logout through JobServer and LoginFlows as the app has them, over tests/StubLogins.java (a scripted fake harness per
    SCRIPTS/<harness>.<action>.sh; the sign-out session's action is "signout"; SCRIPTS/tasks-<harness> stands in for the ACP broker's running turns):
    the confirm field, every busy case, the second confirmation (stop_tasks) that stops only that agent's tasks, cache first, verify by the status
    check, a failed removal or check leaves "unknown" (never "signed_in"), a failed store open changes nothing, idempotent repeats, the cache after
    a restart, and no reply holding a fake token.

Not covered here: SessionRunner and the vault on Android (the fixture app on the tablet and a pba-* emulator, docs/TESTING.md "Sign-out tests"),
Pi's and Vibe's own logout code (arm64 only), and AcpBroker.stopTasks against a live adapter.
"""
import http.client
import json
import pathlib
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_jobserver import BIN, JAR, LAB, HERE, Server

PACKAGE = "com.vokativ.phoneagent.authlab"
COMMON = LAB.parent / "android-lab-common" / "src"


@unittest.skipUnless(BIN and JAR, "needs JDK 17 and the SDK's android-36 android.jar")
class SignOutFilesTest(unittest.TestCase):
    def test_the_file_step_on_planted_fakes(self):
        build = pathlib.Path(tempfile.mkdtemp(prefix="signout-files-"))
        plant = pathlib.Path(tempfile.mkdtemp(prefix="signout-plant-"))
        self.addCleanup(shutil.rmtree, build, True)
        self.addCleanup(shutil.rmtree, plant, True)
        # The app's sources are flat; javac finds what SignOutFiles needs (Vault and what Vault names) through a package-shaped link to them.
        tree = build / "sourcepath" / "com" / "vokativ" / "phoneagent"
        tree.mkdir(parents=True)
        (tree / "authlab").symlink_to(LAB / "src")
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "-source", "8", "-target", "8", "-Xlint:-options", "-nowarn", "-bootclasspath", JAR,
                        "-sourcepath", f"{build / 'sourcepath'}:{COMMON}", "-d", build / "classes", LAB / "src" / "SignOutFiles.java"], check=True)
        build = build / "classes"
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "17", "-cp", f"{build}:{JAR}", "-d", build, HERE / "SignOutFilesCheck.java"], check=True)
        done = subprocess.run([BIN / "java", "-cp", f"{build}:{JAR}", f"{PACKAGE}.SignOutFilesCheck", str(plant / "files")],
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ALL PASS", done.stdout)
        self.assertGreaterEqual(len(re.findall(r"^PASS ", done.stdout, re.M)), 28, done.stdout)
        self.assertNotIn("FAKE-", done.stdout + done.stderr)


@unittest.skipUnless(BIN and JAR, "needs JDK 17 and the SDK's android-36 android.jar")
class SignOutRouteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = pathlib.Path(tempfile.mkdtemp(prefix="signout-classes-"))
        src = LAB / "src"
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "-source", "8", "-target", "8", "-Xlint:-options", "-nowarn",
                        "-bootclasspath", JAR, "-d", cls.build, src / "JobServer.java", src / "HarnessModules.java", src / "Json.java", src / "Wire.java",
                        src / "LoginFlows.java", src / "Redactor.java", src / "LoginLinkChannel.java", src / "AgyLogin.java", src / "PasteShape.java"], check=True)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "17", "-cp", cls.build, "-d", cls.build,
                        HERE / "StubJobRunner.java", HERE / "StubLogins.java"], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.build, ignore_errors=True)

    def setUp(self):
        self.scripts = pathlib.Path(tempfile.mkdtemp(prefix="signout-scripts-"))
        self.addCleanup(shutil.rmtree, self.scripts, True)
        self.home = self.scripts / "home"
        self.server = Server(self.build, extra=["--logins", str(self.scripts)])
        self.addCleanup(lambda: self.server.close())
        self.token = self.server.token_file.read_text()
        self.seen = []
        self.fakes = {}
        # A fake sign-in per agent; Codex and Pi both "on ChatGPT", each with its own file and token.
        for harness in ("codex", "claude", "agy", "pi", "vibe"):
            fake = f"FAKE-{harness}-{secrets.token_hex(12)}"
            self.fakes[harness] = fake
            (self.home / harness).mkdir(parents=True)
            (self.home / harness / "auth").write_text(fake)
            self.script(harness, "status", f"[ -f '{self.home / harness / 'auth'}' ] && exit 0\nexit 1\n")
            # The sign-out: proves the cache already says signed_out (cache first), then removes only its own file, as SignOutFiles does.
            self.script(harness, "signout", self.cache_first(harness) + f"[ -f '{self.home / harness / 'auth'}' ] && touch removed\n"
                        f"rm -f '{self.home / harness / 'auth'}'\nexit 0\n")

    def cache_first(self, harness):
        return ("python3 -c 'import json,sys; a={x[\"harness\"]: x for x in json.load(open(\"../../accounts.json\"))[\"accounts\"]}; "
                f"sys.exit(0 if a[\"{harness}\"][\"state\"] == \"signed_out\" else 9)' || exit 9\n")

    def script(self, harness, action, body):
        (self.scripts / f"{harness}.{action}.sh").write_text(body)

    def call(self, method, path, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=120)
        data = None if body is None else json.dumps(body).encode()
        headers = {"Authorization": "Bearer " + self.token}
        if data is not None:
            headers["Content-Type"] = "application/json"
        try:
            connection.request(method, path, body=data, headers=headers)
            reply = connection.getresponse()
            content = reply.read()
            self.seen.append(content)
            return reply.status, (json.loads(content) if content else None)
        finally:
            connection.close()

    def logout(self, harness, confirm=None, **extra):
        body = {"confirm": harness if confirm is None else confirm, **extra}
        return self.call("POST", f"/v1/accounts/{harness}/logout", body)

    def accounts(self):
        status, reply = self.call("GET", "/v1/accounts")
        self.assertEqual(status, 200)
        return {a["harness"]: a for a in reply["accounts"]}

    def sessions(self):
        root = self.server.dir / "logins"
        return sorted(p.name for p in root.iterdir()) if root.is_dir() else []

    def signed_in(self, harness):
        """Marks the agent signed in through the API's own status check, as a real one would."""
        status, reply = self.call("POST", "/v1/logins", {"harness": harness, "action": "status"})
        self.assertEqual(status, 201, reply)
        end = time.time() + 30
        while time.time() < end and self.accounts()[harness]["state"] != "signed_in":
            time.sleep(0.05)
        self.wait_free()

    def wait_free(self):
        end = time.time() + 30
        while time.time() < end:
            if not any((p / "status.json").read_text().find('"exited"') < 0 for p in (self.server.dir / "logins").iterdir()):
                time.sleep(0.3)
                return
            time.sleep(0.05)

    def tearDown(self):
        joined = b"".join(self.seen).decode("utf-8", "replace")
        for fake in self.fakes.values():
            self.assertNotIn(fake, joined, "a reply held a planted sign-in")

    # --- the checks ---------------------------------------------------------------------------------------------------------

    def test_signs_out_cache_first_and_verifies_by_status(self):
        self.signed_in("codex")
        status, reply = self.logout("codex")
        self.assertEqual(status, 200, reply)
        self.assertEqual((reply["harness"], reply["state"], reply["removed"]), ("codex", "signed_out", True))
        self.assertFalse((self.home / "codex" / "auth").exists())
        self.assertEqual(self.accounts()["codex"]["state"], "signed_out")
        self.assertTrue(any(name.endswith("-codex-signout") for name in self.sessions()))

    def test_codex_and_pi_on_chatgpt_stay_independent(self):
        self.signed_in("codex")
        self.signed_in("pi")
        pi_before = (self.home / "pi" / "auth").read_bytes()
        pi_row = self.accounts()["pi"]
        self.assertEqual(self.logout("codex")[0], 200)
        self.assertEqual((self.home / "pi" / "auth").read_bytes(), pi_before)
        self.assertEqual(self.accounts()["pi"], pi_row)
        for harness in ("claude", "agy", "vibe", "pi"):
            self.assertEqual((self.home / harness / "auth").read_text(), self.fakes[harness])
        self.assertEqual(self.logout("pi")[0], 200)
        self.assertFalse((self.home / "pi" / "auth").exists())
        self.assertEqual(self.accounts()["codex"]["state"], "signed_out")

    def test_a_repeat_is_harmless(self):
        self.assertEqual(self.logout("claude")[0], 200)
        status, reply = self.logout("claude")
        self.assertEqual(status, 200, reply)
        self.assertEqual((reply["state"], reply["removed"]), ("signed_out", False))

    def test_confirm_must_name_the_agent_in_the_path(self):
        for body in ({"confirm": "pi"}, {}, {"confirm": None}):
            status, reply = self.call("POST", "/v1/accounts/codex/logout", body)
            self.assertEqual(status, 400, reply)
        self.assertEqual(self.logout("codex", stop_tasks="yes")[0], 400)
        self.assertEqual(self.call("POST", "/v1/accounts/nobody/logout", {"confirm": "nobody"})[0], 400)
        self.assertEqual(self.call("POST", "/v1/accounts/omp/logout", {"confirm": "omp"})[0], 400)  # paused (D65)
        self.assertEqual(self.call("GET", "/v1/accounts/codex/logout")[0], 404)
        self.assertEqual(self.sessions(), [])
        self.assertTrue((self.home / "codex" / "auth").exists())

    def test_needs_the_token(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=30)
        connection.request("POST", "/v1/accounts/codex/logout", body=b'{"confirm": "codex"}', headers={"Content-Type": "application/json"})
        self.assertEqual(connection.getresponse().status, 401)
        connection.close()
        self.assertTrue((self.home / "codex" / "auth").exists())

    def test_a_task_of_that_agent_is_refused_without_the_second_confirmation(self):
        (self.scripts / "tasks-codex").write_text("1")
        status, reply = self.logout("codex")
        self.assertEqual(status, 409, reply)
        self.assertEqual((reply["busy"], reply["tasks"]), ("tasks", 1))
        self.assertTrue((self.home / "codex" / "auth").exists())
        self.assertFalse((self.scripts / "stopped.log").exists(), "a task was stopped without the second confirmation")
        self.assertEqual(self.sessions(), [])

    def test_the_second_confirmation_stops_only_that_agents_tasks_then_signs_out(self):
        (self.scripts / "tasks-codex").write_text("1")
        (self.scripts / "tasks-pi").write_text("2")
        status, reply = self.logout("codex", stop_tasks=True)
        self.assertEqual(status, 200, reply)
        self.assertEqual((self.scripts / "stopped.log").read_text(), "codex\n")
        self.assertTrue((self.scripts / "tasks-pi").exists(), "another agent's tasks were touched")
        self.assertFalse((self.home / "codex" / "auth").exists())

    def test_a_task_that_does_not_stop_changes_nothing(self):
        (self.scripts / "tasks-claude").write_text("1")
        (self.scripts / "stop-fails").touch()
        before = self.accounts()["claude"]
        status, reply = self.logout("claude", stop_tasks=True)
        self.assertEqual((status, reply["busy"]), (409, "tasks"))
        self.assertTrue((self.home / "claude" / "auth").exists())
        self.assertEqual(self.accounts()["claude"], before)

    def test_busy_with_a_sign_in_names_it(self):
        self.script("claude", "login", "echo 'https://auth.example.test/x'\nsleep 30\n")
        status, started = self.call("POST", "/v1/logins", {"harness": "claude"})
        self.assertEqual(status, 201)
        status, reply = self.logout("codex")
        self.assertEqual((status, reply["busy"], reply["login"]), (409, "login", started["id"]))
        self.call("POST", f"/v1/logins/{started['id']}/cancel", {})
        self.assertTrue((self.home / "codex" / "auth").exists())

    def test_busy_with_a_job_is_refused(self):
        gate = self.scripts / "gate-job"
        status, job = self.call("POST", "/v1/jobs", {"harness": "test-shell", "prompt": f"while [ ! -e '{gate}' ]; do sleep 0.1; done\n"})
        self.assertEqual(status, 201, job)
        end = time.time() + 30
        while time.time() < end and self.call("GET", f"/v1/jobs/{job['id']}")[1]["state"] != "running":
            time.sleep(0.05)
        status, reply = self.logout("agy")
        self.assertEqual((status, reply.get("busy")), (409, "job"), reply)
        self.assertTrue((self.home / "agy" / "auth").exists())
        gate.touch()

    def test_a_failed_removal_leaves_unknown_never_signed_in(self):
        self.signed_in("codex")
        self.script("codex", "signout", "exit 1\n")
        status, reply = self.logout("codex")
        self.assertEqual((status, reply["error"]), (500, "Could not finish signing out."))
        self.assertEqual(self.accounts()["codex"]["state"], "unknown")

    def test_a_sign_in_not_proven_absent_is_a_failure(self):
        self.script("vibe", "signout", "touch leftover\nexit 0\n")  # says done, but the session's own proof finds the key
        status, reply = self.logout("vibe")
        self.assertEqual(status, 500, reply)
        self.assertEqual(self.accounts()["vibe"]["state"], "unknown")

    def test_a_credential_left_on_disk_or_in_the_vault_is_a_failure(self):
        self.script("agy", "signout", f"rm -f '{self.home / 'agy' / 'auth'}'\ntouch leftover\nexit 0\n")
        status, reply = self.logout("agy")
        self.assertEqual(status, 500, reply)
        self.assertEqual(self.accounts()["agy"]["state"], "unknown")

    def test_no_status_session_runs_after_the_sign_out(self):
        before = set(self.sessions())
        status, reply = self.logout("agy")
        self.assertEqual((status, reply["state"], reply["removed"]), (200, "signed_out", True))
        self.assertEqual([n for n in set(self.sessions()) - before if not n.endswith("-agy-signout")], [])

    def test_a_removal_that_failed_halfway_is_unknown_not_restored(self):
        self.signed_in("claude")
        self.script("claude", "signout", "touch leftover\nexit 87\n")  # a store error after the removal started
        status, reply = self.logout("claude")
        self.assertEqual(status, 500, reply)
        self.assertEqual(self.accounts()["claude"]["state"], "unknown")

    def test_pi_is_always_signed_out_of_openai(self):
        self.script("pi", "signout", "[ \"$LOGIN_PROVIDER\" = openai ] || exit 5\ntouch removed\nexit 0\n")
        self.assertEqual(self.logout("pi")[0], 200)

    def test_a_store_that_cannot_open_changes_nothing(self):
        self.signed_in("claude")
        before = self.accounts()["claude"]
        self.script("claude", "signout", "exit 87\n")
        status, reply = self.logout("claude")
        self.assertEqual((status, reply["error"]), (503, "The spare phone or tablet could not open its sign-in store, so nothing was changed."))
        self.assertEqual(self.accounts()["claude"], before)
        self.assertTrue((self.home / "claude" / "auth").exists())

    def test_the_signed_out_state_survives_a_restart(self):
        self.signed_in("pi")
        self.assertEqual(self.logout("pi")[0], 200)
        before = self.accounts()
        directory = self.server.dir
        self.server.stop()
        self.server = Server(self.build, extra=["--logins", str(self.scripts)], directory=directory)
        self.assertEqual(self.accounts(), before)
        self.assertEqual(before["pi"]["state"], "signed_out")


if __name__ == "__main__":
    unittest.main()
