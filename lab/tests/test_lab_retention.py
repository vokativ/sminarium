"""Tests for lab/android-lab-common/lab_retention.py: the retention policy and the way it deletes, the run lifecycle
(BuildRun), staging removal, the free-space check, --stream and the --output guards.

Workstation only: temporary directories and a fake HOME, no adb, no SDK. Run: python3 -m unittest discover -s lab/tests
"""
import argparse
import collections
import datetime
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

LAB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAB / "android-lab-common"))
import lab_retention as lr  # noqa: E402

NOW = datetime.datetime(2026, 10, 28, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp()
DiskUsage = collections.namedtuple("usage", "total used free")


def name(day, hour=0, digit="a", kind="run"):
    return f"{kind}-202610{day:02d}T{hour:02d}0000Z-{digit * 12}"


def make_run(root, run, apk=True, keep=False, staging=False, style="legacy"):
    """A run directory. style "legacy": as an older build.py left it (no lock file, no COMPLETE); "new": as BuildRun leaves
    a finished build (lock file, COMPLETE; its lock is not held); "killed": a new-style build that never completed."""
    path = Path(root) / run
    path.mkdir(mode=0o700)
    (path / "build-provenance.json").write_text("{}")
    if apk:
        (path / "auth-lab.apk").write_bytes(b"apk" * 100)
    if keep:
        (path / "KEEP").write_text("")
    if staging:
        (path / "staging").mkdir()
        (path / "staging" / "big.bin").write_bytes(b"x" * 1000)
    if style in ("new", "killed"):
        (path / lr.LOCK_NAME).write_text("")
    if style == "new":
        (path / lr.COMPLETE_NAME).write_text("")
    return path


def listing(root):
    return sorted(p.name for p in Path(root).iterdir() if not p.name.startswith("."))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="retention-test-")))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir(mode=0o700)
        self.out = self.tmp / "out"
        self.out.mkdir(mode=0o700)
        lr.mark_output(self.out)     # a directory a build created: retention may act in it

    def plan(self, keep=3, current=None, out=None, keep_pinned=None):
        return lr.plan(out or self.out, keep, current, now=NOW, home=self.home, warn=self.warnings.append,
                       keep_pinned=keep_pinned)

    def prune(self, keep=3, current=None):
        actions = lr.apply(self.plan(keep, current), now=NOW, current=current)
        return actions

    warnings = None

    def run(self, result=None):
        self.warnings = []
        return super().run(result)


class RetentionPolicy(Base):
    def test_keeps_newest_n_by_name_timestamp_not_mtime(self):
        runs = [name(day) for day in (1, 2, 3, 4, 5, 6)]
        for index, run in enumerate(runs):
            path = make_run(self.out, run)
            os.utime(path, (1000 + 100 * (6 - index),) * 2)   # mtime in the opposite order: it must not matter
        self.prune(keep=3)
        self.assertEqual(listing(self.out), runs[3:])

    def test_hash_breaks_a_timestamp_tie_deterministically(self):
        runs = [name(5, digit="a"), name(5, digit="b"), name(5, digit="c")]
        for run in runs:
            make_run(self.out, run)
        self.prune(keep=2)
        self.assertEqual(listing(self.out), runs[1:])

    def test_no_change_when_n_is_at_least_the_run_count(self):
        runs = [name(day) for day in (1, 2, 3)]
        for run in runs:
            make_run(self.out, run)
        for keep in (3, 4, 100):
            self.assertEqual(self.plan(keep=keep), [])
        self.assertEqual(listing(self.out), runs)

    def test_deletes_failed_and_empty_runs_and_verify_dirs(self):
        make_run(self.out, name(1), apk=False)                       # a failed build: provenance but no APK
        (self.out / name(2)).mkdir()                                  # an empty directory
        (self.out / name(3, kind="verify")).mkdir()                   # a stale --verify-only directory
        good = make_run(self.out, name(4))
        self.prune(keep=3)
        self.assertEqual(listing(self.out), [good.name])

    def test_a_run_that_may_still_be_building_is_left_alone(self):
        recent = name(28, 11)   # one hour before NOW: an older build.py in another worktree may be writing here right now
        make_run(self.out, recent, apk=False, staging=True)
        make_run(self.out, name(28, 11, "b"))                          # a legacy run with an APK, also under the grace
        make_run(self.out, name(1))
        self.prune(keep=1)
        self.assertEqual(listing(self.out), sorted([recent, name(28, 11, "b"), name(1)]))

    def test_failed_runs_do_not_use_up_the_n_places(self):
        runs = [name(day) for day in (1, 2, 3)]
        for run in runs:
            make_run(self.out, run)
        make_run(self.out, name(20), apk=False)
        self.prune(keep=3)
        self.assertEqual(listing(self.out), runs)

    def test_the_run_just_built_is_never_deleted_and_takes_a_place(self):
        runs = [name(day) for day in (10, 11, 12, 13)]
        for run in runs:
            make_run(self.out, run, style="new")
        self.assertNotIn(runs[0], [a.path.name for a in self.plan(keep=3, current=self.out / runs[0])])
        self.prune(keep=3, current=self.out / runs[0])   # an oldest "current" run (clock skew): still kept
        self.assertEqual(listing(self.out), [runs[0], runs[2], runs[3]])

    def test_the_run_just_built_without_apk_is_never_deleted(self):
        old = name(1)
        make_run(self.out, old, apk=False)
        self.prune(keep=3, current=self.out / old)
        self.assertEqual(listing(self.out), [old])

    def test_a_run_holding_keep_is_never_deleted_and_uses_no_place(self):
        evidence = make_run(self.out, name(1), keep=True)
        empty_evidence = make_run(self.out, name(2), apk=False, keep=True)
        others = [name(day) for day in (3, 4, 5, 6)]
        for run in others:
            make_run(self.out, run)
        self.prune(keep=3)
        self.assertEqual(listing(self.out), sorted([evidence.name, empty_evidence.name, *others[1:]]))
        self.assertTrue((evidence / "auth-lab.apk").exists())

    def test_staging_left_by_a_killed_build_goes_but_not_in_a_keep_run_or_a_fresh_run(self):
        old = make_run(self.out, name(1), staging=True)
        kept = make_run(self.out, name(2), staging=True, keep=True)
        fresh = make_run(self.out, name(28, 11), staging=True)
        make_run(self.out, name(28, 11, "b"), apk=False)
        self.prune(keep=3)
        self.assertFalse((old / "staging").exists())
        self.assertTrue((old / "auth-lab.apk").exists())
        self.assertTrue((kept / "staging").exists())
        self.assertTrue((fresh / "staging").exists())

    def test_ignores_names_that_do_not_match_and_everything_else_in_the_directory(self):
        (self.out / "lab-debug.keystore").write_bytes(b"key")
        for directory in ("results", "split-20261028-w4-omp", "keystore-probe", "termux-build", "local-debs", "logs",
                          "run-latest", "run-20261001T000000Z-ABCDEF012345", "run-20261001T000000Z-abcdef01234",
                          "run-20261001T000000Z-abcdef0123456", "verify-20261001T000000-aaaaaaaaaaaa",
                          "xrun-20261001T000000Z-aaaaaaaaaaaa", "run-20261001T000000Z-aaaaaaaaaaaa.bak",
                          "run-２０２６1001T000000Z-aaaaaaaaaaaa", ".pruning-notes"):
            (self.out / directory).mkdir()
            (self.out / directory / "auth-lab.apk").write_bytes(b"x")
        (self.out / "run-20261001T000000Z-bbbbbbbbbbbb").write_text("a regular file with a run's name")
        (self.out / "notes.log").write_text("log")
        before = sorted(p.name for p in self.out.iterdir())
        for run in (name(1), name(2), name(3), name(4)):
            make_run(self.out, run)
        self.prune(keep=3)
        self.assertEqual(sorted(set(p.name for p in self.out.iterdir()) - {name(2), name(3), name(4)}), before)
        self.assertEqual((self.out / "lab-debug.keystore").read_bytes(), b"key")
        for directory in ("results", "keystore-probe", "run-latest"):
            self.assertTrue((self.out / directory / "auth-lab.apk").exists())

    def test_a_trailing_newline_does_not_match(self):
        self.assertIsNone(lr.RUN_NAME.fullmatch(name(1) + "\n"))
        self.assertIsNotNone(lr.RUN_NAME.fullmatch(name(1)))

    def test_a_missing_output_directory_plans_nothing(self):
        self.assertEqual(lr.plan(self.tmp / "absent", 3, now=NOW, home=self.home, warn=lambda m: None), [])


