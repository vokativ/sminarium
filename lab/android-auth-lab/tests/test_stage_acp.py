"""stage_harnesses.py --only and the ACP adapter tree (stage_acp), and build.py's acp-runtime.zip. No network, no npm, no device: the
registry is a fake `fetch_json`, npm is a fake `subprocess.run` that writes a small tree, every cache is a temporary directory.

Not covered, on purpose: a real `npm install` (done by hand on 1 November 2026, see the staging report), the real registry, and that the
tablet extracts and runs the tree (HarnessDevice, milestone 2 on the tablet).

    python3 -m unittest discover -s lab/android-auth-lab/tests -p 'test_stage*.py'
"""
import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import random
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

LAB = pathlib.Path(__file__).resolve().parents[1]


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, LAB / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


stage = load("stage_harnesses_under_test", "stage_harnesses.py")
CLAUDE, CODEX, PI = stage.ACP_ADAPTERS["claude"], stage.ACP_ADAPTERS["codex"], stage.ACP_ADAPTERS["pi"]
VERSIONS = {CLAUDE: "0.99.1", CODEX: "2.5.0", PI: "0.0.34"}


def integrity(name, version):
    return "sha512-" + __import__("base64").b64encode(hashlib.sha512(f"{name}@{version}".encode()).digest()).decode()


def tree_spec():
    """The packages of a small adapter tree: path in the lock -> (name, version)."""
    return {
        f"node_modules/{CLAUDE}": (CLAUDE, VERSIONS[CLAUDE]), f"node_modules/{CODEX}": (CODEX, VERSIONS[CODEX]),
        f"node_modules/{PI}": (PI, VERSIONS[PI]),
        "node_modules/@anthropic-ai/claude-agent-sdk": ("@anthropic-ai/claude-agent-sdk", "0.3.312"),
        "node_modules/@openai/codex": ("@openai/codex", "0.165.0"),
        "node_modules/@agentclientprotocol/sdk": ("@agentclientprotocol/sdk", "2.1.0"),
        f"node_modules/{PI}/node_modules/@agentclientprotocol/sdk": ("@agentclientprotocol/sdk", "0.26.0"),
        "node_modules/zod": ("zod", "4.6.7"),
    }


