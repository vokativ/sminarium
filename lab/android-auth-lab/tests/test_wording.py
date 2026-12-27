"""Stage 2 (P3) strings, workstation only: every word the phone client shows is in src/Wording.java,
the only source of the wording (owner, 4 November 2026, D52); no document is read.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

What it checks, with no JDK, no device and no Android classes:
  * the screens and views (FirstRunActivity, PhoneActivity, ScanActivity, QrView, Ui) hold no user-visible string literal: a literal
    there must be technical (a lowercase key, path or id, a dotted class or action name, an HTTP method, or empty), so a sentence or
    even one capitalised word cannot be written into a screen; the scan reads the Java source, comments and character literals apart;
  * each screen takes its words from Wording, and every Wording name a screen uses exists;
  * the sentences that take a name or a number keep their fixed parts in Wording;
  * no constant of Wording is dead, except the drafts this build does not show (Linux mode, the first task: PHONE_FLOW.md parks them).
"""
import pathlib
import re
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(LAB))
import phone_client_test  # noqa: E402  (its load_wording reads Wording.java: the same reader the screen test uses)

SRC = LAB / "src"
SCREENS = ("FirstRunActivity", "PhoneActivity", "ScanActivity", "TaskActivity", "AwayActivity", "LicencesActivity", "PhoneSettingsActivity")
VIEWS = ("QrView", "Art", "FirstRunArt", "SignInShots", "SignInSuccess", "Ui", "Glyphs", "AgentChooser", "AwayViews", "AwayAnswers",
         "AwayGuideViews", "AwayGuideLayout", "AwayContent", "AwayPictures", "AwayHost", "AwayHostGuide")  # the Away from home guide, on both devices (words: AwayWording)
# Strings that Wording keeps and no screen shows in this build.
NOT_SHOWN = {"LINUX_MODE", "FIRST_TASK", "FIRST_TASK_TRY", "FIRST_TASK_SKIP"}

TECHNICAL = re.compile(r"[a-z0-9_./:\-]*")  # keys, paths, ids, schemes: "role", "/v1/logins/", "package:"
DOTTED = re.compile(r"[a-z][a-z0-9]*(\.[A-Za-z_][A-Za-z0-9_]*)+")  # android.support.customtabs.extra.SESSION
ALLOWED = {"GET", "POST", "{}", "UTF-8"}  # HTTP methods, the empty JSON object, a charset name


def literals(source):
    """[(line, text)] of the string literals of a Java source, skipping comments and character literals."""
    found, i, line, n = [], 0, 1, len(source)
    while i < n:
        c = source[i]
        if c == "\n":
            line += 1
            i += 1
        elif source.startswith("//", i):
            while i < n and source[i] != "\n":
                i += 1
        elif source.startswith("/*", i):
            end = source.find("*/", i + 2)
            end = n if end < 0 else end + 2
            line += source.count("\n", i, end)
            i = end
        elif c == "'":
            i += 1
            while i < n and source[i] != "'":
                i += 2 if source[i] == "\\" else 1
            i += 1
        elif c == '"':
            start, i = line, i + 1
            text = []
            while i < n and source[i] != '"':
                if source[i] == "\\":
                    text.append(source[i:i + 2])
                    i += 2
                else:
                    text.append(source[i])
                    i += 1
            found.append((start, "".join(text)))
            i += 1
        else:
            i += 1
    return found


def technical(text):
    return bool(TECHNICAL.fullmatch(text) or DOTTED.fullmatch(text) or text in ALLOWED)


def java(name):
    return (SRC / f"{name}.java").read_text(encoding="utf-8")


def members():
    """Every name Wording declares: constants and methods."""
    return set(re.findall(r"static (?:final )?\w+(?:\[\])?(?:<[^>]*>)? (\w+)\s*(?:=|\()", java("Wording")))


def used_by(name):
    return set(re.findall(r"\bWording\.(\w+)", java(name)))


