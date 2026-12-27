"""16 KB page check for every native file a lab APK ships (backlog §15, issue #42; Google Play requires 16 KB support for apps that
target Android 15 and later).

An ELF file loads on a 16 KB-page device only if every LOAD segment has p_align of at least 16384 and its file offset and virtual
address agree modulo 16384. `scan_apk` reads that from the finished APK, for every ELF under `lib/`, and `enforce` fails the build on
anything that does not pass, except the files listed with a date and a reason in `lab/android-lab-common/native_alignment_exceptions.json`.
We never patch an ELF (AGENTS.md R8): a vendor binary that fails stays unmodified, goes on that list and waits for the
vendor's next release. An exception that is stale (its file is aligned now, or gone) fails the build too, so the list stays true.

Used by lab/android-auth-lab/build.py and lab/android-tools-lab/build.py (final APK, before signing; `--verify-only` checks the
alignment facts of its inputs with the same list).
"""
import datetime
import json
import struct
import zipfile
from pathlib import Path, PurePosixPath

PAGE = 16384
APKS = ("auth-lab.apk", "tools-lab.apk")   # the `where` of the complete (whole-APK) checks; an exception names the ones that ship its file
EXCEPTIONS = Path(__file__).resolve().parent / "native_alignment_exceptions.json"
_PT_LOAD = 1


def load_exceptions(path=EXCEPTIONS):
    """{file name: {"file", "apks", "reason", "date"}} from the exceptions file; every entry needs the APKs that ship the file (some of
    APKS), a real ISO date and a reason."""
    data = json.loads(Path(path).read_text())
    if data.get("schema") != 1 or not isinstance(data.get("exceptions"), list):
        raise ValueError(f"{path}: expected {{\"schema\": 1, \"exceptions\": [...]}}")
    result = {}
    for item in data["exceptions"]:
        name, reason, date = item.get("file"), item.get("reason"), item.get("date")
        if not (isinstance(name, str) and name and "/" not in name):
            raise ValueError(f"{path}: an exception needs a file name without a directory: {item!r}")
        apks = item.get("apks")
        if not (isinstance(apks, list) and apks and len(set(apks)) == len(apks) and set(apks) <= set(APKS)):
            raise ValueError(f"{path}: {name}: apks must list the APKs that ship the file, from {list(APKS)}")
        if not (isinstance(reason, str) and len(reason.strip()) >= 20):
            raise ValueError(f"{path}: {name}: the reason must say what the file is and what we wait for")
        try:
            datetime.date.fromisoformat(date)
        except (TypeError, ValueError):
            raise ValueError(f"{path}: {name}: date must be an ISO date (YYYY-MM-DD), got {date!r}") from None
        if name in result:
            raise ValueError(f"{path}: {name} is listed twice")
        result[name] = item
    return result


def segments_ok(head):
    """None when `head` (the start of the file, at least the ELF header and program headers) is not an ELF file; else the
    list of reasons it cannot load on 16 KB pages (empty list: it can). Only the program headers are read."""
    if head[:4] != b"\x7fELF":
        return None
    if len(head) < 64 or head[4] != 2 or head[5] != 1:
        return ["not a complete little-endian ELF64 header"]
    phoff, phentsize, phnum = struct.unpack_from("<Q", head, 32)[0], *struct.unpack_from("<HH", head, 54)
    if phentsize != 56 or phoff + phnum * phentsize > len(head):
        return [f"program headers at {phoff} (+{phnum} x {phentsize}) lie outside the first {len(head)} bytes"]
    problems = []
    for index in range(phnum):
        kind, _, offset, virtual, _, _, _, align = struct.unpack_from("<IIQQQQQQ", head, phoff + index * phentsize)
        if kind != _PT_LOAD:
            continue
        if align < PAGE:
            problems.append(f"LOAD p_align {align} < {PAGE}")
        elif offset % PAGE != virtual % PAGE:
            problems.append(f"LOAD offset {offset} and address {virtual} differ modulo {PAGE}")
    return problems


def file_problems(path):
    """segments_ok for a file on disk (None: not an ELF file)."""
    with open(path, "rb") as handle:
        return segments_ok(handle.read(65536))


def scan_apk(apk):
    """{entry name: [reasons]} for every ELF under lib/ in the APK that cannot load on 16 KB pages, and the number of ELF files
    seen. Reads the first 64 KiB of each entry (the program headers are at the start of every linker output we ship)."""
    bad, seen = {}, 0
    with zipfile.ZipFile(apk) as archive:
        for info in archive.infolist():
            if info.is_dir() or PurePosixPath(info.filename).parts[:1] != ("lib",):
                continue
            with archive.open(info) as handle:
                head = handle.read(65536)
            problems = segments_ok(head)
            if problems is None:
                continue
            seen += 1
            if problems:
                bad[info.filename] = problems
    return bad, seen


def enforce(offenders, where, exceptions=None, complete=False, apks=None):
    """Raise ValueError naming every offender (a file name, or an APK entry whose last part is the file name) that is not on the
    exceptions list. `complete`: `offenders` covers every file of the APK `where` (the APK scan), so only the exceptions listing
    that APK count, and one of them that matches no offender is stale and fails too. `apks` (input checks): the APKs the checked
    files go into; only an exception that lists every one of them excuses a file (the toolset goes into both labs). Returns the
    names that were excused."""
    exceptions = load_exceptions() if exceptions is None else exceptions
    scope = [where] if complete else list(apks or APKS)
    exceptions = {name: item for name, item in exceptions.items() if set(scope) <= set(item["apks"])}
    names = {PurePosixPath(name).name: name for name in offenders}
    unlisted = sorted(name for name in names.values() if PurePosixPath(name).name not in exceptions)
    excused = sorted(name for name in names if name in exceptions)
    stale = sorted(set(exceptions) - set(names)) if complete else []
    messages = []
    if unlisted:
        messages.append(f"{where}: {len(unlisted)} native file(s) are not 16 KB-aligned (every LOAD segment needs p_align >= {PAGE}; "
                        "rebuild them with -Wl,-z,max-page-size=16384 or a newer NDK, and never patch an ELF): "
                        + ", ".join(unlisted))
    if stale:
        messages.append(f"{where}: lab/android-lab-common/native_alignment_exceptions.json lists file(s) that are aligned now or not in the build; "
                        "remove them: " + ", ".join(stale))
    if messages:
        raise ValueError("\n".join(messages))
    return excused
