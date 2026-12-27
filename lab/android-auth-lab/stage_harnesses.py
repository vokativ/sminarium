#!/usr/bin/env python3
"""Stage the harnesses for the auth lab from their official sources, each checked against the vendor's checksum.

Codex: Termux package (SHA-256 from the Termux index). Claude Code: Anthropic's release manifest (linux-arm64-musl).
Antigravity: Google's installer manifest for android_arm64 (SHA-512). Pi: npm. OMP (paused, D65; only with --only omp): GitHub release + SHA256SUMS.txt.
ACP adapters (acp): one npm tree of claude-agent-acp, codex-acp and pi-acp, installed without scripts and without
optional dependencies, its lockfile integrity compared with the registry.
OMP's native add-on is stored compressed inside the binary; it is extracted separately (see --omp-natives) by running
OMP once on an arm64 Linux machine, and pinned here by its hash.

Mistral Vibe (sixth harness, separate file vibe.json, see stage_vibe) is a Python program with glibc native code, so it is staged
as pinned archives, not as a binary: Mistral's own uv.lock of the release tag (read with tomllib, never run), every wheel it
names for CPython 3.14 on linux/aarch64 (sha256 from the lock and from PyPI's JSON API), python-build-standalone's CPython
(sha256 from the release's SHA256SUMS and GitHub's digest) and Termux's glibc packages (sha256 from the termux-pacman index).
`--only vibe` stages just that one and leaves harnesses.json (and so every other worktree's build) alone.

Writes harnesses.json next to the staged files, with paths relative to its directory (so it does not depend on
HOME); build.py reads it. Never runs anything it downloads. --only stages just the named harnesses and merges them into the
existing harnesses.json (entries it does not stage stay as they are). Holds the cache's `.staging.lock` (lab_retention.cache_lock)
from its first write until harnesses.json and vibe.json are published, so `lab/clean.py --apply --harness-cache` deletes
nothing meanwhile.
"""
import argparse
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "android-lab-common"))
import lab_retention as lr  # noqa: E402

CACHE = Path.home() / ".phone-agent-harness-cache" / "harnesses"
TERMUX = "https://packages.termux.dev/apt/termux-main/"
CLAUDE = "https://storage.googleapis.com/claude-code-dist-86c565f3-f756-42ad-8dfa-d59b1c096819/claude-code-releases"
AGY = "https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/android_arm64.json"
NPM = "https://registry.npmjs.org/"
STAGEABLE = ("codex", "claude", "agy", "pi", "omp", "acp", "vibe")
# Owner decision D65 (16 November 2026): Oh My Pi is paused, not deleted. A harness named here is not staged unless --only names it, so a
# default stage + build holds no OMP; stage_omp stays as it is. Re-enable it by emptying the set (and build.py follows through stage.PAUSED_HARNESSES).
PAUSED_HARNESSES = {"omp"}
# The ACP adapters (docs/ACP.md section 13): harness name -> npm package. The app supplies the harness binaries themselves.
ACP_ADAPTERS = {"claude": "@agentclientprotocol/claude-agent-acp", "codex": "@agentclientprotocol/codex-acp", "pi": "pi-acp"}
# Their direct dependencies that carry the real work; every copy in the lock is compared with the registry as well.
ACP_DEPENDENCIES = ("@anthropic-ai/claude-agent-sdk", "@openai/codex", "@agentclientprotocol/sdk")
# The per-platform native payloads (300-400 MB each) that --omit=optional must leave out: <scope>/<prefix><platform>-...
ACP_PLATFORM_PAYLOADS = (("@anthropic-ai", "claude-agent-sdk-"), ("@openai", "codex-"))
ACP_PLATFORMS = ("linux", "darwin", "win32", "android", "freebsd")
ACP_NEEDS_NODE = ">=22"


def fetch(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "phone-agent-auth-lab"}), timeout=300) as r:
        return r.read()


