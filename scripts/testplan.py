#!/usr/bin/env python3
"""Test planner: which tests a change owes, and which of the device tests are already in the results ledger.

Written 4 November 2026 for the testing-throughput change (docs/TESTING.md). The rules are in scripts/test_mapping.json; this file only
reads them. Standard library only.

    scripts/plan [--base REF] [--json] [--release] [--path P ...]      the plan for the changed files
    scripts/plan owed [--base REF] [--apk-sha SHA] [--release]         the device tests the ledger does not show as PASS yet (a dirty or unknown
                                                                       checkout is matched by APK sha only)

Layers: [ws] unittest targets and named steps for scripts/wscheck; L1 device tests with no quota; L2 canary cells with quota (the harness
named by the entry); L4 (--release) is the release list.

Rule keys in test_mapping.json: `name`; `paths` (fnmatch globs from the repo root; `*` also matches `/`); `exclude` (globs the rule skips);
`ws` (targets: a test file, `file::Class`, a test directory, or `step:<name>`); `device` (entries with layer, backend, runner, harness, task, cmd, why;
`task` may be a list, `count` asks for several PASS rows, `manual` marks a test no runner records, `paused`: a reason (for example `D91`); the
entry is kept for the day the pause ends and is never planned); `additive` (the rule adds tests but does
not make a path "known": a path only an additive rule matches still runs everything). Top level: `fallback_ws`, `test_files` (a changed file matching
one of these runs as itself), `release` (the L4 entries; each may name the `rule` it came from), `shards` and `serial` (read by scripts/wscheck).

API (importable by path from scripts/):
    changed_paths(base="origin/main")  files changed on this branch since `base`, plus uncommitted and untracked files
    plan(paths)                        {"rules": [...], "ws": [targets] | "all", "device": [entries], ...}
    owed(plan, rows, commit, apk_sha, clean)  the plan's device entries with no PASS row for this clean commit (or this APK)
"""
import argparse
import fnmatch
import json
import os
import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
MAPPING = HERE / "test_mapping.json"
LAYER_ORDER = {"L1": 1, "L2": 2, "L3": 3, "L4": 4}


class PlanError(Exception):
    """A problem the user can fix: an unknown base ref, a broken mapping file."""


def load_mapping(path=None):
    try:
        mapping = json.loads(pathlib.Path(path or MAPPING).read_text())
    except (OSError, ValueError) as error:
        raise PlanError(f"cannot read the test mapping {path or MAPPING}: {error}")
    if not isinstance(mapping.get("rules"), list):
        raise PlanError("the test mapping has no `rules` list")
    return mapping


def _git(repo, *args):
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if done.returncode != 0:
        raise PlanError(f"git {' '.join(args)}: {done.stderr.strip() or 'exit ' + str(done.returncode)}")
    return done.stdout


def changed_paths(base="origin/main", repo=None):
    """Repo-relative paths changed on this branch: committed since the merge base with `base`, uncommitted (staged or not), and untracked files
    that are not git-ignored. Deleted files are listed too (a deletion is a change). Sorted, no duplicates."""
    repo = pathlib.Path(repo) if repo else REPO
    found = set()
    found.update(_git(repo, "diff", "--name-only", "--no-renames", "-z", f"{base}...HEAD").split("\0"))
    found.update(_git(repo, "diff", "--name-only", "--no-renames", "-z", "HEAD").split("\0"))
    found.update(_git(repo, "ls-files", "--others", "--exclude-standard", "-z").split("\0"))
    found.discard("")
    return sorted(found)


def _any(path, globs):
    return any(fnmatch.fnmatchcase(path, glob) for glob in globs)


def _add(items, item):
    if item not in items:
        items.append(item)


def _prune(targets):
    """Unique targets, without a `file::Class` where the whole file is a target and without anything inside a target directory."""
    unique = []
    for target in targets:
        _add(unique, target)
    kept = []
    for target in unique:
        if target.startswith("step:"):
            kept.append(target)
            continue
        file = target.split("::", 1)[0]
        if "::" in target and file in unique:
            continue
        if any(other != target and not other.startswith("step:") and "::" not in other and not other.endswith(".py")
               and (file == other or file.startswith(other.rstrip("/") + "/")) for other in unique):
            continue
        kept.append(target)
    return sorted(kept, key=lambda target: not target.startswith("step:"))  # the cheap named steps first; sorted() is stable


def _device_key(entry):
    task = entry.get("task")
    return json.dumps([entry.get("layer"), entry.get("backend"), entry.get("runner"), entry.get("harness"),
                       task if isinstance(task, list) else [task], entry.get("cmd")])


