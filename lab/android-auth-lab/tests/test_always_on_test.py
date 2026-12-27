"""always_on_test.py and screen_off_test.py's mode-aware idle check, without a device: the parsing of dumpsys, logcat and
uiautomator output, the sticky back-off budget, gap detection, the soak and idle judgements, the argument rules, and a few
scenarios driven through a fake Device (a fake clock, scripted replies). adb is never started.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import argparse
import calendar
import json
import pathlib
import sys
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import always_on_test as aot  # noqa: E402
import screen_off_test  # noqa: E402

PACKAGE = "com.example.app"
TOKEN = "ab" * 32

SERVICES_UP = """ACTIVITY MANAGER SERVICES (dumpsys activity services)
  User 0 active services:
  * ServiceRecord{1a2b3c4 u0 com.example.app/.AgentService c:com.example.app}
    intent={cmp=com.example.app/.AgentService}
    packageName=com.example.app
    isForeground=true foregroundId=1 foregroundNoti=Notification(channel=sessions shortcut=null)
    foregroundServiceType=0x40000000
  * ServiceRecord{9f8e7d6 u0 com.example.app/.Other c:com.example.app}
    isForeground=false
"""
SERVICES_IDLE = SERVICES_UP.replace("isForeground=true", "isForeground=false")
POWER_LOCKED = """Power Manager State:
  mWakefulness=Asleep
Wake Locks: size=1
  PARTIAL_WAKE_LOCK              'phoneagent:session' ACQ=-1s123ms (uid=10234 pid=99 ws=WorkSource{10234})

Wake Lock history: size=2
  PARTIAL_WAKE_LOCK 'phoneagent:session' RELEASED
"""
POWER_FREE = POWER_LOCKED.replace("Wake Locks: size=1\n  PARTIAL_WAKE_LOCK              'phoneagent:session' ACQ=-1s123ms (uid=10234 pid=99 ws=WorkSource{10234})\n",
                                  "Wake Locks: size=0\n")
NOTIFICATIONS = """  Notification List:
    NotificationRecord(0x0a1b2c3d: pkg=com.example.app user=UserHandle{0} id=1 tag=null importance=2 key=0|com.example.app|1|null|10234: Notification(channel=sessions shortcut=null contentView=null vibrate=null sound=null defaults=0x0 flags=0x62 color=0x00000000 vis=PRIVATE))
      uid=10234 userId=0
      extras={
        android.title=String (Ready for tasks)
        android.text=String (Send one from the phone you carry.)
      }
    NotificationRecord(0x0f: pkg=com.example.app user=UserHandle{0} id=2 tag=null importance=3 key=0|com.example.app|2|null|10234: Notification(channel=needs_you shortcut=null vis=PUBLIC))
      extras={
        android.title=String (Unlock to start Sminarium)
      }
    NotificationRecord(0x0e: pkg=com.other user=UserHandle{0} id=7 tag=null importance=3 key=0|com.other|7|null|1: Notification(channel=chat shortcut=null vis=PRIVATE))
      extras={
        android.title=String (Hello)
      }
