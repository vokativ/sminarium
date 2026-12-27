"""Shared plumbing of the workstation checks of the phone's ACP client (tests/test_acp_timeline.py, test_acp_board.py, test_acp_follower.py, test_acp_client_core.py, test_acp_render.py): compile the
pure-Java sources of the client with the repo's javac flags (JDK 17 compiling for Java 8, no Android classes) together with tests/AcpKit.java
and one Check class, run it, and turn its PASS/FAIL lines into one unittest each, so a failure names the check. Needs JDK 17 (JAVA_HOME, mise's
temurin-17 or PATH); skipped without it.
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
# PhoneLink and what it pulls in (as test_phone_link.py), then the client core.
SOURCES = ("Identity", "Tls", "PairingStore", "Spake2", "ShortCode", "PhoneListener", "PhoneLink", "Addresses", "JobServer", "HarnessModules", "Json", "Wire", "AgentdEnrollment", "TaskRecord",
           "AcpValues", "AcpTimeline", "AcpBoard", "AcpAsks", "AcpAsksLog", "AcpFollower", "AcpLink", "AcpPermission", "AcpElicit", "AcpModes", "AcpMarkdown", "AcpDiff", "AcpTar",
           "AcpRecords", "AcpBackends", "ReportForm", "AcpImages", "AcpDocs", "AcpFileTypes", "AcpUri", "AcpUsage", "AcpCache", "Redactor", "AcpWording", "Wording", "AwayReady", "AwaySetup", "AwayTest", "MagicDns", "TailscaleState", "AcpImportSelection", "AcpImportCount", "AcpSteering", "AcpCreateFlow", "AcpBlank", "AcpPick", "AcpLastTask", "AcpLinks", "Preferences", "PreferencesWording", "AcpNoteFreeze", "AcpSubmitFence", "AcpPaths", "AcpThinking", "AcpPhotos", "AcpVibeMode", "AcpHtml", "AcpPreview", "AcpPng", "BrowserRules", "AcpTransfer", "AcpBrowserLive", "AcpBrowserPace")


def java_bin():
    for home in (os.environ.get("JAVA_HOME"), pathlib.Path.home() / ".local/share/mise/installs/java/temurin-17"):
        if home and (pathlib.Path(home) / "bin/javac").is_file():
            return pathlib.Path(home) / "bin"
    javac = shutil.which("javac")
    return pathlib.Path(javac).parent if javac else None


BIN = java_bin()


class Run:
    """One Check class: compiled and run once per test module (setUpModule), read per test."""

    def __init__(self, check_class, args=(), extra=()):
        self.check_class = check_class
        self.extra = tuple(extra)  # more pure-Java sources of src/ this one check needs (names without .java)
        self.args = [str(arg) for arg in args]  # handed to the Check class's main (the shared fixture files it reads)
        self.checks, self.returncode, self.output = {}, None, ""

    def setup(self):
        if not BIN:
            return
        build = pathlib.Path(tempfile.mkdtemp(prefix="acp-client-classes-"))
        try:
            subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "8", "-Xlint:-options", "-d", build,
                            *[LAB / "src" / f"{name}.java" for name in SOURCES + self.extra], HERE / "AcpKit.java", HERE / f"{self.check_class}.java"], check=True)
            done = subprocess.run([BIN / "java", "-cp", str(build), f"{PACKAGE}.{self.check_class}", *self.args], capture_output=True, text=True, timeout=300)
            self.checks = {m.group(2): (m.group(1) == "PASS", m.group(3) or "")
                           for m in (re.match(r"(PASS|FAIL) ([^\t]*)(?:\t(.*))?$", line) for line in done.stdout.splitlines()) if m}
            self.returncode, self.output = done.returncode, done.stdout + done.stderr
        finally:
            shutil.rmtree(build, ignore_errors=True)

    def names(self):
        return re.findall(r'check\("((?:[^"\\]|\\.)*)"', (HERE / f"{self.check_class}.java").read_text(encoding="utf-8"))

    def test_class(self, class_name, module, minimum):
        """A TestCase with one test for the clean exit and one per check of the Check class."""
        run = self

        def test_every_check_ran_and_the_program_exited_cleanly(self):
            self.assertEqual(run.returncode, 0, run.output)
            self.assertIn("ALL PASS", run.output)
            self.assertGreaterEqual(len(run.checks), minimum, run.output)

        def make_test(name):
            def test(self):
                found = run.checks.get(name)
                self.assertIsNotNone(found, f"{run.check_class} did not report {name!r}:\n{run.output}")
                self.assertTrue(found[0], f"{name}: {found[1]}")
            return test

        members = {"__module__": module, "test_every_check_ran_and_the_program_exited_cleanly": test_every_check_ran_and_the_program_exited_cleanly}
        for index, name in enumerate(self.names()):
            members[f"test_{index:02d}"] = make_test(name)
        for key, value in list(members.items()):
            if key.startswith("test"):
                members[key] = unittest.skipUnless(BIN, "needs JDK 17")(value)
        return type(class_name, (unittest.TestCase,), members)
