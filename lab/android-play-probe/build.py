#!/usr/bin/env python3
"""Build the Play probe bundle (docs/PRODUCT_PACKAGING.md section 8.8): a throwaway app, a base and six feature modules, as an AAB.

No Gradle. The SDK's aapt2 (proto format), javac, d8, Zig for the fixture programs, bundletool for the bundle, jarsigner for the upload
signature. Inputs are pinned by SHA-256 and come from their official sources (PINS below); `--fetch` downloads a missing one, checks its
digest and keeps it in ~/.phone-agent-harness-cache/probes/android-play-probe/. Nothing downloaded runs except bundletool (a Google jar,
run on the workstation like the SDK tools, PRODUCT_PACKAGING.md section 8.6 point 1) and the Play libraries, which only javac and d8 read.

    python3 lab/android-play-probe/build.py --fetch                   # once: fetch the pinned inputs
    python3 lab/android-play-probe/build.py                           # OUT/probe.aab, tiny modules, for run_probe.py --mode local
    python3 lab/android-play-probe/build.py --play-sizes --name play --package <reverse-domain>.pbaprobe   # OUT/play.aab for Play

Modules (MODULES): `installtime` (install-time) and `ondemand` (on demand) carry only their fixture program; `core`, `agenta`..`agentd`
(on demand) stand in for the host core and the agents of the one-app layout (D72) and, with --play-sizes, carry incompressible padding
(assets/pad_<module>.bin) so Play's download sizes cross its 150 MB consent line the way the real modules do. Every module carries
lib/<abi>/lib<module>_exec.so for x86_64 and arm64-v8a (native/probe_exec.c), the form the host's programs ship in.

Native libraries are kept compressed and extracted (BundleConfig `uncompressNativeLibraries` off, `extractNativeLibs="true"`), the
setting section 8.6 point 4 needs. Output: ~/.phone-based-agent-probes/android-play-probe/ (probe.aab, provenance.json, the upload key).
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import uuid
import zipfile

# The probe's applicationId: ONE constant. com.example is refused by Play on purpose, so the local run cannot leak into Play; for the Play
# probe pass --package with a name under the publishing account's own domain (a Play package name is permanent and can never be reused,
# so it must not be the product's name either). Never a lab package (com.vokativ.phoneagent.*): those stay for the tablet.
PACKAGE = "com.example.pbaprobe"
BUILD_ID_ASSET = "probe-build.txt"   # in the base's assets: the app reports it, run_probe.py compares it with provenance.json
MIN_SDK, TARGET_SDK = 29, 36
HERE = Path(__file__).resolve().parent
CACHE = Path.home() / ".phone-agent-harness-cache/probes/android-play-probe"
OUT = Path.home() / ".phone-based-agent-probes/android-play-probe"
SDK = Path(os.environ.get("ANDROID_SDK_ROOT", Path.home() / "Android/Sdk"))
JDK = Path.home() / ".local/share/mise/installs/java/temurin-17"
BT = SDK / "build-tools/36.0.0"
ANDROID_JAR = SDK / "platforms/android-36/android.jar"
MAVEN = "https://dl.google.com/dl/android/maven2/"
# (file in CACHE, official URL, SHA-256, where the digest came from). Read 21 November 2026.
PINS = {
    "bundletool": ("bundletool-all-1.18.3.jar", "https://github.com/google/bundletool/releases/download/1.18.3/bundletool-all-1.18.3.jar",
                   "a099cfa1543f55593bc2ed16a70a7c67fe54b1747bb7301f37fdfd6d91028e29",
                   "GitHub release 1.18.3 of google/bundletool (15 December 2025), asset digest shown by the GitHub API; Apache-2.0"),
    "feature-delivery": ("feature-delivery-2.1.0.aar", MAVEN + "com/google/android/play/feature-delivery/2.1.0/feature-delivery-2.1.0.aar",
                         "085bd4632ccf96ceafcbfb10219ae57d604c5f680a2ea3bf860fe2b289afe5ad",
                         "Google Maven; equals the .sha256 file Google Maven serves next to it"),
    "core-common": ("core-common-2.0.3.aar", MAVEN + "com/google/android/play/core-common/2.0.3/core-common-2.0.3.aar",
                    "4303255f152c59b954919bb471d14ee5fed2df783565dea8528b08083ba7342b", "Google Maven (feature-delivery 2.1.0's POM dependency)"),
    "play-services-tasks": ("play-services-tasks-18.0.2.aar",
                            MAVEN + "com/google/android/gms/play-services-tasks/18.0.2/play-services-tasks-18.0.2.aar",
                            "03465cf53680da23d3d4a3995c0329b7f73b211d38791ecb36e591febb896664", "Google Maven (POM dependency)"),
    "play-services-basement": ("play-services-basement-18.1.0.aar",
                               MAVEN + "com/google/android/gms/play-services-basement/18.1.0/play-services-basement-18.1.0.aar",
                               "03ba15f386cf260bde72fc4010fb89a820c47d51ce63bc09297eabe6cce09bdd", "Google Maven (POM dependency)"),
}
LIBRARIES = ("feature-delivery", "core-common", "play-services-tasks", "play-services-basement")
# basement's own androidx dependencies (collection, core, fragment) are left out: the split-install path does not load them
# (run_probe.py's local run shows it); feature-delivery's androidx.activity overload of startConfirmationDialogForResult is not called.
R_PACKAGES = ("com.google.android.gms.common",)   # the library classes read com.google.android.gms.common.R$string
# module -> (delivery, MB of padding with --play-sizes). Sizes picked for the owner's three questions (section 8.8). One request for
# core + agenta + agentb, where core and agenta are each over Play's 150 MB consent line and agentb is under it: one dialog for the
# request, or one per module over the line? agentc (under the line) and agentd (over it) are each "an agent added later". The
# install-time module is removable, so bundletool keeps it a split of its own (a non-removable one is merged into the base) and the
# removal trial has something to remove.
MODULES = {
    "installtime": ("install-time", 0),
    "ondemand": ("on-demand", 0),
    "core": ("on-demand", 160),
    "agenta": ("on-demand", 160),
    "agentb": ("on-demand", 55),
    "agentc": ("on-demand", 55),
    "agentd": ("on-demand", 160),
}
ABIS = {"x86_64": "x86_64", "arm64-v8a": "aarch64"}
TITLES = {"installtime": "Probe install-time", "ondemand": "Probe on-demand", "core": "Probe host core",
          "agenta": "Probe agent A", "agentb": "Probe agent B", "agentc": "Probe agent C", "agentd": "Probe agent D"}
BUNDLE_CONFIG = {
    "optimizations": {
        # Keep native libraries compressed in the APKs and extracted at install (section 8.6 point 4): the programs must land in
        # nativeLibraryDir, the one place Android lets an app execve a file from.
        "uncompressNativeLibraries": {"enabled": False},
    },
}


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def env():
    return {**os.environ, "JAVA_HOME": str(JDK), "PATH": f"{JDK}/bin:{os.environ['PATH']}"}


def run(command, **kwargs):
    print("+", " ".join(str(part) for part in command), flush=True)
    return subprocess.run([str(part) for part in command], check=True, env=env(), **kwargs)


def pinned(name, fetch=False):
    filename, url, digest, _ = PINS[name]
    path = CACHE / filename
    if not path.exists():
        if not fetch:
            raise SystemExit(f"missing {path}: run with --fetch (downloads {url} and checks SHA-256 {digest})")
        CACHE.mkdir(parents=True, exist_ok=True)
        # A temporary name of its own: two first-time fetches must never write into one file, nor into the file the other has published.
        partial = path.with_suffix(path.suffix + f".{os.getpid()}.{uuid.uuid4().hex[:8]}.part")
        try:
            with urllib.request.urlopen(url, timeout=120) as response, open(partial, "wb") as out:
                shutil.copyfileobj(response, out)
            if sha256(partial) != digest:
                raise SystemExit(f"{url}: SHA-256 differs from the pin; nothing kept")
            partial.rename(path)
        finally:
            partial.unlink(missing_ok=True)
    if sha256(path) != digest:
        raise SystemExit(f"{path}: SHA-256 differs from the pin {digest}")
    return path


def base_manifest(package):
    return f"""<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android" xmlns:dist="http://schemas.android.com/apk/distribution"
    package="{package}">
    <application android:name="com.google.android.play.core.splitcompat.SplitCompatApplication" android:label="PBA Play probe"
        android:allowBackup="false" android:extractNativeLibs="true">
        <activity android:name="lab.pbaprobe.ProbeActivity" android:exported="true" android:launchMode="singleTask"
            android:configChanges="orientation|screenSize|smallestScreenSize|screenLayout|keyboard|keyboardHidden|uiMode|density">
            <intent-filter>
                <action android:name="android.intent.action.MAIN"/>
                <category android:name="android.intent.category.LAUNCHER"/>
            </intent-filter>
        </activity>
        <!-- Commands (module requests, removal) only through this alias: adb shell holds DUMP; an app installed normally cannot get it. -->
        <activity-alias android:name="lab.pbaprobe.Driver" android:targetActivity="lab.pbaprobe.ProbeActivity" android:exported="true"
            android:permission="android.permission.DUMP"/>
        <!-- From core-common's manifest: Play's confirmation dialog runs in this activity. -->
        <activity android:name="com.google.android.play.core.common.PlayCoreDialogWrapperActivity" android:exported="false"
            android:stateNotNeeded="true" android:theme="@style/Theme.PlayCore.Transparent"/>
        <!-- From play-services-basement's manifest. -->
        <meta-data android:name="com.google.android.gms.version" android:value="@integer/google_play_services_version"/>
    </application>