"""
LOGCAT = """1760000000.100  1000  1000 I PhoneAgent: alwayson status {"always_on": true, "state": "ready"}
1760000100.200  1000  1000 I PhoneAgent: {"always_on": false, "state": "off"}
1760000100.300  1000  1000 I OtherTag: {"always_on": true}
1760000100.400  1000  1000 I PhoneAgent: no json here
"""
UI_DUMP = ("<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation=\"0\">"
           "<node index=\"0\" text=\"\" bounds=\"[0,0][1080,2400]\">"
           "<node text=\"Sminarium is stopped\" bounds=\"[100,500][700,560]\" />"
           "<node text=\"Tap to start it.\" bounds=\"[100,560][700,620]\" /></node></hierarchy>UI hierarchy dumped to: /dev/tty\n")


class BackoffTest(unittest.TestCase):
    def test_delay_grows_by_four_with_no_cap(self):  # measured: 2.1, 5.1, 17.2, 64.7 s, then 257 s (API 34-36)
        self.assertEqual([aot.backoff_delay(n) for n in range(5)], [1.5, 6.0, 24.0, 96.0, 384.0])

    def test_budget_adds_the_start_slack(self):
        self.assertEqual(aot.restart_budget(0, 30), 31.5)
        self.assertEqual(aot.restart_budget(3, 30), 126.0)


class ParseTest(unittest.TestCase):
    def test_service_record(self):
        self.assertEqual(aot.parse_services(SERVICES_UP, PACKAGE), {"present": True, "foreground": True, "types": "0x40000000"})
        self.assertEqual(aot.parse_services(SERVICES_IDLE, PACKAGE)["foreground"], False)
        self.assertEqual(aot.parse_services("", PACKAGE)["present"], False)
        self.assertEqual(aot.parse_services(SERVICES_UP, "com.other")["present"], False)

    def test_the_other_service_of_the_package_is_not_ours(self):
        only_other = SERVICES_UP.split("* ServiceRecord{9f8e7d6")[1]
        self.assertEqual(aot.parse_services("* ServiceRecord{9f8e7d6" + only_other, PACKAGE)["present"], False)

    def test_wake_lock_only_in_the_active_section(self):
        self.assertTrue(aot.session_lock_held(POWER_LOCKED))
        self.assertFalse(aot.session_lock_held(POWER_FREE))  # the history still names the released lock
        self.assertEqual(aot.parse_wakefulness(POWER_LOCKED), "Asleep")
        self.assertIsNone(aot.parse_wakefulness(""))

    def test_notifications_of_the_package(self):
        notes = aot.parse_notifications(NOTIFICATIONS, PACKAGE)
        self.assertEqual([(n["id"], n["channel"], n["visibility"], n["title"]) for n in notes],
                         [(1, "sessions", "PRIVATE", "Ready for tasks"), (2, "needs_you", "PUBLIC", "Unlock to start Sminarium")])
        self.assertEqual(notes[0]["text"], "Send one from the phone you carry.")
        self.assertIsNone(notes[1]["text"])
        self.assertEqual(aot.find_notification(notes, channel="sessions")["id"], 1)
        self.assertEqual(aot.find_notification(notes, title=aot.UNLOCK_TITLE)["id"], 2)
        self.assertIsNone(aot.find_notification(notes, title=aot.STOPPED_TITLE))

    def test_notice_check_distinguishes_missing_hidden_and_wrong(self):
        note = {"title": "Ready for tasks"}
        self.assertIs(aot.check_notice(None, "Ready for tasks"), False)
        self.assertIs(aot.check_notice({"title": None}, "Ready for tasks"), None)
        self.assertIs(aot.check_notice(note, "Ready for tasks"), True)
        self.assertIs(aot.check_notice(note, "Other"), False)

    def test_small_parsers(self):
        self.assertEqual(aot.parse_pids("4242\n"), [4242])
        self.assertEqual(aot.parse_pids(""), [])
        self.assertEqual(aot.parse_battery("Current Battery Service state:\n  level: 87\n  temperature: 312\n"),
                         {"temperature_c": 31.2, "level": 87})
        self.assertEqual(aot.parse_battery(""), {"temperature_c": None, "level": None})
        dump = "    android.permission.POST_NOTIFICATIONS: granted=false, flags=[ USER_SET]\n"
        self.assertIs(aot.parse_permission_granted(dump), False)
        self.assertIs(aot.parse_permission_granted(dump.replace("false", "true")), True)
        self.assertIsNone(aot.parse_permission_granted("requested permissions:\n  android.permission.POST_NOTIFICATIONS\n"))
        self.assertEqual(aot.parse_update_time("    lastUpdateTime=2026-10-20 12:00:10\n"), "2026-10-20 12:00:10")
        self.assertIsNone(aot.parse_update_time("nothing"))

    def test_local_update_time_becomes_an_epoch_through_the_device_clock(self):
        utc_now = calendar.timegm((2026, 10, 20, 10, 0, 30))
        # The device is on UTC+2: its local clock reads 12:00:30 when the epoch is 10:00:30 UTC.
        self.assertEqual(aot.local_to_epoch("2026-10-20 12:00:10", utc_now, "2026-10-20 12:00:30"), utc_now - 20)

    def test_status_from_logcat_is_the_newest_fresh_one(self):
        self.assertEqual(aot.parse_logcat_status(LOGCAT, 1760000050)["state"], "off")
        self.assertTrue(aot.parse_logcat_status(LOGCAT, 1760000000)["always_on"] is False)  # the later line wins
        self.assertIsNone(aot.parse_logcat_status(LOGCAT, 1760000200))  # nothing newer than the request
        self.assertIsNone(aot.parse_logcat_status("", 0))
        self.assertIsNone(aot.parse_logcat_status("1760000000.1 1 1 I PhoneAgent: {\"state\": \"off\"}", 0))  # no always_on key

    def test_node_centre(self):
        self.assertEqual(aot.find_node_center(UI_DUMP, "Sminarium is stopped"), (400, 530))
        self.assertEqual(aot.find_node_center(UI_DUMP, "Tap to start"), (400, 590))  # contained text
        self.assertIsNone(aot.find_node_center(UI_DUMP, "Missing"))
        self.assertIsNone(aot.find_node_center("ERROR: could not get idle state.", "x"))

    def test_scrub_replaces_the_secret(self):
        self.assertEqual(aot.scrub(f"Bearer {TOKEN} failed", TOKEN), "Bearer <token> failed")
        self.assertEqual(aot.scrub("plain", None), "plain")


class CoverageTest(unittest.TestCase):
    """soak_coverage: the run's start and end count as boundaries, so outages at either end are gaps."""

    def verdict(self, times, end, hours, interval=300, limit=60):
        coverage = aot.soak_coverage(list(times), 0, end, interval, limit, hours)
        return coverage["gaps"] == [] and coverage["enough_samples"] and coverage["last_success_recent"], coverage

    def test_clean_run_passes(self):
        passed, coverage = self.verdict(range(0, 3600, 300), 3600, 1)
        self.assertTrue(passed)
        self.assertEqual((coverage["gaps"], coverage["successful_samples"], coverage["expected_samples"]), ([], 12, 12))

    def test_one_success_then_hours_of_failure_fails(self):
        passed, coverage = self.verdict([0], 8 * 3600, 8)
        self.assertFalse(passed)
        self.assertEqual(coverage["gaps"], [{"from": 0, "to": 28800, "seconds": 28800}])
        self.assertEqual((coverage["successful_samples"], coverage["expected_samples"]), (1, 96))
        self.assertFalse(coverage["enough_samples"])
        self.assertFalse(coverage["last_success_recent"])

    def test_leading_outage_fails(self):
        passed, coverage = self.verdict(range(2100, 3600, 300), 3600, 1)  # the first good sample comes 35 minutes in
        self.assertFalse(passed)
        self.assertEqual(coverage["gaps"], [{"from": 0, "to": 2100, "seconds": 2100}])
        self.assertTrue(coverage["last_success_recent"])

    def test_trailing_outage_fails(self):
        passed, coverage = self.verdict(range(0, 3001, 300), 3600, 1)  # nothing good in the last 10 minutes
        self.assertFalse(passed)
        self.assertEqual(coverage["gaps"], [{"from": 3000, "to": 3600, "seconds": 600}])
        self.assertFalse(coverage["last_success_recent"])

    def test_a_gap_120_seconds_beyond_the_interval_fails(self):
        times = [0, 300, 600, 900, 1320, 1620, 1920, 2220, 2520, 2820, 3120, 3420]  # 420 s between 900 and 1320
        passed, coverage = self.verdict(times, 3600, 1)
        self.assertFalse(passed)
        self.assertEqual(coverage["gaps"], [{"from": 900, "to": 1320, "seconds": 420}])
        self.assertTrue(coverage["enough_samples"] and coverage["last_success_recent"])

    def test_a_gap_within_the_tolerance_passes(self):
        times = [0, 300, 600, 900, 1250, 1550, 1850, 2150, 2450, 2750, 3050, 3350]  # 350 s <= 300 + 60
        passed, coverage = self.verdict(times, 3600, 1)
        self.assertTrue(passed)
        self.assertEqual(coverage["gaps"], [])

    def test_the_tolerance_is_exact(self):
        self.assertEqual(aot.soak_coverage([0, 360], 0, 360, 300, 60, 0.1)["gaps"], [])  # 360 = interval + limit
        self.assertEqual(aot.soak_coverage([0, 361], 0, 361, 300, 60, 0.1)["gaps"], [{"from": 0, "to": 361, "seconds": 361}])

    def test_too_few_good_samples_fail_even_without_a_gap(self):
        passed, coverage = self.verdict(range(0, 3241, 360), 3600, 1)  # every gap exactly 360 s: allowed, but only 10 of 12
        self.assertFalse(passed)
        self.assertEqual((coverage["gaps"], coverage["successful_samples"], coverage["enough_samples"]), ([], 10, False))
        self.assertTrue(coverage["last_success_recent"])
        passed, _ = self.verdict(range(0, 3600, 340), 3600, 1)  # 11 of 12 is at least 90 %
        self.assertTrue(passed)

    def test_no_good_sample_fails(self):
        passed, coverage = self.verdict([], 3600, 1)
        self.assertFalse(passed)
        self.assertEqual(coverage["gaps"], [{"from": 0, "to": 3600, "seconds": 3600}])
        self.assertFalse(coverage["last_success_recent"])
        self.assertFalse(aot.soak_coverage([], 0, 100, 300, 60, 0.01)["last_success_recent"])  # a short run still needs one

    def test_a_very_short_run_expects_at_least_one_sample(self):
        self.assertEqual(aot.soak_coverage([0], 0, 10, 300, 60, 0.001)["expected_samples"], 1)

    def test_the_default_sampling_interval_is_60_and_an_outage_beyond_it_is_a_gap(self):
        args = aot.build_parser().parse_args(["soak", "--output", "out.jsonl"])
        self.assertEqual((args.soak_sample_seconds, args.gap_limit), (60, 60))
        interval, limit = args.soak_sample_seconds, args.gap_limit
        times = [*range(0, 600, 60), *range(780, 3600, 60)]  # neighbours 540 and 780: 240 s > 60 + 60
        coverage = aot.soak_coverage(times, 0, 3600, interval, limit, 1)
        self.assertEqual(coverage["gaps"], [{"from": 540, "to": 780, "seconds": 240}])
        times = [*range(0, 600, 60), *range(720, 3600, 60)]  # neighbours 540 and 720: 180 s > 120 s
        self.assertEqual(len(aot.soak_coverage(times, 0, 3600, interval, limit, 1)["gaps"]), 1)
        times = [*range(0, 600, 60), *range(660, 3600, 60)]  # neighbours 540 and 660: exactly interval + limit, not a gap
        self.assertEqual(aot.soak_coverage(times, 0, 3600, interval, limit, 1)["gaps"], [])


