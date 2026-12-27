"""Auth lab build.py, check-only builds (`--verify-only`, `--update-lock`): what a killed or finished one leaves behind.

 * SIGTERM / SIGHUP (scripts/wscheck's terminate_groups, Ctrl-C of a wrapper, a closed terminal) raise SystemExit in the main
   thread, so build()'s `finally` runs: the `verify-*` run directory is discarded, nothing is left. Tested on a real
   `build.py --verify-only` process group (needs the harness cache; skipped without it) and, fast, on the handler itself while
   the build waits for a child process (h.run_command).
 * A check-only build hashes every input where it is: nothing heavy is copied into staging/ (it was about 1.7 GB per run). The
   copy-free modes of library_closure, vibe_runtime.build_payload, h.runtime_payload, acp_runtime_payload and h.snapshot give the
   same records, digests and ZIPs as the copying ones.
 * Every build prunes first, check-only ones too: an abandoned `verify-*` / `run-*` directory older than the retention grace
   (a killed build of an older build.py, or one killed by SIGKILL) is deleted by the next build.

    python3 -m unittest lab/tests/test_verify_only.py -v          (the two real builds take about a minute each)
"""
import datetime
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import uuid
import zipfile

LAB = Path(__file__).resolve().parents[1]
AUTH = LAB / "android-auth-lab"
sys.path.insert(0, str(LAB / "android-lab-common"))
sys.path.insert(0, str(AUTH))
sys.path.insert(0, str(AUTH / "tests"))
import lab_retention as lr  # noqa: E402
import test_stage_acp as acp_tests  # noqa: E402  (its fake adapter tree)
import test_stage_vibe as vibe_tests  # noqa: E402  (its synthetic Vibe archives)
import vibe_runtime  # noqa: E402

CACHE = Path.home() / ".phone-agent-harness-cache"
REAL_CACHE = (CACHE / "harnesses" / "harnesses.json").is_file() and (CACHE / "harnesses" / "vibe.json").is_file()
_spec = importlib.util.spec_from_file_location("auth_build_verify_only_test", AUTH / "build.py")
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)
h = build.h
STAGING_LIMIT = 64 * 1024 * 1024   # a check-only run's staging/ stays far below this (about 1.7 GB when every input was copied)


def run_name(prefix, when):
    return f"{prefix}-{when.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:12]}"


def verify_command(output):
    return [sys.executable, str(AUTH / "build.py"), "--verify-only", "--output", str(output)]


def listing(path):
    return sorted(p.name for p in Path(path).iterdir())


def runs_in(output):
    return [name for name in listing(output) if lr.RUN_NAME.fullmatch(name) or name.startswith((".pruning-", "verify-", "run-"))]