</manifest>
"""


def module_manifest(package, module):
    delivery, _ = MODULES[module]
    fusing = "true" if delivery == "install-time" else "false"
    removable = '<dist:removable dist:value="true"/>' if delivery == "install-time" else ""
    return f"""<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android" xmlns:dist="http://schemas.android.com/apk/distribution"
    package="{package}" split="{module}" android:isFeatureSplit="true">
    <dist:module dist:title="@string/module_title_{module}">
        <dist:delivery><dist:{delivery}>{removable}</dist:{delivery}></dist:delivery>
        <dist:fusing dist:include="{fusing}"/>
    </dist:module>
    <application android:hasCode="false" android:extractNativeLibs="true"/>
</manifest>
"""


def strings_xml():
    items = "".join(f'    <string name="module_title_{name}">{title}</string>\n' for name, title in TITLES.items())
    return f'<?xml version="1.0" encoding="utf-8"?>\n<resources>\n{items}</resources>\n'


def padding(module, megabytes):
    """Incompressible, reproducible bytes (seeded by the module name), so Play's compressed size is about the raw size."""
    return random.Random("pbaprobe-" + module).randbytes(megabytes * 1000 * 1000)


def pad_path(module):
    """One asset path per module: without isolated splits bundletool refuses the same path with different bytes in two modules."""
    return f"assets/pad_{module}.bin"


