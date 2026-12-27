"""phone_client_test.py without a device (workstation only): its reading of Wording.java and of `uiautomator dump`, its waiting, scrolling
and tapping through a fake device, how a scenario becomes PASS, FAIL, UNSUPPORTED or ERROR, and that the texts its scenarios look for
exist in the sources they come from (Wording.java, the scripted link). adb is never started.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import hashlib
import http.client
import pathlib
import re
import shlex
import subprocess
import sys
import types
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(LAB))
import phone_client_test as pct  # noqa: E402

DUMP = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node text="" content-desc="" clickable="false" bounds="[0,0][1080,2400]">
    <node text="Reconnecting to Tablet… I will keep trying." content-desc="" clickable="false" bounds="[40,300][1040,380]" />
    <node text="Try now" content-desc="" clickable="true" bounds="[40,400][540,520]" />
    <node text="" content-desc="Connected" clickable="false" bounds="[40,100][60,120]" />
    <node text="Paste" content-desc="" clickable="false" bounds="[40,600][200,640]" />
    <node text="Paste" content-desc="" clickable="true" bounds="[40,700][540,820]" />
  </node>
</hierarchy>
"""


class Reading(unittest.TestCase):
    def test_wording_reader_joins_strings_and_decodes_escapes(self):
        words = pct.load_wording()
        self.assertEqual(words["ROLE_TITLE"], "What is this phone or tablet for?")
        self.assertTrue(words["SCREEN_LOCK"].startswith("We recommend yes.") and words["SCREEN_LOCK"].endswith("after that."))
        self.assertIn("anyone who picks this device up can use your agents' sign-ins", words["SCREEN_LOCK"])
        self.assertEqual(words["PAIRING"], "Pairing…")

    def test_dump_nodes_and_the_search(self):
        nodes = pct.parse_dump("noise before\n" + DUMP + "\nUI hierarchy dumped to: /dev/tty")
        self.assertEqual(len(nodes), 6)
        self.assertEqual(pct.find(nodes, "Try now")["center"], (290, 460))
        self.assertEqual(pct.find(nodes, "Reconnecting to Tablet")["text"][:12], "Reconnecting", "a part of the text is found")
        self.assertEqual(pct.find(nodes, "Paste")["center"], (290, 760), "the button wins over a label with the same words")
        self.assertEqual(pct.find(nodes, "Connected", "desc")["bounds"], (40, 100, 60, 120))
        self.assertIsNone(pct.find(nodes, "Cancel"))
        self.assertEqual(pct.parse_dump("not a dump"), [])
        self.assertEqual(pct.parse_dump("<hierarchy><node"), [])

    def test_every_word_a_scenario_looks_up_exists(self):
        source = (LAB / "phone_client_test.py").read_text(encoding="utf-8")
        used = set(re.findall(r'\bw\["([A-Z_]+)"\]', source)) | set(re.findall(r'ending\("\w+", "([A-Z_]+)"\)', source))
        self.assertEqual(sorted(used - set(pct.load_all_wording())), [])

    def test_the_documented_scenarios_are_the_ones_that_run(self):
        documented = set(re.findall(r"^  (\w+)  ", pct.__doc__, re.M))
        self.assertEqual(documented, set(pct.SCENARIOS))

    def test_scripted_texts_exist_in_the_scripted_link(self):
        link = (LAB / "src" / "ScriptedLink.java").read_text(encoding="utf-8")
        for text in ("ABCD-EFGH", "example.invalid", '"Tablet"', "? 9 : 72"):
            self.assertIn(text, link)

    def test_a_code_is_redacted_shown_typed_alone_or_next_to_other_digits(self):
        # critical fix checks of #162: the code as shown, as typed (no space), and typed after a left-over code (a longer digit run)
        for text in ("482 913", "box 482913", "48291482913", "code 482 913 here"):
            self.assertNotRegex(pct.redact_offers(text), r"[0-9]{3}", text)
        self.assertEqual(pct.redact_offers("battery 82 %, port 8771"), "battery 82 %, port 8771")
        self.assertTrue(pct.SHOWN_CODE.fullmatch("482 913"))
        self.assertFalse(pct.SHOWN_CODE.fullmatch("482913"))  # the host must group the digits

    # The shapes of `dumpsys input_method` seen on emulators (24 November 2026): Android 17 (curClient=..., mPid=) and Android 11 (mCurClient=..., pid=).
    API37 = ("  mUserDataRepository:\n      curClient=ClientState{8e7a37 mUid=10230 mPid=2692 mSelfReportedDisplayId=0}\n      curEditorInfo:\n"
             "        inputType=0x200002 imeOptions=0x40000006\n  mStartInputHistory:\n      inputType=0x200002 imeOptions=0x0\n"
             "  mServedView=android.widget.EditText{ee4300 VFED..CL. .F...... 42,559-1038,663}\n  mCurrentEditorInfo:\n    inputType=0x200002 imeOptions=0x40000006\n")
    API30 = ("  mCurClient=ClientState{a43136e uid=10167 pid=2255 displayId=0} mCurSeq=5\n  mStartInputHistory:\n    inputType=0x2 imeOptions=0x0\n"
             "  mServedView=android.widget.EditText{495179 VFED..CL.}\n    inputType=0x2 imeOptions=0x40000006\n")

    def test_the_keypad_is_judged_by_this_apps_active_editor(self):
        self.assertEqual(pct.scan_editor_classes(self.API37, "2692"), {2})
        self.assertEqual(pct.scan_editor_classes(self.API30, "2255"), {2})

    def test_the_scanners_own_code_field_counts_as_its_editor(self):
        """The six boxes' field is ScanActivity$CodeField since D100 (it refuses a paste); the input method's dump names that class."""
        dump = self.API30.replace("mServedView=android.widget.EditText{495179 VFED..CL.}", "mServedView=com.vokativ.phoneagent.authlab.ScanActivity$CodeField{495179 VFED..CL.}")
        self.assertEqual(pct.scan_editor_classes(dump, "2255"), pct.scan_editor_classes(self.API30, "2255"))
        other = self.API30.replace("mServedView=android.widget.EditText{495179 VFED..CL.}", "mServedView=com.example.Other$CodeField{495179 VFED..CL.}")
        self.assertIsNone(pct.scan_editor_classes(other, "2255"))

    def test_stale_numeric_metadata_without_this_apps_active_editor_fails(self):
        # critical fix checks of #162: a numeric entry in the history, a cached curEditorInfo of a cleared client, another app's client
        text_now = self.API37.replace("inputType=0x200002 imeOptions=0x40000006", "inputType=0x20001 imeOptions=0x6")
        self.assertEqual(pct.scan_editor_classes(text_now, "2692"), {1}, "a numeric editor in the history does not count")
        cleared = self.API37.replace("curClient=ClientState{8e7a37 mUid=10230 mPid=2692 mSelfReportedDisplayId=0}", "curClient=null")
        self.assertIsNone(pct.scan_editor_classes(cleared, "2692"), "a cached editor of a cleared client")
        self.assertIsNone(pct.scan_editor_classes(self.API37, "1111"), "another app is the current client")
        self.assertIsNone(pct.scan_editor_classes(self.API30.replace("mServedView=android.widget.EditText{495179 VFED..CL.}", "mServedView=null"), "2255"),
                          "no editor is served")


class TextsInTheApp(unittest.TestCase):
    """Texts the scenarios hold themselves (load_wording reads Wording.java and HostWording.java only) must still be in the app's sources: six scenarios had
    drifted from the screens of PR #147 unseen, because only an emulator run could tell (issue #153)."""

    def test_the_acp_wording_the_scenarios_look_for_exists(self):
        acp = (LAB / "src" / "AcpWording.java").read_text(encoding="utf-8")
        for name in ("ONE_SHOT_BUTTON", "OPEN_BOARD", "IMPORT_BUTTON", "IMPORT_EXPLAIN_START", "WHICH_AGENT", "NEW_TASK_HINT", "CHECKING_AGENTS", "BOARD_EMPTY", "OPTIONS",
                     "FINISHED", "ONE_SHOT_TITLE", "WHERE_RUN", "LINUX_LABEL", "LINUX_INFO_DESCRIPTION", "LINUX_INFO_HARNESSES", "AcpWording_IMPORT_SHOW", "BOARD_SEARCH_HINT", "BOARD_SEARCH_CLEAR",
                     "BOARD_NO_MATCH", "BOARD_CLEAR_FILTERS"):
            with self.subTest(name):
                self.assertIn(getattr(pct, name), acp)

    def test_linux_offered_is_the_switch_in_the_source(self):
        source = (LAB / "src" / "LinuxMode.java").read_text(encoding="utf-8")
        self.assertIn(f"static final boolean OFFERED = {str(pct.linux_offered()).lower()};", source)

    def test_linux_offered_reads_true_and_false_and_refuses_a_file_without_the_switch(self):
        import tempfile
        saved = pct.LINUX_MODE
        try:
            with tempfile.TemporaryDirectory() as folder:
                pct.LINUX_MODE = pathlib.Path(folder) / "LinuxMode.java"
                for text, expected in (("static final boolean OFFERED = true;", True), ("static final boolean OFFERED = false;", False)):
                    pct.LINUX_MODE.write_text(text, encoding="utf-8")
                    self.assertIs(pct.linux_offered(), expected)
                pct.LINUX_MODE.write_text("final class LinuxMode { }", encoding="utf-8")
                with self.assertRaises(RuntimeError):
                    pct.linux_offered()
        finally:
            pct.LINUX_MODE = saved


class SignInSources(unittest.TestCase):
    """What the sign-in screen must not do again (issue #118): a device screen test cannot read the clipboard's flags or see a page that opened."""

    def test_the_copied_code_is_not_marked_sensitive_and_the_browser_does_not_open_by_itself(self):
        source = (LAB / "src" / "PhoneActivity.java").read_text(encoding="utf-8")
        self.assertNotIn("EXTRA_IS_SENSITIVE", source)  # R2-14, D62: the copy is plain, and the code stays on the screen
        self.assertEqual(source.count("openPage()"), 3, "openPage() is the declaration and the two taps that call it: I'm ready and, after it, Open the page again (R2-13, 6c)")
        self.assertNotIn('"anthropic"', source)  # R2-11: no Pi with Claude card

    def test_the_card_names_and_flows(self):
        words = pct.load_wording()
        names = (words["CODEX_WITH"], words["CLAUDE_WITH"], words["ANTIGRAVITY_WITH"], words["MISTRAL_VIBE_WITH"])
        self.assertEqual(names, ("ChatGPT from OpenAI", "Claude from Anthropic", "Gemini from Google", "Le Chat from Mistral AI"))
        pct.load_steps(words)
        self.assertEqual(sorted(pct.STEPS), ["device_code", "open_link", "paste_code", "paste_url"])


class FakeDevice(pct.Device):
    """A device that shows a scripted list of screens, one per dump, and records what was done to it."""

    def __init__(self, screens, clipboard=True):
        super().__init__("fake")
        self.screens, self.log, self.clipboard, self.sleep = list(screens), [], clipboard, lambda seconds: None

    def dump(self):
        return pct.parse_dump(self.screens.pop(0) if len(self.screens) > 1 else self.screens[0])

    def size(self):
        return 1080, 2400

    def swipe(self, up):
        self.log.append("swipe up" if up else "swipe down")

    def tap_at(self, x, y):
        self.log.append(f"tap {x},{y}")

    def shell(self, command, timeout=60):
        self.log.append(command)
        return ""

    def set_clipboard(self, text):
        return self.clipboard

    def clear_clipboard(self):
        return self.clipboard


def screen(*items):
    """A dump of buttons (text) and labels given as (text, clickable)."""
    nodes = "".join(f'<node text="{text}" content-desc="" clickable="{str(button).lower()}" bounds="[0,{i * 100}][500,{i * 100 + 90}]" />'
                    for i, (text, button) in enumerate(items))
    return f"<hierarchy>{nodes}</hierarchy>"


