"""The Linux-mode sign-in check on the phone and the wording of the Linux label, its modal and the licences sentence, on the workstation with no
Android classes (src/LinuxSignIns.java, AcpWording, Wording, HostWording). Run by tests/LinuxSignInsCheck.java.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH); skipped without it. Not covered, on purpose: that the screens draw it (the emulator scenario does).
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
SOURCES = ["LinuxSignIns", "Wording", "AwaySetup", "AwayTest", "AwayAnswers", "AwayReady", "NetworkWatch", "Addresses", "MagicDns", "TailscaleState"]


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
    build = pathlib.Path(tempfile.mkdtemp(prefix="linux-signins-classes-"))
    try:
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "8", "-Xlint:-options", "-d", build]
                       + [LAB / "src" / f"{name}.java" for name in SOURCES] + [HERE / "LinuxSignInsCheck.java"], check=True)
        done = subprocess.run([BIN / "java", "-cp", str(build), f"{PACKAGE}.LinuxSignInsCheck"], capture_output=True, text=True, timeout=120)
        RESULT["checks"] = {m.group(2): (m.group(1) == "PASS", m.group(3) or "")
                            for m in (re.match(r"(PASS|FAIL) ([^\t]*)(?:\t(.*))?$", line) for line in done.stdout.splitlines()) if m}
        RESULT["returncode"], RESULT["output"] = done.returncode, done.stdout + done.stderr
    finally:
        shutil.rmtree(build, ignore_errors=True)


@unittest.skipUnless(BIN, "needs JDK 17")
class LinuxSignInsTest(unittest.TestCase):
    def test_every_check_ran_and_the_program_exited_cleanly(self):
        self.assertEqual(RESULT["returncode"], 0, RESULT["output"])
        self.assertIn("ALL PASS", RESULT["output"])
        self.assertGreaterEqual(len(RESULT["checks"]), 3, RESULT["output"])


def make_test(name):
    def test(self):
        found = RESULT["checks"].get(name)
        self.assertIsNotNone(found, f"LinuxSignInsCheck did not report {name!r}:\n{RESULT['output']}")
        self.assertTrue(found[0], f"{name}: {found[1]}")
    return test


for _index, _name in enumerate(re.findall(r'check\("((?:[^"\\]|\\.)*)"', (HERE / "LinuxSignInsCheck.java").read_text(encoding="utf-8"))):
    setattr(LinuxSignInsTest, f"test_{_index:02d}", unittest.skipUnless(BIN, "needs JDK 17")(make_test(_name)))


def constant(source, name):
    """The text of `static final String NAME = "…";` in a Java source (escapes \\n and \\" resolved), or None."""
    found = re.search(r"static final String " + name + r' = ((?:"(?:[^"\\]|\\.)*"\s*\+?\s*)+);', source)
    if not found:
        return None
    return "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', found.group(1))).encode().decode("unicode_escape")


class LinuxWordingTest(unittest.TestCase):
    """The label, the modal and the licences sentence of the spare device's Settings, read from the sources (AcpWording and HostWording pull in
    too much to compile alone)."""

    ACP = (LAB / "src" / "AcpWording.java").read_text(encoding="utf-8")
    HOST = (LAB / "src" / "HostWording.java").read_text(encoding="utf-8")

    def test_the_label_is_one_constant_without_debian(self):
        self.assertIn("static String backendName(boolean vm) { return vm ? BACKEND_LINUX : \"In the app\"; }", self.ACP)
        label = constant(self.ACP, "BACKEND_LINUX")
        self.assertTrue(label and "Debian" not in label, label)
        self.assertEqual(self.ACP.count("BACKEND_LINUX"), 2)  # the constant and its one use
        self.assertEqual(self.ACP.count(chr(34) + label + chr(34)), 1)
        for name in ("AcpNewActivity", "AcpImportActivity"):  # both screens take it through WhereChooser, never a string of their own
            source = (LAB / "src" / f"{name}.java").read_text(encoding="utf-8")
            self.assertIn("WhereChooser.build(", source)
            self.assertNotIn("backendName(", source)

    def test_the_modal_text(self):
        body = self.ACP[self.ACP.index("static String linuxInfoBody"):self.ACP.index("static final String LINUX_INFO_MORE")]
        text = "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', body)).encode().decode("unicode_escape")
        self.assertLessEqual(len(text.split()) + 2, 120)  # with "Read more:"
        self.assertIn("Most people never need it, but it offers easier automatic upgrades of the harnesses", text)
        self.assertIn("harnesses (the programs that run an agent's AI model)", text)
        self.assertNotIn("The app works fine without it", text)
        self.assertIn("Debian", text)
        self.assertIn("virtual machine", text)
        for banned in ("host", "server", "hub", "home device"):  # D61
            self.assertNotIn(banned, text.lower())

    def test_the_modal_links(self):
        links = re.findall(r'\{"[^"]*(?:\\"[^"]*)*", "(https://en\.wikipedia\.org/wiki/[^"]+)"\}', self.ACP)
        self.assertEqual(links, ["https://en.wikipedia.org/wiki/Virtual_machine", "https://en.wikipedia.org/wiki/Debian",
                                 "https://en.wikipedia.org/wiki/Linux", "https://en.wikipedia.org/wiki/Agent_harness",
                                 "https://en.wikipedia.org/wiki/Android_16#Linux_terminal"])

    def test_the_spare_devices_settings_carry_the_same_sentence(self):
        sentence = "Based on a lot of good work from the open source community. Here are the licences."
        self.assertEqual(constant(self.HOST, "LICENCES_NOTE"), sentence)
        self.assertEqual(constant(self.HOST, "LICENCES"), "Licences")
        self.assertIn("HostWording.LICENCES_NOTE", (LAB / "src" / "HostSettingsActivity.java").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
