"""Tests for scripts/batchcheck: the merge of several PRs in a scratch worktree, wscheck --all run from it, attribution of failures, cleanup.

Every repository is temporary and every remote a file:// URL of a bare repository, so nothing touches the network or the real repo. wscheck is
a stub (BATCHCHECK_WSCHECK) that records its working directory and arguments, and gh is a stub (BATCHCHECK_GH) that answers from a JSON file.

Hermetic: the module (setUpModule) and every test (setUp) point WSCHECK_LOCK at a temporary path and drop WSCHECK_LOCK_FD, so the file passes
when it runs inside a batchcheck or a `wscheck --all` that holds the real full-run lock (LockTests.test_the_tests_do_not_wait_on_the_default_lock).

Run: python3 -m unittest discover -s scripts/tests -p test_batchcheck.py
"""

import contextlib
import fcntl
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
BATCHCHECK = SCRIPTS / "batchcheck"
NESTED = "BATCHCHECK_TEST_NESTED"  # set in the child run of the lock-hermeticity test, which must not start another child
LEAKY = ("WSCHECK_LOCK_FD", "BATCHCHECK_GH", "BATCHCHECK_WSCHECK", "STUB_GATE", "STUB_EVENTS")  # what an outer run may pass in and a test must not see

_module_env = None


def setUpModule():
    global _module_env
    scratch = tempfile.mkdtemp(prefix="batchcheck-test-module-")
    _module_env = (scratch, mock.patch.dict(os.environ, {"WSCHECK_LOCK": os.path.join(scratch, "module.lock")}))
    _module_env[1].start()
    for name in LEAKY:
        os.environ.pop(name, None)


def tearDownModule():
    scratch, patcher = _module_env
    patcher.stop()
    shutil.rmtree(scratch, ignore_errors=True)


GH_STUB = '''\
import os, sys
base = os.environ["GH_STUB_DIR"]
with open(os.path.join(base, "calls.log"), "a") as out:
    out.write(" ".join(sys.argv[1:]) + "\\n")
if sys.argv[1:3] != ["pr", "view"]:
    sys.exit(64)
path = os.path.join(base, sys.argv[3] + ".json")
if not os.path.exists(path):
    sys.stderr.write("GraphQL: Could not resolve to a PullRequest with the number of %s.\\n" % sys.argv[3])
    sys.exit(1)
with open(path) as src:
    sys.stdout.write(src.read())
'''

STUB = '''\
import fcntl, json, os, subprocess, sys, time
name = os.environ.get("STUB_NAME", "stub")
events = os.environ.get("STUB_EVENTS")
if events:
    with open(events, "a") as out:
        out.write("start %s\\n" % name)
gate = os.environ.get("STUB_GATE")
if gate:
    deadline = time.time() + 60
    while not os.path.exists(gate) and time.time() < deadline:
        time.sleep(0.05)
listing = sorted(os.listdir("."))
tools = {n: open("scripts/%s_tool.py" % n).read() for n in ("a", "b")}
merges = subprocess.run(["git", "log", "--merges", "--reverse", "--format=%s"], capture_output=True, text=True).stdout.splitlines()
lock = {"fd": os.environ.get("WSCHECK_LOCK_FD")}
if lock["fd"]:
    st, ls = os.fstat(int(lock["fd"])), os.stat(os.environ["WSCHECK_LOCK"])
    lock["same_file"] = (st.st_dev, st.st_ino) == (ls.st_dev, ls.st_ino)
    try:
        fcntl.flock(int(lock["fd"]), fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock["own_flock"] = True
    except OSError:
        lock["own_flock"] = False
other = os.open(os.environ["WSCHECK_LOCK"], os.O_RDWR)
try:
    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
    lock["other_can_lock"] = True
except OSError:
    lock["other_can_lock"] = False
os.close(other)
with open(os.environ["STUB_RECORD"], "w") as out:
    json.dump({"cwd": os.getcwd(), "argv": sys.argv[1:], "files": listing, "tools": tools, "merges": merges, "lock": lock}, out)
if events:
    with open(events, "a") as out:
        out.write("end %s\\n" % name)
sys.stdout.write(os.environ.get("STUB_OUT", ""))
sys.exit(int(os.environ.get("STUB_RC", "0")))
'''

MAPPING = {
    "fallback_ws": "all",
    "test_files": ["scripts/tests/test_*.py"],
    "rules": [
        {"name": "a-tool", "paths": ["scripts/a_tool.py"], "ws": ["scripts/tests/test_a.py"]},
        {"name": "b-tool", "paths": ["scripts/b_tool.py"], "ws": ["scripts/tests/test_b.py::Slow"]},
        {"name": "docs", "paths": ["*.md", "shared.txt"], "ws": []},
    ],
}


