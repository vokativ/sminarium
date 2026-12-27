"""vault_wiring_test.py without a device: the answer polling of action=vault, the judgement of a session's status.json, the
test-shell job's script and its output, and the whole run with fake sessions (happy path and the failures). One drift guard checks
the runner's credential and config path tables against Vault.java's (data, not wording). adb is never started.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import json
import pathlib
import re
import sys
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(LAB))
import vault_wiring_test as vw  # noqa: E402

ALL_SEALED = {"mode": "test", "harnesses": {harness: "sealed" for harness in vw.CREDENTIAL}}


def log_for(harness):
    """The output of vw.job_script for a job that sees exactly the given harness's credential paths."""
    return "".join(f"{'VISIBLE' if path in vw.CREDENTIAL[harness] else 'SEALED'} {path}\n" for paths in vw.CREDENTIAL.values() for path in paths)


GOOD_LOG = log_for("codex")


def good_status(harness="codex", restored=None, notice=False):
    vault = {"mode": "test", "harness": harness, **{key: 7 for key in vw.TIMINGS}}
    status = {"state": "exited", "vault": vault}
    if restored:
        vault["restored"] = restored
    if notice:
        status["vault_notice"] = f"{vw.NOTICE}; put back from the last good copy: {restored}"
    return status


class SwitchTest(unittest.TestCase):
    def run_switch(self, answers, **kwargs):
        reads = iter(answers)
        with mock.patch.object(vw, "wake"), mock.patch.object(vw.time, "sleep"), mock.patch.object(vw, "adb") as adb, \
                mock.patch.object(vw, "read_private", side_effect=lambda path: next(reads)):
            return vw.switch("test", "codex", **kwargs), adb

    def test_returns_the_first_answer_that_differs_from_the_old_one(self):
        old, new = json.dumps({"mode": "off", "time_utc": "a"}), json.dumps({"mode": "test", "time_utc": "b"})
        answer, adb = self.run_switch([old, old, new])
        self.assertEqual(answer["mode"], "test")
        pairs = list(zip(adb.call_args.args, adb.call_args.args[1:]))
        self.assertIn(("vault", "test"), pairs)
        self.assertIn(("vault_harness", "codex"), pairs)

    def test_no_answer_is_an_error_not_a_hang(self):
        old = json.dumps({"mode": "off"})
        answer, _ = self.run_switch([old], wait=0)  # no time to wait for an answer
        self.assertIn("no answer", answer["error"])

    def test_a_half_written_answer_is_read_again(self):
        old, new = json.dumps({"mode": "off"}), json.dumps({"mode": "test"})
        answer, _ = self.run_switch([old, "{\"mode\": ", new])
        self.assertEqual(answer["mode"], "test")


class JudgeTest(unittest.TestCase):
    def test_all_sealed_needs_exactly_the_six_harnesses(self):
        self.assertTrue(vw.all_sealed(ALL_SEALED))
        self.assertFalse(vw.all_sealed({"harnesses": {**ALL_SEALED["harnesses"], "pi": "open"}}))
        self.assertFalse(vw.all_sealed({"harnesses": {"codex": "sealed"}}))
        self.assertFalse(vw.all_sealed({}))

    def test_session_problems(self):
        self.assertEqual(vw.session_problems(good_status(), "codex"), [])
        self.assertIn("missing unseal_millis", vw.session_problems({"state": "exited", "vault": {"mode": "test", "harness": "codex"}}, "codex"))
        self.assertTrue(vw.session_problems({"state": "exited"}, "codex"))  # no vault object: the wiring did not run
        self.assertTrue(vw.session_problems({**good_status(), "vault_error": "x"}, "codex"))
        self.assertTrue(vw.session_problems({**good_status(), "state": "failed", "error": "x"}, "codex"))
        self.assertTrue(vw.session_problems(good_status("pi"), "codex"))

    def test_the_job_script_names_every_credential_and_the_log_is_parsed(self):
        script = vw.job_script("codex")
        for paths in vw.CREDENTIAL.values():
            for path in paths:
                self.assertIn(f'"$B/{path}"', script)
                self.assertIn(f'echo "VISIBLE {path}"', script)
        self.assertEqual(vw.visible_in(GOOD_LOG), vw.own_paths("codex"))
        self.assertEqual(vw.visible_in("VISIBLE b\nVISIBLE a\nSEALED c\n"), ["a", "b"])
        self.assertEqual(vw.visible_in(None), [])

    def test_a_job_must_see_every_one_of_its_own_paths_and_no_other(self):
        for harness in vw.CREDENTIAL:
            self.assertEqual(vw.visible_in(log_for(harness)), vw.own_paths(harness))
        self.assertEqual(len(vw.own_paths("omp")), 3)  # agent.db and its -wal and -shm
        self.assertEqual(len(vw.own_paths("agy")), 2)  # the token and credentials.enc
        without_wal = log_for("omp").replace("VISIBLE harness/omp/home/.omp/agent/agent.db-wal", "SEALED harness/omp/home/.omp/agent/agent.db-wal")
        self.assertNotEqual(vw.visible_in(without_wal), vw.own_paths("omp"))


