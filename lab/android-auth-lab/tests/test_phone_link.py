"""The phone link on the workstation: the device's listener (src/PhoneListener.java, PairingStore, Tls) and the phone's side
(src/PhoneLink.java), by tests/PhoneLinkCheck.java and tests/PhoneLinkClientCheck.java, plus the ACP additions of docs/ACP.md (the
allow-list of the ACP routes, the Linux-mode backend behind "/vm", long-polls through TLS: tests/PhoneAcpCheck.java) and the app's
enrollment client for agentd (src/AgentdEnrollment.java: tests/AgentdEnrollmentCheck.java). Real TLS 1.3 over loopback, a stub job
server and a stub agentd, software keys made with the JDK's keytool. No device, no adb, no Android classes.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Each check in the Java programs is one test here, so a failure names the case (the name is read from the source as a string literal: `check("…", …)` with a name built at run time is not found). Needs JDK 17 (JAVA_HOME, mise's temurin-17 or
PATH). Compiled for Java 8 (the app's source level) without android.jar; the app build compiles the same classes again against it.
Not covered here, on purpose: the Android Keystore key (AndroidIdentity), which the emulator and tablet runs exercise; Conscrypt's
SSLSocket (the app's TLS provider), which the long-poll's phone-gone detection depends on.
"""
import concurrent.futures
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
SOURCES = [LAB / "src" / name for name in ("Identity.java", "Tls.java", "PairingStore.java", "Spake2.java", "ShortCode.java", "PhoneListener.java", "PhoneLink.java",
                                           "Addresses.java", "JobServer.java", "HarnessModules.java", "Json.java", "Wire.java", "AgentdEnrollment.java")]
CHECKS = {"PhoneLinkCheck": "listener", "PhoneLinkClientCheck": "client", "PhoneAcpCheck": "acp", "AgentdEnrollmentCheck": "enroll", "ShortPairCheck": "shortpair"}
ARGUMENTS = {"AgentdEnrollmentCheck": [str(LAB / "src")]}  # the source directory, for the check that no log call holds a secret
PACKAGE = "com.vokativ.phoneagent.authlab"


def java_home():
    for home in (os.environ.get("JAVA_HOME"), pathlib.Path.home() / ".local/share/mise/installs/java/temurin-17"):
        if home and (pathlib.Path(home) / "bin/javac").is_file():
            return pathlib.Path(home) / "bin"
    javac = shutil.which("javac")
    return pathlib.Path(javac).parent if javac else None


BIN = java_home()
RESULTS = {}  # program -> {check name: (passed, detail)}, filled once by setUpModule


def run_program(build, program):
    """One Check program. Returns (program, its result as RESULTS holds it)."""
    done = subprocess.run([BIN / "java", "-cp", build, f"{PACKAGE}.{program}", *ARGUMENTS.get(program, [])], capture_output=True, text=True, timeout=900)
    parsed = {}
    for line in done.stdout.splitlines():
        match = re.match(r"(PASS|FAIL) ([^\t]*)(?:\t(.*))?$", line)  # a tab ends the name: names may contain ": "
        if match:
            parsed[match.group(2)] = (match.group(1) == "PASS", match.group(3) or "")
    return program, {"checks": parsed, "returncode": done.returncode, "output": done.stdout + done.stderr}


def setUpModule():
    if not BIN:
        return
    build = pathlib.Path(tempfile.mkdtemp(prefix="phonelink-classes-"))
    try:
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "8", "-Xlint:-options", "-d", build, *SOURCES,
                        HERE / "TestIdentity.java", *(HERE / (name + ".java") for name in CHECKS)], check=True)
        # The four programs run side by side. None of them depends on a port that is free by luck: what a check expects to be closed or
        # to rebind is held by a bound, never-listening socket (PhoneLinkCheck.PortHold) or waited for until the listener's thread has
        # left accept() (PhoneLinkCheck.awaitPorts), and the checks' own listeners and stubs bind port 0 and keep it. A run alone is the
        # slowest part of this file, so the programs do not wait for each other.
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(CHECKS)) as pool:
            for program, result in pool.map(lambda name: run_program(build, name), CHECKS):
                RESULTS[program] = result
    finally:
        shutil.rmtree(build, ignore_errors=True)


def make_test(program, name):
    def test(self):
        result = RESULTS[program]["checks"].get(name)
        self.assertIsNotNone(result, f"{program} did not report {name!r}:\n{RESULTS[program]['output']}")
        self.assertTrue(result[0], f"{name}: {result[1]}")
    return test


@unittest.skipUnless(BIN, "needs JDK 17")
class PhoneLinkTest(unittest.TestCase):
    def test_every_check_ran_and_the_programs_exited_cleanly(self):
        for program in CHECKS:
            self.assertIn(program, RESULTS)
            self.assertEqual(RESULTS[program]["returncode"], 0, RESULTS[program]["output"])
            self.assertIn("ALL PASS", RESULTS[program]["output"])
            self.assertGreaterEqual(len(RESULTS[program]["checks"]), 10, RESULTS[program]["output"])


def _add_tests():
    # The check names are fixed in the Java sources; reading them from there keeps this list from drifting.
    for program in CHECKS:
        source = (HERE / (program + ".java")).read_text(encoding="utf-8")
        for index, name in enumerate(re.findall(r'check\("((?:[^"\\]|\\.)*)"', source)):
            name = name.replace('\\"', '"')
            setattr(PhoneLinkTest, f"test_{CHECKS[program]}_{index:02d}", unittest.skipUnless(BIN, "needs JDK 17")(make_test(program, name)))


_add_tests()

if __name__ == "__main__":
    unittest.main()
