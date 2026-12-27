#!/usr/bin/env python3
"""The Android App Bundle (AAB) of the real app: what `build.py --bundle` adds after the APK (issue #44; docs/PRODUCT_PACKAGING.md section 8).

One app, D72: the **base** module is today's app (manifest, dex, every asset); the harness and toolset *native files* (every
lib/arm64-v8a/*.so of the APK) move into feature modules. Nothing else changes: no Play Feature Delivery library, no module-request
code, no app behaviour change. The APK build is untouched; this file reads the finished APK and its recorded provenance and never
writes to the APK.

Modules (MODULES, in the order of the report): `host_core` (the toolset, Node, the shared runtime: musl loader, shims, ptyrun),
`harness_codex`, `harness_claude`, `harness_agy` (Antigravity), `harness_vibe` (the Mistral Vibe runtime, every libvibe_* file; the
split name equals play_modules.py's). Pi has no native file (its runtime is the asset pi-runtime.zip), so it has no module here.
Every module is **install-time and removable** (`dist:fusing include="true"`, `dist:removable`):
- install-time because nothing in the app asks Play for a module yet (that code waits for the Play probe, section 8.8): an on-demand
  module would simply be missing, and `bundletool build-apks --mode=universal` includes only fusing modules, so the universal APK
  equals today's one-APK app;
- removable so that bundletool keeps each module a split of its own (a non-removable install-time module is merged into the base,
  which would hide the per-module sizes and, in Play, may count against the 500 MB base cap, section 8.8).
The module manifests carry the base's versionCode and minSdk (bundletool refuses a mismatch), `hasCode=false`, `extractNativeLibs=true`.

The assets stay in the base for now: `tools-tree.zip`, `acp-runtime.zip` and `pi-runtime.zip` (about 77 MB of the base) belong to
the host and the Pi agent in the final layout (section 8.4), but moving them needs SplitCompat and app code that reads them from
there, which is app behaviour. The report says so (`base` counts them).

BundleConfig: native libraries stay compressed and extracted (`uncompressNativeLibraries` off, the setting section 8.6 point 4 needs:
the programs must land in nativeLibraryDir), the already compressed art and archives are stored.

Inputs are pinned like the probe's: bundletool 1.18.3 from lab/android-play-probe/build.py (SHA-256 checked; it runs on the workstation
like the SDK tools, section 8.6 point 1). The bundle is signed with the lab key (`jarsigner`), which is NOT an upload key (section 8.6 point 5):
`--bundle` does not combine with `--release`.
"""
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import play_modules as pm

ABI = pm.ABI
# `build.py --bundle` needs this much more free disk than the APK build alone (GiB): while it runs the APK, its staging tree, the stored
# module ZIPs, two bundles and a split set exist together (about 9 GiB for the 22 November 2026 payload; the peak was not measured).
EXTRA_FREE_GIB = 12
CHUNK = 1 << 20
LIB_PREFIX = f"lib/{ABI}/"
# The device the sizes are computed for: an arm64 phone with a common density, English, Android 14 (get-size needs a spec).
DEVICE_SPEC = {"supportedAbis": [ABI], "supportedLocales": ["en"], "screenDensity": 420, "sdkVersion": 34}
BASE = "base"
# split -> (title shown by Play, rule: the exact file names, or a name prefix). `host_core` takes every native file that no harness claims.
MODULES = {
    "host_core": {"title": "Host core", "files": (), "prefix": None},
    "harness_codex": {"title": "Codex", "files": ("libcodex_exec.so", "libcodex_code_mode_host_exec.so"), "prefix": None},
    "harness_claude": {"title": "Claude Code", "files": ("libclaude_exec.so",), "prefix": None},
    "harness_agy": {"title": "Antigravity", "files": ("libagy_exec.so",), "prefix": None},
    "harness_vibe": {"title": "Mistral Vibe", "files": (), "prefix": pm.MODULES["vibe"]["prefix"]},
}
CORE = "host_core"
# The Google Play app (build.py --play): the same modules plus Pi's, all on demand. The large archives leave the base and travel as files of the
# library folder (archive_file, the same rule as HarnessEnv.archiveFile), as Mistral Vibe's runtime already does, so the app needs no second way to read a module.
# The split names must equal AgentParts.java (tests/test_agent_parts.py).
PLAY_MODULES = {**MODULES, "harness_pi": {"title": "Pi", "files": (), "prefix": None}}
PLAY_ARCHIVES = {"tools-tree.zip": CORE, "acp-runtime.zip": CORE, "pi-runtime.zip": "harness_pi"}
SIZES_ASSET = "play-modules.json"   # in the base: what AgentsActivity shows before the download
BUNDLE_CONFIG = {
    "optimizations": {"uncompressNativeLibraries": {"enabled": False}},
    "compression": {"uncompressedGlob": ["assets/**/*.webp", "assets/*.zip"]},
}


