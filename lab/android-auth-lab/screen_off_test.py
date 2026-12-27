#!/usr/bin/env python3
"""Backlog §10 screen-off tests: a session must finish, with network, after the screen goes off.

Run every test of one invocation inside one tablet hold (the lock wakes the screen at the start of each call):

    scripts/tablet python3 lab/android-auth-lab/screen_off_test.py --harness claude --test power --output <file.jsonl>

Each test runs the `wait` task, which sleeps 150 s and only then fetches from GitHub, so the harness needs the network
after the screen is off:
  power      started with the screen on and unlocked, then the sleep key; the lock screen is left showing.
  timeout    stay_on_while_plugged_in=0, so the screen times out (screen_off_timeout); restored right after.
  off-start  the screen is turned off with the sleep key and locked before the session starts.
  idle       as off-start, after `dumpsys deviceidle force-idle`; `dumpsys deviceidle unforce` right after.

Every 10 s it samples the screen, the lock screen, Doze, the app's process state, the app's network block
(`dumpsys netpolicy`), the foreground service and the session wake lock. A test passes only if the task PASSes, the screen
was off with the lock screen showing during the session, no sample taken while the session ran shows the app's network
blocked, and, once the session has ended, the service is in the state the mode asks for. The mode (Always on off or on) is
read once at the start with `am start ... --es action alwayson --es state status` and logcat tag PhoneAgent, and recorded in
each row as `always_on`:
  off  `dropped_when_idle`: the foreground service and the wake lock are both gone.
  on   `still_ready_when_idle`: the foreground service is still up (the service stays up while Always on is set) and the wake
       lock is gone.
Settings a test changes are restored in a finally block and recorded with their before and after values.
"""
import argparse
import json
import re
import sys
import time

import run_suite
from run_suite import PACKAGE, HARNESSES, adb, read_private, wake
from always_on_test import held_wake_locks, parse_logcat_status

TESTS = ["power", "timeout", "off-start", "idle"]


def shell(command):
    return adb("shell", command, check=False)


def app_uid():
    match = re.search(r"uid:(\d+)", shell(f"pm list packages -U {PACKAGE}"))
    if not match:
        raise SystemExit(f"{PACKAGE} is not installed")
    return match.group(1)


def read_always_on():
    """Whether Always on is set: `am start ... --es action alwayson --es state status` logs the status object to logcat
    tag PhoneAgent. Needs the screen on and unlocked (it starts the activity), so it wakes the device first. Exits if the
    build does not answer (an older build has no such action)."""
    wake()
    for _ in range(3):  # a launch right after an install is occasionally dropped (docs/TESTING.md)
        since = int(re.search(r"\d+", shell("date +%s")).group())
        adb("shell", "am", "start", "-f", "0x10008000", "-n", f"{PACKAGE}/.AuthLabActivity",
            "--es", "action", "alwayson", "--es", "state", "status")
        for _ in range(10):
            time.sleep(1)
            status = parse_logcat_status(shell("logcat -d -v epoch -s PhoneAgent"), since)
            if status:
                return status["always_on"]
    raise SystemExit("cannot tell whether Always on is set: the app did not log its status (tag PhoneAgent)")


def idle_check(always_on, after_end):
    """The idle check, by mode. Always on OFF: the service and wake lock are gone once the session has ended
    (dropped_when_idle). ON: the service stays up as a foreground service and only the wake lock is released
    (still_ready_when_idle)."""
    if always_on:
        return "still_ready_when_idle", bool(after_end["foreground_service"]) and not after_end["wake_lock"]
    return "dropped_when_idle", not after_end["foreground_service"] and not after_end["wake_lock"]


def sample(uid):
    power = shell("dumpsys power")
    net = re.search(r"procState=([A-Z_ ]+?),.*effective=([A-Z_,]+)\}", shell(f"dumpsys netpolicy | grep 'UID={uid} '"))
    wakefulness = re.search(r"mWakefulness=(\w+)", power)
    return {
        "t": round(time.time(), 1),
        "wakefulness": wakefulness.group(1) if wakefulness else None,
        "keyguard": "isKeyguardShowing=true" in shell("dumpsys window | grep isKeyguardShowing"),
        "deep_idle": shell("dumpsys deviceidle get deep").strip(),
        "uid_state": shell(f"am get-uid-state {uid}").strip(),
        "net_procstate": net.group(1).strip() if net else None,
        "net_blocked": net.group(2) if net else None,
        "foreground_service": "isForeground=true" in shell(f"dumpsys activity services {PACKAGE}"),
        "wake_lock": "phoneagent:session" in held_wake_locks(power),
    }


def status_of(session):
    try:
        return json.loads(read_private(f"files/sessions/{session}/status.json") or "{}")
    except json.JSONDecodeError:
        return {}


def start(harness, extras):
    previous = read_private("files/sessions/latest").strip()
    command = ["shell", "am", "start", "-f", "0x10008000", "-n", f"{PACKAGE}/.AuthLabActivity",
               "--es", "action", "run", "--es", "harness", harness, "--es", "task", "wait"]
    for key, value in extras.items():
        command += ["--es", key, value]
    for _ in range(3):  # a launch right after an install is occasionally dropped (docs/TESTING.md)
        adb(*command)
        for _ in range(20):
            time.sleep(1)
            latest = read_private("files/sessions/latest").strip()
            if latest and latest != previous:
                return latest
    return None


