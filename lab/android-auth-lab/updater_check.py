#!/usr/bin/env python3
"""Re-stage check: did a file that looks like code appear in app storage during real harness sessions?

This is a sanity check against ACCIDENTAL updater downloads at a re-stage. It is not a defence against a hostile harness:
every harness runs as the app's UID and can edit the marker, the files this check looks at, and the check's own scratch
files. It only notices a change of the marker's modification time (see 7).

    scripts/tablet python3 lab/android-auth-lab/updater_check.py [--harness X ...] [--wait-seconds N] --output <new-file>.jsonl
    scripts/tablet python3 lab/android-auth-lab/updater_check.py --selftest --output <new-file>.jsonl

Run it at each monthly re-stage and before a tester build (docs/RELEASE_PLAN.md section 4). It needs the lab APK installed
and debuggable (`run-as`), real sign-ins for the harnesses it runs, and the tablet lock (`scripts/tablet`). It spends one
`script` task per harness (the cheapest of the suite's tasks; the default is the five standard routes (OMP is paused, D65), `--harness` is
repeatable, the OPT_IN routes only by name).

What it does:
  1. Touches a marker file, files/.updater-check-marker, in the app's storage. It is removed in a `finally` block.
  2. Runs the `script` task of run_suite.py for each harness (run_suite.run_task: the same real-session path, nothing copied).
  3. With `--wait-seconds N`, waits N seconds more. The app stops every process of a session when the session ends, so this
     only covers files the app itself writes late; it does not give a slow background updater more time [INFERENCE].
  4. Lists the regular files under files/ whose status change time is newer than the marker's modification time
     (`find files -type f -newercm <marker>`, names only; ctime, so a file extracted with an old modification time is
     caught as well). Symlinks are not listed: the app's own symlink directories are invisible to this test.
  5. Reads and classifies every name. A name is FLAGGED if it has an executable-type extension (.so .node .js .mjs .cjs
     .wasm .jar .dex .apk .sh .py .pyc), or its first 4 bytes are the ELF magic, or its first 2 bytes are `#!` (a
     shebang). The listing and the read are ONE device command with no stdin (adb exec-out does not forward the end of
     stdin): `find files -type f -newercm <marker> -exec sh -c <loop> sh <never-read patterns> <tree patterns> {} +`, so a
     file name reaches the loop only as a positional parameter and is never parsed by a shell. The loop answers
     `<hex of the first 4 bytes>:<name>` NUL-terminated (the bytes are compared here, never printed), `SKIP:<name>` for a
     never-read path, `TREE:<name>` below a tree extracted this run, `ERR:<name>` for an unreadable file. The never-read
     patterns (NEVER_READ_PATTERNS: the credential files of Vault.CREDENTIALS, files/vault*, files/sessions/*,
     files/jobserver/*, the job API token) are matched on the device BEFORE any read, so such a file is never opened.
     Files under an ALLOWLIST row are counted, not judged; one row (Antigravity's own agentapi wrapper) allows a file only
     with exactly its observed content, which the device reads with `cat` for that one path (at most 128 bytes) and the
     host compares. Each find's stderr goes to a scratch file under files/ (adb exec-out would merge it into stdout), and
     its exit status counts only if it is 0, or 1 with nothing but "Permission denied" lines; a missing marker, any other
     failure, or an answer without the record END:ok is an ERROR. A record with no valid tag is an ERR record for its exact
     text, and a non-empty file whose first bytes did not come out is an ERR record, not an empty file.
     Directories the owner cannot read or enter are listed as `blind_dirs` (`find -type d ! -perm -500`). A blind directory
     older than the marker is information only; one that changed after the marker, or lies inside an extracted tree,
     makes the verdict INCOMPLETE. Nothing in this file prints or stores file contents.
  6. Extraction markers. When the app extracts a runtime tree during the run (files/pi-runtime/<digest>/.complete or
     files/usr.complete is newer than the check's marker), the files under that tree are classified by NAME only (they
     are not read: a run after a fresh install would otherwise read tens of thousands of files) and reported separately
     as `extracted_this_run`, and they can never make the verdict PASS: a harness has the app's UID and could write such
     a marker itself. Run the check again; the second run is the clean one. Files under an extracted tree are never
     allowlisted.
  7. The marker's modification time (`stat -c %Y`) is read when it is created and again before the final listing. If it
     differs, or the marker is gone, the verdict is INCOMPLETE ("the marker changed during the run").

Verdicts (exit 0 only on PASS):
  PASS        no flagged file outside the allowlist, no tree extracted during the run, a file could be read everywhere,
              no blind directory that is new or inside an extracted tree, the marker unchanged, and every harness session
              ended PASS (all five were really exercised).
  FAIL        at least one flagged path outside the allowlist and outside the trees extracted this run; names only.
  INCOMPLETE  nothing flagged outside those trees, but a runtime tree was extracted during this run, or a session did not
              PASS (a QUOTA or failed harness was not exercised), or a file could not be read, or a blind directory is new
              or inside an extracted tree, or the marker changed.
  ERROR       the device, the marker or the listing failed; nothing can be said.

`--selftest` is the positive control (no harness session, no quota): it plants four files under files/.updater-selftest
(an ELF, a .js file, an extensionless `#!` script, and a .js file whose name would run a command if it ever reached a shell,
created by a device command whose arguments are those names),
runs the same listing and classification, and requires that exactly those four are flagged with the right reasons and that
the command in the hostile name did not run. It removes everything it planted, and the marker, in a `finally` block.

What a PASS shows: no file with an executable-type extension, ELF magic or a shebang appeared under files/ outside the
allowlist. What it does NOT show: that no code arrived as data (a .txt can be code); anything about cache/ and code_cache/
(the scope is files/ only); that nothing was downloaded and run or deleted before the listing. It is not the proof for a
Play build: that is a network capture per harness (RELEASE_PLAN.md section 4, "before the first Play upload"). One JSON
line is appended to --output (use a new file each run).
"""
import argparse
import datetime
import fnmatch
import hashlib
import json
import pathlib
import re
import shlex
import subprocess
import sys
import time
from typing import Callable, NamedTuple, Optional