def load_batchcheck():
    loader = importlib.machinery.SourceFileLoader("batchcheck", str(BATCHCHECK))
    spec = importlib.util.spec_from_loader("batchcheck", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class BatchCheckCase(unittest.TestCase):
    def setUp(self):
        self.bc = load_batchcheck()
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="batchcheck-test-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.lock = self.dir / "full-run.lock"
        patcher = mock.patch.dict(os.environ, {"WSCHECK_LOCK": str(self.lock)})  # a lock of this test, whatever the outer run holds
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in LEAKY:
            os.environ.pop(name, None)
        self.env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "LC_ALL": "C"}
        self.origin = self.dir / "origin.git"
        self.seed = self.dir / "seed"
        self.work = self.dir / "work"
        self.root = self.dir / "root"
        self.record = self.dir / "record.json"
        self.stub = self.dir / "stub_wscheck.py"
        self.stub.write_text(STUB)
        self.gh_dir = self.dir / "gh"
        self.gh_dir.mkdir()
        self.gh_stub = self.dir / "stub_gh.py"
        self.gh_stub.write_text(GH_STUB)
        self.git("init", "--bare", "--initial-branch=main", str(self.origin), cwd=self.dir)
        self.git("init", "--initial-branch=main", str(self.seed), cwd=self.dir)
        self.git("remote", "add", "origin", self.origin.as_uri(), cwd=self.seed)
        self.write(self.seed, "scripts/testplan.py", (SCRIPTS / "testplan.py").read_text())
        self.write(self.seed, "scripts/test_mapping.json", json.dumps(MAPPING))
        self.write(self.seed, "scripts/a_tool.py", "a = 0\n")
        self.write(self.seed, "scripts/b_tool.py", "b = 0\n")
        self.write(self.seed, "shared.txt", "one\ntwo\nthree\n")
        self.commit(self.seed, "base")
        self.git("push", "--quiet", "origin", "main", cwd=self.seed)
        # feat-a and feat-b touch separate files; feat-c edits the line of shared.txt that feat-a edits; feat-d touches a path no rule knows
        self.branch("feat-a", {"scripts/a_tool.py": "a = 1\n", "shared.txt": "ONE\ntwo\nthree\n"})
        self.branch("feat-b", {"scripts/b_tool.py": "b = 1\n"})
        self.branch("feat-c", {"shared.txt": "uno\ntwo\nthree\n"})
        self.branch("feat-d", {"mystery.bin": "x\n"})
        self.git("clone", "--quiet", self.origin.as_uri(), str(self.work), cwd=self.dir)
        self.main_before = self.git("rev-parse", "HEAD", cwd=self.work).stdout.strip()

    def git(self, *args, cwd, check=True):
        done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=self.env)
        if check and done.returncode != 0:
            self.fail(f"git {' '.join(args)}: {done.stderr}")
        return done

    def advance(self, name, files):
        """Add a commit to the remote branch `name` (it moves)."""
        self.git("checkout", "--quiet", name, cwd=self.seed)
        for rel, text in files.items():
            self.write(self.seed, rel, text)
        self.commit(self.seed, f"{name}: moved")
        self.git("push", "--quiet", "origin", name, cwd=self.seed)
        self.git("checkout", "--quiet", "main", cwd=self.seed)
        return self.git("rev-parse", name, cwd=self.seed).stdout.strip()

    @staticmethod
    def write(repo, rel, text):
        path = pathlib.Path(repo) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, repo, message):
        self.git("add", "-A", cwd=repo)
        self.git("commit", "--quiet", "-m", message, cwd=repo)

    def branch(self, name, files):
        self.git("checkout", "--quiet", "-B", name, "main", cwd=self.seed)
        for rel, text in files.items():
            self.write(self.seed, rel, text)
        self.commit(self.seed, f"{name}: change")
        self.git("push", "--quiet", "origin", name, cwd=self.seed)
        self.git("checkout", "--quiet", "main", cwd=self.seed)

    def batch_env(self, stub=True, **extra):
        env = {**self.env, "BATCHCHECK_REPO": str(self.work), "BATCHCHECK_REMOTE": "origin", "BATCHCHECK_ROOT": str(self.root),
               "WSCHECK_LOCK": str(self.lock), "WSCHECK_LOCK_WAIT": "30", "STUB_RECORD": str(self.record), "STUB_OUT": "", "STUB_RC": "0",
               "BATCHCHECK_GH": f"{sys.executable} {self.gh_stub}", "GH_STUB_DIR": str(self.gh_dir)}
        if stub:
            env["BATCHCHECK_WSCHECK"] = f"{sys.executable} {self.stub}"
        env.update({key: str(value) for key, value in extra.items()})
        return env

    def pr(self, number, oid, name, state="OPEN", cross=False, pull=None):
        """What GitHub says about PR `number` (the gh stub answers it), and the commit refs/pull/<number>/head is at in the remote (default oid)."""
        (self.gh_dir / f"{number}.json").write_text(json.dumps({"headRefOid": oid, "headRefName": name, "isCrossRepository": cross, "state": state}))
        self.git("update-ref", f"refs/pull/{number}/head", pull or oid, cwd=self.origin)

    def rev(self, name):
        return self.git("rev-parse", name, cwd=self.seed).stdout.strip()

    def gh_calls(self):
        log = self.gh_dir / "calls.log"
        return log.read_text().splitlines() if log.exists() else []

    def run_batch(self, *args, out="", rc=0, stub=True, **extra):
        env = self.batch_env(stub=stub, STUB_OUT=out, STUB_RC=rc, **extra)
        return subprocess.run([sys.executable, str(BATCHCHECK), *args], capture_output=True, text=True, env=env, timeout=120)

    def run_main(self, *args, out="", rc=0, **extra):
        """batchcheck's main() in this process (so its functions can be patched): (exit code, stdout, stderr)."""
        env = self.batch_env(STUB_OUT=out, STUB_RC=rc, **extra)
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = self.bc.main(list(args))
        return code, stdout.getvalue(), stderr.getvalue()

    def failing_git(self, *failing):
        """A replacement for batchcheck's git() that fails the commands starting with one of the given argument tuples."""
        real = self.bc.git

        def wrapper(repo, *args, **kwargs):
            if any(tuple(args[:len(prefix)]) == prefix for prefix in failing):
                return subprocess.CompletedProcess(args, 1, "", "injected failure")
            return real(repo, *args, **kwargs)
        return mock.patch.object(self.bc, "git", wrapper)

    def recorded(self):
        return json.loads(self.record.read_text())

    def scratch_dirs(self):
        return sorted(self.root.glob("batchcheck-*")) if self.root.exists() else []

    def refs(self):
        return self.git("for-each-ref", "--format=%(refname)", "refs/batchcheck", cwd=self.work).stdout.split()

    def assert_clean(self):
        self.assertEqual(self.scratch_dirs(), [], "the scratch worktree is gone")
        self.assertEqual(self.refs(), [], "the refs/batchcheck refs are gone")
        listed = self.git("worktree", "list", "--porcelain", cwd=self.work).stdout.count("worktree ")
        self.assertEqual(listed, 1, "git no longer knows the scratch worktree")
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.work).stdout.strip(), self.main_before)
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD", cwd=self.work).stdout.strip(), "main")
        self.assertEqual(self.git("branch", "--list", cwd=self.work).stdout.split(), ["*", "main"], "no branch was created in the real repo")


