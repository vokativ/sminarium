"""linux_mode_test.py without a device or a VM: its parsing, its argument rules, and the three scenarios driven through a fake
device and a fake VM on a fake clock (the fake app posts the notice a set time after agentd stops, as the real one should).
adb and ssh are never started.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import argparse
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import always_on_test as aot  # noqa: E402
import linux_mode_test as lmt  # noqa: E402

PACKAGE = "com.example.app"
TARGET = "com.android.virtualization.terminal/.MainActivity"


def note(title, text, number=4):
    return {"id": number, "channel": "needs_you", "visibility": None, "title": title, "text": text}


class FakeVM:
    """agentd as the scenarios see it: stopped and started over ssh; `down_since` and `up_at` are on the device's fake clock."""

    def __init__(self, dev, active=True, jobs=0, ssh_ok=True, jobs_fail=False, stop_ok=True, stop_lies=False):
        self.dev, self.is_up, self.jobs_running, self.ssh_ok = dev, active, jobs, ssh_ok
        self.jobs_fail, self.stop_ok, self.stop_lies = jobs_fail, stop_ok, stop_lies
        self.down_since = self.up_at = None
        self.stops = self.starts = 0

    def forward(self):
        pass

    def active(self):
        return self.is_up if self.ssh_ok else None

    def jobs(self):
        return self.jobs_running if self.ssh_ok and not self.jobs_fail else None

    def stop_agentd(self):
        """stop_ok False: the command fails and nothing stops. stop_lies: it reports success and agentd keeps running."""
        self.stops += 1
        if not self.stop_ok:
            return False
        if not self.stop_lies:
            self.is_up, self.down_since = False, self.dev.t
        return True

    def start_agentd(self):
        self.starts += 1
        if not self.is_up:
            self.is_up, self.up_at = True, self.dev.t
        return True


class ScriptedVM(lmt.VM):
    """The real VM class with ssh replaced by a list of (exit code, stdout) replies, in order; records the commands."""

    def __init__(self, dev, replies):
        super().__init__(dev)
        self.replies, self.commands = list(replies), []

    def forward(self):
        pass

    def run(self, command, timeout=60):
        self.commands.append(command)
        return self.replies.pop(0) if self.replies else (0, "")


def render_dump(notes):
    """A `dumpsys notification --noredact` of the notes, in the shape always_on_test.parse_notifications reads."""
    out = "Current Notification Manager state:\n  Notification List:\n"
    for n in notes:
        out += (f"    NotificationRecord(0x1: pkg={PACKAGE} user=UserHandle{{0}} id={n['id']} tag=null importance=3 key=k: "
                f"Notification(channel={n['channel']} shortcut=null vis=PRIVATE))\n      extras={{\n"
                f"        android.title=String ({n['title']})\n")
        if n["text"] is not None:
            out += f"        android.text=String ({n['text']})\n"
        out += "      }\n"
    return out


