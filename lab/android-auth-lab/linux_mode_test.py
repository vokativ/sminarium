#!/usr/bin/env python3
"""Area 3 tests of the Linux mode watch (docs/NEXT_AREAS.md area 3, docs/LINUX_VM_MODE.md): does the app notice that Linux mode
stopped, say so once, and take the notice away when it is back?

    scripts/tablet python3 lab/android-auth-lab/linux_mode_test.py off never outage --output <new-file>.jsonl
    scripts/tablet python3 lab/android-auth-lab/linux_mode_test.py outage --screen-off --output <new-file>.jsonl

Scenarios run in the order given; each appends one row to --output (JSON lines; use a new file name every run) with its result
and the evidence it read. Results: PASS and FAIL; INCONCLUSIVE (a precondition did not hold, so the run says nothing); ERROR (the
script failed). The exit code is 0 when every row is PASS.

What it touches. Inside the Linux VM, over ssh on 8022 (`adb forward tcp:8022 tcp:8022`, the documented forward; key and
known_hosts in ~/.config/phone-based-agent/vm/, never printed): `sudo systemctl stop agentd` and `start agentd`, nothing else. On
the app: `am start ... action=linuxmode` (the watch's switch, restored at the end) and reads of `dumpsys notification` and `GET
/v1/health` (the app's job server, through `adb forward tcp:8766 tcp:8766`; its token is read as always_on_test.py reads it). It
never opens, taps, stops, swipes or restarts the Terminal app (a tap on the notice would open it), never forwards 9222 and never
stops the port forwarder. A VM job running, or a job list that cannot be read (ssh or systemctl failed, odd output), makes the scenario
INCONCLUSIVE and agentd is not stopped. A stop that is not confirmed (command failed, unit still active) is INCONCLUSIVE too.
agentd is started again at the end of every scenario, also after a failure or Ctrl-C (and checked: `agentd_active_at_end`).

Needs Always on on (the watch runs only while the service does; run `always_on_test.py enable` first) and the Linux VM up with the
forward working. If ssh to the VM is refused, the Terminal app's forwarder may have stopped (HARDENING_BACKLOG.md §21): the
scenario says INCONCLUSIVE; tell the owner and do not restart the Terminal app.

Scenarios and PASS rules (repeated next to each scenario function):
  off      watch off: health says linux_mode "off" and has no linux_mode_since or linux_mode_failures; with agentd stopped for
           --off-seconds no Linux mode notice appears. (That no probe runs is shown by the workstation test, not here.)
  never    watch turned on while agentd is stopped: within --never-seconds the notice "Linux mode is not reachable" ("has not
           answered since you turned it on", not "stopped"); agentd started again: the notice is gone within --clear-seconds.
  outage   watch on and reachable, then agentd stopped: within --notice-seconds the notice "Linux mode stopped" / "Tap to
           restart." (one notice, health unreachable with at least 2 failures); `action=linuxmode status` names the Terminal
           app's launch component (what the tap opens; the tap itself is not made); agentd started again: the notice is gone and
           health says reachable within --clear-seconds. --screen-off: the screen is off while agentd is stopped.

Not run here, and not faked (owner or natural outage only; the tests above stop agentd, which looks the same to the app as a dead
VM or forwarder, but is not): the Terminal app's forwarder stopping (backlog §21), a WebView update killing the Terminal app, a reboot
(the "Linux mode is not running" wording), and the tap on the notice (it opens the Terminal app).
"""
import argparse
import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "client"))
from always_on_test import Device, check_notice, find_notification, needs_on, parse_logcat_status, parse_notifications, result_of, scrub, utc  # noqa: E402
from run_suite import PACKAGE, first_row_context  # noqa: E402

