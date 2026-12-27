"""Second round of tests for lab_retention.py (PR #74, fix check of e90c21e): a symlinked harness cache, an unreadable mount
table, odd lock files, marker creation under parallel builds, the claim boundary, recovery of interrupted deletions.

Each test states the one mistake it catches. Temporary directories and a fake HOME only.
"""
import argparse
import concurrent.futures
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import types
import unittest
from unittest import mock

from test_lab_retention import Base, NOW, listing, lr, make_run, name


class WithHome(Base):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def private_output(path):
        path = Path(path)
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        return path.resolve()

    def resolve(self, **kw):
        parser = argparse.ArgumentParser()
        lr.add_arguments(parser, "auth")
        arguments = parser.parse_args([f"--{key.replace('_', '-')}={value}" for key, value in kw.items()])
        return lr.resolve_output(arguments, "auth", self.private_output)


class SymlinkedCache(WithHome):
    """The cache may itself be a symlink: its real location is as protected as its own path."""

    def setUp(self):
        super().setUp()
        self.physical = self.tmp / "physical-cache"
        (self.physical / "sub").mkdir(parents=True)
        (self.home / lr.CACHE_NAME).symlink_to(self.physical, target_is_directory=True)

    def test_an_output_in_the_cache_is_refused_by_its_physical_and_by_its_link_path(self):
        for bad in (self.physical, self.physical / "sub", self.home / lr.CACHE_NAME / "sub", self.home / "x" / ".." / lr.CACHE_NAME / "sub"):
            with self.subTest(bad=str(bad)), self.assertRaisesRegex(ValueError, "harness cache"):
                self.resolve(output=str(bad))
        self.assertEqual(list((self.physical / "sub").iterdir()), [])        # and nothing was marked there

    def test_a_marked_directory_in_the_real_cache_is_never_managed_or_pruned(self):
        lr.mark_output(self.physical / "sub")
        for day in (1, 2, 3, 4, 5):
            make_run(self.physical / "sub", name(day))
        self.assertFalse(lr.is_managed(self.physical / "sub", self.home))
        self.assertEqual(self.plan(out=self.physical / "sub"), [])
        self.assertEqual(len(listing(self.physical / "sub")), 5)
        self.assertEqual(lr.prune(self.physical / "sub", 1, home=self.home), [])
        self.assertEqual(len(listing(self.physical / "sub")), 5)
        self.assertFalse((self.physical / "sub" / lr.LOG_NAME).exists(), "nothing is written into the cache either")


class TreeSizeAndMounts(Base):
    def tree(self):
        """run/{a.bin, sub/b.bin, m/ (a mount) /big.bin, nest/{local.bin, mm/ (a mount) /big.bin}}"""
        run = make_run(self.out, name(1))
        for rel, size in (("a.bin", 20000), ("sub/b.bin", 30000), ("m/big.bin", 100000), ("nest/local.bin", 61440),
                          ("nest/mm/big.bin", 100000)):
            (run / rel).parent.mkdir(parents=True, exist_ok=True)
            (run / rel).write_bytes(b"x" * size)
        return run

    @staticmethod
    def disk(*paths):
        return sum(os.lstat(p).st_blocks * 512 for p in paths)

    @staticmethod
    def table(*mounts):
        return "".join(f"{i} 0 8:1 / {m} rw - ext4 /dev/x rw\n" for i, m in enumerate(mounts, 1)).encode()

    def test_sizes_are_exact_and_skip_only_the_mounted_subtrees(self):
        run = self.tree()
        everything = [p for p in [run, *run.rglob("*")]]
        self.assertEqual(lr.tree_size(run), self.disk(*everything[1:]))                 # no mount: all entries below run
        mounted = (run / "m", run / "nest" / "mm")
        with mock.patch.object(Path, "read_bytes", return_value=self.table(*mounted)):
            counted = lr.tree_size(run)
        expected = self.disk(*(p for p in everything[1:] if not any(m in p.parents for m in mounted)))
        self.assertEqual(counted, expected)                                             # m and mm themselves count, not below
        self.assertGreaterEqual(counted, self.disk(run / "nest" / "local.bin"))         # the local file beside a nested mount counts

    def test_the_start_path_being_a_mount_is_not_scanned(self):
        run = self.tree()
        with mock.patch.object(Path, "read_bytes", return_value=self.table(run)), \
                mock.patch.object(lr.os, "scandir", side_effect=AssertionError("scanned a mount")):
            self.assertEqual(lr.tree_size(run), 0)

    def test_an_unreadable_or_empty_mount_table_counts_only_the_entries_directly_in_the_path(self):
        run = self.tree()
        direct = self.disk(*run.iterdir())
        for patch in (mock.patch.object(Path, "read_bytes", side_effect=PermissionError(13, "Permission denied")),
                      mock.patch.object(Path, "read_bytes", return_value=b"")):
            with patch:
                self.assertEqual(lr.tree_size(run), direct)


class MountTable(Base):
    def test_an_unreadable_mount_table_means_no_deletion(self):
        runs = [make_run(self.out, name(day)) for day in (1, 2, 3, 4)]
        actions = self.plan(keep=3)
        self.assertEqual([a.path for a in actions], [runs[0]])
        with mock.patch.object(Path, "read_bytes", side_effect=PermissionError(13, "Permission denied")):
            lr.apply(actions, now=NOW)
        self.assertTrue((runs[0] / "auth-lab.apk").exists())
        self.assertFalse(actions[0].deleted)
        self.assertIn("no deletion without the mount table", actions[0].skipped)

    def test_prune_reports_it_as_a_warning_line_not_as_a_failure(self):
        for day in (1, 2, 3, 4):
            make_run(self.out, name(day))
        with mock.patch.object(Path, "read_bytes", side_effect=PermissionError(13, "Permission denied")):
            lr.prune(self.out, 3, home=self.home)
        log = (self.out / lr.LOG_NAME).read_text()
        self.assertIn("kept", log)
        self.assertIn("mount table", log)
        self.assertTrue((self.out / name(1)).exists())

    def test_an_empty_mount_table_is_a_refusal_too(self):
        make_run(self.out, name(1))
        for day in (2, 3, 4):
            make_run(self.out, name(day))
        actions = self.plan(keep=3)
        with mock.patch.object(Path, "read_bytes", return_value=b""):
            lr.apply(actions, now=NOW)
        self.assertTrue((self.out / name(1)).exists())

    def test_staging_deletion_is_refused_the_same_way(self):
        run = make_run(self.out, name(9), staging=True)
        for day in (3, 4):
            make_run(self.out, name(day))
        actions = self.plan(keep=3)
        self.assertEqual([a.kind for a in actions], ["staging"])
        with mock.patch.object(Path, "read_bytes", side_effect=OSError(5, "I/O error")):
            lr.apply(actions, now=NOW)
        self.assertTrue((run / "staging" / "big.bin").exists())


