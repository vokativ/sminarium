"""Opening, saving and sharing what the agent made, on the workstation, with no Android classes (docs/ACP_CLIENT.md "Opening what the agent made"):
the file-type table, name cleaning, the byte checks, the SVG path reader behind the file-type icons, and the token, expiry, cap and purge rules of the cache
the content provider serves from (tests/AcpOutputsCheck.java). Python side: the words of the feature are in AcpWording and nowhere else, none is dead, and the
vendored icon data matches its provenance record (licences/bundled.json).

    python3 -m unittest lab/android-auth-lab/tests/test_acp_outputs.py -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH); the Java checks are skipped without it. Not covered, on purpose: the screens themselves, the real
ContentProvider, MediaStore, PdfRenderer and the chooser (Android classes: a device or an emulator, docs/TESTING.md).
"""
import hashlib
import json
import pathlib
import re
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import acp_client_runner as runner  # noqa: E402

LAB = runner.LAB
SRC = LAB / "src"
RUN = runner.Run("AcpOutputsCheck", args=[SRC], extra=("AcpSvgPath", "AcpOutputsCache", "AcpMediaFetch", "AcpFolders"))
setUpModule = RUN.setup
AcpOutputsTest = RUN.test_class("AcpOutputsTest", __name__, 20)

# The screens and classes of the feature: they hold no sentence of their own (the words are AcpWording's, the repo's rule for every screen).
OWN = ("AcpOpen", "AcpImageActivity", "AcpTextActivity", "AcpPdfActivity", "AcpOutputsProvider", "AcpSave", "AcpIcons", "AcpSvgPath", "AcpOutputsCache", "AcpMediaFetch", "AcpPage", "AcpHtml", "AcpZoomView", "AcpPageTiles", "AcpStitch", "AcpPng", "AcpBrowserView", "AcpBrowserPace")
# Key names the host's browser input route defines (docs/BROWSER.md): protocol values the phone sends, never shown. The words on the buttons are AcpWording's.
WIRE_KEYS = {"Enter", "Backspace", "Back", "Reload"}
SENTENCE = re.compile(r"[A-Z][a-z]+( [A-Za-z]+)+|^[A-Z][a-z]+$")


def string_literals(source):
    source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    source = re.sub(r"//[^\n]*", "", source)
    return re.findall(r'"((?:[^"\\\n]|\\.)*)"', source)


class Wording(unittest.TestCase):
    def test_no_screen_of_the_feature_holds_a_sentence(self):
        for name in OWN:
            for text in string_literals((SRC / f"{name}.java").read_text(encoding="utf-8")):
                if name == "AcpIcons" and re.fullmatch(r"[A-Za-z0-9 .,\-]+", text):
                    continue  # the path data of an icon: "M14 3v4a1 1 0 0 0 1 1h4"
                if name == "AcpBrowserView" and text in WIRE_KEYS:
                    continue  # the key names of the browser input route
                with self.subTest(file=name, text=text):
                    self.assertIsNone(SENTENCE.fullmatch(text), "a user-visible word outside AcpWording")

    def test_every_word_of_the_feature_exists_and_is_used(self):
        wording = (SRC / "AcpWording.java").read_text(encoding="utf-8")
        section = wording[wording.index("// --- opening, saving and sharing what the agent made"):]
        names = set(re.findall(r"static (?:final )?(?:String|int)(?:\[\])? (\w+)", section)) | set(re.findall(r",\s*(\w+)\s*=", section))
        used = set()
        for path in SRC.glob("*.java"):
            used |= set(re.findall(r"\bAcpWording\.(\w+)", path.read_text(encoding="utf-8")))
        every = set(re.findall(r"static (?:final )?\w+(?:\[\])? (\w+)", wording)) | set(re.findall(r",\s*(\w+)\s*=", wording))
        for name in OWN:
            self.assertEqual(sorted(set(re.findall(r"\bAcpWording\.(\w+)", (SRC / f"{name}.java").read_text(encoding="utf-8"))) - every), [], f"{name} uses a name AcpWording does not have")
        inside = {name for name in names if len(re.findall(rf"\b{name}\b", section)) > 1}
        dead = sorted(names - used - inside)
        self.assertEqual(dead, [], "words of this feature that no screen uses")

    def test_every_word_of_the_browser_panel_exists_is_used_and_names_no_machine(self):
        # The live view of the agent's page (docs/BROWSER.md, 7 December 2026): its section is the last of AcpWording.
        wording = (SRC / "AcpWording.java").read_text(encoding="utf-8")
        section = wording[wording.index("// --- the agent's browser page"):]
        names = set(re.findall(r"static (?:final )?(?:String|int)(?:\[\])? (\w+)", section))
        self.assertGreaterEqual(len(names), 25)
        used = ""
        for name in ("AcpBrowserView", "AcpBrowserPace", "AcpSessionActivity"):
            used += (SRC / f"{name}.java").read_text(encoding="utf-8")
        self.assertEqual(sorted(name for name in names if not re.search(rf"\bAcpWording\.{name}\b", used)), [], "words of the browser panel that nothing uses")
        # The home device is called by its own name or "your spare phone or tablet", never host, server, hub or "the device" (D61); other phones are "a different phone".
        banned = re.compile(r"agent device|other phone|other device\b|\b[Tt]he device\b|\bhost\b|\bserver\b|\bhub\b|another phone", re.I)
        offenders = [text for text in string_literals(section) if banned.search(text)]
        self.assertEqual(offenders, [])
        # "Take over" is the session's, between phones; the page has its own buttons and only Send is filled.
        self.assertIn('static final String TAKE_OVER = "Take over";', wording)
        self.assertEqual(re.findall(r'BROWSER_\w+ = "Take over', section), [])
        self.assertNotIn("Kind.PRIMARY", (SRC / "AcpBrowserView.java").read_text(encoding="utf-8"))

    def test_the_secret_question_is_the_owners(self):
        wording = (SRC / "AcpWording.java").read_text(encoding="utf-8")
        self.assertIn('"This file may hold a password or key. "', wording)
        self.assertIn('"Share"', wording)
        self.assertIn('"No app on this phone opens this kind of file. Save it, or send it to someone who can."', wording)


