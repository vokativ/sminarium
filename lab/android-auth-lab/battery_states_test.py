#!/usr/bin/env python3
"""Does Always on survive the app's battery settings? (docs/PHONE_FLOW.md section 3, docs/flow-research/11)

Android lets the user, and some makers' power managers, restrict what an app may do in the background. This runner puts the
app in each of three states, and in each one runs `always_on_test.py enable idle job` (service up, screen off for
--idle-minutes with health ready at every sample, three jobs with the screen off):

  as-found                    the state the device is in (on a stock phone: "Optimized").
  standby-bucket-restricted   `am set-standby-bucket <package> restricted`. Opening the app moves it back to the active bucket
                              at once, so this only shows what a restricted bucket does while the app is running.
  background-denied           the app op RUN_ANY_IN_BACKGROUND denied, which is what Settings > Apps > the app > App battery
                              usage > Restricted does (the app reports `degraded_reason: background_restricted`).

    scripts/tablet python3 lab/android-auth-lab/battery_states_test.py --i-am-the-owner-present --output <new-file>.jsonl
    scripts/tablet python3 lab/android-auth-lab/battery_states_test.py --state as-found --output <new-file>.jsonl

Rows of --output (JSON lines, appended; use a new file name every run): `start` (device, the app's battery state, and what to set by
hand if this run is killed), `always_on_before`, then per state `state_set` and `result` (the three always-on rows' results,
whether the app survived, the `degraded_reason` values its health reported, its state afterwards), `restored` (one entry per
setting), and one `summary`. always_on_test's own rows go to `<output stem>-<state>-always-on.jsonl` (only a terminal `.jsonl` is
replaced), created empty by this run and refused if they already exist. --output is made absolute first, so a relative path means the
same file to this process and to the children, which run in another directory; its directory must exist and the name must not be a symlink.

The runner MEASURES, it does not require the app to survive a restricted state (a maker may or may not stop it). The PASS rule
(`summary` row; exit code 0 only on PASS):
  * every state was measured: always_on_test exited 0 or 1 within its time limit and wrote a PASS or FAIL row for each of enable,
    idle and job in this run's own output file (a missing row, ERROR, INCONCLUSIVE or an infrastructure failure is `error`); and
  * every measured state either survived (all three PASS) or EACH failed scenario is explained by its own observations: enable by the
    fresh health asked for after enabling, idle by every not-ready or not-foreground sample, job by the fresh health after every job
    that left the service not ready or not foreground, each saying `background_restricted`, and only 'not ready' and 'not foreground'
    are explainable (a refused job, a job not exiting 0, a wake lock wrong, the screen waking are not). A reason from one observation
    never excuses another scenario's failure. An app that stopped and did not say why at that observation is the failure this test
    exists to find (`unexplained`); and
  * everything the run changed is back, each checked by reading it: the app op, the notification permission, Always on, and last
    the standby bucket (it is set after the last launch of the app, which would move it to the active bucket on its own).
The run refuses to start, before changing anything, when it cannot read the app's state or cannot put it back: an app op that reads
`default` (see below), an unreadable one, or a standby bucket without a name `am set-standby-bucket` takes.

The app op is restored to the mode it had, `allow` when it was never set, and never to `default`: `cmd appops set <package>
RUN_ANY_IN_BACKGROUND default` leaves the Pixel Tablet's app reporting `background_restricted` (Always on fails as if the app were
Restricted) until it is set to `allow` (22 October 2026). A device already in that state is refused, with the fix.
Only `as-found` can be run without --i-am-the-owner-present: the other states change the app's own battery management.
The notification permission is granted for the run if it is missing (--grant-notifications of always_on_test) and put back.

Interrupts: Ctrl-C, SIGTERM and SIGHUP stop always_on_test with SIGINT first (so its own clean-up runs), then restore. A SIGKILL or
a lost host runs no clean-up: the `start` row says what to set by hand.
A device that is not an emulator must be used under scripts/tablet or scripts/install-and-test (TABLET_LOCK_HELD is set there).
"""
import argparse
import json
import os
import re
import sys
import time

