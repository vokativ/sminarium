#!/usr/bin/env python3
"""Stage the inputs of the auth lab that no other script stages, into an empty cache (~/.phone-agent-harness-cache):

  node    Termux's Node for Android (nodejs-lts and the libraries it needs), checked against the Termux index's SHA-256;
  alpine  the musl loader, libstdc++ and libgcc that Claude Code's official musl build runs with, from Alpine's v3.22 branch,
          checked against its index (the control part's SHA-1, and the SHA-256 of the files that the control part names);
  zxing   ZXing core, the QR library, pinned in build.py.

Termux and Alpine keep only the newest build of a package on their servers, so the files a release pins disappear some time later.
Without a flag this script stages exactly the pinned files and stops if one is gone. `--current` takes today's files instead and
writes their names and hashes into the pins of lab/android-pi-node-probe/build.py (Node) and build.py (Alpine): a change in your
checkout, so read the diff. A part that is already in the cache is checked against the pins and never changed. Downloads only public files and never runs one."""
import argparse
import base64
import fnmatch
import hashlib
import importlib.util
import io
import json
import os
import re
import sys
import tarfile
import tempfile
import urllib.parse
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "android-lab-common"))
import lab_retention  # noqa: E402  (the staging lock that stage_harnesses.py and lab/clean.py use)

CACHE = Path.home() / ".phone-agent-harness-cache"
BUILD = HERE / "build.py"
PINS = HERE.parent / "android-pi-node-probe" / "build.py"
ALPINE = "https://dl-cdn.alpinelinux.org/alpine/v3.22/main/aarch64/"
ALPINE_PACKAGES = (("musl", "x-musl"), ("libgcc", "x-libgcc"), ("libstdc++", "x-libstdc++"))   # package, directory it is extracted to
# In build.py: `CACHE / "alpine-aarch64/<path>",` and on the next line the file's SHA-256.
ALPINE_PIN = re.compile(r'(CACHE / "alpine-aarch64/([^"]+)",\s*")([0-9a-f]{64})(")')
ZXING_URL = "https://repo1.maven.org/maven2/com/google/zxing/core/3.5.4/core-3.5.4.jar"
ZXING_NAME = "zxing-core-3.5.4.jar"
NOT_LIBRARIES = {"ca-certificates", "resolv-conf"}   # Node's dependencies that hold no library: the app brings its own certificates and DNS

_spec = importlib.util.spec_from_file_location("tools_stage", HERE.parent / "android-tools-lab" / "stage.py")
tools_stage = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tools_stage)


# A package's file name goes into a path and into build.py's source, so an index may only give plain ones (review of PR #228).
PLAIN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+:~_-]*\.(?:deb|apk)")
SHA256 = re.compile(r"[0-9a-f]{64}")


def plain(name, sha256=None):
    if not PLAIN_NAME.fullmatch(name) or (sha256 is not None and not SHA256.fullmatch(sha256)):
        raise SystemExit(f"stage_base: the package index gives an unusable file name or checksum: {name!r} {sha256!r}")
    return name


def verified(data, expected, what):
    if hashlib.sha256(data).hexdigest() != expected:
        raise SystemExit(f"stage_base: SHA-256 mismatch: {what}")
    return data


def pins(text):
    """[(file name pattern, SHA-256)] of the aarch64 Node packages in build.py's text, and the span of that list."""
    block = re.search(r'(?<="arm64-v8a": \[\n)(.*?)(?=^    \],)', text, re.S | re.M)
    if not block:
        raise SystemExit(f"stage_base: no arm64-v8a pins in {PINS}")
    return re.findall(r'\("([^"]+)", "([0-9a-f]{64})"\)', block.group(1)), block.span()


def pinned_packages(index, wanted):
    """The index entries that are exactly the pinned files; stops and names the ones Termux no longer has."""
    found, gone = [], []
    for pattern, sha256 in wanted:
        item = next((i for i in index.values() if i["SHA256"] == sha256 and fnmatch.fnmatchcase(Path(i["Filename"]).name, pattern)), None)
        found.append(item) if item else gone.append(pattern)
    if gone:
        raise SystemExit(f"stage_base: Termux no longer has the pinned {', '.join(gone)}. Run again with --current to build with today's versions "
                         f"(it changes the pins in {PINS.name}), or put the pinned files into {CACHE / 'node-aarch64-debs'} yourself")
    return found


