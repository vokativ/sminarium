#!/usr/bin/env python3
"""A base APK and a feature-module split from one lab auth-lab.apk, for the open Play question "do a split's native libraries land in
nativeLibraryDir?" (docs/PLAY_MODULES.md section 4). It is the device half of play_modules.py: that file writes the module folders, this
one turns them into two installable APKs, so `adb install-multiple -r base.apk split.apk` can show on the tablet what Android does with a
split that carries the harness files. No bundletool, no Play.

    python3 lab/android-auth-lab/split_apk.py --apk <auth-lab.apk> --out <new dir under ~/.phone-based-agent-android-lab-auth/ or build/>

- base.apk: every entry of the lab APK except the module's files (libomp_exec.so, libomp_natives.so for OMP; for Vibe every libvibe_* file of
  the build, as play_modules.plan lists them) and the old signature files;
  re-zipaligned (-P 16, as build.py) and signed with the lab keystore build.py uses, so the package and the signature equal the installed
  app's and `install-multiple -r` keeps the sign-ins.
- split.apk: the module manifest from play_modules.py (split="harness_omp", isFeatureSplit, extractNativeLibs=true, the base's versionCode
  and minSdk) linked by aapt2 against android.jar, plus lib/arm64-v8a/<module files> stored uncompressed (an extractNativeLibs split may store
  or deflate; stored keeps the entry equal to the lab build's), zipaligned and signed with the same key. The manifest's dist:module block is
  left out: it is bundle metadata for Play and needs a string resource of the base, which an adb-installed split has no use for.

Every module file is checked against the SHA-256 and size of the build's own record (assets/build-provenance.json) as play_modules.py does;
so is every other native file the base keeps. One mismatch, a native file missing from the APK, or a signer that differs from the source APK
removes the whole output. The APK is read, never run; only the SDK's aapt2, zipalign and apksigner run (as in build.py). The keystore must
exist already: a new one would sign with another key and `install -r` would be refused.

Prints JSON: {base, split, sha256s: {base, split}, bytes, signer_sha256, ...}.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import play_modules as pm

KEYSTORE = Path.home() / ".phone-based-agent-android-lab-auth" / "lab-debug.keystore"
KEY_ALIAS, KEY_PASS = "auth-lab", "pass:android"  # the lab key build.py creates; not a secret (debug key, never leaves the workstation)
PLATFORM, BUILD_TOOLS, TARGET_SDK = "android-36", "36.0.0", "36"  # as build.py
SIGNATURE_FILE = re.compile(r"META-INF/([^/]+\.(SF|RSA|DSA|EC)|MANIFEST\.MF)")
SIGNERS = re.compile(r"^Signer #(\d+) certificate SHA-256 digest: ([0-9a-f]{64})$", re.M)
DIST = re.compile(r'\n? *<dist:module\b.*?</dist:module>|\n? *xmlns:dist="[^"]*"', re.S)
CHUNK = pm.CHUNK
ZIP64_AT = 2 ** 31


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def tool_paths(sdk=None, tools=None):
    """aapt2, zipalign, apksigner and android.jar of the SDK build.py uses; `tools` (a dict) replaces them, for the tests."""
    if tools is not None:
        return tools
    root = Path(sdk or os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME") or Path.home() / "Android/Sdk").expanduser().resolve()
    found = {name: root / "build-tools" / BUILD_TOOLS / name for name in ("aapt2", "zipalign", "apksigner")}
    found["android.jar"] = root / "platforms" / PLATFORM / "android.jar"
    for name, path in found.items():
        if not path.is_file():
            raise ValueError(f"SDK {name} not found at {path}; supply --sdk")
    if not (os.environ.get("JAVA_HOME") or shutil.which("java")):
        raise ValueError("apksigner needs a JDK: set JAVA_HOME (mise temurin-17)")
    return found


def run(command):
    done = subprocess.run([str(part) for part in command], capture_output=True, text=True)
    if done.returncode != 0:
        raise ValueError(f"{Path(str(command[0])).name} failed ({done.returncode}): {(done.stderr or done.stdout).strip()[-600:]}")
    return done.stdout


def recorded_natives(provenance, moved):
    """{apk entry: (size, sha256)} of every native file the build recorded, minus the module's files (`moved`: file names)."""
    result = {}
    for item in provenance.get("native_map", []):
        if item["extracted_filename"] not in moved:
            result[item["apk_entry"]] = (item["size"], item["sha256"])
    for item in provenance.get("toolset", {}).get("native", []):
        if item["apk_name"] not in moved:
            result.setdefault(f"lib/{pm.ABI}/{item['apk_name']}", (item["size"], item["sha256"]))
    return result


