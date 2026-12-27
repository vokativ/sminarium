"""screen_walk.py without a device (workstation only): the pre-score's arithmetic on a crafted dump, what a walk writes for each checkpoint
(one picture and one dump per step, in order, and one row), that a failed capture or a failed check does not change the scenarios'
results, that a pairing offer is never saved, the refusal to reuse an output, which scenarios are the default, and that the words the walker
itself looks up exist in the wording files (and are the app's filled buttons). adb is never started.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import contextlib
import io
import json
import pathlib
import re
import sys
import tempfile
import unittest
from unittest import mock
from xml.sax.saxutils import quoteattr

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(LAB))
import phone_client_test as pct  # noqa: E402
import screen_walk as sw  # noqa: E402


def dump(*nodes):
    """A uiautomator dump of (text, desc, clickable, bounds) nodes."""
    body = "".join(f"<node text={quoteattr(text)} content-desc={quoteattr(desc)} clickable=\"{str(clickable).lower()}\" "
                   f"bounds=\"[{b[0]},{b[1]}][{b[2]},{b[3]}]\" />" for text, desc, clickable, b in nodes)
    return f"<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation=\"0\">{body}</hierarchy>"


SENTENCE = "The host sends tokens over SSH and TLS to the daemon on port 22 via the API; OAuth runs on localhost."
CRAFTED = dump(
    ("", "", False, (0, 0, 1080, 2400)),
    (SENTENCE, "", False, (40, 300, 1040, 380)),
    ("Pairing", "", False, (40, 400, 300, 440)),
    ("Continue", "", True, (100, 2000, 500, 2096)),       # 400 x 96 px
    ("", "", True, (900, 100, 948, 140)),                   # 48 x 40 px, nothing says what it is
    ("", "Back", True, (900, 200, 960, 260)),               # labelled by its description
    ("", "", True, (0, 500, 1080, 600)),                    # a row that holds a text node
    ("Row", "", False, (20, 510, 300, 590)),
)


class PreScore(unittest.TestCase):
    def score(self, text=CRAFTED, density=320, primary=frozenset({"Continue", "Send"})):
        return sw.prescore(pct.parse_dump(text), density, primary)

    def test_the_numbers_of_a_crafted_screen(self):
        score = self.score()
        self.assertEqual(score["text_tokens"], 21 + 1 + 1 + 1)
        self.assertEqual(score["clickables"], 4)
        self.assertEqual(score["smallest_target_dp"], 20.0, "40 px at 320 dpi (px * 160 / dpi) is 20 dp")
        self.assertEqual(score["clickables_without_label"], 1, "the unlabelled icon only: the described one and the row with a text inside are labelled")
        self.assertEqual(score["longest_text_words"], 21)
        self.assertEqual(score["longest_text_chars"], len(SENTENCE))
        self.assertEqual(score["primary_buttons"], 1)
        self.assertIs(score["single_primary"], True)
        self.assertEqual(score["density_dpi"], 320)

    def test_jargon_hits_are_whole_words_in_any_case_with_plurals(self):
        score = self.score()
        self.assertEqual(score["jargon_words"], ["host:rewrite", "daemon:rewrite", "token:rewrite", "localhost:rewrite", "port:rewrite",
                                                 "SSH:rewrite", "TLS:rewrite", "API:rewrite"])
        self.assertEqual(score["jargon_hits"], 8)
        self.assertEqual(score["jargon_rewrite"], 8)
        plain = self.score(dump(("Support is important: set up your phone. Authority, ports of call? No", "", False, (0, 0, 10, 10))))
        self.assertEqual(plain["jargon_words"], ["port:rewrite"], "'ports' counts, 'support', 'important' and 'Authority' do not")
        self.assertEqual(plain["jargon_rewrite"], 1)

    def test_each_hit_records_its_tier_and_tolerated_words_are_never_flagged(self):
        gloss = self.score(dump(("Pair your phone: this agent has a session, a Task and a board. Pairs, paired.", "", False, (0, 0, 10, 10))))
        self.assertEqual(gloss["jargon_words"], ["agent:gloss", "pair:gloss", "paired:gloss", "session:gloss", "task:gloss", "board:gloss"])
        self.assertEqual(gloss["jargon_hits"], 7, "'pair' and 'Pairs' both count for the word pair")
        self.assertEqual(gloss["jargon_rewrite"], 0, "gloss words are not rewrite words")
        mixed = self.score(dump(("Your host and the exit node, ACP, harness, Terminal, shell, tailnet", "", False, (0, 0, 10, 10))))
        self.assertEqual(mixed["jargon_words"], ["host:rewrite", "terminal:rewrite", "shell:rewrite", "harness:rewrite", "ACP:rewrite",
                                                 "tailnet:rewrite", "exit node:rewrite"])
        self.assertEqual(mixed["jargon_rewrite"], 7)
        tolerated = self.score(dump(("Sign in to your account on this device: scan the QR code over Wi-Fi, check the notification, follow the link, "
                                     "paste the code, turn on the VPN in the app, enter the password in the browser", "", False, (0, 0, 10, 10))))
        self.assertEqual((tolerated["jargon_words"], tolerated["jargon_hits"], tolerated["jargon_rewrite"]), ([], 0, 0))

    def test_the_dp_follows_the_density(self):
        self.assertEqual(self.score(density=160)["smallest_target_dp"], 40.0)
        self.assertEqual(self.score(density=480)["smallest_target_dp"], 13.3)
        self.assertIsNone(self.score(density=None)["smallest_target_dp"], "no density, no dp: never a guess")
        self.assertIsNone(self.score(dump(("Hello", "", False, (0, 0, 10, 10))))["smallest_target_dp"], "no clickable, no target")

    def test_a_single_primary_button_is_true_false_or_unknown(self):
        two = dump(("Continue", "", True, (0, 0, 100, 100)), ("Send", "", True, (0, 200, 100, 300)))
        self.assertIs(self.score(two)["single_primary"], False)
        self.assertEqual(self.score(two)["primary_buttons"], 2)
        none = dump(("Skip", "", True, (0, 0, 100, 100)), ("Continue", "", False, (0, 200, 100, 300)))
        self.assertIsNone(self.score(none)["single_primary"], "a label with the button's words and a button nobody knows: not detectable")
        self.assertEqual(self.score(none)["primary_buttons"], 0)

    def test_an_empty_dump_scores_zeros(self):
        score = self.score("not a dump")
        self.assertEqual((score["text_tokens"], score["clickables"], score["jargon_hits"], score["longest_text_words"]), (0, 0, 0, 0))
        self.assertIsNone(score["single_primary"])


class Names(unittest.TestCase):
    def test_slug_and_classify(self):
        self.assertEqual(sw.slug("expect", "What is this phone or tablet for?"), "what-is-this-phone-or-tablet-for")
        self.assertEqual(sw.slug("tap", "Try now!"), "tap-try-now")
        self.assertEqual(sw.slug("absent", ""), "absent-screen")
        self.assertLessEqual(len(sw.slug("expect", "x" * 200)), 40)
        self.assertEqual(sw.classify("shows 'Hello there'"), ("expect", "Hello there"))
        self.assertEqual(sw.classify('taps "It\'s"'), ("tap", "It's"))
        self.assertEqual(sw.classify("shows a button 'Try now'"), ("button", "Try now"))
        self.assertEqual(sw.classify("shows no button 'Try now'"), ("no-button", "Try now"))
        self.assertEqual(sw.classify("does not show 'Cancel'"), ("absent", "Cancel"))
        self.assertEqual(sw.classify("shows one of 'A' / 'B'")[0], "one-of")
        self.assertIsNone(sw.classify("Get a new code makes a different code"))
        self.assertIsNone(sw.classify("the sentinel can be put on the clipboard"))

    def test_the_default_walk_dir_is_the_first_without_a_walk(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            first = sw.default_walk_dir("2026-11-10", "phone", root)
            self.assertEqual(first, root / "2026-11-10-phone-1" / "walk")
            (root / "2026-11-10-phone-1").mkdir()
            self.assertEqual(sw.default_walk_dir("2026-11-10", "phone", root), first, "a review directory without a walk takes it")
            first.mkdir()
            self.assertEqual(sw.default_walk_dir("2026-11-10", "phone", root), root / "2026-11-10-phone-2" / "walk")

    def test_the_default_scenarios_leave_out_pair_loopback(self):
        self.assertIn("pair_loopback", pct.SCENARIOS)
        for emulator in (False, True):
            expected = pct.DEFAULT if emulator else [n for n in pct.DEFAULT if n not in pct.EMULATOR_ONLY]  # the scan screen scenarios are emulator-only
            self.assertEqual(sw.scenario_names([], emulator), expected)
            self.assertNotIn("pair_loopback", sw.scenario_names([], emulator))
        self.assertEqual(sw.scenario_names(["home", "roles"], False), ["home", "roles"])
        self.assertEqual(sw.scenario_names(["pair_loopback"], True), ["pair_loopback"])
        with self.assertRaises(ValueError):
            sw.scenario_names(["pair_loopback"], False)
        with self.assertRaises(ValueError):
            sw.scenario_names(["scan_screen"], False)
        with self.assertRaises(ValueError):
            sw.scenario_names(["nope"], True)


class Wording(unittest.TestCase):
    def test_every_word_the_walker_looks_up_exists(self):
        words, acp = pct.load_wording(), sw.acp_wording()
        self.assertEqual(sorted(set(sw.PRIMARY_WORDING) - set(words)), [])
        self.assertEqual(sorted(set(sw.PRIMARY_ACP_WORDING) - set(acp)), [])
        self.assertEqual(len(sw.primary_texts(words, acp)), len({words[n] for n in sw.PRIMARY_WORDING} | {acp[n] for n in sw.PRIMARY_ACP_WORDING}) + len(sw.PRIMARY_AWAY_WORDING))

    def test_the_pairing_qr_description_and_step_words_exist(self):
        words = pct.load_all_wording()
        self.assertEqual(sw.QR_DESCRIPTION, words["QR_DESCRIPTION"])
        self.assertEqual(sw.PAIRING_STEP_TEXTS, {words["HOST_PAIR_TITLE"], words["PAIR_ON_DEVICE"]})
        self.assertEqual(sw.EARLIER_STEP_TEXTS, {words["ROLE_TITLE"], words["ALWAYS_ON_TITLE"], words["SCREEN_LOCK_TITLE"], words["APP_TITLE"]})

    def test_those_words_are_the_buttons_the_app_draws_filled(self):
        found = {"Wording": set(), "AcpWording": set(), "AwayWording": set()}
        for source in (LAB / "src").glob("*.java"):
            for which, name in re.findall(r"Ui\.Kind\.PRIMARY,\s*(AcpWording|PreferencesWording|AwayWording|Wording)\.(\w+)", source.read_text(encoding="utf-8")):
                found["AcpWording" if which == "PreferencesWording" else which].add(name)
        self.assertEqual(sorted(set(sw.PRIMARY_WORDING) - found["Wording"]), [])
        self.assertEqual(sorted(set(sw.PRIMARY_ACP_WORDING) - found["AcpWording"]), [])
        self.assertEqual(sorted(set(sw.PRIMARY_AWAY_WORDING) - found["AwayWording"]), [])

    def test_the_jargon_tiers_are_the_documented_ones(self):
        self.assertEqual(set(sw.JARGON_GLOSS), {"agent", "pair", "paired", "session", "task", "board"})
        self.assertEqual(set(sw.JARGON_REWRITE), {"host", "daemon", "terminal", "shell", "token", "localhost", "port", "SSH", "TLS", "API",
                                                  "harness", "ACP", "tailnet", "exit node"})
        self.assertFalse(set(sw.JARGON_GLOSS) & set(sw.JARGON_REWRITE), "a word is in one tier only")


class Device(unittest.TestCase):
    def device(self, answers):
        class Canned(sw.WalkDevice):
            def shell(self, command, timeout=60):
                return answers.get(command.split()[0], "")
        return Canned("fake")

    def test_density_prefers_an_override_and_is_read_once(self):
        calls = []

        class Counting(sw.WalkDevice):
            def shell(self, command, timeout=60):
                calls.append(command)
                return "Physical density: 420\nOverride density: 320\n"
        dev = Counting("fake")
        self.assertEqual((dev.density(), dev.density()), (320, 320))
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.device({"wm": "Physical density: 420"}).density(), 420)
        self.assertIsNone(self.device({"wm": "Error"}).density())

    def test_top_activity(self):
        own = "  topResumedActivity=ActivityRecord{1a2b u0 com.vokativ.phoneagent.authlab/.PhoneActivity t12}"
        other = "  topResumedActivity=ActivityRecord{1a2b u0 com.android.permissioncontroller/.ui.Grant t13}"
        self.assertEqual(self.device({"dumpsys": own}).top_activity(), "PhoneActivity")
        self.assertEqual(self.device({"dumpsys": other}).top_activity(), "com.android.permissioncontroller/.ui.Grant")
        self.assertIsNone(self.device({"dumpsys": ""}).top_activity())

    def test_the_screenshot_is_taken_on_the_device_pulled_and_removed(self):
        calls = []

        def adb(*args, timeout=60):
            calls.append(args)
            if args[0] == "pull":
                pathlib.Path(args[2]).write_bytes(b"png")
            return 0, ""
        with tempfile.TemporaryDirectory() as tmp:
            dev = sw.WalkDevice("fake")
            dev.adb = adb
            dest = pathlib.Path(tmp) / "a.png"
            self.assertTrue(dev.screenshot(dest))
            self.assertEqual(dest.read_bytes(), b"png")
        self.assertEqual([c[:3] for c in calls[:1]], [("shell", "screencap", "-p")])
        self.assertTrue(calls[0][3].startswith("/sdcard/"))
        self.assertEqual(calls[1][:2], ("pull", calls[0][3]))
        self.assertEqual(calls[2], ("shell", "rm", "-f", calls[0][3]), "the file on the device is removed")
        self.assertNotIn("exec-out", [c[0] for c in calls])

    def test_a_failed_pull_is_false_and_still_removes_the_file(self):
        calls = []
        dev = sw.WalkDevice("fake")
        dev.adb = lambda *args, timeout=60: (calls.append(args), (1 if args[0] == "pull" else 0, ""))[1]
        self.assertFalse(dev.screenshot(pathlib.Path("/nonexistent-dir/a.png")))
        self.assertEqual(calls[-1][:3], ("shell", "rm", "-f"))


class FakeDevice(sw.WalkDevice):
    """A device that shows a scripted list of screens, one per dump; a screenshot is fixed bytes, or nothing if `shot` is False."""

    def __init__(self, screens, density=320, activity="PhoneActivity", shot=True):
        super().__init__("fake")
        self.screens, self.log, self.shots, self.shot, self.activity = list(screens), [], [], shot, activity
        self.sleep, self._density = (lambda seconds: None), density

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

    def screenshot(self, dest):
        self.shots.append(pathlib.Path(dest).name)
        if self.shot:
            pathlib.Path(dest).write_bytes(b"\x89PNG-fixed")
        return self.shot

    def top_activity(self):
        return self.activity

    def set_clipboard(self, text):
        return True

    def clear_clipboard(self):
        return True


READY = dump(("Ready", "", False, (0, 100, 500, 190)), ("Go", "", True, (0, 200, 500, 296)))


class Walking(unittest.TestCase):
    def setUp(self):
        self.saved = dict(pct.SCENARIOS)
        self.tmp = tempfile.TemporaryDirectory()
        self.walk = pathlib.Path(self.tmp.name)
        self.trust = mock.patch.object(sw.shot_trust, "trusted", return_value=(True, ""))  # the shared check has its own tests (test_shot_trust.py)
        self.trust.start()

    def tearDown(self):
        self.trust.stop()
        pct.SCENARIOS.clear()
        pct.SCENARIOS.update(self.saved)
        self.tmp.cleanup()

    def walk_it(self, scenario, dev=None, wait=0):
        pct.SCENARIOS["probe"] = scenario
        dev = dev or FakeDevice([READY])
        row = sw.walk_scenario(dev, {}, frozenset({"Go"}), "probe", wait, self.walk)
        rows = [json.loads(line) for line in (self.walk / "walk.jsonl").read_text(encoding="utf-8").splitlines()] if (self.walk / "walk.jsonl").exists() else []
        return row, rows, dev

    def test_one_picture_and_one_dump_per_step_in_order_and_one_row(self):
        def scenario(run):
            run.dev.launch("PhoneActivity", link="scripted")
            run.expect("Ready")
            run.tap("Go")
            run.absent("Gone")
            run.record("something that is not a screen", True)
        row, rows, dev = self.walk_it(scenario)
        self.assertEqual(row["result"], "PASS")
        self.assertEqual((row["steps"], row["walk"], len(row["checks"])), (3, "probe/", 4), "the fourth check is not a screen check")
        self.assertEqual(sorted(p.name for p in (self.walk / "probe").iterdir()),
                         ["01-ready.dump.json", "01-ready.png", "02-tap-go.dump.json", "02-tap-go.png", "03-absent-gone.dump.json",
                          "03-absent-gone.png"])
        self.assertEqual((self.walk / "probe" / "01-ready.png").read_bytes(), b"\x89PNG-fixed")
        self.assertEqual([r["step"] for r in rows], [1, 2, 3])
        self.assertEqual([r["kind"] for r in rows], ["expect", "tap", "absent"])
        self.assertEqual([r["checks"][0]["check"] for r in rows], ["shows 'Ready'", "taps 'Go'", "does not show 'Gone'"])
        self.assertEqual(rows[0]["png"], "probe/01-ready.png")
        self.assertEqual(rows[0]["dump"], "probe/01-ready.dump.json")
        self.assertEqual([r["scenario"] for r in rows], ["probe"] * 3)
        self.assertEqual([r["screen"] for r in rows], ["PhoneActivity"] * 3, "the scenario's own launch when the device names no activity")
        self.assertTrue(all(isinstance(r["seconds"], float) for r in rows))
        self.assertEqual(rows[0]["prescore"]["clickables"], 1)
        self.assertEqual(rows[0]["prescore"]["smallest_target_dp"], 48.0)
        self.assertEqual(rows[0]["prescore"]["single_primary"], True)
        self.assertEqual(rows[0]["prescore"]["text_tokens"], 2)
        self.assertEqual(json.loads((self.walk / "probe" / "01-ready.dump.json").read_text(encoding="utf-8"))[1],
                         {"text": "Go", "desc": "", "clickable": True, "bounds": [0, 200, 500, 296]})
        self.assertNotIn("launch", dev.__dict__, "the walker's launch hook is removed again")

    def test_the_device_says_which_activity_is_on_top(self):
        row, rows, _ = self.walk_it(lambda run: run.expect("Ready"), FakeDevice([READY], activity="ScanActivity"))
        self.assertEqual(rows[0]["screen"], "ScanActivity")

    def test_a_tap_is_one_step_not_two(self):
        row, rows, dev = self.walk_it(lambda run: run.tap("Go"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(dev.shots), 1)
        self.assertIn("tap 250,248", dev.log)

    def test_a_failed_check_is_still_a_step_and_the_scenario_still_fails(self):
        row, rows, dev = self.walk_it(lambda run: (run.expect("Ready"), run.expect("Missing")))
        self.assertEqual(row["result"], "FAIL")
        self.assertEqual([r["checks"][0]["ok"] for r in rows], [True, False])
        self.assertIn("Ready", rows[1]["checks"][0]["detail"])
        self.assertEqual(rows[1]["png"], "probe/02-missing.png")

    def test_a_capture_that_fails_is_a_note_not_a_failure(self):
        row, rows, dev = self.walk_it(lambda run: run.expect("Ready"), FakeDevice([READY], shot=False))
        self.assertEqual(row["result"], "PASS")
        self.assertIsNone(rows[0]["png"])
        self.assertIn("capture_error", rows[0])
        self.assertEqual(rows[0]["prescore"]["clickables"], 1, "the dump and its numbers are still there")

    def test_no_picture_is_taken_unless_the_installed_build_is_shown_to_protect_its_pairing_windows(self):
        """The shared check (shot_trust.trusted) gates the walk as it gates phone_client_test.shot (re-review of #184, round 3)."""
        self.trust.stop()
        with mock.patch.object(sw.shot_trust, "trusted", return_value=(False, "PBA_SHOTS_APK is not set")):
            row, rows, dev = self.walk_it(lambda run: run.expect("Ready"))
        self.assertEqual(dev.shots, [], "screencap was never asked for")
        self.assertIsNone(rows[0]["png"])
        self.assertIn("not established: PBA_SHOTS_APK is not set", rows[0]["withheld"])
        self.assertEqual(row["result"], "PASS", "a withheld picture is a note, not a failure")
        self.trust.start()

    def test_the_trust_check_is_made_once_per_scenario(self):
        self.trust.stop()
        with mock.patch.object(sw.shot_trust, "trusted", return_value=(True, "")) as trusted:
            self.walk_it(lambda run: (run.expect("Ready"), run.tap("Go")))
        self.assertEqual(trusted.call_count, 1)
        self.trust.start()

    def test_a_pairing_offer_is_never_saved(self):
        offer = dump(("Scan this", "", False, (0, 0, 500, 90)), ("pba://pair/1?h=10.0.0.2&p=1&k=SECRET", "", False, (0, 100, 500, 190)))
        row, rows, dev = self.walk_it(lambda run: run.expect("Scan this"), FakeDevice([offer]))
        self.assertEqual(dev.shots, [], "no picture of a screen with an offer")
        self.assertIsNone(rows[0]["png"])
        self.assertIn("pairing offer", rows[0]["withheld"])
        saved = (self.walk / "probe" / "01-scan-this.dump.json").read_text(encoding="utf-8")
        self.assertNotIn("pba://", saved)
        self.assertNotIn("SECRET", json.dumps(rows))
        self.assertIn(sw.OFFER_WITHHELD, saved)

    def test_a_failed_check_does_not_carry_the_offer_into_a_row(self):
        offer = dump(("pba://pair/1?h=10.0.0.2&p=1&k=SECRET", "", False, (0, 100, 500, 190)))
        row, rows, _ = self.walk_it(lambda run: run.expect("Missing"), FakeDevice([offer]))
        self.assertEqual(row["result"], "FAIL")
        self.assertNotIn("SECRET", json.dumps(rows) + json.dumps(row))
        self.assertIn(sw.OFFER_WITHHELD, rows[0]["checks"][0]["detail"])

    def test_a_short_code_is_never_saved_in_text_or_description(self):
        # review of #162: the short code under the QR is a live credential; the walk withholds it from the picture, the dump and the rows
        code = dump(("Or type this code on your phone:", "", False, (0, 0, 500, 90)), ("482 913", "", False, (0, 100, 500, 190)),
                    ("", "code 482 913 here", False, (0, 200, 500, 290)), ("531706", "", False, (0, 300, 500, 390)))  # the last one as typed into a box
        row, rows, dev = self.walk_it(lambda run: (run.expect("Or type this code"), run.expect("Missing")), FakeDevice([code]))
        self.assertEqual(dev.shots, [], "no picture of a screen with a short code")
        saved = "".join(p.read_text(encoding="utf-8") for p in (self.walk / "probe").glob("*.dump.json"))
        self.assertTrue(saved)
        self.assertNotIn("482 913", saved + json.dumps(rows) + json.dumps(row))
        self.assertNotIn("531706", saved + json.dumps(rows) + json.dumps(row))
        self.assertIn(sw.OFFER_WITHHELD, saved)

    def test_a_box_value_is_never_saved_whatever_its_format(self):
        # critical fix check of #162 at b908de0: a code pasted with a hyphen, odd spaces or next to other text; a check fails before it is sent
        typed = ("482-913", "48  29 13", "x482913y", "4-8-2-9-1-3")
        boxes = "".join(f"<node class=\"android.widget.EditText\" text={quoteattr(t)} content-desc=\"\" clickable=\"true\" bounds=\"[0,{100 * i}][500,{100 * i + 90}]\" />"
                        for i, t in enumerate(typed, 1))
        screen = dump(("Paste the code", "", True, (0, 900, 500, 990))).replace("</hierarchy>", boxes + "</hierarchy>")
        row, rows, dev = self.walk_it(lambda run: (run.expect("Paste the code"), run.expect("Paired with")), FakeDevice([screen]))
        saved = "".join(p.read_text(encoding="utf-8") for p in (self.walk / "probe").glob("*.dump.json"))
        self.assertTrue(saved)
        everything = saved + json.dumps(rows) + json.dumps(row)
        for value in typed:
            self.assertNotIn(value, everything)
        self.assertIn("Paste the code", saved)  # the screen's other words stay

    def test_the_qr_view_alone_is_never_saved(self):
        qr_only = dump(("Scan this", "", False, (0, 0, 500, 90)), ("", sw.QR_DESCRIPTION, False, (0, 100, 500, 600)))
        row, rows, dev = self.walk_it(lambda run: run.expect("Scan this"), FakeDevice([qr_only]))
        self.assertEqual(dev.shots, [], "the QR is in view and its text is not in the dump: still no picture")
        self.assertIsNone(rows[0]["png"])
        self.assertIn("pairing offer", rows[0]["withheld"])

    def test_the_pairing_step_of_the_first_run_screen_is_never_saved(self):
        connect = pct.load_all_wording()["HOST_PAIR_TITLE"]
        step = dump((connect, "", False, (0, 0, 500, 90)))
        scrolled = dump(("Don't have the app yet?", "", False, (0, 0, 500, 90)))

        def scenario(run):
            run.dev.launch("FirstRunActivity")
            run.expect(connect)
            run.expect("Don't have the app yet?")
        row, rows, dev = self.walk_it(scenario, FakeDevice([step, scrolled], activity=None))
        self.assertEqual(dev.shots, [], "the step's title was seen, so the screen scrolled past it is still the pairing step")
        self.assertEqual([("withheld" in r, r["png"]) for r in rows], [(True, None)] * 2)

    def test_the_pair_screen_is_never_saved_whatever_its_dump_shows(self):
        # PairActivity is the only place of the code since note 34: even its end state, or a dump with neither title nor QR in view, is withheld.
        done = dump(("Paired with Pixel", "", False, (0, 0, 500, 90)))

        def scenario(run):
            run.dev.launch("PairActivity")
            run.expect("Paired with Pixel")
        row, rows, dev = self.walk_it(scenario, FakeDevice([done], activity="PairActivity"))
        self.assertEqual(dev.shots, [])
        self.assertEqual([("withheld" in r, r["png"]) for r in rows], [(True, None)])

    def test_a_screen_with_neither_the_qr_nor_an_offer_is_captured(self):
        row, rows, dev = self.walk_it(lambda run: run.expect("Ready"), FakeDevice([READY], activity="FirstRunActivity"))
        self.assertEqual(rows[0]["png"], "probe/01-ready.png")
        self.assertNotIn("withheld", rows[0])

    def test_the_scan_screen_and_an_unreadable_screen_are_never_saved(self):
        row, rows, dev = self.walk_it(lambda run: run.expect("Ready"), FakeDevice([READY], activity="ScanActivity"))
        self.assertEqual((dev.shots, rows[0]["png"]), ([], None))
        self.assertIn("withheld", rows[0])
        row, rows, dev = self.walk_it(lambda run: run.absent("Gone"), FakeDevice([""], activity="PhoneActivity"))  # the dump came back empty
        self.assertEqual(dev.shots, [])
        self.assertIn("withheld", rows[-1])
        row, rows, dev = self.walk_it(lambda run: run.expect("Ready"), FakeDevice([READY], activity=None))  # no activity read, none launched
        self.assertEqual(dev.shots, [])
        self.assertIn("withheld", rows[-1])

    def test_nothing_is_saved_while_a_pairing_is_live_or_the_activity_cannot_be_read(self):
        def scenario(run):
            run.dev.launch("PhoneActivity")
            run.live_offer = True
            run.expect("Ready")
        row, rows, dev = self.walk_it(scenario, FakeDevice([READY]))
        self.assertEqual(dev.shots, [])
        row, rows, dev = self.walk_it(lambda run: (run.dev.launch("PhoneActivity"), run.expect("Ready")), FakeDevice([READY], activity=None))
        self.assertEqual(dev.shots, [], "the last launched activity is no proof of the screen")

    def test_a_script_error_is_an_error_row(self):
        def broken(run):
            raise ValueError("boom")
        row, rows, _ = self.walk_it(broken)
        self.assertEqual((row["result"], row["steps"], rows), ("ERROR", 0, []))
        self.assertIn("ValueError: boom", row["error"])


class Main(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name).resolve()
        self.patches = [mock.patch.object(sw.shutil, "which", return_value="/usr/bin/adb"),
                        mock.patch.object(sw.WalkDevice, "adb", return_value=(0, "device"))]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        mock.patch.stopall()
        self.tmp.cleanup()

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = sw.main(list(argv))
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue(), err.getvalue()

    def test_an_existing_output_is_refused_and_left_alone(self):
        existing = self.dir / "results.jsonl"
        existing.write_text("old\n", encoding="utf-8")
        code, out, err = self.run_main("home", "--serial", "fake", "--out", str(self.dir / "walk"), "--output", str(existing))
        self.assertEqual(code, 2)
        self.assertIn("already exists", err)
        self.assertEqual(existing.read_text(encoding="utf-8"), "old\n")
        self.assertEqual(out, "")

    def test_a_walk_directory_that_holds_a_walk_is_refused(self):
        (self.dir / "walk").mkdir()
        (self.dir / "walk" / "walk.jsonl").write_text("old\n", encoding="utf-8")
        code, out, err = self.run_main("home", "--serial", "fake", "--out", str(self.dir / "walk"))
        self.assertEqual(code, 2)
        self.assertIn("walk.jsonl", err)
        self.assertEqual((self.dir / "walk" / "walk.jsonl").read_text(encoding="utf-8"), "old\n")

    def test_pair_loopback_is_refused_off_an_emulator(self):
        code, out, err = self.run_main("pair_loopback", "--serial", "fake", "--out", str(self.dir / "walk"))
        self.assertEqual(code, 2)
        self.assertIn("emulators only", err)
        self.assertFalse((self.dir / "walk").exists())

    def test_adb_missing_is_said_plainly(self):
        with mock.patch.object(sw.shutil, "which", return_value=None):
            code, out, err = self.run_main("home", "--serial", "fake")
        self.assertEqual(code, 2)
        self.assertIn("adb is not on PATH", err)

    def test_a_run_prints_a_line_per_scenario_and_the_walk_directory(self):
        def fake_walk(dev, words, primary, name, wait, walk_dir):
            return {"scenario": name, "result": "PASS", "checks": [], "seconds": 1.5, "steps": 2, "walk": name + "/"}
        results = self.dir / "results.jsonl"
        with mock.patch.object(sw, "walk_scenario", fake_walk):
            code, out, err = self.run_main("roles", "home", "--serial", "fake", "--out", str(self.dir / "walk"), "--output", str(results))
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(lines[0], f"{'PASS':<12}roles  (2 steps, 1.5 s)")
        self.assertEqual(lines[1], f"{'PASS':<12}home  (2 steps, 1.5 s)")
        self.assertTrue(lines[-1].startswith(f"walk: {self.dir / 'walk'}"))
        self.assertEqual([json.loads(line)["scenario"] for line in results.read_text(encoding="utf-8").splitlines()], ["roles", "home"])
        self.assertTrue((self.dir / "walk" / "walk.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
