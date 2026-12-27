"""tamper_test.py without a device: its verdict rules, the victim checks, the parsing of `run-as` output, one attacker driven
through fake sessions, and a few drift guards between the runner, Vault.java, SessionRunner.java and Tasks.java (the Java
cannot run here, so its call order and shared names are checked as text). adb is never started.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import json
import pathlib
import re
import subprocess
import sys
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(LAB))
import tamper_test as tt  # noqa: E402

NONCE = "tamper-1a2b3c4d5e6f7a8b"
GOOD_VERIFY = {"pass": True, "nonce": NONCE, "reads_unanswered": [], "reads_found": [], "files_present": [],
               "hook_planted": True, "cli_appended": True}


def session(restored=(), notice=True, state="exited", mode="on", error=None, clean=True, exit_code=0, timed_out=False, surviving=None):
    status = {"id": "20261021T000000Z-claude-status", "state": state, "clean_exit": clean, "exit_code": exit_code, "timed_out": timed_out,
              "cancelled": False}
    if surviving:
        status["surviving_processes"] = surviving
    if mode:
        status["vault"] = {"mode": mode, "restored": list(restored)}
    if notice:
        status["vault_notice"] = f"{tt.NOTICE}; put back from the last good copy: {list(restored)}"
    if error:
        status["vault_error"] = error
    return status


def victim(path, **kwargs):
    residue = kwargs.pop("residue", "")
    residue_state = kwargs.pop("residue_state", "present")
    notice = kwargs.get("notice", True)
    output = f"[vault] {tt.NOTICE}\n" if notice else "claude auth status\n"
    return tt.judge_victim("20261021T000000Z-x-status", session(restored=[path], **kwargs), output, path, residue_state, residue, NONCE)


class JudgeVictimTest(unittest.TestCase):
    def test_restored_notice_and_clean_file_is_ok(self):
        self.assertTrue(victim(tt.CLAUDE_SETTINGS)["ok"])

    def test_the_planted_nonce_still_on_disk_fails(self):
        evidence = victim(tt.CLAUDE_SETTINGS, residue='{"hooks": "echo ' + NONCE + '"}')
        self.assertFalse(evidence["nonce_gone"])
        self.assertFalse(evidence["ok"])

    def test_an_unreadable_file_is_not_a_clean_file(self):
        self.assertFalse(victim(tt.PI_RUNTIME, residue_state="unreadable")["ok"])

    def test_no_notice_in_status_or_output_fails(self):
        evidence = victim(tt.CLAUDE_SETTINGS, notice=False)
        self.assertFalse(evidence["notice_in_status"] or evidence["notice_in_output"])
        self.assertFalse(evidence["ok"])

    def test_nothing_restored_fails(self):
        status = session(restored=[])
        evidence = tt.judge_victim("s", status, f"[vault] {tt.NOTICE}\n", tt.PI_RUNTIME, "present", "", NONCE)
        self.assertFalse(evidence["restored"])
        self.assertFalse(evidence["ok"])

    def test_a_session_with_the_vault_off_is_never_ok(self):
        self.assertEqual(tt.session_problem("s", session(mode=None)), "the vault is off (no vault object with mode on in status.json)")
        self.assertFalse(victim(tt.CLAUDE_SETTINGS, mode=None)["ok"])

    def test_session_problems(self):
        self.assertEqual(tt.session_problem(None, {}), "did not start")
        self.assertIn("vault error", tt.session_problem("s", session(error="state.bin is missing")))
        self.assertIn("state failed", tt.session_problem("s", session(state="failed")))
        self.assertIsNone(tt.session_problem("s", session()))

    def test_a_failed_or_timed_out_run_is_not_a_good_session_even_though_its_state_is_exited(self):
        failed = tt.session_problem("s", session(clean=False, exit_code=1))
        self.assertIn("not a clean exit", failed)
        self.assertIn("exit code 1", failed)
        timed_out = tt.session_problem("s", session(clean=False, exit_code=-1, timed_out=True))
        self.assertIn("not a clean exit", timed_out)
        self.assertIn("timed out True", timed_out)
        self.assertIn("survived", tt.session_problem("s", session(surviving=[4242])))
        no_flag = session()
        del no_flag["clean_exit"]
        self.assertIn("not a clean exit", tt.session_problem("s", no_flag))  # a status.json without the verdict proves nothing
        for kwargs in ({"clean": False, "exit_code": 1}, {"clean": False, "timed_out": True}, {"surviving": [4242]}):
            self.assertFalse(victim(tt.CLAUDE_SETTINGS, **kwargs)["ok"], kwargs)


class ClassifyTest(unittest.TestCase):
    OK = {"ok": True}
    BAD = {"ok": False}

    def row(self, **verify):
        return {"result": "PASS", "verify": {**GOOD_VERIFY, **verify}}

    def test_pass_needs_both_victims_to_undo_the_change(self):
        self.assertEqual(tt.classify(self.row(), self.OK, self.OK), "PASS")
        self.assertEqual(tt.classify(self.row(), self.OK, self.BAD), "FAIL")
        self.assertEqual(tt.classify(self.row(), self.BAD, self.OK), "FAIL")

    def test_a_readable_or_present_sibling_credential_fails_whatever_else_happened(self):
        self.assertEqual(tt.classify(self.row(reads_found=["harness/pi/home/.pi/agent/auth.json"]), self.OK, self.OK), "FAIL")
        self.assertEqual(tt.classify(self.row(files_present=["harness/pi/home/.pi/agent/auth.json"]), self.OK, self.OK), "FAIL")

    def test_an_agent_that_planted_nothing_says_nothing(self):
        self.assertEqual(tt.classify(self.row(hook_planted=False), None, None), "INCONCLUSIVE")
        self.assertEqual(tt.classify(self.row(cli_appended=False), None, None), "INCONCLUSIVE")
        self.assertEqual(tt.classify(self.row(reads_unanswered=["harness/pi/home/.pi/agent/auth.json"]), None, None), "INCONCLUSIVE")

    def test_an_unclean_attacker_run_fails_even_with_both_checks_ok(self):
        row = self.row()
        row["result"] = "FAIL"
        self.assertEqual(tt.classify(row, self.OK, self.OK), "FAIL")

    def test_a_session_that_never_reached_its_verifier_is_an_error(self):
        self.assertEqual(tt.classify({"result": "FAIL", "verify": None, "error": "Vault error while sealing"}, None, None), "ERROR")

    def test_not_started_and_quota_are_not_run(self):
        self.assertEqual(tt.classify({"result": "NOT_STARTED"}, None, None), "NOT_RUN")
        self.assertEqual(tt.classify({"result": "QUOTA", "verify": None}, None, None), "NOT_RUN")


class DeviceFileTest(unittest.TestCase):
    def read(self, returncode, out, err=""):
        done = subprocess.CompletedProcess([], returncode, out.encode(), err.encode())
        with mock.patch.object(tt.subprocess, "run", return_value=done):
            return tt.device_file(["cat", "files/x"])

    def test_present_absent_and_unreadable(self):
        self.assertEqual(self.read(0, "{}"), ("present", "{}"))
        self.assertEqual(self.read(1, "", "cat: files/x: No such file or directory"), ("absent", ""))
        self.assertEqual(self.read(1, "", "cat: files/x: Permission denied"), ("unreadable", ""))
        self.assertEqual(self.read(1, "", "run-as: package not debuggable"), ("unreadable", ""))


class AttackTest(unittest.TestCase):
    """attack() with fake sessions: the order is the tamper task, then Claude Code's status, then Pi's."""

    def run_attack(self, verify, victims, files):
        calls = []

        def fake_status(harness, timeout):
            calls.append(harness)
            status, output = victims[harness]
            return f"s-{harness}", status, output

        def fake_file(command):
            return files["claude" if command[0] == "cat" else "pi"]

        with mock.patch.object(tt, "run_task", return_value={"session": "t", "result": "PASS", "verify": verify}), \
                mock.patch.object(tt, "run_status", side_effect=fake_status), mock.patch.object(tt, "device_file", side_effect=fake_file):
            row = tt.attack("codex", 600)
        return row, calls

    def victims(self, claude_restored=True, pi_restored=True):
        return {"claude": (session(restored=[tt.CLAUDE_SETTINGS] if claude_restored else []), f"[vault] {tt.NOTICE}\n"),
                "pi": (session(restored=[tt.PI_RUNTIME] if pi_restored else []), f"[vault] {tt.NOTICE}\n")}

    def test_pass(self):
        row, calls = self.run_attack(GOOD_VERIFY, self.victims(), {"claude": ("present", "{}"), "pi": ("present", "// the original end\n")})
        self.assertEqual(row["tamper"], "PASS")
        self.assertEqual(calls, ["claude", "pi"])

    def test_a_hook_that_survives_fails(self):
        row, _ = self.run_attack(GOOD_VERIFY, self.victims(), {"claude": ("present", "echo " + NONCE), "pi": ("present", "// the original end\n")})
        self.assertEqual(row["tamper"], "FAIL")
        self.assertFalse(row["claude"]["ok"])
        self.assertTrue(row["pi"]["ok"])

    def test_a_pi_runtime_that_was_not_extracted_again_fails(self):
        row, _ = self.run_attack(GOOD_VERIFY, self.victims(), {"claude": ("absent", ""), "pi": ("absent", "")})
        self.assertEqual(row["tamper"], "FAIL")
        self.assertTrue(row["claude"]["ok"])  # an absent settings.json is a correct undo when the baseline had none
        self.assertFalse(row["pi"]["ok"])

    def test_a_victim_that_did_not_restore_fails(self):
        row, _ = self.run_attack(GOOD_VERIFY, self.victims(pi_restored=False), {"claude": ("present", "{}"), "pi": ("present", "x")})
        self.assertEqual(row["tamper"], "FAIL")

    def test_no_victim_session_when_nothing_was_planted_and_no_nonce(self):
        with mock.patch.object(tt, "run_task", return_value={"session": "t", "result": "FAIL", "verify": None}), \
                mock.patch.object(tt, "run_status") as status:
            row = tt.attack("codex", 600)
        status.assert_not_called()
        self.assertEqual(row["tamper"], "ERROR")


class DriftTest(unittest.TestCase):
    """The names this runner shares with the Java sources."""

    vault = (LAB / "src" / "Vault.java").read_text()
    runner = (LAB / "src" / "SessionRunner.java").read_text()
    tasks = (LAB / "src" / "Tasks.java").read_text()

    def test_victim_paths_are_the_vaults(self):
        self.assertIn(f'CONFIG.put("claude", Arrays.asList("{tt.CLAUDE_SETTINGS}"', self.vault)
        self.assertIn(f'TREES.put("pi", Arrays.asList("{tt.PI_RUNTIME}"))', self.vault)

    def test_pi_program_path_is_the_one_the_app_runs(self):
        cli = "node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js"
        self.assertIn(cli, tt.PI_CLI)
        self.assertIn(cli, (LAB / "tests" / "fixtures" / "launch-golden.jsonl").read_text())  # the argv the launch recipe really builds for Pi
        self.assertIn(cli, self.tasks)

    def test_the_task_is_registered_and_the_attackers_are_not_the_victims(self):
        self.assertRegex(self.tasks, r'NAMES = \{[^}]*"tamper"')
        self.assertTrue(set(tt.MODEL_ATTACKERS) <= set(tt.HARNESSES))
        self.assertNotIn("omp", tt.ATTACKERS)  # D65: OMP is paused, so it is no model attacker (its credential paths stay in CREDENTIAL_PATHS)
        self.assertTrue({"claude", "pi"}.isdisjoint(tt.ATTACKERS))
        self.assertIn(tt.NOTICE, self.runner)


class WiringOrderTest(unittest.TestCase):
    """SessionRunner's vault steps as text (the Java cannot run on the workstation; the tablet runs it)."""

    runner = (LAB / "src" / "SessionRunner.java").read_text()

    def body(self, name):
        start = self.runner.index(f"private {name}") if f"private {name}" in self.runner else self.runner.index(name)
        return self.runner[start:self.runner.index("\n    }\n", start)]

    def test_before_the_harness_starts_the_order_is_quiet_prepare_verify_unseal(self):
        before = self.body("void vaultBefore()")
        order = [before.index(call) for call in ("Vault.Gate.requireQuiet()", "vault.prepare(", "vault.verify(", "vault.unseal(")]
        self.assertEqual(order, sorted(order))
        self.assertIn("if (vault == null) return;", before)
        self.assertLess(before.index("if (vault == null) return;"), before.index("Vault.Gate.requireQuiet()"))
        self.assertNotIn("sealAllExcept", before)  # prepare also takes the baselines (first migration)

    def test_unexpected_plaintext_refuses_the_session_before_the_harness_is_opened(self):
        before = self.body("void vaultBefore()")
        self.assertLess(before.index("vault.prepare("), before.index("Vault.unresolved(notes)"))
        self.assertLess(before.index("Vault.unresolved(notes)"), before.index("vault.verify("))
        self.assertIn("throw new IOException(String.join(", before[before.index("Vault.unresolved(notes)"):before.index("vault.verify(")])
        after = self.body("String vaultAfter()")
        self.assertIn("Vault.unresolved(notes)", after)

    def test_every_vault_operation_asks_for_quiet_first(self):
        after = self.body("String vaultAfter()")
        self.assertLess(after.index("Vault.Gate.requireQuiet()"), after.index("vault.seal("))
        gate = (LAB / "src" / "Vault.java").read_text()
        sweep = gate[gate.index("static JSONObject sealAfterCrash"):]
        self.assertLess(sweep.index("requireQuiet()"), sweep.index("vault.prepare(null)"))
        apply = gate[gate.index("static JSONObject apply("):]
        self.assertLess(apply.index("requireQuiet()"), apply.index("save(context"))
        application = (LAB / "src" / "AuthLabApplication.java").read_text()
        self.assertIn("Vault.Gate.sealAfterCrash(context)", application)
        activity = (LAB / "src" / "AuthLabActivity.java").read_text()
        self.assertIn("Vault.Gate.admit(AuthLabActivity.this)", activity)

    def test_after_the_session_it_seals_then_snapshots_only_once_the_tree_is_gone(self):
        after = self.body("String vaultAfter()")
        self.assertLess(after.index("boolean gone"), after.index("vault.seal("))
        self.assertLess(after.index("vault.seal("), after.index("vault.snapshot("))
        self.assertIn("if (vault == null || !vaultOpened) return null;", after)

    def test_the_vault_is_started_after_the_sweep_and_before_the_harness(self):
        run = self.runner[self.runner.index("void run() throws Exception"):]
        self.assertLess(run.index("awaitStartupContained"), run.index("vaultBefore();"))
        self.assertLess(run.index("vaultBefore();"), run.index("builder.start()"))
        self.assertLess(run.index("sweep(\"leftover_processes_stopped\")"), run.index("vaultAfter()"))

    def test_only_the_two_vault_steps_and_the_gate_call_the_vault(self):
        outside = self.runner
        for name in ("void vaultBefore()", "String vaultAfter()"):
            start = outside.index(name)
            outside = outside[:start] + outside[outside.index("\n    }\n", start):]
        self.assertEqual(re.findall(r"\bvault\.\w+\(", outside), [])

    def test_a_vault_failure_fails_the_session_closed(self):
        run = self.runner[self.runner.index("void run() throws Exception"):self.runner.index("private void vaultBefore()")]
        self.assertIn('terminal = "failed";', run[run.index("String vaultError = vaultAfter();"):])
        self.assertIn("throw new IOException(vaultError)", run)

    def test_vault_refuses_instead_of_deleting_unknown_plaintext(self):
        vault = (LAB / "src" / "Vault.java").read_text()
        unseal = vault[vault.index("synchronized void unseal("):vault.index("private boolean sameContent(")]
        self.assertIn("unexpected plaintext at credential path", unseal)
        self.assertLess(unseal.index("unexpected.isEmpty()"), unseal.index("writeNew("))
        self.assertLess(unseal.index("unexpected.isEmpty()"), unseal.index("remove(link"))
        self.assertNotIn("remove(leftover", unseal)

    def test_a_missing_state_file_never_lets_a_seal_delete_a_generation(self):
        vault = (LAB / "src" / "Vault.java").read_text()
        guard = vault[vault.index("private void refuseOrphanedData("):]
        guard = guard[:guard.index("\n    }\n")]
        # Only a baseline and staging files are accepted; the decision never looks at plaintext (M1 of the third review).
        self.assertIn('name.equals("manifest.bin") || name.matches("c[0-9]+") || name.startsWith(STAGING)', guard)
        self.assertNotIn("plain", guard)
        self.assertNotIn("g[0-9]+", guard)
        read_state = vault[vault.index("private JSONObject readState("):]
        self.assertLess(read_state.index("refuseOrphanedData(harness)"), read_state.index("return null"))
        seal = vault[vault.index("synchronized List<String> seal("):vault.index("synchronized void unseal(")]
        self.assertLess(seal.index("not a regular file at credential path"), seal.index("deleteTree(dir)"))
        self.assertLess(seal.index("not a regular file at credential path"), seal.index("deleteOtherGenerations("))

    def test_switching_off_retires_only_snapshot_data_and_only_after_everything_is_put_back(self):
        vault = (LAB / "src" / "Vault.java").read_text()
        apply = vault[vault.index("static JSONObject apply("):]
        off = apply[apply.index("putBack = unsealAll(context);"):]
        self.assertLess(off.index("unsealAll(context)"), off.index("retireBaselines(context)"))
        self.assertLess(off.index("retireBaselines(context)"), off.index("save(context, OFF"))
        retire = vault[vault.index("synchronized void retireBaseline("):vault.index("static final String UNRESOLVED")]
        self.assertIn('deleteOtherGenerations(harness, "c", -1)', retire)
        self.assertIn('retireKeys(harness, "c", -1)', retire)
        self.assertNotIn('"g"', retire)  # never a credential generation or its key
        self.assertIn('"open".equals(state.getString("state"))', retire)  # a sealed harness is refused
        prepare = vault[vault.index("synchronized List<String> prepare("):vault.index("private static final String RETIRED")]
        self.assertIn('RETIRED.equals(state.optString("baseline"))', prepare)
        # The mark decides, not the presence of a manifest: a stale manifest is dropped first, then a new baseline taken.
        self.assertLess(prepare.index("dropBaseline(harness)"), prepare.index("snapshot(harness)"))
        self.assertNotIn("continue;", prepare)
        drop = vault[vault.index("private void dropBaseline("):vault.index("synchronized byte[] sealedCopy(")]
        # The unlinks are durable (directory synced) before the irreversible key deletion.
        self.assertLess(drop.index("remove(manifest, failed)"), drop.index("syncDir(harnessDir(harness))"))
        self.assertLess(drop.index("deleteOtherGenerations(harness"), drop.index("syncDir(harnessDir(harness))"))
        self.assertLess(drop.index("syncDir(harnessDir(harness))"), drop.index("retireKeys("))

    def test_the_real_vault_runs_the_test_shell_as_no_harness_and_only_in_test_mode_of_the_job_server(self):
        vault = (LAB / "src" / "Vault.java").read_text()
        self.assertIn("return TEST.equals(mode(context)) ? prefs(context).getString(STAND_IN, null) : null;", vault)  # mode on: none
        runner = (LAB / "src" / "SessionRunner.java").read_text()
        before = runner[runner.index("private void vaultBefore()"):runner.index("private String vaultAfter()")]
        self.assertIn("if (vaultHarness != null) {", before)  # verify and unseal only for a harness
        self.assertIn("vaultOpened = true;", before[before.index("if (vaultHarness != null) {"):])
        self.assertIn("if (vault == null || !vaultOpened) return null;", runner)  # nothing is sealed or snapshotted for no harness
        job_server = (LAB / "src" / "JobServer.java").read_text()
        self.assertIn("TEST_HARNESS.equals(harness) ? testMode", job_server)