def with_pins(text, packages):
    """build.py's text with the aarch64 pins replaced by these packages."""
    _, (start, end) = pins(text)
    lines = "".join(f'        ({json.dumps(plain(Path(i["Filename"]).name, i["SHA256"]))}, {json.dumps(i["SHA256"])}),\n' for i in packages)
    return text[:start] + lines + text[end:]


def cached(ok, *paths):
    """True for a cached part that is whole and is what this checkout pins, False when there is none; anything else stops."""
    if not any(path.exists() for path in paths):
        return False
    if all(path.exists() for path in paths) and ok():
        return True
    raise SystemExit(f"stage_base: {' and '.join(str(p) for p in paths if p.exists())} is incomplete or is not what this checkout pins "
                     "(files changed, or staged for another checkout). Move it away and run again")


def same_file(path, sha256):
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == sha256


def write_pins(path, text):
    """Replace a builder's source in one step: an interrupted run leaves the old file or the new one."""
    new = path.with_name(path.name + ".part")
    new.write_text(text, encoding="utf-8")
    new.chmod(path.stat().st_mode & 0o777)
    new.replace(path)


def node_matches(debs, extracted):
    """The cached packages are exactly the pinned ones, and every file and link in them is in the extracted tree."""
    wanted, files = pins(PINS.read_text(encoding="utf-8"))[0], sorted(debs.iterdir())
    if len(files) != len(wanted) or not all(any(fnmatch.fnmatchcase(f.name, p) and same_file(f, sha) for f in files) for p, sha in wanted):
        return False

    def there(member, body):
        path = extracted / member.name.lstrip("./")
        if member.issym():
            return path.is_symlink() and os.readlink(path) == member.linkname
        return not path.is_symlink() and same_file(path, hashlib.sha256(body).hexdigest())
    return all(there(member, body) for f in files for member, body in tools_stage.deb_members(f.read_bytes())
               if (member.isfile() or member.issym()) and member.name.lstrip("./").startswith(tools_stage.PREFIX))


def stage_node(current):
    debs, extracted = CACHE / "node-aarch64-debs", CACHE / "node-aarch64-extract"
    # The packages are moved into place last. An extracted tree without them is what a run left that was interrupted between the two
    # moves (no builder accepts it): it is replaced.
    if debs.exists() and cached(lambda: node_matches(debs, extracted), debs, extracted):
        return "already in the cache"
    repo, path = tools_stage.REPOS["termux"]
    index = tools_stage.parse_index(tools_stage.fetch(repo + path))
    text = PINS.read_text(encoding="utf-8")
    if current:
        packages = [item for name, item in sorted(tools_stage.closure(index, ["nodejs-lts"]).items()) if name not in NOT_LIBRARIES]
    else:
        packages = pinned_packages(index, pins(text)[0])
    names = [plain(Path(i["Filename"]).name, i["SHA256"]) for i in packages]
    # Made whole in a folder of its own, then moved into place: an interrupted run leaves no half-filled cache.
    with tempfile.TemporaryDirectory(prefix=".stage-base-", dir=CACHE) as work:
        work = Path(work)
        for name, item in zip(names, packages):
            data = verified(tools_stage.fetch(repo + urllib.parse.quote(item["Filename"])), item["SHA256"], name)
            tools_stage.save(work / "debs" / name, data)
            tools_stage.extract(data, work / "extract" / tools_stage.PREFIX)
        if current:
            write_pins(PINS, with_pins(text, packages))
        if extracted.exists():
            extracted.rename(work / "interrupted")
        (work / "extract").rename(extracted)
        (work / "debs").rename(debs)
    return names


def gzip_members(data):
    """The raw gzip streams of an Alpine package: signature, control, files."""
    members = []
    while data:
        stream = zlib.decompressobj(zlib.MAX_WBITS | 16)
        stream.decompress(data)
        members.append(data[:len(data) - len(stream.unused_data)])
        data = stream.unused_data
    return members


def check_apk(data, checksum, what):
    """`checksum` is the index's C: field, Q1 and the base64 SHA-1 of the control part, whose `datahash` is the files' SHA-256."""
    _, control, files = gzip_members(data)
    if "Q1" + base64.b64encode(hashlib.sha1(control).digest()).decode() != checksum:
        raise SystemExit(f"stage_base: {what} does not match Alpine's index")
    with tarfile.open(fileobj=io.BytesIO(control), mode="r:gz", ignore_zeros=True) as archive:
        info = archive.extractfile(".PKGINFO").read().decode()
    verified(files, re.search(r"^datahash = ([0-9a-f]{64})$", info, re.M).group(1), what)


