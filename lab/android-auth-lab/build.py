#!/usr/bin/env python3
"""Package the ARM64 subscription sign-in lab: Codex, Pi (Node), Antigravity and ptyrun.

Inputs are explicit local files pinned by SHA-256; nothing is downloaded and no ELF is patched.
Helpers (hashing, ELF checks, Pi runtime zip, SDK tools) come from the Pi Node probe builder.

`--release` makes the release build (docs/RELEASE_BUILD.md): not debuggable, no exported component but the launcher, signed with a real
release key. Without it the build is the lab build, unchanged.
"""
import argparse
import datetime
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import uuid
import zipfile

SOURCE = Path(__file__).resolve().parent
MAX_VERSION_CODE = 2147483647   # versionCode is a positive 32-bit integer (aapt2 --version-code N)
# --version-name NAME (aapt2 --version-name): what Play and Settings show beside the code, e.g. 1.1. Letters, digits and . _ + - only, at most 50:
# a plain release label, nothing a shell, a manifest or a store listing would read differently.
VERSION_NAME = re.compile(r"[0-9A-Za-z][0-9A-Za-z._+-]{0,49}\Z")
sys.path.insert(0, str(SOURCE))
import vibe_runtime  # noqa: E402  (the Mistral Vibe runtime: glibc, CPython and the wheels, staged by stage_harnesses.py --only vibe)
# Java shared by both labs (HarnessEnv, ProcessSupervisor, LabFiles); recorded in provenance under "android-lab-common/".
COMMON = SOURCE.parent / "android-lab-common"
sys.path.insert(0, str(COMMON))
import lab_retention  # noqa: E402  (run-directory retention, free-space check, --stream: shared with the other build.py scripts)
import release_build  # noqa: E402  (release manifest rules, applicationId freeze, release key checks: docs/RELEASE_BUILD.md)
import play_build  # noqa: E402  (--play: the Google Play app: its package name, Google's delivery library, src-play/)
import bundle  # noqa: E402  (--bundle: the Android App Bundle of the finished APK, docs/PRODUCT_PACKAGING.md section 8)
import native_alignment  # noqa: E402  (16 KB page check of every native file, with the dated exceptions list: backlog §15, #42)
# The credential key names both ACP brokers load at runtime (lab/shared/acp_redaction_rules.json): packaged as assets/acp_redaction_rules.json,
# recorded in provenance under "lab-shared/"; the app refuses to start its ACP broker without it (JobSessions).
SHARED = SOURCE.parent / "shared"
ACP_RULES = "acp_redaction_rules.json"
COMMON_JAVA = tuple(f"src/com/vokativ/phoneagent/lab/{name}.java" for name in ("HarnessEnv", "LabFiles", "ProcessSupervisor"))
# Every Java file in src/ is compiled, in sorted order, so a new class needs no edit here. tests/RedactorCheck.java is compiled in
# as well (it was before); tests/RedactorFuzz.java is only recorded in the provenance.
SRC_JAVA = tuple(sorted(f"src/{path.name}" for path in (SOURCE / "src").glob("*.java")))
DEX_JAVA = (*SRC_JAVA, "tests/RedactorCheck.java")
CACHE = Path.home() / ".phone-agent-harness-cache"
# ZXing core (Apache-2.0): the QR encoder and decoder of the phone client (QrView, ScanActivity). Only javac and d8 read it; nothing
# downloaded runs on the workstation. Compiled into the dex, pinned by SHA-256 here and in inputs.lock.json.
ZXING = CACHE / "zxing-core-3.5.4.jar"
ZXING_SHA256 = "71de5d89341b5fcf5dd89da7f44e84d825d0e084cdf3ec77c9abe26b0f0ceb13"
PACKAGE = "com.vokativ.phoneagent.authlab"
# --fixture: the test-only copy for sign-out tests (owner, 23 November 2026, Q3; AGENTS.md R6). Same sources, this
# application id: Android gives it its own storage, so it cannot reach the real app's sign-ins or accounts cache whatever a bug does. Planted fakes only.
FIXTURE_PACKAGE = "com.vokativ.phoneagent.authlab.fixture"
# --client-copy: the phone (client) role's test copy on a lab device, the OPPO (owner, 13 December 2026, D104): its own application id and storage, no
# sign-ins ever, so phone_client_test.py may install it fresh and uninstall it at the end of every run. Never the fixture, whose OPPO copy holds sign-ins.
CLIENT_PACKAGE = "com.vokativ.phoneagent.authlab.client"
PLAY_PACKAGE = release_build.FROZEN_PACKAGES["play"]
ABI = "arm64-v8a"
AARCH64 = 183
SYSTEM_LIBS = {"libc.so", "libm.so", "libdl.so", "liblog.so"}
LINKER = "/system/bin/linker64"
# Every cache file the build reads besides the toolset (checked against the tools lab's lock), with its SHA-256 (§13).
LOCK = SOURCE / "inputs.lock.json"

_spec = importlib.util.spec_from_file_location("pi_node_build", SOURCE.parent / "android-pi-node-probe" / "build.py")
h = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(h)
# The shared toolset (core tools, Python + documents, media) and the exec shim come from the tools lab.
_tools_spec = importlib.util.spec_from_file_location("tools_lab_build", SOURCE.parent / "android-tools-lab" / "build.py")
toolset = importlib.util.module_from_spec(_tools_spec)
_tools_spec.loader.exec_module(toolset)
# The adapter tree's digest rule (tree_digest) is staging's; build.py recomputes it over what it packages and compares.
_stage_spec = importlib.util.spec_from_file_location("stage_harnesses", SOURCE / "stage_harnesses.py")
stage = importlib.util.module_from_spec(_stage_spec)
_stage_spec.loader.exec_module(stage)

# Harnesses come from stage_harnesses.py, which checks each against its vendor's checksum and records it.
HARNESS_STAGE = CACHE / "harnesses" / "harnesses.json"
# --compile-check reads no staging at all: a cache staged only in part (stage_harnesses.py --only acp) must not stop a javac of the sources.
_staged_bytes = HARNESS_STAGE.read_bytes() if HARNESS_STAGE.exists() and "--compile-check" not in sys.argv[1:] else None


def _resolve_staged(staged):
    """harnesses.json with its paths made absolute: stage_harnesses.py writes them relative to the file's directory
    (since 19 October 2026); a cache staged before that holds absolute paths, which are kept."""
    def resolve(path):
        return str(HARNESS_STAGE.parent / path) if not Path(path).is_absolute() else path
    for entry in staged.values():
        for item in entry.get("files", {}).values():
            item["path"] = resolve(item["path"])
        if "install" in entry:
            entry["install"] = resolve(entry["install"])
    return staged


_staged = _resolve_staged(json.loads(_staged_bytes)) if _staged_bytes else None
# Mistral Vibe is staged on its own (stage_harnesses.py --only vibe) into vibe.json, so staging it never changes harnesses.json.
VIBE_STAGE = CACHE / "harnesses" / "vibe.json"


def _pin(harness, name):
    entry = _staged[harness]["files"][name]
    return Path(entry["path"]), entry["sha256"]