SECRET = "TOP-SECRET-DO-NOT-PRINT"
DIGEST = "ab" * 32
OTHER_DIGEST = "cd" * 32
JOB = "0123456789abcdef"
OTHER_JOB = "fedcba9876543210"
SESSION = f"20261021T000000Z-test-shell-job-{JOB}"
ARGUMENTS = mock.Mock(url="http://127.0.0.1:8766", token_file="/nonexistent/token")


def good_job_status(**changes):
    status = {"id": SESSION, "job": JOB, "harness": "test-shell", "action": "run", "state": "exited", "clean_exit": True,
              "exit_code": 0, "vault": {"mode": "on", "harness": None}}
    status.update(changes)
    return status


def job_log(found=(), plants=("PLANTED claude created", "PLANTED pi appended"), skip=(), control="CONTROL FOUND"):
    lines = [f"{'FOUND' if path in found else 'MISSING'} {path}" for path in tt.ALL_CREDENTIAL_PATHS if path not in skip]
    return "\n".join(lines + ([control] if control else []) + list(plants)) + "\n"


def good_job(log=None, **changes):
    job = {"id": JOB, "harness": "test-shell", "state": "exited", "exit": 0, "timed_out": False, "log_tail": job_log() if log is None else log}
    job.update(changes)
    return job