class SymlinksAreNeverFollowed(Base):
    def setUp(self):
        super().setUp()
        self.outside = self.tmp / "outside"
        self.outside.mkdir()
        (self.outside / "precious.apk").write_bytes(b"p")
        (self.outside / "precious.txt").write_text("keep me")

    def test_symlinked_entries_are_not_candidates_at_all(self):
        for run in (name(1), name(2, kind="verify")):
            (self.out / run).symlink_to(self.outside, target_is_directory=True)
        (self.out / name(3)).symlink_to(self.tmp / "nowhere")          # dangling
        (self.out / name(4)).symlink_to(self.outside / "precious.apk")  # to a file
        (self.out / name(5, digit="b")).write_text("a regular file with a run's name")
        real = [name(day, digit="c") for day in (10, 11, 12, 13)]
        for run in real:
            make_run(self.out, run)
        planned = sorted(a.path.name for a in self.plan(keep=3))
        self.assertEqual(planned, [real[0]])                           # exactly the one old real run, nothing else
        lr.apply(self.plan(keep=3), now=NOW)
        for run in (name(1), name(2, kind="verify"), name(3), name(4)):
            self.assertTrue((self.out / run).is_symlink())
        self.assertEqual((self.outside / "precious.txt").read_text(), "keep me")
        self.assertTrue((self.outside / "precious.apk").exists())

    def test_a_symlink_inside_a_deleted_run_is_removed_not_followed(self):
        path = make_run(self.out, name(10))
        (path / "link-to-outside").symlink_to(self.outside, target_is_directory=True)
        (path / "linked.apk").symlink_to(self.outside / "precious.apk")
        for day in (11, 12, 13):
            make_run(self.out, name(day))
        self.prune(keep=3)
        self.assertFalse(path.exists())
        self.assertEqual((self.outside / "precious.txt").read_text(), "keep me")
        self.assertTrue((self.outside / "precious.apk").exists())

    def test_a_symlinked_apk_does_not_make_a_run_a_finished_build(self):
        path = make_run(self.out, name(1), apk=False)
        (path / "x.apk").symlink_to(self.outside / "precious.apk")
        make_run(self.out, name(2))
        self.prune(keep=3)
        self.assertEqual(listing(self.out), [name(2)])
        self.assertTrue((self.outside / "precious.apk").exists())

    def test_a_symlink_named_like_the_lock_file_means_not_ours_to_delete(self):
        path = make_run(self.out, name(1), apk=False)
        (path / lr.LOCK_NAME).symlink_to(self.outside / "precious.txt")
        self.prune(keep=3)
        self.assertTrue(path.exists())