class OddLockFiles(Base):
    """`.lab-run` is a plain file or nothing; anything else makes the run untouchable without ever blocking."""

    def run_prune_in_a_child(self, timeout=10):
        script = textwrap.dedent(f"""
            import sys
            sys.path.insert(0, {str(Path(lr.__file__).parent)!r})
            import lab_retention as lr
            lr.prune({str(self.out)!r}, 3, home={str(self.home)!r})
            print("returned")
        """)
        return subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=timeout)

    def test_a_fifo_named_like_the_lock_file_does_not_hang_prune(self):
        run = make_run(self.out, name(1), apk=False)
        os.mkfifo(run / lr.LOCK_NAME)
        for day in (2, 3, 4, 5):
            make_run(self.out, name(day))
        try:
            done = self.run_prune_in_a_child()
        except subprocess.TimeoutExpired:
            self.fail("prune blocked on a FIFO named .lab-run")
        self.assertIn("returned", done.stdout)
        self.assertTrue(run.exists(), "a run with an odd lock file is left alone")
        self.assertFalse((self.out / name(2)).exists(), "the rest of the policy still ran")

    def test_a_directory_a_socket_and_a_symlink_named_like_the_lock_file_leave_the_run_alone(self):
        outside = self.tmp / "outside"
        outside.write_text("x")
        made = {}
        for index, kind in enumerate(("directory", "socket", "symlink")):
            run = make_run(self.out, name(1, digit="abc"[index]), apk=False)
            lock = run / lr.LOCK_NAME
            if kind == "directory":
                lock.mkdir()
            elif kind == "socket":
                listener = socket.socket(socket.AF_UNIX)
                self.addCleanup(listener.close)
                listener.bind(str(lock))
            else:
                lock.symlink_to(outside)
            made[kind] = run
        self.prune(keep=3)
        for kind, run in made.items():
            self.assertTrue(run.exists(), kind)


class MarkerCreation(WithHome):
    def test_a_directory_filled_while_the_output_is_being_set_up_is_not_marked(self):
        target = self.tmp / "new-output"

        def filling_private_output(path):
            made = self.private_output(path)
            make_run(made, name(1))                      # somebody puts a matching run in just as the directory appears
            (made / "notes.txt").write_text("not a build's")
            return made
        parser = argparse.ArgumentParser()
        lr.add_arguments(parser, "auth")
        output, _ = lr.resolve_output(parser.parse_args([f"--output={target}"]), "auth", filling_private_output)
        self.assertFalse(lr.is_managed(output, self.home))
        self.assertEqual(self.plan(out=output), [])
        self.assertTrue((output / name(1)).exists())

    def test_the_marker_a_parallel_build_wrote_in_the_same_instant_is_fine(self):
        directory = self.tmp / "shared"
        directory.mkdir(mode=0o700)
        real_open, raced = os.open, []

        def racing_open(path, flags, mode=0o777, *, dir_fd=None):
            if path == lr.OUTPUT_MARKER and flags & os.O_EXCL and not raced:
                raced.append(1)
                os.close(real_open(path, flags, mode, dir_fd=dir_fd))     # the other build creates it first
            return real_open(path, flags, mode, dir_fd=dir_fd)
        with mock.patch.object(lr.os, "open", side_effect=racing_open):
            self.assertTrue(lr.mark_output(directory, require_empty=True))
        self.assertEqual(raced, [1])
        self.assertTrue(lr.is_managed(directory, self.home))

    def test_an_existing_valid_marker_is_ok_even_in_a_directory_that_is_no_longer_empty(self):
        directory = self.tmp / "shared"
        directory.mkdir(mode=0o700)
        self.assertTrue(lr.mark_output(directory, require_empty=True))
        make_run(directory, name(1))
        self.assertTrue(lr.mark_output(directory, require_empty=True))

    def test_a_marker_that_is_a_directory_or_a_symlink_is_not_a_marker(self):
        for kind in ("directory", "symlink"):
            directory = self.tmp / kind
            directory.mkdir(mode=0o700)
            if kind == "directory":
                (directory / lr.OUTPUT_MARKER).mkdir()
            else:
                (self.tmp / "target").write_text("")
                (directory / lr.OUTPUT_MARKER).symlink_to(self.tmp / "target")
            with self.subTest(kind=kind):
                self.assertFalse(lr.mark_output(directory))
                self.assertFalse(lr.is_managed(directory, self.home))

    def test_many_parallel_builds_resolve_the_same_new_output_without_an_error(self):
        target = str(self.tmp / "parallel-output")
        with concurrent.futures.ThreadPoolExecutor(16) as pool:
            results = list(pool.map(lambda _: self.resolve(output=target)[0], range(32)))
        self.assertEqual(len(set(results)), 1)
        self.assertTrue(lr.is_managed(results[0], self.home))

    def test_the_default_root_is_never_given_a_marker(self):
        output = self.resolve(output=str(self.home / (lr.ROOT_PREFIX + "auth")))[0]
        self.assertFalse((output / lr.OUTPUT_MARKER).exists())


class ClaimBoundary(Base):
    """The rename moves whatever has the name at that instant; only the planned inode may be deleted."""

    def swap_at_claim(self, src_name, make_replacement):
        original, fired = os.rename, []

        def hook(src, dst, **kwargs):
            if not fired and src == src_name:
                fired.append(1)
                make_replacement()
            return original(src, dst, **kwargs)
        return mock.patch.object(lr.os, "rename", side_effect=hook), original

    def test_a_pinned_look_alike_put_in_place_just_before_the_claim_survives(self):
        runs = [make_run(self.out, name(day)) for day in (1, 2, 3, 4)]
        actions = self.plan(keep=3)
        aside = self.tmp / "aside"
        patcher, original = self.swap_at_claim(runs[0].name, lambda: (original(runs[0], aside),
                                                                      make_run(self.out, runs[0].name, keep=True)))
        with patcher:
            lr.apply(actions, now=NOW)
        self.assertTrue((runs[0] / "KEEP").exists() and (runs[0] / "auth-lab.apk").exists(), "the look-alike is back, intact")
        self.assertTrue((aside / "auth-lab.apk").exists())
        self.assertFalse(actions[0].deleted)
        self.assertIn("not the planned directory", actions[0].skipped)
        self.assertEqual([p for p in os.listdir(self.out) if p.startswith(".pruning")], [])

    def test_an_unpinned_look_alike_is_not_deleted_either(self):
        runs = [make_run(self.out, name(day)) for day in (1, 2, 3, 4)]
        actions = self.plan(keep=3)
        patcher, original = self.swap_at_claim(runs[0].name, lambda: (original(runs[0], self.tmp / "aside"),
                                                                      make_run(self.out, runs[0].name)))
        with patcher:
            lr.apply(actions, now=NOW)
        self.assertTrue((runs[0] / "auth-lab.apk").exists())
        self.assertFalse(actions[0].deleted)

    def test_a_look_alike_staging_directory_survives_too(self):
        run = make_run(self.out, name(9), staging=True)
        for day in (3, 4):
            make_run(self.out, name(day))
        actions = self.plan(keep=3)
        self.assertEqual([a.kind for a in actions], ["staging"])

        def replace():
            original(run / "staging", self.tmp / "aside-staging")
            (run / "staging").mkdir()
            (run / "staging" / "precious").write_text("keep me")
        patcher, original = self.swap_at_claim("staging", replace)
        with patcher:
            lr.apply(actions, now=NOW)
        self.assertEqual((run / "staging" / "precious").read_text(), "keep me")
        self.assertFalse(actions[0].deleted)

    def test_unclaim_gives_the_name_back_when_it_is_free(self):
        parent = os.open(self.out, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, parent)
        (self.out / ".pruning-x-0123abcd").mkdir()
        self.assertEqual(lr._unclaim(parent, ".pruning-x-0123abcd", "x"), "x")
        self.assertTrue((self.out / "x").is_dir())

    def test_unclaim_never_replaces_what_took_the_name_meanwhile_empty_or_not(self):
        parent = os.open(self.out, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, parent)
        for case, fill in (("empty", False), ("full", True)):
            with self.subTest(case=case):
                claimed, taken = self.out / f".pruning-{case}-0123abcd", self.out / case
                claimed.mkdir()
                (claimed / "evidence").write_text("claimed")
                taken.mkdir()
                if fill:
                    (taken / "newer").write_text("newer")
                where = lr._unclaim(parent, claimed.name, case)
                self.assertTrue(where.startswith(f".kept-{case}-"), where)
                self.assertEqual((self.out / where / "evidence").read_text(), "claimed")
                self.assertTrue(taken.is_dir())
                self.assertEqual((taken / "newer").exists(), fill)
                self.assertIsNone(lr.RUN_NAME.fullmatch(where))
                self.assertIsNone(lr.LEFTOVER_RUN.fullmatch(where))

    def test_a_kept_directory_is_never_touched_by_a_later_prune(self):
        (self.out / f".kept-{name(1)}-0123abcd").mkdir()
        (self.out / f".kept-{name(1)}-0123abcd" / "auth-lab.apk").write_text("x")
        for day in (2, 3, 4, 5):
            make_run(self.out, name(day))
        self.prune(keep=3)
        self.assertTrue((self.out / f".kept-{name(1)}-0123abcd" / "auth-lab.apk").exists())


