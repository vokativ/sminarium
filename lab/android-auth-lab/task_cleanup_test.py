#!/usr/bin/env python3
"""Per-task clean-up on the device (docs/ACP.md 9.6): ending one task must not touch another.

Run inside one device hold (scripts/tablet or scripts/oppo; the OPPO's test copy needs --package):

    scripts/install-and-test --apk <apk> -- python3 lab/android-auth-lab/task_cleanup_test.py --output <new>.jsonl
    scripts/install-and-test --apk <apk> -- python3 lab/android-auth-lab/task_cleanup_test.py --with-session claude --allow-unauthenticated-loopback --output <new>.jsonl  # the flag is lab-only (D87)

What it does:
  * the app starts two tasks the way the broker starts an adapter (the keeper ptyrun -setsid -keep, the marker, AcpLaunchers.spawn), each with a
    SIGTERM-proof session leader, a daemon with no environment (no marker), a double-fork orphan and a process that forks when told to stop,
    beside a bystander with no marker; it stops task A through the adapter's own stop and checks that all of A is gone and that B, the bystander and
    every other process of the app are as they were (`--es action taskcleanup`, files/sessions/task-cleanup-test.json). No agent, no quota.
  * `--with-session HARNESS` also makes one real session through the host (the harness's cheap model, one short prompt), keeps its adapter idle and
    live while that test runs, and then checks that the adapter was not touched (no `adapter_exited`, `parked`, `host_restarted`, `stalled` or new
    `adapter_started` event) and answers a second short prompt. Two prompts of that harness. The session is deleted by id, on every way out.
    The old stop killed every process of the app: that session's adapter ended with exit 143 (the study of 27 November 2026).
  * `--control` is the same test with task A stopped the old way (the marker stop and then the stop of every process of the app). It must be seen
    killing B and the bystander: a test that passes both ways would guard nothing. It ends every process of the app, so never with a real session.

The host's token is read from a file and never printed.
"""
import argparse
import json
import os
import pathlib
import signal
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "client"))
import runner_common  # noqa: E402

PACKAGE = "com.vokativ.phoneagent.authlab"
# The test copy (--fixture) renames only the application id, not the classes: the activity is always named in full.
ACTIVITY = "com.vokativ.phoneagent.authlab.AuthLabActivity"
STOPS = {"end_turn", "cancelled", "refusal", "max_tokens", "max_turn_requests", "host_restarted", "adapter_exited", "adapter_stalled", "error"}
EVENTS = {"adapter_exited", "parked", "host_restarted", "stalled", "protocol_error", "cancel_forced", "adapter_started", "revived", "turn_started", "turn_ended", "session_ready", "session_created", "queued", "context_reset"}
STATES = {"queued", "starting", "running", "requires_action", "idle", "parked", "failed", "deleted"}


def safe(value, allowed):
    """Only a word from a fixed list reaches the evidence: whatever a listener sends back is "other"."""
    return value if value in allowed else "other"


BAD_EVENTS = ("adapter_exited", "parked", "host_restarted", "stalled", "protocol_error", "cancel_forced")
CHEAP = {"claude": {"model": "haiku"}, "codex": {"model": "gpt-6-luna"}, "agy": {"model": "gemini-3.8-flash"}}


