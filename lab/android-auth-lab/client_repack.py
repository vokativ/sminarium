#!/usr/bin/env python3
"""Make a payload-stripped copy of an auth lab APK for the phone (client) role on an emulator (docs/TESTING.md "client_repack.py").

    python3 lab/android-auth-lab/client_repack.py --apk <auth-lab.apk> --output <client-only.apk>
    adb -s emulator-5554 install -r <client-only.apk>

The copy keeps classes.dex, the manifest, the resources and the small assets; it leaves out everything under lib/ (the natives of the
harnesses and the toolset) and the two big assets (tools-tree.zip, pi-runtime.zip). It is meant for the phone role only. The host
code is still in it (the activities and the job server are Java), so it is not a disabled host: nothing in it can run a harness, and
nobody should use it as one. It is signed with --keystore, which must be the key the SOURCE build was signed with (each lab build
output directory has its own key; the script checks that the copy's signer equals the source's and refuses otherwise), so it replaces
an install of the same lab build. resources.arsc is stored uncompressed and the zip is 16 KB aligned, as Android 11+ requires.
The output is written beside its destination and moved into place only after signing and the signer check passed, so a failure leaves
an earlier output untouched. `--min-sdk 29` (emulator copies only) rewrites the manifest's minSdkVersion so the copy installs on an Android 10 emulator. --output may not be the source APK or the keystore. Prints the output's sha256.

The keystore password (default "android", the lab key's) goes to apksigner through the environment, not its command line.
"""
import argparse
import hashlib
import os
import re
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

DROPPED_ASSETS = ("assets/tools-tree.zip", "assets/pi-runtime.zip", "assets/acp-runtime.zip")
VERSION = re.compile(r"^\d+(\.\d+)*$")
PASSWORD_VARIABLE = "CLIENT_REPACK_KEYSTORE_PASSWORD"


def keeps(name):
    """Whether an APK entry goes into the client-only copy (the old signature is dropped: the copy is signed again)."""
    return not (name.startswith("lib/") or name.startswith("META-INF/") or name in DROPPED_ASSETS)


def strip(source, target, min_sdk=None):
    """Copy the kept entries of `source` to the zip `target`, all stored (uncompressed)."""
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(target, "w", zipfile.ZIP_STORED) as out:
        for info in original.infolist():
            if keeps(info.filename) and not info.is_dir():
                entry = zipfile.ZipInfo(info.filename, (1980, 1, 1, 0, 0, 0))
                entry.compress_type = zipfile.ZIP_STORED
                if min_sdk is not None and info.filename == "AndroidManifest.xml":
                    out.writestr(entry, patch_min_sdk(original.read(info), min_sdk))
                    continue
                with original.open(info) as src, out.open(entry, "w") as dst:
                    while chunk := src.read(1 << 20):
                        dst.write(chunk)


MIN_SDK_ATTRIBUTE = 0x0101020C  # android:minSdkVersion


def patch_min_sdk(manifest, value):
    """The binary manifest `manifest` with android:minSdkVersion set to `value`. The attribute is found by its resource id in the
    manifest's resource map, then by its encoded entry (an integer attribute with no raw string); anything but exactly one match is refused."""
    position, index = 8, None
    while position + 8 <= len(manifest):
        kind, _, size = struct.unpack_from("<HHI", manifest, position)
        if kind == 0x0180:
            ids = struct.unpack_from(f"<{(size - 8) // 4}I", manifest, position + 8)
            index = ids.index(MIN_SDK_ATTRIBUTE) if MIN_SDK_ATTRIBUTE in ids else None
            break
        position += max(size, 8)
    if index is None:
        raise SystemExit("the manifest has no minSdkVersion to change")
    found = [i for i in range(0, len(manifest) - 16, 4) if struct.unpack_from("<IiHBB", manifest, i) == (index, -1, 8, 0, 0x10)]
    if len(found) != 1:
        raise SystemExit(f"expected one minSdkVersion entry in the manifest, found {len(found)}")
    patched = bytearray(manifest)
    struct.pack_into("<I", patched, found[0] + 12, value)
    return bytes(patched)


def build_tools(sdk=None):
    """The newest build-tools directory with a plain numeric version (no preview suffix) that holds zipalign and apksigner."""
    root = Path(sdk) if sdk else Path.home() / "Android/Sdk"
    usable = [p for p in (root / "build-tools").glob("*")
              if p.is_dir() and VERSION.match(p.name) and (p / "zipalign").is_file() and (p / "apksigner").is_file()]
    if not usable:
        raise SystemExit(f"no usable build-tools (zipalign and apksigner, numeric version) under {root}")
    return max(usable, key=lambda p: [int(x) for x in p.name.split(".")])


def signer(tools, apk):
    """The SHA-256 of the certificate that signs `apk` (apksigner verifies the signature as it prints it)."""
    text = subprocess.run([tools / "apksigner", "verify", "--print-certs", apk], check=True, capture_output=True, text=True).stdout
    found = re.search(r"certificate SHA-256 digest: (\w+)", text)
    if not found:
        raise SystemExit(f"no signer certificate found in {apk}")
    return found.group(1)


def repack(apk, output, keystore, sdk=None, alias="auth-lab", password="android", min_sdk=None):
    apk, output, keystore = Path(apk), Path(output), Path(keystore)
    for other, what in ((apk, "the source APK"), (keystore, "the keystore")):
        if output.resolve() == other.resolve() or (output.exists() and other.exists() and os.path.samefile(output, other)):
            raise SystemExit(f"--output is {what}: choose another file")
    tools = build_tools(sdk)
    wanted = signer(tools, apk)
    environment = {**os.environ, PASSWORD_VARIABLE: password}
    with tempfile.TemporaryDirectory() as tmp:
        stripped, aligned = Path(tmp) / "stripped.apk", Path(tmp) / "aligned.apk"
        strip(apk, stripped, min_sdk)
        subprocess.run([tools / "zipalign", "-P", "16", "-f", "4", stripped, aligned], check=True)
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output.parent, prefix=".client-repack-") as staging:
            staged = Path(staging) / "client-only.apk"
            subprocess.run([tools / "apksigner", "sign", "--ks", keystore, "--ks-key-alias", alias, "--ks-pass", "env:" + PASSWORD_VARIABLE,
                            "--key-pass", "env:" + PASSWORD_VARIABLE, "--v4-signing-enabled", "false", "--out", staged, aligned],
                           check=True, env=environment)
            got = signer(tools, staged)
            if got != wanted:
                raise SystemExit("the keystore is not the key the source APK was signed with: Android would refuse the copy as an "
                                 f"update ({got[:12]} against {wanted[:12]}). Use the keystore of the source build's output directory.")
            subprocess.run([tools / "zipalign", "-c", "-P", "16", "4", staged], check=True)
            os.replace(staged, output)
    Path(str(output) + ".idsig").unlink(missing_ok=True)
    return hashlib.sha256(output.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apk", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--keystore", default=str(Path.home() / ".phone-based-agent-android-lab-auth/lab-debug.keystore"))
    parser.add_argument("--sdk")
    parser.add_argument("--min-sdk", type=int, help="emulator copies only: set android:minSdkVersion (the build's is 30; the client app's decided minimum is 29, D24, "
                        "so Android 10 emulators need 29). The dex is still built for 30: a call to a newer API shows as a crash on the old image")
    arguments = parser.parse_args()
    print(repack(arguments.apk, arguments.output, arguments.keystore, arguments.sdk, min_sdk=arguments.min_sdk))


if __name__ == "__main__":
    sys.exit(main())