class Leftovers(Base):
    """A `.pruning-*` directory left by an interrupted prune is finished only if nobody pins or uses it."""

    def leftover(self, locked=False):
        left = self.out / f".pruning-{name(1)}-0123abcd"
        left.mkdir()
        (left / "auth-lab.apk").write_bytes(b"x")
        (left / lr.LOCK_NAME).write_text("")
        return left

    def test_a_leftover_whose_lock_is_held_by_another_pruner_is_left_alone_until_it_is_released(self):
        left = self.leftover()
        fd = os.open(left / lr.LOCK_NAME, os.O_RDONLY)
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)         # the first pruner is still at work on it
        actions = self.prune(keep=3)
        self.assertTrue(left.exists())
        self.assertIn("in use", actions[0].skipped)
        os.close(fd)                                              # it died or finished
        self.prune(keep=3)
        self.assertFalse(left.exists())

    def test_a_leftover_pinned_after_planning_survives(self):
        left = self.leftover()
        actions = self.plan()
        (left / "KEEP").write_text("")
        lr.apply(actions, now=NOW)
        self.assertTrue((left / "auth-lab.apk").exists())

    def test_a_leftover_replaced_after_planning_is_not_deleted(self):
        left = self.leftover()
        actions = self.plan()
        left.rename(self.tmp / "aside")
        left.mkdir()
        (left / "evidence").write_text("new")
        lr.apply(actions, now=NOW)
        self.assertEqual((left / "evidence").read_text(), "new")
        self.assertIn("replaced", actions[0].skipped)