from run_suite import HARNESSES, OPT_IN, PACKAGE, RUN_MODELS, first_row_context, keep_awake, restore, run_task
from tamper_test import ALL_CREDENTIAL_PATHS

TASK = "script"
MARKER = "files/.updater-check-marker"
LIST_ROOT = "files"
EXECUTABLE_NAME = re.compile(r"\.(?:so(?:\.\d+)*|node|js|mjs|cjs|wasm|jar|dex|apk|sh|py|pyc)$", re.I)
ELF_MAGIC = b"\x7fELF"
SHEBANG = b"#!"
# Never read, not even 4 bytes: the credential files (Vault.CREDENTIALS, real paths under files/), the vault itself
# (files/vault, files/vault-test, files/vault-wiring-test), session output (files/sessions) and the job API token
# (files/jobserver/token). The names are still classified; only the read is skipped. These sh `case` patterns are matched
# on the device before any read (READ_LOOP) and on the host with the same meaning (never_read).
NEVER_READ_FILES = frozenset("files/" + path for path in ALL_CREDENTIAL_PATHS)
NEVER_READ_PATTERNS = (*sorted(NEVER_READ_FILES), "files/vault*", "files/sessions/*", "files/jobserver/*")
# The device side of the read, with no stdin (adb exec-out does not forward its end). One `find` lists the files changed
# after the marker and hands them to READ_LOOP as positional parameters, so no name is ever parsed by a shell. $1 and $2 of
# the loop are the space-separated never-read patterns and tree patterns (globbing is off: they are matched by `case`).
# Records, NUL-terminated: "<hex of the first 4 bytes>:<name>" (the hex must be [0-9a-f] and exactly 8 characters, or twice
# the size of a file shorter than 4 bytes, or empty for an empty file, which is not read; anything else, a short prefix after
# a failed read included, is an ERR record), "SKIP:<name>" for a never-read path, "TREE:<name>" below a tree extracted this
# run, "ERR:<name>" for something not readable. READ_LOOP holds no single quote: READ_SCRIPT puts it inside single quotes.
READ_LOOP = (r'set -f; nev=$1; trees=$2; shift 2; for f; do k=; for p in $nev; do case "$f" in $p) k=SKIP;; esac; done; '
             r'if [ -z "$k" ]; then for p in $trees; do case "$f" in $p) k=TREE;; esac; done; fi; '
             r'if [ -n "$k" ]; then printf "%s:%s\0" "$k" "$f"; '
             r'elif [ -f "$f" ] && [ -r "$f" ]; then sz=$(wc -c < "$f" | tr -d " \n"); h=; ok=; '
             r'case "$sz" in ""|*[!0-9]*) ;; *) if [ "$sz" -eq 0 ]; then ok=1; else '
             r'h=$(head -c4 "$f" | od -An -tx1 | tr -d "\n "); if [ "$sz" -ge 4 ]; then e=8; else e=$((sz * 2)); fi; '
             r'case "$h" in *[!0-9a-f]*) ;; *) [ "${#h}" -eq "$e" ] && ok=1;; esac; fi;; esac; '
             r'if [ -n "$ok" ]; then printf "%s:%s\0" "$h" "$f"; else printf "ERR:%s\0" "$f"; fi; '
             r'else printf "ERR:%s\0" "$f"; fi; done')
# Both device scripts start with the same prelude and end with the same record. A missing marker answers END:nomarker and
# nothing else; a scratch file that cannot be created answers END:noscratch. Each find writes its stderr to ERR_FILE (adb exec-out would merge stderr into the record stream); its exit
# status is accepted only if it is 0, or 1 with stderr made only of "Permission denied" lines (an unreadable directory,
# reported separately as BLIND); anything else makes the end record END:findfail. ERR_FILE is removed by the script and by
# the host's finally. The answer is valid only with the record END:ok.
SCRIPT_PRELUDE = (r'[ -f "$2" ] || { printf "END:nomarker\0"; exit 0; }; err=$1/.updater-check-err; bad=; '
                  r'{ true >"$err"; } 2>/dev/null || { printf "END:noscratch\0"; exit 0; }; clr() { { true >"$err"; } 2>/dev/null || bad=1; }; '
                  r'chk() { [ "$1" -eq 0 ] && return 0; [ "$1" -eq 1 ] && grep -q "Permission denied" "$err" '
                  r'&& ! grep -qv "Permission denied" "$err" && return 0; return 1; }; ')