class NoCopyHelpers(unittest.TestCase):
    """The copy-free modes produce what the copying ones do and write (almost) nothing."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="verify-only-unit-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def staging(self, name):
        path = self.tmp / name
        path.mkdir()
        return path

    def test_snapshot_without_a_destination_hashes_and_writes_nothing(self):
        source = self.tmp / "in.bin"
        source.write_bytes(os.urandom(3 * h.CHUNK + 17))
        mode = source.stat().st_mode
        copy = self.tmp / "copy.bin"
        self.assertEqual(h.snapshot(source, None), h.snapshot(source, copy))
        self.assertEqual(h.snapshot(source), h.digest(source))
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["copy.bin", "in.bin"])
        self.assertEqual(source.stat().st_mode, mode, "the original is left as it was")

    def test_snapshot_without_a_destination_still_refuses_a_file_that_is_no_regular_file(self):
        with self.assertRaisesRegex(ValueError, "not a regular file"):
            h.snapshot(Path("/dev/null"), None)

    def test_zip_stream_with_an_expected_record_refuses_bytes_that_changed(self):
        source = self.tmp / "f"
        source.write_bytes(b"one")
        record = h.digest(source)
        source.write_bytes(b"two")
        with zipfile.ZipFile(self.tmp / "z.zip", "x") as archive:
            with self.assertRaisesRegex(ValueError, "changed while it was zipped"):
                h.zip_stream(archive, source, "f", zipfile.ZIP_DEFLATED, record)

    def test_library_closure_without_copy_gives_the_same_records_and_leaves_staging_empty(self):
        roots = self.tmp / "lib"
        roots.mkdir()
        (self.tmp / "bin").mkdir()
        exe = self.tmp / "bin" / "tool"
        exe.write_bytes(vibe_tests.fake_elf(needed=("libdep.so", "libc.so"), marker=b"exe"))
        (roots / "libdep.so").write_bytes(vibe_tests.fake_elf(needed=("libm.so",), marker=b"dep"))
        executables = [("libtool_exec.so", exe, None, build.LINKER)]
        copied, bare = self.staging("copied"), self.staging("bare")
        with_copy = build.library_closure(executables, [roots], copied)
        without = build.library_closure(executables, [roots], bare, copy=False)
        self.assertEqual(without, with_copy)
        self.assertEqual({r["needed_name"] for r in without[1]}, {"libtool_exec.so", "libdep.so"})
        self.assertEqual(listing(copied), ["libdep.so", "libtool_exec.so"])
        self.assertEqual(listing(bare), [])

    def pi_tree(self):
        install = self.tmp / "pi-install"
        package = install / "node_modules/@earendil-works/pi-coding-agent"
        (package / "dist/bundle").mkdir(parents=True)
        (package / "examples").mkdir()
        (package / "package.json").write_text(json.dumps({"name": "@earendil-works/pi-coding-agent", "version": "9.9.9"}))
        (package / "dist/bundle/cli.js").write_text("// cli\n" * 500)
        (package / "examples/demo.js").write_text("// example\n")
        (package / "dist/native.node").write_bytes(b"\x7fELF" + bytes(60))
        (install / "node_modules/dep").mkdir()
        (install / "node_modules/dep/index.js").write_bytes(os.urandom(5000))
        (install / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": {"": {}}}))
        return install

    def test_pi_runtime_payload_without_copy_gives_the_same_zip_and_copies_nothing_but_the_manifest(self):
        install = self.pi_tree()
        copied, bare = self.staging("copied"), self.staging("bare")
        with_copy = h.runtime_payload(install, copied, "9.9.9")
        without = h.runtime_payload(install, bare, "9.9.9", copy=False)
        self.assertEqual(without, with_copy)
        self.assertEqual(without["zip"]["sha256"], h.digest(copied / "pi-runtime.zip")["sha256"])
        self.assertEqual((bare / "pi-runtime-manifest.json").read_bytes(), (copied / "pi-runtime-manifest.json").read_bytes())
        self.assertEqual(listing(bare), ["pi-runtime-manifest.json"])
        self.assertEqual(listing(copied), ["pi-runtime-manifest.json", "pi-runtime.zip"])
        self.assertTrue(without["exclusions"], "the platform binary and the examples are still left out")

    def test_pi_runtime_payload_without_copy_still_checks_the_package(self):
        install = self.pi_tree()
        with self.assertRaisesRegex(ValueError, "Pi package must be"):
            h.runtime_payload(install, self.staging("bare"), "1.2.3", copy=False)

    def test_acp_runtime_payload_without_copy_gives_the_same_zip_and_copies_nothing_but_the_manifest(self):
        fixture = acp_tests.BuildPackaging("test_the_zip_is_the_same_bytes_every_time")
        acp_tests.BuildPackaging.setUpClass()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        bare = self.staging("bare")
        with_copy = fixture.build.acp_runtime_payload(fixture.install, fixture.staging, fixture.staged)
        without = fixture.build.acp_runtime_payload(fixture.install, bare, fixture.staged, copy=False)
        self.assertEqual(without, with_copy)
        self.assertEqual(listing(bare), ["acp-runtime-manifest.json"])
        self.assertEqual(without[0]["zip"]["sha256"], h.digest(fixture.staging / "acp-runtime.zip")["sha256"])

    def test_acp_runtime_payload_without_copy_still_checks_the_tree_digest(self):
        fixture = acp_tests.BuildPackaging("test_the_zip_is_the_same_bytes_every_time")
        acp_tests.BuildPackaging.setUpClass()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        (fixture.install / "node_modules" / "zod" / "extra.js").write_text("x")
        with self.assertRaisesRegex(ValueError, "tree digest differs"):
            fixture.build.acp_runtime_payload(fixture.install, self.staging("bare"), fixture.staged, copy=False)

    def test_vibe_build_payload_without_copy_gives_the_same_records_and_writes_nothing(self):
        fixture = vibe_tests.PayloadTest("test_the_same_archives_give_the_same_runtime_zip")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        manifest = fixture.manifest()
        bare = self.staging("bare")
        with_copy = vibe_runtime.build_payload(manifest, fixture.base, fixture.staging, h)
        without = vibe_runtime.build_payload(manifest, fixture.base, bare, h, copy=False)
        self.assertEqual(without, with_copy)
        self.assertEqual(listing(bare), [])
        self.assertTrue((fixture.staging / vibe_runtime.RUNTIME).is_file())
        self.assertEqual(without["provenance"]["runtime_zip"]["sha256"], h.digest(fixture.staging / vibe_runtime.RUNTIME)["sha256"])

    def test_vibe_build_payload_without_copy_still_checks_the_archives_and_the_libraries(self):
        fixture = vibe_tests.PayloadTest("test_the_same_archives_give_the_same_runtime_zip")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        with self.assertRaisesRegex(ValueError, "libmissing.so"):
            vibe_runtime.build_payload(fixture.manifest(needed=("libc.so.6", "libmissing.so")), fixture.base, self.staging("a"), h,
                                       copy=False)
        manifest = fixture.manifest()
        (fixture.base / "dl" / "py.tar.xz").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Pinned Vibe input changed"):
            vibe_runtime.build_payload(manifest, fixture.base, self.staging("b"), h, copy=False)


class Handler(unittest.TestCase):
    """build.py's SIGTERM / SIGHUP handler."""

    def test_it_raises_system_exit_with_the_shell_status_and_ignores_further_signals(self):
        for number in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=number.name), mock.patch.object(build.signal, "signal") as install, \
                    mock.patch("sys.stderr"):
                with self.assertRaises(SystemExit) as caught:
                    build._terminated(number, None)
                self.assertEqual(caught.exception.code, 128 + number)
                self.assertEqual({call.args for call in install.call_args_list},
                                 {(signal.SIGTERM, signal.SIG_IGN), (signal.SIGHUP, signal.SIG_IGN)})

    def test_main_installs_it_for_both_signals_and_leaves_sigint_alone(self):
        with mock.patch.object(build.signal, "signal") as install, mock.patch.object(build, "build") as run, \
                mock.patch.object(sys, "argv", ["build.py", "--verify-only"]):
            build.main()
        run.assert_called_once()
        self.assertEqual({call.args for call in install.call_args_list},
                         {(signal.SIGTERM, build._terminated), (signal.SIGHUP, build._terminated)})

    CHILD = """
import os, signal, sys
import importlib.util
spec = importlib.util.spec_from_file_location("auth_build_child", sys.argv[1])
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)
signal.signal(signal.SIGTERM, build._terminated)
sleeper = ["python3", "-c", "import os, time; open(%r, 'w').write(str(os.getpid())); time.sleep(60)" % sys.argv[2]]
try:
    print("waiting", flush=True)
    build.h.run_command(sleeper, ["sleep"], [], os.environ.copy())
finally:
    print("cleanup ran", flush=True)
"""

    def test_it_fires_while_the_build_waits_for_a_child_process_and_the_cleanup_runs(self):
        """h.run_command is subprocess.run: the handler runs in the main thread, the child is killed, the `finally` runs."""
        with tempfile.TemporaryDirectory(prefix="verify-only-child-") as directory:
            pid_file = Path(directory) / "sleeper.pid"
            proc = subprocess.Popen([sys.executable, "-c", self.CHILD, str(AUTH / "build.py"), str(pid_file)],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
            self.addCleanup(lambda: proc.poll() is None and os.killpg(proc.pid, signal.SIGKILL))
            self.assertEqual(proc.stdout.readline().strip(), "waiting")
            deadline = time.monotonic() + 15
            while not pid_file.exists() or not pid_file.read_text():
                self.assertLess(time.monotonic(), deadline, "the child process did not start")
                time.sleep(0.02)
            os.killpg(proc.pid, signal.SIGTERM)       # the whole group, like scripts/wscheck's terminate_groups
            out, err = proc.communicate(timeout=15)
            self.assertEqual(proc.returncode, 128 + signal.SIGTERM, err)
            self.assertIn("cleanup ran", out)
            self.assertIn("killed by SIGTERM", err)
            time.sleep(0.2)
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid_file.read_text()), 0)