class DeletionIsRechecked(Base):
    """The plan is a proposal: what is on disk at the moment of deletion decides."""

    def test_a_keep_file_added_after_planning_saves_the_run(self):
        runs = [make_run(self.out, name(day)) for day in (1, 2, 3, 4)]
        actions = self.plan(keep=3)
        self.assertEqual([a.path for a in actions], [runs[0]])
        (runs[0] / "KEEP").write_text("")
        lr.apply(actions, now=NOW)
        self.assertTrue(runs[0].exists())
        self.assertIn("pinned", actions[0].skipped)
        self.assertFalse(actions[0].deleted)

    def test_a_keep_file_added_after_planning_saves_a_failed_run_too(self):
        failed = make_run(self.out, name(1), apk=False)
        actions = self.plan()
        (failed / "KEEP").write_text("")
        lr.apply(actions, now=NOW)
        self.assertTrue(failed.exists())

    def test_an_apk_added_after_planning_saves_a_run_planned_as_failed(self):
        failed = make_run(self.out, name(1), apk=False)
        actions = self.plan()
        self.assertEqual(actions[0].expect, "abandoned")
        (failed / "late.apk").write_bytes(b"x")
        lr.apply(actions, now=NOW)
        self.assertTrue(failed.exists())
        self.assertIn("no longer eligible", actions[0].skipped)

    def test_a_lock_taken_after_planning_saves_the_run(self):
        failed = make_run(self.out, name(1), apk=False, style="killed")
        actions = self.plan()
        self.assertEqual([a.path for a in actions], [failed])
        fd = os.open(failed / lr.LOCK_NAME, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        lr.apply(actions, now=NOW)
        self.assertTrue(failed.exists())
        self.assertIn("live", actions[0].skipped)

    def test_a_directory_replaced_after_planning_is_not_deleted(self):
        runs = [make_run(self.out, name(day)) for day in (1, 2, 3, 4)]
        actions = self.plan(keep=3)
        moved = self.tmp / "moved"
        runs[0].rename(moved)
        replacement = make_run(self.out, runs[0].name, keep=True)   # a pinned directory with the same name
        lr.apply(actions, now=NOW)
        self.assertTrue((replacement / "auth-lab.apk").exists())
        self.assertTrue((moved / "auth-lab.apk").exists())
        self.assertIn("replaced", actions[0].skipped)

    def test_a_symlink_swapped_in_for_the_run_is_refused(self):
        runs = [make_run(self.out, name(day)) for day in (1, 2, 3, 4)]
        actions = self.plan(keep=3)
        external = self.tmp / "external"
        external.mkdir()
        (external / "precious.txt").write_text("keep me")
        runs[0].rename(self.tmp / "moved")
        runs[0].symlink_to(external, target_is_directory=True)
        lr.apply(actions, now=NOW)
        self.assertEqual((external / "precious.txt").read_text(), "keep me")
        self.assertTrue(runs[0].is_symlink())

    def test_an_ancestor_swapped_for_a_symlink_is_refused_for_a_run_and_for_staging(self):
        killed = make_run(self.out, name(1), apk=False)                    # whole-run action
        finished = make_run(self.out, name(9), staging=True)               # staging action
        for day in (3, 4):
            make_run(self.out, name(day))
        actions = self.plan(keep=3)
        self.assertEqual(sorted((a.kind, a.path.name) for a in actions),
                         [("run", killed.name), ("staging", "staging")])
        decoy = self.tmp / "decoy"
        shutil.copytree(self.out, decoy, symlinks=True)                    # same names, other directory
        real_out = self.tmp / "real-out"
        self.out.rename(real_out)
        self.out.symlink_to(decoy, target_is_directory=True)               # the output directory is now a symlink
        lr.apply(actions, now=NOW)
        self.assertTrue((decoy / killed.name).exists())
        self.assertTrue((decoy / finished.name / "staging" / "big.bin").exists())
        self.assertTrue((real_out / killed.name).exists())
        self.assertTrue(all(a.skipped and not a.deleted for a in actions))

    def test_an_ancestor_swapped_for_an_alias_of_itself_is_refused_by_the_canonical_path_check_alone(self):
        nest = self.tmp / "nest"
        (nest / "out").mkdir(parents=True)
        lr.mark_output(nest / "out")
        runs = [make_run(nest / "out", name(day)) for day in (1, 2, 3, 4)]
        actions = self.plan(keep=3, out=nest / "out")
        self.assertEqual(len(actions), 1)
        nest.rename(self.tmp / "nest-real")
        nest.symlink_to(self.tmp / "nest-real", target_is_directory=True)   # the same directory by another path
        lr.apply(actions, now=NOW)
        self.assertTrue((self.tmp / "nest-real" / "out" / runs[0].name).exists())
        self.assertIn("canonical", actions[0].skipped)

    def test_an_output_directory_replaced_by_another_real_one_is_refused_by_identity_alone(self):
        runs = [make_run(self.out, name(day)) for day in (1, 2, 3, 4)]
        actions = self.plan(keep=3)
        self.out.rename(self.tmp / "out-moved")
        self.out.mkdir(mode=0o700)                                           # a real directory, canonical path unchanged
        lookalike = [make_run(self.out, name(day)) for day in (1, 2, 3, 4)]
        lr.apply(actions, now=NOW)
        self.assertTrue(all(p.exists() for p in lookalike))
        self.assertTrue((self.tmp / "out-moved" / runs[0].name).exists())
        self.assertIn("not the directory that was planned", actions[0].skipped)

    def test_a_look_alike_with_the_same_name_and_state_is_not_deleted_in_the_original_s_place(self):
        runs = [make_run(self.out, name(day)) for day in (1, 2, 3, 4)]
        actions = self.plan(keep=3)
        runs[0].rename(self.tmp / "moved")
        twin = make_run(self.out, runs[0].name)                              # unpinned, finished, same name
        lr.apply(actions, now=NOW)
        self.assertTrue((twin / "auth-lab.apk").exists())
        self.assertIn("replaced", actions[0].skipped)

    def test_a_run_directory_swapped_for_a_symlink_is_refused_for_staging(self):
        finished = make_run(self.out, name(9), staging=True)
        for day in (3, 4):
            make_run(self.out, name(day))
        actions = self.plan(keep=3)
        self.assertEqual([(a.kind, a.path.parent.name) for a in actions], [("staging", finished.name)])
        external = self.tmp / "external"
        (external / "staging").mkdir(parents=True)
        (external / "staging" / "precious.txt").write_text("keep me")
        finished.rename(self.tmp / "moved")
        finished.symlink_to(external, target_is_directory=True)
        lr.apply(actions, now=NOW)
        self.assertEqual((external / "staging" / "precious.txt").read_text(), "keep me")

    def test_a_mount_point_at_or_below_is_refused(self):
        make_run(self.out, name(1))
        for day in (2, 3, 4):
            make_run(self.out, name(day))
        actions = self.plan(keep=3)
        with mock.patch.object(lr, "_mount_inside", return_value=True):
            lr.apply(actions, now=NOW)
        self.assertTrue((self.out / name(1)).exists())
        self.assertIn("mount point", actions[0].skipped)

    def test_mountinfo_is_parsed_including_escaped_spaces(self):
        info = self.tmp / "mountinfo"
        info.write_text("36 35 98:0 / /mnt/with\\040space rw - ext4 /dev/x rw\n40 35 98:1 / /data/out/run-x/inner rw - ext4 /dev/y rw\n")
        self.assertTrue(lr._mount_inside("/mnt/with space", str(info)))
        self.assertTrue(lr._mount_inside("/data/out/run-x", str(info)))
        self.assertFalse(lr._mount_inside("/mnt/with space/sub", str(info)))   # inside a mount, not a mount point itself
        self.assertFalse(lr._mount_inside("/data/out/run-y", str(info)))
        self.assertTrue(lr._mount_inside("/data/out", str(info)))              # a mount below /data/out counts
        for missing in (self.tmp / "absent", self.tmp / "empty"):
            (self.tmp / "empty").write_text("")
            with self.subTest(table=missing.name), self.assertRaises(lr.MountTableError):
                lr._mount_inside("/x", str(missing))     # an unreadable or empty table is not "no mounts"

    def test_the_removal_does_not_cross_devices(self):
        path = make_run(self.out, name(1))
        parent_fd = os.open(self.out, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, parent_fd)
        with self.assertRaisesRegex(OSError, "another device"):
            lr._remove_tree(parent_fd, path.name, device=-1)
        self.assertTrue((path / "auth-lab.apk").exists())

    def test_a_pin_added_between_the_check_and_the_rename_puts_the_run_back(self):
        runs = [make_run(self.out, name(day)) for day in (1, 2, 3, 4)]
        actions = self.plan(keep=3)
        original, pinned = os.rename, []

        def pin_then_rename(*args, **kwargs):
            if not pinned:
                pinned.append((runs[0] / "KEEP").write_text(""))   # the last instant before the claim
            return original(*args, **kwargs)
        with mock.patch.object(lr.os, "rename", side_effect=pin_then_rename):
            lr.apply(actions, now=NOW)
        self.assertTrue((runs[0] / "auth-lab.apk").exists())
        self.assertIn("last moment", actions[0].skipped)
        self.assertEqual(sorted(p.name for p in self.out.iterdir() if p.name.startswith(".pruning")), [])

    def test_the_run_just_built_is_refused_even_if_a_plan_listed_it(self):
        runs = [make_run(self.out, name(day)) for day in (1, 2, 3, 4)]
        actions = self.plan(keep=3)
        lr.apply(actions, now=NOW, current=runs[0])
        self.assertTrue(runs[0].exists())

    def test_a_failing_deletion_is_recorded_not_raised(self):
        for day in (1, 2, 3, 4):
            make_run(self.out, name(day))
        with mock.patch.object(lr, "_empty", side_effect=PermissionError("denied")):
            actions = lr.prune(self.out, 3, home=self.home)
        self.assertFalse(actions[0].deleted)
        log = (self.out / lr.LOG_NAME).read_text()
        self.assertIn("could not remove", log)
        self.assertIn("denied", log)

    def test_prune_never_raises_whatever_goes_wrong(self):
        with mock.patch.object(lr, "plan", side_effect=RuntimeError("boom")):
            self.assertEqual(lr.prune(self.out, 3, home=self.home), [])
        self.assertIn("boom", (self.out / lr.LOG_NAME).read_text())


class BuildRunStates(Base):
    def test_a_build_still_holding_its_lock_is_never_pruned_however_old_or_complete_looking(self):
        live = lr.BuildRun(self.out / name(1))                               # holds the lock; an APK is being signed
        (live.path / "auth-lab.apk").write_bytes(b"")                         # partial, written straight into the run
        for day in (20, 21, 22, 23):
            make_run(self.out, name(day), style="new")
        self.assertEqual(sorted(a.path.name for a in self.plan(keep=1)), [name(20), name(21), name(22)])
        lr.apply(self.plan(keep=1), now=NOW)
        self.assertTrue((live.path / "auth-lab.apk").exists())
        self.assertTrue(live.staging.exists())
        live.close()

    def test_a_build_that_died_is_deleted_after_the_grace_and_not_before(self):
        old = lr.BuildRun(self.out / name(1))
        old.close()                                                           # failed: lock released, no COMPLETE
        (old.path / "auth-lab.apk").write_bytes(b"partial")
        young = lr.BuildRun(self.out / name(28, 11))
        young.close()
        self.prune(keep=3)
        self.assertEqual(listing(self.out), [name(28, 11)])

    def test_a_new_style_run_counts_only_with_complete_and_an_apk(self):
        finished = [make_run(self.out, name(day), style="new") for day in (1, 2, 3, 4)]
        no_marker = make_run(self.out, name(5), style="killed")               # APK but never completed
        self.prune(keep=3)
        self.assertEqual(listing(self.out), [finished[1].name, finished[2].name, finished[3].name])
        self.assertFalse(no_marker.exists())

    def test_a_finished_bundle_without_an_apk_is_a_finished_run(self):
        # A Google Play build leaves play.aab and no .apk: until 11 December 2026 it counted as a failed build, deleted after 6 h.
        bundles = [make_run(self.out, name(day), apk=False, style="new") for day in (1, 2, 3, 4)]
        killed = make_run(self.out, name(5), apk=False, style="killed")       # a bundle, but the build never completed
        for run in [*bundles, killed]:
            (run / "play.aab").write_bytes(b"aab")
        self.prune(keep=3)
        self.assertEqual(listing(self.out), [run.name for run in bundles[1:]])
        self.prune(keep=2, current=bundles[3])                                # the bundle just built takes one of the places
        self.assertEqual(listing(self.out), [run.name for run in bundles[2:]])

    def test_a_legacy_run_younger_than_the_grace_is_left_alone_and_does_not_count(self):
        recent = make_run(self.out, name(28, 11, "b"))                        # an older build.py may still be signing it
        old = [make_run(self.out, name(day)) for day in (1, 2, 3)]
        self.prune(keep=1)
        self.assertEqual(listing(self.out), [old[2].name, recent.name])

    def test_run_lifecycle_success_leaves_complete_no_staging_and_no_lock(self):
        self.lifecycle("success")
        run = self.finished_run
        self.assertTrue((run / lr.COMPLETE_NAME).exists())
        self.assertFalse((run / "staging").exists())
        self.assertTrue((run / "auth-lab.apk").exists())
        fd = os.open(run / lr.LOCK_NAME, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)                         # released: this does not raise

    def test_run_lifecycle_failure_and_interrupt_remove_staging_and_never_prune(self):
        for outcome in ("failure", "interrupt"):
            with self.subTest(outcome=outcome):
                make_run(self.out, name(1, digit="e"))
                self.lifecycle(outcome)
                run = self.finished_run
                self.assertFalse((run / "staging").exists())
                self.assertFalse((run / lr.COMPLETE_NAME).exists())
                self.assertTrue((self.out / name(1, digit="e")).exists(), "no prune after a failed build")
                shutil.rmtree(self.out / name(1, digit="e"))
                shutil.rmtree(run)

    def lifecycle(self, outcome):
        """The shape of every build.py: BuildRun, try / complete / finally close, prune only after success."""
        self.finished_run = self.out / name(28, 11, digit="f")
        build = lr.BuildRun(self.finished_run)
        pruned = []
        try:
            try:
                (build.staging / "scratch").write_text("x")
                (build.path / "auth-lab.apk").write_bytes(b"apk")
                if outcome == "failure":
                    raise ValueError("build broke")
                if outcome == "interrupt":
                    raise KeyboardInterrupt
                build.complete()
            finally:
                build.close()
            try:
                pruned.append(lr.prune(self.out, 1, current=build.path, home=self.home))
            finally:
                build.release()
        except (ValueError, KeyboardInterrupt):
            self.assertEqual(pruned, [])
            return
        self.assertEqual(len(pruned), 1)

    def test_a_second_build_cannot_take_the_same_run_directory(self):
        first = lr.BuildRun(self.out / name(5))
        self.addCleanup(first.close)
        with self.assertRaises(FileExistsError):
            lr.BuildRun(self.out / name(5))


class Leftovers(Base):
    def test_an_interrupted_deletion_is_finished_by_the_next_prune_unless_pinned(self):
        left = self.out / f".pruning-{name(1)}-0123abcd"
        left.mkdir()
        (left / "auth-lab.apk").write_bytes(b"x")
        pinned = self.out / f".pruning-{name(2)}-0123abce"
        pinned.mkdir()
        (pinned / "KEEP").write_text("")
        self.prune(keep=3)
        self.assertFalse(left.exists())
        self.assertTrue(pinned.exists())

    def test_an_interrupted_staging_deletion_inside_a_finished_run_is_finished_too(self):
        run = make_run(self.out, name(1))
        (run / ".pruning-staging-0123abcd").mkdir()
        (run / ".pruning-staging-0123abcd" / "x").write_text("x")
        self.prune(keep=3)
        self.assertFalse((run / ".pruning-staging-0123abcd").exists())
        self.assertTrue((run / "auth-lab.apk").exists())


class UnparseableNames(Base):
    def test_an_impossible_date_is_skipped_with_a_warning_and_nothing_else_is_affected(self):
        weird = self.out / "run-99999999T999999Z-aaaaaaaaaaaa"
        weird.mkdir()
        for day in (1, 2, 3, 4):
            make_run(self.out, name(day))
        self.prune(keep=3)
        self.assertTrue(weird.exists())
        self.assertFalse((self.out / name(1)).exists())
        self.assertTrue(any("is not a date" in w for w in self.warnings), self.warnings)

    def test_prune_after_a_good_build_does_not_raise_on_one(self):
        (self.out / "run-20261399T999999Z-aaaaaaaaaaaa").mkdir()
        lr.prune(self.out, 3, home=self.home)                           # must return, not raise
        self.assertIn("is not a date", (self.out / lr.LOG_NAME).read_text())


class ManagedDirectories(Base):
    def test_an_unmarked_directory_is_never_pruned(self):
        plain = self.tmp / "Documents"
        plain.mkdir()
        for day in (1, 2, 3, 4, 5):
            make_run(plain, name(day))
        self.assertEqual(self.plan(out=plain), [])
        self.assertTrue(any("not a lab output directory" in w for w in self.warnings))
        self.assertEqual(len(listing(plain)), 5)

    def test_the_harness_cache_is_never_managed_even_with_a_marker(self):
        cache = self.home / lr.CACHE_NAME
        cache.mkdir()
        lr.mark_output(cache)
        for day in (1, 2, 3, 4, 5):
            make_run(cache, name(day))
        self.assertEqual(self.plan(out=cache), [])
        sub = cache / "sub"
        sub.mkdir()
        lr.mark_output(sub)
        self.assertFalse(lr.is_managed(sub, self.home))
        self.assertEqual(len(listing(cache)), 6)

    def test_lab_roots_and_their_streams_are_managed_by_location(self):
        root = self.home / (lr.ROOT_PREFIX + "auth")
        stream = root / "streams" / "x"
        stream.mkdir(parents=True)
        legacy = self.home / (lr.ROOT_PREFIX + "auth-R")
        legacy.mkdir()
        for place in (root, stream, legacy):
            self.assertTrue(lr.is_managed(place, self.home), place)
        self.assertFalse(lr.is_managed(root / "results", self.home))
        self.assertFalse(lr.is_managed(root / "streams" / "x" / "run-y", self.home))
        self.assertFalse(lr.is_managed(self.home / "other", self.home))

    def test_a_marker_that_is_a_symlink_does_not_count(self):
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "target").write_text("")
        (elsewhere / lr.OUTPUT_MARKER).symlink_to(elsewhere / "target")
        self.assertFalse(lr.is_managed(elsewhere, self.home))