SCRIPT_END = r'rm -f "$err"; if [ -n "$bad" ]; then printf "END:findfail\0"; else printf "END:ok\0"; fi'
# READ_SCRIPT, in order: the files (READ_LOOP); BLIND/BLINDNEW records for directories the owner cannot read or enter
# (`! -perm -500`; BLINDNEW when the directory itself changed after the marker, a check that works on an unreadable
# directory); one WRAPPER record, the hex of the only file whose exact content is allowlisted (AGENTAPI_PATH, read with cat,
# only if it is a regular file of at most 128 bytes); VIBEENV (same rule); PBABIN (BrowserHost's launcher, at most 512 bytes);
# PBAPY (SHA-256 of pba_browser.py via sha256sum, stderr captured into the variable so END/stderr stays clean); the end record.
# $1 root, $2 marker, $3 never-read patterns, $4 tree patterns, $5 agentapi, $6 bash-env.sh, $7 pba-browser, $8 pba_browser.py.
READ_SCRIPT = (SCRIPT_PRELUDE +
               'clr; find "$1" -type f ! -path "$1/.updater-check-err" -newercm "$2" -exec sh -c \'' + READ_LOOP + '\' sh "$3" "$4" {} + 2>"$err"; chk $? || bad=1; '
               'clr; find "$1" -type d ! -perm -500 -exec sh -c \'for d; do printf "%s:%s\\0" "$0" "$d"; done\' BLIND {} + 2>"$err"; chk $? || bad=1; '
               'clr; find "$1" -type d ! -perm -500 -newercm "$2" -exec sh -c \'for d; do printf "%s:%s\\0" "$0" "$d"; done\' BLINDNEW {} + 2>"$err"; chk $? || bad=1; '
               'w=$5; if [ -f "$w" ] && [ ! -L "$w" ] && [ $(wc -c < "$w") -le 128 ]; then '
               'printf "WRAPPER:%s\\0" "$(cat "$w" | od -An -tx1 | tr -d "\\n ")"; fi; '
               'w=$6; if [ -f "$w" ] && [ ! -L "$w" ] && [ $(wc -c < "$w") -le 128 ]; then '
               'printf "VIBEENV:%s\\0" "$(cat "$w" | od -An -tx1 | tr -d "\\n ")"; fi; '
               'd=${7%/*}; if [ -L "$d" ]; then printf "PBABINERR:symlink\\0PBAPYERR:symlink\\0"; '
               'elif [ ! -e "$d" ]; then printf "PBABINERR:missing\\0PBAPYERR:missing\\0"; '
               'elif [ ! -d "$d" ]; then printf "PBABINERR:type\\0PBAPYERR:type\\0"; '
               'elif [ ! -r "$d" ] || [ ! -x "$d" ]; then printf "PBABINERR:unreadable\\0PBAPYERR:unreadable\\0"; '
               'else '
               'w=$7; if [ -L "$w" ]; then printf "PBABINERR:symlink\\0"; '
               'elif [ ! -e "$w" ]; then printf "PBABINERR:missing\\0"; '
               'elif [ ! -f "$w" ]; then printf "PBABINERR:type\\0"; '
               'elif [ ! -r "$w" ]; then printf "PBABINERR:unreadable\\0"; '
               'else sz=$(wc -c < "$w" 2>&1 | tr -d " \\n"); '
               'case "$sz" in ""|*[!0-9]*) printf "PBABINERR:unreadable\\0";; '
               '*) if [ "$sz" -gt 512 ]; then printf "PBABINERR:size\\0"; '
               'else h=$(cat "$w" | od -An -tx1 | tr -d "\\n "); e=$((sz * 2)); '
               'case "$h" in *[!0-9a-f]*) printf "PBABINERR:unreadable\\0";; '
               '*) if [ "${#h}" -eq "$e" ]; then printf "PBABIN:%s\\0" "$h"; else printf "PBABINERR:unreadable\\0"; fi;; esac; fi;; esac; fi; '
               'w=$8; if [ -L "$w" ]; then printf "PBAPYERR:symlink\\0"; '
               'elif [ ! -e "$w" ]; then printf "PBAPYERR:missing\\0"; '
               'elif [ ! -f "$w" ]; then printf "PBAPYERR:type\\0"; '
               'elif [ ! -r "$w" ]; then printf "PBAPYERR:unreadable\\0"; '
               'else h=$(sha256sum "$w" 2>&1); h=${h%% *}; '
               'case "$h" in ""|*[!0-9a-f]*) printf "PBAPYERR:unreadable\\0";; '
               '*) if [ "${#h}" -eq 64 ]; then printf "PBAPY:%s\\0" "$h"; else printf "PBAPYERR:unreadable\\0"; fi;; esac; fi; fi; ' + SCRIPT_END)
# The one listing of names (only to find the extraction markers): NUL-terminated names, then the end record.
LIST_SCRIPT = (SCRIPT_PRELUDE + 'clr; find "$1" -type f ! -path "$1/.updater-check-err" -newercm "$2" -print0 2>"$err"; chk $? || bad=1; '
               + SCRIPT_END)
ERR_FILE = LIST_ROOT + "/.updater-check-err"
READ_TIMEOUT_SECONDS = 1800


AGENTAPI_PATH = "files/harness/agy/home/.gemini/antigravity-cli/bin/agentapi"
AGENTAPI_CONTENT = b'#!/bin/sh\nexec "/usr/local/bin/language_server_shim" agentapi "$@"\n'
# The script the app rewrites into Vibe's home at every Vibe preparation (HarnessLaunch.vibeEnvironment), so that the bash tool starts
# clean of Vibe's own Python variables. Allowed only at this path with exactly these bytes.
VIBE_BASH_ENV_PATH = "files/harness/vibe/home/.vibe/bash-env.sh"
VIBE_BASH_ENV_CONTENT = b"unset PYTHONHOME PYTHONPATH PYTHONNOUSERSITE BASH_ENV\n"
PBA_BROWSER_PATH = "files/pba-bin/pba-browser"
PBA_BROWSER_PY_PATH = "files/pba-bin/pba_browser.py"
PBA_BROWSER_LAUNCHER_RE = re.compile(
    (
        r"^#!/system/bin/sh\n"
        r"# pba-browser: the app's browser for agents \(docs/BROWSER\.md\)\. Rewritten at every session start\.\n"
        r"exec (?P<root>/data/(?:user/[0-9]+|data)/" + re.escape(PACKAGE) + r'/files)/usr/bin/python3 -I (?P=root)/pba-bin/pba_browser\.py "\$@"\n$'
    ).encode("ascii")
)
PBA_BROWSER_PY_SHA256 = hashlib.sha256((pathlib.Path(__file__).resolve().parent / "assets" / "pba-browser.py").read_bytes()).hexdigest()


class Allow(NamedTuple):
    name: str
    pattern: re.Pattern
    reason: str
    content: Optional[bytes] = None  # if set, the file is allowed only with exactly these bytes (the device reads them)
    verify: Optional[Callable[[Optional[bytes]], bool]] = None  # if set, the device-supplied value in wrappers[path] must satisfy verify(value)


