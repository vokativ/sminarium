#!/usr/bin/env python3
"""Negative tests for inputs.lock.json (backlog §13): change one input at a time and expect build.py to fail on it.

Works on a reflink copy (cp --reflink=always, so btrfs or XFS) of the cache under a temporary HOME, and on a copy of the
three lab directories; the real cache and the checkout are only read. Changed files are replaced, never written in place.
Needs no SDK, JDK, Go or Zig. Takes about 5 minutes; deletes the sandbox at the end.

Usage: python3 lab/android-tools-lab/tests/inputs_lock_negative.py <new sandbox dir> <checkout> [<tools provenance> <auth provenance>]

The optional build-provenance.json files, from builds of this checkout on the real cache, add the --against tests. They
are used as written under the real HOME (only their lock digests are set to the sandbox's locks), must hold no path into the
cache, must match unchanged inputs under the sandbox's HOME, and must stop matching after a data-only change followed by
--update-lock. Also checked: harnesses.json in the relative form stage_harnesses.py writes since 19 October 2026.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

T, WT = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
REAL = Path.home() / ".phone-agent-harness-cache"
HOME = T / "hôme"   # non-ASCII: stage_harnesses.py writes such paths JSON-escaped
CACHE = HOME / ".phone-agent-harness-cache"
REPO = T / "repo"
ENV = {**os.environ, "HOME": str(HOME)}
results = []

if T.exists():
    sys.exit(f"{T} exists; give a new directory (it is deleted at the end)")
CACHE.mkdir(parents=True)
for sub in ("termux-aarch64-toolslab", "node-aarch64-debs", "node-aarch64-extract", "alpine-aarch64", "termux-aarch64-tools", "harnesses",
            "zxing-core-3.5.4.jar"):   # the jar: an input of the auth lab since the QR work; the suite failed without it
    subprocess.run(["cp", "-a", "--reflink=always", str(REAL / sub), str(CACHE / sub)], check=True)
staged = CACHE / "harnesses" / "harnesses.json"
staged.unlink()   # a copy, not a reflink write: replace the file
real_staged = (REAL / "harnesses" / "harnesses.json").read_text()
relocated = json.loads(json.dumps(json.loads(real_staged)).replace(json.dumps(str(REAL))[1:-1], json.dumps(str(CACHE))[1:-1]))
staged.write_text(json.dumps(relocated, indent=2) + "\n")   # as stage_harnesses.py writes it
# A cache staged before 19 October 2026 holds absolute paths: then the copy must exercise the JSON-escaped form.
if str(REAL) in real_staged and "\\u" not in staged.read_text():
    sys.exit("harnesses.json in the sandbox should hold JSON-escaped (non-ASCII) paths")
for lab in ("android-tools-lab", "android-auth-lab", "android-pi-node-probe", "android-lab-common"):   # every build.py imports android-lab-common/lab_retention.py
    shutil.copytree(WT / "lab" / lab, REPO / "lab" / lab, symlinks=True)


def run(lab, *args):
    done = subprocess.run([sys.executable, str(REPO / "lab" / lab / "build.py"), *args], env=ENV, capture_output=True, text=True)
    return done.returncode, (done.stdout + done.stderr).strip().splitlines()[-1] if (done.stdout + done.stderr).strip() else ""


def expect(name, lab, args, code_ok, needle):
    code, last = run(lab, *args)
    ok = (code == 0) == code_ok and needle in last
    results.append((name, ok, code, last[:300]))
    print(("PASS " if ok else "FAIL ") + name + f" (exit {code}): " + last[:300], flush=True)


def flip(path, offset=-1):
    """Replace the file with a copy that differs in one byte (never writes into shared extents). A JSON file's final
    newline becomes a space, so it still parses and the lock check is what fails."""
    data = bytearray(path.read_bytes())
    if path.suffix == ".json" and data.endswith(b"\n"):
        data[-1:] = b" "
    else:
        data[offset] ^= 0x01
    path.unlink()
    path.write_bytes(bytes(data))
    return bytes(data)


def restore(path, original):
    path.unlink()
    path.write_bytes(original)


TOOLS = CACHE / "termux-aarch64-toolslab"
AUTH_OUT = ["--output", str(T / "out-auth")]
VERIFY = ["--verify-only"]

# Tools lab: the repository's lock, unchanged, must hold (paths are relative to the cache).
expect("tools: unchanged copy verifies", "android-tools-lab", VERIFY, True, '"lock_updated": false')

lock = json.loads((WT / "lab/android-tools-lab/inputs.lock.json").read_text())
cases = [
    ("tools: one byte of an executable (usr/bin/jq)", TOOLS / "usr/bin/jq", "changed file termux-aarch64-toolslab/usr/bin/jq"),
    ("tools: one byte of a closure library", TOOLS / next(k for k in sorted(lock["files"]) if "/usr/lib/libz.so" in k).split("/", 1)[1],
     "changed file termux-aarch64-toolslab/usr/lib/libz.so"),
    ("tools: one byte of a Python stdlib file", TOOLS / "usr/lib/python3.14/json/__init__.py", "changed tree termux-aarch64-toolslab/usr/lib/python3.14"),
    ("tools: one byte of a wheel file", TOOLS / "wheels/site-packages/six.py", "changed tree termux-aarch64-toolslab/wheels/site-packages"),
    ("tools: one byte of a shell script in bin/", TOOLS / next(k for k in sorted(lock["files"]) if k.startswith("termux-aarch64-toolslab/usr/bin/")
                                                              and not k.endswith(("jq",)) and (REAL / k).read_bytes()[:2] == b"#!").split("/", 1)[1],
     "changed file termux-aarch64-toolslab/usr/bin/"),
    ("tools: inputs.json", TOOLS / "inputs.json", "changed file termux-aarch64-toolslab/inputs.json"),
]
for name, path, needle in cases:
    original = path.read_bytes()
    flip(path)
    expect(name, "android-tools-lab", VERIFY, False, needle)
    restore(path, original)

# A full (non-verify) build stops at the same check, before the shim, SDK or APK.
path = TOOLS / "usr/bin/jq"
original = path.read_bytes()
flip(path, 100)
expect("tools: default build fails too", "android-tools-lab", ["--output", str(T / "out-tools")], False, "changed file termux-aarch64-toolslab/usr/bin/jq")
restore(path, original)

extra = TOOLS / "usr/share/git-core/templates/extra-file"
extra.write_text("new\n")
expect("tools: a new file in a data tree", "android-tools-lab", VERIFY, False, "(16 -> 17 entries)")
extra.unlink()

link = next(k for k in sorted(lock["links"]) if k.startswith("termux-aarch64-toolslab/usr/bin/"))
link_path, target = CACHE / link, os.readlink(CACHE / link)
link_path.unlink()
os.symlink("jq", link_path)
expect("tools: a retargeted symlink", "android-tools-lab", VERIFY, False, "changed link " + link)
link_path.unlink()
os.symlink(target, link_path)

repo_lock = REPO / "lab/android-tools-lab/inputs.lock.json"
saved = repo_lock.read_text()
edited = json.loads(saved)
removed = sorted(edited["files"])[0]
del edited["files"][removed]
edited["files"]["termux-aarch64-toolslab/usr/bin/not-read"] = "0" * 64
repo_lock.write_text(json.dumps(edited))
expect("tools: lock lacks an input", "android-tools-lab", VERIFY, False, "unlisted file " + removed)
expect("tools: lock lists a file not read", "android-tools-lab", VERIFY, False, "listed file not read: termux-aarch64-toolslab/usr/bin/not-read")
repo_lock.unlink()
expect("tools: no lock", "android-tools-lab", VERIFY, False, "inputs.lock.json missing: run build.py --update-lock")
repo_lock.write_text(saved)
expect("tools: restored copy verifies", "android-tools-lab", VERIFY, True, '"lock_updated": false')

# Auth lab: harnesses.json now points into the copy (another HOME); the committed lock must still hold.
expect("auth: committed lock verifies under another HOME", "android-auth-lab", [*VERIFY, *AUTH_OUT], True, '"lock_updated": false')
expect("auth: --update-lock on the copy", "android-auth-lab", ["--update-lock", *AUTH_OUT], True, '"lock_updated": true')
expect("auth: copy verifies", "android-auth-lab", [*VERIFY, *AUTH_OUT], True, '"lock_updated": false')
NODE = CACHE / "node-aarch64-extract/data/data/com.termux/files/usr"
# Fixtures come from the active versions in harnesses.json, not from a glob: older versions stay in the cache.
manifest = json.loads(staged.read_text())
for entry in manifest.values():   # relative to harnesses.json's directory when staged since 19 October 2026
    for item in entry.get("files", {}).values():
        item["path"] = str(staged.parent / item["path"])
    if "install" in entry:
        entry["install"] = str(staged.parent / entry["install"])
pi_file = Path(manifest["pi"]["install"]) / "node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js"
inactive = CACHE / "harnesses/pi-0.0.1" / pi_file.relative_to(manifest["pi"]["install"])
inactive.parent.mkdir(parents=True)
shutil.copyfile(pi_file, inactive)
flip(inactive)
expect("auth: an inactive older Pi version is not an input", "android-auth-lab", [*VERIFY, *AUTH_OUT], True, '"lock_updated": false')
cases = [
    ("auth: one byte of Node (unpinned before §13)", NODE / "bin/node", "changed file node-aarch64-extract/data/data/com.termux/files/usr/bin/node"),
    ("auth: one byte of a Node library", NODE / "lib/libcares.so", "changed file node-aarch64-extract/data/data/com.termux/files/usr/lib/libcares.so"),
    ("auth: one byte of a Pi node_modules file", pi_file, "changed tree harnesses/pi-"),
    ("auth: harnesses.json", staged, "changed file harnesses/harnesses.json"),
    ("auth: one byte of a harness (in-code pin from harnesses.json)", Path(manifest["codex"]["files"]["codex"]["path"]),
     "Pinned executable changed"),
    ("auth: toolset input, through the tools lab's lock", TOOLS / "usr/bin/jq", "changed file termux-aarch64-toolslab/usr/bin/jq"),
]
for name, path, needle in cases:
    original = path.read_bytes()
    flip(path, len(original) // 2 if path.suffix != ".json" else -1)
    expect(name, "android-auth-lab", [*VERIFY, *AUTH_OUT], False, needle)
    restore(path, original)
expect("auth: restored copy verifies", "android-auth-lab", [*VERIFY, *AUTH_OUT], True, '"lock_updated": false')

# --against: an earlier build's provenance, moved to the sandbox's paths (and, for the auth lab, its own lock).
if len(sys.argv) == 5:
    import hashlib
    earlier = {}
    for lab, source in (("android-tools-lab", sys.argv[3]), ("android-auth-lab", sys.argv[4])):
        text = Path(source).read_text()
        bare = "/" + REAL.name   # an absolute path into any cache, raw or JSON-escaped
        ok = bare not in text and json.dumps(bare)[1:-1] not in text
        results.append((f"{lab}: provenance holds no path into the cache", ok, 0, source))
        print(("PASS " if ok else "FAIL ") + f"{lab}: provenance holds no path into the cache: {source}", flush=True)
        provenance = json.loads(text)
        data = (REPO / "lab" / lab / "inputs.lock.json").read_bytes()
        provenance["inputs_lock"] = {"path": f"lab/{lab}/inputs.lock.json", "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
        earlier[lab] = T / f"earlier-{lab}.json"
        earlier[lab].write_text(json.dumps(provenance))
        old = json.loads(json.dumps({k: v for k, v in provenance.items() if k != "inputs_lock"}))   # a deep copy
        old.get("toolset", {}).pop("inputs_lock", None)
        earlier[lab + "-old"] = T / f"earlier-{lab}-old.json"
        earlier[lab + "-old"].write_text(json.dumps(old))
        # As a build from before 19 October 2026 wrote it under another HOME: absolute paths into that HOME's cache,
        # here one that itself lies under a directory named like the cache.
        legacy = json.dumps(provenance).replace('"<cache>', '"/x/.phone-agent-harness-cache/legacy/.phone-agent-harness-cache')
        earlier[lab + "-legacy"] = T / f"earlier-{lab}-legacy.json"
        earlier[lab + "-legacy"].write_text(legacy)
    expect("tools: --against an unchanged build", "android-tools-lab", [*VERIFY, "--against", str(earlier["android-tools-lab"])],
           True, '"complete": true, "differences": {}')
    expect("auth: --against an unchanged build", "android-auth-lab", [*VERIFY, *AUTH_OUT, "--against", str(earlier["android-auth-lab"])],
           True, '"complete": true, "differences": {}')
    # Node from another cache (--node-usr): a new-format provenance keeps that path absolute on purpose, and a build of
    # the same inputs must still match it (PR #29 review, P29-6).
    external = T / "mnt" / ".phone-agent-harness-cache" / "node-aarch64-extract"
    external.parent.mkdir(parents=True)
    subprocess.run(["cp", "-a", "--reflink=always", str(CACHE / "node-aarch64-extract"), str(external)], check=True)
    node_usr = ["--node-usr", str(external / "data/data/com.termux/files/usr")]
    auth_lock_path = REPO / "lab/android-auth-lab/inputs.lock.json"
    saved_auth_lock = auth_lock_path.read_bytes()
    expect("auth: --update-lock with Node from another cache", "android-auth-lab", ["--update-lock", *node_usr, *AUTH_OUT], True,
           '"lock_updated": true')
    own = json.loads(earlier["android-auth-lab"].read_text().replace('"<cache>/node-aarch64-extract/', f'"{external}/'))
    data = auth_lock_path.read_bytes()
    own["inputs_lock"] = {"path": "lab/android-auth-lab/inputs.lock.json", "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
    earlier["android-auth-lab-external"] = T / "earlier-android-auth-lab-external.json"
    earlier["android-auth-lab-external"].write_text(json.dumps(own))
    expect("auth: --against its own provenance with Node from another cache", "android-auth-lab",
           [*VERIFY, *node_usr, *AUTH_OUT, "--against", str(earlier["android-auth-lab-external"])], True,
           '"complete": true, "differences": {}')
    # The same build as written before 19 October 2026: absolute paths, this cache under another HOME (P29-7).
    legacy_own = json.dumps(own).replace('"<cache>', '"/home/legacy/.phone-agent-harness-cache')
    earlier["android-auth-lab-external-legacy"] = T / "earlier-android-auth-lab-external-legacy.json"
    earlier["android-auth-lab-external-legacy"].write_text(legacy_own)
    expect("auth: --against a legacy provenance with Node from another cache", "android-auth-lab",
           [*VERIFY, *node_usr, *AUTH_OUT, "--against", str(earlier["android-auth-lab-external-legacy"])], True,
           '"complete": true, "differences": {}')
    auth_lock_path.write_bytes(saved_auth_lock)
    expect("tools: --against a legacy build with absolute paths under another HOME", "android-tools-lab",
           [*VERIFY, "--against", str(earlier["android-tools-lab-legacy"])], True, '"complete": true, "differences": {}')
    expect("auth: --against a legacy build with absolute paths under another HOME", "android-auth-lab",
           [*VERIFY, *AUTH_OUT, "--against", str(earlier["android-auth-lab-legacy"])], True, '"complete": true, "differences": {}')
    # harnesses.json in both forms, absolute (staged before 19 October 2026) and relative (stage_harnesses.py now), built
    # from the sandbox's copy whichever form the real cache holds. Each must resolve to the same inputs: accepted with
    # --update-lock, it compares with the earlier build either fully or with the lock digest as the only difference.
    original, auth_lock = staged.read_bytes(), (REPO / "lab/android-auth-lab/inputs.lock.json").read_bytes()
    for form in ("absolute", "relative"):
        fixture = json.loads(original)
        def convert(path):
            path = staged.parent / path   # an absolute path stays as it is
            return str(path) if form == "absolute" else path.relative_to(staged.parent).as_posix()
        for entry in fixture.values():
            for item in entry.get("files", {}).values():
                item["path"] = convert(item["path"])
            if "install" in entry:
                entry["install"] = convert(entry["install"])
        restore(staged, (json.dumps(fixture, indent=2) + "\n").encode())
        expect(f"auth: {form} harnesses.json, --update-lock", "android-auth-lab", ["--update-lock", *AUTH_OUT], True,
               '"lock_updated": true')
        # Only harnesses.json's own entry may change in the lock: every harness file and Pi tree has the same key.
        before, after = json.loads(auth_lock), json.loads((REPO / "lab/android-auth-lab/inputs.lock.json").read_bytes())
        moved = sorted(f"{section}/{key}" for section in ("files", "links", "trees")
                       for key in before[section].keys() | after[section].keys()
                       if before[section].get(key) != after[section].get(key))
        ok = set(moved) <= {"files/harnesses/harnesses.json"}
        results.append((f"auth: {form} harnesses.json, lock differs in its own entry at most", ok, 0, ", ".join(moved)))
        print(("PASS " if ok else "FAIL ") + f"auth: {form} harnesses.json, lock differs in its own entry at most: "
              + (", ".join(moved) or "no change"), flush=True)
        code, last = run("android-auth-lab", *VERIFY, *AUTH_OUT, "--against", str(earlier["android-auth-lab"]))
        ok = (code == 0 and '"complete": true, "differences": {}' in last) or \
             (code != 0 and last.endswith(f"{earlier['android-auth-lab']}: inputs_lock"))
        results.append((f"auth: {form} harnesses.json, same inputs as the earlier build", ok, code, last[:300]))
        print(("PASS " if ok else "FAIL ") + f"auth: {form} harnesses.json, same inputs as the earlier build (exit {code}): "
              + last[:300], flush=True)
    restore(staged, original)
    (REPO / "lab/android-auth-lab/inputs.lock.json").write_bytes(auth_lock)
    expect("tools: --against a build before the locks is partial", "android-tools-lab",
           [*VERIFY, "--against", str(earlier["android-tools-lab-old"])], True, "Partial comparison")
    # Data-only change, accepted into the lock: only the lock digest can tell the builds apart.
    path = TOOLS / "wheels/site-packages/six.py"
    original = path.read_bytes()
    flip(path)
    expect("tools: --update-lock after a data-only change", "android-tools-lab", ["--update-lock"], True, '"lock_updated": true')
    expect("tools: --against after a data-only change", "android-tools-lab", [*VERIFY, "--against", str(earlier["android-tools-lab"])],
           False, "Inputs do not reproduce")
    expect("auth: --against after a toolset data-only change", "android-auth-lab",
           [*VERIFY, *AUTH_OUT, "--against", str(earlier["android-auth-lab"])], False, "toolset.inputs_lock")
    restore(path, original)
    (REPO / "lab/android-tools-lab/inputs.lock.json").write_text(saved)
else:
    print("SKIP --against tests (no provenance files given)")

# tree.zip depends only on locked content: touching and chmod-ing every input leaves it byte-identical. Zig is not
# available under the temporary HOME, so the exec shim step copies an aarch64 library in its place.
code = subprocess.run([sys.executable, "-c", f"""
import importlib.util, os, shutil, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("t", {str(REPO / 'lab/android-tools-lab/build.py')!r})
t = importlib.util.module_from_spec(spec); spec.loader.exec_module(t)
stand_in = t.STAGE / "usr/lib/libz.so.1.3.2"
t.h.run_command = lambda actual, recorded, commands, environment: shutil.copyfile(stand_in, actual[actual.index("-o") + 1])
def tree_zip(name):
    staging = Path({str(T)!r}) / name
    staging.mkdir()
    return t.collect_tools(staging, [], dict(os.environ))["native_map"]["tree_zip_sha256"]
