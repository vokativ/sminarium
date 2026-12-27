"""update_test.py without a device: the APK pair rules, the wait for the paired phone after an update, the emulator-only guard, the
refusal to remove an installed copy without --uninstall-first, and drift guards (build.py's --version-code really replaces the manifest's
versionCode, the manifest's own versionCode, the app restarts its service after an update). adb is never started.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(LAB))
import emulator_lab as el  # noqa: E402
import phonelink  # noqa: E402
import update_test as ut  # noqa: E402

SIGNER = "db" * 32


def apk(code, signer=SIGNER, package=el.PACKAGE):
    return {"package": package, "version_code": code, "version_name": "1.0", "signer": signer}


class ApkPairTest(unittest.TestCase):
    def test_a_good_pair_has_no_problem(self):
        self.assertEqual(ut.apk_row_problems(apk(1), apk(2)), [])

    def test_the_second_must_be_newer(self):
        self.assertIn("not higher", ut.apk_row_problems(apk(2), apk(2))[0])
        self.assertIn("not higher", ut.apk_row_problems(apk(3), apk(2))[0])

    def test_a_different_signer_is_named_because_android_refuses_that_update(self):
        self.assertIn("different keys", " ".join(ut.apk_row_problems(apk(1), apk(2, signer="cd" * 32))))

    def test_another_package_or_an_unreadable_apk_stops_the_test(self):
        self.assertIn("com.example", " ".join(ut.apk_row_problems(apk(1, package="com.example"), apk(2))))
        self.assertIn("v2 is not an APK", ut.apk_row_problems(apk(1), None)[0])
        self.assertIn("no signature", ut.apk_row_problems(apk(1, signer=None), apk(2))[0])


class WaitTest(unittest.TestCase):
    def lab(self):
        lab = mock.Mock()
        lab.sleep = lambda seconds: None
        return lab

    def test_it_waits_through_refused_connections_and_returns_the_health(self):
        lab = self.lab()
        lab.call.side_effect = [phonelink.LinkError("could not reach the device"), OSError("reset"), (503, None), (200, {"ok": True})]
        seconds, health, problem = ut.wait_for_answer(lab, mock.Mock(), {}, limit=60)
        self.assertEqual((health, problem), ({"ok": True}, None))
        self.assertEqual(lab.call.call_count, 4)

    def test_a_403_ends_the_wait_at_once_because_waiting_cannot_bring_back_a_pairing(self):
        lab = self.lab()
        lab.call.side_effect = phonelink.NotPaired("this phone is not paired")
        seconds, health, problem = ut.wait_for_answer(lab, mock.Mock(), {}, limit=60)
        self.assertIsNone(health)
        self.assertTrue(problem.startswith("NotPaired"))
        self.assertEqual(lab.call.call_count, 1)

    def test_no_answer_within_the_limit_says_the_last_error(self):
        lab = self.lab()
        lab.call.side_effect = phonelink.LinkError("could not reach the device (refused)")
        seconds, health, problem = ut.wait_for_answer(lab, mock.Mock(), {}, limit=0)
        self.assertEqual((health, problem), (None, None))  # the limit passed before the first try
        lab.call.side_effect = [phonelink.LinkError("could not reach the device (refused)")] * 1000
        with mock.patch.object(ut.time, "monotonic", side_effect=[0, 1, 2, 200, 200]):
            seconds, health, problem = ut.wait_for_answer(lab, mock.Mock(), {}, limit=100)
        self.assertIn("refused", problem)

    def test_phones_of_lists_id_and_time(self):
        self.assertEqual(ut.phones_of({"phones": [{"id": "a", "name": "n", "paired_at": 5}]}), [("a", 5)])
        self.assertEqual(ut.phones_of(None), [])
        self.assertEqual(ut.phones_of({}), [])


class VaultSessionTest(unittest.TestCase):
    def lab(self, status):
        lab = mock.Mock()
        lab.private.side_effect = lambda path: "s1\n" if path.endswith("latest") else json.dumps(status)
        return lab

    def test_a_session_under_the_real_vault_has_mode_on_and_no_vault_error(self):
        self.assertEqual(ut.vault_session_problems(self.lab({"job": "j1", "vault": {"mode": "on"}}), "j1"), [])
        self.assertIn("vault_error", ut.vault_session_problems(self.lab({"job": "j1", "vault": {"mode": "on"}, "vault_error": "boom"}), "j1")[0])
        self.assertIn("'off'", " ".join(ut.vault_session_problems(self.lab({"job": "j1", "vault": {"mode": "off"}}), "j1")))
        self.assertIn("None", " ".join(ut.vault_session_problems(self.lab({"job": "j1"}), "j1")))

    def test_a_session_of_another_job_is_a_problem(self):
        problems = ut.vault_session_problems(self.lab({"job": "other", "vault": {"mode": "on"}}), "j1")
        self.assertIn("not the job 'j1'", problems[0])
        self.assertIn("not the job 'j1'", ut.vault_session_problems(self.lab({"vault": {"mode": "on"}}), "j1")[0])

    def test_an_unreadable_status_is_a_problem_not_a_pass(self):
        lab = mock.Mock()
        lab.private.side_effect = lambda path: "s1\n" if path.endswith("latest") else None
        self.assertIn("no readable status.json", ut.vault_session_problems(lab, "j1")[0])


class RefusalTest(unittest.TestCase):
    def run_main(self, *extra, serial="emulator-5590"):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "out.jsonl"
            code = ut.main(["--serial", serial, "--apk-v1", "v1.apk", "--apk-v2", "v2.apk", "--output", str(out), *extra])
            rows = [json.loads(line) for line in out.read_text().splitlines()] if out.exists() else []
        return code, rows

    def test_a_device_that_is_not_an_emulator_is_refused_before_adb_or_the_apks_are_touched(self):
        with mock.patch.object(el.subprocess, "run", side_effect=AssertionError("adb or aapt2 was started")), \
                mock.patch.object(el, "apk_identity", side_effect=AssertionError("an APK was read")):
            with self.assertRaises(SystemExit) as stop:
                self.run_main(serial="TABLETSERIAL01")
        self.assertIn("not an emulator", str(stop.exception))

    def test_an_installed_copy_is_not_removed_without_the_flag(self):
        lab = mock.Mock()
        lab.installed.return_value = True
        lab.shell.return_value = "x"
        lab.sdk.return_value = 37
        with mock.patch.object(el, "Lab", return_value=lab), mock.patch.object(el, "apk_identity", side_effect=[
                {"package": el.PACKAGE, "version_code": 1, "version_name": "1", "signer": SIGNER}, {"package": el.PACKAGE, "version_code": 2, "version_name": "1", "signer": SIGNER}]), \
                mock.patch.object(el, "file_sha256", return_value="00"), mock.patch.object(ut.os.path, "getsize", return_value=10):
            code, rows = self.run_main()
        self.assertEqual(code, 3)
        self.assertEqual([row["result"] for row in rows if row["check"] == "preflight"], ["INCONCLUSIVE"])
        lab.uninstall.assert_not_called()
        lab.install.assert_not_called()

    def test_a_results_file_that_exists_is_never_appended_to(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "out.jsonl"
            out.write_text("{}\n")
            with self.assertRaises(SystemExit):
                ut.main(["--serial", "emulator-5590", "--apk-v1", "a", "--apk-v2", "b", "--output", str(out)])
            self.assertEqual(out.read_text(), "{}\n")


class DriftTest(unittest.TestCase):
    def test_build_py_replaces_the_manifest_version_code_not_just_injects_one(self):
        # aapt2's --version-code only fills a manifest that has none: without --replace-version the second APK would carry versionCode 1 again
        # (found on 5 November 2026: the first v2 build said versionCode='1').
        build = (LAB / "build.py").read_text()
        self.assertIn('["--version-code", str(version_code)] if version_code is not None', build)
        self.assertRegex(build, r'if version:\n\s+version\.append\("--replace-version"\)')  # since 14 December 2026 shared with --version-name
        self.assertIn('"--version-code", type=int', build)
        self.assertIn('provenance["version_code_override"] = version_code', build)

    def test_the_manifest_has_a_version_code_for_the_first_release_to_start_from(self):
        manifest = (LAB / "AndroidManifest.xml").read_text()
        self.assertIn('android:versionCode="1"', manifest)
        self.assertIn(f'package="{el.PACKAGE}"', manifest)

    def test_the_app_restarts_its_service_after_an_update_without_a_tap(self):
        receiver = (LAB / "src" / "BootReceiver.java").read_text()
        manifest = (LAB / "AndroidManifest.xml").read_text()
        self.assertIn("MY_PACKAGE_REPLACED", manifest)
        self.assertIn("MY_PACKAGE_REPLACED", receiver)


if __name__ == "__main__":
    unittest.main()