class FakeApp(aot.Device):
    """The app: health `service` and the notification list on a fake clock.

    While the watch is on and agentd is down, the notice appears `notice_after` seconds after the stop (`never_after` after the
    switch was turned on, with the "not reachable" wording, when it was turned on while agentd was down) and goes `clear_after`
    seconds after agentd is back. `posts_when_off` makes a broken app that posts with the switch off. `dump_fails_from`: from that
    time on `dumpsys notification` fails (`dump_failure`: empty output, a timeout, or an error exit); `dump_seconds`: how long a dump takes."""

    def __init__(self, notice_after=100, never_after=35, clear_after=20, always_on=True, linux_key=True, posts_when_off=False,
                 wording=lmt.STOPPED, launch_target=TARGET, hidden_text=False, dump_fails_from=None, dump_failure="empty", dump_seconds=0):
        super().__init__("emulator-5554", PACKAGE)
        self.t, self.vm, self.calls = 0.0, None, []
        self.now, self.sleep = lambda: self.t, self.advance
        self._token, self._emulator = "ab" * 32, True
        self.watch, self.on_t = "off", None
        self.notice_after, self.never_after, self.clear_after = notice_after, never_after, clear_after
        self.always_on, self.linux_key, self.posts_when_off, self.wording = always_on, linux_key, posts_when_off, wording
        self.launch_target, self.hidden_text = launch_target, hidden_text
        self.dump_fails_from, self.dump_failure, self.dump_seconds = dump_fails_from, dump_failure, dump_seconds

    def advance(self, seconds):
        self.t += seconds

    def adb(self, *args, timeout=60):
        self.calls.append(args)
        text = args[1] if len(args) > 1 else ""
        if args[0] == "shell" and "action linuxmode" in text:
            if "--es linuxmode on" in text:
                self.watch, self.on_t = "on", self.t
            elif "--es linuxmode off" in text:
                self.watch = "off"
            return 0, ""
        if args[0] == "shell" and text.startswith("date"):
            return 0, "1700000000\n"
        if args[0] == "shell" and text.startswith("logcat"):
            status = ('{"always_on":true,"linux_mode":"reachable","linux_mode_launch_target":'
                      + ("null" if self.launch_target is None else f'"{self.launch_target}"') + "}")
            return 0, f"1700000001.000  1  1 I PhoneAgent: {status}\n"
        if args[0] == "shell" and text.startswith("dumpsys notification"):
            self.t += self.dump_seconds  # a slow dump
            if self.dump_fails_from is not None and self.t >= self.dump_fails_from:
                return {"empty": (0, ""), "timeout": (-1, ""), "error": (1, "Can't find service: notification\n")}[self.dump_failure]
            return 0, render_dump(self.notifications())
        return 0, ""

    def wake(self):
        pass

    def _down_for(self):
        """Seconds the outage the watch sees has lasted, or None when agentd is up and the notice is gone."""
        vm = self.vm
        if vm.down_since is None:
            return None
        if vm.is_up:
            return None if self.t - vm.up_at >= self.clear_after else self.t - vm.down_since
        return self.t - vm.down_since

    def _wording_and_delay(self):
        never = self.on_t is not None and self.on_t >= self.vm.down_since
        return (lmt.NEVER, self.never_after) if never else (self.wording, self.notice_after)

    def service(self):
        if not self.always_on:
            return {"always_on": False, "state": "off"}
        service = {"always_on": True, "state": "ready"}
        if not self.linux_key:
            return service
        if self.watch == "off":
            return {**service, "linux_mode": "off"}
        down = self._down_for()
        _, delay = self._wording_and_delay() if self.vm.down_since is not None else (None, 0)
        unreachable = not self.vm.is_up and down is not None and down >= delay  # back up: health says reachable at once, the notice goes `clear_after` later
        return {**service, "linux_mode": "unreachable" if unreachable else "reachable", "linux_mode_since": 1,
                "linux_mode_failures": 2 if unreachable else 0}

    def notifications(self):
        on = self.watch == "on" or self.posts_when_off
        down = self._down_for() if self.vm.down_since is not None else None
        if not on or down is None:
            return []
        wording, delay = self._wording_and_delay()
        if down < delay:
            return []
        return [note(wording[0], None if self.hidden_text else wording[1])]


def rig(**kwargs):
    vm_kwargs = {key: kwargs.pop(key) for key in ("active", "jobs", "ssh_ok", "jobs_fail", "stop_ok", "stop_lies") if key in kwargs}
    dev = FakeApp(**kwargs)
    dev.vm = FakeVM(dev, **vm_kwargs)
    return dev, dev.vm


def args(**overrides):
    values = dict(notice_seconds=lmt.NOTICE_SECONDS, never_seconds=lmt.NEVER_SECONDS, clear_seconds=lmt.CLEAR_SECONDS,
                  off_seconds=60, screen_off=False)
    values.update(overrides)
    return argparse.Namespace(**values)


