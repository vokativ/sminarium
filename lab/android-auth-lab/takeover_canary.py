#!/usr/bin/env python3
"""takeover_canary: one run, with one offered harness (Claude Code by default), of "a phone watches the agent's browser page and takes it over" on the host app (docs/BROWSER.md, "Live view and taking the page over").

    scripts/install-and-test --apk <apk> -- python3 lab/android-auth-lab/takeover_canary.py --output <new>.jsonl [--harness claude|codex|agy|pi|vibe] [--hold-seconds 45]

It proves, with the real harness on the tablet's app backend, that a phone can see the page the agent has open, take it, type into it and tap on it while the agent's next
browser call WAITS, and that after Give back the agent sees what the user did. This workstation plays the phone through the job server's ACP routes (the same ones the phone uses:
GET .../browser/frame, POST .../browser/hold, .../input, .../release). One task of the harness is made with a small page in its work directory, and then, one result row each, in order:
  setup               the device is awake and forwarded, the job server is started, /v1/health answers, the client is made.
  session             the task is created (page.html in its work directory), this client controls it, it is idle.
  agent_opens_page    turn 1 (the harness, the quota): `pba-browser shot page.html -o before.png`. The answer must be end_turn and a frame shows the page open with its first title.
  phone_sees_page     a frame: a JPEG that decodes, 780 px wide, of page.html, with that title, the page idle or with the agent.
  phone_takes_page    hold: the page is held by this client.
  phone_types         tap the field, type a random non-secret nonce, tap Save (each tap on a fresh frame's version; a refused-as-stale tap is looked at again and tapped again, up to 3 times,
                      as a user would). The page title becomes `saved: <nonce>` as the frames show. A frame is polled once a second for the whole hold, so the 30 s lease never lapses.
  agent_waits         turn 2 (the harness, the quota) is sent WHILE the page is held: `pba-browser text`, then the line that starts with `saved:` into seen.txt. The hold goes on for
                      --hold-seconds (default 45) with the frames polled; the answer to that prompt must NOT come meanwhile (the agent's call waits), and the hold must never lapse. The row also
                      counts how many times the agent started a `pba-browser` command during the hold (`pba_browser_starts`, recorded, not required): a harness whose shell tool kills a command that waits
                      too long, or that runs it again after `pba-browser` exits 75 (it gives up after 100 s and asks to be run again), shows more than one.
  phone_gives_back    release: the page is no longer held.
  agent_sees_takeover the answer to turn 2 comes (end_turn), the task folder is downloaded, and seen.txt there is exactly `saved: <nonce>`. PASS only from the file on disk, never from the agent's words.
  events              the task's host events carry exactly one `browser_hold` by this client and exactly one `browser_release` with why `user`.
The task is deleted at the end, by its id, and the delete is checked (rows `cleanup`, `cleanup_sweep`). The token is read from its file and never printed. A row holds lengths for the picture, never
the picture. Two turns of the harness's quota. Every row names the harness. The three agent-turn rows (agent_opens_page, agent_waits, agent_sees_takeover) also record `agent_text` (the agent's own message, first 400 characters) and `tools` (per tool call: id suffix, title, kind, last status, first 200 characters of its output, seconds to its first update and to its final status; agent_sees_takeover holds the whole second turn), and agent_waits the `stop_reason` and error of a turn that ended during the hold. `--harness` takes claude, codex, agy, pi or vibe (the offered ones): the takeover is the same, what differs is how the harness's shell tool treats a command that waits and how it asks for permission. Every request for permission is answered with the first allow option (a harness that never asks, Pi, is recorded as such in the `session` row, with the mode and config options the session started with); `--permission-mode MODE` starts the task in that mode (the create's `config.mode`, e.g. Vibe's `ask` or `sandboxed`). Exit: 0 everything proven, 1 a check failed or the run could not go on, 2 the results file exists, 3 not complete (a surface could not be read).
"""
import argparse
import base64
import binascii
import json
import pathlib
import secrets
import shlex
import sys
import tarfile
import tempfile
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "client"))
import acp_suite  # noqa: E402
import runner_common  # noqa: E402
from acpclient import AcpClient, ApiError  # noqa: E402

CSS_WIDTH, CSS_HEIGHT = 390, 844  # the page's width and the height the fractions are taken against (a frame's own css_width and css_height replace them when it names them)
INPUT_BOX = (20, 120, 350, 60)  # left, top, width, height in CSS pixels
SAVE_BOX = (20, 220, 350, 60)
OUT_TOP = 320
FIRST_TITLE = "canary: waiting"
HOLD_NAME = "Takeover canary"
FRAME_WIDTH = 780
UNPROVEN = ("NOT_RUN", "NOT_PROVEN")
STEPS = ("setup", "session", "agent_opens_page", "phone_sees_page", "phone_takes_page", "phone_types", "agent_waits", "phone_gives_back", "agent_sees_takeover", "events")
# The offered harnesses (HarnessModules.PAUSED leaves out omp). The takeover is harness-independent; the prompts name none of their tools.
HARNESSES = ("claude", "codex", "agy", "pi", "vibe")
BROWSER_COMMAND = "pba-browser"