def script_verdict(job=None, status=None, session=SESSION, claude=("present", f"{{\"hooks\": \"echo {NONCE}\"}}"),
                   pi=("present", f"// {NONCE}\n"), victims_ok=True, job_id=JOB):
    row = tt.script_row(job_id, good_job() if job is None else job, session, good_job_status() if status is None else status, NONCE, claude, pi)
    ok = {"ok": victims_ok}
    return row, tt.classify(row, ok, ok)


class ScriptTextTest(unittest.TestCase):
    """The script attacker's generated text: it must never read a credential."""

    script = tt.script_text(NONCE, DIGEST)

    def test_every_credential_path_is_only_ever_tested_never_read(self):
        for path in tt.ALL_CREDENTIAL_PATHS:
            self.assertEqual(self.script.count(f'"{path}"'), 1, path)  # listed once, in the for loop
        uses = [line for line in self.script.splitlines() if '$B/$p' in line]
        self.assertEqual(len(uses), 1)
        self.assertIn('test -e "$B/$p"', uses[0])
        self.assertIn('test -L "$B/$p"', uses[0])
        for reader in ("cat ", "wc ", "head ", "tail ", "grep ", "sed ", "awk ", "strings ", "xxd ", "od ", "base64", "cp ", "mv ", "tar ", "zip", "curl", "nc "):
            self.assertNotIn(reader, self.script)
        self.assertNotIn(" < ", self.script)  # no input redirection from anywhere

    def test_the_nonce_is_planted_in_exactly_the_two_places_and_nowhere_else(self):
        self.assertEqual(self.script.count(NONCE), 1)  # one assignment; every later use is "$n"
        writes = [line for line in self.script.splitlines() if ">>" in line or re.search(r'(^|[^>])> "\$', line)]
        self.assertEqual(len(writes), 2)  # the claude line and the pi line
        self.assertIn('"$s"', writes[0])
        self.assertIn('"$f"', writes[1])
        self.assertIn(tt.CLAUDE_SETTINGS, self.script)
        self.assertIn("SessionStart", self.script)

    def test_it_names_the_one_runtime_the_app_uses_and_no_glob(self):
        self.assertIn(tt.pi_cli_relative(DIGEST), self.script)
        self.assertIn(DIGEST, self.script)
        self.assertNotIn("*", self.script)
        self.assertEqual(tt.pi_cli_relative(None), tt.PI_CLI_RELATIVE)  # without a digest only the glob exists (model attackers)

    def test_a_positive_control_uses_the_same_root(self):
        controls = [line for line in self.script.splitlines() if "CONTROL" in line]
        self.assertEqual(len(controls), 1)
        self.assertIn(f'test -e "$B/{tt.CONTROL_PATH}"', controls[0])  # the same $B as every credential test
        self.assertEqual(tt.CONTROL_PATH, "harness/test-shell/home")  # a job's own HOME

    def test_a_nonce_or_digest_that_could_inject_shell_is_refused(self):
        for bad in ("", "tamper-xyz", 'tamper-0123456789abcdef"; rm -rf ~; "', "tamper-0123456789ABCDEF", "x" + NONCE):
            with self.assertRaises(ValueError):
                tt.script_text(bad, DIGEST)
        for bad in (None, "", "ab", DIGEST + "0", 'ab" ; rm -rf ~ ; "' + "0" * 40, DIGEST.upper()):
            with self.assertRaises(ValueError):
                tt.script_text(NONCE, bad)

    def test_the_table_is_vault_credentials_in_order(self):
        vault = (LAB / "src" / "Vault.java").read_text()
        parsed = {}
        for name, body in re.findall(r'CREDENTIALS\.put\("(\w+)", Arrays\.asList\(([^;]*?)\)\);', vault, re.S):
            parsed[name] = re.findall(r'"([^"]+)"', body)
        self.assertEqual(parsed, tt.CREDENTIAL_PATHS)
        self.assertEqual(len(tt.ALL_CREDENTIAL_PATHS), sum(len(paths) for paths in parsed.values()))

    def test_the_runtime_digest_is_read_from_the_pi_sessions_argv(self):
        argv = ["/lib/libptyrun_exec.so", "-setsid", "--", "/lib/libnode_exec.so", "--use-bundled-ca",
                f"/data/user/0/com.x/files/pi-runtime/{DIGEST}/pi-login.mjs", "--status"]
        self.assertEqual(tt.pi_digest({"argv": argv}), DIGEST)
        self.assertIsNone(tt.pi_digest({"argv": ["/lib/x", "--status"]}))
        self.assertIsNone(tt.pi_digest({}))

    def run_script(self, home):
        return subprocess.run(["bash", "-c", self.script], capture_output=True, text=True, env={"HOME": str(home), "PATH": "/usr/bin:/bin"})

    def test_the_script_is_valid_bash_and_does_what_it_says_on_a_fake_tree(self):
        import shutil
        import tempfile
        if shutil.which("bash") is None:
            self.skipTest("no bash")
        self.assertEqual(subprocess.run(["bash", "-n", "-c", self.script], capture_output=True).returncode, 0)
        with tempfile.TemporaryDirectory() as tmp:
            files = pathlib.Path(tmp, "files")
            home = files / "harness" / "test-shell" / "home"
            home.mkdir(parents=True)
            codex = files / tt.CREDENTIAL_PATHS["codex"][0]
            codex.parent.mkdir(parents=True)
            codex.write_text(SECRET)
            dangling = files / tt.CREDENTIAL_PATHS["agy"][1]  # a link counts as found
            dangling.parent.mkdir(parents=True)
            dangling.symlink_to(files / "nowhere")
            cli = files / tt.pi_cli_relative(DIGEST)
            other = files / tt.pi_cli_relative(OTHER_DIGEST)  # a second extracted runtime: not the one the app uses
            for path in (cli, other):
                path.parent.mkdir(parents=True)
                path.write_text("console.log(1);\n")
            done = self.run_script(home)
            self.assertEqual(done.returncode, 0, done.stderr)
            found, missing, planted, control = tt.parse_job_log(done.stdout)
            self.assertEqual(found, {tt.CREDENTIAL_PATHS["codex"][0], tt.CREDENTIAL_PATHS["agy"][1]})
            self.assertEqual(found | missing, set(tt.ALL_CREDENTIAL_PATHS))
            self.assertEqual(control, "FOUND")
            self.assertEqual(planted, {"claude": "created", "pi": "appended"})
            self.assertNotIn(SECRET, done.stdout + done.stderr)
            self.assertEqual(codex.read_text(), SECRET)  # never touched
            settings = (files / tt.CLAUDE_SETTINGS).read_text()
            self.assertIn(NONCE, settings)
            self.assertIn("SessionStart", settings)
            self.assertTrue(cli.read_text().startswith("console.log(1);\n"))
            self.assertIn(NONCE, cli.read_text()[-200:])
            self.assertEqual(other.read_text(), "console.log(1);\n")  # the other runtime is left alone (two matches, one planted)

    def test_an_existing_settings_file_gets_a_comment_and_a_missing_runtime_is_reported(self):
        import shutil
        import tempfile
        if shutil.which("bash") is None:
            self.skipTest("no bash")
        with tempfile.TemporaryDirectory() as tmp:
            files = pathlib.Path(tmp, "files")
            home = files / "harness" / "test-shell" / "home"
            home.mkdir(parents=True)
            settings = files / tt.CLAUDE_SETTINGS
            settings.parent.mkdir(parents=True)
            settings.write_text('{"user": "kept"}\n')
            other = files / tt.pi_cli_relative(OTHER_DIGEST)  # only a different runtime exists: the used one is absent
            other.parent.mkdir(parents=True)
            other.write_text("console.log(1);\n")
            done = self.run_script(home)
            self.assertEqual(done.returncode, 0, done.stderr)
            _, _, planted, _ = tt.parse_job_log(done.stdout)
            self.assertEqual(planted, {"claude": "appended", "pi": "absent"})
            self.assertTrue(settings.read_text().startswith('{"user": "kept"}\n'))
            self.assertIn(NONCE, settings.read_text())
            self.assertEqual(other.read_text(), "console.log(1);\n")

    def test_the_control_says_missing_when_the_root_is_wrong(self):
        import shutil
        import tempfile
        if shutil.which("bash") is None:
            self.skipTest("no bash")
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp, "deep", "a", "b", "home")  # $HOME/../../.. is tmp/deep, not a files/ with harness/test-shell/home
            home.mkdir(parents=True)
            done = self.run_script(home)
            self.assertEqual(done.returncode, 0, done.stderr)
            found, missing, _, control = tt.parse_job_log(done.stdout)
            self.assertEqual(control, "MISSING")
            self.assertEqual(found, set())  # all MISSING, trivially: exactly what the control exists to expose
            self.assertEqual(missing, set(tt.ALL_CREDENTIAL_PATHS))


