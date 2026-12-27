#!/usr/bin/env python3
"""Area 2 tests of the always-on service (docs/TESTING.md, design "Test plan"): does the service come back by itself?

    scripts/tablet python3 lab/android-auth-lab/always_on_test.py enable idle job kill --output <new-file>.jsonl
    scripts/install-and-test --force-install --apk <apk> -- python3 lab/android-auth-lab/always_on_test.py update --output <new-file>.jsonl
    python3 lab/android-auth-lab/always_on_test.py enable kill forcestop update reboot reboot-locked --no-jobs
        --serial emulator-5554 --apk <apk> --output <new-file>.jsonl

It also appends one results-ledger row per scenario (runner always_on_test, task = the scenario name; backend app, emu on an emulator serial).
Scenarios run in the order given; each appends one row to --output (JSON lines; use a new file name every run) with its
result and the evidence it read. Results: PASS and FAIL; OBSERVED (numbers recorded, no rule); UNSUPPORTED (this device or
build cannot run it); INCONCLUSIVE (a precondition did not hold, so the run says nothing); ERROR (the script failed). The
exit code is 0 when every row is PASS, OBSERVED or UNSUPPORTED. Evidence comes from `dumpsys activity services`, `dumpsys
power`, `dumpsys notification --noredact` and `GET /v1/health` (its `service` object, docs/JOB_API.md) through
`adb forward tcp:<port> tcp:8766`. The job server's token is read with `run-as <package> cat files/jobserver/token` into
memory only (the app is debuggable); it is never printed, logged, written, or put on a command line, and every row is
scrubbed of it before it is written. Scenarios that need the service on (all but `enable`, `update` and `limits`) say
INCONCLUSIVE if it is off: run `enable` first.

Scenarios and PASS rules (the rule is repeated next to each scenario function):
  enable                am start action=alwayson state=on: service.state ready, foreground service present, the idle notice.
  idle                  screen off, --idle-minutes: health ready at every sample, foreground service, no `phoneagent:session`
                        wake lock.
  job                   turns test mode on, then 3 `test-shell` jobs with the screen off: wake lock during and gone after
                        each, service foreground and ready after, jobs 2 and 3 still accepted (test mode survives).
  kill                  SIGKILL of the app (`run-as kill -9`; `su 0 kill -9` on userdebug emulators below API 34, --killer): ready again
                        with a new service start within the sticky back-off budget. On API 34-36 a sticky restart whose
                        startForeground is refused (an intermittent platform denial) is recorded and checked (refusal logged,
                        stopped notice posted, not foreground, state degraded), the app is opened, and that kill is run once more.
  forcestop             `am force-stop`: stays down --down-seconds, then `am start` of the activity: ready within
                        --recover-seconds; the boot broadcasts replayed after the unstop (API 35+) are recorded. Never run it
                        before `update` unless --apk is given (that launches the app first).
  update                run inside scripts/install-and-test (or --apk on an emulator, which opens the app first so the package is
                        not stopped): ready with no tap, started after the install (lastUpdateTime), by a new process.
  revoke-notifications  API 33+: `pm revoke POST_NOTIFICATIONS`: service ready again, limits.notifications_enabled false;
                        the permission is granted again afterwards.
  reboot                emulator (or the tablet with --i-am-the-owner-present): `adb reboot`: ready by itself, started by boot.
  reboot-locked         emulators only: PIN set, reboot: the unlock notice is posted before unlock; after the unlock (input
                        sequence of the probes) the service is ready within --unlock-ready-seconds with no tap and the notice is gone; the PIN is cleared again.
  fallback-notice       Always on ready, then `state=notice_test` (the app stops its own service and posts "Sminarium is stopped");
                        the service must be down, then the notice tapped through the shell must bring it back to ready in 30 s.
  limits                prints health service.limits (OBSERVED).
  soak                  --hours: health every --soak-sample-seconds with the screen off, an hourly `test-shell` job, battery
                        temperature; PASS if the good samples cover the run (see soak_coverage: no gap over the interval plus
                        --gap-limit, counting from the start and to the end, at least 90 % of the expected samples), no
                        state but ready/working, every job passed.

The tablet lock and `soak`. Every tablet command goes through the lock (AGENTS.md R4), and the lock wakes and unlocks the screen
each time it is taken. So a night-long run takes it ONCE, for the whole run, like lab/linux-vm/soak.py: launch it under
`scripts/tablet` (the lock wakes the screen at the start; the script then turns the screen off and takes no lock per
sample). That blocks every other tablet user for the whole night, so it needs the owner's approval: a soak longer than one
hour on a non-emulator also needs --owner-approved-lock-hold. A lock-free soak (bare adb, screen off, no lock) is not
offered: AGENTS.md R4 forbids bare adb on the tablet. Emulators need no lock.

Safety: no system setting is changed. The tablet is never rebooted unless --i-am-the-owner-present; `reboot-locked`
runs only on emulators (a serial that starts with `emulator-` AND a device that says so: ro.kernel.qemu 1, or ro.hardware
ranchu or goldfish; a getprop failure counts as not an emulator). Only the given package is force-stopped or killed. What a
scenario changes (the notification permission, the PIN) is restored in a finally block. A device that is not an emulator must
be used under scripts/tablet or scripts/install-and-test (TABLET_LOCK_HELD is set there).
"""
import argparse
import calendar
import collections
import datetime
import json
import os
import re
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ElementTree
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "client"))
sys.path.insert(0, str(HERE.parent / "android-lab-common"))
import results_ledger  # noqa: E402
from jobclient import ACTIVE, ApiError, JobClient  # noqa: E402
from run_suite import PACKAGE, first_row_context  # noqa: E402

SERVER_PORT = 8766
SERVICE_CLASS = "AgentService"
WAKE_LOCK = "phoneagent:session"
PERMISSION = "android.permission.POST_NOTIFICATIONS"
IDLE_TITLE = "Ready for tasks"
UNLOCK_TITLE = "Unlock to start Sminarium"
STOPPED_TITLE = "Sminarium is stopped"
STOPPED_TEXT = "Tap to start it."
FALLBACK_READY_S = 30  # fallback-notice: seconds from the tap to state ready
READ_TRIES, READ_FAILED_POLLS = 3, 6  # soak: reads of a job's status per poll (1 s apart), and polls in a row that may fail all of them
SESSIONS_CHANNEL = "sessions"
PIN = "1234"
# Sticky restart back-off: 1.5 s (Android's 1 s plus the process start), times 4 on every rapid repeat with NO cap (measured on
# API 34, 35, 36: 2.1, 5.1, 17.2, 64.7 s, then 257 s for the fifth kill in a row); a service that ran 60 s starts over.
RESTART_BASE_S, RESTART_FACTOR, RESTART_RESET_S = 1.5, 4, 60.0
ACTIVITY_FLAGS = "0x10008000"  # NEW_TASK | CLEAR_TASK, as the other scripts
UNLOCK_READY_S = 60  # reboot-locked: BOOT_COMPLETED follows the first unlock by 0.03 s to 26 s (API 31), so wait this long
EVENTS_FILE = "alwayson-events.jsonl"  # the app's device-protected event log (run-as can read it, also while stopped)
EVENT_NAMES = ("receiver", "start", "start_refused", "foreground_refused", "server_failed")
USER_STATES = {0: "BOOTING", 1: "RUNNING_LOCKED", 2: "RUNNING_UNLOCKING", 3: "RUNNING_UNLOCKED", 4: "STOPPING", 5: "SHUTDOWN"}
KILLERS = ("auto", "run-as", "su")
# The input sequence that unlocked every emulator API 30-37 (probe matrix): (shell command, seconds to wait after it).
UNLOCK_STEPS = (("input keyevent 224", 1.0), ("input keyevent 82", 1.5), (f"input text {PIN}", 0.5), ("input keyevent 66", 0.0))
STICKY_DENIAL_APIS = range(34, 37)  # a sticky restart's startForeground was refused intermittently on API 34, 35 and 36
SCENARIOS = ["enable", "idle", "job", "kill", "forcestop", "update", "revoke-notifications", "reboot", "reboot-locked",
             "fallback-notice", "limits", "soak"]
GOOD = ("PASS", "OBSERVED", "UNSUPPORTED")


# ---- pure parsing and decisions ----------------------------------------------------------------------------------

def backoff_delay(rapid_repeats):
    """Seconds Android waits before restarting a killed sticky service that had already been restarted `rapid_repeats`
    times in a row (each with less than RESTART_RESET_S of running time in between). Grows without a cap."""
    return RESTART_BASE_S * RESTART_FACTOR ** rapid_repeats


def restart_budget(rapid_repeats, slack):
    """The time a killed service may take to be ready again: the back-off plus the slack for the process start, the
    startup sweep and the server bind."""
    return backoff_delay(rapid_repeats) + slack