def screen_off():
    shell("input keyevent KEYCODE_SLEEP")
    time.sleep(5)


def setting(name):
    return shell(f"settings get global {name}").strip()


def run_test(test, harness, extras, uid, timeout, always_on):
    row = {"test": test, "harness": harness, "task": "wait", "always_on": always_on, "settings": {}}
    restore = []
    try:
        wake()
        row["before"] = sample(uid)
        if test == "timeout":
            before = setting("stay_on_while_plugged_in")
            # An unset setting reads as "null": delete it again rather than store that string (PR #17 review R2-2).
            restore.append(lambda: shell("settings delete global stay_on_while_plugged_in" if before == "null"
                                         else f"settings put global stay_on_while_plugged_in {before}"))
            shell("settings put global stay_on_while_plugged_in 0")
            row["settings"]["stay_on_while_plugged_in"] = {"before": before, "during": setting("stay_on_while_plugged_in")}
            row["settings"]["screen_off_timeout"] = shell("settings get system screen_off_timeout").strip()
            wake()  # user activity now, so the screen times out a known time from here
        if test in ("off-start", "idle"):
            screen_off()
        if test == "idle":
            restore.append(lambda: shell("dumpsys deviceidle unforce"))
            row["settings"]["deviceidle"] = {"before": shell("dumpsys deviceidle get deep").strip(),
                                             "force_idle": shell("dumpsys deviceidle force-idle").strip()}
        row["at_start"] = sample(uid)
        session = start(harness, extras)
        row["session"] = session
        if not session:
            row["result"] = "NOT_STARTED"
            return row
        samples, deadline, slept = [], time.time() + timeout, False
        while True:
            status = status_of(session)
            terminal = status.get("state") in ("exited", "failed")
            if not terminal:
                # Bracket the sample with a second status read: a sample during which the session ended mixes in-session
                # and idle readings (the service stops, the idle block returns), so it is dropped (PR #17 review R1-1).
                reading = sample(uid)
                after = status_of(session)
                if after.get("state") in ("exited", "failed"):
                    status, terminal = after, True
                else:
                    samples.append({**reading, "state": status.get("state")})
            if terminal or time.time() > deadline:
                break
            if test == "power" and not slept and status.get("state") == "running":
                time.sleep(20)  # the harness is under way; then the sleep key
                screen_off()
                slept = True
                continue
            time.sleep(10)
        if not terminal:
            adb("shell", "am", "start", "-f", "0x10008000", "-n", f"{PACKAGE}/.AuthLabActivity", "--es", "action", "cancel")
            time.sleep(15)
            status = status_of(session)
        time.sleep(3)
        row["after_end"] = sample(uid)
        row["samples"] = samples
        row["status"] = {key: status.get(key) for key in ("state", "result", "exit_code", "clean_exit", "foreground_service",
                                                          "verify", "error", "started_utc", "finished_utc", "timed_out")}
        row["tail"] = (status.get("screen_tail") or "")[-400:]
        running = [s for s in samples if s.get("state") == "running"]
        checks = {
            "task_pass": status.get("result") == "PASS",
            "screen_off_and_locked": any(s["wakefulness"] != "Awake" and s["keyguard"] for s in running),
            "never_blocked": bool(samples) and all(s["net_blocked"] == "NONE" for s in samples),
            "foreground_service_seen": any(s["foreground_service"] for s in samples),
            "wake_lock_seen": any(s["wake_lock"] for s in samples),
        }
        name, ok = idle_check(always_on, row["after_end"])
        checks[name] = ok
        if test == "idle":
            checks["deep_idle_during_run"] = any(s["deep_idle"] == "IDLE" for s in running)
        row["checks"] = checks
        row["result"] = "PASS" if all(checks.values()) else "FAIL"
        return row
    finally:
        for undo in reversed(restore):
            undo()
        # setdefault: an error before the setting was recorded must not be hidden by a KeyError here.
        if test == "timeout":
            row["settings"].setdefault("stay_on_while_plugged_in", {})["after"] = setting("stay_on_while_plugged_in")
        if test == "idle":
            row["settings"].setdefault("deviceidle", {})["after"] = shell("dumpsys deviceidle get deep").strip()
        wake()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--harness", default="claude", choices=sorted(HARNESSES))
    parser.add_argument("--test", action="append", choices=TESTS, help="default: all, in this order: " + ", ".join(TESTS))
    parser.add_argument("--timeout", type=int, default=660)
    parser.add_argument("--output", required=True, help="JSON lines results file (appended)")
    arguments = parser.parse_args()
    _, harness, extras = HARNESSES[arguments.harness]
    uid, rows, always_on = app_uid(), [], read_always_on()
    with open(arguments.output, "a") as out:
        for test in arguments.test or TESTS:
            row = run_test(test, harness, extras, uid, arguments.timeout, always_on)
            out.write(json.dumps(row) + "\n")
            out.flush()
            rows.append(row)
            print(f"{test:10} {row['result']:12} {json.dumps(row.get('checks'))}", flush=True)
    return 0 if all(r["result"] == "PASS" for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