class Screens(unittest.TestCase):
    def test_no_user_visible_literal_outside_wording(self):
        offenders = [f"{name}.java:{line}: {text!r}" for name in SCREENS + VIEWS for line, text in literals(java(name)) if not technical(text)]
        self.assertEqual(offenders, [], "a screen holds words of its own: move them to Wording.java")

    def test_text_a_picker_or_chooser_shows_comes_from_wording(self):
        # Intent extras that another app displays (the suggested file name, a subject, a body) are visible words even when they are
        # lowercase, which the capitalisation rule above lets through: each must be built by Wording alone.
        found = 0
        for name in SCREENS:
            for match in re.finditer(r"putExtra\(\s*Intent\.EXTRA_(?:TITLE|SUBJECT|TEXT)\s*,([^;]*)\);", java(name)):
                found += 1
                self.assertIn("Wording.", match.group(1), f"{name}: a shown intent extra is not built by Wording")
                self.assertEqual(literals(match.group(1)), [], f"{name}: a shown intent extra holds a literal of its own")
        self.assertGreater(found, 0, "the save-file picker's suggested name is not found: update this test with the screen")

    def test_the_scan_sees_what_it_should(self):
        # The scanner itself: it must find a sentence, a single capitalised word, and ignore comments and character literals.
        sample = 'a("Pair"); // "hidden"\n/* "also hidden" */ b(\'"\'); c("two\\" words", "role");'
        self.assertEqual(literals(sample), [(1, "Pair"), (2, 'two\\" words'), (2, "role")])
        self.assertFalse(technical("Paste"))
        self.assertFalse(technical("Sign in"))
        self.assertTrue(technical("phone_client"))
        self.assertTrue(technical("android.support.customtabs.extra.SESSION"))

    def test_each_screen_uses_wording_and_only_real_names(self):
        names = members()
        for name in SCREENS:
            used = used_by(name)
            self.assertTrue(used, f"{name} takes no word from Wording")
            self.assertEqual(sorted(used - names), [], f"{name} uses names Wording does not have")

    def test_wording_is_plain_java(self):
        source = java("Wording")
        self.assertNotIn("import android", source)
        self.assertNotIn("Context", source)

    def test_no_constant_is_dead(self):
        used = set()
        for path in SRC.glob("*.java"):  # any source file may use a shared button ("Done" is the session screen's too)
            if path.stem != "Wording":
                used |= used_by(path.stem)
        words = phone_client_test.load_wording()
        inside = {name for name in words if len(re.findall(rf"\b{name}\b", java("Wording"))) > 1}  # a method of Wording builds on it
        dead = sorted(set(words) - used - inside - NOT_SHOWN)
        self.assertEqual(dead, [], "constants no screen uses: delete them or show them")
        self.assertEqual(sorted(NOT_SHOWN - set(words)), [], "NOT_SHOWN names a constant that is gone")


HOST_SCREENS = ("HostActivity", "PairActivity", "HostSettingsActivity")


