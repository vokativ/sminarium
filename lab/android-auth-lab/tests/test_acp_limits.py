"""AcpLimits (src/AcpLimits.java, D86): the rules for how many tasks run at once. tests/AcpLimitsCheck.java, no device. Evidence label [ws]."""
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(HERE))
from test_jobserver import BIN, JAR  # noqa: E402


@unittest.skipUnless(BIN and JAR, "needs JDK 17 and the SDK's android-36 android.jar")
class AcpLimitsTest(unittest.TestCase):
    def test_the_rules(self):
        build = pathlib.Path(tempfile.mkdtemp(prefix="acp-limits-"))
        self.addCleanup(shutil.rmtree, build, True)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "-source", "8", "-target", "8", "-Xlint:-options", "-nowarn", "-bootclasspath", JAR, "-d", build, LAB / "src/AcpLimits.java", LAB / "src/AcpTable.java", LAB / "src/AcpJson.java"], check=True)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "17", "-cp", build, "-d", build, HERE / "AcpLimitsCheck.java"], check=True)
        done = subprocess.run([BIN / "java", "-cp", build, "com.vokativ.phoneagent.authlab.AcpLimitsCheck"], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ALL PASS", done.stdout)


if __name__ == "__main__":
    unittest.main()