class RunTests(BatchCheckCase):
    def test_clean_merge_in_order_runs_wscheck_from_the_scratch_worktree(self):
        done = self.run_batch("feat-b", "feat-a")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        rec = self.recorded()
        self.assertEqual(rec["argv"], ["--all"])
        cwd = pathlib.Path(rec["cwd"])
        self.assertEqual(cwd.parent, self.root.resolve())
        self.assertRegex(cwd.name, r"^batchcheck-\d{8}T\d{6}Z-[0-9a-f]+$")
        self.assertEqual(rec["merges"], ["batchcheck: merge branch feat-b", "batchcheck: merge branch feat-a"], "merged in the order given")
        self.assertEqual(rec["tools"], {"a": "a = 1\n", "b": "b = 1\n"}, "both heads are in the scratch checkout")
        self.assertIn("shared.txt", rec["files"])
        self.assertIn("base " + "origin/main", done.stdout)
        self.assertIn("branch feat-b", done.stdout)
        self.assertIn("branch feat-a", done.stdout)
        self.assertLess(done.stdout.index("branch feat-b"), done.stdout.index("branch feat-a"))
        self.assert_clean()

    def test_jobs_is_passed_to_wscheck(self):
        done = self.run_batch("feat-a", "--jobs", "3")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.recorded()["argv"], ["--all", "--jobs", "3"])

    def test_the_default_wscheck_is_the_scratch_worktrees_own_copy(self):
        self.assertFalse((self.work / "scripts" / "wscheck").exists())
        done = self.run_batch("feat-a", stub=False)  # the test repo has no scripts/wscheck, and the scratch worktree is looked in, nowhere else
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn(str(self.root) + "/batchcheck-", done.stderr)
        self.assert_clean()

    def test_pr_numbers_are_fetched_from_pull_refs(self):
        sha = self.rev("feat-b")
        self.pr(7, sha, "feat-b")
        done = self.run_batch("7", "feat-a")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.recorded()["merges"], ["batchcheck: merge PR #7", "batchcheck: merge branch feat-a"])
        self.assertIn(f"PR #7 head {sha[:12]} (GitHub's PR head {sha[:12]})", done.stdout)
        self.assertEqual(self.gh_calls(), ["pr view 7 --json headRefOid,headRefName,isCrossRepository,state"], "branches are not asked about")
        self.assert_clean()

    def test_merge_conflict_exits_3_and_names_the_branch(self):
        done = self.run_batch("feat-a", "feat-c")
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertIn("branch feat-c", done.stderr)
        self.assertIn("shared.txt", done.stderr)
        self.assertNotIn("branch feat-a does not merge", done.stderr)
        self.assertFalse(self.record.exists(), "wscheck is not run on a conflicted merge")
        self.assert_clean()

    def test_a_recorded_rerere_resolution_does_not_hide_the_conflict(self):
        """12 November 2026: with rerere on and a resolution recorded, git staged the file itself and batchcheck exited 2, not 3."""
        self.git("config", "rerere.enabled", "true", cwd=self.work)
        self.git("config", "rerere.autoupdate", "true", cwd=self.work)
        self.git("checkout", "--quiet", "-b", "rerere-seed", "origin/feat-a", cwd=self.work)
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "merge", "--no-edit", "origin/feat-c", cwd=self.work, check=False)
        (self.work / "shared.txt").write_text("resolved\n")
        self.git("add", "shared.txt", cwd=self.work)
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "--quiet", "--no-edit", cwd=self.work)
        self.git("checkout", "--quiet", "-", cwd=self.work)
        done = self.run_batch("feat-a", "feat-c")
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertIn("shared.txt", done.stderr)

    def test_conflict_names_the_later_branch_whichever_order(self):
        done = self.run_batch("feat-c", "feat-a")
        self.assertEqual(done.returncode, 3)
        self.assertIn("branch feat-a does not merge", done.stderr)

    def test_failing_wscheck_exits_1_and_attributes_the_target_to_the_pr_that_maps_to_it(self):
        out = ("FAIL scripts/tests/test_a.py (exit 1): /tmp/x/test_a.log\n"
               "FAIL scripts/tests/test_b.py::Slow (exit 1; flaky): /tmp/x/test_b.log\n"
               "TIMEOUT scripts/tests/test_z.py::Other (exit -9): /tmp/x/test_z.log\n")
        done = self.run_batch("feat-a", "feat-b", out=out, rc=1)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(out, done.stdout, "wscheck's own output is passed through")
        lines = {line.split(": ", 1)[0].strip(): line.split(": ", 1)[1] for line in done.stdout.splitlines()
                 if line.startswith("  scripts/tests/") and ": " in line}
        self.assertEqual(lines["scripts/tests/test_a.py"].strip(), "branch feat-a")
        self.assertEqual(lines["scripts/tests/test_b.py::Slow"].strip(), "branch feat-b")
        self.assertIn("no batched change maps to it", lines["scripts/tests/test_z.py::Other"])
        self.assert_clean()

    def test_an_unmapped_path_makes_its_pr_the_suspect_for_every_target(self):
        done = self.run_batch("feat-a", "feat-d", out="FAIL scripts/tests/test_q.py (exit 1)\n", rc=1)
        self.assertEqual(done.returncode, 1)
        line = next(line for line in done.stdout.splitlines() if line.startswith("  scripts/tests/test_q.py:"))
        self.assertIn("branch feat-d", line)
        self.assertIn("mystery.bin", line)
        self.assertNotIn("branch feat-a", line)

    def test_a_failure_without_failing_targets_prints_no_attribution(self):
        done = self.run_batch("feat-a", out="wscheck: INCOMPLETE RUN: nothing\n", rc=1)
        self.assertEqual(done.returncode, 1)
        self.assertNotIn("failing targets", done.stdout)

    def test_lock_timeout_75_is_passed_through_without_attribution(self):
        done = self.run_batch("feat-a", out="wscheck: full run busy (pid 1), waiting up to 1 s\n", rc=75)
        self.assertEqual(done.returncode, 75)
        self.assertIn("full run busy", done.stdout)
        self.assertNotIn("failing targets", done.stdout)
        self.assert_clean()

    def test_other_wscheck_codes_are_passed_through(self):
        self.assertEqual(self.run_batch("feat-a", rc=7).returncode, 7)

    def test_keep_leaves_the_worktree_and_refs(self):
        done = self.run_batch("feat-a", "feat-b", "--keep")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        scratch = pathlib.Path(self.recorded()["cwd"])
        self.assertTrue(scratch.is_dir())
        self.assertIn(scratch.name, done.stdout, "the kept path is printed")
        self.assertTrue((scratch / "scripts" / "b_tool.py").read_text() == "b = 1\n")
        refs = self.refs()
        run_id = scratch.name[len("batchcheck-"):]
        self.assertEqual(sorted(refs), sorted(f"refs/batchcheck/{run_id}/{leaf}" for leaf in ("base", "head/0", "head/1")),
                         "the refs are in the namespace of this run, named like its scratch worktree")
        self.assertIn(scratch.name, self.git("worktree", "list", cwd=self.work).stdout)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.work).stdout.strip(), self.main_before)

    def test_unknown_branch_exits_2_and_leaves_nothing(self):
        done = self.run_batch("feat-a", "no-such-branch")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertFalse(self.record.exists())
        self.assert_clean()

    def test_the_base_can_be_another_branch(self):
        done = self.run_batch("feat-b", "--base", "origin/feat-a")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        scratch_files = self.recorded()["files"]
        self.assertIn("scripts", scratch_files)
        self.assertIn("base origin/feat-a", done.stdout)
        self.assert_clean()


