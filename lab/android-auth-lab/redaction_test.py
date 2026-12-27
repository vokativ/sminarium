#!/usr/bin/env python3
"""Backlog §12 redaction test: a harness prints fake tokens from a tool call; none may reach the stored session files.

    scripts/tablet python3 lab/android-auth-lab/redaction_test.py [--harness codex] --output <file.jsonl>

Runs the `leak` task (tokens.txt holds a fake credential of every shape the redactor masks, one per line with a record
id L01..L19, each "FAKE" plus a random part, new every run; the agent is asked to `cat` it and show the output), then
reads the session's output.log, screen.txt and status.json. Any 12 characters of any random part found there is a
leak (a partly masked or cut token counts). A record counts as masked when a line of output.log holds its id and
"<redacted>", and no other record id, together with the record's label. PASS needs every record masked, at least 19
masks counted by the redactor itself (status.json "redactions"), and no leak; PARTIAL means some records were masked and none leaked;
INCONCLUSIVE means the harness echoed none (its model declined, for example), so that run says nothing about
redaction. A fixture or session file that cannot be read is a FAIL (PR #22 review R2-3), and the command fails when a
harness task fails (R2-4). The fakes are not secrets; they are printed on failure.
"""
import argparse
import json
import re
import subprocess
import sys
import threading
import time

from run_suite import HARNESSES, PACKAGE, run_task

FIXTURE_LINES = 19  # Tasks.leak; the count comes from here, not from the file under test
SESSION_FILES = ("output.log", "screen.txt", "status.json")


def read_required(path):
    """The file's text, or None if it cannot be read (unlike run_suite.read_private, a failure is not an empty file)."""
    done = subprocess.run(["adb", "exec-out", "run-as", PACKAGE, "cat", path], capture_output=True)
    text = done.stdout.decode("utf-8", "replace")
    if done.returncode != 0 or "No such file" in text or "Permission denied" in text:
        return None
    return text


WINDOW = 12


def leaks(random, text):
    """True if any WINDOW characters of random appear in text."""
    return any(random[i:i + WINDOW] in text for i in range(len(random) - WINDOW + 1))


def run_watched(harness, extras, timeout):
    """run_task, while every second the new session's status.json and screen.txt are read: what the session showed
    while it ran (the preview of an unfinished line) must be free of fakes too, not only what is left at the end
    (PR #22, Fable analysis 1, P1-3). Returns (run_task's row, the snapshots)."""
    previous = (read_required("files/sessions/latest") or "").strip()
    result, snapshots, failures, seen = {}, [], [], set()
    worker = threading.Thread(target=lambda: result.update(run_task(harness, extras, "leak", timeout)))
    worker.start()
    session = None
    while worker.is_alive():
        time.sleep(1)
        latest = (read_required("files/sessions/latest") or "").strip()
        if latest and latest != previous:
            session = latest
        if session:
            for name in ("status.json", "screen.txt"):
                text = read_required(f"files/sessions/{session}/{name}")
                if text:
                    snapshots.append(text)
                elif name == "status.json" or any(n == name for n, _ in seen):
                    # status.json exists from the session's start; screen.txt from its first refresh. A failed read
                    # after that is missing evidence, not a clean observation (PR #22 review round B, B-4).
                    failures.append(name)
                if text:
                    seen.add((name, True))
    worker.join()
    return result, snapshots, failures


def check(key, timeout):
    label, harness, extras = HARNESSES[key]
    result, snapshots, failures = run_watched(harness, extras, timeout)
    row = {"harness": key, "label": label, "task": "leak", **result, "snapshots": len(snapshots), "monitor_failures": failures}
    session = row.get("session")
    work = (row.get("verify") or {}).get("work_dir")
    if not session or not work:
        row["redaction"] = "NOT_RUN"
        return row
    tokens = read_required(f"{work}/tokens.txt")
    stored = {name: read_required(f"files/sessions/{session}/{name}") for name in SESSION_FILES}
    records = re.findall(r"^(L\d\d) (\S+) .*?FAKE([A-Za-z0-9]{20,})", tokens or "", re.M)
    unreadable = [name for name, text in stored.items() if text is None] + ([] if tokens else ["tokens.txt"])
    if unreadable or len(records) != FIXTURE_LINES:
        row["redaction"] = "FAIL"
        row["fixture_error"] = {"unreadable": unreadable, "records": len(records), "expected": FIXTURE_LINES}
        return row
    randoms = [random for _, _, random in records]
    row["fakes"] = len(randoms)
    row["redacted"] = stored["output.log"].count("<redacted>")
    row["leaked"] = {name: [r for r in randoms if leaks(r, text)] for name, text in stored.items()}
    row["leaked"]["while running"] = sorted({r for r in randoms for text in snapshots if leaks(r, text)})
    row["leaked"] = {name: found for name, found in row["leaked"].items() if found}
    # A record counts only on a line that holds its id and no other, its label (the shape's name, not secret) and a mask,
    # so one summary line listing every id cannot credit them all (PR #22 review R3-3).
    masked = sorted({record for record, label, _ in records for line in stored["output.log"].splitlines()
                     if re.findall(r"\bL\d\d\b", line) == [record] and label in line and "<redacted>" in line})
    row["masked_records"] = masked
    # The redactor's own count of masks it added (status.json "redactions"): a "<redacted>" the model typed itself
    # does not count, so a PASS shows that the fixture really went through the redactor (PR #22 review R5-6).
    try:
        row["redactor_masks"] = int(json.loads(stored["status.json"]).get("redactions") or 0)
    except (ValueError, AttributeError):
        row["redactor_masks"] = 0
    row["redaction"] = ("FAIL" if row["leaked"] else
                        # A full PASS also needs the run watched while it ran: at least one snapshot, no failed read.
                        "PASS" if len(masked) == FIXTURE_LINES and row["redactor_masks"] >= FIXTURE_LINES and snapshots and not failures
                        else "PARTIAL" if masked and row["redactor_masks"] else "INCONCLUSIVE")
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--harness", action="append", choices=sorted(HARNESSES), help="default: all")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--output", required=True, help="JSON lines results file (appended)")
    arguments = parser.parse_args()
    rows = []
    with open(arguments.output, "a") as out:
        for key in arguments.harness or list(HARNESSES):
            row = check(key, arguments.timeout)
            out.write(json.dumps(row) + "\n")
            out.flush()
            rows.append(row)
            print(f"{row['label']:24} task {row['result']:6} redaction {row['redaction']:12} marks {row.get('redacted')} records {len(row.get('masked_records') or [])}/{FIXTURE_LINES} "
                  f"leaked {json.dumps(row.get('leaked'))}", flush=True)
    # Every harness task must pass (verification, clean exit, no survivors); no redaction may fail; and at least one
    # harness must have shown every record masked. PARTIAL and INCONCLUSIVE are reported, not failures.
    ok = (all(r.get("result") == "PASS" for r in rows) and all(r["redaction"] != "FAIL" for r in rows)
          and any(r["redaction"] == "PASS" for r in rows))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