class SoakTest(unittest.TestCase):
    def samples(self, states, step=300, failed=()):
        return [{"t": i * step, "ok": i not in failed, "state": None if i in failed else state, "temp_c": 30 + i}
                for i, state in enumerate(states)]

    def job(self, ok=True):
        return {"accepted": True, "finished": ok, "passed": ok}

    def test_clean_run_passes(self):
        summary = aot.summarize_soak(self.samples(["ready", "working", "ready", "ready"]), [self.job(), self.job()], 300, 60, 1200 / 3600, 1200)
        self.assertEqual((summary["gaps"], summary["not_ready"], summary["peak_temp_c"]), ([], [], 33))
        self.assertEqual((summary["jobs_accepted"], summary["jobs_finished"], summary["jobs_passed"]), (2, 2, 2))
        self.assertTrue(all(aot.judge_soak(summary).values()))

    def test_a_degraded_sample_and_a_gap_fail(self):
        summary = aot.summarize_soak(self.samples(["ready", "degraded", "ready", "ready"], failed=()), [], 300, 60, 1200 / 3600, 1200)
        self.assertEqual(summary["not_ready"], [{"t": 300, "state": "degraded"}])
        self.assertFalse(aot.judge_soak(summary)["only_ready_or_working"])
        gap = aot.summarize_soak(self.samples(["ready"] * 4, step=500), [], 300, 60, 1500 / 3600, 1500)
        self.assertEqual(len(gap["gaps"]), 3)
        self.assertFalse(aot.judge_soak(gap)["no_gap"])

    def test_good_samples_then_a_failing_tail_fail_the_soak(self):
        samples = self.samples(["ready"] * 3) + [{"t": 600 + 15 * i, "ok": False, "state": None, "temp_c": 30} for i in range(1, 200)]
        summary = aot.summarize_soak(samples, [], 300, 60, 1, 3600)
        checks = aot.judge_soak(summary)
        self.assertFalse(checks["no_gap"] or checks["enough_samples"] or checks["last_success_recent"])
        self.assertEqual(aot.result_of(checks), "FAIL")

    def test_failed_samples_are_not_gaps_by_themselves(self):
        summary = aot.summarize_soak(self.samples(["ready"] * 4, step=15, failed=(1,)), [], 15, 60, 60 / 3600, 60)
        self.assertEqual((summary["failed_samples"], summary["gaps"]), (1, []))

    def test_job_rules(self):
        bad = aot.summarize_soak(self.samples(["ready"]), [self.job(), {"accepted": False, "finished": False, "passed": False}], 300, 60, 300 / 3600, 300)
        self.assertFalse(aot.judge_soak(bad)["all_jobs_accepted"])
        failed = aot.summarize_soak(self.samples(["ready"]), [self.job(False)], 300, 60, 300 / 3600, 300)
        self.assertFalse(aot.judge_soak(failed)["all_jobs_passed"])
        self.assertFalse(aot.judge_soak(aot.summarize_soak([], [], 300, 60, 1, 3600))["samples_taken"])


class JudgeTest(unittest.TestCase):
    def good(self):
        return {"service_state": "ready", "foreground": True, "wake_lock": False, "wakefulness": "Asleep"}

    def test_idle(self):
        result, checks = aot.judge_idle([self.good(), self.good()])
        self.assertEqual(result, "PASS")
        self.assertTrue(all(checks.values()))
        self.assertEqual(aot.judge_idle([self.good(), dict(self.good(), wake_lock=True)])[0], "FAIL")
        self.assertEqual(aot.judge_idle([self.good(), dict(self.good(), service_state="degraded")])[0], "FAIL")
        self.assertEqual(aot.judge_idle([self.good(), dict(self.good(), foreground=False)])[0], "FAIL")
        self.assertEqual(aot.judge_idle([self.good()])[0], "FAIL")  # one sample is not a test
        self.assertEqual(aot.judge_idle([self.good(), dict(self.good(), wakefulness="Awake")])[0], "INCONCLUSIVE")
        self.assertEqual(aot.judge_idle([dict(self.good(), wakefulness="Awake", wake_lock=True), self.good()])[0], "FAIL")

    def test_update(self):
        service = {"since": 1_760_000_100_000}
        self.assertEqual(aot.judge_update(service, 1_760_000_090, 1_760_000_095, True),
                         {"ready_with_no_tap": True, "service_started_after_update": True, "new_process": True})
        old = aot.judge_update({"since": 1_760_000_000_000}, 1_760_000_090, 1_760_000_000, True)
        self.assertEqual((old["service_started_after_update"], old["new_process"]), (False, False))
        unknown = aot.judge_update(service, None, None, True)
        self.assertEqual((unknown["service_started_after_update"], unknown["new_process"]), (None, None))
        self.assertIsNone(aot.judge_update(None, 1, 1, False)["service_started_after_update"])
        self.assertEqual(aot.result_of(aot.judge_update(service, 1_760_000_090, None, True)), "PASS")  # unknown is not judged
        self.assertEqual(aot.result_of(aot.judge_update(service, 1_760_000_090, 1_760_000_095, False)), "FAIL")

    def test_fallback(self):
        self.assertEqual(aot.judge_fallback(False, False, False, False), "UNSUPPORTED")  # no notice
        self.assertEqual(aot.judge_fallback(True, False, False, False), "UNSUPPORTED")  # could not tap it
        self.assertEqual(aot.judge_fallback(True, True, True, True), "FAIL")  # the service was up before the tap
        self.assertEqual(aot.judge_fallback(True, False, True, False), "FAIL")
        self.assertEqual(aot.judge_fallback(True, True, False, True), "PASS")
        self.assertEqual(aot.judge_fallback(True, True, False, False), "FAIL")

    def test_result_of_needs_one_judged_check(self):
        self.assertEqual(aot.result_of({"a": True, "b": None}), "PASS")
        self.assertEqual(aot.result_of({"a": None}), "FAIL")
        self.assertEqual(aot.result_of({}), "FAIL")
        self.assertEqual(aot.result_of({"a": True, "b": False}), "FAIL")


class IsEmulatorTest(unittest.TestCase):
    def check(self, serial, props):
        return aot.is_emulator(serial, props.__getitem__)

    def test_real_emulator_properties(self):
        self.assertTrue(self.check("emulator-5554", {"ro.kernel.qemu": "1\n", "ro.hardware": "ranchu\n"}))
        self.assertTrue(self.check("emulator-5554", {"ro.kernel.qemu": "", "ro.hardware": "ranchu"}))  # newer images
        self.assertTrue(self.check("emulator-5556", {"ro.kernel.qemu": "", "ro.hardware": "goldfish"}))
        self.assertTrue(self.check("emulator-5556", {"ro.kernel.qemu": "1", "ro.hardware": "x"}))

    def test_an_emulator_serial_alone_is_not_enough(self):
        self.assertFalse(self.check("emulator-phone:5555", {"ro.kernel.qemu": "", "ro.hardware": "qcom"}))
        self.assertFalse(self.check("emulator-phone:5555", {"ro.kernel.qemu": "0", "ro.hardware": "tensor"}))

    def test_an_emulator_property_alone_is_not_enough(self):
        self.assertFalse(self.check("TABLETSERIAL01", {"ro.kernel.qemu": "1", "ro.hardware": "ranchu"}))

    def test_a_getprop_failure_fails_closed(self):
        self.assertFalse(self.check("emulator-5554", {}))

        def broken(name):
            raise RuntimeError("adb offline")
        self.assertFalse(aot.is_emulator("emulator-5554", broken))

    def test_device_getprop_raises_on_an_adb_failure_and_is_cached(self):
        dev = aot.Device("emulator-5554", PACKAGE)
        dev.adb = lambda *args, timeout=60: (-1, "")
        with self.assertRaises(RuntimeError):
            dev.getprop("ro.hardware")
        self.assertFalse(dev.is_emulator())
        answers = {"ro.kernel.qemu": "1\n", "ro.hardware": "ranchu\n"}
        dev = aot.Device("emulator-5554", PACKAGE)
        dev.adb = lambda *args, timeout=60: (0, answers[args[-1]])
        self.assertTrue(dev.is_emulator())
        dev.adb = lambda *args, timeout=60: (-1, "")
        self.assertTrue(dev.is_emulator())  # asked once

    def test_the_killer_never_uses_su_on_a_device_that_is_not_an_emulator(self):
        phone = {"ro.kernel.qemu": "", "ro.hardware": "qcom"}
        self.assertEqual(aot.choose_killer(30, self.check("emulator-phone:5555", phone)), "run-as")

    def test_reboot_locked_refuses_a_device_that_is_not_an_emulator_before_touching_the_pin(self):
        dev = FakeDevice()
        dev._emulator = False
        self.assertEqual(aot.scenario_reboot_locked(dev, argparse.Namespace())["result"], "ERROR")
        self.assertFalse(any("lock_settings" in call for call in dev.calls))


