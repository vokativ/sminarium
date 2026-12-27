"""The real `build()` of all four lab build scripts (auth lab, tools lab, Pi-node and OMP probes), driven through
success, failure and Ctrl-C with the heavy steps stubbed (the SDK tools, the Termux closures, the runtime payloads).

What they pin down about the run directory a build leaves behind. After a good build: the APK exists when COMPLETE is written;
`staging/` is removed; then prune runs once for this run while the run's lock is still held (so no other build's prune can
take its output, however long that prune lasts); then the lock is released. After a failure or an interrupt: `staging/` is gone, the lock is
released, there is no COMPLETE and the after-success prune did not run (every build() prunes once before its body, in every mode, so a killed run's leftovers go at once: that one prune is the only one a failed build makes). Retention writes nothing to stderr or stdout (its report is the file
`.lab-prune.log`). Remove `build_run.close()`, `build_run.complete()`, `build_run.release()` or the prune call from any one
script and a test of that script fails.

What is real: the build scripts' own code from `build()` down to the stubs, `BuildRun`, `lab_retention`, the zip writing, the
digests, the provenance. What is stubbed: external programs (javac, d8, aapt2, keytool, zipalign, apksigner: a fake that writes
a plausible file), and the functions that read the staged cache (`native_closure`, `runtime_payload`,
`library_closure`, `collect_tools` and the auth lab's native builders and input lock).
"""
import argparse
import contextlib
import json
import fcntl
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import types
import unittest
import zipfile
from unittest import mock

LAB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAB / "android-lab-common"))
import lab_retention as lr  # noqa: E402

_modules = {}