class Signer:
    """Who signs the bundle: the password goes to jarsigner through the environment variable `variable`, never on its command line."""

    def __init__(self, keystore, alias, variable, password):
        self.keystore, self.alias, self.variable, self.password = Path(keystore).resolve(), alias, variable, password


def lab_signer(key):
    return Signer(key, "auth-lab", "PBA_LAB_STORE_PASSWORD", "android")


class Play:
    """What only the Google Play bundle needs: the delivery library's resource folders and the resource ids its compiled code has."""

    def __init__(self, resources, ids):
        self.resources, self.ids = [Path(r).resolve() for r in resources], Path(ids).resolve()


def archive_file(asset):
    """The name of a large archive in the library folder (HarnessEnv.archiveFile)."""
    return "libpba_" + re.sub("[^a-z0-9]+", "_", asset) + ".so"


def archive_records(provenance, tools_map):
    """asset name -> SHA-256, from the build's own records."""
    return {"tools-tree.zip": tools_map["tree_zip_sha256"], "acp-runtime.zip": provenance["acp_runtime"]["zip"]["sha256"],
            "pi-runtime.zip": provenance["pi_runtime"]["zip"]["sha256"]}


def deflated_size(stream):
    """The size of the stream's bytes as an APK stores them (deflate, level 6): the estimate the download screen shows."""
    packer, size = zlib.compressobj(6, zlib.DEFLATED, -15), 0
    for block in iter(lambda: stream.read(CHUNK), b""):
        size += len(packer.compress(block))
    return size + len(packer.flush())


def module_of(name):
    """The module that holds the native file `name` (a file name under lib/arm64-v8a/)."""
    owners = [split for split, spec in MODULES.items()
              if name in spec["files"] or (spec["prefix"] and name.startswith(spec["prefix"]))]
    if len(owners) > 1:
        raise ValueError(f"{name} is claimed by {' and '.join(owners)}")
    return owners[0] if owners else CORE


def check_spec():
    """The table must be well formed: split names bundletool accepts, no harness file name claimed twice."""
    seen = {}
    for split, spec in MODULES.items():
        if not pm.SPLIT.fullmatch(split):
            raise ValueError(f"bad split name {split!r}")
        for name in spec["files"]:
            if not pm.FILE.fullmatch(name) or name in seen:
                raise ValueError(f"{name}: bad or repeated file name ({seen.get(name)} and {split})")
            seen[name] = split
    for split, spec in MODULES.items():
        if spec["prefix"] and any(n.startswith(spec["prefix"]) for other, o in MODULES.items() if other != split for n in o["files"]):
            raise ValueError(f"{split}: prefix {spec['prefix']} also matches another module's file")


def native_records(provenance):
    """name -> {sha256, size} for every native file the build recorded: native_map (harnesses, runtime, shims) and the toolset's files.
    The build removes from native_map any name the toolset provides, so a name in both lists is an error."""
    records = {}
    for item in provenance.get("native_map", []):
        name = item["extracted_filename"]
        if item["apk_entry"] != LIB_PREFIX + name:
            raise ValueError(f"native_map: {name} is recorded at {item['apk_entry']}")
        _put(records, name, item)
    for item in provenance.get("toolset", {}).get("native", []):
        _put(records, item["apk_name"], item)
    return records


def _put(records, name, item):
    if name in records:
        raise ValueError(f"the build records {name} twice")
    if not re.fullmatch(r"[0-9a-f]{64}", item.get("sha256", "")) or not isinstance(item.get("size"), int):
        raise ValueError(f"{name}: no SHA-256 and size in the build's record")
    records[name] = {"sha256": item["sha256"], "size": item["size"]}


def plan(provenance, apk_native_names):
    """{split: {name: record}} for every native file, each in exactly one module. `apk_native_names` is what the APK really holds under
    lib/arm64-v8a/: it must equal the build's record, so no file is missing from the bundle and none is added unrecorded."""
    check_spec()
    records = native_records(provenance)
    names = list(apk_native_names)
    if len(names) != len(set(names)):
        raise ValueError("the APK holds a native file twice")
    if set(names) != set(records):
        only_apk, only_record = sorted(set(names) - set(records)), sorted(set(records) - set(names))
        raise ValueError(f"the APK's native files differ from the build's record: only in the APK {only_apk[:5]}, only in the record {only_record[:5]}")
    modules = {split: {} for split in MODULES}
    for name in sorted(records):
        modules[module_of(name)][name] = records[name]
    for split in MODULES:
        if not modules[split]:
            raise ValueError(f"module {split} would be empty (a harness missing from this build?)")
    if sum(len(files) for files in modules.values()) != len(records):
        raise ValueError("a native file is not in exactly one module")
    return modules


def classify(entry):
    """Where an APK entry goes in the bundle: 'native' (a feature module), 'dex', 'asset' (base), 'skip' (rebuilt or signature), or
    ValueError for anything else, so a new kind of file is never dropped silently."""
    if entry.endswith("/"):
        return "skip"
    if entry.startswith(LIB_PREFIX) and "/" not in entry[len(LIB_PREFIX):]:
        return "native"
    if entry.startswith("lib/"):
        raise ValueError(f"{entry}: native file for another ABI or in a subfolder")
    if re.fullmatch(r"classes[0-9]*\.dex", entry):
        return "dex"
    if entry.startswith("assets/"):
        return "asset"
    if entry in ("AndroidManifest.xml", "resources.arsc") or entry.startswith("META-INF/"):
        return "skip"
    if re.fullmatch(r"res/(drawable|mipmap)[a-z0-9-]*/[^/]+", entry):   # the launcher icon (res/, docs/APP_ICON.md); the bundle's base module has it from its own link
        return "skip"
    raise ValueError(f"{entry}: no place for it in the bundle")


def module_manifest(package, split, version_code, min_sdk, delivery="install-time"):
    """The module's manifest text. "install-time" (removable, fused into the universal APK) is the shipped one; "on-demand" only builds
    the sizing bundle (size_report), whose modules `get-size --modules` can then count one by one."""
    if delivery == "install-time":
        mode, fusing = '<dist:install-time><dist:removable dist:value="true"/></dist:install-time>', "true"
    elif delivery == "on-demand":
        mode, fusing = "<dist:on-demand/>", "false"
    else:
        raise ValueError("delivery must be install-time or on-demand")
    return f"""<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android" xmlns:dist="http://schemas.android.com/apk/distribution"
    package="{package}" split="{split}" android:versionCode="{int(version_code)}" android:isFeatureSplit="true">
    <uses-sdk android:minSdkVersion="{int(min_sdk)}"/>
    <dist:module dist:title="@string/{pm.string_name(split)}">
        <dist:delivery>{mode}</dist:delivery>
        <dist:fusing dist:include="{fusing}"/>
    </dist:module>
    <application android:hasCode="false" android:extractNativeLibs="true"/>
</manifest>
"""


def strings_xml(modules=None):
    items = "".join(f'    <string name="{pm.string_name(split)}">{spec["title"]}</string>\n' for split, spec in (modules or MODULES).items())
    return f'<?xml version="1.0" encoding="utf-8"?>\n<resources>\n{items}</resources>\n'


def parse_size(output):
    """The (min, max) of `bundletool get-size total`'s CSV ("MIN,MAX" then the numbers)."""
    lines = [line.strip() for line in output.strip().splitlines() if line.strip()]
    if len(lines) != 2 or lines[0] != "MIN,MAX":
        raise ValueError("unexpected get-size output: " + output[:200])
    low, high = (int(part) for part in lines[1].split(","))
    return {"min": low, "max": high}