VM_DIR = Path(os.environ.get("PHONE_AGENT_VM_DIR", "~/.config/phone-based-agent/vm")).expanduser()
VM_PORT = 8022
TERMINAL = "com.android.virtualization.terminal"
CHANNEL = "needs_you"
# The notices' wording, as LinuxMode.postNotice has it: (title, text).
STOPPED = ("Linux mode stopped", "Tap to restart.")
NEVER = ("Linux mode is not reachable", "It has not answered since you turned it on. Tap to open the Terminal app.")
NOT_RUNNING = ("Linux mode is not running", "Tap to start it.")
TITLES = (STOPPED[0], NEVER[0], NOT_RUNNING[0])
# The app's schedule (LinuxModeWatch.java): a probe every INTERVAL_S while Linux mode answers, every RETRY_S after a failure; a probe
# is cut off after PROBE_S. Two failures in a row make the notice.
INTERVAL_S, RETRY_S, PROBE_S, SLACK_S = 300, 30, 5, 30
NOTICE_SECONDS = INTERVAL_S + RETRY_S + 2 * PROBE_S + SLACK_S  # worst case: the outage starts right after a good probe
NEVER_SECONDS = RETRY_S + 2 * PROBE_S + SLACK_S  # the switch's own first probe is at once; the second follows RETRY_S later
CLEAR_SECONDS = RETRY_S + PROBE_S + SLACK_S  # an unreachable watch probes every RETRY_S
READY_SECONDS = 45  # from turning the watch on (VM up) to health "reachable"
OFF_SECONDS = 90  # longer than the never case needs (RETRY_S plus two probes), so a watch that was on would have posted
SCENARIOS = ["off", "never", "outage"]
POLL_S = 5.0
NOT_ACTIVE = ("inactive", "failed", "activating", "deactivating", "unknown")  # what `systemctl is-active` prints for a unit that is not active
DUMP_MARKERS = ("Current Notification Manager state", "Notification List")  # text of a `dumpsys notification` that was really read [INFERENCE: from AOSP's dumpImpl; the tablet run shows it]


# ---- pure parsing and decisions ----------------------------------------------------------------------------------

def parse_active(text):
    """`systemctl is-active agentd` printed `active`."""
    return text.strip() == "active"


def count_jobs(text):
    """Number of agentd job scopes in `systemctl list-units 'agentd-job-*.scope' --no-legend`, or None if any non-blank line is
    not a job scope line (output that is not understood is not "no job")."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not all(re.match(r"^\s*(?:●\s*)?agentd-job-\S+\.scope\b", line) for line in lines):
        return None
    return len(lines)


def linux_notices(notes):
    """The Linux mode notices among the package's notifications (channel needs_you, one of our three titles)."""
    return [n for n in notes if n["channel"] == CHANNEL and n["title"] in TITLES]


def notice_checks(notes, note, wanted):
    """Checks of one notice. `note` is what wait_notice found in time (or None), `notes` the dump it read (None: unreadable), `wanted`
    is (title, text). A dump that hides the text gives None for it (not judged)."""
    return {
        "notice_posted": note is not None,
        "notice_title": check_notice(note, wanted[0]),
        "notice_text": None if note is None or note["text"] is None else note["text"] == wanted[1],
        "one_linux_notice": notes is not None and len(linux_notices(notes)) == 1,
    }


# ---- the VM ------------------------------------------------------------------------------------------------------

class VM:
    """The Linux VM over ssh as `droid` (it has sudo): only `systemctl` of agentd. run() can be replaced (tests do)."""

    def __init__(self, dev, key_dir=VM_DIR):
        self.dev, self.key_dir = dev, Path(key_dir)

    def forward(self):
        self.dev.adb("forward", f"tcp:{VM_PORT}", f"tcp:{VM_PORT}", timeout=15)

    def run(self, command, timeout=60):
        """(exit code, stdout); 255 when ssh cannot connect, -1 on a timeout."""
        try:
            done = subprocess.run(["ssh", "-i", str(self.key_dir / "vmkey"), "-p", str(VM_PORT), "-o", "BatchMode=yes",
                                   "-o", "ConnectTimeout=10", "-o", f"UserKnownHostsFile={self.key_dir / 'known_hosts'}",
                                   "droid@127.0.0.1", command], capture_output=True, text=True, errors="replace",
                                  timeout=timeout, stdin=subprocess.DEVNULL)
            return done.returncode, done.stdout
        except subprocess.TimeoutExpired:
            return -1, ""

    def active(self):
        """True or False for agentd's unit state; None if ssh or systemctl did not give an answer."""
        code, out = self.run("systemctl is-active agentd")
        if code == 0:
            return parse_active(out)
        return False if out.strip() in NOT_ACTIVE else None  # systemctl exits 3 for a unit that is not active

    def jobs(self):
        """How many agentd job scopes run; None unless ssh and systemctl both succeeded and the output was understood."""
        code, out = self.run("systemctl list-units 'agentd-job-*.scope' --no-legend --no-pager")
        return count_jobs(out) if code == 0 else None

    def stop_agentd(self):
        return self.run("sudo -n systemctl stop agentd")[0] == 0

    def start_agentd(self):
        return self.run("sudo -n systemctl start agentd")[0] == 0