class ParseTest(unittest.TestCase):
    def test_active(self):
        self.assertTrue(lmt.parse_active("active\n"))
        self.assertFalse(lmt.parse_active("inactive\n"))
        self.assertFalse(lmt.parse_active("failed\n"))

    def test_count_jobs(self):
        self.assertEqual(lmt.count_jobs(""), 0)
        self.assertEqual(lmt.count_jobs("agentd-job-0123456789abcdef.scope loaded active running agentd job\n"), 1)
        self.assertEqual(lmt.count_jobs("● agentd-job-aa.scope loaded failed failed x\nagentd-job-bb.scope loaded active running y\n"), 2)
        self.assertIsNone(lmt.count_jobs("Failed to connect to bus\n"))
        self.assertIsNone(lmt.count_jobs("agentd-job-aa.scope loaded active running x\nsomething else\n"))

    def test_notice_checks(self):
        n = note(*lmt.STOPPED)
        good = lmt.notice_checks([n], n, lmt.STOPPED)
        self.assertEqual(good, {"notice_posted": True, "notice_title": True, "notice_text": True, "one_linux_notice": True})
        wrong = lmt.notice_checks([n], None, lmt.NEVER)
        self.assertFalse(wrong["notice_posted"])
        hidden = note(lmt.STOPPED[0], None)
        self.assertIsNone(lmt.notice_checks([hidden], hidden, lmt.STOPPED)["notice_text"])
        short = note(lmt.STOPPED[0], "Tap.")
        self.assertFalse(lmt.notice_checks([short], short, lmt.STOPPED)["notice_text"])
        both = lmt.notice_checks([n, note(*lmt.NEVER, number=5)], n, lmt.STOPPED)
        self.assertFalse(both["one_linux_notice"])
        unreadable = lmt.notice_checks(None, None, lmt.STOPPED)
        self.assertFalse(unreadable["notice_posted"])
        self.assertFalse(unreadable["one_linux_notice"])
        other = {"id": 3, "channel": "needs_you", "visibility": None, "title": "Sminarium is stopped", "text": "Tap to start it."}
        self.assertEqual(lmt.linux_notices([other]), [])

    def test_timings_follow_the_apps_schedule(self):
        self.assertEqual(lmt.NOTICE_SECONDS, 300 + 30 + 10 + 30)
        self.assertEqual(lmt.NEVER_SECONDS, 30 + 10 + 30)
        self.assertEqual(lmt.CLEAR_SECONDS, 30 + 5 + 30)

    def test_wording_matches_the_app(self):
        source = (HERE.parent / "src/LinuxMode.java").read_text()
        for title, text in (lmt.STOPPED, lmt.NEVER, lmt.NOT_RUNNING):
            self.assertIn(f'"{title}"', source)
            self.assertIn(text.replace("Tap to open the Terminal app.", ""), source)
        self.assertIn(f'TERMINAL = "{lmt.TERMINAL}"', source)
        manifest = (HERE.parent / "AndroidManifest.xml").read_text()
        self.assertIn(f'<package android:name="{lmt.TERMINAL}" />', manifest)

    def test_arguments(self):
        parser = lmt.build_parser()
        ns = parser.parse_args(["outage", "--output", "x.jsonl", "--screen-off"])
        self.assertIsNone(lmt.check_arguments(ns, "emulator-5554", {}, True))
        self.assertIn("scripts/tablet", lmt.check_arguments(ns, "TABLETSERIAL01", {}, False))
        self.assertIsNone(lmt.check_arguments(ns, "TABLETSERIAL01", {"TABLET_LOCK_HELD": "1"}, False))
        off = parser.parse_args(["off", "--output", "x.jsonl", "--screen-off"])
        self.assertIn("outage", lmt.check_arguments(off, "emulator-5554", {}, True))