def make_tree(directory, extra_files=None, lock_extra=None):
    """An installed tree like npm's: package-lock.json, node_modules/<package>/package.json, dist/index.js for the adapters."""
    packages = {"": {"name": "acp-runtime", "dependencies": VERSIONS}}
    for path, (name, version) in tree_spec().items():
        place = directory / path
        place.mkdir(parents=True)
        (place / "package.json").write_text(json.dumps({"name": name, "version": version}))
        if name in VERSIONS:
            (place / "dist").mkdir()
            (place / "dist" / "index.js").write_text(f"// {name}\n")
        packages[path] = {"version": version, "integrity": integrity(name, version), "resolved": "https://registry.npmjs.org/x"}
        if name == "@openai/codex":   # npm records the optional platform packages although --omit=optional did not install them
            packages["node_modules/@openai/codex-linux-arm64"] = {
                "name": "@openai/codex", "version": "0.165.0-linux-arm64", "optional": True,
                "integrity": integrity("@openai/codex", "0.165.0-linux-arm64")}
    packages.update(lock_extra or {})
    (directory / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": packages}))
    for relative, data in (extra_files or {}).items():
        (directory / relative).parent.mkdir(parents=True, exist_ok=True)
        (directory / relative).write_bytes(data)


class FakeRegistry:
    """fetch_json for the registry: dist.integrity as make_tree wrote it, unless overridden."""

    def __init__(self, override=None, attested=(), unsigned=()):
        self.override, self.attested, self.unsigned, self.asked = override or {}, set(attested), set(unsigned), []

    def __call__(self, url):
        self.asked.append(url)
        tail = url[len(stage.NPM):]
        name, version = tail.rsplit("/", 1)
        name = name.replace("%2F", "/")
        if version == "latest":
            return {"name": name, "version": VERSIONS[name]}
        dist = {"integrity": self.override.get((name, version), integrity(name, version))}
        if name not in self.unsigned:
            dist["signatures"] = [{"sig": "x", "keyid": "y"}]
        if name in self.attested:
            dist["attestations"] = {"url": "https://registry.npmjs.org/-/npm/v1/attestations/x"}
        return {"name": name, "version": version, "dist": dist}


class TreeDigest(unittest.TestCase):
    def test_digest_is_the_same_for_any_order_of_the_files(self):
        entries = [(f"a/{i}.js", hashlib.sha256(str(i).encode()).hexdigest()) for i in range(40)]
        shuffled = list(entries)
        random.Random(7).shuffle(shuffled)
        self.assertEqual(stage.tree_digest(entries), stage.tree_digest(shuffled))
        self.assertEqual(stage.tree_digest(entries), stage.tree_digest(reversed(entries)))

    def test_digest_follows_the_documented_line_format(self):
        entries = [("b", "22"), ("a", "11")]
        self.assertEqual(stage.tree_digest(entries), hashlib.sha256(b"a\t11\nb\t22\n").hexdigest())

    def test_digest_changes_with_content_with_a_name_and_with_a_missing_file(self):
        base = [("a.js", "11"), ("b.js", "22")]
        digests = {stage.tree_digest(base), stage.tree_digest([("a.js", "11"), ("b.js", "23")]),
                   stage.tree_digest([("a.js", "11"), ("c.js", "22")]), stage.tree_digest([("a.js", "11")])}
        self.assertEqual(len(digests), 4)

    def test_a_walk_of_the_same_files_gives_the_same_digest_whatever_order_they_were_made_in(self):
        names = [f"d{i % 3}/f{i}.js" for i in range(12)]
        digests = []
        for seed in (1, 2):
            with tempfile.TemporaryDirectory() as t:
                root = pathlib.Path(t)
                order = list(names)
                random.Random(seed).shuffle(order)
                for name in order:
                    (root / name).parent.mkdir(exist_ok=True)
                    (root / name).write_text(name)
                digests.append(stage.tree_digest(stage.tree_files(root)))
        self.assertEqual(digests[0], digests[1])

    def test_a_symlink_in_the_tree_is_refused(self):
        with tempfile.TemporaryDirectory() as t:
            root = pathlib.Path(t)
            (root / "a").write_text("a")
            os.symlink("a", root / "link")
            with self.assertRaisesRegex(ValueError, "symlink"):
                stage.tree_files(root)


class Integrity(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="stage-acp-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        make_tree(self.tmp)
        self.lock = json.loads((self.tmp / "package-lock.json").read_text())

    def check(self, registry, lock=None):
        with mock.patch.object(stage, "fetch_json", registry):
            return stage.registry_check(self.tmp, lock or self.lock, VERSIONS)

    def test_a_matching_registry_passes_and_records_attestations_and_signatures(self):
        registry = FakeRegistry(attested=[CLAUDE, "@openai/codex"], unsigned=[PI])
        packages = self.check(registry)
        self.assertEqual(packages[CLAUDE], {"version": "0.99.1", "integrity": integrity(CLAUDE, "0.99.1"),
                                            "attestations": True, "signatures": True})
        self.assertEqual((packages[PI]["attestations"], packages[PI]["signatures"]), (False, False))
        self.assertTrue(packages["@openai/codex"]["attestations"])
        self.assertEqual(sorted(packages), sorted([CLAUDE, CODEX, PI, "@anthropic-ai/claude-agent-sdk", "@openai/codex",
                                                   "@agentclientprotocol/sdk", "@agentclientprotocol/sdk@0.26.0"]))

    def test_the_nested_copy_of_the_sdk_is_compared_on_its_own_version(self):
        registry = FakeRegistry()
        self.check(registry)
        self.assertTrue(any(url.endswith("@agentclientprotocol/sdk/0.26.0") for url in registry.asked))
        self.assertTrue(any(url.endswith("@agentclientprotocol/sdk/2.1.0") for url in registry.asked))

    def test_optional_platform_packages_that_were_not_installed_are_not_compared(self):
        registry = FakeRegistry()
        self.check(registry)
        self.assertFalse(any("linux-arm64" in url for url in registry.asked))

    def test_a_registry_integrity_that_differs_fails_for_each_checked_package(self):
        for name, version in [(CLAUDE, "0.99.1"), (CODEX, "2.5.0"), (PI, "0.0.34"), ("@anthropic-ai/claude-agent-sdk", "0.3.312"),
                              ("@openai/codex", "0.165.0"), ("@agentclientprotocol/sdk", "2.1.0"),
                              ("@agentclientprotocol/sdk", "0.26.0")]:
            with self.subTest(name=name, version=version):
                registry = FakeRegistry(override={(name, version): "sha512-" + "A" * 86 + "=="})
                with self.assertRaisesRegex(ValueError, "differs from the registry"):
                    self.check(registry)

    def test_a_lock_that_holds_another_version_than_the_one_staging_pinned_fails(self):
        self.lock["packages"][f"node_modules/{PI}"]["version"] = "0.0.35"
        with self.assertRaisesRegex(ValueError, "staging pinned"):
            self.check(FakeRegistry())

    def test_a_checked_package_that_is_not_installed_fails(self):
        __import__("shutil").rmtree(self.tmp / "node_modules/@openai/codex")
        with self.assertRaisesRegex(ValueError, "@openai/codex is not installed"):
            self.check(FakeRegistry())

    def test_every_lock_entry_needs_a_sha512_integrity(self):
        stage.check_lock_integrity(self.lock)
        for bad in (None, "", "sha1-abc", "sha512-short", integrity("x", "1")[:-3] + "=="):
            with self.subTest(bad=bad):
                lock = json.loads(json.dumps(self.lock))
                if bad is None:
                    del lock["packages"]["node_modules/zod"]["integrity"]
                else:
                    lock["packages"]["node_modules/zod"]["integrity"] = bad
                with self.assertRaisesRegex(ValueError, "node_modules/zod"):
                    stage.check_lock_integrity(lock)

    def test_a_staged_tree_with_a_bad_lock_or_registry_is_not_recorded(self):
        with mock.patch.object(stage, "fetch_json", FakeRegistry(override={(CODEX, "2.5.0"): "sha512-" + "B" * 86 + "=="})):
            with self.assertRaises(ValueError):
                stage.acp_record(self.tmp, VERSIONS)
        with mock.patch.object(stage, "fetch_json", FakeRegistry()):
            record = stage.acp_record(self.tmp, VERSIONS)
        self.assertEqual(sorted(record), sorted(["version_set", "lock_sha256", "tree_sha256", "packages", "adapters", "needs_node"]))
        self.assertEqual(record["needs_node"], ">=22")
        self.assertEqual(record["lock_sha256"], hashlib.sha256((self.tmp / "package-lock.json").read_bytes()).hexdigest())
        self.assertEqual(record["tree_sha256"], stage.tree_digest(stage.tree_files(self.tmp / "node_modules")))

    def test_an_adapter_without_dist_index_js_is_not_recorded(self):
        (self.tmp / "node_modules" / CODEX / "dist" / "index.js").unlink()
        with mock.patch.object(stage, "fetch_json", FakeRegistry()):
            with self.assertRaisesRegex(ValueError, "no dist/index.js"):
                stage.acp_record(self.tmp, VERSIONS)


class OmitOptional(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="stage-acp-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def test_a_tree_without_platform_packages_passes_though_the_lock_names_them(self):
        make_tree(self.tmp)
        lock = json.loads((self.tmp / "package-lock.json").read_text())
        self.assertIn("node_modules/@openai/codex-linux-arm64", lock["packages"])
        stage.check_no_platform_payloads(self.tmp, lock)

    def test_an_installed_platform_package_fails(self):
        for path in ("node_modules/@openai/codex-linux-arm64", "node_modules/@anthropic-ai/claude-agent-sdk-linux-arm64-musl",
                     "node_modules/@openai/codex-darwin-x64", "node_modules/@anthropic-ai/claude-agent-sdk-win32-x64"):
            with self.subTest(path=path):
                directory = self.tmp / path.replace("/", "_")
                make_tree(directory, extra_files={path + "/package.json": b"{}"})
                lock = json.loads((directory / "package-lock.json").read_text())
                with self.assertRaisesRegex(ValueError, "platform payloads"):
                    stage.check_no_platform_payloads(directory, lock)

    def test_a_nested_platform_package_fails(self):
        nested = f"node_modules/{CODEX}/node_modules/@openai/codex-linux-x64"
        make_tree(self.tmp, extra_files={nested + "/package.json": b"{}"},
                  lock_extra={nested: {"version": "0.165.0-linux-x64", "integrity": integrity("c", "1")}})
        lock = json.loads((self.tmp / "package-lock.json").read_text())
        with self.assertRaisesRegex(ValueError, "platform payloads"):
            stage.check_no_platform_payloads(self.tmp, lock)

    def test_the_codex_sdk_and_other_scoped_packages_are_not_platform_packages(self):
        make_tree(self.tmp, extra_files={"node_modules/@openai/codex-sdk/package.json": b"{}",
                                         "node_modules/@anthropic-ai/claude-agent-sdk-extra/package.json": b"{}",
                                         "node_modules/@anthropic-ai/sdk/package.json": b"{}"})
        stage.check_no_platform_payloads(self.tmp, json.loads((self.tmp / "package-lock.json").read_text()))


class FakeNpm:
    """subprocess.run for `npm install`: writes the small tree into the working directory and records the command."""

    def __init__(self, returncode=0, stderr=""):
        self.calls, self.returncode, self.stderr = [], returncode, stderr

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs))
        if self.returncode == 0:
            package = json.loads((pathlib.Path(kwargs["cwd"]) / "package.json").read_text())
            assert package["dependencies"] == VERSIONS, package
            make_tree(pathlib.Path(kwargs["cwd"]))
        return subprocess.CompletedProcess(command, self.returncode, "", self.stderr)


class StageAcp(unittest.TestCase):
    def setUp(self):
        self.cache = pathlib.Path(tempfile.mkdtemp(prefix="stage-acp-cache-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.cache, ignore_errors=True))
        for patcher in (mock.patch.object(stage, "CACHE", self.cache), mock.patch.object(stage, "fetch_json", FakeRegistry())):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_stage(self, npm):
        with mock.patch.object(stage.subprocess, "run", npm):
            return stage.stage_acp()

    def test_installs_with_the_exact_flags_into_a_directory_named_by_the_versions(self):
        npm = FakeNpm()
        record = self.run_stage(npm)
        self.assertEqual(npm.calls[0][0], ["npm", "install", "--ignore-scripts", "--omit=optional", "--no-bin-links",
                                           "--no-audit", "--no-fund"])
        tag = hashlib.sha256(json.dumps(VERSIONS, sort_keys=True).encode()).hexdigest()[:12]
        self.assertEqual(record["install"], f"acp-runtime-{tag}")
        self.assertEqual(sorted(os.listdir(self.cache)), [f"acp-runtime-{tag}", f"acp-runtime-{tag}.tree-sha256"], "no temporary directory is left")
        self.assertEqual((self.cache / f"acp-runtime-{tag}.tree-sha256").read_text().strip(), record["tree_sha256"])
        self.assertEqual(os.stat(self.cache / record["install"]).st_mode & 0o777, 0o755)
        self.assertEqual(record["version_set"], VERSIONS)
        self.assertEqual(record["adapters"], {"claude": CLAUDE, "codex": CODEX, "pi": PI})
        self.assertEqual(record["source"], "npm")

    def test_a_finished_directory_is_checked_and_never_rewritten(self):
        first = self.run_stage(FakeNpm())
        npm = FakeNpm()
        second = self.run_stage(npm)
        self.assertEqual(npm.calls, [], "npm must not run again over a finished tree")
        self.assertEqual(second, first)

    def test_a_changed_adapter_file_in_a_finished_directory_is_refused(self):
        first = self.run_stage(FakeNpm())
        index = self.cache / first["install"] / "node_modules" / CLAUDE / "dist" / "index.js"
        index.write_text(index.read_text() + "\n// changed")
        npm = FakeNpm()
        with self.assertRaisesRegex(ValueError, "first staging recorded"):
            self.run_stage(npm)
        self.assertEqual(npm.calls, [])

    def test_an_added_file_or_a_missing_record_in_a_finished_directory_is_refused(self):
        first = self.run_stage(FakeNpm())
        (self.cache / first["install"] / "node_modules" / "marker.js").write_text("x")
        with self.assertRaises(ValueError):
            self.run_stage(FakeNpm())
        (self.cache / first["install"] / "node_modules" / "marker.js").unlink()
        (self.cache / (first["install"] + ".tree-sha256")).unlink()
        with self.assertRaises(ValueError):
            self.run_stage(FakeNpm())

    def test_a_failed_npm_leaves_no_directory(self):
        with self.assertRaisesRegex(ValueError, "npm install failed: boom"):
            self.run_stage(FakeNpm(returncode=1, stderr="boom"))
        self.assertEqual(os.listdir(self.cache), [])

    def test_a_registry_mismatch_leaves_no_directory(self):
        with mock.patch.object(stage, "fetch_json", FakeRegistry(override={(PI, "0.0.34"): "sha512-" + "C" * 86 + "=="})):
            with self.assertRaisesRegex(ValueError, "differs from the registry"):
                self.run_stage(FakeNpm())
        self.assertEqual(os.listdir(self.cache), [])

    def test_a_platform_payload_that_npm_installed_leaves_no_directory(self):
        def npm(command, **kwargs):
            result = FakeNpm()(command, **kwargs)
            payload = pathlib.Path(kwargs["cwd"]) / "node_modules/@openai/codex-linux-arm64"
            payload.mkdir(parents=True)
            (payload / "package.json").write_text("{}")
            return result
        with self.assertRaisesRegex(ValueError, "platform payloads"):
            self.run_stage(npm)
        self.assertEqual(os.listdir(self.cache), [])


class OnlyAndMerge(unittest.TestCase):
    """main(): --only, the merge into harnesses.json, the atomic write; Mistral Vibe goes to its own vibe.json and never into harnesses.json."""

    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="stage-merge-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root, ignore_errors=True))
        self.cache = self.root / "harnesses"      # the staging lock is <root>/.staging.lock, the cache's own top
        self.cache.mkdir()
        self.target = self.cache / "harnesses.json"
        self.existing = {"codex": {"version": "0.163.0"}, "vibe": {"version": "3.0.4", "files": {"x": 1}},
                         "future": ["unknown", "key"], "omp": {"version": "18.11.2"}}
        self.target.write_text(json.dumps(self.existing, indent=2) + "\n")
        self.called = []
        self.stagers = {name: self.fake(name) for name in ("codex", "claude", "agy", "pi", "omp", "acp", "vibe")}
        self.vibe_json = self.cache / "vibe.json"

    def fake(self, name):
        def staged(*args):
            self.called.append(name)
            if name == "vibe":
                return {"version": "new-vibe", "wheels": [1, 2]}
            return {"version": "new-" + name} if name != "acp" else {"version_set": {"pi-acp": "9"}}
        return staged

    def main(self, *argv, patches=()):
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(stage, "CACHE", self.cache))
            stack.enter_context(mock.patch.object(sys, "argv", ["stage_harnesses.py", *argv]))
            for name, function in {**{f"stage_{n}": f for n, f in self.stagers.items()}, **dict(patches)}.items():
                stack.enter_context(mock.patch.object(stage, name, function))
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                stage.main()
            return out.getvalue()

    def test_only_stages_the_named_harnesses_and_keeps_every_other_key(self):
        printed = self.main("--only", "codex,acp")
        merged = json.loads(self.target.read_text())
        self.assertEqual(self.called, ["codex", "acp"])
        self.assertEqual(merged["codex"], {"version": "new-codex"})
        self.assertEqual(merged["acp"], {"version_set": {"pi-acp": "9"}})
        for kept in ("vibe", "future", "omp"):
            self.assertEqual(merged[kept], self.existing[kept])
        self.assertEqual(json.loads(printed), {"codex": "new-codex", "acp": {"pi-acp": "9"}})

    def test_without_only_all_but_the_paused_omp_are_staged_and_unknown_keys_still_survive(self):
        printed = self.main()
        self.assertEqual(self.called, ["codex", "claude", "agy", "pi", "acp", "vibe"])   # D65: OMP is paused (stage.PAUSED_HARNESSES)
        merged = json.loads(self.target.read_text())
        self.assertEqual(merged["omp"], self.existing["omp"])   # an OMP entry staged earlier is kept, not refreshed
        self.assertEqual((merged["vibe"], merged["future"]), (self.existing["vibe"], self.existing["future"]))
        self.assertEqual(merged["pi"], {"version": "new-pi"})
        self.assertEqual(json.loads(self.vibe_json.read_text()), {"version": "new-vibe", "wheels": [1, 2]})
        self.assertEqual(json.loads(printed)["vibe"], "new-vibe")

    def test_omp_is_paused_but_only_omp_still_stages_it_with_its_natives(self):
        self.assertEqual(stage.PAUSED_HARNESSES, {"omp"})
        seen = []
        printed = self.main("--only", "omp", "--omp-natives", "/tmp/natives.node", patches={"stage_omp": lambda natives: seen.append(natives) or {"version": "new-omp"}})
        self.assertEqual(seen, ["/tmp/natives.node"])
        self.assertEqual(json.loads(self.target.read_text())["omp"], {"version": "new-omp"})
        self.assertEqual(json.loads(printed), {"omp": "new-omp"})

    def test_omp_natives_without_only_omp_is_refused_while_omp_is_paused(self):
        before = self.target.read_bytes()
        with self.assertRaises(SystemExit):
            self.main("--omp-natives", "/tmp/natives.node")
        self.assertEqual(self.called, [])
        self.assertEqual(self.target.read_bytes(), before)

    def test_only_vibe_writes_vibe_json_and_leaves_harnesses_json_alone(self):
        before = self.target.read_bytes()
        printed = self.main("--only", "vibe")
        self.assertEqual(self.called, ["vibe"])
        self.assertEqual(self.target.read_bytes(), before)
        self.assertEqual(json.loads(self.vibe_json.read_text()), {"version": "new-vibe", "wheels": [1, 2]})
        self.assertEqual(json.loads(printed), {"vibe": "new-vibe", "wheels": 2})
        self.assertEqual(sorted(os.listdir(self.cache)), ["harnesses.json", "vibe.json"])

    def test_only_into_an_empty_cache_creates_the_file(self):
        self.target.unlink()
        self.main("--only", "pi")
        self.assertEqual(json.loads(self.target.read_text()), {"pi": {"version": "new-pi"}})

    def test_a_failed_stage_leaves_harnesses_json_untouched_and_no_temporary_file(self):
        before = self.target.read_bytes()

        def broken():
            raise ValueError("checksum mismatch")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            self.main("--only", "codex,claude,acp,vibe", patches={"stage_acp": broken})
        self.assertFalse(self.vibe_json.exists())
        self.assertEqual(self.target.read_bytes(), before)
        self.assertEqual(os.listdir(self.cache), ["harnesses.json"])

    def test_a_write_that_fails_halfway_leaves_the_old_file_and_no_temporary_file(self):
        before = self.target.read_bytes()
        with mock.patch.object(stage.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.main("--only", "codex")
        self.assertEqual(self.target.read_bytes(), before)
        self.assertEqual(os.listdir(self.cache), ["harnesses.json"])

    def test_the_new_file_appears_by_rename_never_by_writing_the_target_in_place(self):
        renames = []
        real = os.replace
        with mock.patch.object(stage.os, "replace", lambda a, b: (renames.append((pathlib.Path(a).parent, pathlib.Path(b))), real(a, b))):
            self.main("--only", "codex")
        self.assertEqual(renames, [(self.cache, self.target)])
        self.assertEqual(os.stat(self.target).st_mode & 0o777, 0o644)

    def test_an_unknown_name_is_refused_before_anything_is_staged(self):
        before = self.target.read_bytes()
        with self.assertRaises(SystemExit):
            self.main("--only", "codex,nonesuch")
        self.assertEqual(self.called, [])
        self.assertEqual(self.target.read_bytes(), before)

    def test_an_unreadable_harnesses_json_is_not_overwritten(self):
        self.target.write_text("{not json")
        with self.assertRaises(ValueError):
            self.main("--only", "codex")
        self.assertEqual(self.target.read_text(), "{not json")

    def lock_is_held_by_someone_else(self):
        """True when another open file description cannot take the staging lock right now (flock conflicts per description)."""
        fd = os.open(self.root / ".staging.lock", os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(fd)
        return False

    def test_the_cache_staging_lock_is_held_from_the_first_stage_until_the_manifests_are_published(self):
        seen = {}

        def codex():
            seen["while staging"] = self.lock_is_held_by_someone_else()
            return {"version": "new-codex"}

        real = stage.write_atomically

        def publish(path, text):
            seen["while publishing"] = self.lock_is_held_by_someone_else()
            real(path, text)
        with mock.patch.object(stage, "write_atomically", publish):
            self.main("--only", "codex", patches={"stage_codex": codex})
        self.assertEqual(seen, {"while staging": True, "while publishing": True})
        self.assertEqual(json.loads(self.target.read_text())["codex"], {"version": "new-codex"})
        self.assertFalse(self.lock_is_held_by_someone_else(), "released when staging is over")

    def test_the_staging_lock_is_released_after_a_failed_stage(self):
        def broken():
            raise ValueError("checksum mismatch")
        with self.assertRaises(ValueError):
            self.main("--only", "codex", patches={"stage_codex": broken})
        self.assertFalse(self.lock_is_held_by_someone_else())


class BuildPackaging(unittest.TestCase):
    """build.py's acp_runtime_payload on a small fake tree: the zip, its digests, and what it refuses."""

    @classmethod
    def setUpClass(cls):
        cls.build = load("auth_lab_build_under_test", "build.py")

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="stage-pack-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.install, self.staging = self.tmp / "install", self.tmp / "staging"
        self.staging.mkdir()
        make_tree(self.install)
        self.staged = self.stage_record()

    def stage_record(self):
        with mock.patch.object(stage, "fetch_json", FakeRegistry()):
            return stage.acp_record(self.install, VERSIONS)

    def payload(self, staged=None):
        return self.build.acp_runtime_payload(self.install, self.staging, staged or self.staged)

    def test_the_zip_holds_node_modules_at_its_root_and_the_provenance_names_its_digest(self):
        record, members = self.payload()
        zip_path = self.staging / "acp-runtime.zip"
        with zipfile.ZipFile(zip_path) as archive:
            names = archive.namelist()
        self.assertTrue(all(name.startswith("node_modules/") for name in names[:-1]))
        self.assertEqual(names[-1], "acp-runtime-manifest.json")
        self.assertIn(f"node_modules/{PI}/dist/index.js", names)
        self.assertEqual(record["zip"]["sha256"], hashlib.sha256(zip_path.read_bytes()).hexdigest())
        self.assertEqual(record["zip"]["size"], zip_path.stat().st_size)
        self.assertEqual(record["member_count"], len(members))
        self.assertEqual(sorted(item["path"] for item in members), sorted(n for n in names if n != "acp-runtime-manifest.json"))
        self.assertEqual(record["tree_sha256"], self.staged["tree_sha256"])
        self.assertEqual(record["version_set"], VERSIONS)
        self.assertEqual(record["packages"], self.staged["packages"])
        self.assertTrue(any(item["path"] == "node_modules/@openai/codex-linux-arm64" and not item["installed"]
                            for item in record["package_inventory"]))
        self.assertFalse((self.staging / "acp-payload").exists())

    def test_the_zip_is_the_same_bytes_every_time(self):
        digests = []
        for run in range(2):
            self.staging = self.tmp / f"staging{run}"
            self.staging.mkdir()
            digests.append(self.payload()[0]["zip"]["sha256"])
        self.assertEqual(digests[0], digests[1])

    def test_a_file_changed_since_staging_fails_the_tree_digest(self):
        (self.install / "node_modules" / CLAUDE / "dist" / "index.js").write_text("// changed\n")
        with self.assertRaisesRegex(ValueError, "tree digest differs"):
            self.payload()

    def test_a_file_added_since_staging_fails_the_tree_digest(self):
        (self.install / "node_modules" / "zod" / "extra.js").write_text("x")
        with self.assertRaisesRegex(ValueError, "tree digest differs"):
            self.payload()

    def test_a_lock_changed_since_staging_fails(self):
        (self.install / "package-lock.json").write_text((self.install / "package-lock.json").read_text() + " ")
        with self.assertRaisesRegex(ValueError, "lock differs"):
            self.payload()

    def test_a_native_binary_in_the_tree_is_refused_not_left_out(self):
        (self.install / "node_modules" / "zod" / "helper").write_bytes(b"\x7fELF" + bytes(60))
        self.staged = self.stage_record()
        with self.assertRaisesRegex(ValueError, "foreign-platform-ELF"):
            self.payload()

    def test_a_symlink_in_the_tree_is_refused(self):
        os.symlink("package.json", self.install / "node_modules" / "zod" / "link")
        with self.assertRaisesRegex(ValueError, "Symlink"):
            self.payload()

    def test_an_adapter_at_another_version_than_harnesses_json_is_refused(self):
        staged = {**self.staged, "version_set": {**VERSIONS, PI: "0.0.35"}}
        with self.assertRaisesRegex(ValueError, "must hold"):
            self.payload(staged)


if __name__ == "__main__":
    unittest.main()