class PrunersAreSerialised(Base):
    """Plans made apart must never be applied one after the other, and a build that is still pruning keeps its run locked:
    nobody else deletes it, however long its prune takes."""

    def pruning_build(self, day):
        """A build as the scripts leave it after complete() and close(): staging gone, lock still held (it is about to prune)."""
        build = lr.BuildRun(self.out / name(day))
        (build.path / "auth-lab.apk").write_bytes(b"apk")
        build.complete()
        build.close()
        self.addCleanup(build.release)
        return build

    def finished_build(self, day):
        """The same build after release(): an ordinary finished run."""
        build = self.pruning_build(day)
        build.release()
        return build

    def quiet_prune(self, current, keep=3):
        return lr.prune(self.out, keep, current=current.path, home=self.home)

    def test_a_second_prune_that_starts_while_the_first_applies_is_skipped_and_the_first_looks_again(self):
        a, b = self.pruning_build(1), self.pruning_build(2)               # both builds finished, both about to prune
        for day in (3, 4):
            make_run(self.out, name(day), style="new")
        results, applied, real_apply = [], [], lr.apply

        def apply_and_interleave(actions, **kw):
            applied.append(len(actions))
            if len(applied) == 1:
                results.append(lr.prune(self.out, 3, current=b.path, home=self.home))
            return real_apply(actions, **kw)
        with mock.patch.object(lr, "apply", apply_and_interleave):
            self.quiet_prune(a)
        self.assertEqual(results, [[]])                                   # B's prune found the directory locked: nothing done
        self.assertEqual(len(applied), 2, "the holder planned again because B left a note")
        # both outputs are there; B is locked, so it takes no place and one run more than 3 exists for now
        self.assertEqual(listing(self.out), [name(1), name(2), name(3), name(4)])

    def test_a_build_that_prunes_after_the_others_released_brings_the_directory_down_to_n(self):
        a, b = self.pruning_build(1), self.pruning_build(2)
        for day in (3, 4):
            make_run(self.out, name(day), style="new")
        self.quiet_prune(a)                                                # A prunes: B is locked
        self.assertEqual(listing(self.out), [name(1), name(2), name(3), name(4)])
        a.release()
        self.quiet_prune(b)                                                # B prunes: A is an ordinary old run now
        self.assertEqual(listing(self.out), [name(2), name(3), name(4)])   # exactly 3 finished runs, B's among them
        b.release()
        self.quiet_prune(b)
        self.assertEqual(listing(self.out), [name(2), name(3), name(4)])

    def test_overlapping_builds_can_leave_more_than_n_until_the_next_prune(self):
        """Accepted and documented: nothing prunes after the last lock is released, so N is restored by the next build or
        by clean.py, not by the builds that overlapped."""
        a, b = self.pruning_build(1), self.pruning_build(2)
        for day in (3, 4):
            make_run(self.out, name(day), style="new")
        seen, real_apply = [], lr.apply

        def b_prunes_during_a_first_pass(actions, **kw):
            seen.append(1)
            if len(seen) == 1:
                lr.prune(self.out, 3, current=b.path, home=self.home)      # busy: leaves a note, locked B is skipped
            return real_apply(actions, **kw)
        with mock.patch.object(lr, "apply", b_prunes_during_a_first_pass):
            self.quiet_prune(a)
        a.release()
        b.release()
        self.assertEqual(listing(self.out), [name(1), name(2), name(3), name(4)])   # four, not three
        lr.prune(self.out, 3, home=self.home)                              # the next build, or clean.py
        self.assertEqual(listing(self.out), [name(2), name(3), name(4)])

    def test_a_run_that_is_still_pruning_is_not_deleted_by_a_prune_that_runs_after_the_first_released_the_directory_lock(self):
        """The slow-prune case: A has finished its pass (directory lock released) but has not released its run yet; a build
        that completed later prunes with keep=1. A's APK must still be there when A returns."""
        a = self.pruning_build(1)
        for day in (2, 3):
            make_run(self.out, name(day), style="new")
        late = self.finished_build(9)
        outcome = []
        real_write_log = lr._write_log

        def concurrent_prune_then_log(*args, **kw):
            if not outcome:
                outcome.append("running")
                outcome[0] = lr.prune(self.out, 1, current=late.path, home=self.home)   # A is still locked here
            return real_write_log(*args, **kw)
        with mock.patch.object(lr, "_write_log", concurrent_prune_then_log):
            self.quiet_prune(a)
        self.assertTrue((a.path / "auth-lab.apk").exists())
        self.assertTrue((late.path / "auth-lab.apk").exists())
        self.assertFalse((self.out / name(2)).exists())                    # the other prune did its job on unlocked runs
        a.release()
        self.assertEqual(lr._probe(os.open(a.path, os.O_RDONLY | os.O_DIRECTORY), 0.0, time.time())[0], "finished")

    def test_a_build_killed_after_complete_leaves_an_ordinary_finished_run(self):
        dead = lr.BuildRun(self.out / name(1))
        (dead.path / "auth-lab.apk").write_bytes(b"apk")
        dead.complete()
        dead._release()                                                    # the process died: the kernel dropped its lock
        for day in (5, 6, 7):
            make_run(self.out, name(day), style="new")
        lr.run_retention(self.out, 3, home=self.home)
        self.assertEqual(listing(self.out), [name(5), name(6), name(7)])

    def test_completions_that_arrive_while_a_prune_runs_are_covered_without_another_build(self):
        holder = self.pruning_build(10)
        for day in (1, 2):
            make_run(self.out, name(day), style="new")
        arrivals, applied, real_apply = [], [], lr.apply

        def eight_builds_complete(actions, **kw):
            applied.append(len(actions))
            if len(applied) == 1:
                for day in range(11, 19):
                    build = self.pruning_build(day)
                    arrivals.append(lr.prune(self.out, 3, current=build.path, home=self.home))   # lock taken: a note
                    build.release()
            return real_apply(actions, **kw)
        with mock.patch.object(lr, "apply", eight_builds_complete):
            self.quiet_prune(holder)
        self.assertEqual(arrivals, [[]] * 8)                              # every later prune found the lock taken
        self.assertEqual(applied[0], 0, "the first plan could not know about them")
        self.assertEqual(listing(self.out), [name(10), name(17), name(18)])   # one more pass: the places are filled correctly

    def test_arrivals_in_each_of_the_first_seven_passes_are_all_covered(self):
        holder = self.pruning_build(30)
        passes, real_apply = [], lr.apply

        def a_build_completes_in_each_of_seven_passes(actions, **kw):
            passes.append(1)
            if len(passes) <= 7:
                build = self.pruning_build(10 + len(passes))
                lr.prune(self.out, 3, current=build.path, home=self.home)
                build.release()
            return real_apply(actions, **kw)
        with mock.patch.object(lr, "apply", a_build_completes_in_each_of_seven_passes):
            self.quiet_prune(holder)
        self.assertEqual(len(passes), 8)                                  # the pass after the last arrival is the last
        self.assertEqual(listing(self.out), [name(16), name(17), name(30)])   # holder plus the two newest: nothing left over
        self.assertFalse((self.out / lr.PRUNE_PENDING).exists())

    def test_a_stream_of_contending_prunes_cannot_hold_the_caller_for_ever(self):
        """Every pass is contended by another prune (a note each time). The caller must return after PRUNE_PASSES passes; the
        note stays, and the next prune services it."""
        holder = self.pruning_build(30)
        for day in (1, 2, 3, 4, 5):
            make_run(self.out, name(day), style="new")
        passes, real_apply = [], lr.apply

        def always_contended(actions, **kw):
            passes.append(1)
            if len(passes) > lr.PRUNE_PASSES + 5:
                raise RuntimeError("never stops")                         # a regression must fail, not hang the suite
            lr.prune(self.out, 3, home=self.home)                         # another build's prune: lock taken, leaves a note
            return real_apply(actions, **kw)
        with mock.patch.object(lr, "apply", always_contended):
            self.quiet_prune(holder)
        self.assertEqual(len(passes), lr.PRUNE_PASSES)
        self.assertTrue((self.out / lr.PRUNE_PENDING).exists(), "the outstanding note is left for the next prune")
        holder.release()
        lr.prune(self.out, 3, home=self.home)                             # the next build (or clean.py)
        self.assertFalse((self.out / lr.PRUNE_PENDING).exists())
        self.assertEqual(len([n for n in listing(self.out) if n != name(30)]), 2)   # N restored: the holder's run and two more

    def test_a_note_that_cannot_be_removed_costs_one_pass_not_a_loop(self):
        make_run(self.out, name(1))
        (self.out / lr.PRUNE_PENDING).mkdir()                              # a directory with the note's name
        passes, real_apply = [], lr.apply

        def counting(actions, **kw):
            passes.append(1)
            if len(passes) > 5:
                raise RuntimeError("looping")                              # a regression must fail, not hang the suite
            return real_apply(actions, **kw)
        with mock.patch.object(lr, "apply", counting):
            lr.run_retention(self.out, 3, home=self.home)
        self.assertEqual(len(passes), 1)

    def test_many_pruners_at_once_leave_both_locked_builds_and_exactly_the_places_left(self):
        a, b = self.pruning_build(1), self.pruning_build(2)
        for day in range(3, 11):
            make_run(self.out, name(day), style="new")
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda index: self.quiet_prune((a, b)[index % 2]), range(12)))
        survivors = listing(self.out)
        self.assertIn(name(1), survivors)
        self.assertIn(name(2), survivors)
        self.assertEqual(len([n for n in survivors if n not in (name(1), name(2))]), 2)   # keep 3 minus the current run

    def test_a_dry_run_takes_no_lock_and_writes_no_lock_file(self):
        make_run(self.out, name(1))
        actions, busy = lr.run_retention(self.out, 3, apply_changes=False, home=self.home)
        self.assertFalse(busy)
        self.assertFalse((self.out / lr.PRUNE_LOCK).exists())
        self.assertFalse((self.out / lr.LOG_NAME).exists())

    def test_an_unmanaged_directory_gets_no_lock_file_and_no_log(self):
        plain = self.tmp / "Documents"
        plain.mkdir()
        lr.run_retention(plain, 3, home=self.home)
        lr.prune(plain, 3, home=self.home)
        self.assertEqual(list(plain.iterdir()), [])

    def test_a_prune_lock_that_is_not_a_plain_file_means_another_prune_is_running(self):
        make_run(self.out, name(1))
        os.mkfifo(self.out / lr.PRUNE_LOCK)
        actions, busy = lr.run_retention(self.out, 3, home=self.home)
        self.assertTrue(busy)
        self.assertEqual(actions, [])

    def test_the_lock_is_released_after_each_prune(self):
        for day in (1, 2, 3, 4):
            make_run(self.out, name(day))
        lr.prune(self.out, 3, home=self.home)
        actions, busy = lr.run_retention(self.out, 3, home=self.home)
        self.assertFalse(busy)


class PruneWritesNoOutput(Base):
    """Retention writes nothing to stderr or stdout: its report is `.lab-prune.log`, so no reader can hold up a build."""

    def test_prune_prints_nothing_and_logs_what_it_did(self):
        for day in (1, 2, 3, 4, 5):
            make_run(self.out, name(day), style="new")
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            actions = lr.prune(self.out, 3, current=self.out / name(5), home=self.home)
        self.assertEqual((out.getvalue(), err.getvalue()), ("", ""))
        self.assertEqual(sum(a.deleted for a in actions), 2)
        log = (self.out / lr.LOG_NAME).read_text()
        self.assertIn("prune keep=3 current=" + name(5), log)
        self.assertEqual(log.count("removed run-"), 2)

    def test_the_log_is_truncated_each_time_and_a_skipped_prune_leaves_it_alone(self):
        for day in (1, 2, 3, 4):
            make_run(self.out, name(day))
        lr.prune(self.out, 3, home=self.home)
        first = (self.out / lr.LOG_NAME).read_text()
        self.assertIn("removed", first)
        lr.prune(self.out, 3, home=self.home)
        second = (self.out / lr.LOG_NAME).read_text()
        self.assertIn("nothing to remove", second)
        self.assertNotIn("removed run-", second)
        fd = os.open(self.out / lr.PRUNE_LOCK, os.O_RDWR | os.O_CREAT)
        self.addCleanup(os.close, fd)
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)                      # a prune is running
        lr.prune(self.out, 3, home=self.home)
        self.assertEqual((self.out / lr.LOG_NAME).read_text(), second)       # the holder reports, this one writes nothing

    def test_a_log_that_is_a_symlink_is_not_followed(self):
        target = self.tmp / "precious"
        target.write_text("keep me")
        (self.out / lr.LOG_NAME).symlink_to(target)
        for day in (1, 2, 3, 4):
            make_run(self.out, name(day))
        lr.prune(self.out, 3, home=self.home)
        self.assertEqual(target.read_text(), "keep me")
        self.assertFalse((self.out / name(1)).exists(), "and the pruning itself still happened")

    def test_a_log_that_is_a_directory_costs_nothing(self):
        (self.out / lr.LOG_NAME).mkdir()
        for day in (1, 2, 3, 4):
            make_run(self.out, name(day))
        lr.prune(self.out, 3, home=self.home)                               # must return
        self.assertFalse((self.out / name(1)).exists())

    def test_a_pending_note_that_is_a_symlink_is_removed_but_not_its_target(self):
        target = self.tmp / "precious"
        target.write_text("keep me")
        (self.out / lr.PRUNE_PENDING).symlink_to(target)
        make_run(self.out, name(1))
        lr.run_retention(self.out, 3, home=self.home)
        self.assertEqual(target.read_text(), "keep me")
        self.assertFalse(os.path.lexists(self.out / lr.PRUNE_PENDING))