class Staging(Base):
    """BuildRun.close removes staging/ through the descriptor it opened (never a swapped path)."""

    def test_close_removes_staging_and_keeps_the_rest(self):
        build = lr.BuildRun(self.out / name(1))
        (build.staging / "sub").mkdir()
        (build.staging / "sub" / "big.bin").write_bytes(b"x")
        (build.path / "auth-lab.apk").write_bytes(b"apk")
        build.close()
        self.assertFalse((build.path / "staging").exists())
        self.assertTrue((build.path / "auth-lab.apk").exists())
        build.close()   # twice: no error

    def test_a_staging_symlink_is_unlinked_not_followed(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "file").write_text("x")
        build = lr.BuildRun(self.out / name(1))
        shutil.rmtree(build.staging)
        build.staging.symlink_to(outside, target_is_directory=True)
        build.close()
        self.assertFalse(build.staging.is_symlink())
        self.assertTrue((outside / "file").exists())

    def test_a_run_directory_swapped_for_a_symlink_before_close_does_not_lose_outside_files(self):
        external = self.tmp / "external"
        (external / "staging").mkdir(parents=True)
        (external / "staging" / "precious").write_text("keep me")
        build = lr.BuildRun(self.out / name(1))
        (build.staging / "scratch").write_text("mine")
        build.path.rename(self.tmp / "moved-run")
        build.path.symlink_to(external, target_is_directory=True)
        build.close()
        self.assertEqual((external / "staging" / "precious").read_text(), "keep me")
        self.assertFalse((self.tmp / "moved-run" / "staging").exists(), "the run's own staging is what close() removes")

    def test_an_output_ancestor_swapped_before_close_does_not_lose_outside_files(self):
        build = lr.BuildRun(self.out / name(1))
        external = self.tmp / "external"
        (external / name(1) / "staging").mkdir(parents=True)
        (external / name(1) / "staging" / "precious").write_text("keep me")
        self.out.rename(self.tmp / "out-moved")
        self.out.symlink_to(external, target_is_directory=True)
        build.close()
        self.assertEqual((external / name(1) / "staging" / "precious").read_text(), "keep me")
        self.assertFalse((self.tmp / "out-moved" / name(1) / "staging").exists())

    def test_a_failure_is_a_warning_so_the_builds_own_error_wins(self):
        build = lr.BuildRun(self.out / name(1))
        with mock.patch.object(lr, "_remove_tree", side_effect=OSError("busy")):
            build.close()                                               # must not raise
        self.assertEqual(len(build.warnings), 1)
        self.assertIn("busy", build.warnings[0])
        self.assertIsNone(build._lock)                                  # and the lock is released all the same

    def test_discard_removes_the_whole_verify_run_by_descriptor(self):
        external = self.tmp / "external"
        external.mkdir()
        (external / "precious").write_text("keep me")
        build = lr.BuildRun(self.out / name(1, kind="verify"))
        (build.path / "inner").mkdir()
        (build.path / "inner" / "link").symlink_to(external, target_is_directory=True)
        build.discard()
        self.assertFalse(build.path.exists())
        self.assertEqual((external / "precious").read_text(), "keep me")


