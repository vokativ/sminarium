"""src/DotenvResidue.java on the workstation: run by tests/DotenvResidueCheck.java, no Android classes. It checks what the vault does with the
python-dotenv temporary file (.vibe/.tmp_*) an interrupted key write leaves (FC4-1-02): a complete newer one becomes the credential file
(so the seal holds it), an older one, a repeat and a fragment are deleted only once a sealed copy exists, anything that cannot be established
is unresolved. Not covered here, on purpose: the files and the vault (VaultTest's dotenv_* checks run on the device).

    python3 -m unittest lab/android-auth-lab/tests/test_dotenv_residue.py -v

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
class DotenvResidueTest(unittest.TestCase):
    def test_what_becomes_of_a_dotenv_temporary_file(self):
        with tempfile.TemporaryDirectory() as build:
            subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "8", "-Xlint:-options", "-d", build,
                            LAB / "src" / "DotenvResidue.java", HERE / "DotenvResidueCheck.java"], check=True)
            done = subprocess.run([BIN / "java", "-cp", build, f"{PACKAGE}.DotenvResidueCheck"], capture_output=True, text=True, timeout=120)
        results = [m.groups() for m in (re.match(r"(PASS|FAIL) ([^\t]*)", line) for line in done.stdout.splitlines()) if m]
        self.assertGreaterEqual(len(results), 9, done.stdout + done.stderr)
        self.assertEqual([name for status, name in results if status == "FAIL"], [], done.stdout)
        self.assertIn("ALL PASS", done.stdout)


if __name__ == "__main__":
    unittest.main()