def copy_base(apk, destination, provenance, moved):
    """Copy the APK entry by entry, streaming, without the files named in `moved` (file names under lib/<ABI>/), directories and old
    signature files. Compression, date and attributes of each entry are kept; each entry's size and SHA-256 are measured as it goes. Every
    native file in the build's record that stays must be present and equal to it, every file under lib/ that stays must be in the record
    (an unrecorded one is refused), and every moved file must have been present (it is the module's). Returns the number of entries written."""
    expected = recorded_natives(provenance, moved)
    gone = {f"lib/{pm.ABI}/{name}" for name in moved}
    seen, written = set(), 0
    with zipfile.ZipFile(apk) as source, zipfile.ZipFile(destination, "x", allowZip64=True) as target:
        for info in source.infolist():
            name = info.filename
            if info.is_dir() or SIGNATURE_FILE.fullmatch(name):
                continue
            if name in seen:
                raise ValueError("the APK holds " + name + " twice")
            seen.add(name)
            if name in gone:
                continue
            if name.startswith("lib/") and name not in expected:
                raise ValueError(f"{name} is a native file the build's record does not list: it would reach the base unchecked")
            entry = zipfile.ZipInfo(name, info.date_time)
            entry.compress_type, entry.create_system, entry.external_attr = info.compress_type, info.create_system, info.external_attr
            digest, count = hashlib.sha256(), 0
            with source.open(info) as reader, target.open(entry, "w", force_zip64=info.file_size >= ZIP64_AT) as writer:
                for block in iter(lambda: reader.read(CHUNK), b""):
                    digest.update(block)
                    count += len(block)
                    writer.write(block)
            if name in expected:
                if expected[name] != (count, digest.hexdigest()):
                    raise ValueError(f"{name} in the APK does not match the build's record (size {count} against {expected[name][0]})")
            written += 1
    missing = sorted(set(expected) - seen)
    if missing:
        raise ValueError("the build's record names native files the APK lacks: " + ", ".join(missing[:5]))
    if not gone <= seen:
        raise ValueError("module files not in the APK: " + ", ".join(sorted(gone - seen)))
    return written


def split_manifest(harness, version_code, min_sdk, modules):
    """The module manifest of play_modules.py without its dist:module block and namespace (bundle metadata; see the module docstring)."""
    text = DIST.sub("", pm.module_manifest(harness, "on-demand", version_code, min_sdk, modules))
    if "dist" in text:
        raise ValueError("module manifest still holds distribution metadata")
    return text


def build_split(layout_root, spec, manifest_text, version_code, min_sdk, tools, work, destination):
    """aapt2 link of the manifest, then the module's libraries stored uncompressed beside it, into `destination` (unaligned, unsigned)."""
    manifest = work / "split-manifest.xml"
    manifest.write_text(manifest_text)
    linked = work / "split-linked.apk"
    run([tools["aapt2"], "link", "--manifest", manifest, "-I", tools["android.jar"], "--min-sdk-version", min_sdk,
         "--target-sdk-version", TARGET_SDK, "-o", linked])
    libs = layout_root / spec["split"] / "lib" / pm.ABI
    with zipfile.ZipFile(linked) as original, zipfile.ZipFile(destination, "x", allowZip64=True) as archive:
        names = {i.filename for i in original.infolist()}
        if "AndroidManifest.xml" not in names:
            raise ValueError("aapt2 wrote no AndroidManifest.xml")
        for info in original.infolist():
            if not info.is_dir():
                entry = zipfile.ZipInfo(info.filename, (1980, 1, 1, 0, 0, 0))
                entry.compress_type = zipfile.ZIP_STORED
                with original.open(info) as reader, archive.open(entry, "w") as writer:
                    shutil.copyfileobj(reader, writer, CHUNK)
        for name in spec["files"]:
            path = libs / name
            entry = zipfile.ZipInfo(f"lib/{pm.ABI}/{name}", (1980, 1, 1, 0, 0, 0))
            entry.compress_type, entry.create_system = zipfile.ZIP_STORED, 3
            entry.external_attr = (stat.S_IFREG | 0o444) << 16
            with archive.open(entry, "w", force_zip64=path.stat().st_size >= ZIP64_AT) as writer, open(path, "rb") as reader:
                shutil.copyfileobj(reader, writer, CHUNK)


def align_and_sign(tools, unsigned, final, keystore, work):
    """zipalign -P 16 (as build.py), check it, then sign with the lab key (as build.py: v4 off)."""
    aligned = work / (final.name + ".aligned")
    run([tools["zipalign"], "-P", "16", "-f", "4", unsigned, aligned])
    unsigned.unlink()
    run([tools["apksigner"], "sign", "--ks", keystore, "--ks-key-alias", KEY_ALIAS, "--ks-pass", KEY_PASS, "--key-pass", KEY_PASS,
         "--v4-signing-enabled", "false", "--out", final, aligned])
    aligned.unlink()
    final.with_name(final.name + ".idsig").unlink(missing_ok=True)
    run([tools["zipalign"], "-c", "-P", "16", "4", final])


