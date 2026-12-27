#!/usr/bin/env python3
"""Stage the tools lab inputs: Termux aarch64 packages and pure-Python wheels.

Package sources, in order of precedence:
  local   .deb files we cross-compile ourselves (recipes/build.sh), checked against recipes/local-packages.json;
  termux  Termux main (packages.termux.dev);
  tur     the Termux User Repository (tur.kcubeterm.com), for packages Termux main lacks (pandas, SciPy).
`stage.py --local-only` replaces just our own builds in an existing stage (restage_local).
Downloads only public artifacts, verifies each against its index (Packages SHA-256 and size, PyPI SHA-256), and
extracts them into the cache. Never runs anything it downloads. Writes inputs.json, which build.py requires and checks.
"""
import gzip
import hashlib
import io
import json
import os
import posixpath
import re
import shutil
import sys
import tarfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

CACHE = Path.home() / ".phone-agent-harness-cache" / "termux-aarch64-toolslab"
REPO = "https://packages.termux.dev/apt/termux-main/"
# Second apt repository, used only for package names Termux main does not have.
REPOS = {"termux": (REPO, "dists/stable/main/binary-aarch64/Packages.gz"),
         "tur": ("https://tur.kcubeterm.com/", "dists/tur-packages/tur/binary-aarch64/Packages.gz")}
# Our own builds (recipes/build.sh): the manifest is in the repository, the .deb files in the build output directory.
LOCAL_MANIFEST = Path(__file__).resolve().parent / "recipes" / "local-packages.json"
LOCAL_DEBS = Path.home() / ".phone-based-agent-android-lab-tools" / "local-debs"
PREFIX = "data/data/com.termux/files/usr/"

# Groups are what the lab tests; the build packages only the files the selected tools actually use.
GROUPS = {
    "base": "bash ripgrep git curl fd tree file jq yq sqlite gawk sed grep findutils diffutils patch tar gzip "
            "xz-utils zstd unzip zip wget coreutils bc".split(),
    # python-pandas: TUR. python-scipy: Termux main (it shadows TUR's build of the same version). python-cffi, python-matplotlib:
    # our recipes. python-cryptography (Termux main) needs cffi.
    "python": "python python-pip python-numpy python-pillow python-lxml python-pandas python-scipy python-cffi "
              "python-cryptography python-matplotlib python-contourpy python-kiwisolver".split(),
    "documents": "pandoc poppler qpdf typst".split(),
    "media": "ffmpeg imagemagick".split(),
}
# Packages that only make sense inside the Termux app (or pull in an interactive login/agent stack).
SKIP = {"termux-tools", "termux-auth", "termux-exec", "termux-am", "termux-keyring", "dash", "less", "openssh",
        "openssh-sftp-server", "ncurses-utils", "gnupg", "pinentry"}

# Pure-Python wheels (py3-none-any): document tools and the libraries agents reach for most.
# Paper Office forks keep the docx/pptx/openpyxl import names and replace python-docx, python-pptx and openpyxl.
WHEELS = ["paper-docx", "paper-pptx", "paper-xlsx", "et-xmlfile",
          "XlsxWriter", "typing-extensions", "pypdf", "requests", "urllib3", "idna", "certifi", "charset-normalizer",
          "beautifulsoup4", "soupsieve", "python-dateutil", "six", "tabulate", "markdown", "tzdata",
          # fpdf2: the PDF library agents reach for first (pure Python; uses Pillow and fontTools).
          "fpdf2", "defusedxml", "fonttools",
          # Runtime dependencies of cffi (pycparser) and matplotlib (cycler, pyparsing, packaging).
          "pycparser", "cycler", "pyparsing", "packaging"]


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "phone-agent-tools-lab"})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_bytes(data)


def parse_index(data):
    packages = {}
    for block in gzip.decompress(data).decode().split("\n\n"):
        item = {}
        for line in block.splitlines():
            if ": " in line and not line.startswith(" "):
                key, value = line.split(": ", 1)
                item[key] = value
        if "Package" in item:
            packages[item["Package"]] = item
    return packages