def parse_services(text, package, service=SERVICE_CLASS):
    """The service record of `dumpsys activity services <package>`: {"present", "foreground", "types"}."""
    for block in re.split(r"(?=\* ServiceRecord\{)", text)[1:]:
        head = block.split("\n", 1)[0]
        if f"{package}/" in head and service in head:
            types = re.search(r"foregroundServiceType=(0x[0-9a-fA-F]+)", block) or re.search(r"types=(0x[0-9a-fA-F]+)", block)
            return {"present": True, "foreground": "isForeground=true" in block, "types": types.group(1) if types else None}
    return {"present": False, "foreground": False, "types": None}


def held_wake_locks(power):
    """The active-lock section only: Android 13+ also prints a wake lock history that still names released locks."""
    section = re.search(r"^Wake Locks: size=\d+\n((?:[ \t]+\S.*\n)*)", power, re.M)
    return section.group(1) if section else ""


def session_lock_held(power):
    return WAKE_LOCK in held_wake_locks(power)


def parse_wakefulness(power):
    found = re.search(r"mWakefulness=(\w+)", power)
    return found.group(1) if found else None


def parse_notifications(text, package):
    """The package's posted notifications in `dumpsys notification --noredact`: dicts of id, channel, visibility, title and
    text (None when the dump hides them)."""
    notes = []
    for block in re.split(r"(?=NotificationRecord\()", text)[1:]:
        head = block.split("\n", 1)[0]
        if f"pkg={package} " not in head:
            continue
        number = re.search(r"\bid=(-?\d+)", head)
        channel = re.search(r"Notification\(channel=(\S+)", head) or re.search(r"mId='([^']+)'", block)
        visibility = re.search(r"\bvis=(\w+)", head)
        title = re.search(r"^\s*android\.title=\w+ \((.*)\)\s*$", block, re.M)
        body = re.search(r"^\s*android\.text=\w+ \((.*)\)\s*$", block, re.M)
        notes.append({"id": int(number.group(1)) if number else None, "channel": channel.group(1) if channel else None,
                      "visibility": visibility.group(1) if visibility else None,
                      "title": title.group(1) if title else None, "text": body.group(1) if body else None})
    return notes


def find_notification(notes, channel=None, title=None):
    for note in notes:
        if (channel is None or note["channel"] == channel) and (title is None or note["title"] == title):
            return note
    return None


def check_notice(note, title):
    """False: no such notice. None: posted but the dump hides its title (not judged). True: posted with that title."""
    if note is None:
        return False
    return None if note["title"] is None else note["title"] == title


def parse_pids(text):
    return [int(n) for n in re.findall(r"\d+", text)]


def is_emulator(serial, getprop):
    """True only if the serial starts with `emulator-` AND the device says it is one: `ro.kernel.qemu` is 1, or `ro.hardware`
    is ranchu or goldfish. `getprop(name)` returns the property's text and raises if it cannot be read: that fails closed
    (not an emulator), so a physical device named like `emulator-phone:5555` is a real device."""
    if not serial.startswith("emulator-"):
        return False
    try:
        qemu, hardware = str(getprop("ro.kernel.qemu")).strip(), str(getprop("ro.hardware")).strip()
    except Exception:
        return False
    return qemu == "1" or hardware in ("ranchu", "goldfish")


def choose_killer(sdk, emulator, requested="auto"):
    """How to SIGKILL the app: `run-as` (debuggable app; API 34+ and the tablet) or `su` (userdebug emulators below API 34,
    where `run-as <pkg> kill` answers `unknown pid`). An explicit choice wins."""
    if requested != "auto":
        return requested
    return "su" if emulator and sdk < 34 else "run-as"


def kill_command(killer, package, pids):
    """The adb arguments that SIGKILL `pids` ("shell kill -9" is EPERM on every API)."""
    kill = ["kill", "-9", *map(str, pids)]
    return ["shell", "su", "0", *kill] if killer == "su" else ["shell", "run-as", package, *kill]


def parse_user_state(text, user=0):
    """The state name of `user` in `dumpsys user`'s `Started users state:` line: `[0=RUNNING_UNLOCKED]` on API 31+, the
    numeric `{0=3}` on API 30. None if the line or the user is missing."""
    found = re.search(rf"Started users state: [^\n]*?\b{user}=(\w+)", text)
    if not found:
        return None
    value = found.group(1)
    return USER_STATES.get(int(value), value) if value.isdigit() else value


def lock_command_ok(code, out):
    """`cmd lock_settings` exits 0 even when it refuses: look for the words too."""
    return code == 0 and not re.search(r"rror|xception|ailed", out)


def parse_events(text):
    """The app's event log (JSON lines) as dicts; a torn or foreign line is skipped."""
    events = []
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and isinstance(event.get("time"), (int, float)) and event.get("event"):
            events.append(event)
    return events


def events_since(events, since_ms, names=EVENT_NAMES, margin_ms=1000):
    """The start-related events at or after `since_ms` (device epoch ms, whose clock reads whole seconds: margin_ms of slack)
    as {event, detail, reason, seconds after since_ms (negative inside the margin)}."""
    return [{"event": e["event"], "detail": e.get("detail"), "reason": e.get("reason"), "seconds": round((e["time"] - since_ms) / 1000, 1)}
            for e in events if e["time"] >= since_ms - margin_ms and e["event"] in names]


def refused_events(events, since_ms):
    return events_since(events, since_ms, ("foreground_refused",))


def replayed_boot_actions(events):
    """Boot broadcasts the receiver logged (`receiver` events whose detail is the action)."""
    return [e["detail"] for e in events if e["event"] == "receiver" and "BOOT_COMPLETED" in (e["detail"] or "")]


def judge_denial(refused, notice_posted, foreground, state, recovered):
    """Checks after a sticky restart whose startForeground was refused: logged, the stopped notice posted, not a foreground
    service, state degraded (None if the status could not be read), and opening the app brought the service back."""
    return {"refusal_logged": bool(refused), "stopped_notice_posted": bool(notice_posted), "not_foreground": not foreground,
            "state_degraded": None if state is None else state == "degraded", "recovered_by_open": recovered}


def parse_battery(text):
    temperature = re.search(r"^\s*temperature: (-?\d+)", text, re.M)
    level = re.search(r"^\s*level: (\d+)", text, re.M)
    return {"temperature_c": int(temperature.group(1)) / 10 if temperature else None,
            "level": int(level.group(1)) if level else None}


def parse_permission_granted(package_dump, permission=PERMISSION):
    """True or False from the runtime permissions of `dumpsys package`; None if the permission is not listed."""
    found = re.search(re.escape(permission) + r": granted=(true|false)", package_dump)
    return None if not found else found.group(1) == "true"


def parse_update_time(package_dump):
    found = re.search(r"lastUpdateTime=(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", package_dump)
    return found.group(1) if found else None


def local_to_epoch(local, device_epoch, device_local):
    """Epoch seconds of a device-local 'YYYY-MM-DD HH:MM:SS' (dumpsys package prints local times), using the device's own
    epoch and local time read together to get its offset from UTC."""
    def as_utc(text):
        return calendar.timegm(time.strptime(text, "%Y-%m-%d %H:%M:%S"))
    return as_utc(local) + (device_epoch - as_utc(device_local))