def _copy_checked(source, target, sha256, size):
    """Stream `source` into `target`, hashing; ValueError if size or SHA-256 differ from the build's record."""
    digest, count = hashlib.sha256(), 0
    for block in iter(lambda: source.read(CHUNK), b""):
        digest.update(block)
        count += len(block)
        target.write(block)
    if count != size or digest.hexdigest() != sha256:
        raise ValueError(f"{getattr(source, 'name', '?')}: size {count} / SHA-256 differ from the build's record")


def _tool_env(java):
    """A minimal environment for the JDK tools. LC_ALL is set to a UTF-8 locale: with the C locale Java opens file names as ASCII, so a build
    output path such as /mnt/Builds/café would fail inside bundletool."""
    java = Path(java)
    return {"JAVA_HOME": str(java.parent.parent), "PATH": f"{java.parent}:/usr/bin:/bin", "LC_ALL": "C.UTF-8"}


def _run(command, **kwargs):
    """Run one tool. The trace and the tool's own output go to stderr, so a caller that reads the build's single JSON result line from stdout
    (lab/tests/test_builders.py does) still finds it; a caller that captures stdout asks for it."""
    print("+", " ".join(str(part) for part in command), file=sys.stderr, flush=True)
    if "stdout" not in kwargs and not kwargs.get("capture_output"):
        kwargs["stdout"] = sys.stderr
    return subprocess.run([str(part) for part in command], check=True, **kwargs)


def _probe():
    spec = importlib.util.spec_from_file_location("play_probe_build", Path(__file__).resolve().parent.parent / "android-play-probe" / "build.py")
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    return probe


def bundletool_jar(fetch=False, probe=None):
    """The pinned bundletool jar (SHA-256 checked) from the Play probe's build.py, which owns the pin and its cache folder.
    `build.py --bundle` calls this before it builds anything, so a missing jar costs no APK build.
    `probe` is an already loaded probe module (each `_probe()` call loads a new one, and so a new pin)."""
    try:
        return (probe or _probe()).pinned("bundletool", fetch)
    except SystemExit as error:   # the probe's own message names the file and the pin
        raise ValueError(f"{error} -- stage it with: python3 lab/android-auth-lab/bundle.py --fetch-bundletool") from error


def private_bundletool(work):
    """<work>/bundletool.jar: the bytes of the shared cache's jar, read once, checked against the pin, and written to the build's own folder.
    Every bundletool command runs this copy, so nothing another process does to the shared file after the check can reach the JVM.
    Returns (the copy, the pinned file name): the name is read from the same pin entry the digest came from, and the report names it."""
    probe = _probe()   # one load, one pin: the cache lookup, the digest and the reported name all come from it
    path = bundletool_jar(probe=probe)
    name, _, digest, _ = probe.PINS["bundletool"]
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"{path}: SHA-256 differs from the pin {digest}")
    copy = Path(work) / "bundletool.jar"
    copy.write_bytes(data)
    copy.chmod(0o400)
    return copy, name


def entry_kinds(entries):
    """{entry: kind} for every APK entry (classify), refusing an entry that occurs twice: a dictionary over the ZIP's inventory would
    silently keep the last of two entries of one name."""
    if len(entries) != len(set(entries)):
        raise ValueError("the APK holds an entry twice: " + ", ".join(sorted(n for n in set(entries) if entries.count(n) > 1)[:5]))
    return {name: classify(name) for name in entries}