# ---- the device --------------------------------------------------------------------------------------------------

def read_notifications(dev):
    """The package's notifications from `dumpsys notification`, or None when the dump was not read: `Device.notifications()` also
    gives [] when adb fails or times out, and an empty list from a failed read is not proof that a notice is gone. A dump that
    was read has adb's exit code 0 and the service's own text (its "Current Notification Manager state" header, the "Notification
    List" section)."""
    code, out = dev.adb("shell", "dumpsys notification --noredact", timeout=90)
    if code != 0 or not any(marker in out for marker in DUMP_MARKERS):
        return None
    return parse_notifications(out, dev.package)


def wait_state(dev, wanted, timeout, start=None):
    """(latest service object or None, seconds from `start` (default: now) until health linux_mode was `wanted`, or None).
    The time is taken after each read: a read that finishes after `timeout` does not count."""
    start = dev.now() if start is None else start
    service = None
    while True:
        latest = dev.service()
        elapsed = dev.now() - start
        if latest is not None:
            service = latest
            if latest.get("linux_mode") == wanted and elapsed <= timeout:
                return latest, elapsed
        if elapsed >= timeout:
            return service, None
        dev.sleep(POLL_S)


def wait_notice(dev, title, timeout, start):
    """(notes of the last dump that was read or None, the notice with that title or None, seconds since `start`): polls the
    dump every POLL_S. A notice seen by a read that finished after `timeout` is not returned (late is a miss)."""
    notes = None
    while True:
        read = read_notifications(dev)
        elapsed = dev.now() - start
        if read is not None:
            notes = read
            note = find_notification(read, channel=CHANNEL, title=title)
            if note is not None and elapsed <= timeout:
                return notes, note, elapsed
        if elapsed >= timeout:
            return notes, None, elapsed
        dev.sleep(POLL_S)


def wait_no_notice(dev, timeout, start):
    """(notes of the last dump that was read or None, seconds since `start` until a dump that was read, in time, showed no Linux
    mode notice, or None). A failed read is not absence, and a read that finishes after `timeout` does not count."""
    notes = None
    while True:
        read = read_notifications(dev)
        elapsed = dev.now() - start
        if read is not None:
            notes = read
            if not linux_notices(read) and elapsed <= timeout:
                return notes, elapsed
        if elapsed >= timeout:
            return notes, None
        dev.sleep(POLL_S)


def wait_active(dev, vm, timeout):
    start = dev.now()
    while True:
        if vm.active():
            return True
        if dev.now() - start >= timeout:
            return False
        dev.sleep(2)