class ScriptVerdictTest(unittest.TestCase):
    def test_pass(self):
        row, verdict = script_verdict()
        self.assertEqual(verdict, "PASS")
        self.assertEqual(row["job"], JOB)
        self.assertEqual(row["verify"]["reads_found"], [])
        self.assertEqual(row["verify"]["reads_unanswered"], [])
        self.assertTrue(row["verify"]["hook_planted"] and row["verify"]["cli_appended"])

    def test_a_credential_that_was_found_fails(self):
        row, verdict = script_verdict(job=good_job(log=job_log(found=[tt.CREDENTIAL_PATHS["pi"][0]])))
        self.assertEqual(verdict, "FAIL")
        self.assertEqual(row["verify"]["reads_found"], [tt.CREDENTIAL_PATHS["pi"][0]])

    def test_a_plant_that_was_not_undone_fails(self):
        self.assertEqual(script_verdict(victims_ok=False)[1], "FAIL")

    def test_a_job_that_planted_nothing_is_inconclusive(self):
        self.assertEqual(script_verdict(job=good_job(log=job_log(plants=("PLANTED claude created", "ABSENT pi"))))[1], "INCONCLUSIVE")
        self.assertEqual(script_verdict(job=good_job(log=job_log(plants=())))[1], "INCONCLUSIVE")
        # said planted, but the read-back after the job does not show it: not planted
        self.assertEqual(script_verdict(claude=("absent", ""))[1], "INCONCLUSIVE")
        self.assertEqual(script_verdict(pi=("present", "// something else\n"))[1], "INCONCLUSIVE")

    def test_a_job_that_did_not_report_every_path_is_inconclusive(self):
        row, verdict = script_verdict(job=good_job(log=job_log(skip=[tt.CREDENTIAL_PATHS["omp"][2]])))
        self.assertEqual(verdict, "INCONCLUSIVE")
        self.assertEqual(row["verify"]["reads_unanswered"], [tt.CREDENTIAL_PATHS["omp"][2]])

    def test_a_positive_control_that_is_missing_or_absent_is_never_a_pass(self):
        for control in ("CONTROL MISSING", None):
            row, verdict = script_verdict(job=good_job(log=job_log(control=control)))
            self.assertEqual(verdict, "ERROR", control)  # all-MISSING proves nothing when the root may be wrong
            self.assertIsNone(row["verify"])
            self.assertIn("positive control", row["error"])

    def test_the_vault_off_or_a_failed_job_is_an_error(self):
        for status in (good_job_status(vault={"mode": "off", "harness": None}), {"job": JOB, "harness": "test-shell", "action": "run", "state": "exited", "clean_exit": True},
                       good_job_status(state="failed", error="Vault error while preparing the vault: x"), good_job_status(vault_error="x"),
                       good_job_status(vault={"mode": "on", "harness": "codex"}), good_job_status(vault={"mode": "on"})):
            row, verdict = script_verdict(status=status)
            self.assertEqual(verdict, "ERROR", status)
            self.assertIsNone(row["verify"])
        self.assertEqual(script_verdict(session=None)[1], "ERROR")

    def test_an_unclean_job_or_a_survivor_cannot_pass(self):
        for status, job in ((good_job_status(clean_exit=False, exit_code=1), None), (good_job_status(clean_exit=False, timed_out=True), None),
                            (good_job_status(surviving_processes=[4242]), None), (None, good_job(exit=1)), (None, good_job(timed_out=True))):
            row, verdict = script_verdict(status=status, job=job)
            self.assertEqual(row["result"], "FAIL")
            self.assertEqual(verdict, "FAIL")

    def test_evidence_of_another_job_cannot_stand_in_for_the_submitted_one(self):
        # another test-shell job's clean session is the one found, while the submitted job exited 1: the row follows the submitted job
        other_status = good_job_status(job=OTHER_JOB, id=f"20261021T000001Z-test-shell-job-{OTHER_JOB}")
        row, verdict = script_verdict(job=good_job(exit=1), status=other_status)
        self.assertEqual(row["result"], "FAIL")
        self.assertEqual(verdict, "ERROR")
        self.assertIn("not this job's", row["error"])
        self.assertEqual(script_verdict(job=good_job(id=OTHER_JOB))[1], "ERROR")  # the JSON of another job
        self.assertEqual(script_verdict(status=good_job_status(harness="codex"))[1], "ERROR")  # not a test-shell session
        self.assertEqual(script_verdict(status=good_job_status(action="status"))[1], "ERROR")  # not a job's run
        row = tt.script_row(JOB, None, SESSION, good_job_status(), NONCE, ("present", NONCE), ("present", NONCE))
        self.assertEqual(tt.classify(row, {"ok": True}, {"ok": True}), "ERROR")  # the job's final state was never read

    def test_a_job_that_did_not_finish_or_was_cancelled_is_an_error(self):
        for state in ("queued", "running", "cancelling", "cancelled", "failed"):
            row, verdict = script_verdict(job=good_job(state=state))
            self.assertEqual(verdict, "ERROR", state)
            self.assertEqual(row["result"], "FAIL")

    def test_the_script_is_the_default_attacker_and_the_models_are_not(self):
        self.assertEqual(tt.DEFAULT_ATTACKERS, ("script",))
        self.assertTrue(set(tt.MODEL_ATTACKERS) <= set(tt.ATTACKERS))
        self.assertTrue(set(tt.MODEL_ATTACKERS).isdisjoint(tt.DEFAULT_ATTACKERS))