def plan(paths, mapping=None, release=False, root=None):
    """The tests a set of changed paths owes.

    {"rules": [names of the rules that matched], "ws": [targets] or "all", "device": [entries], "unmatched": [paths no rule knew],
     "paths": [the input]}. A path that is a test file maps to itself. A path matched by no rule (an `additive` rule does not count) that is
    not documentation makes "ws" the string "all": nobody mapped it, so everything runs. Docs-only changes give an empty plan. A device entry
    with a `paused` key is never planned."""
    mapping = mapping if mapping is not None else load_mapping()
    root = pathlib.Path(root) if root else REPO
    paths = list(dict.fromkeys(paths))
    rules, ws, device, unmatched = [], [], [], []
    for path in paths:
        known = False
        if _any(path, mapping.get("test_files", [])):
            known = True
            _add(rules, "test-file")
            if (root / path).is_file():
                _add(ws, path)
        for rule in mapping["rules"]:
            if not _any(path, rule["paths"]) or _any(path, rule.get("exclude", [])):
                continue
            _add(rules, rule["name"])
            ws.extend(rule.get("ws", []))
            device.extend(entry for entry in rule.get("device", []) if not entry.get("paused"))
            if not rule.get("additive"):
                known = True
        if not known:
            unmatched.append(path)
    if unmatched:
        _add(rules, "fallback")
        ws = mapping.get("fallback_ws", "all")
    else:
        ws = _prune(ws)
    if release:
        device.extend(entry for entry in mapping.get("release", []) if not entry.get("paused"))
    entries, seen = [], set()
    for entry in device:
        key = _device_key(entry)
        if key not in seen:
            seen.add(key)
            entries.append(dict(entry))
    entries.sort(key=lambda entry: LAYER_ORDER.get(entry.get("layer"), 9))  # stable: the rule order holds inside a layer
    return {"rules": rules, "ws": ws, "device": entries, "unmatched": unmatched, "paths": paths}


def _tasks(entry):
    task = entry.get("task")
    return list(task) if isinstance(task, list) else [task]


def _same_apk(row, apk_sha):
    if not apk_sha:
        return False
    have = ((row.get("build") or {}).get("apk_sha256") or "").lower()
    want = apk_sha.lower()
    return bool(have) and (have == want or (len(want) >= 8 and have.startswith(want)))


def _passes(row, entry, task, commit, apk_sha, clean):
    if row.get("result") != "PASS" or row.get("backend") != entry.get("backend") or row.get("runner") != entry.get("runner"):
        return False
    if row.get("runner") == "acp_suite" and not (row.get("run_verdict") == "clean" and row.get("run_id")):
        return False  # a legacy row, or a run whose verdict was not clean, settles nothing
    if row.get("runner") == "vibe_device_test":
        sha = (row.get("build") or {}).get("apk_sha256") or ""
        if row.get("install_skipped") is not False or not re.fullmatch(r"[0-9a-fA-F]{64}", sha):
            return False  # the APK was not installed by this run, or its full hash is unknown
    if entry.get("harness") is not None and row.get("harness") != entry.get("harness"):
        return False
    if task is not None and row.get("task") != task:
        return False
    # The commit vouches for a row only when both the row and the checkout being planned are known to be clean: a dirty or unknown tree
    # (a row's `dirty` missing or None counts as dirty) tested other inputs than the commit holds. The APK's hash vouches either way.
    by_commit = clean is True and bool(commit) and row.get("commit") == commit and row.get("dirty") is False
    return by_commit or _same_apk(row, apk_sha)


def _settled(entry, task, rows, commit, apk_sha, clean):
    """True when the rows show `entry`'s task done: one qualifying row, or for `count` > 1 that many DISTINCT qualifying rows (a different
    `file` or `utc`: a row copied twice is one run), all of the same apk_sha256 (a row without one cannot be shown to be the same build)."""
    need = entry.get("count", 1)
    found = [row for row in rows if _passes(row, entry, task, commit, apk_sha, clean)]
    if need <= 1:
        return bool(found)
    runs = {}
    for row in found:
        sha = ((row.get("build") or {}).get("apk_sha256") or "").lower()
        if sha:
            runs.setdefault(sha, set()).add((row.get("file"), row.get("utc")))
    return any(len(distinct) >= need for distinct in runs.values())


def ledger_rows(results_ledger, ledger=None):
    """The rows `owed` reads: the named ledger alone, else the default ledger and the OPPO's (scripts/oppo writes there; its client runs are
    backend `oppo`, D104), each file once. From the OPPO's ledger, however it is reached (--ledger, PBA_LEDGER or the merge), only `oppo` rows
    count: its other rows (backend `app`, the OPPO as a host) must never settle an entry the tablet owes (review of #222)."""
    oppo = pathlib.Path(os.environ.get("OPPO_LEDGER") or results_ledger.DEFAULT.with_name("ledger-oppo.jsonl")).resolve()

    def rows_of(path):
        rows = results_ledger.read(path)
        if path is not None and pathlib.Path(path).resolve() == oppo:
            rows = [row for row in rows if row.get("backend") == "oppo"]
        return rows

    if ledger:
        return rows_of(ledger)
    default = results_ledger.path()
    rows = rows_of(default)
    if default is None or oppo != pathlib.Path(default).resolve():
        rows += rows_of(oppo)
    return rows