def closure(packages, roots):
    selected, pending = {}, list(roots)
    while pending:
        name = pending.pop()
        if name in selected or name in SKIP:
            continue
        selected[name] = packages[name]
        for field in ("Depends", "Pre-Depends"):
            for dependency in packages[name].get(field, "").split(","):
                dependency = re.split(r"[\s(]", dependency.split("|")[0].strip())[0]
                if dependency:
                    pending.append(dependency)
    return selected


def deb_members(data):
    """Yield (path, TarInfo, bytes-or-None) from a .deb's data archive."""
    if data[:8] != b"!<arch>\n":
        raise ValueError("Not a .deb")
    position = 8
    while position < len(data):
        header = data[position:position + 60]
        size, name = int(header[48:58]), header[:16].decode().strip().rstrip("/")
        position += 60
        if name.startswith("data.tar"):
            with tarfile.open(fileobj=io.BytesIO(data[position:position + size]), mode="r:*") as archive:
                for member in archive:
                    yield member, (archive.extractfile(member).read() if member.isfile() else None)
        position += size + size % 2


def extract(data, usr):
    """Extract the Termux prefix only; refuse anything that escapes it: a path or a link out of it, and a write through a link that an
    earlier entry made (review of PR #228). A link may name the prefix by its place on the phone, /data/data/com.termux/files/usr/.
    The root is a real folder made here, and only a directory entry may name it."""
    if usr.is_symlink():
        raise ValueError(f"The staging folder is a link: {usr}")
    usr.mkdir(parents=True, exist_ok=True)
    for member, content in deb_members(data):
        name = member.name.lstrip("./")
        if not name.startswith(PREFIX):
            continue
        relative = Path(name[len(PREFIX):])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Unsafe path in package: " + name)
        if not relative.parts:
            if not member.isdir():
                raise ValueError("The prefix itself is not a directory in package: " + name)
            continue
        target = usr / relative
        if any((usr / parent).is_symlink() for parent in relative.parents if parent.parts):
            raise ValueError("Path through a link in package: " + name)
        if member.issym():
            link = member.linkname
            inside = (posixpath.normpath(link) + "/").startswith("/" + PREFIX) if link.startswith("/") else (
                posixpath.normpath(posixpath.join(relative.parent.as_posix(), link)).split("/")[0] != "..")
            if not inside:
                raise ValueError(f"Link out of the prefix in package: {name} -> {link}")
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True)
        elif member.issym():
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink() or target.exists():
                target.unlink()
            os.symlink(member.linkname, target)
        elif member.isfile():
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink():
                target.unlink()
            target.write_bytes(content)
            target.chmod(0o700 if member.mode & 0o111 else 0o600)


def stage_wheels(directory):
    pins = []
    for name in WHEELS:
        info = json.loads(fetch(f"https://pypi.org/pypi/{name}/json"))
        wheel = next((f for f in info["urls"] if f["packagetype"] == "bdist_wheel" and re.search(r"-py(2\.)?py3-none-any\.whl$|-py3-none-any\.whl$", f["filename"])),
                     None)
        if wheel is None:
            raise ValueError("No pure-Python wheel for " + name)
        data = fetch(wheel["url"])
        if hashlib.sha256(data).hexdigest() != wheel["digests"]["sha256"]:
            raise ValueError("Wheel hash mismatch: " + wheel["filename"])
        save(directory / wheel["filename"], data)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for member in archive.namelist():
                if member.startswith("/") or ".." in Path(member).parts:
                    raise ValueError("Unsafe path in wheel: " + member)
            archive.extractall(directory / "site-packages")
        pins.append({"name": name, "version": info["info"]["version"], "filename": wheel["filename"],
                     "sha256": wheel["digests"]["sha256"], "license": info["info"].get("license_expression") or info["info"].get("license")})
    return pins


