"""One line per test cell, across every runner: what ran, on which commit and build, and how it ended.

The ledger answers "what has already passed on this commit or this APK, and what is still owed" (scripts/testplan.py `owed`).
It sits beside the suites' own result files, which stay the evidence; a ledger row points at its file.

Row fields (all runners): utc, commit, dirty, backend ("app" | "vm" | "ws" | "emu" | "oppo": the OPPO as the client, D104), runner, harness, task, result, seconds,
build ({"apk_sha256": ...} for the app, {"agentd": ..., "harness_version": ...} for the VM, {} for the workstation), file.
`dirty` is True when the checkout had a tracked change (staged or not) or an untracked file that git does not ignore, False when it had
none, None when git could not say; a reader must treat None as dirty. A runner may add fields through `extra`; acp_suite adds run_id,
run_verdict, detail and own_result (its rows are written when the harness run ends, and are RUN_NOT_CLEAN when it was interrupted or did
not clean up); vibe_device_test adds install_skipped and writes PASS_NO_INSTALL for a run whose install was skipped.

Location: $PBA_LEDGER, else ~/.phone-based-agent-android-lab-auth/results/ledger.jsonl. PBA_LEDGER=off disables writing
(workstation tests that drive a runner in-process set it, so fake runs never land in the real ledger).
"""

import datetime
import fcntl
import json
import os
import pathlib
import subprocess

REPO = pathlib.Path(__file__).resolve().parents[2]
DEFAULT = pathlib.Path.home() / ".phone-based-agent-android-lab-auth" / "results" / "ledger.jsonl"
FIELDS = ("utc", "commit", "dirty", "backend", "runner", "harness", "task", "result", "seconds", "build", "file")


def path():
    """The ledger file, or None when writing is off."""
    value = os.environ.get("PBA_LEDGER", "")
    if value == "off":
        return None
    return pathlib.Path(value) if value else DEFAULT


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def git_state(repo=REPO):
    """(commit, dirty) of the checkout the runner was started from: dirty counts tracked changes and untracked files that are not git-ignored;
    (None, None) outside git or when git fails."""
    try:
        commit = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10, check=True).stdout.strip()
        status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=normal"],
                                capture_output=True, text=True, timeout=10, check=True).stdout
        return commit, bool(status.strip())
    except (OSError, subprocess.SubprocessError):
        return None, None


_STATE = {}


def append(*, backend, runner, harness, task, result, seconds=None, build=None, file=None, repo=REPO, utc=None, extra=None):
    """Appends one row, plus the fields of `extra` (they cannot replace the standard ones). Never raises: a ledger problem must not change a
    suite's result, so it returns the error text instead."""
    target = path()
    if target is None:
        return None
    try:
        if repo not in _STATE:
            _STATE[repo] = git_state(repo)
        commit, dirty = _STATE[repo]
        row = {"utc": utc or utc_now(), "commit": commit, "dirty": dirty, "backend": backend, "runner": runner, "harness": harness,
               "task": task, "result": result, "seconds": seconds, "build": build or {}, "file": str(file) if file else None}
        for key, value in (extra or {}).items():
            row.setdefault(key, value)
        target.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(row, sort_keys=True) + "\n"
        with open(target, "a") as out:
            fcntl.flock(out, fcntl.LOCK_EX)
            out.write(line)
            out.flush()
        return None
    except Exception as error:  # noqa: BLE001 - see the docstring
        return f"ledger: {error}"


def read(ledger=None):
    """Every row of the ledger, oldest first; a torn or foreign line is skipped."""
    target = pathlib.Path(ledger) if ledger else path()
    if target is None or not target.exists():
        return []
    rows = []
    for line in target.read_text(errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows
