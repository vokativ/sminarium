"""Whether a screenshot of the phone app may be kept: ONE check shared by phone_client_test.py (PBA_SHOTS) and screen_walk.py, so neither path can capture on weaker evidence than the other.

The activities that can show a pairing credential (PairActivity, ScanActivity) set FLAG_SECURE (`Ui.secure`), which the compositor enforces: a capture then shows black where the
credential is. That holds only for a build that does. Which build is installed is established by a chain, each link checked here, and capture is disabled (with the reason) when
any link is missing or broken:

  1. the installed `base.apk` has the sha256 of the file named by PBA_SHOTS_APK;
  2. the `build-provenance.json` beside that file records, for every dex of the build (`dex_outputs`), the sha256 of the dex read from inside that APK;
  3. the same record's `source_inputs` for src/PairActivity.java, src/ScanActivity.java and src/Ui.java equal the sha256 of this working tree's files, and those files do what they must:
     PairActivity and ScanActivity call `Ui.secure(`, and `Ui.secure` sets FLAG_SECURE.

A matching APK path alone, an older APK without a provenance file, or a provenance file that was edited fails. What this cannot prove is that the compiler built the APK from the
recorded sources (the lab build writes both files together); the window checks of phone_client_test.shot (pairing_window_up) stay as extra, not as the evidence.
"""
import hashlib
import json
import os
import re
import shlex
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROVENANCE = "build-provenance.json"
# source file -> text it must hold: the pairing screens call Ui.secure, and Ui.secure sets FLAG_SECURE
SECURE_SOURCES = {"src/PairActivity.java": "Ui.secure(", "src/ScanActivity.java": "Ui.secure(", "src/Ui.java": "FLAG_SECURE"}
PAIRING_WINDOW = re.compile(r"\b(?:PairActivity|ScanActivity)\b")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def installed_matches(dev, given):
    """(True, "") when the APK installed on `dev` is byte for byte the file `given`; else (False, why)."""
    try:
        wanted = sha256(Path(given).read_bytes())
    except OSError as error:
        return False, f"PBA_SHOTS_APK cannot be read: {error}"
    code, out = dev.adb("shell", f"pm path {dev.package}")
    paths = [line[len("package:"):].strip() for line in out.splitlines() if line.startswith("package:")]
    if code != 0 or not paths:
        return False, "the installed APK's path cannot be read"
    base = next((path for path in paths if path.endswith("/base.apk")), paths[0])
    code, out = dev.adb("shell", f"sha256sum {shlex.quote(base)}")
    found = re.match(r"([0-9a-f]{64})\b", out.strip())
    if code != 0 or not found:
        return False, "the installed APK's sha256 cannot be read"
    if found.group(1) != wanted:
        return False, "the installed APK is not the build of PBA_SHOTS_APK"
    return True, ""


def _digest(entry):
    value = entry.get("sha256") if isinstance(entry, dict) else None
    return value if isinstance(value, str) else None


def provenance_matches(given, tree=HERE):
    """(True, "") when the provenance beside the APK `given` binds that APK's dex to sources that protect the pairing screens (links 2 and 3 above); else (False, why)."""
    path = Path(given).with_name(PROVENANCE)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, f"{PROVENANCE} beside PBA_SHOTS_APK is missing or unreadable, so nothing independent says what the APK protects"
    if not isinstance(record, dict) or not isinstance(record.get("dex_outputs"), dict) or not isinstance(record.get("source_inputs"), dict):
        return False, f"{PROVENANCE} has no dex_outputs and source_inputs"
    try:
        with zipfile.ZipFile(given) as archive:
            dexes = {name: sha256(archive.read(name)) for name in archive.namelist() if re.fullmatch(r"classes\d*\.dex", name)}
    except (OSError, zipfile.BadZipFile, KeyError) as error:
        return False, f"PBA_SHOTS_APK cannot be read as an APK: {type(error).__name__}"
    recorded = {name: _digest(entry) for name, entry in record["dex_outputs"].items()}
    if not dexes or dexes != recorded:
        return False, f"the dex files inside the APK are not the ones {PROVENANCE} records"
    for name, needle in SECURE_SOURCES.items():
        try:
            source = (Path(tree) / name).read_bytes()
        except OSError:
            return False, f"{name} cannot be read in this tree"
        if _digest(record["source_inputs"].get(name)) != sha256(source):
            return False, f"{name} is not the source this APK was built from"
        if needle.encode() not in source:
            return False, f"{name} does not hold {needle}"
    return True, ""


def trusted(dev):
    """(True, "") only when the build installed on `dev` is independently shown to protect the pairing screens with FLAG_SECURE; else (False, why). Needs PBA_SHOTS_APK."""
    given = os.environ.get("PBA_SHOTS_APK")
    if not given:
        return False, "PBA_SHOTS_APK (the APK built from this tree) is not set, so the installed APK is not known to protect its pairing windows"
    ok, why = installed_matches(dev, given)
    return (ok, why) if not ok else provenance_matches(given, HERE)


def pairing_window_up(dev):
    """Why no capture may be taken now, or None: the resumed activity or the focused window is PairActivity or ScanActivity, or neither can be read. Extra to `trusted`, not instead
    of it: two samples cannot see a window that came and went during the capture. Read with `dumpsys activity activities` (ResumedActivity) and `dumpsys window` (mCurrentFocus,
    mFocusedWindow)."""
    readable = False
    for command in ("dumpsys activity activities | grep -iE resumedactivity", "dumpsys window | grep -E 'mCurrentFocus|mFocusedWindow'"):
        _, out = dev.adb("shell", command)
        if PAIRING_WINDOW.search(out):
            return "a pairing window is the resumed or focused window"
        readable = readable or bool(out.strip())
    return None if readable else "the resumed and focused windows cannot be read"