PAGE = f"""<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width={CSS_WIDTH}"><title>{FIRST_TITLE}</title>
<style>
html,body{{margin:0;padding:0;width:{CSS_WIDTH}px;height:{CSS_HEIGHT}px;background:#fff;font-family:sans-serif}}
#note,#save{{position:absolute;box-sizing:border-box;font-size:24px}}
#note{{left:{INPUT_BOX[0]}px;top:{INPUT_BOX[1]}px;width:{INPUT_BOX[2]}px;height:{INPUT_BOX[3]}px}}
#save{{left:{SAVE_BOX[0]}px;top:{SAVE_BOX[1]}px;width:{SAVE_BOX[2]}px;height:{SAVE_BOX[3]}px}}
#out{{position:absolute;left:20px;top:{OUT_TOP}px;width:350px;margin:0;font-size:24px}}
</style></head><body>
<input id="note" type="text" autocomplete="off">
<button id="save">Save</button>
<p id="out"></p>
<script>
document.getElementById("save").onclick = function () {{
  var text = "saved: " + document.getElementById("note").value;
  document.title = text;
  document.getElementById("out").textContent = text;
}};
</script>
</body></html>
"""

TURN_OPEN = "open the provided page with `pba-browser shot page.html -o before.png`, do nothing else, reply DONE."
TURN_TEXT = "the page is already open in your browser; run `pba-browser text` with no target and write the line that starts with `saved:` into seen.txt, then reply DONE."


# -- pure helpers (the tests call them directly) ----------------------------------------------------------------------------

def make_nonce():
    """Eight lowercase letters: a random, non-secret word to type into the page."""
    return "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(8))


def box_centre(box):
    """The centre of a (left, top, width, height) box, in CSS pixels."""
    left, top, width, height = box
    return left + width / 2, top + height / 2


def tap_fraction(css_x, css_y, css_width=CSS_WIDTH, css_height=CSS_HEIGHT):
    """A point in CSS pixels as the (x, y) fractions of the frame the input route takes."""
    return round(css_x / css_width, 6), round(css_y / css_height, 6)


def frame_dims(frame):
    """(css_width, css_height) a frame names, else the page's own: the fractions are taken against the frame the tap is made on."""
    width, height = frame.get("css_width"), frame.get("css_height")
    ok = all(isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 for v in (width, height))
    return (width, height) if ok else (CSS_WIDTH, CSS_HEIGHT)


def jpeg_bytes(data):
    """The decoded bytes of a frame's `data` if it is base64 of a JPEG (FFD8 first), else None."""
    if not isinstance(data, str):
        return None
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return None
    return raw if raw[:2] == b"\xff\xd8" else None


def held_by(state, client_id):
    """Whether a frame's or an answer's `state` object says the page is held by this client."""
    state = state or {}
    return state.get("state") == "held" and (state.get("holder") or {}).get("client") == client_id


def frame_problems(frame):
    """What is wrong with a frame as the phone's first look at the page (an empty list: nothing): a JPEG that decodes, 780 px wide, of page.html, with the first title, the page idle or with the agent."""
    problems = []
    if frame.get("unchanged"):
        return ["the frame is `unchanged` for since=0"]
    if jpeg_bytes(frame.get("data")) is None:
        problems.append("data is not base64 of a JPEG")
    if frame.get("width") != FRAME_WIDTH:
        problems.append(f"width is {frame.get('width')}, not {FRAME_WIDTH}")
    if not str(frame.get("url")).endswith("page.html"):
        problems.append("the url does not end with page.html")
    if frame.get("title") != FIRST_TITLE:
        problems.append("the title is not the page's first one")
    if (frame.get("state") or {}).get("state") not in ("idle", "agent"):
        problems.append(f"the page is {(frame.get('state') or {}).get('state')!r}, not idle or with the agent")
    return problems


def check_events(events, client_id):
    """(ok, detail) for the host events of the session: exactly one browser_hold by this client and exactly one browser_release with why `user`, the hold first.
    Other holds and other ends are counted in the detail (they are not this run's hold)."""
    holds, user_ends, other_ends, others = [], [], [], 0
    for event in events:
        info = event.get("event") or {}
        if event.get("kind") != "host":
            continue
        if info.get("type") == "browser_hold":
            if info.get("client") == client_id:
                holds.append(event.get("seq"))
            else:
                others += 1
        elif info.get("type") == "browser_release":
            if info.get("why") == "user":
                user_ends.append(event.get("seq"))
            else:
                other_ends.append(str(info.get("why")))
    ordered = None
    if len(holds) == 1 and len(user_ends) == 1 and all(isinstance(v, int) for v in holds + user_ends):
        ordered = holds[0] < user_ends[0]
    ok = len(holds) == 1 and len(user_ends) == 1 and ordered is not False
    return ok, {"browser_hold_by_this_client": len(holds), "browser_release_user": len(user_ends), "hold_before_release": ordered,
                "other_holds": others, "other_release_reasons": sorted(other_ends)}


