#!/usr/bin/env python3
"""Package the tools lab: Termux command-line tools, Python and document/media tools for arm64.

Inputs come from stage.py (verified Termux packages and PyPI wheels); nothing is downloaded and no ELF is
patched. Every ELF goes into lib/arm64-v8a/ so Android installs it where the app may execute it; data
files go into assets/tree.zip and are extracted to files/usr at first run, with symlinks back to the ELFs.
"""
import argparse
import datetime
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import sys
import tarfile
import uuid
import zipfile

SOURCE = Path(__file__).resolve().parent
# Java shared by both labs (HarnessEnv, ProcessSupervisor, LabFiles); recorded in provenance under "android-lab-common/".
COMMON = SOURCE.parent / "android-lab-common"
sys.path.insert(0, str(COMMON))
import lab_retention  # noqa: E402  (run-directory retention, free-space check, --stream: shared with the other build.py scripts)
import release_build  # noqa: E402  (applicationId freeze: docs/RELEASE_BUILD.md; the tools lab has no release mode)
import native_alignment  # noqa: E402  (16 KB page check of every native file, with the dated exceptions list: backlog §15, #42)
COMMON_JAVA = tuple(f"src/com/vokativ/phoneagent/lab/{name}.java" for name in ("HarnessEnv", "LabFiles", "ProcessSupervisor"))
STAGE = Path.home() / ".phone-agent-harness-cache" / "termux-aarch64-toolslab"
PACKAGE = "com.vokativ.phoneagent.toolslab"
ABI = "arm64-v8a"
PREFIX = "data/data/com.termux/files/usr/"
# Provided by Android itself (public NDK libraries).
SYSTEM_LIBS = {"libc.so", "libm.so", "libdl.so", "liblog.so", "libandroid.so", "libEGL.so", "libGLESv2.so",
               "libGLESv3.so", "libOpenSLES.so", "libmediandk.so", "libvulkan.so", "libjnigraphics.so", "libaaudio.so",
               "libnativewindow.so", "libcamera2ndk.so", "libsync.so"}
# Android system libraries whose loader graph pulls in /system/lib64/libdng_sdk.so -> /system/lib64/libjxl.so on Android 17 (Dec 2026 update, backlog §62).
SYSTEM_JXL_COLLIDERS = {"libandroid.so", "libjnigraphics.so", "libcamera2ndk.so", "libOpenSLES.so"}
PIP_CERT = "lib/python3.14/site-packages/pip/_vendor/certifi/cacert.pem"
WHEEL_CERT = "lib/python3.14/site-packages/certifi/cacert.pem"


def check_jxl_collision(libraries, needed_by_elf):
    """Fail if unversioned libjxl.so is packaged alongside any ELF needing a SYSTEM_JXL_COLLIDERS library (backlog §62)."""
    if "libjxl.so" not in libraries:
        return
    colliders = sorted(name for name, needed in needed_by_elf.items() if SYSTEM_JXL_COLLIDERS.intersection(needed))
    if colliders:
        raise ValueError("Unversioned libjxl.so clashes with Android's /system/lib64/libjxl.so via "
                         f"{', '.join(colliders[:5])}; use a versioned libjxl SONAME or drop the dependency (backlog §62)")
GROUP_ORDER = ["base", "python", "documents", "media"]
# Data trees (relative to usr/) each group needs at run time. ELF files inside them are packaged natively.
TREES = {
    "base": ["share/misc/magic.mgc", "libexec/git-core/git-remote-http", "share/git-core/templates"],
    # ossl-modules: OpenSSL's legacy provider, which cryptography loads at import (RC4, Blowfish, ... for old files).
    "python": ["lib/python3.14", "lib/ossl-modules"],
    "documents": ["share/poppler"],
    "media": ["etc/ImageMagick-7", "lib/ImageMagick-7.1.2", "share/ImageMagick-7", "etc/fonts"],
}
PYTHON_SKIP = {"test", "idlelib", "tkinter", "turtledemo", "__phello__", "config-3.14-aarch64-linux-android"}
# Packages' own test suites ("tests" directories of numpy, pandas, SciPy, matplotlib: about 57 MB), never imported at run time.
SITE_SKIP = {"tests"}
# Every cache file the build reads, with its SHA-256 (backlog §13). The auth lab checks it too, for the toolset.
LOCK = SOURCE / "inputs.lock.json"
CACHE = STAGE.parent

