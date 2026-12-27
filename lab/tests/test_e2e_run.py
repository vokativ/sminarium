"""lab/e2e/run.py without the tablet or an emulator: the lock check against real flocks, the serial and AVD guards, the host-id logic, the
pairing code's path (stdin only), the screenshot guard, the pairing retry, the revocation by id (verified, and refused when the id is not
known), unique attempts, and the supervisor's survival of SIGTERM.
Run: python3 -m unittest lab/tests/test_e2e_run.py"""
import hashlib
import html
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

E2E = Path(__file__).resolve().parents[1] / "e2e"
sys.path.insert(0, str(E2E))
import run as E  # noqa: E402

CODE = "482 913"  # ShortCode.display
ADDRESS = "10.0.0.5:40000"
EMU = "sdk_gphone16k_x86_64"
OWNER = ("1111111111111111", "Pixel 7")


def node(text, clickable=False, center=(0, 0), desc=""):
    return {"text": text, "desc": desc, "clickable": clickable, "bounds": (0, 0, 0, 0), "center": center}


def activity(name):
    return f"topResumedActivity=ActivityRecord{{x u0 {E.PACKAGE}/.{name} t1}}"


class PureTest(unittest.TestCase):
    def test_the_resumed_activity_of_the_app(self):
        self.assertEqual(E.resumed_component(activity("PairActivity"), E.PACKAGE), ".PairActivity")
        self.assertIsNone(E.resumed_component("topResumedActivity=ActivityRecord{x u0 com.android.launcher/.Home t1}", E.PACKAGE))
        self.assertIsNone(E.resumed_component("", E.PACKAGE))

    def test_a_pairing_screen_or_any_offer_text_is_secret(self):
        self.assertTrue(E.secret_screen(".PairActivity", []))
        self.assertTrue(E.secret_screen(".ScanActivity", []))
        self.assertTrue(E.secret_screen(".HostActivity", [node(CODE)]))
        self.assertTrue(E.secret_screen(".HostActivity", [node("pba://pair/1?h=10.0.0.5")]))
        self.assertFalse(E.secret_screen(".HostActivity", [node("Phones"), node("Pair a phone", True)]))

    def test_a_typed_code_without_its_space_is_withheld_from_a_failure_message(self):
        # critical fix check of #162 at e3603a8: the runner types the code as 6 digits; a tap that fails lists the screen's texts
        typed = CODE.replace(" ", "")
        self.assertTrue(E.secret_screen(".HostActivity", [node(typed)]))
        dev = mock.Mock(serial="emulator-5620")
        dev.dump.return_value = [node(typed), node("Phones")]
        with self.assertRaises(E.StepFailed) as raised:
            E.tap(dev, "Try again")
        self.assertNotIn(typed, str(raised.exception))
        self.assertIn("Phones", str(raised.exception))

    def test_a_box_value_in_any_format_is_withheld_from_a_failure_message(self):
        # critical fix check of #162 at b908de0: a pasted code with a hyphen is not caught by a pattern; a box's value is never listed
        dev = mock.Mock(serial="emulator-5620")
        dev.dump.return_value = [{**node("482-913"), "editable": True}, node("Phones")]
        with self.assertRaises(E.StepFailed) as raised:
            E.tap(dev, "Try again")
        self.assertNotIn("482-913", str(raised.exception))
        self.assertIn("Phones", str(raised.exception))
        self.assertTrue(E.P.parse_dump('<hierarchy><node class="android.widget.EditText" text="x" bounds="[0,0][1,1]" /></hierarchy>')[0]["editable"])

    def test_the_store_file_is_read_in_pairing_order(self):
        text = json.dumps({"version": 1, "last_port": 8771, "phones": [
            {"id": OWNER[0], "name": OWNER[1], "pin": "x" * 43, "paired_at": 1}, {"id": "2222222222222222", "name": EMU, "pin": "y" * 43, "paired_at": 2}]})
        self.assertEqual(E.parse_store(text), [OWNER, ("2222222222222222", EMU)])

    def test_an_id_that_is_not_16_hex_characters_never_gets_further(self):
        for bad in ("; reboot", "$(reboot)", "ABCDEF0123456789", "0123456789abcde", "0123456789abcdef0", None, 7):
            with self.assertRaises(E.StepFailed, msg=bad):
                E.check_id(bad)
            with self.assertRaises(E.StepFailed, msg=bad):
                E.parse_store(json.dumps({"phones": [{"id": bad, "name": EMU}]}))
        for text in ("", "not json", "{}", '{"phones": [{"name": "x"}]}'):
            with self.assertRaises(E.StepFailed, msg=text):
                E.parse_store(text)

    def test_attempts_sort_by_name_in_the_order_they_started(self):
        made = [E.attempt_id() for _ in range(200)]
        self.assertEqual(sorted(made), made)
        for attempt in made:
            E.pba_avd.check_name("pba-e2e-" + attempt.lower())

    def test_attempts_of_one_process_never_share_a_microsecond_so_the_random_part_never_decides_an_order(self):
        """The clock gives the same microsecond again (a coarse clock, a fast machine) or steps back: the ids must still be in the order they started."""
        real = time

        class Clock:  # `time` as run.py uses it, the reading in the test's hands
            def __init__(self, readings):
                self.readings = iter(readings)
            def time_ns(self):
                return next(self.readings)
            def time(self):
                return self.time_ns() / 1e9
            gmtime, strftime = staticmethod(real.gmtime), staticmethod(real.strftime)

        start = 1_700_000_000_123_456_789  # ns
        readings = [start] * 30 + [start + 1_000] * 30 + [start - 5_000_000_000] * 30  # one microsecond 30 times, the next 30 times, then 5 s back
        with mock.patch.object(E, "_attempt_last_us", 0, create=True), mock.patch.object(E, "time", Clock(readings)):
            made = [E.attempt_id() for _ in readings]
        self.assertEqual(sorted(made), made)
        stamps = [name.split("Z-")[0] for name in made]
        self.assertEqual(len(set(stamps)), len(stamps), "two ids share a microsecond")
        for attempt in made:
            E.pba_avd.check_name("pba-e2e-" + attempt.lower())

    def test_the_runs_pairing_is_the_one_emulator_the_host_gained(self):
        before = [OWNER[0], "2222222222222222"]
        self.assertIsNone(E.new_pairing(before, [OWNER, ("2222222222222222", EMU)]))
        self.assertEqual(E.new_pairing(before, [OWNER, ("2222222222222222", EMU), ("3333333333333333", EMU)]), "3333333333333333")
        self.assertIsNone(E.new_pairing(before, [OWNER]))  # a phone unpaired meanwhile is not the run's business

    def test_any_other_gain_is_not_the_runs_to_touch(self):
        for gained in ([("3333333333333333", "Pixel 10 Pro Fold")], [("3333333333333333", EMU), ("4444444444444444", EMU)]):
            with self.assertRaises(E.StepFailed, msg=gained):
                E.new_pairing([OWNER[0]], [OWNER, *gained])


