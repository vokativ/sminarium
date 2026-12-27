"""The app's ACP broker, part 3 (see test_acp_broker.py): tests/AcpCoreCheck.java (the state machine, the timers at their exact values
with a fake clock, protocol edges with scripted adapters, AcpJson, AcpLog, AcpTranscript; the review round 1 fixes: structured credentials,
titles, the gate and the stop, quarantine, bounds, settings answered once, restart recovery, the model restore), tests/AcpRedactionCheck.java
(every case of lab/client/tests/acp_redaction_fixtures.json through the app's Redactor, the broker's frame cleaning and the transcript's second
pass, and every case of acp_redaction_object_cases.json through AcpFrames.clean), the source wiring of the app-only parts that need Android
(local activity paths yield to the broker, the wake lock's owner), and the shared conformance run (lab/client/acp_conformance.py) against the real
AcpServe, restart included.

    python3 -m unittest discover -s lab/android-auth-lab/tests -p 'test_acp*.py' -v
"""
import concurrent.futures
import json
import os
import pathlib
import re
import shutil
import subprocess
import signal
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / "client"))
import acp_testlib as lib  # noqa: E402

FIXTURES = lib.REPO / "lab/client/tests/acp_redaction_fixtures.json"
OBJECT_CASES = lib.REPO / "lab/client/tests/acp_redaction_object_cases.json"
CLASSES = None
RESULTS = {}
READY = bool(lib.BIN and lib.JAR)


LEFT_BEHIND = {}  # program -> the paths its run left in its own java.io.tmpdir after it exited (it must leave none)


def remove_tree(path):
    """shutil.rmtree that also removes what a check made read-only (a session's pad)."""
    for directory, dirs, _ in os.walk(path):
        for name in dirs:
            try:
                os.chmod(os.path.join(directory, name), 0o700)
            except OSError:
                pass
    shutil.rmtree(path, ignore_errors=True)


def run_program(program, args):
    """One Check program, with a java.io.tmpdir of its own (removed here in any case). Returns (program, its result as RESULTS holds it)."""
    tmp = tempfile.mkdtemp(prefix=f"acpcheck-{program}-")
    try:
        done = subprocess.run([str(lib.BIN / "java"), f"-Djava.io.tmpdir={tmp}", "-cp", str(CLASSES), f"{lib.PACKAGE}.{program}", *args], capture_output=True,
                              text=True, timeout=600, env={**os.environ, "ACP_REDACTION_RULES": str(lib.RULES_FILE), "TMPDIR": tmp})
        LEFT_BEHIND[program] = sorted(os.listdir(tmp))
    finally:
        remove_tree(tmp)
    parsed = {}
    for line in done.stdout.splitlines():
        match = re.match(r"(PASS|FAIL) (.*?)(?:\t(.*))?$", line)
        if match:
            parsed[match.group(2)] = (match.group(1) == "PASS", match.group(3) or "")
    return program, {"checks": parsed, "returncode": done.returncode, "output": done.stdout + done.stderr}


def stop_on_sigterm(signum, frame):
    """wscheck ends a target with SIGTERM to its process group: the JVMs get it too and end through their shutdown hook; this process then raises SystemExit
    here, so the pool waits for its workers and each run_program's finally removes that program's java.io.tmpdir once its JVM has exited (no writer is left)."""
    raise SystemExit(128 + signum)


def setUpModule():
    global CLASSES
    if not READY:
        return
    if signal.getsignal(signal.SIGTERM) is signal.SIG_DFL:
        signal.signal(signal.SIGTERM, stop_on_sigterm)
    CLASSES = lib.compile_classes(extra_tests=("AcpCoreCheck", "AcpLifecycleCheck", "AcpRedactionCheck"))
    # The three programs wait on timers (the load average of a run is under 1): they run at the same time, each in its own temporary directories.
    programs = (("AcpCoreCheck", []), ("AcpLifecycleCheck", []), ("AcpRedactionCheck", [str(FIXTURES), str(OBJECT_CASES)]))
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(programs)) as pool:
        for program, result in pool.map(lambda spec: run_program(*spec), programs):
            RESULTS[program] = result