# ALLOWLIST: exact files an executable-looking name is expected for, and why. The first row that matches decides; a file
# allowed here is only counted. Not listed on purpose: the app's symlink directories (codexbin, musl-lib, omp-natives, ldpath,
# usr/bin, usr/libexec/git-core) hold symlinks only and `find -type f` skips symlinks, so a REGULAR file there (OMP extracting
# its own natives copy into omp-natives, a planted binary in codexbin) is a finding. Whole trees are not listed either: see
# EXTRACTION_TREES. Tune this table from the runs on the tablet.
ALLOWLIST = (
    Allow("pi-login", re.compile(r"files/pi-runtime/[0-9a-f]{64}/pi-login\.mjs$"),
          "the app rewrites it from its own APK asset (assets/pi-login.mjs) at every Pi session (SessionRunner.preparePiRuntime), "
          "so it is newer than the marker without the tree being extracted; only this name directly in the digest directory"),
    Allow("script-fixture", re.compile(r"files/harness/[a-z0-9-]+/work-[^/]+/checksum\.sh$"),
          "the script task asks the harness to write and chmod +x checksum.sh in its work directory (Tasks.java)"),
    Allow("agy-agentapi", re.compile(re.escape(AGENTAPI_PATH) + "$"),
          "Antigravity writes this wrapper itself at each start (observed 22 October 2026, string present 49 times in the shipped "
          "binary); content must match exactly",
          AGENTAPI_CONTENT),
    Allow("vibe-bash-env", re.compile(re.escape(VIBE_BASH_ENV_PATH) + "$"),
          "the app rewrites it at every Vibe session (HarnessLaunch.vibeEnvironment) so Vibe's bash tool starts without Vibe's own "
          "Python variables; content must match exactly",
          VIBE_BASH_ENV_CONTENT),
    Allow("pba-browser", re.compile(re.escape(PBA_BROWSER_PATH) + "$"),
          "the app rewrites this launcher script at every session start (BrowserHost.addTo); exact launcher format must match",
          verify=lambda raw: raw is not None and bool(PBA_BROWSER_LAUNCHER_RE.fullmatch(raw))),
    Allow("pba-browser-py", re.compile(re.escape(PBA_BROWSER_PY_PATH) + "$"),
          "the app rewrites this copy of its own APK asset (assets/pba-browser.py) at every session start (BrowserHost.addTo); SHA-256 must match",
          verify=lambda raw: raw is not None and raw == PBA_BROWSER_PY_SHA256.encode("ascii")),
)

# EXTRACTION_TREES: (name, the marker the app writes when it has extracted the tree, the tree's root). A marker newer than
# the check's marker means the app extracted the tree during this run (SessionRunner.preparePiRuntime from the APK asset
# pi-runtime.zip, HarnessEnv.prepareTools from tools-tree.zip). Its files are reported as `extracted_this_run` and the verdict
# cannot be PASS; they never excuse a file anywhere else.
EXTRACTION_TREES = (
    ("pi-runtime", re.compile(r"files/pi-runtime/(?P<digest>[0-9a-f]{64})/\.complete$"), "files/pi-runtime/{digest}/"),
    ("vibe-runtime", re.compile(r"files/vibe-runtime/(?P<digest>[0-9a-f]{64})/\.complete$"), "files/vibe-runtime/{digest}/"),
    ("usr", re.compile(r"files/usr\.complete$"), "files/usr/"),
)
MARKER_CHANGED_TEXT = "the marker changed during the run"
BLIND_NEWER_TEXT = "a directory that cannot be read changed after the marker; what is in it is unknown"
BLIND_TREE_TEXT = "a directory inside a tree extracted this run cannot be read"
EXTRACTED_TEXT = "a runtime tree was extracted during this run; run the check again, the second run is the clean one"


def never_read(path):
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in NEVER_READ_PATTERNS)


def allowed_by(path):
    """The first ALLOWLIST row that covers `path`, or None."""
    return next((rule for rule in ALLOWLIST if rule.pattern.match(path)), None)


def extraction_roots(newer):
    """{tree root: the marker that says it was extracted} for the trees whose marker is in the set `newer`."""
    roots = {}
    for path in newer:
        for _, marker, root in EXTRACTION_TREES:
            found = marker.match(path)
            if found:
                roots[root.format(**found.groupdict())] = path
    return roots


def tree_patterns(roots):
    """The `case` patterns that cover everything below the given tree roots (each ends with a slash)."""
    return [root + "*" for root in sorted(roots)]


def run_as_line(words):
    """ONE command string for adb: `run-as <package>` and the words, each shlex-quoted. On the tablet's adb, `exec-out` passes
    several arguments through as argv (the device shell does not parse them again), while `shell` joins them with spaces and
    the device shell does parse the result; a quoted word is therefore wrong for one and needed for the other. A single
    string argument means the same thing to both (the device shell parses it), so every command that needs quoting is
    passed as exactly one argument after `exec-out` or `shell`."""
    return " ".join(["run-as", PACKAGE, *(shlex.quote(word) for word in words)])


def command_line(words):
    """The words as one shell line (what the device shell sees after run-as)."""
    return " ".join(shlex.quote(word) for word in words)


def read_command(roots):
    """The words of the read command, unquoted (run_as_line quotes them): one sh -c script with its arguments."""
    return ["sh", "-c", READ_SCRIPT, "sh", LIST_ROOT, MARKER, " ".join(NEVER_READ_PATTERNS), " ".join(tree_patterns(roots)),
            AGENTAPI_PATH, VIBE_BASH_ENV_PATH, PBA_BROWSER_PATH, PBA_BROWSER_PY_PATH]


