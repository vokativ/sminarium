#!/usr/bin/env python3
"""continue_canary: one Claude Code run of "Continue in Claude" on the host app (docs/ACP.md section 6.10, D79), through the tablet lock.

    scripts/install-and-test --apk <apk> -- python3 lab/android-auth-lab/continue_canary.py --output <new>.jsonl [--wait-app 900]

It makes one Claude task with the setting on (the owner's existing claude.ai sign-in; the test model the host names; one cheap message), then, in order:
  connect    the task reaches `connected` (or `not_connected` with a reason: that is a result, not a crash). Records whether it connected before the first
             message (`before_first_turn`: the adapter advertised its command at the start) or only after it. The result comes from ONE snapshot read, which also
             gives the adapter's epoch and the event cursor every later row is anchored to.
  turn       one cheap message of the phone's runs to its end: the answer to that very prompt must be `end_turn`.
  app_turn   only with --wait-app SECONDS. The owner is told to send ONE message in the Claude app (Code tab, the newest session): exactly a marker this run prints
             (never a link). The row passes only when, on the epoch that connected: a `user_message_chunk` marked `phoneagent/native_user` carries that marker, the host
             said `native_turn_started` with how `app_message`, a message from here was refused with exactly 409 `handed_off` while the snapshot said running and writer
             `claude`, the app's reply came, and the turn ended `turn_result`.
  off        `_phoneagent/remote_control {enabled:false}`: the adapter's own `remote_control off` event on that same epoch, the snapshot on that epoch and off; only then
             one more phone message runs.
  links      a session link is in no raw event (every page), no reconstructed live message or command output, no transcript page, no snapshot, and not in the files
             of the task on the device (a host-side grep that prints counts only). Anything that could not be read is NOT_PROVEN, never PASS.
The session is deleted at the end and the delete is checked. A session link is never printed, written or read by this script; every text it records goes through `scrub`.
The rows go to a NEW results file. The token is read from the file and never printed (acp_suite's AdbHooks and AcpClient). Exit: 0 everything proven, 1 a check failed,
3 not complete (not connected, the app's turn asked for and not seen, a surface not readable).
"""
import argparse
import json
import pathlib
import re
import secrets
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "client"))
import acp_suite  # noqa: E402
import runner_common  # noqa: E402
from acpclient import AcpClient, ApiError  # noqa: E402

LINK = re.compile(r"(?:https?://)?(?:www\.)?claude\.ai/code[/?]\S*", re.I)
STATES_DONE = ("connected", "not_connected", "unavailable")
UNPROVEN = ("NOT_CONNECTED", "NOT_RUN", "NOT_PROVEN")


def scrub(value):
    return LINK.sub("[Claude session link]", value) if isinstance(value, str) else value


def has_link(value):
    return bool(LINK.search(json.dumps(value)))


def update_of(event):
    return ((event.get("msg") or {}).get("params") or {}).get("update") or {}


