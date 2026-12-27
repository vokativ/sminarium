"""What the sign-in screen keeps across a restart of itself (src/SignInLink.java), on the workstation with no Android classes: the one-time
sign-in link (a Vibe link carries a token that signs in whoever opens it) is never written to the saved state, only whether the page was
opened, and a restarted screen holds no address until the device answers again. Run by tests/SignInLinkCheck.java.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH); skipped without it. Not covered, on purpose: that PhoneActivity puts its link through
SignInLink (the screen needs a device).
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
    build = pathlib.Path(tempfile.mkdtemp(prefix="sign-in-link-classes-"))
    try:
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "8", "-Xlint:-options", "-d", build, LAB / "src" / "SignInLink.java", HERE / "SignInLinkCheck.java"], check=True)
        done = subprocess.run([BIN / "java", "-cp", str(build), f"{PACKAGE}.SignInLinkCheck"], capture_output=True, text=True, timeout=120)
        RESULT["checks"] = {m.group(2): (m.group(1) == "PASS", m.group(3) or "")
                            for m in (re.match(r"(PASS|FAIL) ([^\t]*)(?:\t(.*))?$", line) for line in done.stdout.splitlines()) if m}
        RESULT["returncode"], RESULT["output"] = done.returncode, done.stdout + done.stderr
    finally:
        shutil.rmtree(build, ignore_errors=True)


@unittest.skipUnless(BIN, "needs JDK 17")
class SignInLinkTest(unittest.TestCase):
    def test_every_check_ran_and_the_program_exited_cleanly(self):
        self.assertEqual(RESULT["returncode"], 0, RESULT["output"])
        self.assertIn("ALL PASS", RESULT["output"])
        self.assertGreaterEqual(len(RESULT["checks"]), 4, RESULT["output"])


def make_test(name):
    def test(self):
        found = RESULT["checks"].get(name)
        self.assertIsNotNone(found, f"SignInLinkCheck did not report {name!r}:\n{RESULT['output']}")
        self.assertTrue(found[0], f"{name}: {found[1]}")
    return test


for _index, _name in enumerate(re.findall(r'check\("((?:[^"\\]|\\.)*)"', (HERE / "SignInLinkCheck.java").read_text(encoding="utf-8"))):
    setattr(SignInLinkTest, f"test_{_index:02d}", unittest.skipUnless(BIN, "needs JDK 17")(make_test(_name)))

if __name__ == "__main__":
    unittest.main()