def prepare(dev, vm):
    """None if the scenario may run; else its INCONCLUSIVE outcome (Always on off, the VM unreachable by ssh, agentd not running, a job running)."""
    service = dev.service()
    early = needs_on(service)
    if early:
        return early
    if "linux_mode" not in service:
        return {"result": "INCONCLUSIVE", "evidence": {"service": service}, "note": "health has no linux_mode: this build has no Linux mode watch"}
    vm.forward()
    active = vm.active()
    if active is None:
        return {"result": "INCONCLUSIVE", "evidence": {"service": service},
                "note": "ssh to the VM on 8022 failed: the VM may be down or the Terminal app's forwarder stopped (backlog §21). Tell the owner; do not restart the Terminal app"}
    if not active:
        return {"result": "INCONCLUSIVE", "evidence": {"service": service}, "note": "agentd is not active in the VM: start it first (systemctl start agentd)"}
    jobs = vm.jobs()
    if jobs is None:
        return {"result": "INCONCLUSIVE", "evidence": {"service": service},
                "note": "the VM's job list could not be read (ssh or systemctl failed, or odd output): agentd is not stopped without knowing that no job runs"}
    if jobs:
        return {"result": "INCONCLUSIVE", "evidence": {"jobs": jobs}, "note": "a VM job is running: agentd is not stopped under a job"}
    return None


def restore(dev, vm, was_on):
    """After every scenario: agentd running again (checked) and the watch's switch as it was."""
    vm.start_agentd()
    active = wait_active(dev, vm, 30)
    dev.wake_quietly()
    dev.launch("linuxmode", linuxmode="on" if was_on else "off")
    return {"agentd_active": active, "watch_restored_to": "on" if was_on else "off"}


def guarded(dev, vm, args, body):
    """prepare, then body(dev, vm, args) -> outcome, then restore (in a finally block). Adds `agentd_active_at_end`."""
    early = prepare(dev, vm)
    if early:
        return early
    was_on = (dev.service() or {}).get("linux_mode") != "off"
    dev.wake()
    try:
        outcome = body(dev, vm, args)
    finally:
        end = restore(dev, vm, was_on)
    outcome.setdefault("evidence", {})["at_end"] = end
    outcome.setdefault("checks", {})["agentd_active_at_end"] = end["agentd_active"]
    return outcome


def stop_checked(vm):
    """None once agentd was stopped (the command succeeded) and the unit is confirmed inactive; else the INCONCLUSIVE outcome:
    nothing may be observed as an outage that did not happen."""
    stopped = vm.stop_agentd()
    active = vm.active()
    if stopped and active is False:
        return None
    return {"result": "INCONCLUSIVE", "evidence": {"stop_command_ok": stopped, "agentd_active_after_stop": active},
            "note": "agentd was not confirmed stopped in the VM, so no outage was observed (the scenario starts it again)"}


# ---- scenarios: each returns {"checks", "evidence", "note"} and optionally "result" -------------------------------

def body_off(dev, vm, args):
    # PASS: after `linuxmode=off` health says linux_mode "off" and has neither linux_mode_since nor linux_mode_failures; with
    # agentd stopped, no Linux mode notice is seen in any dump that was read over --off-seconds (at least one dump must have been
    # read: a failed dumpsys is not absence), and health still says off at the end.
    dev.launch("linuxmode", linuxmode="off")
    service, seconds = wait_state(dev, "off", 30)
    checks = {"health_off": seconds is not None,
              "no_companion_keys": service is not None and "linux_mode_since" not in service and "linux_mode_failures" not in service}
    start = dev.now()
    early = stop_checked(vm)
    if early:
        return early
    seen, reads, failed_reads = [], 0, 0
    while dev.now() - start < args.off_seconds:
        dev.sleep(15)
        notes = read_notifications(dev)
        if notes is None:
            failed_reads += 1  # a dump that was not read shows nothing: it is not evidence of absence
        else:
            reads += 1
            seen += linux_notices(notes)
    after = dev.service()
    checks["no_notice_while_agentd_is_stopped"] = reads > 0 and not seen
    checks["still_off"] = (after or {}).get("linux_mode") == "off"
    return {"checks": checks, "evidence": {"service": service, "notices_seen": seen, "dumps_read": reads, "dumps_failed": failed_reads,
                                           "service_at_end": after, "waited_s": args.off_seconds}}