class SerialGuardTest(unittest.TestCase):
    def test_the_tablet_is_used_only_with_the_lock(self):
        self.assertEqual(E.check_serial(E.TABLET_SERIAL, E.TABLET_SERIAL, True), "tablet")
        with self.assertRaises(E.Refused):
            E.check_serial(E.TABLET_SERIAL, E.TABLET_SERIAL, False)

    def test_the_phone_must_be_an_emulator_and_nothing_else(self):
        self.assertEqual(E.check_serial("emulator-5620", E.TABLET_SERIAL, False), "phone")
        for serial in ("R52X1234ABC", "192.168.1.5:5555", "emulator-", "Pixel_10_Pro_Fold"):
            with self.assertRaises(E.Refused, msg=serial):
                E.check_serial(serial, E.TABLET_SERIAL, True)

    def test_the_phone_is_the_emulator_of_this_runs_avd(self):
        with mock.patch.dict(os.environ, {"ANDROID_SERIAL": "emulator-5620"}):
            with mock.patch.object(E.pba_avd, "avd_name", return_value="pba-e2e-a"):
                E.bind_phone("emulator-5620", "pba-e2e-a")
                with self.assertRaises(E.Refused):  # another emulator answers on this serial
                    E.bind_phone("emulator-5620", "pba-e2e-b")
            with self.assertRaises(E.Refused):  # the serial the supervisor exported is another one
                E.bind_phone("emulator-5622", "pba-e2e-a")


class LockTest(unittest.TestCase):
    """The lock check against real flocks: a wrapper shell takes the lock on fd 9 and starts the checker without that descriptor, as
    scripts/tablet does."""

    CHECK = f"import sys; sys.path.insert(0, {str(E2E)!r}); import run as E; sys.exit(0 if E.lock_held_by_caller(sys.argv[1]) else 1)"

    def check(self, lock, wrapper, held_env="1"):
        env = {**os.environ, "TABLET_LOCK_HELD": held_env}
        script = wrapper.format(lock=lock) + ' "$@" 9>&-; exit $?'
        return subprocess.run(["bash", "-c", script, "bash", sys.executable, "-c", self.CHECK, lock], env=env, stdin=subprocess.DEVNULL).returncode

    def other_holder(self, lock):
        """Another process holds the flock. It says so itself, after it has the lock: no probing (a probe that takes the lock for a
        moment makes the holder's own `flock -n` fail) and no sleeping loop, so the load of the machine cannot change the outcome."""
        Path(lock).touch()
        other = subprocess.Popen(["flock", "-n", lock, "sh", "-c", "echo held; exec cat"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 text=True, start_new_session=True)  # holds until this test closes its stdin: no timer can release it early
        self.addCleanup(lambda: (other.stdin.close(), os.killpg(other.pid, signal.SIGKILL), other.wait(), other.stdout.close()))
        self.assertEqual(other.stdout.readline().strip(), "held", "the other holder did not take the lock")  # EOF = flock -n failed

    def test_a_parent_that_holds_the_flock_on_fd_9_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, "lock")
            self.assertEqual(self.check(lock, 'exec 9>"{lock}"; flock -n 9 || exit 99;'), 0)

    def test_the_environment_flag_is_needed_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, "lock")
            self.assertEqual(self.check(lock, 'exec 9>"{lock}"; flock -n 9 || exit 99;', held_env=""), 1)

    def test_a_parent_with_the_file_open_but_no_flock_does_not_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, "lock")
            self.assertEqual(self.check(lock, 'exec 9>"{lock}";'), 1)

    def test_an_unlocked_fd_9_does_not_borrow_someone_elses_flock(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, "lock")
            self.other_holder(lock)
            self.assertEqual(self.check(lock, 'exec 9>"{lock}";'), 1)  # the parent has the file on fd 9; the flock is the other process's
            self.assertEqual(self.check(lock, "true;"), 1)

    def test_a_holder_record_alone_does_not_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, "lock")
            Path(lock + ".holder").write_text(f"pid={os.getpid()}\n")
            with mock.patch.dict(os.environ, {"TABLET_LOCK_HELD": "1"}):
                self.assertFalse(E.lock_held_by_caller(lock))  # no lock file at all
                Path(lock).write_text("")
                self.assertFalse(E.lock_held_by_caller(lock))  # a lock file nobody holds

    def test_the_kernel_lists_the_flock_only_on_the_description_that_took_it(self):
        self.assertTrue(E.holds_flock("pos:\t0\nflags:\t02100001\nlock:\t1: FLOCK  ADVISORY  WRITE 2084744 00:37:5005509 0 EOF\n"))
        self.assertFalse(E.holds_flock("pos:\t0\nflags:\t02100000\nino:\t5005509\n"))
        self.assertFalse(E.holds_flock("lock:\t1: FLOCK  ADVISORY  READ 2084744 00:37:5005509 0 EOF\n"))

    def test_the_parent_chain_is_walked_through_proc(self):
        with tempfile.TemporaryDirectory() as tmp:
            for pid, ppid in ((30, 20), (20, 10), (10, 1)):
                Path(tmp, str(pid)).mkdir()
                Path(tmp, str(pid), "stat").write_text(f"{pid} (x y) S {ppid} 0 0\n")
            self.assertEqual(E.pid_chain(30, tmp), [30, 20, 10])


