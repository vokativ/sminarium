#!/usr/bin/env python3
"""Package explicit local Termux Node and Pi inputs; never download or patch ELF."""
import argparse
import contextlib
import datetime
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import struct
import subprocess
import sys
import uuid
import zipfile

SOURCE = Path(__file__).resolve().parent
REPOSITORY = SOURCE.parents[1]
sys.path.insert(0, str(SOURCE.parent / "android-lab-common"))
import lab_retention  # noqa: E402  (run-directory retention, free-space check, --stream: shared with the other build.py scripts)
CACHE = Path.home() / ".phone-agent-harness-cache"
CHUNK = 1024 * 1024
PACKAGE = "com.vokativ.phoneagent.pilab"
SYSTEM_LIBS = {"libc.so", "libm.so", "libdl.so", "liblog.so"}
DEBS_BY_ABI = {
    "x86_64": [
        ("nodejs-lts_24.18.0-1_x86_64.deb", "2a41c61c609993a7d897fed130adf4d6debb0b30713ab85bb47c2fc8373458ba"),
        ("libc++_*_x86_64.deb", "c9bcd9a8067a19c9c0e4893a72d314a2e37d6b67ce8dd05c67b9bbacad044b4f"),
        ("openssl_3.6.5*_x86_64.deb", "540f144592d23d35672976e175ede1b5d8cf464f153f646df5d4e6dcd8491a15"),
        ("c-ares_1.34.8*_x86_64.deb", "c5d6194d69a04089040ca50dad96ed7df8773bd3c3d7c4be7d1dd5661ceae6b4"),
        ("libicu_78.3*_x86_64.deb", "19fa8c4d828719f465d523983b1e0d833e4130bb22790104638965d97e27fe60"),
        ("libsqlite_3.54.0*_x86_64.deb", "8c15e92cef3cb7dc387644c438aa35abab408e3211fcc9c0da6f35cfa0213202"),
        ("zlib_1.3.2*_x86_64.deb", "c61b089dd30981452f5953b2bad4c4e7857062b2abd971f87fb0aec441bc02f4"),
    ],
    "arm64-v8a": [
        ("c-ares_1.34.9_aarch64.deb", "623d84855e176f3f2a415d24c0e1d2f529356f4b5439bb3313e6d7ff0da4585c"),
        ("libc++_30_aarch64.deb", "53d0b84a7ba7459024257cb94d5b136fe13ef858567f65a8064b35950799f2ca"),
        ("libicu_79.1_aarch64.deb", "83c980a010e957738e3567127801d66a1b9bd7e404a4fda98788048ee57d606c"),
        ("libsqlite_3.55.0_aarch64.deb", "0c8374c392f60b43eb61437dae1b30d1a45807960a6b80f356a398b6b722ea3a"),
        ("nodejs-lts_24.24.0-1_aarch64.deb", "b7c171b8f490714933be33d522877fd933c49383e75646bb362019b2154a8678"),
        ("openssl_1:4.1.1_aarch64.deb", "7fc9cc8ce4e8212cabb70d782dbfdebffab1a42a5f9aee15b706be19e51a5368"),
        ("openssl3_3.6.5_aarch64.deb", "8efc6eb4dc623d669ede8da9c05a52e263ea676d394cc6560cfade0d55ffdcf4"),
        ("zlib_1.4_aarch64.deb", "e3027565ae50bcd8ba5113c988b589754ae192c9cc3e6afbe3e4ed7c06b2598e"),
    ],
}
DEBS = DEBS_BY_ABI["x86_64"]


def digest(path):
    sha = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(CHUNK), b""):
            sha.update(block)
            size += len(block)
    return {"sha256": sha.hexdigest(), "size": size}


def json_bytes(value):
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("utf-8")


def save_json(path, value):
    with path.open("xb") as stream:
        stream.write(json_bytes(value))


def require_file(path, label):
    path = path.expanduser().resolve(strict=True)
    if not path.is_file():
        raise ValueError("Missing " + label + ": " + str(path))
    return path