def load(lab):
    if lab not in _modules:
        spec = importlib.util.spec_from_file_location("build_under_test_" + lab.replace("-", "_"), LAB / lab / "build.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _modules[lab] = module
    return _modules[lab]


# A minimal ELF64 header with one PT_LOAD aligned to 16 KB: what the fake native builds write (lab/android-lab-common/native_alignment.py).
ALIGNED_ELF = (b"\x7fELF\x02\x01\x01" + bytes(9) + struct.pack("<HHIQQQIHHHHHH", 3, 183, 1, 0, 64, 0, 0, 64, 56, 1, 0, 0, 0)
               + struct.pack("<IIQQQQQQ", 1, 5, 0, 0, 0, 120, 120, 16384))


class Interrupted(KeyboardInterrupt):
    pass


def fake_run_command(actual, recorded, commands, environment):
    """Stands in for every external build program: writes the file the real one would, returns what the scripts read."""
    args = [str(a) for a in actual]
    tool, stderr = Path(args[0]).name, b""
    if tool == "javac":
        if "-version" in args:
            stderr = b"javac 17.0.1\n"
        elif "-d" in args:
            target = Path(args[args.index("-d") + 1])
            target.mkdir(parents=True, exist_ok=True)
            (target / "Fake.class").write_bytes(b"\xca\xfe\xba\xbe")
    elif tool == "d8":
        Path(args[args.index("--output") + 1], "classes.dex").write_bytes(b"dex\n035\0")
    elif tool == "aapt2":
        with zipfile.ZipFile(args[args.index("-o") + 1], "w") as archive:
            archive.writestr("AndroidManifest.xml", "manifest")
    elif tool == "keytool":
        if "-genkeypair" in args:
            Path(args[args.index("-keystore") + 1]).write_bytes(b"lab key")
        else:
            Path(args[args.index("-file") + 1]).write_bytes(b"certificate")
    elif tool == "zipalign":
        if "-c" not in args:     # `zipalign -c` only checks
            shutil.copyfile(args[-2], args[-1])
    elif tool == "apksigner":
        shutil.copyfile(args[-1], args[args.index("--out") + 1])
    commands.append({"argv": recorded, "stdout": "", "stderr": stderr.decode()})
    return subprocess.CompletedProcess(args, 0, b"", stderr)


class BuilderTest:
    """Mixin with the shared tests; the concrete classes below add unittest.TestCase."""
    LAB = None
    APK = None
    ROOT = None          # the lab's default root is ~/.phone-based-agent-android-lab-<ROOT>

    def setUp(self):
        if sys.platform != "linux":
            self.skipTest("Linux only")
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="builder-test-")))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir(mode=0o700)
        self.out = self.tmp / "out"
        self.sdk, self.jdk = self.fake_toolchain()
        old_umask = os.umask(0o077)
        self.addCleanup(os.umask, old_umask)
        env = mock.patch.dict(os.environ, {"HOME": str(self.home), "JAVA_HOME": str(self.jdk)})
        env.start()
        self.addCleanup(env.stop)
        self.module = load(self.LAB)

    def fake_toolchain(self):
        sdk, jdk = self.tmp / "sdk", self.tmp / "jdk"
        tools = sdk / "build-tools" / "36.0.0"
        for relative in ("platforms/android-36/android.jar", "build-tools/36.0.0/aapt2", "build-tools/36.0.0/d8",
                         "build-tools/36.0.0/zipalign", "build-tools/36.0.0/apksigner", "build-tools/36.0.0/lib/d8.jar",
                         "build-tools/36.0.0/lib/apksigner.jar"):
            (sdk / relative).parent.mkdir(parents=True, exist_ok=True)
            (sdk / relative).write_bytes(relative.encode())
        (tools / "source.properties").write_text("Pkg.Revision=36.0.0\n")
        (jdk / "bin").mkdir(parents=True)
        for tool in ("javac", "java", "keytool"):
            (jdk / "bin" / tool).write_bytes(tool.encode())
        return sdk, jdk

    def arguments(self, **kw):
        values = dict(output=str(self.out), stream=None, keep=3, min_free_gb=0.0, verify_only=False, update_lock=False,
                      against=None, sdk=str(self.sdk), **self.extra())
        values.update(kw)
        return argparse.Namespace(**values)

    def extra(self):
        return {}

    def heavy(self):
        """ExitStack of the stubs a full build needs."""
        raise NotImplementedError

    def first_step(self, stack, error):
        """Make the first step of the build body raise `error`."""
        raise NotImplementedError

    def test_keep_pinned_reaches_every_prune_of_the_build(self):
        seen, real = [], lr.prune

        def recording(output, keep, current=None, **kw):
            seen.append(kw.get("keep_pinned", "missing"))
            return real(output, keep, current=current, **kw)
        with mock.patch.object(lr, "prune", recording), contextlib.redirect_stderr(io.StringIO()):
            self.build_ok(keep_pinned=7)
        self.assertEqual(seen, [7, 7])      # the start prune and the after-success prune

    def test_a_negative_keep_pinned_fails_the_build_before_it_starts(self):
        with self.heavy(), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(ValueError):
                self.module.build(self.arguments(keep_pinned=-1))
        self.assertFalse(self.out.exists(), "nothing was made: the flag is checked before the output directory")

    def runs(self):
        return sorted(p for p in self.out.iterdir() if lr.RUN_NAME.fullmatch(p.name))

    def assert_lock_released(self, run):
        fd = os.open(run / lr.LOCK_NAME, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)      # raises BlockingIOError if the build still holds it
        finally:
            os.close(fd)

    def build_ok(self, **kw):
        with self.heavy(), contextlib.redirect_stdout(io.StringIO()):
            self.module.build(self.arguments(**kw))

    def drive_failure(self, error):
        pruned = mock.Mock()
        stack = self.heavy()
        self.first_step(stack, error)
        with stack, mock.patch.object(lr, "prune", pruned), contextlib.redirect_stderr(io.StringIO()), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(type(error)):
                self.module.build(self.arguments())
        runs = self.runs()
        self.assertEqual(len(runs), 1, runs)
        run = runs[0]
        self.assertFalse((run / "staging").exists(), "staging/ must go on failure")
        self.assertFalse((run / lr.COMPLETE_NAME).exists(), "a failed build is not complete")
        self.assert_lock_released(run)
        pruned.assert_called_once()           # the one before the body (the build's own run is "current"), none after a failure
        self.assertEqual(Path(pruned.call_args.kwargs["current"]).name, run.name)

    def test_a_failure_leaves_no_staging_no_lock_and_prunes_only_at_the_start(self):
        self.drive_failure(ValueError("build broke"))

    def test_ctrl_c_leaves_no_staging_no_lock_and_prunes_only_at_the_start(self):
        self.drive_failure(Interrupted())

    def test_a_good_build_completes_after_the_apk_cleans_up_prunes_under_its_run_lock_and_releases(self):
        calls = []
        real_prune, real_complete = lr.prune, lr.BuildRun.complete

        def recording_complete(build):
            calls.append(("complete", (build.path / self.APK).exists(), (build.path / "build-provenance.json").exists()))
            return real_complete(build)

        def recording_prune(output, keep, current=None, **kw):
            run = Path(current)
            fd = os.open(run, os.O_RDONLY | os.O_DIRECTORY)
            try:
                state = lr._probe(fd, 0.0, time.time())[0]       # what another build's prune sees of this run right now
            finally:
                os.close(fd)
            calls.append(("prune", run.name, keep, state, (run / lr.COMPLETE_NAME).exists(), (run / "staging").exists()))
            return real_prune(output, keep, current=current, **kw)
        with mock.patch.object(lr.BuildRun, "complete", recording_complete), mock.patch.object(lr, "prune", recording_prune), \
                contextlib.redirect_stderr(io.StringIO()):
            self.build_ok()
        run = self.runs()[0]
        # complete after the APK; at prune time the run is complete, locked ("live" to everyone else) and has no staging/
        at_start = ("prune", run.name, 3, "live", False, True)     # locked, no COMPLETE, staging/ made
        self.assertEqual(calls, [at_start, ("complete", True, True), ("prune", run.name, 3, "live", True, False)])
        self.assertTrue((run / lr.COMPLETE_NAME).exists())
        self.assertTrue((run / self.APK).exists())
        self.assertFalse((run / "staging").exists())
        self.assert_lock_released(run)                                   # released at the very end
        self.assertEqual((self.out / lr.KEYSTORE).read_bytes(), b"lab key")
        fd = os.open(run, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        self.assertEqual(lr._probe(fd, 0.0, time.time())[0], "finished")   # an ordinary finished run for the next prune

    def seed_old_runs(self):
        """Four finished runs, older than anything built now, in a directory a build created (so it is managed)."""
        self.out.mkdir(mode=0o700)
        lr.mark_output(self.out)
        for day in (1, 2, 3, 4):
            run = self.out / f"run-202610{day:02d}T000000Z-{'a' * 12}"
            run.mkdir(mode=0o700)
            (run / self.APK).write_bytes(b"old")
            (run / lr.LOCK_NAME).write_text("")
            (run / lr.COMPLETE_NAME).write_text("")

    def test_old_runs_are_pruned_by_the_build_itself(self):
        self.seed_old_runs()
        with contextlib.redirect_stderr(io.StringIO()):
            self.build_ok()
        names = [p.name for p in self.runs()]
        self.assertEqual(len(names), 3, names)                           # the new run and the two newest old ones
        self.assertFalse((self.out / f"run-20261001T000000Z-{'a' * 12}").exists())
        self.assertIn("removed run-", (self.out / lr.LOG_NAME).read_text())    # the last prune's report; the first removal may be the start prune's

    def test_retention_writes_nothing_to_stderr_or_stdout_and_logs_to_a_file(self):
        self.seed_old_runs()
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()) as out:
            with self.heavy():
                self.module.build(self.arguments())
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(len(out.getvalue().splitlines()), 1)             # the build's own success line, nothing from retention
        newest = self.runs()[-1]
        self.assertTrue((newest / lr.COMPLETE_NAME).exists() and (newest / self.APK).exists())
        self.assertEqual(len(self.runs()), 3, "the pruning itself happened")
        self.assertIn("removed run-", (self.out / lr.LOG_NAME).read_text())

    def test_a_prune_by_another_build_while_this_one_still_prunes_cannot_delete_its_output(self):
        """The slow-prune case: this build's own prune has taken its directory-lock pass; before the build releases its run
        a later build prunes with keep=1. This build's APK must still exist when build() returns."""
        self.seed_old_runs()
        later = self.out / f"run-20991231T000000Z-{'b' * 12}"
        later.mkdir(mode=0o700)
        (later / self.APK).write_bytes(b"later")
        (later / lr.LOCK_NAME).write_text("")
        (later / lr.COMPLETE_NAME).write_text("")
        seen, real_write_log = [], lr._write_log

        def competing_prune(*args, **kw):
            if not seen:
                seen.append("running")
                seen[0] = lr.prune(self.out, 1, current=later, home=self.home)
            return real_write_log(*args, **kw)
        with mock.patch.object(lr, "_write_log", competing_prune):
            self.build_ok()
        seeded = {f"run-202610{day:02d}T000000Z-{'a' * 12}" for day in (1, 2, 3, 4)} | {later.name}
        mine = [p for p in self.runs() if p.name not in seeded]          # the run this build made, whatever today's date is
        self.assertEqual(len(mine), 1, self.runs())
        self.assertTrue((mine[0] / self.APK).exists(), "the build's advertised APK is still there")
        self.assertTrue((later / self.APK).exists())
        self.assertTrue(seen and seen[0] is not None)

    CHILD = """
import json, sys
sys.path.insert(0, sys.argv[1])
import test_builders as tb
case = getattr(tb, sys.argv[2])("test_a_good_build_completes_after_the_apk_cleans_up_prunes_under_its_run_lock_and_releases")
case.setUp()
case.seed_old_runs()
with case.heavy():
    case.module.build(case.arguments())
print(json.dumps({"out": str(case.out)}))
"""

    def test_a_stalled_stderr_pipe_does_not_hold_up_a_finished_build(self):
        """A log collector that holds stderr open but does not read it (a full pipe) must not keep a finished build from
        exiting: success exit status, one JSON line on stdout, staging gone, lock released, old runs still pruned."""
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        os.set_blocking(writer, False)
        filled = 0
        try:
            while True:
                filled += os.write(writer, b"x" * 4096)
        except BlockingIOError:
            pass
        os.set_blocking(writer, True)
        self.assertGreaterEqual(filled, 4096)
        started = time.monotonic()
        try:
            done = subprocess.run([sys.executable, "-c", self.CHILD, str(Path(__file__).resolve().parent), type(self).__name__],
                                  stdout=subprocess.PIPE, stderr=writer, text=True, timeout=20)
        except subprocess.TimeoutExpired:
            self.fail("the build did not return with a stalled stderr pipe")
        finally:
            os.close(writer)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(done.returncode, 0)
        lines = done.stdout.splitlines()
        self.assertEqual(len(lines), 2, lines)
        import json
        self.assertIn("apk", json.loads(lines[0]))                          # the build's one success line
        out = Path(json.loads(lines[1])["out"])
        self.addCleanup(shutil.rmtree, out.parent, True)
        runs = sorted(p for p in out.iterdir() if lr.RUN_NAME.fullmatch(p.name))
        self.assertEqual(len(runs), 3, runs)                                # pruned all the same
        newest = runs[-1]
        self.assertTrue((newest / lr.COMPLETE_NAME).exists())
        self.assertFalse((newest / "staging").exists())
        self.assert_lock_released(newest)

    def test_a_build_in_a_child_process_leaves_stderr_empty_and_stdout_at_two_lines(self):
        """Nothing retention does reaches stderr (here an ordinary pipe that is read at the end)."""
        done = subprocess.run([sys.executable, "-c", self.CHILD, str(Path(__file__).resolve().parent), type(self).__name__],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stderr, "")
        lines = done.stdout.splitlines()
        self.assertEqual(len(lines), 2, lines)                              # the build's JSON line and the harness's own line
        import json
        out = Path(json.loads(lines[1])["out"])
        self.addCleanup(shutil.rmtree, out.parent, True)
        self.assertIn("removed run-", (out / lr.LOG_NAME).read_text())

    CONTENDED = """
import json, sys
sys.path.insert(0, sys.argv[1])
import test_builders as tb
import lab_retention as lr
case = getattr(tb, sys.argv[2])("test_a_good_build_completes_after_the_apk_cleans_up_prunes_under_its_run_lock_and_releases")
case.setUp()
case.seed_old_runs()
real, passes = lr.apply, []
def contended(actions, **kw):
    passes.append(1)
    lr.prune(case.out, 3, home=case.home)      # another build's prune on every pass: the lock is taken, it leaves a note
    return real(actions, **kw)
lr.apply = contended
with case.heavy():
    case.module.build(case.arguments())
print(json.dumps({"out": str(case.out), "passes": len(passes)}))
"""

    def test_a_continuous_stream_of_contending_prunes_does_not_hold_up_a_finished_build(self):
        """Another prune contends on every pass. The build must still return (after PRUNE_PASSES passes) with its APK, its one
        JSON line and exit status 0, and its run lock released; the outstanding note is left for the next prune."""
        try:
            done = subprocess.run([sys.executable, "-c", self.CONTENDED, str(Path(__file__).resolve().parent),
                                   type(self).__name__], capture_output=True, text=True, timeout=20)
        except subprocess.TimeoutExpired:
            self.fail("the build did not return under a stream of contending prunes")
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = done.stdout.splitlines()
        self.assertEqual(len(lines), 2, lines)
        import json
        self.assertIn("apk", json.loads(lines[0]))
        report = json.loads(lines[1])
        out = Path(report["out"])
        self.addCleanup(shutil.rmtree, out.parent, True)
        self.assertEqual(report["passes"], lr.PRUNE_PASSES * 2)   # each of the two prunes (start, end) stops after PRUNE_PASSES
        newest = sorted(p for p in out.iterdir() if lr.RUN_NAME.fullmatch(p.name))[-1]
        self.assertTrue((newest / self.APK).exists())
        self.assertTrue((newest / lr.COMPLETE_NAME).exists())
        self.assertFalse((newest / "staging").exists())
        self.assert_lock_released(newest)
        self.assertTrue((out / lr.PRUNE_PENDING).exists(), "left for the next prune or clean.py")

    def test_ctrl_c_during_close_releases_the_lock_in_a_process_that_keeps_running(self):
        with self.heavy(), mock.patch.object(lr, "_remove_staging", side_effect=KeyboardInterrupt()), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                self.module.build(self.arguments())
        run = self.runs()[0]
        self.assertTrue((run / lr.COMPLETE_NAME).exists())
        self.assert_lock_released(run)

    def test_a_build_that_fails_prunes_at_its_start_and_not_after(self):
        self.seed_old_runs()
        stack = self.heavy()
        self.first_step(stack, ValueError("x"))
        with stack, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(ValueError):
                self.module.build(self.arguments())
        self.assertEqual(len(self.runs()), 4)     # the failed one and three of the four old ones: the start prune takes the oldest old one

    def seed_abandoned(self, kind):
        """A killed build's directory (lock file nobody holds, no COMPLETE, no APK, a staging/) past the in-flight grace."""
        self.out.mkdir(mode=0o700)
        lr.mark_output(self.out)
        run = self.out / f"{kind}-20261001T000000Z-{'c' * 12}"
        (run / "staging").mkdir(parents=True, mode=0o700)
        (run / lr.LOCK_NAME).write_text("")
        return run

    def test_every_build_removes_a_killed_runs_leftovers_before_its_body_even_when_the_body_fails(self):
        for kind in ("run", "verify"):
            with self.subTest(kind=kind):
                shutil.rmtree(self.out, True)
                abandoned = self.seed_abandoned(kind)
                stack = self.heavy()
                self.first_step(stack, ValueError("x"))
                with stack, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(ValueError):
                        self.module.build(self.arguments())
                self.assertFalse(abandoned.exists(), "only a start-of-build prune can have removed it: a failed build prunes nothing after")

    def test_a_stream_prunes_inside_the_stream_and_signs_with_the_roots_key(self):
        root = self.home / (lr.ROOT_PREFIX + self.ROOT)
        stream = root / "streams" / "s"
        stream.mkdir(parents=True, mode=0o700)
        root.chmod(0o700)
        (root / "streams").chmod(0o700)
        (root / lr.KEYSTORE).write_bytes(b"root key")
        for day in (1, 2, 3, 4):
            run = stream / f"run-202610{day:02d}T000000Z-{'a' * 12}"
            run.mkdir(mode=0o700)
            (run / self.APK).write_bytes(b"old")
            (run / lr.LOCK_NAME).write_text("")
            (run / lr.COMPLETE_NAME).write_text("")
        with contextlib.redirect_stderr(io.StringIO()):
            self.build_ok(output=None, stream="s")
        names = sorted(p.name for p in stream.iterdir())
        self.assertEqual(len([n for n in names if lr.RUN_NAME.fullmatch(n)]), 3, names)
        self.assertEqual((root / lr.KEYSTORE).read_bytes(), b"root key")
        self.assertFalse((stream / lr.KEYSTORE).exists())


