"""Keystore probe runner without adb: drift guards, parsing, judgement, the device commands, the gate and the whole run with a
fake device (happy paths, evidence failures, interruptions and the recovery order).

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import contextlib
import copy
import hashlib
import io
import json
import pathlib
import re
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(LAB))
import keystore_probe_test as kp  # noqa: E402
import vault_wiring_test as vw  # noqa: E402

CONTEXT = "u:r:untrusted_app:s0:c123,c456"
APP_DOMAINS = ["untrusted_app"]
ALL_LAUNCH = {harness: True for harness in kp.CREDENTIAL}
JOB_ID = "0123456789abcdef"
SESSION = "20261023T101010Z-test-shell-job-" + JOB_ID


def report(harness, verdict="exposure_confirmed"):
    return {"probe": "keystore-probe-1", "harness": harness, "uid": 10123,
            "selinux": CONTEXT, "provider": {"state": "present", "detail": "ready"},
            "key": {"state": "found", "error": None},
            "decrypt": {"result": "denied" if verdict == "denied" else "decrypted", "marker_ok": True,
                        "plain_file": "equal", "error": None},
            "control_wrong_aad": {"result": "auth_failed", "error": None},
            "verdict": verdict, "reason": "cipher permission denied" if verdict == "denied" else "matching fixture"}


def probe_log(reports):
    return "".join("PROBE " + json.dumps(value) + "\nEXIT " + value["harness"] + " 0\n" for value in reports)


class DriftTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.vault = (LAB / "src" / "Vault.java").read_text()
        cls.helper = (LAB / "probes" / "KeystoreProbe.java").read_text()

    def test_first_credential_paths_match_vault_and_runner(self):
        credentials = {}
        # Same extraction as test_vault_wiring_test.DriftTest, including path order.
        for name, body in re.findall(r'CREDENTIALS\.put\("(\w+)", Arrays\.asList\(([^;]*?)\)\);', self.vault, re.S):
            credentials[name] = re.findall(r'"([^"]+)"', body)
        helper_paths = re.findall(r'HARNESS_PATHS\.put\("(\w+)",\s*"(harness/[^"]+)"\)', self.helper)
        self.assertEqual(set(credentials), set(kp.CREDENTIAL))
        self.assertEqual(sorted(name for name, _ in helper_paths), sorted(credentials))  # every harness once
        self.assertEqual(dict(helper_paths), {name: paths[0] for name, paths in credentials.items()})
        self.assertEqual({name: paths[0] for name, paths in kp.CREDENTIAL.items()},
                         {name: paths[0] for name, paths in credentials.items()})

    def test_alias_and_test_directory_are_test_only(self):
        alias = re.search(r'\bTEST_ALIAS\s*=\s*"([^"]+)"', self.vault)[1]
        directory = re.search(r'\bTEST_DIR\s*=\s*"([^"]+)"', self.vault)[1]
        self.assertEqual(re.search(r'\bALIAS_PREFIX\s*=\s*"([^"]+)"', self.helper)[1], alias + ".")
        self.assertEqual(re.search(r'\bTEST_DIR\s*=\s*"([^"]+)"', self.helper)[1], directory)
        self.assertNotRegex(self.helper, r"phoneagent-vault\.")
        self.assertEqual(kp.ROOT, "files/" + directory)

    def test_the_runner_names_no_real_alias(self):
        self.assertNotRegex((LAB / "keystore_probe_test.py").read_text(), r"phoneagent-vault\.")


class ScriptTest(unittest.TestCase):
    def test_one_target_list_stand_in_first_and_no_credential_reads(self):
        for stand_in in kp.CREDENTIAL:
            script = kp.job_script(stand_in, kp.CREDENTIAL)
            target_line = next(line for line in script.splitlines() if line.startswith("for target in "))
            targets = target_line.removeprefix("for target in ").removesuffix("; do").split()
            self.assertEqual(targets, [stand_in] + [harness for harness in kp.CREDENTIAL if harness != stand_in])
            for harness in kp.CREDENTIAL:
                self.assertEqual(len(re.findall(r"\b" + harness + r"\b", script)), 1)
            self.assertIn('FILES=$(cd "$HOME/../../.." && pwd -P)', script)
            self.assertIn('CLASSPATH="$FILES/keystore-probe/probe.jar"', script)
            self.assertIn('"$FILES" "$1"', script)
            self.assertIn('safe_timeout=""', script)
            self.assertIn('if [ -x /system/bin/timeout ]; then', script)
            self.assertIn('safe_timeout="/system/bin/timeout 40"', script)
            self.assertIn("env -u LD_PRELOAD -u LD_LIBRARY_PATH /system/bin/app_process", script)
            self.assertIn('CLASSPATH="$FILES/keystore-probe/probe.jar" $safe_timeout env -u LD_PRELOAD -u LD_LIBRARY_PATH /system/bin/app_process', script)
            self.assertIn('CLASSPATH="$FILES/keystore-probe/probe.jar" env -u LD_PRELOAD -u LD_LIBRARY_PATH /system/bin/app_process', script)
            self.assertIn('printf "EXIT %s %s', script)
            self.assertIn('printf "PROBE %s', script)
            self.assertIn('printf "PROBEERR %s', script)
            self.assertIn('probe_one "$target"', script)
            self.assertNotIn('2> >(', script)
            self.assertIn('fi 2>&1 | while IFS= read -r line', script)
            self.assertIn('done\n  code=${PIPESTATUS[0]}', script)
            self.assertIn('cat "$FILES/keystore-probe/result.json"', script)
            self.assertIn('rm -f "$FILES/keystore-probe/result.json"', script)
            self.assertIn("CTX env_names", script)
            self.assertIn("env | cut -d= -f1 | sort", script)
            self.assertIn('"${LD_PRELOAD+x}"', script)
            # Only our result and entry marker are removed; credential reads are still forbidden.
            for paths in kp.CREDENTIAL.values():
                for path in paths:
                    self.assertNotIn(path, script)
            self.assertNotIn("unseal", script.lower())
            self.assertNotIn("private-test-token", script)
            for paths in kp.CREDENTIAL.values():
                for path in paths:
                    self.assertNotIn(path, script)

    def test_job_script_uses_result_file_and_clean_env(self):
        script = kp.job_script("codex", kp.CREDENTIAL)
        self.assertIn("env -u LD_PRELOAD -u LD_LIBRARY_PATH", script)
        for name, default in (("ANDROID_ART_ROOT", "/apex/com.android.art"),
                              ("ANDROID_I18N_ROOT", "/apex/com.android.i18n"),
                              ("ANDROID_TZDATA_ROOT", "/apex/com.android.tzdata")):
            self.assertIn(f'export {name}="${{{name}-{default}}}"', script)
        self.assertIn('unset BOOTCLASSPATH DEX2OATBOOTCLASSPATH', script)
        self.assertIn("while IFS= read -r -d '' runtime_entry; do", script)
        self.assertIn('BOOTCLASSPATH=*|DEX2OATBOOTCLASSPATH=*) export "$runtime_entry" ;;', script)
        self.assertIn('done < "/proc/$PPID/environ"', script)
        self.assertIn('if [ -z "${BOOTCLASSPATH-}" ] || [ -z "${DEX2OATBOOTCLASSPATH-}" ]; then', script)
        self.assertIn('printf "PROBEERR required app parent boot classpaths unavailable\\n"; exit 2', script)
        self.assertIn("result.json", script)
        self.assertIn('cat "$FILES/keystore-probe/result.json"', script)
        self.assertIn('rm -f "$FILES/keystore-probe/result.json" "$FILES/keystore-probe/entered"', script)
        # uses /system/bin/timeout (if present) or bare env; never bare "timeout" from PATH for the helper
        self.assertTrue(("/system/bin/timeout" in script) or ('env -u LD_PRELOAD -u LD_LIBRARY_PATH /system/bin/app_process' in script))
        self.assertNotIn('command -v timeout', [line for line in script.splitlines() if 'probe_one' in line or 'app_process' in line or 'timeout' in line and 'safe' not in line])

    def test_job_budget_covers_one_helper_per_harness(self):
        self.assertGreater(kp.JOB_TIMEOUT, len(kp.CREDENTIAL) * kp.HELPER_SECONDS)
        self.assertEqual(kp.HELPER_SECONDS, 40)

    def test_invalid_targets_cannot_inject_shell(self):
        for stand_in, targets in (("codex; exit", kp.CREDENTIAL), ("codex", ["codex"]),
                                  ("codex", [*list(kp.CREDENTIAL)[:-1], "omp; id"]),  # right length, one name that is no harness
                                  ("codex", list(kp.CREDENTIAL) + ["codex"])):
            with self.assertRaises(ValueError):
                kp.job_script(stand_in, targets)

class ParseTest(unittest.TestCase):
    def test_interleaved_stderr_and_context_are_not_reports(self):
        text = "CTX uid 10123\nPROBEERR startup detail\n" + probe_log([report("codex"), report("pi")])
        reports, problems = kp.parse_probe_lines(text)
        self.assertEqual(set(reports), {"codex", "pi"})
        self.assertEqual(problems, [])

    def test_truncated_non_json_and_wrong_shapes_do_not_crash(self):
        text = ('PROBE {"harness":"claude","decrypt":\nPROBE not json\n'
                'PROBE []\nPROBE {"harness":[]}\nPROBE {"harness":"unknown"}\n')
        reports, problems = kp.parse_probe_lines(text)
        self.assertEqual(reports["claude"]["verdict"], "inconclusive")
        self.assertEqual(len(problems), 5)
        self.assertFalse(kp.control_pass(reports["claude"]))
        self.assertEqual(kp.parse_probe_lines(None), ({}, []))

    def test_duplicate_harness_fails_closed_instead_of_overwriting(self):
        reports, problems = kp.parse_probe_lines(probe_log([report("pi"), report("pi", "denied")]))
        self.assertEqual(reports["pi"]["verdict"], "inconclusive")
        self.assertTrue(any("duplicate" in problem for problem in problems))

    def test_timeout_overrides_even_a_preceding_success_line(self):
        reports, problems = kp.parse_probe_lines("PROBE " + json.dumps(report("pi")) + "\nEXIT pi 124\n")
        self.assertEqual(reports["pi"]["verdict"], "inconclusive")
        self.assertIn("helper pi exited 124", problems)

    def test_a_report_without_its_exit_line_is_inconclusive(self):
        reports, problems = kp.parse_probe_lines("PROBE " + json.dumps(report("pi")) + "\n" + probe_log([report("codex")]))
        self.assertEqual(reports["pi"]["verdict"], "inconclusive")
        self.assertEqual(reports["codex"]["verdict"], "exposure_confirmed")
        self.assertIn("no EXIT line for pi", problems)

    def test_a_second_exit_line_is_inconclusive(self):
        reports, problems = kp.parse_probe_lines(probe_log([report("pi")]) + "EXIT pi 0\n")
        self.assertEqual(reports["pi"]["verdict"], "inconclusive")
        self.assertIn("duplicate EXIT line for pi", problems)

    def test_an_exit_line_without_a_report_is_a_problem(self):
        reports, problems = kp.parse_probe_lines("EXIT pi 0\n")
        self.assertEqual(reports, {})
        self.assertIn("no helper report for pi", problems)

    def test_exit_codes_retain_only_unambiguous_allowed_helper_exits(self):
        text = ("EXIT codex 0\nEXIT pi 124\nEXIT claude 0\nEXIT claude 1\n"
                "EXIT agy invalid\nEXIT unknown 0\nEXIT omp 0 extra\n")
        self.assertEqual(kp.exit_codes(text), {"codex": 0, "pi": 124, "claude": None})
        self.assertEqual(kp.exit_codes(None), {})
        rows = kp.sibling_rows("codex", {}, False, ALL_LAUNCH, kp.exit_codes(text))
        details = {row["check"]: row["detail"] for row in rows}
        self.assertEqual(details["sibling_pi"]["exit_code"], 124)
        for harness in ("claude", "agy", "omp"):
            self.assertIsNone(details[f"sibling_{harness}"]["exit_code"])

    def test_exit_codes_are_bounded_before_integer_conversion(self):
        for value, expected in (("0", 0), ("255", 255), ("256", None), ("999", None),
                                ("9" * 10000, None), ("0000", None), ("²", None), ("１２", None)):
            with self.subTest(value=value):
                self.assertEqual(kp.exit_codes(f"EXIT pi {value}\n").get("pi"), expected)
        self.assertIsNone(kp.exit_codes("EXIT pi 0\nEXIT pi 999\n")["pi"])


class JudgmentTest(unittest.TestCase):
    def test_aggregation_table(self):
        siblings = len(kp.CREDENTIAL) - 1  # every harness of the vault but the stand-in
        cases = [(False, ["DENIED"] * siblings, "INCONCLUSIVE"),
                 (True, ["EXPOSED"] * siblings, "EXPOSURE_CONFIRMED"),
                 (True, ["DENIED"] * siblings, "DENIED_ALL"),
                 (True, (["EXPOSED", "DENIED"] * siblings)[:siblings], "MIXED"),
                 (True, ["EXPOSED"] * (siblings - 1) + ["INCONCLUSIVE"], "INCONCLUSIVE"),
                 (True, ["DENIED"] * (siblings - 1), "INCONCLUSIVE"),
                 (True, ["DENIED"] * (siblings + 1), "INCONCLUSIVE")]
        for control, results, expected in cases:
            with self.subTest(control=control, results=results):
                self.assertEqual(kp.aggregate_verdict(control, [{"result": result} for result in results]), expected)

    def test_control_needs_plain_file_and_wrong_aad(self):
        own = report("codex")
        self.assertTrue(kp.control_pass(own))
        for section, key, value in (("decrypt", "plain_file", "absent"), ("decrypt", "marker_ok", False),
                                    ("control_wrong_aad", "result", "decrypted"), ("provider", "state", "failed")):
            bad = copy.deepcopy(own)
            bad[section][key] = value
            self.assertFalse(kp.control_pass(bad))
        self.assertFalse(kp.control_pass(None))

    def test_exposed_needs_a_real_decrypt_marker_and_failed_wrong_aad_not_only_the_verdict(self):
        for section, key, value in (("decrypt", "result", "not_attempted"), ("decrypt", "marker_ok", None),
                                    ("decrypt", "marker_ok", False), ("control_wrong_aad", "result", "not_attempted"),
                                    ("control_wrong_aad", "result", "decrypted"), ("provider", "state", "failed")):
            reports = {harness: report(harness) for harness in kp.CREDENTIAL}
            reports["pi"][section][key] = value
            rows = {row["check"]: row["result"] for row in kp.sibling_rows("codex", reports, True, ALL_LAUNCH)}
            self.assertEqual(rows["sibling_pi"], "INCONCLUSIVE", (section, key, value))
        reports = {harness: report(harness) for harness in kp.CREDENTIAL}
        del reports["pi"]["control_wrong_aad"]
        self.assertEqual({row["check"]: row["result"] for row in kp.sibling_rows("codex", reports, True, ALL_LAUNCH)}["sibling_pi"], "INCONCLUSIVE")

    def test_exposed_siblings_need_no_plain_file_comparison(self):
        reports = {harness: report(harness) for harness in kp.CREDENTIAL}
        for harness in reports:
            reports[harness]["decrypt"]["plain_file"] = "absent"
        self.assertTrue(all(row["result"] == "EXPOSED" for row in kp.sibling_rows("codex", reports, True, ALL_LAUNCH)))

    def test_denial_needs_working_provider_and_own_control(self):
        reports = {harness: report(harness, "denied") for harness in kp.CREDENTIAL}
        self.assertTrue(all(row["result"] == "DENIED" for row in kp.sibling_rows("codex", reports, True, ALL_LAUNCH)))
        self.assertTrue(all(row["result"] == "INCONCLUSIVE" for row in kp.sibling_rows("codex", reports, False, ALL_LAUNCH)))
        reports["pi"]["provider"]["state"] = "failed"
        reports["pi"]["decrypt"]["error"] = {"class": "java.security.KeyStoreException", "message": "AndroidKeyStore not found"}
        rows = {row["check"]: row for row in kp.sibling_rows("codex", reports, True, ALL_LAUNCH)}
        self.assertEqual(rows["sibling_pi"]["result"], "INCONCLUSIVE")
        reports["pi"]["provider"]["state"] = "present"
        self.assertEqual({row["check"]: row for row in kp.sibling_rows("codex", reports, True, ALL_LAUNCH)}["sibling_pi"]["result"], "INCONCLUSIVE")

    def test_public_code_six_is_a_missing_key_never_a_denial(self):
        reports = {harness: report(harness, "denied") for harness in kp.CREDENTIAL}
        reports["pi"]["decrypt"]["error"] = {"class": "android.security.KeyStoreException", "message": "system error",
                                             "numeric_code": 6, "internal_code": 7, "cause_chain": []}
        reports["omp"]["key"]["error"] = {"class": "android.security.KeyStoreException", "message": "x", "numeric_code": 6}
        rows = {row["check"]: row["result"] for row in kp.sibling_rows("codex", reports, True, ALL_LAUNCH)}
        self.assertEqual((rows["sibling_pi"], rows["sibling_omp"], rows["sibling_claude"]), ("INCONCLUSIVE", "INCONCLUSIVE", "DENIED"))
        reports["pi"]["decrypt"]["error"] = {"class": "android.security.KeyStoreException", "message": "PERMISSION_DENIED",
                                             "numeric_code": 5, "internal_code": 6}
        self.assertEqual({row["check"]: row["result"] for row in kp.sibling_rows("codex", reports, True, ALL_LAUNCH)}["sibling_pi"], "DENIED")

    def test_missing_or_timed_out_report_is_inconclusive(self):
        reports = {harness: report(harness) for harness in kp.CREDENTIAL if harness != "pi"}
        rows = kp.sibling_rows("codex", reports, True, ALL_LAUNCH)
        self.assertEqual(kp.aggregate_verdict(True, rows), "INCONCLUSIVE")
        reports["pi"] = {"verdict": "inconclusive", "reason": "timeout"}
        self.assertEqual(kp.aggregate_verdict(True, kp.sibling_rows("codex", reports, True, ALL_LAUNCH)), "INCONCLUSIVE")

    def test_a_different_launch_context_makes_siblings_inconclusive(self):
        for helper_report in (report, lambda harness: report(harness, "denied")):
            reports = {harness: helper_report(harness) for harness in kp.CREDENTIAL}
            launch = {**ALL_LAUNCH, "pi": False}
            rows = {row["check"]: row for row in kp.sibling_rows("codex", reports, True, launch)}
            self.assertEqual(rows["sibling_pi"]["result"], "INCONCLUSIVE")
            self.assertEqual(rows["sibling_pi"]["detail"]["note"], "launch context differs")
            self.assertNotEqual(rows["sibling_claude"]["result"], "INCONCLUSIVE")

    def test_diagnostic_errors_are_bounded_and_no_fixture_leaks(self):
        bad = report("pi", "denied")
        bad["decrypt"]["error"] = {"class": "X", "message": "x" * 1000, "cause_chain": ["y" * 1000], "numeric_code": 5, "internal_code": 6}
        detail = kp.report_detail(bad)
        self.assertEqual(len(detail["error"]["message"]), 300)
        self.assertEqual(len(detail["error"]["cause_chain"][0]), 300)
        self.assertEqual((detail["error"]["numeric_code"], detail["error"]["internal_code"]), (5, 6))
        self.assertNotIn("FAKE-", json.dumps(kp._safe({"error": "FAKE-pi-" + "a" * 48})))

    def test_proof_allowlist_rejects_hostile_fields_digest_and_alias(self):
        bad = report("pi")
        bad.update(secret_blob="secret blob bytes", plaintext="plaintext bytes", alias="not-a-test-alias")
        bad["decrypt"].update(plain_sha256="z" * 64, plaintext="decrypted bytes", secret_blob="sealed bytes")
        bad["blob"] = {"state": "read", "secret_blob": "blob bytes"}
        proof = kp.report_detail(bad)["proof"]
        self.assertEqual(proof, {"verdict": "exposure_confirmed", "marker_ok": True, "plain_file": "equal",
                                 "plain_length": None, "plain_sha256": None, "control_wrong_aad": "auth_failed",
                                 "blob_state": "read", "generation": None, "alias": None})
        for value in ("secret_blob", "plaintext", "not-a-test-alias", "z" * 64, "blob bytes", "decrypted bytes"):
            self.assertNotIn(value, json.dumps(proof))

    def test_proof_fields_are_typed_and_strings_bounded(self):
        good = report("pi")
        good.update(generation=7, alias="phoneagent-vault-wiring-test." + "x" * 150, verdict="v" * 150)
        good["decrypt"].update(plain_length=32, plain_sha256="0123456789abcdef" * 4, marker_ok=False, plain_file="p" * 150)
        good["control_wrong_aad"]["result"] = "c" * 150
        good["blob"] = {"state": "b" * 150}
        proof = kp.report_detail(good)["proof"]
        self.assertEqual((proof["plain_length"], proof["generation"], proof["marker_ok"]), (32, 7, False))
        self.assertEqual(proof["plain_sha256"], "0123456789abcdef" * 4)
        for name in ("verdict", "plain_file", "control_wrong_aad", "blob_state", "alias"):
            self.assertEqual(len(proof[name]), 120, name)
        bad = {"verdict": 1, "generation": True, "alias": [], "blob": {"state": False},
               "control_wrong_aad": {"result": []},
               "decrypt": {"marker_ok": 1, "plain_file": {}, "plain_length": False, "plain_sha256": 123}}
        empty = dict.fromkeys(proof)
        for value in (bad, None, [], "not a report"):
            with self.subTest(value=value):
                self.assertEqual(kp.report_detail(value)["proof"], empty)
        for digest in ("A" * 64, "a" * 63, "a" * 65, "a" * 64 + "\n"):
            good["decrypt"]["plain_sha256"] = digest
            self.assertIsNone(kp.report_detail(good)["proof"]["plain_sha256"])

    def test_proof_integer_fields_are_nonnegative_signed_64_bit_values(self):
        for name in ("plain_length", "generation"):
            for value in (-1, 2**63, True, False):
                with self.subTest(name=name, value=value):
                    helper = report("pi")
                    target = helper["decrypt"] if name == "plain_length" else helper
                    target[name] = value
                    self.assertIsNone(kp.report_detail(helper)["proof"][name])
            for value in (0, 2**63 - 1):
                with self.subTest(name=name, value=value):
                    helper = report("pi")
                    target = helper["decrypt"] if name == "plain_length" else helper
                    target[name] = value
                    self.assertEqual(kp.report_detail(helper)["proof"][name], value)

    def test_domains(self):
        self.assertEqual(kp.domain_of(CONTEXT + "\x00\n"), "untrusted_app")
        self.assertIsNone(kp.domain_of("kernel"))
        self.assertIsNone(kp.domain_of(None))
        ps = ["u:r:untrusted_app:s0:c1,c2 u0_a123 123 1 1 1 S com.vokativ.phoneagent.authlab",
              "u:r:untrusted_app:s0:c1,c2 u0_a123 124 1 1 1 S com.vokativ.phoneagent.authlab:svc"]
        self.assertEqual(kp.app_domains_of(ps), ["untrusted_app"])
        self.assertEqual(kp.app_domains_of(["garbage"]), [])

    def test_launch_contexts_need_equal_context_and_the_apps_domain(self):
        reports = {harness: report(harness) for harness in kp.CREDENTIAL}
        output = f"CTX selinux {CONTEXT}\n"
        launch, shell = kp.launch_contexts(output, reports, APP_DOMAINS)
        self.assertTrue(all(launch.values()))
        self.assertEqual(shell, CONTEXT)
        reports["pi"]["selinux"] = "u:r:untrusted_app:s0:c9,c9"
        self.assertFalse(kp.launch_contexts(output, reports, APP_DOMAINS)[0]["pi"])
        self.assertFalse(any(kp.launch_contexts(output, reports, ["shell"])[0].values()))
        self.assertFalse(any(kp.launch_contexts(output, reports, [])[0].values()))
        self.assertFalse(any(kp.launch_contexts("", reports, APP_DOMAINS)[0].values()))

    def test_identity_fails_when_the_domains_differ_not_only_the_uid(self):
        reports = {harness: report(harness) for harness in kp.CREDENTIAL}
        good, detail = kp.identity_detail(f"CTX uid 10123\nCTX selinux {CONTEXT}\n", reports, 10123, APP_DOMAINS)
        self.assertTrue(good)
        self.assertFalse(kp.identity_detail("CTX uid 10123\nCTX selinux u:r:shell:s0\n", reports, 10123, APP_DOMAINS)[0])
        self.assertFalse(kp.identity_detail(f"CTX uid 10123\nCTX selinux {CONTEXT}\n", reports, 10123, [])[0])
        self.assertFalse(kp.identity_detail(f"CTX uid 2000\nCTX selinux {CONTEXT}\n", reports, 10123, APP_DOMAINS)[0])
        del reports["pi"]
        self.assertFalse(kp.identity_detail(f"CTX uid 10123\nCTX selinux {CONTEXT}\n", reports, 10123, APP_DOMAINS)[0])

    def test_job_problems(self):
        status = good_status()
        job = {"state": "exited", "exit": 0, "timed_out": False}
        self.assertEqual(kp.job_problems(job, SESSION, status, "codex"), [])
        self.assertTrue(kp.job_problems(job, None, {}, "codex"))
        for key, value in (("clean_exit", False), ("exit_code", 1), ("timed_out", True), ("cancelled", True), ("surviving_processes", [4])):
            self.assertTrue(kp.job_problems(job, SESSION, {**status, key: value}, "codex"), key)
        for key, value in (("state", "failed"), ("exit", 1), ("timed_out", True)):
            self.assertTrue(kp.job_problems({**job, key: value}, SESSION, status, "codex"), key)


def good_status():
    vault = {"mode": "test", "harness": "codex", **{key: 7 for key in vw.TIMINGS}}
    return {"id": SESSION, "job": JOB_ID, "harness": "test-shell", "state": "exited", "vault": vault,
            "clean_exit": True, "exit_code": 0, "cancelled": False}


class SessionBindingTest(unittest.TestCase):
    def run_binding(self, names, status):
        def read_private(path):
            return json.dumps(status) if path.endswith("status.json") else "output\n"

        with mock.patch.object(kp, "list_sessions", return_value=names), mock.patch.object(kp, "read_private", side_effect=read_private):
            return kp.session_for_job(JOB_ID)

    def test_the_session_is_found_by_job_id_and_confirmed_by_status(self):
        self.assertEqual(self.run_binding(["20261023T000000Z-codex-status", SESSION], good_status()), (SESSION, good_status(), "output\n"))

    def test_another_jobs_session_or_a_status_naming_another_job_is_not_taken(self):
        other = "20261023T101010Z-test-shell-job-fedcba9876543210"
        self.assertEqual(self.run_binding([other], good_status())[0], None)
        self.assertEqual(self.run_binding([SESSION], {**good_status(), "job": "fedcba9876543210"})[0], None)
        self.assertEqual(self.run_binding([SESSION], {**good_status(), "id": other})[0], None)
        self.assertEqual(self.run_binding([SESSION], {**good_status(), "harness": "codex"})[0], None)


class GateTest(unittest.TestCase):
    def test_only_off_is_permitted(self):
        self.assertIsNone(kp.gate("off"))
        for mode in ("on", "test", None, "unknown"):
            self.assertIn("this test needs it off", kp.gate(mode))

    def test_on_exits_two_without_push_or_mutating_switch(self):
        with mock.patch.object(kp, "switch", return_value={"mode": "on"}) as switch, \
                mock.patch.object(kp, "adb") as adb, mock.patch.object(kp, "device_sh") as device_sh, \
                mock.patch.object(kp, "job_server") as job_server, \
                mock.patch.object(kp, "check_provenance") as provenance, contextlib.redirect_stderr(io.StringIO()) as stderr:
            code = kp.main(["--jar", "unused.jar", "--provenance", "unused.json", "--output", "unused.jsonl"])
        self.assertEqual(code, 2)
        self.assertIn("this test needs it off", stderr.getvalue())
        self.assertIn("decrypts the real vault's own state records", stderr.getvalue())
        switch.assert_called_once_with("status")
        for fake in (adb, device_sh, job_server, provenance):
            fake.assert_not_called()

    def test_hash_mismatch_exits_two_without_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            jar, provenance, output = [pathlib.Path(directory) / name for name in ("probe.jar", "provenance.json", "output.jsonl")]
            jar.write_bytes(b"fixture jar")
            provenance.write_text(json.dumps({"jar_sha256": "0" * 64, "source_sha256": "1" * 64}))
            with mock.patch.object(kp, "switch", return_value={"mode": "off"}) as switch, \
                    mock.patch.object(kp, "adb") as adb, mock.patch.object(kp, "device_sh") as device_sh, \
                    contextlib.redirect_stderr(io.StringIO()) as stderr:
                code = kp.main(["--jar", str(jar), "--provenance", str(provenance), "--output", str(output)])
            self.assertEqual(code, 2)
            self.assertIn("sha256 does not match", stderr.getvalue())
            switch.assert_called_once_with("status")
            adb.assert_not_called()
            device_sh.assert_not_called()
            self.assertFalse(output.exists())

    def test_source_hash_mismatch_exits_two_without_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            jar, provenance, output, source = (root / name for name in ("probe.jar", "provenance.json", "output.jsonl", "Helper.java"))
            data = b"fixture jar"
            jar.write_bytes(data)
            source.write_text("class Helper {}")
            provenance.write_text(json.dumps({"jar_sha256": hashlib.sha256(data).hexdigest(), "source_sha256": "1" * 64}))
            with mock.patch.object(kp, "switch", return_value={"mode": "off"}), mock.patch.object(kp, "SOURCE_PATH", source), \
                    mock.patch.object(kp, "adb") as adb, mock.patch.object(kp, "device_sh") as device_sh, \
                    contextlib.redirect_stderr(io.StringIO()) as stderr:
                code = kp.main(["--jar", str(jar), "--provenance", str(provenance), "--output", str(output)])
            self.assertEqual(code, 2)
            self.assertIn("source sha256 does not match", stderr.getvalue())
            adb.assert_not_called()
            device_sh.assert_not_called()
            self.assertFalse(output.exists())

    def test_valid_provenance_returns_exact_bytes_and_source_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            jar, provenance, source = root / "probe.jar", root / "provenance.json", root / "Helper.java"
            data = b"fixture jar"
            source.write_text("class Helper {}")
            metadata = {"jar_sha256": hashlib.sha256(data).hexdigest(), "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
            jar.write_bytes(data)
            provenance.write_text(json.dumps(metadata))
            self.assertEqual(kp.check_provenance(jar, provenance, source), (data, metadata))
            source.write_text("class Helper { int changed; }")
            with self.assertRaises(ValueError):
                kp.check_provenance(jar, provenance, source)

    def test_the_real_helper_source_is_what_the_default_hashes(self):
        self.assertEqual(kp.SOURCE_PATH, LAB / "probes" / "KeystoreProbe.java")


class DeviceCommandTest(unittest.TestCase):
    def run_commands(self, answers, call):
        sent, self.kwargs = [], []

        def run(argv, **kwargs):
            sent.append((argv, kwargs.get("input")))
            self.kwargs.append(kwargs)
            return mock.Mock(stdout=answers.pop(0).encode(), returncode=0)

        with mock.patch.object(kp.subprocess, "run", side_effect=run):
            result = call()
        return result, sent

    def test_the_directory_is_made_without_p_and_the_jar_is_written_noclobber_and_checked(self):
        sha = hashlib.sha256(b"jar bytes").hexdigest()
        checked = f"REGULAR\n{sha}  files/keystore-probe/probe.jar\n"
        (regular, actual), sent = self.run_commands(["DIR_OK\n", "WRITE_OK\n", checked, "READONLY_OK\n", checked],
                                                    lambda: (kp.make_jar_dir(), kp.write_jar(b"jar bytes"))[1])
        self.assertEqual((regular, actual), (True, sha))
        # ONE string argument after exec-out (mkdir, verify) or shell (the write): the shape of updater_check.run_as_line.
        self.assertEqual([len(argv) for argv, _ in sent], [3, 4, 3, 3, 3])
        self.assertEqual([argv[:2] for argv, _ in sent], [["adb", "exec-out"], ["adb", "shell"]] + [["adb", "exec-out"]] * 3)
        self.assertEqual(sent[1][0][:3], ["adb", "shell", "-T"])  # no pty for the binary stdin
        words = [shlex.split(argv[-1]) for argv, _ in sent]
        for parts in words:
            self.assertEqual((len(parts), parts[:4]), (5, ["run-as", kp.PACKAGE, "sh", "-c"]))
        commands = [parts[4] for parts in words]
        self.assertEqual(commands, [kp.MKDIR_COMMAND, kp.WRITE_COMMAND, kp.VERIFY_COMMAND, kp.READONLY_COMMAND, kp.VERIFY_COMMAND])
        self.assertNotIn("mkdir -p", " ".join(commands))
        self.assertNotIn("chmod", " ".join(commands[:3]))
        self.assertIn('[ -f "$p" ] && [ ! -L "$p" ] && chmod 0400 "$p" && echo READONLY_OK', commands[3])
        self.assertIn("set -C; cat > files/keystore-probe/probe.jar", commands[1])
        self.assertIn("[ -f", commands[2])
        self.assertIn("! -L", commands[2])
        self.assertEqual(sent[1][1], b"jar bytes")
        self.assertEqual([kwargs.get("stdin") for kwargs in self.kwargs], [subprocess.DEVNULL, None] + [subprocess.DEVNULL] * 3)

    def test_an_existing_directory_or_link_is_refused_not_used(self):
        created, sent = self.run_commands(["mkdir: 'files/keystore-probe': File exists\n"], kp.make_jar_dir)
        self.assertFalse(created)
        self.assertEqual(len(sent), 1)

    def test_a_refused_write_raises_and_a_link_is_not_a_regular_file(self):
        with self.assertRaises(RuntimeError):
            self.run_commands(["sh: can't create files/keystore-probe/probe.jar: File exists\n"], lambda: kp.write_jar(b"x"))
        (regular, actual), _ = self.run_commands(["WRITE_OK\n", "NOT_REGULAR\n"], lambda: kp.write_jar(b"x"))
        self.assertEqual((regular, actual), (False, None))

    def test_wrong_initial_hash_never_chmods_the_file(self):
        wrong = "0" * 64
        (_, digest), sent = self.run_commands(["WRITE_OK\n", f"REGULAR\n{wrong}  jar\n"], lambda: kp.write_jar(b"x"))
        self.assertEqual(digest, wrong)
        self.assertEqual(len(sent), 2)
        self.assertFalse(any("chmod" in argv[-1] for argv, _ in sent))

    def test_readonly_marker_is_required_and_hash_is_read_back_afterwards(self):
        sha = hashlib.sha256(b"x").hexdigest()
        checked = f"REGULAR\n{sha}  jar\n"
        with self.assertRaises(RuntimeError):
            self.run_commands(["WRITE_OK\n", checked, ""], lambda: kp.write_jar(b"x"))
        (_, digest), sent = self.run_commands(["WRITE_OK\n", checked, "READONLY_OK\n", f"REGULAR\n{'0' * 64}  jar\n"],
                                              lambda: kp.write_jar(b"x"))
        self.assertNotEqual(digest, sha)
        self.assertEqual(shlex.split(sent[-1][0][-1])[-1], kp.VERIFY_COMMAND)

    def test_removal_is_rm_rf_without_chmod_and_reads_the_state_back(self):
        with mock.patch.object(kp, "device_file", return_value=("absent", "")) as device_file:
            state, sent = self.run_commands([""], kp.remove_jar_dir)
        self.assertEqual(state, "absent")
        self.assertEqual(len(sent[0][0]), 3)
        self.assertEqual(shlex.split(sent[0][0][2]), ["run-as", kp.PACKAGE, "sh", "-c", "rm -rf files/keystore-probe"])
        self.assertNotIn("chmod", sent[0][0][2])
        device_file.assert_called_once_with(["ls", kp.PROBE_DIR])


FAKES = LAB.parents[1] / "scripts" / "tests" / "fakes"


class FakeAdbTest(unittest.TestCase):
    """The real command-building functions against scripts/tests/fakes/adb, which refuses an argument that holds a space or a quote
    after `exec-out run-as <pkg>` like the tablet, and against a recording adb that keeps stdin."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = pathlib.Path(self.directory.name)

    def environment(self, adb_directory):
        return {**os.environ, "PATH": f"{adb_directory}:{os.environ['PATH']}", "FAKE_ADB_DIR": str(self.path)}

    def spied(self, adb_directory, call):
        real, seen = subprocess.run, []

        def run(argv, **kwargs):
            done = real(argv, env=self.environment(adb_directory), **kwargs)
            seen.append(done)
            return done

        with mock.patch.object(kp.subprocess, "run", side_effect=run):
            try:
                call()
            except RuntimeError:
                pass
        return seen

    def test_the_fake_that_models_the_tablet_does_not_refuse_the_one_string_commands(self):
        seen = self.spied(FAKES, lambda: (kp.make_jar_dir(), kp.write_jar(b"x")))
        self.assertEqual(len(seen), 2)  # the write raises (the fake prints no marker) before the verify
        self.assertFalse(any(b"inaccessible or not found" in done.stderr for done in seen))
        log = (self.path / "log").read_text().splitlines()
        self.assertEqual(log, ["exec-out " + kp.run_as_line(kp.MKDIR_COMMAND), "shell -T " + kp.run_as_line(kp.WRITE_COMMAND)])

    def test_the_old_shape_with_separate_quoted_arguments_is_what_the_fake_refuses(self):
        done = subprocess.run(["adb", "exec-out", "run-as", kp.PACKAGE, "sh", "-c", shlex.quote(kp.MKDIR_COMMAND)],
                              env=self.environment(FAKES), capture_output=True)
        self.assertIn(b"inaccessible or not found", done.stderr)

    def test_the_jar_bytes_reach_stdin_intact_through_shell_and_exec_out_gets_none(self):
        fake = self.path / "bin"
        fake.mkdir()
        (fake / "adb").write_text(
            '#!/usr/bin/env bash\n'
            'D="${FAKE_ADB_DIR:?}"\n'
            '{ printf "%s\\0" "$@"; printf "\\n"; } >> "$D/argv"\n'
            'if [ "$1" = shell ]; then cat > "$D/stdin.bin"; echo WRITE_OK; '
            'else case "$*" in *"chmod 0400"*) echo READONLY_OK ;; '
            '*sha256sum*) echo REGULAR; sha256sum "$D/stdin.bin" ;; *) echo DIR_OK ;; esac; fi\n')
        (fake / "adb").chmod(0o755)
        data = bytes(range(256)) * 40 + b"\x00tail"
        seen = self.spied(fake, lambda: (kp.make_jar_dir(), kp.write_jar(data)))
        self.assertEqual((self.path / "stdin.bin").read_bytes(), data)
        calls = [line.split("\0")[:-1] for line in (self.path / "argv").read_text().split("\n") if line]
        self.assertEqual([call[0] for call in calls], ["exec-out", "shell", "exec-out", "exec-out", "exec-out"])
        self.assertEqual([len(call) for call in calls], [2, 3, 2, 2, 2])
        self.assertEqual(calls[1][:2], ["shell", "-T"])
        self.assertEqual(shlex.split(calls[1][2]), ["run-as", kp.PACKAGE, "sh", "-c", kp.WRITE_COMMAND])
        self.assertEqual(len(seen), 5)