class ReadingTheScreen(unittest.TestCase):
    """Device.dump over a fake adb: a dump that failed is asked for again, because it says nothing about the screen."""

    class Adb(pct.Device):
        def __init__(self, answers):
            super().__init__("fake")
            self.answers, self.calls, self.sleep = list(answers), 0, lambda seconds: None

        def adb(self, *args, timeout=60):
            self.calls += 1
            return 0, self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]

    NULL_ROOT = "ERROR: null root node returned by UiTestAutomationBridge."

    def test_a_dump_that_failed_twice_is_read_again(self):
        dev = self.Adb([self.NULL_ROOT, "", screen(("Your agent is working.", False))])
        nodes = dev.dump()
        self.assertEqual([n["text"] for n in nodes], ["Your agent is working."])
        self.assertEqual(dev.calls, 3)

    def test_a_screen_that_never_dumps_ends_empty_after_three_reads(self):
        dev = self.Adb([self.NULL_ROOT])
        self.assertEqual(dev.dump(), [])
        self.assertEqual(dev.calls, 3)

    def test_a_dump_that_worked_is_read_once(self):
        dev = self.Adb([screen(("Done", True))])
        self.assertEqual(len(dev.dump()), 1)
        self.assertEqual(dev.calls, 1)

    IDLE = "ERROR: could not get idle state.\n"

    def old_emulator(self, answers, sdk=29):
        dev = self.Adb(answers)
        dev.is_emulator, dev.sdk = (lambda: True), (lambda: sdk)
        return dev

    def failed(self, dev, ticking):
        run = pct.Run(dev, {}, wait=0)
        with self.assertRaises(pct.Check):
            run.expect("Your agent is working.", ticking=ticking)
        return run

    def test_a_ticking_screen_an_old_emulator_cannot_read_is_unsupported(self):
        self.assertTrue(pct._unsupported(self.failed(self.old_emulator([self.IDLE]), ticking=True)))

    def test_an_unreadable_screen_fails_everywhere_else(self):
        """Review of #156 (P1): only a declared ticking check, on an emulator below API 33, with no read that worked, is UNSUPPORTED."""
        self.assertFalse(pct._unsupported(self.failed(self.old_emulator([self.IDLE]), ticking=False)), "a check not declared ticking")
        self.assertFalse(pct._unsupported(self.failed(self.old_emulator([self.IDLE], sdk=37), ticking=True)), "Android 17")
        self.assertFalse(pct._unsupported(self.failed(self.Adb([self.IDLE]), ticking=True)), "not an emulator")

    def test_a_missing_text_on_a_readable_screen_is_still_a_failure(self):
        self.assertFalse(pct._unsupported(self.failed(self.old_emulator([screen(("Hello", False))]), ticking=True)))

    def test_nowhere_fails_on_an_empty_dump_and_passes_on_a_readable_page_without_the_text(self):
        run = pct.Run(self.Adb([self.IDLE]), {}, wait=0)
        with self.assertRaises(pct.Check):
            run.nowhere("Where should it run?")
        run = pct.Run(self.Adb([screen(("Test agent", True))]), {}, wait=0)
        run.nowhere("Where should it run?")
        self.assertTrue(run.checks[-1]["ok"])


class Reads(pct.Device):
    """A device whose uiautomator answers one scripted text per read (the last answer repeats, so a dump that failed is read again by Device.dump itself); nothing
    else of it is used. Sleeping moves a fake clock, so a check's deadline comes without waiting, and a swipe does nothing."""

    def __init__(self, answers, sdk=29):
        super().__init__("emulator-5554")
        self.answers, self.now = list(answers), 0.0
        self.sleep = self.pass_time
        self.is_emulator, self.sdk = (lambda: True), (lambda: sdk)

    def pass_time(self, seconds):
        self.now += seconds

    def read_screen(self):
        self.last_dump = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return pct.parse_dump(self.last_dump)

    def swipe(self, up):
        pass


class MixedDumps(unittest.TestCase):
    """Review of #156, fix check: every read of a check counts, the viewports inside a scroll sweep included. A check whose reads were part readable and part empty
    is a failure, in either order; only a check whose reads were all empty can be UNSUPPORTED, and only where fail_on_screen allows it. Device.dump reads an empty
    dump three times, so one empty viewport is three IDLE answers."""
    IDLE = "ERROR: could not get idle state.\n"
    HELLO = screen(("Hello", False))
    WAITING = "Your agent is working."
    EMPTY_VIEWPORT = [IDLE] * 3

    def run_of(self, answers, wait):
        dev = Reads(answers)
        return dev, pct.Run(dev, {}, wait=wait)

    def expect_fails(self, answers, wait, reads_before=0):
        """`reads_before`: reads the run makes before the check begins (they are not the check's)."""
        dev, run = self.run_of(answers, wait)
        for _ in range(reads_before):
            run.look()
        with mock.patch.object(pct, "time", types.SimpleNamespace(monotonic=lambda: dev.now, sleep=lambda seconds: None)):
            with self.assertRaises(pct.Check):
                run.expect(self.WAITING, ticking=True)
        return run, dev

    def test_a_readable_viewport_inside_a_sweep_that_ends_empty_is_a_failure_not_unsupported(self):
        """The #156 fix-check case: the first look (no scroll) is empty, the second attempt sweeps the page, its first viewport is empty, its second is readable without
        the text, and every later one is empty. Each look of the check, and the check, ends on an empty dump; the readable one in the middle still rules UNSUPPORTED out."""
        run, dev = self.expect_fails(self.EMPTY_VIEWPORT + self.EMPTY_VIEWPORT + [self.HELLO, self.IDLE], wait=10)
        self.assertEqual(len(dev.answers), 1, "every scripted answer was read: the readable one came from inside the sweep")
        self.assertEqual(run.readable_reads, 1)
        self.assertFalse(run.nodes, "the check ended on an empty dump")
        self.assertFalse(pct._unsupported(run))
        self.assertNotEqual(run.checks[-1].get("detail"), "UNSUPPORTED")

    def test_empty_reads_then_a_readable_one_is_a_failure_not_unsupported(self):
        run, _ = self.expect_fails(self.EMPTY_VIEWPORT + [self.HELLO], wait=10)
        self.assertTrue(run.empty_reads and run.readable_reads, "the check read both kinds")
        self.assertFalse(pct._unsupported(run))

    def test_empty_reads_alone_are_unsupported_even_after_a_readable_read_before_the_check(self):
        run, _ = self.expect_fails([self.HELLO, self.IDLE], wait=1.5, reads_before=1)
        self.assertEqual(run.readable_reads, 1, "the one readable read was before the check")
        self.assertTrue(pct._unsupported(run))

    def nowhere(self, answers):
        dev, run = self.run_of(answers, wait=0)
        try:
            run.nowhere(self.WAITING)
        except pct.Check:
            return run, dev, False
        return run, dev, True

    def test_a_sweep_with_one_unreadable_viewport_fails_wherever_it_is(self):
        """nowhere looks once, then sweeps from the top. One empty viewport, first, between readable ones, or last, fails the check: the middle case ends on a
        readable dump, so a rule that looks only at the last dump would let it pass."""
        cases = {"first": self.EMPTY_VIEWPORT + [self.HELLO], "between readable viewports": [self.HELLO, self.HELLO] + self.EMPTY_VIEWPORT + [self.HELLO],
                 "last": [self.HELLO, self.IDLE]}
        for where, answers in cases.items():
            with self.subTest(empty=where):
                run, dev, passed = self.nowhere(answers)
                self.assertFalse(passed)
                self.assertEqual(len(dev.answers), 1, "every scripted answer was read")
                self.assertTrue(run.empty_reads and run.readable_reads, "the sweep read both kinds")
                self.assertFalse(run.checks[-1]["ok"])
                if where == "between readable viewports":
                    self.assertTrue(run.nodes, "the sweep ended on a readable dump")

    def test_a_sweep_that_read_every_viewport_passes_and_says_where_it_looked(self):
        run, _, passed = self.nowhere([self.HELLO])
        self.assertTrue(passed)
        self.assertEqual(run.checks[-1]["check"], f"does not show {self.WAITING!r} anywhere on the page")

    def test_a_sweep_that_finds_the_text_fails(self):
        _, _, passed = self.nowhere([screen((self.WAITING, False))])
        self.assertFalse(passed)


class Screens(FakeDevice):
    """A phone that moves between named screens: a tap on a button whose text names a screen opens it, Back goes home, and `opened(name)` runs each time a
    screen opens (what the app would do as that screen loads)."""

    def __init__(self, pages, opened):
        super().__init__([""])
        self.pages, self.page, self.opened = pages, "home", opened

    def dump(self):
        return pct.parse_dump(self.pages[self.page])

    def open(self, name):
        self.page = name
        self.opened(name)

    def tap_at(self, x, y):
        super().tap_at(x, y)
        node = next((n for n in self.dump() if n["center"] == (x, y)), None)
        if node and node["text"] in self.pages:
            self.open(node["text"])

    def shell(self, command, timeout=60):
        if command == "input keyevent KEYCODE_BACK":
            self.open("home")
        return super().shell(command, timeout)


class LinuxHidden(unittest.TestCase):
    """linux_hidden (the scenario for Linux mode not being offered) over a fake phone that walks home, New task, Settings and the Import screen, and the real
    made-up agentd; pairing is patched out and so are screenshots (no adb). A call the phone makes as a screen loads, a read included, fails the scenario at
    its last check, after the checks of every screen (review of #156, P2)."""

    def setUp(self):
        self.words = w = pct.load_all_wording()
        self.pages = {
            "home": screen((w["NEW_TASK"], True), (w["SETTINGS"], True)),
            w["NEW_TASK"]: screen((w["NOT_SURE_YET"], False), (pct.TEST_AGENT, True)),
            w["SETTINGS"]: screen((w["LICENCES_NOTE"], False), (pct.IMPORT_BUTTON, True)),
            pct.IMPORT_BUTTON: screen((pct.IMPORT_EXPLAIN_START + "Tablet.", False), (pct.AcpWording_IMPORT_SHOW, True)),
        }

    def scenario(self, on=None, ask=None):
        """Runs linux_hidden; `ask(agentd)` is what a (wrongly behaving) phone sends to the device when the screen `on` opens. The run, and whether it passed."""
        held = {}

        def opened(name):
            if name == on:
                ask(held["agentd"])

        def paired(run, agentd=None, **ignored):
            held["agentd"] = agentd
            return types.SimpleNamespace(close=agentd.close)

        run = pct.Run(Screens(self.pages, opened), self.words, wait=0)
        with mock.patch.object(pct, "pair_with_host", paired), mock.patch.object(pct, "shot", lambda run, name: None):
            try:
                pct.linux_hidden(run)
            except pct.Check:
                return run, False
        return run, True

    @staticmethod
    def request(agentd, path, post=False):
        """One authorized call to the made-up agentd, straight to loopback (no proxy) and bounded."""
        connection = http.client.HTTPConnection("127.0.0.1", agentd.port, timeout=10)
        try:
            connection.request("POST" if post else "GET", path, body=b'{"harness": "codex"}' if post else None,
                               headers={"Authorization": "Bearer " + agentd.TOKEN, "Content-Type": "application/json"})
            connection.getresponse().read()
        finally:
            connection.close()

    CALL_CHECK = "nothing at all was asked of the device's Linux mode, not even a read"

    def assert_failed_at_the_call_check(self, run, passed, call):
        self.assertFalse(passed)
        names = [c["check"] for c in run.checks]
        self.assertEqual(names[-1], self.CALL_CHECK)
        self.assertIn(call, run.checks[-1]["detail"])
        self.assertTrue(all(c["ok"] for c in run.checks[:-1]), "every screen check before it held")
        self.assert_import_checked(names)

    def assert_import_checked(self, names):
        """Import's own absence checks ran after Import had loaded and before the calls were judged (New task records checks of the same name)."""
        loaded = names.index(f"shows {pct.AcpWording_IMPORT_SHOW!r}")
        for text in (pct.LINUX_LABEL, pct.LINUX_INFO_DESCRIPTION):
            self.assertIn(f"does not show {text!r} anywhere on the page", names[loaded + 1:-1])

    def test_a_phone_that_asks_nothing_passes(self):
        run, passed = self.scenario()
        self.assertTrue(passed, run.checks[-1])
        self.assertEqual(run.checks[-1]["check"], self.CALL_CHECK)
        self.assertTrue(all(c["ok"] for c in run.checks))
        self.assert_import_checked([c["check"] for c in run.checks])

    def test_linux_mode_shown_only_on_the_import_screen_fails_there(self):
        """New task is clean and Import shows the label, or the "i": the scenario fails on Import, at a whole-page absence check."""
        clean = self.pages[pct.IMPORT_BUTTON]
        for shown, node in (("label", f'<node text="{pct.LINUX_LABEL}" content-desc="" clickable="false" bounds="[0,900][500,990]" />'),
                            ("i", f'<node text="" content-desc="{pct.LINUX_INFO_DESCRIPTION}" clickable="true" bounds="[0,900][100,990]" />')):
            with self.subTest(shown=shown):
                self.pages[pct.IMPORT_BUTTON] = clean.replace("</hierarchy>", node + "</hierarchy>")
                run, passed = self.scenario()
                self.assertFalse(passed)
                self.assertEqual(run.dev.page, pct.IMPORT_BUTTON)
                self.assertFalse(run.checks[-1]["ok"])
                self.assertTrue(run.checks[-1]["check"].endswith("anywhere on the page"), run.checks[-1])
                self.assertIn(f"shows {pct.AcpWording_IMPORT_SHOW!r}", [c["check"] for c in run.checks[:-1]], "it failed on Import, after it loaded")

    def test_a_read_as_the_import_screen_loads_fails_the_scenario(self):
        for path in ("/v1/acp/harnesses", "/v1/acp/sessions", "/v1/acp/importable", "/v1/health"):
            with self.subTest(path=path):
                run, passed = self.scenario(pct.IMPORT_BUTTON, lambda agentd, path=path: self.request(agentd, path))
                self.assertEqual(run.dev.page, pct.IMPORT_BUTTON)
                self.assert_failed_at_the_call_check(run, passed, f"('GET', '{path}')")

    def test_a_read_as_new_task_loads_fails_the_scenario(self):
        run, passed = self.scenario(self.words["NEW_TASK"], lambda agentd: self.request(agentd, "/v1/acp/harnesses"))
        self.assert_failed_at_the_call_check(run, passed, "('GET', '/v1/acp/harnesses')")

    def test_a_check_fails_the_scenario_too(self):
        run, passed = self.scenario(pct.IMPORT_BUTTON, lambda agentd: self.request(agentd, "/v1/acp/signins/check", post=True))
        self.assert_failed_at_the_call_check(run, passed, "('POST', '/v1/acp/signins/check', 'codex')")


