#!/usr/bin/env python3
"""Several tasks at once on the device (docs/ACP.md S3, D86): the real host, real agents, cheap models.

    scripts/install-and-test --apk <apk> -- python3 lab/android-auth-lab/task_several_test.py --agents claude claude claude --expect-max 2 --expect-reason agent_busy --allow-unauthenticated-loopback --output <new>.jsonl

One session per agent named (a name may repeat), all prompted in the same second with a short task that takes a few seconds. Passes only if: two tasks
were running at the same time (the health route's `live_tasks` and the sessions' states), a task past a limit (a third Claude Code: two at most; or past the
device number) was `queued` with a reason the phone shows ("In line") and not refused, every task ended `end_turn` in the end, and every session is deleted
by id on every way out. One prompt per session; the live canary has the same token caveat as task_cleanup_test.py (D87: the opt-in flag, own devices).
`--package` and `--port` as there (the OPPO's test copy). The host's number is the one on its Settings screen ("Tasks at once"); the run reads it from /v1/health and does not change it.
"""
import argparse
import json
import os
import re
import secrets
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "client"))
from task_cleanup_test import ACTIVITY, CHEAP, PACKAGE, Device  # noqa: E402

PROMPT = "Count from 1 to 30, one number per line, then write the word {word} on its own line."
RESOURCE_REASONS = {"agent_busy", "device_full", "low_memory", "login_expiring"}  # a waiting task proves a limit only with one of these; "starting" (one start at a time) alone proves none
REASONS = {"agent_busy", "device_full", "low_memory", "login_expiring", "device_busy", "starting", "cleaning_up", "needs_restart"}


def safe_stop(value):
    return value if value in {"end_turn", "cancelled", "error", "refusal", "max_tokens", "adapter_exited", "adapter_stalled", "host_restarted"} else "other"


def answer_ok(text, word, count=30):
    """The answer is what was asked and nothing else: the numbers 1 to `count`, one per line in order, then the word on a line of its own. A refusal that quotes the word fails."""
    lines = [line.strip() for line in str(text).replace("\r", "").split("\n") if line.strip()]
    return lines == [str(n) for n in range(1, count + 1)] + [word]


def collect(client, sid, rpc_id=None):
    """What the log says of the turn, from the whole log, page by page: the agent's message text, the log time of the host's turn_started and turn_ended, and whether the adapter's own
    response said end_turn (not the host's default for a missing word). A page that fails keeps what was read."""
    text, begin, end, adapter_end, after = "", None, None, False, 0
    try:
        for _ in range(60):
            events = client.events(sid, after).get("events", [])
            if not events:
                break
            for event in events:
                after = max(after, event.get("seq", 0))
                msg = event.get("msg") or {}
                update = (msg.get("params") or {}).get("update") or {}
                if update.get("sessionUpdate") == "agent_message_chunk":
                    text += str((update.get("content") or {}).get("text", ""))
                kind, inner, when = event.get("kind"), event.get("event") or {}, event.get("t")
                if kind == "host" and isinstance(when, (int, float)) and not isinstance(when, bool):
                    mine = rpc_id is None or inner.get("request_id") == rpc_id  # the turn of this prompt, not another
                    if inner.get("type") == "turn_started" and mine and begin is None:
                        begin = float(when)
                    elif inner.get("type") == "turn_ended" and mine:
                        end = float(when)
                if kind == "response" and (rpc_id is None or msg.get("id") == rpc_id) and (msg.get("result") or {}).get("stopReason") == "end_turn" and not ((msg.get("result") or {}).get("_meta") or {}).get("phoneagent/synthesized"):
                    adapter_end = True
    except Exception:
        pass
    return text, begin, end, adapter_end


def overlap(windows):
    """(whether two turns ran at the same time, the most that ran together) from the log times of each turn: not from reads taken at different moments. A turn with no start or no end is not counted here; the caller fails the run for it."""
    marks = []
    for start, end in windows:
        if start is not None and end is not None and end >= start:
            marks += [(start, 1), (end, -1)]
    most = now = 0
    for _, step in sorted(marks, key=lambda m: (m[0], m[1])):  # an end before a start at the same instant
        now += step
        most = max(most, now)
    return most >= 2, most