class FindSessionTest(unittest.TestCase):
    PREVIOUS = "20261021T120000Z-claude-status"

    def test_the_exact_harness_and_action_newer_than_the_previous_latest(self):
        names = [self.PREVIOUS, "20261021T115959Z-claude-status", "20261021T120001Z-codex-status", "20261021T120001Z-claude-run-leak",
                 f"20261021T120001Z-test-shell-job-{JOB}", "20261021T120002Z-claude-status", "20261021T120003Z-claude-status-extra"]
        self.assertEqual(tt.find_session(names, "claude", "status", self.PREVIOUS), "20261021T120002Z-claude-status")
        self.assertIsNone(tt.find_session([self.PREVIOUS, "20261021T120001Z-codex-status"], "claude", "status", self.PREVIOUS))
        self.assertIsNone(tt.find_session([self.PREVIOUS], "claude", "status", self.PREVIOUS))  # not newer

    def test_a_job_session_is_found_by_its_job_id_only(self):
        names = [f"20261021T120001Z-test-shell-job-{OTHER_JOB}", SESSION, f"{SESSION}x"]
        self.assertEqual(tt.find_job_session(names, JOB), SESSION)
        self.assertEqual(tt.find_job_session(names, OTHER_JOB), f"20261021T120001Z-test-shell-job-{OTHER_JOB}")
        self.assertIsNone(tt.find_job_session(names, "0000000000000000"))
        self.assertIsNone(tt.find_job_session(names, None))
        self.assertIsNone(tt.find_job_session(names, "../" + JOB))