def digest_bytes(data):
    """digest() of bytes held in memory (a ZIP built in a BytesIO, where nothing is written to disk)."""
    return {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}


def snapshot(source, destination=None):
    """Copy `source` to `destination` (mode 0400) and return its sha256 and size, hashed during the copy; the input must stay
    unchanged while it is read. With destination=None nothing is written: the same read, check and result, no copy."""
    with source.open("rb") as original, \
            (destination.open("xb") if destination is not None else contextlib.nullcontext()) as copied:
        before = os.fstat(original.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("Input is not a regular file: " + str(source))
        sha = hashlib.sha256()
        count = 0
        for block in iter(lambda: original.read(CHUNK), b""):
            if copied is not None:
                copied.write(block)
            sha.update(block)
            count += len(block)
        if copied is not None:
            copied.flush()
            os.fsync(copied.fileno())
        after = os.fstat(original.fileno())
        if count != before.st_size or any(getattr(before, field) != getattr(after, field)
                for field in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")):
            raise ValueError("Input changed during snapshot: " + str(source))
    if destination is not None:
        destination.chmod(0o400)
    return {"sha256": sha.hexdigest(), "size": count}


def elf_metadata(path, expected_machine=62, strict=True):
    """Read bounded ELF64 program/dynamic tables without loading or modifying bytes."""
    size = path.stat().st_size
    with path.open("rb") as stream:
        header = stream.read(64)
        if len(header) != 64 or header[:7] != b"\x7fELF\x02\x01\x01":
            raise ValueError("Expected little-endian ELF64: " + str(path))
        fields = struct.unpack("<16sHHIQQQIHHHHHH", header)
        if fields[1] != 3 or fields[2] != expected_machine:
            raise ValueError(f"Expected ET_DYN and machine {expected_machine}: {path}")
        ph_offset, ph_size, ph_count = fields[5], fields[9], fields[10]
        if ph_size != 56 or not 0 < ph_count <= 1024 or ph_offset + ph_size * ph_count > size:
            raise ValueError("Invalid ELF program headers")
        loads, dynamics = [], []
        interpreter = None
        for index in range(ph_count):
            stream.seek(ph_offset + index * ph_size)
            kind, flags, offset, virtual, _, file_size, memory_size, alignment = struct.unpack(
                "<IIQQQQQQ", stream.read(56))
            if offset + file_size > size:
                raise ValueError("ELF segment exceeds file")
            if kind == 1:
                loads.append({"offset": offset, "virtual_address": virtual, "file_size": file_size,
                              "memory_size": memory_size, "alignment": alignment, "flags": flags})
            elif kind == 3:
                if not 0 < file_size <= 4096:
                    raise ValueError("Invalid ELF interpreter size")
                stream.seek(offset)
                data = stream.read(file_size)
                if data[-1:] != b"\0":
                    raise ValueError("Unterminated ELF interpreter")
                interpreter = data[:-1].decode("ascii")
            elif kind == 2:
                if file_size > CHUNK or file_size % 16:
                    raise ValueError("Invalid ELF dynamic table")
                stream.seek(offset)
                table = stream.read(file_size)
                for entry in range(0, len(table), 16):
                    tag, value = struct.unpack_from("<qQ", table, entry)
                    if tag == 0:
                        break
                    dynamics.append((tag, value))
        if not loads:
            raise ValueError("ELF has no PT_LOAD")
        compatible = all(item["alignment"] >= 16384 and item["offset"] % 16384
                         == item["virtual_address"] % 16384 for item in loads)
        if not compatible and strict:   # strict=False: the caller decides (the auth lab, through native_alignment and its exceptions)
            raise ValueError("ELF PT_LOAD is not 16 KiB compatible: " + str(path))
        strtab = next((value for tag, value in dynamics if tag == 5), None)
        strsize = next((value for tag, value in dynamics if tag == 10), None)
        strings = b""
        if strtab is not None:
            if strsize is None or not 0 < strsize <= 16 * CHUNK:
                raise ValueError("Invalid ELF string table size")
            mapped = next((item["offset"] + strtab - item["virtual_address"] for item in loads
                           if item["virtual_address"] <= strtab and strtab + strsize
                           <= item["virtual_address"] + item["file_size"]), None)
            if mapped is None:
                raise ValueError("ELF DT_STRTAB is outside file-backed PT_LOAD")
            stream.seek(mapped)
            strings = stream.read(strsize)
        def dynamic_string(index):
            if index >= len(strings):
                raise ValueError("ELF dynamic string exceeds table")
            end = strings.find(b"\0", index)
            if end < 0:
                raise ValueError("Unterminated ELF dynamic string")
            return strings[index:end].decode("utf-8")
        return {"class": "ELF64", "machine": "x86_64", "type": "ET_DYN",
                "interpreter": interpreter, "load_segments": loads, "load_alignment_16kb": compatible,
                "dt_needed": [dynamic_string(value) for tag, value in dynamics if tag == 1],
                "dt_soname": next((dynamic_string(value) for tag, value in dynamics if tag == 14), None),
                "dt_runpath": next((dynamic_string(value) for tag, value in dynamics if tag == 29), None),
                "dt_rpath": next((dynamic_string(value) for tag, value in dynamics if tag == 15), None)}


def native_filename(name):
    if not re.fullmatch(r"lib[A-Za-z0-9_+.-]+\.so(?:\.[A-Za-z0-9_-]+)*", name):
        raise ValueError("Unsupported DT_NEEDED basename: " + name)
    if name.endswith(".so"):
        return name
    stem, suffix = name.split(".so", 1)
    return stem + "_so" + suffix.replace(".", "_") + ".so"


def native_closure(usr, staging, abi="x86_64"):
    expected_machine = 183 if abi == "arm64-v8a" else 62
    root = usr.resolve(strict=True)
    library_root = (root / "lib").resolve(strict=True)
    pending = [("node", root / "bin" / "node")]
    seen, filenames, mapping, records = set(), set(), [], []
    while pending:
        needed, source = pending.pop(0)
        if needed in seen:
            continue
        seen.add(needed)
        resolved = require_file(source, "Termux " + needed)
        resolved.relative_to(root if needed == "node" else library_root)
        filename = "libnode_exec.so" if needed == "node" else native_filename(needed)
        if filename in filenames:
            raise ValueError("Installer filename collision: " + filename)
        filenames.add(filename)
        copied = staging / filename
        record = snapshot(resolved, copied)
        metadata = elf_metadata(copied, expected_machine)
        if needed == "node" and metadata["interpreter"] != "/system/bin/linker64":
            raise ValueError("Node PT_INTERP must be /system/bin/linker64")
        record.update({"needed_name": needed, "apk_entry": f"lib/{abi}/{filename}",
                       "extracted_filename": filename})
        mapping.append(record.copy())
        records.append({**record, "source": str(source.relative_to(root)),
                        "resolved_source": str(resolved.relative_to(root)), "elf": metadata,
                        "bytes_modified": False})
        for dependency in metadata["dt_needed"]:
            if dependency not in SYSTEM_LIBS:
                native_filename(dependency)
                pending.append((dependency, library_root / dependency))
    return mapping, records


def binary_kind(prefix):
    if prefix[:4] == b"\x7fELF":
        return "foreign-platform-ELF"
    if prefix[:4] in (b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf",
                      b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca",
                      b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca"):
        return "foreign-platform-Mach-O"
    if prefix[:2] == b"MZ":
        return "foreign-platform-PE"
    return None


def zip_stream(archive, source, name, compression=zipfile.ZIP_STORED, expected=None):
    """Add `source` to `archive`. With `expected` (a {"sha256", "size"} record) the bytes read are checked against it: the
    no-copy builds zip the original files, so this is what ties the archive to the digests taken before."""
    info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
    info.compress_type = compression
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | 0o444) << 16
    with archive.open(info, "w", force_zip64=source.stat().st_size >= 2 ** 31) as destination, \
            source.open("rb") as original:
        if expected is None:
            shutil.copyfileobj(original, destination, CHUNK)
            return
        sha, count = hashlib.sha256(), 0
        for block in iter(lambda: original.read(CHUNK), b""):
            destination.write(block)
            sha.update(block)
            count += len(block)
    if sha.hexdigest() != expected["sha256"] or count != expected["size"]:
        raise ValueError("Input changed while it was zipped: " + str(source))


def runtime_payload(install, staging, expected_version="1.1.0", copy=True):
    """Pi's runtime ZIP and manifest. With copy=False (the check-only builds) nothing is copied into `staging` except the small
    manifest: the members are hashed where they are, and the ZIP, built from the originals (checked against those hashes), is
    kept in memory; its digest is the same as the copied build's."""
    modules = install / "node_modules"
    if modules.is_symlink() or not modules.is_dir():
        raise ValueError("node_modules must be a real directory")
    root = modules.resolve(strict=True)
    # Validate the whole closure before reading any package manifest through it.
    input_files = []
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
            relative = path.relative_to(root).as_posix()
            if "\\" in relative:
                raise ValueError("Backslash in runtime path: " + relative)
            input_files.append(path)
    package_path = root / "@earendil-works/pi-coding-agent/package.json"
    package = json.loads(package_path.read_text(encoding="utf-8"))
    if package.get("name") != "@earendil-works/pi-coding-agent" or package.get("version") != expected_version:
        raise ValueError("Pi package must be @earendil-works/pi-coding-agent@" + expected_version)
    lock_path = require_file(install / "package-lock.json", "Pi package lock")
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
        inventory.append({"path": path, "name": actual.get("name") if actual else
                          entry.get("name", path.rsplit("node_modules/", 1)[-1]),
                          "version": entry.get("version"), "license": entry.get("license"),
                          "installed_license": actual.get("license") if actual else None,
                          "resolved": entry.get("resolved"), "integrity": entry.get("integrity"),
                          "installed": actual is not None})
    members, exclusions = [], []
    examples = {"path": "node_modules/@earendil-works/pi-coding-agent/examples/", "count": 0, "bytes": 0}
    sources = {}
    payload = staging / "payload"
    if copy:
        payload.mkdir()
    for source in input_files:
        relative = "node_modules/" + source.relative_to(root).as_posix()
        with source.open("rb") as stream:
            reason = binary_kind(stream.read(4))
        if relative.startswith(examples["path"]):
            info = digest(source)
            examples["count"] += 1
            examples["bytes"] += info["size"]
            exclusions.append({"path": relative, "reason": reason or "pi-coding-agent-examples", **info})
        elif reason:
            exclusions.append({"path": relative, "reason": reason, **digest(source)})
        else:
            target = None
            if copy:
                target = payload / relative
                target.parent.mkdir(parents=True, exist_ok=True)
            members.append({"path": relative, **snapshot(source, target)})
            sources[relative] = source
    relative = "extension/synthetic-note-tool.js"
    target = None
    if copy:
        target = payload / relative
        target.parent.mkdir()
    members.append({"path": relative, **snapshot(SOURCE / relative, target)})
    sources[relative] = SOURCE / relative
    if not any(item["path"] == "node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js" for item in members):
        raise ValueError("Pi bundled CLI is missing")
    manifest = staging / "pi-runtime-manifest.json"
    save_json(manifest, {"schema": 1, "members": members,
                         "self_entry": "pi-runtime-manifest.json",
                         "self_digest_source": "build-provenance.json/runtime/manifest"})
    runtime = staging / "pi-runtime.zip"
    sink = None if copy else io.BytesIO()
    with zipfile.ZipFile(runtime if copy else sink, "x") as archive:
        for item in members:
            if copy:
                zip_stream(archive, payload / item["path"], item["path"], zipfile.ZIP_DEFLATED)
            else:
                zip_stream(archive, sources[item["path"]], item["path"], zipfile.ZIP_DEFLATED, item)
        zip_stream(archive, manifest, "pi-runtime-manifest.json", zipfile.ZIP_DEFLATED)
    if copy:
        shutil.rmtree(payload)
    return {"zip": digest(runtime) if copy else digest_bytes(sink.getbuffer()), "manifest": digest(manifest), "member_count": len(members),
            "package_lock": digest(lock_path), "package_inventory": inventory,
            "exclusions": exclusions, "examples_excluded": examples,
            "native_helper_exclusion_basis": "pi-tui native-platform.js gates darwin/win32 or linux+DISPLAY; Android platform has no native helper"}


def java_tool(name):
    home = os.environ.get("JAVA_HOME")
    located = Path(home) / "bin" / name if home else shutil.which(name)
    if not located:
        raise ValueError("Supply JDK 17 via JAVA_HOME or PATH")
    return require_file(Path(located), "JDK " + name)


def sdk_directory(explicit):
    root = Path(explicit or os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME")
                or Path.home() / "Android/Sdk").expanduser().resolve()
    if not root.is_dir():
        raise ValueError("Installed Android SDK not found; supply --sdk")
    return root


def properties(path):
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            if key.strip() in ("Pkg.Revision", "Pkg.Desc", "AndroidVersion.ApiLevel"):
                result[key.strip()] = value.strip()
    return result


def private_output(argument):
    root = Path(argument).expanduser().absolute()
    try:
        relative = root.resolve().relative_to(REPOSITORY)
    except ValueError:
        relative = None
    if relative is not None and (not relative.parts or
            (relative.parts[0] != "private-artifacts" and "build" not in relative.parts)):
        raise ValueError("Repository output must be ignored private-artifacts/ or build/")
    if root.is_symlink():
        raise ValueError("Output may not be a symlink")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("Output must be current-user-owned mode 0700")
    return root.resolve()


def run_command(actual, recorded, commands, environment):
    completed = subprocess.run([str(value) for value in actual], check=True, env=environment,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    commands.append({"argv": recorded, "stdout": completed.stdout.decode("utf-8", "replace"),
                     "stderr": completed.stderr.decode("utf-8", "replace")})
    return completed


def apk_offsets(path, mapping):
    offsets = {}
    with zipfile.ZipFile(path) as archive, path.open("rb") as stream:
        for item in mapping:
            info = archive.getinfo(item["apk_entry"])
            stream.seek(info.header_offset)
            fields = struct.unpack("<IHHHHHIIIHH", stream.read(30))
            offset = info.header_offset + 30 + fields[-2] + fields[-1]
            if fields[0] != 0x04034B50 or info.compress_type != zipfile.ZIP_STORED or offset % 16384:
                raise ValueError("Final native APK entry is not stored/16 KiB zip-aligned")
            offsets[item["apk_entry"]] = {"data_offset": offset, "alignment": 16384, "compression": "stored"}
        if archive.getinfo("assets/pi-runtime.zip").compress_type != zipfile.ZIP_STORED:
            raise ValueError("Runtime ZIP APK entry must be stored")
    return offsets


def build(arguments):
    os.umask(0o077)
    if sys.platform != "linux" or os.uname().machine != "x86_64":
        raise ValueError("SDK-only recipe requires Linux x86_64")
    sdk = sdk_directory(arguments.sdk)
    android_jar = require_file(sdk / "platforms/android-36/android.jar", "SDK 36 android.jar")
    tool_dir = sdk / "build-tools/36.0.0"
    tools = {name: require_file(tool_dir / name, "SDK " + name)
             for name in ("aapt2", "d8", "zipalign", "apksigner")}
    tools.update({name: java_tool(name) for name in ("javac", "keytool")})
    tool_inputs = {**tools, "d8_jar": require_file(tool_dir / "lib/d8.jar", "D8 JAR"),
                   "apksigner_jar": require_file(tool_dir / "lib/apksigner.jar", "apksigner JAR")}
    sdk_properties = require_file(tool_dir / "source.properties", "build-tools metadata")
    if properties(sdk_properties).get("Pkg.Revision") != "36.0.0":
        raise ValueError("SDK build-tools must be 36.0.0")
    deb_directory = Path(arguments.termux_debs).expanduser().resolve(strict=True)
    deb_inputs = []
    debs_list = DEBS_BY_ABI.get(arguments.abi, DEBS_BY_ABI["x86_64"])
    for pattern, expected in debs_list:
        matches = sorted(deb_directory.glob(pattern))
        if len(matches) != 1:
            raise ValueError("Expected exactly one pinned .deb matching " + pattern)
        info = digest(require_file(matches[0], "pinned Termux .deb"))
        if info["sha256"] != expected:
            raise ValueError("Pinned Termux .deb SHA-256 mismatch: " + matches[0].name)
        deb_inputs.append({"filename": matches[0].name, **info, "expected_sha256": expected})
    keep, min_free = lab_retention.limits(arguments)
    lab_retention.keep_pinned_limit(arguments)   # a bad --keep-pinned / PBA_LAB_KEEP_PINNED fails the build here, not silently in prune
    output, key_directory = lab_retention.resolve_output(arguments, "pi", private_output)
    lab_retention.check_free_space(output, min_free)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run = output / ("run-" + stamp + "-" + uuid.uuid4().hex[:12])
    build_run = lab_retention.BuildRun(run)   # the directory, its lock (held to the end of the build), staging/
    staging = build_run.staging
    commands, environment = [], os.environ.copy()
    try:
        # First thing: whatever an earlier build left behind (a killed run-* past the retention grace) goes now.
        lab_retention.prune(output, keep, keep_pinned=getattr(arguments, "keep_pinned", None), current=run)
        version = run_command([tools["javac"], "-version"], ["<JDK>/javac", "-version"], commands, environment)
        if not re.search(r"javac 17(?:\.|\s|$)", (version.stdout + version.stderr).decode("utf-8")):
            raise ValueError("JDK javac 17 is required")
        mapping, native = native_closure(Path(arguments.termux_usr).expanduser(), staging, arguments.abi)
        runtime = runtime_payload(Path(arguments.pi_install).expanduser().resolve(strict=True), staging)
        save_json(staging / "native-map.json", mapping)
        classes, dex = staging / "classes", staging / "dex"
        classes.mkdir()
        dex.mkdir()
        flags = ["-encoding", "UTF-8", "-source", "8", "-target", "8"]
        run_command([tools["javac"], *flags, "-bootclasspath", android_jar, "-d", classes,
                     SOURCE / "src/PiProbeActivity.java"],
                    ["<JDK>/javac", *flags, "-bootclasspath", "<SDK>/android-36/android.jar", "-d",
                     "classes", "src/PiProbeActivity.java"], commands, environment)
        class_files = sorted(classes.rglob("*.class"))
        if not class_files:
            raise ValueError("javac produced no classes")
        run_command([tools["d8"], "--lib", android_jar, "--min-api", "30", "--output", dex, *class_files],
                    ["<SDK>/d8", "--lib", "<SDK>/android-36/android.jar", "--min-api", "30", "--output",
                     "dex", *[str(path.relative_to(staging)) for path in class_files]], commands, environment)
        dex_files = sorted(dex.glob("classes*.dex"))
        if not dex_files:
            raise ValueError("D8 produced no dex")
        resources = staging / "resources.apk"
        run_command([tools["aapt2"], "link", "--manifest", SOURCE / "AndroidManifest.xml", "-I", android_jar,
                     "--min-sdk-version", "30", "--target-sdk-version", "36", "-o", resources],
                    ["<SDK>/aapt2", "link", "--manifest", "AndroidManifest.xml", "-I", "<SDK>/android-36/android.jar",
                     "--min-sdk-version", "30", "--target-sdk-version", "36", "-o", "resources.apk"], commands, environment)
        key = key_directory / lab_retention.KEYSTORE
        if key.exists() or key.is_symlink():
            info = key.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
                raise ValueError("Dedicated lab key must be owned, regular mode 0600")
        else:
            run_command([tools["keytool"], "-genkeypair", "-keystore", key, "-storetype", "JKS",
                         "-storepass", "android", "-keypass", "android", "-alias", "pi-node-lab", "-keyalg", "RSA",
                         "-keysize", "2048", "-validity", "3650", "-dname", "CN=Android Pi Node Lab", "-noprompt"],
                        ["<JDK>/keytool", "-genkeypair", "-keystore", "<PRIVATE_OUTPUT>/lab-debug.keystore",
                         "-storetype", "JKS", "-storepass", "<LAB_ONLY_DEBUG_PASSWORD>", "-keypass",
                         "<LAB_ONLY_DEBUG_PASSWORD>", "-alias", "pi-node-lab", "-keyalg", "RSA", "-keysize", "2048",
                         "-validity", "3650", "-dname", "CN=Android Pi Node Lab", "-noprompt"], commands, environment)
            key.chmod(0o600)
        certificate = run / "lab-signing-certificate.der"
        run_command([tools["keytool"], "-exportcert", "-keystore", key, "-storepass", "android", "-alias",
                     "pi-node-lab", "-file", certificate], ["<JDK>/keytool", "-exportcert", "-keystore",
                     "<PRIVATE_OUTPUT>/lab-debug.keystore", "-storepass", "<LAB_ONLY_DEBUG_PASSWORD>",
                     "-alias", "pi-node-lab", "-file", "lab-signing-certificate.der"], commands, environment)
        source_names = ("build.py", "AndroidManifest.xml", "src/PiProbeActivity.java", "README.md",
                        "extension/synthetic-note-tool.js")
        node_version = next((pattern.split("_", 2)[1] for pattern, _ in debs_list if pattern.startswith("nodejs-lts_")), "unknown")
        provenance = {"schema": 1, "package": PACKAGE, "created_at_utc": stamp,
            "declared_artifact": {"node": f"Termux nodejs-lts {node_version} {arguments.abi} Bionic", "pi": "1.1.0",
                                  "source": "explicit-local-inputs", "declaration_is_not_release_attestation": True},
            "build": {"host": "linux-x86_64", "compile_sdk": 36, "target_sdk": 36, "min_sdk": 30,
                      "abi": arguments.abi, "build_tools": properties(sdk_properties), "ndk_used": False,
                      "source_inputs": {name: digest(SOURCE / name) for name in source_names},
                      "tool_inputs": {name: digest(path) for name, path in tool_inputs.items()},
                      "sdk_metadata": digest(sdk_properties), "android_jar": digest(android_jar),
                      "dex_outputs": {path.name: digest(path) for path in dex_files},
                      "completed_prepack_commands": list(commands)},
            "termux_debs": deb_inputs, "native_payloads": native, "native_map": mapping,
            "native_map_asset": digest(staging / "native-map.json"), "system_library_allowlist": sorted(SYSTEM_LIBS),
            "runtime": runtime,
            "licensing": {"artifact_origin": "Termux-built artifacts", "termux_build_scripts": "Apache-2.0",
                          "declared_upstream_licenses": {"Node": "MIT", "OpenSSL": "Apache-2.0", "ICU": "Unicode",
                          "zlib": "zlib", "c-ares": "MIT", "SQLite": "public domain",
                          "libc++": "Apache-2.0-with-LLVM-exception"},
                          "metadata_is_declared_not_legal_clearance": True,
                          "transitive_consumer_release_rights_cleared": False},
            "signing": {"purpose": "dedicated-lab-debug-key-not-production",
                        "certificate_sha256": digest(certificate)["sha256"]},
            "limitations": ["emulator-only evidence; not physical hardware", "RPC/tool pass is not product readiness",
                            "Termux-built artifacts; transitive consumer redistribution rights not cleared"]}
        manifest = run / "build-provenance.json"
        save_json(manifest, provenance)
        unsigned, aligned = staging / "unsigned.apk", staging / "aligned.apk"
        with zipfile.ZipFile(resources) as original, zipfile.ZipFile(unsigned, "x") as archive:
            for info in original.infolist():
                if not info.is_dir():
                    entry = zipfile.ZipInfo(info.filename, (1980, 1, 1, 0, 0, 0))
                    entry.compress_type = zipfile.ZIP_STORED
                    with original.open(info) as src, archive.open(entry, "w") as dst:
                        shutil.copyfileobj(src, dst, CHUNK)
            for path in dex_files:
                zip_stream(archive, path, path.name)
            for item in mapping:
                zip_stream(archive, staging / item["extracted_filename"], item["apk_entry"])
            for name in ("native-map.json", "pi-runtime.zip", "pi-runtime-manifest.json"):
                zip_stream(archive, staging / name, "assets/" + name)
            zip_stream(archive, manifest, "assets/build-provenance.json")
        commands.append({"argv": ["python-stdlib-zipfile", "stream-unmodified-native-and-runtime", "unsigned.apk"]})
        run_command([tools["zipalign"], "-P", "16", "-f", "4", unsigned, aligned],
                    ["<SDK>/zipalign", "-P", "16", "-f", "4", "unsigned.apk", "aligned.apk"], commands, environment)
        apk = run / "pi-node-lab.apk"
        signing = ["--v1-signing-enabled", "true", "--v2-signing-enabled", "true",
                   "--v3-signing-enabled", "true", "--v4-signing-enabled", "false"]
        run_command([tools["apksigner"], "sign", "--ks", key, "--ks-key-alias", "pi-node-lab",
                     "--ks-pass", "pass:android", "--key-pass", "pass:android", *signing, "--out", apk, aligned],
                    ["<SDK>/apksigner", "sign", "--ks", "<PRIVATE_OUTPUT>/lab-debug.keystore",
                     "--ks-key-alias", "pi-node-lab", "--ks-pass", "<LAB_ONLY_DEBUG_PASSWORD>",
                     "--key-pass", "<LAB_ONLY_DEBUG_PASSWORD>", *signing, "--out", "pi-node-lab.apk", "aligned.apk"],
                    commands, environment)
        apk_info = {**digest(apk), "native_entries": apk_offsets(apk, mapping)}
        result = run / "build-result.json"
        save_json(result, {"schema": 1, "build_provenance": provenance, "build_provenance_asset": digest(manifest),
                           "signed_apk": apk_info, "completed_commands": commands,
                           "reproducibility": "Exact input/tool digests; fresh keys, timestamps and build IDs differ"})
        for path in run.iterdir():
            if path.is_file():
                path.chmod(0o600)
        print(json.dumps({"apk": str(apk), "apk_sha256": apk_info["sha256"], "build_result": str(result),
                          "provenance": str(manifest), "package": PACKAGE}, sort_keys=True))
        build_run.complete()
    finally:
        build_run.close()
    try:
        lab_retention.prune(output, keep, keep_pinned=getattr(arguments, "keep_pinned", None), current=run)   # after close(): staging gone; this run's lock is still held
    finally:
        build_run.release()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", help="Installed SDK: ANDROID_SDK_ROOT, ANDROID_HOME, ~/Android/Sdk")
    parser.add_argument("--abi", choices=("x86_64", "arm64-v8a"), default="x86_64", help="Target ABI")
    parser.add_argument("--ndk", help="Accepted for reference-recipe parity; unused (no native compilation)")
    parser.add_argument("--termux-usr", default=str(CACHE / "node-extract/data/data/com.termux/files/usr"))
    parser.add_argument("--termux-debs", default=str(CACHE))
    parser.add_argument("--pi-install", default=str(CACHE / "pi-install"))
    lab_retention.add_arguments(parser, "pi")
    try:
        build(parser.parse_args())
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, zipfile.BadZipFile) as error:
        print("Pi lab build failed: " + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
