"""Two small rules of the sign-in (src/AgyLogin.java, src/LoginBusy.java) on the workstation, with no Android classes (issue #118, R3-02 and R3-03; owner's
live check of 12 November 2026): when Antigravity's sign-in is over and how agy is told to leave (Ctrl-C twice, then stopped), and what the phone reads out of
the device's 409 (the id of the sign-in that holds it, nothing for a task). Run by tests/LoginRulesCheck.java.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH); skipped without it. Not covered, on purpose: that SessionRunner writes the Ctrl-C into the real pty and
that agy then exits; tests/test_logins.py runs LoginFlows over a fake harness that behaves so, and the tablet is the only place with the real agy.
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
    build = pathlib.Path(tempfile.mkdtemp(prefix="login-rules-classes-"))
    try:
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "8", "-Xlint:-options", "-d", build, LAB / "src" / "AgyLogin.java", LAB / "src" / "LoginBusy.java", LAB / "src" / "PasteShape.java", LAB / "src" / "PasteRules.java", LAB / "src" / "SignInButtons.java", LAB / "src" / "Marked.java", LAB / "src" / "Wire.java", *(LAB / "src" / name for name in ("Wording.java", "AwaySetup.java", "AwayTest.java", "AwayAnswers.java", "AwayReady.java", "NetworkWatch.java", "Addresses.java", "MagicDns.java", "TailscaleState.java")), HERE / "LoginRulesCheck.java"], check=True)
        done = subprocess.run([BIN / "java", "-cp", str(build), f"{PACKAGE}.LoginRulesCheck"], capture_output=True, text=True, timeout=120)
        RESULT["checks"] = {m.group(2): (m.group(1) == "PASS", m.group(3) or "")
                            for m in (re.match(r"(PASS|FAIL) ([^\t]*)(?:\t(.*))?$", line) for line in done.stdout.splitlines()) if m}
        RESULT["returncode"], RESULT["output"] = done.returncode, done.stdout + done.stderr
    finally:
        shutil.rmtree(build, ignore_errors=True)


@unittest.skipUnless(BIN, "needs JDK 17")
class LoginRulesTest(unittest.TestCase):
    def test_every_check_ran_and_the_program_exited_cleanly(self):
        self.assertEqual(RESULT["returncode"], 0, RESULT["output"])
        self.assertIn("ALL PASS", RESULT["output"])
        self.assertGreaterEqual(len(RESULT["checks"]), 26, RESULT["output"])


def make_test(name):
    def test(self):
        found = RESULT["checks"].get(name)
        self.assertIsNotNone(found, f"LoginRulesCheck did not report {name!r}:\n{RESULT['output']}")
        self.assertTrue(found[0], f"{name}: {found[1]}")
    return test


for _index, _name in enumerate(re.findall(r'check\("((?:[^"\\]|\\.)*)"', (HERE / "LoginRulesCheck.java").read_text(encoding="utf-8"))):
    setattr(LoginRulesTest, f"test_{_index:02d}", unittest.skipUnless(BIN, "needs JDK 17")(make_test(_name)))

if __name__ == "__main__":
    unittest.main()
