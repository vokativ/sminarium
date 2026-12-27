#!/usr/bin/env python3
"""Play feature modules for the harnesses, first version (issue #44, W4; docs/PLAY_MODULES.md).

Play lets an app run downloaded programs only if Play delivered them (docs/PRODUCT_PACKAGING.md section 4). So in the Play build each
harness is a feature module: the user picks the harness, Play delivers its files. This file is the workstation half. It does not build the
bundle. It answers, from a finished lab build (the APK or its build-provenance.json), which files of the APK are a harness module's files,
checks each against the SHA-256 the build recorded, and writes the module folders (manifest, lib/arm64-v8a) plus the string resource the
base needs. It reads the APK and writes under --output. It never runs anything it reads, needs no SDK, JDK or network, and never touches
~/.phone-agent-harness-cache.

    python3 lab/android-auth-lab/play_modules.py plan   --apk auth-lab.apk            # what moves out of the base, with sizes
    python3 lab/android-auth-lab/play_modules.py layout --apk auth-lab.apk --output <dir under private-artifacts/ or build/>

MODULES (ALL_MODULES without PAUSED_HARNESSES) must equal HarnessModules.ALL in src/HarnessModules.java (the app's side of the same table); tests/test_harness_modules.py compares
them through the compiled class. Shared files stay in the base: the musl loader and libstdc++/libgcc (Claude Code uses them too), the compatibility shims
(libomp_compat.so is also Claude Code's), the toolset, Pi's Node runtime.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import sys
import zipfile
from pathlib import Path

PACKAGE = "com.vokativ.phoneagent.authlab"
ABI = "arm64-v8a"
# bundletool needs every module manifest to carry the base's versionCode, and an install-time module the base's minimum SDK. Both
# are read from the binary AndroidManifest.xml of the APK that is supplied (aapt2 writes them there), never from the checkout:
# a saved build can be older or newer than the files on disk.
RES_XML, RES_STRING_POOL, RES_XML_RESOURCE_MAP, RES_XML_START_ELEMENT, RES_XML_END_ELEMENT = 0x0003, 0x0001, 0x0180, 0x0102, 0x0103
ANDROID_NS = "http://schemas.android.com/apk/res/android"
ATTR_VERSION_CODE, ATTR_MIN_SDK = 0x0101021B, 0x0101020C  # framework resource ids of android:versionCode, android:minSdkVersion
TYPE_INT_DEC, TYPE_INT_HEX = 0x10, 0x11
DELIVERIES = ("on-demand", "install-time")
CHUNK = 1 << 20
SPLIT = re.compile(r"[a-z][a-z0-9_]{0,39}")
FILE = re.compile(r"lib[A-Za-z0-9_+.-]+\.so")

# Harnesses that are PAUSED (owner decision D65, 16 November 2026): not staged, not packaged, so no module. Re-enabling one is emptying this
# set (and the same switch in stage_harnesses.py, run_suite.py, job_each.py and HarnessModules.java).
PAUSED_HARNESSES = {"omp"}
# Every harness that can ship as a feature module. `files` are the APK entries under lib/<ABI>/ that move out of the base.
ALL_MODULES = {
    "omp": {
        "split": "harness_omp",
        "title": "OMP",
        "licence": "MIT",
        "source": "https://github.com/can1357/oh-my-pi",
        "files": ("libomp_exec.so", "libomp_natives.so"),
    },
    "vibe": {
        "split": "harness_vibe",
        "title": "Mistral Vibe",
        "licence": "Apache-2.0",   # Vibe itself; the glibc, CPython and wheel files in the module keep their own licences (docs/MISTRAL_VIBE.md)
        "source": "https://github.com/mistralai/mistral-vibe",
        # The files the app starts or unpacks by name (HarnessModules.java checks them). The module is every file of the APK whose
        # name starts with `prefix`: the wheels' extension modules are named by hash (vibe_runtime.py), so a new Vibe release
        # changes the list.
        "files": ("libvibe_compat.so", "libvibe_glibc_ld.so", "libvibe_python_exec.so", "libvibe_rs_exec.so", "libvibe_runtime.so"),
        "prefix": "libvibe_",
    },
}
# What the build ships: ALL_MODULES without the paused harnesses.
MODULES = {harness: spec for harness, spec in ALL_MODULES.items() if harness not in PAUSED_HARNESSES}
# Not yet modules, and why (docs/PLAY_MODULES.md "Next modules"): claude waits for the shim question (PRODUCT_PACKAGING.md section 3), agy
# for Google's answer; codex and pi are open-source and next, but codex needs libexe_override.so beside it and pi needs Node plus the
# runtime zip, so each needs its own list decided with a device test.
NEXT = {"codex": "next, open source", "pi": "next, open source", "claude": "shim question open", "agy": "waits for Google"}

BASE_STRINGS = """<?xml version="1.0" encoding="utf-8"?>
<!-- Titles Play shows when it asks the user to download a module (dist:title must be a string resource of the base module). -->
<resources>
{items}</resources>
"""


def string_name(split):
    return "module_title_" + split


def check_spec(modules=None):
    """The spec must be well formed: names that fit a split and a library folder, no file in two modules."""
    modules, seen = MODULES if modules is None else modules, {}
    for harness, spec in modules.items():
        if not SPLIT.fullmatch(spec["split"]):
            raise ValueError(f"{harness}: bad split name {spec['split']!r}")
        if not spec["files"]:
            raise ValueError(f"{harness}: no files")
        for name in spec["files"]:
            if not FILE.fullmatch(name):
                raise ValueError(f"{harness}: bad file name {name!r}")
            if name in seen:
                raise ValueError(f"{name} is in both {seen[name]} and {harness}")
            seen[name] = harness
        prefix = spec.get("prefix")
        if prefix is not None:
            if not re.fullmatch(r"lib[a-z0-9]+_", prefix) or not all(n.startswith(prefix) for n in spec["files"]):
                raise ValueError(f"{harness}: bad prefix {prefix!r}")
            for other, other_spec in modules.items():
                if other != harness and any(n.startswith(prefix) for n in other_spec["files"]):
                    raise ValueError(f"{other} has a file that starts with {harness}'s prefix {prefix}")
    return seen


def _string(data, pool, index):
    """String `index` of a binary-XML string pool chunk (`pool` = (start, end, count, strings_start, utf8, offsets_at)); every read stays inside the
    chunk. ValueError for an index or a string that does not fit."""
    start, end, count, strings_start, utf8, offsets_at = pool
    if not 0 <= index < count:
        raise ValueError(f"string index {index} is outside the string pool")
    offset, = struct.unpack_from("<I", data, offsets_at + 4 * index)
    at = start + strings_start + offset
    if utf8:
        for _ in range(2):  # characters, then bytes; one byte each, two when the high bit is set
            if at >= end:
                raise ValueError("string pool entry is outside its chunk")
            at += 2 if data[at] & 0x80 else 1
        stop = data.find(b"\0", at, end)
        if stop < 0:
            raise ValueError("string pool entry is not terminated inside its chunk")
        return data[at:stop].decode("utf-8", "replace")
    if at + 2 > end:
        raise ValueError("string pool entry is outside its chunk")
    length, = struct.unpack_from("<H", data, at)
    at += 2
    if length & 0x8000:
        if at + 2 > end:
            raise ValueError("string pool entry is outside its chunk")
        length = ((length & 0x7FFF) << 16) | struct.unpack_from("<H", data, at)[0]
        at += 2
    if at + 2 * length > end:
        raise ValueError("string pool entry is outside its chunk")
    return data[at:at + 2 * length].decode("utf-16-le", "replace")


def _parse_base_manifest(data):
    """The values of one binary manifest: versionCode from android:versionCode on the root <manifest> element, minSdkVersion from
    android:minSdkVersion on its direct child <uses-sdk>. Attributes anywhere else are ignored. Every header, chunk, string and
    attribute array must lie inside the document (or its chunk); a malformed structure is a ValueError."""
    if len(data) < 8:
        raise ValueError("not a binary manifest")
    kind, header, size = struct.unpack_from("<HHI", data, 0)
    if kind != RES_XML or header != 8 or not 8 <= size <= len(data):
        raise ValueError("not a binary manifest")
    data = data[:size]
    pool, ids, stack, found, roots, uses_sdk, position = None, None, [], {}, 0, 0, 8
    while position < size:
        if position + 8 > size:
            raise ValueError("a chunk header runs past the end of the document")
        kind, header, length = struct.unpack_from("<HHI", data, position)
        end = position + length
        if header < 8 or length < header or end > size or length % 4:
            raise ValueError("a chunk does not fit inside the document")
        if kind == RES_STRING_POOL and pool is None:
            if header < 28:
                raise ValueError("string pool header is too short")
            count, _styles, flags, strings_start = struct.unpack_from("<IIII", data, position + 8)
            if header + 4 * count > length or strings_start > length:
                raise ValueError("string pool does not fit inside its chunk")
            pool = (position, end, count, strings_start, bool(flags & 0x100), position + header)
        elif kind == RES_XML_RESOURCE_MAP:
            if ids is not None or (length - header) % 4:
                raise ValueError("bad resource map")
            ids = struct.unpack_from(f"<{(length - header) // 4}I", data, position + header)
        elif kind == RES_XML_START_ELEMENT:
            if pool is None or ids is None:
                raise ValueError("an element comes before the string pool or the resource map")
            ext = position + header
            if header < 16 or ext + 20 > end:
                raise ValueError("an element does not fit inside its chunk")
            _ns, name, attr_start, attr_size, attr_count = struct.unpack_from("<iiHHH", data, ext)
            if attr_start < 20 or attr_size < 20 or ext + attr_start + attr_count * attr_size > end:
                raise ValueError("an element's attribute array does not fit inside its chunk")
            tag, depth = _string(data, pool, name), len(stack)
            if depth == 0:
                roots += 1
                if tag != "manifest" or roots > 1:
                    raise ValueError("the root element is not a single <manifest>")
            wanted = {"versionCode": ATTR_VERSION_CODE} if depth == 0 else {"minSdkVersion": ATTR_MIN_SDK} if depth == 1 and tag == "uses-sdk" else {}
            if depth == 1 and tag == "uses-sdk":
                uses_sdk += 1
                if uses_sdk > 1:
                    raise ValueError("more than one <uses-sdk>")
            for index in range(attr_count):
                at = ext + attr_start + index * attr_size
                attr_ns, attr_name, _raw, _size, _res, value_type, value = struct.unpack_from("<iiiHBBI", data, at)
                if 0 <= attr_name < len(ids) and ids[attr_name] in wanted.values():
                    if attr_ns < 0 or _string(data, pool, attr_ns) != ANDROID_NS or value_type not in (TYPE_INT_DEC, TYPE_INT_HEX):
                        raise ValueError(f"{tag}: android attribute {ids[attr_name]:#x} is not an integer in the android namespace")
                    if ids[attr_name] in found:
                        raise ValueError(f"{tag}: the same attribute twice")
                    found[ids[attr_name]] = value
            stack.append(tag)
        elif kind == RES_XML_END_ELEMENT:
            if not stack:
                raise ValueError("an end tag with no start tag")
            stack.pop()
        position = end
    if stack or not roots:
        raise ValueError("the elements are not closed, or there are none")
    return found.get(ATTR_VERSION_CODE), found.get(ATTR_MIN_SDK)


def read_base_manifest(apk):
    """(versionCode, minSdkVersion) from the binary AndroidManifest.xml inside an APK. ValueError if the file is missing, is not a
    well-formed binary manifest, or lacks either value."""
    try:
        with zipfile.ZipFile(apk) as archive:
            data = archive.read("AndroidManifest.xml")
    except KeyError as error:
        raise ValueError("the APK has no AndroidManifest.xml") from error
    try:
        code, min_sdk = _parse_base_manifest(data)
    except (struct.error, IndexError) as error:
        raise ValueError("AndroidManifest.xml of the APK cannot be read: " + str(error)) from error
    if not code or not min_sdk:
        raise ValueError("the APK's AndroidManifest.xml has no usable android:versionCode on <manifest> and android:minSdkVersion on <uses-sdk>")
    return code, min_sdk


def module_manifest(harness, delivery, version_code, min_sdk, modules=None):
    """AndroidManifest.xml of one module, as text, for the custom bundle step (docs/PLAY_MODULES.md section 3). Gradle injects
    versionCode, minSdk and isFeatureSplit for an Android Studio module; a custom pipeline has to supply them, so they are written
    here: the base's versionCode (bundletool refuses a module whose code differs), the base's minSdk (an install-time module must equal
    it) and isFeatureSplit. hasCode=false because the module holds programs only; extractNativeLibs=true because the programs are run
    from the app's native library directory (set explicitly; whether Play honours it for a split is untested, docs/PLAY_MODULES.md
    section 4); fusing off, so an on-demand module is never merged into the base. Not yet checked against bundletool's validators:
    no bundletool is pinned."""
    if delivery not in DELIVERIES:
        raise ValueError("delivery must be one of " + ", ".join(DELIVERIES))
    spec = (MODULES if modules is None else modules)[harness]
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android"\n'
        '    xmlns:dist="http://schemas.android.com/apk/distribution"\n'
        f'    package="{PACKAGE}" split="{spec["split"]}" android:versionCode="{int(version_code)}" android:isFeatureSplit="true">\n'
        f'    <uses-sdk android:minSdkVersion="{int(min_sdk)}"/>\n'
        f'    <dist:module dist:title="@string/{string_name(spec["split"])}">\n'
        f'        <dist:delivery><dist:{delivery}/></dist:delivery>\n'
        '        <dist:fusing dist:include="false"/>\n'
        '    </dist:module>\n'
        '    <application android:hasCode="false" android:extractNativeLibs="true"/>\n'
        '</manifest>\n')


def base_strings(modules=None):
    modules = MODULES if modules is None else modules
    items = "".join(f'    <string name="{string_name(spec["split"])}">{spec["title"]}</string>\n' for spec in modules.values())
    return BASE_STRINGS.format(items=items)


def read_provenance(apk=None, provenance=None):
    """The build-provenance.json of a lab build: from the APK (assets/build-provenance.json) or from a file."""
    if apk:
        with zipfile.ZipFile(apk) as archive:
            return json.loads(archive.read("assets/build-provenance.json"))
    return json.loads(Path(provenance).read_text())


def plan(provenance, modules=None):
    """What moves out of the base, from the build's own record of every native file (name, APK entry, SHA-256, size).
    Raises ValueError when a module file is not in the build, is recorded twice, or its record has no hash."""
    modules = MODULES if modules is None else modules
    check_spec(modules)
    recorded = {}
    for item in provenance.get("native_map", []):
        name = item["extracted_filename"]
        if name in recorded:
            raise ValueError("native_map names " + name + " twice")
        recorded[name] = item
    moved, result = set(), {}
    for harness, spec in modules.items():
        files = []
        # The files named in the spec must be there; with a prefix, every other file of the build that starts with it comes too.
        prefix = spec.get("prefix")
        extra = sorted(n for n in recorded if prefix and n.startswith(prefix) and n not in spec["files"])
        for name in [*spec["files"], *extra]:
            item = recorded.get(name)
            if item is None:
                raise ValueError(f"{harness}: {name} is not in the build's native_map")
            if item["apk_entry"] != f"lib/{ABI}/{name}" or not re.fullmatch(r"[0-9a-f]{64}", item.get("sha256", "")):
                raise ValueError(f"{harness}: record of {name} is not lib/{ABI}/{name} with a SHA-256")
            files.append({"name": name, "apk_entry": item["apk_entry"], "sha256": item["sha256"], "size": item["size"]})
            moved.add(name)
        result[harness] = {"split": spec["split"], "title": spec["title"], "licence": spec["licence"], "source": spec["source"],
                           "version": provenance.get("harnesses", {}).get(harness, {}).get("version"),
                           "files": files, "bytes": sum(f["size"] for f in files)}
    # What stays in the base: the build's native_map without the module files, plus the toolset's native files, which build.py removes
    # from native_map where both provide a file and packs separately as lib/<ABI>/<apk_name>. A name in both counts once.
    kept = {n: recorded[n]["size"] for n in recorded if n not in moved}
    for item in provenance.get("toolset", {}).get("native", []):
        name = item["apk_name"]
        if name in moved:
            raise ValueError(f"toolset packs {name}, which is a module file: the base would carry it too")
        kept.setdefault(name, item["size"])
    return {"package": provenance.get("package"), "modules": result, "base_native_files": len(kept),
            "base_native_bytes": sum(kept.values()), "moved_bytes": sum(m["bytes"] for m in result.values())}


def copy_verified(archive, entry, size, sha256, destination):
    """Stream one APK entry to a new file, checking size and SHA-256 as it goes; remove the file if either differs."""
    digest, count = hashlib.sha256(), 0
    try:
        with archive.open(entry) as source, open(destination, "xb") as target:
            for block in iter(lambda: source.read(CHUNK), b""):
                digest.update(block)
                count += len(block)
                target.write(block)
        if count != size or digest.hexdigest() != sha256:
            raise ValueError(f"{entry} in the APK does not match the build's record (size {count} against {size})")
    except BaseException:
        Path(destination).unlink(missing_ok=True)
        raise
    os.chmod(destination, 0o600)


def layout(apk, output, delivery="on-demand", modules=None):
    """Write <output>/<split>/{AndroidManifest.xml,lib/arm64-v8a/*} for every module, <output>/base-res/values/strings.xml and
    <output>/modules-plan.json. The output folder must not exist yet. Every file is checked against the build's record before it
    counts; one mismatch removes the whole output. versionCode and minSdk come from the supplied APK's own manifest."""
    modules = MODULES if modules is None else modules
    output = Path(output)
    if output.exists():
        raise ValueError("output exists: " + str(output))
    version_code, min_sdk = read_base_manifest(apk)
    with zipfile.ZipFile(apk) as archive:
        result = plan(json.loads(archive.read("assets/build-provenance.json")), modules)
        output.mkdir(mode=0o700, parents=True)
        try:
            for harness, module in result["modules"].items():
                root = output / module["split"]
                (root / "lib" / ABI).mkdir(parents=True, mode=0o700)
                (root / "AndroidManifest.xml").write_text(module_manifest(harness, delivery, version_code, min_sdk, modules))
                for item in module["files"]:
                    copy_verified(archive, item["apk_entry"], item["size"], item["sha256"], root / "lib" / ABI / item["name"])
            (output / "base-res" / "values").mkdir(parents=True, mode=0o700)
            (output / "base-res" / "values" / "strings.xml").write_text(base_strings(modules))
            (output / "modules-plan.json").write_text(json.dumps({**result, "delivery": delivery}, indent=2, sort_keys=True) + "\n")
        except BaseException:
            shutil.rmtree(output, ignore_errors=True)
            raise
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser("plan", help="print what moves out of the base app")
    show.add_argument("--apk")
    show.add_argument("--provenance", help="a build-provenance.json instead of --apk")
    write = commands.add_parser("layout", help="write the module folders")
    write.add_argument("--apk", required=True)
    write.add_argument("--output", required=True)
    write.add_argument("--delivery", choices=DELIVERIES, default="on-demand")
    arguments = parser.parse_args()
    try:
        if arguments.command == "plan":
            if bool(arguments.apk) == bool(arguments.provenance):
                parser.error("plan needs exactly one of --apk and --provenance")
            print(json.dumps(plan(read_provenance(arguments.apk, arguments.provenance)), indent=2, sort_keys=True))
        else:
            result = layout(arguments.apk, arguments.output, arguments.delivery)
            print(json.dumps({"output": arguments.output, "modules": {h: m["split"] for h, m in result["modules"].items()},
                              "moved_bytes": result["moved_bytes"], "delivery": arguments.delivery}, sort_keys=True))
    except Exception as error:
        print("Play modules failed:", error, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