def apk_files(data):
    """{path: bytes} of the regular files in an Alpine package, without its own metadata."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz", ignore_zeros=True) as archive:
        files = {m.name: archive.extractfile(m).read() for m in archive if m.isfile() and not m.name.startswith(".")}
    if any(name.startswith("/") or ".." in Path(name).parts for name in files):
        raise SystemExit("stage_base: unsafe path in an Alpine package")
    return files


def stage_alpine(current):
    target = CACHE / "alpine-aarch64"
    if cached(lambda: (target / "APKINDEX").is_file() and all(same_file(target / path, sha256) for _, path, sha256, _ in
                                                              ALPINE_PIN.findall(BUILD.read_text(encoding="utf-8"))), target):
        return "already in the cache"
    with tarfile.open(fileobj=io.BytesIO(tools_stage.fetch(ALPINE + "APKINDEX.tar.gz")), mode="r:gz", ignore_zeros=True) as archive:
        index = archive.extractfile("APKINDEX").read().decode("utf-8", "replace")
    downloads, extracted, stanzas = {}, {}, []
    for name, directory in ALPINE_PACKAGES:
        stanza = next(s for s in index.split("\n\n") if f"\nP:{name}\n" in "\n" + s)
        fields = dict(line.split(":", 1) for line in stanza.splitlines() if ":" in line)
        file = plain(f"{name}-{fields['V']}.apk")
        data = tools_stage.fetch(ALPINE + urllib.parse.quote(file))
        check_apk(data, fields["C"], file)
        downloads[file] = data
        extracted.update({f"{directory}/{path}": body for path, body in apk_files(data).items()})
        stanzas.append(stanza)
    text = BUILD.read_text(encoding="utf-8")
    digests = {path: hashlib.sha256(extracted[path]).hexdigest() if path in extracted else None for _, path, _, _ in ALPINE_PIN.findall(text)}
    if None in digests.values():
        raise SystemExit(f"stage_base: today's Alpine packages have no {', '.join(p for p, d in digests.items() if d is None)}: correct the name in build.py")
    changed = [path for _, path, sha256, _ in ALPINE_PIN.findall(text) if digests[path] != sha256]
    if changed and not current:
        raise SystemExit(f"stage_base: Alpine no longer has the pinned {', '.join(changed)}. Run again with --current to build with today's files "
                         f"(it changes the pins in build.py), or put the pinned files into {target} yourself")
    with tempfile.TemporaryDirectory(prefix=".stage-base-", dir=CACHE) as work:   # whole, then moved into place
        whole = Path(work) / "alpine"
        for path, data in {**downloads, **extracted}.items():
            tools_stage.save(whole / path, data)
        (whole / "APKINDEX").write_text("\n\n".join(stanzas) + "\n", encoding="utf-8")   # licences.py reads name, version and licence
        if changed:
            write_pins(BUILD, ALPINE_PIN.sub(lambda m: m.group(1) + digests[m.group(2)] + m.group(4), text))
        whole.rename(target)
    return list(downloads)


def stage_zxing():
    target = CACHE / ZXING_NAME
    expected = re.search(r'^ZXING_SHA256 = "([0-9a-f]{64})"', BUILD.read_text(encoding="utf-8"), re.M).group(1)
    if cached(lambda: same_file(target, expected), target):
        return "already in the cache"
    with tempfile.TemporaryDirectory(prefix=".stage-base-", dir=CACHE) as work:
        tools_stage.save(Path(work) / ZXING_NAME, verified(tools_stage.fetch(ZXING_URL), expected, ZXING_NAME))
        (Path(work) / ZXING_NAME).rename(target)
    return ZXING_NAME


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--current", action="store_true", help="today's Termux and Alpine files instead of the pinned ones; rewrites the pins")
    args = parser.parse_args()
    os.umask(0o077)
    CACHE.mkdir(parents=True, exist_ok=True, mode=0o700)
    # One staging run at a time for every checkout that shares the cache: the second waits, then finds the first one's files.
    with lab_retention.cache_lock(CACHE):
        print("zxing:", stage_zxing())
        print("alpine:", stage_alpine(args.current))
        print("node:", stage_node(args.current))


if __name__ == "__main__":
    main()