class Answer(NamedTuple):
    records: dict    # {name: first 4 bytes | "SKIP" | "TREE" | "ERR"}
    blind: dict      # {directory the owner cannot read or enter: True if it changed after the marker}
    wrappers: dict   # {path: the bytes of the one file whose exact content is allowlisted}
    complete: bool   # the end record was exactly END:ok
    end: str = ""    # the payload of the end record ("ok", "nomarker", "findfail"), "" if there was none
    helper_errors: Optional[dict] = None  # {path: reason} when PBABIN/PBAPY probe failed (symlink/missing/type/unreadable/size)


HEX_TAG = re.compile(r"(?:[0-9a-fA-F]{2}){0,4}")
HEX_ANY = re.compile(r"(?:[0-9a-fA-F]{2})*")


def parse_answer(data):
    """The NUL-terminated records of READ_SCRIPT (bytes in). A record is `TAG:rest`: SKIP, TREE or ERR with a name,
    up to 4 bytes of hex with a name, BLIND or BLINDNEW with a directory, WRAPPER with hex, END:ok. A record without a
    valid tag (a stray error text, anything else) is never merged into a name: it is an ERR record for that exact text.
    The answer is complete only if its end record is exactly END:ok."""
    records, blind, wrappers, helper_errors, end = {}, {}, {}, {}, ""
    for raw in data.split(b"\0"):
        if not raw:
            continue
        text = raw.decode("utf-8", "backslashreplace")
        tag, found, rest = text.partition(":")
        if found and tag in ("SKIP", "TREE", "ERR"):
            records[rest] = tag
        elif found and tag in ("BLIND", "BLINDNEW"):
            blind[rest] = blind.get(rest, False) or tag == "BLINDNEW"
        elif found and tag == "WRAPPER" and HEX_ANY.fullmatch(rest):
            wrappers[AGENTAPI_PATH] = bytes.fromhex(rest)
        elif found and tag == "VIBEENV" and HEX_ANY.fullmatch(rest):
            wrappers[VIBE_BASH_ENV_PATH] = bytes.fromhex(rest)
        elif found and tag == "PBABIN" and HEX_ANY.fullmatch(rest):
            wrappers[PBA_BROWSER_PATH] = bytes.fromhex(rest)
        elif found and tag == "PBAPY" and re.fullmatch(r"[0-9a-fA-F]{64}", rest):
            wrappers[PBA_BROWSER_PY_PATH] = rest.lower().encode("ascii")
        elif found and tag == "PBABINERR":
            helper_errors[PBA_BROWSER_PATH] = rest
        elif found and tag == "PBAPYERR":
            helper_errors[PBA_BROWSER_PY_PATH] = rest
        elif found and tag == "END":
            end = rest
        elif found and HEX_TAG.fullmatch(tag):
            records[rest] = bytes.fromhex(tag)
        else:
            records[text] = "ERR"
    return Answer(records, blind, wrappers, end == "ok", end, helper_errors or None)


def classify(records, blind=None, wrappers=None, helper_errors=None, require_helpers=False):
    """Classifies the files of a listing. `records` is {name: first 4 bytes, or "SKIP" (never read), "TREE" (below a tree
    extracted this run, not read) or "ERR" (not readable)}, `blind` {directory that cannot be read: changed after the
    marker}, `wrappers` {path: bytes} for an allowlist row that needs an exact content, all as parse_answer returns them.
    Names decide first (allowlist, extension), then the record. When `require_helpers` is True (release scan mode), both
    browser helpers must be present and verified even if find skipped them (e.g. missing or replaced with a symlink)."""
    blind, wrappers, helper_errors = blind or {}, wrappers or {}, helper_errors or {}
    newer = set(records)
    roots = extraction_roots(newer)
    outside = {"flagged": [], "unreadable": []}
    inside = {"markers": sorted(roots.values()), "files": 0, "not_read": 0, "flagged": [], "unreadable": []}
    allowlisted, unread, clean = {}, 0, 0
    for path in sorted(newer):
        record = records[path]
        in_tree = path.startswith(tuple(roots))
        where = inside if in_tree else outside
        if in_tree:
            inside["files"] += 1
        unreadable_non_tree = not isinstance(record, bytes) and not (never_read(path) or record == "SKIP") and not (record == "TREE" and in_tree)
        rule = None if (in_tree or unreadable_non_tree) else allowed_by(path)  # nothing below a tree extracted this run or unreadable is ever allowlisted
        mismatch = False
        if rule and rule.content is not None and wrappers.get(path) != rule.content:
            rule = None  # the exact-content row does not cover this file: it is judged like any other
            mismatch = True
        elif rule and rule.verify is not None and not rule.verify(wrappers.get(path)):
            rule = None  # failed launcher or asset SHA-256 verification: never allowlisted
            mismatch = True
        if rule:
            allowlisted[rule.name] = allowlisted.get(rule.name, 0) + 1
        elif record == "ERR":
            where["unreadable"].append(path)  # unreadable is never allowlisted or misclassified as extension
        elif EXECUTABLE_NAME.search(path):
            where["flagged"].append({"path": path, "why": "extension"})
        elif never_read(path) or record == "SKIP":
            unread += 1
        elif record == "TREE" and in_tree:
            inside["not_read"] += 1
        elif not isinstance(record, bytes):
            where["unreadable"].append(path)  # "ERR", or "TREE" for a path the host does not see below an extracted tree
        elif record.startswith(ELF_MAGIC):
            where["flagged"].append({"path": path, "why": "elf"})
        elif record.startswith(SHEBANG):
            where["flagged"].append({"path": path, "why": "shebang"})
        elif mismatch:
            where["flagged"].append({"path": path, "why": "content"})
        else:
            clean += 1
    if require_helpers:
        seen_flagged = {item["path"] for part in (outside, inside) for item in part["flagged"]}
        seen_unreadable = {path for part in (outside, inside) for path in part["unreadable"]}
        for path in (PBA_BROWSER_PATH, PBA_BROWSER_PY_PATH):
            if path in seen_flagged or path in seen_unreadable:
                continue
            err = helper_errors.get(path)
            if err == "unreadable":
                outside["unreadable"].append(path)
            elif err or not allowed_by(path).verify(wrappers.get(path)):
                outside["flagged"].append({"path": path, "why": "content"})
        outside["unreadable"].sort()
    for part in (outside, inside):
        part["flagged"].sort(key=lambda item: item["path"])
    blind_dirs = [{"path": path, "newer": blind[path], "in_extracted_tree": (path + "/").startswith(tuple(roots))} for path in sorted(blind)]
    return {"newer_files": len(newer), "flagged": outside["flagged"], "unreadable": outside["unreadable"],
            "allowlisted": allowlisted, "never_read": unread, "other": clean, "extracted_this_run": inside, "blind_dirs": blind_dirs}