class AlwaysOnPureTest(unittest.TestCase):
    def test_the_killer_is_chosen_by_api(self):
        self.assertEqual([aot.choose_killer(sdk, True) for sdk in (30, 31, 33, 34, 35, 36, 37)],
                         ["su", "su", "su", "run-as", "run-as", "run-as", "run-as"])
        self.assertEqual(aot.choose_killer(30, False), "run-as")  # the tablet: no su
        self.assertEqual(aot.choose_killer(30, True, "run-as"), "run-as")
        self.assertEqual(aot.choose_killer(36, True, "su"), "su")

    def test_the_kill_command_never_uses_plain_shell_kill(self):
        self.assertEqual(aot.kill_command("su", PACKAGE, [7, 8]), ["shell", "su", "0", "kill", "-9", "7", "8"])
        self.assertEqual(aot.kill_command("run-as", PACKAGE, [7]), ["shell", "run-as", PACKAGE, "kill", "-9", "7"])

    def test_user_state_names_and_the_numeric_api_30_form(self):
        self.assertEqual(aot.parse_user_state("  Started users state: [0=RUNNING_UNLOCKED]\n"), "RUNNING_UNLOCKED")
        self.assertEqual(aot.parse_user_state("  Started users state: [0=RUNNING_LOCKED, 10=RUNNING_UNLOCKED]\n"), "RUNNING_LOCKED")
        self.assertEqual(aot.parse_user_state("  Started users state: {0=3}\n"), "RUNNING_UNLOCKED")
        self.assertEqual(aot.parse_user_state("  Started users state: {0=1}\n"), "RUNNING_LOCKED")
        self.assertEqual(aot.parse_user_state("  Started users state: {10=3}\n"), None)
        self.assertIsNone(aot.parse_user_state("nothing here"))

    def test_lock_command_ok_reads_the_words_too(self):
        self.assertTrue(aot.lock_command_ok(0, "Lock credential set\n"))
        self.assertFalse(aot.lock_command_ok(0, "Error: old credential mismatch\n"))
        self.assertFalse(aot.lock_command_ok(255, ""))

    EVENTS = ('{"time":1000,"event":"enabled"}\n{"time":2000,"event":"receiver","detail":"android.intent.action.LOCKED_BOOT_COMPLETED"}\n'
              'torn line {\n{"time":3500,"event":"receiver","detail":"android.intent.action.BOOT_COMPLETED"}\n'
              '{"time":4000,"event":"start","reason":"boot","boot_count":2}\n{"time":9000,"event":"foreground_refused","detail":"refused: X"}\n')

    def test_events_since_keeps_start_events_with_seconds(self):
        events = aot.parse_events(self.EVENTS)
        self.assertEqual(len(events), 5)  # the torn line is skipped
        got = aot.events_since(events, 1500)
        self.assertEqual([(e["event"], e["seconds"]) for e in got], [("receiver", 0.5), ("receiver", 2.0), ("start", 2.5), ("foreground_refused", 7.5)])
        self.assertEqual(got[2]["reason"], "boot")
        self.assertEqual([e["event"] for e in aot.refused_events(events, 5000)], ["foreground_refused"])
        self.assertEqual(aot.refused_events(events, 11000), [])
        self.assertEqual([(e["event"], e["seconds"]) for e in aot.events_since(events, 3000)][:2], [("receiver", -1.0), ("receiver", 0.5)])  # 1 s margin

    def test_replayed_boot_actions(self):
        got = aot.events_since(aot.parse_events(self.EVENTS), 0)
        self.assertEqual(aot.replayed_boot_actions(got), ["android.intent.action.LOCKED_BOOT_COMPLETED", "android.intent.action.BOOT_COMPLETED"])
        self.assertEqual(aot.replayed_boot_actions([]), [])

    def test_judge_denial(self):
        refused, note = [{"event": "foreground_refused"}], {"title": aot.STOPPED_TITLE}
        good = aot.judge_denial(refused, note, False, "degraded", True)
        self.assertEqual(aot.result_of(good), "PASS")
        self.assertEqual(aot.result_of(aot.judge_denial(refused, None, False, "degraded", True)), "FAIL")
        self.assertEqual(aot.result_of(aot.judge_denial(refused, note, True, "degraded", True)), "FAIL")
        self.assertEqual(aot.result_of(aot.judge_denial(refused, note, False, "ready", True)), "FAIL")
        self.assertEqual(aot.result_of(aot.judge_denial(refused, note, False, None, True)), "PASS")  # status unreadable: not judged
        self.assertEqual(aot.result_of(aot.judge_denial(refused, note, False, "degraded", False)), "FAIL")

    @staticmethod
    def shade(collapsed):
        """A trimmed `uiautomator dump` of the shade on API 33: the app's two notices as one group (collapsed: titles only, a
        count pill; expanded: titles, texts and no count) and an unrelated expandable notice with a chevron."""
        pill = ('<node text="" resource-id="android:id/expand_button" bounds="[547,432][688,544]"><node text="" resource-id="android:id/expand_button_pill" bounds="[579,464][656,512]">'
                '<node text="2" resource-id="android:id/expand_button_number" bounds="[579,464][608,512]" /></node></node>')
        rows = ('<node text="Sminarium is stopped" resource-id="com.android.systemui:id/notification_title" bounds="[136,528][414,566]" />'
                '<node text="Ready for tasks" resource-id="com.android.systemui:id/notification_title" bounds="[136,582][335,620]" />') if collapsed else (
                '<node text="Sminarium is stopped" resource-id="android:id/title" bounds="[136,590][406,628]" />'
                '<node text="Tap to start it." resource-id="android:id/text" bounds="[136,637][576,677]" />')
        other = ('<node text="" resource-id="com.android.systemui:id/expandableNotificationRow" bounds="[32,788][688,964]">'
                 '<node text="Serial console enabled" resource-id="android:id/title" bounds="[136,828][576,876]" />'
                 '<node text="" resource-id="android:id/expand_button" bounds="[576,788][688,964]" /></node>')
        return ('<?xml version="1.0"?><hierarchy rotation="0"><node text="" resource-id="com.android.systemui:id/notification_container_parent" bounds="[0,0][720,1600]">'
                f'<node text="" resource-id="com.android.systemui:id/notification_children_container" bounds="[32,432][688,1016]">{pill if collapsed else ""}{rows}</node>'
                f'{other}</node></hierarchy>UI hierarchy dumped to: /dev/tty\n')

    def test_a_collapsed_group_is_found_and_an_expanded_one_is_not(self):
        self.assertEqual(aot.find_group_expander(self.shade(True), aot.STOPPED_TEXT, aot.STOPPED_TITLE), (593, 488))
        self.assertIsNone(aot.find_group_expander(self.shade(False), aot.STOPPED_TEXT, aot.STOPPED_TITLE))
        self.assertIsNone(aot.find_group_expander(self.shade(True), "Not there"))
        self.assertIsNone(aot.find_group_expander("no xml", aot.STOPPED_TEXT))

    def test_tap_notification_expands_a_collapsed_group_first(self):
        dev = FakeDevice()
        dumps = iter([self.shade(True), self.shade(False)])
        dev.reply = lambda args: (0, next(dumps)) if "uiautomator" in args else (0, "")
        self.assertTrue(aot.tap_notification(dev, aot.STOPPED_TEXT, aot.STOPPED_TITLE))
        taps = [call[1] for call in dev.calls if call[0] == "shell" and call[1].startswith("input tap")]
        self.assertEqual(taps, ["input tap 593 488", "input tap 356 657"])
        dev = FakeDevice()
        dev.reply = lambda args: (0, self.shade(False)) if "uiautomator" in args else (0, "")
        self.assertTrue(aot.tap_notification(dev, aot.STOPPED_TEXT, aot.STOPPED_TITLE))
        self.assertEqual([call[1] for call in dev.calls if call[0] == "shell" and call[1].startswith("input tap")], ["input tap 356 657"])