def save(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)
    return {"path": path.relative_to(CACHE).as_posix(), "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}


def deb_file(data, wanted):
    position = 8
    while position < len(data):
        header = data[position:position + 60]
        size, name = int(header[48:58]), header[:16].decode().strip().rstrip("/")
        position += 60
        if name.startswith("data.tar"):
            with tarfile.open(fileobj=io.BytesIO(data[position:position + size]), mode="r:*") as archive:
                for member in archive:
                    if member.name.lstrip("./") == wanted:
                        return archive.extractfile(member).read()
        position += size + size % 2
    raise ValueError("not in package: " + wanted)


def stage_codex():
    index = gzip.decompress(fetch(TERMUX + "dists/stable/main/binary-aarch64/Packages.gz")).decode()
    item = next(dict(l.split(": ", 1) for l in b.splitlines() if ": " in l and not l.startswith(" "))
                for b in index.split("\n\n") if b.startswith("Package: codex\n"))
    deb = fetch(TERMUX + item["Filename"])
    if hashlib.sha256(deb).hexdigest() != item["SHA256"]:
        raise ValueError("codex .deb hash mismatch")
    version = item["Version"]
    out = CACHE / f"codex-{version}"
    files = {name: save(out / name, deb_file(deb, f"data/data/com.termux/files/usr/bin/{name}"), 0o755)
             for name in ("codex", "codex-code-mode-host")}
    return {"version": version, "source": TERMUX + item["Filename"], "deb_sha256": item["SHA256"], "files": files}


def stage_claude():
    version = fetch(CLAUDE + "/latest").decode().strip()
    manifest = json.loads(fetch(f"{CLAUDE}/{version}/manifest.json"))
    platform = manifest["platforms"]["linux-arm64-musl"]
    data = fetch(f"{CLAUDE}/{version}/linux-arm64-musl/{platform['binary']}")
    if hashlib.sha256(data).hexdigest() != platform["checksum"]:
        raise ValueError("claude checksum mismatch")
    return {"version": version, "source": f"{CLAUDE}/{version}/linux-arm64-musl", "files": {"claude": save(CACHE / f"claude-{version}" / "claude", data, 0o755)}}


def stage_agy():
    manifest = json.loads(fetch(AGY))
    archive = fetch(manifest["url"])
    if hashlib.sha512(archive).hexdigest() != manifest["sha512"]:
        raise ValueError("antigravity sha512 mismatch")
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        member = next(m for m in tar if m.isfile() and Path(m.name).name in ("agy", "antigravity"))
        data = tar.extractfile(member).read()
    return {"version": manifest["version"], "source": manifest["url"], "sha512": manifest["sha512"],
            "files": {"agy": save(CACHE / f"antigravity-{manifest['version']}" / "agy", data, 0o755)}}


def stage_omp(natives):
    release = json.loads(fetch("https://api.github.com/repos/can1357/oh-my-pi/releases/latest"))
    version = release["tag_name"].lstrip("v")
    base = f"https://github.com/can1357/oh-my-pi/releases/download/{release['tag_name']}/"
    sums = dict(reversed(line.split()) for line in fetch(base + "SHA256SUMS.txt").decode().splitlines() if line.strip())
    data = fetch(base + "omp-linux-musl-arm64")
    if hashlib.sha256(data).hexdigest() != sums["omp-linux-musl-arm64"]:
        raise ValueError("omp checksum mismatch")
    out = CACHE / f"omp-{version}"
    files = {"omp": save(out / "omp-linux-musl-arm64", data, 0o755)}
    if natives:
        files["natives"] = save(out / "pi_natives.linux-arm64.node", Path(natives).read_bytes())
    return {"version": version, "source": base, "files": files}


def stage_pi():
    version = json.loads(fetch("https://registry.npmjs.org/@earendil-works/pi-coding-agent/latest"))["version"]
    out = CACHE / f"pi-{version}"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    (out / "package.json").write_text(json.dumps({"name": "pi-install", "private": True,
                                                   "dependencies": {"@earendil-works/pi-coding-agent": version}}))
    subprocess.run(["npm", "install", "--ignore-scripts", "--no-bin-links", "--no-audit", "--no-fund"], cwd=out, check=True, capture_output=True)
    lock = (out / "package-lock.json").read_bytes()
    return {"version": version, "source": "npm @earendil-works/pi-coding-agent", "install": out.relative_to(CACHE).as_posix(),
            "lock_sha256": hashlib.sha256(lock).hexdigest()}


def npm_url(name, version="latest"):
    return NPM + urllib.parse.quote(name, safe="@/") + "/" + urllib.parse.quote(version, safe="")


def fetch_json(url):
    return json.loads(fetch(url))


def tree_files(root):
    """Every file under root as sorted (relative path, sha256) pairs. A symlink or a special file is refused: the tree is
    packaged and must hold exactly what npm unpacked (installed with --no-bin-links)."""
    entries = []
    for directory, directories, files in os.walk(root, followlinks=False):
        directories.sort()
        for name in directories + files:
            if (Path(directory) / name).is_symlink():
                raise ValueError("symlink inside the tree: " + str(Path(directory) / name))
        for name in files:
            path = Path(directory) / name
            if not stat.S_ISREG(path.lstat().st_mode):
                raise ValueError("not a regular file: " + str(path))
            sha = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1 << 20), b""):
                    sha.update(block)
            entries.append((path.relative_to(root).as_posix(), sha.hexdigest()))
    return sorted(entries)