# (APK filename, source path, SHA-256, required PT_INTERP or None for static)
EXECUTABLES = [
    ("libcodex_exec.so", *_pin("codex", "codex"), LINKER),
    ("libcodex_code_mode_host_exec.so", *_pin("codex", "codex-code-mode-host"), LINKER),
    ("libagy_exec.so", *_pin("agy", "agy"), LINKER),
] if _staged else []
# Owner decision D65 (16 November 2026): a harness in stage.PAUSED_HARNESSES (stage_harnesses.py, Oh My Pi) is not packaged: its binaries
# are not read, locked or shipped, and its entry in harnesses.json (kept there by staging) is left out of the provenance record.
# Re-enable it by emptying that set.
_OMP_FILES = [
    ("libomp_exec.so", *_pin("omp", "omp"), None),
    # Native add-on that OMP extracts from itself (stored compressed in the binary). Android forbids
    # loading code from app storage, so it ships here and the app symlinks it into PI_NATIVES_DIR.
    ("libomp_natives.so", *_pin("omp", "natives"), None),
] if _staged and "omp" not in stage.PAUSED_HARNESSES else []
# OMP's (paused) and Claude Code's official musl builds run through Alpine's musl loader (no glibc, no PRoot). These are not
# Bionic ELFs, so they are pinned by digest and copied as-is: (APK filename, source, SHA-256, soname).
MUSL_FILES = ([
    ("libclaude_exec.so", *_pin("claude", "claude"), None),   # official linux-arm64-musl
    *_OMP_FILES,
] if _staged else []) + [
    ("libmusl_loader_exec.so", CACHE / "alpine-aarch64/x-musl/lib/ld-musl-aarch64.so.1",
     "b5afeb0dcc9e22e92f1088566b0d1c1562ef567a4abebaf4b0fd14000800b8ed", "libc.musl-aarch64.so.1"),
    ("libmusl_stdcxx.so", CACHE / "alpine-aarch64/x-libstdc++/usr/lib/libstdc++.so.6.0.33",
     "85f2cd6db79578ab58be4d12b7df7482ebc003a37496c7544956d9157f8a2b3f", "libstdc++.so.6"),
    ("libmusl_gcc_s.so", CACHE / "alpine-aarch64/x-libgcc/usr/lib/libgcc_s.so.1",
     "2d945d6ce360769b41fbffc652c2440014bbd69416f13fe206fbac19d32c9431", "libgcc_s.so.1"),
]
# Bionic tools from Termux, verified against the Termux package index when fetched. First-party
# harnesses need them: Claude Code and Antigravity refuse to run commands without bash, and Claude
# Code's Grep runs ripgrep (its bundled copy is extracted to app storage, which Android cannot execute).
TOOLS_USR = CACHE / "termux-aarch64-tools/x/data/data/com.termux/files/usr"
TOOL_EXECUTABLES = [
    ("libbash_exec.so", TOOLS_USR / "bin/bash", "0365ac23661e9b31a229d553eddbf7a9b68e6d1f0eef23aa7061b478acbce7df", LINKER),
    ("librg_exec.so", TOOLS_USR / "bin/rg", "5adfd20e4c350aecd718bbef048a57a3fbabe0402c9c39a25eb40a28f1b19543", LINKER),
    # Agents reach for git and curl first; git also gives them local diff/undo. (Owner decision: base app.)
    ("libgit_exec.so", TOOLS_USR / "bin/git", "49d9593fb2d61edba13ca188b2194c08eb658b1f78bba64f47ec3d68efd9e2e6", LINKER),
    ("libgit_remote_http_exec.so", TOOLS_USR / "libexec/git-core/git-remote-http",
     "841c2c3a23a808e3ffa3d1af99cad55a973d1e26b206345fd063eb3d9f5a30d6", LINKER),
    ("libcurl_exec.so", TOOLS_USR / "bin/curl", "ab4dd59e71d373b000cb9b435d1ac29053ea669be9a55edbfb963ca4b2dd0141", LINKER),
]


def library_closure(executables, library_roots, staging, copy=True):
    """Copy executables and their non-system DT_NEEDED closure; return the soname map.

    Each dependency comes from the first library root that has it. With copy=False (the check-only builds) nothing is copied
    into `staging`: each file is hashed where it is and its ELF headers are read from the original."""
    pending, seen, mapping, records = [], set(), [], []
    for filename, source, _, _ in executables:
        pending.append((filename, filename, source))
    while pending:
        needed, filename, source = pending.pop(0)
        if needed in seen:
            continue
        seen.add(needed)
        copied = staging / filename if copy else None
        original = h.require_file(source, needed)
        record = h.snapshot(original, copied)
        metadata = h.elf_metadata(copied if copy else original, AARCH64, strict=False)   # 16 KB: native_alignment.enforce below
        mapping.append({**record, "needed_name": needed, "extracted_filename": filename,
                        "apk_entry": f"lib/{ABI}/{filename}"})
        records.append({**record, "needed_name": needed, "source": str(source), "elf": metadata, "bytes_modified": False})
        for dependency in metadata["dt_needed"]:
            if dependency not in SYSTEM_LIBS:
                source = next((root / dependency for root in library_roots if (root / dependency).exists()),
                              library_roots[0] / dependency)
                pending.append((dependency, h.native_filename(dependency), source))
    return mapping, records


def build_ptyrun(staging, commands, environment):
    output = staging / "libptyrun_exec.so"
    go_env = {**environment, "CGO_ENABLED": "0", "GOOS": "android", "GOARCH": "arm64"}
    # -buildvcs=false: otherwise Go stamps the checkout's revision and dirty flag into the binary (§13).
    h.run_command(["go", "-C", SOURCE / "native/ptyrun", "build", "-trimpath", "-buildvcs=false", "-ldflags=-s -w -buildid=",
                   "-o", output, "."],
                  ["go", "-C", "native/ptyrun", "build", "-trimpath", "-buildvcs=false", "-ldflags=-s -w -buildid=",
                   "-o", "libptyrun_exec.so", "."],
                  commands, go_env)
    version = subprocess.run(["go", "version"], capture_output=True, text=True, check=True).stdout.strip()
    metadata = h.elf_metadata(output, AARCH64)
    if metadata["interpreter"] != LINKER or metadata["dt_needed"]:
        raise ValueError("ptyrun must use the Android linker with no library dependencies")
    return {**h.digest(output), "needed_name": "libptyrun_exec.so", "extracted_filename": "libptyrun_exec.so",
            "apk_entry": f"lib/{ABI}/libptyrun_exec.so"}, {"go": version, "elf": metadata}


def build_exe_override(staging, commands, environment):
    """Zig-built LD_PRELOAD shim (no libc at link time) that redirects Codex's /proc/self/exe."""
    output = staging / "libexe_override.so"
    h.run_command(["mise", "exec", "zig@0.15", "--", "zig", "cc", "-target", "aarch64-linux-none", "-shared", "-fPIC",
                   "-nostdlib", "-O2", "-Wl,--allow-shlib-undefined", "-Wl,-soname,libexe_override.so", *toolset.zig_remap(SOURCE),
                   "-o", output, SOURCE / "native/exe-override/exe_override.c"],
                  ["zig@0.15", "cc", "-target", "aarch64-linux-none", "-shared", "-nostdlib", *toolset.ZIG_REMAP_RECORDED,
                   "-o", "libexe_override.so", "native/exe-override/exe_override.c"], commands, environment)
    return {**h.digest(output), "needed_name": "libexe_override.so", "extracted_filename": "libexe_override.so",
            "apk_entry": f"lib/{ABI}/libexe_override.so"}


def build_vibe_compat(staging, commands, environment):
    """glibc --preload compatibility shim for Mistral Vibe (glibc_compat.c): DNS, localhost and getifaddrs."""
    output = staging / vibe_runtime.COMPAT
    h.run_command(["mise", "exec", "zig@0.15", "--", "zig", "cc", "-target", "aarch64-linux-none", "-shared", "-fPIC",
                   "-nostdlib", "-O2", "-Wl,--allow-shlib-undefined", "-Wl,-soname," + vibe_runtime.COMPAT, *toolset.zig_remap(SOURCE),
                   "-o", output, SOURCE / "native/glibc-compat/glibc_compat.c"],
                  ["zig@0.15", "cc", "-target", "aarch64-linux-none", "-shared", "-nostdlib", *toolset.ZIG_REMAP_RECORDED,
                   "-o", vibe_runtime.COMPAT, "native/glibc-compat/glibc_compat.c"], commands, environment)
    return {**h.digest(output), "needed_name": vibe_runtime.COMPAT, "extracted_filename": vibe_runtime.COMPAT,
            "apk_entry": f"lib/{ABI}/{vibe_runtime.COMPAT}"}