class ProbeTest(BuilderTest):
    """Pi-node, Pi-WebView and OMP probe: module-level helpers; the first body step is `run_command([javac, -version])`."""
    DEB_NAME = "DEBS_BY_ABI"

    def extra(self):
        return dict(abi="x86_64", ndk=None, termux_usr=str(self.tmp), termux_debs=str(self.tmp), pi_install=str(self.tmp))

    def heavy(self):
        module, stack = self.module, contextlib.ExitStack()
        stack.enter_context(mock.patch("os.uname", return_value=types.SimpleNamespace(machine="x86_64")))
        stack.enter_context(mock.patch.object(module, self.DEB_NAME, [] if self.DEB_NAME == "DEBS" else {"x86_64": []}))
        stack.enter_context(mock.patch.object(module, "run_command", side_effect=fake_run_command))
        self.payloads(stack)
        return stack

    def payloads(self, stack):
        module = self.module

        def native_closure(usr, staging, abi="x86_64"):
            return [], []

        def runtime_payload(install, staging, expected_version="1.1.0"):
            for name in ("pi-runtime.zip", "pi-runtime-manifest.json"):
                (staging / name).write_bytes(b"{}")
            return {}
        stack.enter_context(mock.patch.object(module, "native_closure", side_effect=native_closure))
        stack.enter_context(mock.patch.object(module, "runtime_payload", side_effect=runtime_payload))

    def first_step(self, stack, error):
        stack.enter_context(mock.patch.object(self.module, "run_command", side_effect=error))