def tree_digest(entries):
    """One digest of (path, sha256) pairs, independent of their order. The line format is the one build.py's InputLock uses
    for a tree, so this equals the lock's tree digest when every file of the tree is read."""
    return hashlib.sha256("".join(sorted(f"{path}\t{sha}\n" for path, sha in entries)).encode()).hexdigest()


def check_lock_integrity(lock):
    """Every package of the lock must carry a sha512 integrity (npm checks it when it downloads)."""
    for path, entry in lock["packages"].items():
        if path and not re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", entry.get("integrity") or ""):
            raise ValueError("package lock entry without a sha512 integrity: " + path)


def registry_check(directory, lock, versions):
    """Compare each adapter and its main dependencies, every installed copy, with the registry's dist.integrity.

    Optional platform packages stay in the lock (npm records them although it did not install them) and are not compared.

    Returns {name: {version, integrity, attestations, signatures}}; a nested copy of a package is keyed name@version.
    attestations and signatures say only that the registry lists them (npm provenance bundle, registry signatures):
    nothing here verifies either, that needs sigstore tooling."""
    copies = {}
    for path, entry in lock["packages"].items():
        if path and (directory / path / "package.json").is_file():
            copies.setdefault(entry.get("name") or path.rsplit("node_modules/", 1)[-1], []).append((path, entry))
    result = {}
    for name in (*ACP_ADAPTERS.values(), *ACP_DEPENDENCIES):
        if name not in copies:
            raise ValueError(name + " is not installed")
        for path, entry in sorted(copies[name]):
            if name in versions and path == "node_modules/" + name and entry.get("version") != versions[name]:
                raise ValueError(f"{name}: lock has {entry.get('version')}, staging pinned {versions[name]}")
            key = name if path == "node_modules/" + name else f"{name}@{entry['version']}"
            dist = fetch_json(npm_url(name, entry["version"])).get("dist") or {}
            if dist.get("integrity") != entry["integrity"]:
                raise ValueError(f"{name}@{entry['version']}: lock integrity {entry['integrity']} differs from the registry's {dist.get('integrity')}")
            result[key] = {"version": entry["version"], "integrity": entry["integrity"],
                           "attestations": bool(dist.get("attestations")), "signatures": bool(dist.get("signatures"))}
    return result


def check_no_platform_payloads(directory, lock):
    """--omit=optional must have left out the platform packages of the Claude SDK and Codex: the app supplies those binaries."""
    def is_payload(name):
        return any(name.startswith(prefix) and name[len(prefix):].split("-")[0] in ACP_PLATFORMS for _, prefix in ACP_PLATFORM_PAYLOADS)
    found = []
    modules = directory / "node_modules"
    for scope, _ in ACP_PLATFORM_PAYLOADS:
        if (modules / scope).is_dir():
            found += [f"node_modules/{scope}/{name}" for name in os.listdir(modules / scope) if is_payload(name)]
    # a nested copy (node_modules/x/node_modules/@openai/codex-linux-x64) is a lock path too
    for path in lock["packages"]:
        scope_and_name = "/".join(path.split("/")[-2:])
        if any(scope_and_name.startswith(scope + "/") and is_payload(scope_and_name.split("/", 1)[1])
               for scope, _ in ACP_PLATFORM_PAYLOADS) and (directory / path).exists():
            found.append(path)
    if found:
        raise ValueError("platform payloads were installed (npm ignored --omit=optional?): " + ", ".join(sorted(set(found))))