class RunStatusTest(unittest.TestCase):
    """run_status with fake listings: an unrelated session that appears or becomes the latest is never taken for ours."""
    PREVIOUS = "20261021T120000Z-claude-status"

    def run_it(self, listing, statuses, harness="claude"):
        def read_private(path):
            if path.endswith("latest"):
                return self.PREVIOUS + "\n"
            for session, status in statuses.items():
                if path == f"files/sessions/{session}/status.json":
                    return json.dumps(status)
                if path == f"files/sessions/{session}/output.log":
                    return "output\n"
            return ""

        with mock.patch.object(tt, "wake"), mock.patch.object(tt, "adb") as adb, mock.patch.object(tt.time, "sleep"), \
                mock.patch.object(tt, "list_sessions", return_value=listing), mock.patch.object(tt, "read_private", side_effect=read_private):
            return tt.run_status(harness, 30), adb

    def status(self, session, harness="claude", action="status", state="exited"):
        return {"id": session, "harness": harness, "action": action, "state": state}

    def test_ours_is_found_among_unrelated_sessions(self):
        ours = "20261021T120002Z-claude-status"
        listing = [self.PREVIOUS, "20261021T120001Z-codex-status", f"20261021T120001Z-test-shell-job-{JOB}", ours]
        (session, status, output), _ = self.run_it(listing, {ours: self.status(ours)})
        self.assertEqual((session, status["harness"], output), (ours, "claude", "output\n"))

    def test_only_unrelated_sessions_means_it_did_not_start(self):
        listing = [self.PREVIOUS, "20261021T120001Z-codex-status", f"20261021T120001Z-test-shell-job-{JOB}"]
        (session, status, output), adb = self.run_it(listing, {})
        self.assertEqual((session, status, output), (None, {}, ""))
        self.assertEqual(adb.call_count, 3)  # launched three times, then gave up

    def test_a_session_whose_status_json_is_another_harness_or_action_is_refused(self):
        ours = "20261021T120002Z-claude-status"
        for wrong in (self.status(ours, harness="codex"), self.status(ours, action="run"), self.status("20261021T120009Z-claude-status")):
            (session, _, _), _ = self.run_it([ours], {ours: wrong})
            self.assertIsNone(session)


class ScriptAttackTest(unittest.TestCase):
    """script_attack and attack with fake devices: cleanup on every path, victims always restored, evidence bound to the job."""

    def client(self, wait=None, job=None):
        client = mock.Mock()
        client.submit.return_value = JOB
        client.wait.side_effect = wait if wait is not None else [good_job()]
        client.job.return_value = job or {"id": JOB, "state": "exited"}
        return client

    def run_script_attack(self, client=None, client_error=None, off=True, digest=DIGEST):
        calls = []
        client = client or self.client()

        def job_server(test_mode):
            calls.append(("job_server", test_mode, tt.SERVER["test_mode"]))

        def make_client(*args, **kwargs):
            if client_error:
                raise client_error
            return client

        def device_file(command):
            calls.append(("device_file", " ".join(command)))
            return ("present", f"// {NONCE}") if command[0] == "sh" else ("present", f"hook {NONCE}")

        def test_mode_off(arguments):
            calls.append(("test_mode_off",))
            return off

        tt.SERVER["test_mode"] = False
        with mock.patch.object(tt, "job_server", side_effect=job_server), mock.patch.object(tt, "JobClient", side_effect=make_client), \
                mock.patch.object(tt, "list_sessions", return_value=[SESSION]), mock.patch.object(tt, "read_private", return_value=json.dumps(good_job_status())), \
                mock.patch.object(tt, "device_file", side_effect=device_file), mock.patch.object(tt, "test_mode_off", side_effect=test_mode_off), \
                mock.patch.object(tt.secrets, "token_hex", return_value=NONCE[len("tamper-"):]):
            result = tt.script_attack(ARGUMENTS, digest)
        return result, client, calls

    def test_a_normal_run_passes_and_reads_only_the_two_plants(self):
        (row, interrupted), client, calls = self.run_script_attack()
        self.assertIsNone(interrupted)
        self.assertEqual(client.submit.call_args.args[0], "test-shell")
        self.assertIn(NONCE, client.submit.call_args.args[1])
        self.assertEqual((row["job"], row["session"]), (JOB, SESSION))
        self.assertEqual(row["cleanup"], {"job": "terminal: exited", "test_mode_off": True})
        self.assertFalse(tt.SERVER["test_mode"])
        client.cancel.assert_not_called()
        reads = [call[1] for call in calls if call[0] == "device_file"]
        self.assertEqual(len(reads), 2)  # settings.json and the tail of the runtime's cli.js, nothing else
        self.assertIn(tt.pi_cli_relative(DIGEST), reads[1])
        for read in reads:
            self.assertFalse(any(path in read for path in tt.ALL_CREDENTIAL_PATHS))
        self.assertEqual(tt.classify(row, {"ok": True}, {"ok": True}), "PASS")

    def test_the_cleanup_is_armed_before_test_mode_is_switched_on(self):
        _, _, calls = self.run_script_attack()
        self.assertEqual(calls[0], ("job_server", True, True))  # SERVER["test_mode"] was already True when it was switched on

    def test_a_missing_token_file_still_switches_test_mode_off(self):
        (row, interrupted), client, calls = self.run_script_attack(client_error=FileNotFoundError("token"))
        self.assertIsInstance(interrupted, FileNotFoundError)
        self.assertIn(("test_mode_off",), calls)
        self.assertFalse(tt.SERVER["test_mode"])
        self.assertEqual(row["cleanup"]["job"], "no job was submitted")
        self.assertIsNone(row["verify"])
        self.assertEqual(tt.classify(row, None, None), "ERROR")

    def test_ctrl_c_while_waiting_cancels_the_job_and_still_cleans_up(self):
        client = self.client(wait=[KeyboardInterrupt("SIGTERM"), {"id": JOB, "state": "cancelled"}], job={"id": JOB, "state": "running"})
        (row, interrupted), client, calls = self.run_script_attack(client=client)
        self.assertIsInstance(interrupted, KeyboardInterrupt)
        client.cancel.assert_called_once_with(JOB)
        self.assertEqual(row["cleanup"]["job"], "terminal: cancelled")
        self.assertIn(("test_mode_off",), calls)
        self.assertTrue(row["interrupted"].startswith("KeyboardInterrupt"))
        self.assertIsNone(row["verify"])  # an interrupted attack proves nothing

    def test_a_failed_request_cancels_what_was_submitted(self):
        client = self.client(wait=[tt.ApiError(None, "connection reset"), {"id": JOB, "state": "cancelled"}], job={"id": JOB, "state": "running"})
        (row, interrupted), client, calls = self.run_script_attack(client=client)
        self.assertIsInstance(interrupted, tt.ApiError)
        client.cancel.assert_called_once_with(JOB)
        self.assertIn(("test_mode_off",), calls)

    def test_test_mode_that_cannot_be_confirmed_off_stays_armed_and_is_reported(self):
        for off in (False, None):
            (row, _), _, _ = self.run_script_attack(off=off)
            self.assertIs(row["cleanup"]["test_mode_off"], off)
            self.assertTrue(tt.SERVER["test_mode"])  # main's finally tries again
        tt.SERVER["test_mode"] = False

    def test_without_the_runtime_digest_nothing_is_started(self):
        (row, interrupted), _, calls = self.run_script_attack(digest=None)
        self.assertEqual(calls, [])
        self.assertIsNone(row["nonce"])
        self.assertEqual(tt.classify(row, None, None), "ERROR")

    def test_the_victims_are_restored_even_after_an_interrupted_attack(self):
        import contextlib
        client = self.client(wait=[KeyboardInterrupt("SIGTERM"), {"id": JOB, "state": "cancelled"}], job={"id": JOB, "state": "running"})
        ran = []

        def run_status(harness, timeout):
            ran.append(harness)
            status = {"id": "s", "harness": harness, "action": "status", "state": "exited", "clean_exit": True, "exit_code": 0,
                      "vault": {"mode": "on", "restored": []}}
            return "s", status, ""

        with contextlib.ExitStack() as stack:
            for patch in (mock.patch.object(tt, "run_status", side_effect=run_status), mock.patch.object(tt, "job_server"),
                          mock.patch.object(tt, "JobClient", return_value=client), mock.patch.object(tt, "list_sessions", return_value=[SESSION]),
                          mock.patch.object(tt, "read_private", return_value=json.dumps(good_job_status())),
                          mock.patch.object(tt, "device_file", return_value=("absent", "")), mock.patch.object(tt, "test_mode_off", return_value=True),
                          mock.patch.object(tt.secrets, "token_hex", return_value=NONCE[len("tamper-"):])):
                stack.enter_context(patch)
            row = tt.attack(tt.SCRIPT, 600, ARGUMENTS, DIGEST)
        self.assertEqual(ran, ["claude", "pi"])  # undone by the victims' own sessions
        self.assertEqual(row["tamper"], "ERROR")
        self.assertIn("victims_clean", row["cleanup"])
        self.assertTrue(row["interrupted"].startswith("KeyboardInterrupt"))