def build_omp_compat(staging, commands, environment):
    """musl --preload compatibility shim (omp_compat.c): written for OMP, and Claude Code's musl launch preloads it too, so it stays while OMP is paused."""
    output = staging / "libomp_compat.so"
    h.run_command(["mise", "exec", "zig@0.15", "--", "zig", "cc", "-target", "aarch64-linux-none", "-shared", "-fPIC",
                   "-nostdlib", "-O2", "-Wl,--allow-shlib-undefined", "-Wl,-soname,libomp_compat.so", *toolset.zig_remap(SOURCE),
                   "-o", output, SOURCE / "native/omp-compat/omp_compat.c"],
                  ["zig@0.15", "cc", "-target", "aarch64-linux-none", "-shared", "-nostdlib", *toolset.ZIG_REMAP_RECORDED,
                   "-o", "libomp_compat.so", "native/omp-compat/omp_compat.c"], commands, environment)
    return {**h.digest(output), "needed_name": "libomp_compat.so", "extracted_filename": "libomp_compat.so",
            "apk_entry": f"lib/{ABI}/libomp_compat.so"}


def acp_runtime_payload(install, staging, staged, copy=True):
    """acp-runtime.zip: the ACP adapter tree (stage_harnesses.py stage_acp), `node_modules/...` at the zip's root like
    pi-runtime.zip, plus acp-runtime-manifest.json. Returns (provenance record, members).

    Not h.runtime_payload: that one is Pi's (its package name, the examples exclusion, the extension file, native helpers
    left out). This tree is plain JavaScript; a native binary in it means --omit=optional failed, so it is refused, not
    left out. Each file is copied once and hashed during the copy; the zip is made from the copies. With copy=False (the
    check-only builds) nothing is copied: the files are hashed where they are and the zip, built from the originals (checked
    against those hashes) in memory, has the same digest."""
    modules = install / "node_modules"
    if modules.is_symlink() or not modules.is_dir():
        raise ValueError("node_modules must be a real directory")
    root = modules.resolve(strict=True)
    sources = []
    for directory, directories, files in os.walk(root, followlinks=False):
        directories.sort()
        files.sort()
        for name in directories + files:
            path = Path(directory) / name
            if path.is_symlink():
                raise ValueError("Symlink inside node_modules (stage with --no-bin-links): " + str(path))
            path.resolve(strict=True).relative_to(root)
        for name in files:
            path = Path(directory) / name
            if not stat.S_ISREG(path.stat().st_mode):
                raise ValueError("Nonregular runtime input: " + str(path))
            if "\\" in path.relative_to(root).as_posix():
                raise ValueError("Backslash in runtime path: " + str(path))
            sources.append(path)
    version_set = staged["version_set"]
    for package, version in version_set.items():
        actual = json.loads((root / package / "package.json").read_text(encoding="utf-8"))
        if actual.get("name") != package or actual.get("version") != version:
            raise ValueError(f"ACP adapter tree must hold {package}@{version}")
        if not (root / package / "dist/index.js").is_file():
            raise ValueError(package + " has no dist/index.js")
    lock_path = h.require_file(install / "package-lock.json", "ACP package lock")
    if h.digest(lock_path)["sha256"] != staged["lock_sha256"]:
        raise ValueError("ACP package lock differs from harnesses.json: stage again or update harnesses.json on purpose")
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    inventory = []
    for path, entry in sorted(lock["packages"].items()):
        if not path:
            continue
        parsed = PurePosixPath(path)
        if parsed.is_absolute() or ".." in parsed.parts or not path.startswith("node_modules/"):
            raise ValueError("Escaping package lock path")
        installed = install / path / "package.json"
        actual = json.loads(installed.read_text(encoding="utf-8")) if installed.is_file() else None
        if actual and actual.get("version") != entry.get("version"):
            raise ValueError("Installed version differs from lock: " + path)
        inventory.append({"path": path, "name": actual.get("name") if actual else entry.get("name", path.rsplit("node_modules/", 1)[-1]),
                          "version": entry.get("version"), "license": entry.get("license"),
                          "installed_license": actual.get("license") if actual else None,
                          "resolved": entry.get("resolved"), "integrity": entry.get("integrity"), "installed": actual is not None})
    payload = staging / "acp-payload"
    if copy:
        payload.mkdir()
    members, by_path = [], {}
    for source in sources:
        relative = "node_modules/" + source.relative_to(root).as_posix()
        with source.open("rb") as stream:
            reason = h.binary_kind(stream.read(4))
        if reason:
            raise ValueError(f"{reason} in the ACP tree (the platform payloads must stay out): {relative}")
        target = None
        if copy:
            target = payload / relative
            target.parent.mkdir(parents=True, exist_ok=True)
        members.append({"path": relative, **h.snapshot(source, target)})
        by_path[relative] = source
    # The digest staging recorded, over the bytes just copied (same rule: stage.tree_digest).
    tree = stage.tree_digest([(item["path"][len("node_modules/"):], item["sha256"]) for item in members])
    if tree != staged["tree_sha256"]:
        raise ValueError("ACP tree digest differs from harnesses.json: the cache tree changed since staging")
    manifest = staging / "acp-runtime-manifest.json"
    h.save_json(manifest, {"schema": 1, "members": members, "self_entry": "acp-runtime-manifest.json",
                           "self_digest_source": "build-provenance.json/acp_runtime/manifest"})
    runtime = staging / "acp-runtime.zip"
    sink = None if copy else io.BytesIO()
    with zipfile.ZipFile(runtime if copy else sink, "x") as archive:
        for item in members:
            if copy:
                h.zip_stream(archive, payload / item["path"], item["path"], zipfile.ZIP_DEFLATED)
            else:
                h.zip_stream(archive, by_path[item["path"]], item["path"], zipfile.ZIP_DEFLATED, item)
        h.zip_stream(archive, manifest, "acp-runtime-manifest.json", zipfile.ZIP_DEFLATED)
    if copy:
        shutil.rmtree(payload)
    return {"zip": h.digest(runtime) if copy else h.digest_bytes(sink.getbuffer()), "manifest": h.digest(manifest), "member_count": len(members), "tree_sha256": tree,
            "version_set": version_set, "package_lock": h.digest(lock_path), "package_inventory": inventory,
            "adapters": staged["adapters"], "needs_node": staged["needs_node"], "packages": staged["packages"]}, members


JAVAC_FLAGS = ("-encoding", "UTF-8", "-source", "8", "-target", "8")


def compile_check(arguments):
    """--compile-check: javac of every source the app build compiles, against the same android.jar and flags, into a temp directory.
    No dex, no APK, no staging, no harness cache (only the pinned ZXing jar, checked by hash): the quick workstation check for a
    compile error in code that only an Android classpath can compile (wscheck step:app-compile)."""
    sdk = h.sdk_directory(arguments.sdk)
    android_jar = h.require_file(sdk / "platforms/android-36/android.jar", "SDK 36 android.jar")
    javac = h.java_tool("javac")
    if h.digest(h.require_file(ZXING, "ZXing core 3.5.4 jar"))["sha256"] != ZXING_SHA256:
        raise ValueError("Pinned ZXing jar changed: " + str(ZXING))
    with tempfile.TemporaryDirectory(prefix="auth-lab-compile-check-") as classes:
        subprocess.run([str(javac), *JAVAC_FLAGS, "-bootclasspath", str(android_jar), "-classpath", str(ZXING), "-d", classes,
                        *(str(SOURCE / name) for name in DEX_JAVA), *(str(COMMON / name) for name in COMMON_JAVA)], check=True)
    print(f"compile-check: {len(DEX_JAVA) + len(COMMON_JAVA)} sources compiled")


