"""Tests for lab/clean.py on a fake HOME in a temporary directory (the real home is never read or written).

Run: python3 -m unittest discover -s lab/tests
"""
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

LAB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAB))
sys.path.insert(0, str(LAB / "android-lab-common"))
import clean  # noqa: E402

TREES = [("/work/phone-based-agent", "main"), ("/work/pba-wt/retention", "lab/build-retention")]


def run_name(day, digit="a"):
    return f"run-202610{day:02d}T000000Z-{digit * 12}"


def tree(root):
    """Every path under root with its size, symlinks not followed."""
    found = {}
    for current, directories, files in os.walk(root):
        for item in directories + files:
            path = Path(current, item)
            found[str(path.relative_to(root))] = path.lstat().st_size if not path.is_dir() else -1
    return found


class CleanTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="clean-test-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.root = self.home / ".phone-based-agent-android-lab-auth"
        self.root.mkdir()
        (self.root / "lab-debug.keystore").write_bytes(b"key")
        (self.root / "results").mkdir()
        (self.root / "results" / "suite.jsonl").write_text("{}\n")
        for day in range(1, 7):                      # six runs: three must go
            self.make_run(self.root, run_name(day))
        self.make_run(self.root, run_name(7), apk=False)        # failed run: goes
        self.make_run(self.root, run_name(8), keep=True)         # evidence: stays
        stream = self.root / "streams" / "retention-test"
        stream.mkdir(parents=True)
        for day in range(1, 6):
            self.make_run(stream, run_name(day, "b"))
        self.legacy = self.home / ".phone-based-agent-android-lab-auth-R"
        self.legacy.mkdir()
        (self.legacy / "lab-debug.keystore").write_bytes(b"old key")
        for day in range(1, 5):
            self.make_run(self.legacy, run_name(day, "c"))
        self.sdk = self.home / ".phone-based-agent-android-lab-fgsprobe"
        (self.sdk / "sdk" / "system-images" / "android-34").mkdir(parents=True)
        (self.sdk / "sdk" / "system-images" / "android-34" / "system.img").write_bytes(b"i" * 5000)
        (self.sdk / "run-20261001T000000Z-dddddddddddd").mkdir()   # even a run-shaped directory in an SDK root: policy applies
        self.cache = self.home / ".claude" / "jobs" / "abc" / "tmp" / "home2" / ".phone-agent-harness-cache"
        self.cache.mkdir(parents=True)
        (self.cache / "blob").write_bytes(b"c" * 4000)
        self.real_cache = self.home / ".phone-agent-harness-cache"
        self.real_cache.mkdir()
        (self.real_cache / "blob").write_bytes(b"real")
        self.output = []

    @staticmethod
    def make_run(root, name, apk=True, keep=False):
        path = Path(root) / name
        path.mkdir()
        (path / "build-provenance.json").write_text("{}")
        if apk:
            (path / "auth-lab.apk").write_bytes(b"a" * 2000)
        if keep:
            (path / "KEEP").write_text("")

    def report(self, apply):
        self.output = []
        return clean.report(self.home, 3, apply, TREES, write=self.output.append)

    def test_a_dry_run_deletes_nothing(self):
        before = tree(self.home)
        total = self.report(apply=False)
        self.assertEqual(tree(self.home), before)
        self.assertGreater(total, 0)
        text = "\n".join(self.output)
        self.assertIn("would delete " + run_name(1), text)
        self.assertNotIn("deleted " + run_name(1), text.replace("would delete", ""))

    def test_apply_skips_a_directory_whose_prune_lock_is_held_by_a_build_or_another_cleaner(self):
        import fcntl
        fd = os.open(self.root / clean.lr.PRUNE_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.report(apply=True)
        self.assertEqual(len(list(self.root.glob("run-*"))), 8, "nothing in the locked root was deleted")
        self.assertIn("another prune", "\n".join(self.output))
        self.assertEqual(len(list((self.root / "streams" / "retention-test").glob("run-*"))), 3, "other directories were pruned")

    def test_the_command_line_defaults_to_a_dry_run(self):
        before = tree(self.home)
        done = subprocess.run([sys.executable, str(LAB / "clean.py")], env={**os.environ, "HOME": str(self.home)},
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("DRY RUN", done.stdout)
        self.assertIn("would delete", done.stdout)
        self.assertEqual(tree(self.home), before)

    def test_apply_prunes_the_root_every_stream_and_legacy_directories_only(self):
        self.report(apply=True)
        self.assertEqual(sorted(p.name for p in self.root.glob("run-*")), [run_name(4), run_name(5), run_name(6), run_name(8)])
        self.assertEqual(sorted(p.name for p in (self.root / "streams" / "retention-test").glob("run-*")),
                         [run_name(3, "b"), run_name(4, "b"), run_name(5, "b")])
        self.assertTrue((self.root / "streams" / "retention-test" / clean.lr.PRUNE_LOCK).exists(), "apply took the prune lock")
        self.assertEqual(sorted(p.name for p in self.legacy.glob("run-*")), [run_name(2, "c"), run_name(3, "c"), run_name(4, "c")])
        self.assertTrue(self.legacy.exists(), "a legacy directory is flagged, never deleted")

    def test_apply_never_touches_keystores_results_sdk_roots_or_caches(self):
        self.report(apply=True)
        self.assertEqual((self.root / "lab-debug.keystore").read_bytes(), b"key")
        self.assertEqual((self.legacy / "lab-debug.keystore").read_bytes(), b"old key")
        self.assertEqual((self.root / "results" / "suite.jsonl").read_text(), "{}\n")
        self.assertTrue((self.root / run_name(8) / "auth-lab.apk").exists())
        self.assertTrue((self.sdk / "sdk" / "system-images" / "android-34" / "system.img").exists())
        self.assertEqual((self.cache / "blob").read_bytes(), b"c" * 4000)
        self.assertEqual((self.real_cache / "blob").read_bytes(), b"real")

    def test_the_report_names_sdk_roots_cache_copies_and_gone_worktrees(self):
        self.report(apply=False)
        text = "\n".join(self.output)
        self.assertIn("EMULATOR SDK ROOT", text)
        self.assertIn("report only, never deleted", text)
        self.assertIn(str(self.cache), text)
        self.assertIn("COPY of the harness cache", text)
        self.assertIn("no worktree or branch matches 'R'", text)                # legacy -auth-R: its worktree is gone
        self.assertNotIn("retention-test  (", "".join(l for l in self.output if "no worktree" in l))  # branch lab/build-retention exists
        self.assertIn(".phone-based-agent-android-lab-auth  (", text)

    def test_a_symlinked_lab_root_is_skipped(self):
        outside = self.home / "outside"
        outside.mkdir()
        for day in range(1, 7):                        # more eligible runs than --keep: following the link would delete 3
            self.make_run(outside, run_name(day))
        (self.home / ".phone-based-agent-android-lab-linked").symlink_to(outside, target_is_directory=True)
        self.report(apply=True)
        self.assertEqual(len(list(outside.glob("run-*"))), 6)
        self.assertIn("not a real directory, skipped", "\n".join(self.output))

    def test_a_streams_directory_that_cannot_be_listed_is_reported_and_the_walk_goes_on(self):
        locked = self.home / ".phone-based-agent-android-lab-aaa-locked"      # sorts before the root built in setUp
        (locked / "streams").mkdir(parents=True)
        real_scandir = os.scandir
        for code, text in ((errno.EACCES, "Permission denied"), (errno.ENOENT, "No such file"), (errno.EIO, "Input/output error")):
            with self.subTest(errno=code):

                def scandir(path, *a, **kw):
                    if str(path) == str(locked / "streams"):
                        raise OSError(code, os.strerror(code))
                    return real_scandir(path, *a, **kw)
                with mock.patch.object(clean.os, "scandir", scandir):
                    self.report(apply=False)
                lines = self.output
                joined = "\n".join(lines)
                self.assertIn(f"streams/: cannot be listed ({os.strerror(code)}), skipped", joined)
                self.assertIn("would delete in total", joined)
                later = joined[joined.index("cannot be listed"):]
                self.assertIn("~/.phone-based-agent-android-lab-auth", later, "a later root is still processed")
                self.assertIn("would delete run-", later)

    def test_a_symlinked_streams_directory_and_stream_are_skipped(self):
        outside = self.home / "outside-streams"
        (outside / "x").mkdir(parents=True)
        for day in range(1, 7):
            self.make_run(outside / "x", run_name(day, "e"))
        linked = self.home / ".phone-based-agent-android-lab-tools"
        (linked / "streams").mkdir(parents=True)
        (linked / "streams" / "viasymlink").symlink_to(outside / "x", target_is_directory=True)
        (self.home / ".phone-based-agent-android-lab-pi").mkdir()
        (self.home / ".phone-based-agent-android-lab-pi" / "streams").symlink_to(outside, target_is_directory=True)
        self.report(apply=True)
        self.assertEqual(len(list((outside / "x").glob("run-*"))), 6)

    def test_a_malformed_run_name_in_one_root_does_not_stop_the_walk_or_the_summary(self):
        weird = self.home / ".phone-based-agent-android-lab-zzz-last"
        weird.mkdir()
        (weird / "run-99999999T999999Z-aaaaaaaaaaaa").mkdir()
        self.report(apply=True)
        text = "\n".join(self.output)
        self.assertIn("is not a date", text)
        self.assertIn("deleted in total:", text)
        self.assertFalse((self.root / run_name(1)).exists())             # roots before it were pruned
        self.assertTrue((weird / "run-99999999T999999Z-aaaaaaaaaaaa").exists())

    def test_a_run_pinned_or_building_after_the_plan_is_reported_as_kept(self):
        target = self.root / run_name(1)
        original = clean.lr.apply

        def pin_then_apply(actions, *args, **kwargs):
            (target / "KEEP").write_text("")
            return original(actions, *args, **kwargs)
        with mock.patch.object(clean.lr, "apply", side_effect=pin_then_apply):
            self.report(apply=True)
        self.assertTrue((target / "auth-lab.apk").exists())
        self.assertIn("kept " + run_name(1), "\n".join(self.output))

    def test_the_cache_copy_hint_says_reflink_always_never_a_symlink(self):
        self.report(apply=False)
        text = "\n".join(self.output)
        self.assertIn("--reflink=always", text)
        self.assertNotIn("symlink the cache", text)
        self.assertNotIn("reflink=auto", text)

    def test_worktree_matching_uses_words_of_the_directory_and_branch(self):
        self.assertTrue(clean.worktree_matches("retention-test", TREES))
        self.assertTrue(clean.worktree_matches("retention", TREES))
        self.assertFalse(clean.worktree_matches("R", TREES))
        self.assertFalse(clean.worktree_matches("merge", TREES))

    def test_classify(self):
        prefix = ".phone-based-agent-android-lab-"
        self.assertEqual(clean.classify(prefix + "auth"), ("root", "auth"))
        self.assertEqual(clean.classify(prefix + "auth-R"), ("legacy", "R"))
        self.assertEqual(clean.classify(prefix + "tools2"), ("legacy", "2"))
        self.assertEqual(clean.classify(prefix + "fgsprobe"), ("other", ""))
        self.assertEqual(clean.classify(prefix + "google-arm64"), ("other", ""))


def git(directory, *words):
    """git in a throwaway repository: fixed identity, no signing, no hooks."""
    done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                           "-c", "core.hooksPath=/dev/null", "-C", str(directory), *words], capture_output=True, text=True,
                          timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def sha(data):
    return hashlib.sha256(data).hexdigest()


class FeatureBase(unittest.TestCase):
    """A fake HOME with one lab root; every test names what it adds."""

    def setUp(self):
        self.home = Path(os.path.realpath(tempfile.mkdtemp(prefix="clean-features-")))
        self.addCleanup(shutil.rmtree, self.home, True)
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("PBA_LAB_KEEP_PINNED", None)
        os.environ.pop("ANDROID_AVD_HOME", None)
        self.root = self.home / ".phone-based-agent-android-lab-auth"
        self.root.mkdir()
        (self.root / "lab-debug.keystore").write_bytes(b"key")
        (self.root / "results").mkdir()
        (self.root / "results" / "suite.jsonl").write_text("{}\n")
        self.output = []
        self.now = time.time()

    make_run = staticmethod(CleanTest.make_run)

    def report(self, apply, trees=(), keep_pinned=None, streams=False, harness_cache=False, branches=frozenset(), **kw):
        self.output = []
        return clean.report(self.home, 3, apply, None if trees is None else list(trees), write=self.output.append,
                            keep_pinned=keep_pinned, streams=streams,
                            harness_cache=harness_cache, branches=set(branches) if branches is not None else None,
                            now=self.now, **kw)

    @property
    def text(self):
        return "\n".join(self.output)

    def stream(self, name, record="default", age_days=10, runs=2):
        """<root>/streams/NAME with `runs` runs whose mtime is `age_days` old, and a .stream.json (record: a dict, None for
        none, "default": worktree /gone/wt on branch gone/branch)."""
        stream = self.root / "streams" / name
        stream.mkdir(parents=True, exist_ok=True)
        if record == "default":
            record = {"stream": name, "worktree": "/gone/wt", "branch": "gone/branch", "recorded_utc": "2026-10-01T00:00:00Z"}
        if record is not None:
            (stream / ".stream.json").write_text(json.dumps(record))
        for day in range(1, runs + 1):
            self.make_run(stream, run_name(day, "b"))
        self.age(stream, age_days)
        return stream

    def age(self, stream, days=10):
        """Give every run of the stream the mtime it had `days` ago (adding a file to a run changes its mtime)."""
        for run in stream.glob("run-*"):
            os.utime(run, (self.now - days * 86400,) * 2)


class PinnedRuns(FeatureBase):
    def pins(self, count=5, directory=None):
        directory = directory or self.root
        for day in range(1, count + 1):
            self.make_run(directory, run_name(day), keep=True)
        return [directory / run_name(day) for day in range(1, count + 1)]

    def test_every_pinned_run_is_listed_with_its_size_and_the_ones_past_the_limit_are_marked(self):
        self.pins()
        self.report(apply=False)
        text = self.text
        for day in (4, 5):
            self.assertRegex(text, rf"pinned {run_name(day)}  \([^)]+\): kept \(one of the newest 2\)")
        for day in (1, 2, 3):
            self.assertRegex(text, rf"pinned {run_name(day)}  \([^)]+\): past the limit of 2")
            self.assertIn(f"would delete {run_name(day)}: pinned past the --keep-pinned limit (2)", text)
        self.assertNotIn("would delete " + run_name(5), text)

    def test_a_dry_run_deletes_no_pin(self):
        runs = self.pins()
        before = tree(self.home)
        self.report(apply=False)
        self.assertEqual(tree(self.home), before)
        self.assertTrue(all((run / "KEEP").exists() for run in runs))

    def test_apply_deletes_the_pins_past_the_limit_and_keeps_the_newest_two(self):
        self.pins()
        self.report(apply=True)
        self.assertEqual(sorted(p.name for p in self.root.glob("run-*")), [run_name(4), run_name(5)])
        self.assertIn("deleted " + run_name(1) + ": pinned past the --keep-pinned limit (2)", self.text)
        self.assertEqual((self.root / "lab-debug.keystore").read_bytes(), b"key")
        self.assertEqual((self.root / "results" / "suite.jsonl").read_text(), "{}\n")

    def test_the_pin_cap_applies_in_every_stream_too_and_the_limit_is_a_parameter(self):
        stream = self.stream("busy", runs=0)
        self.pins(count=4, directory=stream)
        self.report(apply=True, keep_pinned=3)
        self.assertEqual(sorted(p.name for p in stream.glob("run-*")), [run_name(2), run_name(3), run_name(4)])

    def test_the_limit_comes_from_the_environment_when_no_parameter_is_given(self):
        self.pins()
        os.environ["PBA_LAB_KEEP_PINNED"] = "4"
        self.report(apply=True)
        self.assertEqual(len(list(self.root.glob("run-*"))), 4)

    def test_the_command_line_flag_and_variable_are_honored_and_checked(self):
        self.pins()
        env = {**os.environ, "HOME": str(self.home)}
        flagged = subprocess.run([sys.executable, str(LAB / "clean.py"), "--keep-pinned", "1"], env=env, capture_output=True,
                                 text=True, timeout=120)
        self.assertEqual(flagged.returncode, 0, flagged.stderr)
        self.assertIn("newest 1 pinned runs per directory", flagged.stdout)
        self.assertEqual(len(list(self.root.glob("run-*"))), 5, "a dry run")
        for day in (1, 2, 3, 4):
            self.assertIn(f"would delete {run_name(day)}: pinned past the --keep-pinned limit (1)", flagged.stdout)
        from_env = subprocess.run([sys.executable, str(LAB / "clean.py")], env={**env, "PBA_LAB_KEEP_PINNED": "3"},
                                  capture_output=True, text=True, timeout=120)
        self.assertIn("newest 3 pinned runs per directory", from_env.stdout)
        for bad in (["--keep-pinned", "-1"], ["--keep-pinned", "x"]):
            refused = subprocess.run([sys.executable, str(LAB / "clean.py"), *bad], env=env, capture_output=True, text=True,
                                     timeout=120)
            self.assertEqual(refused.returncode, 2, bad)
        bad_env = subprocess.run([sys.executable, str(LAB / "clean.py")], env={**env, "PBA_LAB_KEEP_PINNED": "lots"},
                                 capture_output=True, text=True, timeout=120)
        self.assertEqual(bad_env.returncode, 2)
        self.assertIn("PBA_LAB_KEEP_PINNED", bad_env.stderr)


class DeadStreams(FeatureBase):
    """A stream is deleted only with --apply --streams, and only when it has a .stream.json, its worktree is not in
    `git worktree list`, its branch is no local or remote branch and its newest run is over 3 days old."""

    def test_a_stream_whose_worktree_still_exists_is_kept(self):
        stream = self.stream("alive")
        self.report(apply=True, streams=True, trees=[("/gone/wt", "gone/branch")])
        self.assertTrue((stream / run_name(1, "b")).exists())
        self.assertIn("stream alive: worktree /gone/wt exists", self.text)

    def test_a_stream_whose_branch_still_exists_is_kept_local_or_remote(self):
        stream = self.stream("alive")
        self.report(apply=True, streams=True, branches={"gone/branch"})
        self.assertTrue((stream / run_name(1, "b")).exists())
        self.assertIn("branch gone/branch exists", self.text)

    def test_branch_names_come_from_local_and_remote_refs(self):
        repo = self.home / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        git(repo, "commit", "-q", "--allow-empty", "-m", "one")
        git(repo, "branch", "feature/local")
        git(repo, "update-ref", "refs/remotes/origin/feature/remote", "HEAD")
        self.assertTrue({"main", "feature/local", "feature/remote"} <= clean.git_branches(repo))

    def test_a_stream_whose_worktree_and_branch_are_gone_but_whose_newest_run_is_recent_is_kept(self):
        stream = self.stream("recent", age_days=1)
        os.utime(stream / run_name(1, "b"), (self.now - 30 * 86400,) * 2)        # an old run does not count: the newest does
        self.report(apply=True, streams=True)
        self.assertTrue((stream / run_name(2, "b")).exists())
        self.assertRegex(self.text, r"stream recent: .*newest run is only 1\.0 days old")

    def test_a_stream_whose_worktree_and_branch_are_gone_and_whose_newest_run_is_old_is_deleted(self):
        stream = self.stream("finished", age_days=10)
        other = self.stream("alive", age_days=10, record={"stream": "alive", "worktree": "/live/wt", "branch": "live/b"})
        self.report(apply=True, streams=True, trees=[("/live/wt", "live/b")])
        self.assertFalse(stream.exists())
        self.assertTrue(other.exists(), "another stream is untouched")
        self.assertIn("deleted the dead stream streams/finished", self.text)
        self.assertEqual((self.root / "lab-debug.keystore").read_bytes(), b"key")
        self.assertEqual((self.root / "results" / "suite.jsonl").read_text(), "{}\n")

    def test_a_detached_head_record_counts_only_its_worktree(self):
        stream = self.stream("detached", record={"stream": "detached", "worktree": "/gone/wt", "branch": "HEAD"})
        self.report(apply=True, streams=True, branches={"HEAD", "main"})
        self.assertFalse(stream.exists())

    def test_without_the_streams_flag_a_dead_stream_is_reported_and_kept_even_with_apply(self):
        stream = self.stream("finished")
        self.report(apply=True)
        self.assertTrue((stream / run_name(1, "b")).exists())
        self.assertIn("DEAD STREAM streams/finished", self.text)
        self.assertIn("`--apply --streams` would delete", self.text)

    def test_a_dry_run_reports_a_dead_stream_and_deletes_nothing_even_with_the_flag(self):
        stream = self.stream("finished")
        before = tree(self.home)
        self.report(apply=False, streams=True)
        self.assertEqual(tree(self.home), before)
        self.assertTrue(stream.exists())
        self.assertIn("DEAD STREAM streams/finished", self.text)

    def test_a_stream_without_a_record_is_never_deleted_however_old(self):
        stream = self.stream("norecord", record=None, age_days=400)
        self.report(apply=True, streams=True, trees=[("/work/pba-wt/other", "other")])
        self.assertTrue((stream / run_name(1, "b")).exists())
        self.assertIn("no .stream.json", self.text)
        self.assertIn("delete the stream directory by hand", self.text)

    def test_a_record_with_no_usable_branch_is_unknown_ownership_never_deleted(self):
        """git failed for the branch when the record was written (the worktree query worked): the branch may still exist."""
        base = {"stream": "x", "worktree": "/gone/wt", "recorded_utc": "2026-10-01T00:00:00Z"}
        cases = {"missing": base, "empty": {**base, "branch": ""}, "null": {**base, "branch": None},
                 "number": {**base, "branch": 5}, "list": {**base, "branch": ["gone/branch"]}}
        for label, record in cases.items():
            with self.subTest(label):
                stream = self.stream(label, record=record, age_days=400)
                self.report(apply=True, streams=True)
                self.assertTrue((stream / run_name(1, "b")).exists())
                self.assertIn("stream unknown: its .stream.json records no branch", self.text)
                self.assertNotIn("DEAD STREAM", self.text)
                self.assertNotIn("deleted the dead stream", self.text)

    def test_an_unusable_record_or_unanswered_git_judges_nothing(self):
        cases = {"empty": {"stream": "x", "worktree": "", "branch": "b"}, "typed": {"worktree": 5, "branch": ["x"]}}
        for label, record in cases.items():
            with self.subTest(label):
                stream = self.stream(label, record=record)
                self.report(apply=True, streams=True)
                self.assertTrue(stream.exists())
        stream = self.stream("nogit")
        self.report(apply=True, streams=True, branches=None)
        self.assertTrue(stream.exists())
        self.assertIn("git cannot list worktrees or branches", self.text)
        self.report(apply=True, streams=True, trees=None)
        self.assertTrue(stream.exists())

    def test_results_and_the_keystore_inside_a_dead_stream_survive_and_the_rest_goes(self):
        stream = self.stream("finished")
        (stream / "results").mkdir()
        (stream / "results" / "suite.jsonl").write_text("{}\n")
        (stream / "lab-debug.keystore").write_bytes(b"stream key")
        (stream / run_name(1, "b") / "results").mkdir()
        (stream / run_name(1, "b") / "results" / "nested.jsonl").write_text("n")
        self.age(stream)
        self.report(apply=True, streams=True)
        self.assertEqual((stream / "results" / "suite.jsonl").read_text(), "{}\n")
        self.assertEqual((stream / "lab-debug.keystore").read_bytes(), b"stream key")
        self.assertEqual((stream / run_name(1, "b") / "results" / "nested.jsonl").read_text(), "n")
        self.assertTrue((stream / run_name(1, "b") / "auth-lab.apk").exists(), "a run holding results/ stays whole")
        self.assertFalse((stream / run_name(2, "b")).exists())
        self.assertIn("emptied the dead stream streams/finished except what stays", self.text)
        self.assertIn("kept results: protected", self.text)
        self.assertEqual((self.root / "results" / "suite.jsonl").read_text(), "{}\n")

    def test_a_dry_run_does_not_count_a_run_holding_results_as_deletable(self):
        """The dry run must promise what --apply does: a run with results/ inside is never deleted."""
        for day in range(1, 5):
            self.make_run(self.root, run_name(day))
        (self.root / run_name(1) / "results").mkdir()
        (self.root / run_name(1) / "results" / "suite.jsonl").write_text("{}\n")
        (self.root / run_name(1) / "big.bin").write_bytes(b"x" * 5_000_000)
        before = tree(self.home)
        total = self.report(apply=False)
        self.assertEqual(tree(self.home), before)
        self.assertLess(total, 1_000_000, "the 5 MB run is not counted")
        self.assertNotIn("would delete " + run_name(1), self.text)
        self.assertRegex(self.text, rf"warning: keeping {run_name(1)}: holds results/ or a signing key")
        self.report(apply=True)
        self.assertTrue((self.root / run_name(1) / "results" / "suite.jsonl").exists())

    def test_a_dry_run_with_results_inside_lists_what_stays(self):
        stream = self.stream("finished")
        (stream / "results").mkdir()
        (stream / "results" / "suite.jsonl").write_text("{}\n")
        before = tree(self.home)
        self.report(apply=False, streams=True)
        self.assertEqual(tree(self.home), before)
        self.assertIn("keep the directory for what must stay", self.text)

    def test_a_pinned_run_in_a_dead_stream_stays_when_it_is_one_of_the_newest_pins(self):
        stream = self.stream("finished", runs=1)
        (stream / run_name(1, "b") / "KEEP").write_text("")
        self.age(stream)
        self.report(apply=True, streams=True)
        self.assertTrue((stream / run_name(1, "b") / "auth-lab.apk").exists())
        self.assertIn("kept " + run_name(1, "b") + ": pinned (KEEP)", self.text)

    def test_a_worktree_path_reached_through_a_symlink_still_matches(self):
        real = self.home / "real-wt"
        real.mkdir()
        link = self.home / "link-wt"
        link.symlink_to(real, target_is_directory=True)
        stream = self.stream("viaLink", record={"stream": "viaLink", "worktree": str(link), "branch": "x"})
        self.report(apply=True, streams=True, trees=[(str(real), "x")])
        self.assertTrue(stream.exists())

    def test_the_real_git_decides_when_nothing_is_injected(self):
        repo = self.home / "wt-main"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        git(repo, "commit", "-q", "--allow-empty", "-m", "one")
        git(repo, "worktree", "add", "-q", "-b", "topic", str(self.home / "wt-topic"))
        trees = clean.worktrees(repo)
        self.assertEqual({Path(os.path.realpath(path)) for path, _ in trees},
                         {repo.resolve(), (self.home / "wt-topic").resolve()})
        alive = self.stream("alive", record={"stream": "alive", "worktree": str(self.home / "wt-topic"), "branch": "topic"})
        dead = self.stream("dead", record={"stream": "dead", "worktree": str(self.home / "wt-removed"), "branch": "removed"})
        self.report(apply=True, streams=True, trees=trees, branches=clean.git_branches(repo))
        self.assertTrue(alive.exists())
        self.assertFalse(dead.exists())

    def test_a_recorded_worktree_directory_that_exists_on_disk_keeps_the_stream_alive(self):
        """A separate clone with an unpushed branch is in no `git worktree list` and no branch list."""
        clone = self.home / "other-clone"
        clone.mkdir()
        stream = self.stream("clone", record={"stream": "clone", "worktree": str(clone), "branch": "unpushed"})
        self.report(apply=True, streams=True)
        self.assertTrue((stream / run_name(1, "b")).exists())
        self.assertIn("exists on disk", self.text)
        clone.rmdir()
        self.report(apply=True, streams=True)
        self.assertFalse(stream.exists())


class PbaEmulators(FeatureBase):
    def setUp(self):
        super().setUp()
        self.avd = self.home / ".android" / "avd"
        self.avd.mkdir(parents=True)
        for stem in ("pba-test", "pba-other", "Pixel_10_Pro_Fold", "mine-pba-x"):
            (self.avd / (stem + ".avd")).mkdir()
            (self.avd / (stem + ".avd") / "userdata.img").write_bytes(b"u" * 20000)
            (self.avd / (stem + ".ini")).write_text(f"path={self.avd / (stem + '.avd')}\n")

    def test_a_dry_run_lists_every_pba_emulator_with_its_size_and_deletes_nothing(self):
        before = tree(self.home)
        total = self.report(apply=False)
        self.assertEqual(tree(self.home), before)
        for stem in ("pba-test", "pba-other"):
            self.assertRegex(self.text, rf"{stem}\.avd  \([0-9.]+ KiB\): would delete the AVD directory and its \.ini")
        self.assertNotIn("Pixel_10_Pro_Fold", self.text)
        self.assertNotIn("mine-pba-x", self.text)
        self.assertGreater(total, 40000)

    def test_apply_deletes_the_pba_emulators_both_parts_and_no_other_emulator(self):
        self.report(apply=True)
        for stem in ("pba-test", "pba-other"):
            self.assertFalse((self.avd / (stem + ".avd")).exists() or (self.avd / (stem + ".ini")).exists(), stem)
        for stem in ("Pixel_10_Pro_Fold", "mine-pba-x"):
            self.assertEqual((self.avd / (stem + ".avd") / "userdata.img").read_bytes(), b"u" * 20000)
            self.assertTrue((self.avd / (stem + ".ini")).exists())
        self.assertIn("deleted", self.text)

    def test_a_symlink_is_never_followed_and_its_emulator_is_left_whole(self):
        outside = self.home / "outside"
        outside.mkdir()
        (outside / "precious.img").write_bytes(b"p")
        (self.avd / "pba-link.avd").symlink_to(outside, target_is_directory=True)
        (self.avd / "pba-link.ini").write_text("path=x\n")
        self.report(apply=True)
        self.assertEqual((outside / "precious.img").read_bytes(), b"p")
        self.assertTrue((self.avd / "pba-link.avd").is_symlink())
        self.assertTrue((self.avd / "pba-link.ini").exists())
        self.assertIn("this AVD is not touched", self.text)

    def test_a_symlink_inside_an_emulator_is_removed_as_a_link(self):
        outside = self.home / "outside"
        outside.mkdir()
        (outside / "precious.img").write_bytes(b"p")
        (self.avd / "pba-test.avd" / "sdcard").symlink_to(outside, target_is_directory=True)
        self.report(apply=True)
        self.assertEqual((outside / "precious.img").read_bytes(), b"p")
        self.assertFalse((self.avd / "pba-test.avd").exists())

    def test_an_emulator_with_a_lock_file_is_skipped(self):
        (self.avd / "pba-test.avd" / "multiinstance.lock").write_text("123")
        self.report(apply=True)
        self.assertTrue((self.avd / "pba-test.avd" / "userdata.img").exists())
        self.assertTrue((self.avd / "pba-test.ini").exists())
        self.assertFalse((self.avd / "pba-other.avd").exists(), "the others still go")
        self.assertIn("a lock file is inside", self.text)

    def _hold_lifecycle_lock(self, stem):
        """Another process holds the flock on <stem>.pba-lock (as pba_avd.py run does); returns the process."""
        lock = self.avd / (stem + ".pba-lock")
        lock.write_text("")
        holder = subprocess.Popen(
            [sys.executable, "-c", "import fcntl,sys,os\n"
             "fd=os.open(sys.argv[1],os.O_RDONLY)\nfcntl.flock(fd,fcntl.LOCK_EX)\nprint('held',flush=True)\nsys.stdin.read()",
             str(lock)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.stdin.close)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        return holder

    def test_an_emulator_whose_lifecycle_lock_another_process_holds_is_kept_in_a_dry_run_and_with_apply(self):
        self._hold_lifecycle_lock("pba-test")
        before = tree(self.avd)
        self.report(apply=False)
        self.assertIn("in use by pba_avd.py (lifecycle lock held)", self.text)
        self.assertNotRegex(self.text, r"pba-test\.avd  \(.*would delete")
        self.assertEqual(tree(self.avd), before)
        self.report(apply=True)
        self.assertIn("in use by pba_avd.py (lifecycle lock held)", self.text)
        self.assertTrue((self.avd / "pba-test.avd" / "userdata.img").exists())
        self.assertTrue((self.avd / "pba-test.ini").exists())
        self.assertTrue((self.avd / "pba-test.pba-lock").exists())
        self.assertFalse((self.avd / "pba-other.avd").exists(), "the others still go")

    def test_a_stale_lifecycle_lock_is_deleted_with_its_emulator(self):
        (self.avd / "pba-test.pba-lock").write_text("")
        self.report(apply=False)
        self.assertRegex(self.text, r"pba-test\.avd  \([0-9.]+ KiB\): would delete")
        self.assertTrue((self.avd / "pba-test.pba-lock").exists())
        self.report(apply=True)
        self.assertFalse((self.avd / "pba-test.avd").exists() or (self.avd / "pba-test.ini").exists())
        self.assertFalse((self.avd / "pba-test.pba-lock").exists())

    def _replace_lock(self):
        lock = self.avd / "pba-test.pba-lock"
        lock.rename(self.avd / "old-lock.kept")   # keeps the old inode alive, so the new file cannot reuse its number
        lock.write_text("new run")
        return lock

    def _assert_kept_with_replacement(self, lock):
        self.assertIn("in use by pba_avd.py (lifecycle lock replaced)", self.text)
        self.assertNotIn("stale", self.text)
        self.assertTrue((self.avd / "pba-test.avd" / "userdata.img").exists())
        self.assertTrue((self.avd / "pba-test.ini").exists())
        self.assertEqual(lock.read_text(), "new run")

    def test_a_lifecycle_lock_replaced_while_it_is_probed_keeps_the_emulator_and_the_new_lock(self):
        (self.avd / "pba-test.pba-lock").write_text("old")
        real_flock = clean.fcntl.flock

        def flock_then_replace(fd, how):
            real_flock(fd, how)   # the old file's flock succeeds, then a new run replaces the path
            self._replace_lock()

        with mock.patch.object(clean.fcntl, "flock", flock_then_replace):
            self.report(apply=True)
        self._assert_kept_with_replacement(self.avd / "pba-test.pba-lock")

    def test_a_lifecycle_lock_replaced_just_before_the_deletion_keeps_the_emulator_and_the_new_lock(self):
        (self.avd / "pba-test.pba-lock").write_text("old")
        with mock.patch.object(clean, "_in_use", side_effect=lambda avd: self._replace_lock() and False):
            self.report(apply=True)
        self._assert_kept_with_replacement(self.avd / "pba-test.pba-lock")

    def test_a_symlinked_lifecycle_lock_leaves_the_emulator_alone(self):
        outside = self.home / "outside-lock"
        outside.write_text("x")
        (self.avd / "pba-test.pba-lock").symlink_to(outside)
        for apply in (False, True):
            self.report(apply=apply)
            self.assertIn("pba-test.pba-lock is a symlink or not a regular file", self.text)
            self.assertTrue((self.avd / "pba-test.avd" / "userdata.img").exists())
            self.assertTrue((self.avd / "pba-test.ini").exists())
        self.assertEqual(outside.read_text(), "x")
        self.assertTrue((self.avd / "pba-test.pba-lock").is_symlink())

    def test_an_ini_without_its_directory_is_listed_and_deleted(self):
        shutil.rmtree(self.avd / "pba-other.avd")
        self.report(apply=True)
        self.assertFalse((self.avd / "pba-other.ini").exists())

    def test_no_avd_directory_is_no_problem(self):
        shutil.rmtree(self.avd)
        self.report(apply=True)
        self.assertNotIn("~/.android/avd", self.text)

    def test_only_the_names_pba_avd_py_can_make_are_deleted(self):
        namespace = {}
        exec(compile("import re\n" + next(line for line in (LAB / "pba_avd.py").read_text().splitlines()
                                         if line.startswith("NAME = ")), "pba_avd NAME", "exec"), namespace)
        for stem in ("pba-UPPER", "pba--x", "pba-a.b", "pba-x_y"):
            self.assertIsNone(namespace["NAME"].match(stem), stem)
            (self.avd / (stem + ".avd")).mkdir()
            (self.avd / (stem + ".ini")).write_text("x")
        self.assertEqual({name for name, _, _ in clean.pba_avds(self.home)}, {"pba-test", "pba-other"})
        self.report(apply=True)
        for stem in ("pba-UPPER", "pba--x", "pba-a.b", "pba-x_y"):
            self.assertTrue((self.avd / (stem + ".avd")).is_dir(), stem)

    def test_android_avd_home_is_honoured_like_pba_avd_py_does(self):
        elsewhere = self.home / "elsewhere"
        (elsewhere / "pba-env.avd").mkdir(parents=True)
        (elsewhere / "pba-env.ini").write_text("x")
        os.environ["ANDROID_AVD_HOME"] = str(elsewhere)
        self.report(apply=True)
        self.assertFalse((elsewhere / "pba-env.avd").exists() or (elsewhere / "pba-env.ini").exists())
        self.assertTrue((self.avd / "pba-test.avd").exists(), "the default directory is not the AVD home now")

    def test_a_symlinked_avd_home_is_reported_and_not_entered(self):
        real = self.home / "real-avd"
        self.avd.rename(real)
        self.avd.symlink_to(real, target_is_directory=True)
        self.report(apply=True)
        self.assertTrue((real / "pba-test.avd" / "userdata.img").exists())
        self.assertIn("is a symlink: not entered", self.text)



class UnknownBigDirectories(FeatureBase):
    def big(self, directory, name, size=30000):
        (directory / name).mkdir()
        (directory / name / "blob").write_bytes(b"z" * size)

    def test_a_hand_made_directory_over_the_threshold_is_reported_with_its_size_and_never_deleted(self):
        self.big(self.root, "l5")
        self.big(self.root, "split-experiment")
        self.big(self.root, "small", size=10)
        stream = self.stream("any", record=None)
        self.big(stream, "scratch-big")
        before = tree(self.root / "l5")
        with mock.patch.object(clean.lr, "UNKNOWN_BIG_DIR", 20000):
            self.report(apply=True)
        self.assertRegex(self.text, r"UNKNOWN DIRECTORY l5/  \([0-9.]+ KiB\)")
        self.assertIn("UNKNOWN DIRECTORY split-experiment/", self.text)
        self.assertIn("UNKNOWN DIRECTORY scratch-big/", self.text)
        self.assertNotIn("UNKNOWN DIRECTORY small/", self.text)
        self.assertEqual((self.root / "l5" / "blob").read_bytes(), b"z" * 30000)
        self.assertTrue((stream / "scratch-big" / "blob").exists())
        self.assertEqual(tree(self.root / "l5"), before)
        self.assertEqual(clean.unknown_big_dirs(self.root, threshold=20000)[0][0], "l5")

    def test_the_names_retention_knows_are_not_reported(self):
        for known in ("streams", "sdk", "results", "run-20261001T000000Z-aaaaaaaaaaaa", "verify-20261001T000000Z-bbbbbbbbbbbb",
                      ".lab-x", ".pruning-run-x", ".kept-run-x"):
            (self.root / known).mkdir(exist_ok=True)
            (self.root / known / "blob").write_bytes(b"z" * 30000)
        self.assertEqual(clean.unknown_big_dirs(self.root, threshold=20000), [])
        self.big(self.root, "mystery")
        self.assertEqual([name for name, _ in clean.unknown_big_dirs(self.root, threshold=20000)], ["mystery"])

    def test_the_default_threshold_is_500_mib_and_symlinks_are_not_followed(self):
        self.assertEqual(clean.lr.UNKNOWN_BIG_DIR, 500 * 1024 ** 2)
        outside = self.home / "outside"
        outside.mkdir()
        (outside / "blob").write_bytes(b"z" * 30000)
        (self.root / "linked").symlink_to(outside, target_is_directory=True)
        self.assertEqual(clean.unknown_big_dirs(self.root, threshold=20000), [])
        self.big(self.root, "ordinary")
        self.assertEqual(clean.unknown_big_dirs(self.root), [], "30 KB is far below 500 MiB")


class HarnessCache(FeatureBase):
    """`harnesses/NAME-VERSION` and legacy top-level directories that no inputs.lock.json pins."""

    def setUp(self):
        super().setUp()
        os.environ["GIT_CEILING_DIRECTORIES"] = str(self.home)
        self.repo = self.home / "repo"
        (self.repo / "lab" / "x").mkdir(parents=True)
        git(self.repo, "init", "-q", "-b", "main")
        lock = {"cache": "~/.phone-agent-harness-cache", "schema": 1, "links": {}, "trees": {"harnesses/treed-1.0/modules": {}},
                "files": {"harnesses/pinned-1.0/bin": sha(b"pinned"), "somewhere/else/file": sha(b"hash-pinned content")}}
        (self.repo / "lab" / "x" / "inputs.lock.json").write_text(json.dumps(lock))
        (self.repo / "lab" / "probe.py").write_text('CACHE / "probe-input"\n')
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "locks")
        self.cache = self.home / ".phone-agent-harness-cache"
        for relative, data in (("harnesses/pinned-1.0/bin", b"pinned"), ("harnesses/treed-1.0/modules/m", b"m"),
                               ("harnesses/unpinned-0.9/bin", b"old one"), ("harnesses/hashed-0.5/renamed", b"hash-pinned content"),
                               ("old-legacy/blob", b"legacy"), ("probe-input/blob", b"probe"), ("harnesses.json", b"{}")):
            path = self.cache / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.trees = clean.worktrees(self.repo)

    def report_cache(self, apply, harness_cache, **kw):
        return self.report(apply=apply, harness_cache=harness_cache, trees=self.trees, repository=self.repo, **kw)

    def alive(self):
        return {name for name in ("harnesses/pinned-1.0", "harnesses/treed-1.0", "harnesses/unpinned-0.9", "harnesses/hashed-0.5",
                                  "old-legacy", "probe-input") if (self.cache / name).is_dir()}

    def test_a_dry_run_lists_unpinned_versions_and_deletes_nothing(self):
        before = tree(self.home)
        self.report_cache(apply=False, harness_cache=True)
        self.assertEqual(tree(self.home), before)
        self.assertRegex(self.text, r"unpinned harness version harnesses/unpinned-0\.9  \(")
        self.assertRegex(self.text, r"unpinned harness version old-legacy  \(")
        self.assertNotIn("unpinned harness version harnesses/pinned-1.0", self.text)
        self.assertNotIn("unpinned harness version harnesses/treed-1.0", self.text)
        self.assertNotIn("unpinned harness version harnesses/hashed-0.5", self.text)
        self.assertIn("harnesses/hashed-0.5: pinned by the SHA-256 of renamed", self.text)
        self.assertRegex(self.text, r"probe-input  \([^)]+\): not in any inputs\.lock\.json, but .*lab/probe\.py names it; report only")

    def test_apply_without_the_flag_deletes_no_harness_version(self):
        self.report_cache(apply=True, harness_cache=False)
        self.assertEqual(len(self.alive()), 6)
        self.assertIn("`--apply --harness-cache` deletes it", self.text)

    def test_apply_with_the_flag_deletes_only_what_nothing_pins(self):
        self.report_cache(apply=True, harness_cache=True)
        self.assertEqual(self.alive(), {"harnesses/pinned-1.0", "harnesses/treed-1.0", "harnesses/hashed-0.5", "probe-input"})
        self.assertTrue((self.cache / "harnesses.json").exists(), "files are never touched")
        self.assertTrue((self.cache / "harnesses").is_dir())
        self.assertIn("deleted unpinned harness version harnesses/unpinned-0.9", self.text)

    def test_a_worktree_that_pins_a_version_keeps_it(self):
        git(self.repo, "worktree", "add", "-q", "-b", "newer", str(self.home / "wt-newer"))
        lock_path = self.home / "wt-newer" / "lab" / "x" / "inputs.lock.json"
        lock = json.loads(lock_path.read_text())
        lock["files"]["harnesses/unpinned-0.9/bin"] = sha(b"old one")
        lock["files"].pop("harnesses/pinned-1.0/bin")
        lock_path.write_text(json.dumps(lock))
        self.trees = clean.worktrees(self.repo)
        self.report_cache(apply=True, harness_cache=True)
        self.assertIn("harnesses/unpinned-0.9", self.alive())
        self.assertIn("harnesses/pinned-1.0", self.alive(), "main still pins it")
        self.assertNotIn("old-legacy", self.alive())

    def test_origin_main_pins_count_too(self):
        remote = self.home / "remote.git"
        git(self.home, "init", "-q", "--bare", "-b", "main", str(remote))
        git(self.repo, "remote", "add", "origin", str(remote))
        git(self.repo, "push", "-q", "origin", "main")
        lock_path = self.repo / "lab" / "x" / "inputs.lock.json"
        lock = json.loads(lock_path.read_text())
        lock["files"]["harnesses/unpinned-0.9/bin"] = sha(b"old one")
        lock_path.write_text(json.dumps(lock))
        git(self.repo, "commit", "-q", "-am", "pin 0.9")
        git(self.repo, "push", "-q", "origin", "main")
        git(self.repo, "reset", "-q", "--hard", "HEAD~1")        # local main is behind origin/main
        self.report_cache(apply=True, harness_cache=True)
        self.assertIn("harnesses/unpinned-0.9", self.alive())

    def test_when_git_cannot_say_nothing_is_judged_or_deleted(self):
        elsewhere = self.home / "not-a-repository"
        elsewhere.mkdir()
        self.report(apply=True, harness_cache=True, trees=[], repository=elsewhere)
        self.assertEqual(len(self.alive()), 6)
        self.assertIn("cannot tell what is pinned", self.text)

    def test_a_lock_file_with_a_broken_schema_stops_the_judgement(self):
        """Odd sections used to raise AttributeError/TypeError out of the walk instead of becoming a problem."""
        for label, lock in {"files list": {"files": ["a"]}, "trees number": {"files": {}, "trees": 5},
                            "links string": {"links": "x"}, "files null": {"files": None}}.items():
            with self.subTest(label):
                (self.repo / "lab" / "x" / "inputs.lock.json").write_text(json.dumps(lock))
                git(self.repo, "commit", "-q", "-am", f"odd {label}")
                self.report_cache(apply=True, harness_cache=True)
                self.assertEqual(len(self.alive()), 6)
                self.assertIn("cannot tell what is pinned", self.text)

    def test_an_unreadable_lock_file_stops_the_judgement(self):
        (self.repo / "lab" / "x" / "inputs.lock.json").write_text("{not json")
        git(self.repo, "commit", "-q", "-am", "broken")
        self.report_cache(apply=True, harness_cache=True)
        self.assertEqual(len(self.alive()), 6)
        self.assertIn("cannot tell what is pinned", self.text)

    def test_a_symlinked_cache_or_version_is_never_followed(self):
        outside = self.home / "outside-version"
        (outside / "bin").mkdir(parents=True)
        (outside / "bin" / "x").write_bytes(b"x")
        (self.cache / "harnesses" / "linked-9.9").symlink_to(outside, target_is_directory=True)
        self.report_cache(apply=True, harness_cache=True)
        self.assertTrue((self.cache / "harnesses" / "linked-9.9").is_symlink())
        self.assertEqual((outside / "bin" / "x").read_bytes(), b"x")
        moved = self.home / "cache-moved"
        self.cache.rename(moved)
        self.cache.symlink_to(moved, target_is_directory=True)
        self.report_cache(apply=True, harness_cache=True)
        self.assertTrue((moved / "harnesses" / "pinned-1.0").is_dir())


    def pin_on_branch(self, branch, directory):
        """A worktree on a new branch whose committed lock pins harnesses/unpinned-0.9."""
        git(self.repo, "worktree", "add", "-q", "-b", branch, str(directory))
        lock_path = directory / "lab" / "x" / "inputs.lock.json"
        lock = json.loads(lock_path.read_text())
        lock["files"]["harnesses/unpinned-0.9/bin"] = sha(b"old one")
        lock_path.write_text(json.dumps(lock))
        git(directory, "commit", "-q", "-am", "pin 0.9")

    def test_an_unlistable_worktree_set_judges_nothing_and_deletes_nothing(self):
        """`git worktree list` failing used to skip every worktree and judge on main alone."""
        self.report(apply=True, harness_cache=True, trees=None, repository=self.repo)
        self.assertEqual(len(self.alive()), 6)
        self.assertIn("cannot tell what is pinned (git worktree list failed)", self.text)
        self.assertEqual(clean.collect_pins(self.repo, None)[2], "git worktree list failed")

    def test_a_registered_worktree_whose_directory_is_gone_still_pins_through_its_branch(self):
        wt = self.home / "wt-gone"
        self.pin_on_branch("newer", wt)
        shutil.rmtree(wt)
        self.trees = clean.worktrees(self.repo)
        self.assertIn("newer", [branch for _, branch in self.trees], "git still lists it")
        self.report_cache(apply=True, harness_cache=True)
        self.assertIn("harnesses/unpinned-0.9", self.alive())
        self.assertNotIn("old-legacy", self.alive(), "the judgement still ran")

    def test_a_detached_worktree_whose_directory_is_gone_stops_the_judgement(self):
        wt = self.home / "wt-detached"
        git(self.repo, "worktree", "add", "-q", "--detach", str(wt))
        shutil.rmtree(wt)
        self.trees = clean.worktrees(self.repo)
        self.report_cache(apply=True, harness_cache=True)
        self.assertEqual(len(self.alive()), 6)
        self.assertIn("cannot tell what is pinned", self.text)

    def test_a_lock_on_a_branch_with_no_worktree_pins_too(self):
        wt = self.home / "wt-removed"
        self.pin_on_branch("orphan", wt)
        git(self.repo, "worktree", "remove", "--force", str(wt))
        self.trees = clean.worktrees(self.repo)
        self.assertEqual([branch for _, branch in self.trees], ["main"])
        self.report_cache(apply=True, harness_cache=True)
        self.assertIn("harnesses/unpinned-0.9", self.alive())

    def test_versions_named_by_the_cache_manifests_are_pinned_in_the_restage_window(self):
        """A re-stage writes new versions and harnesses.json / vibe.json before any lock is updated."""
        (self.cache / "harnesses" / "vibe-9.9").mkdir()
        (self.cache / "harnesses" / "vibe-9.9" / "x.whl").write_bytes(b"w")
        (self.cache / "harnesses" / "restaged-2.0").mkdir()
        (self.cache / "harnesses" / "restaged-2.0" / "bin").write_bytes(b"new")
        (self.cache / "harnesses" / "harnesses.json").write_text(
            json.dumps({"codex": {"files": {"codex": {"path": "restaged-2.0/bin"}}}}))
        (self.cache / "harnesses" / "vibe.json").write_text(
            json.dumps({"wheels": [{"file": str(self.cache / "harnesses" / "vibe-9.9" / "x.whl")}]}))
        self.report_cache(apply=True, harness_cache=True)
        self.assertTrue((self.cache / "harnesses" / "restaged-2.0" / "bin").exists())
        self.assertTrue((self.cache / "harnesses" / "vibe-9.9" / "x.whl").exists())
        self.assertFalse((self.cache / "harnesses" / "unpinned-0.9").exists(), "what no manifest names still goes")
        self.assertFalse((self.cache / "old-legacy").exists())

    def test_an_unreadable_manifest_stops_the_judgement(self):
        (self.cache / "harnesses" / "vibe.json").write_text("{not json")
        self.report_cache(apply=True, harness_cache=True)
        self.assertEqual(len(self.alive()), 6)
        self.assertIn("cannot tell what is pinned", self.text)

    # ---- the staging lock (stage_harnesses.py holds it from its first write until harnesses.json / vibe.json are published)

    def hold_staging_lock(self):
        """Hold <cache>/.staging.lock the way stage_harnesses.py does, until the test ends."""
        fd = os.open(self.cache / ".staging.lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.addCleanup(os.close, fd)

    def lock_is_held(self):
        """True when this process cannot take the staging lock on a new descriptor (flock conflicts per descriptor)."""
        fd = os.open(self.cache / ".staging.lock", os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(fd)
        return False

    def test_apply_with_staging_running_deletes_nothing_and_says_so(self):
        """A new version staged and not yet named by harnesses.json looks unpinned: the cleaner must not touch the cache."""
        self.hold_staging_lock()
        (self.cache / "harnesses" / "claude-9.9").mkdir()
        (self.cache / "harnesses" / "claude-9.9" / "claude").write_bytes(b"just staged")
        before = tree(self.cache)
        total = self.report_cache(apply=True, harness_cache=True)
        self.assertEqual(tree(self.cache), before)
        self.assertEqual(total, 0)
        self.assertIn("staging is running", self.text)
        self.assertIn("harness cache not judged", self.text)
        self.assertNotIn("deleted unpinned harness version", self.text)

    def test_a_dry_run_with_staging_running_does_not_judge_and_says_so(self):
        self.hold_staging_lock()
        before = tree(self.home)
        total = self.report_cache(apply=False, harness_cache=True)
        self.assertEqual(tree(self.home), before)
        self.assertEqual(total, 0)
        self.assertIn("staging is running", self.text)
        self.assertNotIn("unpinned harness version", self.text)

    def test_apply_holds_the_staging_lock_for_the_whole_judgement_and_deletion_and_lets_go_after(self):
        self.assertFalse((self.cache / ".staging.lock").exists())
        held = {}
        real_pins, real_remove = clean.collect_pins, clean._remove_directory

        def pins(*args, **kwargs):
            held["judging"] = self.lock_is_held()
            return real_pins(*args, **kwargs)

        def remove(parent, name):
            held.setdefault("deleting", []).append(self.lock_is_held())
            return real_remove(parent, name)
        with mock.patch.object(clean, "collect_pins", pins), mock.patch.object(clean, "_remove_directory", remove):
            self.report_cache(apply=True, harness_cache=True)
        self.assertTrue(held["judging"])
        self.assertEqual(held["deleting"], [True, True], "unpinned-0.9 and old-legacy")
        self.assertFalse(self.lock_is_held(), "released when the cleaner is done")
        self.assertNotIn("staging is running", self.text)

    def test_a_dry_run_makes_no_lock_file_and_an_unlockable_one_is_not_judged(self):
        self.report_cache(apply=False, harness_cache=True)
        self.assertFalse((self.cache / ".staging.lock").exists())
        (self.cache / ".staging.lock").symlink_to(self.home / "elsewhere")
        self.report_cache(apply=True, harness_cache=True)
        self.assertEqual(len(self.alive()), 6)
        self.assertIn("cannot take .staging.lock", self.text)


class NothingIsDeletedWithoutApply(FeatureBase):
    """One fake HOME with something of every kind the tool can delete: a plain run, a pin past the limit, a dead stream, a
    pba emulator and an unpinned harness version. Without --apply the whole tree stays byte for byte, flags or not."""

    def setUp(self):
        super().setUp()
        for day in range(1, 7):
            self.make_run(self.root, run_name(day))
        for day in range(11, 15):
            self.make_run(self.root, run_name(day, "c"), keep=True)
        self.stream("finished")
        avd = self.home / ".android" / "avd"
        (avd / "pba-test.avd").mkdir(parents=True)
        (avd / "pba-test.avd" / "userdata.img").write_bytes(b"u")
        (avd / "pba-test.ini").write_text("path=x\n")
        (self.home / ".phone-agent-harness-cache" / "harnesses" / "old-1.0").mkdir(parents=True)
        (self.home / ".phone-agent-harness-cache" / "harnesses" / "old-1.0" / "bin").write_bytes(b"old")
        (self.home / ".phone-agent-harness-cache" / "legacy-dir").mkdir()
        (self.home / ".phone-agent-harness-cache" / "legacy-dir" / "x").write_bytes(b"x")

    def snapshot(self):
        found = {}
        for current, directories, files in os.walk(self.home):
            for item in directories + files:
                path = Path(current, item)
                info = path.lstat()
                found[str(path.relative_to(self.home))] = (info.st_mode, info.st_size, info.st_mtime_ns,
                                                           path.read_bytes() if path.is_file() and not path.is_symlink() else None)
        return found

    def test_report_changes_nothing_with_every_flag_on(self):
        before = self.snapshot()
        total = self.report(apply=False, streams=True, harness_cache=True)
        self.assertEqual(self.snapshot(), before)
        self.assertGreater(total, 0)
        for needle in ("would delete " + run_name(1), "pinned past the --keep-pinned limit", "DEAD STREAM streams/finished",
                       "pba-test.avd", "would delete the AVD directory"):
            self.assertIn(needle, self.text)

    def test_the_command_line_without_apply_changes_nothing_with_every_flag_on(self):
        before = self.snapshot()
        env = {**os.environ, "HOME": str(self.home)}
        for flags in ([], ["--streams", "--harness-cache"], ["--keep", "1", "--keep-pinned", "0"]):
            done = subprocess.run([sys.executable, str(LAB / "clean.py"), *flags], env=env, capture_output=True, text=True,
                                  timeout=300)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("DRY RUN", done.stdout)
            self.assertEqual(self.snapshot(), before, flags)

    def test_apply_deletes_every_kind_only_where_its_flag_allows(self):
        self.report(apply=True)
        self.assertTrue((self.root / "streams" / "finished").exists(), "streams need --streams")
        self.assertTrue((self.home / ".phone-agent-harness-cache" / "harnesses" / "old-1.0").exists(), "the cache needs --harness-cache")
        self.assertFalse((self.home / ".android" / "avd" / "pba-test.avd").exists())
        self.assertEqual(sorted(p.name for p in self.root.glob("run-*"))[-2:], [run_name(13, "c"), run_name(14, "c")])


if __name__ == "__main__":
    unittest.main()
