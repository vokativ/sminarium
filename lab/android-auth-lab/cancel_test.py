#!/usr/bin/env python3
"""Backlog §9 "Done means": cancel a session whose harness left hard-to-stop processes, then start the next one at once.

Run inside one tablet hold:

    scripts/tablet python3 lab/android-auth-lab/cancel_test.py --harness codex --output <file.jsonl>

Tests:
  cancel      starts the `linger` probe (a child with `trap '' TERM HUP`, a `setsid` daemon that forks when it gets
              SIGTERM, a backgrounded `git clone`), cancels it once linger.sh reports all of them started (linger-ready),
              and launches `smoke` once, right after the cancelled session has ended; it must start within 10 s. Passes if the cancel ended the session within 10 s, the marker sweep
              stopped processes and left no survivors, the lab's UID-wide safety net found nothing unmarked, and the next
              session started and passed.
  force-stop  starts `linger`, force-stops the app (`am force-stop`, which keeps sign-ins), starts it again and reads
              files/sessions/startup-sweep.json (backlog §9.3). Android's own cleanup kills the processes, so this
              shows what it left (`stopped`, normally 0) and that the killed session was sealed as failed; it cannot
              show the sweep stopping anything (PR #18 review R2-1). That is `sweep`'s job.
  sweep       `--es action sweeptest`: the app starts a marked and an unmarked `sleep` and makes the startup sweep's two
              calls; passes if the marker stop ends only the marked one and the UID-wide net then ends the other. No
              harness, no quota.
"""
import argparse
import json
import sys
import time

from run_suite import PACKAGE, HARNESSES, adb, read_private, wake

ACTIVITY = f"{PACKAGE}/.AuthLabActivity"


def status_of(session):
    try:
        return json.loads(read_private(f"files/sessions/{session}/status.json") or "{}")
    except json.JSONDecodeError:
        return {}


def start(harness, extras, task, timeout=None, attempts=3, wait=20):
    """Launches a session; returns its id. The retries cover a launch dropped right after an install; the test of an
    immediate next session uses one attempt with a short wait instead (PR #18 review R1-3)."""
    previous = read_private("files/sessions/latest").strip()
    command = ["shell", "am", "start", "-f", "0x10008000", "-n", ACTIVITY,
               "--es", "action", "run", "--es", "harness", harness, "--es", "task", task]
    if timeout:
        command += ["--es", "timeout", str(timeout)]
    for key, value in extras.items():
        command += ["--es", key, value]
    for _ in range(attempts):  # a launch right after an install is occasionally dropped (docs/TESTING.md)
        adb(*command)
        for _ in range(wait):
            time.sleep(1)
            latest = read_private("files/sessions/latest").strip()
            if latest and latest != previous:
                return latest
    return None


def wait_ready(session, limit=180):
    """Waits until linger.sh has started all its children (it writes linger-ready in the work directory). Elapsed time
    alone does not show that the harness has run it (PR #18 review R1-2)."""
    deadline = time.time() + limit
    while time.time() < deadline:
        status = status_of(session)
        cwd = status.get("cwd")
        if status.get("state") in ("exited", "failed"):
            return False
        if cwd and adb("shell", "run-as", PACKAGE, "test", "-f", f"{cwd}/linger-ready", "&&", "echo", "ready", check=False).strip() == "ready":
            time.sleep(2)  # the backgrounded clone and sleeps are under way
            return True
        time.sleep(2)
    return False


def wait_end(session, limit):
    deadline = time.time() + limit
    while time.time() < deadline:
        status = status_of(session)
        if status.get("state") in ("exited", "failed"):
            return status
        time.sleep(1)
    return status_of(session)


KEYS = ("state", "result", "cancelled", "exit_code", "clean_exit", "error", "processes_stopped", "processes_stopped_millis",
        "unmarked_processes_stopped", "leftover_processes_stopped", "leftover_processes_stopped_millis",
        "unmarked_leftover_processes_stopped", "verifier_processes_stopped", "unmarked_verifier_processes_stopped",
        "surviving_processes", "foreground_service", "started_utc", "finished_utc")


