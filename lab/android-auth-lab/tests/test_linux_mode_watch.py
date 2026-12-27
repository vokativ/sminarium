"""LinuxModeWatch (src/LinuxModeWatch.java) on the workstation: its state machine on a fake clock and its probe against stub
servers on loopback (agentd's 401, a refusal, a reset, a hang ...), by tests/LinuxModeWatchCheck.java. No device, no adb.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH). The class has no Android in it, so it is compiled for Java 8 (the app's
source level) without android.jar; the app build compiles it again, with LinuxMode, against android.jar.
"""
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
MAIN = "com.vokativ.phoneagent.authlab.LinuxModeWatchCheck"


def java_home():
    for home in (os.environ.get("JAVA_HOME"), pathlib.Path.home() / ".local/share/mise/installs/java/temurin-17"):
        if home and (pathlib.Path(home) / "bin/javac").is_file():
            return pathlib.Path(home) / "bin"
    javac = shutil.which("javac")
    return pathlib.Path(javac).parent if javac else None


BIN = java_home()


@unittest.skipUnless(BIN, "needs JDK 17")
class LinuxModeWatchTest(unittest.TestCase):
    def test_state_machine_and_probe(self):
        build = pathlib.Path(tempfile.mkdtemp(prefix="linuxmode-classes-"))
        try:
            subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "8", "-Xlint:-options", "-d", build,
                            LAB / "src/LinuxModeWatch.java", HERE / "LinuxModeWatchCheck.java"], check=True)
            done = subprocess.run([BIN / "java", "-cp", build, MAIN], capture_output=True, text=True, timeout=120)
        finally:
            shutil.rmtree(build, ignore_errors=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertRegex(done.stdout, r"linux-mode-watch-check: (\d+)/\1 passed")


if __name__ == "__main__":
    unittest.main()