import run_suite
from always_on_test import PERMISSION, is_emulator, parse_permission_granted
from runner_common import AdbError, adb as _adb, install_termination_handlers, reserve_new, resolve_output, run_child, sibling
from screen_off_test import read_always_on

PACKAGE = run_suite.PACKAGE
HERE = os.path.dirname(os.path.abspath(__file__))
STATES = ["as-found", "standby-bucket-restricted", "background-denied"]
BUCKETS = {10: "active", 20: "working_set", 30: "frequent", 40: "rare", 45: "restricted"}
SCENARIOS = ["enable", "idle", "job"]
MEASURED = ("PASS", "FAIL")


# ---- parsing and judging (no device) -----------------------------------------------------------------------------

def parse_appop(text):
    """The mode RUN_ANY_IN_BACKGROUND has, from `cmd appops get <package> RUN_ANY_IN_BACKGROUND`:
      'RUN_ANY_IN_BACKGROUND: deny'              -> 'deny' (an explicit mode, whatever it is).
      'RUN_ANY_IN_BACKGROUND: default'           -> 'default': what `cmd appops set ... default` leaves behind. The caller refuses it.
      'No operations. | Default mode: allow'     -> 'allow' (never set: the system's default mode).
    ValueError when the text says none of these (an empty or failed read must not become a mode to restore)."""
    explicit = re.search(r"RUN_ANY_IN_BACKGROUND:\s*(\w+)", text)
    if explicit:
        return explicit.group(1)
    fallback = re.search(r"No operations\..*Default mode:\s*(\w+)", text, re.S)
    if fallback:
        return fallback.group(1)
    raise ValueError(f"cannot read the app op from {text.strip()[:80]!r}")


def bucket_name(text):
    """The name `am set-standby-bucket` takes, for the number `am get-standby-bucket` prints; None if unknown."""
    match = re.search(r"\d+", text)
    return BUCKETS.get(int(match.group())) if match else None


def baseline_problem(state):
    """A message if the app's state before the run is one the runner cannot put back, else None."""
    if state["run_any_in_background"] == "default":
        return ("the app op RUN_ANY_IN_BACKGROUND reads 'default', which leaves this app reporting background_restricted (the state "
                "an earlier test left on the Pixel Tablet on 22 October 2026). Set it to what Settings 'Optimized' uses, "
                f"`cmd appops set {PACKAGE} RUN_ANY_IN_BACKGROUND allow`, and run again")
    if bucket_name(state["bucket"]) is None:
        return f"the standby bucket reads {state['bucket']!r}, which has no name `am set-standby-bucket` takes: it could not be put back"
    return None


EXPLAINING = ("background_restricted",)  # what the app says when the system restricted its background use: the one state this test creates
# the failed checks of each scenario that a restriction can legitimately cause: the service not ready, or not in the foreground. Anything else
# failing (a job refused or not exiting 0, a wake lock not held or not released, the idle notice missing, the screen waking) is not explained by it.
EXPLAINABLE = {"enable": {"ready", "foreground_service"},
               "idle": {"ready_every_sample", "foreground_every_sample"},
               "job": {"service_foreground_after_each", "service_ready_after_each"}}


def failed_checks(row):
    return {name for name, value in (row.get("checks") or {}).items() if value is False}