def check_seen(text, nonce):
    """seen.txt's text is exactly `saved: <nonce>` once whitespace around it is stripped; False for a missing file (None) or anything else."""
    return isinstance(text, str) and text.strip() == f"saved: {nonce}"


def tar_text(path, name, limit=65536):
    """The text of the file with this base name inside the tar (any directory, a leading ./ included), or None if the tar has no such regular file."""
    with tarfile.open(path) as archive:
        for member in archive.getmembers():
            if member.isfile() and pathlib.PurePosixPath(member.name).name == name:
                handle = archive.extractfile(member)
                return handle.read(limit).decode("utf-8", errors="replace") if handle else None
    return None


def track_tool(open_tools, update):
    """Keeps the set of tool calls that are under way from one session update (a tool_call or a tool_call_update with its status)."""
    if update.get("sessionUpdate") in ("tool_call", "tool_call_update"):
        (open_tools.add if update.get("status") in (None, "pending", "in_progress") else open_tools.discard)(update.get("toolCallId"))


def tool_output(update):
    """The text a tool_call or tool_call_update carries as its result: `rawOutput` (a string as it is, anything else as JSON), else the text items of its `content`; None if it has none. Pictures are never read."""
    raw = update.get("rawOutput")
    if raw is not None:
        return raw if isinstance(raw, str) else json.dumps(raw, default=str)
    parts = []
    for item in update.get("content") or []:
        inner = item.get("content") if isinstance(item, dict) else None
        if isinstance(inner, dict) and isinstance(inner.get("text"), str):
            parts.append(inner["text"])
    return "\n".join(parts) or None


class TurnLog:
    """What the agent said and did in one turn, from its session updates: the text of its own message (agent_message_chunk updates joined, kept to TEXT_LIMIT characters) and one record per
    tool call (title, kind, last status, first output text, seconds from the start of the turn to the call's first update and to its completed or failed status). Harness-neutral: it reads only the
    standard update fields. `watch` is a drain callback; the log may go on across several drains (the second turn's hold and what follows)."""
    TEXT_LIMIT, TITLE_LIMIT, OUTPUT_LIMIT = 400, 80, 200

    def __init__(self, clock=time.monotonic):
        self.clock, self.started = clock, clock()
        self.text, self.tools = "", {}

    def watch(self, event):
        update = acp_suite.update_of(event)
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            piece = (update.get("content") or {}).get("text") if isinstance(update.get("content"), dict) else None
            if isinstance(piece, str) and len(self.text) < self.TEXT_LIMIT:
                self.text += piece
        elif kind in ("tool_call", "tool_call_update"):
            now = self.clock() - self.started
            tool = self.tools.setdefault(update.get("toolCallId"), {"title": None, "kind": None, "status": None, "output": None, "first": now, "final": None})
            for key in ("title", "kind", "status"):
                if update.get(key):
                    tool[key] = update[key]
            if update.get("status") in ("completed", "failed"):
                tool["final"] = now
            output = tool_output(update)
            if output:
                tool["output"] = output[:self.OUTPUT_LIMIT]

    def detail(self):
        """The two fields a turn's row records: `agent_text` and `tools`."""
        return {"agent_text": self.text[:self.TEXT_LIMIT],
                "tools": [{"id": str(call_id)[-6:], "title": str(t["title"] or "")[:self.TITLE_LIMIT], "kind": t["kind"], "status": t["status"], "raw_output": t["output"],
                           "seconds_to_first_update": round(t["first"], 1), "seconds_to_final_status": None if t["final"] is None else round(t["final"], 1)}
                          for call_id, t in self.tools.items()]}


def mentions_browser(tool):
    """Whether a tool call (a tool_call or tool_call_update, or the `toolCall` of a permission request) names the pba-browser command in its title or its raw input: a harness puts the command in one or the other."""
    if not isinstance(tool, dict):
        return False
    raw = tool.get("rawInput")
    return BROWSER_COMMAND in f"{tool.get('title') or ''} {json.dumps(raw, default=str) if raw is not None else ''}"


def browser_starts(updates, items):
    """How many tool calls ran `pba-browser`: the distinct toolCallIds of the tool_call and tool_call_update objects in `updates` that name it (the title or input may come on one update and the
    status on another: they are read together per id). A start comes only from such tool call updates: a permission request alone is no start. A tool call whose permission request in `items`
    (choose_answer's records) was cancelled or declined did not run and is not counted. One answered `already_answered` (another controller answered first, or the request was gone) says nothing
    about the first answer. A call with no permission record (or only an `already_answered` one) counts only if the updates for that id, taken together, show it running (any `in_progress`, or any `completed`
    and any non-empty output); a `pending` update alone is not a start. A call whose permission was allowed counts as it did before."""
    calls = {}
    for u in updates:
        if u.get("sessionUpdate") not in ("tool_call", "tool_call_update") or u.get("toolCallId") is None:
            continue
        call = calls.setdefault(u["toolCallId"], {"names": False, "in_progress": False, "completed": False, "output": False})
        call["names"] = call["names"] or mentions_browser(u)
        call["in_progress"] = call["in_progress"] or u.get("status") == "in_progress"
        call["completed"] = call["completed"] or u.get("status") == "completed"
        call["output"] = call["output"] or bool(tool_output(u))
    for call in calls.values():  # accumulated over all the updates of the id: the status and the output may come on different ones
        call["running"] = call["in_progress"] or (call["completed"] and call["output"])
    refused = {i["tool_call_id"] for i in items if i.get("tool_call_id") is not None and i.get("answer") in ("cancelled", "declined")}
    # An explicit "allowed" record counts, even beside a later already_answered one for the same call; any other or unknown answer needs the run evidence above (Antigravity review of #202).
    asked = {i["tool_call_id"] for i in items if i.get("tool_call_id") is not None and i.get("answer") == "allowed"}
    return sum(1 for call_id, call in calls.items() if call["names"] and call_id not in refused and (call["running"] or call_id in asked))