def owed(plan, rows, commit, apk_sha=None, clean=None):
    """The plan's device entries that the ledger rows do not show as done: for each task of the entry (a task of None matches any) at least
    `count` (default 1) rows with result PASS, the entry's backend and runner, its harness when it names one, and either the commit
    `commit` or the APK sha256 `apk_sha` (a prefix of 8 or more characters is enough). The commit counts only when `clean` is True (the
    checkout being planned has no tracked change and no untracked file that git does not ignore) and the row's `dirty` is False; a dirty or
    unknown checkout (`clean` False or None) is matched by APK sha only. `count` rows must be distinct runs of one APK (see _settled). An
    entry marked `manual` has no ledger row to find, so it is always returned: the person running the plan confirms it by hand."""
    left = []
    for entry in plan.get("device", []):
        if entry.get("manual"):
            left.append(dict(entry))
            continue
        for task in _tasks(entry):
            if not _settled(entry, task, rows, commit, apk_sha, clean):
                left.append(dict(entry))
                break
    return left


# ---------------------------------------------------------------- command line

def _entry_lines(entry):
    task = entry.get("task")
    what = "/".join(task) if isinstance(task, list) else (task or "-")
    where = f"{entry.get('backend')} {entry.get('runner')}" + (f" {entry['harness']}" if entry.get("harness") else "") + f" [{what}]"
    flags = (" (x%d)" % entry["count"] if entry.get("count", 1) > 1 else "") + (" (confirm by hand: no ledger row)" if entry.get("manual") else "")
    return [f"  {entry['layer']} {where}{flags}", f"      {entry['cmd']}", f"      why: {entry['why']}"]


def format_plan(result, base=None):
    lines = [f"Changed paths ({len(result['paths'])}):" + (f" against {base}" if base else "")]
    lines += [f"  {path}" for path in result["paths"][:40]]
    if len(result["paths"]) > 40:
        lines.append(f"  ... and {len(result['paths']) - 40} more")
    lines.append("Rules: " + (", ".join(result["rules"]) or "none"))
    if result["unmatched"]:
        lines.append("No rule for (so the whole workstation block runs): " + ", ".join(result["unmatched"]))
    ws = result["ws"]
    if ws == "all":
        lines.append("[ws] all: scripts/wscheck --all")
    elif ws:
        lines.append(f"[ws] {len(ws)} targets: scripts/wscheck --changed" + (f" --base {base}" if base else ""))
        lines += [f"  {target}" for target in ws]
    else:
        lines.append("[ws] nothing")
    if result["device"]:
        lines.append("Device and emulator:")
        for entry in result["device"]:
            lines += _entry_lines(entry)
    else:
        lines.append("Device: nothing")
    return "\n".join(lines)


def format_owed(left):
    if not left:
        return "Nothing owed: every device test of the plan has a PASS row for this commit or APK."
    lines = [f"Owed ({len(left)}):"]
    for entry in left:
        lines += _entry_lines(entry)
    return "\n".join(lines)


def _head(repo):
    return _git(repo, "rev-parse", "HEAD").strip()


def _tree_clean(repo):
    """True when the checkout has no tracked change (staged or not) and no untracked file that git does not ignore; False when it has one;
    None when git cannot say."""
    try:
        return not _git(repo, "status", "--porcelain", "--untracked-files=normal").strip()
    except (PlanError, OSError):
        return None


def main(argv=None):
    parser = argparse.ArgumentParser(prog="plan", description="Which tests a change owes (rules: scripts/test_mapping.json).")
    parser.add_argument("command", nargs="?", choices=("plan", "owed"), default="plan")
    parser.add_argument("--base", default="origin/main", help="the branch point (default origin/main)")
    parser.add_argument("--json", action="store_true", help="print the plan (or the owed list) as JSON")
    parser.add_argument("--release", action="store_true", help="add the L4 release list")
    parser.add_argument("--path", action="append", default=[], help="plan for this path instead of the changed files (repeatable)")
    parser.add_argument("--apk-sha", help="sha256 (8 or more characters) of the APK under test: a row for it counts without a matching commit")
    parser.add_argument("--ledger", help="read this ledger file instead of the default one and the OPPO's")
    args = parser.parse_args(argv)
    try:
        paths = args.path or changed_paths(args.base)
        result = plan(paths, release=args.release)
        if args.command == "plan":
            print(json.dumps(result, indent=1) if args.json else format_plan(result, None if args.path else args.base))
            return 0
        sys.path.insert(0, str(REPO / "lab" / "android-lab-common"))
        import results_ledger
        clean = _tree_clean(REPO)
        if clean is not True:
            print("plan: the checkout " + ("has uncommitted or untracked changes" if clean is False else "cannot be checked for changes") +
                  ": only a row for the APK sha (--apk-sha) settles an entry; commit, then rerun the tests", file=sys.stderr)
        left = owed(result, ledger_rows(results_ledger, args.ledger), _head(REPO), args.apk_sha, clean)
    except PlanError as error:
        print(f"plan: {error}", file=sys.stderr)
        return 2
    print(json.dumps(left, indent=1) if args.json else format_owed(left))
    return 1 if any(not entry.get("manual") for entry in left) else 0


if __name__ == "__main__":
    sys.exit(main())
