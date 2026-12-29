"""The Mistral Vibe runtime for the auth lab APK: the build side of stage_harnesses.py `stage_vibe`.

Vibe is a Python program with glibc native code (a Rust TUI, a Rust "harness" extension and a dozen wheels), and Android has
no glibc. The app therefore ships, unmodified and pinned by hash:

  * Termux's glibc 2.x (its loader `ld-linux-aarch64.so.1` and libraries), built for Android's syscall filter;
  * python-build-standalone's CPython (glibc build), the official wheels from PyPI, and Vibe's own wheel.

No ELF is patched. Every ELF goes into lib/arm64-v8a/ (the only place Android lets an app execute or map code from), under a
`libvibe_*.so` name; the app starts the loader by that name with `--library-path` (the musl precedent in HarnessLaunch) and
lays out the files Python needs by name (symlinks back to those libraries) from `libvibe_runtime.so`, which is a ZIP archive
holding every file that is not an ELF plus `links.json` (library file name -> path inside the runtime). The archive is named
like a library on purpose: in a Play build it then travels with the harness module and is checked with the module's files
(HarnessModules.java), where an APK asset of a module would not be readable by the base.

Nothing here runs anything it reads: archives are opened with tarfile and zipfile and their members copied.
"""
import hashlib
import io
import json
import re
import stat
import tarfile
import types
import zipfile
from pathlib import Path

ABI = "arm64-v8a"
AARCH64 = 183
PREFIX = "libvibe_"                       # every file this runtime puts into lib/<abi>/ starts with it (play_modules.py)
LOADER = "libvibe_glibc_ld.so"
PYTHON = "libvibe_python_exec.so"
VIBE_RS = "libvibe_rs_exec.so"
RUNTIME = "libvibe_runtime.so"            # the ZIP archive of everything that is not an ELF
COMPAT = "libvibe_compat.so"              # built by build.py (native/glibc-compat/glibc_compat.c)
GLIBC_ROOT = "data/data/com.termux/files/usr/glibc/lib/"
GLIBC_FILES = {                           # the loader and the libraries the wheels, CPython and vibe-rs name (DT_NEEDED), by soname
    "glibc": ("ld-linux-aarch64.so.1", "libc.so.6", "libm.so.6", "libdl.so.2", "libpthread.so.0", "librt.so.1", "libutil.so.1",
              "libresolv.so.2", "libnss_files.so.2", "libnss_dns.so.2"),
    "gcc-libs-glibc": ("libgcc_s.so.1", "libstdc++.so.6"),
}
# What of python-build-standalone's tree the runtime does not need (documentation, headers, Tk, tests, pip and its seed wheels).
PYTHON_SKIP = re.compile(r"^python/(include/|share/|lib/(tcl|tk|itcl|pkgconfig|libpython|libtcl|libtk)|"
                         r"lib/python[\d.]+/(test/|idlelib/|tkinter/|turtledemo/|ensurepip/|site-packages/|config-|"
                         r"lib-dynload/_tkinter|turtle\.py|__pycache__/turtle)|bin/)")
WHEEL_KINDS = {"purelib": "", "platlib": "", "scripts": None, "headers": None}   # `.data/<kind>/`: where it goes, None = left out
RESERVED = "links.json"                   # written by build_payload at the top of the runtime archive; archive members land under py/ or site/
SOFT_LIMIT = 1 << 31


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def is_elf(data):
    return data[:4] == b"\x7fELF"


def elf_facts(path, h):
    """DT_NEEDED, soname and interpreter of one ELF file, read without loading it (the Pi probe's reader). The reader refuses a
    file whose segments are not 16 KiB compatible; glibc's loader maps by the file's own p_align, so that is reported
    (`aligned_16k` False, no needed list) instead of stopping the build."""
    try:
        meta = h.elf_metadata(path, AARCH64)
    except ValueError as error:
        if "16 KiB" not in str(error):
            raise
        return {"needed": None, "soname": None, "interpreter": None, "aligned_16k": False}
    return {"needed": meta["dt_needed"], "soname": meta["dt_soname"], "interpreter": meta["interpreter"], "aligned_16k": True}