def tearDownModule():
    if CLASSES:
        shutil.rmtree(CLASSES, ignore_errors=True)


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class JavaChecksTest(unittest.TestCase):
    def test_core_check_exits_cleanly_and_every_check_ran(self):
        result = RESULTS["AcpCoreCheck"]
        self.assertEqual(result["returncode"], 0, result["output"])
        self.assertIn("ALL PASS", result["output"])
        self.assertGreaterEqual(len(result["checks"]), 43, result["output"])

    def test_each_core_check_passes(self):
        for name, (passed, detail) in RESULTS["AcpCoreCheck"]["checks"].items():
            with self.subTest(name):
                self.assertTrue(passed, detail)

    def test_lifecycle_check_runs_every_interleaving_and_the_seeded_random_run(self):
        """tests/AcpLifecycleCheck.java: one check per interleaving of the reviews (A-F01 to A-F04, A-F08, A-F09, B-04, B-05, B-10, R2-APP-01 to 06 and 08, APP-FIX-01 to 05, APP-C3-01 to 05) and the random run of 24 seeds with stale completions of every kind, crash images and damaged records."""
        result = RESULTS["AcpLifecycleCheck"]
        self.assertEqual(result["returncode"], 0, result["output"])
        self.assertIn("ALL PASS", result["output"])
        self.assertEqual(len(result["checks"]), 32, result["output"])
        for name, (passed, detail) in result["checks"].items():
            with self.subTest(name):
                self.assertTrue(passed, detail)
        self.assertIn("NOTE random: 24 seeds", result["output"])

    def test_the_redaction_fixtures_all_pass_through_the_app_redactor_and_the_broker(self):
        result = RESULTS["AcpRedactionCheck"]
        fixtures = json.loads(FIXTURES.read_text())
        self.assertEqual(result["returncode"], 0, result["output"][-3000:])
        self.assertIn("ALL PASS", result["output"])
        # Every case on the leaf, the logged frame and the transcript merge; Redactor.redact(String) itself too, except the PEM cases
        # (it masks only a key's BEGIN line; the leaf masks the whole block, see AcpFrames).
        for case in fixtures["cases"]:
            for path in ("leaf", "broker frame", "transcript merge") + (() if case["name"].startswith("PEM") else ("redactor",)):
                self.assertIn(f"{case['name']} [{path}]", result["checks"])
        self.assertTrue(any(name.startswith("pem_open") for name in result["checks"]))
        failing = [name for name, (passed, _) in result["checks"].items() if not passed]
        self.assertEqual(failing, [])

    def test_the_shared_object_cases_all_pass_on_the_leaf_and_in_a_logged_update(self):
        result = RESULTS["AcpRedactionCheck"]
        cases = json.loads(OBJECT_CASES.read_text())["cases"]
        self.assertGreaterEqual(len(cases), 8)
        for case in cases:
            for path in ("clean", "logged update"):
                key = f"object {case['name']} [{path}]"
                self.assertIn(key, result["checks"])
                self.assertTrue(result["checks"][key][0], result["checks"][key])

    def test_no_program_leaves_a_temporary_directory_behind(self):
        """Each program removes its run's temporary root itself (AcpCoreCheck.cleanUp, also from its shutdown hook), read-only pads included."""
        self.assertEqual(sorted(LEFT_BEHIND), sorted(RESULTS))
        for program, left in LEFT_BEHIND.items():
            with self.subTest(program):
                self.assertEqual(left, [], f"{program} left {left} in its java.io.tmpdir")


class SourceWiringTest(unittest.TestCase):
    """Parts of the app that need Android classes and so cannot run on the workstation: what they must call is read from the source."""

    def test_every_local_activity_that_needs_the_device_yields_to_the_broker_before_it_takes_the_lock(self):
        source = (HERE.parent / "src/AuthLabActivity.java").read_text()
        guarded = 0
        for match in re.finditer(r"(.*?)synchronized \(LOCK\) \{[^\n]*\n[^\n]*\n\s*if \(JobSessions\.acpHoldsDevice\(\)\)", source, re.S):
            before = match.group(1)
            body = before[max(before.rfind("new Thread("), 0):]
            self.assertIn("JobSessions.yieldAcpDevice(", body, "a path that checks acpHoldsDevice must yield first: " + body[:200])
            guarded += 1
        self.assertGreaterEqual(guarded, 4, "vault test, vault switch, sweep test, lab session")
        jobs = (HERE.parent / "src/JobSessions.java").read_text()
        self.assertRegex(jobs, r"static boolean yieldAcpDevice\(long waitMillis\) \{\s*AcpBroker broker = acp;\s*return broker == null \|\| broker.yieldDevice\(waitMillis\);")

    def test_end_of_a_session_releases_the_wake_lock_only_for_its_owner(self):
        source = (HERE.parent / "src/AgentService.java").read_text()
        self.assertRegex(source, r"wakeLock\.acquire\(wakeLockMillis\);\s*WAKE_OWNER\.claim\(id\);")
        self.assertRegex(source, r"if \(WAKE_OWNER\.release\(id\) && wakeLock != null && wakeLock\.isHeld\(\)\) wakeLock\.release\(\);")
        self.assertNotRegex(source, r"\n\s*if \(wakeLock != null && wakeLock\.isHeld\(\)\) wakeLock\.release\(\);")


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class ConformanceTest(unittest.TestCase):
    """lab/client/acp_conformance.py against the app broker (AcpServe, the values docs/ACP.md 9.5 says it expects)."""

    @classmethod
    def setUpClass(cls):
        try:
            import acp_conformance
        except ImportError:
            raise unittest.SkipTest("lab/client/acp_conformance.py is not there yet")
        cls.module = acp_conformance
        # The stub launcher cannot reach JobSessions (Android code), so it is given the app's own table, read from the source: one table.
        source = (HERE.parent / "src/JobSessions.java").read_text()
        # The table is `ACP_RECOMMENDED = offered(new String[][] {...});` (paused harnesses filtered out in the app); every declared row is passed.
        start = source.index("ACP_RECOMMENDED = ")
        args = []
        for name, option, value in re.findall(r'\{"([a-z]+)", "([a-z]+)", "([^"]*)"\}', source[start:source.index("});", start)]):
            args += ["--recommended", f"{name}:{option}={value}"]
        cls.server = lib.Server(CLASSES, args=args)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "server"):
            cls.server.close()

    def test_every_conformance_check_passes_or_is_skipped_with_a_reason(self):
        context = self.module.Context(f"http://127.0.0.1:{self.server.port}", self.server.token, restart=self.server.restart)
        results = self.module.run(context)
        self.assertTrue(results)
        failed = [r for r in results if r.get("result") == "FAIL"]
        self.assertEqual(failed, [], json.dumps(failed, indent=1)[:6000])
        for result in results:
            if result.get("result") == "SKIP":
                self.assertTrue(result.get("reason") or result.get("detail"), result)
        passed = [r for r in results if r.get("result") == "PASS"]
        self.assertGreaterEqual(len(passed), 20, [r.get("check") for r in results])


if __name__ == "__main__":
    unittest.main()