def local_packages():
    """Our own .deb files, as index entries; each must match the manifest written by recipes/record-build.py."""
    if not LOCAL_MANIFEST.exists():
        return {}
    packages = {}
    for name, item in json.loads(LOCAL_MANIFEST.read_text())["packages"].items():
        path = LOCAL_DEBS / item["filename"]
        if not path.exists():
            raise ValueError(f"Local package {name} missing: {path} (run recipes/build.sh {name})")
        packages[name] = {"Package": name, "Version": item["version"], "Depends": item["depends"],
                          "Filename": item["filename"], "SHA256": item["sha256"], "Size": str(item["size"]),
                          "repo": "local"}
    return packages


def download(item):
    if item["repo"] == "local":
        return (LOCAL_DEBS / item["Filename"]).read_bytes()
    return fetch(REPOS[item["repo"]][0] + urllib.parse.quote(item["Filename"]))


def restage_local():
    """`--local-only`: replace in the existing stage only the packages our own builds provide (recipes/local-packages.json), and
    change nothing else: not the Termux and TUR indexes, not the other .debs, not the wheels. A full stage takes whatever Termux
    publishes that day (52 packages had moved between 16 October and 22 November 2026, Python included), which a rebuild of three
    small libraries must not drag in. Each local package must already be a pin in inputs.json (a new package needs a full stage).
    The new .debs are all verified against the manifest, and the staged ones against their pins, before anything is written; then
    the files of every package are replaced (a file only the old version had is deleted), then the .debs are saved, and inputs.json
    is replaced last, in one rename. A run that stops part way leaves the old pins in inputs.json (the builders refuse the stage),
    and running it again finishes the job: a staged .deb that already holds the new build is taken as written by that earlier run.
    build.py --update-lock then rewrites the tools lab's lock for the files that changed."""
    os.umask(0o077)
    inputs = json.loads((CACHE / "inputs.json").read_text())
    usr = CACHE / "usr"
    pins = {pin["package"]: pin for pin in inputs["termux_debs"]}
    plan, changed = [], []
    for name, item in sorted(local_packages().items()):
        if name not in pins:
            raise ValueError(f"{name} is not in the staged toolset: run a full stage")
        if "(" in item["Depends"]:   # a version constraint cannot be checked against the old stage here
            raise ValueError(f"{name} has versioned dependencies ({item['Depends']}): run a full stage")
        needs = {re.split(r"[\s(]", d.split("|")[0].strip())[0] for d in item["Depends"].split(",")} - {""} - SKIP
        if needs - set(pins):
            raise ValueError(f"{name} needs {sorted(needs - set(pins))}, which the stage does not have: run a full stage")
        pin = pins[name]
        data = download(item)
        if hashlib.sha256(data).hexdigest() != item["SHA256"] or len(data) != int(item["Size"]):
            raise ValueError("Package hash/size mismatch: " + name)
        if pin["sha256"] == item["SHA256"]:
            continue
        staged = CACHE / "debs" / pin["filename"]
        current = hashlib.sha256(staged.read_bytes()).hexdigest() if staged.is_file() else None
        if current == pin["sha256"]:
            old = staged.read_bytes()
        elif current == item["SHA256"]:
            old = None   # an earlier run stopped after it had replaced this package's files and saved its .deb
        else:
            raise ValueError("Staged .deb changed: " + pin["filename"])
        if old is not None:
            kinds = {m.name.lstrip("./"): m.isdir() for m, _ in deb_members(old)}
            flipped = sorted(n for m, _ in deb_members(data) if (n := m.name.lstrip("./")) in kinds and kinds[n] != m.isdir())
            if flipped:
                raise ValueError(f"{name}: a path is a file in one version and a directory in the other, {flipped[:3]}: run a full stage")
        plan.append((name, item, pin, data, old))
    for name, item, pin, data, old in plan:
        if old is not None:
            keep = {m.name.lstrip("./") for m, _ in deb_members(data)}
            for member, _ in deb_members(old):
                relative = member.name.lstrip("./")
                if relative.startswith(PREFIX) and not member.isdir() and relative not in keep:
                    (usr / relative[len(PREFIX):]).unlink(missing_ok=True)
        extract(data, usr)
    for name, item, pin, data, old in plan:
        # Atomic: our rebuild keeps Termux's file name, so a .deb cut off mid-write would match neither hash and block the rerun.
        target = CACHE / "debs" / Path(item["Filename"]).name
        save(target.with_name(target.name + ".part"), data)
        target.with_name(target.name + ".part").replace(target)
        pins[name] = {"package": name, "version": item["Version"], "filename": Path(item["Filename"]).name,
                      "sha256": item["SHA256"], "size": int(item["Size"]), "repo": "local"}
        changed.append({"package": name, "from": pin["version"], "to": item["Version"], "was": pin["repo"]})
    inputs["termux_debs"] = [pins[pin["package"]] for pin in inputs["termux_debs"]]
    inputs["local_manifest_sha256"] = hashlib.sha256(LOCAL_MANIFEST.read_bytes()).hexdigest()
    temporary = CACHE / "inputs.json.part"
    temporary.write_text(json.dumps(inputs, indent=2, sort_keys=True) + "\n")
    temporary.replace(CACHE / "inputs.json")
    print(json.dumps({"replaced": changed, "inputs": str(CACHE / "inputs.json")}))


