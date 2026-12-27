"""The spare device's dashboard on the workstation (note 34 section 5.2): the verdict and its priority, the Always on row's states, the three task counts
("unknown", never 0), the honest sign-in states, the Linux row drawn only from the capability check, the last-contact words, and the stored last contact
(at most one write a minute, removed on unpair), by tests/HostStatusCheck.java. No device, no adb. The screens themselves are driven on an emulator
(phone_client_test.py, scenarios host_*).

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH); skipped without it. The sources have no Android in them (the check reads src/HostStatus.java,
HostTasks.java, HostSnapshot.java, HostWording.java, PairingStore.java and what they use), so they compile for Java 8 without android.jar.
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
MAIN = "com.vokativ.phoneagent.authlab.HostStatusCheck"
RESULTS = {}


def java_home():
    for home in (os.environ.get("JAVA_HOME"), pathlib.Path.home() / ".local/share/mise/installs/java/temurin-17"):
        if home and (pathlib.Path(home) / "bin/javac").is_file():
            return pathlib.Path(home) / "bin"
    javac = shutil.which("javac")
    return pathlib.Path(javac).parent if javac else None


BIN = java_home()


def setUpModule():
    if not BIN:
        return
    build = pathlib.Path(tempfile.mkdtemp(prefix="hoststatus-classes-"))
    try:
        # The sources sit in src/ whatever their package, so javac finds a class on a path only through a tree that has the package's directories.
        tree = build / "tree" / "com/vokativ/phoneagent/authlab"
        tree.mkdir(parents=True)
        for source in (LAB / "src").glob("*.java"):
            (tree / source.name).symlink_to(source)
        classes = build / "classes"
        classes.mkdir()
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "8", "-Xlint:-options", "-sourcepath", build / "tree", "-d", classes,
                        LAB / "tests/HostStatusCheck.java"], check=True)
        done = subprocess.run([BIN / "java", "-cp", classes, MAIN], capture_output=True, text=True, timeout=300)
    finally:
        shutil.rmtree(build, ignore_errors=True)
    parsed = {}
    for line in done.stdout.splitlines():
        match = re.match(r"(PASS|FAIL) ([^\t]*)(?:\t(.*))?$", line)
        if match:
            parsed[match.group(2)] = (match.group(1) == "PASS", match.group(3) or "")
    RESULTS.update(checks=parsed, returncode=done.returncode, output=done.stdout + done.stderr)


def make_test(name):
    def test(self):
        result = RESULTS["checks"].get(name)
        self.assertIsNotNone(result, f"HostStatusCheck did not report {name!r}:\n{RESULTS['output']}")
        self.assertTrue(result[0], f"{name}: {result[1]}")
    return test


@unittest.skipUnless(BIN, "needs JDK 17")
class HostStatusTest(unittest.TestCase):
    def test_every_check_ran_and_the_program_exited_cleanly(self):
        self.assertEqual(RESULTS["returncode"], 0, RESULTS["output"])
        self.assertIn("ALL PASS", RESULTS["output"])
        self.assertGreaterEqual(len(RESULTS["checks"]), 14, RESULTS["output"])


def _names():
    source = (HERE / "HostStatusCheck.java").read_text(encoding="utf-8")
    return re.findall(r'check\("((?:[^"\\]|\\.)*)"', source)


for _index, _name in enumerate(_names()):
    setattr(HostStatusTest, f"test_{_index:02d}_" + re.sub(r"[^a-z0-9]+", "_", _name.lower())[:70], unittest.skipUnless(BIN, "needs JDK 17")(make_test(_name)))


if __name__ == "__main__":
    unittest.main()
