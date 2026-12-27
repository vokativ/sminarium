"""battery_states_test.py without a device: reading the app-op and standby bucket, judging the always-on rows of one state (survived, or
stopped and said why, or stopped silently, or not measured at all), the refusals before anything is changed, and that everything the run
changed is put back, each setting on its own, even when a state blows up or one restore fails. adb is never started.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import argparse
import json
import os
import pathlib
import sys
import subprocess
import tempfile
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import battery_states_test as bs  # noqa: E402
from runner_common import AdbError  # noqa: E402


def rows(**results):
    """always_on_test rows: enable, idle and job with the given results (a missing key = no row), no checks, no evidence."""
    return [{"scenario": name, "result": result, "evidence": {}} for name, result in results.items()]


RESTRICTED = {"state": "degraded", "degraded_reason": "background_restricted"}
RESTRICTED_SAMPLE = {"service_state": "degraded", "degraded_reason": "background_restricted", "foreground": False, "wake_lock": False,
                     "wakefulness": "Asleep"}


def enable_row(fresh=RESTRICTED, ready=False, foreground=False):
    """The enable row of a restricted app (checks and evidence as always_on_test writes them)."""
    return {"scenario": "enable", "result": "FAIL", "checks": {"always_on": True, "ready": ready, "foreground_service": foreground, "idle_notice": True},
            "evidence": {"service": RESTRICTED, "service_fresh": fresh}}


def idle_row(samples=None, **checks):
    base = {"samples": True, "ready_every_sample": False, "foreground_every_sample": False, "no_session_wake_lock": True, "screen_off_every_sample": True}
    return {"scenario": "idle", "result": "FAIL", "checks": {**base, **checks}, "evidence": {"samples": samples or [RESTRICTED_SAMPLE] * 3}}


def job_row(**checks):
    base = {"all_accepted_test_mode_survives": True, "all_exited_zero": True, "wake_lock_during_each": True, "wake_lock_gone_after_each": True,
            "service_foreground_after_each": False, "service_ready_after_each": False}
    job = {"accepted": True, "passed": True, "service_ready_after": False, "foreground_after": False, "service_after": RESTRICTED}
    return {"scenario": "job", "result": "FAIL", "checks": {**base, **checks}, "evidence": {"jobs": [job, job, job]}}


class Parsing(unittest.TestCase):
    def test_appop_modes(self):
        self.assertEqual(bs.parse_appop("No operations. | Default mode: allow"), "allow")
        self.assertEqual(bs.parse_appop("No operations. | Default mode: ignore"), "ignore")
        self.assertEqual(bs.parse_appop("RUN_ANY_IN_BACKGROUND: deny"), "deny")
        self.assertEqual(bs.parse_appop("RUN_ANY_IN_BACKGROUND: allow; time=+1d"), "allow")

    def test_an_explicit_default_is_reported_as_default_not_as_allow(self):
        # `set ... default` leaves the app restricted on the Pixel Tablet (22 October 2026): it is not equivalent to allow
        self.assertEqual(bs.parse_appop("RUN_ANY_IN_BACKGROUND: default"), "default")

    def test_an_unreadable_answer_is_an_error_not_a_mode_to_restore(self):
        for text in ("", "Error: unknown command", "No operations."):
            with self.assertRaises(ValueError, msg=text):
                bs.parse_appop(text)

    def test_bucket_numbers_become_the_names_set_standby_bucket_takes(self):
        self.assertEqual([bs.bucket_name(n) for n in ("10", "20", "45", "10\n")], ["active", "working_set", "restricted", "active"])
        self.assertIsNone(bs.bucket_name("50"))  # never: nothing we can put back by name
        self.assertIsNone(bs.bucket_name(""))

    def test_a_state_the_runner_cannot_put_back_is_refused(self):
        good = {"run_any_in_background": "allow", "bucket": "10"}
        self.assertIsNone(bs.baseline_problem(good))
        self.assertIn("allow", bs.baseline_problem({**good, "run_any_in_background": "default"}))
        self.assertIn("could not be put back", bs.baseline_problem({**good, "bucket": "50"}))


class Judging(unittest.TestCase):
    def test_all_three_scenarios_passing_is_survived(self):
        out = bs.summarise_state(rows(enable="PASS", idle="PASS", job="PASS"), 0)
        self.assertEqual((out["survived"], out["unexplained"], out["error"], out["degraded_reasons"]), (True, False, False, []))

    def test_the_restricted_state_as_the_app_reports_it_is_explained_scenario_by_scenario(self):
        # the shape of the 22 October 2026 device run with RUN_ANY_IN_BACKGROUND denied, with the per-observation fields added to always_on_test
        out = bs.summarise_state([enable_row(), idle_row(), job_row()], 1)
        self.assertEqual((out["survived"], out["unexplained"], out["error"], out["degraded_reasons"]), (False, False, False, ["background_restricted"]))
        self.assertEqual({k: v["explained"] for k, v in out["explanations"].items()}, {"enable": True, "idle": True, "job": True})

    def test_a_reason_at_enable_does_not_excuse_a_silent_stop_during_idle(self):
        # Greptile's finding: enable says background_restricted, then idle samples show the service gone with no reason, and job fails
        silent = [{"service_state": None, "degraded_reason": None, "foreground": False, "wake_lock": False, "wakefulness": "Asleep"}]
        out = bs.summarise_state([enable_row(), idle_row(samples=silent), job_row()], 1)
        self.assertEqual((out["unexplained"], out["explanations"]["idle"]["explained"], out["explanations"]["enable"]["explained"]), (True, False, True))
        self.assertIn("carries reason None", out["explanations"]["idle"]["why_not"])

    def test_one_sample_without_a_reason_among_explained_ones_is_enough_to_be_unexplained(self):
        samples = [RESTRICTED_SAMPLE, {**RESTRICTED_SAMPLE, "degraded_reason": None}, RESTRICTED_SAMPLE]
        out = bs.summarise_state([enable_row(), idle_row(samples=samples), job_row()], 1)
        self.assertTrue(out["unexplained"])

    def test_a_bare_degraded_state_is_not_a_restriction(self):
        # AlwaysOn reports `degraded` for a failed start too: only the reason says why
        sample = {**RESTRICTED_SAMPLE, "degraded_reason": None}
        out = bs.summarise_state([enable_row(), idle_row(samples=[sample, sample]), job_row()], 1)
        self.assertTrue(out["unexplained"])

    def test_a_reason_remembered_from_an_earlier_poll_is_not_evidence_for_this_observation(self):
        # enable's `service` is the last answer wait_ready ever got; the fresh health, asked afterwards, did not answer
        row = enable_row(fresh=None)
        row["evidence"]["service"] = {"state": "degraded", "degraded_reason": "background_restricted"}
        out = bs.summarise_state([row, idle_row(), job_row()], 1)
        self.assertEqual((out["unexplained"], out["explanations"]["enable"]["explained"]), (True, False))

    def test_rows_from_before_the_fresh_fields_existed_explain_nothing(self):
        old = enable_row()
        del old["evidence"]["service_fresh"]
        old["evidence"]["service"] = {"state": "degraded", "degraded_reason": "background_restricted"}
        self.assertTrue(bs.summarise_state([old, idle_row(), job_row()], 1)["unexplained"])

    def test_failures_a_restriction_cannot_cause_are_never_explained_by_it(self):
        for name, row in (("job refused or not exiting 0", job_row(all_exited_zero=False)),
                          ("wake lock not released", job_row(wake_lock_gone_after_each=False)),
                          ("idle with a wake lock held", idle_row(no_session_wake_lock=False)),
                          ("screen woke", idle_row(screen_off_every_sample=False))):
            rows_ = [enable_row(), idle_row(), job_row()]
            rows_[1 if row["scenario"] == "idle" else 2] = row
            out = bs.summarise_state(rows_, 1)
            self.assertTrue(out["unexplained"], name)

    def test_a_scenario_that_appears_twice_is_not_measured(self):
        out = bs.summarise_state([enable_row(), idle_row(), job_row(), job_row()], 1)
        self.assertEqual((out["error"], out["results"]["job"]), (True, None))

    def test_stopped_silently_is_unexplained(self):
        out = bs.summarise_state(rows(enable="PASS", idle="FAIL", job="FAIL"), 1)
        self.assertEqual((out["survived"], out["unexplained"], out["error"]), (False, True, False))

    def test_a_state_that_was_not_measured_is_an_error_even_if_a_reason_is_on_record(self):
        # the review's counterexample: enable FAIL with a reason, idle and job missing or ERROR
        data = rows(enable="FAIL")
        data[0]["evidence"] = {"service": {"degraded_reason": "background_restricted"}}
        self.assertTrue(bs.summarise_state(data, 1)["error"])
        self.assertTrue(bs.summarise_state(data + rows(idle="ERROR", job="ERROR"), 1)["error"])
        self.assertTrue(bs.summarise_state(rows(enable="PASS", idle="PASS", job="INCONCLUSIVE"), 1)["error"])

    def test_a_child_that_crashed_or_timed_out_is_an_error_whatever_its_rows_say(self):
        full = rows(enable="PASS", idle="PASS", job="PASS")
        for code in (None, 2, -9):
            self.assertTrue(bs.summarise_state(full, code)["error"], code)
        self.assertTrue(bs.summarise_state([], 0)["error"])

    def outcome(self, **kw):
        return {"error": False, "unexplained": False, **kw}

    def test_pass_needs_every_state_measured_none_silent_and_everything_put_back(self):
        self.assertEqual(bs.judge([self.outcome(), self.outcome()], True), "PASS")
        self.assertEqual(bs.judge([], True), "FAIL")
        self.assertEqual(bs.judge([self.outcome(), self.outcome(unexplained=True)], True), "FAIL")
        self.assertEqual(bs.judge([self.outcome(error=True)], True), "FAIL")
        self.assertEqual(bs.judge([self.outcome()], False), "FAIL")


class Arguments(unittest.TestCase):
    def args(self, **kw):
        return argparse.Namespace(**{**dict(state=None, i_am_the_owner_present=False), **kw})

    def test_a_real_device_needs_the_tablet_lock(self):
        self.assertIn("scripts/tablet", bs.check_arguments(self.args(i_am_the_owner_present=True), {}, False))
        self.assertIsNone(bs.check_arguments(self.args(i_am_the_owner_present=True), {"TABLET_LOCK_HELD": "1"}, False))

    def test_states_that_change_battery_management_need_the_owner_but_as_found_does_not(self):
        env = {"TABLET_LOCK_HELD": "1"}
        self.assertIn("background-denied", bs.check_arguments(self.args(), env, False))
        self.assertIsNone(bs.check_arguments(self.args(state=["as-found"]), env, False))
        self.assertIsNone(bs.check_arguments(self.args(i_am_the_owner_present=True), env, False))


class FakePhone(bs.Device):
    """Keeps the app op, bucket, Always on and notification permission the way adb would, a log of every change, and the way the
    app does it: every launch (set_always_on) moves the bucket to active. `fail` names setters that raise."""

    def __init__(self, appop="allow", bucket="10", fail=None, notifications=False, sdk="37"):
        super().__init__("fake")
        self.appop, self.bucket, self.always_on, self.notifications, self.log = appop, bucket, True, notifications, []
        self.fail, self.calls, self.sdk = dict(fail or {}), {}, sdk  # fail: setter name -> number of calls that still succeed
        self.sleep = lambda s: None

    def adb(self, *args, **kwargs):
        return self.sdk if "ro.build.version.sdk" in args else "x"

    def _check(self, name):
        self.calls[name] = self.calls.get(name, 0) + 1
        if name in self.fail and self.calls[name] > self.fail[name]:
            raise AdbError(f"{name} failed")

    def state(self):
        return {"bucket": self.bucket, "run_any_in_background": self.appop, "deviceidle_whitelisted": False, "foreground_service": True}

    def notifications_granted(self):
        return None if getattr(self, "unreadable", False) else self.notifications

    def set_notifications(self, granted):
        self.notifications = granted
        self.log.append(("notifications", granted))

    def set_always_on(self, value):
        self._check("always_on")
        self.always_on = value
        self.bucket = "10"  # opening the app moves it to the active bucket
        self.log.append(("always_on", value))

    def set_bucket(self, name):
        self._check("bucket")
        self.bucket = {v: str(k) for k, v in bs.BUCKETS.items()}[name]
        self.log.append(("bucket", name))

    def set_appop(self, mode):
        assert mode != "default", "writing 'default' leaves the app restricted on the Pixel Tablet"
        self._check("app_op")
        self.appop = mode
        self.log.append(("appop", mode))


class Main(unittest.TestCase):
    def run_main(self, phone, outcome, argv=(), existing=(), status=None):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "out.jsonl"
            for state in existing:
                (pathlib.Path(tmp) / f"out-{state}-always-on.jsonl").write_text("{}\n")
            with mock.patch.object(bs, "Device", lambda serial: phone), mock.patch.object(bs, "is_emulator", return_value=True), \
                    mock.patch.object(bs, "read_always_on", status or (lambda: phone.always_on)), mock.patch.object(bs, "run_always_on", outcome), \
                    mock.patch.object(bs, "install_termination_handlers"):
                try:
                    code = bs.main(["--serial", "fake", "--i-am-the-owner-present", "--output", str(out), *argv])
                except (RuntimeError, KeyboardInterrupt):
                    code = "raised"
                except SystemExit as exit_:
                    code = ("exit", exit_.code)
            rows_out = [json.loads(line) for line in out.read_text().splitlines()] if out.exists() else []
        return code, rows_out

    @staticmethod
    def survived(args, state):
        return {"exit": 0, "results": {}, "measured": True, "survived": True, "degraded_reasons": [], "unexplained": False, "error": False}

    def test_everything_is_put_back_when_a_state_blows_up(self):
        phone = FakePhone(appop="allow", bucket="20")
        calls = []

        def outcome(args, state):
            calls.append(state)
            if state == "background-denied":
                raise RuntimeError("always_on_test hung")
            return self.survived(args, state)

        code, rows_out = self.run_main(phone, outcome)
        self.assertEqual((code, calls), ("raised", ["as-found", "standby-bucket-restricted", "background-denied"]))
        self.assertEqual((phone.appop, phone.bucket, phone.always_on), ("allow", "20", True))
        self.assertTrue([r for r in rows_out if r["event"] == "restored"][0]["ok"])

    def test_ctrl_c_during_a_state_restores_too(self):
        phone = FakePhone(appop="allow", bucket="20")

        def outcome(args, state):
            if state == "background-denied":
                raise KeyboardInterrupt("SIGTERM")
            return self.survived(args, state)

        code, _ = self.run_main(phone, outcome)
        self.assertEqual((code, phone.appop, phone.bucket), ("raised", "allow", "20"))

    def test_the_bucket_is_restored_last_because_launching_the_app_would_move_it(self):
        phone = FakePhone(appop="allow", bucket="20")  # working_set: not what opening the app leaves behind
        code, rows_out = self.run_main(phone, self.survived, ["--state", "as-found"])
        self.assertEqual((code, phone.bucket), (0, "20"))
        self.assertEqual(phone.log[-1], ("bucket", "working_set"))

    def test_one_failing_restore_does_not_skip_the_others_and_fails_the_run(self):
        phone = FakePhone(appop="allow", bucket="20", fail={"app_op": 1})
        code, rows_out = self.run_main(phone, self.survived, ["--state", "as-found"])
        restored = [r for r in rows_out if r["event"] == "restored"][0]
        self.assertEqual(code, 1)
        self.assertFalse(restored["ok"])
        self.assertIn("app_op failed", restored["problems"]["app_op"])
        self.assertIsNone(restored["problems"]["standby_bucket"])  # still attempted, and put back
        self.assertEqual(phone.bucket, "20")
        self.assertEqual(rows_out[-1]["result"], "FAIL")

    def test_a_restore_that_does_not_read_back_is_not_reported_as_put_back(self):
        phone = FakePhone(appop="allow", bucket="20")
        original = phone.set_bucket
        phone.set_bucket = lambda name: original("active") if name == "working_set" else original(name)  # the device ignores the request
        code, rows_out = self.run_main(phone, self.survived, ["--state", "as-found"])
        restored = [r for r in rows_out if r["event"] == "restored"][0]
        self.assertEqual((code, restored["ok"], restored["problems"]["standby_bucket"]), (1, False, "read back a different value"))

    def test_a_silent_stop_or_an_unmeasured_state_fails_the_run_and_a_reported_one_does_not(self):
        def outcome(args, state):
            kind = {"standby-bucket-restricted": "silent", "background-denied": "reported"}.get(state)
            return {"exit": 1, "results": {}, "measured": True, "survived": kind is None, "unexplained": kind == "silent", "error": False,
                    "degraded_reasons": ["background_restricted"] if kind == "reported" else []}

        code, rows_out = self.run_main(FakePhone(), outcome)
        summary = rows_out[-1]
        self.assertEqual((code, summary["result"], summary["unexplained"]), (1, "FAIL", ["standby-bucket-restricted"]))

        def broken(args, state):
            return {"exit": 2, "results": {}, "measured": False, "survived": False, "unexplained": False, "error": True, "degraded_reasons": []}
        code, rows_out = self.run_main(FakePhone(), broken, ["--state", "as-found"])
        self.assertEqual((code, rows_out[-1]["errors"]), (1, ["as-found"]))

    def test_each_state_starts_from_the_state_the_device_was_in(self):
        phone = FakePhone(appop="allow", bucket="10")
        seen = []

        def outcome(args, state):
            seen.append((state, phone.appop, phone.bucket))
            return self.survived(args, state)

        code, _ = self.run_main(phone, outcome)
        self.assertEqual(code, 0)
        self.assertEqual(seen, [("as-found", "allow", "10"), ("standby-bucket-restricted", "allow", "45"),
                                ("background-denied", "deny", "10")])

    def test_a_repeated_state_runs_once(self):
        calls = []
        self.run_main(FakePhone(), lambda args, state: (calls.append(state), self.survived(args, state))[1], ["--state", "as-found", "--state", "as-found"])
        self.assertEqual(calls, ["as-found"])

    def test_nothing_is_changed_when_the_app_op_reads_default(self):
        phone = FakePhone(appop="default")
        code, rows_out = self.run_main(phone, self.survived)
        self.assertEqual((code[0], phone.log, rows_out), ("exit", [], []))

    def test_nothing_is_changed_when_the_state_cannot_be_read(self):
        phone = FakePhone()
        phone.state = mock.Mock(side_effect=AdbError("am get-standby-bucket timed out"))
        code, rows_out = self.run_main(phone, self.survived)
        self.assertEqual((code[0], phone.log, rows_out), ("exit", [], []))

    def test_an_old_child_output_file_is_refused_so_it_cannot_be_judged_as_this_runs(self):
        phone = FakePhone()
        code, rows_out = self.run_main(phone, self.survived, ["--state", "as-found"], existing=["as-found"])
        self.assertEqual((code[0], phone.log, rows_out), ("exit", [], []))

    def test_a_device_property_read_failing_after_the_state_reads_leaves_nothing_reserved_and_the_same_name_then_runs(self):
        class NoModel(FakePhone):
            def adb(self, *args, **kwargs):
                if "ro.product.model" in args:
                    raise AdbError("getprop timed out")
                return super().adb(*args, **kwargs)

        def attempt(phone, tmp):
            with mock.patch.object(bs, "Device", lambda serial: phone), mock.patch.object(bs, "is_emulator", return_value=True), \
                    mock.patch.object(bs, "read_always_on", lambda: phone.always_on), mock.patch.object(bs, "run_always_on", self.survived), \
                    mock.patch.object(bs, "install_termination_handlers"):
                return bs.main(["--serial", "fake", "--state", "as-found", "--output", str(pathlib.Path(tmp) / "out.jsonl")])

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit):
                attempt(NoModel(), tmp)
            self.assertEqual(os.listdir(tmp), [])
            self.assertEqual(attempt(FakePhone(), tmp), 0)  # the same output name, now that the device answers

    def test_a_refusal_after_the_state_was_read_leaves_no_reserved_files_so_the_same_name_can_be_used_again(self):
        phone = FakePhone(appop="default")  # refused by baseline_problem, after the state read
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(bs, "Device", lambda serial: phone), mock.patch.object(bs, "is_emulator", return_value=True), \
                    mock.patch.object(bs, "install_termination_handlers"):
                with self.assertRaises(SystemExit):
                    bs.main(["--serial", "fake", "--i-am-the-owner-present", "--output", str(pathlib.Path(tmp) / "out.jsonl")])
            self.assertEqual(os.listdir(tmp), [])

    def test_a_refused_second_state_gives_back_the_first_states_reserved_file(self):
        phone = FakePhone()
        with tempfile.TemporaryDirectory() as tmp:
            (pathlib.Path(tmp) / "out-standby-bucket-restricted-always-on.jsonl").write_text("{}\n")
            with mock.patch.object(bs, "Device", lambda serial: phone), mock.patch.object(bs, "is_emulator", return_value=True), \
                    mock.patch.object(bs, "install_termination_handlers"):
                with self.assertRaises(SystemExit):
                    bs.main(["--serial", "fake", "--i-am-the-owner-present", "--state", "as-found", "--state", "standby-bucket-restricted",
                             "--output", str(pathlib.Path(tmp) / "out.jsonl")])
            self.assertFalse((pathlib.Path(tmp) / "out-as-found-always-on.jsonl").exists())

    def test_a_relative_output_means_the_same_file_to_the_parent_and_to_the_child(self):
        # Greptile's finding: always_on_test runs in another directory (HERE); the path it is given must not depend on the caller's cwd
        phone = FakePhone()
        seen = {}

        def fake_child(argv, cwd, timeout):
            seen["output"], seen["cwd"] = argv[argv.index("--output") + 1], cwd
            with open(os.path.join(cwd, seen["output"]), "a") as out:
                for name in bs.SCENARIOS:
                    out.write(json.dumps({"scenario": name, "result": "PASS"}) + "\n")
            return 0, "", "", False

        with tempfile.TemporaryDirectory() as tmp:
            here = os.getcwd()
            os.chdir(tmp)
            try:
                with mock.patch.object(bs, "Device", lambda serial: phone), mock.patch.object(bs, "is_emulator", return_value=True), \
                        mock.patch.object(bs, "read_always_on", lambda: phone.always_on), mock.patch.object(bs, "run_child", fake_child), \
                        mock.patch.object(bs, "install_termination_handlers"):
                    code = bs.main(["--serial", "fake", "--state", "as-found", "--output", "out.jsonl"])
            finally:
                os.chdir(here)
            self.assertEqual(code, 0)  # the parent found the three rows the child wrote
            self.assertTrue(os.path.isabs(seen["output"]) and seen["output"].startswith(os.path.realpath(tmp)))
            self.assertEqual(seen["cwd"], bs.HERE)

    def test_names_without_jsonl_or_with_it_in_a_directory_are_derived_correctly(self):
        args = argparse.Namespace(output="/data/run.jsonl.d/out")
        self.assertEqual(bs.child_output(args, "as-found"), "/data/run.jsonl.d/out-as-found-always-on.jsonl")
        args = argparse.Namespace(output="/data/run.jsonl.d/out.jsonl")
        self.assertEqual(bs.child_output(args, "as-found"), "/data/run.jsonl.d/out-as-found-always-on.jsonl")

    def test_a_failing_always_on_check_during_restore_does_not_skip_the_other_restores(self):
        # the fix check's counterexample: read_always_on (run_suite.adb) raises CalledProcessError, not AdbError
        phone = FakePhone(appop="allow", bucket="20")
        phone.status_fails = False

        def status():
            if phone.status_fails:
                raise subprocess.CalledProcessError(1, ["adb", "shell", "am", "start"])
            return phone.always_on

        def outcome(args, state):
            if state == "background-denied":
                phone.status_fails = True  # from here the status read fails; the app op is still 'deny' and the bucket 'active'
                raise RuntimeError("always_on_test hung")
            return self.survived(args, state)

        code, rows_out = self.run_main(phone, outcome, status=status)
        restored = [r for r in rows_out if r["event"] == "restored"][0]
        self.assertEqual((code, restored["ok"]), ("raised", False))
        self.assertIn("CalledProcessError", restored["problems"]["always_on"] or "")
        self.assertEqual((restored["problems"]["app_op"], restored["problems"]["standby_bucket"]), (None, None))
        self.assertEqual((phone.appop, phone.bucket), ("allow", "20"))

    def test_the_notification_permission_the_child_granted_is_taken_back(self):
        phone = FakePhone()

        def outcome(args, state):
            phone.notifications = True  # always_on_test --grant-notifications, and its own undo did not run
            return self.survived(args, state)

        code, rows_out = self.run_main(phone, outcome, ["--state", "as-found"])
        self.assertEqual((code, phone.notifications, ("notifications", False) in phone.log), (0, False, True))

    def test_a_permission_that_becomes_unreadable_during_restore_is_not_reported_as_put_back_and_the_rest_still_runs(self):
        phone = FakePhone(appop="allow", bucket="20")  # API 37, baseline False

        def outcome(args, state):
            phone.notifications, phone.unreadable = True, True  # granted by the child, and the dump no longer lists it
            return self.survived(args, state)

        code, rows_out = self.run_main(phone, outcome, ["--state", "as-found"])
        restored = [r for r in rows_out if r["event"] == "restored"][0]
        self.assertEqual((code, restored["ok"], restored["problems"]["notifications"]), (1, False, "read back a different value"))
        self.assertEqual((restored["problems"]["app_op"], restored["problems"]["standby_bucket"], phone.bucket), (None, None, "20"))

    def test_an_unreadable_notification_permission_is_refused_on_api_33_and_up_but_not_below(self):
        phone = FakePhone(notifications=None)
        code, rows_out = self.run_main(phone, self.survived, ["--state", "as-found"])
        self.assertEqual((code[0], phone.log, rows_out), ("exit", [], []))
        old = FakePhone(notifications=None, sdk="30")  # no such permission below API 33: nothing to restore
        code, rows_out = self.run_main(old, self.survived, ["--state", "as-found"])
        restored = [r for r in rows_out if r["event"] == "restored"][0]
        self.assertEqual((code, "notifications" in restored["problems"]), (0, False))


if __name__ == "__main__":
    unittest.main()
