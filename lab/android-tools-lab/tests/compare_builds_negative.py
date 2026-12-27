#!/usr/bin/env python3
"""Tests for compare_builds.py (backlog §13; PR #15 review, P15-1 to P15-3): only the build time may be explained away.

    python3 lab/android-tools-lab/tests/compare_builds_negative.py <new scratch dir> <run-dir-1> <run-dir-2>

The two run directories must be builds of the same inputs into the same output directory or the same --stream (compare_builds.py
exits 0 on them). Each case copies the second run into the scratch directory, changes its APK and expects compare_builds.py to
exit 1 for the reason under test. Cases that change an entry rewrite the APK entry by entry, which also drops its v2/v3
signing block; the "dropped signing block" case checks that alone, and the "signing block damaged" case changes one
byte of the block and no entry. The provenance cases change the second run's provenance (file and APK asset alike)
and re-sign the APK with the lab key of its output directory (a --stream build: the root's key), so only the provenance comparison can catch them.
Needs the SDK's apksigner (ANDROID_SDK_ROOT, ANDROID_HOME or ~/Android/Sdk) and
keytool and java on PATH. The run directories are only read; the scratch directory is deleted at the end.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

HERE = Path(__file__).resolve().parent
SCRATCH, FIRST, SECOND = (Path(arg).resolve() for arg in sys.argv[1:4])
SDK = Path(os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME") or Path.home() / "Android/Sdk")
results = []


def compare(second):
    completed = subprocess.run([sys.executable, HERE / "compare_builds.py", FIRST, second], capture_output=True, text=True)
    return completed.returncode, json.loads(completed.stdout)


def variant(name, change):
    """A copy of the second run whose APK is rewritten entry by entry, with change(name, data) -> data."""
    run = SCRATCH / name
    run.mkdir()
    shutil.copy2(SECOND / "build-provenance.json", run)
    source = next(SECOND.glob("*.apk"))
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(run / source.name, "w", allowZip64=True) as archive:
        for info in original.infolist():
            archive.writestr(info, change(info.filename, original.read(info)))
    return run


def expect(case, run, code, check):
    """Run compare_builds.py on the first run and `run`; check(report) says whether it failed for the right reason."""
    actual, report = compare(run)
    ok = actual == code and bool(check(report))
    results.append(ok)
    reasons = [report["signature_check"]] + [a.get("reason") for a in report["android_signatures"] if a.get("reason")]
    print("PASS" if ok else "FAIL", case, f"(exit {actual}):", " | ".join(reasons))


def unverified(report):
    return report["android_signatures"][0]["verifies"] and not report["android_signatures"][1]["verifies"]


def damage_signing_block(source, target):
    """Copy the APK and flip one byte inside the first ID-value pair of its APK Signing Block (v2 or v3)."""
    data = bytearray(source.read_bytes())
    magic = data.rindex(b"APK Sig Block 42")
    size = int.from_bytes(data[magic - 8:magic], "little")
    pair = magic + 16 - size - 8 + 8          # block start, then its leading size field
    data[pair + 8 + 4 + 64] ^= 1              # pair length, pair ID, then 64 bytes into the value
    target.write_bytes(data)


def find(value, wanted, path=()):
    """The path (keys and indexes) of the first value in a JSON document for which wanted(value) holds, or None."""
    if wanted(value) and path:
        return path
    items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, item in items:
        found = find(item, wanted, path + (key,))
        if found:
            return found
    return None


def lab_key(run):
    """The lab key a build of this run directory was signed with: in the output directory, or for a --stream build
    (<root>/streams/NAME/run-...) in the root (build.py never copies the key into a stream)."""
    for directory in (run.parent, run.parent.parent.parent):
        if (directory / "lab-debug.keystore").is_file():
            return directory / "lab-debug.keystore"
    sys.exit(f"no lab-debug.keystore beside {run} or in its stream's root")


def reprovenanced(name, change):
    """A copy of the second run whose provenance is change(document)d, in the file and the APK, re-signed with the
    lab key of the second run's --output directory (the key and alias build.py uses)."""
    run = SCRATCH / name
    run.mkdir()
    document = json.loads((SECOND / "build-provenance.json").read_text())
    change(document)
    data = (json.dumps(document, indent=2, sort_keys=True) + "\n").encode()
    (run / "build-provenance.json").write_bytes(data)
    source = next(SECOND.glob("*.apk"))
    unsigned = SCRATCH / (name + "-unsigned.apk")
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(unsigned, "w", allowZip64=True) as archive:
        for info in original.infolist():
            if not info.filename.startswith("META-INF/"):
                archive.writestr(info, data if info.filename == "assets/build-provenance.json" else original.read(info))
    subprocess.run([SDK / "build-tools/36.0.0/apksigner", "sign", "--ks", lab_key(SECOND),
                    "--ks-key-alias", source.stem, "--ks-pass", "pass:android", "--key-pass", "pass:android",
                    "--v4-signing-enabled", "false", "--out", run / source.name, unsigned], check=True, capture_output=True)
    unsigned.unlink()
    return run