class InspectionTest(unittest.TestCase):
    """The VM class's own reading of ssh and systemctl: every failure to look is INCONCLUSIVE and agentd is never stopped."""

    def prepare(self, replies):
        dev = FakeApp()
        vm = ScriptedVM(dev, replies)
        return lmt.prepare(dev, vm), vm

    def assert_inconclusive(self, replies, word, calls):
        outcome, vm = self.prepare(replies)
        self.assertEqual(outcome["result"], "INCONCLUSIVE", replies)
        self.assertIn(word, outcome["note"], replies)
        self.assertEqual(len(vm.commands), calls, replies)
        self.assertFalse(any("stop" in command for command in vm.commands), replies)

    def test_a_first_call_that_fails_or_times_out(self):
        # Nothing retries: the second reply (a success) is never asked for.
        self.assert_inconclusive([(-1, ""), (0, "active\n")], "forwarder", 1)
        self.assert_inconclusive([(255, ""), (0, "active\n")], "forwarder", 1)
        self.assert_inconclusive([(1, ""), (0, "active\n")], "forwarder", 1)

    def test_a_job_list_that_cannot_be_read(self):
        self.assert_inconclusive([(0, "active\n"), (-1, "")], "job list", 2)  # ssh timeout
        self.assert_inconclusive([(0, "active\n"), (255, "")], "job list", 2)  # ssh refused
        self.assert_inconclusive([(0, "active\n"), (1, "")], "job list", 2)  # systemctl failed, nothing printed
        self.assert_inconclusive([(0, "active\n"), (1, "agentd-job-aa.scope loaded active running x\n")], "job list", 2)
        self.assert_inconclusive([(0, "active\n"), (0, "Failed to connect to bus: No such file\n")], "job list", 2)  # odd output

    def test_a_job_that_runs(self):
        self.assert_inconclusive([(0, "active\n"), (0, "agentd-job-aa.scope loaded active running x\n")], "job is running", 2)

    def test_agentd_not_active(self):
        self.assert_inconclusive([(3, "inactive\n")], "not active", 1)
        self.assert_inconclusive([(3, "failed\n")], "not active", 1)

    def test_nothing_in_the_way(self):
        outcome, vm = self.prepare([(0, "active\n"), (0, "")])
        self.assertIsNone(outcome)
        self.assertEqual(len(vm.commands), 2)

    def test_a_stop_is_confirmed_by_reading_the_unit_again(self):
        for replies, stopped in (([(0, ""), (3, "inactive\n")], True), ([(1, ""), (3, "inactive\n")], False),
                                 ([(0, ""), (0, "active\n")], False), ([(0, ""), (-1, "")], False), ([(0, ""), (255, "")], False)):
            vm = ScriptedVM(FakeApp(), replies)
            outcome = lmt.stop_checked(vm)
            self.assertEqual(outcome is None, stopped, replies)
            if outcome:
                self.assertEqual(outcome["result"], "INCONCLUSIVE")