first = tree_zip("zip1")
for root in [t.STAGE / "usr/lib/python3.14", t.STAGE / "wheels", t.STAGE / "usr/bin"]:
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            os.utime(path, (1e9, 1e9)); os.chmod(path, path.stat().st_mode ^ 0o004)
second = tree_zip("zip2")
print(first, second)
sys.exit(0 if first == second else 1)
"""], env=ENV, capture_output=True, text=True)
results.append(("tree.zip ignores mtime and mode", code.returncode == 0, code.returncode, code.stdout.strip()))
print(("PASS " if code.returncode == 0 else "FAIL ") + "tree.zip ignores mtime and mode: " + code.stdout.strip() + code.stderr[-300:], flush=True)

# portable() maps a cache path under any HOME, including one whose earlier component only starts with the cache's name.
code = subprocess.run([sys.executable, "-c", f"""
import importlib.util, json
spec = importlib.util.spec_from_file_location("t", {str(REPO / 'lab/android-tools-lab/build.py')!r})
t = importlib.util.module_from_spec(spec); spec.loader.exec_module(t)
here = str(t.CACHE)
earlier = {{"/srv/.phone-agent-harness-cache-backup/u/.phone-agent-harness-cache/harnesses/codex-0.163.0/codex":
               "<cache>/harnesses/codex-0.163.0/codex",
           "/x/.phone-agent-harness-cache/u/.phone-agent-harness-cache/harnesses/codex/codex": "<cache>/harnesses/codex/codex",
           "/home/u/.phone-agent-harness-cache": "<cache>",
           "/srv/.phone-agent-harness-cache-backup/x": "/srv/.phone-agent-harness-cache-backup/x",
           "/opt/node/usr/bin/node": "/opt/node/usr/bin/node", "harnesses/pi-1.3.0": "harnesses/pi-1.3.0"}}
