"""src/VibeLinks.java on the workstation: run by tests/VibeLinksCheck.java, no Android classes. It checks which links of the unpacked
Vibe runtime are made again: none when they read the current library folder, all of them after a reinstall (the runtime is unchanged,
the library folder is new), only the stale one, and that a bad entry of links.json is refused. Not covered, on purpose: that the app
really relinks on the device (tests the reinstall case of vibe_device_test.py) and Os.symlink itself.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH); skipped without it.
"""
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_harness_modules import BIN, PACKAGE  # noqa: E402

LAB = HERE.parent


@unittest.skipUnless(BIN, "no JDK")
class VibeLinksTest(unittest.TestCase):
    def test_the_relink_decision(self):
        with tempfile.TemporaryDirectory() as build:
            subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "8", "-Xlint:-options", "-d", build,
                            LAB / "src" / "VibeLinks.java", HERE / "VibeLinksCheck.java"], check=True)
            done = subprocess.run([BIN / "java", "-cp", build, f"{PACKAGE}.VibeLinksCheck"], capture_output=True, text=True, timeout=120)
        results = [m.groups() for m in (re.match(r"(PASS|FAIL) ([^\t]*)", line) for line in done.stdout.splitlines()) if m]
        self.assertGreaterEqual(len(results), 10, done.stdout + done.stderr)
        self.assertEqual([name for status, name in results if status == "FAIL"], [], done.stdout)
        self.assertIn("ALL PASS", done.stdout)
        self.assertIn("after a reinstall (new library folder, same runtime) every link is made again, to the new folder", [n for _, n in results])


if __name__ == "__main__":
    unittest.main()