class Device:
    def __init__(self, package):
        self.serial = os.environ.get("ANDROID_SERIAL")
        if not self.serial:
            raise SystemExit("ANDROID_SERIAL is not set: run inside scripts/tablet, scripts/oppo or scripts/install-and-test")
        self.package = package
        self.forwards = []

    def adb(self, *args, timeout=60, check=True):
        return runner_common.adb(self.serial, *args, timeout=timeout, check=check)

    def wake(self):
        if "mWakefulness=Awake" not in self.adb("shell", "dumpsys", "power") or "isKeyguardShowing=true" in self.adb("shell", "dumpsys", "window"):
            self.adb("shell", "input", "keyevent", "KEYCODE_WAKEUP", check=False)
            time.sleep(1)
            self.adb("shell", "wm", "dismiss-keyguard", check=False)
            time.sleep(2)

    def forward(self, remote):
        """A free workstation port is picked here and written down BEFORE adb maps it, so a signal at any point still leaves the port to remove; only the mapping made here is removed, at exit."""
        import socket
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            local = probe.getsockname()[1]
        self.forwards.append(local)
        self.adb("forward", f"tcp:{local}", f"tcp:{remote}", timeout=15)
        time.sleep(3)
        return local

    def drop_forwards(self):
        """Removes the mappings this invocation made; returns the ports it could not remove."""
        for local in list(self.forwards):  # a port leaves the list only after adb confirmed its removal: an interrupt at any point leaves the truth in self.forwards
            try:
                self.adb("forward", "--remove", f"tcp:{local}", timeout=15)
                self.forwards.remove(local)
            except Exception:
                try:  # a mapping that adb never made (a signal came first) is not there to remove
                    if f"tcp:{local} " not in self.adb("forward", "--list", timeout=15) + " ":
                        self.forwards.remove(local)
                except Exception:
                    pass
        return list(self.forwards)

    def require_listener_of_package(self, port):
        """The token goes only to a listener on `port` that belongs to this package's uid (read from /proc/net/tcp*, which is the kernel's table, not the app's word)."""
        uid = self.adb("shell", "run-as", self.package, "id", "-u").strip()
        hexport = f"{port:04X}"
        owners = set()
        for table in ("tcp", "tcp6"):
            for line in self.adb("shell", "cat", f"/proc/net/{table}", check=False).splitlines()[1:]:
                f = line.split()
                if len(f) > 7 and f[1].rsplit(":", 1)[-1].upper() == hexport and f[3] == "0A":
                    owners.add(f[7])
        if not owners or owners != {uid}:
            raise RuntimeError(f"port {port} is not listened on by {self.package} alone (owners {sorted(owners)}, wanted {uid}): no token sent")

    def read_private(self, path):
        return self.adb("shell", "run-as", self.package, "cat", path, check=False)

    def start(self, *extras):
        command = ["shell", "am", "start", "-f", "0x10008000", "-n", f"{self.package}/{ACTIVITY}"]
        for key, value in extras:
            command += ["--es", key, value]
        self.adb(*command)


def run_scenario(device, limit=120, legacy=False):
    inv = f"{os.getpid()}-{int(time.time() * 1000)}"  # this invocation: its own result file, and only a result that carries it counts
    path = f"files/sessions/task-cleanup-test-{inv}.json"
    before = device.read_private(path)
    device.start(("action", "taskcleanup"), ("inv", inv), *((("legacy", "1"),) if legacy else ()))
    deadline = time.time() + limit
    while time.time() < deadline:
        time.sleep(2)
        after = device.read_private(path)
        if after and after != before:
            try:
                found = json.loads(after)
                if found.get("inv") != inv:
                    continue
                device.adb("shell", "run-as", device.package, "rm", "-f", path, check=False)  # the consumed result goes
                return found
            except json.JSONDecodeError:
                continue
    return None


def with_session(device, args, row):
    from acpclient import AcpClient, Session  # noqa: E402
    device.adb("shell", "am", "start", "-n", f"{device.package}/{ACTIVITY}", "--es", "action", "jobserver")
    local = device.forward(args.port)  # a port adb picked: nothing another workflow forwards is replaced
    device.require_listener_of_package(args.port)  # fail closed before any token leaves this machine
    client = AcpClient(f"http://127.0.0.1:{local}", token_file=args.token_file)
    session = None
    try:
        session = Session.create(client, args.with_session, title="pba clean-up test (deletes itself)", config=CHEAP.get(args.with_session))
        session.wait_state("idle", timeout=180)
        first = session.run_turn("Reply with the single word ok.", timeout=240, on_request=lambda event: {"option_id": "allow-once"})
        row["first_turn_ended"] = [safe(e["event"].get("stop_reason"), STOPS) for e in first if e.get("kind") == "host" and (e.get("event") or {}).get("type") == "turn_ended"]
        head = client.snapshot(session.id).get("head", 0)
        scenario = run_scenario(device)
        row["scenario"] = scenario
        events = client.events(session.id, head).get("events", [])
        types = [safe((e.get("event") or {}).get("type"), EVENTS) for e in events if e.get("kind") == "host"]
        row["host_events_during_test"] = types
        row["bad_events"] = [t for t in types if t in BAD_EVENTS or t == "adapter_started"]
        second = session.run_turn("Reply with the single word ok again.", timeout=240, on_request=lambda event: {"option_id": "allow-once"})
        row["second_turn_ended"] = [safe(e["event"].get("stop_reason"), STOPS) for e in second if e.get("kind") == "host" and (e.get("event") or {}).get("type") == "turn_ended"]
        types2 = [safe((e.get("event") or {}).get("type"), EVENTS) for e in second if e.get("kind") == "host"]
        row["second_turn_events"] = types2
        row["checks"] = {
            "scenario_passed": bool(scenario and scenario.get("pass")),
            "adapter_untouched": not row["bad_events"],
            "first_turn_end_turn": row["first_turn_ended"] == ["end_turn"],
            "second_turn_end_turn": row["second_turn_ended"] == ["end_turn"],
            "second_turn_on_the_same_adapter": "adapter_started" not in types2 and "revived" not in types2,
        }
    finally:
        outcome = None
        try:
            outcome = client.delete_made(attempts=3)  # what could not be deleted, by id; the unconfirmed creates (a lost reply) are in client.unconfirmed()
        except Exception as error:  # report, never hide
            row["delete_error"] = type(error).__name__  # the class only: an error body may echo what was sent
        finally:  # also when Ctrl-C or SIGTERM interrupts the sweep: what may remain is written down before the interrupt goes on
            left = list(client.made())
            unconfirmed = client.unconfirmed()  # a count: creates whose reply was lost and that are not yet matched to an id
            row["delete_outcome"] = "ok" if outcome is not None else None  # no text from the host goes into the evidence
            row["sessions_left"] = len(left)  # a count: ids come from the host and stay out of the evidence
            row["creates_unconfirmed"] = unconfirmed
            row["checks_cleanup"] = {"session_deleted": not left and not unconfirmed}
    return row