def edit(path, operation):
    """change() for reprovenanced: operation(container, key) applied where path points."""
    def change(document):
        container = document
        for key in path[:-1]:
            container = container[key]
        operation(container, path[-1])
    return change


def edit_main_section(data):
    return data.replace(b"Created-By: 1.0 (Android)\r\n", b"Created-By: 1.0 (Android)\r\nX-Test: 1\r\n", 1)


def edit_digest(data, name):
    """Replace the first character of an entry's SHA-256-Digest value in a v1 manifest."""
    marker = f"Name: {name}\r\nSHA-256-Digest: ".encode()
    at = data.index(marker) + len(marker)
    return data[:at] + (b"B" if data[at:at + 1] == b"A" else b"A") + data[at + 1:]


def main():
    if SCRATCH.exists():
        sys.exit(f"{SCRATCH} exists; give a new directory (it is deleted at the end)")
    SCRATCH.mkdir(parents=True)
    try:
        source = next(SECOND.glob("*.apk"))
        signer = next(n for n in zipfile.ZipFile(source).namelist() if n.endswith(".SF"))[:-3]
        expect("timestamp only, same key", SECOND, 0, lambda r: r["same_valid_signer"] and r["signature_check"] == "passed")
        expect("entries unchanged, signing block dropped", variant("same", lambda n, d: d), 1,
               lambda r: unverified(r) and r["signature_check"] == "passed")
        damaged = SCRATCH / "block"
        damaged.mkdir()
        shutil.copy2(SECOND / "build-provenance.json", damaged)
        damage_signing_block(source, damaged / source.name)
        expect("entries unchanged, signing block damaged", damaged, 1,
               lambda r: unverified(r) and r["signature_check"] == "passed" and not r["apk_entries_differ"])
        expect(".SF main section changed", variant("sf", lambda n, d: edit_main_section(d) if n == signer + ".SF" else d),
               1, lambda r: "main attributes" in r["signature_check"])
        expect("v1 signature bytes damaged",
               variant("rsa", lambda n, d: d[:-1] + bytes([d[-1] ^ 1]) if n == signer + ".RSA" else d), 1, unverified)
        expect("manifest digest of another entry changed",
               variant("mf", lambda n, d: edit_digest(d, "AndroidManifest.xml") if n == "META-INF/MANIFEST.MF" else d),
               1, lambda r: "MANIFEST.MF differs in AndroidManifest.xml" in r["signature_check"])

        document = json.loads((SECOND / "build-provenance.json").read_text())
        empty = find(document, lambda v: v == [] or v == {})
        null = find(document, lambda v: v is None)
        flag = find(document, lambda v: isinstance(v, bool))
        expect("provenance: build time changed, re-signed (control)",
               reprovenanced("time", lambda d: d.update(created_at_utc="19700101T000000Z")), 0,
               lambda r: r["same_valid_signer"] and not r["provenance_differ"])
        expect(f"provenance: empty {'/'.join(map(str, empty))} deleted", reprovenanced("empty", edit(empty, dict.pop)
               if isinstance(empty[-1], str) else edit(empty, list.pop)), 1, lambda r: r["provenance_differ"])
        expect(f"provenance: empty {'/'.join(map(str, empty))} [] <-> {{}}", reprovenanced("kind", edit(
               empty, lambda c, k: c.__setitem__(k, {} if c[k] == [] else []))), 1, lambda r: r["provenance_differ"])
        if null:
            expect(f"provenance: null {'/'.join(map(str, null))} removed", reprovenanced("null", edit(null, dict.pop)), 1,
                   lambda r: r["provenance_differ"])
        else:
            expect("provenance: key with a null value added", reprovenanced("null", lambda d: d.update(x_test=None)), 1,
                   lambda r: r["provenance_differ"])
        expect(f"provenance: boolean {'/'.join(map(str, flag))} as a number", reprovenanced("bool", edit(
               flag, lambda c, k: c.__setitem__(k, int(c[k])))), 1, lambda r: r["provenance_differ"])

        resigned = SCRATCH / "resigned"
        resigned.mkdir()
        shutil.copy2(SECOND / "build-provenance.json", resigned)
        key = SCRATCH / "other.keystore"
        alias = signer.split("/")[-1].lower()
        subprocess.run(["keytool", "-genkeypair", "-keystore", key, "-storetype", "JKS", "-storepass", "android",
                        "-keypass", "android", "-alias", alias, "-keyalg", "RSA", "-keysize", "2048", "-validity", "1",
                        "-dname", "CN=Other Key", "-noprompt"], check=True, capture_output=True)
        subprocess.run([SDK / "build-tools/36.0.0/apksigner", "sign", "--ks", key, "--ks-key-alias", alias,
                        "--ks-pass", "pass:android", "--key-pass", "pass:android", "--v4-signing-enabled", "false",
                        "--out", resigned / source.name, source], check=True, capture_output=True)
        expect("same entries, another key", resigned, 1,
               lambda r: all(a["verifies"] for a in r["android_signatures"]) and not r["same_valid_signer"])
    finally:
        shutil.rmtree(SCRATCH)
    print(f"{sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