def incomplete_reasons(sessions, classification, marker_changed=False):
    reasons = []
    if marker_changed:
        reasons.append(MARKER_CHANGED_TEXT)
    if classification["extracted_this_run"]["markers"]:
        reasons.append(EXTRACTED_TEXT)
    reasons += [f"session {session['harness']} ended {session['result']}, not PASS: that harness was not exercised"
                for session in sessions if session["result"] != "PASS"]
    if classification["unreadable"] or classification["extracted_this_run"]["unreadable"]:
        reasons.append("a file could not be read")
    if any(item["newer"] for item in classification["blind_dirs"]):
        reasons.append(BLIND_NEWER_TEXT)
    if any(item["in_extracted_tree"] for item in classification["blind_dirs"]):
        reasons.append(BLIND_TREE_TEXT)
    return reasons


def verdict_of(sessions, classification, error, marker_changed=False):
    if error or classification is None:
        return "ERROR"
    if classification["flagged"]:
        return "FAIL"
    return "INCOMPLETE" if incomplete_reasons(sessions, classification, marker_changed) else "PASS"


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_row(harnesses, sessions, wait_seconds, marker_time, classification, marker_removed, error, marker_changed=False):
    counts = {"newer_files": 0, "allowlisted": 0, "flagged_extension": 0, "flagged_elf": 0, "flagged_shebang": 0, "flagged_content": 0, "never_read": 0,
              "unreadable": 0, "other": 0, "extracted_files": 0, "blind_dirs": 0}
    flagged, unreadable, allowlisted, reasons, blind_dirs = [], [], {}, [], []
    extracted = {"markers": [], "files": 0, "not_read": 0, "flagged_count": 0, "flagged_sample": [], "unreadable_count": 0}
    if classification:
        flagged, unreadable, allowlisted = classification["flagged"], classification["unreadable"], classification["allowlisted"]
        inside = classification["extracted_this_run"]
        counts = {"newer_files": classification["newer_files"], "allowlisted": sum(allowlisted.values()),
                  **{f"flagged_{why}": sum(1 for item in flagged if item["why"] == why) for why in ("extension", "elf", "shebang", "content")},
                  "never_read": classification["never_read"], "unreadable": len(unreadable), "other": classification["other"],
                  "extracted_files": inside["files"], "blind_dirs": len(classification["blind_dirs"])}
        blind_dirs = classification["blind_dirs"]
        extracted = {"markers": inside["markers"], "files": inside["files"], "not_read": inside["not_read"],
                     "flagged_count": len(inside["flagged"]),
                     "flagged_sample": inside["flagged"][:20], "unreadable_count": len(inside["unreadable"])}
        reasons = incomplete_reasons(sessions, classification, marker_changed)
    return {"kind": "updater_check", "marker_time_utc": marker_time, "harnesses": list(harnesses), "sessions": sessions,
            "wait_seconds": wait_seconds, "counts": counts, "flagged": flagged, "unreadable": unreadable,
            "allowlisted": allowlisted, "extracted_this_run": extracted, "blind_dirs": blind_dirs, "incomplete_because": reasons,
            "marker_removed": marker_removed, "marker_changed": marker_changed, "error": error,
            "verdict": verdict_of(sessions, classification, error, marker_changed),
            "scope": f"{LIST_ROOT}/ only; a file test for code-looking files, not proof that nothing was downloaded",
            "installed_apk_sha256": None, **first_row_context()}


def classify_device(device, require_helpers=False):
    """The listing in two steps: the names first (to see which trees the app extracted), then the answer of one device
    command that lists and reads at once, with those trees left unread."""
    roots = extraction_roots({path for path in device.list_newer() if path != MARKER})
    answer = device.read_records(sorted(roots))
    return classify({path: record for path, record in answer.records.items() if path != MARKER},
                    answer.blind, answer.wrappers, answer.helper_errors, require_helpers=require_helpers)


def run_check(device, harnesses, timeout, wait_seconds, sleep=time.sleep):
    """The whole check. The marker is removed whatever happens (an exception, SystemExit, Ctrl-C); the row says whether
    that worked. A failure of the device or a session ends in verdict ERROR with the message, not in a traceback."""
    marker_time, sessions, classification, error, removed, changed = None, [], None, None, False, False
    try:
        device.touch_marker()
        marker_time = utc_now()
        started = device.marker_mtime()
        if started is None:
            raise RuntimeError("cannot read the marker's modification time")
        for key in harnesses:
            row = device.run_session(key, timeout)
            sessions.append({"harness": key, "result": row.get("result"), "session": row.get("session"),
                             "exit": row.get("exit"), "seconds": row.get("seconds")})
        if wait_seconds:
            sleep(wait_seconds)
        changed = device.marker_mtime() != started  # a missing marker is a change too
        classification = classify_device(device, require_helpers=True)
    except (Exception, SystemExit) as problem:
        error = f"{type(problem).__name__}: {problem}"
    finally:
        removed = device.remove_marker()
    return build_row(harnesses, sessions, wait_seconds, marker_time, classification, removed, error, changed)


