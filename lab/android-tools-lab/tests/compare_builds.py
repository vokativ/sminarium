#!/usr/bin/env python3
"""Compare two builds of one lab (backlog §13): every APK entry by SHA-256, and build-provenance.json field by field.

    python3 lab/android-tools-lab/tests/compare_builds.py <run-dir-1> <run-dir-2>

Each run directory holds one *.apk and its build-provenance.json. Prints a JSON report and exits 1 on any difference
other than the build time (created_at_utc). The APK carries the provenance (assets/build-provenance.json), so that entry
and the v1 signature files over it (META-INF/MANIFEST.MF, <signer>.SF, <signer>.RSA) differ with the build time. They
are reported as "explained" only when, in both APKs:
  - the entry is the run's build-provenance.json byte for byte;
  - MANIFEST.MF differs from the other APK's in that entry's section only, and that section holds the entry's digest;
  - the .SF differs only in its manifest digest and that entry's section digest, and both match this APK's manifest.
Otherwise the signature files stay in "apk_entries_differ" and "signature_check" says why. Both APKs must also pass
the SDK's `apksigner verify` with the v1, v2 and v3 schemes (the v2/v3 signing block is outside the entries), with one
signer and the same certificate (PR #15 review, P15-1, P15-2). Two builds into different --output directories are
signed with different keys, so they never pass. Needs apksigner (build-tools 36.0.0 under ANDROID_SDK_ROOT,
ANDROID_HOME or ~/Android/Sdk) and java on PATH; reads the two directories only.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

IGNORED = {"created_at_utc"}   # top-level keys only
ABSENT = "<absent>"
PROVENANCE = "assets/build-provenance.json"
MANIFEST = "META-INF/MANIFEST.MF"
SDK = Path(os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME") or Path.home() / "Android/Sdk")
APKSIGNER = SDK / "build-tools/36.0.0/apksigner"
SCHEMES = ("v1 scheme (JAR signing)", "v2 scheme (APK Signature Scheme v2)", "v3 scheme (APK Signature Scheme v3)")


def sha256(stream):
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1 << 20), b""):
        digest.update(block)
    return digest.hexdigest()


def b64sha256(data):
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


def apk_entries(path):
    with zipfile.ZipFile(path) as archive:
        entries = {}
        for info in archive.infolist():
            with archive.open(info) as stream:
                entries[info.filename] = sha256(stream)
        return entries


def sections(data):
    """A v1 manifest or .SF as {entry name: (attributes, raw section bytes)}; the main section is under ""."""
    result, start = {}, 0
    while start < len(data):
        end = data.find(b"\r\n\r\n", start)
        end = len(data) if end < 0 else end + 4
        raw = data[start:end]
        attributes = {}
        for line in raw.decode("utf-8").replace("\r\n ", "").split("\r\n"):
            if ": " in line:
                key, value = line.split(": ", 1)
                attributes[key] = value
        result[attributes.get("Name", "")] = (attributes, raw)
        start = end
    return result


def signature_check(archive, other, run):
    """Why this APK's signature files do not follow from its provenance asset alone, or None when they do."""
    if archive.read(PROVENANCE) != (run / "build-provenance.json").read_bytes():
        return f"{PROVENANCE} is not the run's build-provenance.json"
    names = {n for n in archive.namelist() if n.startswith("META-INF/")}
    signers = [n[:-3] for n in names if n.endswith(".SF")]
    if len(signers) != 1 or names != {MANIFEST, signers[0] + ".SF", signers[0] + ".RSA"}:
        return "META-INF is not one RSA v1 signer: " + ", ".join(sorted(names))
    if names != {n for n in other.namelist() if n.startswith("META-INF/")}:
        return "the two APKs have different signers"
    signer = signers[0]
    manifest, other_manifest = archive.read(MANIFEST), other.read(MANIFEST)
    entries, other_entries = sections(manifest), sections(other_manifest)
    changed = {n for n in entries.keys() | other_entries.keys() if entries.get(n) != other_entries.get(n)}
    if changed - {PROVENANCE}:
        return "MANIFEST.MF differs in " + ", ".join(sorted(changed - {PROVENANCE}))
    if entries.get(PROVENANCE, ({}, b""))[0].get("SHA-256-Digest") != b64sha256(archive.read(PROVENANCE)):
        return "MANIFEST.MF does not hold the provenance asset's digest"
    signed, other_signed = sections(archive.read(signer + ".SF")), sections(other.read(signer + ".SF"))
    main, other_main = signed.get("", ({}, b""))[0], other_signed.get("", ({}, b""))[0]
    if {k: v for k, v in main.items() if k != "SHA-256-Digest-Manifest"} != \
            {k: v for k, v in other_main.items() if k != "SHA-256-Digest-Manifest"}:
        return "the .SF main attributes differ beyond the manifest digest"
    if main.get("SHA-256-Digest-Manifest") != b64sha256(manifest):
        return "the .SF does not hold MANIFEST.MF's digest"
    changed = {n for n in signed.keys() | other_signed.keys() if signed.get(n) != other_signed.get(n)} - {""}
    if changed - {PROVENANCE}:
        return "the .SF differs in " + ", ".join(sorted(changed - {PROVENANCE}))
    if signed.get(PROVENANCE, ({}, b""))[0].get("SHA-256-Digest") != b64sha256(entries[PROVENANCE][1]):
        return "the .SF does not hold the provenance section's digest"
    return None