class ScenarioTest(unittest.TestCase):
    def run_one(self, name, dev, **overrides):
        return lmt.run_scenario(dev, dev.vm, args(**overrides), name)

    def test_outage_passes(self):
        dev, vm = rig()
        row = self.run_one("outage", dev)
        self.assertEqual(row["result"], "PASS", row)
        self.assertTrue(row["checks"]["tap_target_is_terminal"])
        self.assertTrue(row["checks"]["agentd_active_at_end"])
        self.assertEqual((vm.stops, dev.watch), (1, "off"))  # the watch was off before, and is off again

    def test_outage_restores_a_watch_that_was_on(self):
        dev, vm = rig()
        dev.watch = "on"
        self.run_one("outage", dev)
        self.assertEqual(dev.watch, "on")

    def test_outage_fails_without_a_notice(self):
        dev, vm = rig(notice_after=10_000)
        row = self.run_one("outage", dev)
        self.assertEqual(row["result"], "FAIL")
        self.assertFalse(row["checks"]["notice_posted"])
        self.assertTrue(vm.is_up)  # agentd is back anyway

    def test_outage_fails_with_the_wrong_wording(self):
        dev, _ = rig(wording=lmt.NOT_RUNNING)
        row = self.run_one("outage", dev)
        self.assertEqual(row["result"], "FAIL")

    def test_outage_fails_without_a_tap_target(self):
        dev, _ = rig(launch_target=None)
        row = self.run_one("outage", dev)
        self.assertEqual(row["result"], "FAIL")
        self.assertFalse(row["checks"]["tap_target_is_terminal"])

    def test_outage_fails_when_the_notice_stays_after_recovery(self):
        dev, vm = rig(clear_after=10_000)
        row = self.run_one("outage", dev)
        self.assertEqual(row["result"], "FAIL")
        self.assertFalse(row["checks"]["notice_cleared"])

    def test_outage_with_a_hidden_text_is_judged_on_the_rest(self):
        dev, _ = rig(hidden_text=True)
        row = self.run_one("outage", dev)
        self.assertEqual(row["result"], "PASS")
        self.assertIsNone(row["checks"]["notice_text"])

    def test_outage_screen_off(self):
        dev, _ = rig()
        row = self.run_one("outage", dev, screen_off=True)
        self.assertEqual(row["result"], "PASS")
        self.assertTrue(any(c[0] == "shell" and "KEYCODE_SLEEP" in c[1] for c in dev.calls))

    def test_never_passes(self):
        dev, vm = rig()
        row = self.run_one("never", dev)
        self.assertEqual(row["result"], "PASS", row)
        self.assertTrue(row["checks"]["not_the_stopped_wording"])
        self.assertEqual(vm.stops, 1)

    def test_never_fails_with_the_stopped_wording(self):
        dev, _ = rig(never_after=10_000)  # no "not reachable" notice in time
        self.assertEqual(self.run_one("never", dev)["result"], "FAIL")

    def test_off_passes(self):
        dev, vm = rig()
        row = self.run_one("off", dev)
        self.assertEqual(row["result"], "PASS", row)
        self.assertTrue(row["checks"]["no_notice_while_agentd_is_stopped"])
        self.assertEqual(vm.stops, 1)

    def test_off_fails_when_a_notice_appears(self):
        dev, _ = rig(posts_when_off=True, notice_after=20)
        row = self.run_one("off", dev)
        self.assertEqual(row["result"], "FAIL")
        self.assertFalse(row["checks"]["no_notice_while_agentd_is_stopped"])

    def test_off_fails_with_companion_keys(self):
        dev, _ = rig()
        original = dev.service
        dev.service = lambda: {**original(), "linux_mode_since": 1} if dev.watch == "off" else original()
        row = self.run_one("off", dev)
        self.assertFalse(row["checks"]["no_companion_keys"])

    def test_inconclusive_preconditions_stop_nothing(self):
        for kwargs, word in (({"always_on": False}, "always_on"), ({"linux_key": False}, "no Linux mode watch"),
                             ({"ssh_ok": False}, "forwarder"), ({"active": False}, "not active"), ({"jobs": 2}, "job")):
            dev, vm = rig(**kwargs)
            row = self.run_one("outage", dev)
            self.assertEqual(row["result"], "INCONCLUSIVE", kwargs)
            self.assertIn(word, row["note"], kwargs)
            self.assertEqual(vm.stops, 0, kwargs)

    def test_an_unreadable_job_list_stops_nothing(self):
        for name in lmt.SCENARIOS:
            dev, vm = rig(jobs_fail=True)
            row = self.run_one(name, dev)
            self.assertEqual(row["result"], "INCONCLUSIVE", name)
            self.assertIn("job list", row["note"], name)
            self.assertEqual(vm.stops, 0, name)

    def test_a_stop_that_is_not_confirmed_is_inconclusive(self):
        for kwargs in ({"stop_ok": False}, {"stop_lies": True}):
            for name in lmt.SCENARIOS:
                dev, vm = rig(**kwargs)
                row = self.run_one(name, dev)
                self.assertEqual(row["result"], "INCONCLUSIVE", (kwargs, name))
                self.assertIn("not confirmed", row["note"], (kwargs, name))
                self.assertTrue(row["checks"]["agentd_active_at_end"], (kwargs, name))
                self.assertEqual(dev.watch, "off", (kwargs, name))

    def test_agentd_is_started_again_after_a_failure(self):
        dev, vm = rig()
        original = dev.adb

        def broken(*call, **kwargs):
            if call[0] == "shell" and call[1].startswith("dumpsys notification"):
                raise RuntimeError("adb broke")
            return original(*call, **kwargs)
        dev.adb = broken
        row = self.run_one("outage", dev)
        self.assertEqual(row["result"], "ERROR")
        self.assertTrue(vm.is_up)
        self.assertEqual(dev.watch, "off")

    def test_a_failed_dump_is_not_proof_that_the_notice_is_gone(self):
        for mode in ("empty", "timeout", "error"):
            dev, vm = rig(dump_fails_from=104, dump_failure=mode)  # the notice was seen at t=103; every later read fails
            row = self.run_one("outage", dev)
            self.assertEqual(row["result"], "FAIL", mode)
            self.assertTrue(row["checks"]["notice_posted"], mode)
            self.assertFalse(row["checks"]["notice_cleared"], mode)

    def test_off_needs_a_dump_that_was_read(self):
        for mode in ("empty", "timeout", "error"):
            dev, vm = rig(dump_fails_from=0, dump_failure=mode)
            row = self.run_one("off", dev)
            self.assertEqual(row["result"], "FAIL", mode)
            self.assertFalse(row["checks"]["no_notice_while_agentd_is_stopped"], mode)
            self.assertEqual(row["evidence"]["dumps_read"], 0, mode)
            self.assertGreater(row["evidence"]["dumps_failed"], 0, mode)

    def test_never_needs_a_dump_that_was_read(self):
        dev, vm = rig(dump_fails_from=0)
        row = self.run_one("never", dev)
        self.assertEqual(row["result"], "FAIL")
        self.assertFalse(row["checks"]["not_the_stopped_wording"])

    def test_a_read_that_ends_after_the_limit_is_not_a_pass(self):
        dev, vm = rig(dump_seconds=70)  # every dump takes 70 s; the limit for the notice to go is 65 s
        row = self.run_one("outage", dev)
        self.assertEqual(row["result"], "FAIL")
        self.assertTrue(row["checks"]["notice_posted"])
        self.assertFalse(row["checks"]["notice_cleared"])