_spec = importlib.util.spec_from_file_location("pi_node_build", SOURCE.parent / "android-pi-node-probe" / "build.py")
h = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(h)


class InputLock:
    """The cache files a build reads, checked against an inputs.lock.json (backlog §13).

    Files are listed by path relative to the cache with their SHA-256, symlinks with their target. Files and links under
    a tree root (large data trees such as Python's library) count as one digest per tree. check() fails on any input
    that is unlisted, changed, or listed but no longer read; with update it rewrites the lock instead."""

    def __init__(self, path, trees):
        self.path, self.trees = path, sorted(self.relative(tree) for tree in trees)
        self.files, self.links = {}, {}

    @staticmethod
    def relative(path):
        path = Path(path).absolute()
        return path.relative_to(CACHE).as_posix() if path.is_relative_to(CACHE) else str(path)

    def file(self, path, sha256):
        """Record a file the build read, by the SHA-256 of the bytes it read (a symlink is recorded with its target)."""
        if Path(path).is_symlink():
            self.link(path)
            path = Path(path).resolve()
        key = self.relative(path)
        if self.files.setdefault(key, sha256) != sha256:
            raise ValueError("Input changed during the build: " + key)

    def link(self, path):
        self.links[self.relative(path)] = os.readlink(path)

    def verify(self, path, data):
        """Check bytes about to be packaged against what was recorded when the file was selected."""
        key = self.relative(Path(path).resolve() if Path(path).is_symlink() else path)
        if hashlib.sha256(data).hexdigest() != self.files.get(key):
            raise ValueError("Input changed during the build: " + key)

    def listing(self):
        files, links, trees = {}, {}, {tree: [] for tree in self.trees}
        for flat, entries, prefix in ((files, self.files, ""), (links, self.links, "-> ")):
            for key, value in entries.items():
                tree = next((t for t in self.trees if key.startswith(t + "/")), None)
                if tree:
                    trees[tree].append(f"{key[len(tree) + 1:]}\t{prefix}{value}\n")
                else:
                    flat[key] = value
        return {"schema": 1, "cache": "~/" + CACHE.relative_to(Path.home()).as_posix(), "files": files, "links": links,
                "trees": {tree: {"entries": len(lines), "sha256": hashlib.sha256("".join(sorted(lines)).encode()).hexdigest()}
                          for tree, lines in trees.items()}}

    def check(self, update=False):
        """Compare what was read with the lock (or rewrite the lock); returns the lock's path and digest."""
        actual, name = self.listing(), self.path.relative_to(h.REPOSITORY).as_posix()
        if update:
            self.path.write_text(json.dumps(actual, indent=1, sort_keys=True) + "\n")
        elif not self.path.exists():
            raise ValueError(f"{name} missing: run build.py --update-lock")
        else:
            expected, problems = json.loads(self.path.read_text()), []
            for section in ("files", "links", "trees"):
                want, got = expected.get(section, {}), actual[section]
                for key in sorted(set(want) | set(got)):
                    if key not in want:
                        problems.append(f"unlisted {section[:-1]} {key}")
                    elif key not in got:
                        problems.append(f"listed {section[:-1]} not read: {key}")
                    elif want[key] != got[key]:
                        problems.append(f"changed {section[:-1]} {key}" + (
                            f" ({want[key]['entries']} -> {got[key]['entries']} entries)" if section == "trees" else ""))
            if problems:
                raise ValueError(f"{len(problems)} inputs differ from {name} (re-staged cache? after a deliberate re-stage, "
                                 "run build.py --update-lock and commit the lock): " + "; ".join(problems[:20])
                                 + ("; ..." if len(problems) > 20 else ""))
        return {"path": name, **h.digest(self.path)}


def zip_verified(archive, source, name, sha256):
    """h.zip_stream, failing if the file no longer has the SHA-256 it was selected (and locked) with."""
    info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | 0o444) << 16
    digest = hashlib.sha256()
    with archive.open(info, "w", force_zip64=source.stat().st_size >= 2 ** 31) as destination, source.open("rb") as original:
        for block in iter(lambda: original.read(h.CHUNK), b""):
            digest.update(block)
            destination.write(block)
    if digest.hexdigest() != sha256:
        raise ValueError("Input changed during the build: " + str(source))