class PairingCodeTest(unittest.TestCase):
    def stub_adb(self, tmp, exit_code=0):
        bin_dir = Path(tmp, "bin")
        bin_dir.mkdir()
        adb = bin_dir / "adb"
        adb.write_text(textwrap.dedent(f"""\
            #!/bin/bash
            printf '%s\\n' "$@" > "{tmp}/argv"
            cat > "{tmp}/stdin"
            cat "{tmp}/stdin"
            exit {exit_code}
            """))
        adb.chmod(adb.stat().st_mode | stat.S_IXUSR)
        return {"PATH": f"{bin_dir}:{os.environ['PATH']}"}

    def test_the_code_goes_over_stdin_and_never_into_a_command_line(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, self.stub_adb(tmp)):
            E.GuardedDevice("emulator-5620", "phone").type_secret(CODE)
            self.assertNotIn(CODE, Path(tmp, "argv").read_text())
            self.assertEqual(Path(tmp, "stdin").read_text(), CODE + "\n")

    def test_a_failed_typing_does_not_echo_the_code(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, self.stub_adb(tmp, exit_code=1)):
            with self.assertRaises(E.StepFailed) as raised:
                E.GuardedDevice("emulator-5620", "phone").type_secret(CODE)
            self.assertNotIn(CODE, str(raised.exception))

    def test_a_tablet_call_without_the_lock_never_reaches_adb(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, self.stub_adb(tmp)):
            with mock.patch.object(E, "lock_held_by_caller", return_value=False):
                with self.assertRaises(E.Refused):
                    E.GuardedDevice(E.TABLET_SERIAL, "tablet").screencap(Path(tmp, "shot.png"))
            self.assertFalse(Path(tmp, "argv").exists())


class FakeTablet:
    """The host app as far as the runner looks at it: the dashboard (a long list can push "Pair a phone" below the fold), the pairing screen
    with its code, the store file read through run-as, and the lab `phonelink unpair <id>` command, which shows AuthLabActivity. A pairing
    the fake phone submits is added to the store, as the host does."""
    serial, role = E.TABLET_SERIAL, "tablet"

    def __init__(self, phones, unpair_works=True):
        self.phones, self.unpair_works, self.screen, self.taps, self.commands = list(phones), unpair_works, "dashboard", [], []
        self.generation = 0  # Get a new code makes the next code
        self.below_fold = 0  # swipes needed before "Pair a phone" is on screen
        self.store_text = None  # replaces the store file's text when set
        self.reads = []  # the screen in front at each store read

    def code(self):
        return CODE if not self.generation else "531 70" + "56789"[self.generation % 5]

    def shell(self, command, timeout=60):
        self.commands.append(command)
        if command.startswith("logcat"):
            return ""  # the runner reads the phone's log, not the tablet's
        if "KEYCODE_BACK" in command:
            self.screen = "dashboard"
        elif "--es phonelink unpair" in command:
            self.screen = "lab"
            if self.unpair_works:
                pid = command.rsplit("phonelink_id ", 1)[1]
                self.phones = [p for p in self.phones if p[0] != pid]
        elif command.startswith("input swipe"):
            self.below_fold = max(0, self.below_fold - 1)
        return activity({"dashboard": "HostActivity", "pair": "PairActivity", "lab": "AuthLabActivity"}[self.screen]) if "dumpsys" in command else ""

    def swipe(self, up):
        self.shell("input swipe 800 1920 800 768 250")

    def dump(self):
        if self.screen == "pair":
            return [node("Pair a phone"), node("Or type this code on your phone:"), node(self.code()),
                    node(f"If your phone cannot find this device, tap \u201cType the address\u201d in Sminarium and enter {ADDRESS}."),
                    node("Get a new code", True, (900, 900))]
        rows = [node("Phones"), *[node(name) for _, name in self.phones]]
        return rows if self.below_fold else rows + [node("Pair a phone", True, (1200, 1200))]

    def tap_at(self, x, y):
        self.taps.append((x, y))
        if self.screen == "pair":
            self.generation += (x, y) == (900, 900)
        elif (x, y) == (1200, 1200):
            self.screen = "pair"

    def adb(self, *args, timeout=60):
        if args[:1] == ("shell",) and f"cat {E.STORE}" in args[1]:
            self.reads.append(self.screen)
            text = self.store_text if self.store_text is not None else json.dumps(
                {"version": 1, "last_port": 8771, "phones": [{"id": pid, "name": name, "pin": "p" * 43, "paired_at": 1} for pid, name in self.phones]})
            return 0, text
        return 0, "device\n"

    def unpairs(self):
        return [c.rsplit("phonelink_id ", 1)[1] for c in self.commands if "--es phonelink unpair" in c]