class PiNodeProbe(ProbeTest, unittest.TestCase):
    LAB, APK, ROOT = "android-pi-node-probe", "pi-node-lab.apk", "pi"


class OmpProbe(ProbeTest, unittest.TestCase):
    LAB, APK, ROOT, DEB_NAME = "android-omp-probe", "omp-probe-lab.apk", "omp", "DEBS"

    def extra(self):
        return dict(termux_usr=str(self.tmp), termux_debs=str(self.tmp), bun=None, bun_deb=None, omp_install=str(self.tmp),
                    strace_root=None, strace_inventory=None, proot_root=None, proot_inventory=None, linux_userland=None)

    def payloads(self, stack):
        module = self.module

        def runtime_payload(install, staging, mapping, native):
            for name in ("omp-runtime.zip", "omp-runtime-manifest.json"):
                (staging / name).write_bytes(b"{}")
            return {}
        stack.enter_context(mock.patch.object(module, "native_closure", return_value=([], [], [])))
        stack.enter_context(mock.patch.object(module, "runtime_payload", side_effect=runtime_payload))


class ToolsLab(BuilderTest, unittest.TestCase):
    LAB, APK, ROOT = "android-tools-lab", "tools-lab.apk", "tools"

    def heavy(self):
        module, h = self.module, self.module.h
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(h, "run_command", side_effect=fake_run_command))
        stack.enter_context(mock.patch.object(module, "collect_tools", side_effect=self.fake_collect_tools))
        return stack

    def first_step(self, stack, error):
        stack.enter_context(mock.patch.object(self.module, "collect_tools", side_effect=error))

    def fake_collect_tools(self, staging, commands, environment, update_lock=False):
        tree_zip = staging / "tree.zip"
        with zipfile.ZipFile(tree_zip, "w") as archive:
            archive.writestr("bin/x", "x")
        (staging / "native-map.json").write_text("{}")
        zeros = {group: 0 for group in self.module.GROUP_ORDER}
        return {"inputs": {}, "entries": {}, "missing": set(), "alignment": {}, "group_bytes": dict(zeros),
                "tree_bytes": dict(zeros), "scripts": [], "aliases": {}, "lock": {}, "native_map": {}, "tree_zip": tree_zip}

    def test_the_check_only_modes_prune_first_with_no_current_run_and_make_no_run_directory(self):
        for flag in ("verify_only", "update_lock"):
            with self.subTest(flag=flag):
                shutil.rmtree(self.out, True)
                abandoned = self.seed_abandoned("verify")
                order = []
                real = lr.prune

                def recording(output, keep, current=None, **kw):
                    order.append(("prune", current, abandoned.exists()))
                    return real(output, keep, current=current, **kw)
                with mock.patch.object(lr, "prune", recording), \
                        mock.patch.object(self.module, "verify_inputs", side_effect=lambda a: order.append("verify")):
                    self.module.build(self.arguments(**{flag: True}))
                self.assertEqual(order, [("prune", None, True), "verify"])    # first thing, before the check; it went in that prune
                self.assertFalse(abandoned.exists())
                self.assertEqual(self.runs(), [], "a check-only build makes no run directory")


