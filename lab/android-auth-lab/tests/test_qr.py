"""The pairing code on the workstation: src/Qr.java, the encoder QrView draws and the reader ScanActivity uses, run by tests/QrCheck.java
with the pinned ZXing core jar (the build's input, ~/.phone-agent-harness-cache/zxing-core-3.5.4.jar, checked against the lock) and no
Android classes. It checks that every pairing offer the device can make fits a QR code and reads back exactly, in any quarter turn and
from a camera plane with padded rows, and that another QR code reads but is not taken for an offer. Not covered, on purpose: the
camera itself and the preview (ScanActivity's Camera2 code), which need a device.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH) and the jar; skipped without either.
"""
import hashlib
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
JAR = pathlib.Path.home() / ".phone-agent-harness-cache" / "zxing-core-3.5.4.jar"
JAR_SHA256 = "71de5d89341b5fcf5dd89da7f44e84d825d0e084cdf3ec77c9abe26b0f0ceb13"
SOURCES = [LAB / "src" / name for name in ("Qr.java", "Identity.java", "Tls.java", "PairingStore.java", "Spake2.java", "ShortCode.java", "PhoneListener.java", "PhoneLink.java",
                                           "Addresses.java", "JobServer.java", "HarnessModules.java", "Json.java", "Wire.java")]
PACKAGE = "com.vokativ.phoneagent.authlab"


def java_bin():
    for home in (os.environ.get("JAVA_HOME"), pathlib.Path.home() / ".local/share/mise/installs/java/temurin-17"):
        if home and (pathlib.Path(home) / "bin/javac").is_file():
            return pathlib.Path(home) / "bin"
    javac = shutil.which("javac")
    return pathlib.Path(javac).parent if javac else None


BIN = java_bin()
HAVE_JAR = JAR.is_file() and hashlib.sha256(JAR.read_bytes()).hexdigest() == JAR_SHA256
RESULT = {}


def setUpModule():
    if not (BIN and HAVE_JAR):
        return
    build = pathlib.Path(tempfile.mkdtemp(prefix="qr-classes-"))
    try:
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "8", "-Xlint:-options", "-cp", JAR, "-d", build, *SOURCES, HERE / "QrCheck.java"], check=True)
        page = re.search(r'static final String APP_PAGE = "([^"]*)";', (LAB / "src" / "Wording.java").read_text(encoding="utf-8"))
        done = subprocess.run([BIN / "java", f"-DappPage={page.group(1) if page else ''}", "-cp", f"{build}{os.pathsep}{JAR}", f"{PACKAGE}.QrCheck"], capture_output=True, text=True, timeout=300)
        RESULT["checks"] = {m.group(2): (m.group(1) == "PASS", m.group(3) or "")
                            for m in (re.match(r"(PASS|FAIL) ([^\t]*)(?:\t(.*))?$", line) for line in done.stdout.splitlines()) if m}
        RESULT["returncode"], RESULT["output"] = done.returncode, done.stdout + done.stderr
    finally:
        shutil.rmtree(build, ignore_errors=True)


@unittest.skipUnless(BIN and HAVE_JAR, "needs JDK 17 and the pinned ZXing jar")
class QrTest(unittest.TestCase):
    def test_every_check_ran_and_the_program_exited_cleanly(self):
        self.assertEqual(RESULT["returncode"], 0, RESULT["output"])
        self.assertIn("ALL PASS", RESULT["output"])
        self.assertGreaterEqual(len(RESULT["checks"]), 7, RESULT["output"])


def make_test(name):
    def test(self):
        found = RESULT["checks"].get(name)
        self.assertIsNotNone(found, f"QrCheck did not report {name!r}:\n{RESULT['output']}")
        self.assertTrue(found[0], f"{name}: {found[1]}")
    return test


for _index, _name in enumerate(re.findall(r'check\("((?:[^"\\]|\\.)*)"', (HERE / "QrCheck.java").read_text(encoding="utf-8"))):
    setattr(QrTest, f"test_{_index:02d}", unittest.skipUnless(BIN and HAVE_JAR, "needs JDK 17 and the pinned ZXing jar")(make_test(_name)))

if __name__ == "__main__":
    unittest.main()