class FakePhone:
    """The phone app as far as the runner looks at it: main screen, camera question, the six boxes' field, and the address field behind "Type the
    address". As ScanActivity: the sixth digit sends the code (no button); a code the host refuses leaves the scanner open with the code still in its
    boxes, the keyboard down and Try again shown, so a Back leaves the scanner; one it accepts adds the phone to the host's store."""
    serial, role = "emulator-5620", "phone"

    def __init__(self, host, accept=(True,), pid="9999999999999999"):
        self.host, self.pid, self.screen, self.box, self.accept, self.typed = host, pid, "main", "", list(accept), []
        self.shows_connected = True
        self.address, self.address_open, self.focus, self.keyboard = "", False, None, False
        self.main_reply = True  # False: the main port takes the TLS handshake and then gives no whole reply

    def xml(self):
        views = {"main": [("android.widget.Button", "Scan the code or type the 6-digit code", (500, 500))],
                 "prompt": [("android.widget.Button", "Not now", (500, 600))],
                 "scanner": [("android.widget.EditText", self.box or "hint", (500, 700)),
                             *([("android.widget.EditText", self.address or "hint", (500, 775))] if self.address_open else [("android.widget.Button", "Type the address", (500, 750))])],
                 "connected": [("android.widget.TextView", "Connected" if self.shows_connected else "Pairing…", (500, 400))]}[self.screen]
        nodes = "".join(f'<node class="{c}" text="{html.escape(t)}" content-desc="{"6-digit code, 0 of 6 entered" if (x, y) == (500, 700) and self.screen == "scanner" else ""}" clickable="true" bounds="[{x},{y}][{x + 2},{y + 2}]"/>' for c, t, (x, y) in views)
        return f"<hierarchy>{nodes}</hierarchy>"

    def adb(self, *args, timeout=60):
        return 0, self.xml()

    def shell(self, command, timeout=60):
        if command.startswith("logcat"):  # PhoneLink.Debug's lines (PbaDebug): the pairing's own request, then the first main-port read
            if self.screen != "connected":
                return ""
            main = "link GET /v1/health -> 200 41ms in=0B out=120B" if self.main_reply else \
                "link GET /v1/health -> no answer 3002ms in=0B out=0B error=AnswerLostException: Read timed out"
            return f"I PbaDebug: link POST /gw/v1/pair/code/finish -> 200 35ms in=140B out=90B\nI PbaDebug: {main}\n"
        if "BACK" in command and self.keyboard:
            self.keyboard = False
        elif "BACK" in command and self.screen == "scanner":
            self.screen, self.box, self.address, self.address_open = "main", "", "", False
        return ""

    def dump(self):
        return E.P.parse_dump(self.xml())

    def tap_at(self, x, y):
        if (x, y) == (501, 501) and self.screen == "main":
            self.screen = "prompt"
        elif (x, y) == (501, 601) and self.screen == "prompt":
            self.screen = "scanner"
        elif (x, y) == (501, 701) and self.screen == "scanner":
            self.focus = "code"
        elif (x, y) == (501, 751) and self.screen == "scanner":
            self.address_open = True
        elif (x, y) == (501, 776) and self.screen == "scanner" and self.address_open:
            self.focus = "address"

    def type_secret(self, text):
        self.typed.append(text)
        self.keyboard = True
        if self.focus == "address":
            self.address += text
            return
        self.box += text
        if len(self.box) == 6:  # the sixth digit sends the code, and the keyboard goes down
            self.keyboard = False
            if self.accept.pop(0):
                self.screen, self.box, self.address, self.address_open = "connected", "", "", False
                self.host.phones.append((self.pid, EMU))