def main():
    if sys.argv[1:] == ["--local-only"]:
        return restage_local()
    if sys.argv[1:]:
        raise SystemExit("usage: stage.py [--local-only]")
    os.umask(0o077)
    CACHE.mkdir(parents=True, exist_ok=True, mode=0o700)
    for stale in ("usr", "wheels"):  # re-extract from scratch; verified .debs are reused
        shutil.rmtree(CACHE / stale, ignore_errors=True)
    packages, indexes = {}, {}
    for repo in ("tur", "termux"):   # later wins: Termux main over TUR, then our own builds over both
        base, path = REPOS[repo]
        index = fetch(base + path)
        save(CACHE / ("Packages.gz" if repo == "termux" else f"Packages-{repo}.gz"), index)
        indexes[repo] = hashlib.sha256(index).hexdigest()
        packages.update({name: {**item, "repo": repo} for name, item in parse_index(index).items()})
    packages.update(local_packages())
    selected, groups = {}, {}
    for group, roots in GROUPS.items():
        members = closure(packages, roots)
        groups[group] = sorted(members)
        selected.update(members)
    usr = CACHE / "usr"
    pins = []
    for name, item in sorted(selected.items()):
        cached = CACHE / "debs" / Path(item["Filename"]).name
        data = cached.read_bytes() if cached.exists() and item["repo"] != "local" else None
        # A cached file of the same name can be another build of it (our rebuild of a Termux package keeps Termux's file name).
        if data is None or hashlib.sha256(data).hexdigest() != item["SHA256"]:
            data = download(item)
        if hashlib.sha256(data).hexdigest() != item["SHA256"] or len(data) != int(item["Size"]):
            raise ValueError("Package hash/size mismatch: " + name)
        save(CACHE / "debs" / Path(item["Filename"]).name, data)
        extract(data, usr)
        pins.append({"package": name, "version": item["Version"], "filename": Path(item["Filename"]).name,
                     "sha256": item["SHA256"], "size": int(item["Size"]), "repo": item["repo"]})
    wheels = stage_wheels(CACHE / "wheels")
    inputs = {"schema": 1, "termux_index_sha256": indexes["termux"], "tur_index_sha256": indexes["tur"],
              "local_manifest_sha256": hashlib.sha256(LOCAL_MANIFEST.read_bytes()).hexdigest() if LOCAL_MANIFEST.exists() else None,
              "groups": groups, "termux_debs": pins, "wheels": wheels}
    (CACHE / "inputs.json").write_text(json.dumps(inputs, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"debs": len(pins), "deb_bytes": sum(p["size"] for p in pins), "wheels": len(wheels),
                      "inputs": str(CACHE / "inputs.json")}))


if __name__ == "__main__":
    main()