class ArgumentTests(BatchCheckCase):
    def assert_usage_error(self, *args):
        done = self.run_batch(*args)
        self.assertEqual(done.returncode, 2, f"{args}: {done.stdout}{done.stderr}")
        self.assertFalse(self.record.exists(), f"{args}: wscheck must not run")
        self.assertEqual(self.scratch_dirs(), [])
        self.assertEqual(self.refs(), [])

    def test_no_arguments(self):
        self.assert_usage_error()

    def test_bad_names(self):
        for bad in ("bad name", "feat;rm", "a..b", "-x", "$(id)", "0", "feat/", "x.lock", "/abs"):
            with self.subTest(bad=bad):
                self.assert_usage_error(bad)

    def test_a_bad_name_after_a_good_one_fetches_nothing(self):
        self.assert_usage_error("feat-a", "bad name")

    def test_bad_jobs_and_base(self):
        self.assert_usage_error("feat-a", "--jobs", "0")
        self.assert_usage_error("feat-a", "--jobs", "many")
        self.assert_usage_error("feat-a", "--base", "bad base")
        self.assert_usage_error("feat-a", "--base", "-x")
        self.assert_usage_error("feat-a", "--base", "origin/nope")


class AttributionTests(BatchCheckCase):
    def test_shard_identity_decides_which_pr_is_named(self):
        out = ("FAIL scripts/tests/test_b.py::Slow (exit 1): /tmp/x/1.log\n"
               "FAIL scripts/tests/test_b.py::Other (exit 1): /tmp/x/2.log\n"
               "FAIL scripts/tests/test_b.py::(rest) (exit 1): /tmp/x/3.log\n"
               "FAIL scripts/tests/test_a.py::(rest) (exit 1): /tmp/x/4.log\n"
               "FAIL scripts/tests/test_a.py::Whatever (exit 1): /tmp/x/5.log\n")
        done = self.run_batch("feat-a", "feat-b", out=out, rc=1)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        lines = {line.split(": ", 1)[0].strip(): line.split(": ", 1)[1].strip() for line in done.stdout.splitlines()
                 if line.startswith("  scripts/tests/") and ": " in line}
        self.assertEqual(lines["scripts/tests/test_b.py::Slow"], "branch feat-b", "feat-b's plan holds the class Slow")
        self.assertIn("no batched change maps to it", lines["scripts/tests/test_b.py::Other"], "another class of the same file")
        self.assertIn("no batched change maps to it", lines["scripts/tests/test_b.py::(rest)"], "the remainder shard of the same file")
        self.assertEqual(lines["scripts/tests/test_a.py::(rest)"], "branch feat-a", "feat-a's plan holds the whole file")
        self.assertEqual(lines["scripts/tests/test_a.py::Whatever"], "branch feat-a")


