"""The phone's away-from-home logic on the workstation (D31): src/AwaySetup.java (the stored state), src/AwayTest.java (the whole at-home test), src/AwayAnswers.java (what the away buttons do, including a save that fails) and
the sentences of src/Wording.java, run by tests/AwaySetupCheck.java with no Android classes. It checks when the card appears (after the first
successful task), what "Only at home" and "Show me" store, which checklist rows the app may tick (never the two the user confirms), the gate
(Wi-Fi of any kind stops the test, including a Wi-Fi with no INTERNET capability), the place and failure choice (real prefix lengths, a /23 home,
a visited network that reuses the device's addresses staying "maybe"; 30 seconds off the home Wi-Fi with validated internet, 5 minutes otherwise, and a
phone that is plainly away and has no validated internet told so, never one that may be on the device's Wi-Fi), getting the device's Tailscale address on record before the checklist says to turn Wi-Fi off (the attempts repeat, a refusal shows the unpaired screen), the key-expiry reminder (day 150, snooze, signing in again, expiry off), the
whole test on fakes (pass, Wi-Fi on, no data, a network change during the request, learning the address first, a refusal, no answer, a result that
cannot be saved), another device, a failed write and unreadable data, and that each failure sentence and the sentences of flow-research/19 are what
the phone shows. Not covered, on purpose: the screens (AwayActivity, AwayViews, PhoneActivity, TaskActivity) and AndroidNetwork, which need a device.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH); skipped without it.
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
    build = pathlib.Path(tempfile.mkdtemp(prefix="away-setup-classes-"))
    try:
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "8", "-Xlint:-options", "-d", build, LAB / "src" / "AwaySetup.java", LAB / "src" / "AwayTest.java", LAB / "src" / "AwayAnswers.java", LAB / "src" / "AwayReady.java", LAB / "src" / "NetworkWatch.java", LAB / "src" / "Wording.java", LAB / "src" / "Addresses.java", LAB / "src" / "AwayWording.java", LAB / "src" / "AwayGuide.java", LAB / "src" / "TailscaleState.java", LAB / "src" / "MagicDns.java", LAB / "src" / "Marked.java", HERE / "AwaySetupCheck.java"], check=True)
        done = subprocess.run([BIN / "java", "-cp", str(build), f"{PACKAGE}.AwaySetupCheck"], capture_output=True, text=True, timeout=120)
        RESULT["checks"] = {m.group(2): (m.group(1) == "PASS", m.group(3) or "")
                            for m in (re.match(r"(PASS|FAIL) ([^\t]*)(?:\t(.*))?$", line) for line in done.stdout.splitlines()) if m}
        RESULT["returncode"], RESULT["output"] = done.returncode, done.stdout + done.stderr
    finally:
        shutil.rmtree(build, ignore_errors=True)


@unittest.skipUnless(BIN, "needs JDK 17")
class AwaySetupTest(unittest.TestCase):
    def test_every_check_ran_and_the_program_exited_cleanly(self):
        self.assertEqual(RESULT["returncode"], 0, RESULT["output"])
        self.assertIn("ALL PASS", RESULT["output"])
        self.assertGreaterEqual(len(RESULT["checks"]), 20, RESULT["output"])


def make_test(name):
    def test(self):
        found = RESULT["checks"].get(name)
        self.assertIsNotNone(found, f"AwaySetupCheck did not report {name!r}:\n{RESULT['output']}")
        self.assertTrue(found[0], f"{name}: {found[1]}")
    return test


for _index, _name in enumerate(re.findall(r'check\("((?:[^"\\]|\\.)*)"', (HERE / "AwaySetupCheck.java").read_text(encoding="utf-8"))):
    setattr(AwaySetupTest, f"test_{_index:02d}", unittest.skipUnless(BIN, "needs JDK 17")(make_test(_name)))

if __name__ == "__main__":
    unittest.main()
