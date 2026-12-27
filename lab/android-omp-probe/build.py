#!/usr/bin/env python3
"""Package local OMP/Bun diagnostics; never download or patch upstream bytes."""
import argparse
import datetime
import hashlib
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
import tarfile

SOURCE = Path(__file__).resolve().parent
REPOSITORY = SOURCE.parents[1]
sys.path.insert(0, str(SOURCE.parent / "android-lab-common"))
import lab_retention  # noqa: E402  (run-directory retention, free-space check, --stream: shared with the other build.py scripts)
CACHE = Path.home() / ".phone-agent-harness-cache"
CHUNK = 1024 * 1024
PACKAGE = "com.vokativ.phoneagent.omplab"
SYSTEM_LIBS = {"libc.so", "libm.so", "libdl.so", "liblog.so"}
DEBS = [
    ("nodejs-lts_24.18.0-1_x86_64.deb", "2a41c61c609993a7d897fed130adf4d6debb0b30713ab85bb47c2fc8373458ba"),
    ("libc++_*_x86_64.deb", "c9bcd9a8067a19c9c0e4893a72d314a2e37d6b67ce8dd05c67b9bbacad044b4f"),
    ("openssl_3.6.5*_x86_64.deb", "540f144592d23d35672976e175ede1b5d8cf464f153f646df5d4e6dcd8491a15"),
    ("c-ares_1.34.8*_x86_64.deb", "c5d6194d69a04089040ca50dad96ed7df8773bd3c3d7c4be7d1dd5661ceae6b4"),
    ("libicu_78.3*_x86_64.deb", "19fa8c4d828719f465d523983b1e0d833e4130bb22790104638965d97e27fe60"),
    ("libsqlite_3.54.0*_x86_64.deb", "8c15e92cef3cb7dc387644c438aa35abab408e3211fcc9c0da6f35cfa0213202"),
    ("zlib_1.3.2*_x86_64.deb", "c61b089dd30981452f5953b2bad4c4e7857062b2abd971f87fb0aec441bc02f4"),
]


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