def zig_program(module, abi, out):
    run(["mise", "exec", "zig@0.15", "--", "zig", "cc", "-target", f"{ABIS[abi]}-linux-none", "-ffreestanding", "-nostdlib", "-fPIE",
         "-static-pie", "-O2", f'-DPROBE_NAME="{module}"', "-Wl,-z,max-page-size=16384", "-Wl,--build-id=none",
         "-Wl,--hash-style=both", "-s", "-o", out, HERE / "native/probe_exec.c"], stderr=subprocess.DEVNULL)


def upload_key(out):
    """A throwaway upload key for this probe only (kept in OUT, outside the repo). Play App Signing keeps the real app key."""
    keystore, password_file = out / "upload.keystore", out / "upload.pass"
    if not keystore.exists():
        password_file.write_text(os.urandom(18).hex())
        password_file.chmod(0o600)
        run([JDK / "bin/keytool", "-genkeypair", "-keystore", keystore, "-storetype", "PKCS12", "-storepass:file", password_file,
             "-alias", "upload", "-keyalg", "RSA", "-keysize", "3072", "-validity", "10000", "-dname", "CN=PBA Play probe upload"])
    return keystore, password_file


def build(arguments):
    os.umask(0o077)
    package = arguments.package
    # Every build gets its own versionCode and a random build id, so a run can tell this build from an older upload of the same package.
    # The code is minutes since 1970, but never lower than the last one handed out + 1 (kept in OUT/version-code.txt), so two builds in
    # the same minute still differ (the internal testing track refuses a reused code); far under Play's 2,100,000,000 cap.
    OUT.mkdir(parents=True, exist_ok=True, mode=0o700)
    allocator = OUT / "version-code.txt"
    last = int(allocator.read_text()) if allocator.exists() else 0
    version_code = max(int(time.time()) // 60, last + 1)
    allocator.write_text(f"{version_code}\n")
    build_id = uuid.uuid4().hex
    for tool in (BT / "aapt2", BT / "d8", ANDROID_JAR, JDK / "bin/javac", JDK / "bin/jarsigner"):
        if not tool.exists():
            raise SystemExit(f"missing {tool}")
    inputs = {name: pinned(name, arguments.fetch) for name in PINS}
    OUT.mkdir(parents=True, exist_ok=True, mode=0o700)
    work = OUT / "work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()

    # Libraries: classes.jar for javac and d8, res/ for aapt2.
    jars, resource_dirs = [], []
    for name in LIBRARIES:
        target = work / "aar" / name
        with zipfile.ZipFile(inputs[name]) as archive:
            archive.extractall(target)
        jars.append(target / "classes.jar")
        if (target / "res").is_dir():
            resource_dirs.append(target / "res")
    own_res = work / "res"
    (own_res / "values").mkdir(parents=True)
    (own_res / "values/strings.xml").write_text(strings_xml())
    flats = []
    for index, directory in enumerate([own_res, *resource_dirs]):
        flat = work / f"res-{index}.zip"
        run([BT / "aapt2", "compile", "--dir", directory, "-o", flat])
        flats.append(flat)

    (work / "AndroidManifest.xml").write_text(base_manifest(package))
    common = [BT / "aapt2", "link", "-I", ANDROID_JAR, "--manifest", work / "AndroidManifest.xml", "--min-sdk-version", MIN_SDK,
              "--target-sdk-version", TARGET_SDK, "--version-code", version_code, "--version-name", f"probe-{version_code}",
              "--auto-add-overlay"]
    flat_args = [part for flat in flats for part in ("-R", flat)]
    gen = work / "gen"
    run([*common, *flat_args, "--java", gen, "--extra-packages", ":".join(R_PACKAGES), "--emit-ids", work / "ids.txt",
         "-o", work / "base-binary.apk"])
    run([*common, *flat_args, "--proto-format", "--stable-ids", work / "ids.txt", "-o", work / "base-proto.apk"])

    classes = work / "classes"
    classpath = os.pathsep.join(str(jar) for jar in jars)
    sources = [*sorted((HERE / "src").rglob("*.java")), *sorted(gen.rglob("*.java"))]
    run([JDK / "bin/javac", "--release", "11", "-nowarn", "-classpath", f"{ANDROID_JAR}{os.pathsep}{classpath}", "-d", classes, *sources])
    dex = work / "dex"
    dex.mkdir()
    run([BT / "d8", "--release", "--min-api", MIN_SDK, "--lib", ANDROID_JAR, "--output", dex,
         *sorted(classes.rglob("*.class")), *jars], stdout=subprocess.DEVNULL)

    modules_zips = [work / "base.zip"]
    with zipfile.ZipFile(work / "base-proto.apk") as proto, zipfile.ZipFile(work / "base.zip", "w", zipfile.ZIP_DEFLATED) as out:
        for item in proto.infolist():
            name = "manifest/AndroidManifest.xml" if item.filename == "AndroidManifest.xml" else item.filename
            out.writestr(name, proto.read(item))
        for path in sorted(dex.glob("*.dex")):
            out.write(path, "dex/" + path.name)
        out.writestr("assets/" + BUILD_ID_ASSET, build_id)

    programs = {}
    for module, (_, pad_mb) in MODULES.items():
        manifest = work / f"{module}.xml"
        manifest.write_text(module_manifest(package, module))
        run([BT / "aapt2", "link", "--proto-format", "-I", ANDROID_JAR, "-I", work / "base-binary.apk", "--manifest", manifest,
             "--min-sdk-version", MIN_SDK, "--version-code", version_code, "-o", work / f"{module}-proto.apk"])
        target = work / f"{module}.zip"
        with zipfile.ZipFile(work / f"{module}-proto.apk") as proto, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out:
            for item in proto.infolist():
                name = "manifest/AndroidManifest.xml" if item.filename == "AndroidManifest.xml" else item.filename
                out.writestr(name, proto.read(item))
            for abi in ABIS:
                program = work / "programs" / abi / f"lib{module}_exec.so"
                program.parent.mkdir(parents=True, exist_ok=True)
                zig_program(module, abi, program)
                out.write(program, f"lib/{abi}/{program.name}")
                programs[f"{module}/{abi}"] = {"sha256": sha256(program), "size": program.stat().st_size}
            if arguments.play_sizes and pad_mb:
                # One path per module: without isolated splits bundletool refuses the same asset path with different bytes.
                out.writestr(zipfile.ZipInfo(pad_path(module)), padding(module, pad_mb), compress_type=zipfile.ZIP_STORED)
        modules_zips.append(target)

    config = work / "BundleConfig.json"
    config.write_text(json.dumps(BUNDLE_CONFIG, indent=2) + "\n")
    bundle = OUT / f"{arguments.name}.aab"
    bundle.unlink(missing_ok=True)
    run([JDK / "bin/java", "-jar", inputs["bundletool"], "build-bundle", "--modules=" + ",".join(str(z) for z in modules_zips),
         f"--config={config}", f"--output={bundle}"])
    keystore, password_file = upload_key(OUT)
    run([JDK / "bin/jarsigner", "-keystore", keystore, "-storepass:file", password_file, "-sigalg", "SHA256withRSA",
         "-digestalg", "SHA-256", bundle, "upload"], stdout=subprocess.DEVNULL)
    provenance = {
        "package": package, "version_code": version_code, "build_id": build_id, "min_sdk": MIN_SDK, "target_sdk": TARGET_SDK,
        "play_sizes": arguments.play_sizes,
        "modules": {name: {"delivery": delivery, "pad_mb": pad if arguments.play_sizes else 0} for name, (delivery, pad) in MODULES.items()},
        "bundle_config": BUNDLE_CONFIG,
        "inputs": {name: {"file": PINS[name][0], "url": PINS[name][1], "sha256": PINS[name][2], "provenance": PINS[name][3]}
                   for name in PINS},
        "programs": programs,
        "tools": {"build_tools": "36.0.0", "android_jar": "android-36", "zig": "0.15", "jdk": "temurin-17"},
        "output": {"file": bundle.name, "sha256": sha256(bundle), "size": bundle.stat().st_size},
        "upload_key": "upload.keystore in this directory (throwaway, this probe only; password in upload.pass)",
    }
    # Each bundle keeps its own provenance next to it (<name>.provenance.json), so a later build of another name never changes the
    # record of a bundle already handed off; run_probe.py reads the pair it is given.
    (OUT / f"{arguments.name}.provenance.json").write_text(json.dumps(provenance, indent=2, sort_keys=True) + "\n")
    shutil.rmtree(work)
    print(f"{bundle} {provenance['output']['size']} bytes sha256 {provenance['output']['sha256']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--package", default=PACKAGE, help=f"applicationId (default {PACKAGE}, which Play refuses)")
    parser.add_argument("--play-sizes", action="store_true", help="pad the stand-in modules to their Play sizes (MODULES)")
    parser.add_argument("--fetch", action="store_true", help="download missing pinned inputs from their official URLs")
    parser.add_argument("--name", default="probe", help="output name: OUT/<name>.aab and OUT/<name>.provenance.json "
                        "(use 'play' for the bundle handed to the owner)")
    arguments = parser.parse_args()
    if arguments.package.startswith("com.vokativ.phoneagent"):
        parser.error("the lab packages stay for the tablet; give the probe its own throwaway name")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", arguments.name):
        parser.error("--name: letters, digits, '-' and '_' only")
    build(arguments)


if __name__ == "__main__":
    sys.exit(main())