class RunJobTest(unittest.TestCase):
    def run_job(self, latest_before_and_after, status_text):
        reads = iter(latest_before_and_after)
        client = mock.Mock()
        client.submit.return_value = "job1"
        client.wait.return_value = {"state": "exited", "log_tail": GOOD_LOG}

        def read_private(path):
            if path.endswith("latest"):
                return next(reads)
            return status_text if path.endswith("status.json") else "output\n"

        with mock.patch.object(vw, "read_private", side_effect=read_private):
            return vw.run_job(client, "script"), client

    def test_the_new_session_is_read(self):
        (job, session, status, output), client = self.run_job(["old\n", "new\n"], json.dumps({"state": "exited"}))
        self.assertEqual((session, status, output), ("new", {"state": "exited"}, "output\n"))
        self.assertEqual(client.submit.call_args.args[0], "test-shell")

    def test_no_new_session_is_none(self):
        (job, session, status, output), _ = self.run_job(["same\n", "same\n"], "{}")
        self.assertIsNone(session)
        self.assertEqual(status, {})


class RunTest(unittest.TestCase):
    """run() with fake sessions: the order of the jobs and sessions, and what each check needs."""

    HAPPY = {
        "jobs": [
            ({"state": "exited", "log_tail": GOOD_LOG}, "s1", good_status(), ""),
            ({"state": "exited", "log_tail": GOOD_LOG}, "s2", good_status(restored=[vw.CONFIG["codex"]], notice=True), f"[vault] {vw.NOTICE}\n"),
            ({"state": "failed"}, "s4", {"state": "failed", "error": "java.io.IOException: unresolved: pi: unexpected plaintext at harness/pi/home/.pi/agent/auth.json while sealed; left in place"}, ""),
            ({"state": "exited", "log_tail": GOOD_LOG}, "s5", good_status(), ""),
            ({"state": "failed"}, "s6", {"state": "failed", "error": "java.io.IOException: Vault error while preparing the vault: pi: state.bin is missing"}, ""),
        ],
        "real": ("s3", {"state": "failed", "error": "java.io.IOException: Vault error while starting the vault: The test vault is on, and only the test shell runs while it is"}, ""),
    }

    def run_all(self, jobs=None, real=None, plain=(), residue_kept=True):
        jobs = iter(jobs if jobs is not None else self.HAPPY["jobs"])
        config = '{"fake": "config"}\n'

        def device_file(command):
            if command[0] == "ls":
                return "absent", ""
            if command[1].endswith(vw.CREDENTIAL["pi"][0]):
                return ("present", "planted\n") if residue_kept else ("absent", "")
            return "present", config

        answers = {"test": ALL_SEALED, "off": {"mode": "off"}}
        with mock.patch.object(vw, "switch", side_effect=lambda value, stand_in=None: answers[value]), \
                mock.patch.object(vw, "run_job", side_effect=lambda client, script: next(jobs)), \
                mock.patch.object(vw, "run_status", return_value=real or self.HAPPY["real"]), \
                mock.patch.object(vw, "device_file", side_effect=device_file), mock.patch.object(vw, "adb"), \
                mock.patch.object(vw, "plain_credentials", return_value=list(plain)):
            checks = vw.run("codex", mock.Mock())
        return {row["check"]: row["result"] for row in checks}

    def test_everything_passes_with_a_working_wiring(self):
        self.assertEqual(self.run_all(), {name: "PASS" for name in (
            "test_vault_made", "no_fake_sign_in_in_plain", "job_through_vault", "config_change_undone", "real_harness_refused",
            "unexpected_plaintext_blocks_session", "recovers_after_residue_removed", "vault_error_fails_closed", "switch_off_cleans_up")})

    def test_a_sign_in_left_in_plain_fails(self):
        results = self.run_all(plain=["claude"])
        self.assertEqual(results["no_fake_sign_in_in_plain"], "FAIL")
        self.assertEqual(results["job_through_vault"], "FAIL")

    def test_a_missing_notice_fails_the_config_check(self):
        jobs = list(self.HAPPY["jobs"])
        jobs[1] = (jobs[1][0], "s2", good_status(restored=[vw.CONFIG["codex"]], notice=False), "")
        self.assertEqual(self.run_all(jobs)["config_change_undone"], "FAIL")

    def test_a_job_that_sees_a_sibling_or_not_its_own_fails(self):
        sibling = GOOD_LOG.replace("SEALED harness/pi/home/.pi/agent/auth.json", "VISIBLE harness/pi/home/.pi/agent/auth.json")
        for log in (sibling, GOOD_LOG.replace("VISIBLE", "SEALED")):
            jobs = list(self.HAPPY["jobs"])
            jobs[0] = ({"state": "exited", "log_tail": log}, "s1", good_status(), "")
            self.assertEqual(self.run_all(jobs)["job_through_vault"], "FAIL")

    def test_a_real_harness_that_started_in_the_test_vault_fails(self):
        ran = ("s3", {"state": "exited", "argv": ["codex"], "cwd": "/data/x", "error": None}, "")
        self.assertEqual(self.run_all(real=ran)["real_harness_refused"], "FAIL")

    def test_residue_that_does_not_stop_the_session_fails(self):
        jobs = list(self.HAPPY["jobs"])
        jobs[2] = ({"state": "exited"}, "s4", good_status(), "")
        self.assertEqual(self.run_all(jobs)["unexpected_plaintext_blocks_session"], "FAIL")

    def test_residue_that_was_deleted_fails(self):
        self.assertEqual(self.run_all(residue_kept=False)["unexpected_plaintext_blocks_session"], "FAIL")

    def test_a_vault_error_that_still_ran_the_harness_fails(self):
        jobs = list(self.HAPPY["jobs"])
        jobs[4] = ({"state": "exited"}, "s6", {"state": "exited", "argv": ["x"], "error": None}, "")
        self.assertEqual(self.run_all(jobs)["vault_error_fails_closed"], "FAIL")

    def test_a_test_vault_that_did_not_start_stops_at_once(self):
        with mock.patch.object(vw, "switch", return_value={"error": "The real vault is on"}):
            checks = vw.run("codex", mock.Mock())
        self.assertEqual([row["result"] for row in checks], ["FAIL"])


class DriftTest(unittest.TestCase):
    """The credential and config tables the test stands on are the vault's own (a table of paths, not any wording)."""

    vault = (LAB / "src" / "Vault.java").read_text()

    def test_the_first_paths_are_the_vaults(self):
        credentials = {}
        for name, body in re.findall(r'CREDENTIALS\.put\("(\w+)", Arrays\.asList\(([^;]*?)\)\);', self.vault, re.S):
            credentials[name] = re.findall(r'"([^"]+)"', body)
        config = dict(re.findall(r'CONFIG\.put\("(\w+)", Arrays\.asList\("([^"]+)"', self.vault))
        self.assertEqual(credentials, vw.CREDENTIAL)  # every path of every harness, in order
        self.assertEqual(config, vw.CONFIG)


if __name__ == "__main__":
    unittest.main()
