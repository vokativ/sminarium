"""HarnessLaunch (src/HarnessLaunch.java) builds the same process for every harness and action as the recipe did inside
SessionRunner.run before it moved (docs/ACP.md section 9.2, shared launch recipe).

    python3 -m unittest lab/android-auth-lab/tests/test_launch_recipe.py -v

tests/capture_launch_golden.py cuts the original recipe out of git history, runs it against a fake device and writes
tests/fixtures/launch-golden.jsonl: 676 cases (every harness, action, provider, model, job or task, smoke or full tools, two
timeouts, no DNS; the first 578 are the other harnesses', the last 98 Mistral Vibe's, from the Vibe branch's own recipe, see
capture_launch_golden.py). tests/HarnessLaunchCheck.java runs HarnessLaunch over the same cases and compares line by line: argv,
environment (in order), working directory, pty flag, the verifier tools' environment, the error text and the order of every
directory, link, write and asset read. Needs JDK 17 and the SDK's android-36 android.jar (compile only), and git for the
re-capture. No Android classes run.
"""
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
COMMON = LAB.parent / "android-lab-common/src/com/vokativ/phoneagent/lab"
sys.path.insert(0, str(HERE))
import capture_launch_golden  # noqa: E402

GOLDEN = HERE / "fixtures" / "launch-golden.jsonl"
ACP_GOLDEN = HERE / "fixtures" / "acp-golden.jsonl"  # the ACP commands (milestone 2): written from HarnessLaunch and reviewed by hand, not captured from older code
PACKAGE = "com.vokativ.phoneagent.authlab"


def java_home():
    for home in (os.environ.get("JAVA_HOME"), pathlib.Path.home() / ".local/share/mise/installs/java/temurin-17"):
        if home and (pathlib.Path(home) / "bin/javac").is_file():
            return pathlib.Path(home) / "bin"
    javac = shutil.which("javac")
    return pathlib.Path(javac).parent if javac else None


def android_jar():
    for sdk in (os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"), pathlib.Path.home() / "Android/Sdk"):
        if sdk and (pathlib.Path(sdk) / "platforms/android-36/android.jar").is_file():
            return pathlib.Path(sdk) / "platforms/android-36/android.jar"
    return None


BIN = java_home()
JAR = android_jar()
RESULT = {}


def setUpModule():
    if not (BIN and JAR):
        return
    build = pathlib.Path(tempfile.mkdtemp(prefix="launch-recipe-"))
    try:
        # The app's flags: Java 8 source against android.jar, so HarnessLaunch cannot use anything the app lacks.
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "-source", "8", "-target", "8", "-Xlint:-options", "-nowarn", "-bootclasspath", JAR,
                        "-d", build, LAB / "src/HarnessLaunch.java", LAB / "src/AcpRuntime.java", LAB / "src/JobServer.java", LAB / "src/HarnessModules.java", LAB / "src/Json.java", COMMON / "ProcessSupervisor.java",
                        COMMON / "LabFiles.java", LAB / "src/LoginLinkChannel.java"], check=True)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "17", "-cp", build, "-d", build, HERE / "LaunchCases.java",
                        HERE / "HarnessLaunchCheck.java"], check=True)
        done = subprocess.run([BIN / "java", "-cp", build, f"{PACKAGE}.HarnessLaunchCheck", GOLDEN, ACP_GOLDEN] + (["--write"] if os.environ.get("WRITE_ACP_GOLDEN") else []),
                              capture_output=True, text=True, timeout=300)
        RESULT["done"] = done
        RESULT["checks"] = {}
        for line in done.stdout.splitlines():
            match = re.match(r"(PASS|FAIL) ([^\t]*)(?:\t(.*))?$", line)
            if match:
                RESULT["checks"][match.group(2)] = (match.group(1) == "PASS", match.group(3) or "")
    finally:
        shutil.rmtree(build, ignore_errors=True)


@unittest.skipUnless(BIN and JAR, "needs JDK 17 and the SDK's android-36 android.jar")
class LaunchRecipeTest(unittest.TestCase):
    def test_check_exits_cleanly(self):
        done = RESULT["done"]
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ALL PASS", done.stdout)

    def test_every_harness_and_action_was_compared(self):
        names = set(RESULT["checks"])
        for harness in ("codex", "pi", "omp", "claude", "agy", "test-shell", "vibe"):
            for action in ("login", "status", "logout", "run"):
                self.assertIn(f"launch {harness} {action}", names)

    def test_no_group_differs(self):
        for name, (passed, detail) in RESULT["checks"].items():
            self.assertTrue(passed, f"{name}: {detail}")

    def test_the_golden_has_every_case_and_covers_the_error_paths(self):
        lines = GOLDEN.read_text().splitlines()
        self.assertEqual(len(lines), 676)
        text = GOLDEN.read_text()
        for message in ("pi run needs model", "omp run needs model", "omp supports login, status and run", "agy supports login and run only",
                        "No DNS servers on the active network", "vibe run needs model"):
            self.assertIn(message, text)
        # Vibe's cases are appended: nothing before them changed when Vibe was merged.
        self.assertFalse(any('{"case":"vibe ' in line for line in lines[:578]))
        self.assertTrue(all('{"case":"vibe ' in line for line in lines[578:]))
        self.assertIn('"pty":true', text)  # agy's TUI sign-in
        self.assertIn("deleteTree <FILES>/omp-natives/17.0.0", text)  # OMP's stale native directory

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_the_golden_is_what_the_original_code_produces(self):
        # The golden was captured from two old commits; a copy with fresh history (the public copy, D98) does not have them.
        for revision in (capture_launch_golden.ORIGINAL, capture_launch_golden.VIBE_ORIGINAL):
            if subprocess.run(["git", "-C", str(capture_launch_golden.LAB), "cat-file", "-e", revision + "^{commit}"], capture_output=True).returncode:
                self.skipTest(f"commit {revision} is not in this repository's history (a fresh-history copy)")
        self.assertEqual(capture_launch_golden.capture(), GOLDEN.read_text())


if __name__ == "__main__":
    unittest.main()
