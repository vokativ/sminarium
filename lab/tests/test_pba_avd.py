"""lab/pba_avd.py without an emulator: only `pba-` names are made or deleted, create writes the ini and config, delete removes both
(by hand when avdmanager is absent) and refuses an AVD that is running. `run` is tested against a fake `emulator` (a sleeping script) and a
fake `adb` in a temp dir, never a real emulator or device: a taken port is refused before anything is made, an emulator of another AVD on
the port is never run against or killed, a hung `adb emu kill` does not leak the emulator, a failed create leaves nothing, the command's whole
process group is stopped before the emulator and the AVD (also on a signal), an AVD whose ini names another path or is a symlink is never deleted.
Run: python3 -m unittest lab/tests/test_pba_avd.py"""
import argparse
import contextlib
import errno
import fcntl
import io
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

LAB = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(LAB))
import pba_avd  # noqa: E402


class PbaAvdTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "avd"
        self.sdk = Path(self.tmp.name) / "sdk"
        (self.sdk / pba_avd.IMAGE).mkdir(parents=True)
        self.environ = {"PATH": "/nonexistent"}  # no avdmanager on PATH

    def test_names_that_do_not_start_with_pba_are_refused_for_create_and_delete(self):
        for name in ("Pixel_10_Pro_Fold", "pba_updrestore", "pba-", "pba-UP", "x-pba-a", "pba-a/../b"):
            with self.assertRaises(pba_avd.Refused, msg=name):
                pba_avd.check_name(name)
            with self.assertRaises(pba_avd.Refused, msg=name):
                pba_avd.create(name, "6G", self.home, self.sdk)
            with self.assertRaises(pba_avd.Refused, msg=name):
                pba_avd.delete(name, self.home, self.environ)

    def test_the_screen_profile_sets_the_size_and_density_and_an_unknown_one_is_refused(self):
        pba_avd.create("pba-test-tab", "6G", self.home, self.sdk, profile="tablet")
        config = (self.home / "pba-test-tab.avd" / "config.ini").read_text()
        for line in ("hw.lcd.width=2560", "hw.lcd.height=1600", "hw.lcd.density=276"):
            self.assertIn(line, config)
        pba_avd.create("pba-test-phone", "6G", self.home, self.sdk)
        self.assertIn("hw.lcd.width=1080", (self.home / "pba-test-phone.avd" / "config.ini").read_text())
        with self.assertRaises(pba_avd.Refused):
            pba_avd.create("pba-test-odd", "6G", self.home, self.sdk, profile="watch")
        self.assertFalse((self.home / "pba-test-odd.avd").exists())

    def test_api_and_image_pick_an_older_system_image_and_a_bad_one_is_refused(self):
        (self.sdk / "system-images/android-29/google_apis/x86_64").mkdir(parents=True)
        pba_avd.create("pba-test-old", "6G", self.home, self.sdk, api=29)
        config = (self.home / "pba-test-old.avd" / "config.ini").read_text()
        for line in ("image.sysdir.1=system-images/android-29/google_apis/x86_64/", "target=android-29", "tag.id=google_apis", "PlayStore.enabled=false"):
            self.assertIn(line, config)
        self.assertIn("target=android-29", (self.home / "pba-test-old.ini").read_text())
        pba_avd.create("pba-test-def", "6G", self.home, self.sdk)
        self.assertIn("target=android-37.2", (self.home / "pba-test-def.ini").read_text())
        (self.sdk / "system-images/android-31/google_apis_playstore/x86_64").mkdir(parents=True)
        pba_avd.create("pba-test-ps", "6G", self.home, self.sdk, image="system-images;android-31;google_apis_playstore;x86_64")
        self.assertIn("PlayStore.enabled=true", (self.home / "pba-test-ps.avd" / "config.ini").read_text())
        for kwargs in ({"api": 28}, {"image": "system-images;android-29;google_apis;arm64-v8a"}, {"image": "../x"}, {"api": 29, "image": "system-images;android-29;google_apis;x86_64"}):
            with self.assertRaises(pba_avd.Refused, msg=str(kwargs)):
                pba_avd.create("pba-test-bad", "6G", self.home, self.sdk, **kwargs)
            self.assertFalse((self.home / "pba-test-bad.avd").exists())

    def test_create_then_delete_by_hand_removes_the_directory_and_the_ini(self):
        pba_avd.create("pba-test-1", "6G", self.home, self.sdk)
        self.assertIn("disk.dataPartition.size=6G", (self.home / "pba-test-1.avd" / "config.ini").read_text())
        self.assertIn(f"path={self.home / 'pba-test-1.avd'}", (self.home / "pba-test-1.ini").read_text())
        (self.home / "pba-test-1.avd" / "userdata.img").write_bytes(b"0" * 4096)
        with mock.patch.object(pba_avd, "running_emulators", return_value=False), mock.patch.object(pba_avd, "find_avdmanager", return_value=None):
            self.assertGreaterEqual(pba_avd.delete("pba-test-1", self.home, self.environ), 4096)
        self.assertFalse((self.home / "pba-test-1.avd").exists())
        self.assertFalse((self.home / "pba-test-1.ini").exists())

    def test_an_existing_avd_is_not_overwritten_and_a_running_one_is_not_deleted(self):
        pba_avd.create("pba-test-2", "6G", self.home, self.sdk)
        with self.assertRaises(pba_avd.Refused):
            pba_avd.create("pba-test-2", "6G", self.home, self.sdk)
        with mock.patch.object(pba_avd, "running_emulators", return_value=True):
            with self.assertRaises(pba_avd.Refused):
                pba_avd.delete("pba-test-2", self.home, self.environ)
        self.assertTrue((self.home / "pba-test-2.avd").is_dir())

    def test_avdmanager_is_used_when_found(self):
        pba_avd.create("pba-test-3", "6G", self.home, self.sdk)
        with mock.patch.object(pba_avd, "running_emulators", return_value=False), mock.patch.object(pba_avd, "find_avdmanager", return_value="/x/avdmanager"), \
                mock.patch.object(pba_avd.subprocess, "run") as run:
            pba_avd.delete("pba-test-3", self.home, self.environ)
        self.assertEqual(run.call_args[0][0], ["/x/avdmanager", "delete", "avd", "-n", "pba-test-3"])
        self.assertFalse((self.home / "pba-test-3.ini").exists())  # whatever avdmanager left is removed by hand

    def fake_avdmanager(self):
        """An avdmanager that only records its arguments in `avdmanager.log`; returns its path."""
        return str(script(Path(self.tmp.name) / "avdmanager", f'echo "$@" >> {Path(self.tmp.name) / "avdmanager.log"}\n'))

    def delete_refused(self, name):
        """delete() with the fake avdmanager found: must raise Refused and never call it; returns the message."""
        with mock.patch.object(pba_avd, "running_emulators", return_value=False), mock.patch.object(pba_avd, "find_avdmanager", return_value=self.fake_avdmanager()):
            with self.assertRaises(pba_avd.Refused) as refused:
                pba_avd.delete(name, self.home, self.environ)
        self.assertFalse((Path(self.tmp.name) / "avdmanager.log").exists(), "avdmanager was called")
        return str(refused.exception)

    def test_an_ini_whose_path_is_another_avd_is_refused_and_nothing_is_deleted_nor_delegated(self):
        other = self.home / "Pixel_10_Pro_Fold.avd"
        other.mkdir(parents=True)
        (other / "userdata.img").write_bytes(b"owner data")
        pba_avd.create("pba-alias", "6G", self.home, self.sdk)
        (self.home / "pba-alias.ini").write_text(f"avd.ini.encoding=UTF-8\npath={other}\n")
        message = self.delete_refused("pba-alias")
        self.assertIn("Pixel_10_Pro_Fold.avd", message)
        self.assertEqual((other / "userdata.img").read_bytes(), b"owner data")
        self.assertTrue((self.home / "pba-alias.avd").is_dir() and (self.home / "pba-alias.ini").is_file())
        # the same with no path= at all, and with a second path= that names another AVD: every path= must match
        (self.home / "pba-alias.ini").write_text("avd.ini.encoding=UTF-8\n")
        self.assertIn("no path", self.delete_refused("pba-alias"))
        (self.home / "pba-alias.ini").write_text(f"path={self.home / 'pba-alias.avd'}\npath={other}\n")
        self.delete_refused("pba-alias")
        self.assertEqual((other / "userdata.img").read_bytes(), b"owner data")

    def test_a_symlinked_ini_or_avd_directory_is_refused_and_nothing_is_deleted_nor_delegated(self):
        pba_avd.create("pba-link", "6G", self.home, self.sdk)
        real_ini = Path(self.tmp.name) / "elsewhere.ini"
        (self.home / "pba-link.ini").rename(real_ini)  # the content is right: path=<home>/pba-link.avd
        (self.home / "pba-link.ini").symlink_to(real_ini)
        self.delete_refused("pba-link")
        self.assertTrue(real_ini.is_file() and (self.home / "pba-link.avd").is_dir())
        (self.home / "pba-link.ini").unlink()
        real_ini.rename(self.home / "pba-link.ini")
        moved = Path(self.tmp.name) / "moved.avd"
        (self.home / "pba-link.avd").rename(moved)
        (self.home / "pba-link.avd").symlink_to(moved, target_is_directory=True)
        self.delete_refused("pba-link")
        self.assertTrue(moved.is_dir() and (self.home / "pba-link.ini").is_file())

    def test_a_path_that_names_this_avd_through_a_symlinked_home_is_accepted(self):
        pba_avd.create("pba-ok", "6G", self.home, self.sdk)
        via = Path(self.tmp.name) / "via"
        via.symlink_to(self.home, target_is_directory=True)
        (self.home / "pba-ok.ini").write_text(f"path={via / 'pba-ok.avd'}\n")
        with mock.patch.object(pba_avd, "running_emulators", return_value=False), mock.patch.object(pba_avd, "find_avdmanager", return_value=None):
            pba_avd.delete("pba-ok", self.home, self.environ)
        self.assertFalse((self.home / "pba-ok.avd").exists() or (self.home / "pba-ok.ini").exists())

    def test_a_create_that_fails_part_way_leaves_nothing_and_a_refused_one_leaves_the_existing_avd(self):
        real = Path.write_text

        def full_disk(path, *args, **kwargs):
            if path.name == "pba-test-4.ini":
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(path, *args, **kwargs)

        with mock.patch.object(Path, "write_text", full_disk):
            with self.assertRaises(OSError):
                pba_avd.create("pba-test-4", "6G", self.home, self.sdk)
        self.assertEqual(list(self.home.iterdir()), [])
        pba_avd.create("pba-test-5", "6G", self.home, self.sdk)
        with self.assertRaises(pba_avd.Refused):
            pba_avd.create("pba-test-5", "22G", self.home, self.sdk)
        self.assertIn("disk.dataPartition.size=6G", (self.home / "pba-test-5.avd" / "config.ini").read_text())

    def test_a_command_killed_by_a_signal_is_reported_as_128_plus_the_signal(self):
        self.assertEqual([pba_avd.exit_status(status) for status in (0, 7, -15, -9)], [0, 7, 143, 137])

    # ---- running emulators: -avd NAME and @NAME, fail closed ----

    def fake_proc(self, *argvs):
        """A patch that makes pba_avd read this fake /proc: one pid directory per argv list (an empty list is a process without a command line)."""
        proc = Path(self.tmp.name) / "proc"
        proc.mkdir(exist_ok=True)
        for number, argv in enumerate(argvs, 100):
            (proc / str(number)).mkdir(exist_ok=True)
            (proc / str(number) / "cmdline").write_bytes(b"".join(part.encode() + b"\0" for part in argv))
        return mock.patch.object(pba_avd, "PROC", proc)

    def test_an_emulator_started_with_at_name_or_dash_avd_is_running_that_avd_and_only_that_one(self):
        sdk_emulator = "/sdk/emulator/emulator"
        cases = [
            ([sdk_emulator, "@pba-x", "-no-window"], True),
            ([sdk_emulator, "-port", "5590", "-avd", "pba-x"], True),
            (["/sdk/emulator/qemu/linux-x86_64/qemu-system-x86_64", "-avd", "pba-x", "-port", "5590"], True),
            (["/bin/sh", sdk_emulator, "@pba-x"], True),  # the emulator as a script run by an interpreter
            ([sdk_emulator, "@pba-xy"], False),
            ([sdk_emulator, "-avd", "pba-xy"], False),
            ([sdk_emulator, "-avd=pba-x"], False),
            ([sdk_emulator, "@Pixel_10_Pro_Fold"], False),
            (["vim", "@pba-x"], False),  # not an emulator process
            ([], False),
        ]
        for argv, expected in cases:
            with self.subTest(argv=argv), self.fake_proc(argv, ["sleep", "5"]):
                self.assertEqual(pba_avd.running_emulators("pba-x"), expected)

    def test_a_real_emulator_process_started_with_at_name_is_found_in_the_real_process_list(self):
        emulator = script(Path(self.tmp.name) / "emulator", "sleep 60\n")
        process = subprocess.Popen([str(emulator), "@pba-live", "-no-window"], start_new_session=True)

        def stop_group():
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)   # the shell and its `sleep` child
            process.wait()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:   # an orphaned `sleep` is reaped by init a moment later
                try:
                    os.killpg(process.pid, 0)
                except ProcessLookupError:
                    return
                time.sleep(0.02)
            self.fail("the emulator helper's process group is still alive")
        self.addCleanup(stop_group)
        self.assertTrue(pba_avd.running_emulators("pba-live"))
        self.assertFalse(pba_avd.running_emulators("pba-liv"))

    def test_delete_refuses_an_avd_whose_emulator_was_started_with_at_name(self):
        pba_avd.create("pba-x", "6G", self.home, self.sdk)
        (self.home / "pba-x.avd" / "userdata.img").write_bytes(b"0" * 4096)
        with self.fake_proc(["/sdk/emulator/emulator", "@pba-x"]), mock.patch.object(pba_avd, "find_avdmanager", return_value=None):
            with self.assertRaises(pba_avd.Refused) as refused:
                pba_avd.delete("pba-x", self.home, self.environ)
        self.assertIn("emulator is running", str(refused.exception))
        self.assertEqual((self.home / "pba-x.avd" / "userdata.img").stat().st_size, 4096)
        self.assertTrue((self.home / "pba-x.ini").is_file())

    def test_delete_refuses_when_the_process_list_cannot_be_read(self):
        pba_avd.create("pba-x", "6G", self.home, self.sdk)
        with mock.patch.object(pba_avd, "find_avdmanager", return_value=None):
            with mock.patch.object(pba_avd, "PROC", Path(self.tmp.name) / "no-such-proc"):
                with self.assertRaises(pba_avd.Refused) as refused:
                    pba_avd.delete("pba-x", self.home, self.environ)
            self.assertIn("cannot read the process list", str(refused.exception))
            with self.fake_proc(["sleep", "5"]):  # one process whose command line cannot be read (here: not a file)
                (Path(self.tmp.name) / "proc" / "101").mkdir()
                (Path(self.tmp.name) / "proc" / "101" / "cmdline").mkdir()
                with self.assertRaises(pba_avd.Refused):
                    pba_avd.delete("pba-x", self.home, self.environ)
            empty = Path(self.tmp.name) / "empty-proc"  # nothing listed at all
            empty.mkdir()
            with mock.patch.object(pba_avd, "PROC", empty):
                with self.assertRaises(pba_avd.Refused):
                    pba_avd.delete("pba-x", self.home, self.environ)
        self.assertTrue((self.home / "pba-x.avd").is_dir() and (self.home / "pba-x.ini").is_file())

    # ---- a failed directory removal keeps the ini and is reported ----

    def main_with(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"ANDROID_AVD_HOME": str(self.home)}), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = pba_avd.main(list(args))
        return status, out.getvalue(), err.getvalue()

    def make_avd_with_files(self, name):
        pba_avd.create(name, "6G", self.home, self.sdk)
        (self.home / f"{name}.avd" / "userdata.img").write_bytes(b"0" * 4096)
        (self.home / f"{name}.avd" / "sdcard.img").write_bytes(b"0" * 8192)

    def test_a_failed_directory_removal_keeps_the_ini_reports_only_what_was_freed_and_exits_non_zero(self):
        self.make_avd_with_files("pba-stuck")
        directory = self.home / "pba-stuck.avd"
        total = pba_avd.size_of(directory)

        def partial(path, *args, **kwargs):
            (Path(path) / "userdata.img").unlink(missing_ok=True)  # one file goes, then the removal fails
            raise PermissionError(errno.EACCES, "Permission denied", str(Path(path) / "sdcard.img"))

        with mock.patch.object(pba_avd, "running_emulators", return_value=False), mock.patch.object(pba_avd, "find_avdmanager", return_value=None):
            with mock.patch.object(pba_avd.shutil, "rmtree", partial):
                with self.assertRaises(pba_avd.DeleteFailed) as failed:
                    pba_avd.delete("pba-stuck", self.home, self.environ)
                self.assertTrue((self.home / "pba-stuck.ini").is_file(), "the ini must stay so list and a retry can find the AVD")
                self.assertEqual(failed.exception.freed, 4096)
                self.assertLess(failed.exception.freed, total)
                self.assertIn("Permission denied", str(failed.exception))
                self.assertIn(f"{4096} of {total} bytes", str(failed.exception))
                status, out, err = self.main_with("delete", "pba-stuck")  # nothing left to remove but sdcard.img: fails again
                self.assertNotEqual(status, 0)
                self.assertNotIn("deleted", out)
                self.assertIn("Permission denied", err)
            self.assertTrue((self.home / "pba-stuck.ini").is_file() and directory.is_dir())
            # the cause is fixed: the retry finds the AVD and finishes
            status, out, _ = self.main_with("delete", "pba-stuck")
        self.assertEqual(status, 0)
        self.assertIn("deleted pba-stuck", out)
        self.assertFalse(directory.exists() or (self.home / "pba-stuck.ini").exists())

    @unittest.skipIf(os.geteuid() == 0, "root can remove files from a directory that is not writable")
    def test_an_unwritable_subdirectory_leaves_the_ini_and_the_remaining_files_listed(self):
        self.make_avd_with_files("pba-locked")
        sub = self.home / "pba-locked.avd" / "snapshots"
        sub.mkdir()
        (sub / "ram.bin").write_bytes(b"0" * 2048)
        sub.chmod(0o500)
        self.addCleanup(lambda: sub.exists() and sub.chmod(0o700))
        with mock.patch.object(pba_avd, "running_emulators", return_value=False), mock.patch.object(pba_avd, "find_avdmanager", return_value=None):
            status, out, err = self.main_with("delete", "pba-locked")
        self.assertNotEqual(status, 0)
        self.assertNotIn("deleted", out)
        self.assertIn("pba-locked.ini was kept", err)
        self.assertTrue((self.home / "pba-locked.ini").is_file() and (sub / "ram.bin").is_file())

    def test_list_shows_an_avd_directory_without_an_ini_as_an_orphan_with_its_size(self):
        self.make_avd_with_files("pba-kept")
        orphan = self.home / "pba-orphan.avd"
        orphan.mkdir()
        (orphan / "userdata.img").write_bytes(b"0" * 20_000_000)
        status, out, _ = self.main_with("list")
        self.assertEqual(status, 0)
        lines = {line.split("\t")[0]: line for line in out.splitlines()}
        self.assertIn("agent-made", lines["pba-kept"])
        self.assertIn("orphan", lines["pba-orphan"])
        self.assertEqual(lines["pba-kept"].split("\t")[1], "0.00 GB")
        self.assertEqual(lines["pba-orphan"].split("\t")[1], "0.02 GB")
        self.assertEqual(len([line for line in out.splitlines() if line.startswith("pba-orphan")]), 1)

    # ---- the lifecycle lock ----

    def hold_lock_in_another_process(self, name):
        """A child process holding the flock on `<home>/<name>.pba-lock`; returns once it does. Killed at cleanup."""
        self.home.mkdir(parents=True, exist_ok=True)
        holder = subprocess.Popen([sys.executable, "-c", "import fcntl,sys,time\nf=open(sys.argv[1],'a')\nfcntl.flock(f,fcntl.LOCK_EX)\nprint('ready',flush=True)\ntime.sleep(60)",
                                   str(pba_avd.lock_path(name, self.home))], stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (holder.kill(), holder.wait(), holder.stdout.close()))
        self.assertEqual(holder.stdout.readline().strip(), "ready")
        return holder

    def test_a_manual_delete_refuses_while_another_process_holds_the_lifecycle_lock_and_works_once_it_is_gone(self):
        self.make_avd_with_files("pba-busy")
        holder = self.hold_lock_in_another_process("pba-busy")
        with mock.patch.object(pba_avd, "running_emulators", return_value=False), mock.patch.object(pba_avd, "find_avdmanager", return_value=None):
            status, out, err = self.main_with("delete", "pba-busy")
            self.assertEqual(status, 2)
            self.assertIn("lifecycle lock", err)
            self.assertNotIn("deleted", out)
            self.assertTrue((self.home / "pba-busy.avd" / "userdata.img").is_file() and (self.home / "pba-busy.ini").is_file())
            holder.kill()
            holder.wait()  # the lock file stays behind, unlocked: a stale lock
            self.assertTrue(pba_avd.lock_path("pba-busy", self.home).exists())
            status, out, _ = self.main_with("delete", "pba-busy")
        self.assertEqual(status, 0)
        self.assertFalse(any(self.home.glob("pba-busy*")), "the AVD and the lock file are both gone")

    def test_the_lifecycle_lock_is_a_private_regular_file_never_a_symlink_and_is_exclusive(self):
        self.home.mkdir(parents=True)
        fd = pba_avd.acquire_lock("pba-lk", self.home)
        path = pba_avd.lock_path("pba-lk", self.home)
        self.assertEqual(path.name, "pba-lk.pba-lock")
        self.assertEqual(stat_mode(path), 0o600)
        with self.assertRaises(pba_avd.Refused):
            pba_avd.acquire_lock("pba-lk", self.home)
        pba_avd.release_lock(fd, "pba-lk", self.home)
        self.assertFalse(path.exists())
        target = Path(self.tmp.name) / "target"
        target.write_text("x")
        path.symlink_to(target)
        with self.assertRaises(pba_avd.Refused):
            pba_avd.acquire_lock("pba-lk", self.home)
        self.assertEqual(target.read_text(), "x")

    def test_a_lock_file_unlinked_by_its_previous_holder_after_it_was_opened_is_not_taken_as_a_lock(self):
        self.home.mkdir(parents=True)
        path = pba_avd.lock_path("pba-re", self.home)
        real_open, calls = os.open, []

        def open_then_replace(target, *args, **kwargs):
            fd = real_open(target, *args, **kwargs)
            if not calls:  # the first open gets an inode that is unlinked and replaced before it is locked
                calls.append(fd)
                os.unlink(target)
                real_open(target, os.O_CREAT | os.O_WRONLY, 0o600)
            return fd

        with mock.patch.object(pba_avd.os, "open", open_then_replace):
            fd = pba_avd.acquire_lock("pba-re", self.home)
        self.assertEqual(os.fstat(fd).st_ino, os.lstat(path).st_ino)
        pba_avd.release_lock(fd, "pba-re", self.home)