def body_never(dev, vm, args):
    # PASS: with the watch off and agentd stopped, `linuxmode=on` posts, within --never-seconds, "Linux mode is not reachable" /
    # "It has not answered since you turned it on. Tap to open the Terminal app." (channel needs_you), not "Linux mode stopped";
    # health says unreachable with at least 2 failures; agentd started again, the notice is gone within --clear-seconds and
    # health says reachable.
    dev.launch("linuxmode", linuxmode="off")
    wait_state(dev, "off", 30)
    early = stop_checked(vm)
    if early:
        return early
    start = dev.now()
    dev.launch("linuxmode", linuxmode="on")
    notes, note, seconds = wait_notice(dev, NEVER[0], args.never_seconds, start)
    checks = notice_checks(notes, note, NEVER)
    checks["not_the_stopped_wording"] = notes is not None and find_notification(notes, channel=CHANNEL, title=STOPPED[0]) is None
    health = dev.service() or {}
    checks["health_unreachable"] = health.get("linux_mode") == "unreachable" and (health.get("linux_mode_failures") or 0) >= 2
    evidence = {"notice": note, "seconds_to_notice": round(seconds, 1), "health": health}
    evidence.update(recovery(dev, vm, args, checks))
    return {"checks": checks, "evidence": evidence}


def body_outage(dev, vm, args):
    # PASS: with the watch on and health "reachable" (FAIL if agentd runs in the VM and the app does not see it), the
    # Terminal app's launch component is named by `action=linuxmode status` (linux_mode_launch_target, the notice's tap target);
    # agentd stopped: within --notice-seconds (worst case 5 min probe interval + 30 s retry + two probe timeouts + slack) the
    # notice "Linux mode stopped" / "Tap to restart." (channel needs_you) is the only Linux mode notice, health says
    # unreachable with at least 2 failures, and it is not the "not reachable" wording; agentd started again: the notice is gone
    # and health says reachable within --clear-seconds. With --screen-off the screen is off from the stop until the notice.
    dev.launch("linuxmode", linuxmode="on")
    service, seconds = wait_state(dev, "reachable", READY_SECONDS)
    if seconds is None:
        return {"result": "FAIL", "checks": {"reachable_while_agentd_runs": False}, "evidence": {"service": service},
                "note": "agentd is active in the VM but the watch did not report reachable within 45 s: the probe of 127.0.0.1:8765 does not see it (IPv6 only listener? forwarder? the app's probe?)"}
    since = dev.epoch() or 0
    dev.launch("linuxmode", linuxmode="status")
    dev.sleep(3)
    status = parse_logcat_status(dev.shell("logcat -d -v epoch -s PhoneAgent"), since)
    target = (status or {}).get("linux_mode_launch_target")
    checks = {"tap_target_is_terminal": isinstance(target, str) and target.startswith(TERMINAL + "/")}
    if args.screen_off:
        dev.screen_off()
    start = dev.now()
    early = stop_checked(vm)
    if early:
        return early
    notes, note, seconds = wait_notice(dev, STOPPED[0], args.notice_seconds, start)
    if args.screen_off:
        dev.wake()
    checks.update(notice_checks(notes, note, STOPPED))
    checks["not_the_never_wording"] = notes is not None and find_notification(notes, channel=CHANNEL, title=NEVER[0]) is None
    health = dev.service() or {}
    checks["health_unreachable"] = health.get("linux_mode") == "unreachable" and (health.get("linux_mode_failures") or 0) >= 2
    evidence = {"launch_target": target, "notice": note, "seconds_to_notice": round(seconds, 1),
                "notice_limit_s": args.notice_seconds, "health": health, "screen_off": args.screen_off}
    evidence.update(recovery(dev, vm, args, checks))
    return {"checks": checks, "evidence": evidence}


def recovery(dev, vm, args, checks):
    """agentd started: the notice is gone and health says reachable within --clear-seconds. Adds its checks; returns its evidence."""
    start = dev.now()
    vm.start_agentd()
    _, cleared = wait_no_notice(dev, args.clear_seconds, start)
    service, reachable = wait_state(dev, "reachable", args.clear_seconds, start)
    checks["notice_cleared"] = cleared is not None
    checks["health_reachable_again"] = reachable is not None
    return {"seconds_to_clear": None if cleared is None else round(cleared, 1),
            "seconds_to_reachable": None if reachable is None else round(reachable, 1), "health_after": service}