def build(arguments):
    release_build.require_frozen_package("authlab", PACKAGE, SOURCE / "AndroidManifest.xml")   # every build, lab or release
    os.umask(0o077)
    # --verify-only and --update-lock read and check every input but build nothing, so need no SDK, JDK, Go or Zig.
    check_only = arguments.verify_only or arguments.update_lock
    if not check_only:
        sdk = h.sdk_directory(arguments.sdk)
        android_jar = h.require_file(sdk / "platforms/android-36/android.jar", "SDK 36 android.jar")
        tool_dir = sdk / "build-tools/36.0.0"
        tools = {name: h.require_file(tool_dir / name, "SDK " + name) for name in ("aapt2", "d8", "zipalign", "apksigner")}
        tools.update({name: h.java_tool(name) for name in ("javac", "java", "keytool")})
    if not _staged:
        raise ValueError("Run stage_harnesses.py first")
    pi_install = Path(arguments.pi_install).expanduser().resolve(strict=True)
    if "acp" not in _staged:
        raise ValueError("Run stage_harnesses.py --only acp first")
    acp_install = Path(arguments.acp_install).expanduser().resolve(strict=True)
    lock = toolset.InputLock(LOCK, [pi_install / "node_modules", acp_install / "node_modules"])
    # harnesses.json staged before 19 October 2026 holds absolute paths into the cache; lock it with that prefix as "~/…",
    # so the lock holds for any HOME (a no-op for the relative paths stage_harnesses.py writes now).
    # stage_harnesses.py writes it with json.dumps (ASCII-escaped), so a non-ASCII HOME appears escaped: replace both forms.
    portable, home_free = _staged_bytes, ("~/" + CACHE.relative_to(Path.home()).as_posix()).encode()
    for prefix in {str(CACHE).encode(), json.dumps(str(CACHE))[1:-1].encode()}:
        portable = portable.replace(prefix, home_free)
    lock.file(HARNESS_STAGE, hashlib.sha256(portable).hexdigest())
    zxing = h.digest(h.require_file(ZXING, "ZXing core 3.5.4 jar"))
    if zxing["sha256"] != ZXING_SHA256:
        raise ValueError("Pinned ZXing jar changed: " + str(ZXING))
    lock.file(ZXING, ZXING_SHA256)

    debs = []
    deb_directory = Path(arguments.node_debs).expanduser().resolve(strict=True)
    for pattern, expected in h.DEBS_BY_ABI[ABI]:
        matches = sorted(deb_directory.glob(pattern))
        if len(matches) != 1 or h.digest(matches[0])["sha256"] != expected:
            raise ValueError("Pinned Termux .deb missing or changed: " + pattern)
        debs.append({"filename": matches[0].name, "sha256": expected})
        lock.file(matches[0], expected)

    node_usr = Path(arguments.node_usr).expanduser().resolve(strict=True)
    # bash, rg, git and curl now come from the toolset (TOOL_EXECUTABLES is kept for reference only).
    executables = EXECUTABLES + [("libnode_exec.so", node_usr / "bin/node", None, LINKER)]
    for filename, source, expected, _ in executables:
        if expected and h.digest(h.require_file(source, filename))["sha256"] != expected:
            raise ValueError("Pinned executable changed: " + str(source))

    keep, min_free = lab_retention.limits(arguments)
    lab_retention.keep_pinned_limit(arguments)   # a bad --keep-pinned / PBA_LAB_KEEP_PINNED fails the build here, not silently in prune
    output, key_directory = lab_retention.resolve_output(arguments, "auth", h.private_output)
    play = getattr(arguments, "play", False)
    client_copy = getattr(arguments, "client_copy", False)   # absent in the Namespace that lab/tests/test_builders.py builds
    package = PLAY_PACKAGE if play else FIXTURE_PACKAGE if getattr(arguments, "fixture", False) else CLIENT_PACKAGE if client_copy else PACKAGE
    bundling = play or getattr(arguments, "bundle", False)   # absent in the Namespace that lab/tests/test_builders.py builds
    if bundling:   # everything --bundle needs is checked before the long APK build, not after it
        bundle.bundletool_jar()
        h.require_file(Path(tools["java"]).with_name("jarsigner"), "JDK jarsigner")
    if not check_only:
        lab_retention.check_free_space(output, min_free + (bundle.EXTRA_FREE_GIB if bundling and min_free else 0))   # a minimum of 0 stays "no check"
    release_manifest = release_certificates = None
    if arguments.release:
        # Everything that can refuse a release does so here, before the long build: the manifest rules, and the key.
        # Workflow (docs/RELEASE_BUILD.md): the key is in 1Password (item "Phone Agent release key"); restore it outside the repository,
        # pass --release-keystore, and export PBA_RELEASE_STORE_PASSWORD. refuse_lab_key's errors say which of these is missing.
        release_manifest = release_build.release_manifest_text((SOURCE / "AndroidManifest.xml").read_text(encoding="utf-8"))
        release_build.check_manifest_or_raise(release_build.parse_manifest_xml(release_manifest), "authlab")
        release_keystore = Path(arguments.release_keystore).expanduser()
        release_certificates = release_build.refuse_lab_key(
            release_keystore, release_build.release_password(), tools["keytool"],
            release_build.lab_keystores(extra=[key_directory / lab_retention.KEYSTORE]))
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run = output / (("verify-" if check_only else "run-") + stamp + "-" + uuid.uuid4().hex[:12])
    commands, environment = [], os.environ.copy()
    copy = not check_only   # check-only builds hash every input where it is: nothing heavy is copied into staging/ (about 1.7 GB each)
    build_run = lab_retention.BuildRun(run)   # the directory, its lock (held to the end of the build), staging/
    try:
        staging = build_run.staging
        manifest_snapshot = None   # --bundle only: the APK, its provenance digest and the bundle are all made from this one copy of the manifest
        if bundling:
            manifest_snapshot = staging / "manifest-snapshot" / "AndroidManifest.xml"
            manifest_snapshot.parent.mkdir()
            shutil.copyfile(SOURCE / "AndroidManifest.xml", manifest_snapshot)
        # First thing, every mode: whatever an earlier build left behind (a killed verify-*/run-* past the retention grace) goes now.
        lab_retention.prune(output, keep, keep_pinned=getattr(arguments, "keep_pinned", None), current=run)
        mapping, native = library_closure(executables, [node_usr / "lib", TOOLS_USR / "lib"], staging, copy=copy)
        for item in native:
            lock.file(Path(item["source"]), item["sha256"])
            wanted = next(interp for name, _, _, interp in executables if name == item["needed_name"]) \
                if item["needed_name"].endswith("_exec.so") else None
            if wanted and item["elf"]["interpreter"] != wanted:
                raise ValueError(item["needed_name"] + " PT_INTERP must be " + wanted)
        if not check_only:
            pty_entry, pty_info = build_ptyrun(staging, commands, environment)
            mapping.append(pty_entry)
        musl = []
        for filename, source, expected, soname in MUSL_FILES:
            record = h.snapshot(h.require_file(source, filename), staging / filename if copy else None)
            if record["sha256"] != expected:
                raise ValueError("Pinned musl input changed: " + str(source))
            lock.file(source, record["sha256"])
            mapping.append({**record, "needed_name": filename, "extracted_filename": filename,
                            "apk_entry": f"lib/{ABI}/{filename}"})
            musl.append({**record, "file": filename, "musl_soname": soname, "source": str(source)})
        if not check_only:
            mapping.append(build_exe_override(staging, commands, environment))
            mapping.append(build_omp_compat(staging, commands, environment))
            mapping.append(build_vibe_compat(staging, commands, environment))
        # Mistral Vibe: glibc, CPython and the wheels, from archives pinned in vibe.json (hashes also in inputs.lock.json).
        lock.file(VIBE_STAGE, h.digest(h.require_file(VIBE_STAGE, "vibe.json: run stage_harnesses.py --only vibe"))["sha256"])
        vibe = vibe_runtime.build_payload(VIBE_STAGE, CACHE, staging, h, copy=copy)
        for source, digest in vibe["inputs"]:
            lock.file(source, digest)
        mapping.extend(vibe["mapping"])
        # build-provenance.json "harnesses": what the app reads for versions (JobSessions) and the Play plan (play_modules.py).
        harnesses_record = {**{name: entry for name, entry in _staged.items() if name not in stage.PAUSED_HARNESSES}, "vibe": {"version": vibe["provenance"]["version"], "source": "https://pypi.org/project/mistral-vibe/",
                                                "runtime": "vibe_runtime"}}
        tools_dir = staging / "tools"
        tools_dir.mkdir()
        collected = toolset.collect_tools(None if check_only else tools_dir, commands, environment)
        tool_entries = collected["entries"]
        # Where both provide a file (shared libraries such as OpenSSL, sqlite, libc++), the toolset's newer copy wins.
        replaced = sorted(item["extracted_filename"] for item in mapping if item["extracted_filename"] in tool_entries)
        mapping = [item for item in mapping if item["extracted_filename"] not in tool_entries]
        # 16 KB pages (backlog §15): vendor binaries (Codex, Antigravity, Node's libraries; Claude Code and the musl loader read from
        # their pinned sources), our helpers and Vibe's runtime, in --verify-only too (the toolset is checked in collect_tools). The
        # finished APK is scanned again below, file by file.
        # By the file name in the APK (a library is renamed by native_filename); a library the toolset replaced is checked as its copy.
        packaged = {item["needed_name"]: item["extracted_filename"] for item in mapping}
        native_alignment.enforce(
            [packaged[item["needed_name"]] for item in native
             if not item["elf"]["load_alignment_16kb"] and item["needed_name"] in packaged]
            + [item["file"] for item in musl if item["file"] in packaged and native_alignment.file_problems(item["source"])]
            + ([pty_entry["extracted_filename"]] if not check_only and not pty_info["elf"]["load_alignment_16kb"] else [])
            + list(vibe["provenance"]["not_16k_aligned"]), "inputs", apks=["auth-lab.apk"])
        h.save_json(staging / "native-map.json", mapping)
        runtime = h.runtime_payload(pi_install, staging, _staged["pi"]["version"], copy=copy)
        # Every node_modules file Pi's runtime read (packaged members and exclusions), by the digest of the copy it read.
        pi_files = json.loads((staging / "pi-runtime-manifest.json").read_text())["members"] + runtime["exclusions"]
        for item in pi_files:
            if item["path"].startswith("node_modules/"):
                lock.file(pi_install / item["path"], item["sha256"])
        lock.file(pi_install / "package-lock.json", runtime["package_lock"]["sha256"])
        acp_runtime, acp_members = acp_runtime_payload(acp_install, staging, _staged["acp"], copy=copy)
        for item in acp_members:
            lock.file(acp_install / item["path"], item["sha256"])
        lock.file(acp_install / "package-lock.json", acp_runtime["package_lock"]["sha256"])
        checked = lock.check(arguments.update_lock)
        if check_only:
            # The provenance fields that come from the inputs alone, as the build below records them.
            current = {"termux_debs": debs, "harnesses": harnesses_record, "native_payloads": native, "musl_payloads": musl,
                       "vibe_runtime": vibe["provenance"], "pi_runtime": runtime, "acp_runtime": acp_runtime,
                       "toolset.replaced_auth_lab_files": replaced, "inputs_lock": checked,
                       **{"toolset." + k: v for k, v in toolset.provenance_inputs(collected).items()
                          if k in ("inputs", "native", "missing_libraries", "not_16k_aligned", "inputs_lock")}}
            report = {"inputs_lock": checked, "toolset_inputs_lock": collected["lock"], "lock_updated": arguments.update_lock}
            if arguments.against:
                toolset.report_against(report, arguments.against, current)
            else:
                print(json.dumps(report, sort_keys=True))
            return

        resources = staging / "resources.apk"
        # --version-code N overrides the manifest's versionCode (the update test builds N and N+1 of one source, update_test.py); it composes
        # with --release: aapt2 gets the release manifest (or the lab one) and the replaced version.
        version_code = getattr(arguments, "version_code", None)  # absent in the Namespace that lab/tests/test_builders.py builds
        # --version-name NAME does the same for the manifest's versionName ("1.0" in the source, kept for every lab build).
        version_name = getattr(arguments, "version_name", None)
        version = ((["--version-code", str(version_code)] if version_code is not None else [])
                   + (["--version-name", version_name] if version_name is not None else []))
        if version:
            version.append("--replace-version")   # without it aapt2 keeps the manifest's values
        manifest_file = manifest_snapshot or SOURCE / "AndroidManifest.xml"
        if arguments.release:
            manifest_file = run / "AndroidManifest.release.xml"
            manifest_file.write_text(release_manifest, encoding="utf-8")
        # --fixture, --client-copy and --play change only the application id (and the provider's authority with it); the class names stay, so the code is the same code.
        library = play_build.Library(staging / "play-library", bundle._probe()) if play else None
        if package != PACKAGE:
            renamed = play_build.manifest_for(manifest_file.read_text(encoding="utf-8"), package, play)
            manifest_file = run / f"AndroidManifest.{'play' if play else 'client' if client_copy else 'fixture'}.xml"
            manifest_file.write_text(renamed, encoding="utf-8")
        # The launcher icon (docs/APP_ICON.md): res/ is compiled and linked in, so the manifest's @mipmap/ic_launcher resolves.
        # res/ is copied once into staging; the APK, the provenance and the bundle all read that copy (a regenerated icon cannot split them).
        res_snapshot = staging / "res"
        shutil.copytree(SOURCE / "res", res_snapshot)
        res_compiled = staging / "res-compiled.zip"
        h.run_command([tools["aapt2"], "compile", "--dir", res_snapshot, "-o", res_compiled],
                      ["<SDK>/aapt2", "compile", "--dir", "res", "-o", "res-compiled.zip"], commands, environment)
        compiled, linked = [res_compiled], []
        if play:   # the library reads its own resources by id, so R is generated here and the bundle keeps the same ids (ids.txt)
            for index, directory in enumerate(library.resources):
                compiled.append(staging / f"res-library-{index}.zip")
                h.run_command([tools["aapt2"], "compile", "--dir", directory, "-o", compiled[-1]],
                              ["<SDK>/aapt2", "compile", "--dir", "<library res>", "-o", compiled[-1].name], commands, environment)
            linked = ["--auto-add-overlay", "--java", staging / "gen", "--extra-packages", ":".join(library.r_packages), "--emit-ids", staging / "ids.txt"]
        h.run_command([tools["aapt2"], "link", "--manifest", manifest_file, "-I", android_jar,
                       "--min-sdk-version", "30", "--target-sdk-version", "36", *version, *linked, "-o", resources, *compiled],
                      ["<SDK>/aapt2", "link", "--manifest", manifest_file.name, *version, "-o", "resources.apk", "res-compiled.zip"], commands, environment)

        classes, dex = staging / "classes", staging / "dex"
        classes.mkdir(); dex.mkdir()
        flags = list(JAVAC_FLAGS)
        jars = [ZXING, *(library.jars if play else [])]
        play_java = [*(SOURCE / name for name in play_build.SOURCES), *sorted((staging / "gen").rglob("*.java"))] if play else []
        h.run_command([tools["javac"], *flags, "-bootclasspath", android_jar, "-classpath", os.pathsep.join(map(str, jars)), "-d", classes,
                       *(SOURCE / name for name in DEX_JAVA), *(COMMON / name for name in COMMON_JAVA), *play_java],
                      ["<JDK>/javac", *flags, "-bootclasspath", "<SDK>/android.jar", "-classpath", "zxing-core-3.5.4.jar", "-d", "classes",
                       *DEX_JAVA, *("android-lab-common/" + name for name in COMMON_JAVA)],
                      commands, environment)
        # The redactor's checks gate the build (PR #22 review R1-6): a pattern change that stops masking must not ship.
        redactor_check = staging / "redactor-check"
        redactor_check.mkdir()
        h.run_command([tools["javac"], *flags, "-d", redactor_check, SOURCE / "src/Redactor.java", SOURCE / "tests/RedactorCheck.java"],
                      ["<JDK>/javac", *flags, "-d", "redactor-check", "src/Redactor.java", "tests/RedactorCheck.java"], commands, environment)
        h.run_command([tools["java"], "-cp", redactor_check, "com.vokativ.phoneagent.authlab.RedactorCheck"],
                      ["<JDK>/java", "-cp", "redactor-check", "com.vokativ.phoneagent.authlab.RedactorCheck"], commands, environment)
        # And its seeded fuzz test (fixed seed, about 15 s): realistic escapes, markdown and chunkings (Fable analysis 1).
        h.run_command([tools["javac"], *flags, "-d", redactor_check, SOURCE / "src/Redactor.java", SOURCE / "tests/RedactorFuzz.java"],
                      ["<JDK>/javac", *flags, "-d", "redactor-check", "src/Redactor.java", "tests/RedactorFuzz.java"], commands, environment)
        h.run_command([tools["java"], "-cp", redactor_check, "com.vokativ.phoneagent.authlab.RedactorFuzz"],
                      ["<JDK>/java", "-cp", "redactor-check", "com.vokativ.phoneagent.authlab.RedactorFuzz"], commands, environment)
        class_files = sorted(classes.rglob("*.class"))
        # The dex is built for API 29 although the manifest says 30: the client's minimum is Android 10 (D24), and d8 with --min-api 30
        # deletes every `SDK_INT < 30` branch as dead code (found on the API 29 emulator, 22 November 2026: Ui.java's fallback was gone).
        h.run_command([tools["d8"], "--lib", android_jar, "--min-api", "29", "--output", dex, *class_files, *jars],
                      ["<SDK>/d8", "--min-api", "29", "--output", "dex", "<classes>", "zxing-core-3.5.4.jar"], commands, environment)
        dex_files = sorted(dex.glob("classes*.dex"))
        if arguments.release:
            key = None   # the release key: checked before the build (release_certificates), used by apksigner below
        else:
            key = key_directory / lab_retention.KEYSTORE
            if not key.exists():
                h.run_command([tools["keytool"], "-genkeypair", "-keystore", key, "-storetype", "JKS", "-storepass", "android",
                               "-keypass", "android", "-alias", "auth-lab", "-keyalg", "RSA", "-keysize", "2048",
                               "-validity", "3650", "-dname", "CN=Android Auth Lab", "-noprompt"],
                              ["<JDK>/keytool", "-genkeypair", "<PRIVATE_LAB_KEY>"], commands, environment)
                key.chmod(0o600)
        icon_files = tuple(sorted(path.relative_to(staging).as_posix() for path in res_snapshot.rglob("*") if path.is_file()))
        source_names = ("build.py", "stage_harnesses.py", "AndroidManifest.xml", *icon_files, *DEX_JAVA, "tests/RedactorFuzz.java",
                        "assets/pi-login.mjs", "assets/vibe-login.py", "assets/pba-browser.py", "vibe_runtime.py",
                        "native/glibc-compat/glibc_compat.c",
                        "native/ptyrun/main.go", "native/ptyrun/keeper.go", "native/ptyrun/go.mod",
                        "native/exe-override/exe_override.c",
                        "native/omp-compat/omp_compat.c", "README.md", *(("play_build.py", "bundle.py", *play_build.SOURCES) if play else ()))
        provenance = {"schema": 1, "package": package, "created_at_utc": stamp, "abi": ABI,
                      "source_inputs": {**{name: h.digest(manifest_snapshot if manifest_snapshot and name == "AndroidManifest.xml" else (staging if name.startswith("res/") else SOURCE) / name)
                                           for name in source_names},
                                        **{"android-lab-common/" + name: h.digest(COMMON / name) for name in COMMON_JAVA},
                                        "lab-shared/" + ACP_RULES: h.digest(SHARED / ACP_RULES)},
                      "zxing": {"file": ZXING.name, **zxing},
                      "termux_debs": debs, "harnesses": harnesses_record, "native_payloads": native, "native_map": mapping, "ptyrun": pty_info, "musl_payloads": musl,
                      "vibe_runtime": vibe["provenance"], "pi_runtime": runtime, "acp_runtime": acp_runtime, "dex_outputs": {p.name: h.digest(p) for p in dex_files},
                      "toolset": {"groups": collected["group_bytes"], "data_bytes": collected["tree_bytes"],
                                  "native_files": len(tool_entries), "replaced_auth_lab_files": replaced,
                                  "missing_libraries": sorted(collected["missing"]),
                                  "not_16k_aligned": sorted(n for n, ok in collected["alignment"].items() if not ok),
                                  "inputs": collected["inputs"],
                                  "native": toolset.provenance_native(tool_entries.values())},
                      "limitations": (["release build: not debuggable, no exported component except the launcher activity, signed with the release key",
                                       "Termux-built and vendor binaries; redistribution rights not cleared"] if arguments.release else
                                      ["lab build: debuggable, activity exported to adb only (DUMP permission), lab signing key",
                                       "Termux-built and vendor binaries; redistribution rights not cleared"])}
        provenance["inputs_lock"] = checked
        if version_code is not None:
            provenance["version_code_override"] = version_code
        if version_name is not None:
            provenance["version_name_override"] = version_name
        if arguments.release:
            provenance["release"] = {"manifest": h.digest(run / "AndroidManifest.release.xml"),
                                     "keystore_certificate_sha256": sorted(release_certificates),   # the APK's own signer is known only after signing: release-signer.json
                                     "frozen_package": package}
        if play:
            provenance["play"] = {"manifest": h.digest(manifest_file), "library": library.record}
        provenance["toolset"]["inputs_lock"] = collected["lock"]
        manifest = run / "build-provenance.json"
        h.save_json(manifest, toolset.portable(provenance))

        unsigned, aligned = staging / "unsigned.apk", staging / "aligned.apk"
        with zipfile.ZipFile(resources) as original, zipfile.ZipFile(unsigned, "x", allowZip64=True) as archive:
            for info in original.infolist():
                if not info.is_dir():
                    entry = zipfile.ZipInfo(info.filename, (1980, 1, 1, 0, 0, 0))
                    entry.compress_type = zipfile.ZIP_STORED
                    with original.open(info) as src, archive.open(entry, "w") as dst:
                        shutil.copyfileobj(src, dst, h.CHUNK)
            for path in dex_files:
                h.zip_stream(archive, path, path.name)
            for item in mapping:
                # Mistral Vibe's libraries are stored deflated (the manifest has extractNativeLibs=true, so the installer unpacks
                # them): with them stored the one lab APK passes 2 GiB, which zipalign cannot open ("Unable to open ... as zip
                # archive"). libvibe_runtime.so is a ZIP already.
                packed = item["extracted_filename"].startswith(vibe_runtime.PREFIX) and item["extracted_filename"] != vibe_runtime.RUNTIME
                h.zip_stream(archive, staging / item["extracted_filename"], item["apk_entry"],
                             zipfile.ZIP_DEFLATED if packed else zipfile.ZIP_STORED)
            for entry in tool_entries.values():
                toolset.zip_verified(archive, entry["source"], f"lib/{ABI}/{entry['apk_name']}", entry["sha256"])
            h.zip_stream(archive, collected["tree_zip"], "assets/tools-tree.zip")
            h.zip_stream(archive, tools_dir / "native-map.json", "assets/tools-map.json")
            for name in ("native-map.json", "pi-runtime.zip", "acp-runtime.zip"):
                h.zip_stream(archive, staging / name, "assets/" + name)
            h.zip_stream(archive, SOURCE / "assets/pi-login.mjs", "assets/pi-login.mjs")
            h.zip_stream(archive, SOURCE / "assets/vibe-login.py", "assets/vibe-login.py")
            h.zip_stream(archive, SOURCE / "assets/pba-browser.py", "assets/pba-browser.py")
            h.zip_stream(archive, SHARED / ACP_RULES, "assets/" + ACP_RULES)
            h.zip_stream(archive, manifest, "assets/build-provenance.json")
            for path in sorted((SOURCE / "assets/licences").rglob("*")):
                if path.is_file():
                    h.zip_stream(archive, path, "assets/licences/" + path.relative_to(SOURCE / "assets/licences").as_posix())
            for path in sorted((SOURCE / "assets/art").glob("*.webp")):  # the illustrations (docs/ART_STYLE.md): already compressed, so stored
                h.zip_stream(archive, path, "assets/art/" + path.name)
            for path in sorted((SOURCE / "assets/signin").glob("*.webp")):  # the screenshots of the sign-in guides (signin_shots.py, #140 R6-14): already compressed, so stored
                h.zip_stream(archive, path, "assets/signin/" + path.name)
            for path in sorted((SOURCE / "assets/away").glob("*.webp")):  # screenshots of Tailscale's own pages for the Away from home guide (AwayPictures), owner-approved and blurred
                h.zip_stream(archive, path, "assets/away/" + path.name)
        h.run_command([tools["zipalign"], "-P", "16", "-f", "4", unsigned, aligned],
                      ["<SDK>/zipalign", "-P", "16", "-f", "4", "unsigned.apk", "aligned.apk"], commands, environment)
        # The finished APK, before signing: the zip is 16 KB-aligned and every ELF in it can load on 16 KB pages (backlog §15, #42).
        h.run_command([tools["zipalign"], "-c", "-P", "16", "4", aligned], ["<SDK>/zipalign", "-c", "-P", "16", "4", "aligned.apk"],
                      commands, environment)
        bad, _ = native_alignment.scan_apk(aligned)
        native_alignment.enforce(bad, "auth-lab.apk", complete=True)
        # --play keeps no APK: the bundle is the product. This one only feeds bundle.py, and could not run: its archives are assets, not modules.
        apk = staging / "auth-lab-play.apk" if play else run / ("auth-lab-release.apk" if arguments.release else "auth-lab-fixture.apk" if getattr(arguments, "fixture", False) else "auth-lab-client.apk" if client_copy else "auth-lab.apk")
        if arguments.release:
            # Signed under a temporary name and renamed only after the checks pass: whatever happens before that (a failed or
            # interrupted signing, a failed check, Ctrl-C), no file exists under the final name. The password goes to apksigner
            # through the environment, not its command line.
            partial = apk.with_name(apk.name + ".partial")
            try:
                h.run_command([tools["apksigner"], "sign", "--ks", release_keystore, "--ks-key-alias", arguments.release_key_alias,
                               "--ks-pass", "env:" + release_build.PASSWORD_VARIABLE, "--key-pass", "env:" + release_build.PASSWORD_VARIABLE,
                               "--v4-signing-enabled", "false", "--out", partial, aligned],
                              ["<SDK>/apksigner", "sign", "<RELEASE_KEY>", "--out", "auth-lab-release.apk", "aligned.apk"],
                              commands, environment)
                # The checks on the finished file: the compiled manifest (not debuggable, no unprotected export, the frozen package)
                # and the signer (never a lab key).
                release_facts = release_build.check_apk(tools["aapt2"], partial, "play" if play else "authlab")
                release_facts["signer_sha256"] = release_build.refuse_lab_signed_apk(
                    tools["apksigner"], partial, tools["keytool"], release_build.lab_keystores(extra=[key_directory / lab_retention.KEYSTORE]), environment)
                partial.rename(apk)
            finally:
                partial.unlink(missing_ok=True)   # nothing left over, on success (already renamed) or on any failure, Ctrl-C included
            (run / "release-signer.json").write_text(json.dumps({"apk": apk.name, "signer_sha256": release_facts["signer_sha256"]}) + "\n")
        else:
            h.run_command([tools["apksigner"], "sign", "--ks", key, "--ks-key-alias", "auth-lab", "--ks-pass", "pass:android",
                           "--key-pass", "pass:android", "--v4-signing-enabled", "false", "--out", apk, aligned],
                          ["<SDK>/apksigner", "sign", "<PRIVATE_LAB_KEY>", "--out", "auth-lab.apk", "aligned.apk"],
                          commands, environment)
        bundle_report = None
        if play:
            signer = bundle.Signer(release_keystore, arguments.release_key_alias, release_build.PASSWORD_VARIABLE, release_build.release_password()) \
                if arguments.release else bundle.lab_signer(key)
            bundle_report = bundle.build_bundle(apk, run, staging, manifest_file, version, tools, android_jar, signer, package, app_res=res_snapshot,
                                                play=bundle.Play(library.resources, staging / "ids.txt"),
                                                check=(lambda built: release_build.require_jar_signer(tools["keytool"], built, release_certificates)) if arguments.release else None)
        elif bundling:   # after the APK is final and signed: the APK's bytes do not depend on this step
            bundle_report = bundle.build_bundle(apk, run, staging, manifest_file, version, tools, android_jar, bundle.lab_signer(key), PACKAGE, app_res=res_snapshot)
        for path in run.iterdir():
            if path.is_file():
                path.chmod(0o600)
        print(json.dumps({**({} if play else {"apk": str(apk), "apk_sha256": h.digest(apk)["sha256"], "bytes": apk.stat().st_size}),
                          "provenance": str(manifest), "package": package,
                          **({"release": release_facts} if arguments.release else {}),
                          **({"bundle": bundle_report["bundle"], "bundle_report": str(run / "bundle-report.json")} if bundle_report else {})},
                         sort_keys=True))
        build_run.complete()
    finally:
        if check_only:
            build_run.discard()
        else:
            build_run.close()
    # Reached by a finished APK build only: a check-only build returns from inside the `try` above (its run is discarded there), so
    # the prune at the start of build() is the one that covers --verify-only / --update-lock.
    try:
        lab_retention.prune(output, keep, keep_pinned=getattr(arguments, "keep_pinned", None), current=run)   # after close(): staging gone; this run's lock is still held
    finally:
        build_run.release()