class ArgumentTest(unittest.TestCase):
    EMULATOR_PROPS = {"ro.kernel.qemu": "1", "ro.hardware": "ranchu"}

    def problem(self, argv, serial="emulator-5554", environ=None, props=None):
        args = aot.build_parser().parse_args(argv + ["--output", "out.jsonl"])
        props = self.EMULATOR_PROPS if props is None else props
        return aot.check_arguments(args, serial, environ or {}, aot.is_emulator(serial, props.__getitem__))

    def test_every_scenario_has_a_runner_and_is_documented(self):
        self.assertEqual(set(aot.SCENARIOS), set(aot.RUNNERS))
        for name in aot.SCENARIOS:
            self.assertIn(f"  {name}", aot.__doc__)
            self.assertIn(name, aot.build_parser().format_help())

    def test_a_real_device_needs_the_tablet_lock(self):
        self.assertIn("scripts/tablet", self.problem(["enable"], serial="TABLETSERIAL01"))
        self.assertIsNone(self.problem(["enable"], serial="TABLETSERIAL01", environ={"TABLET_LOCK_HELD": "1"}))
        self.assertIsNone(self.problem(["enable"]))

    def test_reboot_rules(self):
        held = {"TABLET_LOCK_HELD": "1"}
        self.assertIn("owner", self.problem(["reboot"], serial="TABLETSERIAL01", environ=held))
        self.assertIsNone(self.problem(["reboot", "--i-am-the-owner-present"], serial="TABLETSERIAL01", environ=held))
        self.assertIsNone(self.problem(["reboot"]))
        self.assertIn("emulators", self.problem(["reboot-locked", "--i-am-the-owner-present"], serial="TABLETSERIAL01", environ=held))
        self.assertIsNone(self.problem(["reboot-locked"]))

    def test_a_physical_device_with_an_emulator_looking_serial_is_a_real_device(self):
        phone = {"ro.kernel.qemu": "", "ro.hardware": "qcom"}
        serial = "emulator-phone:5555"
        self.assertIn("scripts/tablet", self.problem(["enable"], serial=serial, props=phone))
        held = {"TABLET_LOCK_HELD": "1"}
        self.assertIsNone(self.problem(["enable"], serial=serial, environ=held, props=phone))
        self.assertIn("owner", self.problem(["reboot"], serial=serial, environ=held, props=phone))
        self.assertIn("emulators", self.problem(["reboot-locked", "--i-am-the-owner-present"], serial=serial, environ=held, props=phone))
        self.assertIn("--apk", self.problem(["update", "--apk", "a.apk"], serial=serial, environ=held, props=phone))
        self.assertIn("owner", self.problem(["soak", "--hours", "8"], serial=serial, environ=held, props=phone))
        self.assertIn("scripts/tablet", self.problem(["enable"], serial=serial, props={}))  # getprop failed: fails closed

    def test_forcestop_never_precedes_update(self):
        self.assertIn("forcestop", self.problem(["forcestop", "update"]))
        self.assertIn("forcestop", self.problem(["kill", "forcestop", "idle", "update"]))
        self.assertIsNone(self.problem(["update", "forcestop"]))
        self.assertIsNone(self.problem(["forcestop", "kill"]))
        self.assertIsNone(self.problem(["forcestop", "update", "--apk", "a.apk"]))  # the update scenario opens the app first

    def test_apk_only_for_update_on_an_emulator(self):
        self.assertIsNone(self.problem(["update", "--apk", "a.apk"]))
        self.assertIn("--apk", self.problem(["enable", "--apk", "a.apk"]))
        self.assertIn("--apk", self.problem(["update", "--apk", "a.apk"], serial="TABLETSERIAL01", environ={"TABLET_LOCK_HELD": "1"}))

    def test_long_soak_on_the_tablet_needs_the_owner_flag(self):
        held = {"TABLET_LOCK_HELD": "1"}
        self.assertIn("owner", self.problem(["soak", "--hours", "8"], serial="TABLETSERIAL01", environ=held))
        self.assertIsNone(self.problem(["soak", "--hours", "8", "--owner-approved-lock-hold"], serial="TABLETSERIAL01", environ=held))
        self.assertIsNone(self.problem(["soak", "--hours", "1"], serial="TABLETSERIAL01", environ=held))
        self.assertIsNone(self.problem(["soak", "--hours", "8"]))


class FakeDevice(aot.Device):
    """A Device with a fake clock and no adb: sleep advances the clock, adb records the call and returns reply()."""

    def __init__(self):
        super().__init__("emulator-5554", PACKAGE)
        self.t, self.calls = 0.0, []
        self.now, self.sleep = lambda: self.t, self.advance
        self._token = TOKEN
        self._emulator = True

    def advance(self, seconds):
        self.t += seconds

    def adb(self, *args, timeout=60):
        self.calls.append(args)
        return self.reply(args)

    def reply(self, args):
        return 0, ""

    def wake(self):
        pass


class FallbackFake(FakeDevice):
    """Always on ready; `state=notice_test` stops the service (if `stops`) and posts the notice (if `notice`)."""

    def __init__(self, stops=True, notice=True, dump=UI_DUMP, ready=True):
        super().__init__()
        self.stops, self.notice, self.dump, self.ready, self.stopped, self.sent = stops, notice, dump, ready, False, False

    def reply(self, args):
        if args[0] == "shell" and "state notice_test" in args[1]:
            self.sent, self.stopped = True, self.stops
        return (0, self.dump) if "uiautomator" in args else (0, "")

    def service(self):
        return {"state": "ready" if self.ready else "off", "always_on": True, "since": 1}

    def services(self):
        return {"present": True, "foreground": not self.stopped, "types": None}

    def notifications(self):
        shown = [{"id": 3, "channel": "needs_you", "visibility": "PUBLIC", "title": aot.STOPPED_TITLE, "text": aot.STOPPED_TEXT}]
        return shown if self.notice and self.sent else []


class KillFake(FakeDevice):
    """The service answers ready (since 1000, then 2000, ...), is unreachable for restart_after[i] seconds after kill i."""

    def __init__(self, restart_after, sdk=34):
        super().__init__()
        self.restart_after, self.kills, self._sdk = restart_after, [], sdk

    def epoch(self):
        return 10_000  # the service has run for hours

    def pids(self):
        return [4242]

    def reply(self, args):
        if "kill" in args:
            self.kills.append(self.t)
        return 0, ""

    def service(self):
        if self.kills and self.t - self.kills[-1] < self.restart_after[len(self.kills) - 1]:
            return None
        return {"state": "ready", "always_on": True, "since": 1000 * (1 + len(self.kills)), "start_reason": "sticky",
                "last_outage": {"cause": "killed_by_phone"}}