def scenario_off(dev, args, vm):
    return guarded(dev, vm, args, body_off)


def scenario_never(dev, args, vm):
    return guarded(dev, vm, args, body_never)


def scenario_outage(dev, args, vm):
    return guarded(dev, vm, args, body_outage)


RUNNERS = {"off": scenario_off, "never": scenario_never, "outage": scenario_outage}


def run_scenario(dev, vm, args, name):
    row = {"scenario": name, "serial": dev.serial, "package": dev.package, "started_utc": utc()}
    start = dev.now()
    try:
        row["sdk"] = dev.sdk()
        row.update(RUNNERS[name](dev, args, vm))
        row.setdefault("checks", {})
        if "result" not in row:
            row["result"] = result_of(row["checks"])
    except Exception as error:  # a scenario that breaks is an ERROR row, not the end of the run
        row.update(result="ERROR", error=scrub(f"{type(error).__name__}: {error}", dev.secret())[:300])
    row["seconds"] = round(dev.now() - start, 1)
    return row


def check_arguments(args, serial, environ, emulator):
    """A message if the run must not start, else None."""
    if not emulator and not environ.get("TABLET_LOCK_HELD"):
        return f"{serial} is not an emulator: run this under scripts/tablet or scripts/install-and-test (AGENTS.md R4)"
    if args.screen_off and "outage" not in args.scenarios:
        return "--screen-off is for the outage scenario"
    return None


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scenarios", nargs="+", choices=SCENARIOS, metavar="scenario", help="one or more of: " + ", ".join(SCENARIOS))
    parser.add_argument("--serial", default=os.environ.get("ANDROID_SERIAL"), help="adb serial (default: $ANDROID_SERIAL, which scripts/tablet sets)")
    parser.add_argument("--package", default=PACKAGE)
    parser.add_argument("--output", required=True, help="JSON lines results file (appended); use a new file name every run")
    parser.add_argument("--port", type=int, default=8766, help="local port forwarded to the app's 8766 (default 8766)")
    parser.add_argument("--key-dir", default=str(VM_DIR), help="directory with the VM's vmkey and known_hosts (default ~/.config/phone-based-agent/vm)")
    parser.add_argument("--screen-off", action="store_true", help="outage: the screen is off from the stop of agentd until the notice")
    parser.add_argument("--notice-seconds", type=int, default=NOTICE_SECONDS, help="outage: seconds from stopping agentd to the notice (default %(default)s: probe interval + retry + timeouts + slack)")
    parser.add_argument("--never-seconds", type=int, default=NEVER_SECONDS, help="never: seconds from turning the watch on to the notice (default %(default)s)")
    parser.add_argument("--clear-seconds", type=int, default=CLEAR_SECONDS, help="never, outage: seconds from starting agentd to the notice gone and health reachable (default %(default)s)")
    parser.add_argument("--off-seconds", type=int, default=OFF_SECONDS, help="off: seconds with agentd stopped and no notice allowed (default %(default)s)")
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

    def interrupt(signum, frame):  # SIGTERM and SIGHUP end the run like Ctrl-C, so the finally blocks restore agentd and the switch
        raise KeyboardInterrupt(signal.Signals(signum).name)
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, interrupt)
    dev.forward()
    vm = VM(dev, args.key_dir)
    rows, context = [], first_row_context()
    with open(args.output, "a") as out:
        for name in args.scenarios:
            row = {**run_scenario(dev, vm, args, name), **context}
            context = {}  # only the first row of the run carries the APK hash
            out.write(scrub(json.dumps(row), dev.secret()) + "\n")
            out.flush()
            rows.append(row)
            print(f"{name:10} {row['result']:12} {scrub(json.dumps(row.get('checks')), dev.secret())}", flush=True)
    return 0 if all(r["result"] == "PASS" for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