class RefNamespaceTests(BatchCheckCase):
    def test_an_interleaved_second_fetch_does_not_change_what_a_run_merges(self):
        original, other = self.bc.fetch_all, {}

        def interleaved(repo, remote, base_branch, heads, ns):
            base_ref = original(repo, remote, base_branch, heads, ns)
            # between this run's fetch and its resolve: the remote branch moves and a second invocation fetches it into its own namespace
            other["sha"] = self.advance("feat-a", {"scripts/a_tool.py": "a = 99\n"})
            other["ns"] = f"{self.bc.REF_ROOT}/second-run"
            second = [self.bc.Head("feat-a"), self.bc.Head("feat-b")]
            original(repo, remote, base_branch, second, other["ns"])
            return base_ref

        with mock.patch.object(self.bc, "fetch_all", interleaved):
            code, out, err = self.run_main("feat-a", "feat-b")
        self.assertEqual(code, 0, out + err)
        rec = self.recorded()
        self.assertEqual(rec["tools"], {"a": "a = 1\n", "b": "b = 1\n"}, "this run merged the heads it fetched, not the moved branch")
        self.assertEqual(rec["merges"], ["batchcheck: merge branch feat-a", "batchcheck: merge branch feat-b"])
        self.assertEqual(self.refs(), [f"{other['ns']}/base", f"{other['ns']}/head/0", f"{other['ns']}/head/1"],
                         "this run removed its own refs and none of the second invocation's")
        self.assertEqual(self.git("rev-parse", f"{other['ns']}/head/0", cwd=self.work).stdout.strip(), other["sha"])

    def test_a_remote_branch_moved_after_resolving_is_not_what_is_merged(self):
        original, moved = self.bc.resolve_all, {}

        def moving(repo, base, base_ref, heads):
            result = original(repo, base, base_ref, heads)
            moved["pinned"] = [head.sha for head in heads]
            self.advance("feat-b", {"scripts/b_tool.py": "b = 99\n"})
            return result

        with mock.patch.object(self.bc, "resolve_all", moving):
            code, out, err = self.run_main("feat-a", "feat-b")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.recorded()["tools"]["b"], "b = 1\n")
        self.assertIn(f"branch feat-b {moved['pinned'][1][:12]}", out)

    def test_a_kept_run_survives_a_later_failed_run(self):
        kept = self.run_batch("feat-a", "feat-b", "--keep")
        self.assertEqual(kept.returncode, 0, kept.stdout + kept.stderr)
        before = self.git("for-each-ref", "--format=%(refname) %(objectname)", "refs/batchcheck", cwd=self.work).stdout
        self.assertEqual(len(before.splitlines()), 3)
        scratch = pathlib.Path(self.recorded()["cwd"])
        failed = self.run_batch("feat-a", "no-such-branch")
        self.assertEqual(failed.returncode, 2, failed.stdout + failed.stderr)
        later = self.run_batch("feat-b")
        self.assertEqual(later.returncode, 0, later.stdout + later.stderr)
        self.assertEqual(self.git("for-each-ref", "--format=%(refname) %(objectname)", "refs/batchcheck", cwd=self.work).stdout, before,
                         "the kept run's refs are exactly as they were; the failed and later runs removed only their own")
        self.assertTrue(scratch.is_dir())

    def test_a_run_does_not_touch_refs_it_did_not_make(self):
        head = self.main_before
        for ref in ("refs/batchcheck/base", "refs/batchcheck/branch/feat-a", "refs/batchcheck/7", "refs/batchcheck/other-run/head/0"):
            self.git("update-ref", ref, head, cwd=self.work)
        done = self.run_batch("feat-a", "feat-b")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        failed = self.run_batch("no-such-branch")
        self.assertEqual(failed.returncode, 2)
        self.assertEqual(sorted(self.refs()), sorted(["refs/batchcheck/base", "refs/batchcheck/branch/feat-a", "refs/batchcheck/7",
                                                      "refs/batchcheck/other-run/head/0"]))


class PrHeadTests(BatchCheckCase):
    """refs/pull/<N>/head is updated by GitHub after a push, not with it: the PR's head is what GitHub says (gh pr view)."""

    def setUp(self):
        super().setUp()
        self.old = self.rev("feat-a")  # a commit the stale pull ref can be at
        self.assertNotEqual(self.old, self.rev("feat-b"))
        patcher = mock.patch.object(self.bc, "PR_HEAD_POLL", 0.05)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fast_give_up(self):
        patcher = mock.patch.object(self.bc, "PR_HEAD_WAIT", 0.4)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_waits_are_60_seconds_every_5(self):
        self.assertEqual(load_batchcheck().PR_HEAD_WAIT, 60)
        self.assertEqual(load_batchcheck().PR_HEAD_POLL, 5)

    def test_a_pull_ref_at_the_head_is_used_without_waiting(self):
        sha = self.rev("feat-b")
        self.pr(7, sha, "feat-b")
        with mock.patch.object(self.bc.time, "sleep", side_effect=AssertionError("must not wait")):
            code, out, err = self.run_main("7")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.recorded()["tools"]["b"], "b = 1\n")

    def test_a_stale_pull_ref_gives_way_to_the_head_branch_at_the_right_commit(self):
        head = self.advance("feat-b", {"scripts/b_tool.py": "b = 2\n"})  # pushed seconds ago: the branch has it, pull/7/head not yet
        self.pr(7, head, "feat-b", pull=self.old)
        started = time.monotonic()
        done = self.run_batch("7")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertLess(time.monotonic() - started, 30, "the branch was used, not waited for")
        self.assertEqual(self.recorded()["tools"]["b"], "b = 2\n", "the merged commit is GitHub's head")
        self.assertIn(f"PR #7 head {head[:12]} (GitHub's PR head {head[:12]})", done.stdout)
        self.assert_clean()

    def test_the_branch_is_used_only_at_the_github_head_otherwise_the_pull_ref_is_waited_for(self):
        good = self.rev("feat-b")
        self.advance("feat-b", {"scripts/b_tool.py": "b = 3\n"})  # the branch is now ahead of what GitHub reports
        self.pr(7, good, "feat-b", pull=self.old)
        slept = []

        def catch_up(seconds):
            slept.append(seconds)
            self.git("update-ref", "refs/pull/7/head", good, cwd=self.origin)

        with mock.patch.object(self.bc.time, "sleep", side_effect=catch_up):
            code, out, err = self.run_main("7")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(len(slept), 1, "one retry was enough")
        self.assertEqual(self.recorded()["tools"]["b"], "b = 1\n", "GitHub's head, not the branch's newer commit and not the stale ref")
        self.assertIn(f"head {good[:12]} (GitHub's PR head {good[:12]})", out)
        self.assertEqual(self.refs(), [])

    def test_a_stale_pull_ref_that_never_catches_up_exits_2_naming_both_commits_and_merges_nothing(self):
        self.fast_give_up()
        good = self.rev("feat-b")
        self.pr(7, good, "gone-branch", pull=self.old)  # the head branch cannot be fetched either
        code, out, err = self.run_main("feat-a", "7")
        self.assertEqual(code, 2, out + err)
        self.assertIn(self.old, err, "the commit the pull ref is at")
        self.assertIn(good, err, "GitHub's PR head")
        self.assertIn("PR #7", err)
        self.assertIn("nothing was merged", err)
        self.assertFalse(self.record.exists(), "wscheck did not run, so nothing was merged")
        self.assert_clean()

    def test_a_branch_at_another_commit_does_not_rescue_a_stale_pull_ref(self):
        self.fast_give_up()
        good = self.rev("feat-b")
        self.advance("feat-b", {"scripts/b_tool.py": "b = 4\n"})
        self.pr(7, good, "feat-b", pull=self.old)
        code, out, err = self.run_main("7")
        self.assertEqual(code, 2, out + err)
        self.assertIn(self.old, err)
        self.assertIn(good, err)
        self.assertFalse(self.record.exists())
        self.assert_clean()

    def test_a_fork_pr_never_uses_a_branch_of_this_repository_by_that_name(self):
        self.fast_give_up()
        good = self.rev("feat-b")
        self.pr(7, good, "feat-b", cross=True, pull=self.old)  # feat-b here is at good, but the PR's feat-b lives in a fork
        code, out, err = self.run_main("7")
        self.assertEqual(code, 2, out + err)
        self.assertIn(self.old, err)
        self.assertIn(good, err)
        self.assertFalse(self.record.exists())
        self.assert_clean()

    def test_it_retries_every_5_seconds_for_60_seconds(self):
        self.pr(7, self.rev("feat-b"), "gone-branch", pull=self.old)
        slept, clock = [], [0.0]

        def tick(seconds):
            slept.append(seconds)
            clock[0] += seconds

        with mock.patch.object(self.bc, "PR_HEAD_WAIT", 60.0), mock.patch.object(self.bc, "PR_HEAD_POLL", 5.0), \
                mock.patch.object(self.bc.time, "sleep", side_effect=tick), \
                mock.patch.object(self.bc.time, "monotonic", side_effect=lambda: clock[0]):
            code, out, err = self.run_main("7")
        self.assertEqual(code, 2, out + err)
        self.assertEqual(slept, [5.0] * 12)

    def test_a_closed_pr_exits_2_before_anything_is_fetched(self):
        self.pr(7, self.rev("feat-b"), "feat-b", state="CLOSED")
        done = self.run_batch("feat-a", "7")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("PR #7", done.stderr)
        self.assertIn("closed", done.stderr)
        self.assertFalse(self.record.exists())
        self.assert_clean()

    def test_a_merged_pr_exits_2(self):
        self.pr(7, self.rev("feat-b"), "feat-b", state="MERGED")
        done = self.run_batch("7")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("merged", done.stderr)
        self.assertFalse(self.record.exists())
        self.assert_clean()

    def test_an_unknown_pr_or_a_failing_gh_exits_2(self):
        done = self.run_batch("99")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("PR #99", done.stderr)
        self.assertIn("Could not resolve", done.stderr)
        broken = self.run_batch("99", BATCHCHECK_GH=f"{self.dir}/no-such-gh")
        self.assertEqual(broken.returncode, 2, broken.stdout + broken.stderr)
        self.assertFalse(self.record.exists())
        self.assert_clean()

    def test_gh_is_asked_only_after_the_lock_is_taken(self):
        self.pr(7, self.rev("feat-b"), "feat-b")
        fd = os.open(self.lock, os.O_RDWR | os.O_CREAT, 0o666)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        done = self.run_batch("7", WSCHECK_LOCK_WAIT="1")
        self.assertEqual(done.returncode, 75, done.stdout + done.stderr)
        self.assertEqual(self.gh_calls(), [])