def cancel_test(harness, extras):
    row = {"test": "cancel", "harness": harness}
    session = start(harness, extras, "linger", timeout=600)
    row["session"] = session
    if not session or not wait_ready(session):
        row["result"] = "NOT_READY"
        return row
    sent = time.time()
    adb("shell", "am", "start", "-f", "0x10008000", "-n", ACTIVITY, "--es", "action", "cancel")
    status = wait_end(session, 60)
    ended = time.time()
    row["cancel_to_end_seconds"] = round(ended - sent, 1)
    row["status"] = {key: status.get(key) for key in KEYS}
    # The next session must start at once: no wait for the previous one beyond its own end.
    following = start(harness, extras, "smoke", attempts=1, wait=10)
    row["next_session"] = following
    row["next_started_seconds"] = round(time.time() - ended, 1)
    following_status = wait_end(following, 600) if following else {}
    row["next_status"] = {key: following_status.get(key) for key in KEYS}
    checks = {
        "cancelled": status.get("cancelled") is True and status.get("state") == "exited",
        "ended_within_10_s": row["cancel_to_end_seconds"] <= 10,
        # The harness, linger.sh, its sleep, the TERM-ignoring child, the setsid shell and its sleep, and the clone.
        "marked_processes_stopped": (status.get("processes_stopped") or 0) >= 5,
        "stop_within_10_s": (status.get("processes_stopped_millis") or 0) <= 10_000,
        "nothing_unmarked": all(not status.get(key) for key in ("unmarked_processes_stopped", "unmarked_leftover_processes_stopped")),
        "no_survivors": not status.get("surviving_processes"),
        "next_started": bool(following) and row["next_started_seconds"] <= 10,
        "next_passed": following_status.get("result") == "PASS",
    }
    row["checks"] = checks
    row["result"] = "PASS" if all(checks.values()) else "FAIL"
    return row


def force_stop_test(harness, extras):
    row = {"test": "force-stop", "harness": harness}
    session = start(harness, extras, "linger", timeout=600)
    row["session"] = session
    if not session or not wait_ready(session):
        row["result"] = "NOT_READY"
        return row
    before = read_private("files/sessions/startup-sweep.json")
    adb("shell", "am", "force-stop", PACKAGE)
    time.sleep(3)
    adb("shell", "am", "start", "-f", "0x10008000", "-n", ACTIVITY)
    for _ in range(20):
        time.sleep(1)
        after = read_private("files/sessions/startup-sweep.json")
        if after and after != before:
            break
    try:
        row["startup_sweep"] = json.loads(after)
    except (json.JSONDecodeError, TypeError):
        row["startup_sweep"] = None
    # The killed session never wrote a terminal state itself; the startup sweep must have closed it.
    row["killed_session_status"] = {key: status_of(session).get(key) for key in ("state", "error", "finished_utc")}
    sweep = row["startup_sweep"] or {}
    checks = {
        "sweep_ran": bool(sweep),
        "no_survivors": not sweep.get("survivors"),
        "killed_session_closed": session in (sweep.get("sessions_closed") or []) and row["killed_session_status"]["state"] == "failed",
    }
    row["checks"] = checks
    row["result"] = "PASS" if all(checks.values()) else "FAIL"
    return row


def sweep_test():
    row = {"test": "sweep"}
    before = read_private("files/sessions/sweep-test.json")
    adb("shell", "am", "start", "-f", "0x10008000", "-n", ACTIVITY, "--es", "action", "sweeptest")
    after = before
    for _ in range(30):
        time.sleep(1)
        after = read_private("files/sessions/sweep-test.json")
        if after and after != before:
            break
    try:
        row["sweep"] = json.loads(after) if after != before else None
    except json.JSONDecodeError:
        row["sweep"] = None
    row["checks"] = {"pass": bool(row["sweep"] and row["sweep"].get("pass"))}
    row["result"] = "PASS" if row["checks"]["pass"] else "FAIL"
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--harness", default="codex", choices=sorted(HARNESSES))
    parser.add_argument("--test", action="append", choices=["cancel", "force-stop", "sweep"], help="default: cancel")
    parser.add_argument("--output", required=True, help="JSON lines results file (appended)")
    arguments = parser.parse_args()
    _, harness, extras = HARNESSES[arguments.harness]
    rows = []
    with open(arguments.output, "a") as out:
        for test in arguments.test or ["cancel"]:
            wake()
            row = sweep_test() if test == "sweep" else (cancel_test if test == "cancel" else force_stop_test)(harness, extras)
            out.write(json.dumps(row) + "\n")
            out.flush()
            rows.append(row)
            print(f"{test:10} {row['result']:12} {json.dumps(row.get('checks'))} {json.dumps(row.get('startup_sweep') or row.get('sweep'))}", flush=True)
    return 0 if all(r["result"] == "PASS" for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