def build_bundle(apk, run, scratch, manifest_file, version_args, tools, android_jar, signer, package, app_res=None, play=None, check=None):
    """Make <run>/auth-lab.aab and <run>/bundle-report.json from the finished lab APK. `scratch` is a directory the caller owns and cleans
    (build.py passes the run's staging/, which BuildRun removes with its mount-safe cleanup): everything temporary is made under
    <scratch>/bundle-work, which this function never deletes. `manifest_file` is the manifest snapshot the APK was linked from. `tools` = the
    build's aapt2 and java paths, `signer` who signs the bundle (Signer); `play` (Play) makes the Google Play bundle play.aab instead: on-demand modules, the archives in them; `version_args` the same `--version-code`
    arguments the APK's aapt2 got; `check` is called with the signed file before it gets its final name and raises to refuse it; `app_res` the app's res/ folder (the launcher icon), compiled with the module titles. Every path is made absolute here: bundletool runs inside the work folder."""
    apk, run = Path(apk).resolve(), Path(run).resolve()
    file_name, delivery, spec = ("play.aab", "on-demand", PLAY_MODULES) if play else ("auth-lab.aab", "install-time", MODULES)
    aapt2, java = Path(tools["aapt2"]).absolute(), Path(tools["java"]).absolute()
    manifest_file, android_jar = Path(manifest_file).resolve(), Path(android_jar).resolve()
    version_code, min_sdk = pm.read_base_manifest(apk)
    work = Path(scratch).resolve() / "bundle-work"
    work.mkdir(mode=0o700)   # fails if it exists: nothing is reused and nothing is deleted here
    tmp = work / "tmp"
    tmp.mkdir(mode=0o700)
    jar, bundletool_name = private_bundletool(work)
    # bundletool stages split APKs under java.io.tmpdir: keep them in work/, on the filesystem the free-space check covered. Passed as one
    # argument to each JVM (never through JAVA_TOOL_OPTIONS, which splits on spaces in the path).
    env = _tool_env(java)
    jvm = [java, f"-Djava.io.tmpdir={tmp}"]
    with zipfile.ZipFile(apk) as archive:
        provenance = json.loads(archive.read("assets/build-provenance.json"))
        # build.py links the APK from a snapshot of the manifest and digests that snapshot into the provenance; the bundle links the same
        # snapshot again, so the two must agree.
        recorded = provenance["play"]["manifest"]["sha256"] if play else provenance["source_inputs"]["AndroidManifest.xml"]["sha256"]
        if _sha256(manifest_file) != recorded:
            raise ValueError(f"{manifest_file} is not the manifest the APK was built from (its digest is not the one in build-provenance.json)")
        kinds = entry_kinds([info.filename for info in archive.infolist()])
        by_module = plan(provenance, [n[len(LIB_PREFIX):] for n, kind in kinds.items() if kind == "native"])
        sources = {}   # file name in a module -> the APK entry it comes from, where the two differ
        if play:
            by_module["harness_pi"] = {}
            digests = archive_records(provenance, json.loads(archive.read("assets/tools-map.json")))
            for asset, split in PLAY_ARCHIVES.items():
                entry = "assets/" + asset
                by_module[split][archive_file(asset)] = {"sha256": digests[asset], "size": archive.getinfo(entry).file_size}
                sources[archive_file(asset)] = entry
                kinds[entry] = "module"
        # Resources: titles for the modules. The binary link gives the module manifests something to resolve @string against; the
        # proto link (same ids) becomes the base module's manifest and resources.pb.
        res = work / "res/values"
        res.mkdir(parents=True)
        (res / "strings.xml").write_text(strings_xml(spec))
        if app_res:
            shutil.copytree(app_res, work / "res", dirs_exist_ok=True)
        flat = work / "strings.zip"
        _run([aapt2, "compile", "--dir", work / "res", "-o", flat])
        flats = [flat]
        for index, directory in enumerate(play.resources if play else []):
            flats.append(work / f"library-{index}.zip")
            _run([aapt2, "compile", "--dir", directory, "-o", flats[-1]])
        stable = ["--auto-add-overlay", "--stable-ids", play.ids] if play else []
        common = [aapt2, "link", "-I", android_jar, "--manifest", manifest_file, "--min-sdk-version", "30", "--target-sdk-version", "36",
                  *version_args]
        _run([*common, *stable, "--emit-ids", work / "ids.txt", "-o", work / "base-binary.apk", *flats])
        _run([*common, "--proto-format", "--stable-ids", work / "ids.txt", *(["--auto-add-overlay"] if play else []), "-o", work / "base-proto.apk", *flats])

        zips = [work / "base.zip"]
        module_zips = {}
        with zipfile.ZipFile(work / "base-proto.apk") as proto, zipfile.ZipFile(zips[0], "x", zipfile.ZIP_STORED, allowZip64=True) as out:
            for item in proto.infolist():
                out.writestr("manifest/AndroidManifest.xml" if item.filename == "AndroidManifest.xml" else item.filename, proto.read(item))
            for entry, kind in kinds.items():
                if kind in ("dex", "asset"):
                    with archive.open(entry) as source, out.open(zipfile.ZipInfo(("dex/" + entry) if kind == "dex" else entry, (1980, 1, 1, 0, 0, 0)), "w",
                                                                  force_zip64=True) as target:
                        shutil.copyfileobj(source, target, CHUNK)
            if play:
                sizes = estimated_sizes(apk, by_module, sources)
                out.writestr("assets/" + SIZES_ASSET, json.dumps({"schema": 1, "download_bytes": sizes}, sort_keys=True))
        for split, files in by_module.items():
            text = work / f"{split}.xml"
            text.write_text(module_manifest(package, split, version_code, min_sdk, delivery))
            _run([aapt2, "link", "--proto-format", "-I", android_jar, "-I", work / "base-binary.apk", "--manifest", text,
                  "--min-sdk-version", str(min_sdk), "--version-code", str(version_code), "-o", work / f"{split}-proto.apk"])
            target_zip = work / f"{split}.zip"
            with zipfile.ZipFile(work / f"{split}-proto.apk") as proto, zipfile.ZipFile(target_zip, "x", zipfile.ZIP_STORED, allowZip64=True) as out:
                for item in proto.infolist():
                    out.writestr("manifest/AndroidManifest.xml" if item.filename == "AndroidManifest.xml" else item.filename, proto.read(item))
                for name, record in files.items():
                    with archive.open(sources.get(name, LIB_PREFIX + name)) as source, out.open(zipfile.ZipInfo(LIB_PREFIX + name, (1980, 1, 1, 0, 0, 0)), "w",
                                                                             force_zip64=True) as target:
                        _copy_checked(source, target, record["sha256"], record["size"])
            zips.append(target_zip)
            module_zips[split] = target_zip

    config = work / "BundleConfig.json"
    config.write_text(json.dumps(BUNDLE_CONFIG, indent=2) + "\n")
    # Built and signed under work/ and moved into the run folder only when everything has succeeded: a failed or interrupted step
    # never leaves an unsigned or half-reported file under the final name. bundletool splits --modules on commas, so the ZIPs are
    # named relative to work/ (the run folder may be a user-chosen path with a comma in it).
    built = work / file_name
    _run([*jvm, "-jar", jar, "build-bundle", "--modules=" + ",".join(str(z.relative_to(work)) for z in zips), f"--config={config}",
          f"--output={built}"], env=env, cwd=work)
    _run([java.with_name("jarsigner"), f"-J-Djava.io.tmpdir={tmp}", "-keystore", signer.keystore, "-storepass:env", signer.variable,
          "-keypass:env", signer.variable, "-sigalg", "SHA256withRSA", "-digestalg", "SHA-256", built, signer.alias],
         env={**env, signer.variable: signer.password}, stdout=subprocess.DEVNULL)
    if check:
        check(built)   # raises: no file gets the final name
    report = size_report(jvm, jar, None if play else signer, work, zips[0], module_zips, by_module, env,
                         (aapt2, android_jar, package, version_code, min_sdk))
    report["bundle"] = {"file": file_name, "bytes": built.stat().st_size, "sha256": _sha256(built)}
    report.update({"package": package, "version_code": version_code, "min_sdk": min_sdk, "bundletool": bundletool_name,
                   "delivery": delivery,
                   "signed_with": "the lab key (not an upload key)" if signer.variable == "PBA_LAB_STORE_PASSWORD" else "the release key"})
    if play:
        report["shown_bytes"] = sizes
    # Publish last, in this order: the report, then the AAB. Both were written under work/, so a failure before here leaves neither.
    (run / "bundle-report.json").unlink(missing_ok=True)
    (run / file_name).unlink(missing_ok=True)
    (work / "bundle-report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    (work / "bundle-report.json").rename(run / "bundle-report.json")
    built.rename(run / file_name)
    return report


def estimated_sizes(apk, by_module, sources):
    """{split: download bytes}: every file of the module deflated, as bundletool and Play deliver it. Each worker opens the APK itself."""
    def one(item):
        split, name = item
        with zipfile.ZipFile(apk) as archive, archive.open(sources.get(name, LIB_PREFIX + name)) as stream:
            return split, deflated_size(stream)
    totals = dict.fromkeys(by_module, 0)
    with ThreadPoolExecutor() as pool:
        for split, size in pool.map(one, [(split, name) for split, files in by_module.items() for name in files]):
            totals[split] += size
    return totals


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def _size(java, jar, apks, spec, modules, env):
    command = [*java, "-jar", jar, "get-size", "total", f"--apks={apks}", f"--device-spec={spec}"]
    if modules:
        command.append("--modules=" + ",".join(modules))
    result = _run(command, env=env, capture_output=True, text=True)
    return parse_size(result.stdout)


def _on_demand_zip(source, target, manifest_proto):
    """A copy of a module zip whose manifest is the on-demand one; every other entry is copied as it is."""
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(target, "x", zipfile.ZIP_STORED, allowZip64=True) as out:
        for info in original.infolist():
            if info.filename == "manifest/AndroidManifest.xml":
                out.writestr(info.filename, manifest_proto)
            else:
                with original.open(info) as src, out.open(zipfile.ZipInfo(info.filename, (1980, 1, 1, 0, 0, 0)), "w", force_zip64=True) as dst:
                    shutil.copyfileobj(src, dst, CHUNK)


def size_report(java, jar, signer, work, base_zip, module_zips, by_module, env, manifest_inputs):
    """Compressed download size per module, from `bundletool get-size total` for DEVICE_SPEC. bundletool counts install-time modules
    in every answer, so the sizes come from a sizing bundle that holds the same files with every module on demand (nothing of it is kept):
    the base alone, the base plus one module, and everything. A module's download = base plus module minus base alone. Not Play's
    number (section 8.2: bundletool's estimate is similar, not identical)."""
    aapt2, android_jar, package, version_code, min_sdk = manifest_inputs
    sizing = work / "sizing"
    sizing.mkdir()
    zips = [base_zip.relative_to(work)]
    for split, source in module_zips.items():
        text = sizing / f"{split}.xml"
        text.write_text(module_manifest(package, split, version_code, min_sdk, "on-demand"))
        _run([aapt2, "link", "--proto-format", "-I", android_jar, "-I", work / "base-binary.apk", "--manifest", text,
              "--min-sdk-version", str(min_sdk), "--version-code", str(version_code), "-o", sizing / f"{split}-proto.apk"])
        with zipfile.ZipFile(sizing / f"{split}-proto.apk") as proto:
            _on_demand_zip(source, sizing / f"{split}.zip", proto.read("AndroidManifest.xml"))
        source.unlink()   # the shipped module's copy is no longer needed: keeps the peak at one set of module ZIPs plus one
        zips.append((sizing / f"{split}.zip").relative_to(work))
    config = sizing / "BundleConfig.json"
    config.write_text(json.dumps(BUNDLE_CONFIG))
    bundle = sizing / "sizing.aab"
    _run([*java, "-jar", jar, "build-bundle", "--modules=" + ",".join(str(z) for z in zips), f"--config={config}", f"--output={bundle}"],
         env=env, cwd=work)
    spec = work / "device-spec.json"
    spec.write_text(json.dumps(DEVICE_SPEC))
    apks = sizing / "sizing.apks"
    _run([*java, "-jar", jar, "build-apks", f"--bundle={bundle}", f"--output={apks}", "--mode=default", f"--device-spec={spec}",
          f"--aapt2={aapt2}", *([f"--ks={signer.keystore}", "--ks-pass=pass:android", "--ks-key-alias=auth-lab", "--key-pass=pass:android"] if signer else [])],
         env=env, stdout=subprocess.DEVNULL)
    base = _size(java, jar, apks, spec, [BASE], env)
    modules = {}
    for split, files in by_module.items():
        with_module = _size(java, jar, apks, spec, [BASE, split], env)
        modules[split] = {"files": len(files), "raw_bytes": sum(f["size"] for f in files.values()),
                          "download_bytes": {"min": with_module["min"] - base["min"], "max": with_module["max"] - base["max"]}}
    everything = _size(java, jar, apks, spec, [BASE, *by_module], env)
    return {"device_spec": DEVICE_SPEC, "base_download_bytes": base, "total_download_bytes": everything, "modules": modules}


def main():
    """`python3 lab/android-auth-lab/bundle.py --fetch-bundletool`: stage the pinned bundletool jar for `build.py --bundle` (the Play probe's
    cache and pin; the download is checked against its SHA-256 and kept only if it matches)."""
    import argparse
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("--fetch-bundletool", action="store_true", required=True)
    parser.parse_args()
    print(bundletool_jar(fetch=True))


if __name__ == "__main__":
    main()
