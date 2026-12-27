"""Workstation tests for lab/linux-vm/install-adapters.sh: a temporary root, stub `curl` and `npm` (no network, no package code),
the script's real python3, tar and sha256sum. What is checked: the plan, the pins, the integrity checks that stop an install before
anything is installed, the exact npm command line, idempotence, the record, --check, and the refusals.

Run: python3 -m unittest discover -s lab/linux-vm/tests
"""
import base64
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "install-adapters.sh"
NODE_VERSION = "v22.99.0"
CURL = r"""#!/bin/bash
# stub curl: curl -fsSL -o OUT URL ; the answers come from the test's files
out=''; url=''
while [ $# -gt 0 ]; do case "$1" in -o) out=$2; shift 2;; -*) shift;; *) url=$1; shift;; esac; done
echo "$url" >> "$STUB_DIR/curl.log"
case "$url" in
  */SHASUMS256.txt) cp "$STUB_DIR/SHASUMS256.txt" "$out";;
  *.tar.gz) cp "$STUB_DIR/node.tar.gz" "$out";;
  *) exit 22;;
esac
"""
NPM = r"""#!/bin/bash
# stub npm: `ci --ignore-scripts ...` in the directory that holds package.json and package-lock.json; like the real one it empties
# node_modules first and does not install optional entries (--omit=optional)
echo "$*" >> "$STUB_DIR/npm.log"
case "$1" in
  ci)
    python3 - <<'PY'
import json, os, shutil
shutil.rmtree("node_modules", ignore_errors=True)
lock = json.load(open("package-lock.json"))["packages"]
os.makedirs("node_modules", exist_ok=True)
installed = {}
for path, entry in lock.items():
    if not path or entry.get("optional"):
        continue
    installed[path] = entry
    os.makedirs(path, exist_ok=True)
    json.dump({"name": path.split("node_modules/")[-1], "version": entry["version"], "bin": {path.split("/")[-1]: "cli.js"}},
              open(os.path.join(path, "package.json"), "w"))
json.dump({"packages": installed}, open("node_modules/.package-lock.json", "w"))
PY
    ;;
  *) exit 1;;
esac
"""
PIN_NAMES = [("@scope/one-acp", "1.0.0"), ("two-acp", "2.1.0")]


def integrity(text):
    return "sha512-" + base64.b64encode(hashlib.sha512(text.encode()).digest()).decode()


class InstallAdaptersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        self.root, self.home, self.stubs, self.bin = (self.dir / name for name in ("root", "home", "stubs", "bin"))
        self.adapters_dir = self.home / ".local" / "lib" / "phoneagent-adapters"
        self.modules = self.adapters_dir / "node_modules"
        self.old_modules = self.home / ".local" / "lib" / "node_modules"
        for path in (self.root, self.home, self.stubs, self.bin):
            path.mkdir()
        for name, text in (("curl", CURL), ("npm", NPM)):
            (self.bin / name).write_text(text)
            os.chmod(self.bin / name, 0o755)
        self.set_pins(PIN_NAMES)
        self.make_node(NODE_VERSION)

    def set_pins(self, names, transitive_version="1.0.0"):
        self.pins = "\n".join(f"{name} {version} {integrity(f'{name}@{version}')}" for name, version in names)
        self.write_lock(names, transitive_version)

    def write_lock(self, names, transitive_version="1.0.0"):
        """A lockfile directory for these top-level pins plus one transitive package."""
        self.lock_dir = self.dir / "lock"
        self.lock_dir.mkdir(exist_ok=True)
        deps = {name: version for name, version in names}
        (self.lock_dir / "package.json").write_text(json.dumps({"name": "agentd-adapters", "private": True, "dependencies": deps}))
        packages = {"": {"dependencies": deps}}
        for name, version in names:
            packages[f"node_modules/{name}"] = {"version": version, "resolved": f"https://registry.npmjs.org/{name}/-/x.tgz",
                                                "integrity": integrity(f"{name}@{version}")}
        packages["node_modules/leftish"] = {"version": transitive_version, "resolved": "https://registry.npmjs.org/leftish/-/x.tgz",
                                            "integrity": integrity(f"leftish@{transitive_version}")}
        (self.lock_dir / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": packages}))

    def make_node(self, version, tamper=False):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            for tool in ("node", "npm", "npx"):
                data = (f"#!/bin/sh\necho {version}\n" if tool == "node" else "#!/bin/sh\n").encode() + (b"# tampered\n" if tamper else b"")
                info = tarfile.TarInfo(f"node-{version}-linux-arm64/bin/{tool}")
                info.size, info.mode = len(data), 0o755
                tar.addfile(info, io.BytesIO(data))
        tarball = buffer.getvalue()
        (self.stubs / "node.tar.gz").write_bytes(tarball)
        self.node_sha = hashlib.sha256(tarball).hexdigest() if not tamper else hashlib.sha256(b"the pinned bytes").hexdigest()
        (self.stubs / "SHASUMS256.txt").write_text(f"{self.node_sha}  node-{version}-linux-arm64.tar.gz\n")

    def run_script(self, *args, extra=None, path=None, wrap=()):
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "STUB_DIR": str(self.stubs), "ADAPTERS_TEST": "1", "ADAPTERS_ROOT": str(self.root),
               "ADAPTERS_AGENT_HOME": str(self.home), "ADAPTERS_EXTRA_PATH": str(self.bin), "ADAPTERS_NODE_VERSION": NODE_VERSION,
               "ADAPTERS_NODE_SHA256": self.node_sha, "ADAPTERS_PINS": self.pins, "ADAPTERS_LOCK_DIR": str(self.lock_dir), "HOME": str(self.dir)}
        env.update(extra or {})
        # the script starts npm with a clean environment (env -i): the stub's own settings are passed through the run-as prefix
        env.setdefault("ADAPTERS_RUN_AS", " ".join(["env", f"STUB_DIR={self.stubs}"] + ([f"STUB_TAMPER={env['STUB_TAMPER']}"] if "STUB_TAMPER" in env else [])))
        return subprocess.run([*wrap, "bash", str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=60)

    def log(self, name):
        path = self.stubs / name
        return path.read_text().splitlines() if path.exists() else []

    def record(self):
        return json.loads((self.root / "var" / "lib" / "agentd" / "adapters.json").read_text())

    def test_the_script_is_plain_and_pins_what_the_brief_says(self):
        text = SCRIPT.read_text()
        self.assertEqual(subprocess.run(["bash", "-n", str(SCRIPT)]).returncode, 0)
        self.assertIn("set -euo pipefail", text)
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        self.assertNotRegex(code, r"\|\s*(ba)?sh\b")  # never curl | sh
        self.assertIn("npm ci --ignore-scripts --omit=optional", text)
        self.assertIn("@agentclientprotocol/claude-agent-acp 0.115.1 sha512-cPQk16FP5D5vEpDrvbUr6tyAe7bZnkIYjvDbiQj0uY1CVcIbZoFwLcfQ51m9RJq+XzkwNeEbSXI1026LTyy+Tw==", text)
        self.assertIn("@agentclientprotocol/codex-acp 2.13.0 sha512-qOQd2/H2o7vILcjkSome6njdXgBym5wg8csZCucDuPzgyuy4zkLpuGjrgM+XvpkLEt7zEizXg8bMKOhXhsV4ZQ==", text)
        self.assertRegex(text, r"pi-acp 0\.0\.35 sha512-[A-Za-z0-9+/]{86}==")
        self.assertRegex(text, r"NODE_VERSION=v22\.\d+\.\d+")
        self.assertRegex(text, r"NODE_SHA256=[0-9a-f]{64}")
        self.assertNotIn("sudo npm", text)

    def test_dry_run_prints_the_plan_and_changes_nothing(self):
        done = self.run_script("--dry-run")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("nothing is changed", done.stdout)
        self.assertIn(f"node:     {NODE_VERSION} linux-arm64", done.stdout)
        for name, version in PIN_NAMES:
            self.assertIn(f"adapter:  {name}@{version}", done.stdout)
        self.assertEqual(os.listdir(self.root), [])
        self.assertEqual(self.log("curl.log") + self.log("npm.log"), [])

    def test_a_fresh_install_node_adapters_and_the_record(self):
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        node = self.root / "opt" / "node"
        self.assertEqual(os.path.realpath(node), str(self.root / "opt" / f"node-{NODE_VERSION}"))
        for tool in ("node", "npm", "npx"):
            self.assertTrue(os.access(self.root / "usr" / "local" / "bin" / tool, os.X_OK), tool)
        self.assertEqual(self.log("curl.log"), [f"https://nodejs.org/dist/{NODE_VERSION}/node-{NODE_VERSION}-linux-arm64.tar.gz",
                                                f"https://nodejs.org/dist/{NODE_VERSION}/SHASUMS256.txt"])
        for name, version in PIN_NAMES:
            package = json.loads((self.modules / name / "package.json").read_text())
            self.assertEqual(package["version"], version)
        calls = self.log("npm.log")
        self.assertEqual(len(calls), 1)  # one npm ci from the lockfile, no registry spec
        self.assertTrue(calls[0].startswith("ci --ignore-scripts --omit=optional"), calls[0])
        self.assertTrue((self.modules / "leftish" / "package.json").exists())  # the transitive package
        self.assertFalse(self.old_modules.exists())  # the agent's global node_modules is never used
        self.assertEqual(os.readlink(self.home / ".local" / "bin" / "one-acp"), "../lib/phoneagent-adapters/node_modules/@scope/one-acp/cli.js")
        self.assertEqual(self.record()["prefix"], str(self.adapters_dir))
        self.assertTrue(os.path.islink(self.home / ".local" / "bin" / "one-acp"))
        record = self.record()
        self.assertEqual(record["node"], {"version": NODE_VERSION, "sha256": self.node_sha})
        self.assertEqual([(a["name"], a["version"], a["integrity"]) for a in record["adapters"]],
                         [(n, v, integrity(f"{n}@{v}")) for n, v in PIN_NAMES])
        self.assertEqual(record["lockfile"]["sha256"], hashlib.sha256((self.lock_dir / "package-lock.json").read_bytes()).hexdigest())
        self.assertEqual(record["lockfile"]["packages"], 3)
        self.assertTrue(all(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", a["installed"]) for a in record["adapters"]))
        self.assertEqual(oct((self.root / "var" / "lib" / "agentd" / "adapters.json").stat().st_mode & 0o777), "0o644")
        self.assertEqual(os.listdir(self.root / "var" / "lib" / "agentd"), ["adapters.json"])  # no temp file left
        self.assertIn("done", done.stdout)
        self.assertEqual(self.run_script("--check").returncode, 0)

    def test_a_second_run_changes_nothing(self):
        self.run_script()
        first = self.record()
        (self.stubs / "curl.log").unlink()
        (self.stubs / "npm.log").unlink()
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.log("curl.log") + self.log("npm.log"), [])
        self.assertIn(f"node {NODE_VERSION} is already installed", done.stdout)
        self.assertEqual(self.record()["adapters"], first["adapters"])  # the install dates stay

    def test_a_changed_pin_reinstalls_from_the_matching_lockfile(self):
        self.run_script()
        (self.stubs / "npm.log").unlink()
        self.set_pins([PIN_NAMES[0], ("two-acp", "2.2.0")])
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([c.split()[0] for c in self.log("npm.log")], ["ci"])
        self.assertEqual([(a["name"], a["version"]) for a in self.record()["adapters"]], [PIN_NAMES[0], ("two-acp", "2.2.0")])

    def test_a_lockfile_that_is_not_the_pins_closure_installs_nothing(self):
        # pins say two-acp 2.1.0, the lockfile resolves another build of it: no new bytes under unchanged pins
        self.write_lock([PIN_NAMES[0], ("two-acp", "2.2.0")])
        done = self.run_script()
        self.assertEqual(done.returncode, 3)
        self.assertEqual(self.log("npm.log"), [])
        self.assertFalse((self.home / ".local" / "lib").exists())
        self.assertFalse((self.root / "opt").exists())
        self.assertFalse((self.root / "var" / "lib" / "agentd" / "adapters.json").exists())

    def test_a_lockfile_entry_without_integrity_or_registry_url_is_refused(self):
        lock = json.loads((self.lock_dir / "package-lock.json").read_text())
        del lock["packages"]["node_modules/leftish"]["integrity"]
        (self.lock_dir / "package-lock.json").write_text(json.dumps(lock))
        self.assertEqual(self.run_script().returncode, 3)
        self.write_lock(PIN_NAMES)
        lock = json.loads((self.lock_dir / "package-lock.json").read_text())
        lock["packages"]["node_modules/leftish"]["resolved"] = "git+https://example.invalid/x.git"
        (self.lock_dir / "package-lock.json").write_text(json.dumps(lock))
        self.assertEqual(self.run_script().returncode, 3)
        self.assertEqual(self.log("npm.log"), [])

    def test_a_changed_transitive_package_is_a_new_install_and_check_sees_the_difference(self):
        self.run_script()
        (self.stubs / "npm.log").unlink()
        self.write_lock(PIN_NAMES, transitive_version="1.0.1")  # same pins, a different dependency resolution
        done = self.run_script("--check")
        self.assertEqual(done.returncode, 1)
        self.assertIn("FAIL  lockfile: recorded sha256", done.stdout)
        self.assertIn("FAIL  installed:", done.stdout)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual([c.split()[0] for c in self.log("npm.log")], ["ci"])
        self.assertEqual(self.run_script("--check").returncode, 0)

    def test_a_symlinked_prefix_is_refused_and_nothing_outside_is_touched(self):
        outside = self.dir / "outside"
        outside.mkdir()
        os.chmod(outside, 0o755)
        before = outside.stat()
        os.symlink(outside, self.home / ".local")
        chown = self.bin / "chown"
        chown.write_text(f'#!/bin/sh\necho "$*" >> "{self.stubs}/chown.log"\n')
        os.chmod(chown, 0o755)
        done = self.run_script()
        self.assertEqual(done.returncode, 3)
        self.assertEqual(os.listdir(outside), [])
        after = outside.stat()
        self.assertEqual((before.st_uid, before.st_gid, before.st_mode), (after.st_uid, after.st_gid, after.st_mode))
        self.assertEqual(self.log("chown.log"), [])  # root never chowns anything in the agent's home
        self.assertEqual(self.log("npm.log"), [])
        self.assertFalse((self.root / "var" / "lib" / "agentd" / "adapters.json").exists())

    def test_a_successful_install_never_calls_chown(self):
        chown = self.bin / "chown"
        chown.write_text(f'#!/bin/sh\necho "$*" >> "{self.stubs}/chown.log"\n')
        os.chmod(chown, 0o755)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(self.log("chown.log"), [])

    def test_a_node_tarball_that_is_not_the_pinned_one_stops_before_anything_else(self):
        self.make_node(NODE_VERSION, tamper=True)  # SHASUMS256.txt and the pin say one thing, the bytes are another
        done = self.run_script()
        self.assertEqual(done.returncode, 3)
        self.assertIn("not the pinned", done.stderr)
        # the release's listing disagrees with the pin
        (self.stubs / "SHASUMS256.txt").write_text(f"{hashlib.sha256(b'other').hexdigest()}  node-{NODE_VERSION}-linux-arm64.tar.gz\n")
        done = self.run_script()
        self.assertEqual(done.returncode, 3)
        self.assertIn("does not list the pinned sha256", done.stderr)
        self.assertEqual(self.log("npm.log"), [])
        self.assertFalse((self.root / "opt").exists())

    def test_check_reports_every_difference(self):
        self.run_script()
        self.assertEqual(self.run_script("--check").returncode, 0)
        package = self.modules / "two-acp" / "package.json"
        package.write_text(json.dumps({"name": "two-acp", "version": "9.9.9"}))
        done = self.run_script("--check")
        self.assertEqual(done.returncode, 1)
        self.assertIn("FAIL  two-acp: installed '9.9.9', pinned 2.1.0", done.stdout)
        self.assertIn("ok    @scope/one-acp@1.0.0", done.stdout)
        package.write_text(json.dumps({"name": "two-acp", "version": "2.1.0"}))
        record = self.root / "var" / "lib" / "agentd" / "adapters.json"
        data = json.loads(record.read_text())
        data["adapters"][0]["integrity"] = "sha512-other"
        record.write_text(json.dumps(data))
        done = self.run_script("--check")
        self.assertEqual(done.returncode, 1)
        self.assertIn("recorded integrity 'sha512-other' is not the pin", done.stdout)
        (self.root / "opt" / "node").unlink()
        self.assertIn(f"FAIL  node: installed 'none', pinned {NODE_VERSION}", self.run_script("--check").stdout)
        record.unlink()
        self.assertEqual(self.run_script("--check").returncode, 1)

    # --- the adapters live in a prefix of their own: `npm ci` empties its destination, so it must never be the agent's global one ---
    def make_unrelated_global_package(self):
        unrelated = self.old_modules / "left-pad-like"
        unrelated.mkdir(parents=True)
        (unrelated / "package.json").write_text(json.dumps({"name": "left-pad-like", "version": "7.7.7"}))
        (unrelated / "index.js").write_text("module.exports = 1\n")
        return unrelated

    def assert_unrelated_intact(self, unrelated):
        self.assertEqual(json.loads((unrelated / "package.json").read_text())["version"], "7.7.7")
        self.assertEqual((unrelated / "index.js").read_text(), "module.exports = 1\n")

    def test_an_unrelated_global_package_survives_a_fresh_install_and_an_update(self):
        unrelated = self.make_unrelated_global_package()
        self.assertEqual(self.run_script().returncode, 0)
        self.assert_unrelated_intact(unrelated)
        self.set_pins([PIN_NAMES[0], ("two-acp", "2.2.0")])  # an update: npm ci runs again in the same prefix
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([c.split()[0] for c in self.log("npm.log")], ["ci", "ci"])
        self.assert_unrelated_intact(unrelated)
        self.assertEqual(json.loads((self.modules / "two-acp" / "package.json").read_text())["version"], "2.2.0")
        self.assertEqual(self.run_script("--check").returncode, 0)

    def make_old_layout(self):
        """What the previous installer left: the adapters, a transitive package and an unrelated one in the agent's global
        node_modules, the installer's own package files in lib/, command links in bin/ and a link the user made themselves."""
        for name in ("@scope/one-acp", "two-acp", "leftish"):
            (self.old_modules / name).mkdir(parents=True)
            (self.old_modules / name / "package.json").write_text(json.dumps({"name": name, "version": "0.0.1"}))
        unrelated = self.make_unrelated_global_package()
        (self.old_modules / ".bin").mkdir()
        os.symlink("../two-acp/cli.js", self.old_modules / ".bin" / "two-acp")
        os.symlink("../left-pad-like/index.js", self.old_modules / ".bin" / "left-pad-like")
        lib = self.home / ".local" / "lib"
        (lib / "package.json").write_text(json.dumps({"name": "agentd-adapters"}))
        (lib / "package-lock.json").write_text(json.dumps({"name": "agentd-adapters", "lockfileVersion": 3}))
        bin_dir = self.home / ".local" / "bin"
        bin_dir.mkdir()
        os.symlink("../lib/node_modules/@scope/one-acp/cli.js", bin_dir / "one-acp")
        os.symlink("../lib/node_modules/two-acp/cli.js", bin_dir / "two-acp")
        os.symlink("../lib/node_modules/two-acp/old-name.js", bin_dir / "retired-command")  # a command the adapter no longer has
        os.symlink("/opt/user-tool", bin_dir / "user-tool")
        return unrelated

    def test_an_install_of_the_old_layout_is_migrated_and_only_the_adapters_leave_the_old_place(self):
        unrelated = self.make_old_layout()
        bin_dir = self.home / ".local" / "bin"
        done = self.run_script("--check")
        self.assertEqual(done.returncode, 1)
        self.assertIn("FAIL  old layout", done.stdout)
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual([c.split()[0] for c in self.log("npm.log")], ["ci"])  # reinstalled into the new prefix
        for name, version in PIN_NAMES:
            self.assertEqual(json.loads((self.modules / name / "package.json").read_text())["version"], version)
        # the adapters, their links and the installer's own copies are gone from the old place
        for gone in (self.old_modules / "@scope", self.old_modules / "two-acp", self.old_modules / ".bin" / "two-acp",
                     self.home / ".local" / "lib" / "package.json", self.home / ".local" / "lib" / "package-lock.json"):
            self.assertFalse(os.path.lexists(gone), gone)
        self.assertFalse(os.path.lexists(bin_dir / "retired-command"))
        # nothing else is
        self.assert_unrelated_intact(unrelated)
        self.assertTrue(os.path.lexists(self.old_modules / ".bin" / "left-pad-like"))
        self.assertTrue((self.old_modules / "leftish" / "package.json").exists())
        self.assertEqual(os.readlink(bin_dir / "user-tool"), "/opt/user-tool")
        for name in ("one-acp", "two-acp"):
            self.assertEqual(os.readlink(bin_dir / name).split("/")[2], "phoneagent-adapters")
        self.assertEqual(self.run_script("--check").returncode, 0)
        (self.stubs / "npm.log").unlink()
        self.assertEqual(self.run_script().returncode, 0)  # idempotent
        self.assertEqual(self.log("npm.log"), [])

    def test_a_record_without_the_new_prefix_is_a_check_failure_until_the_installer_runs_again(self):
        self.run_script()
        record = self.root / "var" / "lib" / "agentd" / "adapters.json"
        data = json.loads(record.read_text())
        del data["prefix"]
        record.write_text(json.dumps(data))
        done = self.run_script("--check")
        self.assertEqual(done.returncode, 1)
        self.assertIn("FAIL  record: prefix", done.stdout)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(self.run_script("--check").returncode, 0)

    # --- the installed closure must hold every package the lockfile asks for ----------------------------------------------------
    def test_a_missing_required_package_fails_check_and_a_rerun_repairs_it(self):
        self.run_script()
        (self.stubs / "npm.log").unlink()
        shutil.rmtree(self.modules / "leftish")  # the table npm wrote still lists it; the files are gone
        done = self.run_script("--check")
        self.assertEqual(done.returncode, 1)
        self.assertIn("FAIL  installed: node_modules/leftish", done.stdout)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual([c.split()[0] for c in self.log("npm.log")], ["ci"])
        self.assertTrue((self.modules / "leftish" / "package.json").exists())
        self.assertEqual(self.run_script("--check").returncode, 0)

    def test_a_package_missing_from_npms_table_fails_check_and_a_rerun_repairs_it(self):
        self.run_script()
        table = self.modules / ".package-lock.json"
        data = json.loads(table.read_text())
        del data["packages"]["node_modules/leftish"]
        table.write_text(json.dumps(data))
        self.assertEqual(self.run_script("--check").returncode, 1)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(self.run_script("--check").returncode, 0)

    def test_a_missing_adapter_command_link_fails_check_and_a_rerun_repairs_it(self):
        self.run_script()
        os.unlink(self.home / ".local" / "bin" / "two-acp")
        done = self.run_script("--check")
        self.assertEqual(done.returncode, 1)
        self.assertIn("FAIL  links", done.stdout)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(self.run_script("--check").returncode, 0)

    def test_an_optional_lock_entry_is_not_required(self):
        lock = json.loads((self.lock_dir / "package-lock.json").read_text())
        lock["packages"]["node_modules/native-arm"] = {"version": "1.0.0", "resolved": "https://registry.npmjs.org/native-arm/-/x.tgz",
                                                       "integrity": integrity("native-arm@1.0.0"), "optional": True, "os": ["darwin"]}
        (self.lock_dir / "package-lock.json").write_text(json.dumps(lock))
        self.assertEqual(self.run_script().returncode, 0)  # npm ci --omit=optional does not install it
        self.assertFalse((self.modules / "native-arm").exists())
        self.assertEqual(self.run_script("--check").returncode, 0)

    # --- the symlinked-prefix refusal as a different, unprivileged UID -----------------------------------------------------------
    AS_AGENT_UID = 1001
    USERNS = ["unshare", "--user", "--map-root-user", "--map-users=auto", "--map-groups=auto"]  # uid 0 = the invoking user, 1.. = its subuids

    def userns(self, *command):
        return subprocess.run([*self.USERNS, *command], capture_output=True, text=True, timeout=60)

    def agent_command(self):
        return ["setpriv", f"--reuid={self.AS_AGENT_UID}", f"--regid={self.AS_AGENT_UID}", "--clear-groups"]

    def require_second_uid(self):
        try:
            done = self.userns(*self.agent_command(), "id", "-u")
        except OSError as error:
            self.skipTest(f"no user namespace tools: {error}")
        if done.returncode != 0 or done.stdout.strip() != str(self.AS_AGENT_UID):
            self.skipTest(f"this host cannot map a second UID (unshare --map-users needs /etc/subuid and newuidmap): {done.stderr.strip()}")
        # the namespace's files are owned by subuids on the outside: they are removed from inside it
        self.addCleanup(lambda: self.userns("rm", "-rf", str(self.home)))
        for path in (self.dir, self.stubs, self.bin, self.lock_dir):
            os.chmod(path, 0o755)
        os.chmod(self.stubs, 0o777)  # the stub npm, run as the second UID, writes its call log here

    def run_as_root_with_a_separate_agent_uid(self, *args):
        """The script as UID 0 of a user namespace, `agent` being the namespace's UID 1001: a real second UID, no stubbed chown."""
        run_as = " ".join(self.agent_command() + ["env", f"STUB_DIR={self.stubs}"])
        return self.run_script(*args, wrap=[*self.USERNS, "sh", "-c", 'chown "$ADAPTERS_AGENT_HOME_UID" "$ADAPTERS_AGENT_HOME" && exec "$@"', "sh"],
                               extra={"ADAPTERS_RUN_AS": run_as, "ADAPTERS_AGENT_HOME_UID": f"{self.AS_AGENT_UID}:{self.AS_AGENT_UID}"})

    def test_a_symlinked_prefix_is_refused_for_a_real_second_uid_and_root_changes_nothing_outside(self):
        self.require_second_uid()
        outside = self.dir / "outside"
        outside.mkdir()
        os.chmod(outside, 0o755)  # owned by the invoking user = root of the namespace; `agent` cannot write there
        before = outside.stat()
        # the home belongs to the agent, and the agent makes the symlink itself, as the agent
        made = self.userns("sh", "-c", f'chown {self.AS_AGENT_UID}:{self.AS_AGENT_UID} "{self.home}" && '
                           f'{" ".join(self.agent_command())} ln -s "{outside}" "{self.home}/.local"')
        self.assertEqual(made.returncode, 0, made.stderr)
        done = self.run_as_root_with_a_separate_agent_uid()
        self.assertEqual(done.returncode, 3, done.stderr + done.stdout)
        self.assertIn("symlink", done.stderr)
        self.assertEqual(os.listdir(outside), [])
        after = outside.stat()
        self.assertEqual((before.st_uid, before.st_gid, before.st_mode), (after.st_uid, after.st_gid, after.st_mode))
        self.assertEqual(os.getuid(), after.st_uid)  # still the namespace's root, not the agent's subuid
        self.assertEqual(self.log("npm.log"), [])
        self.assertFalse((self.root / "var" / "lib" / "agentd" / "adapters.json").exists())

    def test_an_install_for_a_real_second_uid_writes_only_as_that_uid(self):
        self.require_second_uid()
        done = self.run_as_root_with_a_separate_agent_uid()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        owners = {path.lstat().st_uid for path in (self.home / ".local").rglob("*")}
        self.assertEqual(len(owners), 1, owners)  # everything under the agent's .local belongs to one UID ...
        self.assertNotIn(os.getuid(), owners)  # ... and it is not root's
        self.assertEqual((self.root / "var" / "lib" / "agentd" / "adapters.json").stat().st_uid, os.getuid())
        self.assertEqual(self.run_as_root_with_a_separate_agent_uid("--check").returncode, 0)

    def test_it_refuses_to_run_as_agent_and_without_root(self):
        stub = self.bin / "id"
        stub.write_text('#!/bin/sh\nif [ "$1" = -un ]; then echo agent; else /usr/bin/id "$@"; fi\n')
        os.chmod(stub, 0o755)
        done = self.run_script("--dry-run")
        self.assertEqual(done.returncode, 2)
        self.assertIn("not as agent", done.stderr)
        self.assertEqual(os.listdir(self.root), [])
        stub.unlink()
        if os.geteuid() != 0:
            done = self.run_script(extra={"ADAPTERS_TEST": "0"})  # without the test hooks it needs root
            self.assertEqual(done.returncode, 2)
            self.assertIn("run this with sudo", done.stderr)
        self.assertEqual(self.run_script("--bogus").returncode, 2)
        self.assertEqual(self.run_script("--dry-run", "--check").returncode, 2)

    def test_nothing_secret_is_printed_or_read(self):
        done = self.run_script(extra={"GITHUB_TOKEN": "ghp_" + "x" * 36, "OPENAI_API_KEY": "sk-" + "y" * 40})
        self.assertEqual(done.returncode, 0)
        self.assertNotIn("ghp_", done.stdout + done.stderr)
        self.assertNotIn("sk-yyy", done.stdout + done.stderr)
        # npm runs with a clean environment: the caller's variables do not reach it
        self.assertNotIn("ghp_", "\n".join(self.log("npm.log")))


if __name__ == "__main__":
    unittest.main()