class AuthLab(BuilderTest, unittest.TestCase):
    """The auth lab reads the staged cache before it makes its run: the cache files it names are stubbed or made in the
    temporary home, the lock is a mock, the native builders and the closure are fakes."""
    LAB, APK, ROOT = "android-auth-lab", "auth-lab.apk", "auth"

    def extra(self):
        return dict(node_usr=str(self.tmp), node_debs=str(self.tmp), pi_install=str(self.tmp), acp_install=str(self.tmp),
                    release=False, release_keystore=None, release_key_alias="phone-agent-release")

    def heavy(self):
        module, h, toolset = self.module, self.module.h, self.module.toolset
        stack = contextlib.ExitStack()
        patch = lambda target, attribute, *a, **k: stack.enter_context(mock.patch.object(target, attribute, *a, **k))  # noqa: E731
        zxing = self.tmp / "zxing-core.jar"
        zxing.write_bytes(b"zxing")
        lock = mock.MagicMock()
        lock.check.return_value = {}
        patch(module, "ZXING", zxing)
        patch(module, "ZXING_SHA256", hashlib.sha256(b"zxing").hexdigest())
        patch(module, "CACHE", self.home / ".phone-agent-harness-cache")
        patch(module, "_staged", {"pi": {"version": "1.1.0"}, "acp": {}})
        patch(module, "_staged_bytes", b"{}")
        patch(module, "EXECUTABLES", [])
        patch(module, "MUSL_FILES", [])
        patch(h, "DEBS_BY_ABI", {module.ABI: []})
        patch(h, "run_command", side_effect=fake_run_command)
        patch(h, "runtime_payload", side_effect=self.fake_runtime_payload)
        patch(module, "acp_runtime_payload", side_effect=self.fake_acp_runtime_payload)
        patch(toolset, "InputLock", return_value=lock)
        patch(toolset, "collect_tools", side_effect=self.fake_collect_tools)
        patch(module, "library_closure", return_value=([], []))
        vibe_stage = self.tmp / "vibe.json"
        vibe_stage.write_text("{}")
        patch(module, "VIBE_STAGE", vibe_stage)
        patch(module.vibe_runtime, "build_payload", side_effect=self.fake_vibe_payload)
        for name in ("build_ptyrun", "build_exe_override", "build_omp_compat", "build_vibe_compat"):
            patch(module, name, side_effect=self.fake_native(name))
        return stack

    def first_step(self, stack, error):
        stack.enter_context(mock.patch.object(self.module, "library_closure", side_effect=error))

    def fake_native(self, name):
        file = {"build_ptyrun": "libptyrun_exec.so", "build_exe_override": "libexe_override.so",
                "build_omp_compat": "libomp_compat.so", "build_vibe_compat": "libvibe_compat.so"}[name]

        def build(staging, commands, environment):
            (staging / file).write_bytes(ALIGNED_ELF)      # the finished APK's 16 KB scan reads it
            entry = {"extracted_filename": file, "apk_entry": f"lib/{self.module.ABI}/{file}", "needed_name": file}
            return (entry, {"elf": {"load_alignment_16kb": True}}) if name == "build_ptyrun" else entry
        return build

    @staticmethod
    def fake_runtime_payload(install, staging, expected_version, copy=True):
        (staging / "pi-runtime.zip").write_bytes(b"{}")
        (staging / "pi-runtime-manifest.json").write_text('{"members": []}')
        return {"exclusions": [], "package_lock": {"sha256": "0"}}

    @staticmethod
    def fake_acp_runtime_payload(install, staging, staged, copy=True):
        (staging / "acp-runtime.zip").write_bytes(b"{}")
        return {"zip": {"sha256": "ab" * 32}, "package_lock": {"sha256": "0"}}, []

    def test_the_apk_carries_acp_runtime_zip_and_the_provenance_names_its_digest(self):
        """The Java side reads build-provenance.json acp_runtime.zip.sha256 and the asset acp-runtime.zip."""
        self.build_ok()
        with zipfile.ZipFile(self.runs()[-1] / self.APK) as apk:
            self.assertEqual(apk.read("assets/acp-runtime.zip"), b"{}")
            provenance = json.loads(apk.read("assets/build-provenance.json"))
        self.assertEqual(provenance["acp_runtime"]["zip"]["sha256"], "ab" * 32)

    # --- release mode (docs/RELEASE_BUILD.md): the lab build above is the unchanged path ---

    def recorded_build(self, **kw):
        """build() with every external command recorded as its real argument list."""
        calls, module = [], self.module

        def record(actual, recorded, commands, environment):
            calls.append([str(a) for a in actual])
            return fake_run_command(actual, recorded, commands, environment)
        with self.heavy(), mock.patch.object(module.h, "run_command", side_effect=record), contextlib.redirect_stdout(io.StringIO()):
            module.build(self.arguments(**kw))
        return calls

    def release_kw(self):
        return dict(release=True, release_keystore=str(self.tmp / "release.keystore"))

    def release_patches(self, stack, **overrides):
        rb = self.module.release_build
        values = {"refuse_lab_key": {"return_value": {"aa" * 32}}, "check_apk": {"return_value": {"package": "p", "debuggable": False, "exported": []}},
                  "refuse_lab_signed_apk": {"return_value": ["bb" * 32]}}
        values.update(overrides)
        for name, kw in values.items():
            stack.enter_context(mock.patch.object(rb, name, **kw))
        stack.enter_context(mock.patch.dict(os.environ, {rb.PASSWORD_VARIABLE: "a-release-password"}))

    def test_the_lab_build_compiles_the_source_manifest_and_signs_with_the_lab_key(self):
        calls = self.recorded_build()
        aapt2 = next(c for c in calls if Path(c[0]).name == "aapt2" and "link" in c)
        self.assertEqual(aapt2[aapt2.index("--manifest") + 1], str(Path(self.module.SOURCE) / "AndroidManifest.xml"))
        sign = next(c for c in calls if Path(c[0]).name == "apksigner")
        self.assertIn("pass:android", sign)
        self.assertEqual(Path(sign[sign.index("--out") + 1]).name, "auth-lab.apk")
        with zipfile.ZipFile(self.runs()[-1] / "auth-lab.apk") as apk:
            provenance = json.loads(apk.read("assets/build-provenance.json"))
        self.assertNotIn("release", provenance)
        self.assertTrue(provenance["limitations"][0].startswith("lab build: debuggable"))

    def test_the_release_build_compiles_the_generated_manifest_and_signs_with_the_release_key_through_the_environment(self):
        rb = self.module.release_build
        with contextlib.ExitStack() as stack:
            self.release_patches(stack)
            calls = self.recorded_build(**self.release_kw())
        run = self.runs()[-1]
        aapt2 = next(c for c in calls if Path(c[0]).name == "aapt2" and "link" in c)
        manifest = Path(aapt2[aapt2.index("--manifest") + 1])
        self.assertEqual(manifest, run / "AndroidManifest.release.xml")
        self.assertEqual(rb.lint(rb.parse_manifest_xml(manifest.read_text())), [])
        self.assertNotIn("debuggable", manifest.read_text())
        sign = next(c for c in calls if Path(c[0]).name == "apksigner")
        self.assertIn("env:" + rb.PASSWORD_VARIABLE, sign)
        self.assertNotIn("pass:android", sign)
        self.assertNotIn("a-release-password", " ".join(" ".join(c) for c in calls))
        self.assertTrue((run / "auth-lab-release.apk").exists())
        self.assertFalse((run / "auth-lab.apk").exists())
        self.assertFalse((self.out / lr.KEYSTORE).exists(), "a release build never makes or uses a lab key")
        with zipfile.ZipFile(run / "auth-lab-release.apk") as apk:
            provenance = json.loads(apk.read("assets/build-provenance.json"))
        self.assertEqual(provenance["release"]["keystore_certificate_sha256"], ["aa" * 32])
        self.assertEqual(json.loads((run / "release-signer.json").read_text())["signer_sha256"], ["bb" * 32])
        self.assertTrue(provenance["limitations"][0].startswith("release build: not debuggable"))

    # --- --version-code N (the update test's second APK, docs/TESTING.md): it composes with --release ---

    def aapt2_link(self, calls):
        return next(c for c in calls if Path(c[0]).name == "aapt2" and "link" in c)

    def test_without_version_code_aapt2_gets_no_version_arguments_and_the_provenance_says_nothing(self):
        aapt2 = self.aapt2_link(self.recorded_build())
        self.assertNotIn("--version-code", aapt2)
        self.assertNotIn("--replace-version", aapt2)
        with zipfile.ZipFile(self.runs()[-1] / "auth-lab.apk") as apk:
            self.assertNotIn("version_code_override", json.loads(apk.read("assets/build-provenance.json")))

    def test_version_code_replaces_the_manifest_version_in_a_lab_build_and_is_recorded(self):
        aapt2 = self.aapt2_link(self.recorded_build(version_code=7))
        at = aapt2.index("--version-code")
        self.assertEqual(aapt2[at:at + 3], ["--version-code", "7", "--replace-version"])  # without --replace-version aapt2 keeps the manifest's value
        self.assertEqual(aapt2[aapt2.index("--manifest") + 1], str(Path(self.module.SOURCE) / "AndroidManifest.xml"))
        with zipfile.ZipFile(self.runs()[-1] / "auth-lab.apk") as apk:
            provenance = json.loads(apk.read("assets/build-provenance.json"))
        self.assertEqual(provenance["version_code_override"], 7)
        self.assertNotIn("release", provenance)

    def test_release_and_version_code_together_compile_the_release_manifest_with_the_replaced_version(self):
        rb = self.module.release_build
        with contextlib.ExitStack() as stack:
            self.release_patches(stack)
            calls = self.recorded_build(version_code=7, **self.release_kw())
        run = self.runs()[-1]
        aapt2 = self.aapt2_link(calls)
        at = aapt2.index("--version-code")
        self.assertEqual(aapt2[at:at + 3], ["--version-code", "7", "--replace-version"])
        manifest = Path(aapt2[aapt2.index("--manifest") + 1])
        self.assertEqual(manifest, run / "AndroidManifest.release.xml")   # the release manifest, not the lab one
        self.assertEqual(rb.lint(rb.parse_manifest_xml(manifest.read_text())), [])
        sign = next(c for c in calls if Path(c[0]).name == "apksigner")
        self.assertIn("env:" + rb.PASSWORD_VARIABLE, sign)                # still signed with the release key
        with zipfile.ZipFile(run / "auth-lab-release.apk") as apk:
            provenance = json.loads(apk.read("assets/build-provenance.json"))
        self.assertEqual(provenance["version_code_override"], 7)
        self.assertEqual(provenance["release"]["keystore_certificate_sha256"], ["aa" * 32])   # the release facts are still there
        self.assertEqual(provenance["release"]["frozen_package"], rb.FROZEN_PACKAGES["authlab"])
        self.assertTrue(provenance["limitations"][0].startswith("release build: not debuggable"))

    def cli(self, *argv):
        """main() with these arguments and build() replaced; returns the Namespace build() got, or the exit code of a parser error."""
        with mock.patch.object(self.module, "build") as build, mock.patch.object(sys, "argv", ["build.py", *argv]), \
                contextlib.redirect_stderr(io.StringIO()):
            try:
                self.module.main()
            except SystemExit as stop:
                return stop.code
        return build.call_args[0][0]

    def test_version_code_must_be_1_to_2147483647(self):
        for bad in ("0", "-1", "2147483648", "99999999999"):
            self.assertEqual(self.cli("--version-code", bad), 2, bad)
        self.assertEqual(self.cli("--version-code", "1").version_code, 1)
        self.assertEqual(self.cli("--version-code", "2147483647").version_code, 2147483647)
        self.assertIsNone(self.cli().version_code)

    def test_version_code_is_refused_with_verify_only_and_update_lock_and_passes_through_with_release(self):
        self.assertEqual(self.cli("--version-code", "2", "--verify-only"), 2)
        self.assertEqual(self.cli("--version-code", "2", "--update-lock"), 2)
        arguments = self.cli("--release", "--release-keystore", "k.jks", "--version-code", "3")
        self.assertEqual((arguments.release, arguments.version_code), (True, 3))

    # --- --version-name NAME (a Play release's name, e.g. "2 (1.1)"): like --version-code, the source manifest keeps 1.0 ---

    def test_without_version_name_aapt2_gets_no_version_name_and_the_provenance_says_nothing(self):
        aapt2 = self.aapt2_link(self.recorded_build())
        self.assertNotIn("--version-name", aapt2)
        with zipfile.ZipFile(self.runs()[-1] / "auth-lab.apk") as apk:
            self.assertNotIn("version_name_override", json.loads(apk.read("assets/build-provenance.json")))

    def test_version_name_alone_replaces_only_the_name_and_is_recorded(self):
        aapt2 = self.aapt2_link(self.recorded_build(version_name="1.1"))
        at = aapt2.index("--version-name")
        self.assertEqual(aapt2[at:at + 3], ["--version-name", "1.1", "--replace-version"])
        self.assertNotIn("--version-code", aapt2)
        self.assertEqual(aapt2[aapt2.index("--manifest") + 1], str(Path(self.module.SOURCE) / "AndroidManifest.xml"))   # the source is not edited
        with zipfile.ZipFile(self.runs()[-1] / "auth-lab.apk") as apk:
            provenance = json.loads(apk.read("assets/build-provenance.json"))
        self.assertEqual(provenance["version_name_override"], "1.1")
        self.assertNotIn("version_code_override", provenance)

    def test_release_with_version_code_and_name_gets_both_and_one_replace_version(self):
        with contextlib.ExitStack() as stack:
            self.release_patches(stack)
            calls = self.recorded_build(version_code=2, version_name="1.1", **self.release_kw())
        aapt2 = self.aapt2_link(calls)
        at = aapt2.index("--version-code")
        self.assertEqual(aapt2[at:at + 5], ["--version-code", "2", "--version-name", "1.1", "--replace-version"])
        self.assertEqual(aapt2.count("--replace-version"), 1)
        self.assertEqual(Path(aapt2[aapt2.index("--manifest") + 1]), self.runs()[-1] / "AndroidManifest.release.xml")
        with zipfile.ZipFile(self.runs()[-1] / "auth-lab-release.apk") as apk:
            provenance = json.loads(apk.read("assets/build-provenance.json"))
        self.assertEqual((provenance["version_code_override"], provenance["version_name_override"]), (2, "1.1"))

    def test_version_name_must_be_a_plain_label(self):
        for bad in ("", " 1.1", "1.1 beta", "-1", ".1", "1/1", "1;1", "1\n", "x" * 51, "1.1é"):
            self.assertEqual(self.cli("--version-name", bad), 2, repr(bad))
        for good in ("1.1", "2", "1.1.0-rc1", "1.1+build_7", "x" * 50):
            self.assertEqual(self.cli("--version-name", good).version_name, good)
        self.assertIsNone(self.cli().version_name)

    def test_version_name_is_refused_with_verify_only_update_lock_and_compile_check_and_passes_with_a_play_release(self):
        self.assertEqual(self.cli("--version-name", "1.1", "--verify-only"), 2)
        self.assertEqual(self.cli("--version-name", "1.1", "--update-lock"), 2)
        self.assertEqual(self.cli("--version-name", "1.1", "--compile-check"), 2)
        arguments = self.cli("--play", "--release", "--release-keystore", "k.jks", "--version-code", "2", "--version-name", "1.1")
        self.assertEqual((arguments.play, arguments.release, arguments.version_code, arguments.version_name), (True, True, 2, "1.1"))
        self.assertEqual(self.cli("--play", "--version-name", "1.1").version_name, "1.1")   # the test bundle may carry it too

    def test_the_release_build_refuses_the_lab_keystore_before_it_builds_anything(self):
        self.out.mkdir(parents=True, exist_ok=True)
        lab_key = self.out / lr.KEYSTORE
        lab_key.write_bytes(b"lab key")
        with self.heavy(), mock.patch.dict(os.environ, {self.module.release_build.PASSWORD_VARIABLE: "a-release-password"}), \
                mock.patch.object(self.module.h, "run_command", side_effect=fake_run_command) as ran, \
                self.assertRaises(self.module.release_build.ReleaseError) as caught:
            self.module.build(self.arguments(release=True, release_keystore=str(lab_key)))
        self.assertIn("lab keystore", str(caught.exception))
        ran.assert_not_called()
        self.assertEqual(self.runs(), [])

    def test_a_failed_or_interrupted_signing_leaves_no_file_under_the_final_name_or_a_temporary_one(self):
        for error in (KeyboardInterrupt(), subprocess.CalledProcessError(1, "apksigner")):
            def signing(actual, recorded, commands, environment, error=error):
                if Path(str(actual[0])).name == "apksigner":
                    Path(str(actual[actual.index("--out") + 1])).write_bytes(b"half a signature")   # a partial file is on disk when it dies
                    raise error
                return fake_run_command(actual, recorded, commands, environment)
            with contextlib.ExitStack() as stack:
                self.release_patches(stack)
                with self.assertRaises(type(error)), self.heavy(), mock.patch.object(self.module.h, "run_command", side_effect=signing), \
                        contextlib.redirect_stdout(io.StringIO()):
                    self.module.build(self.arguments(**self.release_kw()))
            run = self.runs()[-1]
            self.assertEqual([p.name for p in run.iterdir() if p.name.startswith("auth-lab-release")], [], type(error).__name__)
            shutil.rmtree(run)

    def test_an_interrupted_verification_leaves_no_apk_under_its_final_name(self):
        with contextlib.ExitStack() as stack:
            self.release_patches(stack, check_apk={"side_effect": KeyboardInterrupt()})
            with self.assertRaises(KeyboardInterrupt), self.heavy(), contextlib.redirect_stdout(io.StringIO()):
                self.module.build(self.arguments(**self.release_kw()))
        self.assertFalse((self.runs()[-1] / "auth-lab-release.apk").exists())

    def test_a_release_whose_finished_apk_fails_the_checks_leaves_no_apk(self):
        rb = self.module.release_build
        with contextlib.ExitStack() as stack:
            self.release_patches(stack, check_apk={"side_effect": rb.ReleaseError("exported without permission")})
            with self.assertRaises(rb.ReleaseError), self.heavy(), contextlib.redirect_stdout(io.StringIO()):
                self.module.build(self.arguments(**self.release_kw()))
        run = self.runs()[-1]
        self.assertFalse((run / "auth-lab-release.apk").exists())
        self.assertFalse((run / lr.COMPLETE_NAME).exists())
        self.assertFalse((run / "staging").exists())

    def fake_vibe_payload(self, manifest_path, cache, staging, h, copy=True):
        """vibe_runtime.build_payload without the archives: one file in the staging and its record, as the real one returns."""
        (staging / "libvibe_runtime.so").write_bytes(b"PK")
        entry = {"extracted_filename": "libvibe_runtime.so", "apk_entry": f"lib/{self.module.ABI}/libvibe_runtime.so",
                 "needed_name": "libvibe_runtime.so"}
        return {"mapping": [entry], "provenance": {"version": "3.0.4", "not_16k_aligned": []}, "inputs": []}

    def fake_collect_tools(self, staging, commands, environment, update_lock=False):
        tree_zip = staging / "tree.zip"
        with zipfile.ZipFile(tree_zip, "w") as archive:
            archive.writestr("bin/x", "x")
        (staging / "native-map.json").write_text("{}")
        zeros = {group: 0 for group in self.module.toolset.GROUP_ORDER}
        return {"inputs": {}, "entries": {}, "missing": set(), "alignment": {}, "group_bytes": dict(zeros),
                "tree_bytes": dict(zeros), "scripts": [], "aliases": {}, "lock": {}, "tree_zip": tree_zip}


if __name__ == "__main__":
    unittest.main()