class FifosNeverHoldUpPrune(Base):
    """A FIFO (no reader) under any name retention opens must not hang it. Run in a child with a timeout, so a regression is a
    failure and not a stuck test run."""

    def prune_in_a_child(self, timeout=10):
        script = textwrap.dedent(f"""
            import sys
            sys.path.insert(0, {str(Path(lr.__file__).parent)!r})
            import lab_retention as lr
            lr.prune({str(self.out)!r}, 3, home={str(self.home)!r})
            print("returned")
        """)
        return subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=timeout)

    def check(self, fifo_name):
        for day in (1, 2, 3, 4, 5):
            make_run(self.out, name(day))
        os.mkfifo(self.out / fifo_name)
        try:
            done = self.prune_in_a_child()
        except subprocess.TimeoutExpired:
            self.fail(f"prune blocked on a FIFO named {fifo_name}")
        self.assertIn("returned", done.stdout)
        self.assertEqual(done.stderr, "")
        self.assertFalse((self.out / name(1)).exists(), "the rest of the policy still ran")

    def test_a_pending_note_that_is_a_fifo(self):
        self.check(lr.PRUNE_PENDING)

    def test_a_log_file_that_is_a_fifo(self):
        self.check(lr.LOG_NAME)

    def test_a_prune_lock_that_is_a_fifo(self):
        for day in (1, 2, 3, 4, 5):
            make_run(self.out, name(day))
        os.mkfifo(self.out / lr.PRUNE_LOCK)
        try:
            done = self.prune_in_a_child()
        except subprocess.TimeoutExpired:
            self.fail("prune blocked on a FIFO named .lab-prune")
        self.assertIn("returned", done.stdout)
        self.assertTrue((self.out / name(1)).exists(), "another prune is assumed to be running: nothing deleted")


class BuildRunMounts(Base):
    """The build's own cleanup honours the same mount boundary as retention."""

    def refuse(self, build, call, **kw):
        with mock.patch.object(lr, "_mount_inside", **kw):
            call()
        return " ".join(build.warnings)

    def test_close_leaves_staging_alone_at_or_below_a_mount_point(self):
        build = lr.BuildRun(self.out / name(1))
        (build.staging / "data").write_text("x")
        text = self.refuse(build, build.close, return_value=True)
        self.assertTrue((build.staging / "data").exists())
        self.assertIn("mount point", text)
        self.assertIsNone(build._lock)

    def test_close_leaves_staging_alone_without_a_readable_mount_table(self):
        build = lr.BuildRun(self.out / name(1))
        (build.staging / "data").write_text("x")
        text = self.refuse(build, build.close, side_effect=lr.MountTableError("cannot read /proc/self/mountinfo"))
        self.assertTrue((build.staging / "data").exists())
        self.assertIn("mount table", text)

    def test_discard_leaves_everything_at_or_below_a_mount_point_or_without_the_table(self):
        for kind in ("mount", "table"):
            build = lr.BuildRun(self.out / name(1 if kind == "mount" else 2, kind="verify"))
            (build.staging / "data").write_text("x")
            with self.subTest(kind=kind):
                kw = dict(return_value=True) if kind == "mount" else dict(side_effect=lr.MountTableError("unreadable"))
                self.refuse(build, build.discard, **kw)
                self.assertTrue((build.staging / "data").exists())
                self.assertTrue(build.path.is_dir())

    def test_a_same_device_bind_mount_inside_staging_is_not_emptied(self):
        source = self.tmp / "bind-source"
        source.mkdir()
        (source / "precious").write_text("keep me")
        build = lr.BuildRun(self.out / name(1))
        target = build.staging / "mounted"
        target.mkdir()                                  # a bind mount of `source` here would show its files; list it in the table
        table = (f"36 35 8:1 / {build._real / 'staging' / 'mounted'} rw - ext4 /dev/sda1 rw\n"
                 f"35 1 8:1 / / rw - ext4 /dev/sda1 rw\n").encode()
        with mock.patch.object(Path, "read_bytes", return_value=table):
            build.close()
        self.assertTrue(target.is_dir())
        self.assertEqual((source / "precious").read_text(), "keep me")

    def test_without_a_mount_the_same_cleanup_removes_everything(self):
        build = lr.BuildRun(self.out / name(1))
        (build.staging / "data").write_text("x")
        build.close()
        self.assertFalse(build.staging.exists())


class DiscardIdentity(Base):
    """discard() removes the run's directory entry only if it still is the directory the build made."""

    def replace(self, with_files):
        build = lr.BuildRun(self.out / name(1, kind="verify"))
        (build.staging / "scratch").write_text("mine")
        moved = self.tmp / "moved-own-run"
        build.path.rename(moved)
        build.path.mkdir()                              # somebody else's directory under the old name
        if with_files:
            (build.path / "theirs").write_text("keep me")
        build.discard()
        return build, moved, " ".join(build.warnings)

    def test_an_empty_replacement_directory_survives(self):
        build, moved, text = self.replace(False)
        self.assertTrue(build.path.is_dir())
        self.assertIn("no longer the directory this build made", text)
        self.assertEqual(list(moved.iterdir()), [])     # its own, moved directory was emptied

    def test_a_non_empty_replacement_directory_survives_intact(self):
        build, moved, text = self.replace(True)
        self.assertEqual((build.path / "theirs").read_text(), "keep me")

    def test_a_replacement_symlink_survives(self):
        build = lr.BuildRun(self.out / name(1, kind="verify"))
        build.path.rename(self.tmp / "moved-own-run")
        outside = self.tmp / "outside"
        outside.mkdir()
        build.path.symlink_to(outside, target_is_directory=True)
        build.discard()
        self.assertTrue(build.path.is_symlink())
        self.assertTrue(outside.is_dir())

    def test_the_normal_discard_removes_the_directory(self):
        build = lr.BuildRun(self.out / name(1, kind="verify"))
        (build.staging / "scratch").write_text("mine")
        build.discard()
        self.assertFalse(build.path.exists())