class HostScreens(unittest.TestCase):
    """The spare device's own screens (note 34): their words are in src/HostWording.java, or in Wording.java where the first run shares a sentence."""

    def test_no_user_visible_literal_outside_the_wording_files(self):
        offenders = [f"{name}.java:{line}: {text!r}" for name in HOST_SCREENS for line, text in literals(java(name)) if not technical(text)]
        self.assertEqual(offenders, [], "a host screen holds words of its own: move them to HostWording.java")

    def test_each_host_screen_uses_only_names_that_exist(self):
        host = set(re.findall(r"static (?:final )?\w+(?:\[\])?(?:<[^>]*>)? (\w+)\s*(?:=|\()", java("HostWording")))
        host |= set(re.findall(r",\s*(\w+)\s*=", java("HostWording")))  # a constant list: BACK_ARROW = "...", CHEVRON = "..."
        for name in HOST_SCREENS:
            used = set(re.findall(r"\bHostWording\.(\w+)", java(name)))
            self.assertEqual(sorted(used - host), [], f"{name} uses names HostWording does not have")
            self.assertEqual(sorted(used_by(name) - members()), [], f"{name} uses names Wording does not have")

    def test_host_wording_is_plain_java_and_has_no_dead_constant(self):
        source = java("HostWording")
        self.assertNotIn("import android", source)
        self.assertNotIn("Context", source)
        words = phone_client_test.load_wording(SRC / "HostWording.java")
        used = set()
        for path in SRC.glob("*.java"):
            used |= set(re.findall(r"\bHostWording\.(\w+)", path.read_text(encoding="utf-8")))
        inside = {name for name in words if len(re.findall(rf"\b{name}\b", source)) > 1}
        dead = sorted(set(words) - used - inside)
        self.assertEqual(dead, [], "HostWording constants no screen uses: delete them or show them")

    def test_the_home_device_is_never_called_an_agent_device_a_host_or_the_other_phone(self):
        # D61, as for Wording: only the string literals are read, so comments may still say "host".
        banned = re.compile(r"agent device|other phone|other device\b|\b[Tt]he device\b|\bhost\b|\bserver\b|\bhub\b|Connected\.", re.I)
        offenders = [text for _, text in literals(java("HostWording")) if banned.search(text)]
        self.assertEqual(offenders, [])

    def test_the_dashboard_shows_what_the_notes_say_it_must_not_hold(self):
        # Not shown (note 34 section 5.2): addresses, ports, the code as text outside the Pair screen, task titles, account names, the green "Connected.", the event log.
        shown = java("HostActivity") + java("HostSettingsActivity")
        for forbidden in ("Addresses.local", "getHostAddress", "\"title\"", "GOOD, true", "alwayson-events", "setTextIsSelectable"):
            self.assertNotIn(forbidden, shown, f"the dashboard or settings screen uses {forbidden}")
        self.assertEqual(re.findall(r"Wording\.PAIR_ON_DEVICE|Wording\.QR_DESCRIPTION", java("HostActivity")), [], "the code and its words live only on the Pair screen")


class AwayWordingSource(unittest.TestCase):
    """AwayWording.java: the words of Away from home on both devices (owner review of 20 November 2026), plain Java with no constant nobody shows."""

    def test_plain_java_and_no_dead_constant(self):
        source = java("AwayWording")
        self.assertNotIn("import android", source)
        self.assertNotIn("Context", source)
        words = phone_client_test.load_wording(SRC / "AwayWording.java")
        used = set()
        for path in SRC.glob("*.java"):
            used |= set(re.findall(r"\bAwayWording\.(\w+)", path.read_text(encoding="utf-8")))
        inside = {name for name in words if len(re.findall(rf"\b{name}\b", source)) > 1}
        for path in (HERE).glob("*.java"):
            used |= set(re.findall(r"\bAwayWording\.(\w+)", path.read_text(encoding="utf-8")))
        dead = sorted(set(words) - used - inside)
        self.assertEqual(dead, [], "AwayWording constants no screen uses: delete them or show them")

    def test_every_name_the_screens_use_exists(self):
        names = set(re.findall(r"static (?:final )?\w+(?:\[\])?(?:<[^>]*>)? (\w+)\s*(?:=|\()", java("AwayWording"))) | set(re.findall(r",\s*(\w+)\s*=", java("AwayWording")))
        for path in SRC.glob("*.java"):
            used = set(re.findall(r"\bAwayWording\.(\w+)", path.read_text(encoding="utf-8")))
            self.assertEqual(sorted(used - names), [], f"{path.name} uses names AwayWording does not have")

    def test_the_paired_device_is_never_called_the_host_or_the_server_and_oh_my_pi_is_never_named(self):
        # D61 and D65: the home device is called by its own name, else "your spare phone or tablet"; OMP is paused and not offered.
        banned = re.compile(r"agent device|other phone|other device\b|\b[Tt]he device\b|\bhost\b|\bserver\b|\bhub\b|Oh My Pi|\bOMP\b")
        offenders = [text for _, text in literals(java("AwayWording")) if banned.search(text)]
        self.assertEqual(offenders, [])


