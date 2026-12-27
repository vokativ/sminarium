"""vibe_device_test.py on the workstation: how the tablet script's rows are read and judged. Nothing touches a device.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import vibe_device_test as vdt  # noqa: E402

CLEAN = {"state": "exited", "exit": 0, "timed_out": False}


def output(skip=(), extra=()):
    lines = [f"CHECK {name} PASS detail of {name}" for name in vdt.MANDATORY if name not in skip]
    return "\n".join([*lines, *extra]) + "\n"


def failed(rows):
    return sorted(name for name, result, _ in rows if result != "PASS")


class JobRows(unittest.TestCase):
    def test_every_mandatory_row_once_and_a_clean_job_passes(self):
        rows = vdt.job_rows(CLEAN, output(extra=["some command output", "  CHECK indented is not a row"]))
        self.assertEqual([name for name, _, _ in rows], list(vdt.MANDATORY))
        self.assertEqual(failed(rows), [])

    def test_an_early_fail_followed_by_more_than_the_tail_of_output_is_still_a_fail(self):
        text = output().replace("CHECK native_imports PASS", "CHECK native_imports FAIL") + "noise\n" * 2000
        self.assertGreater(len(text), 4000)
        self.assertEqual(failed(vdt.job_rows(CLEAN, text)), ["native_imports"])

    def test_a_missing_row_fails_by_name(self):
        self.assertEqual(failed(vdt.job_rows(CLEAN, output(skip=("links_current", "localhost")))), ["links_current", "localhost"])

    def test_a_duplicate_row_fails_even_when_both_pass(self):
        rows = vdt.job_rows(CLEAN, output(extra=["CHECK python PASS again"]))
        self.assertEqual(failed(rows), ["python"])

    def test_an_unknown_or_malformed_row_fails(self):
        for line in ("CHECK surprise PASS x", "CHECK python", "CHECK python MAYBE x", "CHECKpython PASS x"):
            with self.subTest(line):
                self.assertEqual(failed(vdt.job_rows(CLEAN, output(extra=[line]))), ["checks_output"])

    def test_an_unreadable_output_fails(self):
        self.assertEqual(failed(vdt.job_rows(CLEAN, None)), ["checks_output"])

    def test_a_job_that_timed_out_or_exited_badly_fails_with_good_rows(self):
        for final in ({**CLEAN, "timed_out": True}, {**CLEAN, "exit": 1}, {**CLEAN, "state": "failed"}, {"state": "exited", "exit": 0}):
            with self.subTest(final):
                self.assertEqual(failed(vdt.job_rows(final, output())), ["test_shell_job"])


class LedgerFields(unittest.TestCase):
    SHA = "cd" * 32

    def fields(self, failed_checks, **env):
        return vdt.ledger_fields(failed_checks, {"INSTALLED_APK_SHA256": self.SHA, **env})

    def test_a_run_that_installed_is_a_pass_with_the_full_sha(self):
        self.assertEqual(self.fields([], APK_INSTALL_SKIPPED="0"), ("PASS", {"apk_sha256": self.SHA}, {"install_skipped": False}))

    def test_a_run_whose_install_was_skipped_is_not_a_pass(self):
        self.assertEqual(self.fields([], APK_INSTALL_SKIPPED="1"), ("PASS_NO_INSTALL", {"apk_sha256": self.SHA}, {"install_skipped": True}))

    def test_an_unknown_install_status_is_not_a_pass(self):
        self.assertEqual(self.fields([]), ("PASS_NO_INSTALL", {"apk_sha256": self.SHA}, {"install_skipped": None}))

    def test_a_failed_run_is_a_fail_whatever_the_install(self):
        for skipped in ("0", "1"):
            self.assertEqual(self.fields(["python"], APK_INSTALL_SKIPPED=skipped)[0], "FAIL")

    def test_no_sha_gives_an_empty_build(self):
        self.assertEqual(vdt.ledger_fields([], {"APK_INSTALL_SKIPPED": "0"})[1], {})


if __name__ == "__main__":
    unittest.main()