def signer(tools, apk):
    """SHA-256 of the one signing certificate, from `apksigner verify` (which also fails for an APK that does not verify). The lab key is
    one key: an APK that reports no signer or more than one is refused, so no second signer can differ unseen."""
    found = SIGNERS.findall(run([tools["apksigner"], "verify", "--print-certs", apk]))
    if len(found) != 1 or found[0][0] != "1":
        raise ValueError(f"expected exactly one signer certificate for {apk}, apksigner reported {len(found)}")
    return found[0][1]


def build(apk, out, harness="vibe", sdk=None, keystore=None, tools=None):
    apk, out = Path(apk).resolve(strict=True), Path(out)
    keystore = Path(keystore or KEYSTORE).expanduser()
    if harness not in pm.MODULES:
        raise ValueError(f"module {harness} is paused (play_modules.PAUSED_HARNESSES)" if harness in pm.PAUSED_HARNESSES
                         else "unknown module: " + harness)
    if not keystore.is_file():
        raise ValueError(f"lab keystore {keystore} not found (build.py creates it; a new key would not match the installed app)")
    if out.exists():
        raise ValueError("output exists: " + str(out))
    tools = tool_paths(sdk, tools)
    modules = {harness: pm.MODULES[harness]}
    spec = modules[harness]
    free = shutil.disk_usage(out.parent if out.parent.is_dir() else Path.home()).free
    if free < 2 * apk.stat().st_size + (1 << 30):
        raise ValueError(f"too little free space for the intermediate files ({free >> 20} MiB)")
    version_code, min_sdk = pm.read_base_manifest(apk)
    os.umask(0o077)
    out.mkdir(mode=0o700, parents=True)
    try:
        work = out / "work"
        work.mkdir()
        # The module files come out of the APK through play_modules.layout, which checks each against the build's record. Its plan names
        # every file of the module: the spec's own, and with a prefix (Vibe) every other file of the build that starts with it.
        files = [item["name"] for item in pm.layout(apk, work / "layout", modules=modules)["modules"][harness]["files"]]
        with zipfile.ZipFile(apk) as archive:
            provenance = json.loads(archive.read("assets/build-provenance.json"))
        manifest = split_manifest(harness, version_code, min_sdk, modules)
        split_unsigned = work / "split.unsigned.apk"
        build_split(work / "layout", {**spec, "files": files}, manifest, version_code, min_sdk, tools, work, split_unsigned)
        shutil.rmtree(work / "layout")
        split = out / "split.apk"
        align_and_sign(tools, split_unsigned, split, keystore, work)
        base_unsigned = work / "base.unsigned.apk"
        entries = copy_base(apk, base_unsigned, provenance, set(files))
        base = out / "base.apk"
        align_and_sign(tools, base_unsigned, base, keystore, work)
        source_signer = signer(tools, apk)
        signers = {"base": signer(tools, base), "split": signer(tools, split)}
        if set(signers.values()) != {source_signer}:
            raise ValueError("signer of the new APKs differs from the source APK's: " + json.dumps(signers))
        shutil.rmtree(work)
        for path in (base, split):
            path.chmod(0o600)
        return {"base": str(base), "split": str(split), "split_name": spec["split"], "package": pm.PACKAGE, "version_code": version_code,
                "sha256s": {"base": sha256_file(base), "split": sha256_file(split), "source": sha256_file(apk)},
                "bytes": {"base": base.stat().st_size, "split": split.stat().st_size, "source": apk.stat().st_size},
                "moved_files": files, "base_entries": entries, "signer_sha256": source_signer}
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apk", required=True, help="the lab auth-lab.apk (with assets/build-provenance.json)")
    parser.add_argument("--out", required=True, help="new folder for base.apk and split.apk")
    parser.add_argument("--module", default="vibe", choices=sorted(pm.MODULES), help="harness module to split out (default vibe; omp is paused)")
    parser.add_argument("--sdk", help="Android SDK folder (default ANDROID_SDK_ROOT, ANDROID_HOME, ~/Android/Sdk)")
    parser.add_argument("--keystore", help="lab keystore (default %s)" % KEYSTORE)
    arguments = parser.parse_args()
    try:
        print(json.dumps(build(arguments.apk, arguments.out, arguments.module, arguments.sdk, arguments.keystore), sort_keys=True))
    except Exception as error:
        print("Split APK failed:", error, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