class LockTests(BatchCheckCase):
    def hold(self):
        fd = os.open(self.lock, os.O_RDWR | os.O_CREAT, 0o666)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.addCleanup(os.close, fd)
        return fd

    def lock_is_free(self):
        fd = os.open(self.lock, os.O_RDWR | os.O_CREAT, 0o666)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False
        finally:
            os.close(fd)

    def test_the_locked_descriptor_is_handed_to_wscheck(self):
        done = self.run_batch("feat-a")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        lock = self.recorded()["lock"]
        self.assertTrue(lock["fd"], "WSCHECK_LOCK_FD is set")
        self.assertTrue(lock["same_file"], "the descriptor is the lock file")
        self.assertTrue(lock["own_flock"], "the holder's own open file description can lock it again, which is what wscheck verifies")
        self.assertFalse(lock["other_can_lock"], "nobody else can take the lock while wscheck runs")
        self.assertTrue(self.lock_is_free(), "released at the end")
        self.assertFalse(self.lock.with_name(self.lock.name + ".holder").exists(), "the holder file is removed")

    def test_a_held_lock_exits_75_before_fetching_anything(self):
        self.hold()
        done = self.run_batch("feat-a", "feat-b", WSCHECK_LOCK_WAIT="1", BATCHCHECK_REMOTE=(self.dir / "no-such-remote").as_uri())
        self.assertEqual(done.returncode, 75, done.stdout + done.stderr)  # a fetch from that remote would have exited 2
        self.assertEqual(done.stdout.count("full run busy"), 1, "the waiting message is printed once")
        self.assertIn("nothing was fetched or run", done.stderr)
        self.assertFalse(self.record.exists())
        self.assert_clean()

    def test_a_held_lock_is_waited_for_then_taken(self):
        fd = self.hold()
        env = self.batch_env(WSCHECK_LOCK_WAIT="30")
        log = self.dir / "second.out"
        with open(log, "w") as out:
            proc = subprocess.Popen([sys.executable, str(BATCHCHECK), "feat-a"], stdout=out, stderr=subprocess.STDOUT, text=True, env=env)
        self.addCleanup(proc.kill)
        deadline = time.monotonic() + 30
        while "full run busy" not in log.read_text() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIn("full run busy", log.read_text())
        self.assertIsNone(proc.poll(), "still waiting")
        self.assertEqual(self.refs(), [], "nothing was fetched while waiting")
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.assertEqual(proc.wait(timeout=60), 0, log.read_text())

    def test_two_overlapping_batches_with_an_old_wscheck_run_one_after_the_other(self):
        events, gate = self.dir / "events.txt", self.dir / "gate"
        first_record, second_record = self.dir / "first.json", self.dir / "second.json"
        first_env = self.batch_env(STUB_NAME="first", STUB_EVENTS=events, STUB_GATE=gate, STUB_RECORD=first_record)
        second_env = self.batch_env(STUB_NAME="second", STUB_EVENTS=events, STUB_RECORD=second_record)
        second_log = self.dir / "second.out"
        first = subprocess.Popen([sys.executable, str(BATCHCHECK), "feat-a"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=first_env)
        self.addCleanup(first.kill)
        deadline = time.monotonic() + 30
        while (not events.exists() or "start first" not in events.read_text()) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIn("start first", events.read_text(), "the first batch's (non-locking) wscheck is running")
        with open(second_log, "w") as out:
            second = subprocess.Popen([sys.executable, str(BATCHCHECK), "feat-b"], stdout=out, stderr=subprocess.STDOUT, text=True, env=second_env)
        self.addCleanup(second.kill)
        while "full run busy" not in second_log.read_text() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIn("full run busy", second_log.read_text(), "the second batch reports that it waits")
        time.sleep(0.5)
        self.assertNotIn("start second", events.read_text(), "and does not start its wscheck")
        self.assertEqual(len(self.refs()), 2, "nor fetch: only the first run's refs (base, head/0) exist")
        gate.write_text("go")
        first_out = first.communicate(timeout=60)[0]
        self.assertEqual(first.returncode, 0, first_out)
        self.assertEqual(second.wait(timeout=60), 0, second_log.read_text())
        self.assertEqual(events.read_text().split("\n")[:-1], ["start first", "end first", "start second", "end second"])
        self.assertEqual(self.refs(), [])
        self.assertTrue(self.lock_is_free())

    def test_bad_lock_waits_are_usage_errors_that_fetch_nothing(self):
        for bad in ("nan", "inf", "-inf", "-1", "soon"):
            with self.subTest(wait=bad):
                done = self.run_batch("feat-a", WSCHECK_LOCK_WAIT=bad)
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn("WSCHECK_LOCK_WAIT", done.stderr)
                self.assertFalse(self.record.exists())
                self.assertEqual(self.refs(), [])

    def test_the_tests_do_not_wait_on_the_default_lock(self):
        """Another process (an outer batchcheck, `wscheck --all`) holds the DEFAULT lock, ${XDG_RUNTIME_DIR}/phone-agent-wscheck-all.lock, and
        passes WSCHECK_LOCK_FD: the lock tests and the full-run tests of this file still run, each on its own lock, and none waits."""
        if os.environ.get(NESTED):
            self.skipTest("this is the child run")
        runtime = self.dir / "runtime"
        runtime.mkdir()
        default_lock = runtime / "phone-agent-wscheck-all.lock"
        fd = os.open(default_lock, os.O_RDWR | os.O_CREAT, 0o666)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # control: a batchcheck on the default lock does wait for it, so the held lock really is in the way
        control_env = self.batch_env(WSCHECK_LOCK_WAIT="1", XDG_RUNTIME_DIR=runtime)
        del control_env["WSCHECK_LOCK"]
        control = subprocess.run([sys.executable, str(BATCHCHECK), "feat-a"], capture_output=True, text=True, timeout=60, env=control_env)
        self.assertEqual(control.returncode, 75, control.stdout + control.stderr)
        self.assertIn("full run busy", control.stdout)
        # the child run: this file's tests as they run inside an outer run, which holds the default lock and passes its descriptor
        outer = {key: value for key, value in self.env.items() if key not in ("WSCHECK_LOCK", "WSCHECK_LOCK_WAIT")}
        outer.update({"XDG_RUNTIME_DIR": str(runtime), "WSCHECK_LOCK_FD": str(fd), NESTED: "1"})
        started = time.monotonic()
        child = subprocess.run([sys.executable, "-m", "unittest", "test_batchcheck.LockTests",
                                "test_batchcheck.RunTests.test_clean_merge_in_order_runs_wscheck_from_the_scratch_worktree",
                                "test_batchcheck.PrHeadTests.test_a_pull_ref_at_the_head_is_used_without_waiting"],
                               cwd=pathlib.Path(__file__).resolve().parent, capture_output=True, text=True, env=outer, timeout=280)
        self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
        self.assertRegex(child.stderr, r"Ran \d+ tests")
        self.assertLess(time.monotonic() - started, 120, "nothing waited out the 30 s lock wait")
        self.assertFalse(default_lock.with_name(default_lock.name + ".holder").exists(), "the child never took the held lock")
        with self.assertRaises(OSError):
            other = os.open(default_lock, os.O_RDWR)
            self.addCleanup(os.close, other)
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)  # still held by this test