def script(path, text):
    path.write_text("#!/bin/sh\n" + text)
    path.chmod(0o755)
    return path


class PbaAvdRunTest(unittest.TestCase):
    """`run` and `stop_emulator` with a fake emulator (a script that records its arguments and pid, then sleeps) and a fake adb."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home, self.sdk = self.root / "avd", self.root / "sdk"
        (self.sdk / pba_avd.IMAGE).mkdir(parents=True)
        (self.sdk / "emulator").mkdir()
        self.pidfile, self.emulator_args, self.adb_log, self.ran = (self.root / name for name in ("emulator.pid", "emulator.args", "adb.log", "ran"))
        script(self.sdk / "emulator" / "emulator", f'echo "$@" > {self.emulator_args}\necho $$ > {self.pidfile}\nexec sleep 60\n')
        self.addCleanup(self.kill_emulator)
        self.environ = {"PATH": os.environ["PATH"], "ANDROID_AVD_HOME": str(self.home), "ANDROID_SDK_ROOT": str(self.sdk)}
        for patcher in (mock.patch.object(pba_avd, "running_emulators", return_value=False), mock.patch.object(pba_avd, "find_avdmanager", return_value=None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.arguments = argparse.Namespace(name="pba-fake", port=5590, data_size="6G", profile="phone", api=None, image=None, boot_timeout=30)
        self.command = [sys.executable, "-c", "import os,sys;open(sys.argv[1],'w').write(os.environ['ANDROID_SERIAL'])", str(self.ran)]

    def emulator_pid(self):
        try:
            return int(self.pidfile.read_text())
        except (OSError, ValueError):
            return None

    def emulator_alive(self):
        pid = self.emulator_pid()
        return pid is not None and os.path.exists(f"/proc/{pid}")

    def kill_emulator(self):
        pid = self.emulator_pid()
        try:
            if pid is not None and Path(f"/proc/{pid}/cmdline").read_bytes().startswith(b"sleep\0"):
                os.kill(pid, signal.SIGKILL)
        except OSError:
            pass

    def adb_calls(self):
        return self.adb_log.read_text() if self.adb_log.exists() else ""

    def fake_adb(self, attached=False, reported="pba-fake", kill=None, wait_for_emulator=True):
        """A fake adb: logs every call; `devices` lists emulator-5590 when `attached`; `emu avd name` answers `reported`; `emu kill` runs `kill`
        (default: ends the fake emulator); getprop says booted. Calls other than `devices` wait for the fake emulator to have started."""
        kill = kill or f"kill $(cat {self.pidfile})"
        listing = "printf 'emulator-5590\\tdevice\\n'" if attached else ":"
        wait = f"for i in $(seq 100); do [ -s {self.pidfile} ] && break; sleep 0.05; done\n" if wait_for_emulator else ""
        return str(script(self.root / "adb", f'''echo "$@" >> {self.adb_log}
case "$*" in
  devices) echo "List of devices attached"; {listing} ;;
  *)
    {wait}
    case "$*" in
      *"emu avd name") echo {reported}; echo OK ;;
      *"emu kill") {kill} ;;
      *getprop*) echo 1 ;;
    esac ;;
esac
'''))

    def run_pba(self, adb, command=None):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            status = pba_avd.run(self.arguments, command or self.command, self.environ, adb=adb)
        return status, errors.getvalue()

    def assert_nothing_left(self):
        self.assertEqual([p.name for p in self.home.glob("pba-*")] if self.home.exists() else [], [])

    def test_a_normal_run_sets_the_serial_kills_the_emulator_through_adb_and_deletes_the_avd(self):
        status, errors = self.run_pba(self.fake_adb())
        self.assertEqual((status, errors), (0, ""))
        self.assertEqual(self.ran.read_text(), "emulator-5590")
        self.assertIn("-avd pba-fake -port 5590 -wipe-data", self.emulator_args.read_text())
        self.assertIn("-s emulator-5590 emu kill", self.adb_calls())
        self.assertFalse(self.emulator_alive())
        self.assert_nothing_left()

    def test_the_commands_status_is_passed_on_and_a_signal_death_is_128_plus_the_signal(self):
        status, _ = self.run_pba(self.fake_adb(), [sys.executable, "-c", "raise SystemExit(7)"])
        self.assertEqual(status, 7)
        status, _ = self.run_pba(self.fake_adb(), [sys.executable, "-c", "import os,signal;os.kill(os.getpid(), signal.SIGTERM)"])
        self.assertEqual(status, 128 + signal.SIGTERM)
        self.assert_nothing_left()

    def test_a_port_that_is_already_an_adb_device_is_refused_before_anything_is_made(self):
        status, errors = self.run_pba(self.fake_adb(attached=True))
        self.assertEqual(status, 2)
        self.assertIn("emulator-5590 is already attached", errors)
        self.assertFalse(self.ran.exists() or self.emulator_args.exists())
        self.assertNotIn("emu kill", self.adb_calls())
        self.assertFalse(self.home.exists())

    def test_a_port_that_is_already_bound_is_refused_before_anything_is_made(self):
        with socket.socket() as holder:
            holder.bind(("127.0.0.1", 0))
            holder.listen()
            self.arguments.port = holder.getsockname()[1]
            status, errors = self.run_pba(self.fake_adb())
        self.assertEqual(status, 2)
        self.assertIn("cannot be used", errors)
        self.assertFalse(self.ran.exists() or self.emulator_args.exists())
        self.assertFalse(self.home.exists())

    def test_an_unusable_adb_is_refused_before_anything_is_made(self):
        status, errors = self.run_pba("/nonexistent/adb")
        self.assertEqual(status, 2)
        self.assertIn("cannot tell whether emulator-5590 is taken", errors)
        self.assertFalse(self.emulator_args.exists())
        self.assertFalse(self.home.exists())

    def test_an_emulator_of_another_avd_on_the_port_is_never_run_against_or_killed(self):
        # nothing listed by `adb devices` (the clash appears after the start), but the serial answers as the owner's AVD
        status, errors = self.run_pba(self.fake_adb(reported="Pixel_10_Pro_Fold"))
        self.assertEqual(status, 2)
        self.assertIn("Pixel_10_Pro_Fold", errors)
        self.assertFalse(self.ran.exists(), "the command ran against someone else's emulator")
        self.assertNotIn("emu kill", self.adb_calls())
        self.assertFalse(self.emulator_alive(), "our own emulator process must be stopped (process group), by signal")
        self.assert_nothing_left()

    def stop_with(self, adb):
        process = subprocess.Popen(["sleep", "60"], start_new_session=True)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        pba_avd.stop_emulator(process, "emulator-5590", "pba-fake", adb=adb, timeout=1)
        return process

    def test_a_hung_adb_emu_kill_still_ends_the_emulator_by_signal(self):
        process = self.stop_with(self.fake_adb(kill="exec sleep 60", wait_for_emulator=False))
        self.assertIn("emu kill", self.adb_calls())
        self.assertEqual(process.poll(), -signal.SIGTERM)

    def test_a_hung_adb_that_cannot_even_report_the_name_still_ends_the_emulator_by_signal(self):
        process = self.stop_with(script(self.root / "adb", "exec sleep 60\n"))
        self.assertEqual(process.poll(), -signal.SIGTERM)

    def test_a_missing_adb_still_ends_the_emulator_by_signal(self):
        process = self.stop_with("/nonexistent/adb")
        self.assertEqual(process.poll(), -signal.SIGTERM)

    def test_stop_emulator_does_not_send_emu_kill_to_a_serial_of_another_avd(self):
        process = self.stop_with(self.fake_adb(reported="Pixel_10_Pro_Fold", wait_for_emulator=False))
        self.assertNotIn("emu kill", self.adb_calls())
        self.assertEqual(process.poll(), -signal.SIGTERM)

    # ---- the wrapped command's whole process group ----

    def child_command(self, tail):
        """A shell that starts a background `sleep 300` (pid written to `child.pid`), then runs `tail`."""
        return ["sh", "-c", f"sleep 300 & echo $! > {self.root / 'child.pid'}\n{tail}"]

    def child_alive(self):
        pid = int((self.root / "child.pid").read_text())
        self.addCleanup(lambda: os.path.exists(f"/proc/{pid}") and os.kill(pid, signal.SIGKILL))
        return os.path.exists(f"/proc/{pid}")

    def wrap_recording(self, seen):
        """Patches stop_emulator and delete to record, as seen['stop'] and seen['delete'], whether the command's child still lived when they ran."""
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        for name in ("stop_emulator", "delete"):
            real = getattr(pba_avd, name)

            def wrapper(*args, _name=name, _real=real, **kwargs):
                seen[_name] = self.child_alive()
                return _real(*args, **kwargs)

            stack.enter_context(mock.patch.object(pba_avd, name, wrapper))

    def signal_wrapper_once_started(self, number=signal.SIGTERM):
        """From a thread, sends `number` to this process (the wrapper) once the command's child has started."""
        def send():
            for _ in range(400):
                if (self.root / "child.pid").exists() and (self.root / "child.pid").read_text().strip():
                    break
                time.sleep(0.05)
            if signal.getsignal(number) is not signal.SIG_DFL:  # never kill the test runner when the wrapper's handler is not installed
                os.kill(os.getpid(), number)

        thread = threading.Thread(target=send)
        thread.start()
        self.addCleanup(thread.join)

    def test_a_background_child_of_the_command_is_stopped_before_the_emulator_and_the_avd_are(self):
        seen = {}
        self.wrap_recording(seen)
        status, errors = self.run_pba(self.fake_adb(), self.child_command("exit 3"))  # the shell exits at once and leaves the sleep behind
        self.assertEqual((status, errors), (3, ""))
        self.assertEqual(seen, {"stop_emulator": False, "delete": False})
        self.assertFalse(self.child_alive())
        self.assert_nothing_left()

    def test_a_signal_to_the_wrapper_stops_the_commands_whole_group_before_the_avd_is_deleted(self):
        seen = {}
        self.wrap_recording(seen)
        self.signal_wrapper_once_started(signal.SIGTERM)
        status, _ = self.run_pba(self.fake_adb(), self.child_command("wait"))
        self.assertEqual(status, 128 + signal.SIGTERM)
        self.assertEqual(seen, {"stop_emulator": False, "delete": False})
        self.assertFalse(self.child_alive())
        self.assertFalse(self.emulator_alive())
        self.assert_nothing_left()

    def test_a_command_group_that_ignores_sigterm_is_killed_after_the_grace_period(self):
        seen = {}
        self.wrap_recording(seen)
        self.signal_wrapper_once_started(signal.SIGHUP)
        with mock.patch.object(pba_avd, "GROUP_GRACE", 0.3):
            status, _ = self.run_pba(self.fake_adb(), ["sh", "-c", f"trap '' TERM\nsleep 300 & echo $! > {self.root / 'child.pid'}\nwait"])
        self.assertEqual(status, 128 + signal.SIGHUP)
        self.assertEqual(seen, {"stop_emulator": False, "delete": False})
        self.assertFalse(self.child_alive())
        self.assert_nothing_left()

    def test_the_command_runs_in_its_own_group_and_the_wrappers_group_is_never_signalled(self):
        out = self.root / "pgids"
        command = [sys.executable, "-c", "import os,sys;open(sys.argv[1],'w').write(f'{os.getpgrp()} {os.getpid()}')", str(out)]
        with mock.patch.object(pba_avd.os, "killpg", wraps=os.killpg) as killpg:
            status, _ = self.run_pba(self.fake_adb(), command)
        self.assertEqual(status, 0)
        group, pid = map(int, out.read_text().split())
        self.assertEqual(group, pid)
        self.assertNotEqual(group, os.getpgrp())
        self.assertNotIn(os.getpgrp(), [call.args[0] for call in killpg.call_args_list])

    # ---- the lifecycle lock around a run ----

    def lock_state(self, name="pba-fake"):
        """'missing' (no lock file), 'held' (the flock is taken by someone else) or 'free', probed with a fresh open file description."""
        try:
            fd = os.open(pba_avd.lock_path(name, self.home), os.O_RDWR)
        except FileNotFoundError:
            return "missing"
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "held"
        finally:
            os.close(fd)
        return "free"

    def test_a_run_holds_the_lifecycle_lock_from_before_create_until_after_delete_and_then_removes_it(self):
        seen = {}
        for function in ("create", "delete"):
            real = getattr(pba_avd, function)

            def wrapper(*args, _function=function, _real=real, **kwargs):
                seen[f"{_function} before"] = self.lock_state()
                try:
                    return _real(*args, **kwargs)
                finally:
                    seen[f"{_function} after"] = self.lock_state()

            patcher = mock.patch.object(pba_avd, function, wrapper)
            patcher.start()
            self.addCleanup(patcher.stop)
        probe = self.root / "probe"
        # the command is a child process: it must not inherit the lock, and still sees it held by the wrapper
        command = [sys.executable, "-c", "import fcntl,os,sys\n"
                   "try:\n    fd=os.open(sys.argv[1],os.O_RDWR)\nexcept FileNotFoundError:\n    r='missing'\n"
                   "else:\n    try:\n        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB); r='free'\n    except BlockingIOError:\n        r='held'\n"
                   "open(sys.argv[2],'w').write(r)", str(pba_avd.lock_path("pba-fake", self.home)), str(probe)]
        status, errors = self.run_pba(self.fake_adb(), command)
        self.assertEqual((status, errors), (0, ""))
        self.assertEqual(seen, {"create before": "held", "create after": "held", "delete before": "held", "delete after": "held"})
        self.assertEqual(probe.read_text(), "held")
        self.assertEqual(self.lock_state(), "missing")
        self.assert_nothing_left()

    def test_the_lifecycle_lock_is_held_through_delete_and_released_on_a_signal_too(self):
        seen = {}
        real = pba_avd.delete

        def watching(*args, **kwargs):
            seen["during delete"] = self.lock_state()
            return real(*args, **kwargs)

        self.signal_wrapper_once_started(signal.SIGTERM)
        with mock.patch.object(pba_avd, "delete", watching):
            status, _ = self.run_pba(self.fake_adb(), self.child_command("wait"))
        self.assertEqual(status, 128 + signal.SIGTERM)
        self.assertEqual(seen, {"during delete": "held"})
        self.assertEqual(self.lock_state(), "missing")
        self.assert_nothing_left()

    def test_a_run_refuses_a_name_whose_lifecycle_lock_another_process_holds_and_leaves_that_lock_alone(self):
        self.home.mkdir(parents=True)
        holder = os.open(pba_avd.lock_path("pba-fake", self.home), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, holder)
        fcntl.flock(holder, fcntl.LOCK_EX)
        status, errors = self.run_pba(self.fake_adb())
        self.assertEqual(status, 2)
        self.assertIn("lifecycle lock", errors)
        self.assertFalse(self.emulator_args.exists() or self.ran.exists())
        self.assertEqual(self.lock_state(), "held")
        self.assertEqual([p.name for p in self.home.glob("pba-*")], ["pba-fake.pba-lock"])

    def test_a_run_whose_avd_cannot_be_removed_exits_non_zero_keeps_the_ini_and_still_releases_the_lock(self):
        calls = []

        def failing(path, *args, **kwargs):
            calls.append(path)
            raise PermissionError(errno.EACCES, "Permission denied", str(path))

        with mock.patch.object(pba_avd.shutil, "rmtree", failing):
            status, errors = self.run_pba(self.fake_adb())
        self.assertEqual(calls, [self.home / "pba-fake.avd"])
        self.assertEqual(status, 2, "the command succeeded but the AVD is still there: not a success")
        self.assertEqual(self.ran.read_text(), "emulator-5590")
        self.assertIn("pba-fake.ini was kept", errors)
        self.assertIn("delete pba-fake", errors)
        self.assertTrue((self.home / "pba-fake.ini").is_file() and (self.home / "pba-fake.avd").is_dir())
        self.assertEqual(self.lock_state(), "missing")


def stat_mode(path):
    return os.lstat(path).st_mode & 0o777


if __name__ == "__main__":
    unittest.main()
