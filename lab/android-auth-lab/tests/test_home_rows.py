"""The phone's Set-up area on the workstation with no Android classes (src/HomeRows.java, the count words in src/Wording.java; issue #125 R4-18
and R4-03): the row-state priority (key expiry first; one row open at a time; every other pending offer a dot and one line), the shields the
Sign-ins row draws (Pi and Oh My Pi only when signed in or not confirmed) and the count words. Run by tests/HomeRowsCheck.java.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH); skipped without it. Not covered, on purpose: that PhoneActivity draws what these rules say
(the screen needs a device: phone_client_test.py's home, home_setup, home_offers and settings).
"""
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
PACKAGE = "com.vokativ.phoneagent.authlab"
SOURCES = ["HomeRows", "Wording", "AwaySetup", "AwayTest", "AwayAnswers", "AwayReady", "NetworkWatch", "Addresses", "MagicDns", "TailscaleState", "AwayWording", "AwayGuide", "Marked", "SignInProof", "SignInStarted", "SignInGuide"]


def java_bin():
    for home in (os.environ.get("JAVA_HOME"), pathlib.Path.home() / ".local/share/mise/installs/java/temurin-17"):
        if home and (pathlib.Path(home) / "bin/javac").is_file():
            return pathlib.Path(home) / "bin"
    javac = shutil.which("javac")
    return pathlib.Path(javac).parent if javac else None


BIN = java_bin()
RESULT = {}


def setUpModule():
    if not BIN:
        return
    build = pathlib.Path(tempfile.mkdtemp(prefix="home-rows-classes-"))
    try:
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "8", "-Xlint:-options", "-d", build]
                       + [LAB / "src" / f"{name}.java" for name in SOURCES] + [HERE / "HomeRowsCheck.java"], check=True)
        done = subprocess.run([BIN / "java", "-cp", str(build), f"{PACKAGE}.HomeRowsCheck"], capture_output=True, text=True, timeout=120)
        RESULT["checks"] = {m.group(2): (m.group(1) == "PASS", m.group(3) or "")
                            for m in (re.match(r"(PASS|FAIL) ([^\t]*)(?:\t(.*))?$", line) for line in done.stdout.splitlines()) if m}
        RESULT["returncode"], RESULT["output"] = done.returncode, done.stdout + done.stderr
    finally:
        shutil.rmtree(build, ignore_errors=True)


@unittest.skipUnless(BIN, "needs JDK 17")
class HomeRowsTest(unittest.TestCase):
    def test_every_check_ran_and_the_program_exited_cleanly(self):
        self.assertEqual(RESULT["returncode"], 0, RESULT["output"])
        self.assertIn("ALL PASS", RESULT["output"])
        self.assertGreaterEqual(len(RESULT["checks"]), 8, RESULT["output"])


class SignInAssetsTest(unittest.TestCase):
    """No JDK: the screenshots of the sign-in guides (assets/signin, signin_shots.py) are the ones SignInGuide names, no more and no fewer, and build.py packages them;
    no user-facing word names Oh My Pi (paused, D65; #140 R6-08, R6-37)."""

    def test_the_shipped_screenshots_are_the_ones_the_guides_name(self):
        named = set(re.findall(r'"([a-z]+-[a-z]+)"', (LAB / "src" / "SignInGuide.java").read_text(encoding="utf-8")))
        shipped = {path.stem for path in (LAB / "assets" / "signin").glob("*.webp")}
        self.assertEqual(sorted(shipped), sorted(named - {"device-code", "paste-code", "paste-url", "open-link"}))
        self.assertEqual([], sorted(path.name for path in (LAB / "assets" / "signin").iterdir() if path.suffix != ".webp"))
        self.assertLess(sum(path.stat().st_size for path in (LAB / "assets" / "signin").glob("*.webp")), 400_000, "the guides' pictures stay small")
        self.assertIn('"assets/signin"', (LAB / "build.py").read_text(encoding="utf-8"))

    def test_no_user_facing_word_names_oh_my_pi(self):
        for name in ("Wording.java", "PreferencesWording.java", "AcpWording.java", "HostWording.java"):
            for number, line in enumerate((LAB / "src" / name).read_text(encoding="utf-8").splitlines(), 1):
                if "OH_MY_PI" in line or line.lstrip().startswith(("*", "/*", "//")):
                    continue  # the paused harness's name constant, and comments
                self.assertNotIn("Oh My Pi", line, f"{name}:{number}")


def make_test(name):
    def test(self):
        found = RESULT["checks"].get(name)
        self.assertIsNotNone(found, f"HomeRowsCheck did not report {name!r}:\n{RESULT['output']}")
        self.assertTrue(found[0], f"{name}: {found[1]}")
    return test


for _index, _name in enumerate(re.findall(r'check\("((?:[^"\\]|\\.)*)"', (HERE / "HomeRowsCheck.java").read_text(encoding="utf-8"))):
    setattr(HomeRowsTest, f"test_{_index:02d}", unittest.skipUnless(BIN, "needs JDK 17")(make_test(_name)))

if __name__ == "__main__":
    unittest.main()