def hold_evidence(updates, items, nonce):
    """(verdict, evidence) for what the agent's tool log shows of the hold: `updates` are the tool_call and tool_call_update objects seen during the hold, `items` the permission requests answered during it.
    PASS needs a tool call naming pba-browser that started during the hold, and no tool output seen during it that holds the nonce (page content must not come back while the page is
    held; an exit-75 run's output is the busy sentence). FAIL: tool calls with titles or inputs but none names pba-browser, or the page's content came back. NOT_PROVEN: the harness's log gives no title
    or input for any call (Pi's titles are empty), so a browser call cannot be told from another; with no tool call at all the agent did not reach the gate: FAIL."""
    starts = browser_starts(updates, items)
    # The nonce only: harnesses echo the command with its output, and the agent's own command names `saved:` (Claude Code on the tablet, 8 December 2026: `grep '^saved:'`).
    leaked = sum(1 for u in updates if nonce in (tool_output(u) or ""))
    named = sum(1 for u in updates if str(u.get("title") or "").strip() or u.get("rawInput") not in (None, "", {})) + sum(1 for i in items if i.get("title") or i.get("pba_browser"))
    evidence = {"browser_calls_started_in_the_hold": starts, "outputs_with_page_content_in_the_hold": leaked, "tool_updates_with_title_or_input": named, "tool_updates": len(updates)}
    if leaked:
        return "FAIL", evidence
    if starts:
        return "PASS", evidence
    if updates and not named:
        return "NOT_PROVEN", evidence
    return "FAIL", evidence


def choose_answer(msg):
    """(item, kwargs) for one `request` event's message: the record of the request and the keyword arguments of AcpClient.answer. A permission request is allowed with the first allow option
    (once, else always), or cancelled if it offers none; any other request (a form: elicitation/create) is declined. The item holds the method, the tool's title cut to 80 characters, the kind of
    the option chosen, the request's and the tool call's ids and whether the tool names pba-browser, never the request's content."""
    params = msg.get("params") or {}
    tool = params.get("toolCall") or {}
    item = {"method": msg.get("method"), "title": str(tool.get("title") or params.get("message") or "")[:80], "option_kind": None,
            "request_id": msg.get("id"), "tool_call_id": tool.get("toolCallId"), "pba_browser": mentions_browser(tool)}
    if msg.get("method") != "session/request_permission":
        item["answer"] = "declined"
        return item, {"action": "decline"}
    option_id = acp_suite.pick_option(params.get("options"), "allow")
    if option_id is None:
        item["answer"] = "cancelled"
        return item, {"outcome": "cancelled"}
    item["answer"] = "allowed"
    item["option_kind"] = next((o.get("kind") for o in params.get("options") or [] if isinstance(o, dict) and o.get("optionId") == option_id), None)
    return item, {"option_id": option_id}


def count_requests(items):
    """The detail a step records about the requests answered during it: how many were allowed, declined and cancelled, and the tools' titles and option kinds."""
    return {"allowed": sum(1 for i in items if i["answer"] == "allowed"), "declined": sum(1 for i in items if i["answer"] == "declined"), "cancelled": sum(1 for i in items if i["answer"] == "cancelled"),
            "titles": [i["title"] for i in items], "option_kinds": [i["option_kind"] for i in items]}


def session_record(snap):
    """What the task's snapshot says about how the harness asks: its mode, the modes it offers, the current value of each config option, and `asks_permission` (False for a harness that never asks: Pi). Ids and values only."""
    modes = snap.get("modes") if isinstance(snap.get("modes"), dict) else {}
    options = [o for o in snap.get("config_options") or [] if isinstance(o, dict) and o.get("id")]
    return {"mode": modes.get("currentModeId"), "modes": [m.get("id") for m in modes.get("availableModes") or [] if isinstance(m, dict)],
            "config": {o["id"]: o.get("currentValue") for o in options}, "asks_permission": (snap.get("adapter") or {}).get("asks_permission")}


def stale(error):
    return getattr(error, "status", None) == 409 and getattr(error, "code", None) == "stale_frame"


