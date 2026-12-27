#!/usr/bin/env python3
"""Build the backup control app of restore_test.py (docs/TESTING.md "restore_test.py"): one activity, `allowBackup="true"`, debuggable.

    python3 lab/android-auth-lab/backup_control.py --output <control.apk>

It exists so the restore test has a positive control: the platform backup it makes of the control app must bring back the control's
planted file, which shows that the test would notice app data in a backup. Nothing here ships and nothing is downloaded: the Java and
the manifest are the two files next to this one, the tools are the SDK's and the JDK's (as lab/android-auth-lab/build.py uses them).
The APK is signed with a throwaway key made in a temporary directory.
"""
import argparse
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
SOURCE = HERE / "backup_control"
PACKAGE = "com.vokativ.phoneagent.backupcontrol"
ACTIVITY = f"{PACKAGE}/.Open"
BUILD_TOOLS, PLATFORM = "36.0.0", "android-36"  # the same SDK pieces as build.py


def run(command):
    done = subprocess.run([str(part) for part in command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if done.returncode != 0:
        raise RuntimeError(f"{pathlib.Path(str(command[0])).name} failed: {done.stdout.strip()[-400:]}")


def java_tool(name):
    home = os.environ.get("JAVA_HOME")
    path = pathlib.Path(home) / "bin" / name if home else (pathlib.Path(shutil.which(name)) if shutil.which(name) else None)
    if path is None or not path.is_file():
        raise RuntimeError(f"{name} not found: set JAVA_HOME to a JDK 17")
    return path


def build(output, sdk=None):
    """Writes the signed control APK to `output` (a pathlib.Path) and returns it."""
    sdk = pathlib.Path(sdk or os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME") or pathlib.Path.home() / "Android/Sdk").resolve()
    tools, jar = sdk / "build-tools" / BUILD_TOOLS, sdk / "platforms" / PLATFORM / "android.jar"
    for needed in (tools / "aapt2", tools / "d8", tools / "zipalign", tools / "apksigner", jar):
        if not needed.is_file():
            raise RuntimeError(f"SDK file missing: {needed}")
    output = pathlib.Path(output)
    with tempfile.TemporaryDirectory(prefix="backup-control-") as work:
        work = pathlib.Path(work)
        classes, dex = work / "classes", work / "dex"
        classes.mkdir()
        dex.mkdir()
        run([java_tool("javac"), "-encoding", "UTF-8", "-source", "8", "-target", "8", "-bootclasspath", jar, "-d", classes, SOURCE / "Open.java"])
        run([tools / "d8", "--lib", jar, "--min-api", "30", "--output", dex, *sorted(classes.rglob("*.class"))])
        run([tools / "aapt2", "link", "--manifest", SOURCE / "AndroidManifest.xml", "-I", jar, "--min-sdk-version", "30",
             "--target-sdk-version", "36", "-o", work / "resources.apk"])
        unsigned = work / "unsigned.apk"
        with zipfile.ZipFile(work / "resources.apk") as source, zipfile.ZipFile(unsigned, "w", zipfile.ZIP_DEFLATED) as target:
            for item in source.infolist():
                target.writestr(item, source.read(item.filename))
            target.write(dex / "classes.dex", "classes.dex")
        aligned, key = work / "aligned.apk", work / "control.keystore"
        run([tools / "zipalign", "-P", "16", "-f", "4", unsigned, aligned])
        run([java_tool("keytool"), "-genkeypair", "-keystore", key, "-storetype", "JKS", "-storepass", "android", "-keypass", "android",
             "-alias", "control", "-keyalg", "RSA", "-keysize", "2048", "-validity", "30", "-dname", "CN=Backup Control", "-noprompt"])
        output.parent.mkdir(parents=True, exist_ok=True)
        run([tools / "apksigner", "sign", "--ks", key, "--ks-key-alias", "control", "--ks-pass", "pass:android", "--key-pass", "pass:android",
             "--v4-signing-enabled", "false", "--out", output, aligned])
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--output", required=True, help="where to write the APK")
    parser.add_argument("--sdk", help="the Android SDK (default: ANDROID_SDK_ROOT, ANDROID_HOME, ~/Android/Sdk)")
    args = parser.parse_args(argv)
    try:
        print(build(args.output, args.sdk))
    except RuntimeError as error:
        print(f"backup_control: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