class WordingSource(unittest.TestCase):
    """Checks on Wording.java itself (the only source of the words; no document is read)."""

    @classmethod
    def setUpClass(cls):
        cls.words = phone_client_test.load_wording()
        cls.source = java("Wording")

    def test_sentences_with_a_name_or_number_keep_their_fixed_parts(self):
        for fixed in ("Open this page and enter the code: ", "Waiting for you. ", " minutes left.", "Paired with ",
                      ". Paired phones can give it tasks.", "Reconnecting to ", "… I will keep trying.", "Can't reach ",
                      ". Check it has power and Wi-Fi."):
            self.assertIn(fixed, self.source, f"Wording lost {fixed!r}")

    def test_the_home_device_is_never_called_an_agent_device_a_host_or_the_other_phone(self):
        # Owner, 11 November 2026: the home device is called by its own name, else "your spare phone or tablet"; "agent" is the AI program only.
        # Only the string literals are read, so comments may still say "agent device".
        banned = re.compile(r"agent device|other phone|other device\b|\b[Tt]he device\b|\bhost\b|\bserver\b|\bhub\b", re.I)
        offenders = [text for _, text in literals(self.source) if banned.search(text)]
        self.assertEqual(offenders, [])
        self.assertEqual(re.findall(r"Wording\.PHONE_TITLE", "".join(java(n) for n in SCREENS)), [], "the home title is a function of the device name now")
        self.assertIn('"Device".equals(name)', self.source, "spare() treats the stored fallback name as unknown")

    def test_the_wording_reader_reads_joined_strings(self):
        self.assertEqual(self.words["SCREEN_LOCK_TITLE"], "Do you want a screen lock on this device?")
        self.assertTrue(self.words["ROLE_GLOSS"].endswith("An agent is a helper, like ChatGPT."))

    def test_the_preferences_words_issue_125(self):
        """R4-15, R4-19, R4-20 (owner, 12 November 2026): grouped, short help, the recommended list without "never edit AGENTS.md", found again."""
        src = (SRC / "PreferencesWording.java").read_text(encoding="utf-8")
        words = phone_client_test.load_wording(SRC / "PreferencesWording.java")
        defaults = re.search(r"PAD_DEFAULTS = \{(.*?)\};", src, re.S).group(1)
        groups = re.search(r"PAD_DEFAULT_GROUPS = \{(.*?)\};", src, re.S).group(1)
        self.assertEqual(len(re.findall(r'^\s*"', defaults, re.M)), len(groups.split(",")), "one group per recommended line")
        self.assertNotIn("AGENTS.md", defaults)
        self.assertIn("recommended list", words["PAD_RESTART"])
        self.assertLess(len(words["PAD_HELP"]), 200, "the help under the list stays short; the rest is behind a tap")
        self.assertIn(phone_client_test.load_wording()["PREFERENCES_ROW"], words["PAD_WHERE"])
        self.assertNotIn("PAD_", (SRC / "AcpWording.java").read_text(encoding="utf-8").replace("PAD_SENT_TITLE", "").replace("PAD_FILE_HELP", ""))

    def test_acp_report_wording_promises_no_message_content(self):
        # Moved from AcpClientCoreCheck: English prose checks belong in test_wording.py
        acp_src = (SRC / "AcpWording.java").read_text(encoding="utf-8")
        explain = re.search(r'static final String REPORT_EXPLAIN = "(.*?)";', acp_src).group(1)
        self.assertEqual(explain, "The reason, your note, the agent, the task id and the app version go to the developer through a Google form. No messages and no files.")
        failed = re.search(r'static final String REPORT_FAILED = "(.*?)";', acp_src).group(1)
        self.assertIn("no messages and no files", failed)
        self.assertIn("Nothing is sent until you press send there.", failed)
        self.assertEqual(re.search(r'static final String REPORT_SENT = "(.*?)";', acp_src).group(1), "Thanks. Your report was sent.")
        body_template = acp_src.split("static String reportBody(String sessionId, String agent, String utcTime, String reason", 1)[1].split("static final int TEXT_PREVIEW_LINES", 1)[0]
        self.assertIn("This draft holds no message text and no files.", body_template)

if __name__ == "__main__":
    unittest.main()