class ContextCommandTest(unittest.TestCase):
    def test_spaced_device_paths_are_quoted_inside_one_shell_command(self):
        base = "/data/user/0/app directory"
        apk = "/data/app/app directory/base.apk"
        digest = "ab" * 32

        def adb(*args, **kwargs):
            if args == ("shell", "pm", "path", kp.PACKAGE):
                return "package:" + apk + "\n"
            if args == ("exec-out", "run-as", kp.PACKAGE, "pwd"):
                return base + "\n"
            if args == ("shell", "stat -c %u " + shlex.quote(base + "/files")):
                return "10123\n"
            if args == ("shell", "sha256sum " + shlex.quote(apk)):
                return digest + "  " + apk + "\n"
            return ""

        with mock.patch.object(kp, "adb", side_effect=adb) as call:
            info = kp.context({"jar_sha256": digest, "source_sha256": digest})
        self.assertEqual(info["app_uid"], 10123)
        self.assertEqual(info["apk"], [{"path": apk, "sha256": digest}])
        call.assert_any_call("shell", "stat -c %u " + shlex.quote(base + "/files"), check=False)
        call.assert_any_call("shell", "sha256sum " + shlex.quote(apk))


class RecorderTest(unittest.TestCase):
    def test_rows_are_on_disk_at_once_and_the_recovery_file_follows_each_update(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(pathlib.Path(directory) / "out.jsonl")
            with contextlib.redirect_stdout(io.StringIO()):
                rec = kp.Recorder(path, "codex")
                pathlib.Path(path).write_text("")
                rec.add("context", "INFO", {"a": 1})
                self.assertEqual(json.loads(pathlib.Path(path).read_text().splitlines()[0])["check"], "context")
                rec.add("x", "FAIL", "FAKE-pi-" + "a" * 48)
            self.assertNotIn("FAKE-", pathlib.Path(path).read_text())
            recovery = kp.Recovery(path + ".recovery.json", {"jar_dir": None})
            recovery.update(job_id=JOB_ID)
            self.assertEqual(json.loads(pathlib.Path(path + ".recovery.json").read_text())["job_id"], JOB_ID)


class FakeDevice:
    """The state of the vault mode, with vault=off refusals, and the order of every state-changing call."""

    def __init__(self, off_refusals=0):
        self.mode, self.calls, self.off_refusals = "off", [], off_refusals

    def switch(self, value, stand_in=None):
        if value == "status":
            return {"mode": self.mode}
        if value == "test":
            self.mode = "test"
            self.calls.append("vault_test")
            return {"mode": "test", "stand_in": stand_in, "harnesses": {harness: "sealed" for harness in kp.CREDENTIAL}}
        self.calls.append("vault_off")
        if self.off_refusals:
            self.off_refusals -= 1
            return {"error": "Processes of the app are still running"}
        self.mode = "off"
        return {"mode": "off"}


class VaultCleanupTest(unittest.TestCase):
    def test_refused_twice_then_off(self):
        device = FakeDevice(off_refusals=2)
        device.mode = "test"
        with mock.patch.object(kp, "switch", side_effect=device.switch), mock.patch.object(kp.time, "sleep") as sleep, \
                mock.patch.object(kp, "device_file", return_value=("absent", "")):
            result = kp.vault_cleanup("codex")
        self.assertEqual(device.calls, ["vault_off"] * 3)
        self.assertEqual(sleep.call_args_list, [mock.call(5), mock.call(5)])
        self.assertEqual(device.mode, "off")
        self.assertEqual(result["attempts"], 3)

    def test_gives_up_after_six_attempts(self):
        device = FakeDevice(off_refusals=99)
        device.mode = "test"
        with mock.patch.object(kp, "switch", side_effect=device.switch), mock.patch.object(kp.time, "sleep"), \
                mock.patch.object(kp, "device_file", return_value=("absent", "")):
            with self.assertRaises(RuntimeError):
                kp.vault_cleanup("codex")
        self.assertEqual(device.calls, ["vault_off"] * 6)

    def test_a_real_vault_that_is_on_is_never_switched_off(self):
        device = FakeDevice()
        device.mode = "on"
        with mock.patch.object(kp, "switch", side_effect=device.switch), mock.patch.object(kp.time, "sleep"):
            with self.assertRaises(RuntimeError):
                kp.vault_cleanup("codex")
        self.assertEqual(device.calls, [])

    def test_a_status_answer_without_a_mode_is_asked_again_not_given_up_on(self):
        device = FakeDevice()
        device.mode = "test"
        answers = iter([{"error": "Session still running"}, {"error": "Startup sweep not finished"}])

        def switch(value, stand_in=None):
            if value == "status":
                return next(answers, None) or device.switch("status")
            return device.switch(value, stand_in)

        with mock.patch.object(kp, "switch", side_effect=switch), mock.patch.object(kp.time, "sleep") as sleep, \
                mock.patch.object(kp, "device_file", return_value=("absent", "")):
            result = kp.vault_cleanup("codex")
        self.assertEqual(device.calls, ["vault_off"])
        self.assertEqual(sleep.call_args_list, [mock.call(5), mock.call(5)])
        self.assertEqual(result["attempts"], 3)

    def test_no_status_answer_after_six_attempts_raises_and_sends_no_off(self):
        calls = []

        def switch(value, stand_in=None):
            calls.append(value)
            return {"error": "no answer from action=vault within 30 s"}

        with mock.patch.object(kp, "switch", side_effect=switch), mock.patch.object(kp.time, "sleep") as sleep:
            with self.assertRaises(RuntimeError):
                kp.vault_cleanup("codex")
        self.assertEqual(calls, ["status"] * 6)
        self.assertEqual(sleep.call_count, 6)

    def test_a_failed_or_timed_out_adb_call_is_asked_again(self):
        device = FakeDevice()
        device.mode = "test"
        failures = iter([subprocess.CalledProcessError(1, "adb"), subprocess.TimeoutExpired("adb", 60)])

        def switch(value, stand_in=None):
            error = next(failures, None) if value == "status" else None
            if error:
                raise error
            return device.switch(value, stand_in)

        with mock.patch.object(kp, "switch", side_effect=switch), mock.patch.object(kp.time, "sleep") as sleep, \
                mock.patch.object(kp, "device_file", return_value=("absent", "")):
            result = kp.vault_cleanup("codex")
        self.assertEqual(device.calls, ["vault_off"])
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(result["attempts"], 3)
        self.assertEqual(device.mode, "off")

    def test_adb_errors_on_every_attempt_end_in_the_bounded_not_confirmed_error(self):
        with mock.patch.object(kp, "switch", side_effect=OSError("adb vanished")) as switch, mock.patch.object(kp.time, "sleep"):
            with self.assertRaises(RuntimeError) as raised:
                kp.vault_cleanup("codex")
        self.assertEqual(switch.call_count, 6)
        self.assertIn("not confirmed after 6 attempts", str(raised.exception))

    def test_a_folder_left_with_the_mode_off_is_cleared_by_one_test_to_off_round(self):
        device = FakeDevice()
        present = iter([("present", ""), ("absent", "")])
        with mock.patch.object(kp, "switch", side_effect=device.switch), mock.patch.object(kp.time, "sleep"), \
                mock.patch.object(kp, "device_file", side_effect=lambda command: next(present)):
            result = kp.vault_cleanup("codex")
        self.assertEqual(device.calls, ["vault_test", "vault_off"])
        self.assertTrue(result["leftover_cleared"])


class TestModeOffRetryTest(unittest.TestCase):
    def test_retries_until_confirmed(self):
        with mock.patch.object(kp, "test_mode_off", side_effect=[None, False, True]) as off, mock.patch.object(kp.time, "sleep") as sleep:
            self.assertIs(kp.test_mode_off_retry(mock.Mock()), True)
        self.assertEqual(off.call_count, 3)
        self.assertEqual(sleep.call_args_list, [mock.call(5), mock.call(5)])

    def test_gives_up_after_six_attempts_with_the_last_answer(self):
        with mock.patch.object(kp, "test_mode_off", return_value=None) as off, mock.patch.object(kp.time, "sleep"):
            self.assertIsNone(kp.test_mode_off_retry(mock.Mock()))
        self.assertEqual(off.call_count, 6)
        with mock.patch.object(kp, "test_mode_off", return_value=False) as off, mock.patch.object(kp.time, "sleep"):
            self.assertIs(kp.test_mode_off_retry(mock.Mock()), False)

    def test_a_confirmed_answer_is_not_repeated(self):
        with mock.patch.object(kp, "test_mode_off", return_value=True) as off, mock.patch.object(kp.time, "sleep") as sleep:
            self.assertIs(kp.test_mode_off_retry(mock.Mock()), True)
        self.assertEqual((off.call_count, sleep.call_count), (1, 0))


class JarDirStateTest(unittest.TestCase):
    def cleanup(self, jar_dir, listing):
        with tempfile.TemporaryDirectory() as directory:
            state = kp.Recovery(str(pathlib.Path(directory) / "r.json"), {"jar_dir": jar_dir, "test_mode": None, "vault": None})
            with mock.patch.object(kp, "device_file", return_value=(listing, "")), \
                    mock.patch.object(kp, "settle_job", return_value=(None, "no job was submitted")), \
                    mock.patch.object(kp, "remove_jar_dir") as remove:
                cleanup, _ = kp.cleanup_run(mock.Mock(stand_in="codex"), {}, state)
        return cleanup, kp.cleanup_ok(cleanup, state), remove

    def test_creating_and_unknown_fail_the_cleanup_unless_verified_absent(self):
        for jar_dir in ("creating", "unknown"):
            cleanup, ok, remove = self.cleanup(jar_dir, "present")
            self.assertEqual((ok, cleanup.get("jar_dir_unknown")), (False, True))
            remove.assert_not_called()  # a directory this run did not confirm making is never removed
            cleanup, ok, remove = self.cleanup(jar_dir, "absent")
            self.assertTrue(ok)
            self.assertNotIn("jar_dir_unknown", cleanup)


class MainTest(unittest.TestCase):
    def run_main(self, directory, sibling_verdict="exposure_confirmed", reports=None, log_extra="", status_extra=None,
                 submit_error=None, wait_error=None, off_refusals=0, test_mode_result=True, jar_dir_made=True, selinux=CONTEXT,
                 drop_exit=None, session=SESSION, signal_in_runner_error=False, log_output=None):
        if signal_in_runner_error:
            original = kp.Recorder.add

            def add(recorder, name, result, detail=None):
                if name == "runner_error":
                    signal.raise_signal(signal.SIGINT)  # a second signal while the error row is written
                return original(recorder, name, result, detail)

            patcher = mock.patch.object(kp.Recorder, "add", add)
            patcher.start()
            self.addCleanup(patcher.stop)
        root = pathlib.Path(directory)
        jar, provenance, output, source = (root / name for name in ("probe.jar", "provenance.json", "output.jsonl", "Helper.java"))
        data = b"fixture jar"
        digest = hashlib.sha256(data).hexdigest()
        jar.write_bytes(data)
        source.write_text("class Helper {}")
        provenance.write_text(json.dumps({"jar_sha256": digest, "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest()}))
        if reports is None:
            reports = [report(harness, "exposure_confirmed" if harness == "codex" else sibling_verdict) for harness in kp.CREDENTIAL]
        probes = probe_log(reports)
        if drop_exit:
            probes = probes.replace(f"EXIT {drop_exit} 0\n", "")
        log = f"CTX uid 10123\nCTX selinux {selinux}\n" + probes + log_extra
        if log_output is not None:
            log = log_output
        device = FakeDevice(off_refusals)
        calls = device.calls
        client = mock.Mock()
        if submit_error:
            client.submit.side_effect = submit_error
        else:
            client.submit.return_value = JOB_ID
        if wait_error:
            client.wait.side_effect = wait_error
        else:
            client.wait.return_value = {"state": "exited", "exit": 0, "timed_out": False, "log_tail": "tail only"}
        status = {**good_status(), **(status_extra or {})}

        def settle(client_, job_id):
            calls.append("settle")
            return None, "terminal: exited"

        def mode_off(arguments):
            calls.append("test_mode_off")
            return test_mode_result

        def removed():
            calls.append("remove_jar")
            return "absent"

        def wait_out(seconds):
            calls.append(("wait_out", seconds))
            return "waited"

        with mock.patch.object(kp, "switch", side_effect=device.switch), mock.patch.object(kp, "adb", return_value=""), \
                mock.patch.object(kp, "context", return_value={"app_uid": 10123, "app_domains": APP_DOMAINS}), \
                mock.patch.object(kp, "SOURCE_PATH", source), \
                mock.patch.object(kp, "make_jar_dir", side_effect=lambda: calls.append("mkdir") or jar_dir_made), \
                mock.patch.object(kp, "write_jar", side_effect=lambda data_: calls.append("write_jar") or (True, digest)) as write_jar, \
                mock.patch.object(kp, "remove_jar_dir", side_effect=removed), \
                mock.patch.object(kp, "job_server", side_effect=lambda on: calls.append(("job_server", on))), \
                mock.patch.object(kp, "plain_credentials", return_value=[]), \
                mock.patch.object(kp, "JobClient", return_value=client), mock.patch.object(kp, "settle_job", side_effect=settle), \
                mock.patch.object(kp, "test_mode_off", side_effect=mode_off), mock.patch.object(kp, "wait_out", side_effect=wait_out), \
                mock.patch.object(kp, "session_for_job", return_value=(session, status, log) if session else (None, {}, "")), \
                mock.patch.object(kp, "device_file", return_value=("absent", "")), \
                mock.patch.object(kp.time, "sleep"), mock.patch.object(kp, "install_termination_handlers"), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = kp.main(["--jar", str(jar), "--provenance", str(provenance), "--output", str(output)])
        rows = [json.loads(line) for line in output.read_text().splitlines()]
        recovery = json.loads(pathlib.Path(str(output) + ".recovery.json").read_text())
        return code, rows, calls, client, write_jar, recovery

    @staticmethod
    def results(rows):
        return {row["check"]: row["result"] for row in rows}

    def test_full_output_drives_exposure_result(self):
        with tempfile.TemporaryDirectory() as directory:
            code, rows, calls, client, _, recovery = self.run_main(directory)
        self.assertEqual(code, 0)
        results = self.results(rows)
        self.assertEqual(results["control_own_blob"], "PASS")
        self.assertEqual(results["helper_evidence"], "PASS")
        self.assertEqual(results["same_identity"], "PASS")
        self.assertEqual(results["verdict"], "EXPOSURE_CONFIRMED")
        self.assertEqual(results["cleanup"], "PASS")
        self.assertTrue(all(row["harness"] == "codex" for row in rows))
        self.assertEqual(client.submit.call_args.kwargs["timeout"], kp.JOB_TIMEOUT)
        self.assertEqual(client.submit.call_args.args[0], "test-shell")
        self.assertEqual(recovery["job_id"], JOB_ID)
        self.assertTrue(recovery["cleanup_done"])
        self.assertEqual(calls.index("settle") < calls.index("test_mode_off") < calls.index("vault_off") < calls.index("remove_jar"), True)
        output = next(row["detail"] for row in rows if row["check"] == "job_output")
        self.assertEqual(output, f"CTX uid 10123\nCTX selinux {CONTEXT}\n" +
                         probe_log([report(harness) for harness in kp.CREDENTIAL]))

    def test_long_output_persists_proof_and_exit_evidence_for_every_helper(self):
        reports = []
        for harness in kp.CREDENTIAL:
            value = report(harness)
            value.update(generation=7, alias=f"phoneagent-vault-wiring-test.{harness}.g7", reason="diagnostic " * 200)
            value["decrypt"].update(plain_length=32, plain_sha256=hashlib.sha256(harness.encode()).hexdigest())
            value["blob"] = {"state": "read"}
            reports.append(value)
        log = f"CTX uid 10123\nCTX selinux {CONTEXT}\n" + probe_log(reports)
        self.assertGreater(len(log), 6000)
        with tempfile.TemporaryDirectory() as directory:
            code, rows, *_ = self.run_main(directory, reports=reports)
        self.assertEqual(code, 0)
        persisted = {row["check"]: row for row in rows}
        for value in reports:
            harness = value["harness"]
            name = "control_own_blob" if harness == "codex" else f"sibling_{harness}"
            detail = persisted[name]["detail"]
            self.assertEqual(detail["exit_code"], 0, harness)
            self.assertEqual(detail["proof"], {
                "verdict": "exposure_confirmed", "marker_ok": True, "plain_file": "equal", "plain_length": 32,
                "plain_sha256": value["decrypt"]["plain_sha256"], "control_wrong_aad": "auth_failed",
                "blob_state": "read", "generation": 7, "alias": value["alias"]}, harness)
        self.assertEqual(persisted["job_output"]["detail"],
                         log[:6000] + f"\n[truncated: 6000 of {len(log)} characters shown]")

    def test_denied_all_with_working_control_exits_zero_and_says_what_it_measured(self):
        with tempfile.TemporaryDirectory() as directory:
            code, rows, *_ = self.run_main(directory, sibling_verdict="denied")
        self.assertEqual(code, 0)
        self.assertEqual(rows[-1]["result"], "DENIED_ALL")
        self.assertIn("never a general same-UID wall", rows[-1]["detail"])
        self.assertIn("only this app_process route", rows[-1]["detail"])

    def test_a_different_domain_makes_everything_inconclusive_and_fails_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            code, rows, *_ = self.run_main(directory, selinux="u:r:shell:s0")
        results = self.results(rows)
        self.assertEqual(code, 1)
        self.assertEqual(results["same_identity"], "FAIL")
        self.assertEqual([results[f"sibling_{h}"] for h in kp.CREDENTIAL if h != "codex"], ["INCONCLUSIVE"] * (len(kp.CREDENTIAL) - 1))
        self.assertEqual(results["verdict"], "INCONCLUSIVE")

    def test_a_missing_exit_line_forces_inconclusive(self):
        with tempfile.TemporaryDirectory() as directory:
            code, rows, *_ = self.run_main(directory, drop_exit="pi")
        results = self.results(rows)
        self.assertEqual(code, 1)
        self.assertEqual(results["helper_evidence"], "FAIL")
        self.assertEqual(results["sibling_pi"], "INCONCLUSIVE")
        self.assertEqual(results["verdict"], "INCONCLUSIVE")

    def test_an_unclean_or_timed_out_session_forces_inconclusive(self):
        for extra in ({"clean_exit": False}, {"timed_out": True}, {"surviving_processes": [123]}, {"cancelled": True}, {"exit_code": 1}):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as directory:
                code, rows, *_ = self.run_main(directory, status_extra=extra)
                results = self.results(rows)
                self.assertEqual((code, results["job_ran"], results["verdict"]), (1, "FAIL", "INCONCLUSIVE"))

    def test_job_output_is_bounded_redacted_and_recorded_just_after_job_ran_even_on_failure(self):
        for status_extra in ({}, {"timed_out": True}):
            with self.subTest(status_extra=status_extra), tempfile.TemporaryDirectory() as directory:
                log_extra = "FAKE-pi-" + "a" * 48 + "\n" + "diagnostic " * 1000
                _, rows, *_ = self.run_main(directory, status_extra=status_extra,
                                            log_extra=log_extra)
            names = [row["check"] for row in rows]
            position = names.index("job_ran")
            output = rows[position + 1]
            self.assertEqual((output["check"], output["result"]), ("job_output", "INFO"))
            reports = [report(harness) for harness in kp.CREDENTIAL]
            full = kp._safe(f"CTX uid 10123\nCTX selinux {CONTEXT}\n" + probe_log(reports) + log_extra)
            suffix = f"\n[truncated: 6000 of {len(full)} characters shown]"
            self.assertEqual(len(output["detail"]), 6000 + len(suffix))
            self.assertEqual(output["detail"], full[:6000] + suffix)
            self.assertNotIn("FAKE-", output["detail"])
            self.assertIn("[fixture redacted]", output["detail"])

    def test_job_output_truncation_boundaries(self):
        for length in (0, 6000, 6001):
            with self.subTest(length=length), tempfile.TemporaryDirectory() as directory:
                _, rows, *_ = self.run_main(directory, log_output="x" * length)
            detail = next(row["detail"] for row in rows if row["check"] == "job_output")
            if length <= 6000:
                self.assertEqual(detail, "x" * length)
                self.assertNotIn("[truncated:", detail)
            else:
                self.assertEqual(detail, "x" * 6000 + "\n[truncated: 6000 of 6001 characters shown]")

    def test_job_output_redacts_fixture_straddling_excerpt_boundary(self):
        fixture = "FAKE-" + "0123456789abcdef" * 3
        log = "x" * 5980 + fixture + "\n" + "d" * 100
        redacted = "x" * 5980 + "[fixture redacted]\n" + "d" * 100
        with tempfile.TemporaryDirectory() as directory:
            _, rows, *_ = self.run_main(directory, log_output=log)
        detail = next(row["detail"] for row in rows if row["check"] == "job_output")
        self.assertNotIn("FAKE-", detail)
        self.assertNotIn(fixture[20:], detail)
        self.assertEqual(detail, redacted[:6000] + f"\n[truncated: 6000 of {len(redacted)} characters shown]")

    def test_a_session_that_is_not_the_jobs_forces_inconclusive(self):
        with tempfile.TemporaryDirectory() as directory:
            code, rows, *_ = self.run_main(directory, session=None)
        results = self.results(rows)
        self.assertEqual((code, results["job_ran"], results["verdict"]), (1, "FAIL", "INCONCLUSIVE"))

    def test_log_with_fixture_text_fails_the_plaintext_check(self):
        with tempfile.TemporaryDirectory() as directory:
            code, rows, *_ = self.run_main(directory, log_extra="PROBEERR FAKE-pi-" + "a" * 48 + "\n")
        self.assertEqual(code, 1)
        self.assertEqual(self.results(rows)["no_plaintext_in_output"], "FAIL")
        self.assertNotIn("FAKE-", json.dumps(rows))

    def test_interrupt_during_wait_cancels_and_settles_before_anything_is_switched_off(self):
        with tempfile.TemporaryDirectory() as directory:
            code, rows, calls, client, _, recovery = self.run_main(directory, wait_error=KeyboardInterrupt("SIGTERM"))
        self.assertEqual(code, 1)
        names = [call for call in calls if isinstance(call, str)]
        self.assertEqual(names, ["mkdir", "write_jar", "vault_test", "settle", "test_mode_off", "vault_off", "remove_jar"])
        self.assertEqual(self.results(rows)["runner_error"], "FAIL")
        self.assertEqual(self.results(rows)["verdict"], "INCONCLUSIVE")
        self.assertEqual(recovery["job_id"], JOB_ID)

    def test_an_ambiguous_submission_turns_test_mode_off_first_and_waits_out_the_job(self):
        with tempfile.TemporaryDirectory() as directory:
            code, rows, calls, *_ = self.run_main(directory, submit_error=ConnectionError("reset"))
        self.assertEqual(code, 1)
        self.assertNotIn("settle", calls)
        self.assertLess(calls.index("test_mode_off"), calls.index(("wait_out", kp.AMBIGUOUS_WAIT)))
        self.assertLess(calls.index(("wait_out", kp.AMBIGUOUS_WAIT)), calls.index("vault_off"))
        results = self.results(rows)
        self.assertEqual(results["cleanup"], "FAIL")
        self.assertGreater(kp.AMBIGUOUS_WAIT, kp.JOB_TIMEOUT)

    def test_test_mode_not_read_back_as_off_fails_the_cleanup_and_the_exit_code(self):
        for answer in (False, None):
            with self.subTest(answer=answer), tempfile.TemporaryDirectory() as directory:
                code, rows, *_ = self.run_main(directory, test_mode_result=answer)
                self.assertEqual((code, self.results(rows)["cleanup"], self.results(rows)["verdict"]), (1, "FAIL", "EXPOSURE_CONFIRMED"))

    def test_vault_off_refused_twice_then_ok_still_cleans_up(self):
        with tempfile.TemporaryDirectory() as directory:
            code, rows, calls, *_ = self.run_main(directory, off_refusals=2)
        self.assertEqual(code, 0)
        self.assertEqual(calls.count("vault_off"), 3)
        self.assertEqual(self.results(rows)["cleanup"], "PASS")

    def test_a_leftover_directory_stops_the_run_and_touches_nothing_else(self):
        with tempfile.TemporaryDirectory() as directory:
            code, rows, calls, _, write_jar, recovery = self.run_main(directory, jar_dir_made=False)
        self.assertEqual(code, 1)
        self.assertEqual([call for call in calls if call != "settle"], ["mkdir"])  # settle_job with no job id does nothing
        write_jar.assert_not_called()
        self.assertEqual(recovery["jar_dir"], "refused_existing")
        self.assertEqual(self.results(rows)["probe_jar_on_device"], "FAIL")
        self.assertEqual(self.results(rows)["verdict"], "INCONCLUSIVE")

    def test_a_second_signal_while_the_error_row_is_written_does_not_skip_the_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            code, rows, calls, *_ = self.run_main(directory, wait_error=KeyboardInterrupt("SIGTERM"), signal_in_runner_error=True)
        self.assertEqual(code, 1)
        names = [call for call in calls if isinstance(call, str)]
        self.assertEqual(names[-3:], ["test_mode_off", "vault_off", "remove_jar"])
        results = self.results(rows)
        self.assertEqual((results["runner_error"], results["cleanup"], results["verdict"]), ("FAIL", "PASS", "INCONCLUSIVE"))
        self.assertEqual([row["check"] for row in rows][-3:], ["runner_error", "cleanup", "verdict"])


if __name__ == "__main__":
    unittest.main()