def acp_record(directory, versions):
    """Check an installed adapter tree and describe it for harnesses.json (without its install path)."""
    lock_bytes = (directory / "package-lock.json").read_bytes()
    lock = json.loads(lock_bytes)
    check_lock_integrity(lock)
    check_no_platform_payloads(directory, lock)
    for name in ACP_ADAPTERS.values():
        if not (directory / "node_modules" / name / "dist" / "index.js").is_file():
            raise ValueError(name + " has no dist/index.js")
    packages = registry_check(directory, lock, versions)
    return {"version_set": versions, "lock_sha256": hashlib.sha256(lock_bytes).hexdigest(),
            "tree_sha256": tree_digest(tree_files(directory / "node_modules")), "packages": packages,
            "adapters": dict(ACP_ADAPTERS), "needs_node": ACP_NEEDS_NODE}


def stage_acp():
    """One npm tree for all three adapters, pinned to the registry's latest at staging time. The directory name carries a
    hash of the versions; a finished directory is only checked, never rewritten, and a new one is built beside it and
    renamed into place, so an interrupted staging leaves no half-tree under the final name."""
    versions = {name: fetch_json(npm_url(name))["version"] for name in ACP_ADAPTERS.values()}
    tag = hashlib.sha256(json.dumps(versions, sort_keys=True).encode()).hexdigest()[:12]
    final = CACHE / f"acp-runtime-{tag}"
    trusted = final.with_name(final.name + ".tree-sha256")   # the tree hash recorded when this directory was first built from npm
    if final.exists():
        record = acp_record(final, versions)
        recorded = trusted.read_text().strip() if trusted.is_file() else None
        if recorded != record["tree_sha256"]:
            raise ValueError(f"{final.name}: the cached tree is {record['tree_sha256']}, the first staging recorded {recorded}; "
                             "delete the directory and its .tree-sha256 file to stage it again from npm")
        return {"source": "npm", **record, "install": final.relative_to(CACHE).as_posix()}
    work = Path(tempfile.mkdtemp(prefix=f".acp-runtime-{tag}-", dir=CACHE))
    try:
        (work / "package.json").write_text(json.dumps({"name": "acp-runtime", "private": True, "dependencies": versions}))
        # Like stage_pi, plus --omit=optional: the optional native payloads are 300-400 MB each and the app supplies the binaries.
        done = subprocess.run(["npm", "install", "--ignore-scripts", "--omit=optional", "--no-bin-links", "--no-audit", "--no-fund"],
                              cwd=work, capture_output=True, text=True)
        if done.returncode:
            raise ValueError("npm install failed: " + done.stderr[-2000:])
        record = acp_record(work, versions)
        os.chmod(work, 0o755)   # mkdtemp makes it 0700; the other staged directories are 0755
        write_atomically(trusted, record["tree_sha256"] + "\n")
        os.rename(work, final)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    return {"source": "npm", **record, "install": final.relative_to(CACHE).as_posix()}


def write_atomically(path, text):
    """Temp file in the same directory, fsync, rename: a reader sees the old file or the new one, never half of it."""
    handle, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, 0o644)
        os.replace(name, path)
    except BaseException:
        os.unlink(name)
        raise


# --- Mistral Vibe ----------------------------------------------------------------------------------------------------------
VIBE_REPO = "https://raw.githubusercontent.com/mistralai/mistral-vibe"
PYTHON_MINOR = "3.14"          # Vibe's installer prefers cpython 3.14 (GIL build); python-build-standalone ships it
GLIBC_REPO = "https://sync.termux-pacman.dev/gpkg/aarch64/"
PBS_API = "https://api.github.com/repos/astral-sh/python-build-standalone/releases/"   # + latest, or tags/<release>
GLIBC_PACKAGES = ("glibc", "gcc-libs-glibc")   # the loader and libc; libgcc_s and libstdc++ (CPython and one wheel need them)
# What a CPython 3.14 on Termux glibc 2.x/aarch64 may load: wheel tags are (python, abi, platform) triples.
MANYLINUX_AARCH64 = re.compile(r"manylinux_(\d+)_(\d+)_aarch64|manylinux2014_aarch64|manylinux2010_aarch64|manylinux1_aarch64")
GLIBC_FLOOR = (2, 44)          # the staged glibc; a wheel built against a newer one is refused


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def save_download(path, data, expected, what):
    """Writes a download only after its sha256 matched `expected`; returns the manifest record."""
    if sha256(data) != expected:
        raise ValueError(f"{what}: sha256 mismatch")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return {"path": path.relative_to(CACHE).as_posix(), "sha256": expected, "size": len(data)}