current = {{here + "/harnesses/codex-0.163.0/codex": "<cache>/harnesses/codex-0.163.0/codex", here: "<cache>",
           "/mnt/other/.phone-agent-harness-cache/node-aarch64-extract/bin/node":
               "/mnt/other/.phone-agent-harness-cache/node-aarch64-extract/bin/node"}}
wrong = {{k: t.portable(k, True) for k, v in earlier.items() if t.portable(k, True) != v}}
wrong.update({{k: t.portable(k) for k, v in current.items() if t.portable(k) != v}})
nested = t.portable({{"a": [{{"source": here + "/z"}}]}}) == {{"a": [{{"source": "<cache>/z"}}]}}
print(json.dumps(wrong), nested)
raise SystemExit(0 if not wrong and nested else 1)
"""], env=ENV, capture_output=True, text=True)
results.append(("portable() maps whole path components", code.returncode == 0, code.returncode, code.stdout.strip()))
print(("PASS " if code.returncode == 0 else "FAIL ") + "portable() maps whole path components: " + code.stdout.strip()
      + code.stderr[-300:], flush=True)

# stage_harnesses.py records paths relative to harnesses.json's directory (nothing is fetched: save() only).
code = subprocess.run([sys.executable, "-c", f"""
import importlib.util, json
spec = importlib.util.spec_from_file_location("s", {str(REPO / 'lab/android-auth-lab/stage_harnesses.py')!r})
s = importlib.util.module_from_spec(spec); spec.loader.exec_module(s)
print(json.dumps(s.save(s.CACHE / "probe-1.0" / "probe", b"probe")["path"]))
"""], env=ENV, capture_output=True, text=True)
ok = code.returncode == 0 and code.stdout.strip() == '"probe-1.0/probe"'
results.append(("stage_harnesses.py writes relative paths", ok, code.returncode, code.stdout.strip()))
print(("PASS " if ok else "FAIL ") + "stage_harnesses.py writes relative paths: " + code.stdout.strip() + code.stderr[-300:], flush=True)

# Bytes changed between selection and packaging.
code = subprocess.run([sys.executable, "-c", f"""
import importlib.util, zipfile, io, sys
spec = importlib.util.spec_from_file_location("t", {str(REPO / 'lab/android-tools-lab/build.py')!r})
t = importlib.util.module_from_spec(spec); spec.loader.exec_module(t)
from pathlib import Path
p = Path({str(T / 'probe.bin')!r}); p.write_bytes(b"abc")
try:
    t.zip_verified(zipfile.ZipFile(io.BytesIO(), "w"), p, "x", "0" * 64); print("no error"); sys.exit(1)
except ValueError as e:
    print(e)
lock = t.InputLock(Path({str(T / 'lock.json')!r}), [])
lock.file(p, "0" * 64)
try:
    lock.verify(p, p.read_bytes()); print("no error"); sys.exit(1)
except ValueError as e:
    print(e)
try:
    lock.file(p, "1" * 64); print("no error"); sys.exit(1)
except ValueError as e:
    print(e)
"""], env=ENV, capture_output=True, text=True)
ok = code.returncode == 0 and code.stdout.count("Input changed during the build") == 3
results.append(("changed between selection and packaging (zip_verified, verify, file)", ok, code.returncode, code.stdout.strip()))
print(("PASS " if ok else "FAIL ") + "changed between selection and packaging: " + code.stdout.strip().replace("\n", " | ") + code.stderr[-300:])

print(f"\n{sum(ok for _, ok, _, _ in results)}/{len(results)} passed")
shutil.rmtree(T)
sys.exit(0 if all(ok for _, ok, _, _ in results) else 1)