def _terminated(signum, frame):
    """SIGTERM / SIGHUP (scripts/wscheck's timeout and Ctrl-C, a closed terminal): leave through SystemExit, so build()'s `finally`
    runs (staging/ removed, a --verify-only run directory discarded, the run's lock released). Python runs this handler in the main
    thread, also while it waits for a child (go, javac ...: subprocess.run kills the child when this raises). Further signals are
    ignored from here on so that they cannot cut the cleanup short; SIGKILL, after wscheck's grace, still can."""
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, signal.SIG_IGN)
    name = signal.Signals(signum).name
    try:
        print(f"Auth lab build killed by {name}", file=sys.stderr)
    except OSError:      # a dead terminal (EIO) or a closed pipe must not stop the exit
        pass
    raise SystemExit(128 + signum)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk")
    parser.add_argument("--node-usr", default=str(CACHE / "node-aarch64-extract/data/data/com.termux/files/usr"))
    parser.add_argument("--node-debs", default=str(CACHE / "node-aarch64-debs"))
    parser.add_argument("--pi-install", default=_staged["pi"]["install"] if _staged else str(CACHE / "pi-install"))
    parser.add_argument("--acp-install", default=_staged["acp"]["install"] if _staged and "acp" in _staged else str(CACHE / "acp-install"))
    lab_retention.add_arguments(parser, "auth")
    parser.add_argument("--verify-only", action="store_true",
                        help="check the staged inputs against inputs.lock.json (and the toolset's lock); build nothing "
                             "(no SDK, JDK, Go or Zig needed)")
    parser.add_argument("--against", metavar="PROVENANCE",
                        help="with --verify-only: also check that the inputs reproduce this earlier build-provenance.json")
    parser.add_argument("--compile-check", action="store_true",
                        help="only javac the app's sources against android.jar into a temp directory (seconds; no staging, dex or APK)")
    parser.add_argument("--update-lock", action="store_true",
                        help="rewrite this lab's inputs.lock.json from the staged inputs (only after a deliberate re-stage; "
                             "the toolset's lock is the tools lab's build.py --update-lock); build nothing")
    parser.add_argument("--version-code", type=int, metavar="N",
                        help="override the manifest's versionCode, 1 to 2147483647 (same source, same signer): for building two APKs of one app to "
                             "test an update (lab/android-auth-lab/update_test.py); recorded in the provenance; works with --release too")
    parser.add_argument("--version-name", metavar="NAME",
                        help="override the manifest's versionName (1.0), e.g. 1.1 for a Play release: letters, digits and . _ + - only, at most 50; "
                             "recorded in the provenance; works with --release and --play")
    parser.add_argument("--release", action="store_true",
                        help="release build (docs/RELEASE_BUILD.md): not debuggable, no exported component but the launcher, signed with "
                             "--release-keystore, never with a lab key; output auth-lab-release.apk. The lab build is unchanged without this flag")
    parser.add_argument("--release-keystore", metavar="PATH",
                        help="the release keystore (make one with lab/android-lab-common/release_build.py new-keystore); its password "
                             f"comes from the environment variable {release_build.PASSWORD_VARIABLE}, never from an argument")
    parser.add_argument("--release-key-alias", default=release_build.DEFAULT_ALIAS, metavar="ALIAS")
    parser.add_argument("--bundle", action="store_true",
                        help="also build an Android App Bundle of the finished APK (auth-lab.aab, bundle-report.json: sizes per module): the base is "
                             "the app, the native files are install-time feature modules (lab/android-auth-lab/bundle.py). The APK is the same "
                             "with or without this flag. Lab build only: signed with the lab key, not an upload key")
    parser.add_argument("--fixture", action="store_true",
                        help=f"build the test-only copy {FIXTURE_PACKAGE} (auth-lab-fixture.apk): the same app under its own application id and storage, "
                             "for sign-out tests on planted fakes (AGENTS.md R6). Lab key; never with --release or --bundle")
    parser.add_argument("--client-copy", action="store_true",
                        help=f"build the phone role's test copy {CLIENT_PACKAGE} (auth-lab-client.apk) for a lab device as the client (D104): its own application "
                             "id and storage, never signed in, installed and uninstalled by phone_client_test.py. Lab key; strip it with client_repack.py")
    parser.add_argument("--play", action="store_true",
                        help=f"build the Google Play app {PLAY_PACKAGE} (docs/PLAY_MODULES.md): play.aab, with the agents as modules downloaded on demand. With "
                             "--release it is the file to upload (release key, --version-code needed); without, a debuggable test bundle signed with the lab key")
    arguments = parser.parse_args()
    if arguments.fixture and arguments.client_copy:
        parser.error("--fixture and --client-copy are two different test copies; build one at a time")
    if arguments.client_copy and (arguments.release or arguments.bundle or arguments.verify_only or arguments.update_lock or arguments.play or arguments.compile_check):
        parser.error("--client-copy builds the client test copy; it cannot be combined with --release, --bundle, --play, --verify-only, --update-lock or --compile-check")
    if arguments.play and (arguments.bundle or arguments.fixture or arguments.verify_only or arguments.update_lock or arguments.compile_check):
        parser.error("--play builds the Google Play bundle; it combines only with --release, --version-code and --version-name")
    if arguments.play and arguments.release and arguments.version_code is None:
        parser.error("--play --release needs --version-code: Google Play refuses a code it has seen before")
    if arguments.fixture and (arguments.release or arguments.bundle or arguments.verify_only or arguments.update_lock):
        parser.error("--fixture builds the test copy; it cannot be combined with --release, --bundle, --verify-only or --update-lock")
    if arguments.bundle and (arguments.release or arguments.verify_only or arguments.update_lock):
        parser.error("--bundle builds from a finished lab APK; it cannot be combined with --release, --verify-only or --update-lock")
    if arguments.compile_check and (arguments.release or arguments.bundle or arguments.fixture or arguments.verify_only or arguments.update_lock
                                    or arguments.version_code is not None or arguments.version_name is not None):
        parser.error("--compile-check only compiles; it cannot be combined with any other mode")
    if arguments.against and not arguments.verify_only:
        parser.error("--against needs --verify-only")
    if arguments.version_code is not None and not 1 <= arguments.version_code <= MAX_VERSION_CODE:
        parser.error(f"--version-code must be 1 to {MAX_VERSION_CODE} (Android's versionCode is a positive 32-bit integer)")
    if arguments.version_code is not None and (arguments.verify_only or arguments.update_lock):
        parser.error("--version-code changes the APK; it cannot be combined with --verify-only or --update-lock")
    if arguments.version_name is not None and not VERSION_NAME.match(arguments.version_name):
        parser.error("--version-name must be 1 to 50 letters, digits, '.', '_', '+' or '-', starting with a letter or digit (e.g. 1.1)")
    if arguments.version_name is not None and (arguments.verify_only or arguments.update_lock):
        parser.error("--version-name changes the APK; it cannot be combined with --verify-only or --update-lock")
    if arguments.release and (arguments.verify_only or arguments.update_lock):
        parser.error("--release builds an APK; it cannot be combined with --verify-only or --update-lock")
    if arguments.release_key_alias != release_build.DEFAULT_ALIAS and not arguments.release:
        parser.error("--release-key-alias only applies with --release")
    if bool(arguments.release_keystore) != arguments.release:
        if arguments.release:   # a release is signed with its own key, never the lab key; the error teaches where that key lives
            parser.error(release_build.missing_keystore_message())
        parser.error("--release-keystore only applies with --release")
    signal.signal(signal.SIGTERM, _terminated)   # Ctrl-C stays KeyboardInterrupt: it already unwinds through the same `finally`
    signal.signal(signal.SIGHUP, _terminated)
    try:
        if arguments.compile_check:
            compile_check(arguments)
        else:
            build(arguments)
    except Exception as error:
        print("Auth lab build failed:", error, file=sys.stderr)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:   # what the tool itself said (no password is on any command line)
            said = error.stderr.decode("utf-8", "replace") if isinstance(error.stderr, bytes) else error.stderr
            print(said[-4000:], file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