def explain(name, row):
    """Whether the FAIL of scenario `name` (its row) is explained, from THAT scenario's own observations only: (True, [reasons]) or
    (False, why not). A reason given at one observation explains the failures seen at that observation and no other:
      enable  the fresh health asked for after enabling says background_restricted; only 'not ready' and 'not foreground' are explainable.
      idle    every sample that was not ready or not in the foreground carries background_restricted itself (a bare `degraded` does not
              count: the service also reports it for a failed start); the wake lock and the screen must have been right.
      job     every job after which the service was not ready or not foreground carries background_restricted in its own fresh health;
              jobs not accepted, not exiting 0, or with the wake lock wrong are not explainable.
    Rows from before the fresh fields existed explain nothing."""
    failed = failed_checks(row)
    if not failed:
        return False, "FAIL row with no failed check"
    if not failed <= EXPLAINABLE[name]:
        return False, f"failed checks a restriction does not explain: {sorted(failed - EXPLAINABLE[name])}"
    evidence = row.get("evidence") or {}
    reasons = set()
    if name == "enable":
        fresh = evidence.get("service_fresh") or {}
        observations = [fresh]
    elif name == "idle":
        observations = [s for s in evidence.get("samples") or [] if s.get("service_state") != "ready" or not s.get("foreground")]
    else:
        observations = [j.get("service_after") or {} for j in evidence.get("jobs") or []
                        if not j.get("service_ready_after") or not j.get("foreground_after")]
    if not observations:
        return False, "no observation of the failure to attach a reason to"
    for observation in observations:
        reason = observation.get("degraded_reason")
        if reason not in EXPLAINING:
            return False, f"an observation of the failure carries reason {reason!r}, not one of {list(EXPLAINING)}"
        reasons.add(reason)
    return True, sorted(reasons)


def summarise_state(rows, exit_code):
    """From the rows always_on_test wrote for one state in this run and its exit code: whether the state was measured at all (exactly one
    PASS or FAIL row for each of enable, idle and job; a duplicate or missing row, ERROR, INCONCLUSIVE, a crash or a timeout is an error),
    whether the app survived, and for each FAIL whether that scenario's own observations explain it (see explain).
    `exit_code` None means it was stopped after a timeout."""
    by_name = {}
    for row in rows:
        by_name.setdefault(row.get("scenario"), []).append(row)
    results = {name: (by_name[name][0].get("result") if len(by_name.get(name, [])) == 1 else None) for name in SCENARIOS}
    measured = exit_code in (0, 1) and all(results[name] in MEASURED for name in SCENARIOS)
    survived = measured and all(results[name] == "PASS" for name in SCENARIOS)
    explanations, reasons = {}, set()
    if measured:
        for name in SCENARIOS:
            if results[name] == "FAIL":
                ok, detail = explain(name, by_name[name][0])
                explanations[name] = {"explained": ok, **({"reasons": detail} if ok else {"why_not": detail})}
                reasons.update(detail if ok else [])
    return {"results": results, "measured": measured, "survived": survived, "explanations": explanations,
            "degraded_reasons": sorted(reasons), "error": not measured,
            "unexplained": measured and not survived and not all(e["explained"] for e in explanations.values())}


def judge(outcomes, restored):
    """PASS when there was a state, every state was measured, none stopped without saying why, and everything was put back."""
    if not outcomes or not restored or any(o["error"] or o["unexplained"] for o in outcomes):
        return "FAIL"
    return "PASS"


def check_arguments(args, environ, emulator):
    """A message if the run must not start, else None."""
    if not emulator and not environ.get("TABLET_LOCK_HELD"):
        return "this is not an emulator: run this under scripts/tablet or scripts/install-and-test (AGENTS.md R4)"
    changing = [s for s in (args.state or STATES) if s != "as-found"]
    if changing and not args.i_am_the_owner_present:
        return f"{', '.join(changing)} change the app's battery management: only with --i-am-the-owner-present (or --state as-found)"
    return None


def child_output(args, state):
    return sibling(args.output, f"-{state}-always-on.jsonl")


# ---- the device --------------------------------------------------------------------------------------------------