def compare_provenance(earlier, current):
    """Fields of an earlier build-provenance.json that the inputs no longer reproduce ("a.b" names a nested field), and
    the fields it does not record (builds before the locks have no "inputs_lock", so their data trees cannot be
    compared). Entries of kind "shim" are build outputs, not inputs, and are left out."""
    differences, unrecorded = {}, []
    for field, value in current.items():
        before = earlier
        for part in field.split("."):
            before = before.get(part) if isinstance(before, dict) else None
        if before is None:
            unrecorded.append(field)
            continue
        if isinstance(before, list):
            before = [item for item in before if not (isinstance(item, dict) and item.get("kind") == "shim")]
        if before == value:
            continue
        if isinstance(before, list) and isinstance(value, list):
            old = {json.dumps(item, sort_keys=True) for item in before}
            new = {json.dumps(item, sort_keys=True) for item in value}
            differences[field] = {"only_earlier": len(old - new), "only_now": len(new - old),
                                  "examples_now": sorted(new - old)[:3]}
        else:
            differences[field] = "differs"
    return differences, unrecorded


def report_against(report, against, current):
    """Add the comparison with an earlier provenance to a --verify-only report; fail on any difference."""
    report["against"] = str(Path(against).resolve())
    text = Path(against).read_text()
    # A provenance written since 19 October 2026 already says "<cache>/…" and keeps paths outside its cache absolute on
    # purpose: compare it with what this build would write. One from before holds absolute paths, perhaps under another
    # HOME: map both sides by the same rule, so a --node-usr elsewhere or a symlinked cache compares alike.
    if '"<cache>' in text:
        earlier, now = json.loads(text), portable(current)
    else:
        earlier, now = portable(json.loads(text), True), portable(current, True)
    report["differences"], report["not_in_earlier"] = compare_provenance(earlier, now)
    # Without the lock digests, changed data-tree contents (not in any other field) would go unnoticed.
    report["complete"] = not report["not_in_earlier"]
    print(json.dumps(report, sort_keys=True))
    if report["differences"]:
        raise ValueError("Inputs do not reproduce " + report["against"] + ": " + ", ".join(report["differences"]))
    if not report["complete"]:
        print("Partial comparison: the earlier provenance does not record " + ", ".join(report["not_in_earlier"]),
              file=sys.stderr)


def elf_info(data):
    """Program headers and dynamic section of an aarch64 ELF64 (read only; never fails on alignment)."""
    if data[:7] != b"\x7fELF\x02\x01\x01":
        return None
    header = struct.unpack_from("<16sHHIQQQIHHHHHH", data)
    if header[2] != 183:
        raise ValueError("Not aarch64")
    loads, dynamic, interpreter = [], [], None
    for index in range(header[10]):
        kind, _, offset, virtual, _, file_size, _, alignment = struct.unpack_from("<IIQQQQQQ", data, header[5] + index * 56)
        if kind == 1:
            loads.append((offset, virtual, file_size, alignment))
        elif kind == 3:
            interpreter = data[offset:offset + file_size].rstrip(b"\0").decode()
        elif kind == 2:
            for position in range(offset, offset + file_size, 16):
                tag, value = struct.unpack_from("<qQ", data, position)
                if tag == 0:
                    break
                dynamic.append((tag, value))

    def string(value):
        address = next(v for t, v in dynamic if t == 5)
        base = next(o + address - v for o, v, s, _ in loads if v <= address < v + s)
        return data[base + value:data.index(b"\0", base + value)].decode()

    return {"type": header[1], "interpreter": interpreter,
            "align_16k": all(a >= 16384 and o % 16384 == v % 16384 for o, v, _, a in loads),
            "needed": [string(v) for t, v in dynamic if t == 1],
            "soname": next((string(v) for t, v in dynamic if t == 14), None)}