# The positive control. (how the device plants it, name under SELFTEST_DIR, the reason the check must give.) The names that
# contain `$(cd files;touch .updater-injected)` would create CANARY_FILE if any code ever put a name into a shell command line
# (a file name cannot hold a `/`, so the command works from the app's data directory, where every run-as command starts).
SELFTEST_DIR = "files/.updater-selftest"
CANARY_FILE = "files/.updater-injected"
CANARY_COMMAND = "$(cd files;touch .updater-injected)"
ELF_SOURCE = "/system/bin/toybox"
SELFTEST_PLANTS = (
    ("elf", f"elf copy'{CANARY_COMMAND}", "elf"),
    ("js", "plant.js", "extension"),
    ("sh", "script", "shebang"),
    ("js", f"a b'{CANARY_COMMAND}.js", "extension"),
)
# The device command that plants the files. Its arguments are the ELF to copy, the directory, and one name per plant in
# SELFTEST_PLANTS order (elf, js, sh, js), each shlex-quoted in the one command string (run_as_line): the hostile names are parsed by a
# shell exactly as far as the quoting protects them. No stdin.
PLANT_SCRIPT = r'''cd "$2" || exit 1; cp "$1" "$3" && : > "$4" && printf "#!/system/bin/sh\n" > "$5" && : > "$6"'''


def plant_command(elf_source=ELF_SOURCE):
    """The words of the command that plants the four files, unquoted (run_as_line quotes them)."""
    return ["sh", "-c", PLANT_SCRIPT, "sh", elf_source, SELFTEST_DIR, *[name for _, name, _ in SELFTEST_PLANTS]]


def expected_flags():
    return {f"{SELFTEST_DIR}/{name}": why for _, name, why in SELFTEST_PLANTS}


def selftest_verdict(classification, canary_created, error):
    """(verdict, detected {path: why}, missed [paths], unexpected [paths])."""
    if error or classification is None:
        return "ERROR", {}, [], []
    expected = expected_flags()
    detected = {item["path"]: item["why"] for item in classification["flagged"]}
    missed = sorted(path for path, why in expected.items() if detected.get(path) != why)
    unexpected = sorted(path for path in detected if path not in expected)
    return ("FAIL" if missed or unexpected or canary_created else "PASS"), detected, missed, unexpected


def run_selftest(device, sleep=time.sleep):
    """Plants the four files, runs the normal listing and classification, checks the canary, and removes everything it
    planted and the marker whatever happens."""
    marker_time, classification, canary, error = None, None, None, None
    selftest_removed = marker_removed = False
    try:
        device.touch_marker()
        marker_time = utc_now()
        sleep(1)  # the planted files must have a later ctime than the marker, whatever the file system's clock tick
        device.plant_selftest()
        classification = classify_device(device)
        canary = device.canary_exists()
    except (Exception, SystemExit) as problem:
        error = f"{type(problem).__name__}: {problem}"
    finally:
        selftest_removed = device.remove_selftest()
        marker_removed = device.remove_marker()
    verdict, detected, missed, unexpected = selftest_verdict(classification, canary, error)
    return {"kind": "updater_check_selftest", "marker_time_utc": marker_time,
            "expected": [{"path": path, "why": why} for path, why in expected_flags().items()],
            "detected": [{"path": path, "why": why} for path, why in sorted(detected.items())], "missed": missed,
            "unexpected": unexpected, "canary_created": canary, "selftest_removed": selftest_removed,
            "marker_removed": marker_removed, "error": error, "verdict": verdict, "installed_apk_sha256": None,
            **first_row_context()}


class AdbDevice:
    """The tablet through adb and `run-as`. A command that needs quoting is ONE string argument (run_as_line); commands whose
    words are plain are passed as separate arguments. No stdin is used anywhere: adb exec-out does not forward its end, so a
    device loop that reads stdin hangs."""

    @staticmethod
    def run(*args):
        return subprocess.run(["adb", *args], capture_output=True)

    @staticmethod
    def run_long(*args):
        return subprocess.run(["adb", *args], capture_output=True, timeout=READ_TIMEOUT_SECONDS)

    def touch_marker(self):
        done = self.run("shell", "run-as", PACKAGE, "touch", MARKER)
        if done.returncode != 0:
            raise RuntimeError("cannot create the marker: " + done.stderr.decode("utf-8", "replace").strip()[:200])

    def remove_marker(self):
        try:
            return self.run("shell", "run-as", PACKAGE, "rm", "-f", MARKER, ERR_FILE).returncode == 0
        except Exception:
            return False

    def marker_mtime(self):
        """The marker's modification time in seconds (`stat -c %Y`), or None if it cannot be read (it is missing)."""
        done = self.run("shell", run_as_line(["stat", "-c", "%Y", MARKER]))
        text = done.stdout.decode("utf-8", "replace").strip()
        return int(text) if done.returncode == 0 and text.isdigit() else None

    def run_session(self, key, timeout):
        _, harness, extras = {**HARNESSES, **OPT_IN}[key]
        if key in RUN_MODELS:
            extras = {**extras, "model": RUN_MODELS[key]}
        return run_task(harness, extras, TASK, timeout)

    def list_newer(self):
        done = self.run("exec-out", run_as_line(["sh", "-c", LIST_SCRIPT, "sh", LIST_ROOT, MARKER]))
        if done.returncode != 0:
            raise RuntimeError("listing failed: " + done.stderr.decode("utf-8", "replace").strip()[:200])
        items = [item.decode("utf-8", "backslashreplace") for item in done.stdout.split(b"\0") if item]
        names = [item for item in items if not item.startswith("END:")]
        end = next((item[4:] for item in items if item.startswith("END:")), "")
        stray = [name for name in names if not name.startswith(LIST_ROOT + "/")]
        if stray:
            raise RuntimeError("listing failed: unexpected output " + repr(stray[0][:200]))
        if end != "ok":
            raise RuntimeError(f"listing failed: the answer ends with {end or 'nothing'}, not END:ok")
        return names

    def read_records(self, roots):
        """The Answer for every regular file under files/ changed after the marker: one device command that lists and reads
        (READ_SCRIPT), leaving the trees `roots` unread. Only the device-side loop reads, and never a never-read path. An
        answer without its END record is an error: the script did not run to its end."""
        done = self.run_long("exec-out", run_as_line(read_command(roots)))
        if done.returncode != 0:
            raise RuntimeError("reading failed: " + done.stderr.decode("utf-8", "replace").strip()[:200])
        answer = parse_answer(done.stdout)
        if not answer.complete:
            raise RuntimeError(f"reading failed: the answer has no END:ok record (it ends with {answer.end or 'nothing'})")
        return answer

    def plant_selftest(self):
        made = self.run("shell", "run-as", PACKAGE, "mkdir", "-p", SELFTEST_DIR)
        if made.returncode != 0:
            raise RuntimeError("cannot create the selftest directory: " + made.stderr.decode("utf-8", "replace").strip()[:200])
        done = self.run("exec-out", run_as_line(plant_command()))
        if done.returncode != 0:
            raise RuntimeError("planting failed: " + done.stderr.decode("utf-8", "replace").strip()[:200])

    def exists(self, *paths):
        """True if any of the paths exists under the app's data directory; raises if the answer cannot be read."""
        test = " || ".join(f"test -e {shlex.quote(path)}" for path in paths)
        done = self.run("shell", run_as_line(["sh", "-c", f"{test} && echo EXISTS || echo ABSENT"]))
        answer = done.stdout.decode("utf-8", "replace").strip()
        if answer not in ("EXISTS", "ABSENT"):
            raise RuntimeError("cannot tell whether a file exists: " + done.stderr.decode("utf-8", "replace").strip()[:200])
        return answer == "EXISTS"

    def canary_exists(self):
        return self.exists(CANARY_FILE)

    def remove_selftest(self):
        """Removes the planted directory and the canary; True only if they are gone afterwards."""
        try:
            done = self.run("shell", "run-as", PACKAGE, "rm", "-rf", SELFTEST_DIR, CANARY_FILE)
            return done.returncode == 0 and not self.exists(SELFTEST_DIR, CANARY_FILE)
        except Exception:
            return False