class PinCap(Base):
    """Only the newest M runs holding a KEEP file stay pinned (10 November 2026: agents had pinned all 19 runs of a stream)."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("PBA_LAB_KEEP_PINNED", None)

    def pins(self, days=(1, 2, 3, 4, 5), style="new"):
        return [make_run(self.out, name(day), keep=True, style=style) for day in days]

    def hold(self, run):
        """Take the run's build lock, as a running build does; returns the descriptor (closed at the end of the test)."""
        import fcntl
        fd = os.open(run / lr.LOCK_NAME, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd

    def test_the_newest_two_pinned_runs_stay_and_older_ones_are_planned_with_the_reason(self):
        runs = self.pins()
        actions = self.plan()                      # keep_pinned None: the default, 2
        self.assertEqual(sorted(a.path.name for a in actions), [r.name for r in runs[:3]])
        for action in actions:
            self.assertEqual(action.reason, "pinned past the --keep-pinned limit (2)")
            self.assertTrue(action.over_pin)
            self.assertEqual(action.expect, "finished")
        lr.apply(actions, now=NOW)
        self.assertEqual(listing(self.out), [runs[3].name, runs[4].name])
        for kept in runs[3:]:
            self.assertTrue((kept / "KEEP").exists() and (kept / "auth-lab.apk").exists())

    def test_the_order_is_the_name_timestamp_not_mtime(self):
        runs = self.pins(days=(1, 2, 3))
        os.utime(runs[2], (1000, 1000))            # the newest by name has the oldest mtime
        self.assertEqual([a.path.name for a in self.plan()], [runs[0].name])

    def test_keep_pinned_is_a_parameter_of_plan_run_retention_and_prune(self):
        runs = self.pins()
        self.assertEqual(len(lr.plan(self.out, 3, None, NOW, self.home, keep_pinned=4)), 1)
        self.assertEqual(len(lr.plan(self.out, 3, None, NOW, self.home, keep_pinned=0)), 5)
        self.assertEqual(lr.plan(self.out, 3, None, NOW, self.home, keep_pinned=5), [])
        actions, busy = lr.run_retention(self.out, 3, apply_changes=False, now=NOW, home=self.home, keep_pinned=1)
        self.assertEqual((len(actions), busy), (4, False))
        self.assertEqual(listing(self.out), [r.name for r in runs], "a plan deletes nothing")
        lr.prune(self.out, 3, home=self.home, keep_pinned=3)
        self.assertEqual(listing(self.out), [r.name for r in runs[2:]])

    def test_the_environment_variable_sets_the_limit_and_the_argument_wins(self):
        self.pins()
        os.environ["PBA_LAB_KEEP_PINNED"] = "4"
        self.assertEqual(len(self.plan()), 1)
        os.environ["PBA_LAB_KEEP_PINNED"] = "0"
        self.assertEqual(len(self.plan()), 5)
        self.assertEqual(len(self.plan(keep_pinned=3)), 2, "an explicit value beats the environment")
        os.environ["PBA_LAB_KEEP_PINNED"] = "many"
        with self.assertRaisesRegex(ValueError, "PBA_LAB_KEEP_PINNED"):
            self.plan()

    def test_keep_pinned_limit_reads_the_flag_then_the_environment_then_the_default(self):
        def args(value=None):
            return argparse.Namespace(keep_pinned=value)
        self.assertEqual(lr.keep_pinned_limit(), 2)
        self.assertEqual(lr.keep_pinned_limit(argparse.Namespace()), 2, "a parser without the flag")
        self.assertEqual(lr.keep_pinned_limit(args()), 2)
        os.environ["PBA_LAB_KEEP_PINNED"] = "5"
        self.assertEqual(lr.keep_pinned_limit(args()), 5)
        self.assertEqual(lr.keep_pinned_limit(args(1)), 1)
        self.assertEqual(lr.keep_pinned_limit(args(0)), 0)
        with self.assertRaisesRegex(ValueError, "0 or more"):
            lr.keep_pinned_limit(args(-1))
        os.environ["PBA_LAB_KEEP_PINNED"] = "-2"
        with self.assertRaisesRegex(ValueError, "0 or more"):
            lr.keep_pinned_limit(args())

    def test_the_flag_is_on_the_shared_parser(self):
        parser = argparse.ArgumentParser()
        lr.add_arguments(parser, "auth")
        self.assertEqual(parser.parse_args(["--keep-pinned", "3"]).keep_pinned, 3)
        self.assertIsNone(parser.parse_args([]).keep_pinned)
        self.assertIn("PBA_LAB_KEEP_PINNED", parser.format_help())

    def test_pinned_runs_use_no_place_of_the_finished_ones(self):
        self.pins(days=(1, 2))
        finished = [make_run(self.out, name(day), style="new") for day in (3, 4, 5, 6)]
        actions = self.plan(keep=3)
        self.assertEqual([a.path.name for a in actions], [finished[0].name])
        self.assertEqual(actions[0].reason, "older than the newest 3 runs")

    def test_a_pinned_run_whose_build_is_still_running_is_left_but_takes_a_place(self):
        runs = self.pins(days=(1, 2, 3))
        import fcntl
        fd = self.hold(runs[0])
        self.assertEqual(self.plan(), [], "the oldest pin is the one past the limit and it is live")
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.assertEqual([a.path.name for a in self.plan()], [runs[0].name])

    def test_the_run_just_built_counts_as_a_pin_and_is_never_deleted(self):
        runs = self.pins(days=(1, 2, 3))
        self.assertEqual([a.path.name for a in self.plan(current=str(runs[2]))], [runs[0].name],
                         "the current run and day 2 are the two newest pins")
        self.assertEqual(self.plan(current=str(runs[0])), [], "the current run is past the limit and still safe")
        self.prune(current=str(runs[0]))
        self.assertTrue(runs[0].exists())

    def test_an_abandoned_pinned_run_past_the_limit_is_deleted_too(self):
        runs = [make_run(self.out, name(day), apk=False, keep=True, style="killed") for day in (1, 2, 3)]
        actions = self.plan()
        self.assertEqual([(a.path.name, a.expect) for a in actions], [(runs[0].name, "abandoned")])
        lr.apply(actions, now=NOW)
        self.assertFalse(runs[0].exists())

    def test_a_pin_removed_after_the_plan_is_not_deleted_by_this_plan(self):
        runs = self.pins(days=(1, 2, 3))
        actions = self.plan()
        (runs[0] / "KEEP").unlink()
        lr.apply(actions, now=NOW)
        self.assertTrue(runs[0].exists())
        self.assertIn("no longer pinned", actions[0].skipped)

    def test_a_pinned_run_that_became_live_after_the_plan_is_kept(self):
        runs = self.pins(days=(1, 2, 3))
        actions = self.plan()
        self.hold(runs[0])
        lr.apply(actions, now=NOW)
        self.assertTrue(runs[0].exists())
        self.assertIn("live", actions[0].skipped)

    def test_a_pin_that_is_not_a_run_name_or_is_a_symlink_is_never_counted_or_touched(self):
        runs = self.pins(days=(1, 2, 3))
        other = self.out / "split-experiment"
        other.mkdir()
        (other / "KEEP").write_text("")
        outside = self.tmp / "elsewhere"
        outside.mkdir()
        (outside / "KEEP").write_text("")
        (self.out / name(9)).symlink_to(outside, target_is_directory=True)
        self.assertEqual([a.path.name for a in self.plan()], [runs[0].name])
        self.prune()
        self.assertTrue(other.exists() and outside.exists())
        self.assertFalse(runs[0].exists())

    def test_pinned_runs_lists_them_newest_first_with_sizes(self):
        runs = self.pins(days=(2, 1, 3))
        make_run(self.out, name(4))
        found = lr.pinned_runs(self.out)
        self.assertEqual([path.name for path, _ in found], [runs[2].name, runs[0].name, runs[1].name])
        self.assertTrue(all(size > 0 for _, size in found))


    def test_a_negative_keep_pinned_is_refused_not_sliced_from_the_tail(self):
        self.pins()
        for call in (lambda: self.plan(keep_pinned=-1),
                     lambda: lr.run_retention(self.out, 3, apply_changes=False, now=NOW, home=self.home, keep_pinned=-1)):
            with self.assertRaisesRegex(ValueError, "must be 0 or more"):
                call()

    def test_an_over_pin_run_loses_its_pin_when_claimed_so_an_interrupted_deletion_is_a_plain_leftover(self):
        runs = self.pins(days=(1, 2, 3))
        actions = self.plan()
        with mock.patch.object(lr, "_empty", side_effect=OSError("interrupted")):
            lr.apply(actions, now=NOW)
        self.assertIn("interrupted", actions[0].error)
        left = [p for p in self.out.iterdir() if p.name.startswith(".pruning-")]
        self.assertEqual(len(left), 1)
        self.assertFalse((left[0] / "KEEP").exists(), "the pin went with the claim")
        self.assertEqual([a.kind for a in self.plan()], ["leftover"])
        self.prune()
        self.assertEqual(listing(self.out), [runs[1].name, runs[2].name])
        self.assertEqual([p.name for p in self.out.iterdir() if p.name.startswith(".pruning-")], [])

    def test_an_over_pin_run_holding_results_keeps_its_pin_and_is_not_deleted(self):
        runs = self.pins(days=(1, 2, 3))
        actions = self.plan()
        (runs[0] / "results").mkdir()            # appears after the plan: apply must still refuse
        (runs[0] / "results" / "suite.jsonl").write_text("{}")
        lr.apply(actions, now=NOW)
        self.assertIn("results/", actions[0].skipped)
        self.assertTrue((runs[0] / "KEEP").exists() and (runs[0] / "results" / "suite.jsonl").exists())

    def test_a_dry_run_plan_leaves_out_a_pinned_run_holding_results_and_says_why(self):
        runs = self.pins(days=(1, 2, 3))
        (runs[0] / "results").mkdir()
        self.assertEqual(self.plan(), [])
        self.assertTrue(any("holds results/" in w and runs[0].name in w for w in self.warnings), self.warnings)


class ProtectedNamesAreNeverDeleted(Base):
    """results/ and lab-debug.keystore* inside a run (at any depth) stop every deletion of that run."""

    def protected_runs(self):
        old = make_run(self.out, name(1), style="new")
        deep = make_run(self.out, name(2), style="new")
        killed = make_run(self.out, name(3), apk=False, style="killed")
        legacy = make_run(self.out, name(4), apk=False)
        newest = [make_run(self.out, name(day), style="new") for day in (5, 6, 7)]
        return old, deep, killed, legacy, newest

    @staticmethod
    def protect(old, deep, killed, legacy):
        (old / "results").mkdir()
        (old / "results" / "suite.jsonl").write_text("{}")
        (deep / "sub" / "dir").mkdir(parents=True)
        (deep / "sub" / "dir" / lr.KEYSTORE).write_bytes(b"key")
        (killed / "results").mkdir()
        (legacy / "results").mkdir()

    def test_apply_refuses_runs_that_got_results_after_the_plan(self):
        old, deep, killed, legacy, newest = self.protected_runs()
        actions = self.plan(keep=3, current=newest[-1])
        self.assertEqual({a.path.name for a in actions}, {old.name, deep.name, killed.name, legacy.name})
        self.protect(old, deep, killed, legacy)
        lr.apply(actions, now=NOW, current=newest[-1])
        for action in actions:
            self.assertIn("results/", action.skipped, action.path)
            self.assertFalse(action.deleted or action.error)
        self.assertTrue((old / "results" / "suite.jsonl").exists())
        self.assertTrue((deep / "sub" / "dir" / lr.KEYSTORE).exists())
        self.assertTrue((killed / "results").is_dir() and (legacy / "results").is_dir())

    def test_the_plan_does_not_count_runs_holding_results_so_a_dry_run_matches_apply(self):
        old, deep, killed, legacy, newest = self.protected_runs()
        self.protect(old, deep, killed, legacy)
        self.assertEqual(self.plan(keep=3, current=newest[-1]), [])
        self.assertEqual(len(self.warnings), 4)
        self.assertEqual(self.prune(keep=3, current=newest[-1]), [])
        self.assertTrue((old / "results" / "suite.jsonl").exists())

    def test_a_leftover_holding_results_is_not_finished(self):
        left = self.out / f".pruning-{name(1)}-0123abcd"
        (left / "results").mkdir(parents=True)
        (left / "auth-lab.apk").write_bytes(b"x")
        self.prune()
        self.assertTrue((left / "results").is_dir())

    def test_a_stale_staging_directory_with_a_protected_name_inside_is_left(self):
        run = make_run(self.out, name(1), style="new", staging=True)
        (run / "staging" / "results").mkdir()
        self.prune(keep=3)
        self.assertTrue((run / "staging" / "results").is_dir())



class FreeSpace(unittest.TestCase):
    def test_refuses_below_the_threshold_and_names_the_fix(self):
        with mock.patch("shutil.disk_usage", return_value=DiskUsage(100 * lr.GIB, 95 * lr.GIB, 5 * lr.GIB)):
            with self.assertRaises(ValueError) as caught:
                lr.check_free_space("/some/dir", 10)
        message = str(caught.exception)
        self.assertIn("5.0 GiB free", message)
        self.assertIn("at least 10 GiB", message)
        self.assertIn("python3 lab/clean.py", message)

    def test_passes_at_and_above_the_threshold(self):
        for free in (10, 11, 500):
            with mock.patch("shutil.disk_usage", return_value=DiskUsage(1000 * lr.GIB, 0, free * lr.GIB)):
                lr.check_free_space("/some/dir", 10)

    def test_the_limits_come_from_the_flag_then_the_environment_then_the_default(self):
        def args(**kw):
            return argparse.Namespace(keep=kw.get("keep"), min_free_gb=kw.get("min_free_gb"))
        with mock.patch.dict(os.environ, clear=False):
            os.environ.pop("PBA_LAB_MIN_FREE_GB", None)
            os.environ.pop("PBA_LAB_KEEP", None)
            self.assertEqual(lr.limits(args()), (3, 10.0))
            os.environ.update(PBA_LAB_MIN_FREE_GB="25", PBA_LAB_KEEP="5")
            self.assertEqual(lr.limits(args()), (5, 25.0))
            self.assertEqual(lr.limits(args(keep=2, min_free_gb=1.5)), (2, 1.5))
            self.assertEqual(lr.limits(args(min_free_gb=0)), (5, 0))      # 0 turns the check off, on purpose
            os.environ["PBA_LAB_KEEP"] = "many"
            with self.assertRaisesRegex(ValueError, "PBA_LAB_KEEP"):
                lr.limits(args())
            os.environ["PBA_LAB_KEEP"] = "0"
            with self.assertRaisesRegex(ValueError, "at least 1"):
                lr.limits(args())

    def test_nan_infinity_and_negative_thresholds_are_refused(self):
        for bad in (float("nan"), float("inf"), float("-inf"), -1.0):
            with self.subTest(flag=bad), self.assertRaisesRegex(ValueError, "finite"):
                lr.limits(argparse.Namespace(keep=None, min_free_gb=bad))
        for bad in ("nan", "inf", "-3"):
            with self.subTest(env=bad), mock.patch.dict(os.environ, {"PBA_LAB_MIN_FREE_GB": bad}):
                with self.assertRaisesRegex(ValueError, "finite"):
                    lr.limits(argparse.Namespace(keep=None, min_free_gb=None))

    def test_checks_the_real_filesystem_without_a_mock(self):
        with tempfile.TemporaryDirectory() as tmp:
            lr.check_free_space(tmp, 0)
            with self.assertRaises(ValueError):
                lr.check_free_space(tmp, 1024 ** 3)   # a billion GiB


class Outputs(Base):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def private_output(path):
        path = Path(path)
        if path.is_symlink():
            raise ValueError("Output may not be a symlink")
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        return path.resolve()

    def arguments(self, **kw):
        parser = argparse.ArgumentParser()
        lr.add_arguments(parser, "auth")
        return parser.parse_args([f"--{key.replace('_', '-')}={value}" for key, value in kw.items()])

    def resolve(self, **kw):
        return lr.resolve_output(self.arguments(**kw), "auth", self.private_output)

    def test_default_output_and_key_are_the_root(self):
        output, key_directory = self.resolve()
        self.assertEqual(output, (self.home / ".phone-based-agent-android-lab-auth").resolve())
        self.assertEqual(key_directory, output)

    def test_a_stream_builds_into_streams_name_and_signs_with_the_roots_key(self):
        root = self.home / ".phone-based-agent-android-lab-auth"
        root.mkdir(mode=0o700)
        (root / lr.KEYSTORE).write_bytes(b"root key")
        output, key_directory = self.resolve(stream="retention-test")
        self.assertEqual(output, (root / "streams" / "retention-test").resolve())
        self.assertEqual(key_directory, root.resolve())
        self.assertEqual((key_directory / lr.KEYSTORE).read_bytes(), b"root key")
        self.assertFalse((output / lr.KEYSTORE).exists())
        self.assertEqual(oct((root / "streams").stat().st_mode & 0o777), "0o700")
        self.assertTrue(lr.is_managed(output, self.home))

    def test_a_stream_name_is_checked(self):
        for bad in ("../x", "a/b", ".hidden", "x" * 65, "a b", "-x"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "--stream NAME"):
                lr.resolve_output(argparse.Namespace(output=None, stream=bad, keep=None, min_free_gb=None),
                                  "auth", self.private_output)

    def test_stream_and_output_together_are_refused(self):
        with self.assertRaisesRegex(ValueError, "cannot be combined"):
            self.resolve(stream="x", output=str(self.tmp / "o"))

    def test_a_per_build_output_beside_or_inside_a_lab_root_is_refused(self):
        for bad in (".phone-based-agent-android-lab-auth-R", ".phone-based-agent-android-lab-merge",
                    ".phone-based-agent-android-lab-tools", ".phone-based-agent-android-lab-auth/streams/x",
                    ".phone-based-agent-android-lab-auth/run-x"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "--stream"):
                self.resolve(output=str(self.home / bad))
        self.assertFalse((self.home / ".phone-based-agent-android-lab-auth-R").exists())

    def test_the_guard_compares_real_paths(self):
        (self.home / "child").mkdir()
        alias = self.tmp / "alias-home"
        alias.symlink_to(self.home, target_is_directory=True)
        for bad in (self.home / "child" / ".." / ".phone-based-agent-android-lab-auth-R",
                    alias / ".phone-based-agent-android-lab-auth-R",
                    self.home / "child" / ".." / ".phone-based-agent-android-lab-auth" / "streams" / "x"):
            with self.subTest(bad=str(bad)), self.assertRaisesRegex(ValueError, "--stream"):
                self.resolve(output=str(bad))
        root = self.home / ".phone-based-agent-android-lab-auth"
        root.mkdir(mode=0o700)
        self.assertEqual(self.resolve(output=str(self.home / "child" / ".." / root.name))[0], root.resolve())
        ok = self.resolve(output=str(root / ".." / "Documents2"))[0]      # outside the root: allowed (was wrongly refused)
        self.assertEqual(ok, (self.home / "Documents2").resolve())

    def test_a_symlinked_home_is_compared_by_its_real_path(self):
        alias = self.tmp / "alias-home"
        alias.symlink_to(self.home, target_is_directory=True)
        with mock.patch.dict(os.environ, {"HOME": str(alias)}):
            for bad in (self.home / ".phone-based-agent-android-lab-auth-R", alias / ".phone-based-agent-android-lab-x"):
                with self.subTest(bad=str(bad)), self.assertRaisesRegex(ValueError, "--stream"):
                    self.resolve(output=str(bad))

    def test_a_final_symlink_output_is_refused(self):
        target = self.tmp / "target"
        target.mkdir(mode=0o700)
        link = self.tmp / "link"
        link.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.resolve(output=str(link))

    def test_the_harness_cache_is_never_an_output(self):
        cache = self.home / lr.CACHE_NAME
        cache.mkdir(mode=0o700)
        (self.home / "via").symlink_to(cache, target_is_directory=True)
        for bad in (cache, cache / "sub", self.home / "x" / ".." / lr.CACHE_NAME, self.home / "via" / "sub"):
            with self.subTest(bad=str(bad)), self.assertRaisesRegex(ValueError, "harness cache"):
                self.resolve(output=str(bad))
        self.assertEqual(list(cache.iterdir()), [])

    def test_a_new_or_empty_explicit_output_is_marked_and_pruned_an_existing_one_is_not(self):
        fresh = self.resolve(output=str(self.tmp / "fresh"))[0]
        self.assertTrue(lr.is_managed(fresh, self.home))
        empty = self.tmp / "empty"
        empty.mkdir(mode=0o700)
        self.assertTrue(lr.is_managed(self.resolve(output=str(empty))[0], self.home))
        used = self.tmp / "used"
        used.mkdir(mode=0o700)
        (used / "notes.txt").write_text("mine")
        make_run(used, name(1))
        output = self.resolve(output=str(used))[0]
        self.assertFalse(lr.is_managed(output, self.home))
        self.assertEqual(lr.plan(output, 1, now=NOW, home=self.home, warn=lambda m: None), [])


class BuildScripts(unittest.TestCase):
    """The four build.py scripts, run as the user runs them (no source reading): they start with the shared module and
    offer the shared flags."""
    SCRIPTS = ("android-auth-lab", "android-tools-lab", "android-pi-node-probe", "android-omp-probe")

    def test_help_lists_the_four_shared_flags_with_an_empty_home(self):
        with tempfile.TemporaryDirectory() as home:
            for lab in self.SCRIPTS:
                with self.subTest(lab=lab):
                    done = subprocess.run([sys.executable, str(LAB / lab / "build.py"), "--help"], capture_output=True,
                                          text=True, env={**os.environ, "HOME": home, "PYTHONDONTWRITEBYTECODE": "1"},
                                          timeout=60)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    for flag in ("--output", "--stream", "--keep", "--keep-pinned", "--min-free-gb"):
                        self.assertIn(flag, done.stdout)

    def test_a_build_refuses_a_per_stream_output_before_doing_anything(self):
        with tempfile.TemporaryDirectory() as home:
            bad = Path(home) / (lr.ROOT_PREFIX + "auth-R")
            for lab in ("android-tools-lab",):
                done = subprocess.run([sys.executable, str(LAB / lab / "build.py"), "--output", str(bad)],
                                      capture_output=True, text=True, timeout=60,
                                      env={**os.environ, "HOME": home, "PYTHONDONTWRITEBYTECODE": "1"})
                self.assertNotEqual(done.returncode, 0)
                self.assertFalse(bad.exists())


if __name__ == "__main__":
    unittest.main()