class Driving(unittest.TestCase):
    def test_expect_waits_scrolls_and_records(self):
        dev = FakeDevice([screen(("Loading", False)), screen(("Loading", False)), screen(("Loading", False)), screen(("Done", True))])
        run = pct.Run(dev, pct.load_wording(), wait=30)
        node = run.expect("Done")
        self.assertEqual(node["text"], "Done")
        self.assertIn("swipe up", dev.log, "it swept the page while it waited")
        self.assertTrue(all(c["ok"] for c in run.checks))

    def test_a_missing_text_fails_with_the_screen(self):
        dev = FakeDevice([screen(("Hello", False))])
        run = pct.Run(dev, {}, wait=0)
        with self.assertRaises(pct.Check):
            run.expect("Goodbye")
        self.assertFalse(run.checks[-1]["ok"])
        self.assertIn("Hello", run.checks[-1]["detail"])

    def test_tap_presses_the_centre_of_the_button(self):
        dev = FakeDevice([screen(("Sign in", False), ("Sign in", True))])
        run = pct.Run(dev, {}, wait=5)
        run.tap("Sign in")
        self.assertIn("tap 250,145", dev.log)
        self.assertTrue(run.checks[-1]["check"].startswith("taps"))

    def test_absent(self):
        run = pct.Run(FakeDevice([screen(("Paste", True))]), {}, wait=0)
        run.absent("Cancel")
        with self.assertRaises(pct.Check):
            run.absent("Paste")


class Rows(unittest.TestCase):
    def setUp(self):
        self.saved = dict(pct.SCENARIOS)

    def tearDown(self):
        pct.SCENARIOS.clear()
        pct.SCENARIOS.update(self.saved)

    def row(self, scenario, dev=None):
        pct.SCENARIOS["probe"] = scenario
        return pct.run_scenario(dev or FakeDevice([screen(("Ready", False))]), {}, "probe", 0)

    def test_pass(self):
        row = self.row(lambda run: run.expect("Ready"))
        self.assertEqual(row["result"], "PASS")
        self.assertEqual(row["checks"][0]["ok"], True)

    def test_fail_keeps_the_checks_and_the_screen(self):
        row = self.row(lambda run: (run.expect("Ready"), run.expect("Missing")))
        self.assertEqual(row["result"], "FAIL")
        self.assertEqual([c["ok"] for c in row["checks"]], [True, False])
        self.assertIn("Ready", row["checks"][1]["detail"])

    def test_a_clipboard_the_shell_cannot_set_is_unsupported_not_failed(self):
        def paste(run):
            if not run.dev.set_clipboard("x"):
                run.record("the shell can set the clipboard", False, "UNSUPPORTED")
        self.assertEqual(self.row(paste, FakeDevice([screen(("Ready", False))], clipboard=False))["result"], "UNSUPPORTED")

    def test_a_script_error_is_an_error_not_a_failure(self):
        def broken(run):
            raise ValueError("boom")
        row = self.row(broken)
        self.assertEqual(row["result"], "ERROR")
        self.assertIn("ValueError: boom", row["error"])

    def test_a_pairing_offer_never_reaches_a_row(self):
        # A synthetic offer (review of #147: the Pair screen shows the live offer as text, D71): success details, failure details and script errors keep
        # only the scheme.
        offer = "pba://pair/1?h=10.0.0.9&p=8771&q=4321&s=SYNTHETICSECRET&k=SYNTHETICKEY0123456789&n=Tablet"
        shown = offer.replace("&", "&amp;")  # as uiautomator writes it in the dump
        rows = [self.row(lambda run: run.record("seen", True, "on screen: " + offer), FakeDevice([screen((shown, False))])),
                self.row(lambda run: run.expect("Missing"), FakeDevice([screen((shown, False))])),
                self.row(lambda run: (_ for _ in ()).throw(ValueError("bad " + offer)))]
        for row in rows:
            text = str(row)
            self.assertNotIn("SYNTHETICSECRET", text)
            self.assertNotIn("SYNTHETICKEY", text)
        self.assertEqual(["PASS", "FAIL", "ERROR"], [r["result"] for r in rows])
        self.assertIn("pba://pair/1?<redacted>", str(rows[1]))

    def test_launch_extras(self):
        dev = FakeDevice([screen()])
        pct.Device.launch(dev, "PhoneActivity", link="scripted", state="unpaired")
        pct.Device.launch(dev, "FirstRunActivity", fresh=True)
        starts = [line for line in dev.log if line.startswith("am start")]
        self.assertIn("-n com.vokativ.phoneagent.authlab/com.vokativ.phoneagent.authlab.PhoneActivity --es link scripted --es state unpaired", starts[0])
        self.assertIn("-n com.vokativ.phoneagent.authlab/com.vokativ.phoneagent.authlab.AuthLabActivity --es action reset_first_run", starts[1])
        self.assertIn("-n com.vokativ.phoneagent.authlab/com.vokativ.phoneagent.authlab.FirstRunActivity", starts[2])
        self.assertEqual(len(starts), 3, "nothing to read from dumpsys: no second start")

    def test_a_start_without_extras_that_lands_after_ours_is_overridden(self):
        # Right after `adb install -r` the system restarts the app's last task with a clear-task start and no extras (21 November 2026, the
        # pairing screen instead of home): the launch reads the resumed record's intent and starts again while it has no extras.
        def activities(extras):
            return ("  topResumedActivity=ActivityRecord{1234 u0 com.vokativ.phoneagent.authlab/.PhoneActivity t9}\n"
                    "  * Hist  #0: ActivityRecord{1234 u0 com.vokativ.phoneagent.authlab/.PhoneActivity t9}\n"
                    "      Intent { flg=0x8000 cmp=com.vokativ.phoneagent.authlab/.PhoneActivity" + (" (has extras)" if extras else "") + " }\n")
        answers = [activities(False), activities(True)]

        class Racing(FakeDevice):
            def shell(self, command, timeout=60):
                self.log.append(command)
                return answers.pop(0) if command.startswith("dumpsys") else ""

        dev = Racing([screen()])
        pct.Device.launch(dev, "PhoneActivity", link="scripted")
        self.assertEqual(len([line for line in dev.log if line.startswith("am start")]), 2, dev.log)
        lost = Racing([screen()])
        answers[:] = [activities(False)] * 3
        with self.assertRaises(RuntimeError):
            pct.Device.launch(lost, "PhoneActivity", link="scripted")
        other = Racing([screen()])
        answers[:] = [activities(False).replace(".PhoneActivity", ".FirstRunActivity")]
        pct.Device.launch(other, "PhoneActivity", link="scripted")  # the screen moved on by itself: not retried
        self.assertEqual(len([line for line in other.log if line.startswith("am start")]), 1)