class Device:
    def __init__(self, serial):
        self.serial = serial
        self.sleep = time.sleep

    def adb(self, *args, timeout=60, check=True):
        return _adb(self.serial, *args, timeout=timeout, check=check).strip()

    def state(self):
        """The app's battery state; raises AdbError or ValueError when it cannot be read (nothing is guessed)."""
        return {"bucket": self.adb("shell", "am", "get-standby-bucket", PACKAGE),
                "run_any_in_background": parse_appop(self.adb("shell", "cmd", "appops", "get", PACKAGE, "RUN_ANY_IN_BACKGROUND")),
                "deviceidle_whitelisted": PACKAGE in self.adb("shell", "dumpsys", "deviceidle", "whitelist"),
                "foreground_service": "AgentService" in self.adb("shell", "dumpsys", "activity", "services", PACKAGE)}

    def notifications_granted(self):
        return parse_permission_granted(self.adb("shell", "dumpsys", "package", PACKAGE, timeout=90))

    def set_notifications(self, granted):
        self.adb("shell", "pm", "grant" if granted else "revoke", PACKAGE, PERMISSION)

    def set_always_on(self, value):
        self.adb("shell", "am", "start", "-f", "0x10008000", "-n", PACKAGE + "/.AuthLabActivity",
                 "--es", "action", "alwayson", "--es", "state", "on" if value else "off")
        self.sleep(8)

    def set_bucket(self, name):
        self.adb("shell", "am", "set-standby-bucket", PACKAGE, name)

    def set_appop(self, mode):
        self.adb("shell", "cmd", "appops", "set", PACKAGE, "RUN_ANY_IN_BACKGROUND", mode)


def utc():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def read_rows(path):
    try:
        with open(path) as handle:
            return [json.loads(line) for line in handle if line.strip()]
    except OSError:
        return []


def run_always_on(args, state):
    """Runs always_on_test.py for one state into its own (new) output file and summarises what it wrote."""
    out = child_output(args, state)
    code, _, err, timed_out = run_child([sys.executable, os.path.join(HERE, "always_on_test.py"), *SCENARIOS, "--idle-minutes",
                                         str(args.idle_minutes), "--grant-notifications", "--serial", args.serial, "--output", out],
                                        HERE, int(args.idle_minutes * 60) + 900)
    exit_code = None if timed_out else code
    return {"exit": exit_code, "timed_out": timed_out, "stderr_tail": err[-200:], **summarise_state(read_rows(out), exit_code)}