class DenialFake(KillFake):
    """Kill 1 is followed by a sticky restart whose startForeground is refused: no health answer until the app is opened
    (`state=status`), the refusal in the event log (if `logged`), the stopped notice posted (if `posted`). Kill 2 is fine."""

    def __init__(self, sdk=35):
        super().__init__([0.0, 0.0], sdk=sdk)
        self.opened, self.logged, self.posted = False, True, True

    def reply(self, args):
        if args[0] == "shell" and "state status" in args[1]:
            self.opened = True
        if args[0] == "shell" and "logcat" in args[1]:
            return 0, '10001.500  1  1 I PhoneAgent: alwayson status {"always_on": true, "state": "degraded"}\n'
        if "cat" in args and self.logged:
            return 0, '{"time":10000500,"event":"foreground_refused","detail":"refused: ForegroundServiceStartNotAllowedException"}\n'
        return super().reply(args)

    def service(self):
        killed = len(self.kills)
        ready = lambda since: {"state": "ready", "always_on": True, "since": since, "start_reason": "sticky"}
        if killed == 0:
            return ready(1000)
        if killed == 1:
            return ready(5000) if self.opened else None
        return ready(9000)

    def notifications(self):
        return [{"id": 3, "channel": "needs_you", "visibility": "PUBLIC", "title": aot.STOPPED_TITLE, "text": aot.STOPPED_TEXT}] if self.posted else []


class ScenarioTest(unittest.TestCase):
    def kill_args(self, **changes):
        return argparse.Namespace(**{"kills": 2, "rapid": False, "start_slack": 30, "killer": "auto", **changes})

    def test_kill_passes_within_the_budget_and_kills_only_the_package(self):
        dev = KillFake([1.5, 1.5])
        outcome = aot.scenario_kill(dev, self.kill_args())
        self.assertEqual(aot.result_of(outcome["checks"]), "PASS")
        self.assertEqual([row["budget_seconds"] for row in outcome["evidence"]["kills"]], [31.5, 31.5])
        kills = [call for call in dev.calls if "kill" in call]
        self.assertEqual(kills, [("shell", "run-as", PACKAGE, "kill", "-9", "4242")] * 2)

    def test_rapid_kills_get_the_growing_budget(self):
        dev = KillFake([1.5, 6.0])
        outcome = aot.scenario_kill(dev, self.kill_args(rapid=True))
        self.assertEqual([row["budget_seconds"] for row in outcome["evidence"]["kills"]], [31.5, 36.0])
        self.assertEqual(aot.result_of(outcome["checks"]), "PASS")

    def test_kill_fails_when_the_service_is_late(self):
        dev = KillFake([100.0])
        outcome = aot.scenario_kill(dev, self.kill_args(kills=1))
        self.assertEqual(aot.result_of(outcome["checks"]), "FAIL")
        self.assertFalse(outcome["evidence"]["kills"][0]["ready"])

    def test_kill_needs_always_on(self):
        dev = KillFake([1.5])
        dev.service = lambda: {"state": "off", "always_on": False, "since": 1}
        self.assertEqual(aot.scenario_kill(dev, self.kill_args())["result"], "INCONCLUSIVE")

    def test_kill_on_api_33_uses_su(self):
        dev = KillFake([1.5], sdk=33)
        outcome = aot.scenario_kill(dev, self.kill_args(kills=1))
        self.assertEqual(aot.result_of(outcome["checks"]), "PASS")
        self.assertEqual([call for call in dev.calls if "kill" in call], [("shell", "su", "0", "kill", "-9", "4242")])
        self.assertEqual(outcome["evidence"]["kills"][0]["killer"], "su")

    def denied(self, sdk=35, **changes):
        dev = DenialFake(sdk=sdk)
        return dev, aot.scenario_kill(dev, self.kill_args(kills=1, **changes))

    def test_a_refused_sticky_restart_on_api_35_is_recorded_and_the_kill_run_again(self):
        dev, outcome = self.denied()
        rows = outcome["evidence"]["kills"]
        self.assertEqual(aot.result_of(outcome["checks"]), "PASS")
        self.assertEqual(len(rows), 2)
        self.assertEqual(outcome["evidence"]["sticky_denials"], 1)
        self.assertFalse(rows[0]["ready"])
        self.assertEqual(rows[0]["denied"]["status_state_when_opened"], "degraded")
        self.assertEqual(aot.result_of(rows[0]["denied"]["checks"]), "PASS")
        self.assertTrue(rows[1]["within_budget"])
        self.assertEqual(len([call for call in dev.calls if "kill" in call]), 2)

    def test_a_refused_restart_is_not_tolerated_outside_api_34_to_36(self):
        for sdk in (33, 37):
            dev, outcome = self.denied(sdk=sdk)
            self.assertEqual(aot.result_of(outcome["checks"]), "FAIL", sdk)
            self.assertEqual(outcome["evidence"]["sticky_denials"], 0)

    def test_a_refusal_without_the_event_is_a_late_restart(self):
        dev = DenialFake(sdk=35)
        dev.logged = False
        outcome = aot.scenario_kill(dev, self.kill_args(kills=1))
        self.assertEqual(aot.result_of(outcome["checks"]), "FAIL")
        self.assertEqual(outcome["evidence"]["sticky_denials"], 0)

    def test_a_denial_with_no_stopped_notice_fails(self):
        dev = DenialFake(sdk=35)
        dev.posted = False
        outcome = aot.scenario_kill(dev, self.kill_args(kills=1))
        self.assertEqual(aot.result_of(outcome["checks"]), "FAIL")
        self.assertFalse(outcome["checks"]["sticky_denial_handled"])

    def unlock_fake(self, unlocks_after):
        dev = FakeDevice()
        state = {"enters": 0}

        def reply(args):
            if args[0] == "shell" and args[1] == "input keyevent 66":
                state["enters"] += 1
            if args[0] == "shell" and args[1] == "dumpsys user":
                return 0, "  Started users state: {0=%d}\n" % (3 if state["enters"] >= unlocks_after else 1)
            return 0, ""
        dev.reply = reply
        return dev

    def test_unlock_runs_the_probe_sequence_and_waits_for_the_user_state(self):
        dev = self.unlock_fake(1)
        self.assertTrue(aot.unlock_with_pin(dev))
        shell = [call[1] for call in dev.calls if call[0] == "shell" and not call[1].startswith("dumpsys")]
        self.assertEqual(shell, ["input keyevent 224", "input keyevent 82", f"input text {aot.PIN}", "input keyevent 66"])
        self.assertAlmostEqual(dev.t, 3.0)  # 1 + 1.5 + 0.5 + 0 of waiting, the first state read answers at once

    def test_unlock_tries_twice_then_gives_up(self):
        dev = self.unlock_fake(2)
        self.assertTrue(aot.unlock_with_pin(dev))
        dev = self.unlock_fake(99)
        self.assertFalse(aot.unlock_with_pin(dev))
        self.assertEqual(len([call for call in dev.calls if call[1:] == ("input keyevent 66",)]), 2)

    def test_the_pin_is_cleared_with_retries_and_even_when_the_boot_part_breaks(self):
        dev = FakeDevice()
        replies = iter([(255, "Error: not ready"), (0, "Lock credential cleared")])
        dev.reply = lambda args: next(replies) if args[:3] == ("shell", "cmd", "lock_settings") else (0, "")
        self.assertTrue(aot.clear_pin(dev))
        self.assertIn(("wait-for-device",), dev.calls)
        dev = FakeDevice()
        dev.service = lambda: {"state": "ready", "always_on": True, "since": 1}
        with mock.patch.object(aot, "locked_boot", side_effect=RuntimeError("adb died")):
            with self.assertRaises(RuntimeError):
                aot.scenario_reboot_locked(dev, argparse.Namespace())
        cmds = [call[2:] for call in dev.calls if call[:2] == ("shell", "cmd")]
        self.assertEqual(cmds, [("lock_settings", "set-pin", aot.PIN), ("lock_settings", "clear", "--old", aot.PIN)])

    def test_a_refused_pin_is_inconclusive_and_nothing_is_cleared(self):
        dev = FakeDevice()
        dev.service = lambda: {"state": "ready", "always_on": True, "since": 1}
        dev.reply = lambda args: (0, "Error: already has a lock") if "lock_settings" in args else (0, "")
        self.assertEqual(aot.scenario_reboot_locked(dev, argparse.Namespace())["result"], "INCONCLUSIVE")
        self.assertFalse(any("clear" in call for call in dev.calls))

    def test_idle_passes_and_fails_on_a_held_lock(self):
        dev = FakeDevice()
        dev.service = lambda: {"state": "ready", "always_on": True}
        dev.services = lambda: {"present": True, "foreground": True, "types": None}
        dev.power = lambda: POWER_FREE
        args = argparse.Namespace(idle_minutes=2, sample_seconds=30)
        self.assertEqual(aot.scenario_idle(dev, args)["result"], "PASS")
        dev.power = lambda: POWER_LOCKED
        self.assertEqual(aot.scenario_idle(dev, args)["result"], "FAIL")

    def test_limits_prints_the_limits(self):
        dev = FakeDevice()
        dev.service = lambda: {"state": "ready", "limits": {"notifications_enabled": False}}
        with mock.patch("builtins.print") as printed:
            outcome = aot.scenario_limits(dev, None)
        self.assertEqual(outcome["result"], "OBSERVED")
        printed.assert_called_once_with('{"notifications_enabled": false}', flush=True)
        dev.service = lambda: None
        self.assertEqual(aot.scenario_limits(dev, None)["result"], "FAIL")

    def fallback(self, **options):
        dev = FallbackFake(**options)
        outcome = aot.scenario_fallback_notice(dev, argparse.Namespace(ready_timeout=60, grant_notifications=False))
        shell = [call[1] for call in dev.calls if call[0] == "shell"]
        return outcome, shell

    def test_fallback_passes_only_after_the_service_was_down_and_the_tap_brings_it_back(self):
        outcome, shell = self.fallback()
        self.assertEqual(outcome["result"], "PASS")
        self.assertIs(outcome["evidence"]["service_up_before_tap"], False)
        self.assertTrue(outcome["evidence"]["tapped"])
        marks = [next(i for i, command in enumerate(shell) if needle in command)
                 for needle in ("state notice_test", "expand-notifications", "input tap 400 590", "statusbar collapse")]
        self.assertEqual(marks, sorted(marks))  # stop, open the shade, tap "Tap to start it.", close the shade

    def test_fallback_fails_and_does_not_tap_if_the_service_is_still_up(self):
        outcome, shell = self.fallback(stops=False)
        self.assertEqual(outcome["result"], "FAIL")
        self.assertIs(outcome["evidence"]["service_up_before_tap"], True)
        self.assertFalse(any("input tap" in command for command in shell))

    def test_fallback_is_unsupported_if_the_notice_is_not_posted(self):
        outcome, shell = self.fallback(notice=False)
        self.assertEqual(outcome["result"], "UNSUPPORTED")
        self.assertIn("not found", outcome["note"])
        self.assertFalse(any("input tap" in command for command in shell))

    def test_fallback_is_unsupported_if_the_shell_cannot_find_the_notice_on_screen(self):
        outcome, shell = self.fallback(dump="ERROR: could not get idle state.")
        self.assertEqual(outcome["result"], "UNSUPPORTED")
        self.assertIn("could not find or tap", outcome["note"])
        self.assertIs(outcome["evidence"]["service_up_before_tap"], False)
        self.assertTrue(any("statusbar collapse" in command for command in shell))

    def test_fallback_needs_a_ready_service_first(self):
        outcome, shell = self.fallback(ready=False)
        self.assertEqual(outcome["result"], "INCONCLUSIVE")
        self.assertFalse(any("notice_test" in command for command in shell))

    def test_job_is_unsupported_without_jobs(self):
        self.assertEqual(aot.scenario_job(FakeDevice(), argparse.Namespace(no_jobs=True))["result"], "UNSUPPORTED")

    def test_revoke_is_unsupported_below_api_33(self):
        dev = FakeDevice()
        dev._sdk = 31
        self.assertEqual(aot.scenario_revoke_notifications(dev, argparse.Namespace())["result"], "UNSUPPORTED")

    def test_an_error_row_never_holds_the_token(self):
        dev = FakeDevice()

        def broken(dev, args):
            raise RuntimeError(f"Authorization: Bearer {TOKEN} was refused")
        with mock.patch.dict(aot.RUNNERS, {"limits": broken}):
            row = aot.run_scenario(dev, argparse.Namespace(), "limits")
        self.assertEqual(row["result"], "ERROR")
        self.assertNotIn(TOKEN, json.dumps(row))
        self.assertIn("<token>", row["error"])

    def test_the_client_never_shows_the_token(self):
        dev = FakeDevice()
        self.assertNotIn(TOKEN, repr(dev.client()))