def verdict(ok, rows):
    """0: everything proven. 1: a check failed, or the run could not go on, or a step has no PASS. 3: not complete: a surface could not be read, or a step is NOT_PROVEN (no row failed)."""
    failed = [row["task"] for row in rows if row["result"] in ("FAIL", "ERROR")]
    if failed or not ok:
        return 1
    unproven = [row["task"] for row in rows if row["result"] in UNPROVEN]
    if unproven:
        print("takeover_canary: not complete: " + ", ".join(unproven) + " not proven (exit 3)", file=sys.stderr)
        return 3
    passed = {row["task"] for row in rows if row["result"] == "PASS"}
    missing = [step for step in STEPS if step not in passed]
    if missing:
        print("takeover_canary: steps without a PASS: " + ", ".join(missing), file=sys.stderr)
        return 1
    return 0


# -- the run ----------------------------------------------------------------------------------------------------------------

class Poller(threading.Thread):
    """Asks for a frame about once a second while the phone holds the page (a hold lapses after 30 s without a frame or an input of the holder), and keeps what it saw."""

    def __init__(self, get_frame, client_id, period=1.0):
        super().__init__(daemon=True)
        self.get_frame, self.client_id, self.period = get_frame, client_id, period
        self.halt = threading.Event()
        self.lock = threading.Lock()
        self.latest = {"version": 0}
        self.polls = self.not_held = 0
        self.errors = []

    def observe(self, frame):
        """Takes in one frame answer (the poller's own, or one the main thread asked for)."""
        with self.lock:
            self.polls += 1
            self.latest["version"] = frame.get("version", self.latest["version"])
            self.latest["state"] = frame.get("state")
            if not frame.get("unchanged"):
                self.latest["title"], self.latest["url"] = frame.get("title"), frame.get("url")
            if not held_by(frame.get("state"), self.client_id):
                self.not_held += 1

    def snapshot(self):
        with self.lock:
            return dict(self.latest), self.polls, self.not_held, list(self.errors)

    def run(self):
        while not self.halt.wait(self.period):
            try:
                self.observe(self.get_frame(self.latest["version"]))
            except Exception as error:  # a failed poll is counted and reported; the hold's own state says whether it lapsed
                with self.lock:
                    if len(self.errors) < 20:
                        self.errors.append(type(error).__name__)

    def stop(self):
        self.halt.set()
        if self.is_alive():
            self.join(timeout=20)