def restore_all(dev, before, always_on_before, notifications_before):
    """Puts every setting the run may have changed back, each step on its own so that one failure does not skip the rest, and checks
    each by reading it. The bucket goes last: every launch of the app (setting Always on, reading it) moves the bucket to active.
    Returns {setting: None if put back else the reason}."""
    problems = {}

    def step(name, action, verify):
        try:
            action()
            ok = verify()
            problems[name] = None if ok else "read back a different value"
        except (Exception, SystemExit) as error:  # any failure: the next steps must still run (read_always_on exits, or raises CalledProcessError)
            problems[name] = f"{type(error).__name__}: {error}"

    if always_on_before is not None:
        step("always_on", lambda: dev.set_always_on(always_on_before), lambda: read_always_on() == always_on_before)
    if notifications_before is not None:  # None: API below 33, no such permission
        step("notifications", lambda: dev.set_notifications(notifications_before) if dev.notifications_granted() != notifications_before else None,
             lambda: dev.notifications_granted() == notifications_before)
    step("app_op", lambda: dev.set_appop(before["run_any_in_background"]),
         lambda: dev.state()["run_any_in_background"] == before["run_any_in_background"])
    step("standby_bucket", lambda: dev.set_bucket(bucket_name(before["bucket"])),
         lambda: bucket_name(dev.state()["bucket"]) == bucket_name(before["bucket"]))
    return problems


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--serial", default=os.environ.get("ANDROID_SERIAL"), help="adb serial (default: $ANDROID_SERIAL, which scripts/tablet sets)")
    parser.add_argument("--state", action="append", choices=STATES, help="default: all three")
    parser.add_argument("--idle-minutes", type=float, default=6, help="minutes with the screen off in each state")
    parser.add_argument("--i-am-the-owner-present", action="store_true", help="required for the states that change the app's battery management")
    parser.add_argument("--output", required=True, help="JSON lines results file (appended); use a new file name every run")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.output = resolve_output(args.output)  # once, before anything else: the children run in another directory
    except ValueError as error:
        parser.error(str(error))
    if not args.serial:
        parser.error("no device: pass --serial, or run under scripts/tablet (it sets ANDROID_SERIAL)")
    os.environ["ANDROID_SERIAL"] = args.serial  # screen_off_test.read_always_on and run_suite use it
    install_termination_handlers()
    dev = Device(args.serial)

    def getprop(name):
        return dev.adb("shell", "getprop", name, timeout=15)

    problem = check_arguments(args, os.environ, is_emulator(args.serial, getprop))
    if problem:
        parser.error(problem)
    states = list(dict.fromkeys(args.state or STATES))

    def emit(row):
        row["at_utc"] = utc()
        with open(args.output, "a") as out:
            out.write(json.dumps(row) + "\n")
        print(json.dumps(row)[:400], flush=True)

    try:
        before = dev.state()
        sdk = int(getprop("ro.build.version.sdk"))
        notifications_before = dev.notifications_granted() if sdk >= 33 else None  # POST_NOTIFICATIONS is a runtime permission from API 33
        if sdk >= 33 and notifications_before is None:
            raise ValueError(f"{PERMISSION} is not listed in `dumpsys package {PACKAGE}`")
    except (AdbError, ValueError) as error:  # nothing has been changed yet
        parser.error(f"cannot read the app's battery state, so it could not be put back: {error}")
    problem = baseline_problem(before)
    if problem:
        parser.error(problem)
    try:  # every read-only query is done here, before anything is reserved: a failure now leaves nothing behind
        info = {"android": getprop("ro.build.version.release"), "maker": getprop("ro.product.manufacturer"), "model": getprop("ro.product.model")}
    except AdbError as error:
        parser.error(f"cannot read the device's properties: {error}")
    reserved = []
    try:  # each child's own new results file, created now and exclusively: nothing in it can be an older run's; only once every refusal above is behind us
        for s in states:
            reserve_new(child_output(args, s))
            reserved.append(child_output(args, s))
    except OSError as error:  # FileExistsError, or the directory not writable: give back what was reserved
        for path in reserved:
            os.unlink(path)
        if isinstance(error, FileExistsError):
            parser.error(f"{error.filename} exists: always_on_test appends to its output, so an old file would be judged as this run's. Use a new --output")
        parser.error(f"cannot create the child results file: {error}")
    start = {"event": "start", "state": before, "notifications_granted": notifications_before, **info,
             "to_restore_by_hand": f"cmd appops set {PACKAGE} RUN_ANY_IN_BACKGROUND {before['run_any_in_background']}; "
                                   f"am set-standby-bucket {PACKAGE} {bucket_name(before['bucket'])}; Always on as it was; "
                                   f"POST_NOTIFICATIONS granted={notifications_before}",
             **run_suite.first_row_context()}
    try:
        emit(start)
    except OSError:  # the results file cannot be written: no run, so give the reservations back
        for path in reserved:
            os.unlink(path)
        raise
    outcomes, always_on_before, problems = [], None, {}
    try:
        always_on_before = read_always_on()
        emit({"event": "always_on_before", "always_on": always_on_before})
        for state in states:
            dev.set_always_on(False)
            if state == "standby-bucket-restricted":
                dev.set_bucket("restricted")
            elif state == "background-denied":
                dev.set_bucket("active")
                dev.set_appop("deny")
            dev.sleep(2)
            emit({"event": "state_set", "tag": state, "state": dev.state()})
            outcome = run_always_on(args, state)
            emit({"event": "result", "tag": state, "state_after": dev.state(), **outcome})
            outcomes.append(outcome)
            dev.set_appop(before["run_any_in_background"])
            dev.set_bucket(bucket_name(before["bucket"]))
    finally:
        problems = restore_all(dev, before, always_on_before, notifications_before)
        restored = not any(problems.values())
        emit({"event": "restored", "state_before": before, "always_on_before": always_on_before, "ok": restored, "problems": problems})
    result = judge(outcomes, restored)
    emit({"event": "summary", "result": result, "states": {s: o["survived"] for s, o in zip(states, outcomes)},
          "unexplained": [s for s, o in zip(states, outcomes) if o["unexplained"]],
          "errors": [s for s, o in zip(states, outcomes) if o["error"]], "restored": restored})
    return 0 if result == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