class WaitTest(unittest.TestCase):
    """The polling helpers on a fake clock: success counts only if the read that saw it ended in time, and only a dump that was read shows absence."""

    def down(self, **kwargs):
        dev, vm = rig(notice_after=0, **kwargs)
        dev.watch = "on"
        vm.stop_agentd()
        return dev

    def test_wait_notice(self):
        dev = self.down(dump_seconds=10)
        notes, found, seconds = lmt.wait_notice(dev, lmt.STOPPED[0], 370, dev.now())
        self.assertIsNotNone(found)
        self.assertEqual(seconds, 10)
        late = self.down(dump_seconds=400)
        notes, found, seconds = lmt.wait_notice(late, lmt.STOPPED[0], 370, late.now())
        self.assertIsNone(found)
        self.assertGreater(seconds, 370)

    def test_wait_notice_with_a_dump_that_cannot_be_read(self):
        dev = self.down(dump_fails_from=0)
        notes, found, seconds = lmt.wait_notice(dev, lmt.STOPPED[0], 30, dev.now())
        self.assertIsNone(notes)
        self.assertIsNone(found)

    def test_wait_no_notice(self):
        dev, vm = rig(dump_seconds=10)
        notes, seconds = lmt.wait_no_notice(dev, 65, dev.now())
        self.assertEqual((notes, seconds), ([], 10))
        slow, vm = rig(dump_seconds=70)
        notes, seconds = lmt.wait_no_notice(slow, 65, slow.now())
        self.assertIsNone(seconds)

    def test_wait_no_notice_does_not_take_a_failed_read_for_absence(self):
        for mode in ("empty", "timeout", "error"):
            dev, vm = rig(dump_fails_from=0, dump_failure=mode)
            notes, seconds = lmt.wait_no_notice(dev, 65, dev.now())
            self.assertIsNone(notes, mode)
            self.assertIsNone(seconds, mode)

    def test_wait_state(self):
        dev, vm = rig()
        dev.watch = "on"
        service, seconds = lmt.wait_state(dev, "reachable", 65)
        self.assertEqual(seconds, 0)
        reads = dev.service

        def slow():
            dev.advance(70)
            return reads()
        dev.service = slow
        service, seconds = lmt.wait_state(dev, "reachable", 65)
        self.assertIsNone(seconds)
        self.assertEqual(service["linux_mode"], "reachable")  # the last read is still reported, as evidence

    def test_read_notifications_tells_a_failed_read_from_an_empty_list(self):
        class Scripted(FakeApp):
            reply = (0, "")

            def adb(self, *call, **kwargs):
                return self.reply
        dev = Scripted()
        for reply in ((0, ""), (-1, ""), (1, "Can't find service: notification\n"), (0, "something else\n")):
            dev.reply = reply
            self.assertIsNone(lmt.read_notifications(dev), reply)
        dev.reply = (0, render_dump([]))
        self.assertEqual(lmt.read_notifications(dev), [])
        dev.reply = (0, render_dump([note(*lmt.STOPPED)]))
        found = lmt.read_notifications(dev)
        self.assertEqual([(n["channel"], n["title"], n["text"]) for n in found], [("needs_you", lmt.STOPPED[0], lmt.STOPPED[1])])
        dev.reply = (1, render_dump([]))
        self.assertIsNone(lmt.read_notifications(dev))


if __name__ == "__main__":
    unittest.main()