class CleanupTests(BatchCheckCase):
    def leftovers_of(self, scratch):
        """Remove what an injected failure left, so the temporary repository can be inspected."""
        self.git("worktree", "remove", "--force", str(scratch), cwd=self.work, check=False)

    def scratch_of(self, err):
        return pathlib.Path(re.search(rf"({re.escape(str(self.root))}/batchcheck-[0-9TZ]+-[0-9a-f]+)", err).group(1))

    def test_a_worktree_that_cannot_be_removed_is_reported_and_exits_4_after_a_green_run(self):
        with self.failing_git(("worktree", "remove")):
            code, out, err = self.run_main("feat-a")
        self.assertEqual(code, 4, out + err)
        self.assertIn("CLEANUP FAILED", err)
        self.assertIn("git worktree registration of", err)
        self.assertNotIn("scratch directory", err, "the directory itself was removed")
        self.assertEqual(self.scratch_dirs(), [])
        self.assertEqual(self.refs(), [], "the refs were still removed")
        scratch = self.scratch_of(err)
        self.assertIn(str(scratch), self.git("worktree", "list", cwd=self.work).stdout, "what is left is named, and is registered")
        self.leftovers_of(scratch)

    def test_a_directory_that_cannot_be_removed_is_reported(self):
        def boom(path):
            raise OSError("boom")
        with self.failing_git(("worktree", "remove")), mock.patch.object(self.bc, "shutil", types.SimpleNamespace(rmtree=boom)):
            code, out, err = self.run_main("feat-a")
        self.assertEqual(code, 4, out + err)
        self.assertIn("scratch directory", err)
        self.assertIn("boom", err)
        self.assertIn("git worktree registration of", err)
        self.assertEqual(len(self.scratch_dirs()), 1)
        self.assertEqual(self.refs(), [])
        self.leftovers_of(self.scratch_dirs()[0])

    def test_a_ref_that_cannot_be_deleted_is_reported(self):
        with self.failing_git(("update-ref", "-d")):
            code, out, err = self.run_main("feat-a", "feat-b")
        self.assertEqual(code, 4, out + err)
        self.assertIn("CLEANUP FAILED", err)
        self.assertEqual(len(re.findall(r"ref refs/batchcheck/\S+/(?:base|head/\d)", err)), 3, err)
        self.assertEqual(len(self.refs()), 3)
        self.assertEqual(self.scratch_dirs(), [], "the worktree was removed")
        self.assertEqual(self.git("worktree", "list", "--porcelain", cwd=self.work).stdout.count("worktree "), 1)

    def test_a_failed_run_keeps_its_own_code_and_still_lists_what_is_left(self):
        with self.failing_git(("update-ref", "-d")):
            code, out, err = self.run_main("feat-a", out="FAIL scripts/tests/test_a.py (exit 1): /tmp/x\n", rc=1)
        self.assertEqual(code, 1, out + err)
        self.assertIn("CLEANUP FAILED", err)
        self.assertIn("branch feat-a", out)

    def test_a_merge_conflict_with_failing_cleanup_keeps_exit_3(self):
        with self.failing_git(("update-ref", "-d")):
            code, out, err = self.run_main("feat-a", "feat-c")
        self.assertEqual(code, 3, out + err)
        self.assertIn("CLEANUP FAILED", err)

    def test_unrelated_registrations_and_refs_are_left_alone(self):
        stale = self.dir / "stale-worktree"
        self.git("worktree", "add", "--quiet", "--detach", str(stale), cwd=self.work)
        shutil.rmtree(stale)  # its registration is now stale: a repository-wide prune would remove it
        self.git("update-ref", "refs/batchcheck/20200101T000000Z-aaaaaa/head/0", self.main_before, cwd=self.work)
        self.git("update-ref", "refs/heads/unrelated", self.main_before, cwd=self.work)
        for args in (("feat-a",), ("feat-a", "feat-c"), ("no-such-branch",)):
            done = self.run_batch(*args)
            self.assertIn(done.returncode, (0, 2, 3), done.stdout + done.stderr)
        listing = self.git("worktree", "list", "--porcelain", cwd=self.work).stdout
        self.assertIn(stale.name, listing, "the stale registration of another worktree is untouched")
        self.assertEqual(listing.count("worktree "), 2)
        self.assertEqual(self.refs(), ["refs/batchcheck/20200101T000000Z-aaaaaa/head/0"])
        self.assertIn("refs/heads/unrelated", self.git("for-each-ref", "--format=%(refname)", "refs/heads", cwd=self.work).stdout)

    def test_cleanup_failure_text_is_in_help(self):
        done = subprocess.run([sys.executable, str(BATCHCHECK), "--help"], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0)
        self.assertRegex(" ".join(done.stdout.split()), r"4 cleanup failed")



class HelperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bc = load_batchcheck()

    def test_maps_to(self):
        maps = self.bc.maps_to
        self.assertTrue(maps("scripts/tests/test_a.py", "scripts/tests/test_a.py"))
        self.assertTrue(maps("scripts/tests/test_a.py::Slow", "scripts/tests/test_a.py::Slow"))
        self.assertTrue(maps("step:syntax", "step:syntax"))
        self.assertFalse(maps("step:syntax", "step:other"))
        self.assertFalse(maps("lab/tests", "lab/tests_other/test_x.py"))
        self.assertFalse(maps("scripts/tests/test_a.py", "scripts/tests/test_ab.py"))

    def test_a_class_entry_covers_only_that_class(self):
        maps = self.bc.maps_to
        self.assertFalse(maps("scripts/tests/test_a.py::Slow", "scripts/tests/test_a.py::Fast"), "a distinct class")
        self.assertFalse(maps("scripts/tests/test_a.py::Slow", "scripts/tests/test_a.py::(rest)"), "not the remainder shard")
        self.assertFalse(maps("scripts/tests/test_a.py::Slow", "scripts/tests/test_a.py"), "not the whole file")
        self.assertFalse(maps("scripts/tests/test_a.py::Slow", "scripts/tests/test_b.py::Slow"), "not the same class name of another file")
        self.assertFalse(maps("scripts/tests/test_a.py::Slow", "scripts/tests/test_a.py::SlowTwo"))

    def test_a_whole_file_entry_covers_every_shard(self):
        maps = self.bc.maps_to
        self.assertTrue(maps("scripts/tests/test_a.py", "scripts/tests/test_a.py::Slow"))
        self.assertTrue(maps("scripts/tests/test_a.py", "scripts/tests/test_a.py::Fast"))
        self.assertTrue(maps("scripts/tests/test_a.py", "scripts/tests/test_a.py::(rest)"))
        self.assertFalse(maps("scripts/tests/test_a.py", "scripts/tests/test_b.py::(rest)"))

    def test_a_directory_entry_covers_its_descendants(self):
        maps = self.bc.maps_to
        self.assertTrue(maps("lab/tests", "lab/tests/test_x.py"))
        self.assertTrue(maps("lab/tests/", "lab/tests/test_x.py::C"))
        self.assertTrue(maps("lab/tests", "lab/tests/sub/test_x.py::(rest)"))
        self.assertFalse(maps("lab/tests", "step:syntax"))
        self.assertFalse(maps("step:syntax", "lab/tests/test_x.py"))

    def test_failed_line_pattern(self):
        match = self.bc.FAILED_RE.match
        self.assertEqual(match("FAIL scripts/tests/test_a.py::Cls (exit 1; ran zero tests): /tmp/log").group(1), "scripts/tests/test_a.py::Cls")
        self.assertEqual(match("TIMEOUT step:syntax (exit -9): no log").group(1), "step:syntax")
        self.assertIsNone(match("PASS scripts/tests/test_a.py (exit 0)"))
        self.assertIsNone(match("  12.3  FAIL    4    0     1  scripts/tests/test_a.py"))


if __name__ == "__main__":
    unittest.main()