def parse_args(argv=None):
    """The options and their contract (checked without a device)."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agents", nargs="+", required=True, choices=sorted(CHEAP))
    parser.add_argument("--package", default=PACKAGE)
    parser.add_argument("--port", type=int)
    parser.add_argument("--token-file")
    parser.add_argument("--allow-unauthenticated-loopback", action="store_true")
    parser.add_argument("--expect-queued", type=int, default=1, help="how many tasks must be seen waiting (default 1)")
    parser.add_argument("--expect-max", type=int, help="the most tasks that may run at once (default: the host's number, and for one agent its own most)")
    parser.add_argument("--expect-reason", choices=sorted(RESOURCE_REASONS), help="the resource reason each waiting task must show itself (agent_busy for a third Claude Code, device_full past the device number)")
    parser.add_argument("--timeout", type=int, default=420)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    if args.expect_max is None:
        parser.error("--expect-max is required: the most tasks that may run at once is the caller's claim, not the host's own setting")
    if args.expect_queued > 0 and not args.expect_reason:
        parser.error("--expect-reason is required when a task is expected to wait: agent_busy, device_full, low_memory or login_expiring")
    if not args.allow_unauthenticated_loopback:
        parser.error("the live canary sends the host token over an adb forward that is not authenticated to the app (D87); pass --allow-unauthenticated-loopback (lab only)")
    return args


def main():
    args = parse_args()
    known = {PACKAGE: (8766, "~/.config/phone-based-agent/app/jobserver-token"),
             PACKAGE + ".fixture": (8786, "~/.config/phone-based-agent/oppo-fixture/jobserver-token")}
    if args.package not in known and (args.port is None or args.token_file is None):
        raise SystemExit("another package needs its own --port and --token-file: a saved token is sent only to the package it belongs to")
    port = args.port or known[args.package][0]
    token = args.token_file or known[args.package][1]
    from acpclient import AcpClient  # noqa: E402
    device = Device(args.package)
    row = {"test": "several", "package": args.package, "agents": args.agents, "time_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "apk_sha256": os.environ.get("INSTALLED_APK_SHA256")}
    client = None
    import signal
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))  # the sweep below runs on SIGTERM and SIGHUP too
    signal.signal(signal.SIGHUP, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        device.wake()
        device.adb("shell", "am", "start", "-n", f"{device.package}/{ACTIVITY}", "--es", "action", "jobserver")
        local = device.forward(port)
        device.require_listener_of_package(port)
        client = AcpClient(f"http://127.0.0.1:{local}", token_file=token)
        health = client.health()
        tasks = (health.get("acp") or {}).get("tasks") or {}
        row["limits"] = {k: min(max(tasks[k], 0), 64) for k in ("tasks_at_once", "tasks_suggested") if isinstance(tasks.get(k), int) and not isinstance(tasks.get(k), bool)}  # integers in a fixed range only  # integers only: nothing the host sent as text
        ids = []
        for agent in args.agents:
            ids.append(client.create(agent, title="pba several-tasks test (deletes itself)", config=CHEAP.get(agent))["id"])
        words = {sid: "FINISHED" + secrets.token_hex(4).upper() for sid in ids}  # one word per task, made here: only this task's own answer can hold it
        rpc_ids = {}
        for sid in ids:  # adapters start in the background; a session that is queued from the start is the point of the test
            rpc_ids[sid] = client.prompt(sid, PROMPT.format(word=words[sid])).get("id")  # the response that counts is the one to this prompt
        max_running, seen_queued, reasons, finished = 0, set(), set(), {}
        reasons_of = {}  # per session: the reason that session itself showed
        deadline = time.time() + args.timeout
        while time.time() < deadline and len(finished) < len(ids):
            for sid in ids:
                snap = client.snapshot(sid)
                state = snap.get("state")
                if state == "queued":
                    seen_queued.add(sid)
                    if snap.get("queue_reason"):
                        reasons.add(snap["queue_reason"])
                        reasons_of.setdefault(sid, set()).add(snap["queue_reason"])
                if state in ("idle", "parked", "failed") and sid not in finished:
                    finished[sid] = (snap.get("last_turn") or {}).get("stop_reason")
                    code = str(((snap.get("last_turn") or {}).get("error") or {}).get("code", ""))
                    if finished[sid] != "end_turn" and code in {"adapter_start_failed", "adapter_exited", "adapter_stalled", "auth_required", "rate_limited", "not_stopped"}:
                        row.setdefault("error_codes", []).append(code)  # a short code word only, never host text
            live = [h for h in ((client.health().get("acp") or {}).get("live_tasks") or []) if h.get("session") in ids]  # this run's tasks only
            max_running = max(max_running, len({h.get("session") for h in live}))  # one read of the broker's holders per round, never a sum of reads taken at different times
            time.sleep(0.4)
        row["per_agent"] = [[agent, safe_stop(finished.get(sid))] for agent, sid in zip(args.agents, ids)]  # which agent ended how, from fixed words
        row.update(max_at_once=max_running, queued_seen=len(seen_queued), queue_reasons=sorted(r for r in reasons if r in REASONS), stop_reasons=sorted({safe_stop(v) for v in finished.values()}), finished=len(finished))
        caps = {"claude": 2, "codex": 3, "pi": 2}
        cap = args.expect_max  # the expected most at once is the caller's, never what the host says of itself
        row["cap_expected"] = cap
        got = {sid: collect(client, sid, rpc_ids[sid]) for sid in ids}
        said = [answer_ok(got[sid][0], words[sid]) for sid in ids]
        windows = [(got[sid][1], got[sid][2]) for sid in ids]
        overlapped, together = overlap(windows)
        row["max_overlap_by_log"] = min(together, 64)
        row["claims"] = "scheduling (overlap by log times, the cap, a resource reason for the waiting task), each prompt's own answer and adapter response in the log, every session deleted; NOT verified: the adapters' exit codes, any file a task made"
        row["evidence_from_log"] = {"every_task_answered_as_asked": all(said), "adapter_said_end_turn": all(got[sid][3] for sid in ids)}  # read from the session log: reported, not part of PASS (the PASS carries what this run measured: overlap, the cap, the waiting reason, the stop reasons, the deletion)
        row["checks"] = {
            "the_cap_reached_by_log": overlapped and together == cap,  # as many turns ran together, by their own log times, as the caller expects: no fewer, no more
            "never_above_the_cap": max_running <= cap and together <= cap,
            "every_turn_start_and_end_in_the_log": all(start is not None and end is not None and end >= start for start, end in windows),
            "waiting_task_seen_in_line": len(seen_queued) >= args.expect_queued and reasons <= REASONS and (args.expect_queued == 0 or (sum(1 for r in reasons_of.values() if args.expect_reason in r) >= args.expect_queued and all(r & RESOURCE_REASONS <= {args.expect_reason} for r in reasons_of.values()))),  # every session that waited for a resource waited for the expected one: no other session can mask it  # each waiting task shows the expected resource reason itself; "starting" alone proves no limit
            "all_ended_end_turn": len(finished) == len(ids) and {safe_stop(v) for v in finished.values()} == {"end_turn"},
        }
    except BaseException as error:
        row["error"] = type(error).__name__
    finally:
        if client is not None:
            try:
                client.delete_made(attempts=3)
            except BaseException as error:
                row["delete_error"] = type(error).__name__
            left_ids, unconfirmed = list(client.made()), client.unconfirmed()
            row["session_left"], row["creates_unconfirmed"] = min(len(left_ids), 64), min(len(unconfirmed) if hasattr(unconfirmed, "__len__") else int(bool(unconfirmed)), 64)  # counts only: no id the host sent is written down
            row["checks_cleanup"] = {"sessions_deleted": not left_ids and not unconfirmed}
        try:  # inside the cleanup scope: a signal after the sessions are swept still removes the mapping this run made
            left = device.drop_forwards()
        except BaseException:
            left = list(device.forwards)
        row["forward_ports_left"] = [int(p) for p in left]
        row["checks_cleanup"] = {**row.get("checks_cleanup", {}), "forward_removed": not left}
    checks = {**row.get("checks", {}), **row.get("checks_cleanup", {})}
    measured = bool(checks) and all(checks.values()) and "error" not in row
    verified = all((row.get("evidence_from_log") or {}).values()) and bool(row.get("evidence_from_log"))
    # PASS claims the answers too; a run that measured the scheduling and could not verify the answers or the adapters' own results is named so, and is not a PASS.
    row["result"] = "SCHEDULING_AND_TURN_OK" if measured and verified else "SCHEDULING_ONLY" if measured else "FAIL"  # never "PASS": no exit code and no task file is verified
    try:
        with open(args.output, "a") as out:
            out.write(json.dumps(row) + "\n")
    except OSError:
        row["result"] = "FAIL"
    print(row["result"], json.dumps(checks), "max_at_once", row.get("max_at_once"), "reasons", row.get("queue_reasons"), flush=True)
    return 0 if row["result"] == "SCHEDULING_AND_TURN_OK" else 1 if row["result"] == "FAIL" else 2


if __name__ == "__main__":
    sys.exit(main())