def safe_member_name(name, archive_path):
    """The member name without one leading ./, refused when it is absolute, holds an empty/./.. part or is not already normalized
    (a normalized duplicate such as a//b or a/./b would otherwise name another member's place)."""
    name = name.removeprefix("./")
    if name in ("", "."):
        return ""
    if name.startswith("/") or any(part in ("", ".", "..") for part in name.rstrip("/").split("/")):
        raise ValueError(f"{archive_path}: unsafe member name {name!r}")
    return name


def read_members(path, wanted):
    """{name: bytes} for the tar members of a Termux package or python-build-standalone archive that `wanted(name, member)` takes;
    a symlink member is returned as its target's bytes (resolved inside the archive)."""
    out = {}
    with tarfile.open(path, mode="r:*") as archive:
        members = {}
        for m in archive:
            name = safe_member_name(m.name, path)
            if not name:
                continue
            if name in members:
                raise ValueError(f"{path}: duplicate member {name}")
            members[name] = m

        def content(member, depth=0):
            if member.issym():
                if depth > 8:
                    raise ValueError("symlink loop in " + str(path))
                base = Path(safe_member_name(member.name, path)).parent
                target = Path(base, member.linkname)
                parts = []
                for part in target.parts:
                    if part == "..":
                        if not parts:
                            raise ValueError("link leaves the archive: " + member.name)
                        parts.pop()
                    elif part != ".":
                        parts.append(part)
                return content(members["/".join(parts)], depth + 1)
            if not member.isfile():
                return None
            return archive.extractfile(member).read()

        for name, member in members.items():
            if wanted(name, member):
                out[name] = content(member)
    return out


def wheel_members(path):
    """[(path inside the install tree or None when the member is not installed, bytes)] of one wheel. `*.data/purelib|platlib/`
    go to the root, `scripts` and `headers` are left out, anything else stops the build."""
    result = []
    with zipfile.ZipFile(path) as wheel:
        for info in sorted(wheel.infolist(), key=lambda i: i.filename):
            name = info.filename
            if info.is_dir():
                continue
            if name.startswith("/") or any(part in ("", ".", "..") for part in name.rstrip("/").split("/")):
                raise ValueError(f"{path.name}: unsafe member {name}")
            parts = name.split("/")
            if parts[0].endswith(".data"):
                if len(parts) < 3 or parts[1] not in WHEEL_KINDS:
                    raise ValueError(f"{path.name}: unknown wheel data kind in {name}")
                if WHEEL_KINDS[parts[1]] is None:
                    continue
                name = "/".join(parts[2:])
            result.append((name, wheel.read(info)))
    return result


def link_name(sha):
    return f"{PREFIX}x_{sha[:12]}.so"


class _InMemoryElf:
    """The two things the Pi probe's ELF reader asks of a path (stat().st_size and open("rb")), for bytes held in memory."""

    def __init__(self, name, data):
        self.name, self.data = name, data

    def stat(self):
        return types.SimpleNamespace(st_size=len(self.data))

    def open(self, mode="rb"):
        return io.BytesIO(self.data)

    def __str__(self):
        return self.name