class LeftoverNames(Base):
    def test_a_leftover_with_an_impossible_date_is_kept_with_a_warning_and_a_valid_one_is_finished(self):
        bad = self.out / ".pruning-run-99999999T999999Z-aaaaaaaaaaaa-0123abcd"
        bad.mkdir()
        (bad / "notes").write_text("somebody's")
        good = self.out / f".pruning-{name(1)}-0123abcd"
        good.mkdir()
        (good / "auth-lab.apk").write_bytes(b"x")
        self.prune(keep=3)
        self.assertEqual((bad / "notes").read_text(), "somebody's")
        self.assertFalse(good.exists())
        self.assertTrue(any("is not a date" in w for w in self.warnings), self.warnings)

    def test_names_that_are_not_ours_are_never_touched(self):
        for odd in (".pruning-run-x-0123abcd", ".pruning-", ".pruning-run-20261001T000000Z-aaaaaaaaaaaa-0123abc",
                    ".pruning-run-20261001T000000Z-AAAAAAAAAAAA-0123abcd", ".pruning-staging-xyz", ".pruning-verify-20261301T000000Z-aaaaaaaaaaaa-0123abcd"):
            (self.out / odd).mkdir()
            (self.out / odd / "notes").write_text("x")
        self.prune(keep=3)
        for odd in (".pruning-run-x-0123abcd", ".pruning-", ".pruning-run-20261001T000000Z-aaaaaaaaaaaa-0123abc",
                    ".pruning-run-20261001T000000Z-AAAAAAAAAAAA-0123abcd", ".pruning-staging-xyz", ".pruning-verify-20261301T000000Z-aaaaaaaaaaaa-0123abcd"):
            self.assertTrue((self.out / odd / "notes").exists(), odd)


def mount_table(*mounts):
    """A mountinfo text: the root, and a mount (same device, so a bind mount) at each given path."""
    lines = ["35 1 8:1 / / rw - ext4 /dev/sda1 rw"]
    lines += [f"{36 + index} 35 8:1 /elsewhere {mount} rw - ext4 /dev/sda1 rw" for index, mount in enumerate(mounts)]
    return ("\n".join(lines) + "\n").encode()


class CleanupChecksTheObjectItEmpties(Base):
    """The mount check is made on the path the retained directory has at cleanup time, not on the path it had when the build
    began: a run (or its parent) renamed in between must not make the check look at the wrong place."""

    def refused(self, build, call, table):
        with mock.patch.object(Path, "read_bytes", return_value=table):
            call()
        return " ".join(build.warnings)

    def test_close_after_the_run_was_renamed_refuses_a_mount_at_its_new_place(self):
        build = lr.BuildRun(self.out / name(1))
        (build.staging / "mounted").mkdir()
        moved = self.tmp / "moved-run"
        build.path.rename(moved)
        text = self.refused(build, build.close, mount_table(moved / "staging" / "mounted"))
        self.assertTrue((moved / "staging" / "mounted").is_dir())
        self.assertIn("mount point", text)

    def test_close_after_an_ancestor_was_renamed_refuses_a_mount_at_its_new_place(self):
        build = lr.BuildRun(self.out / name(1))
        (build.staging / "mounted").mkdir()
        moved = self.tmp / "out-moved"
        self.out.rename(moved)
        text = self.refused(build, build.close, mount_table(moved / name(1) / "staging" / "mounted"))
        self.assertTrue((moved / name(1) / "staging" / "mounted").is_dir())
        self.assertIn("mount point", text)

    def test_discard_after_a_rename_refuses_a_mount_at_the_new_place(self):
        for what in ("run", "ancestor"):
            with self.subTest(what=what):
                base = self.tmp / what
                base.mkdir()
                lr.mark_output(base)
                build = lr.BuildRun(base / name(1, kind="verify"))
                (build.staging / "mounted").mkdir()
                if what == "run":
                    moved = self.tmp / "moved-verify"
                    build.path.rename(moved)
                    new_run = moved
                else:
                    moved = self.tmp / "moved-base"
                    base.rename(moved)
                    new_run = moved / name(1, kind="verify")
                self.refused(build, build.discard, mount_table(new_run / "staging" / "mounted"))
                self.assertTrue((new_run / "staging" / "mounted").is_dir())

    def test_a_mount_at_the_old_place_or_above_the_run_does_not_block_the_cleanup(self):
        build = lr.BuildRun(self.out / name(1))
        (build.staging / "data").write_text("x")
        # the output directory, its parent and the old location of a different directory are mounts: not the staging tree
        table = mount_table(self.out, self.tmp, self.tmp / "elsewhere" / name(1) / "staging")
        self.refused(build, build.close, table)
        self.assertFalse(build.staging.exists())

    def test_a_directory_that_has_no_path_any_more_is_not_emptied(self):
        build = lr.BuildRun(self.out / name(1))
        (build.staging / "data").write_text("x")
        with mock.patch.object(lr.os, "readlink", return_value=f"{self.out}/{name(1)} (deleted)"):
            build.close()
        self.assertTrue((build.staging / "data").exists())
        self.assertIn("cannot tell where the directory is", " ".join(build.warnings))   # no such path: not this directory

    def test_a_path_that_cannot_be_read_back_is_not_emptied(self):
        build = lr.BuildRun(self.out / name(1))
        (build.staging / "data").write_text("x")
        with mock.patch.object(lr.os, "readlink", side_effect=FileNotFoundError(2, "No such file or directory")):
            build.close()
        self.assertTrue((build.staging / "data").exists())
        self.assertIn("cannot tell where the directory is", " ".join(build.warnings))

    def test_the_real_proc_answer_follows_a_rename(self):
        build = lr.BuildRun(self.out / name(1))
        moved = self.tmp / "moved-run"
        build.path.rename(moved)
        self.assertEqual(lr._fd_path(build._dir), moved)
        build.close()


