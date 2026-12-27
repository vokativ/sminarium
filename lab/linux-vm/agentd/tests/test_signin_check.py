"""The Linux-mode sign-in check (owner, 13 November 2026; docs/ACP.md "Sign-in check"): POST /v1/acp/signins/check runs an agent's own command
when the phone asks. Workstation only: the scripts run here against fake commands on a PATH of their own; no model, no VM.
Run: python3 -m unittest discover -s lab/linux-vm/agentd/tests
"""
import json
import os
import pathlib
import stat
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import acp_broker  # noqa: E402
from test_acp import Env, FakeLauncher, system_path  # noqa: E402

PATH_OF_FAKES = None


def fake(directory, name, exit_code, text="", sleep=0):
    path = pathlib.Path(directory) / name
    path.write_text(f"#!/bin/sh\n{'sleep ' + str(sleep) if sleep else ':'}\nprintf '%s\\n' '{text}'\nexit {exit_code}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class ParseTest(unittest.TestCase):
    """What each command's result means. The state comes from the exit code; text only where the command has no exit code for it."""

    def parse(self, name, rc, text="", code=0):
        return acp_broker.parse_signin(name, code, f"rc {rc}\n{text}")

    def test_codex_claude_and_vibe_by_exit_code(self):
        for name in ("codex", "claude", "vibe"):
            self.assertEqual(self.parse(name, 0), "signed_in")
            self.assertEqual(self.parse(name, 1), "signed_out")
            self.assertEqual(self.parse(name, 127), "unknown")  # command not found
            self.assertEqual(self.parse(name, 124), "unknown")

    def test_the_words_never_decide_where_an_exit_code_does(self):
        self.assertEqual(self.parse("codex", 0, "Not logged in"), "signed_in")
        self.assertEqual(self.parse("claude", 1, '{"loggedIn": true}'), "signed_out")

    def test_pi_ready_not_ready_invalid(self):
        self.assertEqual(self.parse("pi", 0, "ready"), "signed_in")
        self.assertEqual(self.parse("pi", 1, "not_ready"), "signed_out")
        self.assertEqual(self.parse("pi", 2, "invalid"), "signed_out")
        self.assertEqual(self.parse("pi", 3), "unknown")

    def test_omp_is_paused_so_no_result_of_it_is_read(self):
        """D65: Oh My Pi has no sign-in check while it is paused (its JSON report parsing stays in parse_signin for the day it returns)."""
        self.assertNotIn("omp", acp_broker.SIGNIN_SCRIPTS)
        for rc, text in ((0, '{"generatedAt": 1, "reports": [{"provider": "x"}]}'), (0, '{"generatedAt": 1, "reports": [], "accounts": []}'),
                         (1, '{"reports": []}')):
            self.assertEqual(self.parse("omp", rc, text), "unknown")

    def test_agy_signed_out_only_with_its_words_a_timeout_is_unknown(self):
        self.assertEqual(self.parse("agy", 0, "Fetching available models..."), "signed_in")
        self.assertEqual(self.parse("agy", 1, "Error: Please sign in to view available models."), "signed_out")
        self.assertEqual(self.parse("agy", 1, "Error: timed out waiting for available models"), "unknown")
        self.assertEqual(self.parse("agy", 1, "some new message"), "unknown")

    def test_a_timeout_a_crash_or_odd_output_is_unknown_never_signed_out(self):
        for name in acp_broker.SIGNIN_SCRIPTS:
            self.assertEqual(acp_broker.parse_signin(name, None, ""), "unknown")  # the script timed out
            self.assertEqual(acp_broker.parse_signin(name, 1, "rc 1\n"), "unknown")  # the script itself failed
            self.assertEqual(acp_broker.parse_signin(name, 0, ""), "unknown")
            self.assertEqual(acp_broker.parse_signin(name, 0, "rc x\n"), "unknown")
        self.assertEqual(acp_broker.parse_signin("nope", 0, "rc 0\n"), "unknown")


class RunTest(unittest.TestCase):
    """The route, with the real scripts run over fake commands."""

    def setUp(self):
        self.bin = tempfile.TemporaryDirectory()
        self.addCleanup(self.bin.cleanup)
        self.env = Env(self)
        self.env.broker.agent_path = lambda: [self.bin.name, system_path()]
        self.home = pathlib.Path(self.env.broker.host.user_ids()[2])

    def check(self, name):
        return self.env.api("POST", "/v1/acp/signins/check", {"harness": name})

    def test_each_agent_through_its_own_script(self):
        fake(self.bin.name, "codex", 0, "Logged in using ChatGPT")
        fake(self.bin.name, "claude", 1, '{"loggedIn": false}')
        fake(self.bin.name, "pi", 0, "ready")
        fake(self.bin.name, "omp", 0, '{"reports": [{}]}')  # installed and signed in, and paused: no check runs it
        fake(self.bin.name, "agy", 1, "Error: Please sign in to view available models.")
        (self.home / ".vibe").mkdir()
        (self.home / ".vibe" / ".env").write_text("MISTRAL_API_KEY=abc\n")
        want = {"codex": "signed_in", "claude": "signed_out", "pi": "signed_in", "agy": "signed_out", "vibe": "signed_in"}
        for name, state in want.items():
            status, body = self.check(name)
            self.assertEqual((status, body["harness"], body["state"]), (200, name, state), name)
            self.assertIsInstance(body["checked_at"], float)
            self.assertTrue(body["how"])
        self.assertNotIn("abc", json.dumps(self.env.api("GET", "/v1/acp/harnesses")))  # the key is never sent anywhere
        status, body = self.check("omp")
        self.assertEqual((status, body["code"]), (400, "unknown_harness"))
        self.assertIn("paused", body["error"])
        self.assertNotIn("omp", self.env.broker.signins)

    def test_vibe_without_a_key_line_is_signed_out(self):
        self.assertEqual(self.check("vibe")[1]["state"], "signed_out")
        (self.home / ".vibe").mkdir()
        (self.home / ".vibe" / ".env").write_text("OTHER=1\n")
        self.assertEqual(self.check("vibe")[1]["state"], "signed_out")

    def test_vibe_file_that_cannot_be_read_is_unknown_not_signed_out(self):
        if os.getuid() == 0:
            self.skipTest("root reads any file")
        (self.home / ".vibe").mkdir()
        keys = self.home / ".vibe" / ".env"
        keys.write_text("MISTRAL_API_KEY=abc\n")
        keys.chmod(0)
        self.addCleanup(keys.chmod, 0o600)
        self.assertEqual(self.check("vibe")[1]["state"], "unknown")
        keys.chmod(0o600)
        self.env.clock.advance(1)  # a later request: the earlier answer is not shared
        self.assertEqual(self.check("vibe")[1]["state"], "signed_in")

    def test_the_lan_guard_rule_stops_a_check_before_any_command_starts(self):
        fake(self.bin.name, "codex", 0, "Logged in using ChatGPT")
        self.env.broker.host.blocked = "the guard is on but not active"
        status, body = self.check("codex")
        self.assertEqual((status, body["code"]), (503, "guard_not_active"))
        self.assertEqual(getattr(self.env.launcher, "script_runs", 0), 0)
        self.assertEqual(self.env.broker.signins, {})
        self.env.broker.host.blocked = None
        self.assertEqual(self.check("codex")[1]["state"], "signed_in")

    def test_a_missing_command_is_unknown(self):
        self.assertEqual(self.check("codex")[1]["state"], "unknown")

    def test_a_command_that_runs_too_long_is_unknown(self):
        fake(self.bin.name, "codex", 0, "x", sleep=5)
        launcher = self.env.launcher
        real = launcher.run_script

        def short(script, args, env, timeout=30, unit=None):  # the real launcher turns a timeout into (None, "", contained)
            try:
                return real(script, args, env, timeout=0.5, unit=unit)
            except __import__("subprocess").TimeoutExpired:
                return None, "", True

        launcher.run_script = short
        began = time.monotonic()
        try:
            status, body = self.check("codex")
        finally:
            launcher.run_script = real
        self.assertEqual((status, body["state"]), (200, "unknown"))
        self.assertLess(time.monotonic() - began, 4)

    def test_an_unknown_name_or_a_missing_body_is_400(self):
        self.assertEqual(self.check("nope")[0], 400)
        self.assertEqual(self.env.api("POST", "/v1/acp/signins/check", {})[0], 400)
        self.assertEqual(self.env.api("POST", "/v1/acp/signins/check", None)[0], 400)

    def test_the_scope_is_recorded_and_released_like_a_probe(self):
        fake(self.bin.name, "codex", 0, "ok")
        self.check("codex")
        self.assertTrue(self.env.launcher.script_units[-1].startswith("agentd-acp-probe-"))
        self.assertEqual(list((self.env.state / "acp" / "probe-owners").glob("*.json")), [])

    def test_an_unconfirmed_scope_is_kept_for_the_retry(self):
        fake(self.bin.name, "codex", 0, "ok")
        self.env.launcher.script_contained = False
        self.check("codex")
        self.assertEqual(len(self.env.broker.probe_owners), 1)

    def test_one_check_at_a_time_and_a_waiter_gets_the_first_answer(self):
        fake(self.bin.name, "codex", 0, "ok", sleep=1)
        answers, running, most = [], [0], [0]
        launcher, real, guard = self.env.launcher, self.env.launcher.run_script, threading.Lock()

        def counted(script, args, env, timeout=30, unit=None):
            with guard:
                running[0] += 1
                most[0] = max(most[0], running[0])
            try:
                return real(script, args, env, timeout=timeout, unit=unit)
            finally:
                with guard:
                    running[0] -= 1

        launcher.run_script = counted
        threads = [threading.Thread(target=lambda: answers.append(self.check("codex"))) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(most[0], 1)
        self.assertEqual(len(answers), 3)
        self.assertEqual(len({a[1]["checked_at"] for a in answers}), 1)  # one run, the two that waited share it
        self.assertEqual(launcher.script_runs, 1)

    def test_a_later_request_runs_again(self):
        fake(self.bin.name, "codex", 0, "ok")
        self.check("codex")
        self.env.clock.advance(60)
        self.check("codex")
        self.assertEqual(self.env.launcher.script_runs, 2)


class CacheTest(unittest.TestCase):
    def test_the_list_reads_the_cache_and_a_restart_keeps_it(self):
        bin_dir = tempfile.TemporaryDirectory()
        self.addCleanup(bin_dir.cleanup)
        env = Env(self)
        env.broker.agent_path = lambda: [bin_dir.name, system_path()]
        before = {h["name"]: h for h in env.ok("GET", "/v1/acp/harnesses")["harnesses"]}
        self.assertIsNone(before["codex"]["signed_in"])
        self.assertIsNone(before["codex"]["signed_in_checked_at"])
        fake(bin_dir.name, "codex", 1, "Not logged in")
        fake(bin_dir.name, "claude", 0, "{}")
        env.api("POST", "/v1/acp/signins/check", {"harness": "codex"})
        env.api("POST", "/v1/acp/signins/check", {"harness": "claude"})
        launches, runs = len(env.launcher.procs), env.launcher.script_runs
        after = {h["name"]: h for h in env.ok("GET", "/v1/acp/harnesses")["harnesses"]}
        self.assertIs(after["codex"]["signed_in"], False)
        self.assertIs(after["claude"]["signed_in"], True)
        self.assertIsNone(after["pi"]["signed_in"])
        self.assertIsInstance(after["codex"]["signed_in_checked_at"], float)
        self.assertEqual(env.launcher.script_runs, runs)  # reading the list ran no check
        self.assertEqual(after["codex"]["signed_in_checked_ago"], 0)  # by agentd's own clock
        self.assertIsNone(after["pi"]["signed_in_checked_ago"])
        env.clock.advance(90)
        self.assertEqual({h["name"]: h for h in env.ok("GET", "/v1/acp/harnesses")["harnesses"]}["codex"]["signed_in_checked_ago"], 90)
        self.assertEqual(len(env.launcher.procs), launches)
        again = Env(self, env.state, clock=env.clock)  # a new agentd over the same state directory
        later = {h["name"]: h for h in again.ok("GET", "/v1/acp/harnesses")["harnesses"]}
        self.assertIs(later["codex"]["signed_in"], False)
        self.assertEqual(later["codex"]["signed_in_checked_at"], after["codex"]["signed_in_checked_at"])

    def test_an_unknown_result_reads_as_null_and_a_damaged_file_is_dropped(self):
        env = Env(self)
        directory = env.state / "acp"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "signins.json").write_text(json.dumps({
            "codex": {"state": "unknown", "checked_at": 5.0}, "claude": {"state": "yes", "checked_at": 5.0},
            "pi": {"state": "signed_in", "checked_at": True}, "nope": {"state": "signed_in", "checked_at": 1.0}}))
        again = Env(self, env.state)
        found = {h["name"]: h for h in again.ok("GET", "/v1/acp/harnesses")["harnesses"]}
        self.assertIsNone(found["codex"]["signed_in"])
        self.assertEqual(found["codex"]["signed_in_checked_at"], 5.0)
        self.assertIsNone(found["claude"]["signed_in_checked_at"])
        self.assertIsNone(found["pi"]["signed_in_checked_at"])
        (directory / "signins.json").write_text("not json")
        self.assertEqual(Env(self, env.state).broker.signins, {})


if __name__ == "__main__":
    unittest.main()