class Provenance(unittest.TestCase):
    """The icons are Tabler Icons (MIT), pinned by commit and by the sha256 of every file; the Java path data is pinned too."""

    @classmethod
    def setUpClass(cls):
        cls.record = json.loads((LAB / "licences" / "bundled.json").read_text(encoding="utf-8"))
        cls.icons = {m.group(1): m.group(2) for m in re.finditer(r'put\("([a-z]+)", "([^"]+)"\);', (SRC / "AcpIcons.java").read_text(encoding="utf-8"))}

    def test_the_icon_set_is_pinned(self):
        component = next(c for c in self.record["components"] if c["id"] == "icons:tabler")
        self.assertEqual("MIT", component["licence"])
        self.assertEqual("3.52.0", component["version"])
        self.assertEqual("4581ad20d8d13e24f6c3be75caaea1c4ad6c4b35", component["commit"])
        self.assertEqual("b740a1d46122672da62833e97f7e7c8a13fa85cbc7445b584b297cc00dde93db", component["licence_file"]["sha256"])
        self.assertIn(component["commit"], component["licence_file"]["url"])

    def test_every_vendored_file_has_its_address_and_hash(self):
        component = next(c for c in self.record["components"] if c["id"] == "icons:tabler")
        pinned = {
            "file-type-docx": "52865098386ed8ebee6443d36663e27f724cfa48e4e04cbbe1276c5782edbb63",
            "file-type-xls": "45e583beb8710d55d07a8e0de847b46664aa607d898738dd122c1441505a3c54",
            "file-type-ppt": "be5877bb584eceda30d539e121ea80cf12f4feeb360f81c539395ed39b44be07",
            "file-type-svg": "a396a39e7576d0bd3909e681816462c00cbd1e180d62e7406ec909b03b160411",
            "file-type-zip": "83c8b9c2c5fd29378d9b7539e6de233365fb2d907ada17dc84037c754398d2cb",
            "file-music": "aa0221d9651fedd31262a2ad31ea0fcd4360f90b6f78ed33dd7fd2fc9305359f",
            "file-code": "d5ff36cdf06d2e4a701e1f717bae2ab5057abe9f0febc84420d655f0299ac350",
            "file-unknown": "9e46d53aebe09cd97559b2fb066a0dbfa6e6136a15901a5999ccd8252080c153",
        }
        files = {f["name"]: f for f in component["files"]}
        for name, sha in pinned.items():
            self.assertEqual(sha, files[name]["sha256"], name)
        for name, entry in files.items():
            with self.subTest(file=name):
                self.assertEqual(f"https://raw.githubusercontent.com/tabler/tabler-icons/{component['commit']}/icons/outline/{name}.svg", entry["url"])
                self.assertRegex(entry["sha256"], r"^[0-9a-f]{64}$")
                self.assertIn(entry["java_id"], self.icons)
        self.assertEqual(sorted(self.icons), sorted({f["java_id"] for f in component["files"]}), "every icon in AcpIcons has a record and the other way round")

    def test_the_vendored_path_data_is_the_recorded_one(self):
        component = next(c for c in self.record["components"] if c["id"] == "icons:tabler")
        for entry in component["files"]:
            with self.subTest(file=entry["name"]):
                self.assertEqual(entry["path_data_sha256"], hashlib.sha256(self.icons[entry["java_id"]].encode("utf-8")).hexdigest(),
                                 "AcpIcons.java no longer holds the path data of the pinned file: re-vendor it and record it")


if __name__ == "__main__":
    unittest.main()