def snapshot(source, destination):
    with source.open("rb") as original, destination.open("xb") as copied:
        before = os.fstat(original.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("Input is not a regular file: " + str(source))
        sha = hashlib.sha256()
        count = 0
        for block in iter(lambda: original.read(CHUNK), b""):
            copied.write(block)
            sha.update(block)
            count += len(block)
        copied.flush()
        os.fsync(copied.fileno())
        after = os.fstat(original.fileno())
        if count != before.st_size or any(getattr(before, field) != getattr(after, field)
                for field in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")):
            raise ValueError("Input changed during snapshot: " + str(source))
    destination.chmod(0o400)
    return {"sha256": sha.hexdigest(), "size": count}


def elf_metadata(path, strict=True):
    """Read bounded ELF64 program/dynamic tables without loading or modifying bytes."""
    size = path.stat().st_size
    with path.open("rb") as stream:
        header = stream.read(64)
        if len(header) != 64 or header[:7] != b"\x7fELF\x02\x01\x01":
            raise ValueError("Expected little-endian ELF64: " + str(path))
        fields = struct.unpack("<16sHHIQQQIHHHHHH", header)
        if fields[2] != 62 or fields[1] not in ((3,) if strict else (2, 3)):
            raise ValueError("Expected x86_64 ET_DYN (foreign inventory also permits ET_EXEC): " + str(path))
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
        if strict and not compatible:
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
        return {"class": "ELF64", "machine": "x86_64", "type": "ET_DYN" if fields[1] == 3 else "ET_EXEC",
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


def zip_stream(archive, source, name, compression=zipfile.ZIP_STORED):
    info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
    info.compress_type = compression
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | 0o444) << 16
    with archive.open(info, "w", force_zip64=source.stat().st_size >= 2 ** 31) as destination, \
            source.open("rb") as original:
        shutil.copyfileobj(original, destination, CHUNK)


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
        if archive.getinfo("assets/omp-runtime.zip").compress_type != zipfile.ZIP_STORED:
            raise ValueError("Runtime ZIP APK entry must be stored")
    return offsets



BUN_SHA = "70e6b597492cd0e58259226be9d6ef6e882b7d87be775ad9ce687f2215413b7a"
BASELINE = "node_modules/@oh-my-pi/pi-natives-linux-x64/pi_natives.linux-x64-baseline.node"


def validate_deb(path, expected):
    info = digest(require_file(path, "pinned deb"))
    if info["sha256"] != expected:
        raise ValueError("Deb pin mismatch: " + path.name)
    return {"filename": path.name, **info, "expected_sha256": expected}

def deb_native_hashes(paths):
    """Bind the extracted ELF snapshots to bytes inside the pinned archives."""
    hashes = set()
    for path in paths:
        with path.open("rb") as source:
            if source.read(8) != b"!<arch>\n":
                raise ValueError("Invalid deb ar archive")
            while True:
                header = source.read(60)
                if not header:
                    break
                if len(header) != 60 or header[58:] != b"`\n":
                    raise ValueError("Invalid deb member header")
                size = int(header[48:58])
                offset = source.tell()
                name = header[:16].decode("ascii").strip().rstrip("/")
                if name.startswith("data.tar"):
                    with tarfile.open(fileobj=source, mode="r|*") as archive:
                        for member in archive:
                            if not member.isfile():
                                continue
                            with archive.extractfile(member) as stream:
                                prefix = stream.read(4)
                                if prefix != b"\x7fELF":
                                    continue
                                sha = hashlib.sha256(prefix)
                                for block in iter(lambda: stream.read(CHUNK), b""):
                                    sha.update(block)
                                hashes.add(sha.hexdigest())
                source.seek(offset + size + size % 2)
    return hashes


def native_closure(args, staging):
    node = Path(args.termux_usr).expanduser().resolve(strict=True)
    bun = Path(args.bun).expanduser().resolve(strict=True)
    extras = [validate_deb(Path(args.bun_deb).expanduser(), BUN_SHA)]
    archives = [Path(args.bun_deb).expanduser()]
    for pattern, expected in DEBS:
        matches = sorted(Path(args.termux_debs).expanduser().glob(pattern))
        if len(matches) != 1:
            raise ValueError("Pinned node closure archive missing")
        validate_deb(matches[0], expected)
        archives.append(matches[0])
    roots = [node / "lib"]
    pending = [("node", node / "bin/node"), ("bun", bun)]
    if args.strace_root:
        if not args.strace_inventory:
            raise ValueError("--strace-root requires --strace-inventory")
        inventory = Path(args.strace_inventory).expanduser().resolve(strict=True)
        entries = json.loads(inventory.read_text())
        if not any(e["Package"] == "strace" and e["Version"] == "7.2" for e in entries):
            raise ValueError("Expected pinned strace 7.2 inventory")
        extras.append({"inventory": digest(inventory), "packages": entries})
        for entry in entries:
            extras.append(validate_deb(inventory.parent / Path(entry["Filename"]).name, entry["SHA256"]))
            archives.append(inventory.parent / Path(entry["Filename"]).name)
        tracer = Path(args.strace_root).expanduser().resolve(strict=True)
        roots.insert(0, tracer / "lib")
        pending.append(("strace", tracer / "bin/strace"))
    if args.proot_root:
        if not args.proot_inventory:
            raise ValueError("--proot-root requires --proot-inventory")
        inventory = Path(args.proot_inventory).expanduser().resolve(strict=True)
        entries = json.loads(inventory.read_text())
        if not any(e["Package"] == "proot" and e["Version"] == "5.1.107.96" for e in entries):
            raise ValueError("Expected pinned PRoot 5.1.107.96 inventory")
        extras.append({"proot_inventory": digest(inventory), "packages": entries})
        for entry in entries:
            archive = inventory.parent / Path(entry["Filename"]).name
            extras.append(validate_deb(archive, entry["SHA256"]))
            archives.append(archive)
        prefix = Path(args.proot_root).expanduser().resolve(strict=True)
        roots.insert(0, prefix / "lib")
        pending.extend([("proot", prefix / "bin/proot"), ("proot-loader", prefix / "libexec/proot/loader")])
    archive_hashes = deb_native_hashes(archives)
    names, mapping, records = set(), [], []
    while pending:
        needed, source = pending.pop(0)
        if needed in names:
            continue
        names.add(needed)
        source = require_file(source, needed)
        filename = ("lib" + needed.replace("-", "_") + "_exec.so"
                    if needed in ("node", "bun", "strace", "proot", "proot-loader") else native_filename(needed))
        info = snapshot(source, staging / filename)
        if info["sha256"] not in archive_hashes:
            raise ValueError("Extracted native bytes not present in pinned deb archives: " + needed)
        elf = elf_metadata(staging / filename, strict=needed != "proot-loader")
        if needed in ("node", "bun", "strace", "proot") and elf["interpreter"] != "/system/bin/linker64":
            raise ValueError("Executable is not Bionic: " + needed)
        if needed == "bun" and set(elf["dt_needed"]) - SYSTEM_LIBS:
            raise ValueError("Bun must depend only on Bionic system libraries")
        item = {"needed_name": needed, "extracted_filename": filename,
                "apk_entry": "lib/x86_64/" + filename, **info}
        mapping.append(item)
        records.append({**item, "source": str(source), "elf": elf, "bytes_modified": False})
        for dependency in elf["dt_needed"]:
            if dependency not in SYSTEM_LIBS:
                found = next((root / dependency for root in roots if (root / dependency).exists()), None)
                if found is None:
                    raise ValueError("Unresolved native closure dependency " + dependency)
                pending.append((dependency, found))
    bun_item = next(item for item in mapping if item["needed_name"] == "bun")
    short = {**bun_item, "needed_name": "bun-short", "extracted_filename": "libbun.so",
             "apk_entry": "lib/x86_64/libbun.so"}
    snapshot(bun, staging / "libbun.so")
    mapping.append(short)
    records.append({**short, "source": str(bun), "elf": elf_metadata(bun),
                    "bytes_modified": False, "purpose": "one-change executable filename diagnostic"})
    return mapping, records, extras

def linux_userland(root, staging, mapping, records, inputs):
    root = Path(root).expanduser().resolve(strict=True)
    inventory_path = require_file(root / "glibc/inputs.json", "glibc inventory")
    inventory = json.loads(inventory_path.read_text())
    inputs.append({"linux_userland_inventory": digest(inventory_path), "provenance": inventory})
    supplied = {}
    entries = [{"name": "omp-linux-x64", "sha256": "3d8f967bb4cf2a154592115edaf4bb723d7a6a6448eec933ac5eb49344938125",
                "size": 276010976}] + inventory["files"]
    for entry in entries:
        name = entry["name"]
        if "/" in name or "\\" in name:
            raise ValueError("Unsafe userland basename")
        source = root / name if name == "omp-linux-x64" else root / "glibc" / name
        filename = "libomp_linux_exec.so" if name == "omp-linux-x64" else "libglibc_loader.so" if name == "ld-linux-x86-64.so.2" else "libglibc_" + hashlib.sha256(name.encode()).hexdigest()[:16] + ".so"
        info = snapshot(require_file(source, "Linux userland"), staging / filename)
        if info["sha256"] != entry["sha256"] or info["size"] != entry["size"]:
            raise ValueError("Linux userland pin mismatch: " + name)
        metadata = elf_metadata(staging / filename, strict=False)
        supplied[name] = metadata
        item = {"needed_name": "glibc:" + name, "extracted_filename": filename,
                "apk_entry": "lib/x86_64/" + filename, **info}
        mapping.append(item)
        records.append({**item, "source": name, "elf": metadata, "bytes_modified": False,
                        "compatibility": "experimental-Linux-glibc-not-Bionic",
                        "warnings": [] if metadata["load_alignment_16kb"] else ["Unmodified ELF LOAD alignment is not 16KB-compatible"]})
    for name, metadata in supplied.items():
        missing = set(metadata["dt_needed"]) - supplied.keys()
        if missing:
            raise ValueError("Incomplete glibc native closure for " + name + ": " + str(sorted(missing)))


def runtime_payload(install, staging, mapping, native):
    root = install / "node_modules"
    lock_path = require_file(install / "package-lock.json", "npm lock")
    lock = json.loads(lock_path.read_text())
    package_inventory = []
    for name in ("pi-coding-agent", "pi-natives", "pi-natives-linux-x64"):
        package = json.loads((root / "@oh-my-pi" / name / "package.json").read_text())
        if package["version"] != "18.10.2" or package["name"] != "@oh-my-pi/" + name:
            raise ValueError("OMP package pin differs: " + name)
    for relative, entry in sorted(lock["packages"].items()):
        if not relative:
            continue
        if not relative.startswith("node_modules/") or ".." in PurePosixPath(relative).parts:
            raise ValueError("Invalid npm lock path")
        manifest = install / relative / "package.json"
        actual = json.loads(manifest.read_text()) if manifest.is_file() else None
        if actual and actual.get("version") != entry.get("version"):
            raise ValueError("npm lock version mismatch: " + relative)
        package_inventory.append({"path": relative, "installed": actual is not None, **entry})
    members, foreign, links = [], [], []
    payload = staging / "payload"
    payload.mkdir()
    for directory, directories, files in os.walk(root, followlinks=False):
        directories.sort()
        files.sort()
        for name in directories + files:
            source = Path(directory) / name
            if source.is_symlink():
                raise ValueError("Stage npm closure with --no-bin-links")
        for name in files:
            source = Path(directory) / name
            if not source.is_file():
                raise ValueError("Nonregular npm source")
            relative = source.relative_to(install).as_posix()
            with source.open("rb") as stream:
                kind = binary_kind(stream.read(4))
            if kind:
                record = {"path": relative, "kind": kind, **digest(source)}
                if kind == "foreign-platform-ELF":
                    try:
                        record["elf"] = elf_metadata(source, strict=False)
                    except ValueError as error:
                        record["metadata_error"] = str(error)
                # Preserve every x86_64 ELF through the installer, not writable data.
                if kind == "foreign-platform-ELF" and record.get("elf", {}).get("machine") == "x86_64":
                    filename = "libomp_native_linux.so" if relative == BASELINE else "libomp_foreign_" + hashlib.sha256(relative.encode()).hexdigest()[:20] + ".so"
                    item = {"needed_name": "foreign:" + relative, "extracted_filename": filename,
                            "apk_entry": "lib/x86_64/" + filename, **snapshot(source, staging / filename)}
                    mapping.append(item)
                    native.append({**item, "source": relative, "elf": record["elf"], "bytes_modified": False,
                                   "compatibility": "foreign-Linux-not-Android"})
                    links.append({"path": relative, "extracted_filename": filename, "sha256": item["sha256"], "size": item["size"]})
                    record["disposition"] = "installer-extracted-symlink; foreign ABI unchanged"
                else:
                    record["disposition"] = "unsupported optional foreign architecture; recorded not executable"
                foreign.append(record)
            else:
                target = payload / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                members.append({"path": relative, **snapshot(source, target)})
    if not any(item["path"] == BASELINE for item in links):
        raise ValueError("Pinned real baseline addon missing")
    if not (payload / "node_modules/@oh-my-pi/pi-coding-agent/dist/cli.js").is_file():
        raise ValueError("Real OMP entry missing")
    native_package = json.loads((root / "@oh-my-pi/pi-natives/package.json").read_text())
    manifest = staging / "omp-runtime-manifest.json"
    save_json(manifest, {"schema": 1, "members": members, "native_links": links,
                        "optional_native_packages": native_package["optionalDependencies"]})
    runtime = staging / "omp-runtime.zip"
    with zipfile.ZipFile(runtime, "x") as archive:
        for item in members:
            zip_stream(archive, payload / item["path"], item["path"], zipfile.ZIP_DEFLATED)
    shutil.rmtree(payload)
    return {"zip": digest(runtime), "manifest": digest(manifest), "member_count": len(members),
            "package_lock": digest(lock_path), "install_package": digest(install / "package.json"),
            "package_inventory": package_inventory, "foreign_artifacts": foreign,
            "optional_native_packages": native_package["optionalDependencies"], "native_links": links,
            "missing_android_leaf": "No android-x64/android-arm64 optional dependency declared"}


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
    for pattern, expected in DEBS:
        matches = sorted(deb_directory.glob(pattern))
        if len(matches) != 1:
            raise ValueError("Expected exactly one pinned .deb matching " + pattern)
        info = digest(require_file(matches[0], "pinned Termux .deb"))
        if info["sha256"] != expected:
            raise ValueError("Pinned Termux .deb SHA-256 mismatch: " + matches[0].name)
        deb_inputs.append({"filename": matches[0].name, **info, "expected_sha256": expected})
    keep, min_free = lab_retention.limits(arguments)
    lab_retention.keep_pinned_limit(arguments)   # a bad --keep-pinned / PBA_LAB_KEEP_PINNED fails the build here, not silently in prune
    output, key_directory = lab_retention.resolve_output(arguments, "omp", private_output)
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
        mapping, native, extra_inputs = native_closure(arguments, staging)
        if arguments.linux_userland:
            linux_userland(arguments.linux_userland, staging, mapping, native, extra_inputs)
        runtime = runtime_payload(Path(arguments.omp_install).expanduser().resolve(strict=True), staging, mapping, native)
        save_json(staging / "native-map.json", mapping)
        classes, dex = staging / "classes", staging / "dex"
        classes.mkdir()
        dex.mkdir()
        flags = ["-encoding", "UTF-8", "-source", "8", "-target", "8"]
        run_command([tools["javac"], *flags, "-bootclasspath", android_jar, "-d", classes,
                     SOURCE / "src/OmpProbeActivity.java", SOURCE / "src/WorkflowToolEvidence.java"],
                    ["<JDK>/javac", *flags, "-bootclasspath", "<SDK>/android-36/android.jar", "-d",
                     "classes", "src/OmpProbeActivity.java", "src/WorkflowToolEvidence.java"], commands, environment)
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
                         "-storepass", "android", "-keypass", "android", "-alias", "omp-probe-lab", "-keyalg", "RSA",
                         "-keysize", "2048", "-validity", "3650", "-dname", "CN=Android OMP Probe Lab", "-noprompt"],
                        ["<JDK>/keytool", "-genkeypair", "-keystore", "<PRIVATE_OUTPUT>/lab-debug.keystore",
                         "-storetype", "JKS", "-storepass", "<LAB_ONLY_DEBUG_PASSWORD>", "-keypass",
                         "<LAB_ONLY_DEBUG_PASSWORD>", "-alias", "omp-probe-lab", "-keyalg", "RSA", "-keysize", "2048",
                         "-validity", "3650", "-dname", "CN=Android OMP Probe Lab", "-noprompt"], commands, environment)
            key.chmod(0o600)
        certificate = run / "lab-signing-certificate.der"
        run_command([tools["keytool"], "-exportcert", "-keystore", key, "-storepass", "android", "-alias",
                     "omp-probe-lab", "-file", certificate], ["<JDK>/keytool", "-exportcert", "-keystore",
                     "<PRIVATE_OUTPUT>/lab-debug.keystore", "-storepass", "<LAB_ONLY_DEBUG_PASSWORD>",
                     "-alias", "omp-probe-lab", "-file", "lab-signing-certificate.der"], commands, environment)
        source_names = ("build.py", "AndroidManifest.xml", "src/OmpProbeActivity.java", "src/WorkflowToolEvidence.java", "native/glibc-control.c", "README.md")
        provenance = {"schema": 1, "package": PACKAGE, "created_at_utc": stamp,
            "declared_artifact": {"node": "Termux nodejs-lts 24.18.0-1 x86_64 Bionic", "omp": "18.10.2", "bun": "Termux 1.4.3 Android",
                                  "source": "explicit-local-inputs", "declaration_is_not_release_attestation": True},
            "build": {"host": "linux-x86_64", "compile_sdk": 36, "target_sdk": 36, "min_sdk": 30,
                      "abi": "x86_64", "build_tools": properties(sdk_properties), "ndk_used": False,
                      "source_inputs": {name: digest(SOURCE / name) for name in source_names},
                      "tool_inputs": {name: digest(path) for name, path in tool_inputs.items()},
                      "sdk_metadata": digest(sdk_properties), "android_jar": digest(android_jar),
                      "dex_outputs": {path.name: digest(path) for path in dex_files},
                      "completed_prepack_commands": list(commands)},
            "termux_debs": deb_inputs, "extra_pinned_inputs": extra_inputs, "native_payloads": native, "native_map": mapping,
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
            for name in ("native-map.json", "omp-runtime.zip", "omp-runtime-manifest.json"):
                zip_stream(archive, staging / name, "assets/" + name)
            zip_stream(archive, manifest, "assets/build-provenance.json")
        commands.append({"argv": ["python-stdlib-zipfile", "stream-unmodified-native-and-runtime", "unsigned.apk"]})
        run_command([tools["zipalign"], "-P", "16", "-f", "4", unsigned, aligned],
                    ["<SDK>/zipalign", "-P", "16", "-f", "4", "unsigned.apk", "aligned.apk"], commands, environment)
        apk = run / "omp-probe-lab.apk"
        signing = ["--v1-signing-enabled", "true", "--v2-signing-enabled", "true",
                   "--v3-signing-enabled", "true", "--v4-signing-enabled", "false"]
        run_command([tools["apksigner"], "sign", "--ks", key, "--ks-key-alias", "omp-probe-lab",
                     "--ks-pass", "pass:android", "--key-pass", "pass:android", *signing, "--out", apk, aligned],
                    ["<SDK>/apksigner", "sign", "--ks", "<PRIVATE_OUTPUT>/lab-debug.keystore",
                     "--ks-key-alias", "omp-probe-lab", "--ks-pass", "<LAB_ONLY_DEBUG_PASSWORD>",
                     "--key-pass", "<LAB_ONLY_DEBUG_PASSWORD>", *signing, "--out", "omp-probe-lab.apk", "aligned.apk"],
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
    parser.add_argument("--sdk")
    parser.add_argument("--termux-usr", default=str(CACHE / "node-extract/data/data/com.termux/files/usr"))
    parser.add_argument("--termux-debs", default=str(CACHE))
    parser.add_argument("--bun", default=str(CACHE / "termux-agents/bun/data/data/com.termux/files/usr/bin/bun"))
    parser.add_argument("--bun-deb", default=str(CACHE / "termux-agents/bun_1.4.3_x86_64.deb"))
    parser.add_argument("--omp-install", default=str(CACHE / "omp-install"))
    parser.add_argument("--strace-root")
    parser.add_argument("--strace-inventory")
    parser.add_argument("--proot-root", help="Optional real Android PRoot and loader; no fake-root option is used")
    parser.add_argument("--proot-inventory", help="Pinned PRoot .deb closure inventory")
    parser.add_argument("--linux-userland", help="Optional pinned standalone omp-linux-x64 plus glibc/inputs.json and closure")
    lab_retention.add_arguments(parser, "omp")
    try:
        build(parser.parse_args())
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, zipfile.BadZipFile) as error:
        print("OMP lab build failed: " + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
