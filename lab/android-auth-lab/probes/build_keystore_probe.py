#!/usr/bin/env python3
"""Build the keystore probe helper (probe 1) into a dex-in-jar that app_process can run.

Source: probes/KeystoreProbe.java (no android.* import). Output, in --output (default
~/.phone-based-agent-android-lab-auth/keystore-probe/): keystore-probe.jar (a zip holding classes.dex, fixed entry
timestamps so the jar hash repeats) and keystore-probe-provenance.json (hashes, tool paths and versions; no secrets).
Nothing is downloaded and nothing is installed or run on a device.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

LAB = Path(__file__).resolve().parent.parent
SOURCE = Path(__file__).resolve().parent / "KeystoreProbe.java"
DEFAULT_OUTPUT = Path.home() / ".phone-based-agent-android-lab-auth" / "keystore-probe"
JAR_NAME = "keystore-probe.jar"
PROVENANCE_NAME = "keystore-probe-provenance.json"
MIN_API = "30"

# Same helper module build.py loads (SDK, JDK and private-output handling); its build is never run here.
_spec = importlib.util.spec_from_file_location("pi_node_build", LAB.parent / "android-pi-node-probe" / "build.py")
h = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(h)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def tool_version(command):
    completed = subprocess.run([str(value) for value in command], capture_output=True, text=True)
    return (completed.stdout + completed.stderr).strip()


def run(command):
    subprocess.run([str(value) for value in command], check=True, capture_output=True, text=True)


def build(arguments):
    os.umask(0o077)
    sdk = h.sdk_directory(arguments.sdk)
    android_jar = h.require_file(sdk / "platforms/android-36/android.jar", "SDK 36 android.jar")
    tool_dir = sdk / "build-tools/36.0.0"
    d8 = h.require_file(tool_dir / "d8", "SDK d8")
    javac = h.java_tool("javac")
    # The source is read once; these exact bytes are compiled and hashed.
    source_bytes = h.require_file(SOURCE, "KeystoreProbe.java").read_bytes()
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    output = h.private_output(arguments.output or DEFAULT_OUTPUT)
    jar, manifest = output / JAR_NAME, output / PROVENANCE_NAME
    jar_temp = output / (".%s.%d.tmp" % (JAR_NAME, os.getpid()))
    manifest_temp = output / (".%s.%d.tmp" % (PROVENANCE_NAME, os.getpid()))

    try:
        with tempfile.TemporaryDirectory(prefix="keystore-probe-", dir=output) as scratch:
            scratch = Path(scratch)
            snapshot = scratch / "src" / "com" / "vokativ" / "phoneagent" / "probe" / "KeystoreProbe.java"
            snapshot.parent.mkdir(parents=True)
            snapshot.write_bytes(source_bytes)
            classes, dex = scratch / "classes", scratch / "dex"
            classes.mkdir()
            dex.mkdir()
            # The helper needs no Android class; the bootclasspath stays for parity with the app build.
            run([javac, "-source", "8", "-target", "8", "-Xlint:-options", "-encoding", "UTF-8", "-bootclasspath", android_jar,
                 "-d", classes, snapshot])
            class_files = sorted(classes.rglob("*.class"))
            if not class_files:
                raise ValueError("javac produced no class files")
            run([d8, "--min-api", MIN_API, "--lib", android_jar, "--output", dex, *class_files])
            dex_file = dex / "classes.dex"
            if not dex_file.is_file():
                raise ValueError("d8 produced no classes.dex")
            dex_bytes = dex_file.read_bytes()

            info = zipfile.ZipInfo("classes.dex", date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o644 << 16
            with zipfile.ZipFile(jar_temp, "w") as archive:
                archive.writestr(info, dex_bytes)
        jar_bytes = jar_temp.read_bytes()
        jar_sha = hashlib.sha256(jar_bytes).hexdigest()

        provenance = {
            "name": "keystore-probe-1",
            "jar_sha256": jar_sha,
            "source_sha256": source_sha,
            "source": {"path": "lab/android-auth-lab/probes/KeystoreProbe.java", "sha256": source_sha},
            "jar": {"file": JAR_NAME, "sha256": jar_sha, "bytes": len(jar_bytes)},
            "dex": {"entry": "classes.dex", "sha256": hashlib.sha256(dex_bytes).hexdigest()},
            "tools": {
                "javac": {"path": str(javac), "version": tool_version([javac, "-version"])},
                "d8": {"path": str(d8), "version": tool_version([d8, "--version"])},
                "android_jar": {"path": str(android_jar), "sha256": sha256(android_jar)},
                "sdk": str(sdk),
            },
            "javac_flags": ["-source", "8", "-target", "8", "-bootclasspath", "android.jar"],
            "d8_flags": ["--min-api", MIN_API],
            "zip_entry_time": "1980-01-01T00:00:00",
        }
        manifest_temp.write_text(json.dumps(provenance, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(jar_temp, jar)
        os.replace(manifest_temp, manifest)  # the provenance lands last
    finally:
        for leftover in (jar_temp, manifest_temp):
            leftover.unlink(missing_ok=True)
    print(json.dumps({"jar": str(jar), "jar_sha256": jar_sha, "source_sha256": source_sha, "provenance": str(manifest)}, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", help="Android SDK directory (default: ANDROID_SDK_ROOT, ANDROID_HOME or ~/Android/Sdk)")
    parser.add_argument("--output", help="output directory, default " + str(DEFAULT_OUTPUT))
    build(parser.parse_args())


if __name__ == "__main__":
    main()