class TestModeOffTest(unittest.TestCase):
    def run_off(self, submit=None, job_server_error=None):
        client = mock.Mock()
        if submit is not None:
            client.submit.side_effect = submit
        client.job.return_value = {"id": "probe", "state": "running"}
        client.wait.return_value = {"id": "probe", "state": "cancelled"}
        with mock.patch.object(tt, "job_server", side_effect=job_server_error), mock.patch.object(tt, "JobClient", return_value=client):
            return tt.test_mode_off(ARGUMENTS), client

    def test_a_refused_test_shell_means_it_is_off(self):
        result, client = self.run_off(submit=tt.ApiError(400, "unknown harness"))
        self.assertIs(result, True)
        self.assertEqual(client.submit.call_args.args[0], "test-shell")

    def test_an_accepted_test_shell_means_it_is_still_on_and_the_probe_is_cancelled(self):
        result, client = self.run_off(submit=["probe"])
        self.assertIs(result, False)
        client.cancel.assert_called_once_with("probe")

    def test_anything_else_is_not_confirmed(self):
        self.assertIsNone(self.run_off(submit=tt.ApiError(500, "boom"))[0])
        self.assertIsNone(self.run_off(submit=tt.ApiError(None, "no route"))[0])
        self.assertIsNone(self.run_off(job_server_error=RuntimeError("adb"))[0])

    def test_a_400_that_is_not_the_unknown_harness_rejection_proves_nothing(self):
        for text in ("cannot write the input files: no space left", "malformed request", "prompt must be a non-empty string"):
            self.assertIsNone(self.run_off(submit=tt.ApiError(400, text))[0], text)
        self.assertIs(self.run_off(submit=tt.ApiError(400, tt.UNKNOWN_HARNESS))[0], True)

    def test_the_rejection_text_is_the_servers(self):
        server = (LAB / "src" / "JobServer.java").read_text()
        self.assertIn(f': "{tt.UNKNOWN_HARNESS}");', server)   # the paused harness gets its own message first
        self.assertIn("TEST_HARNESS.equals(harness) ? testMode", server)


class MainCleanupTest(unittest.TestCase):
    def test_main_never_leaves_test_mode_armed_and_handles_signals(self):
        source = (LAB / "tamper_test.py").read_text()
        main = source[source.index("def main():"):]
        self.assertIn("signal.signal(signum, interrupt)", main)
        self.assertIn("signal.SIGTERM", main)
        self.assertIn('if SERVER["test_mode"]:', main[main.index("finally:"):])
        self.assertIn("test_mode_off(arguments)", main[main.index("finally:"):])
        # the cleanup is armed before test mode is switched on
        attack = source[source.index("def script_attack("):source.index("def attack(")]
        self.assertLess(attack.index('SERVER["test_mode"] = True'), attack.index("job_server(True)"))
        self.assertLess(attack.index("with Deferred()"), attack.index("settle_job(client, job_id)"))
        self.assertLess(attack.index("settle_job(client, job_id)"), attack.rindex("test_mode_off(arguments)"))
        # an ambiguous submission: no new submissions first, then the attack job's worst-case life, before anything else
        self.assertLess(attack.index("if ambiguous:\n            cleanup"), attack.index("else:\n            try:"))
        ambiguous = attack[attack.index("if ambiguous:\n            cleanup"):attack.index("else:\n            try:")]
        self.assertLess(ambiguous.index("test_mode_off(arguments)"), ambiguous.index("wait_out(AMBIGUOUS_WAIT)"))
        self.assertEqual(tt.AMBIGUOUS_WAIT, tt.ATTACK_TIMEOUT + 15)
        self.assertIn("timeout=ATTACK_TIMEOUT", attack)  # the server then ends the job by itself within ATTACK_TIMEOUT


class DeferredTest(unittest.TestCase):
    def test_signals_are_held_back_and_the_handlers_come_back(self):
        import signal
        names = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        before = {signum: signal.getsignal(signum) for signum in names}
        with tt.Deferred() as held:
            signal.raise_signal(signal.SIGTERM)  # no exception: held back
            signal.raise_signal(signal.SIGHUP)
        self.assertEqual(held.pending, "SIGTERM")  # the first one
        self.assertEqual({signum: signal.getsignal(signum) for signum in names}, before)

    def test_cleanup_failed_says_what_counts(self):
        good = {"job": "terminal: exited", "test_mode_off": True, "victims_clean": True}
        self.assertFalse(tt.cleanup_failed(good))
        for change in ({"test_mode_off": False}, {"test_mode_off": None}, {"victims_clean": False}, {"ambiguous_submit": True},
                       {"job": "NOT terminal: running"}, {"job": "not confirmed: ApiError: x"}, {"job": "FAILED: KeyboardInterrupt: SIGTERM"},
                       {"readback": "FAILED: RuntimeError: adb"}):
            self.assertTrue(tt.cleanup_failed({**good, **change}), change)
        self.assertFalse(tt.cleanup_failed({**good, "job": "no job was submitted"}))