def android_signature(apk):
    """apksigner's verdict on one APK: v1, v2 and v3 must verify, with one signer. API 18 is the lowest level whose
    v1 verification accepts SHA-256 with RSA, as the lab builds sign."""
    if not APKSIGNER.exists():
        return {"verifies": False, "reason": f"{APKSIGNER} not found"}
    completed = subprocess.run([APKSIGNER, "verify", "-v", "--print-certs", "--min-sdk-version", "18", apk],
                               capture_output=True, text=True, check=False)
    lines = [line for line in completed.stdout.splitlines() if not line.startswith("WARNING")]
    schemes = {scheme: f"Verified using {scheme}: true" in lines for scheme in SCHEMES}
    certificate = next((line.split(": ", 1)[1] for line in lines if line.startswith("Signer #1 certificate SHA-256")), None)
    result = {"verifies": not completed.returncode and all(schemes.values()) and "Number of signers: 1" in lines,
              "schemes": schemes, "certificate_sha256": certificate}
    if not result["verifies"]:
        errors = [line for line in lines + completed.stderr.splitlines() if line.startswith("ERROR")]
        result["reason"] = errors[0] if errors else "not every scheme verified, or not exactly one signer"
    return result


def explained(differ, apks, runs):
    """The differing entries that follow from the provenance asset alone (see the module docstring), and why not."""
    if PROVENANCE not in differ:
        return [], "the provenance asset does not differ"
    with zipfile.ZipFile(apks[0]) as one, zipfile.ZipFile(apks[1]) as two:
        for archive, other, run in ((one, two, runs[0]), (two, one, runs[1])):
            reason = signature_check(archive, other, run)
            if reason:
                return [], f"{run.name}: {reason}"
    return sorted(n for n in differ if n == PROVENANCE or n.startswith("META-INF/")), "passed"


def differences(first, second, path=""):
    """Where two JSON values differ, as {path: [first, second]}. Lossless: container kind, key presence, list length
    and scalar type all count (an empty list differs from a missing key, {} from [], null from absent, true from 1)."""
    if type(first) is not type(second):
        return {path: [first, second]}
    if isinstance(first, dict):
        found = {}
        for key in sorted(first.keys() | second.keys()):
            if key not in second:
                found[f"{path}/{key}"] = [first[key], ABSENT]
            elif key not in first:
                found[f"{path}/{key}"] = [ABSENT, second[key]]
            else:
                found.update(differences(first[key], second[key], f"{path}/{key}"))
        return found
    if isinstance(first, list):
        found = {}
        for index in range(max(len(first), len(second))):
            if index >= len(second):
                found[f"{path}[{index}]"] = [first[index], ABSENT]
            elif index >= len(first):
                found[f"{path}[{index}]"] = [ABSENT, second[index]]
            else:
                found.update(differences(first[index], second[index], f"{path}[{index}]"))
        return found
    return {} if first == second else {path: [first, second]}


def run_files(directory):
    apks = sorted(directory.glob("*.apk"))
    if len(apks) != 1:
        raise SystemExit(f"{directory}: expected one APK, found {len(apks)}")
    return apks[0], json.loads((directory / "build-provenance.json").read_text())


def main():
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    runs = [Path(arg) for arg in sys.argv[1:]]
    (apk1, prov1), (apk2, prov2) = (run_files(run) for run in runs)
    entries1, entries2 = apk_entries(apk1), apk_entries(apk2)
    changed = differences({k: v for k, v in prov1.items() if k not in IGNORED},
                          {k: v for k, v in prov2.items() if k not in IGNORED})
    with apk1.open("rb") as one, apk2.open("rb") as two:
        whole = [sha256(one), sha256(two)]
    differ = sorted(n for n in entries1.keys() & entries2.keys() if entries1[n] != entries2[n])
    accounted, signatures = explained(differ, (apk1, apk2), runs)
    android = [android_signature(apk1), android_signature(apk2)]
    signed_alike = all(a["verifies"] for a in android) and android[0]["certificate_sha256"] == android[1]["certificate_sha256"]
    report = {
        "runs": sys.argv[1:],
        "apk_sha256": whole,
        "apk_identical": whole[0] == whole[1],
        "apk_entries": [len(entries1), len(entries2)],
        "apk_entries_differ": [n for n in differ if n not in accounted],
        "apk_entries_explained": accounted,
        "signature_check": signatures,
        "android_signatures": android,
        "same_valid_signer": signed_alike,
        "apk_entries_only_in_first": sorted(entries1.keys() - entries2.keys()),
        "apk_entries_only_in_second": sorted(entries2.keys() - entries1.keys()),
        "provenance_differ": changed,
    }
    same = signed_alike and not (report["apk_entries_differ"] or report["apk_entries_only_in_first"]
                                 or report["apk_entries_only_in_second"] or report["provenance_differ"])
    report["identical_except_build_time"] = same
    print(json.dumps(report, indent=2))
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit(main())