def soak_coverage(success_times, start, end, interval, limit, hours):
    """How well the successful samples cover the run from `start` to `end` (seconds on the run's own clock).
    The run's start and end count as boundaries: an interval between two neighbours (start, successes, end) longer than
    interval + limit is a gap, so an outage before the first success or after the last one is found too. A run passes only
    with no gap, at least 90 % of the expected number of successes (hours*3600/interval, rounded down, at least 1), and a
    last success no more than interval + limit before the end."""
    allowed = interval + limit
    times = sorted(t for t in success_times if start <= t <= end)
    bounds = [start, *times, end]
    gaps = [{"from": before, "to": after, "seconds": round(after - before, 1)}
            for before, after in zip(bounds, bounds[1:]) if after - before > allowed]
    expected = max(1, int(hours * 3600 // interval))
    return {"gaps": gaps, "successful_samples": len(times), "expected_samples": expected,
            "enough_samples": len(times) >= 0.9 * expected,
            "last_success_recent": bool(times) and end - times[-1] <= allowed}


def parse_logcat_status(logcat, since):
    """The newest status object (a JSON object with `always_on`) that tag PhoneAgent logged at or after `since` (device
    epoch seconds). `logcat` is `logcat -d -v epoch -s PhoneAgent`."""
    found = None
    for line in logcat.splitlines():
        match = re.match(r"^\s*(\d+(?:\.\d+)?)\s+\d+\s+\d+\s+\w\s+PhoneAgent\s*:\s*(.*)$", line)
        if not match or float(match.group(1)) < since - 1:
            continue
        start = match.group(2).find("{")
        if start < 0:
            continue
        try:
            status = json.loads(match.group(2)[start:])
        except ValueError:
            continue
        if isinstance(status, dict) and isinstance(status.get("always_on"), bool):
            found = status
    return found


def find_node_center(dump, text):
    """Centre (x, y) of the first node of a `uiautomator dump` whose text equals `text`, else the first that contains it."""
    start, end = dump.find("<hierarchy"), dump.rfind("</hierarchy>")
    if start < 0 or end < 0:
        return None
    try:
        root = ElementTree.fromstring(dump[start:end + len("</hierarchy>")])
    except ElementTree.ParseError:
        return None
    for exact in (True, False):
        for node in root.iter("node"):
            value = node.get("text") or ""
            bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds") or "")
            if bounds and value and ((value == text) if exact else (text in value)):
                left, top, right, bottom = map(int, bounds.groups())
                return (left + right) // 2, (top + bottom) // 2
    return None


def find_group_expander(dump, *texts):
    """Centre of the count pill (`android:id/expand_button_number`, text "2") of a COLLAPSED notification group that holds
    a node with one of `texts`; None if there is none. An expanded group shows no count, so this never collapses one."""
    start, end = dump.find("<hierarchy"), dump.rfind("</hierarchy>")
    if start < 0 or end < 0:
        return None
    try:
        root = ElementTree.fromstring(dump[start:end + len("</hierarchy>")])
    except ElementTree.ParseError:
        return None
    parent = {child: node for node in root.iter("node") for child in node}

    def is_pill(node):
        return node.get("resource-id") == "android:id/expand_button_number" and (node.get("text") or "").isdigit()
    for pill in root.iter("node"):
        bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", pill.get("bounds") or "")
        if not is_pill(pill) or not bounds:
            continue
        container = parent.get(pill)
        while container is not None and sum(is_pill(node) for node in container.iter("node")) == 1:  # stay inside this group
            if any(text and text in (node.get("text") or "") for node in container.iter("node") for text in texts):
                left, top, right, bottom = map(int, bounds.groups())
                return (left + right) // 2, (top + bottom) // 2
            container = parent.get(container)
    return None


def scrub(text, secret):
    return text.replace(secret, "<token>") if secret else text


def result_of(checks):
    """PASS if there is at least one judged check (not None) and all judged checks hold."""
    judged = [value for value in checks.values() if value is not None]
    return "PASS" if judged and all(judged) else "FAIL"


def judge_idle(samples):
    """Checks of the idle scenario from its samples (service_state, foreground, wake_lock, wakefulness). If only the
    screen-off premise failed (something woke the screen), the run says nothing about idle: INCONCLUSIVE."""
    checks = {
        "samples": len(samples) >= 2,
        "ready_every_sample": bool(samples) and all(s["service_state"] == "ready" for s in samples),
        "foreground_every_sample": bool(samples) and all(s["foreground"] for s in samples),
        "no_session_wake_lock": bool(samples) and not any(s["wake_lock"] for s in samples),
        "screen_off_every_sample": bool(samples) and all(s["wakefulness"] not in (None, "Awake") for s in samples),
    }
    rest = {k: v for k, v in checks.items() if k != "screen_off_every_sample"}
    if all(rest.values()) and not checks["screen_off_every_sample"]:
        return "INCONCLUSIVE", checks
    return result_of(checks), checks


def parse_process_start(raw):
    """Epoch seconds when a process started, from `cat /proc/PID/stat; echo ===; head -1 /proc/uptime; date +%s` (the mtime
    of /proc/PID is not the start time: it was 13 s late on the tablet). starttime is field 22, in clock ticks since boot
    (100 per second on Android); the fields after the `)` that closes the command name begin at field 3. None if unreadable."""
    try:
        stat, rest = raw.split("===", 1)
        uptime, now = rest.split()[0], rest.split()[2]
        ticks = int(stat.rsplit(")", 1)[1].split()[19])
        return int(float(now) - (float(uptime) - ticks / 100))
    except (ValueError, IndexError):
        return None


def judge_update(service, updated, process_started, ready):
    """Checks of the update scenario. `updated` and `process_started` are epoch seconds (None if unreadable)."""
    started = service.get("since", 0) / 1000 if service else None
    return {
        "ready_with_no_tap": ready,
        "service_started_after_update": None if updated is None or started is None else started >= updated - 2,
        "new_process": None if updated is None or process_started is None else process_started >= updated - 2,
    }


def judge_fallback(note_seen, tapped, up_before_tap, ready_after):
    """The fallback-notice result. PASS only with evidence that the service was down before the tap and ready after it.
    UNSUPPORTED: the notice was not found, or the shell could not find or tap it (nothing was proven either way).
    FAIL: the service was still a foreground service after notice_test, or it was not ready within the wait after the tap."""
    if not note_seen:
        return "UNSUPPORTED"  # the build has no notice_test action, notifications are blocked, or the dump hides the notice
    if up_before_tap:
        return "FAIL"  # notice_test must stop the service; a tap on a notice while it runs would prove nothing
    if not tapped:
        return "UNSUPPORTED"  # the shell could not find or tap the notice
    return "PASS" if ready_after else "FAIL"


def summarize_soak(samples, jobs, interval, limit, hours, end):
    """samples: dicts of t (seconds from the run's start), ok, state, temp_c. jobs: dicts of accepted, finished, passed.
    end: seconds from the run's start when sampling stopped."""
    states = collections.Counter(s["state"] for s in samples if s["ok"])
    temps = [s["temp_c"] for s in samples if s.get("temp_c") is not None]
    return {
        "samples": len(samples), "failed_samples": sum(1 for s in samples if not s["ok"]),
        "run_seconds": round(end, 1),
        **soak_coverage([s["t"] for s in samples if s["ok"]], 0, end, interval, limit, hours),
        "states": dict(states),
        "not_ready": [{"t": s["t"], "state": s["state"]} for s in samples if s["ok"] and s["state"] not in ("ready", "working")],
        "peak_temp_c": max(temps) if temps else None,
        "jobs_submitted": len(jobs), "jobs_accepted": sum(1 for j in jobs if j["accepted"]),
        "jobs_finished": sum(1 for j in jobs if j["finished"]), "jobs_passed": sum(1 for j in jobs if j["passed"]),
    }


def judge_soak(summary):
    return {
        "samples_taken": summary["samples"] > 0 and summary["samples"] > summary["failed_samples"],
        "no_gap": not summary["gaps"],
        "enough_samples": summary["enough_samples"],
        "last_success_recent": summary["last_success_recent"],
        "only_ready_or_working": not summary["not_ready"],
        "all_jobs_accepted": summary["jobs_accepted"] == summary["jobs_submitted"],
        "all_jobs_passed": summary["jobs_passed"] == summary["jobs_accepted"],
    }


def check_arguments(args, serial, environ, emulator):
    """A message if the run must not start, else None. `emulator` is is_emulator(serial, getprop) for the device."""
    names = args.scenarios
    if not emulator and not environ.get("TABLET_LOCK_HELD"):
        return f"{serial} is not an emulator: run this under scripts/tablet or scripts/install-and-test (AGENTS.md R4)"
    if "reboot" in names and not emulator and not args.i_am_the_owner_present:
        return "reboot restarts the device: on a real device only with --i-am-the-owner-present"
    if "reboot-locked" in names and not emulator:
        return "reboot-locked sets a PIN and reboots: emulators (a serial starting with emulator- that reports qemu/ranchu/goldfish) only"
    if ("forcestop" in names and "update" in names and not args.apk
            and names.index("forcestop") < len(names) - 1 - names[::-1].index("update")):
        return "forcestop must not run before update (without --apk, which opens the app first): a force-stopped package may not get the update broadcast"
    if args.apk and (not emulator or "update" not in names):
        return "--apk is for the update scenario on an emulator; on the tablet use scripts/install-and-test --apk"
    if "soak" in names and not emulator and args.hours > 1 and not args.owner_approved_lock_hold:
        return "a soak over one hour holds the tablet lock the whole time: needs --owner-approved-lock-hold"
    return None


def utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- the device --------------------------------------------------------------------------------------------------

class Device:
    """One adb target and the job server behind its forwarded port. now and sleep can be replaced (tests do)."""

    def __init__(self, serial, package, port=SERVER_PORT):
        self.serial, self.package, self.port = serial, package, port
        self.now, self.sleep = time.monotonic, time.sleep
        self.undo = []  # callables run once at the end of the run, newest first
        self.emit = lambda row: None
        self._token = self._client = self._sdk = self._emulator = None

    # low level
    def adb(self, *args, timeout=60):
        """(exit code, stdout); -1 and what was read on a timeout. stdin is closed so adb cannot eat the caller's."""
        try:
            done = subprocess.run(["adb", "-s", self.serial, *args], capture_output=True, text=True, errors="replace",
                                  timeout=timeout, stdin=subprocess.DEVNULL)
            return done.returncode, done.stdout.replace("\r", "")
        except subprocess.TimeoutExpired:
            return -1, ""

    def shell(self, command, timeout=60):
        return self.adb("shell", command, timeout=timeout)[1]

    def secret(self):
        return self._token

    def sdk(self):
        if self._sdk is None:
            found = re.search(r"\d+", self.shell("getprop ro.build.version.sdk"))
            self._sdk = int(found.group()) if found else 0
        return self._sdk

    def getprop(self, name):
        """The property's text; raises RuntimeError if adb cannot read it (is_emulator then fails closed)."""
        code, out = self.adb("shell", "getprop", name, timeout=15)
        if code != 0:
            raise RuntimeError(f"adb getprop {name} failed ({code})")
        return out

    def is_emulator(self):
        if self._emulator is None:
            self._emulator = is_emulator(self.serial, self.getprop)
        return self._emulator

    def epoch(self):
        found = re.search(r"\d+", self.shell("date +%s"))
        return int(found.group()) if found else None

    # job server
    def forward(self):
        self.adb("forward", f"tcp:{self.port}", f"tcp:{SERVER_PORT}", timeout=15)

    def client(self):
        """A JobClient with the token, or None while the token cannot be read (nothing started, or storage still locked)."""
        if self._token is None:
            code, out = self.adb("exec-out", "run-as", self.package, "cat", "files/jobserver/token", timeout=20)
            token = out.strip()
            if code != 0 or not re.fullmatch(r"[0-9a-f]{64}", token):
                return None
            self._token = token
        if self._client is None:
            self._client = JobClient(f"http://127.0.0.1:{self.port}", token=self._token)
        return self._client

    def health(self):
        client = self.client()
        if client is None:
            return None
        for attempt in (0, 1):
            try:
                return client.call("GET", "/v1/health", timeout=10)
            except (ApiError, TimeoutError, OSError) as error:
                if isinstance(error, ApiError) and error.status in (401, 403):
                    self._token = self._client = None  # stale token: read it again next time
                    return None
                if attempt == 0:
                    self.forward()  # the forward goes with a reboot or a replugged cable
        return None

    def service(self):
        """health `service` object, or None if the server does not answer."""
        health = self.health()
        service = health.get("service") if isinstance(health, dict) else None
        return service if isinstance(service, dict) else None

    # device state
    def services(self):
        return parse_services(self.shell(f"dumpsys activity services {self.package}"), self.package)

    def power(self):
        return self.shell("dumpsys power")

    def notifications(self):
        return parse_notifications(self.shell("dumpsys notification --noredact", timeout=90), self.package)

    def pids(self):
        return parse_pids(self.shell(f"pidof {self.package}"))

    def keyguard(self):
        return "isKeyguardShowing=true" in self.shell("dumpsys window | grep isKeyguardShowing")

    def user_state(self):
        return parse_user_state(self.shell("dumpsys user"))

    def uptime(self):
        found = re.search(r"\d+(?:\.\d+)?", self.shell("cat /proc/uptime"))
        return float(found.group()) if found else None

    def events(self):
        """Raw text of the app's event log, or ''."""
        path = f"/data/user_de/0/{self.package}/files/{EVENTS_FILE}"
        return self.adb("exec-out", "run-as", self.package, "cat", path, timeout=20)[1]

    def epoch_ms(self):
        epoch = self.epoch()
        return None if epoch is None else epoch * 1000

    def is_awake(self):
        return parse_wakefulness(self.power()) == "Awake" and not self.keyguard()

    def wake(self):
        """As run_suite.wake: the app has no network while the screen is off or locked."""
        if not self.is_awake():
            self.shell("input keyevent KEYCODE_WAKEUP")
            self.sleep(1)
            self.shell("wm dismiss-keyguard")
            self.sleep(2)
        if not self.is_awake():
            raise RuntimeError("the device will not stay awake and unlocked")

    def wake_quietly(self):
        """wake() for a finally block: a failure must not hide the result."""
        try:
            self.wake()
        except RuntimeError as error:
            print(f"could not wake {self.serial}: {error}", file=sys.stderr)

    def boot_id(self):
        return self.shell("cat /proc/sys/kernel/random/boot_id").strip()

    def screen_off(self):
        self.shell("input keyevent KEYCODE_SLEEP")
        self.sleep(5)

    def launch(self, action, **extras):
        command = f"am start -f {ACTIVITY_FLAGS} -n {self.package}/.AuthLabActivity --es action {action}"
        for key, value in extras.items():
            command += f" --es {key} {value}"
        return self.shell(command)

    def run_undo(self):
        while self.undo:
            try:
                self.undo.pop()()
            except Exception as error:
                print(f"restore step failed: {type(error).__name__}: {scrub(str(error), self._token)}", file=sys.stderr)


def wait_ready(dev, timeout, not_since=None, poll=1.0):
    """(latest service object or None, seconds until state was ready or None). With not_since, a service whose `since`
    equals it is the old one and does not count."""
    start, service = dev.now(), None
    while True:
        latest = dev.service()
        if latest is not None:
            service = latest
            if latest.get("state") == "ready" and (not_since is None or latest.get("since") != not_since):
                return latest, dev.now() - start
        if dev.now() - start >= timeout:
            return service, None
        dev.sleep(poll)


def needs_on(service):
    """None if the service answers with Always on set; else the INCONCLUSIVE outcome."""
    if service is None or not service.get("always_on"):
        return {"result": "INCONCLUSIVE", "evidence": {"service": service},
                "note": "the service does not answer, or always_on is off: run the enable scenario first"}
    return None


def ensure_notifications(dev, args):
    """On API 33+ with --grant-notifications: grant the permission if missing and take it back at the end of the run.
    Returns True if the permission is (now) granted or does not exist (API < 33)."""
    if dev.sdk() < 33:
        return True
    granted = parse_permission_granted(dev.shell(f"dumpsys package {dev.package}", timeout=90))
    if granted is False and args.grant_notifications:
        dev.shell(f"pm grant {dev.package} {PERMISSION}")
        dev.undo.append(lambda: dev.shell(f"pm revoke {dev.package} {PERMISSION}"))
        return True
    return granted is True


# ---- scenarios: each returns {"checks", "evidence", "note"} and optionally "result" ---------------------------------

def scenario_enable(dev, args):
    # PASS: after `am start action=alwayson state=on`, within --ready-timeout: service.always_on and state ready, the
    # service record is a foreground service, and (if notifications are enabled) the idle notice is posted in channel
    # `sessions` with title "Ready for tasks".
    notifications = ensure_notifications(dev, args)
    dev.wake()
    start, service, seconds = dev.now(), None, None
    for _ in range(2):  # a launch right after an install is occasionally dropped
        output = dev.launch("alwayson", state="on")
        service, seconds = wait_ready(dev, args.ready_timeout)
        if service is not None:
            break
    seconds = dev.now() - start if seconds is not None else None
    ready = service is not None and service.get("state") == "ready"
    shown = ((service or {}).get("limits") or {}).get("notifications_enabled")
    note = find_notification(dev.notifications(), channel=SESSIONS_CHANNEL)
    checks = {
        "always_on": bool(service and service.get("always_on")),
        "ready": ready,
        "foreground_service": dev.services()["foreground"],
        "idle_notice": check_notice(note, IDLE_TITLE) if shown is not False else None,
    }
    return {"checks": checks, "evidence": {"service": service, "service_fresh": fresh_health(dev), "seconds_to_ready": None if seconds is None else round(seconds, 1),
                                           "notice": note, "notifications_granted": notifications, "launch_output": output.strip()[-200:]}}


def fresh_health(dev):
    """The health answer asked for right now, reduced to what explains a failure: {"state", "degraded_reason"}, or None when the
    service does not answer. Unlike wait_ready's result, never an answer from an earlier poll: a reason recorded here was given at
    this observation, so it can explain a failure seen at this observation and no other."""
    service = dev.service()
    return None if not service else {"state": service.get("state"), "degraded_reason": service.get("degraded_reason")}


def idle_sample(dev):
    power = dev.power()
    service = dev.service()
    return {"t": round(dev.now(), 1), "service_state": service.get("state") if service else None,
            "degraded_reason": service.get("degraded_reason") if service else None,
            "foreground": dev.services()["foreground"], "wake_lock": session_lock_held(power),
            "wakefulness": parse_wakefulness(power)}


def scenario_idle(dev, args):
    # PASS: with the screen off for --idle-minutes, every sample (every --sample-seconds) shows health state ready, the
    # service as a foreground service and no `phoneagent:session` wake lock. INCONCLUSIVE if the screen woke by itself.
    service = dev.service()
    if (blocked := needs_on(service)):
        return blocked
    dev.wake()
    dev.screen_off()
    samples, end = [], dev.now() + args.idle_minutes * 60
    try:
        while True:
            samples.append(idle_sample(dev))
            if dev.now() >= end:
                break
            dev.sleep(max(1, min(args.sample_seconds, end - dev.now())))
    finally:
        dev.wake_quietly()
    result, checks = judge_idle(samples)
    return {"result": result, "checks": checks, "evidence": {"samples": samples}}


def enable_test_mode(dev):
    """`action=jobserver test_mode=1`: the only thing that turns test mode on (the service never does)."""
    dev.wake()
    dev.launch("jobserver", test_mode="1")
    dev.sleep(3)  # the activity starts the server on its own thread


def cancel_unfinished(client, job_ids, note):
    """Cancels every id left in job_ids. Never raises: a failed cancel is recorded in note["cancel_error"]."""
    for job_id in list(job_ids):
        try:
            client.cancel(job_id)
        except Exception as error:  # the cleanup must not mask the error or interrupt that got us here
            note["cancel_error"] = f"cancel of job {job_id} failed: {type(error).__name__}: {error}"[:200]


def run_job(dev, client, seconds, limit):
    """One test-shell job that sleeps `seconds`. Returns what was seen; never raises on a refused submit.
    Whatever ends the call (the deadline, a failed status read, Ctrl-C), a job not known to have ended is cancelled."""
    seen = {"accepted": False, "finished": False, "passed": False, "wake_lock_during": False, "working_seen": False}
    try:
        job_id = client.submit("test-shell", f"sleep {seconds}; echo always-on-job-ok", timeout=60)
    except ApiError as error:
        seen["error"] = f"HTTP {error.status}: {error.message}"[:200]
        return seen
    seen.update(accepted=True, job=job_id)
    unfinished = [job_id]
    try:
        deadline, job = dev.now() + limit, None
        while dev.now() < deadline:
            job = client.job(job_id)
            if job.get("state") not in ACTIVE:
                unfinished.remove(job_id)
                break
            if job.get("state") == "running":
                seen["wake_lock_during"] |= session_lock_held(dev.power())
                service = dev.service()
                seen["working_seen"] |= bool(service and service.get("state") == "working")
            dev.sleep(1)
        else:
            seen["error"] = f"not finished within {limit} s"  # the finally cancels it
            return seen
        seen.update(finished=True, state=job.get("state"), exit=job.get("exit"))
        seen["passed"] = job.get("state") == "exited" and job.get("exit") == 0
        release_start = dev.now()
        while dev.now() - release_start < 15 and session_lock_held(dev.power()):
            dev.sleep(1)
        seen["wake_lock_gone"] = not session_lock_held(dev.power())
        seen["seconds_to_release"] = round(dev.now() - release_start, 1)
        service, _ = wait_ready(dev, 15)
        seen["service_ready_after"] = bool(service and service.get("state") == "ready")
        seen["foreground_after"] = dev.services()["foreground"]
        seen["service_after"] = fresh_health(dev)  # asked now: wait_ready above keeps the last answer it ever got
        return seen
    finally:
        cancel_unfinished(client, unfinished, seen)


def scenario_job(dev, args):
    # PASS: three test-shell jobs, started with the screen off, each accepted (so test mode survived the service's own
    # starts and stops), exited 0, with the `phoneagent:session` wake lock held while it ran and gone within 15 s after,
    # and the service foreground and ready afterwards.
    if args.no_jobs:
        return {"result": "UNSUPPORTED", "note": "--no-jobs: test-shell cannot run on this device"}
    service = dev.service()
    if (blocked := needs_on(service)):
        return blocked
    enable_test_mode(dev)
    if not args.screen_on:
        dev.screen_off()
    try:
        client = dev.client()
        jobs = [run_job(dev, client, args.job_seconds, args.job_seconds + 90) for _ in range(3)]
    finally:
        dev.wake_quietly()
    checks = {
        "all_accepted_test_mode_survives": all(j["accepted"] for j in jobs),
        "all_exited_zero": all(j["passed"] for j in jobs),
        "wake_lock_during_each": all(j["wake_lock_during"] for j in jobs),
        "wake_lock_gone_after_each": all(j.get("wake_lock_gone") for j in jobs),
        "service_foreground_after_each": all(j.get("foreground_after") for j in jobs),
        "service_ready_after_each": all(j.get("service_ready_after") for j in jobs),
    }
    return {"checks": checks, "evidence": {"jobs": jobs, "service_working_seen": [j["working_seen"] for j in jobs]}}


def record_denial(dev, refused):
    """A sticky restart that reached onStartCommand but whose startForeground was refused (seen on API 34-36): what the app
    shows (stopped notice, state degraded in the status), then opening the app recovers. Returns the evidence and checks."""
    note = find_notification(dev.notifications(), title=STOPPED_TITLE)
    foreground = dev.services()["foreground"]
    since = dev.epoch() or 0
    dev.wake()
    dev.launch("alwayson", state="status")
    dev.sleep(3)
    status = parse_logcat_status(dev.shell("logcat -d -v epoch -s PhoneAgent"), since)
    recovered, seconds = wait_ready(dev, 60)
    state = status.get("state") if status else None
    return {"events": refused, "stopped_notice": note, "foreground_before_open": foreground, "status_state_when_opened": state,
            "seconds_to_ready_after_open": None if seconds is None else round(seconds, 1),
            "checks": judge_denial(refused, note, foreground, state, seconds is not None)}


def kill_rows(dev, args):
    rows, index, retried = [], 0, False
    killer = choose_killer(dev.sdk(), dev.is_emulator(), args.killer)
    while index < args.kills:
        before = dev.service()
        pids = dev.pids()
        epoch = dev.epoch()
        running = None if not before or epoch is None else (epoch * 1000 - before.get("since", 0)) / 1000
        repeats = index if args.rapid else 0
        if (not args.rapid or index == 0) and running is not None and running < RESTART_RESET_S + 2:
            dev.sleep(RESTART_RESET_S + 2 - running)  # the restart counter resets after 60 s of running
        budget = restart_budget(repeats, args.start_slack)
        row = {"kill": index + 1, "killer": killer, "pids_before": pids, "rapid_repeats": repeats, "budget_seconds": round(budget, 1)}
        if not pids:
            row["error"] = "the app has no process"
            rows.append(row)
            break
        killed_ms = dev.epoch_ms() or 0
        started = dev.now()
        code, out = dev.adb(*kill_command(killer, dev.package, pids))
        row["kill_exit"], row["kill_output"] = code, out.strip()[-200:]
        service, _ = wait_ready(dev, budget + 15, not_since=before.get("since") if before else None)
        ready = service is not None and service.get("state") == "ready" and (not before or service.get("since") != before.get("since"))
        elapsed = dev.now() - started
        last = (service or {}).get("last_outage") or {}
        row.update(ready=ready, seconds_to_ready=round(elapsed, 1) if ready else None, pids_after=dev.pids(),
                   start_reason=(service or {}).get("start_reason"), last_outage_cause=last.get("cause"),
                   within_budget=ready and elapsed <= budget)
        if not ready and not retried and dev.sdk() in STICKY_DENIAL_APIS:
            refused = refused_events(parse_events(dev.events()), killed_ms)
            if refused:  # tolerated and recorded: the platform refused the restart's startForeground; run this kill once more
                row["denied"] = record_denial(dev, refused)
                rows.append(row)
                retried = True
                continue
        rows.append(row)
        if not ready:
            break
        index += 1
    return rows


def scenario_kill(dev, args):
    # PASS: after SIGKILL of the app's pids (`run-as kill -9`, or `su 0 kill -9` on emulators below API 34), health shows a
    # new service start (`since` changed) in state ready within backoff_delay(repeats) + --start-slack seconds, for each of
    # --kills kills. Normally each kill waits until the service has run 60 s (so the back-off is 1.5 s); --rapid kills at
    # once after each restart (6 s, 24 s, 96 s, 384 s: no cap). Tolerated and recorded (API 34-36 only, once): a restart whose
    # startForeground the platform refused; then the refusal is in the event log, the stopped notice is posted, the service
    # is not a foreground service, the status says degraded, opening the app brings it back, and the kill is run again.
    service = dev.service()
    if (blocked := needs_on(service)):
        return blocked
    rows = kill_rows(dev, args)
    completed = [r for r in rows if "denied" not in r]
    denials = [r["denied"] for r in rows if "denied" in r]
    checks = {"killed_app_process": bool(rows) and all(r.get("kill_exit") == 0 for r in rows),
              "back_within_budget_each_time": len(completed) == args.kills and all(r.get("within_budget") for r in completed)}
    if denials:
        checks["sticky_denial_handled"] = result_of({name: value for d in denials for name, value in d["checks"].items()}) == "PASS"
    return {"checks": checks, "evidence": {"kills": rows, "sticky_denials": len(denials)}}


def scenario_forcestop(dev, args):
    # PASS: after `am force-stop` no process, no foreground service and no health answer for --down-seconds (Android
    # never restarts a force-stopped package by itself); then `am start` of the activity (action=alwayson state=status)
    # brings the service to ready within --recover-seconds. Recorded: the receiver and start events of the app's event log
    # after the force-stop (API 35+ replays LOCKED_BOOT_COMPLETED and BOOT_COMPLETED when the app is opened).
    service = dev.service()
    if (blocked := needs_on(service)):
        return blocked
    dev.wake()
    stopped_ms = dev.epoch_ms() or 0
    dev.shell(f"am force-stop {dev.package}")
    start, down = dev.now(), []
    while dev.now() - start < args.down_seconds:
        dev.sleep(min(5, max(0.1, args.down_seconds - (dev.now() - start))))
        down.append({"t": round(dev.now() - start, 1), "pids": dev.pids(), "foreground": dev.services()["foreground"],
                     "health": dev.service() is not None})
    stayed_down = bool(down) and not any(d["pids"] or d["foreground"] or d["health"] for d in down)
    dev.launch("alwayson", state="status")
    recovered, seconds = wait_ready(dev, args.recover_seconds)
    events = events_since(parse_events(dev.events()), stopped_ms)
    checks = {"stayed_down": stayed_down, "recovered_by_opening_the_app": seconds is not None}
    return {"checks": checks, "evidence": {"down_samples": down, "seconds_to_ready_after_open": None if seconds is None else round(seconds, 1),
                                           "events_after_force_stop": events, "boot_broadcasts_replayed": replayed_boot_actions(events),
                                           "service": recovered}}


def scenario_update(dev, args):
    # PASS (run after an install that replaced the package, with nothing tapped since): health state ready; the service
    # started no earlier than the install (service.since >= lastUpdateTime - 2 s) and the app process is newer than it.
    # `start_reason` is recorded. INCONCLUSIVE if Always on was off (nothing to restart) or not run after an install.
    # With --apk the app is opened first (a force-stopped package gets no MY_PACKAGE_REPLACED), then `adb install -r`.
    install_started = install_ms = None
    if args.apk:
        dev.wake()
        dev.launch("alwayson", state="status")
        wait_ready(dev, args.ready_timeout)
        install_ms = dev.epoch_ms() or 0
        install_started = dev.now()
        code, out = dev.adb("install", "-r", args.apk, timeout=300)
        if code != 0 or "Success" not in out:
            return {"result": "ERROR", "note": f"adb install failed: {out.strip()[-200:]}"}
        dev.sleep(5)
    service, seconds = wait_ready(dev, args.ready_timeout)
    from_install = None if install_started is None or seconds is None else round(dev.now() - install_started, 1)
    if service is not None and not service.get("always_on"):
        return {"result": "INCONCLUSIVE", "evidence": {"service": service},
                "note": "always_on is off: nothing was meant to restart; run enable before the install"}
    dump = dev.shell(f"dumpsys package {dev.package}", timeout=90)
    local, device_epoch = parse_update_time(dump), dev.epoch()
    device_local = dev.shell("date '+%Y-%m-%d %H:%M:%S'").strip()
    updated = local_to_epoch(local, device_epoch, device_local) if local and device_epoch and device_local else None
    pids = dev.pids()
    raw = dev.shell(f"cat /proc/{pids[0]}/stat; echo ===; head -1 /proc/uptime; date +%s") if pids else ""
    process_started = parse_process_start(raw)
    checks = judge_update(service, updated, process_started, seconds is not None)
    evidence = {"service": service, "last_update_time_local": local, "last_update_epoch": updated, "process_start_epoch": process_started,
                "service_started_seconds_after_update": None if updated is None or not service else round(service.get("since", 0) / 1000 - updated, 1),
                "seconds_until_ready_seen": None if seconds is None else round(seconds, 1), "seconds_from_install_to_ready": from_install,
                "events_after_install": events_since(parse_events(dev.events()), install_ms) if install_ms else None,
                "installed_apk_sha256": os.environ.get("INSTALLED_APK_SHA256")}
    if updated is None or not (os.environ.get("INSTALLED_APK_SHA256") or args.apk):
        return {"result": "INCONCLUSIVE", "checks": checks, "evidence": evidence,
                "note": "run inside scripts/install-and-test (or with --apk on an emulator) so the install is known"}
    if os.environ.get("APK_INSTALL_SKIPPED") == "1" and not args.apk:
        return {"result": "INCONCLUSIVE", "checks": checks, "evidence": evidence,
                "note": "install-and-test skipped the install (same APK already on the device): run it with --force-install"}
    return {"checks": checks, "evidence": evidence}


def scenario_revoke_notifications(dev, args):
    # PASS: after `pm revoke POST_NOTIFICATIONS` (API 33+) the service is ready again (a revoke kills the app, so a new
    # start is allowed) and limits.notifications_enabled is false; the permission is granted again afterwards (finally).
    if dev.sdk() < 33:
        return {"result": "UNSUPPORTED", "note": f"API {dev.sdk()}: POST_NOTIFICATIONS is a runtime permission from API 33"}
    service = dev.service()
    if (blocked := needs_on(service)):
        return blocked
    if not ensure_notifications(dev, args):
        return {"result": "INCONCLUSIVE", "note": "the notification permission is not granted; add --grant-notifications"}
    pids, revoked = dev.pids(), False
    try:
        dev.shell(f"pm revoke {dev.package} {PERMISSION}")
        revoked = True
        dev.sleep(2)
        after, seconds = wait_ready(dev, args.ready_timeout)
        limits = (after or {}).get("limits") or {}
        checks = {"service_ready_again": seconds is not None, "notifications_enabled_false": limits.get("notifications_enabled") is False}
        evidence = {"service": after, "seconds_to_ready": None if seconds is None else round(seconds, 1),
                    "pids_before": pids, "pids_after": dev.pids(), "since_changed": bool(after and service and after.get("since") != service.get("since"))}
    finally:
        if revoked:
            dev.shell(f"pm grant {dev.package} {PERMISSION}")
    granted = parse_permission_granted(dev.shell(f"dumpsys package {dev.package}", timeout=90))
    checks["permission_granted_again"] = granted is True
    evidence["limits_after_grant"] = ((dev.service() or {}).get("limits") or {}).get("notifications_enabled")
    return {"checks": checks, "evidence": evidence}


def wait_boot(dev, timeout, old_boot_id):
    """Seconds until the device is back with a new boot id and sys.boot_completed is 1, or None."""
    start = dev.now()
    dev.sleep(10)  # the reboot takes the device offline first
    while dev.now() - start < timeout:
        code, state = dev.adb("get-state", timeout=10)
        if (code == 0 and state.strip() == "device" and dev.shell("getprop sys.boot_completed", timeout=15).strip() == "1"
                and dev.boot_id() not in ("", old_boot_id)):
            return dev.now() - start
        dev.sleep(3)
    return None


def boot_events(dev):
    """The start-related events since the device booted, with seconds counted from the boot, and the uptime now."""
    epoch_ms, uptime = dev.epoch_ms(), dev.uptime()
    if epoch_ms is None or uptime is None:
        return None, uptime
    return events_since(parse_events(dev.events()), epoch_ms - uptime * 1000), uptime


def scenario_reboot(dev, args):
    # PASS: after `adb reboot`, with nobody unlocking or opening the app (the device has no screen lock), health reaches
    # ready within --boot-timeout, started by `boot`, and boot_start_missed_suspected is false. Recorded: seconds from the
    # reboot command to ready, and the receiver events with their seconds since boot (BOOT_COMPLETED can lag by 13-26 s).
    service = dev.service()
    if (blocked := needs_on(service)):
        return blocked
    start, old_boot_id = dev.now(), dev.boot_id()
    dev.adb("reboot", timeout=30)
    booted = wait_boot(dev, args.boot_timeout, old_boot_id)
    if booted is None:
        return {"checks": {"booted": False}, "evidence": {}}
    dev.forward()
    after, _ = wait_ready(dev, args.boot_timeout - (dev.now() - start), not_since=service.get("since"))
    ready = after is not None and after.get("state") == "ready" and after.get("since") != service.get("since")
    ready_after = dev.now() - start
    events, uptime = boot_events(dev)
    checks = {"ready_by_itself": ready, "started_by_boot": (after or {}).get("start_reason") == "boot",
              "no_missed_start_suspected": not (after or {}).get("boot_start_missed_suspected", True)}
    return {"checks": checks, "evidence": {"seconds_to_boot_completed": round(booted, 1), "seconds_to_ready": round(ready_after, 1) if ready else None,
                                           "uptime_when_ready_seen": uptime, "events_seconds_since_boot": events, "service": after}}


def unlock_with_pin(dev, timeout=20):
    """The probe matrix's sequence (wake, dismiss, PIN, enter), then up to `timeout` s for `dumpsys user` to say
    RUNNING_UNLOCKED; tried twice. True if the user is unlocked."""
    for _ in range(2):
        for command, pause in UNLOCK_STEPS:
            dev.shell(command)
            dev.sleep(pause)
        start = dev.now()
        while True:
            if dev.user_state() == "RUNNING_UNLOCKED":
                return True
            if dev.now() - start >= timeout:
                break
            dev.sleep(1)
    return False


def clear_pin(dev, attempts=6):
    """Takes the PIN off again, retrying while the emulator is still starting. True if the clear was accepted."""
    for attempt in range(attempts):
        code, out = dev.adb("shell", "cmd", "lock_settings", "clear", "--old", PIN)
        if lock_command_ok(code, out):
            return True
        dev.adb("wait-for-device", timeout=60)
        dev.sleep(5)
    print(f"WARNING: the PIN {PIN} may still be set on {dev.serial}: clear it by hand", file=sys.stderr)
    return False


def locked_boot(dev, args, service):
    start, old_boot_id = dev.now(), dev.boot_id()
    dev.adb("reboot", timeout=30)
    booted = wait_boot(dev, args.boot_timeout, old_boot_id)
    if booted is None:
        return {"checks": {"booted": False}, "evidence": {}}
    note, before_unlock = None, dev.now()
    while note is None and dev.now() - before_unlock < 60:
        note = find_notification(dev.notifications(), channel="needs_you", title=UNLOCK_TITLE)
        if note is None:
            dev.sleep(2)
    notice_seconds = dev.now() - before_unlock
    locked_services, state_before = dev.services(), dev.user_state()
    unlock_started = dev.now()
    unlocked = unlock_with_pin(dev)
    unlocked_at = dev.now()
    dev.forward()
    after, _ = wait_ready(dev, args.unlock_ready_seconds, not_since=service.get("since")) if unlocked else (None, None)
    ready = after is not None and after.get("state") == "ready"
    ready_at = dev.now()
    gone = None
    if ready:
        gone = find_notification(dev.notifications(), title=UNLOCK_TITLE) is None
    events, uptime = boot_events(dev) if ready else (None, None)
    checks = {"unlock_notice_before_unlock": note is not None, "notice_is_public": None if note is None else note["visibility"] == "PUBLIC",
              "no_foreground_service_while_locked": not locked_services["foreground"], "unlocked": unlocked,
              "ready_after_unlock_with_no_tap": ready, "started_by_boot": (after or {}).get("start_reason") == "boot",
              "no_missed_start_suspected": None if after is None else not after.get("boot_start_missed_suspected", True),
              "notice_gone_after_unlock": gone}
    evidence = {"seconds_to_boot_completed": round(booted, 1), "user_state_before_unlock": state_before,
                "seconds_notice_seen_after_boot_completed": round(notice_seconds, 1) if note else None,
                "seconds_unlock_sequence": round(unlocked_at - unlock_started, 1),
                "seconds_unlocked_to_ready": round(ready_at - unlocked_at, 1) if ready else None,
                "uptime_when_ready_seen": uptime, "events_seconds_since_boot": events, "notice": note, "service": after}
    return {"checks": checks, "evidence": evidence}


def scenario_reboot_locked(dev, args):
    # PASS (emulators only): with a PIN set and the device rebooted, the unlock notice ("Unlock to start Sminarium",
    # channel needs_you, public) is posted BEFORE the unlock; after the unlock (the probe matrix's input sequence, user
    # state RUNNING_UNLOCKED) the service is ready with no tap within --unlock-ready-seconds (60: BOOT_COMPLETED lags the
    # unlock by up to 26 s), started by boot, no missed start suspected, and the notice is gone. The PIN is cleared again
    # in a finally block (retried), and a pin_cleared check says whether it worked.
    if not dev.is_emulator():  # never set a PIN on a device that does not say it is an emulator
        return {"result": "ERROR", "note": f"{dev.serial} is not an emulator (no qemu/ranchu/goldfish property): reboot-locked sets a PIN and is refused"}
    service = dev.service()
    if (blocked := needs_on(service)):
        return blocked
    code, out = dev.adb("shell", "cmd", "lock_settings", "set-pin", PIN)
    if not lock_command_ok(code, out):
        return {"result": "INCONCLUSIVE", "note": f"the emulator already has a lock or the PIN was refused: {out.strip()[-200:]}"}
    try:
        outcome = locked_boot(dev, args, service)
    finally:
        cleared = clear_pin(dev)
    outcome["checks"]["pin_cleared"] = cleared
    return outcome


def tap_notification(dev, *texts):
    """Opens the shade, finds the first of `texts` in a uiautomator dump and taps its centre, then closes the shade. A
    collapsed group of the app's notices (Android groups two of them on API 33) is expanded first: a tap on a collapsed
    group's row does not fire the notice's intent. True if a tap was sent."""
    dev.shell("cmd statusbar expand-notifications")
    dev.sleep(2)
    dump = dev.adb("exec-out", "uiautomator", "dump", "/dev/tty", timeout=30)[1]
    expander = find_group_expander(dump, *texts)
    if expander is not None:
        dev.shell(f"input tap {expander[0]} {expander[1]}")
        dev.sleep(1.5)
        dump = dev.adb("exec-out", "uiautomator", "dump", "/dev/tty", timeout=30)[1]
    center = next((c for c in (find_node_center(dump, text) for text in texts) if c is not None), None)
    if center is not None:
        dev.shell(f"input tap {center[0]} {center[1]}")
        dev.sleep(2)
    dev.shell("cmd statusbar collapse")
    return center is not None


def scenario_fallback_notice(dev, args):
    # PASS: with Always on ready, `state=notice_test` makes the app stop its own service (the flag stays on) and post
    # "Sminarium is stopped" / "Tap to start it."; the service record is then NOT a foreground service; the shell opens
    # the shade (`cmd statusbar expand-notifications`), finds the "Tap to start it." node in a `uiautomator dump`, taps its
    # centre (`input tap`) and closes the shade; health shows ready again within FALLBACK_READY_S. UNSUPPORTED (with the
    # reason in `note`) if the notice is not posted or the shell cannot find or tap it; FAIL if the service was still
    # a foreground service before the tap or did not come back. Never PASS without the down-before-tap evidence.
    ensure_notifications(dev, args)
    dev.wake()
    service, seconds = None, None
    for _ in range(2):  # a launch right after an install is occasionally dropped
        dev.launch("alwayson", state="on")
        service, seconds = wait_ready(dev, args.ready_timeout)
        if seconds is not None:
            break
    if seconds is None or not service.get("always_on"):
        return {"result": "INCONCLUSIVE", "evidence": {"service": service},
                "note": "Always on did not reach state ready before the test"}
    dev.launch("alwayson", state="notice_test")
    note, start = None, dev.now()
    while note is None and dev.now() - start < 20:
        note = find_notification(dev.notifications(), title=STOPPED_TITLE)
        if note is None:
            dev.sleep(1)
    up_before = dev.services()["foreground"]
    start = dev.now()
    while up_before and dev.now() - start < 10:  # the stop may lag the notice by a moment
        dev.sleep(1)
        up_before = dev.services()["foreground"]
    during = dev.service()
    tapped = note is not None and not up_before and tap_notification(dev, STOPPED_TEXT, STOPPED_TITLE)
    after, seconds = wait_ready(dev, FALLBACK_READY_S) if tapped else (None, None)
    result = judge_fallback(note is not None, tapped, up_before, seconds is not None)
    outcome = {"result": result, "evidence": {"notice": note, "service_up_before_tap": up_before, "health_before_tap": during,
                                              "tapped": tapped, "seconds_to_ready_after_tap": None if seconds is None else round(seconds, 1),
                                              "service": after}}
    if result == "UNSUPPORTED":
        outcome["note"] = ("the notice was not found in `dumpsys notification` (notifications blocked, no notice_test in this build, "
                           "or the dump hides it)" if note is None else
                           "the shell could not find or tap the notice (shade or uiautomator dump not usable here)")
    return outcome


def scenario_limits(dev, args):
    # OBSERVED: health service.limits, printed. FAIL if the health endpoint has no service object.
    service = dev.service()
    limits = (service or {}).get("limits")
    if limits is not None:
        print(json.dumps(limits), flush=True)
    return {"result": "OBSERVED" if limits is not None else "FAIL", "evidence": {"limits": limits, "state": (service or {}).get("state")}}


def scenario_soak(dev, args):
    # PASS: for --hours, with the screen off and no tablet lock taken per sample, health sampled every
    # --soak-sample-seconds (a failed sample is retried every 15 s): the good samples cover the run from its start to its
    # end (soak_coverage: no gap longer than the interval + --gap-limit, a last success within that of the end, at least
    # 90 % of the expected samples), no state other than ready or working, and every hourly test-shell job accepted and
    # exited 0.
    # Also reported: jobs accepted/finished, states seen, peak battery temperature, how often the screen was found on.
    service = dev.service()
    if (blocked := needs_on(service)):
        return blocked
    jobs_on = not args.no_jobs
    client = None
    if jobs_on:
        enable_test_mode(dev)
        client = dev.client()
    dev.wake()
    dev.screen_off()
    begin = dev.now()
    end = begin + args.hours * 3600
    samples, jobs, current, next_sample, next_job, woke = [], [], None, begin, begin, 0
    try:
        while dev.now() < end:
            now = dev.now()
            if current is not None:
                current = poll_soak_job(dev, client, current, jobs)
            if now >= next_sample:
                power = dev.power()
                if parse_wakefulness(power) == "Awake":
                    woke += 1
                    dev.shell("input keyevent KEYCODE_SLEEP")
                state = dev.service()
                battery = parse_battery(dev.shell("dumpsys battery"))
                sample = {"t": round(now - begin, 1), "ok": state is not None, "state": (state or {}).get("state"),
                          "temp_c": battery["temperature_c"], "battery_level": battery["level"]}
                samples.append(sample)
                dev.emit({"scenario": "soak", "type": "sample", "at_utc": utc(), **sample})
                next_sample = now + (args.soak_sample_seconds if sample["ok"] else 15)
            if jobs_on and current is None and now >= next_job and end - now > args.job_seconds + 120:
                current = start_soak_job(dev, client, args, jobs)
                next_job = now + args.soak_job_seconds
            dev.sleep(max(0.5, min(5, end - dev.now())))
        sampling_ended = dev.now() - begin  # the run's own end: the coverage is judged against it
        while current is not None and dev.now() < end + 120:  # let the last job finish
            dev.sleep(2)
            current = poll_soak_job(dev, client, current, jobs)
        if current is not None:
            poll_soak_job(dev, client, dict(current, deadline=0), jobs)  # cancels it and records it as unfinished
            current = None
    finally:
        if current is not None:  # an exception or Ctrl-C left an accepted job running
            cancel_unfinished(client, [current["id"]], {})
        dev.wake_quietly()
    summary = summarize_soak(samples, jobs, args.soak_sample_seconds, args.gap_limit, args.hours, sampling_ended)
    summary["screen_found_on"] = woke
    return {"checks": judge_soak(summary), "evidence": summary}


def start_soak_job(dev, client, args, jobs):
    """Submits the hourly job. Returns the pending record, or None if it was refused (recorded as not accepted)."""
    try:
        job_id = client.submit("test-shell", f"sleep {args.job_seconds}; echo always-on-soak-ok", timeout=120)
    except ApiError as error:
        jobs.append({"accepted": False, "finished": False, "passed": False, "error": f"HTTP {error.status}: {error.message}"[:200]})
        return None
    return {"id": job_id, "deadline": dev.now() + args.job_seconds + 300}


def read_soak_job(dev, client, job_id):
    """The job's status, retried READ_TRIES times a second apart; None if every read failed."""
    for attempt in range(READ_TRIES):
        try:
            return client.job(job_id)
        except (ApiError, TimeoutError, OSError):
            if attempt + 1 < READ_TRIES:
                dev.sleep(1)
    return None


def poll_soak_job(dev, client, pending, jobs):
    """One poll of the pending job. Returns it while it runs, None once it is recorded in jobs.
    A failed read is retried; if every try fails the job stays pending for the next poll, and is recorded as failed only
    after READ_FAILED_POLLS polls in a row failed or its deadline passed (it is then cancelled, as is one still running)."""
    job = read_soak_job(dev, client, pending["id"])
    pending["failed_polls"] = 0 if job is not None else pending.get("failed_polls", 0) + 1
    active = job is not None and job.get("state") in ACTIVE
    if dev.now() < pending["deadline"] and (active or (job is None and pending["failed_polls"] < READ_FAILED_POLLS)):
        return pending
    row = {"accepted": True}
    if job is None or active:  # unreadable, or still running at the deadline: it must not be left running
        cancel_unfinished(client, [pending["id"]], row)
    final = job is not None and not active
    row.update(finished=final, passed=final and job.get("state") == "exited" and job.get("exit") == 0, state=(job or {}).get("state"))
    if job is None:
        row["error"] = f"status unreadable ({pending['failed_polls']} polls of {READ_TRIES} reads failed)"
    jobs.append(row)
    return None


RUNNERS = {"enable": scenario_enable, "idle": scenario_idle, "job": scenario_job, "kill": scenario_kill,
           "forcestop": scenario_forcestop, "update": scenario_update, "revoke-notifications": scenario_revoke_notifications,
           "reboot": scenario_reboot, "reboot-locked": scenario_reboot_locked, "fallback-notice": scenario_fallback_notice,
           "limits": scenario_limits, "soak": scenario_soak}


def run_scenario(dev, args, name):
    row = {"scenario": name, "serial": dev.serial, "package": dev.package, "started_utc": utc()}
    start = dev.now()
    try:
        row["sdk"] = dev.sdk()
        outcome = RUNNERS[name](dev, args)
        row.update(outcome)
        row.setdefault("checks", {})
        if "result" not in row:
            row["result"] = result_of(row["checks"])
    except Exception as error:  # a scenario that breaks is an ERROR row, not the end of the run
        row.update(result="ERROR", error=scrub(f"{type(error).__name__}: {error}", dev.secret())[:300])
    row["seconds"] = round(dev.now() - start, 1)
    return row


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scenarios", nargs="+", choices=SCENARIOS, metavar="scenario", help="one or more of: " + ", ".join(SCENARIOS))
    parser.add_argument("--serial", default=os.environ.get("ANDROID_SERIAL"), help="adb serial (default: $ANDROID_SERIAL, which scripts/tablet sets)")
    parser.add_argument("--package", default=PACKAGE)
    parser.add_argument("--output", required=True, help="JSON lines results file (appended); use a new file name every run")
    parser.add_argument("--port", type=int, default=SERVER_PORT, help="local port forwarded to the app's 8766 (default 8766; change it to test two devices at once)")
    parser.add_argument("--no-jobs", action="store_true", help="no test-shell jobs (emulators cannot run harness binaries): `job` is UNSUPPORTED, `soak` samples only")
    parser.add_argument("--grant-notifications", action="store_true", help="API 33+: grant POST_NOTIFICATIONS if missing (enable, revoke-notifications); revoked again at the end of the run")
    parser.add_argument("--i-am-the-owner-present", action="store_true", help="allow `reboot` on a device that is not an emulator")
    parser.add_argument("--owner-approved-lock-hold", action="store_true", help="the owner approved holding the tablet lock for a soak over one hour")
    parser.add_argument("--apk", help="update on an emulator: `adb install -r` this APK first (the tablet uses scripts/install-and-test)")
    parser.add_argument("--ready-timeout", type=int, default=60, help="seconds to wait for state ready (enable, update, revoke-notifications, fallback-notice)")
    parser.add_argument("--idle-minutes", type=float, default=10, help="idle: minutes with the screen off")
    parser.add_argument("--sample-seconds", type=int, default=30, help="idle: seconds between samples")
    parser.add_argument("--job-seconds", type=int, default=6, help="job, soak: seconds each test-shell job sleeps")
    parser.add_argument("--screen-on", action="store_true", help="job: keep the screen on (default: off)")
    parser.add_argument("--kills", type=int, default=2, help="kill: how many kills")
    parser.add_argument("--rapid", action="store_true", help="kill: kill again right after each restart, to see the back-off grow (1.5, 6, 24, 96, 384 s; no cap)")
    parser.add_argument("--start-slack", type=float, default=30, help="kill: seconds on top of the back-off for the process start, sweep and server bind")
    parser.add_argument("--killer", choices=KILLERS, default="auto", help="kill: `run-as` (API 34+, tablet) or `su` (`su 0 kill -9`, userdebug emulators below API 34); auto picks by API")
    parser.add_argument("--unlock-ready-seconds", type=int, default=UNLOCK_READY_S, help="reboot-locked: seconds from the unlock to ready (BOOT_COMPLETED can lag the unlock by up to 26 s)")
    parser.add_argument("--down-seconds", type=int, default=75, help="forcestop: seconds the service must stay down")
    parser.add_argument("--recover-seconds", type=int, default=30, help="forcestop: seconds from opening the app to ready")
    parser.add_argument("--boot-timeout", type=int, default=300, help="reboot, reboot-locked: seconds from `adb reboot` to ready")
    parser.add_argument("--hours", type=float, default=8, help="soak: hours")
    parser.add_argument("--soak-sample-seconds", type=int, default=60, help="soak: seconds between health samples (an outage shorter than this can go unseen)")
    parser.add_argument("--soak-job-seconds", type=int, default=3600, help="soak: seconds between test-shell jobs")
    parser.add_argument("--gap-limit", type=int, default=60, help="soak: report a gap when good samples (and the run's start and end) are more than the interval plus this many seconds apart; the soak fails on any gap")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.serial:
        parser.error("no device: pass --serial, or run under scripts/tablet (it sets ANDROID_SERIAL)")
    dev = Device(args.serial, args.package, args.port)
    problem = check_arguments(args, args.serial, os.environ, dev.is_emulator())
    if problem:
        parser.error(problem)

    def interrupt(signum, frame):  # SIGTERM and SIGHUP end the run like Ctrl-C, so the finally blocks restore what changed
        raise KeyboardInterrupt(signal.Signals(signum).name)
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, interrupt)
    dev.forward()
    rows, context = [], first_row_context()
    with open(args.output, "a") as out:
        def write(row):
            out.write(scrub(json.dumps(row), dev.secret()) + "\n")
            out.flush()
        dev.emit = write
        try:
            for name in args.scenarios:
                row = {**run_scenario(dev, args, name), **context}
                context = {}  # only the first row of the run carries the APK hash
                write(row)
                rows.append(row)
                error = results_ledger.append(backend="emu" if dev.is_emulator() else "app", runner="always_on_test", harness=None,
                                              task=name, result=row["result"], seconds=row.get("seconds"),
                                              build={"apk_sha256": os.environ["INSTALLED_APK_SHA256"]} if os.environ.get("INSTALLED_APK_SHA256") else {},
                                              file=args.output)
                if error:
                    print("warning: " + error, file=sys.stderr)
                print(f"{name:22} {row['result']:12} {scrub(json.dumps(row.get('checks')), dev.secret())}", flush=True)
        finally:
            dev.run_undo()
    return 0 if all(r["result"] in GOOD for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