def package_files(pins, lock):
    """{package: [paths relative to usr/]} from exactly the .debs pinned in inputs.json, each checked against its
    hash (the debs/ cache also keeps archives of earlier versions, which must not supply an inventory)."""
    files = {}
    for pin in pins:
        data = (STAGE / "debs" / pin["filename"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != pin["sha256"]:
            raise ValueError("Staged .deb changed: " + pin["filename"])
        lock.file(STAGE / "debs" / pin["filename"], pin["sha256"])
        name = pin["package"]
        position, members = 8, []
        while position < len(data):
            header = data[position:position + 60]
            size, member = int(header[48:58]), header[:16].decode().strip().rstrip("/")
            position += 60
            if member.startswith("data.tar"):
                with tarfile.open(fileobj=io.BytesIO(data[position:position + size]), mode="r:*") as archive:
                    members = [m.name.lstrip("./")[len(PREFIX):] for m in archive
                               if m.name.lstrip("./").startswith(PREFIX) and not m.isdir()]
            position += size + size % 2
        files[name] = members
    return files


def zig_remap(source):
    """zig cc flags that keep the checkout path and the working directory out of the debug info (§13)."""
    return [f"-ffile-prefix-map={source}=.", "-fdebug-compilation-dir=."]


# zig_remap as recorded in provenance commands.
ZIG_REMAP_RECORDED = ["-ffile-prefix-map=<lab>=.", "-fdebug-compilation-dir=."]


def portable(value, earlier=False):
    """A provenance value with absolute paths into the harness cache written as "<cache>/…", so provenance does not
    depend on HOME (§13). For what this build records, only paths under this cache are mapped (a --node-usr in another
    cache stays absolute). An earlier provenance may come from another HOME or predate this (absolute paths): with
    earlier=True, a path is mapped from its last component named like the cache, which also fits a HOME that itself
    lies under such a directory. report_against uses it, on both sides, only against a provenance from before this change."""
    if isinstance(value, dict):
        return {k: portable(v, earlier) for k, v in value.items()}
    if isinstance(value, list):
        return [portable(v, earlier) for v in value]
    if isinstance(value, str) and value.startswith("/"):
        if earlier:
            parts = value.split("/")
            if CACHE.name in parts:   # whole components only, not a prefix of another directory's name
                last = len(parts) - 1 - parts[::-1].index(CACHE.name)
                return "/".join(["<cache>", *parts[last + 1:]])
        else:
            for root in dict.fromkeys((CACHE, CACHE.resolve())):
                if Path(value).is_relative_to(root):
                    return "/".join(["<cache>", *Path(value).relative_to(root).parts])
    return value


def provenance_native(entries):
    """The "native" records of build-provenance.json. The shim is built into the run's staging directory, so its source
    is recorded by name only: a path would name the run and differ between two builds of the same inputs (§13)."""
    return [{k: (("<staging>/" + Path(v).name if e["kind"] == "shim" else str(v)) if k == "source" else v)
             for k, v in e.items()} for e in entries]


def safe_name(text):
    return re.sub(r"[^A-Za-z0-9_]", "_", text)


def collect_tools(staging, commands, environment, update_lock=False):
    """Select the tools, their native closure and data tree, and check every input against inputs.lock.json; then
    write tree.zip, native-map.json and the exec shim into staging. Shared with the auth lab build. With staging None
    (--verify-only, --update-lock) stop after the check. Returns the native entries and summary data."""
    usr, wheels = STAGE / "usr", STAGE / "wheels" / "site-packages"
    lock = InputLock(LOCK, [usr / root for group in GROUP_ORDER for root in TREES[group] if not (usr / root).is_file()] + [wheels])
    raw = (STAGE / "inputs.json").read_bytes()
    lock.file(STAGE / "inputs.json", hashlib.sha256(raw).hexdigest())
    inputs = json.loads(raw)
    files = package_files(inputs["termux_debs"], lock)
    roots = {"base": h_groups(inputs, "base"), "python": h_groups(inputs, "python"),
             "documents": h_groups(inputs, "documents"), "media": h_groups(inputs, "media")}

    executables, aliases, scripts = {}, {}, {}   # bin name -> (group, usr-relative path)
    for group in GROUP_ORDER:
        for package in roots[group]:
            for relative in files.get(package, []):
                if not relative.startswith("bin/"):
                    continue
                name, path = relative[4:], usr / relative
                if "/" in name or not re.fullmatch(r"[A-Za-z0-9._+-]+", name) or name in executables or name in aliases:
                    continue
                if path.is_symlink():
                    aliases[name] = (group, os.readlink(path))
                    lock.link(path)
                elif path.is_file():
                    data = path.read_bytes()
                    info = elf_info(data)
                    (executables if info else scripts)[name] = (group, relative)
                    if not info:   # ELFs are recorded when packaged (add())
                        lock.file(path, hashlib.sha256(data).hexdigest())
    # Resolve alias chains to an executable; drop aliases to scripts or missing files.
    resolved = {}
    for name, (group, target) in aliases.items():
        seen = 0
        while target in aliases and seen < 8:
            target = aliases[target][1]; seen += 1
        if target in executables:
            resolved[name] = (group, target)

    # Data trees, with their ELF members (Python extension modules, ImageMagick coders, git helpers).
    tree_files, tree_elfs, tree_bytes = {}, {}, {g: 0 for g in GROUP_ORDER}
    for group in GROUP_ORDER:
        for root in TREES[group]:
            base = usr / root
            candidates = [base] if base.is_file() else sorted(p for p in base.rglob("*") if p.is_file() or p.is_symlink()) if base.exists() else []
            for path in candidates:
                relative = path.relative_to(usr).as_posix()
                parts = Path(relative).parts
                if root == "lib/python3.14" and (len(parts) > 2 and parts[2] in PYTHON_SKIP or "__pycache__" in parts
                                                 or parts[2:3] == ("site-packages",) and SITE_SKIP.intersection(parts[3:-1])):
                    continue
                if path.is_symlink():
                    continue
                data = path.read_bytes()
                if elf_info(data):
                    tree_elfs[relative] = group
                else:
                    tree_files[relative] = (group, path)
                    tree_bytes[group] += len(data)
                    lock.file(path, hashlib.sha256(data).hexdigest())
    for path in sorted(p for p in wheels.rglob("*") if p.is_file()):
        relative = "lib/python3.14/site-packages/" + path.relative_to(wheels).as_posix()
        if "__pycache__" not in relative and relative not in tree_files:
            data = path.read_bytes()
            if data[:4] == b"\x7fELF":   # a "pure-Python" wheel with a native library would bypass the 16 KB check (assets are not scanned)
                raise ValueError("Wheel file is an ELF, not pure Python: " + relative)
            tree_files[relative] = ("python", path)
            tree_bytes["python"] += len(data)
            lock.file(path, hashlib.sha256(data).hexdigest())
    for name, (group, relative) in scripts.items():
        tree_files[relative] = (group, usr / relative)
        tree_bytes[group] += (usr / relative).stat().st_size
    # Termux's pip replaces pip/_vendor/certifi/cacert.pem with an absolute symlink to /data/data/com.termux/.../cert.pem, skipped above.
    # Supply the pinned pure-Python certifi bundle at that path so pip's truststore SSL context initializes cleanly.
    if PIP_CERT not in tree_files and WHEEL_CERT in tree_files:
        cert_path = tree_files[WHEEL_CERT][1]
        tree_files[PIP_CERT] = ("python", cert_path)
        tree_bytes["python"] += cert_path.stat().st_size

    # Native closure over DT_NEEDED, counted per group in order.
    entries, missing, alignment, group_bytes, needed_by_elf = {}, set(), {}, {g: 0 for g in GROUP_ORDER}, {}
    def add(apk_name, path, group, kind, extra):
        data = path.read_bytes()
        info = elf_info(data)
        entries[apk_name] = {"apk_name": apk_name, "source": path, "group": group, "kind": kind, **extra,
                             "sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "align_16k": info["align_16k"]}
        if kind != "shim":
            lock.file(path, entries[apk_name]["sha256"])
        alignment[apk_name] = info["align_16k"]
        needed_by_elf[apk_name] = info["needed"]
        group_bytes[group] += len(data)
        return info
    pending = []
    for name, (group, relative) in executables.items():
        info = add("lib" + safe_name(name) + "_exec.so", usr / relative, group, "exec", {"name": name})
        pending += [(n, group) for n in info["needed"]]
    for relative, group in tree_elfs.items():
        stem = safe_name(Path(relative).name.split(".")[0])[:40]
        apk = "libt" + hashlib.sha256(relative.encode()).hexdigest()[:10] + "_" + stem + ".so"
        info = add(apk, usr / relative, group, "tree", {"path": relative})
        pending += [(n, group) for n in info["needed"]]
    libraries = {}
    while pending:
        needed, group = pending.pop(0)
        if needed in libraries or needed in SYSTEM_LIBS:
            continue
        path = usr / "lib" / needed
        if not path.exists():
            missing.add(needed); continue
        if path.is_symlink():
            lock.link(path)
        apk = h.native_filename(needed)
        libraries[needed] = apk
        info = add(apk, path.resolve(), group, "lib", {"soname": needed})
        pending += [(n, group) for n in info["needed"]]

    # 16 KB pages (backlog §15): a toolset file that cannot load on them stops every build and --verify-only here, for both labs.
    native_alignment.enforce([name for name, ok in alignment.items() if not ok], "toolset")
    check_jxl_collision(libraries, needed_by_elf)
    checked = lock.check(update_lock)
    collected = {"inputs": inputs, "entries": entries, "missing": missing, "alignment": alignment, "group_bytes": group_bytes,
                 "tree_bytes": tree_bytes, "scripts": scripts, "aliases": resolved, "lock": checked}
    if staging is None:
        return collected

    # Fixed time and mode, so tree.zip depends only on the locked content (the app ignores both: it marks bin/ executable).
    tree_zip = staging / "tree.zip"
    with zipfile.ZipFile(tree_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for relative, (group, path) in sorted(tree_files.items()):
            data = path.read_bytes()
            lock.verify(path, data)
            info = zipfile.ZipInfo(relative, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | (0o755 if relative.startswith("bin/") else 0o644)) << 16
            archive.writestr(info, data, zipfile.ZIP_DEFLATED, 6)
    shim = staging / "libexec_compat.so"
    h.run_command(["mise", "exec", "zig@0.15", "--", "zig", "cc", "-target", "aarch64-linux-none", "-shared", "-fPIC",
                   "-nostdlib", "-O2", "-Wl,--allow-shlib-undefined", "-Wl,-z,max-page-size=16384",
                   "-Wl,-soname,libexec_compat.so", *zig_remap(SOURCE), "-o", shim, SOURCE / "native/exec-compat/exec_compat.c"],
                  ["zig@0.15", "cc", "-target", "aarch64-linux-none", "-shared", "-nostdlib", *ZIG_REMAP_RECORDED,
                   "-o", "libexec_compat.so", "native/exec-compat/exec_compat.c"], commands, environment)
    add("libexec_compat.so", shim, "base", "shim", {})
    native_map = {"exec": {e["name"]: e["apk_name"] for e in entries.values() if e["kind"] == "exec"},
                  "alias": {name: entries["lib" + safe_name(target) + "_exec.so"]["apk_name"] for name, (_, target) in resolved.items()},
                  "lib": libraries,
                  "tree": {e["path"]: e["apk_name"] for e in entries.values() if e["kind"] == "tree"},
                  "tree_zip_sha256": h.digest(tree_zip)["sha256"]}
    native_map["scripts"] = sorted(scripts)
    h.save_json(staging / "native-map.json", native_map)

    return {**collected, "native_map": native_map, "tree_zip": tree_zip}


def provenance_inputs(collected):
    """The provenance fields that come from the inputs alone, as build() records them; --verify-only compares them."""
    return {"inputs": collected["inputs"], "missing_libraries": sorted(collected["missing"]),
            "not_16k_aligned": sorted(n for n, ok in collected["alignment"].items() if not ok),
            "native": provenance_native(collected["entries"].values()),
            "scripts": sorted(collected["scripts"]), "aliases": sorted(collected["aliases"]),
            "inputs_lock": collected["lock"]}


def verify_inputs(arguments):
    """--verify-only and --update-lock: check the cache against the lock (or rewrite it) without building."""
    collected = collect_tools(None, [], os.environ.copy(), arguments.update_lock)
    report = {"inputs_lock": collected["lock"], "lock_updated": arguments.update_lock, "native_files": len(collected["entries"])}
    if arguments.against:
        report_against(report, arguments.against, provenance_inputs(collected))
    else:
        print(json.dumps(report, sort_keys=True))


def build(arguments):
    release_build.require_frozen_package("toolslab", PACKAGE, SOURCE / "AndroidManifest.xml")
    os.umask(0o077)
    keep, min_free = lab_retention.limits(arguments)
    lab_retention.keep_pinned_limit(arguments)   # a bad --keep-pinned / PBA_LAB_KEEP_PINNED fails the build here, not silently in prune
    output, key_directory = lab_retention.resolve_output(arguments, "tools", h.private_output)
    if arguments.verify_only or arguments.update_lock:
        # No run directory here, so nothing is "current": a killed verify-*/run-* past the retention grace goes first, as in every build.
        lab_retention.prune(output, keep, keep_pinned=getattr(arguments, "keep_pinned", None), current=None)
        return verify_inputs(arguments)
    lab_retention.check_free_space(output, min_free)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run = output / ("run-" + stamp + "-" + uuid.uuid4().hex[:12])
    build_run = lab_retention.BuildRun(run)   # the directory, its lock (held to the end of the build), staging/
    staging = build_run.staging
    commands, environment = [], os.environ.copy()
    try:
        # First thing: whatever an earlier build left behind (a killed run-* past the retention grace) goes now.
        lab_retention.prune(output, keep, keep_pinned=getattr(arguments, "keep_pinned", None), current=run)
        collected = collect_tools(staging, commands, environment)
        inputs, entries, missing, alignment = collected["inputs"], collected["entries"], collected["missing"], collected["alignment"]
        group_bytes, tree_bytes, scripts, resolved = collected["group_bytes"], collected["tree_bytes"], collected["scripts"], collected["aliases"]
        tree_zip = collected["tree_zip"]
        sdk = h.sdk_directory(arguments.sdk)
        android_jar = h.require_file(sdk / "platforms/android-36/android.jar", "SDK 36 android.jar")
        tool_dir = sdk / "build-tools/36.0.0"
        tools = {name: h.require_file(tool_dir / name, "SDK " + name) for name in ("aapt2", "d8", "zipalign", "apksigner")}
        tools.update({name: h.java_tool(name) for name in ("javac", "keytool")})
        classes, dex = staging / "classes", staging / "dex"
        classes.mkdir(); dex.mkdir()
        flags = ["-encoding", "UTF-8", "-source", "8", "-target", "8"]
        h.run_command([tools["javac"], *flags, "-bootclasspath", android_jar, "-d", classes, SOURCE / "src/ToolsLabActivity.java",
                       *(COMMON / name for name in COMMON_JAVA)],
                      ["<JDK>/javac", "src/ToolsLabActivity.java", *("android-lab-common/" + name for name in COMMON_JAVA)], commands, environment)
        h.run_command([tools["d8"], "--lib", android_jar, "--min-api", "30", "--output", dex, *sorted(classes.rglob("*.class"))],
                      ["<SDK>/d8", "--min-api", "30"], commands, environment)
        resources = staging / "resources.apk"
        h.run_command([tools["aapt2"], "link", "--manifest", SOURCE / "AndroidManifest.xml", "-I", android_jar,
                       "--min-sdk-version", "30", "--target-sdk-version", "36", "-o", resources],
                      ["<SDK>/aapt2", "link"], commands, environment)
        key = key_directory / lab_retention.KEYSTORE
        if not key.exists():
            h.run_command([tools["keytool"], "-genkeypair", "-keystore", key, "-storetype", "JKS", "-storepass", "android",
                           "-keypass", "android", "-alias", "tools-lab", "-keyalg", "RSA", "-keysize", "2048",
                           "-validity", "3650", "-dname", "CN=Android Tools Lab", "-noprompt"],
                          ["<JDK>/keytool", "-genkeypair", "<PRIVATE_LAB_KEY>"], commands, environment)
            key.chmod(0o600)

        deflated = {g: 0 for g in GROUP_ORDER}
        for entry in entries.values():
            deflated[entry["group"]] += len(zlib_size(entry["source"]))
        summary = {g: {"native_bytes": group_bytes[g], "native_deflated_bytes": deflated[g], "data_bytes": tree_bytes[g]}
                   for g in GROUP_ORDER}
        provenance = {"schema": 1, "package": PACKAGE, "created_at_utc": stamp, "inputs": inputs,
                      "source_inputs": {n: h.digest(SOURCE / n) for n in ("build.py", "stage.py", "AndroidManifest.xml",
                                                                           "src/ToolsLabActivity.java", "assets/selftest.sh",
                                                                           "native/exec-compat/exec_compat.c")},
                      "common_source_inputs": {"android-lab-common/" + n: h.digest(COMMON / n) for n in COMMON_JAVA},
                      "groups": summary, "missing_libraries": sorted(missing),
                      "not_16k_aligned": sorted(n for n, ok in alignment.items() if not ok),
                      "native": provenance_native(entries.values()),
                      "scripts": sorted(scripts), "aliases": sorted(resolved)}
        provenance["inputs_lock"] = collected["lock"]
        manifest = run / "build-provenance.json"
        h.save_json(manifest, portable(provenance))

        unsigned, aligned = staging / "unsigned.apk", staging / "aligned.apk"
        with zipfile.ZipFile(resources) as original, zipfile.ZipFile(unsigned, "x", allowZip64=True) as archive:
            for info in original.infolist():
                if not info.is_dir():
                    entry = zipfile.ZipInfo(info.filename, (1980, 1, 1, 0, 0, 0))
                    entry.compress_type = zipfile.ZIP_STORED
                    with original.open(info) as src, archive.open(entry, "w") as dst:
                        shutil.copyfileobj(src, dst, h.CHUNK)
            for path in sorted(dex.glob("classes*.dex")):
                h.zip_stream(archive, path, path.name)
            for entry in entries.values():
                zip_verified(archive, entry["source"], f"lib/{ABI}/{entry['apk_name']}", entry["sha256"])
            h.zip_stream(archive, staging / "native-map.json", "assets/native-map.json")
            h.zip_stream(archive, tree_zip, "assets/tree.zip")
            h.zip_stream(archive, SOURCE / "assets/selftest.sh", "assets/selftest.sh")
            h.zip_stream(archive, manifest, "assets/build-provenance.json")
        h.run_command([tools["zipalign"], "-P", "16", "-f", "4", unsigned, aligned], ["<SDK>/zipalign"], commands, environment)
        # The finished APK, before signing: the zip is 16 KB-aligned and every ELF in it can load on 16 KB pages.
        h.run_command([tools["zipalign"], "-c", "-P", "16", "4", aligned], ["<SDK>/zipalign", "-c", "-P", "16", "4", "aligned.apk"], commands, environment)
        bad, _ = native_alignment.scan_apk(aligned)
        native_alignment.enforce(bad, "tools-lab.apk", complete=True)
        apk = run / "tools-lab.apk"
        h.run_command([tools["apksigner"], "sign", "--ks", key, "--ks-key-alias", "tools-lab", "--ks-pass", "pass:android",
                       "--key-pass", "pass:android", "--v4-signing-enabled", "false", "--out", apk, aligned],
                      ["<SDK>/apksigner", "sign", "<PRIVATE_LAB_KEY>"], commands, environment)
        print(json.dumps({"apk": str(apk), "bytes": apk.stat().st_size, "native_files": len(entries),
                          "groups": summary, "missing_libraries": sorted(missing),
                          "not_16k_aligned": len(provenance["not_16k_aligned"]), "scripts": len(scripts),
                          "provenance": str(manifest)}, sort_keys=True))
        build_run.complete()
    finally:
        build_run.close()
    try:
        lab_retention.prune(output, keep, keep_pinned=getattr(arguments, "keep_pinned", None), current=run)   # after close(): staging gone; this run's lock is still held
    finally:
        build_run.release()


def zlib_size(path):
    import zlib
    return zlib.compress(path.read_bytes(), 6)


def h_groups(inputs, group):
    """Root packages of a group (its own packages, not the dependencies it shares)."""
    spec = importlib.util.spec_from_file_location("tools_stage", SOURCE / "stage.py")
    stage = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(stage)
    return stage.GROUPS[group]


def main():
    sys.path.insert(0, str(SOURCE))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk")
    lab_retention.add_arguments(parser, "tools")
    parser.add_argument("--verify-only", action="store_true",
                        help="check the staged inputs against inputs.lock.json; build nothing (no SDK, JDK or Zig needed)")
    parser.add_argument("--against", metavar="PROVENANCE",
                        help="with --verify-only: also check that the inputs reproduce this earlier build-provenance.json")
    parser.add_argument("--update-lock", action="store_true",
                        help="rewrite inputs.lock.json from the staged inputs (only after a deliberate re-stage); build nothing")
    arguments = parser.parse_args()
    if arguments.against and not arguments.verify_only:
        parser.error("--against needs --verify-only")
    try:
        build(arguments)
    except ValueError as error:
        print("Tools lab build failed:", error, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