class RunLockLifetime(Base):
    def test_close_after_complete_keeps_the_lock_until_release(self):
        build = lr.BuildRun(self.out / name(1))
        (build.path / "auth-lab.apk").write_bytes(b"apk")
        build.complete()
        build.close()
        self.assertFalse(build.staging.exists())
        self.assertIsNotNone(build._lock)
        fd = os.open(build.path, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        self.assertEqual(lr._probe(fd, 0.0, time.time())[0], "live")             # nobody else's prune may take it
        build.release()
        self.assertIsNone(build._lock)
        self.assertIsNone(build._dir)
        self.assertEqual(lr._probe(fd, 0.0, time.time())[0], "finished")
        build.release()                                                 # twice: harmless

    def test_close_after_a_failure_releases_everything(self):
        build = lr.BuildRun(self.out / name(1))
        build.close()
        self.assertIsNone(build._lock)
        self.assertIsNone(build._dir)

    def test_an_interrupt_during_close_releases_the_lock_of_a_completed_run(self):
        """Ctrl-C caught by a caller that keeps running: nobody else would release the lock, so close() does."""
        build = lr.BuildRun(self.out / name(1))
        (build.path / "auth-lab.apk").write_bytes(b"apk")
        build.complete()
        with mock.patch.object(lr, "_remove_staging", side_effect=KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                build.close()
        self.assertIsNone(build._lock)
        self.assertIsNone(build._dir)
        fd = os.open(build.path, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        self.assertEqual(lr._probe(fd, 0.0, time.time())[0], "finished")

    def test_an_interrupt_during_close_of_a_failed_build_releases_too(self):
        build = lr.BuildRun(self.out / name(1))
        with mock.patch.object(lr, "_remove_staging", side_effect=KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                build.close()
        self.assertIsNone(build._lock)

    def test_the_lock_is_held_however_old_the_run_gets(self):
        build = lr.BuildRun(self.out / name(1))
        (build.path / "auth-lab.apk").write_bytes(b"apk")
        build.complete()
        build.close()
        for day in (5, 6, 7, 8):
            make_run(self.out, name(day), style="new")
        actions, busy = lr.run_retention(self.out, 1, now=time.time() + 30 * 24 * 3600, home=self.home)
        self.assertTrue((build.path / "auth-lab.apk").exists())
        build.release()


class RealNamesThatLookLikeDeletedDirectories(Base):
    def test_a_directory_whose_name_ends_in_deleted_is_cleaned_normally(self):
        build = lr.BuildRun(self.out / "verify-real (deleted)")
        (build.staging / "data").write_text("x")
        build.close()
        self.assertFalse(build.staging.exists())
        self.assertEqual(build.warnings, [])

    def test_a_directory_that_was_really_deleted_is_refused(self):
        build = lr.BuildRun(self.out / name(1))
        shutil.rmtree(build.path)
        with self.assertRaises(lr.MountTableError):
            lr._fd_path(build._dir)
        build.close()                                                   # nothing to remove, no error

    def test_a_deleted_directory_whose_name_is_taken_again_is_not_taken_for_the_new_one(self):
        build = lr.BuildRun(self.out / name(1))
        moved = self.tmp / "moved"
        build.path.rename(moved)
        shutil.rmtree(moved)
        build.path.mkdir()                                              # a different directory under the old name
        with self.assertRaises(lr.MountTableError):
            lr._fd_path(build._dir)

    def test_a_deleted_directory_next_to_a_real_one_named_like_its_deleted_form_is_refused(self):
        """readlink shows `X (deleted)` for an unlinked X. If a real directory of that name exists, only the identity compare
        tells them apart."""
        build = lr.BuildRun(self.out / name(1))
        decoy = self.out / (name(1) + " (deleted)")
        decoy.mkdir()
        shutil.rmtree(build.path)
        self.assertTrue(decoy.is_dir())
        with self.assertRaises(lr.MountTableError):
            lr._fd_path(build._dir)
        build.close()


def git(directory, *words):
    """Run git in `directory` with a fixed identity, no signing, no hooks: a throwaway repository in a temp directory."""
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                           "-c", "core.hooksPath=/dev/null", "-C", str(directory), *words], capture_output=True, text=True,
                          timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


class StreamRecord(WithHome):
    """`--stream NAME` writes `.stream.json` (worktree and branch), the record lab/clean.py uses to find finished streams."""

    def repository(self, branch="feature/x"):
        repo = self.tmp / "worktree"
        (repo / "sub").mkdir(parents=True)
        git(repo, "init", "-q", "-b", branch)
        git(repo, "commit", "-q", "--allow-empty", "-m", "first")
        previous = os.getcwd()
        os.chdir(repo / "sub")
        self.addCleanup(os.chdir, previous)
        return repo

    def record(self, output):
        return json.loads((output / lr.STREAM_RECORD).read_text())

    def test_a_stream_records_the_worktree_top_level_and_the_branch_of_the_current_directory(self):
        repo = self.repository()
        output, _ = self.resolve(stream="s1")
        record = self.record(output)
        self.assertEqual(record["worktree"], str(repo.resolve()))
        self.assertEqual(record["branch"], "feature/x")
        self.assertEqual(record["stream"], "s1")
        self.assertRegex(record["recorded_utc"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(oct((output / lr.STREAM_RECORD).stat().st_mode & 0o777), "0o600")
        self.assertEqual([p.name for p in output.iterdir()], [lr.STREAM_RECORD], "no temporary file is left")

    def test_the_record_is_rewritten_by_the_next_build(self):
        repo = self.repository()
        output, _ = self.resolve(stream="s1")
        git(repo, "checkout", "-q", "-b", "other/branch")
        again, _ = self.resolve(stream="s1")
        self.assertEqual(again, output)
        self.assertEqual(self.record(output)["branch"], "other/branch")

    def test_a_detached_head_is_recorded_as_HEAD(self):
        repo = self.repository()
        git(repo, "checkout", "-q", "--detach")
        output, _ = self.resolve(stream="s1")
        self.assertEqual(self.record(output)["branch"], "HEAD")

    def test_the_file_is_written_even_when_git_cannot_run_or_the_directory_is_no_repository(self):
        with mock.patch.object(lr.subprocess, "run", side_effect=FileNotFoundError("git")):
            output, _ = self.resolve(stream="s1")
        self.assertEqual(self.record(output)["worktree"], "")
        self.assertEqual(self.record(output)["branch"], "")
        elsewhere = self.tmp / "not-a-repository"
        elsewhere.mkdir()
        previous = os.getcwd()
        os.chdir(elsewhere)
        self.addCleanup(os.chdir, previous)
        with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": str(self.tmp)}):
            other, _ = self.resolve(stream="s2")
        self.assertEqual(self.record(other)["worktree"], "")

    def test_no_record_for_the_default_output_or_an_explicit_output(self):
        default, _ = self.resolve()
        explicit, _ = self.resolve(output=str(self.tmp / "o"))
        self.assertFalse((default / lr.STREAM_RECORD).exists())
        self.assertFalse((explicit / lr.STREAM_RECORD).exists())

    def test_a_record_that_is_a_symlink_is_replaced_not_followed(self):
        output, _ = self.resolve(stream="s1")
        precious = self.tmp / "precious.txt"
        precious.write_text("keep")
        (output / lr.STREAM_RECORD).unlink()
        (output / lr.STREAM_RECORD).symlink_to(precious)
        self.resolve(stream="s1")
        self.assertEqual(precious.read_text(), "keep")
        self.assertFalse((output / lr.STREAM_RECORD).is_symlink())

    def test_read_stream_record_accepts_only_a_json_object_in_a_plain_file(self):
        output, _ = self.resolve(stream="s1")
        self.assertEqual(lr.read_stream_record(output)["stream"], "s1")
        for text in ("not json", "[1]", ""):
            (output / lr.STREAM_RECORD).write_text(text)
            self.assertIsNone(lr.read_stream_record(output), text)
        (output / lr.STREAM_RECORD).unlink()
        self.assertIsNone(lr.read_stream_record(output))


class RemoveStream(Base):
    """`remove_stream` deletes a finished stream except results/, keystores, pinned runs and locked runs."""

    def setUp(self):
        super().setUp()
        self.root = self.home / (lr.ROOT_PREFIX + "auth")
        self.stream = self.root / "streams" / "gone"
        self.stream.mkdir(parents=True)
        (self.stream / lr.STREAM_RECORD).write_text("{}")
        self.runs = [make_run(self.stream, name(day), style="new") for day in (1, 2)]
        (self.stream / "scratch").mkdir()
        (self.stream / "scratch" / "big.bin").write_bytes(b"x" * 5000)

    def sweep(self, apply_changes):
        return lr.remove_stream(self.stream, apply_changes=apply_changes, now=NOW, home=self.home)

    def test_a_dry_run_counts_and_deletes_nothing(self):
        before = sorted(str(p) for p in self.stream.rglob("*"))
        result = self.sweep(False)
        self.assertEqual(sorted(str(p) for p in self.stream.rglob("*")), before)
        self.assertTrue(result.removed)
        self.assertEqual(result.kept, [])
        self.assertGreater(result.size, 5000)

    def test_everything_goes_when_nothing_is_protected(self):
        result = self.sweep(True)
        self.assertTrue(result.removed)
        self.assertFalse(self.stream.exists())
        self.assertTrue((self.root / "streams").is_dir() and self.root.is_dir())

    def test_results_and_keystores_survive_at_any_depth_and_the_rest_goes(self):
        (self.stream / "results").mkdir()
        (self.stream / "results" / "suite.jsonl").write_text("{}\n")
        (self.stream / lr.KEYSTORE).write_bytes(b"key")
        (self.stream / "scratch" / "results").mkdir()
        (self.stream / "scratch" / "results" / "deep.jsonl").write_text("deep")
        (self.runs[0] / "results").mkdir()
        (self.runs[0] / "results" / "run.jsonl").write_text("run")
        (self.runs[1] / (lr.KEYSTORE + ".bak")).write_bytes(b"old key")
        for apply_changes in (False, True):
            with self.subTest(apply=apply_changes):
                result = self.sweep(apply_changes)
                self.assertFalse(result.removed)
                self.assertEqual(sorted(path for path, _ in result.kept),
                                 sorted(["results", lr.KEYSTORE, "scratch/results", self.runs[0].name, self.runs[1].name]))
        self.assertEqual((self.stream / "results" / "suite.jsonl").read_text(), "{}\n")
        self.assertEqual((self.stream / lr.KEYSTORE).read_bytes(), b"key")
        self.assertEqual((self.stream / "scratch" / "results" / "deep.jsonl").read_text(), "deep")
        self.assertEqual((self.runs[0] / "results" / "run.jsonl").read_text(), "run")
        self.assertEqual((self.runs[1] / (lr.KEYSTORE + ".bak")).read_bytes(), b"old key")
        for run in self.runs:       # a run holding a protected name stays whole, never a hollow shell the next prune would delete
            for part in ("auth-lab.apk", lr.LOCK_NAME, lr.COMPLETE_NAME):
                self.assertTrue((run / part).exists(), f"{run.name}/{part}")
        self.assertFalse((self.stream / "scratch" / "big.bin").exists())
        self.assertTrue((self.stream / lr.STREAM_RECORD).exists(), "the record stays while the directory does")

    def test_the_next_ordinary_prune_cannot_delete_results_after_a_stream_sweep(self):
        """The hole: the sweep spared results/ but removed .lab-run, COMPLETE and the APK; the next prune then judged the
        hollow run abandoned and deleted it with its results/."""
        (self.runs[0] / "results").mkdir()
        (self.runs[0] / "results" / "run.jsonl").write_text("run")
        self.sweep(True)
        actions = lr.apply(lr.plan(self.stream, 0, now=NOW + 7 * 86400, home=self.home), now=NOW + 7 * 86400)
        self.assertEqual((self.runs[0] / "results" / "run.jsonl").read_text(), "run")
        self.assertTrue(all(a.skipped for a in actions if a.path == self.runs[0]))

    def test_a_stream_named_like_a_protected_entry_is_never_removed(self):
        for protected in ("results", lr.KEYSTORE):
            with self.subTest(protected):
                victim = self.root / "streams" / protected
                victim.mkdir()
                (victim / "evidence").write_text("e")
                result = lr.remove_stream(victim, apply_changes=True, now=NOW, home=self.home)
                self.assertTrue(result.skipped)
                self.assertEqual((victim / "evidence").read_text(), "e")

    def test_kept_directories_are_left_and_reported(self):
        kept = self.stream / f".kept-{self.runs[0].name}-0123abcd"
        kept.mkdir()
        (kept / "auth-lab.apk").write_bytes(b"x")
        result = self.sweep(True)
        self.assertTrue((kept / "auth-lab.apk").exists())
        self.assertIn(kept.name, [path for path, _ in result.kept])
        self.assertFalse(result.removed)

    def test_a_pinned_run_and_a_run_whose_build_holds_its_lock_stay_whole(self):
        import fcntl
        (self.runs[0] / "KEEP").write_text("")
        fd = os.open(self.runs[1] / lr.LOCK_NAME, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = self.sweep(True)
        self.assertEqual(sorted(result.kept), sorted([(self.runs[0].name, "pinned (KEEP)"),
                                                      (self.runs[1].name, "in use (locked)")]))
        for run in self.runs:
            self.assertTrue((run / "auth-lab.apk").exists())
        self.assertFalse((self.stream / "scratch").exists())

    def test_symlinks_are_removed_as_links_and_never_followed(self):
        outside = self.tmp / "outside"
        (outside / "results").mkdir(parents=True)
        (outside / "results" / "x").write_text("x")
        (self.stream / "link").symlink_to(outside, target_is_directory=True)
        (self.stream / "filelink").symlink_to(outside / "results" / "x")
        self.sweep(True)
        self.assertEqual((outside / "results" / "x").read_text(), "x")
        self.assertFalse((self.stream / "link").is_symlink() or (self.stream / "filelink").is_symlink())

    def test_it_refuses_what_is_not_a_stream_of_a_lab_root_or_is_reached_through_a_symlink(self):
        victims = {"the root itself": self.root, "a marked output": self.out}
        for label, path in victims.items():
            with self.subTest(label):
                before = sorted(p.name for p in path.iterdir())
                result = lr.remove_stream(path, apply_changes=True, now=NOW, home=self.home)
                self.assertTrue(result.skipped)
                self.assertEqual(sorted(p.name for p in path.iterdir()), before)
        link = self.root / "streams" / "link"
        link.symlink_to(self.stream, target_is_directory=True)
        result = lr.remove_stream(link, apply_changes=True, now=NOW, home=self.home)
        self.assertTrue(result.skipped)
        self.assertTrue((self.runs[0] / "auth-lab.apk").exists())

    def test_a_stream_another_prune_is_working_in_is_skipped(self):
        import fcntl
        fd = os.open(self.stream / lr.PRUNE_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = self.sweep(True)
        self.assertIn("another prune", result.skipped)
        self.assertTrue((self.runs[0] / "auth-lab.apk").exists())

    def test_a_mount_point_inside_stops_everything(self):
        with mock.patch.object(lr, "_mount_inside", return_value=True):
            result = self.sweep(True)
        self.assertIn("mount point", result.skipped)
        self.assertTrue((self.runs[0] / "auth-lab.apk").exists())


class StaleDirectoryOffset(unittest.TestCase):
    """On btrfs os.scandir(fd) lists nothing for a descriptor whose offset is past entries created or read through it; tmpfs
    hides this. These tests run on the real home file system (a temp directory under ~), not in /tmp."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix=".retention-offset-test-", dir=Path.home()))
        self.addCleanup(shutil.rmtree, self.base, True)

    def test_discard_removes_a_run_with_staging_content(self):
        run = lr.BuildRun(self.base / name(1))
        (run.staging / "n").write_text("x")
        run.discard()
        self.assertEqual(run.warnings, [])
        self.assertFalse((self.base / name(1)).exists())

    def test_close_removes_staging_and_keeps_the_run(self):
        run = lr.BuildRun(self.base / name(2))
        (run.staging / "n").write_text("x")
        (run.staging / "sub").mkdir()
        (run.staging / "sub" / "m").write_text("y")
        run.close()
        self.assertEqual(run.warnings, [])
        self.assertFalse((self.base / name(2) / "staging").exists())
        run.release()

    def test_empty_lists_a_descriptor_that_was_already_read(self):
        directory = self.base / "d"
        directory.mkdir()
        (directory / "a").write_text("a")
        fd = os.open(directory, lr._DIR_FLAGS)
        self.addCleanup(os.close, fd)
        with lr._scan(fd) as entries:
            self.assertEqual([e.name for e in entries], ["a"])
        os.close(os.open("b", os.O_CREAT | os.O_WRONLY, 0o600, dir_fd=fd))
        lr._empty(fd, os.fstat(fd).st_dev)
        self.assertEqual(list(directory.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