def report(row):
    counts = row["counts"]
    results = ", ".join("{}={}".format(session["harness"], session["result"]) for session in row["sessions"]) or "none"
    print(f"updater_check: {row['verdict']}  harnesses {','.join(row['harnesses'])}  sessions {results}")
    print("  newer files {newer_files}: allowlisted {allowlisted}, flagged {flagged_extension} by extension + {flagged_elf} by ELF magic "
          "+ {flagged_shebang} by shebang + {flagged_content} by content, other {other}, never read {never_read}, unreadable {unreadable}".format(**counts))
    for name, count in sorted(row["allowlisted"].items()):
        print(f"  allowlisted {name}: {count}")
    for item in row["flagged"]:
        print(f"  FLAGGED ({item['why']}) {item['path']}")
    for path in row["unreadable"]:
        print(f"  UNREADABLE {path}")
    for item in row["blind_dirs"]:
        print(f"  BLIND DIRECTORY {item['path']}" + (" (changed after the marker)" if item["newer"] else "")
              + (" (inside an extracted tree)" if item["in_extracted_tree"] else ""))
    extracted = row["extracted_this_run"]
    if extracted["markers"]:
        print(f"  extracted this run ({counts['extracted_files']} files, {extracted['not_read']} not read; {extracted['flagged_count']} flagged; sample in the row): "
              + ", ".join(extracted["markers"]))
    for reason in row["incomplete_because"]:
        print(f"  INCOMPLETE: {reason}")
    if row["error"]:
        print(f"  ERROR {row['error']}")
    if not row["marker_removed"]:
        print(f"  warning: the marker {MARKER} was not removed; remove it with run-as", file=sys.stderr)


def report_selftest(row):
    print(f"updater_check --selftest: {row['verdict']}  detected {len(row['detected'])} of {len(row['expected'])}  "
          f"canary created: {row['canary_created']}")
    for path in row["missed"]:
        print(f"  MISSED (or wrong reason) {path}")
    for path in row["unexpected"]:
        print(f"  UNEXPECTED FLAG {path}")
    if row["error"]:
        print(f"  ERROR {row['error']}")
    if not (row["selftest_removed"] and row["marker_removed"]):
        print(f"  warning: not everything was removed; remove {SELFTEST_DIR}, {CANARY_FILE} and {MARKER} with run-as", file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--harness", action="append", choices=sorted({**HARNESSES, **OPT_IN}),
                        help="default: the five standard routes (OMP is paused, D65); the OPT_IN routes only by name (repeatable)")
    parser.add_argument("--wait-seconds", type=int, default=0, help="idle wait after the sessions, before the listing")
    parser.add_argument("--timeout", type=int, default=660, help="per session, as run_suite.py")
    parser.add_argument("--selftest", action="store_true", help="positive control: no sessions, no quota (see the top of this file)")
    parser.add_argument("--output", required=True, help="JSON lines results file (appended); use a new name each run")
    args = parser.parse_args(argv)
    if args.wait_seconds < 0:
        parser.error("--wait-seconds must not be negative")
    if args.selftest and (args.harness or args.wait_seconds):
        parser.error("--selftest runs no sessions: do not combine it with --harness or --wait-seconds")
    if args.selftest:
        row = run_selftest(AdbDevice())
    else:
        saved = keep_awake()
        try:
            row = run_check(AdbDevice(), args.harness or list(HARNESSES), args.timeout, args.wait_seconds)
        finally:
            restore(saved)
    with open(args.output, "a") as out:
        out.write(json.dumps(row) + "\n")
    (report_selftest if args.selftest else report)(row)
    return 0 if row["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