class FakeJobClient:
    """submit() answers an id; job() plays the scripted replies (a dict is a status, an exception is raised, the last one repeats)."""

    def __init__(self, script, cancel_error=None):
        self.script, self.cancel_error, self.cancelled = list(script), cancel_error, []

    def submit(self, kind, command, timeout=None):
        return "0123456789abcdef"

    def job(self, job_id):
        reply = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(reply, BaseException):
            raise reply
        return reply

    def cancel(self, job_id):
        self.cancelled.append(job_id)
        if self.cancel_error:
            raise self.cancel_error


class JobDevice(FakeDevice):
    def power(self):
        return ""

    def service(self):
        return {"state": "ready", "always_on": True, "since": 1}

    def services(self):
        return {"present": True, "foreground": True, "types": None}


RUNNING, DONE = {"state": "running"}, {"state": "exited", "exit": 0}


class FreshHealthTest(unittest.TestCase):
    """The per-observation fields the battery runner explains failures from: each is asked for at its own observation."""

    class Restricted(JobDevice):
        def service(self):
            return {"state": "degraded", "degraded_reason": "background_restricted", "always_on": True, "since": 1}

    class Silent(JobDevice):
        def service(self):
            return None

    def test_fresh_health_keeps_only_what_explains_a_failure(self):
        self.assertEqual(aot.fresh_health(self.Restricted()), {"state": "degraded", "degraded_reason": "background_restricted"})
        self.assertEqual(aot.fresh_health(JobDevice()), {"state": "ready", "degraded_reason": None})
        self.assertIsNone(aot.fresh_health(self.Silent()))  # no answer is no evidence

    def test_every_idle_sample_carries_its_own_reason(self):
        sample = aot.idle_sample(self.Restricted())
        self.assertEqual((sample["service_state"], sample["degraded_reason"]), ("degraded", "background_restricted"))
        self.assertIsNone(aot.idle_sample(self.Silent())["degraded_reason"])

    def test_a_job_records_the_health_asked_for_after_it_not_the_last_one_polled(self):
        class GoesSilent(JobDevice):
            """Answers while the job runs and while waiting for ready, then stops answering."""

            polls = 0

            def service(self):
                self.polls += 1
                return {"state": "ready", "always_on": True, "since": 1} if self.polls <= 2 else None

        seen = aot.run_job(GoesSilent(), FakeJobClient([RUNNING, DONE]), 5, 60)
        self.assertIsNone(seen["service_after"])  # wait_ready returned the cached ready answer, the fresh one did not exist

    def test_enable_records_fresh_health_next_to_the_last_answer(self):
        dev = self.Restricted()
        dev.notifications = lambda: []
        dev.launch = lambda *a, **k: ""
        dev.sdk = lambda: 30
        evidence = aot.scenario_enable(dev, argparse.Namespace(grant_notifications=False, ready_timeout=1))["evidence"]
        self.assertEqual(evidence["service_fresh"], {"state": "degraded", "degraded_reason": "background_restricted"})