def adapter_events(client, session_id):
    """How many times the adapter started, exited or parked, and the pending request's id: the refusal must leave all of it as it was."""
    page = client.events(session_id, 0)
    types = [(e.get("event") or {}).get("type") for e in page.get("events", []) if e.get("kind") == "host"]
    requests = [e.get("msg", {}).get("id") for e in page.get("events", []) if e.get("kind") == "request"]
    snap = client.snapshot(session_id)
    pending = tuple(sorted(str(p.get("request_id")) if isinstance(p, dict) else str(p) for p in (snap.get("pending") or [])))  # request ids only: a frame that a tool update enriched is still the same request  # the requests waiting for an answer right now
    return (page.get("epoch"), types.count("adapter_started"), types.count("adapter_exited"), types.count("parked"), pending)


def refusal(device, args, row):
    """The control must refuse while a task has the device: one real session waits for the answer to a permission request (a pending request holds the device,
    docs/ACP.md 9.2), the control is started, and must answer `refused`, leaving the session as it was. One prompt."""
    from acpclient import AcpClient, Session  # noqa: E402
    device.adb("shell", "am", "start", "-n", f"{device.package}/{ACTIVITY}", "--es", "action", "jobserver")
    local = device.forward(args.port)
    device.require_listener_of_package(args.port)
    client = AcpClient(f"http://127.0.0.1:{local}", token_file=args.token_file)
    session = None
    try:
        session = Session.create(client, "claude", title="pba clean-up refusal test (deletes itself)", config=CHEAP["claude"])
        session.wait_state("idle", timeout=180)
        session.prompt("Run the shell command `timeout 45 tail -f /dev/null` and then reply with the single word done.")
        session.wait_state("requires_action", timeout=180)
        events_before = adapter_events(client, session.id)
        result = run_scenario(device, legacy=True)
        events_after = adapter_events(client, session.id)
        row["scenario"] = result
        still = session.snapshot().get("state")
        row["session_state_after"] = safe(still, STATES)
        row["checks"] = {"control_refused_for_the_held_device": bool(result and result.get("refused") and result.get("code") == "device_held"),
            "same_adapter_and_request": events_after == events_before and bool(events_before[-1]), "session_untouched": still == "requires_action"}
        try:
            session.cancel()
        except Exception as error:
            row["cancel_error"] = type(error).__name__
    finally:
        try:
            client.delete_made(attempts=3)
        finally:
            row["sessions_left"] = len(client.made())
            row["creates_unconfirmed"] = client.unconfirmed()
            row["checks_cleanup"] = {"session_deleted": not row["sessions_left"] and not row["creates_unconfirmed"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--package", default=PACKAGE, help="the host app (the OPPO's test copy: com.vokativ.phoneagent.authlab.fixture)")
    parser.add_argument("--with-session", choices=sorted(CHEAP), help="also keep one real session of this agent live during the test (two prompts)")
    parser.add_argument("--port", type=int, help="the host's job server port on the device (default: 8766, the test copy's 8786)")
    parser.add_argument("--token-file", help="the host's token file (default: the app's; the test copy's under ~/.config/phone-based-agent/oppo-fixture/)")
    parser.add_argument("--control", action="store_true", help="the control: stop task A the old way (every process of the app); the test must fail on B, the bystander and the rest. Never with --with-session")
    parser.add_argument("--refusal", action="store_true", help="a real session waits for a permission answer (it holds the device); the control must refuse (one prompt)")
    parser.add_argument("--allow-unauthenticated-loopback", action="store_true",
                        help="needed with --with-session or --refusal: the host token crosses an adb forward that cannot be tied to the app (the port's owner is checked first, not the connection). Lab use only")
    parser.add_argument("--output", required=True, help="JSON lines results file (appended)")
    args = parser.parse_args()
    if (args.with_session or args.refusal) and not args.allow_unauthenticated_loopback:
        parser.error("the live canary sends the host token over an adb forward that is not authenticated to the app; pass --allow-unauthenticated-loopback to accept that (lab only)")
    if args.refusal:
        args.with_session = "claude"
    if args.control and args.with_session:
        parser.error("--control ends every process of the app, a real session's adapter too: not with --with-session")
    fixture = args.package != PACKAGE
    if args.with_session and fixture and (args.port is None or args.token_file is None) and not args.package.endswith(".fixture"):
        parser.error("--with-session with another package needs --port and --token-file for that package")
    if args.port is None:
        args.port = 8786 if fixture else 8766
    if args.token_file is None:
        args.token_file = "~/.config/phone-based-agent/oppo-fixture/jobserver-token" if fixture else "~/.config/phone-based-agent/app/jobserver-token"
    device = Device(args.package)
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    signal.signal(signal.SIGHUP, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    row = {"test": "neighbour-control" if args.control else "neighbour", "package": args.package, "with_session": args.with_session,
           "time_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "apk_sha256": os.environ.get("INSTALLED_APK_SHA256")}
    try:
        device.wake()
        if args.refusal:
            row["test"] = "control-refusal"
            refusal(device, args, row)
        elif args.with_session:
            with_session(device, args, row)
        elif args.control:
            scenario = run_scenario(device, legacy=True)
            row["scenario"] = scenario
            failed = {check["name"] for check in (scenario or {}).get("checks", []) if not check["pass"]}
            # The old stop must be seen killing the neighbour, the bystander and the rest of the app: the checks that guard exactly those fail.
            passed = {check["name"] for check in (scenario or {}).get("checks", []) if check["pass"]}
            # Affirmative proof first: the three subjects started, and A itself was stopped, so a failed setup cannot pass the control.
            started = any(n.startswith("both tasks started") for n in passed) and any(n.startswith("the bystander belongs") for n in passed) \
                and any(n.startswith("every process of A is gone") for n in passed)
            left_b = next((c["detail"] for c in (scenario or {}).get("checks", []) if c["name"].startswith("B left after")), None)
            row["checks"] = {"subjects_started_and_a_stopped": started, "b_all_gone_at_once": left_b == "0/0/0",
                             "old_stop_ends_b": any("B's processes" in name for name in failed),
                             "old_stop_ends_the_bystander": any("bystander without" in name for name in failed)}
        else:
            scenario = run_scenario(device)
            row["scenario"] = scenario
            row["checks"] = {"scenario_passed": bool(scenario and scenario.get("pass"))}
    except BaseException as error:  # the row is written whatever happened: a session that may be left must be reported
        row["error"] = type(error).__name__  # the class only: nothing a listener sent can reach the evidence
    checks = {**row.get("checks", {}), **row.get("checks_cleanup", {})}
    row["result"] = "PASS" if checks and all(checks.values()) and "error" not in row else "FAIL"
    try:
        left = device.drop_forwards()  # before the row: the row says whether the mapping this run made is gone
    except BaseException:  # an interrupt during the removal: the row is still written, with the ports that are still mapped
        left = list(device.forwards)
    row["forwards_left"] = len(left)
    row["forward_ports_left"] = [int(port) for port in left]  # ports adb chose for this invocation: what to `adb forward --remove` by hand
    if left:
        row["result"] = "FAIL"
    written = True
    try:
        with open(args.output, "a") as out:
            out.write(json.dumps(row) + "\n")
    except OSError:
        written = False
        row["result"] = "FAIL"
        print("evidence row NOT written", file=sys.stderr)
    scenario = row.get("scenario") or {}
    for check in scenario.get("checks", []):
        print(("PASS " if check["pass"] else "FAIL ") + check["name"] + "\t" + str(check["detail"])[:200])
    print(row["result"], json.dumps(checks), flush=True)
    return 0 if row["result"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
