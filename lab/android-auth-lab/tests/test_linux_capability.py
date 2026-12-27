"""LinuxCapability (src/LinuxCapability.java) on the workstation: the rule that decides whether the device may show or advertise Linux
mode (SDK 35+, virtualization feature, non-protected VM property, system Terminal, 4 GB RAM, 16 GB storage), its three answers
(SUPPORTED, UNSUPPORTED, UNKNOWN) on fact sets fed through a fake probe, and the short-lived kept answer, by
tests/LinuxCapabilityCheck.java. No device, no adb.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH). The class has no Android in it, so it is compiled for Java 8 (the app's source
level) without android.jar; the real facts (package manager, getprop, ActivityManager, StatFs) are LinuxMode's and are exercised on a
device.
"""
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
MAIN = "com.vokativ.phoneagent.authlab.LinuxCapabilityCheck"


def java_home():
    for home in (os.environ.get("JAVA_HOME"), pathlib.Path.home() / ".local/share/mise/installs/java/temurin-17"):
        if home and (pathlib.Path(home) / "bin/javac").is_file():
            return pathlib.Path(home) / "bin"
    javac = shutil.which("javac")
    return pathlib.Path(javac).parent if javac else None


BIN = java_home()


@unittest.skipUnless(BIN, "needs JDK 17")
class LinuxCapabilityTest(unittest.TestCase):
    def test_rule_and_kept_answer(self):
        build = pathlib.Path(tempfile.mkdtemp(prefix="linuxcapability-classes-"))
        try:
            subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "8", "-Xlint:-options", "-d", build,
                            LAB / "src/LinuxCapability.java", HERE / "LinuxCapabilityCheck.java"], check=True)
            done = subprocess.run([BIN / "java", "-cp", build, MAIN], capture_output=True, text=True, timeout=120)
        finally:
            shutil.rmtree(build, ignore_errors=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertRegex(done.stdout, r"linux-capability-check: (\d+)/\1 passed")


if __name__ == "__main__":
    unittest.main()
