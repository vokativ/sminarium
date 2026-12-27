"""Back for a screen with steps (src/StepBack.java, the state behind BackStepActivity; 21 November 2026), on the workstation with no Android classes. Run by tests/StepBackCheck.java.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Needs JDK 17; skipped without it. Not covered: the platform callback itself (phone_client_test.py's Back steps and the emulator walk in docs/PHONE_CLIENT.md).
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
SOURCES = ["StepBack"]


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
    build = pathlib.Path(tempfile.mkdtemp(prefix="step-back-classes-"))
    try:
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "8", "-Xlint:-options", "-d", build]
                       + [LAB / "src" / f"{name}.java" for name in SOURCES] + [HERE / "StepBackCheck.java"], check=True)
        done = subprocess.run([BIN / "java", "-cp", str(build), f"{PACKAGE}.StepBackCheck"], capture_output=True, text=True, timeout=120)
        RESULT["checks"] = {m.group(2): (m.group(1) == "PASS", m.group(3) or "")
                            for m in (re.match(r"(PASS|FAIL) ([^\t]*)(?:\t(.*))?$", line) for line in done.stdout.splitlines()) if m}
        RESULT["returncode"], RESULT["output"] = done.returncode, done.stdout + done.stderr
    finally:
        shutil.rmtree(build, ignore_errors=True)


@unittest.skipUnless(BIN, "needs JDK 17")
class StepBackTest(unittest.TestCase):
    def test_every_check_ran_and_the_program_exited_cleanly(self):
        self.assertEqual(RESULT["returncode"], 0, RESULT["output"])
        self.assertIn("ALL PASS", RESULT["output"])
        self.assertGreaterEqual(len(RESULT["checks"]), 4, RESULT["output"])


def make_test(name):
    def test(self):
        found = RESULT["checks"].get(name)
        self.assertIsNotNone(found, f"StepBackCheck did not report {name!r}:\n{RESULT['output']}")
        self.assertTrue(found[0], f"{name}: {found[1]}")
    return test


for _index, _name in enumerate(re.findall(r'check\("((?:[^"\\]|\\.)*)"', (HERE / "StepBackCheck.java").read_text(encoding="utf-8"))):
    setattr(StepBackTest, f"test_{_index:02d}", unittest.skipUnless(BIN, "needs JDK 17")(make_test(_name)))

if __name__ == "__main__":
    unittest.main()