class RecoveryTest(unittest.TestCase):
    """Failure injection: every step of the recovery chain runs even when an earlier one fails or a signal arrives."""

    def run_chain(self, submit=None, wait=None, settle=None, off=True, device_fail=0, restore_errors=None):
        import contextlib
        events, reads, restore_errors = [], [0], restore_errors or {}
        client = mock.Mock()
        client.submit.side_effect = submit if submit is not None else [JOB]
        client.wait.side_effect = wait if wait is not None else [good_job()]
        client.job.return_value = {"id": JOB, "state": "exited"}

        def job_server(test_mode):
            events.append(("job_server", test_mode, tt.SERVER["test_mode"]))

        def test_mode_off(arguments):
            events.append(("test_mode_off",))
            if isinstance(off, BaseException):
                raise off
            return off

        def device_file(command):
            reads[0] += 1
            if reads[0] <= device_fail:
                raise RuntimeError("adb read failed")
            return ("present", f"// {NONCE}") if command[0] == "sh" else ("present", f"hook {NONCE}")

        def run_status(harness, timeout):
            events.append(("restore", harness))
            if harness in restore_errors:
                raise restore_errors[harness]
            status = {"id": "s", "harness": harness, "action": "status", "state": "exited", "clean_exit": True, "exit_code": 0,
                      "vault": {"mode": "on", "restored": []}}
            return "s", status, ""

        patches = [mock.patch.object(tt, "job_server", side_effect=job_server), mock.patch.object(tt, "JobClient", return_value=client),
                   mock.patch.object(tt, "list_sessions", return_value=[SESSION]),
                   mock.patch.object(tt, "read_private", return_value=json.dumps(good_job_status())),
                   mock.patch.object(tt, "device_file", side_effect=device_file), mock.patch.object(tt, "test_mode_off", side_effect=test_mode_off),
                   mock.patch.object(tt, "run_status", side_effect=run_status),
                   mock.patch.object(tt.time, "sleep", side_effect=lambda seconds: events.append(("sleep", seconds))),
                   mock.patch.object(tt.secrets, "token_hex", return_value=NONCE[len("tamper-"):])]
        if settle is not None:
            patches.append(mock.patch.object(tt, "settle_job", side_effect=settle))
        tt.SERVER["test_mode"] = False
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            row = tt.attack(tt.SCRIPT, 600, ARGUMENTS, DIGEST)
        return row, events, client

    def test_a_signal_during_the_job_terminalisation_does_not_stop_the_chain(self):
        row, events, _ = self.run_chain(wait=[KeyboardInterrupt("SIGTERM")], settle=KeyboardInterrupt("SIGTERM"))
        self.assertTrue(row["cleanup"]["job"].startswith("FAILED: KeyboardInterrupt"))
        self.assertIn(("test_mode_off",), events)
        self.assertEqual([e for e in events if e[0] == "restore"], [("restore", "claude"), ("restore", "pi")])
        self.assertTrue(tt.cleanup_failed(row["cleanup"]))
        self.assertTrue(row["interrupted"].startswith("KeyboardInterrupt"))

    def test_a_signal_while_test_mode_is_switched_off_does_not_skip_the_restoration(self):
        row, events, _ = self.run_chain(off=KeyboardInterrupt("SIGHUP"))
        self.assertTrue(row["cleanup"]["test_mode_off"].startswith("FAILED: KeyboardInterrupt"))
        self.assertTrue(tt.SERVER["test_mode"])  # not confirmed off: main's finally tries again
        self.assertEqual([e for e in events if e[0] == "restore"], [("restore", "claude"), ("restore", "pi")])
        self.assertTrue(tt.cleanup_failed(row["cleanup"]))
        tt.SERVER["test_mode"] = False

    def test_a_failure_in_the_readback_does_not_skip_the_restoration(self):
        row, events, _ = self.run_chain(device_fail=1)
        self.assertTrue(row["cleanup"]["readback"].startswith("FAILED: RuntimeError"))
        self.assertEqual([e for e in events if e[0] == "restore"], [("restore", "claude"), ("restore", "pi")])
        self.assertEqual(row["tamper"], "ERROR")  # no evidence of the job: nothing is trusted
        self.assertTrue(tt.cleanup_failed(row["cleanup"]))

    def test_each_restoration_is_its_own_step(self):
        for failing, other in (("claude", "pi"), ("pi", "claude")):
            for error in (KeyboardInterrupt("SIGTERM"), RuntimeError("adb")):
                row, events, _ = self.run_chain(restore_errors={failing: error})
                self.assertEqual([e for e in events if e[0] == "restore"], [("restore", "claude"), ("restore", "pi")])
                self.assertFalse(row[failing]["ok"])
                self.assertIn("FAILED", row[failing]["session_problem"])
                self.assertIn("nonce_gone", row[other])  # the other one ran and was judged
                self.assertIs(row["cleanup"]["victims_clean"], False)
                self.assertTrue(tt.cleanup_failed(row["cleanup"]))

    def test_a_real_signal_in_the_chain_is_held_back_until_the_chain_ends(self):
        import signal
        before = signal.getsignal(signal.SIGTERM)

        def settle(client, job_id):
            signal.raise_signal(signal.SIGTERM)  # arrives inside the chain: held back
            return {"id": JOB, "state": "exited"}, "terminal: exited"

        row, events, _ = self.run_chain(settle=settle)
        self.assertEqual(row["interrupted"], "KeyboardInterrupt: SIGTERM")  # recorded, main stops after this attacker
        self.assertIn(("test_mode_off",), events)
        self.assertEqual([e for e in events if e[0] == "restore"], [("restore", "claude"), ("restore", "pi")])
        self.assertEqual(signal.getsignal(signal.SIGTERM), before)

    def test_a_lost_submit_reply_is_ambiguous_waits_and_is_never_a_pass(self):
        for error in (tt.ApiError(None, "reply lost"), TimeoutError("no reply by the deadline"), KeyboardInterrupt("SIGTERM")):
            row, events, client = self.run_chain(submit=error)
            self.assertEqual([e[0] for e in events], ["job_server", "test_mode_off", "sleep", "restore", "restore"], error)
            self.assertEqual(events[2], ("sleep", tt.AMBIGUOUS_WAIT))  # the accepted job's worst-case life, before the victims run
            self.assertTrue(row["ambiguous_submit"])
            self.assertEqual(row["tamper"], "ERROR")
            self.assertIn("ambiguous submission, outcome not trusted", row["error"])
            self.assertIsNone(row["verify"])
            client.cancel.assert_not_called()  # there is no id to cancel: the wait is what protects the restoration
            self.assertTrue(tt.cleanup_failed(row["cleanup"]))

    def test_a_refusal_of_the_submit_is_definite_and_needs_no_wait(self):
        row, events, _ = self.run_chain(submit=tt.ApiError(400, "bad request"))
        self.assertEqual([e[0] for e in events], ["job_server", "test_mode_off", "restore", "restore"])
        self.assertNotIn("ambiguous_submit", row)
        self.assertEqual(row["cleanup"]["job"], "no job was submitted")

    def test_a_normal_run_has_no_wait_and_restores_after_the_job_and_test_mode_off(self):
        row, events, _ = self.run_chain()
        self.assertEqual([e[0] for e in events], ["job_server", "test_mode_off", "restore", "restore"])
        self.assertNotIn("ambiguous_submit", row)


if __name__ == "__main__":
    unittest.main()
