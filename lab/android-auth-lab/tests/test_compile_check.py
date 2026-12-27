"""build.py --compile-check (wscheck step:app-compile) needs no harness staging: it reaches javac even when the harness cache holds
only a partial manifest (stage_harnesses.py --only acp), and it fails on a compile error."""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parents[3]

BUILD = REPO / "lab/android-auth-lab/build.py"
ZXING = pathlib.Path.home() / ".phone-agent-harness-cache/zxing-core-3.5.4.jar"
JAVAC = pathlib.Path(os.environ.get("JAVA_HOME") or pathlib.Path.home() / ".local/share/mise/installs/java/temurin-17") / "bin/javac"
SDK = pathlib.Path(os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME") or pathlib.Path.home() / "Android/Sdk")


@unittest.skipUnless(ZXING.is_file() and JAVAC.is_file() and (SDK / "platforms/android-36/android.jar").is_file(), "needs JDK 17, SDK 36 and the ZXing jar")
class CompileCheckTest(unittest.TestCase):
    def test_partial_harness_manifest_does_not_stop_javac(self):
        with tempfile.TemporaryDirectory() as home:
            cache = pathlib.Path(home) / ".phone-agent-harness-cache"
            (cache / "harnesses").mkdir(parents=True)
            (cache / "zxing-core-3.5.4.jar").symlink_to(ZXING)
            (cache / "harnesses/harnesses.json").write_text('{"acp": {"version": "0", "files": {}}}')
            env = {**os.environ, "HOME": home, "ANDROID_SDK_ROOT": str(SDK), "JAVA_HOME": str(JAVAC.parent.parent)}
            done = subprocess.run([sys.executable, str(BUILD), "--compile-check"], env=env, capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("sources compiled", done.stdout)


if __name__ == "__main__":
    unittest.main()