def canonical(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def marker_true(marker, env):
    """The few PEP 508 markers uv.lock of mistral-vibe uses (and, or, parentheses, ==, !=, <, >=) for one fixed environment.
    Anything it does not know raises, so a lock with a new marker form stops the staging instead of being guessed."""
    tokens = re.findall(r"\(|\)|==|!=|<=|>=|<|>|'[^']*'|\"[^\"]*\"|\w+", marker)
    position = 0

    def version(text):
        return tuple(int(part) for part in text.split("."))

    def atom():
        nonlocal position
        if tokens[position] == "(":
            position += 1
            value = expression()
            if tokens[position] != ")":
                raise ValueError("unbalanced marker: " + marker)
            position += 1
            return value
        name, op, literal = tokens[position:position + 3]
        position += 3
        if name not in env or literal[0] not in "'\"":
            raise ValueError(f"marker not understood: {marker}")
        value, wanted = env[name], literal[1:-1]
        if name.endswith("version"):
            value, wanted = version(value), version(wanted)
        return {"==": value == wanted, "!=": value != wanted, "<": value < wanted, ">=": value >= wanted,
                "<=": value <= wanted, ">": value > wanted}[op]

    def conjunction():
        nonlocal position
        value = atom()
        while position < len(tokens) and tokens[position] == "and":
            position += 1
            value = atom() and value
        return value

    def expression():
        nonlocal position
        value = conjunction()
        while position < len(tokens) and tokens[position] == "or":
            position += 1
            value = conjunction() or value
        return value

    result = expression()
    if position != len(tokens):
        raise ValueError("marker not fully read: " + marker)
    return result


def wheel_rank(filename, python_minor=PYTHON_MINOR):
    """None when this wheel cannot run on CPython <python_minor> on linux/aarch64 with the staged glibc; otherwise a sort key
    (lower is better): the CPython-specific build, then the stable-ABI build, then a pure-Python wheel."""
    match = re.fullmatch(r"(?P<name>[^-]+)-(?P<version>[^-]+)(-(?P<build>\d[^-]*))?-(?P<py>[^-]+)-(?P<abi>[^-]+)-(?P<plat>[^-]+)\.whl", filename)
    if not match:
        raise ValueError("not a wheel file name: " + filename)
    minor = int(python_minor.split(".")[1])
    own = f"cp3{minor}"
    best = None
    for platform in match["plat"].split("."):
        if platform == "any":
            pure = True
        elif (m := MANYLINUX_AARCH64.fullmatch(platform)):
            pure = False
            if m.group(1) is not None and (int(m.group(1)), int(m.group(2))) > GLIBC_FLOOR:
                continue
        else:
            continue
        for python in match["py"].split("."):
            for abi in match["abi"].split("."):
                cp = re.fullmatch(r"cp3(\d+)", python)
                if python == own and abi == own:
                    rank = 0
                elif cp and abi == "abi3" and int(cp.group(1)) <= minor:
                    rank = 1
                elif pure and abi == "none" and python in ("py3", "py2", "py30", own):
                    rank = 2
                else:
                    continue
                best = rank if best is None else min(best, rank)
    return None if best is None else (best,)


def vibe_wheels(lock, root, environment):
    """The wheels of `root` and everything it needs in `environment`, as [(name, version, filename, url, sha256)], read from the
    parsed uv.lock. The root package itself (an editable project in the lock) is returned separately by the caller."""
    packages = {canonical(p["name"]): p for p in lock["package"]}
    wanted, seen, order = [(canonical(root), frozenset())], set(), []
    while wanted:
        name, extras = wanted.pop()
        if (name, extras) in seen:
            continue
        seen.add((name, extras))
        package = packages[name]
        dependencies = list(package.get("dependencies", []))
        for extra in extras:
            dependencies += package.get("optional-dependencies", {}).get(extra, [])
        if name != canonical(root) and name not in order:
            order.append(name)
        for dependency in dependencies:
            if "marker" in dependency and not marker_true(dependency["marker"], environment):
                continue
            wanted.append((canonical(dependency["name"]), frozenset(dependency.get("extra", []))))
    chosen = []
    for name in sorted(order):
        package = packages[name]
        candidates = []
        for wheel in package.get("wheels", []):
            filename = wheel["url"].rsplit("/", 1)[1]
            rank = wheel_rank(filename)
            if rank is not None:
                candidates.append((rank, filename, wheel))
        if not candidates:
            raise ValueError(f"{name} {package['version']}: no wheel for CPython {PYTHON_MINOR} on linux/aarch64 in the lock")
        _, filename, wheel = min(candidates, key=lambda c: (c[0], c[1]))
        chosen.append({"name": package["name"], "version": package["version"], "file": filename, "url": wheel["url"],
                       "sha256": wheel["hash"].removeprefix("sha256:")})
    return chosen


def pypi_digest(name, version, filename):
    """sha256 PyPI's JSON API gives for one file of a release (a second source for the hash the lock holds)."""
    release = json.loads(fetch(f"https://pypi.org/pypi/{name}/{version}/json"))
    for item in release["urls"]:
        if item["filename"] == filename:
            return item["digests"]["sha256"]
    raise ValueError(f"{name} {version}: PyPI does not list {filename}")


def stage_vibe(python_release=None):
    """Downloads and checks every input of the Mistral Vibe runtime into CACHE/vibe-<version>/ and writes CACHE/vibe.json.
    `python_release` is a python-build-standalone release (a date such as 20261110); without it, the latest.
    Nothing downloaded is run or unpacked here (build.py reads the archives; python-build-standalone, wheels and Termux packages
    are archives only)."""
    info = json.loads(fetch("https://pypi.org/pypi/mistral-vibe/json"))
    version = info["info"]["version"]
    out = CACHE / f"vibe-{version}"
    main_wheel = next(f for f in info["urls"] if f["packagetype"] == "bdist_wheel" and "manylinux_2_28_aarch64" in f["filename"])
    lock_url = f"{VIBE_REPO}/v{version}/uv.lock"
    lock_bytes = fetch(lock_url)
    lock = tomllib.loads(lock_bytes.decode())
    project = next(p for p in lock["package"] if p["name"] == "mistral-vibe")
    if project["version"] != version or project.get("source", {}).get("editable") != ".":
        raise ValueError(f"uv.lock of v{version} does not describe mistral-vibe {version}")
    environment = {"sys_platform": "linux", "platform_machine": "aarch64", "platform_python_implementation": "CPython",
                   "implementation_name": "cpython", "python_full_version": PYTHON_MINOR + ".0", "os_name": "posix"}
    # Dependencies of the project itself with their markers; the lock's root entry lists them like any other package.
    wheels = [{"name": "mistral-vibe", "version": version, "file": main_wheel["filename"], "url": main_wheel["url"],
               "sha256": main_wheel["digests"]["sha256"]}] + vibe_wheels(lock, "mistral-vibe", environment)
    records = []
    for wheel in wheels:
        data = fetch(wheel["url"])
        agreed = pypi_digest(wheel["name"], wheel["version"], wheel["file"])
        if agreed != wheel["sha256"]:
            raise ValueError(f"{wheel['file']}: the lock (or PyPI file list) and PyPI's JSON API disagree on the hash")
        records.append({**wheel, **save_download(out / "wheels" / wheel["file"], data, wheel["sha256"], wheel["file"])})
    lock_record = {"source": lock_url, **save_download(out / "uv.lock", lock_bytes, sha256(lock_bytes), "uv.lock")}

    release = json.loads(fetch(PBS_API + (f"tags/{python_release}" if python_release else "latest")))
    tag = release["tag_name"]
    assets = {a["name"]: a for a in release["assets"]}
    python_name = next(n for n in sorted(assets) if re.fullmatch(
        rf"cpython-{re.escape(PYTHON_MINOR)}\.\d+\+{tag}-aarch64-unknown-linux-gnu-install_only_stripped\.tar\.gz", n))
    sums = dict(reversed(line.split()) for line in fetch(assets["SHA256SUMS"]["browser_download_url"]).decode().splitlines() if line.strip())
    github_digest = assets[python_name]["digest"].removeprefix("sha256:")
    if sums[python_name] != github_digest:
        raise ValueError("python-build-standalone: SHA256SUMS and GitHub's digest disagree")
    python = {"release": tag, "version": re.match(r"cpython-([\d.]+)\+", python_name).group(1), "source": assets[python_name]["browser_download_url"],
              **save_download(out / python_name, fetch(assets[python_name]["browser_download_url"]), github_digest, python_name)}

    index_bytes = fetch(GLIBC_REPO + "gpkg.json")
    index = json.loads(index_bytes)
    glibc = {"source": GLIBC_REPO, "index_sha256": sha256(index_bytes), "packages": {}}
    for package in GLIBC_PACKAGES:
        entry = index[package]
        data = fetch(GLIBC_REPO + entry["FILENAME"])
        if len(data) != int(entry["CSIZE"]):
            raise ValueError(f"{package}: size differs from the index")
        glibc["packages"][package] = {"version": entry["VERSION"], "pgpsig_in_index": bool(entry.get("PGPSIG")),
                                      **save_download(out / entry["FILENAME"], data, entry["SHA256SUM"], entry["FILENAME"])}
    return {"version": version, "python_minor": PYTHON_MINOR, "source": "https://pypi.org/project/mistral-vibe/", "lock": lock_record,
            "python": python, "glibc": glibc, "wheels": records}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--omp-natives", help="OMP is paused (D65): used only with --only omp. pi_natives.linux-arm64.node extracted by running "
                        "this OMP version once")
    parser.add_argument("--only", help="comma-separated harnesses to stage (%s); the others in harnesses.json are kept. "
                        "vibe goes to vibe.json, never into harnesses.json. Default: all but the paused (%s); a paused one is staged "
                        "only when named here, e.g. --only omp --omp-natives <file>" % (",".join(STAGEABLE), ",".join(sorted(PAUSED_HARNESSES))))
    parser.add_argument("--python-release", help="Mistral Vibe's Python: this python-build-standalone release instead of the latest, e.g. 20261110")
    args = parser.parse_args()
    if args.python_release and not re.fullmatch(r"\d{8}", args.python_release):
        parser.error("--python-release: a release is a date such as 20261110")
    only = args.only.split(",") if args.only else [name for name in STAGEABLE if name not in PAUSED_HARNESSES]
    if any(name not in STAGEABLE for name in only):
        parser.error("--only: unknown harness in " + args.only)
    if args.omp_natives and "omp" not in only:
        parser.error("--omp-natives: OMP is paused and not staged by default (D65); name it with --only omp")
    CACHE.mkdir(parents=True, exist_ok=True)
    stagers = {"codex": stage_codex, "claude": stage_claude, "agy": stage_agy, "pi": stage_pi,
               "omp": lambda: stage_omp(args.omp_natives), "acp": stage_acp, "vibe": lambda: stage_vibe(args.python_release)}
    # The cache's staging lock is held from the first write of any version directory until harnesses.json and vibe.json are
    # published: lab/clean.py --apply --harness-cache never judges the cache meanwhile, so it cannot delete a version that
    # is written and not yet named by a manifest. Waits for a running cleaner (it holds the lock only while it judges).
    with lr.cache_lock(CACHE.parent):
        # Stage everything first, write once at the end: a failed stage leaves harnesses.json and vibe.json as they were.
        staged = {name: stagers[name]() for name in STAGEABLE if name in only}
        # Mistral Vibe has its own file, so staging it never changes harnesses.json (and so no other worktree's build).
        staged_vibe = staged.pop("vibe", None)
        if staged:
            target = CACHE / "harnesses.json"
            kept = json.loads(target.read_text()) if target.exists() else {}
            write_atomically(target, json.dumps({**kept, **staged}, indent=2) + "\n")
        if staged_vibe:
            write_atomically(CACHE / "vibe.json", json.dumps(staged_vibe, indent=2) + "\n")
    print(json.dumps({**{k: v.get("version") or v["version_set"] for k, v in staged.items()},
                      **({"vibe": staged_vibe["version"], "wheels": len(staged_vibe["wheels"])} if staged_vibe else {})}))


if __name__ == "__main__":
    main()