def build_payload(manifest_path, cache, staging, h, copy=True):
    """Reads the staged archives named by vibe.json and writes into `staging`:
      * every ELF as `libvibe_*.so` (the names above, `libvibe_x_<sha256[:12]>.so` for the wheels' extension modules);
      * `libvibe_runtime.so`, the ZIP of all other files and links.json.
    Returns {"mapping": [apk-entry records], "provenance": {...}}. Every archive is checked against its recorded sha256 first.

    With copy=False (the check-only builds) nothing is written to `staging`: the ELF files are checked and hashed from memory and
    the runtime ZIP is built in memory (a seekable buffer, so its bytes and digest are those of the copied build's)."""
    manifest = json.loads(Path(manifest_path).read_text())
    base = Path(manifest_path).parent

    def archive(record):
        path = base / record["path"]
        data_hash = h.digest(path)
        if data_hash["sha256"] != record["sha256"] or data_hash["size"] != record["size"]:
            raise ValueError("Pinned Vibe input changed: " + record["path"])
        return path

    elfs = {}      # apk name -> bytes
    links = {}     # path inside the runtime -> apk name (keyed by destination: one packaged ELF can be needed at several paths)
    files = {}     # path inside the runtime -> bytes (not ELF)
    paths = {}     # apk name -> every path inside the runtime it is linked at
    origin = {}    # apk name -> where it came from, for the provenance

    def add_elf(apk_name, data, runtime_path, source):
        if apk_name in elfs and elfs[apk_name] != data:
            raise ValueError("two different files for " + apk_name)
        if links.get(runtime_path, apk_name) != apk_name:
            raise ValueError("two different files for " + runtime_path)
        elfs[apk_name] = data
        links[runtime_path] = apk_name
        origin.setdefault(apk_name, source)
        paths.setdefault(apk_name, []).append(runtime_path)

    # 1. glibc: the loader and its libraries, by the soname other ELF files name.
    for package, wanted_names in GLIBC_FILES.items():
        record = manifest["glibc"]["packages"][package]
        members = read_members(archive(record), lambda n, m: n.startswith(GLIBC_ROOT) and n[len(GLIBC_ROOT):] in wanted_names)
        for soname in wanted_names:
            data = members.get(GLIBC_ROOT + soname)
            if not data or not is_elf(data):
                raise ValueError(f"{package}: {soname} missing or not an ELF")
            apk = LOADER if soname == "ld-linux-aarch64.so.1" else PREFIX + "glibc_" + re.sub(r"[^A-Za-z0-9]", "_", soname) + ".so"
            add_elf(apk, data, "glibc/lib/" + soname, f"{package} {record['version']}")

    # 2. CPython: the executable (its extension modules are built in, except a few under lib-dynload) and the standard library.
    python_record = manifest["python"]
    python_members = read_members(archive(python_record), lambda n, m: m.isfile() or m.issym())
    for name, data in sorted(python_members.items()):
        if data is None or PYTHON_SKIP.match(name):
            continue
        if not name.startswith("python/"):
            raise ValueError(f"python-build-standalone: member outside python/: {name}")
        relative = "py/" + name.removeprefix("python/")
        if is_elf(data):
            add_elf(link_name(sha256_bytes(data)), data, relative, "python-build-standalone " + python_record["version"])
        else:
            files[relative] = data
    exe = python_members.get("python/bin/python" + manifest["python_minor"])
    if not exe or not is_elf(exe):
        raise ValueError("python-build-standalone: bin/python%s missing" % manifest["python_minor"])
    add_elf(PYTHON, exe, "py/bin/python" + manifest["python_minor"], "python-build-standalone " + python_record["version"])

    # 3. The wheels (Vibe's own included): everything goes under site/.
    for wheel in manifest["wheels"]:
        for name, data in wheel_members(archive(wheel)):
            relative = "site/" + name
            if is_elf(data):
                apk = VIBE_RS if name == "vibe/_bin/vibe-rs" else link_name(sha256_bytes(data))
                add_elf(apk, data, relative, f"{wheel['name']} {wheel['version']}")
            else:
                if relative in files and files[relative] != data:
                    raise ValueError(f"two wheels write different bytes to {relative}")
                files[relative] = data
    if VIBE_RS not in elfs:
        raise ValueError("vibe/_bin/vibe-rs is not in the wheel of mistral-vibe")
    if RESERVED in files or RESERVED in links:  # links.json is written first by put(RESERVED, ...): a file of that name would be a second entry, and the app reads the first
        raise ValueError("a file of the runtime has the reserved name " + RESERVED)

    # 4. Every ELF is aarch64; every library it needs is one of ours (glibc/lib/, CPython's own py/lib/ which lib-dynload modules reach via RPATH $ORIGIN/../.., or glibc's own loader name).
    provided = {"ld-linux-aarch64.so.1"} | {
        Path(p).name for p in links if p.startswith("glibc/lib/") or Path(p).parent == Path("py/lib")
    }
    records, not_aligned, problems = [], [], []
    for apk in sorted(elfs):
        data = elfs[apk]
        path = staging / apk
        if copy:
            path.write_bytes(data)
            path.chmod(0o600)
        facts = elf_facts(_InMemoryElf(str(path), data), h)
        if not facts["aligned_16k"]:
            not_aligned.append(apk)
        else:
            missing = [n for n in facts["needed"] if n not in provided]
            if missing:
                problems.append(f"{apk} ({origin[apk]}) needs {missing}")
        digest = {"sha256": sha256_bytes(data), "size": len(data)}
        records.append({**digest, "needed_name": apk, "extracted_filename": apk, "apk_entry": f"lib/{ABI}/{apk}",
                        "runtime_path": paths[apk][0], "runtime_paths": sorted(paths[apk]), "origin": origin[apk]})
    if problems:
        raise ValueError("Vibe ELF files need libraries the runtime does not hold: " + "; ".join(problems))

    # 5. The runtime archive: links.json first, then every other file, sorted, with fixed times and modes.
    links_json = (json.dumps({"version": 1, "links": links}, sort_keys=True, indent=1) + "\n").encode()
    runtime_path = staging / RUNTIME
    sink = None if copy else io.BytesIO()
    with zipfile.ZipFile(runtime_path if copy else sink, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as runtime:
        def put(name, data):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            runtime.writestr(info, data, compresslevel=6)
        put(RESERVED, links_json)
        for name in sorted(files):
            put(name, files[name])
    if copy:
        runtime_path.chmod(0o600)
    runtime_digest = h.digest(runtime_path) if copy else {"sha256": sha256_bytes(sink.getbuffer()), "size": len(sink.getbuffer())}
    records.append({**runtime_digest, "needed_name": RUNTIME, "extracted_filename": RUNTIME, "apk_entry": f"lib/{ABI}/{RUNTIME}",
                    "runtime_path": None, "runtime_paths": [], "origin": "vibe_runtime.py: every non-ELF file of the pinned archives plus links.json"})

    raw_elf = sum(r["size"] for r in records if r["needed_name"] != RUNTIME)
    provenance = {
        "version": manifest["version"], "python": {k: manifest["python"][k] for k in ("version", "release", "sha256", "source")},
        "glibc": {name: {"version": record["version"], "sha256": record["sha256"]} for name, record in manifest["glibc"]["packages"].items()},
        "glibc_index_sha256": manifest["glibc"]["index_sha256"], "lock": {"sha256": manifest["lock"]["sha256"], "source": manifest["lock"]["source"]},
        "wheels": [{k: w[k] for k in ("name", "version", "file", "sha256")} for w in manifest["wheels"]],
        "elf_files": len(elfs), "runtime_files": len(files), "runtime_zip": runtime_digest,
        "bytes": {"elf_raw": raw_elf, "runtime_zip": runtime_digest["size"], "runtime_files_raw": sum(len(d) for d in files.values()),
                  "in_apk": raw_elf + runtime_digest["size"]},
        "not_16k_aligned": sorted(not_aligned),
    }
    return {"mapping": records, "provenance": provenance, "inputs": [(base / m["path"], m["sha256"]) for m in
            [manifest["lock"], manifest["python"], *manifest["glibc"]["packages"].values(), *manifest["wheels"]]]}