class DeviceTestCase(unittest.TestCase):
    """A run folder and no sleeping; the fakes stand in for the devices, the runner's own code reads and changes the host's store."""

    def setUp(self):
        for target, name in ((E.time, "sleep"), (E, "bind_phone")):
            patcher = mock.patch.object(target, name)
            patcher.start()
            self.addCleanup(patcher.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_ = E.Run(Path(tmp.name, "run"))

    def use(self, tablet, before=None, **state):
        self.run_.tablet = tablet
        self.run_.state = {"avd": "pba-e2e-a", "phones_before": [pid for pid, _ in tablet.phones] if before is None else before, **state}
        self.run_.save()

    def saved(self):
        return json.loads(self.run_.state_path.read_text())


class PairTest(DeviceTestCase):
    def pair(self, phone, tablet):
        self.use(tablet)
        self.run_.phone = phone
        with mock.patch.object(self.run_, "shot"):
            E.pair(self.run_, "pba-e2e-a")

    def test_a_paired_phone_is_recorded_by_the_id_the_host_stored(self):
        tablet = FakeTablet([OWNER])
        phone = FakePhone(tablet)
        self.pair(phone, tablet)
        self.assertEqual(phone.typed, [ADDRESS, "482913"])  # where the tablet is, then the short code (its space left out): its sixth digit sends it
        self.assertEqual((self.saved()["submitted"], self.saved()["pairing_id"]), (True, phone.pid))
        self.assertEqual(tablet.screen, "dashboard")  # the pairing screen is left: its offer is closed

    def test_the_id_is_recorded_as_soon_as_the_host_stores_it_before_connected(self):
        tablet = FakeTablet([OWNER])
        phone = FakePhone(tablet)
        phone.shows_connected = False
        with self.assertRaises(E.StepFailed):
            self.pair(phone, tablet)
        self.assertEqual(self.saved()["pairing_id"], phone.pid)  # a kill now still leaves recover the id

    def test_a_refused_code_gets_a_new_code_and_the_scanner_is_opened_again(self):
        tablet = FakeTablet([OWNER])
        phone = FakePhone(tablet, accept=(False, True))
        self.pair(phone, tablet)
        self.assertEqual(phone.typed, [ADDRESS, "482913", ADDRESS, "531706"])  # the second is a new code from the host, typed into empty boxes

    def test_two_codes_the_host_did_not_store_fail_the_step(self):
        tablet = FakeTablet([OWNER])
        with self.assertRaises(E.StepFailed):
            self.pair(FakePhone(tablet, accept=(False, False)), tablet)
        phone = FakePhone(tablet, accept=(True, True))
        phone.host = FakeTablet([])  # the phone says Connected, but this host's store does not change
        with self.assertRaises(E.StepFailed):
            self.pair(phone, tablet)
        self.assertNotIn("pairing_id", self.saved())

    def test_connected_without_a_whole_main_port_reply_fails_and_keeps_the_id_for_the_cleanup(self):
        # critical round of #162 and its fix check: the pairing port worked; the main port took the handshake and gave no whole reply. The
        # phone shows Connected all the same, and the pairing route's own 200 is no proof.
        tablet = FakeTablet([OWNER])
        phone = FakePhone(tablet)
        phone.main_reply = False
        original = E.main_port_answered
        with mock.patch.object(E, "main_port_answered", lambda ph, seconds=60: original(ph, seconds=1)):
            with self.assertRaises(E.StepFailed) as raised:
                self.pair(phone, tablet)
        self.assertIn("main port", str(raised.exception))
        self.assertEqual(self.saved()["pairing_id"], phone.pid)  # recorded first, so the cleanup still revokes it

    def test_the_phone_logs_its_requests_or_the_run_stops_before_any_code(self):
        class Prop:  # a phone whose shell remembers setprop, or refuses it
            serial = "emulator-5620"

            def __init__(self, takes):
                self.takes, self.value = takes, ""

            def shell(self, command, timeout=60):
                if command.startswith("setprop ") and self.takes:
                    self.value = command.split()[-1]
                return self.value + "\n" if command.startswith("getprop ") else ""
        E.enable_request_log(Prop(True))  # read back as 1: on
        with self.assertRaises(E.StepFailed):
            E.enable_request_log(Prop(False))
        self.assertIn("enable_request_log(ph)", Path(E.__file__).read_text().split("def phone_up(")[1].split("def ")[0])  # before the role and any code
        self.assertTrue(E.MAIN_PORT_ANSWER.search("link GET /gw/v1/info -> 200 9ms in=0B out=300B"))
        self.assertFalse(E.MAIN_PORT_ANSWER.search("link POST /gw/v1/pair/code/finish -> 200 9ms in=0B out=300B"))
        self.assertFalse(E.MAIN_PORT_ANSWER.search("link GET /v1/health -> no answer 3000ms in=0B out=0B"))

    def test_pair_a_phone_below_the_fold_is_scrolled_to(self):
        tablet = FakeTablet([OWNER])
        tablet.below_fold = 2
        self.pair(FakePhone(tablet), tablet)
        self.assertEqual(sum(c.startswith("input swipe") for c in tablet.commands), 2)

    def test_the_scanner_left_open_with_a_code_in_its_box_is_left_by_back_first(self):
        phone = FakePhone(FakeTablet([]))
        phone.screen, phone.box = "scanner", "old code"
        self.assertEqual(E.open_paste_box(phone), (501, 701))
        self.assertEqual(phone.box, "")


class RevokeTest(DeviceTestCase):
    RUN = ("5555555555555555", EMU)
    OLDER_EMULATOR = ("2222222222222222", EMU)  # another session's emulator, paired before this run, with the same name

    def test_only_the_recorded_id_is_unpaired_and_the_store_is_read_again(self):
        tablet = FakeTablet([OWNER, self.OLDER_EMULATOR])
        self.use(tablet, submitted=True, pairing_id=self.RUN[0])
        tablet.phones.append(self.RUN)
        E.revoke_run_pairing(self.run_, same_hold=False)
        self.assertEqual(tablet.phones, [OWNER, self.OLDER_EMULATOR])
        self.assertEqual(tablet.unpairs(), [self.RUN[0]])
        self.assertTrue(self.saved()["cleaned"])
        self.assertEqual(tablet.screen, "dashboard")  # AuthLabActivity, which the unpair command opened, is left

    def test_the_unpair_command_starts_a_new_cleared_task(self):
        """Without NEW_TASK|CLEAR_TASK the intent can be delivered to an AuthLabActivity already in the app's task, and nothing is unpaired (24 November 2026)."""
        tablet = FakeTablet([OWNER, self.RUN])
        E.host_unpair(tablet, self.RUN[0])
        told = [c for c in tablet.commands if "--es phonelink unpair" in c]
        self.assertEqual(len(told), 1)
        self.assertTrue(told[0].startswith(f"am start -W -f 0x10008000 -n {E.PACKAGE}/.AuthLabActivity "), told[0])
        self.assertEqual(tablet.phones, [OWNER])
        message = E.unrecorded_pairing([OWNER[0]], [E.Phone(*self.RUN, 1)])
        self.assertIn("am start -W -f 0x10008000 -n", message)  # the command to finish by hand is the same one

    def test_an_unpair_the_host_did_not_do_fails_and_the_dashboard_is_still_brought_back(self):
        tablet = FakeTablet([OWNER], unpair_works=False)
        self.use(tablet, submitted=True, pairing_id=self.RUN[0])
        tablet.phones.append(self.RUN)
        with self.assertRaises(E.StepFailed):
            E.revoke_run_pairing(self.run_, same_hold=True)
        self.assertNotIn("cleaned", self.saved())
        self.assertEqual(tablet.screen, "dashboard")

    def test_a_forged_id_never_reaches_a_tablet_command(self):
        tablet = FakeTablet([OWNER])
        self.use(tablet, submitted=True)
        tablet.store_text = json.dumps({"phones": [{"id": OWNER[0], "name": OWNER[1]}, {"id": "0; reboot", "name": EMU}]})
        with self.assertRaises(E.StepFailed):
            E.revoke_run_pairing(self.run_, same_hold=True)
        self.use(FakeTablet([OWNER, self.RUN]), submitted=True, pairing_id="$(reboot)")  # a state file edited by hand
        with self.assertRaises(E.StepFailed):
            E.revoke_run_pairing(self.run_, same_hold=False)
        self.assertFalse([c for c in tablet.commands + self.run_.tablet.commands if "reboot" in c])

    def test_a_run_that_submitted_no_code_unpairs_nothing(self):
        tablet = FakeTablet([OWNER])
        self.use(tablet)
        tablet.phones.append(self.RUN)  # paired by someone else after this run died
        E.revoke_run_pairing(self.run_, same_hold=False)
        self.assertEqual(tablet.unpairs(), [])
        self.assertTrue(self.saved()["cleaned"])

    def test_recover_lists_emulator_pairings_without_an_id_and_the_command_but_unpairs_nothing(self):
        tablet = FakeTablet([OWNER, self.OLDER_EMULATOR])
        self.use(tablet, submitted=True, submitted_at_tablet=1700000000)
        tablet.phones += [self.RUN, ("6666666666666666", "Pixel 10 Pro Fold")]  # the run's, or another session's: it cannot tell
        with self.assertRaises(E.StepFailed) as raised:
            E.revoke_run_pairing(self.run_, same_hold=False)
        self.assertEqual(tablet.unpairs(), [])
        told = str(raised.exception)
        self.assertIn(f"--es phonelink unpair --es phonelink_id {self.RUN[0]}", told)  # the one command to finish by hand
        self.assertNotIn("6666666666666666", told)  # not an emulator
        self.assertNotIn(self.OLDER_EMULATOR[0], told)  # there before the run
        self.assertIn("paired 1970-01-01 00:00:00 UTC", told)  # the host's pairing time (the fake store says 1 ms)
        self.assertIn("tablet's clock read 2023-11-14 22:13:20 UTC just before", told)
        self.assertNotIn("cleaned", self.saved())

    def test_recover_without_an_id_and_no_emulator_gained_is_done(self):
        tablet = FakeTablet([OWNER])
        self.use(tablet, submitted=True)
        E.revoke_run_pairing(self.run_, same_hold=False)
        self.assertEqual(tablet.unpairs(), [])
        self.assertTrue(self.saved()["cleaned"])

    def test_in_the_same_lock_hold_the_one_emulator_gained_is_the_runs(self):
        tablet = FakeTablet([OWNER, self.OLDER_EMULATOR])
        self.use(tablet, submitted=True)
        tablet.phones.append(self.RUN)
        E.revoke_run_pairing(self.run_, same_hold=True)
        self.assertEqual(tablet.unpairs(), [self.RUN[0]])

    def test_a_recorded_id_the_host_no_longer_holds_is_done(self):
        tablet = FakeTablet([OWNER])
        self.use(tablet, submitted=True, pairing_id=self.RUN[0])
        E.revoke_run_pairing(self.run_, same_hold=False)
        self.assertEqual(tablet.unpairs(), [])
        self.assertTrue(self.saved()["cleaned"])

    def test_a_run_cleaned_up_already_is_not_cleaned_again(self):
        tablet = FakeTablet([OWNER])
        self.use(tablet, submitted=True, pairing_id=self.RUN[0], cleaned=True)
        tablet.phones.append(self.RUN)
        E.revoke_run_pairing(self.run_, same_hold=False)
        self.assertEqual(tablet.unpairs(), [])

    def test_the_pairing_screen_is_left_before_the_store_is_read(self):
        tablet = FakeTablet([OWNER])
        tablet.screen = "pair"
        self.use(tablet, submitted=True, pairing_id=self.RUN[0])
        E.revoke_run_pairing(self.run_, same_hold=True)
        self.assertEqual(tablet.reads, ["dashboard"])

    def test_a_state_checkpoint_is_replaced_whole_or_not_at_all(self):
        self.use(FakeTablet([OWNER]), submitted=True)
        before = self.run_.state_path.read_text()
        self.run_.state["pairing_id"] = self.RUN[0]
        with mock.patch.object(E.os, "replace", side_effect=OSError("killed")), self.assertRaises(OSError):
            self.run_.save()
        self.assertEqual(self.run_.state_path.read_text(), before)
        self.run_.save()
        self.assertEqual(self.saved()["pairing_id"], self.RUN[0])

    def test_recover_picks_the_one_run_not_cleaned_up_and_refuses_to_pick_among_several(self):
        runs = Path(self.run_.folder.parent, "runs")
        for name, state in (("20261121T100000000000Z-aaaaaa", {"cleaned": True}), ("20261121T100000000001Z-000000", {"submitted": True})):
            (runs / name).mkdir(parents=True)
            (runs / name / "state.json").write_text(json.dumps(state))
        self.assertEqual(E.run_to_recover(runs).name, "20261121T100000000001Z-000000")
        (runs / "20261121T100000000002Z-ffffff").mkdir()
        (runs / "20261121T100000000002Z-ffffff" / "state.json").write_text("{}")
        with self.assertRaises(SystemExit):
            E.run_to_recover(runs)
        for path in runs.glob("*/state.json"):
            path.write_text('{"cleaned": true}')
        self.assertIsNone(E.run_to_recover(runs))
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as other, mock.patch.dict(os.environ, {"ANDROID_AVD_HOME": other}):
            Path(home, "pba-e2e-left.ini").write_text("path=x\n")  # the tablet part was done, the AVD delete was not
            path = runs / "20261121T100000000000Z-aaaaaa" / "state.json"
            path.write_text(json.dumps({"cleaned": True, "avd": "pba-e2e-left", "avd_home": home}))
            self.assertEqual(E.run_to_recover(runs), path.parent)  # found in the home the run used, not this shell's

    def test_cleaned_is_written_only_once_the_dashboard_is_back(self):
        tablet = FakeTablet([OWNER])
        self.use(tablet, submitted=True, pairing_id=self.RUN[0])
        tablet.phones.append(self.RUN)
        real_shell = tablet.shell
        tablet.shell = lambda command, timeout=60: "" if "KEYCODE_BACK" in command and tablet.screen == "lab" else real_shell(command, timeout)
        with self.assertRaises(E.StepFailed):  # AuthLabActivity does not go away
            E.revoke_run_pairing(self.run_, same_hold=True)
        self.assertEqual(tablet.phones, [OWNER])
        self.assertNotIn("cleaned", self.saved())


class ScreenshotTest(DeviceTestCase):
    def test_nothing_is_captured_while_a_pairing_screen_shows(self):
        tablet = FakeTablet([OWNER])
        tablet.screen = "pair"
        tablet.screencap = mock.Mock()
        self.run_.shot(tablet, "x.png")
        tablet.screencap.assert_not_called()
        tablet.screen = "dashboard"
        self.run_.shot(tablet, "y.png")
        tablet.screencap.assert_called_once_with(self.run_.folder / "y.png")

    def test_a_failed_tap_never_quotes_a_pairing_code(self):
        tablet = FakeTablet([OWNER])
        tablet.screen = "pair"
        with self.assertRaises(E.StepFailed) as raised:
            E.tap(tablet, "Something else")
        self.assertNotIn(CODE, str(raised.exception))
        self.assertIn("Get a new code", str(raised.exception))

    def test_the_run_folder_and_its_screenshots_are_private(self):
        self.assertEqual(stat.S_IMODE(self.run_.folder.stat().st_mode), 0o700)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, PairingCodeTest().stub_adb(tmp)):
            path = self.run_.folder / "z.png"
            E.GuardedDevice("emulator-5620", "phone").screencap(path)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


class AvdTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name, "avd")
        self.home.mkdir()
        env = mock.patch.dict(os.environ, {"ANDROID_AVD_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        self.run_ = E.Run(Path(tmp.name, "run"))

    def make(self, name):
        (self.home / f"{name}.avd").mkdir()
        (self.home / f"{name}.avd" / "config.ini").write_text("x")
        (self.home / f"{name}.ini").write_text(f"path={self.home / (name + '.avd')}\n")

    def test_a_name_that_is_not_a_pba_avd_is_refused_before_any_emulator_is_asked(self):
        with mock.patch.object(E.subprocess, "run") as called:
            for name in ("Pixel_10_Pro_Fold", "pba-", "pba-x/../y", ""):
                with self.assertRaises(E.pba_avd.Refused, msg=name):
                    E.remove_avd(self.run_, name)
            called.assert_not_called()

    def test_an_avd_a_live_pba_avd_run_holds_is_not_stopped(self):
        self.make("pba-e2e-1")
        lock = E.pba_avd.acquire_lock("pba-e2e-1", self.home)
        try:
            with mock.patch.object(E.subprocess, "run") as called:
                with self.assertRaises(E.pba_avd.Refused):
                    E.remove_avd(self.run_, "pba-e2e-1")
                called.assert_not_called()
        finally:
            E.pba_avd.release_lock(lock, "pba-e2e-1", self.home)

    def test_only_an_emulator_that_reports_this_avd_is_killed_and_the_avd_is_deleted(self):
        self.make("pba-e2e-1")
        calls = []

        def fake_run(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, stdout="List of devices attached\nemulator-5554\tdevice\nemulator-5620\tdevice\n")

        with mock.patch.object(E.subprocess, "run", fake_run), mock.patch.object(E.pba_avd, "running_emulators", return_value=False), \
                mock.patch.object(E.pba_avd, "avd_name", side_effect=lambda serial: {"emulator-5554": "Pixel_10_Pro_Fold", "emulator-5620": "pba-e2e-1"}[serial]):
            E.remove_avd(self.run_, "pba-e2e-1")
        self.assertIn(["adb", "-s", "emulator-5620", "emu", "kill"], calls)
        self.assertNotIn(["adb", "-s", "emulator-5554", "emu", "kill"], calls)
        self.assertFalse((self.home / "pba-e2e-1.avd").exists())
        self.assertFalse((self.home / "pba-e2e-1.ini").exists())


class SupervisorTest(unittest.TestCase):
    def test_a_sigterm_goes_to_the_child_and_the_supervisor_lives_to_clean_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            child = textwrap.dedent(f"""\
                import signal, sys, time
                def term(number, frame):
                    open({tmp + '/child-term'!r}, 'w').write('term')
                    time.sleep(1)  # a clean-up of its own
                    sys.exit(7)
                signal.signal(signal.SIGTERM, term)
                open({tmp + '/child-ready'!r}, 'w').write('x')
                time.sleep(60)
                """)
            supervisor = textwrap.dedent(f"""\
                import subprocess, sys
                sys.path.insert(0, {str(E2E)!r})
                import run as E
                status = E.wait_forwarding(subprocess.Popen([sys.executable, "-c", {child!r}]))
                open({tmp + '/cleanup'!r}, 'w').write(str(status))  # the tablet clean-up would run here
                """)
            process = subprocess.Popen([sys.executable, "-c", supervisor])
            try:
                deadline = time.time() + 15
                while not os.path.exists(tmp + "/child-ready") and time.time() < deadline:
                    time.sleep(0.05)
                self.assertTrue(os.path.exists(tmp + "/child-ready"))
                process.send_signal(signal.SIGTERM)
                self.assertEqual(process.wait(timeout=15), 0)
            finally:
                process.kill()
            self.assertEqual(Path(tmp, "child-term").read_text(), "term")
            self.assertEqual(Path(tmp, "cleanup").read_text(), "7")

    def test_a_signal_that_came_before_the_child_started_is_passed_on_at_once(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            self.assertEqual(E.wait_forwarding(child, [signal.SIGTERM]), -signal.SIGTERM)
        finally:
            child.kill()
            for number in E.SIGNALS:
                signal.signal(number, signal.SIG_DFL if number != signal.SIGINT else signal.default_int_handler)


class EntryTest(unittest.TestCase):
    def test_a_run_goes_through_install_and_test_which_takes_the_lock_and_a_dry_run_makes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp, "auth-lab.apk")
            apk.write_text("x")
            with mock.patch("builtins.print") as printed, mock.patch.object(E, "RUNS", Path(tmp, "runs")):
                self.assertEqual(E.main(["run", "--apk", str(apk), "--dry-run"]), 0)
            command = printed.call_args[0][0].split()
            self.assertTrue(command[0].endswith("scripts/install-and-test"))
            self.assertIn("supervise", command)
            self.assertTrue(command[command.index("--run-dir") + 1].startswith(str(Path(tmp, "runs"))))
            self.assertFalse(Path(tmp, "runs").exists())
            self.assertIn(f"sha256 {hashlib.sha256(b'x').hexdigest()}", printed.call_args_list[0][0][0])

    def test_the_apk_is_never_chosen_by_the_runner_and_a_reinstall_is_never_forced(self):
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            E.main(["run"])  # no --apk: argparse refuses
        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp, "auth-lab.apk")
            apk.write_text("x")
            with mock.patch.object(E, "RUNS", Path(tmp, "runs")), mock.patch.object(E.os, "chdir"), mock.patch("builtins.print"), \
                    mock.patch.object(E.os, "execve") as execve, mock.patch.dict(os.environ, {"INSTALL_FORCE": "1"}):
                E.main(["run", "--apk", str(apk)])
            program, command, environ = execve.call_args[0]
            self.assertNotIn("INSTALL_FORCE", environ)
            self.assertNotIn("--force-install", command)
            self.assertEqual(command[command.index("--apk") + 1], str(apk.resolve()))

    def test_every_attempt_gets_its_own_folder_and_avd_even_in_the_same_second(self):
        with tempfile.TemporaryDirectory() as tmp:
            made = [E.new_attempt(Path(tmp)) for _ in range(20)]
            self.assertEqual(len({folder for folder, _ in made}), 20)
            self.assertEqual(len({avd for _, avd in made}), 20)
            for folder, avd in made:
                E.pba_avd.check_name(avd)
                self.assertEqual(avd, "pba-e2e-" + folder.name.lower())

    def test_supervise_refuses_a_folder_that_holds_an_earlier_attempt(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(E, "lock_held_by_caller", return_value=True):
            Path(tmp, "state.json").write_text('{"avd": "pba-e2e-a", "cleaned": true}')
            with self.assertRaises(SystemExit):
                E.main(["supervise", "--run-dir", tmp, "--port", "5620", "--avd", "pba-e2e-b", "--apk", "x"])

    def test_the_inner_commands_refuse_to_start_without_the_lock(self):
        for command in ("supervise", "steps", "recover"):
            with self.assertRaises(SystemExit, msg=command):
                E.main([command, "--run-dir", "/nonexistent", "--port", "5620", "--avd", "pba-e2e-1", "--apk", "x"] if command != "recover" else [command])


if __name__ == "__main__":
    unittest.main()