class Canary:
    tool_wait = 60  # seconds the Stop phase waits for a tool call to be in progress

    def __init__(self, client, out, wait_app, hooks=None, stop_app=0, perm_app=0):
        self.client, self.out, self.wait_app, self.hooks, self.stop_app, self.perm_app = client, out, wait_app, hooks, stop_app, perm_app
        self.id = None
        self.rows = []

    def row(self, name, result, detail=None):
        row = {"task": name, "result": result, "detail": scrub(detail) if isinstance(detail, str) else detail, "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        self.rows.append(row)
        self.out.write(json.dumps(row) + "\n")
        self.out.flush()
        print(f"continue_canary: {name}: {result}", file=sys.stderr)

    def remote(self):
        return self.client.snapshot(self.id).get("remote_control") or {}

    def state(self):
        return self.client.snapshot(self.id).get("state")

    def wait(self, predicate, timeout, step=1.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(step)
        return None

    def run(self, harness):
        listing = self.client.harnesses()
        entry = next((h for h in listing.get("harnesses", []) if h.get("name") == harness), None)
        if not entry or not entry.get("available"):
            self.row("preflight", "ERROR", f"{harness} is not available: {(entry or {}).get('reason', 'not listed')}")
            return False
        self.row("preflight", "PASS" if entry.get("continue_native") is True else "FAIL", {"continue_native": entry.get("continue_native"), "limits": {k: v for k, v in listing.get("limits", {}).items() if k in ("remote_idle_park", "native_quiet")}})
        if entry.get("continue_native") is not True:
            return False
        created = self.client.create(harness, title="PBA continue canary", config=entry.get("recommended_config") or None, features={"continue_native": True})
        self.id = created["id"]
        self.client.attach(self.id, name="continue canary")
        ready = self.wait(lambda: self.state() in ("idle", "failed") and self.state(), 240)
        self.row("start", "PASS" if ready == "idle" else "FAIL", {"state": ready})
        if ready != "idle":
            return False
        # connect: before any message of ours, if the adapter advertised its command at the start
        first = self.wait(lambda: self.remote().get("state") in STATES_DONE and self.remote(), 60)
        before = first is not None
        turned = False
        if not before:
            self.turn("Reply with the single word OK.")
            turned = True
            self.wait(lambda: self.remote().get("state") in STATES_DONE and self.remote(), 90)
        snapshot = self.client.snapshot(self.id)  # the one observation the connect result, the epoch and the cursor come from
        shown = snapshot.get("remote_control") or {}
        epoch, cursor = snapshot.get("epoch"), snapshot.get("head", 0)
        connected_events = [e for e in self.all_events() if e.get("kind") == "host" and (e.get("event") or {}).get("type") == "remote_control" and (e.get("event") or {}).get("state") == "connected" and e.get("epoch") == epoch]
        proven = shown.get("state") == "connected" and bool(connected_events)
        self.row("connect", "PASS" if proven else "NOT_CONNECTED" if shown.get("state") in ("not_connected", "unavailable") else "FAIL",
                 {"state": shown.get("state"), "reason": scrub(shown.get("reason")), "before_first_turn": before, "writer": shown.get("writer"), "epoch": epoch, "connected_event_on_that_epoch": bool(connected_events)})
        if not turned:
            self.turn("Reply with the single word OK.")
        if self.wait_app and proven:
            self.app_turn(epoch, cursor)
        elif self.wait_app:
            self.row("app_turn", "NOT_RUN", "the task is not connected, so there is nothing to continue in the app")
        same_adapter = True
        if self.perm_app and proven:
            self.permission_turn(epoch)
        if self.stop_app and proven:
            same_adapter = self.stop_turn(epoch)
        elif self.stop_app:
            self.row("stop_app_turn", "NOT_RUN", "the task is not connected, so there is nothing to stop in the app")
        if proven and same_adapter:
            self.off(epoch)
        elif proven:
            self.row("off", "NOT_RUN", "the adapter was stopped for good by the Stop test: there is no connection left to turn off")
        self.links()
        return True

    def wait_response(self, rpc_id, cursor, timeout):
        """The answer to the prompt with this JSON-RPC id (a `response` event with that id), read from the raw events after `cursor`; None if it did not come."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            page = self.client.events(self.id, after=cursor, wait=10)
            for event in page.get("events", []):
                cursor = event["seq"]
                msg = event.get("msg") or {}
                if event.get("kind") == "response" and str(msg.get("id")) == rpc_id:
                    return msg
        return None

    def turn(self, text):
        started = time.monotonic()
        rpc_id = "ct-" + secrets.token_hex(6)
        cursor = self.client.snapshot(self.id).get("head", 0)
        self.client.prompt(self.id, text, rpc_id=rpc_id)
        answer = self.wait_response(rpc_id, cursor, 300)
        stop = ((answer or {}).get("result") or {}).get("stopReason")
        error = (answer or {}).get("error")
        self.row("turn", "PASS" if stop == "end_turn" else "FAIL",
                 {"seconds": round(time.monotonic() - started, 1), "answered": answer is not None, "stop_reason": stop, "error": scrub(str(error.get("message"))) if isinstance(error, dict) else None})
        return stop == "end_turn"

    def app_turn(self, epoch, cursor, marker=None):
        marker = marker or "pba-canary-" + secrets.token_hex(3)
        print(f"continue_canary: OWNER: in the Claude app (Code tab) open the newest session and send exactly this one message: {marker}  (waiting up to {int(self.wait_app)} s)", file=sys.stderr)
        seen, kinds, origins = [], [], []
        # One turn carries every proof: the marked message, the host's start of that turn, the phone's refusal inside it, the app's reply and its end. A turn that does not carry the marker is not the
        # candidate and its end does not close the search; the candidate's first end does.
        marker_pending = candidate = reply_seen = False
        started_at = refused = ended = ended_seq = refusal_snapshot = refusal_head = None
        deadline = time.monotonic() + self.wait_app
        while time.monotonic() < deadline and ended is None:
            page = self.client.events(self.id, after=cursor, wait=15)
            for event in page.get("events", []):
                cursor = event["seq"]
                info = event.get("event") or {}
                if event.get("epoch") != epoch:
                    continue
                if event.get("kind") == "host" and info.get("type") == "native_turn_started":
                    if marker_pending and not candidate:
                        candidate, started_at = True, time.monotonic()
                        seen.append({"native_turn_started": info.get("how")})
                        refusal_snapshot = self.client.snapshot(self.id)
                        seen.append({"state": refusal_snapshot.get("state"), "writer": (refusal_snapshot.get("remote_control") or {}).get("writer"), "epoch": refusal_snapshot.get("epoch")})
                        try:
                            self.client.prompt(self.id, "This must be refused.")
                            refused = "ACCEPTED"
                        except ApiError as error:
                            refused = f"{getattr(error, 'status', None)} {getattr(error, 'code', None)}"
                        after = self.client.snapshot(self.id)  # taken after the refusal: its head is a point the turn must not have ended before
                        refusal_head = after.get("head")
                        seen.append({"state": after.get("state"), "writer": (after.get("remote_control") or {}).get("writer"), "epoch": after.get("epoch")})
                elif event.get("kind") == "host" and info.get("type") == "native_turn_ended":
                    if candidate:
                        ended, ended_seq = info.get("why"), event["seq"]
                        break  # the candidate's own end: nothing after it counts
                elif event.get("kind") == "update":
                    update = update_of(event)
                    kind = str(update.get("sessionUpdate"))
                    if candidate:
                        kinds.append(kind)
                    if kind == "user_message_chunk" and (update.get("_meta") or {}).get("phoneagent/native_user") is True and marker in str((update.get("content") or {}).get("text")):
                        marker_pending = True
                    if candidate and kind == "agent_message_chunk":
                        reply_seen = True
                    if candidate and isinstance(update.get("cost"), dict):
                        kinds.append("usage_update with cost")
                    origin = (update.get("_meta") or {}).get("_claude/origin")
                    if candidate and origin is not None:
                        origins.append(scrub(json.dumps(origin))[:120])
        how = seen[0].get("native_turn_started") if seen else None
        # the refusal was tried while this turn ran: it ended after the snapshot that followed the refusal (a page read late shows a turn that is over; a later turn must not lend its 409)
        in_the_turn = ended_seq is not None and refusal_head is not None and ended_seq > refusal_head
        running = {"state": "running", "writer": "claude", "epoch": epoch}
        ok = bool(candidate and how == "app_message" and reply_seen and ended == "turn_result" and refused == "409 handed_off" and in_the_turn and len(seen) > 2 and seen[1] == running and seen[2] == running)
        self.row("app_turn", "PASS" if ok else "NOT_RUN" if not candidate else "FAIL",
                 {"seen": seen, "the_owners_message_was_seen": marker_pending, "the_reply_came": reply_seen, "refused_while_the_app_has_the_turn": refused, "ended_why": ended, "update_kinds": sorted(set(kinds)), "origins": sorted(set(origins)),
                  "refused_before_the_turn_ended": in_the_turn, "seconds": None if started_at is None else round(time.monotonic() - started_at, 1)})

    def permission_turn(self, epoch):
        """What happens to a tool permission asked in a turn the Claude app started (an observation, no verdict on the app): the owner sends a message that needs one (a file to be written), approves it in the
        app, and this records, as counts and words of the host's own, whether the permission request reached the host, whether it was handed off, who resolved it and how, the tool's final status and how the turn ended."""
        marker = "pba-canary-" + secrets.token_hex(3)
        cursor = self.client.snapshot(self.id).get("head", 0)
        print(f"continue_canary: OWNER: in the Claude app (Code tab) open the newest session and send exactly this one message: {marker} create a file named perm-test.txt containing the word hi  (waiting up to {int(self.perm_app)} s; approve the permission in the app if it asks)", file=sys.stderr)
        marked = started = ended = False
        why = None
        requests, handed, resolved, tools, host_types = [], 0, [], {}, {}
        deadline = time.monotonic() + self.perm_app
        while time.monotonic() < deadline and not ended:
            for event in self.client.events(self.id, after=cursor, wait=10).get("events", []):
                cursor = event["seq"]
                info = event.get("event") or {}
                if event.get("epoch") != epoch:
                    continue
                kind = event.get("kind")
                if kind == "host" and started:
                    host_types[str(info.get("type"))] = host_types.get(str(info.get("type")), 0) + 1
                if kind == "update":
                    update = update_of(event)
                    if update.get("sessionUpdate") == "user_message_chunk" and (update.get("_meta") or {}).get("phoneagent/native_user") is True and marker in str((update.get("content") or {}).get("text")):
                        marked = True
                    elif started and update.get("sessionUpdate") in ("tool_call", "tool_call_update"):
                        tools[update.get("toolCallId")] = update.get("status") or tools.get(update.get("toolCallId"))
                elif kind == "request" and started:
                    msg = event.get("msg") or {}
                    requests.append(str(msg.get("method")))
                    meta = ((msg.get("params") or {}).get("_meta") or {})
                    handed += 1 if meta.get("phoneagent/handed_off") is True else 0
                elif kind == "host" and started and info.get("type") == "request_resolved":
                    resolved.append({"by": info.get("by"), "outcome": info.get("outcome")})
                elif kind == "host" and info.get("type") == "native_turn_started" and marked:
                    started = True
                elif kind == "host" and info.get("type") == "native_turn_ended" and started:
                    ended, why = True, info.get("why")
        self.row("permission_app_turn", "OBSERVED" if started else "NOT_RUN",
                 {"permission_requests_at_the_host": requests, "handed_off_to_the_app": handed, "resolved": resolved, "tool_final_statuses": sorted(str(v) for v in tools.values()), "turn_ended_by": why, "ended": ended, "host_events_in_the_turn": host_types})

    def adapter_processes(self):
        """How many adapter processes the app runs for the broker (a count from `ps` on the device, never its text); None if it could not be read."""
        if self.hooks is None:
            return None
        try:
            out = self.hooks.adb("shell", f"run-as {acp_suite.PACKAGE} ps -A -o PID,ARGS", timeout=60, check=False) or ""
        except Exception:
            return None
        return sum(1 for line in out.splitlines() if "agent-acp" in line and " ps " not in line)

    def stop_turn(self, epoch, marker=None):
        """The owner types a long message in the Claude app (the marker first); from here Stop is pressed while that turn runs. Proves: the turn ended (by its result, or the adapter was stopped for good),
        no second adapter was started by it, the task rests idle or parked with the phone as writer, and the adapter's processes are as many as the state says (1 idle on the same adapter, 0 parked).
        Returns True if the connection is still on the same adapter (Off can still be asked)."""
        marker = marker or "pba-canary-" + secrets.token_hex(3)
        cursor = self.client.snapshot(self.id).get("head", 0)
        print(f"continue_canary: OWNER: in the Claude app (Code tab) open the newest session and send exactly this one message: {marker} write a 600-word story, then say done  (waiting up to {int(self.stop_app)} s)", file=sys.stderr)
        marked = started = False
        deadline = time.monotonic() + self.stop_app
        while time.monotonic() < deadline and not started:
            for event in self.client.events(self.id, after=cursor, wait=15).get("events", []):
                cursor = event["seq"]
                info = event.get("event") or {}
                if event.get("epoch") != epoch:
                    continue
                if event.get("kind") == "update":
                    update = update_of(event)
                    if update.get("sessionUpdate") == "user_message_chunk" and (update.get("_meta") or {}).get("phoneagent/native_user") is True and marker in str((update.get("content") or {}).get("text")):
                        marked = True
                elif event.get("kind") == "host" and info.get("type") == "native_turn_started" and marked:
                    started = True
                    break
        if not started:
            self.row("stop_app_turn", "NOT_RUN", "the owner's message did not arrive in time")
            return True
        # Stop is proven only against work that is going on: wait for a tool call to be in progress or for the answer's text to be streaming (a turn that is only thinking may end by itself a moment later)
        open_tools, streaming = set(), False
        deadline = time.monotonic() + self.tool_wait
        while time.monotonic() < deadline and not open_tools and not streaming:
            for event in self.client.events(self.id, after=cursor, wait=2).get("events", []):
                cursor = event["seq"]
                if event.get("kind") == "update" and event.get("epoch") == epoch:
                    update = update_of(event)
                    if update.get("sessionUpdate") == "agent_message_chunk":
                        streaming = True
                    if update.get("sessionUpdate") in ("tool_call", "tool_call_update"):
                        (open_tools.add if update.get("status") in ("pending", "in_progress") else open_tools.discard)(update.get("toolCallId"))
        time.sleep(1)
        before = self.client.snapshot(self.id)
        running = before.get("state") == "running" and (before.get("remote_control") or {}).get("writer") == "claude" and before.get("epoch") == epoch
        if not running:
            self.row("stop_app_turn", "FAIL", {"result": "the turn was not running when Stop was due (too short, or the phone had the pen)", "state": before.get("state")})
            return True
        head0 = before.get("head", 0)
        baseline = self.adapter_processes()  # while the adapter works there must be at least one: else the pattern does not see it and the count after Stop proves nothing
        self.client.cancel(self.id)
        pressed = time.monotonic()
        ended = forced = False
        second_adapter = 0
        why = None
        deadline = time.monotonic() + 180
        cursor = head0
        while time.monotonic() < deadline and not (ended or forced):
            for event in self.client.events(self.id, after=cursor, wait=10).get("events", []):
                cursor = event["seq"]
                info = event.get("event") or {}
                if event.get("kind") != "host":
                    continue
                kind = info.get("type")
                if kind == "native_turn_ended":
                    ended, why = True, info.get("why")
                elif kind == "cancel_forced":
                    forced = True
                elif kind == "adapter_started":
                    second_adapter += 1
        time.sleep(3)
        for event in self.client.events(self.id, after=cursor, limit=200).get("events", []):  # what the host recorded after the end: a second adapter would show here
            info = event.get("event") or {}
            if event.get("kind") == "host" and info.get("type") == "adapter_started":
                second_adapter += 1
        after = self.client.snapshot(self.id)
        state, writer = after.get("state"), (after.get("remote_control") or {}).get("writer")
        same = after.get("epoch") == epoch and state == "idle"
        expect = (baseline or 0) if same else 0  # the same adapter keeps its processes, a stopped one has none
        count = None
        for _ in range(10):  # a stopped adapter's process tree is gone within seconds
            count = self.adapter_processes()
            if count is None or count == expect:
                break
            time.sleep(2)
        if baseline is None or baseline < 1:
            count = None  # the process list did not show the working adapter: no proof either way
        tool_running = bool(open_tools) or streaming  # a tool call was in progress or the text was streaming when Stop was pressed
        count = count if tool_running else None  # else the end may be the turn's own: nothing is proven about Stop
        ok = tool_running and (ended or forced) and second_adapter == 0 and state in ("idle", "parked") and writer != "claude" and count == expect
        self.row("stop_app_turn", "PASS" if ok else "NOT_PROVEN" if count is None and (ended or forced) and second_adapter == 0 and state in ("idle", "parked") else "FAIL",
                 {"ended_by": why if ended else "the adapter was stopped for good" if forced else None, "seconds_to_end": round(time.monotonic() - pressed, 1), "second_adapters_started": second_adapter, "task_state": state,
                  "writer": writer, "same_adapter": same, "adapter_processes": count, "expected_processes": expect, "work_in_progress_at_stop": tool_running, "streaming_text": streaming, "tool_open": bool(open_tools)})
        return same

    def off(self, epoch):
        """Off must be the adapter's own answer on the same live adapter that connected (epoch), never a parked task's snapshot: only then does the last phone prompt run."""
        cursor = self.client.snapshot(self.id).get("head", 0)
        self.client.rpc(self.id, {"jsonrpc": "2.0", "method": "_phoneagent/remote_control", "params": {"enabled": False}})
        said, deadline = None, time.monotonic() + 90
        while said is None and time.monotonic() < deadline:
            page = self.client.events(self.id, after=cursor, wait=10)
            for event in page.get("events", []):
                cursor = event["seq"]
                info = event.get("event") or {}
                if event.get("kind") == "host" and info.get("type") == "remote_control" and info.get("state") == "off":
                    said = event
        snapshot = self.client.snapshot(self.id)
        ok = (said is not None and epoch is not None and said.get("epoch") == epoch and snapshot.get("epoch") == epoch and (snapshot.get("remote_control") or {}).get("state") == "off" and snapshot.get("state") == "idle")
        self.row("off", "PASS" if ok else "FAIL", {"state": (snapshot.get("remote_control") or {}).get("state"), "task_state": snapshot.get("state"), "told_by_the_adapter": said is not None, "same_adapter_as_the_connect": said is not None and said.get("epoch") == epoch and snapshot.get("epoch") == epoch})
        if ok:
            self.turn("Reply with the single word DONE.")

    def all_events(self):
        """Every event of the task's raw log, page by page from the start: the records a link could be in."""
        events, after = [], 0
        while True:
            page = self.client.events(self.id, after=after, limit=200)
            if page.get("gap"):
                raise RuntimeError("the event log was trimmed: the link check cannot be complete")
            batch = page.get("events", [])
            if not batch:
                return events
            events += batch
            after = batch[-1]["seq"]
            if after >= page.get("head", after):
                return events

    def all_transcript(self):
        """Every page of the compacted transcript, newest first, back to its start."""
        pages, before = [], None
        while True:
            page = self.client.transcript(self.id, before=before, limit=200)
            pages.append(page)
            events = page.get("events", [])
            if not page.get("more") or not events:
                return pages
            before = events[0]["seq"]

    @staticmethod
    def reconstructed(events):
        """What a phone that follows the raw events would show: the chunks of one message joined, the deltas of one command's output joined."""
        streams = {}
        for event in events:
            if event.get("kind") != "update":
                continue
            update = update_of(event)
            content = update.get("content") or {}
            if isinstance(content, dict) and content.get("type") == "text":
                streams.setdefault((update.get("sessionUpdate"), update.get("messageId")), []).append(str(content.get("text")))
            meta = update.get("_meta") or {}
            for name in ("terminal_output", "terminal_output_delta"):
                piece = meta.get(name)
                if isinstance(piece, dict) and piece.get("data") is not None:
                    streams.setdefault(("terminal", piece.get("terminal_id")), []).append(str(piece.get("data")))
        return ["".join(parts) for parts in streams.values()]

    def disk_links(self):
        """What a grep on the device says about the task's own directory (statuses and counts, never text): {"files", "hit", "complete", "stderr_log"}; None if it could not be run. Every file is read as bytes
        (no binary skipping) by its own grep, so a file that cannot be read, or one that is not a file the sweep reached, makes it incomplete. The broker's records state.json and log.jsonl must be there;
        adapter.log (the adapter's stderr) is said to be present or absent."""
        if self.hooks is None:
            return None
        base = f"files/jobserver/acp/sessions/{self.id}"
        pattern = "claude\\.ai/code[/?]"
        script = (f"cd {base} 2>/dev/null || {{ echo NODIR; exit 0; }}; "
                  "for n in state.json log.jsonl adapter.log; do if [ -f \"$n\" ]; then echo \"PRESENT $n\"; else echo \"ABSENT $n\"; fi; done; "
                  f"find . -type f -exec sh -c 'grep -iEq \"$0\" \"$1\"; echo \"RC $?\"' '{pattern}' {{}} \\; | sort | uniq -c; echo \"FILES $(find . -type f | wc -l)\"")
        try:
            out = self.hooks.adb("shell", f"run-as {acp_suite.PACKAGE} sh -c {acp_suite.shlex.quote(script)}", timeout=180, check=False) or ""
        except Exception:  # not run: unproven, said so
            return None
        present = set(re.findall(r"PRESENT (\S+)", out))
        statuses = {int(code): int(count) for count, code in re.findall(r"(\d+) RC (\d+)", out)}
        files = re.search(r"FILES (\d+)", out)
        total = int(files.group(1)) if files else 0
        complete = bool(files) and "NODIR" not in out and {"state.json", "log.jsonl"} <= present and total >= 2 and sum(statuses.values()) == total and all(code in (0, 1) for code in statuses)
        return {"files": total, "hit": statuses.get(0, 0) > 0, "complete": complete, "stderr_log": "adapter.log" in present}  # grep -q: 0 found, 1 not found, 2 an error

    @staticmethod
    def omitted_events(events, pages):
        """Events the API sent without their body, or told it left out (an oversized one): what a link could hide in."""
        every = list(events)
        for page in pages:
            every += page.get("events", [])
        return [e.get("seq") for e in every if (e.get("kind") in ("update", "request", "client", "response") and "msg" not in e)
                or (e.get("kind") == "host" and (e.get("event") or {}).get("type") == "oversized_event_omitted")]

    def links(self):
        events = self.all_events()
        pages = self.all_transcript()
        omitted = self.omitted_events(events, pages)
        surfaces = {
            "raw_events": has_link(events), "live_messages_and_command_output": any(LINK.search(text) for text in self.reconstructed(events)),
            "transcript": has_link(pages), "snapshot": has_link(self.client.snapshot(self.id)),
        }
        disk = self.disk_links()
        detail = {"events_read": len(events), "transcript_pages": len(pages), "events_omitted_or_without_body": len(omitted), "found_in": sorted(name for name, hit in surfaces.items() if hit)}
        if disk is not None:
            detail["files_on_device"], detail["scan_complete"], detail["adapter_log_present"] = disk["files"], disk["complete"], disk["stderr_log"]
            if disk["hit"]:
                detail["found_in"] = sorted(detail["found_in"] + ["files_on_device"])
        if detail["found_in"]:
            self.row("links", "FAIL", dict(detail, result="a session link is in the task's records"))
        elif omitted or disk is None or not disk["complete"]:
            self.row("links", "NOT_PROVEN", dict(detail, result="a surface could not be read completely (omitted events, or the files on the device): not proven"))
        else:
            self.row("links", "PASS", dict(detail, result="no session link in any raw event, reconstructed message or command output, transcript page, snapshot, or file of the task"))

    def cleanup(self):
        """Deletes the task this run made, by its id (taking control first if another phone has it: the task is ours), checks that it is gone,
        then deletes by id whatever else this client made and the host has not confirmed deleted (a create whose answer never came, or a
        delete that failed above). Never a title or a list. Rows: `cleanup`, and `cleanup_sweep` only when the sweep had something to do."""
        try:
            if self.id is not None:
                self.delete_task()
        finally:  # also when the delete above was cut short by Ctrl-C: the ledger still holds the id
            self.sweep()

    def delete_task(self):
        try:
            self.client.attach(self.id, name="continue canary")
            self.client.delete(self.id)
        except Exception as error:  # reported, never hidden
            self.row("cleanup", "FAIL", f"{type(error).__name__}: {error}")
            return
        try:
            self.client.snapshot(self.id)
            self.row("cleanup", "FAIL", "the session still answers after the delete")
        except ApiError as gone:
            self.row("cleanup", "PASS" if gone.status == 404 else "FAIL", f"the session is gone ({gone.status})")

    def sweep(self):
        if not (self.client.made() or self.client.unconfirmed()):
            return
        try:
            outcome = self.client.delete_made()
        except KeyboardInterrupt:
            self.row("cleanup_sweep", "FAIL", {"interrupted": True, "left": self.client.made(), "unconfirmed_creates": self.client.unconfirmed()})
            raise
        self.row("cleanup_sweep", "FAIL" if outcome["left"] else "PASS", outcome)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--output", required=True, help="a NEW JSONL results file")
    parser.add_argument("--harness", default="claude", choices=("claude",))
    parser.add_argument("--url", default="http://127.0.0.1:8766")
    parser.add_argument("--token-file", default="~/.config/phone-based-agent/app/jobserver-token")
    parser.add_argument("--wait-app", type=float, default=0, help="seconds to wait for the owner's message typed in the Claude app (0: skip that step)")
    parser.add_argument("--keep", action="store_true", help="leave the task on the device (its id is printed): the records can be read before it is deleted")
    parser.add_argument("--perm-app", type=float, default=0, help="seconds to wait for the owner's message that needs a tool permission, typed in the Claude app; watches who is asked and who answers, presses nothing (0: skip that step)")
    parser.add_argument("--stop-app", type=float, default=0, help="seconds to wait for the owner's long-running message typed in the Claude app, then press Stop from here and check containment (0: skip that step)")
    args = parser.parse_args(argv)
    path = pathlib.Path(args.output)
    if path.exists():
        print(f"continue_canary: {path} exists: results go to a new file", file=sys.stderr)
        return 2
    hooks = acp_suite.AdbHooks(args.url)
    hooks.setup()
    client = AcpClient(args.url, token_file=args.token_file, client_id=secrets.token_urlsafe(18))
    runner_common.install_termination_handlers()  # SIGTERM and SIGHUP raise KeyboardInterrupt, so the clean-up below runs
    interrupted = False
    with open(path, "x") as out:
        canary = Canary(client, out, args.wait_app, hooks, stop_app=args.stop_app, perm_app=args.perm_app)
        try:
            ok = canary.run(args.harness)
        except KeyboardInterrupt:  # Ctrl-C, or SIGTERM/SIGHUP turned into one: the task is deleted below, the run is not a result
            ok, interrupted = False, True
            print("continue_canary: interrupted", file=sys.stderr)
        finally:
            if args.keep:
                print(f"continue_canary: --keep: the task {canary.id} is left on the device", file=sys.stderr)
            else:
                try:
                    canary.cleanup()
                except KeyboardInterrupt:
                    interrupted = True
            if not args.keep and (client.made() or client.unconfirmed()):
                print(f"continue_canary: a task this run made is still on the device: {', '.join(client.made()) or 'its id is not known (a create without an answer)'}", file=sys.stderr)
    if interrupted:
        return 130
    return verdict(ok, canary.rows)


def verdict(ok, rows):
    """0: everything proven. 1: a check failed, or the run could not go on. 3: not complete: the task did not connect, the app's turn was asked for and did not happen, or a surface could not be read."""
    failed = [row["task"] for row in rows if row["result"] in ("FAIL", "ERROR")]
    unproven = [row["task"] for row in rows if row["result"] in UNPROVEN]
    if failed or not ok:
        return 1
    if unproven:
        print("continue_canary: not complete: " + ", ".join(unproven) + " not proven (exit 3)", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