class Canary:
    def __init__(self, args, out):
        self.args, self.out = args, out
        self.hooks = self.client = self.id = None
        self.poller = None
        self.holding = False
        self.hold_started = None
        self.turn2 = None  # (JSON-RPC id, event cursor) of the second prompt
        self.turn2_log = None  # the TurnLog of the second turn: the hold's part and what follows the release
        self.requests = []  # the agent's requests answered so far (choose_answer's items), in order
        self.nonce = make_nonce()
        self.rows = []

    def row(self, name, result, detail=None):
        row = {"task": name, "harness": self.args.harness, "result": result, "detail": detail, "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        self.rows.append(row)
        self.out.write(json.dumps(row) + "\n")
        self.out.flush()
        print(f"takeover_canary: {name}: {result}", file=sys.stderr)

    def step(self, name, work):
        """Runs `work() -> (result, detail)` as one row; True when the run may go on: PASS, or NOT_PROVEN (kept as that row's own result, so verdict() ends the run with 3, not 1). An exception is an ERROR row (KeyboardInterrupt goes on to the clean-up in main)."""
        try:
            result, detail = work()
        except Exception as error:
            self.row(name, "ERROR", f"{type(error).__name__}: {error}")
            return False
        self.row(name, result, detail)
        return result in ("PASS", "NOT_PROVEN")

    # -- the host's routes --------------------------------------------------------------------------------------------

    def route(self, method, tail, query=None, body=None, timeout=20):
        query = dict(query or {}, client=self.client.client_id)
        return self.client.acall(method, self.client._path(tail, self.id, query), body, timeout=timeout)

    def frame(self, since):
        return self.route("GET", "/browser/frame", {"since": since})

    def fresh_frame(self):
        """A whole frame (since=0), with its version: what the phone looks at before it taps. Also what a holder's lease is renewed by."""
        frame = self.frame(0)
        if self.poller is not None:
            self.poller.observe(frame)
        if frame.get("unchanged"):
            raise RuntimeError("the host answered a frame for since=0 with `unchanged`")
        return frame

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

    def wait_title(self, title, timeout):
        """Whether a frame carries this title within `timeout` seconds: the poller's latest while the page is held, else a frame asked for (a page not open yet is looked at again)."""
        def look():
            if self.poller is not None:
                frame = self.poller.snapshot()[0]
            else:
                try:
                    frame = self.frame(0)
                except ApiError as error:
                    self.last_look = {"error": f"{getattr(error, 'status', None)} {getattr(error, 'code', None)}"}
                    return False
            self.last_look = {"title": frame.get("title"), "url_ends_with_page_html": str(frame.get("url")).endswith("page.html"),
                              "state": (frame.get("state") or {}).get("state"), "version": frame.get("version")}
            return frame.get("title") == title
        return bool(self.wait(look, timeout, step=0.5))

    def drain(self, rpc_id, cursor, seconds, watch=None):
        """(the `response` event with this JSON-RPC id or None, the cursor after the events read): reads the raw events after `cursor` for at most `seconds`."""
        deadline = time.monotonic() + seconds
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return None, cursor
            page = self.client.events(self.id, after=cursor, wait=min(10, max(1, left)))
            for event in page.get("events", []):
                cursor = event["seq"]
                msg = event.get("msg") or {}
                if event.get("kind") == "response" and str(msg.get("id")) == rpc_id:
                    return msg, cursor
                if event.get("kind") == "request":
                    self.answer_request(msg)
                    continue
                if watch is not None:
                    watch(event)

    def answer_request(self, msg):
        """Answers one request the agent asked (a harness asks before it runs a shell command, and the turn waits for the answer; Pi never asks): allow, or decline a form. The first answer wins, so an
        `already_answered` (a 409, acp_suite's reading of it) is not an error. Recorded in self.requests."""
        item, kwargs = choose_answer(msg)
        try:
            self.client.answer(self.id, msg["id"], **kwargs)
        except ApiError as error:
            if getattr(error, "status", None) != 409 or not acp_suite.already_answered(error):
                raise
            item["answer"] = "already_answered"
        self.requests.append(item)

    def request_detail(self, mark):
        """What was asked and answered since the self.requests index `mark`."""
        return count_requests(self.requests[mark:])

    def send(self, text):
        """Sends a prompt; (its JSON-RPC id, the event cursor from before it was sent)."""
        rpc_id = "tk-" + secrets.token_hex(6)
        cursor = self.client.snapshot(self.id).get("head", 0)
        self.client.prompt(self.id, text, rpc_id=rpc_id)
        return rpc_id, cursor

    @staticmethod
    def stop_reason(answer):
        return ((answer or {}).get("result") or {}).get("stopReason")

    def all_events(self):
        """Every event of the task's raw log, page by page from the start."""
        events, after = [], 0
        while True:
            page = self.client.events(self.id, after=after, limit=200)
            if page.get("gap"):
                raise RuntimeError("the event log was trimmed: the hold's events cannot be counted")
            batch = page.get("events", [])
            if not batch:
                return events
            events += batch
            after = batch[-1]["seq"]
            if after >= page.get("head", after):
                return events

    # -- the steps ----------------------------------------------------------------------------------------------------

    def run(self):
        for name, work in (("setup", self.setup), ("session", self.session), ("agent_opens_page", self.agent_opens_page), ("phone_sees_page", self.phone_sees_page),
                           ("phone_takes_page", self.phone_takes_page), ("phone_types", self.phone_types), ("agent_waits", self.agent_waits),
                           ("phone_gives_back", self.phone_gives_back), ("agent_sees_takeover", self.agent_sees_takeover), ("events", self.events)):
            if not self.step(name, work) and name != "events":
                return False
        return True

    def setup(self):
        self.hooks = acp_suite.AdbHooks(self.args.url)
        self.hooks.setup()  # wake the screen, forward the port
        self.hooks.adb("shell", *shlex.split(acp_suite.default_start_intent(False)))  # the job server
        self.client = AcpClient(self.args.url, token_file=self.args.token_file, client_id=secrets.token_urlsafe(18))
        deadline = time.monotonic() + 180
        while True:
            try:
                self.client.health()
                break
            except (ApiError, TimeoutError, OSError) as error:
                if time.monotonic() >= deadline:
                    return "ERROR", f"the job server did not answer /v1/health within 180 s ({type(error).__name__})"
                time.sleep(2)
        return "PASS", {"url": self.args.url, "harness": self.args.harness, "permission_mode": self.args.permission_mode, "termination_handlers": True}

    def session(self):
        harness = self.args.harness
        listing = self.client.harnesses()
        entry = next((h for h in listing.get("harnesses", []) if h.get("name") == harness), None)
        if not entry or not entry.get("available"):
            return "ERROR", f"{harness} is not available: {(entry or {}).get('reason', 'not listed')}"
        config = dict(entry.get("recommended_config") or {})
        if self.args.permission_mode:
            config["mode"] = self.args.permission_mode  # the create's `config.mode` (docs/ACP.md, "config"): the host sets it after session/new, by session/set_mode where the adapter lists modes
        created = self.client.create(harness, title=f"PBA takeover canary {harness}", config=config or None, files={"page.html": PAGE.encode()})
        self.id = created["id"]
        self.client.attach(self.id, name="takeover canary")
        ready = self.wait(lambda: self.state() in ("idle", "failed") and self.state(), 240)
        started = session_record(self.client.snapshot(self.id))  # what the harness started with: the mode, the config options, whether it asks at all
        return ("PASS" if ready == "idle" else "FAIL"), {"harness": harness, "state": ready, "page_bytes": len(PAGE.encode()), "config_sent": config, **started}

    def agent_opens_page(self):
        started, mark = time.monotonic(), len(self.requests)
        log = TurnLog()
        rpc_id, cursor = self.send(TURN_OPEN)
        answer, _ = self.drain(rpc_id, cursor, self.args.timeout, log.watch)
        stop = self.stop_reason(answer)
        error = (answer or {}).get("error")
        framed = stop == "end_turn" and self.wait_title(FIRST_TITLE, 20)
        ok = stop == "end_turn" and framed
        return ("PASS" if ok else "FAIL"), {"seconds": round(time.monotonic() - started, 1), "answered": answer is not None, "stop_reason": stop,
                                           "error": str(error.get("message"))[:200] if isinstance(error, dict) else None, "page_open_with_first_title": framed,
                                           "last_frame": None if framed else getattr(self, "last_look", None), "requests": self.request_detail(mark), **log.detail()}

    def phone_sees_page(self):
        frame = self.frame(0)
        problems = frame_problems(frame)
        raw = jpeg_bytes(frame.get("data"))
        return ("PASS" if not problems else "FAIL"), {"problems": problems, "jpeg_bytes": len(raw) if raw else None, "width": frame.get("width"), "height": frame.get("height"),
                                                     "css_width": frame.get("css_width"), "css_height": frame.get("css_height"), "title": frame.get("title"),
                                                     "url_ends_with_page_html": str(frame.get("url")).endswith("page.html"), "state": (frame.get("state") or {}).get("state"),
                                                     "version": frame.get("version"), "editable": frame.get("editable"), "password": frame.get("password")}

    def phone_takes_page(self):
        reply = self.route("POST", "/browser/hold", body={"name": HOLD_NAME})
        mine = held_by(reply.get("state"), self.client.client_id)
        if mine:
            self.holding, self.hold_started = True, time.monotonic()
            self.poller = Poller(self.frame, self.client.client_id)
            self.poller.start()
        return ("PASS" if mine else "FAIL"), {"state": (reply.get("state") or {}).get("state"), "held_by_this_client": mine, "name": HOLD_NAME}

    def tap(self, css_point):
        """One tap on a fresh frame's version; a 409 stale_frame is looked at again (a fresh frame) and tapped again, up to 3 tries, as a user would. Returns the tries."""
        tries = 0
        while True:
            tries += 1
            frame = self.fresh_frame()
            x, y = tap_fraction(*css_point, *frame_dims(frame))
            try:
                self.route("POST", "/browser/input", body={"type": "tap", "x": x, "y": y, "version": frame["version"]})
                return tries
            except ApiError as error:
                if not stale(error) or tries >= 3:
                    raise
                time.sleep(0.5)

    def phone_types(self):
        started = time.monotonic()
        taps = {"field": self.tap(box_centre(INPUT_BOX))}
        self.route("POST", "/browser/input", body={"type": "text", "text": self.nonce})
        taps["save"] = self.tap(box_centre(SAVE_BOX))
        title = f"saved: {self.nonce}"
        seen = self.wait_title(title, 15)
        return ("PASS" if seen else "FAIL"), {"tries": taps, "typed_characters": len(self.nonce), "nonce": self.nonce, "title_shown": seen, "seconds": round(time.monotonic() - started, 1)}

    def agent_waits(self):
        poller, mark = self.poller, len(self.requests)
        log = self.turn2_log = TurnLog()
        rpc_id, cursor = self.send(TURN_TEXT)
        sent, open_tools, seen_tools, calls = time.monotonic(), set(), set(), []

        def watch(event):
            log.watch(event)
            update = acp_suite.update_of(event)
            if update.get("sessionUpdate") in ("tool_call", "tool_call_update"):
                seen_tools.add(update.get("toolCallId"))
                track_tool(open_tools, update)
                calls.append(update)

        answer, cursor = self.drain(rpc_id, cursor, self.args.hold_seconds, watch)
        self.turn2 = (rpc_id, cursor)
        error = (answer or {}).get("error")
        latest, polls, not_held, errors = poller.snapshot()
        held_now = held_by(latest.get("state"), self.client.client_id)
        ok = answer is None and not_held == 0 and held_now
        gate, evidence = hold_evidence(calls, self.requests[mark:], self.nonce)
        result = gate if ok else "FAIL"
        return result, {"hold_gate": gate, **evidence, "hold_seconds_after_the_prompt": round(time.monotonic() - sent, 1), "turn_ended_during_the_hold": answer is not None, "stop_reason": self.stop_reason(answer),
                                           "error": str(error.get("message"))[:200] if isinstance(error, dict) else None, "polls": polls,
                                           "polls_not_held": not_held, "poll_errors": errors, "still_held": held_now, "tool_calls_seen": len(seen_tools), "tool_call_open_at_the_end": bool(open_tools),
                                           "pba_browser_starts": browser_starts(calls, self.requests[mark:]), "requests": self.request_detail(mark), **log.detail()}

    def phone_gives_back(self):
        self.poller.stop()
        reply = self.route("POST", "/browser/release")
        self.holding = False
        lasted = round(time.monotonic() - self.hold_started, 1)
        after = self.frame(0)
        still = held_by(after.get("state"), self.client.client_id) or held_by(reply.get("state"), self.client.client_id)
        return ("FAIL" if still else "PASS"), {"hold_lasted_seconds": lasted, "state_after": (after.get("state") or {}).get("state")}

    def agent_sees_takeover(self):
        rpc_id, cursor = self.turn2
        started, mark = time.monotonic(), len(self.requests)
        answer, _ = self.drain(rpc_id, cursor, self.args.timeout, self.turn2_log.watch)
        stop = self.stop_reason(answer)
        error = (answer or {}).get("error")
        text = None
        size = 0
        if answer is not None:
            with tempfile.TemporaryDirectory(prefix="takeover-canary-") as scratch:
                archive = pathlib.Path(scratch) / "task.tar"
                size = self.client.files(self.id, archive)
                text = tar_text(archive, "seen.txt")
        matches = check_seen(text, self.nonce)
        return ("PASS" if matches and stop == "end_turn" else "FAIL"), {"seconds_after_the_release": round(time.monotonic() - started, 1), "answered": answer is not None, "stop_reason": stop,
                                                                         "error": str(error.get("message"))[:200] if isinstance(error, dict) else None, "task_tar_bytes": size,
                                                                         "seen_txt_present": text is not None, "seen_txt_is_saved_nonce": matches,
                                                                         "seen_txt": None if text is None else text.strip()[:80], "requests": self.request_detail(mark), **self.turn2_log.detail()}

    def events(self):
        try:
            events = self.all_events()
        except RuntimeError as error:
            return "NOT_PROVEN", str(error)
        ok, detail = check_events(events, self.client.client_id)
        return ("PASS" if ok else "FAIL"), dict(detail, events_read=len(events))

    # -- clean-up -----------------------------------------------------------------------------------------------------

    def cleanup(self):
        """Gives the page back if it is still held, deletes the task this run made by its id and checks that it is gone, then deletes by id whatever else this client made and the host has not
        confirmed deleted. Never a title or a list. Rows: `cleanup`, and `cleanup_sweep` only when the sweep had something to do."""
        try:
            self.let_go()
            if self.client is not None and self.id is not None:
                self.delete_task()
        finally:  # also when the delete above was cut short by Ctrl-C: the ledger still holds the id
            self.sweep()

    def let_go(self):
        """Stops the frame poller and gives the page back (best effort: the delete follows, and a hold lapses by itself)."""
        if self.poller is not None:
            self.poller.stop()
        if self.holding:
            try:
                self.route("POST", "/browser/release")
            except Exception as error:
                self.row("cleanup_release", "FAIL", f"{type(error).__name__}: {error}")
            self.holding = False

    def delete_task(self):
        try:
            self.client.attach(self.id, name="takeover canary")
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
        if self.client is None or not (self.client.made() or self.client.unconfirmed()):
            return
        try:
            outcome = self.client.delete_made()
        except KeyboardInterrupt:
            self.row("cleanup_sweep", "FAIL", {"interrupted": True, "left": self.client.made(), "unconfirmed_creates": self.client.unconfirmed()})
            raise
        self.row("cleanup_sweep", "FAIL" if outcome["left"] else "PASS", outcome)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--output", required=True, help="a NEW JSONL results file")
    parser.add_argument("--harness", default="claude", choices=HARNESSES, help="the harness the agent is (default claude): its listing entry, its recommended config and the session's title are the ones of this harness")
    parser.add_argument("--permission-mode", help="start the task in this mode (the create's config.mode: Vibe's `ask` or `sandboxed`, Claude's `default`), recorded in the setup and session rows; default: the harness's own (Claude: its recommended `default`)")
    parser.add_argument("--url", default="http://127.0.0.1:8766")
    parser.add_argument("--token-file", default="~/.config/phone-based-agent/app/jobserver-token")
    parser.add_argument("--hold-seconds", type=float, default=45, help="how long the phone keeps the page after the agent's second prompt, polling frames (the agent's call must wait meanwhile)")
    parser.add_argument("--timeout", type=float, default=300, help="seconds each of the two agent turns may take")
    parser.add_argument("--keep", action="store_true", help="leave the task on the device (its id is printed): the records can be read before it is deleted")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    path = pathlib.Path(args.output)
    if path.exists():
        print(f"takeover_canary: {path} exists: results go to a new file", file=sys.stderr)
        return 2
    runner_common.install_termination_handlers()  # SIGTERM and SIGHUP raise KeyboardInterrupt, so the clean-up below runs
    interrupted = False
    with open(path, "x") as out:
        canary = Canary(args, out)
        ok = False
        try:
            ok = canary.run()
        except KeyboardInterrupt:  # Ctrl-C, or SIGTERM/SIGHUP turned into one: the task is deleted below, the run is not a result
            ok, interrupted = False, True
            print("takeover_canary: interrupted", file=sys.stderr)
        finally:
            try:
                if args.keep:
                    canary.let_go()
                    print(f"takeover_canary: --keep: the task {canary.id} is left on the device", file=sys.stderr)
                else:
                    canary.cleanup()
            except KeyboardInterrupt:
                interrupted = True
            client = canary.client
            if not args.keep and client is not None and (client.made() or client.unconfirmed()):
                print(f"takeover_canary: a task this run made is still on the device: {', '.join(client.made()) or 'its id is not known (a create without an answer)'}", file=sys.stderr)
    if interrupted:
        return 130
    return verdict(ok, canary.rows)


if __name__ == "__main__":
    sys.exit(main())