class ScreenshotsAndPairingScreens(unittest.TestCase):
    """No capture can hold a pairing credential: the activities that can show one are FLAG_SECURE (the compositor enforces it), and pct.shot takes PNGs on emulators only
    (critical reviews of #177 and #178)."""

    HOME = ("  ResumedActivity: ActivityRecord{1 u0 com.vokativ.phoneagent.authlab/.HostActivity t5}", "  mCurrentFocus=Window{2 u0 com.vokativ.phoneagent.authlab/com.vokativ.phoneagent.authlab.HostActivity}")
    PAIR = ("  ResumedActivity: ActivityRecord{1 u0 com.vokativ.phoneagent.authlab/.PairActivity t5}", "  mCurrentFocus=Window{2 u0 com.vokativ.phoneagent.authlab/com.vokativ.phoneagent.authlab.PairActivity}")
    SCAN = ("  ResumedActivity: ActivityRecord{1 u0 com.vokativ.phoneagent.authlab/.ScanActivity t5}", "  mCurrentFocus=Window{2 u0 com.vokativ.phoneagent.authlab/com.vokativ.phoneagent.authlab.ScanActivity}")

    def taken(self, screens, emulator=True, live=False, protected=(True, ""), windows=(HOME, HOME), wrote=None):
        """(a screenshot was kept, the notes, whether screencap ran). `windows`: what `dumpsys activity activities | grep -i resumedactivity` and `dumpsys window | grep mCurrentFocus`
        say before and after the capture; `wrote`: a list that gets the path of every file written."""
        dev = FakeDevice(screens)
        dev.is_emulator = lambda: emulator
        dev.read_screen = lambda: dev.dump()
        asked = []  # one entry per pair of dumpsys calls: 0 is before screencap, 1 after

        def adb(*args, timeout=60):
            command = args[-1]
            if command.startswith("dumpsys activity"):
                asked.append(len(asked))
                return 0, windows[min(len(asked) - 1, 1)][0] + "\n"
            if command.startswith("dumpsys window"):
                return 0, windows[min(len(asked) - 1, 1)][1] + "\n"
            return 1, ""
        dev.adb = adb
        run = pct.Run(dev, pct.load_all_wording(), wait=0)
        run.live_offer = live
        written = []
        with mock.patch.dict(pct.os.environ, {"PBA_SHOTS": "/nonexistent-shots"}), mock.patch.object(pct.subprocess, "run", return_value=types.SimpleNamespace(stdout=b"PNG")) as screencap, \
                mock.patch.object(pct.Path, "mkdir"), mock.patch.object(pct.Path, "write_bytes", lambda self, data: (written.append(data), wrote.append(str(self)) if wrote is not None else None)), \
                mock.patch.object(pct.shot_trust, "trusted", return_value=protected):
            pct.shot(run, "x")
        return bool(written), run.notes, screencap.called

    def test_a_matching_apk_does_not_make_a_pairing_window_capturable(self):
        """The sha256 says which bytes are installed, not that they set FLAG_SECURE: a build the sha matches whose pairing window is up writes no PNG (re-review of #184)."""
        for name, screens in (("PairActivity", self.PAIR), ("ScanActivity", self.SCAN)):
            with self.subTest(before=name):
                taken, notes, called = self.taken([screen(("Home", False))], windows=(screens, screens))
                self.assertFalse(taken)
                self.assertFalse(called, "no screencap before a pairing window is gone")
                self.assertIn("withheld", notes[0])
            with self.subTest(after=name):  # the window opens between the check and the capture
                wrote = []
                taken, notes, called = self.taken([screen(("Home", False))], windows=(self.HOME, screens), wrote=wrote)
                self.assertTrue(called, "the capture ran, so the check after it is what decides")
                self.assertFalse(taken, "the PNG is written only after the check that follows the capture")
                self.assertEqual(wrote, [])
                self.assertIn("after the capture", notes[0])

    def test_a_focused_pairing_window_alone_is_enough_and_an_unreadable_window_is_a_refusal(self):
        focus_only = (self.HOME[0], self.PAIR[1])
        resumed_only = (self.PAIR[0], self.HOME[1])
        self.assertFalse(self.taken([screen(("Home", False))], windows=(focus_only, focus_only))[0], "the focused window")
        self.assertFalse(self.taken([screen(("Home", False))], windows=(resumed_only, resumed_only))[0], "the resumed activity")
        blank = ("", "")
        taken, notes, called = self.taken([screen(("Home", False))], windows=(blank, blank))
        self.assertFalse(taken)
        self.assertFalse(called)
        self.assertIn("cannot be read", notes[0])
        wrote = []
        self.assertTrue(self.taken([screen(("Home", False))], wrote=wrote)[0], "an ordinary screen of a matching APK is still captured")
        self.assertEqual(wrote, ["/nonexistent-shots/x.png"])

    def test_the_windows_are_read_with_dumpsys_of_the_resumed_activity_and_the_focus(self):
        dev = MainFake(emulator=True)
        dev.adb = lambda *args, timeout=60: (dev.log.append(args[-1]), (0, "ResumedActivity: x"))[1]
        self.assertIsNone(pct.shot_trust.pairing_window_up(dev))
        self.assertEqual(dev.log, ["dumpsys activity activities | grep -iE resumedactivity", "dumpsys window | grep -E 'mCurrentFocus|mFocusedWindow'"])

    def test_no_screenshot_without_a_verified_protected_apk_even_on_an_emulator(self):
        taken, notes, called = self.taken([screen(("Home", False))], protected=(False, "the installed APK is not the build of PBA_SHOTS_APK"))
        self.assertFalse(taken)
        self.assertFalse(called, "no screencap was asked for")
        self.assertIn("withheld", notes[0])

    def test_the_installed_apk_must_be_the_named_build(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            apk = pathlib.Path(folder) / "auth-lab.apk"
            apk.write_bytes(b"APKBYTES")
            good = hashlib.sha256(b"APKBYTES").hexdigest()

            def check(env, sha_answer, path_answer=None):
                dev = MainFake(emulator=True)
                base = "/data/app/x/base.apk"
                dev.adb = lambda *args, timeout=60: (path_answer or (0, f"package:{base}\n")) if args[-1].startswith("pm path") else sha_answer
                return pct.shot_trust.installed_matches(dev, env["PBA_SHOTS_APK"])
            self.assertEqual(check({"PBA_SHOTS_APK": str(apk)}, (0, f"{good}  /data/app/x/base.apk\n")), (True, ""))
            self.assertFalse(check({"PBA_SHOTS_APK": str(apk)}, (0, "0" * 64 + "  /data/app/x/base.apk\n"))[0], "an older build")
            self.assertFalse(check({"PBA_SHOTS_APK": str(apk)}, (-1, ""))[0], "a timeout")
            self.assertFalse(check({"PBA_SHOTS_APK": str(apk)}, (1, f"{good}\n"))[0], "a failed command")
            self.assertFalse(check({"PBA_SHOTS_APK": str(apk)}, (0, ""), (-1, ""))[0], "no path")
            self.assertFalse(check({"PBA_SHOTS_APK": folder + "/missing.apk"}, (0, good))[0], "no such file")
        with mock.patch.dict(pct.os.environ, {}, clear=False):
            pct.os.environ.pop("PBA_SHOTS_APK", None)
            self.assertFalse(pct.shot_trust.trusted(MainFake(emulator=True))[0], "unset")

    def test_a_physical_device_is_never_captured(self):
        taken, notes, called = self.taken([screen(("Home", False))], emulator=False)
        self.assertFalse(taken)
        self.assertFalse(called, "no screencap was even asked for")
        self.assertIn("physical device", notes[0])

    def test_an_emulator_is_captured_unless_an_offer_or_a_pairing_is_in_the_way(self):
        self.assertTrue(self.taken([screen(("Home", False))])[0])
        words = pct.load_all_wording()
        for node in (f'<node text="" content-desc="{words["QR_DESCRIPTION"]}" clickable="false" bounds="[0,0][9,9]" />', '<node text="482 913" content-desc="" clickable="false" bounds="[0,0][9,9]" />',
                     '<node text="pba://pair/1?x" content-desc="" clickable="false" bounds="[0,0][9,9]" />'):
            taken, notes, called = self.taken([f"<hierarchy>{node}</hierarchy>"])
            self.assertFalse(taken, node)
            self.assertIn("withheld", notes[0])
        self.assertFalse(self.taken([screen(("Home", False))], live=True)[0], "a pairing in progress")
        self.assertFalse(self.taken(["not a dump"])[0], "a screen that cannot be read")

    def test_a_failed_scenario_takes_its_screenshot_through_the_same_function(self):
        seen = []

        def fails(run):
            run.record("x", False)

        with mock.patch.dict(pct.SCENARIOS, {"probe": fails}), mock.patch.object(pct, "shot", lambda run, name: seen.append(name)):
            pct.run_scenario(FakeDevice([screen(("Ready", False))]), {}, "probe", 0)
        self.assertEqual(seen, ["zz-probe-failed"])

    SRC = pct.HERE / "src"

    def source(self, name):
        return (self.SRC / f"{name}.java").read_text(encoding="utf-8")

    def test_the_activities_that_can_show_a_pairing_offer_are_flag_secure(self):
        for name in ("PairActivity", "ScanActivity"):
            text = self.source(name)
            onCreate = text[text.index("protected void onCreate"):]
            self.assertIn("Ui.secure(this)", onCreate, name)
            self.assertLess(onCreate.index("Ui.secure(this)"), onCreate.index("setContentView"), f"{name} sets FLAG_SECURE before its content")
        helper = self.source("Ui")
        self.assertRegex(helper, r"static void secure\(android\.app\.Activity activity\) \{\s*activity\.getWindow\(\)\.setFlags\(android\.view\.WindowManager\.LayoutParams\.FLAG_SECURE, android\.view\.WindowManager\.LayoutParams\.FLAG_SECURE\)")

    def test_no_other_activity_draws_the_pairing_qr_or_the_short_code(self):
        """A new screen that shows an offer must be added to the list above: today the pairing QR is drawn by PairActivity alone, and the code is typed in ScanActivity alone.
        FirstRunActivity draws one other QR, the public "get the app" code (FirstRunActivity.appCode, 15 December 2026), and it may encode only Wording.APP_PAGE."""
        drawing = sorted(path.stem for path in self.SRC.glob("*.java") if re.search(r"\bnew QrView\(", path.read_text(encoding="utf-8")))
        self.assertEqual(drawing, ["FirstRunActivity", "PairActivity"])
        first_run = self.source("FirstRunActivity")
        self.assertEqual(len(re.findall(r"\bnew QrView\(", first_run)), 1)
        self.assertEqual(re.findall(r"\.setText\(([^)]*)\)", first_run.split("static QrView appCode(", 1)[1].split("\n    }", 1)[0]), ["Wording.APP_PAGE"])
        typing = sorted(path.stem for path in self.SRC.glob("*.java") if "Wording.CODE_LABEL" in path.read_text(encoding="utf-8") and path.stem.endswith("Activity"))
        self.assertEqual(typing, ["ScanActivity"])


class SavedThroughMediaStore(unittest.TestCase):
    """acp_files_open's Save check: a row published by this save, and its bytes."""

    def device(self, listings):
        dev = FakeDevice([screen()])
        answers = list(listings)

        def adb(*args, timeout=60):
            answer = answers.pop(0) if len(answers) > 1 else answers[0]
            return answer if isinstance(answer, tuple) else (0, answer)

        dev.adb = adb
        return dev

    ROW = "Row: {n} _id={i}, _display_name={name}, relative_path={where}"

    def test_a_failed_or_unreadable_baseline_query_is_an_error_not_an_empty_collection(self):
        for answer in ((1, "adb: error"), (0, "Error while accessing provider:media"), (0, "garbage with no rows"), (255, "")):
            with self.assertRaises(RuntimeError, msg=str(answer)):
                pct.media_rows(self.device([answer]), "content://x")
        self.assertEqual(pct.media_rows(self.device([(0, "No result found.")]), "content://x"), {})
        self.assertEqual(pct.media_rows(self.device([(0, "")]), "content://x"), {})

    def test_the_folder_must_be_the_exact_relative_dir_and_a_mismatch_reports_lengths_and_hashes_only(self):
        sibling = self.device([self.ROW.format(n=0, i=3, name="chart.png", where="Pictures/Sminarium-old/")])
        with mock.patch.object(pct, "content_bytes", return_value=b"PNGDATA"):
            self.assertFalse(pct.saved_fresh(sibling, "content://x", "chart.png", "Pictures/Sminarium", set(), b"PNGDATA", timeout=0)[1], "a sibling folder")
        inside = self.device([self.ROW.format(n=0, i=3, name="chart.png", where="Pictures/Sminarium/sub/")])
        with mock.patch.object(pct, "content_bytes", return_value=b"PNGDATA"):
            self.assertFalse(pct.saved_fresh(inside, "content://x", "chart.png", "Pictures/Sminarium", set(), b"PNGDATA", timeout=0)[1], "a folder inside it")
        exact = self.device([self.ROW.format(n=0, i=3, name="chart.png", where="Pictures/Sminarium/")])
        with mock.patch.object(pct, "content_bytes", return_value=b"SECRETSTUFF"):
            detail, ok = pct.saved_fresh(exact, "content://x", "chart.png", "Pictures/Sminarium", set(), b"PNGDATA", timeout=0)
        self.assertFalse(ok)
        self.assertNotIn("SECRET", detail)
        self.assertIn("11 bytes", detail)
        self.assertIn(hashlib.sha256(b"SECRETSTUFF").hexdigest()[:16], detail)

    def test_a_row_of_an_earlier_run_does_not_count(self):
        old = self.ROW.format(n=0, i=7, name="chart.png", where="Pictures/Sminarium/")
        dev = self.device([old])
        before = set(pct.media_rows(dev, "content://x"))
        self.assertEqual(before, {"7"})
        with mock.patch.object(pct, "content_bytes", return_value=b"PNGDATA"):
            detail, ok = pct.saved_fresh(dev, "content://x", "chart.png", "Pictures/Sminarium", before, b"PNGDATA", timeout=0)
        self.assertFalse(ok, detail)

    def test_a_new_row_counts_only_when_its_bytes_are_the_fixtures(self):
        listing = "\n".join([self.ROW.format(n=0, i=7, name="chart.png", where="Pictures/Sminarium/"), self.ROW.format(n=1, i=9, name="chart (1).png", where="Pictures/Sminarium/")])
        dev = self.device([listing])
        with mock.patch.object(pct, "content_bytes", return_value=b"PNGDATA"):
            detail, ok = pct.saved_fresh(dev, "content://x", "chart.png", "Pictures/Sminarium", {"7"}, b"PNGDATA", timeout=0)
            self.assertTrue(ok, detail)
            self.assertIn("row 9", detail)
        with mock.patch.object(pct, "content_bytes", return_value=b"OTHER"):
            self.assertFalse(pct.saved_fresh(dev, "content://x", "chart.png", "Pictures/Sminarium", {"7"}, b"PNGDATA", timeout=0)[1], "wrong bytes")
        with mock.patch.object(pct, "content_bytes", return_value=None):
            self.assertFalse(pct.saved_fresh(dev, "content://x", "chart.png", "Pictures/Sminarium", {"7"}, b"PNGDATA", timeout=0)[1], "unreadable")
        elsewhere = self.device([self.ROW.format(n=0, i=11, name="chart.png", where="DCIM/")])
        with mock.patch.object(pct, "content_bytes", return_value=b"PNGDATA"):
            self.assertFalse(pct.saved_fresh(elsewhere, "content://x", "chart.png", "Pictures/Sminarium", set(), b"PNGDATA", timeout=0)[1], "another folder")


class MainFake(pct.Device):
    """A phone for main() and the cleanup: no adb. `pm path`, `run-as ls` and `pm clear` act on a state; every command is recorded (in `log`, also the host's)."""
    PKG = "com.vokativ.phoneagent.authlab"

    PAIRING = "./no_backup/phonelink/pairing.json"

    def __init__(self, serial="PHONE123", installed=True, prefs=(), nobackup=(), files=(), de=(), runas=True, stuck=False, log=None, emulator=False, writable=True, admitted=True, pairing=None, owned=None):
        super().__init__(serial, self.PKG)
        self.installed, self.prefs, self.nobackup, self.files, self.runas, self.stuck = installed, list(prefs), list(nobackup), list(files), runas, stuck
        self.de = list(de)  # names under the device-protected directory, relative to it
        self.pairing = pairing  # the device pin the app's pairing record names, or None when it has no record
        self.owned_pin = owned  # the device pin of the host this run paired with (pair_with_host sets it)
        self.proof = []  # the device pins that shared_prefs/sign_in_proof.xml (listed in `prefs` as sign_in_proof.xml) is keyed by
        self.log = log if log is not None else []
        self.emulator = emulator
        self.writable = writable
        self.admitted = admitted
        self.sleep = lambda seconds: None

    def is_emulator(self):
        return self.emulator

    def adb(self, *args, timeout=60):
        command = args[-1] if args[:1] == ("shell",) else " ".join(args)
        self.log.append(command)
        if command.startswith("pm path"):
            return (0, f"package:/data/app/{self.PKG}\n") if self.installed else (1, "")
        if command.startswith("pm list packages"):
            return 0, (f"package:{self.PKG}\n" if self.installed else "")
        if command.startswith("pm clear"):
            return 1, "Failure [DELETE_FAILED_INTERNAL_ERROR]\n"  # ColorOS refuses it; nothing may rely on it
        if command.startswith(f"run-as {self.PKG} sh -c"):
            return (0, "") if self.runas and self.writable else (1, "")
        if command.startswith(f"run-as {self.PKG} cat no_backup/phonelink/pairing.json"):
            return (0, '{"version":1,"device_name":"T","device_pin":"%s","addresses":["127.0.0.1"]}' % self.pairing) if self.pairing is not None else (1, "cat: no_backup/phonelink/pairing.json: No such file or directory\n")
        if command.startswith(f"run-as {self.PKG} cat shared_prefs/sign_in_proof.xml"):
            if "sign_in_proof.xml" not in self.prefs:
                return 1, "cat: No such file or directory\n"
            return 0, "<map>\n" + "".join(f'    <boolean name="{pin}" value="true" />\n' for pin in self.proof) + "</map>\n"
        if command.startswith(f"run-as {self.PKG} rm -f "):
            if not self.stuck:
                target = shlex.split(command)[-1]
                de_root = f"/data/user_de/0/{self.PKG}/"
                if target.startswith(de_root):
                    self.de = [n for n in self.de if de_root + n != target]
                else:
                    if target == self.PAIRING:
                        self.pairing = None
                    self.prefs = [n for n in self.prefs if f"./shared_prefs/{n}" != target]
                    self.nobackup = [n for n in self.nobackup if f"./no_backup/{n}/x" != target]
                    self.files = [n for n in self.files if n != target]
            return 0, ""
        de_root = f"/data/user_de/0/{self.PKG}/"
        if command.startswith((f"run-as {self.PKG} find ./ -type f", f"run-as {self.PKG} find {de_root} -type f")):
            if not self.runas:
                return 1, f"run-as: package not debuggable: {self.PKG}\n"
            if de_root in command:
                names = [de_root + n for n in self.de]
            else:
                names = [f"./shared_prefs/{n}" for n in self.prefs] + [f"./no_backup/{n}/x" for n in self.nobackup] + list(self.files) + ([self.PAIRING] if self.pairing is not None else [])
            return 0, "".join(name + "\n" for name in names)
        return 0, ""

    def clear_clipboard(self):
        self.log.append("clear_clipboard")

    def wake(self):
        self.log.append("wake")

    def launch(self, activity, **extras):
        self.log.append(f"launch {activity} {extras}")


CHANGING = ("keyevent", "am start", "rm ", "pm clear", "clear_clipboard", "launch", "wake", "force-stop", "input ")


class MainAdmission(unittest.TestCase):
    """main(): a run on a physical phone starts only on an app with no state, and a refused one touches nothing (critical review of #178)."""

    def run_main(self, dev, scenarios, ran=None, body=None):
        ran = ran if ran is not None else []
        probe = lambda run: (ran.append(run.scenario), body(run) if body else None)
        with mock.patch.object(pct, "Device", lambda serial, package: dev), mock.patch.dict(pct.SCENARIOS, {name: probe for name in scenarios or ("files_search_back",)}), \
                mock.patch.object(pct.runner_common, "resolve_output", lambda path: path), mock.patch.object(pct.runner_common, "reserve_new", lambda path: None), \
                mock.patch.object(pct.results_ledger, "append", return_value=None), mock.patch("builtins.open", mock.mock_open()), \
                mock.patch("sys.stderr", new_callable=__import__("io").StringIO) as err, mock.patch("sys.stdout", new_callable=__import__("io").StringIO):
            code = pct.main(["--serial", dev.serial, "--output", "out.jsonl"] + list(scenarios))
        return code, err.getvalue(), ran

    def changed(self, dev):
        return [line for line in dev.log if any(word in line for word in CHANGING)]

    def test_a_scenario_that_writes_to_shared_storage_is_refused_on_a_physical_phone_and_nothing_is_touched(self):
        dev = MainFake(installed=False)
        code, err, ran = self.run_main(dev, ["acp_attach"])
        self.assertEqual(code, 2)
        self.assertIn("emulators only", err)
        self.assertEqual(ran, [])
        self.assertEqual(self.changed(dev), [], dev.log)

    def test_the_default_set_is_refused_on_a_physical_phone(self):
        dev = MainFake(installed=False)
        code, err, ran = self.run_main(dev, [])
        self.assertEqual((code, ran), (2, []))
        self.assertEqual(self.changed(dev), [])

    def test_a_phone_that_holds_state_is_refused_without_resetting_its_onboarding(self):
        for state in ({"prefs": ["phone_client.xml"]}, {"nobackup": ["phonelink"]}, {"nobackup": ["pairing"]}):
            dev = MainFake(installed=True, **state)
            code, err, ran = self.run_main(dev, ["files_search_back"])
            self.assertEqual((code, ran), (2, []), state)
            self.assertIn("holds", err)
            self.assertEqual(self.changed(dev), [], f"{state}: no clipboard clear, no FirstRun reset, nothing: {dev.log}")

    def test_any_regular_file_outside_the_caches_is_state(self):
        for held in (["./files/codex/auth.json"], ["./databases/tasks.db"], ["./shared_prefs/x.xml"], ["./no_backup/phonelink/pairing.json"], ["./files/a", "./cache/b"]):
            dev = MainFake(installed=True, files=held)
            self.assertTrue(pct.app_state(dev).startswith("holds"), held)
            code, err, ran = self.run_main(dev, ["files_search_back"])
            self.assertEqual((code, ran), (2, []), held)
            self.assertEqual(self.changed(dev), [], held)

    def test_an_empty_app_or_one_with_only_cache_files_is_admitted(self):
        for files in ([], ["./cache/image_manager/x", "./code_cache/com.x/y.dex"]):
            dev = MainFake(installed=True, files=files)
            self.assertEqual(pct.app_state(dev), "empty", files)
            self.assertEqual(self.run_main(dev, ["files_search_back"])[0], 0)
        self.assertEqual(pct.app_state(MainFake(installed=False)), "absent")

    def test_an_answer_that_never_came_is_unknown_not_an_absent_package(self):
        for answers in ({"pm path": (-1, "")}, {"pm path": (1, "error: device offline")}, {"pm path": (255, "")}, {"pm path": (1, ""), "pm list": (-1, "")}, {"pm path": (1, ""), "pm list": (1, "")},
                        {"pm path": (1, ""), "pm list": (0, "package:com.vokativ.phoneagent.authlab\n")}):
            dev = MainFake(installed=False, admitted=False)
            real = dev.adb
            dev.adb = lambda *args, timeout=60, real=real, answers=answers: (answers["pm path"] if args[-1].startswith("pm path") else answers["pm list"]
                                                                             if args[-1].startswith("pm list") and "pm list" in answers else real(*args, timeout=timeout))
            self.assertIsNone(pct.app_state(dev), answers)
            self.assertIn("cannot tell", pct.admission(dev, ["files_search_back"]))
            self.assertFalse(dev.admitted)
            self.assertFalse(any(line.startswith("run-as") and " rm " in line for line in dev.log))

    def test_a_timed_out_preflight_never_leads_to_a_wipe_in_main(self):
        dev = MainFake(installed=True, admitted=False)
        real = dev.adb
        dev.adb = lambda *args, timeout=60: (-1, "") if args[-1].startswith("pm path") else real(*args, timeout=timeout)
        code, err, ran = self.run_main(dev, ["files_search_back"])
        self.assertEqual((code, ran), (2, []))
        self.assertEqual(self.changed(dev), [])

    def test_a_phone_that_is_not_installed_or_cannot_be_cleaned_is_refused_before_anything(self):
        for dev, word in ((MainFake(installed=False, admitted=False), "not installed"), (MainFake(installed=True, writable=False, admitted=False), "cannot be cleaned")):
            code, err, ran = self.run_main(dev, ["files_search_back"])
            self.assertEqual((code, ran), (2, []))
            self.assertIn(word, err)
            self.assertEqual(self.changed(dev), [])
            self.assertFalse(dev.admitted)

    def test_a_device_that_admission_did_not_admit_is_never_cleared(self):
        dev = MainFake(installed=True, prefs=["x.xml"], admitted=False)
        with self.assertRaisesRegex(RuntimeError, "not admitted"):
            pct.clear_app(dev)
        self.assertEqual(dev.prefs, ["x.xml"])
        self.assertFalse(any(" rm " in line or "pm clear" in line for line in dev.log))

    def test_state_in_device_protected_storage_alone_is_state(self):
        for held in (["shared_prefs/alwayson.xml"], ["files/vault/v"], ["cache/x", "files/linuxmode.json"]):
            dev = MainFake(installed=True, de=held)
            self.assertTrue(pct.app_state(dev).startswith("holds"), held)
        self.assertEqual(pct.app_state(MainFake(installed=True, de=["cache/x", "code_cache/y"])), "empty")

    def test_an_unreadable_listing_is_refused(self):
        for answer in ((1, "find: ./x: Permission denied"), (0, "garbage without a path"), (255, "")):
            dev = MainFake(installed=True)
            real = dev.adb
            dev.adb = lambda *args, timeout=60, real=real, answer=answer: answer if "find" in args[-1] else real(*args, timeout=timeout)
            self.assertIsNone(pct.app_state(dev), answer)
            self.assertIn("cannot tell", pct.admission(dev, ["files_search_back"]))

    def test_a_phone_whose_state_cannot_be_read_is_refused(self):
        dev = MainFake(installed=True, runas=False)
        code, err, ran = self.run_main(dev, ["files_search_back"])
        self.assertEqual((code, ran), (2, []))
        self.assertIn("cannot tell", err)
        self.assertEqual(self.changed(dev), [])

    def test_an_app_that_holds_no_state_is_admitted_and_ends_empty_without_pm_clear_or_emulator_teardown(self):
        for dev in (MainFake(installed=True, admitted=False),):
            ran = []
            code, err, _ = self.run_main(dev, ["files_search_back"], ran, body=lambda run: (setattr(dev, "pairing", "RUNPIN"), setattr(dev, "owned_pin", "RUNPIN")))
            self.assertEqual((code, ran), (0, ["files_search_back"]), err)
            self.assertIsNone(dev.pairing, "the run's own pairing record is gone: the app is as it was found")
            self.assertTrue(any(" rm -f " in line for line in dev.log))
            self.assertFalse(any(line.startswith("pm clear") for line in dev.log), "no pm clear: ColorOS refuses it and it erases more than the run made")
            self.assertFalse(any(line.startswith("launch") or line == "clear_clipboard" for line in dev.log), "the emulator's teardown does not run on a phone: " + str(dev.log))

    def test_the_owners_files_that_a_matching_pairing_does_not_prove_are_left_and_fail_the_run(self):
        """A matching pairing authorizes the pairing record alone (re-review of #184, round 3): the owner's role preferences, made after admission, stay, and the run is FAILED."""
        dev = MainFake(installed=True, admitted=False)
        code, err, _ = self.run_main(dev, ["files_search_back"], body=lambda run: (setattr(dev, "prefs", ["role.xml"]), setattr(dev, "nobackup", ["owner"]), setattr(dev, "pairing", "RUNPIN"), setattr(dev, "owned_pin", "RUNPIN")))
        self.assertEqual(code, 1)
        self.assertIn("left for manual cleanup: ./shared_prefs/role.xml, ./no_backup/owner/x", err)
        self.assertEqual((dev.prefs, dev.nobackup), (["role.xml"], ["owner"]))
        self.assertIsNone(dev.pairing, "only the pairing record of this run's host went")
        removed = [line for line in dev.log if " rm " in line]
        self.assertEqual(len(removed), 1, removed)
        self.assertIn("pairing.json", removed[0])

    def test_the_probes_own_sign_in_proof_is_removed_with_its_pairing_and_a_foreign_one_is_left(self):
        """The scripted host reports Codex signed in, so the app writes shared_prefs/sign_in_proof.xml keyed by the run's host pin (PhoneActivity.signInWorked): that file is this run's and
        goes with the pairing record; a proof that also names another pin, or only another pin, is the owner's and is left, failing the run."""
        def body(proof):
            return lambda run: (setattr(dev, "prefs", ["sign_in_proof.xml"]), setattr(dev, "proof", proof), setattr(dev, "pairing", "RUNPIN"), setattr(dev, "owned_pin", "RUNPIN"))
        dev = MainFake(installed=True, admitted=False)
        code, err, _ = self.run_main(dev, ["files_search_back"], body=body(["RUNPIN"]))
        self.assertEqual((code, dev.prefs, dev.pairing), (0, [], None), err)
        for proof in (["RUNPIN", "OWNERS"], ["OWNERS"]):
            dev = MainFake(installed=True, admitted=False)
            code, err, _ = self.run_main(dev, ["files_search_back"], body=body(proof))
            self.assertEqual((code, dev.prefs), (1, ["sign_in_proof.xml"]), proof)
            self.assertIn("left for manual cleanup: ./shared_prefs/sign_in_proof.xml", err)

    def test_a_phone_that_cannot_be_returned_to_no_state_fails_the_run(self):
        dev = MainFake(installed=True, stuck=True, admitted=False)
        code, err, _ = self.run_main(dev, ["files_search_back"], body=lambda run: (setattr(dev, "prefs", ["phone_client.xml"]), setattr(dev, "pairing", "RUNPIN"), setattr(dev, "owned_pin", "RUNPIN")))
        self.assertEqual(code, 1)
        self.assertIn("FAILED to leave the phone as it was found", err)

    def test_a_pairing_the_owner_made_after_admission_is_never_deleted(self):
        """An empty preflight is not ownership of later state (re-review of #184): the owner pairs the app after admission, the probe fails; nothing is deleted, the run fails."""
        dev = MainFake(installed=True, admitted=False)

        def owner_pairs(run):
            dev.prefs, dev.pairing, dev.owned_pin = ["phone_client.xml"], "OWNERS-DEVICE", "PIN-OF-THIS-RUNS-HOST"
            raise RuntimeError("adb reverse failed")
        code, err, _ = self.run_main(dev, ["files_search_back"], body=owner_pairs)
        self.assertEqual(code, 1)
        self.assertIn("left for manual cleanup", err)
        self.assertEqual((dev.prefs, dev.pairing), (["phone_client.xml"], "OWNERS-DEVICE"), "the owner's state is untouched")
        self.assertFalse(any(" rm " in line or "pm clear" in line for line in dev.log), str(dev.log))

    def test_an_emulator_keeps_its_teardown_and_is_never_cleared(self):
        dev = MainFake(serial="emulator-5554", installed=True, prefs=["phone_client.xml"], emulator=True)
        code, err, ran = self.run_main(dev, ["acp_attach"])
        self.assertEqual((code, ran), (0, ["acp_attach"]), err)
        self.assertIn("clear_clipboard", dev.log)
        self.assertTrue(any(line.startswith("launch FirstRunActivity") for line in dev.log))
        self.assertFalse(any(line.startswith("pm clear") for line in dev.log))

    def test_the_option_that_replaced_pairings_is_gone(self):
        with self.assertRaises(SystemExit):
            with mock.patch("sys.stderr", new_callable=__import__("io").StringIO):
                pct.main(["--serial", "x", "--output", "o", "--allow-replace-pairing", "files_search_back"])
        self.assertFalse(hasattr(pct, "holds_pairing") or hasattr(pct, "unpair_created"))

    def test_input_shown_is_true_false_or_unknown(self):
        def shown(code, out):
            dev = MainFake()
            dev.adb = lambda *args, timeout=60: (code, out)
            return pct.input_shown(dev)
        self.assertIs(shown(0, "  mInputShown=true\n"), True)
        self.assertIs(shown(0, "  mInputShown=false\n"), False)
        self.assertIsNone(shown(0, ""), "no field: unknown, not a closed keyboard")
        self.assertIsNone(shown(-1, ""), "a timeout")
        self.assertIsNone(shown(1, "error: closed"))
        self.assertIsNone(shown(1, "  mInputShown=false\n"), "a failed dump that holds a valid-looking field")
        self.assertIsNone(shown(255, "  mInputShown=true\n"))
        self.assertIsNone(shown(0, "  mInputShown=true\n  mInputShown=false\n"), "fields that disagree")
        self.assertIs(shown(0, "  mInputShown=false\n  mInputShown=false\n"), False)

    def test_the_dump_is_read_alone_not_through_a_pipe(self):
        seen = []
        dev = MainFake()
        dev.adb = lambda *args, timeout=60: (seen.append(args), (0, "mInputShown=true\n"))[1]
        pct.input_shown(dev)
        self.assertEqual(seen, [("shell", "dumpsys input_method")])

    def test_an_unreadable_keyboard_state_fails_the_row(self):
        run = pct.Run(MainFake(), pct.load_all_wording(), wait=0)
        with mock.patch.object(pct, "input_shown", return_value=None):
            with self.assertRaises(pct.Check):
                pct.keyboard_state(run, "after Back")
        self.assertFalse(run.checks[-1]["ok"])


class PairingWithTheHost(unittest.TestCase):
    """pair_with_host: an emulator types 10.0.2.2, a real device on USB types its own 127.0.0.1 and gets `adb reverse` of the listener's port and the offer's two
    ports (the host removes them again when it closes). The host and the screens are made up; no adb."""

    PORTS = {"listener": 9000, "pairing": 9001, "code": 9002}

    def pair(self, emulator):
        import acp_emulator_host
        words = pct.load_all_wording()
        address = "127.0.0.1" if not emulator else "10.0.2.2"
        items = [(words["SCAN_OR_TYPE"], "", True), (words["TYPE_ADDRESS"], "", True), (words["ADDRESS_HINT"], "", False), (f"{address}:9002", "", False),
                 ("", words["CODE_FIELD"] + ", 0 of 6 entered", False), ("Paired with Tablet", "", False), ("", words["STATE_CONNECTED"], False)]
        nodes = "".join(f'<node text="{text}" content-desc="{desc}" clickable="{str(button).lower()}" bounds="[0,{i * 100}][500,{i * 100 + 90}]" />'
                        for i, (text, desc, button) in enumerate(items))
        dev = FakeDevice([f"<hierarchy>{nodes}</hierarchy>"])
        dev.is_emulator = lambda: emulator
        dev.shell = lambda command, timeout=60: (dev.log.append(command), "ls: no_backup/phonelink/pairing.json: No such file or directory" if " ls " in command else "")[1]
        host = mock.MagicMock(port=self.PORTS["listener"], pairing_port=self.PORTS["pairing"], info={"pin": "PIN-OF-THIS-HOST"})
        host.short_offer.return_value = ("482 913", self.PORTS["code"])
        run = pct.Run(dev, words, wait=0)
        run.scenario = "files_search_back"
        self.run_made = run
        with mock.patch.object(acp_emulator_host, "Host", return_value=host) as made, mock.patch.object(pct, "type_secret"):
            self.assertIs(pct.pair_with_host(run), host)
        return dev, host, made

    def test_a_real_device_types_its_own_loopback_and_reverses_the_ports(self):
        dev, host, made = self.pair(emulator=False)
        self.assertEqual(made.call_args.kwargs["addresses"], ("127.0.0.1",))
        self.assertEqual(host.reverse.call_args_list, [mock.call("fake", 9000), mock.call("fake", 9001, 9002)])
        self.assertIn("input text '127.0.0.1:9002'", dev.log)

    def test_a_real_device_remembers_the_pin_of_the_host_this_run_paired_with_and_an_emulator_none(self):
        self.assertEqual(self.pair(emulator=False)[0].owned_pin, "PIN-OF-THIS-HOST")
        self.assertIsNone(self.pair(emulator=True)[0].owned_pin)

    def test_an_emulator_keeps_the_host_alias_and_reverses_nothing(self):
        dev, host, made = self.pair(emulator=True)
        self.assertEqual(made.call_args.kwargs["addresses"], ("10.0.2.2",))
        host.reverse.assert_not_called()
        self.assertIn("input text '10.0.2.2:9002'", dev.log)

    def bare_host(self):
        import acp_emulator_host
        host = object.__new__(acp_emulator_host.Host)
        host.reversed, host.cleanup_failures, host.listener, host.server, host.agentd = [], [], None, mock.MagicMock(), mock.MagicMock()
        return host

    def test_the_host_removes_the_mappings_it_made(self):
        import acp_emulator_host
        host = self.bare_host()
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        with mock.patch.object(acp_emulator_host.subprocess, "run", run):
            host.reverse("ZH49", 9000, 9001)
            host.close()
        self.assertEqual(calls, [["adb", "-s", "ZH49", "reverse", "--no-rebind", "tcp:9000", "tcp:9000"], ["adb", "-s", "ZH49", "reverse", "--no-rebind", "tcp:9001", "tcp:9001"],
                                 ["adb", "-s", "ZH49", "reverse", "--remove", "tcp:9000"], ["adb", "-s", "ZH49", "reverse", "--remove", "tcp:9001"]])
        self.assertEqual(host.reversed, [])

    def test_a_mapping_that_exists_is_neither_replaced_nor_recorded_nor_removed(self):
        import acp_emulator_host
        host = self.bare_host()
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            taken = command[-1] == "tcp:9001"  # another workflow owns the device-side port 9001: --no-rebind refuses
            return types.SimpleNamespace(returncode=1 if taken else 0, stdout="", stderr="adb: error: cannot rebind" if taken else "")

        with mock.patch.object(acp_emulator_host.subprocess, "run", run):
            with self.assertRaisesRegex(RuntimeError, "9001.*left alone"):
                host.reverse("ZH49", 9000, 9001)
            self.assertEqual(host.reversed, [("ZH49", 9000)], "only the mapping this run acquired")
            host.close()
        self.assertEqual([c for c in calls if "--remove" in c], [["adb", "-s", "ZH49", "reverse", "--remove", "tcp:9000"]])

    def test_close_tries_every_removal_stops_the_host_and_reports_what_failed(self):
        import acp_emulator_host
        host = self.bare_host()
        host.reversed = [("ZH49", 9000), ("ZH49", 9001), ("ZH49", 9002)]
        listener, server, agentd = mock.MagicMock(), host.server, host.agentd
        listener.poll.return_value = None
        host.listener = listener
        calls = []

        def run(command, **kwargs):
            calls.append(command[-1])
            if command[-1] == "tcp:9000":
                raise subprocess.TimeoutExpired(command, 30)
            if command[-1] == "tcp:9001":
                return types.SimpleNamespace(returncode=1, stdout="", stderr="no such reverse")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        with mock.patch.object(acp_emulator_host.subprocess, "run", run):
            with self.assertRaises(RuntimeError) as caught:
                host.close()
        self.assertEqual(calls, ["tcp:9000", "tcp:9001", "tcp:9002"], "a failed removal does not stop the others")
        self.assertIn("9000", str(caught.exception))
        self.assertIn("9001", str(caught.exception))
        self.assertEqual(len(host.cleanup_failures), 2)
        listener.kill.assert_called_once()
        server.close.assert_called_once()
        agentd.close.assert_called_once()

    def test_only_files_search_back_is_served_to_a_real_device(self):
        import acp_emulator_host
        self.assertEqual(pct.REAL_DEVICE_SCENARIOS, ("files_search_back",))
        dev = FakeDevice([screen()])
        dev.is_emulator = lambda: False
        run = pct.Run(dev, pct.load_all_wording(), wait=0)
        run.scenario = "acp_attach"
        with mock.patch.object(acp_emulator_host, "Host") as made:
            with self.assertRaisesRegex(RuntimeError, "emulators only"):
                pct.pair_with_host(run)
        made.assert_not_called()
        self.assertEqual(dev.log, [], "nothing was done to the device")

    def test_a_real_device_is_not_asked_to_delete_a_pairing_file(self):
        dev, host, made = self.pair(emulator=False)
        self.assertFalse(any("rm " in line for line in dev.log), "an admitted phone holds no state: " + str(dev.log))

    def test_the_end_of_a_run_clears_the_app_before_the_tunnels_come_down_and_checks_it(self):
        order = []
        dev = MainFake(installed=True, log=order, pairing="RUNPIN", owned="RUNPIN")
        run = pct.Run(dev, pct.load_all_wording(), wait=0)
        host = mock.MagicMock()
        host.close.side_effect = lambda: order.append("host.close")
        pct.end_host(run, host)
        self.assertFalse(any(line.startswith("pm clear") for line in order))
        first_rm = next(i for i, line in enumerate(order) if " rm -f " in line)
        self.assertLess(first_rm, order.index("host.close"))
        self.assertEqual(pct.app_state(dev), "empty")

    def test_files_left_behind_are_a_failed_row_naming_them_and_the_host_still_closes(self):
        dev = MainFake(installed=True, prefs=("phone_client.xml",), pairing="RUNPIN", owned="RUNPIN")
        run = pct.Run(dev, pct.load_all_wording(), wait=0)
        host = mock.MagicMock()
        with self.assertRaises(pct.Check):
            pct.end_host(run, host)
        host.close.assert_called_once()
        self.assertIn("left for manual cleanup: ./shared_prefs/phone_client.xml", run.checks[-1]["detail"])
        self.assertEqual(dev.prefs, ["phone_client.xml"])

    def test_an_app_that_cannot_be_cleared_is_a_failed_row_and_the_host_still_closes(self):
        dev = MainFake(installed=True, stuck=True, pairing="RUNPIN", owned="RUNPIN")
        run = pct.Run(dev, pct.load_all_wording(), wait=0)
        host = mock.MagicMock()
        with self.assertRaises(pct.Check):
            pct.end_host(run, host)
        host.close.assert_called_once()
        self.assertIn("left for manual cleanup: ./no_backup/phonelink/pairing.json", run.checks[-1]["detail"])

    def test_a_close_that_fails_is_a_failed_row_too(self):
        dev = MainFake(installed=False)
        run = pct.Run(dev, pct.load_all_wording(), wait=0)
        host = mock.MagicMock()
        host.close.side_effect = RuntimeError("adb reverse --remove tcp:9000 failed")
        with self.assertRaises(pct.Check):
            pct.end_host(run, host)
        self.assertIn("adb reverse --remove", run.checks[-1]["detail"])

    def test_pair_with_host_clears_the_app_when_setup_fails_part_way(self):
        import acp_emulator_host
        order = []
        dev = MainFake(installed=True, log=order)
        host = mock.MagicMock(port=9000, pairing_port=9001, info={"pin": "RUNPIN"})
        host.close.side_effect = lambda: order.append("host.close")
        run = pct.Run(dev, pct.load_all_wording(), wait=0)  # empty screens: the walk fails at its first tap, after the app made state
        run.scenario = "files_search_back"
        dev.dump = lambda: []
        with mock.patch.object(acp_emulator_host, "Host", return_value=host):
            with self.assertRaises(pct.Check):
                pct.pair_with_host(run)
        self.assertFalse(any(line.startswith("pm clear") for line in order))
        self.assertTrue(any("force-stop" in line for line in order))
        self.assertLess(max(i for i, line in enumerate(order) if "force-stop" in line), order.index("host.close"))

    def test_a_setup_that_fails_after_the_owner_paired_deletes_nothing_of_the_owner(self):
        """The owner pairs the app after admission, then USB reverse fails: pair_with_host's clean-up must not erase the owner's pairing and files (re-review of #184, P0)."""
        import acp_emulator_host
        dev = MainFake(installed=True, prefs=("phone_client.xml",), pairing="OWNERS-DEVICE")
        host = mock.MagicMock(port=9000, pairing_port=9001, info={"pin": "PIN-OF-THIS-RUNS-HOST"})
        host.reverse.side_effect = RuntimeError("adb reverse tcp:9000 failed")
        run = pct.Run(dev, pct.load_all_wording(), wait=0)
        run.scenario = "files_search_back"
        with mock.patch.object(acp_emulator_host, "Host", return_value=host):
            with self.assertRaisesRegex(RuntimeError, "adb reverse"):
                pct.pair_with_host(run)
        self.assertEqual((dev.prefs, dev.pairing), (["phone_client.xml"], "OWNERS-DEVICE"))
        self.assertFalse(any(" rm " in line or "pm clear" in line for line in dev.log), str(dev.log))
        self.assertTrue(any("left for manual cleanup" in note for note in run.notes), run.notes)
        host.close.assert_called_once()

    def test_only_the_pairing_record_of_this_runs_host_is_ever_removed(self):
        def cleared(**kwargs):
            dev = MainFake(installed=True, **kwargs)
            try:
                pct.clear_app(dev)
                return dev, None
            except RuntimeError as error:
                return dev, str(error)
        dev, error = cleared(pairing="MINE", owned="MINE")
        self.assertIsNone(error)
        self.assertIsNone(dev.pairing, "this run's pairing record goes")
        dev, error = cleared(prefs=("a.xml",), de=("files/vault/v",), files=("./files/x",), pairing="MINE", owned="MINE")
        self.assertIn("left for manual cleanup", error or "")
        self.assertIn("./shared_prefs/a.xml", error)
        self.assertIn("/data/user_de/0/com.vokativ.phoneagent.authlab/files/vault/v", error)
        self.assertEqual((dev.prefs, dev.de, dev.files, dev.pairing), (["a.xml"], ["files/vault/v"], ["./files/x"], None), "nothing but the pairing record went")
        self.assertEqual(len([line for line in dev.log if " rm " in line]), 1, dev.log)
        for kwargs, why in ((dict(prefs=("a.xml",), pairing="OTHER", owned="MINE"), "someone else's pairing"), (dict(prefs=("a.xml",), pairing="MINE"), "this run paired with no host"),
                            (dict(prefs=("a.xml",), owned="MINE"), "no pairing record, other files present"), (dict(files=("./files/x",), pairing="", owned=""), "an empty pin is no ownership"),
                            (dict(pairing="OTHER", owned="MINE"), "another pairing alone")):
            dev, error = cleared(**kwargs)
            self.assertIn("left for manual cleanup", error or "", why)
            self.assertFalse(any(" rm " in line for line in dev.log), why)
        dev, error = cleared()
        self.assertIsNone(error, "nothing outside the caches: nothing to delete, nothing to report")
        self.assertFalse(any(" rm " in line or " cat " in line for line in dev.log))

    def test_the_search_back_scenario_is_not_in_the_default_set(self):
        self.assertIn("files_search_back", pct.SCENARIOS)
        self.assertNotIn("files_search_back", pct.DEFAULT)


class LeavingTheChooser(unittest.TestCase):
    """leave_chooser: Android 17's share sheet can survive one Back (acp_files_open, 25 November 2026); Back is repeated until it is gone, and a sheet that stays is a failed check."""

    def run_with(self, still_up):
        backs, records = [], []
        run = types.SimpleNamespace(dev=types.SimpleNamespace(), record=lambda *a: records.append(a))
        answers = iter(still_up)
        with mock.patch.object(pct, "back", side_effect=lambda r: backs.append(1)), \
                mock.patch.object(pct, "system_chooser", side_effect=lambda dev, shown, timeout=15: next(answers, "ChooserActivity")):
            pct.leave_chooser(run)
        return len(backs), records

    def test_a_sheet_that_survives_one_back_gets_a_second(self):
        self.assertEqual(self.run_with(["com.android.intentresolver/.ChooserActivity", ""]), (2, []))

    def test_one_back_is_enough_when_the_sheet_closes(self):
        self.assertEqual(self.run_with([""]), (1, []))

    def test_a_sheet_that_never_closes_fails_the_check(self):
        count, records = self.run_with(["ChooserActivity"] * 5)
        self.assertEqual(count, 3)
        self.assertEqual([r[:2] for r in records], [("the system chooser closes on Back", False)])


class SixBoxesOfTheScanScreen(unittest.TestCase):
    """The scan screen's six boxes (owner's review, 27 November 2026): what the scenarios read from them without a digit on any dump, where the keyboard's top
    edge is read from, and that the source keeps the field masked and the page resizing for the keyboard."""

    SRC = pct.HERE / "src"
    WORDS = pct.load_all_wording()

    def field(self, typed):
        desc = self.WORDS["CODE_FIELD"] + f", {typed} of 6 entered"
        return f'<hierarchy><node class="android.widget.EditText" text="" content-desc="{desc}" clickable="true" bounds="[42,1500][1038,1647]" /></hierarchy>'

    def test_the_count_is_read_from_the_description_and_a_missing_field_is_none(self):
        for typed in range(7):
            run = pct.Run(FakeDevice([self.field(typed)]), self.WORDS, wait=0)
            self.assertEqual(pct.digits_in(run), typed)
        self.assertIsNone(pct.digits_in(pct.Run(FakeDevice([screen(("Paste the code", True))]), self.WORDS, wait=0)))

    def test_the_label_above_the_boxes_is_not_taken_for_the_field(self):
        label = f'<node text="{self.WORDS["CODE_LABEL"]}" content-desc="" clickable="false" bounds="[42,1435][1038,1484]" />'
        run = pct.Run(FakeDevice([f"<hierarchy>{label}</hierarchy>"]), self.WORDS, wait=0)
        self.assertIsNone(pct.digits_in(run))
        run = pct.Run(FakeDevice([self.field(3).replace("<hierarchy>", "<hierarchy>" + label)]), self.WORDS, wait=0)
        self.assertEqual(pct.code_field(run)["desc"], self.WORDS["CODE_FIELD"] + ", 3 of 6 entered")

    def test_expect_digits_waits_for_the_count_and_fails_on_the_wrong_one(self):
        run = pct.Run(FakeDevice([self.field(4), self.field(5)]), self.WORDS, wait=0)
        pct.expect_digits(run, 5, timeout=5)
        self.assertTrue(run.checks[-1]["ok"])
        run = pct.Run(FakeDevice([self.field(2)]), self.WORDS, wait=0)
        with self.assertRaises(pct.Check):
            pct.expect_digits(run, 6, timeout=0)
        self.assertEqual(run.checks[-1]["detail"], "they hold 2")

    ANDROID_17 = "        InsetsSource id=3 type=ime frame=[0,1517][1080,2400] visibleFrame=[0,1517][1080,2400] visible=true flags= sideHint=BOTTOM\n"
    ANDROID_11 = "      InsetsSource type=ITYPE_IME frame=[0,1100][720,1600] visible=true\n"
    HIDDEN = "        InsetsSource id=3 type=ime frame=[0,1517][1080,2400] visibleFrame=[0,1517][1080,2400] visible=false flags= sideHint=BOTTOM\n"

    def top(self, text, code=0):
        dev = FakeDevice([screen()])
        dev.adb = lambda *args, timeout=60: (code, text)
        return pct.keyboard_top(dev)

    def test_the_keyboards_top_edge_is_read_from_the_ime_insets_source(self):
        self.assertEqual(self.top("noise\n" + self.ANDROID_17 + "more\n"), 1517)
        self.assertEqual(self.top(self.ANDROID_11), 1100)
        self.assertEqual(self.top(self.ANDROID_17 + self.ANDROID_11), 1100, "the highest top is the keyboard's")
        self.assertIsNone(self.top(self.HIDDEN), "a keyboard that is not visible is none")
        self.assertIsNone(self.top("nothing about an input method\n"))
        self.assertIsNone(self.top(self.ANDROID_17, code=1), "a dump that failed says nothing")

    def test_a_label_below_the_keyboards_top_fails_the_check_and_one_above_passes(self):
        def run_with(bottom):
            node = f'<node text="The code has 6 digits" content-desc="" clickable="false" bounds="[0,1400][500,{bottom}]" />'
            run = pct.Run(FakeDevice([f"<hierarchy>{node}</hierarchy>"]), self.WORDS, wait=0)
            return run
        run = run_with(1500)
        with mock.patch.object(pct, "keyboard_top", return_value=1517):
            pct.entry_above_keyboard(run, "the sentence", "The code has 6 digits", timeout=0)
        self.assertTrue(run.checks[-1]["ok"])
        run = run_with(1600)
        with mock.patch.object(pct, "keyboard_top", return_value=1517), self.assertRaises(pct.Check):
            pct.entry_above_keyboard(run, "the sentence", "The code has 6 digits", timeout=0)
        self.assertIn("below the keyboard's top 1517", run.checks[-1]["detail"])
        run = run_with(1500)
        with mock.patch.object(pct, "keyboard_top", return_value=None), self.assertRaises(pct.Check):
            pct.entry_above_keyboard(run, "the sentence", "The code has 6 digits", timeout=0)
        self.assertIn("no keyboard frame", run.checks[-1]["detail"], "no keyboard at all is not 'above' it")

    def test_the_field_is_masked_takes_the_number_keypad_and_the_page_resizes_for_the_keyboard(self):
        text = (self.SRC / "ScanActivity.java").read_text(encoding="utf-8")
        self.assertIn("InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_VARIATION_PASSWORD", text)  # the keypad, and a password-class field for keyboards that learn
        self.assertIn("new AlwaysMasked()", text)  # its text is masked, always: a dump holds no digit
        self.assertNotIn("PasswordTransformationMethod", text, "that one shows the last digit for a moment when Show passwords is on")
        self.assertIn("IME_FLAG_NO_EXTRACT_UI", text)  # no full-screen keyboard on its side
        self.assertNotIn("USE_CODE", text, "no confirm button: the sixth digit sends the code")
        manifest = (pct.HERE / "AndroidManifest.xml").read_text(encoding="utf-8")
        self.assertRegex(manifest, r'<activity android:name="\.ScanActivity"[^>]*android:windowSoftInputMode="adjustResize\|stateHidden"')

    def test_the_description_counts_the_digits_and_holds_none(self):
        wording = (self.SRC / "Wording.java").read_text(encoding="utf-8")
        self.assertIn('static String codeProgress(int typed) { return CODE_FIELD + ", " + typed + " of 6 entered"; }', wording)


class BrowserScenarios(unittest.TestCase):
    """What the browser scenarios look up exists, and where they tap lands on the picture."""

    def test_every_acp_word_the_scenarios_look_up_exists(self):
        source = (LAB / "phone_client_test.py").read_text(encoding="utf-8")
        used = set(re.findall(r'\baw\["(BROWSER_[A-Z_]+)"\]', source))  # the other scenarios' `aw` is sometimes the Away wording
        self.assertTrue({"BROWSER_WATCH", "BROWSER_PICTURE", "BROWSER_TAKE", "BROWSER_GIVE", "BROWSER_MINE", "BROWSER_OPEN", "BROWSER_HINT_TAP", "BROWSER_TYPE_DESCRIPTION",
                         "BROWSER_PASSWORD_BLOCKED", "BROWSER_WAITING", "BROWSER_KEY_ENTER"} <= used)
        self.assertEqual(sorted(used - set(pct.load_wording(LAB / "src" / "AcpWording.java"))), [])

    def test_they_run_on_emulators_only_and_not_by_default(self):
        for name in ("acp_browser_live", "acp_browser_takeover"):
            self.assertIn(name, pct.OPT_IN)
            self.assertNotIn(name, pct.DEFAULT)
            self.assertNotIn(name, pct.REAL_DEVICE_SCENARIOS, "they hold and drive a page on the host: never the owner's tablet")

    def test_a_tap_lands_on_the_picture_not_on_a_band(self):
        # the fake host's pictures are 780x1688: fitted whole and centred in the view
        tall = {"bounds": (0, 100, 400, 900)}
        x, y = pct.browser_point(tall, 0.5, 0.5)
        self.assertAlmostEqual(x, 200, delta=1)
        self.assertAlmostEqual(y, 500, delta=1)
        narrow = {"bounds": (0, 0, 200, 800)}  # a band above and below
        x, y = pct.browser_point(narrow, 0.5, 0.0)
        self.assertAlmostEqual(x, 100, delta=1)
        self.assertTrue(180 <= y <= 187, y)
        self.assertAlmostEqual(pct.browser_point(narrow, 0.5, 0.5)[1], 400, delta=1)
        wide = {"bounds": (0, 0, 1000, 800)}  # bands left and right: the picture is 369.7 wide
        self.assertTrue(pct.browser_point(wide, 0.0, 0.5)[0] in range(314, 317), pct.browser_point(wide, 0.0, 0.5))



class LabFake(pct.Device):
    """The OPPO with the client test copy (D104): no adb. Settings, the copy's files and `pm uninstall` act on a state; every command is recorded."""

    def __init__(self, serial=pct.OPPO_SERIAL, package=pct.CLIENT_PACKAGE, installed=True, files=("files", "no_backup", "shared_prefs"), de=("shared_prefs",),
                 settings=None, writable=True, stuck=False, uninstall="Success"):
        super().__init__(serial, package)
        self.installed, self.files, self.de, self.writable, self.stuck, self.uninstall = installed, list(files), list(de), writable, stuck, uninstall
        self.settings = dict(settings if settings is not None else {("system", "accelerometer_rotation"): "1", ("system", "user_rotation"): "0"})
        self.log, self.sleep = [], (lambda seconds: None)

    def is_emulator(self):
        return False

    def adb(self, *args, timeout=60):
        command = args[-1] if args[:1] == ("shell",) else " ".join(args)
        self.log.append(command)
        pkg, de = self.package, f"/data/user_de/0/{self.package}"
        words = shlex.split(command)
        if command.startswith("pm path"):
            return (0, f"package:/data/app/{pkg}\n") if self.installed else (1, "")
        if command.startswith("pm uninstall"):
            if words[-1] == pkg and self.uninstall == "Success":
                self.installed = False
            return 0, self.uninstall + "\n"
        if command.startswith(f"run-as {pkg} sh -c"):
            return (0, "") if self.writable else (1, "")
        if command.startswith(f"run-as {pkg} ls -a "):
            names = self.de if words[-1] == de else ["lib", "cache", "code_cache"] + self.files
            return 0, "\n".join([".", ".."] + names) + "\n"
        if command.startswith(f"run-as {pkg} rm -rf ") and not self.stuck:
            for target in words[4:]:
                root, name = target.rsplit("/", 1)
                if root == de:
                    self.de = [n for n in self.de if n != name]
                else:
                    self.files = [n for n in self.files if n != name]
            return 0, ""
        if command.startswith((f"run-as {pkg} find ./ -type f", f"run-as {pkg} find {de}/ -type f")):
            names = [f"{de}/{n}/x" for n in self.de] if de in command else [f"./{n}/x" for n in self.files] + ["./cache/y"]
            return 0, "".join(name + "\n" for name in names)
        if words[:2] == ["settings", "get"]:
            return 0, self.settings.get((words[2], words[3]), "null") + "\n"
        if words[:2] == ["settings", "put"]:
            self.settings[(words[2], words[3])] = words[4]
            return 0, ""
        if words[:2] == ["settings", "delete"]:
            self.settings.pop((words[2], words[3]), None)
            return 0, ""
        return 0, ""

    def wake(self):
        self.log.append("wake")


LOCKED = {"TABLET_LOCK_HELD": "1", "TABLET_SERIAL": pct.OPPO_SERIAL}


class LabClient(unittest.TestCase):
    """D104: the OPPO runs the client test copy under its own lock, empties it first, puts its settings back and uninstalls it at the end; nothing else is ever
    emptied or uninstalled, and the emulator track's scenarios are refused there."""

    def run_main(self, dev, scenarios, environ=LOCKED, body=None):
        ran, rows = [], []
        probe = lambda run: (ran.append(run.scenario), body(run) if body else None)
        with mock.patch.object(pct, "Device", lambda serial, package: dev), mock.patch.dict(pct.SCENARIOS, {name: probe for name in scenarios or pct.DEFAULT}), \
                mock.patch.dict(pct.os.environ, environ, clear=False), mock.patch.object(pct.signal, "signal"), \
                mock.patch.object(pct.runner_common, "resolve_output", lambda path: path), mock.patch.object(pct.runner_common, "reserve_new", lambda path: None), \
                mock.patch.object(pct.results_ledger, "append", side_effect=lambda **row: rows.append(row)), mock.patch("builtins.open", mock.mock_open()), \
                mock.patch.object(pct, "load_all_wording", return_value={}), \
                mock.patch("sys.stderr", new_callable=__import__("io").StringIO) as err, mock.patch("sys.stdout", new_callable=__import__("io").StringIO):
            if not environ:
                for key in LOCKED:
                    pct.os.environ.pop(key, None)
            code = pct.main(["--serial", dev.serial, "--package", dev.package, "--output", "out.jsonl"] + list(scenarios))
        return code, err.getvalue(), ran, rows

    def test_a_run_empties_the_copy_first_and_uninstalls_it_at_the_end(self):
        dev = LabFake()
        code, err, ran, rows = self.run_main(dev, ["acp_direct", "files_search_back"])
        self.assertEqual((code, ran), (0, ["acp_direct", "files_search_back"]), err)
        self.assertEqual((dev.files, dev.de), ([], []))
        self.assertFalse(dev.installed)
        uninstalls = [line for line in dev.log if line.startswith("pm uninstall")]
        self.assertEqual(uninstalls, [f"pm uninstall {pct.CLIENT_PACKAGE}"])
        self.assertLess(max(i for i, line in enumerate(dev.log) if " rm -rf " in line), dev.log.index(uninstalls[0]))

    def test_the_default_set_leaves_out_the_emulator_track_and_writes_an_oppo_row(self):
        dev = LabFake()
        code, err, ran, rows = self.run_main(dev, [])
        self.assertEqual(code, 0, err)
        self.assertEqual(ran, [name for name in pct.DEFAULT if name not in pct.NOT_ON_LAB_DEVICE])
        self.assertTrue(set(pct.EMULATOR_ONLY) <= set(pct.NOT_ON_LAB_DEVICE))
        self.assertEqual([row["backend"] for row in rows], ["oppo"])

    def test_an_unsupported_scenario_is_no_pass_on_the_lab_client(self):
        # review of #222: on the OPPO, a check that could not run (signin_claude without clipboard access) leaves the "all" row FAIL, never PASS
        dev = LabFake()
        code, err, ran, rows = self.run_main(dev, [], body=lambda run: run.record("the sentinel can be put on the clipboard", False, "UNSUPPORTED"))
        self.assertEqual(code, 1, err)
        self.assertEqual([(row["backend"], row["result"]) for row in rows], [("oppo", "FAIL")])

    def test_a_scenario_of_the_emulator_track_is_refused_with_its_reason_and_nothing_is_touched(self):
        for name in pct.NOT_ON_LAB_DEVICE:
            dev = LabFake()
            code, err, ran, rows = self.run_main(dev, [name])
            self.assertEqual((code, ran), (2, []), name)
            self.assertIn("emulator track", err)
            self.assertEqual([line for line in dev.log if not line.startswith(("pm path", "settings get"))], [], dev.log)
            self.assertTrue(dev.installed)

    def test_without_the_lock_or_on_another_serial_nothing_runs(self):
        for dev, environ, word in ((LabFake(), {}, "under its lock"), (LabFake(), {"TABLET_LOCK_HELD": "1", "TABLET_SERIAL": "TABLETSERIAL01"}, "under its lock"),
                                   (LabFake(serial="PERSONAL1"), {"TABLET_LOCK_HELD": "1", "TABLET_SERIAL": "PERSONAL1"}, "not a lab client"),
                                   (LabFake(installed=False), LOCKED, "not installed"), (LabFake(writable=False), LOCKED, "run-as cannot write")):
            code, err, ran, rows = self.run_main(dev, ["acp_direct"], environ=environ)
            self.assertEqual((code, ran), (2, []), word)
            self.assertIn(word, err)
            self.assertFalse(any(line.startswith(("pm uninstall", "run-as")) and " rm " in line or line.startswith("pm uninstall") for line in dev.log), dev.log)

    def test_another_package_is_never_emptied_or_uninstalled(self):
        for package in (pct.PACKAGE, "com.vokativ.phoneagent.authlab.fixture", "com.vulcanusholdings.phoneisenough"):
            dev = LabFake(package=package)
            dev.lab = True
            with self.assertRaises(RuntimeError):
                pct.empty_client_copy(dev)
            dev.saved_settings = []
            self.assertIn("not uninstalled", " ".join(pct.finish_lab(dev)))
            self.assertFalse(any(" rm " in line or line.startswith("pm uninstall") for line in dev.log), dev.log)
            self.assertIn("lab client runs only the client test copy", pct.lab_admission(dev, ["acp_direct"], LOCKED))

    def test_settings_are_put_back_even_after_a_failing_scenario(self):
        dev = LabFake(settings={("system", "accelerometer_rotation"): "0", ("system", "user_rotation"): "3"})
        def body(run):
            run.dev.rotate("lock 1")
            run.dev.shell("settings put global sysui_demo_allowed 1")
            raise pct.Check("a check that did not hold")
        code, err, ran, rows = self.run_main(dev, ["states"], body=body)
        self.assertEqual(code, 1)
        self.assertEqual(dev.settings, {("system", "accelerometer_rotation"): "0", ("system", "user_rotation"): "3"})
        self.assertFalse(dev.installed)

    def test_a_copy_that_cannot_be_emptied_is_refused_and_still_uninstalled(self):
        dev = LabFake(stuck=True)
        code, err, ran, rows = self.run_main(dev, ["acp_direct"])
        self.assertEqual((code, ran), (2, []))
        self.assertIn("could not be emptied", err)
        self.assertFalse(dev.installed)

    def test_a_failed_uninstall_fails_the_run(self):
        dev = LabFake(uninstall="Failure [DELETE_FAILED_INTERNAL_ERROR]")
        code, err, ran, rows = self.run_main(dev, ["acp_direct"])
        self.assertEqual(code, 1)
        self.assertIn("pm uninstall", err)

    def test_the_client_copy_starts_the_apps_own_classes(self):
        # the classes keep the app's package under the client copy's application id: `<id>/.Class` would name a class that does not exist (OPPO run, 13 December 2026)
        self.assertEqual(LabFake().component("PhoneActivity"), "com.vokativ.phoneagent.authlab.client/com.vokativ.phoneagent.authlab.PhoneActivity")

    def test_a_tap_scrolls_a_node_with_no_area_into_view_first(self):
        # the OPPO, 13 December 2026: "Show me" below the fold was in the dump at [0,0][0,0], and the tap hit the corner
        hidden = {"text": "Show me", "desc": "", "clickable": True, "bounds": (0, 0, 0, 0), "center": (0, 0), "editable": False, "cls": "", "scrollable": False, "enabled": True}
        shown = dict(hidden, bounds=(40, 1200, 680, 1300), center=(360, 1250))
        dev = LabFake()
        found = iter([hidden, shown])
        run = pct.Run(dev, {})
        taps, swipes = [], []
        dev.tap_at = lambda x, y: taps.append((x, y))
        dev.swipe = lambda up, span=None, box=None: swipes.append(up)
        with mock.patch.object(run, "expect", side_effect=lambda text: (run.checks.append({"check": text, "ok": True}), next(found))[1]):
            run.tap("Show me")
        self.assertEqual((taps, swipes), ([(360, 1250)], [True]))

    def test_the_landscape_scenarios_stay_on_the_emulator_track(self):
        # ColorOS: no `wm user-rotation`, and `settings put system` is refused without WRITE_SETTINGS (OPPO, 13 December 2026)
        for name in ("roles_landscape", "roles_phone_landscape", "home_landscape", "host_layout", "scan_screen_landscape"):
            self.assertIn(name, pct.NOT_ON_LAB_DEVICE)

    def test_a_lab_client_is_throwaway_and_a_persons_phone_is_not(self):
        lab = LabFake()
        lab.lab = True
        self.assertTrue(lab.throwaway())
        self.assertFalse(LabFake(package=pct.PACKAGE).throwaway())


class LabScreenshots(unittest.TestCase):
    """D104 screenshot rules on a lab client: under private-artifacts/ only, the status-bar band blanked, a valid PNG."""

    def test_the_folder_must_be_under_private_artifacts(self):
        repo = LAB.parents[1]
        self.assertTrue(pct.inside(repo / "private-artifacts" / "shots", repo / "private-artifacts"))
        self.assertFalse(pct.inside(pathlib.Path("/tmp/shots"), repo / "private-artifacts"))
        self.assertFalse(pct.inside(repo / "private-artifacts" / ".." / "docs", repo / "private-artifacts"))

    def test_the_status_bar_band_is_blanked_and_the_png_is_well_formed(self):
        width, height = 4, 300
        raw = pct.struct.pack("<IIII", width, height, 1, 0) + bytes([200, 100, 50, 255]) * (width * height)
        dev = LabFake()
        dev.shell = lambda command, timeout=60: "Physical density: 160\n" if command == "wm density" else ""
        with mock.patch.object(pct.subprocess, "run", return_value=types.SimpleNamespace(stdout=raw)):
            png = pct.lab_capture(dev)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        idat = png[png.index(b"IDAT") + 4:]
        rows = pct.zlib.decompress(idat[:pct.struct.unpack(">I", png[png.index(b"IDAT") - 4:png.index(b"IDAT")])[0]])
        stride = 1 + width * 4
        self.assertEqual(rows[1:1 + 4], bytes(4))                                   # row 0: blanked
        self.assertEqual(rows[47 * stride + 1:47 * stride + 5], bytes(4))           # the last row of 48 dp at 160 dpi
        self.assertEqual(rows[48 * stride + 1:48 * stride + 5], bytes([200, 100, 50, 255]))  # below it: the screen

    def test_a_physical_phone_that_is_not_a_lab_client_gets_no_screenshot(self):
        run = types.SimpleNamespace(dev=LabFake(package=pct.PACKAGE), notes=[])
        run.note = run.notes.append
        with mock.patch.dict(pct.os.environ, {"PBA_SHOTS": "/tmp/x"}):
            pct.shot(run, "a")
        self.assertIn("physical device", run.notes[0])

    def test_a_lab_client_outside_private_artifacts_gets_no_screenshot(self):
        dev = LabFake()
        dev.lab = True
        run = types.SimpleNamespace(dev=dev, notes=[])
        run.note = run.notes.append
        with mock.patch.dict(pct.os.environ, {"PBA_SHOTS": "/tmp/x"}):
            pct.shot(run, "a")
        self.assertIn("private-artifacts", run.notes[0])


if __name__ == "__main__":
    unittest.main()