@unittest.skipUnless(REAL_CACHE, "needs the staged harness cache (~/.phone-agent-harness-cache/harnesses/harnesses.json and vibe.json)")
class RealVerifyOnly(unittest.TestCase):
    """A real `build.py --verify-only` (about a minute) in its own process group, against an isolated output directory."""

    def setUp(self):
        # Under the real home, not /tmp: /home is btrfs here, where scandir(fd) on a BuildRun descriptor once listed nothing and left every
        # killed run behind (tmpfs hid it). The name is not a lab root's, so resolve_output accepts it.
        self.output = Path(tempfile.mkdtemp(prefix=".pba-verify-only-test-", dir=Path.home()))
        self.addCleanup(shutil.rmtree, self.output, True)

    def test_sigterm_to_the_process_group_mid_build_leaves_no_run_directory(self):
        proc = subprocess.Popen(verify_command(self.output), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                start_new_session=True)          # its own group, like every process scripts/wscheck starts
        self.addCleanup(lambda: proc.poll() is None and os.killpg(proc.pid, signal.SIGKILL))
        deadline, sent = time.monotonic() + 240, False
        while time.monotonic() < deadline and proc.poll() is None:
            # native-map.json is written once the closure, the musl files and Vibe's payload are hashed; the Pi and ACP payloads
            # (the longest part) are still to come.
            if any(self.output.glob("verify-*/staging/native-map.json")):
                os.killpg(proc.pid, signal.SIGTERM)
                sent = True
                break
            time.sleep(0.02)
        if not sent:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate()
                self.skipTest("the build did not reach its staging step within 240 s; nothing to interrupt")
            out, err = proc.communicate()
            if proc.returncode == 0:
                self.skipTest("the build finished before the signal could be sent")
            self.fail(f"the build ended by itself with {proc.returncode} before staging: {err[-800:]}")
        started = time.monotonic()
        try:
            out, err = proc.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            self.fail(f"build.py was still running 15 s after SIGTERM; left behind: {runs_in(self.output)}")
        self.assertLess(time.monotonic() - started, 5, "cleanup of a no-copy run stays within scripts/wscheck's grace (3 s) and a bit")
        self.assertEqual(proc.returncode, 128 + signal.SIGTERM, err[-800:])
        self.assertIn("killed by SIGTERM", err)
        self.assertEqual(out, "", "no result line for an interrupted check")
        self.assertEqual(runs_in(self.output), [], "the verify-* run directory is gone, staging and all")

    def plant(self, prefix, age_hours, with_staging=True):
        when = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=age_hours)
        directory = self.output / run_name(prefix, when)
        directory.mkdir(mode=0o700)
        if with_staging:
            (directory / "staging").mkdir(mode=0o700)
            (directory / "staging" / "libleft.so").write_bytes(os.urandom(1 << 20))
        return directory

    def test_a_check_only_build_prunes_abandoned_runs_and_copies_nothing_heavy(self):
        lr.mark_output(self.output)               # a directory retention may act in (a build marks one only when it starts empty)
        abandoned_verify, abandoned_run = self.plant("verify", 48), self.plant("run", 30)
        fresh_verify = self.plant("verify", 1)    # inside the six-hour grace: it may be a build that is just starting
        finished = self.plant("run", 72, with_staging=False)
        (finished / "auth-lab.apk").write_bytes(b"apk")
        (finished / lr.COMPLETE_NAME).write_text("")
        (finished / lr.LOCK_NAME).write_text("")
        planted = set(listing(self.output))

        biggest, stop = [0], threading.Event()

        def watch():
            while not stop.is_set():
                for directory in self.output.glob("verify-*"):
                    if directory.name in planted:
                        continue
                    total = 0
                    for current, _, files in os.walk(directory):
                        for name in files:
                            try:
                                total += os.lstat(os.path.join(current, name)).st_size
                            except OSError:
                                pass
                    biggest[0] = max(biggest[0], total)
                stop.wait(0.25)
        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            done = subprocess.run(verify_command(self.output), capture_output=True, text=True, timeout=600)
        finally:
            stop.set()
            watcher.join()
        self.assertEqual(done.returncode, 0, done.stderr[-1500:])
        report = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertIn("inputs_lock", report)
        names = listing(self.output)
        self.assertNotIn(abandoned_verify.name, names, "abandoned verify-* older than the grace is deleted by the next build")
        self.assertNotIn(abandoned_run.name, names, "so is an abandoned run-*")
        self.assertIn(fresh_verify.name, names, "a run inside the grace is left alone")
        self.assertIn(finished.name, names, "a finished run within the keep limit stays")
        self.assertEqual([n for n in names if n.startswith("verify-")], [fresh_verify.name], "its own run is discarded")
        self.assertIn("removed", (self.output / lr.LOG_NAME).read_text())
        print(f"\ncheck-only staging peak: {biggest[0] / 1024 ** 2:.1f} MiB", file=sys.stderr)
        self.assertLess(biggest[0], STAGING_LIMIT, "check-only hashes in place; nothing heavy is copied into staging/")


class HandlerStderr(unittest.TestCase):
    def test_a_dead_terminal_does_not_stop_the_exit(self):
        broken = mock.Mock()
        broken.write.side_effect = OSError(5, "Input/output error")
        with mock.patch.object(build.signal, "signal"), mock.patch("sys.stderr", broken):
            with self.assertRaises(SystemExit) as caught:
                build._terminated(signal.SIGHUP, None)
        self.assertEqual(caught.exception.code, 128 + signal.SIGHUP)


if __name__ == "__main__":
    unittest.main()