class JobCancelTest(unittest.TestCase):
    def test_a_finished_job_is_not_cancelled(self):
        client = FakeJobClient([RUNNING, DONE])
        seen = aot.run_job(JobDevice(), client, 5, 60)
        self.assertTrue(seen["passed"])
        self.assertEqual(client.cancelled, [])

    def test_a_job_past_the_limit_is_cancelled(self):
        client = FakeJobClient([RUNNING])
        seen = aot.run_job(JobDevice(), client, 5, 10)
        self.assertIn("not finished", seen["error"])
        self.assertEqual(client.cancelled, ["0123456789abcdef"])

    def test_a_status_read_that_raises_cancels_the_job(self):
        client = FakeJobClient([RUNNING, aot.ApiError(None, "connection reset")])
        with self.assertRaises(aot.ApiError):
            aot.run_job(JobDevice(), client, 5, 60)
        self.assertEqual(client.cancelled, ["0123456789abcdef"])

    def test_ctrl_c_cancels_the_job(self):
        client = FakeJobClient([RUNNING, KeyboardInterrupt()])
        with self.assertRaises(KeyboardInterrupt):
            aot.run_job(JobDevice(), client, 5, 60)
        self.assertEqual(client.cancelled, ["0123456789abcdef"])

    def test_a_failing_cancel_is_noted_and_does_not_raise(self):
        client = FakeJobClient([RUNNING], cancel_error=aot.ApiError(500, "boom"))
        seen = aot.run_job(JobDevice(), client, 5, 10)
        self.assertIn("cancel of job", seen["cancel_error"])
        client = FakeJobClient([RUNNING, KeyboardInterrupt()], cancel_error=OSError("gone"))
        with self.assertRaises(KeyboardInterrupt):  # the interrupt, not the cancel's error, comes out
            aot.run_job(JobDevice(), client, 5, 60)


class SoakJobTest(unittest.TestCase):
    def pending(self, dev, seconds=300):
        return {"id": "0123456789abcdef", "deadline": dev.now() + seconds}

    def test_a_transient_read_failure_inside_one_poll_is_retried(self):
        dev, jobs = FakeDevice(), []
        client = FakeJobClient([aot.ApiError(None, "x"), TimeoutError(), DONE])
        self.assertIsNone(aot.poll_soak_job(dev, client, self.pending(dev), jobs))
        self.assertEqual([(j["finished"], j["passed"]) for j in jobs], [(True, True)])

    def test_a_job_stays_pending_through_a_failed_poll_and_then_completes(self):
        dev, jobs = FakeDevice(), []
        client = FakeJobClient([OSError()] * aot.READ_TRIES + [RUNNING, DONE])
        pending = self.pending(dev)
        pending = aot.poll_soak_job(dev, client, pending, jobs)
        self.assertIsNotNone(pending)
        self.assertEqual((jobs, client.cancelled), ([], []))
        pending = aot.poll_soak_job(dev, client, pending, jobs)
        self.assertIsNotNone(pending)
        self.assertEqual(pending["failed_polls"], 0)  # the streak ended with the successful read
        self.assertIsNone(aot.poll_soak_job(dev, client, pending, jobs))
        self.assertEqual([(j["accepted"], j["finished"], j["passed"]) for j in jobs], [(True, True, True)])
        self.assertEqual(client.cancelled, [])

    def test_a_persistent_read_failure_fails_the_job_after_the_bound_and_cancels_it(self):
        dev, jobs = FakeDevice(), []
        client = FakeJobClient([OSError("down")])
        pending = self.pending(dev)
        for _ in range(aot.READ_FAILED_POLLS - 1):
            pending = aot.poll_soak_job(dev, client, pending, jobs)
            self.assertIsNotNone(pending)
        self.assertIsNone(aot.poll_soak_job(dev, client, pending, jobs))
        self.assertEqual(len(jobs), 1)
        self.assertEqual((jobs[0]["accepted"], jobs[0]["finished"], jobs[0]["passed"]), (True, False, False))
        self.assertIn("unreadable", jobs[0]["error"])
        self.assertEqual(client.cancelled, ["0123456789abcdef"])

    def test_an_unreadable_job_at_its_deadline_fails_at_once(self):
        dev, jobs = FakeDevice(), []
        client = FakeJobClient([OSError("down")], cancel_error=aot.ApiError(None, "down"))
        self.assertIsNone(aot.poll_soak_job(dev, client, self.pending(dev, 0), jobs))
        self.assertFalse(jobs[0]["finished"])
        self.assertIn("cancel of job", jobs[0]["cancel_error"])

    def test_a_running_job_at_its_deadline_is_cancelled_and_recorded_unfinished(self):
        dev, jobs = FakeDevice(), []
        client = FakeJobClient([RUNNING])
        self.assertIsNone(aot.poll_soak_job(dev, client, self.pending(dev, 0), jobs))
        self.assertEqual((jobs[0]["finished"], client.cancelled), (False, ["0123456789abcdef"]))


class ScreenOffModeTest(unittest.TestCase):
    def test_idle_check_when_always_on_is_off(self):
        check = screen_off_test.idle_check
        self.assertEqual(check(False, {"foreground_service": False, "wake_lock": False}), ("dropped_when_idle", True))
        self.assertEqual(check(False, {"foreground_service": True, "wake_lock": False}), ("dropped_when_idle", False))
        self.assertEqual(check(False, {"foreground_service": False, "wake_lock": True}), ("dropped_when_idle", False))

    def test_idle_check_when_always_on_is_on(self):
        check = screen_off_test.idle_check
        self.assertEqual(check(True, {"foreground_service": True, "wake_lock": False}), ("still_ready_when_idle", True))
        self.assertEqual(check(True, {"foreground_service": False, "wake_lock": False}), ("still_ready_when_idle", False))
        self.assertEqual(check(True, {"foreground_service": True, "wake_lock": True}), ("still_ready_when_idle", False))

    def run_read(self, logcat):
        def shell(command):
            return "1760000000\n" if command.startswith("date") else logcat
        with mock.patch.object(screen_off_test, "wake"), mock.patch.object(screen_off_test, "adb", return_value=""), \
                mock.patch.object(screen_off_test, "shell", side_effect=shell), mock.patch("time.sleep"):
            return screen_off_test.read_always_on()

    def test_the_mode_comes_from_the_logged_status(self):
        self.assertIs(self.run_read('1760000001.500  1  1 I PhoneAgent: {"always_on": true, "state": "ready"}\n'), True)
        self.assertIs(self.run_read('1760000001.500  1  1 I PhoneAgent: {"always_on": false, "state": "off"}\n'), False)

    def test_a_status_older_than_the_request_is_not_used(self):
        with self.assertRaises(SystemExit):
            self.run_read('1759999000.500  1  1 I PhoneAgent: {"always_on": true}\n')
        with self.assertRaises(SystemExit):
            self.run_read("")


if __name__ == "__main__":
    unittest.main()
