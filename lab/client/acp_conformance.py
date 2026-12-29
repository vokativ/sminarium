#!/usr/bin/env python3
"""acp_conformance: check that a backend serves ACP sessions as docs/ACP.md says, using its test harnesses.

    python3 lab/client/acp_conformance.py --url URL --token-file FILE --output results.jsonl [--only CHECK ...]
                                          [--prefix /vm] [--front-door] [--allow-remote]

The backend must be a disposable test backend: harnesses `test-acp`, `test-acp-resume`, `test-acp-new`, `test-acp-plain`, `test-acp-auth`,
`test-acp-forget` and `test-acp-stuck` run lab/client/tests/fake_acp_agent.py (no model, no quota; docs/ACP.md section 14), `test-shell`
runs jobs. Test mode also shortens the timers and limits (docs/ACP.md section 9.5). BEFORE anything is changed, with or without `--only`,
the run reads GET /v1/acp/harnesses and refuses (exit 2, nothing created or deleted) unless `test-acp` is listed as available and the
timers are the short ones. Every session this run creates carries `acp_conformance` in its title, and the clean-up of an earlier aborted
run deletes only sessions of a `test-acp*` harness with that mark: no other session of the backend is touched. Prints and appends one JSON
line per check (PASS, FAIL or SKIP with a reason). Library use (the workstation tests of both backends):

    ctx = acp_conformance.Context(url, token, restart=callable_or_None)
    results = acp_conformance.run(ctx, only=None, output=None)

`restart` kills and restarts the same server on the same state and port and returns when it answers again; checks
that need it are SKIP without it. `front_door=True` says the url is the phone listener (or its bridge) in front of the
backend, not the backend (the `auth` check and the malformed-query answers differ there). Standard library only. Written
independently of acpclient.py on purpose: this file is the second implementation of the contract's client side.
"""
import argparse
import base64
import http.client
import json
import os
import pathlib
import re
import secrets
import sys
import threading
import time
import urllib.parse

HERE = pathlib.Path(__file__).resolve().parent
FIXTURES = HERE / "tests" / "acp_redaction_fixtures.json"
CHECKS = []
HARNESS = "test-acp"
SESSION_ID = re.compile(r"[0-9a-f]{16}")
CLIENT = "client-" + "a" * 10  # 17 characters: the client id of docs/ACP.md section 3 is 16 to 64
MARK = "acp_conformance"  # the title prefix of every session this suite creates: the only sessions purge() may delete


class NotATestBackend(Exception):
    """The backend does not say it is a disposable test backend: nothing may be created or deleted on it."""


def marked(title=None):
    """A title that carries MARK (at most 120 characters, the host's limit)."""
    return (MARK if not title else f"{MARK} {title}")[:120]


def test_mode_problem(data):
    """Why a GET /v1/acp/harnesses answer is not that of a disposable test backend (the test-acp harness available, the short timers
    of docs/ACP.md 9.5), else None. Reads nothing but the answer."""
    names = {h.get("name"): h for h in (data.get("harnesses") or []) if isinstance(h, dict)}
    if (names.get(HARNESS) or {}).get("available") is not True:
        return f"{HARNESS} is not listed as available: this is not a backend in test mode"
    limits = data.get("limits")
    need = ("live_adapters", "max_sessions", "max_pending", "long_polls", "log_bytes", "max_frame_bytes", "body_bytes",
            "page_bytes", "wait_max", "idle_park", "pending_ttl", "cancel_grace", "stall", "start_timeout", "term_grace")
    if not isinstance(limits, dict) or not all(isinstance(limits.get(k), (int, float)) and not isinstance(limits.get(k), bool) for k in need):
        return "the limits are missing or incomplete"
    if not (limits["idle_park"] <= 3 and limits["pending_ttl"] <= 4 and limits["cancel_grace"] <= 2 and limits["stall"] <= 4
            and limits["start_timeout"] >= 8 and limits["max_sessions"] <= 8 and limits["max_pending"] <= 3
            and limits["log_bytes"] <= 65536 and (1 << 20) <= limits["max_frame_bytes"] <= (2 << 20)):
        return "the server does not run with the short timers and limits of docs/ACP.md 9.5, so it is not a disposable test backend"
    return None


class Skip(Exception):
    pass


def check(function):
    CHECKS.append(function)
    return function


def expect(condition, message, value=None):
    if not condition:
        raise AssertionError(message + ("" if value is None else ": " + json.dumps(value, default=str)[:700]))


class Reply:
    def __init__(self, status, headers, raw):
        self.status, self.headers, self.raw = status, headers, raw
        try:
            self.json = json.loads(raw) if raw else None
        except ValueError:
            self.json = None

    def __repr__(self):
        return f"Reply({self.status}, {self.raw[:200]!r})"


class Http:
    def __init__(self, url, token, prefix="", allow_remote=False):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "http" or not parts.hostname or parts.path not in ("", "/"):
            raise ValueError(f"expected http://host:port, got {url!r}")
        if not allow_remote and parts.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("the token would cross the network in clear text (allow_remote overrides)")
        self.host, self.port, self.prefix, self._token = parts.hostname, parts.port or 80, prefix.rstrip("/"), token

    def call(self, method, path, body=None, headers=None, timeout=30, token=True, raw_body=None):
        connection = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        head = {"Content-Type": "application/json"}
        if token:
            head["Authorization"] = "Bearer " + self._token
        head.update(headers or {})
        data = raw_body if raw_body is not None else (json.dumps(body).encode() if body is not None else None)
        try:
            connection.request(method, self.prefix + path, body=data, headers=head)
            response = connection.getresponse()
            return Reply(response.status, dict(response.getheaders()), response.read())
        finally:
            connection.close()

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.call("POST", path, body, **kw)


class Context:
    def __init__(self, url, token, restart=None, prefix="", allow_remote=False, front_door=False):
        self.http = Http(url, token, prefix, allow_remote)
        self.restart = restart
        # front_door: the url is the phone listener (or the phonelink.py bridge to it, docs/ACP.md section 12), not a backend. The door
        # authenticates the phone by its key and sets the backend's token itself, and answers 404 to a path or query its allow-list
        # does not know. The checks that would otherwise expect the backend's own 401 or 400 for those expect the door's answer.
        self.front_door = front_door
        self.sessions = []
        self.jobs = []
        self._limits = None
        self._harnesses = None

    # --- reading the server -------------------------------------------------------------------------------
    def harnesses(self, refresh=False):
        reply = self.http.get("/v1/acp/harnesses" + ("?refresh=1" if refresh else ""))
        expect(reply.status == 200 and isinstance(reply.json, dict), "GET /v1/acp/harnesses", reply.raw[:300].decode("utf-8", "replace"))
        self._harnesses = reply.json
        return reply.json

    @property
    def limits(self):
        if self._limits is None:
            self._limits = self.harnesses()["limits"]
        return self._limits

    @property
    def backend(self):
        return self.harnesses()["backend"]

    def has_harness(self, name):
        return any(h.get("name") == name and h.get("available") for h in self.harnesses()["harnesses"])

    # --- sessions -----------------------------------------------------------------------------------------
    def create(self, harness=HARNESS, key=None, **body):
        body = dict(body, harness=harness, title=marked(body.get("title")))
        headers = {"Idempotency-Key": key or secrets.token_urlsafe(16)}
        reply = self.http.post("/v1/acp/sessions", body, headers=headers)
        expect(reply.status == 201 and isinstance(reply.json, dict) and SESSION_ID.fullmatch(str(reply.json.get("id"))),
               f"create {harness}: HTTP {reply.status}", reply.raw[:300].decode("utf-8", "replace"))
        self.sessions.append(reply.json["id"])
        return reply.json["id"]

    def snap(self, sid):
        reply = self.http.get(f"/v1/acp/sessions/{sid}")
        expect(reply.status == 200 and isinstance(reply.json, dict), f"snapshot {sid}: HTTP {reply.status}", reply.raw[:300].decode("utf-8", "replace"))
        return reply.json

    def wait_state(self, sid, states, timeout=20):
        states = (states,) if isinstance(states, str) else tuple(states)
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            last = self.snap(sid)
            if last["state"] in states:
                return last
            if last["state"] == "failed" and "failed" not in states:
                raise AssertionError(f"session failed while waiting for {states}: {json.dumps(last.get('error'))}")
            time.sleep(0.1)
        raise AssertionError(f"state {last and last['state']!r} after {timeout} s, wanted {states}")

    def events(self, sid, after=0, wait=0, limit=None, timeout=40):
        query = f"after={after}&wait={wait}" + (f"&limit={limit}" if limit else "")
        reply = self.http.get(f"/v1/acp/sessions/{sid}/events?{query}", timeout=timeout)
        expect(reply.status == 200 and isinstance(reply.json, dict), f"events after={after}: HTTP {reply.status}", reply.raw[:300].decode("utf-8", "replace"))
        return reply.json

    def all_events(self, sid, after=0):
        """Every retained event after `after`, by pages of 50 (also checks that paging is consistent)."""
        out, cursor = [], after
        while True:
            page = self.events(sid, cursor, 0, 50)
            expect(not page["gap"], "unexpected gap", {"after": cursor, "tail": page["tail"]})
            if not page["events"]:
                return out, page
            out.extend(page["events"])
            cursor = page["events"][-1]["seq"]

    def follow(self, sid, pred, after=0, timeout=30):
        """Long-polls from `after` until pred(events_so_far) is true; returns (events, head)."""
        deadline = time.monotonic() + timeout
        got, cursor = [], after
        while True:
            if pred(got):
                return got, cursor
            left = deadline - time.monotonic()
            expect(left > 0, f"condition not met within {timeout} s; last events", [(e["seq"], e["kind"], event_name(e)) for e in got[-8:]])
            page = self.events(sid, cursor, min(2, max(0, int(left))), timeout=40)
            expect(not page["gap"], "unexpected gap while following")
            for event in page["events"]:
                expect(event["seq"] == cursor + 1 or cursor == after, f"seq jumped from {cursor} to {event['seq']}")
                cursor = event["seq"]
                got.append(event)

    def rpc(self, sid, frame, client=CLIENT, expect_status=202):
        reply = self.http.post(f"/v1/acp/sessions/{sid}/rpc?client={client}", frame)
        expect(reply.status == expect_status, f"rpc {frame.get('method', 'response')}: HTTP {reply.status}, wanted {expect_status}",
               reply.raw[:300].decode("utf-8", "replace"))
        return reply

    def attach(self, sid, client=CLIENT, name="conformance"):
        reply = self.http.post(f"/v1/acp/sessions/{sid}/attach", {"client": client, "name": name})
        expect(reply.status == 200, f"attach: HTTP {reply.status}", reply.raw[:300].decode("utf-8", "replace"))
        return reply.json

    def prompt(self, sid, text, rpc_id=None, client=CLIENT, expect_status=202):
        rpc_id = rpc_id or "p" + secrets.token_hex(6)
        frame = {"jsonrpc": "2.0", "id": rpc_id, "method": "session/prompt",
                 "params": {"prompt": [{"type": "text", "text": text}]}}
        self.rpc(sid, frame, client, expect_status)
        return rpc_id

    def turn(self, sid, text, timeout=30, client=CLIENT):
        """Sends a prompt and returns (rpc_id, events of that turn up to and including turn_ended)."""
        head = self.events(sid, 0, 0, 1)["head"]
        rpc_id = self.prompt(sid, text, client=client)
        events, _ = self.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head, timeout=timeout)
        return rpc_id, events

    def delete(self, sid):
        """Takes control first (latest wins), so a session another client controlled can still be deleted."""
        self.http.post(f"/v1/acp/sessions/{sid}/attach", {"client": CLIENT, "name": "cleanup"})
        return self.http.post(f"/v1/acp/sessions/{sid}/delete?client={CLIENT}", {}).status


def event_name(e):
    if e["kind"] == "host":
        return e["event"]["type"]
    msg = e.get("msg") or {}
    if e["kind"] == "update":
        return msg.get("params", {}).get("update", {}).get("sessionUpdate")
    return msg.get("method") or ("id=" + str(msg.get("id")))


def host_type(e):
    return e["event"]["type"] if e.get("kind") == "host" else None


def hosts(events, kind):
    return [e for e in events if host_type(e) == kind]


def updates(events, kind=None):
    out = [e for e in events if e["kind"] == "update"]
    return [e for e in out if kind is None or e["msg"]["params"]["update"]["sessionUpdate"] == kind]


def text_of(events, kind="agent_message_chunk"):
    out = ""
    for e in updates(events, kind):
        content = e["msg"]["params"]["update"].get("content") or {}
        out += content.get("text", "") if isinstance(content, dict) else ""
    return out


def response_of(events, rpc_id):
    found = [e for e in events if e["kind"] == "response" and e["msg"].get("id") == rpc_id]
    return found[0] if found else None


def stop_reason(events, rpc_id):
    r = response_of(events, rpc_id)
    expect(r is not None, "no response event for the prompt", [(e["seq"], e["kind"], event_name(e)) for e in events[-10:]])
    return (r["msg"].get("result") or {}).get("stopReason")


def expect_synthesized(events, rpc_id, cancelled):
    """docs/ACP.md 5.3 rule 3a: a turn the host ended still answers the phone's prompt, once, before turn_ended."""
    found = [e for e in events if e["kind"] == "response" and e["msg"].get("id") == rpc_id]
    expect(len(found) == 1, f"{len(found)} response events for a host-ended prompt (rule 3a wants exactly one)", [event_name(e) for e in events[-8:]])
    msg = found[0]["msg"]
    if cancelled:
        expect((msg.get("result") or {}).get("stopReason") == "cancelled" and msg["result"].get("_meta", {}).get("phoneagent/synthesized") is True,
               "synthesized cancelled result", msg)
    else:
        expect(isinstance(msg.get("error"), dict) and msg["error"].get("code") == -32603 and msg["error"].get("data", {}).get("synthesized") is True
               and isinstance(msg["error"].get("message"), str), "synthesized error response", msg)
    ended = [i for i, e in enumerate(events) if host_type(e) == "turn_ended"]
    expect(ended and events.index(found[0]) < ended[0], "the synthesized response must come before turn_ended")


def fake(**directive):
    return "@fake " + json.dumps(directive)


def pending_option(snapshot, kind_prefix):
    frame = snapshot["pending"][0]["frame"]
    for option in frame["params"]["options"]:
        if option["kind"].startswith(kind_prefix):
            return option["optionId"]
    raise AssertionError(f"no option of kind {kind_prefix}: {json.dumps(frame)[:300]}")


def answer_frame(request_id, result):
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def selected(option_id):
    return {"outcome": {"outcome": "selected", "optionId": option_id}}


# ---------------------------------------------------------------------------------------------------------
@check
def auth(ctx):
    """Every ACP route needs the token: none or a wrong one is 401 with only {error}, never data. Behind a front door (the phone
    listener, docs/ACP.md section 12) the phone's own header is not the credential, so the rule changes: see auth_behind_a_front_door."""
    sid = ctx.create()
    if ctx.front_door:
        return auth_behind_a_front_door(ctx, sid)
    routes = [("GET", "/v1/acp/harnesses"), ("GET", "/v1/acp/sessions"), ("POST", "/v1/acp/sessions"),
              ("GET", f"/v1/acp/sessions/{sid}"), ("GET", f"/v1/acp/sessions/{sid}/events?after=0"),
              ("GET", f"/v1/acp/sessions/{sid}/transcript"), ("GET", f"/v1/acp/sessions/{sid}/files"),
              ("POST", f"/v1/acp/sessions/{sid}/attach"), ("POST", f"/v1/acp/sessions/{sid}/rpc?client=abcdefgh12345678"),
              ("POST", f"/v1/acp/sessions/{sid}/close"), ("POST", f"/v1/acp/sessions/{sid}/delete")]
    for method, path in routes:
        for headers in ({}, {"Authorization": "Bearer wrong-" + "x" * 30}, {"Authorization": "Basic Zm9vOmJhcg=="}):
            reply = ctx.http.call(method, path, {} if method == "POST" else None, headers=headers, token=False)
            expect(reply.status == 401, f"{method} {path.split('?')[0]} with {list(headers) or 'no header'}: HTTP {reply.status}")
            expect(isinstance(reply.json, dict) and set(reply.json) <= {"error", "code"}, "401 body is not just an error", reply.raw[:200].decode("utf-8", "replace"))
            expect(sid.encode() not in reply.raw, "401 body mentions the session")
    expect(ctx.snap(sid)["state"] != "deleted", "a refused delete changed the session")


def auth_behind_a_front_door(ctx, sid):
    """The listener knows a phone by its key and sets the backend's bearer itself, whatever header the phone sent (or none): so no
    header, a wrong one and a foreign scheme are all served like the right one, never 401, with the same data; and a write that
    carries a wrong header is a write that is done. That the backend itself refuses a missing or wrong token is the direct run's
    check; that the phone's header never reaches the backend is what the end-to-end test reads at the backend."""
    variants = ({}, {"Authorization": "Bearer wrong-" + "x" * 30}, {"Authorization": "Basic Zm9vOmJhcg=="})
    reference = ctx.http.get("/v1/acp/harnesses")
    expect(reference.status == 200, "harnesses with the right token", reference.raw[:200].decode("utf-8", "replace"))
    for path in ("/v1/acp/harnesses", "/v1/acp/sessions", f"/v1/acp/sessions/{sid}", f"/v1/acp/sessions/{sid}/events?after=0", f"/v1/acp/sessions/{sid}/transcript"):
        for headers in variants:
            reply = ctx.http.call("GET", path, headers=headers, token=False)
            expect(reply.status == 200, f"GET {path.split('?')[0]} with {list(headers) or 'no header'} behind the front door: HTTP {reply.status}", reply.raw[:200].decode("utf-8", "replace"))
    for headers in variants:
        reply = ctx.http.call("GET", "/v1/acp/harnesses", headers=headers, token=False)
        # Only what is stable: the capability fields of a harness fill in as the adapter probes finish.
        expect((reply.json["backend"], reply.json["limits"], [h["name"] for h in reply.json["harnesses"]])
               == (reference.json["backend"], reference.json["limits"], [h["name"] for h in reference.json["harnesses"]]),
               "the answer depends on the phone's header")
    for headers in variants:
        victim = ctx.create()
        reply = ctx.http.call("POST", f"/v1/acp/sessions/{victim}/delete?client={CLIENT}", {}, headers=headers, token=False)
        expect(reply.status == 200 and isinstance(reply.json, dict) and reply.json.get("id") == victim and reply.json.get("deleted") is True,
               f"delete with {list(headers) or 'no header'} behind the front door: HTTP {reply.status}", reply.raw[:200].decode("utf-8", "replace"))


@check
def harnesses_listed(ctx):
    """The harness list, the limits and the test-mode values the other checks rely on."""
    data = ctx.harnesses()
    expect(data.get("backend") in ("app", "vm"), "backend", data.get("backend"))
    names = {h["name"]: h for h in data["harnesses"]}
    for name in (HARNESS, "test-acp-resume", "test-acp-new", "test-acp-plain", "test-acp-auth", "test-acp-load", "test-acp-full"):
        expect(name in names and names[name]["available"] is True, f"{name} is not listed as available (test mode?)", sorted(names))
    for name in ("codex", "claude", "pi", "agy"):
        expect(name in names, f"real harness {name} is not listed", sorted(names))
    expect("omp" not in names, "omp (Oh My Pi) is paused (D65) and must not be listed", sorted(names))
    for name, h in names.items():
        expect(isinstance(h.get("available"), bool), f"{name}: available is not a boolean")
        if not h["available"]:
            expect(isinstance(h.get("reason"), str) and h["reason"], f"{name}: unavailable without a reason")
    probe = names[HARNESS]
    expect(probe.get("protocol_version") == 1, "protocol_version of test-acp", probe)
    expect(isinstance(probe.get("agent_capabilities"), dict), "agent_capabilities of test-acp", probe)
    limits = data["limits"]
    expect(test_mode_problem(data) is None, "server is not in test mode with the short timers of docs/ACP.md 9.5; the other checks need them", limits)
    expect(limits["wait_max"] == 25 and limits["long_polls"] == 8 and limits["body_bytes"] == 8 << 20, "fixed limits", limits)
    refreshed = ctx.harnesses(refresh=True)
    expect(len(refreshed["harnesses"]) == len(data["harnesses"]), "?refresh=1 changed the list")
    health = ctx.http.get("/v1/health")
    expect(health.status == 200 and isinstance(health.json.get("acp"), dict), "/v1/health has no acp object", health.raw[:300].decode("utf-8", "replace"))
    expect(health.json["acp"].get("enabled") is True and HARNESS in health.json["acp"].get("harnesses", []), "health.acp", health.json["acp"])


@check
def recommended_config_listed(ctx):
    """docs/ACP.md section 4: every harness entry carries `recommended_config` (an object of strings/booleans; {} for the test harnesses).
    The real harnesses recommend the D10 test model of the route the owner tests (Pi never an Anthropic one: D11; Oh My Pi is paused, D65, and is not listed)."""
    listed = ctx.harnesses()
    # App upgraded to Vibe 3.2.9 (mistral-5-0-nano); Linux VM stays on Vibe 3.0.4 (D91 paused, built-in alias mistral-medium-3.5).
    vibe_model = "mistral-medium-3.5" if listed.get("backend") == "vm" else "mistral-5-0-nano"
    expected = {"codex": "gpt-6-luna", "claude": "haiku", "agy": "gemini-3.8-flash", "pi": "openai/gpt-6-luna",
                "vibe": vibe_model}
    for entry in listed["harnesses"]:
        recommended = entry.get("recommended_config")
        expect(isinstance(recommended, dict), f"{entry['name']}: no recommended_config object", entry)
        expect(all(isinstance(k, str) and isinstance(v, (str, bool)) for k, v in recommended.items()), f"{entry['name']}: values", recommended)
        if entry["name"].startswith("test-acp"):
            expect(recommended == {}, f"{entry['name']}: a test harness recommends nothing", recommended)
        # A real harness name that a test server lists without wiring it recommends nothing there; one that is available recommends D10's model.
        if entry["name"] in expected and (recommended or entry.get("available")):
            expect(recommended.get("model") == expected[entry["name"]], f"{entry['name']}: recommended model", recommended)
            if entry["name"] == "pi":
                expect("anthropic" not in recommended["model"] and "claude" not in recommended["model"], "D11: never a Claude route", recommended)


@check
def now_in_replies(ctx):
    """docs/ACP.md section 4: list, snapshot, attach, events and transcript carry the host's clock as `now`."""
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    attached = ctx.attach(sid)
    ctx.turn(sid, "clock")
    routes = (("attach", None), ("list", "/v1/acp/sessions"), ("snapshot", f"/v1/acp/sessions/{sid}"),
              ("events", f"/v1/acp/sessions/{sid}/events?after=0"), ("empty events", f"/v1/acp/sessions/{sid}/events?after={ctx.snap(sid)['head']}"),
              ("transcript", f"/v1/acp/sessions/{sid}/transcript"))
    for name, path in routes:
        before = time.time()
        body = attached if path is None else ctx.http.get(path).json
        after = time.time()
        expect(isinstance(body, dict) and isinstance(body.get("now"), (int, float)) and not isinstance(body.get("now"), bool), f"{name}: no numeric `now`", list(body)[:12] if isinstance(body, dict) else body)
        now = body["now"]
        if path is not None:
            expect(before - 5 <= now <= after + 5, f"{name}: now is {now - after:+.1f} s from this machine's clock")
        stamps = []
        if name == "list":
            stamps = [s["updated"] for s in body["sessions"]]
        elif name in ("snapshot", "attach"):
            stamps = [body["updated"], (body.get("last_turn") or {}).get("ended") or 0]
        elif name in ("events", "transcript"):
            stamps = [e["t"] for e in body["events"]]
        expect(all(s <= now + 0.05 for s in stamps), f"{name}: a host time is later than now", [s for s in stamps if s > now + 0.05][:3])

@check
def create_idempotent(ctx):
    """Creating twice with one Idempotency-Key makes one session; other bodies and bad input are refused."""
    key = secrets.token_urlsafe(16)
    first = ctx.http.post("/v1/acp/sessions", {"harness": HARNESS, "title": marked("one")}, headers={"Idempotency-Key": key})
    expect(first.status == 201 and "id" in first.json, "first create", first.raw)
    ctx.sessions.append(first.json["id"])
    again = ctx.http.post("/v1/acp/sessions", {"harness": HARNESS, "title": marked("one")}, headers={"Idempotency-Key": key})
    expect(again.status == 200 and again.json.get("id") == first.json["id"] and again.json.get("replayed") is True, "replay", again.raw)
    other = ctx.http.post("/v1/acp/sessions", {"harness": HARNESS, "title": marked("two")}, headers={"Idempotency-Key": key})
    expect(other.status == 422, f"other body with the same key: HTTP {other.status}")
    listed = ctx.http.get("/v1/acp/sessions").json["sessions"]
    expect(sum(1 for s in listed if s["id"] == first.json["id"]) == 1, "the session is listed once")
    bad = [({"harness": "no-such-harness"}, 400), ({"harness": "test-shell"}, 400), ({}, 400), ({"harness": HARNESS, "title": "x" * 121}, 400),
           ({"harness": HARNESS, "files": {"../evil": "AAAA"}}, 400), ({"harness": HARNESS, "files": {"a": "!!"}}, 400),
           ({"harness": HARNESS, "config": "mode"}, 400)]
    for body, status in bad:
        reply = ctx.http.post("/v1/acp/sessions", body, headers={"Idempotency-Key": secrets.token_urlsafe(16)})
        expect(reply.status == status, f"create {json.dumps(body)[:60]}: HTTP {reply.status}", reply.raw[:200].decode("utf-8", "replace"))
        expect(isinstance(reply.json, dict) and isinstance(reply.json.get("error"), str), "error body")
    reply = ctx.http.post("/v1/acp/sessions", raw_body=b"{not json")
    expect(reply.status == 400, f"malformed JSON: HTTP {reply.status}")
    reply = ctx.http.get("/v1/acp/sessions/0123456789abcdef")
    expect(reply.status == 404, f"unknown session: HTTP {reply.status}")
    for path in ("/v1/acp/sessions/xyz", "/v1/acp/sessions/0123456789ABCDEF", "/v1/acp/sessions//events", "/v1/acp/nothing"):
        expect(ctx.http.get(path).status == 404, f"GET {path} is not 404")


@check
def prompt_stream_in_order(ctx):
    """One turn: numbered events in order, user frame recorded, updates before the prompt response, state afterwards."""
    sid = ctx.create(title="order")
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    rpc_id, events = ctx.turn(sid, "hello")
    seqs = [e["seq"] for e in events]
    expect(seqs == list(range(seqs[0], seqs[0] + len(seqs))), "seq is not consecutive", seqs)
    times = [e["t"] for e in events]
    expect(all(a <= b + 1e-6 for a, b in zip(times, times[1:])), "t goes backwards")
    expect(all(e["epoch"] >= 1 for e in events), "epoch missing")
    names = [(e["kind"], event_name(e)) for e in events]
    client = [e for e in events if e["kind"] == "client"]
    expect(client and client[0]["msg"]["method"] == "session/prompt" and client[0]["msg"]["id"] == rpc_id and client[0]["client"], "client event", names)
    started = [i for i, e in enumerate(events) if host_type(e) == "turn_started"]
    ended = [i for i, e in enumerate(events) if host_type(e) == "turn_ended"]
    resp = [i for i, e in enumerate(events) if e["kind"] == "response"]
    chunks = [i for i, e in enumerate(events) if e["kind"] == "update"]
    expect(started and ended and resp and chunks, "missing events", names)
    expect(started[0] < chunks[0] and chunks[-1] < resp[0] < ended[0], "order is not started < updates < response < ended", names)
    expect(text_of(events) == "echo: hello" or text_of(events).strip().endswith("hello"), "echo text", text_of(events))
    for e in updates(events):
        expect(e["msg"]["params"]["update"]["_meta"]["phoneagent/seq"] == e["seq"], "update _meta seq is not the event seq", e)
        expect(e["msg"]["jsonrpc"] == "2.0" and e["msg"]["method"] == "session/update", "update frame", e["msg"])
    expect(stop_reason(events, rpc_id) == "end_turn", "stop reason")
    expect(hosts(events, "turn_ended")[0]["event"]["stop_reason"] == "end_turn", "turn_ended stop_reason")
    snap = ctx.wait_state(sid, "idle")
    expect(snap["last_turn"]["stop_reason"] == "end_turn" and snap["turn"] is None and snap["attention"] == "none", "snapshot after turn", snap)
    expect(snap["head"] == events[-1]["seq"] or snap["head"] >= events[-1]["seq"], "head")
    expect(snap["controller"]["client"] == CLIENT, "controller", snap.get("controller"))
    expect(snap["adapter"]["name"] and snap["acp"]["protocol_version"] == 1, "adapter/acp objects", snap)
    first = ctx.events(sid, 0, 0, 5)
    expect(first["events"][0]["kind"] == "host" and first["events"][0]["event"]["type"] == "session_created", "first event is session_created", first["events"][0])


@check
def cursor_resume_exact(ctx):
    """A cursor yields exactly the events after it, whatever the page size; a bad cursor is 400."""
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    for word in ("one", "two", "three"):
        ctx.turn(sid, word)
    whole = ctx.events(sid, 0, 0, 1000)
    allv = whole["events"]
    expect(len(allv) >= 20 and not whole["gap"] and whole["head"] == allv[-1]["seq"], "whole log", {"n": len(allv), "head": whole["head"]})
    paged, _ = ctx.all_events(sid)
    expect(paged == allv, "pages of 50 differ from one page")
    for k in (0, 1, 5, len(allv) - 1, len(allv)):
        cursor = allv[k - 1]["seq"] if k else 0
        expect(ctx.events(sid, cursor, 0, 1000)["events"] == allv[k:], f"after={cursor} is not the suffix")
    small = ctx.events(sid, 0, 0, 3)["events"]
    expect(small == allv[:3], "limit=3")
    again = ctx.events(sid, 0, 0, 1000)["events"]
    expect(again == allv, "the same cursor answered differently the second time (poll must be a pure function of after)")
    head = whole["head"]
    empty = ctx.events(sid, head, 0)
    expect(empty["events"] == [] and empty["gap"] is False and empty["head"] == head, "after=head", empty)
    for bad in (f"after={head + 5}", "after=-1", "after=abc", "after=0&limit=0", "after=0&limit=abc", "after=0&wait=abc", "after=0&wait=-3"):
        reply = ctx.http.get(f"/v1/acp/sessions/{sid}/events?{bad}")
        # A front door (the phone listener) answers 404 itself to a query its allow-list does not know, such as after=-1 or wait=abc.
        refused_at_the_door = ctx.front_door and reply.status == 404 and isinstance(reply.json, dict) and reply.json.get("error") == "not found"
        expect(reply.status == 400 or refused_at_the_door, f"events?{bad}: HTTP {reply.status}")
    expect(ctx.http.get(f"/v1/acp/sessions/{sid}/events?after=0&limit=100000").status in (200, 400), "huge limit")


@check
def long_poll_wakes_and_times_out(ctx):
    """wait holds an empty poll until the time ends (200, no events); an event wakes it quickly."""
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    head = ctx.events(sid, 0, 0)["head"]
    start = time.monotonic()
    page = ctx.events(sid, head, 2)
    took = time.monotonic() - start
    expect(page["events"] == [] and 1.7 <= took <= 4.5, f"empty poll with wait=2 took {took:.1f} s", page)
    expect(page["state"] == "idle" and page["head"] == head, "the empty answer carries state and head", page)
    result = {}

    def poll():
        t0 = time.monotonic()
        result["page"] = ctx.events(sid, head, 10)
        result["took"] = time.monotonic() - t0

    thread = threading.Thread(target=poll)
    thread.start()
    time.sleep(1.0)
    sent = time.monotonic()
    ctx.prompt(sid, "wake")
    thread.join(15)
    expect("page" in result and result["page"]["events"], "the waiting poll did not return events")
    woke = time.monotonic() - sent
    expect(woke < 2.0, f"the poll woke {woke:.1f} s after the event (limit 2 s; contract: within 250 ms)")
    expect(result["page"]["events"][0]["seq"] == head + 1, "first event after the cursor")
    ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head)


@check
def gap_then_transcript(ctx):
    """Over the log cap the oldest turns are trimmed: tail moves, an old cursor gets gap, the transcript fills the hole."""
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    for i in range(6):
        ctx.turn(sid, fake(chunks=220, delay=0.0) , timeout=40)
        if ctx.snap(sid)["tail"] > 1:
            break
    snap = ctx.snap(sid)
    expect(snap["tail"] > 1, "the log was never trimmed (log_bytes too large for this check?)", {"tail": snap["tail"], "head": snap["head"]})
    page = ctx.events(sid, 0, 0)
    expect(page["gap"] is True and page["events"] == [] and page["tail"] == snap["tail"], "gap answer", {k: page[k] for k in ("gap", "tail", "head")})
    expect(ctx.events(sid, page["tail"] - 1, 0)["gap"] is False, "after=tail-1 is not a gap")
    tr = ctx.http.get(f"/v1/acp/sessions/{sid}/transcript")
    expect(tr.status == 200 and tr.json["head"] == snap["head"] and tr.json["events"], "transcript", tr.raw[:200].decode("utf-8", "replace"))
    seqs = [e["seq"] for e in tr.json["events"]]
    expect(seqs == sorted(seqs) and len(set(seqs)) == len(seqs), "transcript is not ascending")
    expect(len(tr.raw) <= 900 * 1024 + 4096, f"transcript page is {len(tr.raw)} bytes")
    nxt = ctx.events(sid, tr.json["head"], 0)
    expect(nxt["gap"] is False and nxt["events"] == [], "continuing after transcript.head")
    ctx.turn(sid, "after the gap")
    expect(ctx.events(sid, tr.json["head"], 0)["events"], "new events after the transcript head")
    more = tr.json.get("more")
    if more:
        older = ctx.http.get(f"/v1/acp/sessions/{sid}/transcript?before={seqs[0]}&limit=5")
        expect(older.status == 200 and older.json["events"] and older.json["events"][-1]["seq"] < seqs[0], "older transcript page")


@check
def transcript_compaction_rules(ctx):
    """docs/ACP.md 5.4: chunks merge, tool updates fold into the tool call, only the last of the state-like updates stays."""
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    directive = fake(chunks=["a", "b", "c"], thought="think", tool={"kind": "read", "title": "Read it", "steps": ["in_progress", "completed"], "content": "tool-out"},
                     plan=["s1", "s2"], usage={"used": 10, "size": 100}, title="Named", config={"mode": "x"})
    rpc_id, live = ctx.turn(sid, directive)
    expect(stop_reason(live, rpc_id) == "end_turn", "turn")
    tr = ctx.http.get(f"/v1/acp/sessions/{sid}/transcript?limit=500").json
    ev = tr["events"]
    msgs = updates(ev, "agent_message_chunk")
    expect(len(msgs) == 1 and text_of(ev) == "abc", "message chunks are not merged", [text_of([m]) for m in msgs])
    folded = msgs[0]["msg"]["params"]["update"]["_meta"].get("phoneagent/folded")
    expect(isinstance(folded, list) and len(folded) == 2 and folded[0] < folded[1] and msgs[0]["seq"] == folded[1], "folded range", folded)
    expect(len(updates(ev, "agent_thought_chunk")) == 1, "thought")
    calls = updates(ev, "tool_call")
    expect(len(calls) == 1 and calls[0]["msg"]["params"]["update"]["status"] == "completed", "tool call is not one completed call", [event_name(e) for e in ev])
    expect(not updates(ev, "tool_call_update"), "tool_call_update left in the transcript")
    expect("tool-out" in json.dumps(calls[0]["msg"]), "tool content lost in the merge")
    plans = updates(ev, "plan")
    expect(len(plans) == 1 and all(p["status"] == "completed" for p in plans[0]["msg"]["params"]["update"]["entries"]), "plan: only the last of the turn stays", len(plans))
    expect(len(updates(ev, "usage_update")) == 1, "usage_update")
    expect(len(updates(ev, "session_info_update")) == 1, "session_info_update")
    expect(any(e["kind"] == "client" for e in ev) and any(host_type(e) == "turn_ended" for e in ev), "client and host events must stay")
    expect([e["seq"] for e in ev] == sorted(e["seq"] for e in ev), "ascending")
    raw_live = len(live)
    expect(len(ev) < raw_live + 6, "the transcript is not smaller than the live log", (len(ev), raw_live))


def permission_turn(ctx, sid, client=CLIENT, **extra):
    directive = fake(permission={"title": "Run it", "options": ["allow_once", "reject_once"],
                                 "then": {"allowed": "WAS-ALLOWED", "rejected": "WAS-REJECTED"}}, **extra)
    head = ctx.events(sid, 0, 0, 1)["head"]
    rpc_id = ctx.prompt(sid, directive, client=client)
    snap = ctx.wait_state(sid, "requires_action")
    return rpc_id, head, snap


@check
def permission_allow(ctx):
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    rpc_id, head, snap = permission_turn(ctx, sid)
    expect(snap["attention"] == "permission" and len(snap["pending"]) == 1, "snapshot while pending", snap["pending"])
    p = snap["pending"][0]
    expect(p["kind"] == "permission" and p["expires"] > p["since"] and p["frame"]["method"] == "session/request_permission", "pending entry", p)
    expect(re.fullmatch(r"a\d+", str(p["request_id"])) and p["frame"]["id"] == p["request_id"], "request id is a<n> and is the frame id", p)
    events, _ = ctx.follow(sid, lambda ev: any(e["kind"] == "request" for e in ev), after=head)
    req = [e for e in events if e["kind"] == "request"][0]
    expect(req["msg"]["id"] == p["request_id"], "request event id", req["msg"])
    option = pending_option(snap, "allow")
    ctx.rpc(sid, answer_frame(p["request_id"], selected(option)))
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head)
    expect("WAS-ALLOWED" in text_of(events) and "WAS-REJECTED" not in text_of(events), "agent did not see the allow", text_of(events))
    expect(stop_reason(events, rpc_id) == "end_turn", "stop reason")
    resolved = hosts(events, "request_resolved")
    expect(len(resolved) == 1 and resolved[0]["event"]["request_id"] == p["request_id"], "request_resolved", resolved)
    after = ctx.wait_state(sid, "idle")
    expect(after["pending"] == [] and after["attention"] == "none", "pending is not cleared", after["pending"])


@check
def permission_reject(ctx):
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    rpc_id, head, snap = permission_turn(ctx, sid)
    p = snap["pending"][0]
    ctx.rpc(sid, answer_frame(p["request_id"], selected(pending_option(snap, "reject"))))
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head)
    expect("WAS-REJECTED" in text_of(events) and "WAS-ALLOWED" not in text_of(events), "agent did not see the reject", text_of(events))


@check
def permission_first_wins(ctx):
    """A wrong option is 400; the first valid answer wins; a second one is 409; an unknown request id is refused."""
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    rpc_id, head, snap = permission_turn(ctx, sid)
    rid = snap["pending"][0]["request_id"]
    reply = ctx.rpc(sid, answer_frame(rid, selected("no-such-option")), expect_status=400)
    expect(reply.json.get("code") == "bad_option", "bad option code", reply.json)
    expect(ctx.snap(sid)["pending"], "a refused answer must leave the request pending")
    reply = ctx.rpc(sid, answer_frame("a9999", selected("x")), expect_status=400)
    option = pending_option(snap, "allow")
    ctx.rpc(sid, answer_frame(rid, selected(option)))
    reply = ctx.rpc(sid, answer_frame(rid, selected(option)), expect_status=409)
    expect(reply.json.get("code") == "already_answered", "second answer code", reply.json)
    ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head)
    expect(len(hosts(ctx.all_events(sid)[0], "request_resolved")) == 1, "exactly one request_resolved")


@check
def permission_survives_reconnect_in_snapshot(ctx):
    """A phone that connects later (no replay of the request event) still sees and can answer the pending request."""
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid, client="client-first00000")
    rpc_id, head, snap = permission_turn(ctx, sid, client="client-first00000")
    rid = snap["pending"][0]["request_id"]
    listed = [s for s in ctx.http.get("/v1/acp/sessions").json["sessions"] if s["id"] == sid][0]
    expect(listed["state"] == "requires_action" and listed["attention"] == "permission", "list shows the attention", listed)
    expect("frame" not in json.dumps(listed.get("pending", [])), "snapshot-lite must not carry request frames")
    ctx.attach(sid, client="client-second0000", name="second phone")
    fresh = ctx.snap(sid)
    expect(fresh["pending"] and fresh["pending"][0]["request_id"] == rid and fresh["pending"][0]["frame"]["params"]["options"], "late snapshot", fresh["pending"])
    ctx.rpc(sid, answer_frame(rid, selected(pending_option(fresh, "allow"))), client="client-second0000")
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head)
    expect("WAS-ALLOWED" in text_of(events), "answered by the second phone")


@check
def permission_cancel_answers_cancelled(ctx):
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    rpc_id, head, snap = permission_turn(ctx, sid)
    ctx.rpc(sid, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": snap["acp"]["session_id"]}})
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head)
    expect(stop_reason(events, rpc_id) == "cancelled", "stop reason after cancel", stop_reason(events, rpc_id))
    expect("WAS-ALLOWED" not in text_of(events), "the cancelled request was treated as allowed")
    after = ctx.wait_state(sid, "idle")
    expect(after["pending"] == [] and after["last_turn"]["stop_reason"] == "cancelled", "snapshot after cancel", after["last_turn"])


@check
def permission_expiry(ctx):
    """An unanswered request expires at pending_ttl: answered cancelled, request_expired recorded, nothing left pending."""
    ttl = ctx.limits["pending_ttl"]
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    rpc_id, head, snap = permission_turn(ctx, sid)
    expires = snap["pending"][0]["expires"]
    expect(abs((expires - snap["pending"][0]["since"]) - ttl) < 1.0, "expires - since is not pending_ttl", (expires, ttl))
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head, timeout=ttl + 15)
    expect(hosts(events, "request_expired"), "no request_expired", [event_name(e) for e in events])
    expect("WAS-ALLOWED" not in text_of(events), "an expired request must never count as allowed")
    expect(ctx.wait_state(sid, ("idle", "parked"))["pending"] == [], "pending after expiry")


@check
def elicitation_roundtrip(ctx):
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    head = ctx.events(sid, 0, 0, 1)["head"]
    rpc_id = ctx.prompt(sid, fake(elicit={"message": "Your name?"}))
    snap = ctx.wait_state(sid, "requires_action")
    p = snap["pending"][0]
    expect(p["kind"] == "elicitation" and snap["attention"] == "elicitation" and p["frame"]["method"] == "elicitation/create", "pending", p)
    ctx.rpc(sid, answer_frame(p["request_id"], {"action": "accept", "content": {"name": "Ada"}}))
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head)
    expect("accept" in text_of(events), "the agent did not see the action", text_of(events))
    expect(stop_reason(events, rpc_id) == "end_turn", "stop reason")
    head = ctx.events(sid, 0, 0, 1)["head"]
    rpc_id = ctx.prompt(sid, fake(elicit={"message": "Again?"}))
    snap = ctx.wait_state(sid, "requires_action")
    ctx.rpc(sid, answer_frame(snap["pending"][0]["request_id"], {"action": "decline"}))
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head)
    expect(stop_reason(events, rpc_id) in ("end_turn", "cancelled"), "stop reason after a declined form", stop_reason(events, rpc_id))


@check
def cancel_mid_turn(ctx):
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    head = ctx.events(sid, 0, 0, 1)["head"]
    rpc_id = ctx.prompt(sid, fake(chunks=60, delay=0.2))
    ctx.follow(sid, lambda ev: len(updates(ev, "agent_message_chunk")) >= 2, after=head)
    started = time.monotonic()
    ctx.rpc(sid, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": ctx.snap(sid)["acp"]["session_id"]}})
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head, timeout=15)
    expect(time.monotonic() - started < 6, "cancel took too long")
    expect(stop_reason(events, rpc_id) == "cancelled", "stop reason", stop_reason(events, rpc_id))
    ended = [i for i, e in enumerate(events) if host_type(e) == "turn_ended"][0]
    expect(not [e for e in events[ended + 1:] if e["kind"] == "update"], "updates after turn_ended")
    expect(len(updates(events, "agent_message_chunk")) < 60, "the turn ran to the end")
    expect(not hosts(events, "cancel_forced"), "a cooperative adapter must not be forced")
    ctx.wait_state(sid, "idle")
    rpc_id, again = ctx.turn(sid, "still works")
    expect(stop_reason(again, rpc_id) == "end_turn", "the session is usable after a cancel")
    ctx.rpc(sid, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": ctx.snap(sid)["acp"]["session_id"]}})  # idle: no-op
    expect(ctx.snap(sid)["state"] == "idle", "cancel while idle changed the state")


@check
def cancel_forced_hang(ctx):
    """An adapter that ignores cancel is stopped after cancel_grace; the session recovers with a new epoch."""
    grace = ctx.limits["cancel_grace"]
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    epoch0 = ctx.snap(sid)["epoch"]
    head = ctx.events(sid, 0, 0, 1)["head"]
    rpc_id = ctx.prompt(sid, fake(chunks=["x"], fault="hang"))
    ctx.follow(sid, lambda ev: any(host_type(e) == "turn_started" for e in ev) and updates(ev), after=head)
    t0 = time.monotonic()
    ctx.rpc(sid, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": ctx.snap(sid)["acp"]["session_id"]}})
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head, timeout=grace + 15)
    took = time.monotonic() - t0
    expect(hosts(events, "cancel_forced"), "no cancel_forced", [event_name(e) for e in events])
    expect(grace - 0.5 <= took <= grace + 8, f"forced after {took:.1f} s (cancel_grace {grace})")
    expect(hosts(events, "turn_ended")[0]["event"]["stop_reason"] == "cancelled", "stop reason", hosts(events, "turn_ended"))
    expect_synthesized(events, rpc_id, cancelled=True)
    snap = ctx.wait_state(sid, ("parked", "idle"))
    rpc_id, again = ctx.turn(sid, "after the force")
    expect(stop_reason(again, rpc_id) == "end_turn", "the session did not recover")
    expect(ctx.snap(sid)["epoch"] > epoch0, "a new adapter must be a new epoch")


@check
def stall_escalation(ctx):
    """A turn with no adapter output for `stall` seconds is cancelled, then forced."""
    stall, grace = ctx.limits["stall"], ctx.limits["cancel_grace"]
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    head = ctx.events(sid, 0, 0, 1)["head"]
    t0 = time.monotonic()
    rpc_id = ctx.prompt(sid, fake(fault="hang"))
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head, timeout=stall + grace + 20)
    took = time.monotonic() - t0
    expect(hosts(events, "stalled"), "no stalled event", [event_name(e) for e in events])
    expect(took >= stall - 0.5, f"declared stalled after only {took:.1f} s (stall {stall})")
    expect(hosts(events, "turn_ended")[0]["event"]["stop_reason"] == "adapter_stalled", "stop reason", hosts(events, "turn_ended"))
    expect_synthesized(events, rpc_id, cancelled=False)
    ctx.wait_state(sid, ("parked", "idle"))
    # a pending request is not a stall: the agent waits for the human (only provable while the request cannot expire)
    ttl = ctx.limits["pending_ttl"]
    rpc_id, head, snap = permission_turn(ctx, sid)
    pause = stall + 0.7
    if pause < ttl - 0.8:
        time.sleep(pause)
        expect(ctx.snap(sid)["state"] == "requires_action", "a pending request was treated as a stall")
        expect(not hosts(ctx.events(sid, head, 0, 1000)["events"], "stalled"), "stalled recorded while a request was pending")
    ctx.rpc(sid, answer_frame(snap["pending"][0]["request_id"], selected(pending_option(snap, "allow"))))
    ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head)


@check
def set_mode_and_config(ctx):
    sid = ctx.create(config={})
    snap = ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    modes = snap.get("modes") or {}
    expect(modes.get("availableModes") and modes.get("currentModeId"), "modes in the snapshot", modes)
    other = [m["id"] for m in modes["availableModes"] if m["id"] != modes["currentModeId"]]
    expect(other, "no second mode to switch to")
    head = ctx.events(sid, 0, 0, 1)["head"]
    rid = "m" + secrets.token_hex(4)
    ctx.rpc(sid, {"jsonrpc": "2.0", "id": rid, "method": "session/set_mode", "params": {"sessionId": snap["acp"]["session_id"], "modeId": other[0]}})
    events, _ = ctx.follow(sid, lambda ev: response_of(ev, rid) is not None, after=head)
    expect("error" not in response_of(events, rid)["msg"], "set_mode failed", response_of(events, rid)["msg"])
    expect(ctx.snap(sid)["modes"]["currentModeId"] == other[0], "snapshot did not follow set_mode")
    options = ctx.snap(sid).get("config_options") or []
    selects = [o for o in options if o.get("type", "select") == "select" and o.get("options")]
    expect(selects, "no select config option", options)
    opt = selects[0]
    values = [v["value"] for v in (opt["options"] if isinstance(opt["options"][0], dict) and "value" in opt["options"][0] else [x for g in opt["options"] for x in g.get("options", [])])]
    new = [v for v in values if v != opt["currentValue"]]
    expect(new, "no second value", opt)
    rid = "c" + secrets.token_hex(4)
    ctx.rpc(sid, {"jsonrpc": "2.0", "id": rid, "method": "session/set_config_option",
                  "params": {"sessionId": snap["acp"]["session_id"], "configId": opt["id"], "value": new[0]}})
    events, _ = ctx.follow(sid, lambda ev: response_of(ev, rid) is not None, after=head)
    expect("error" not in response_of(events, rid)["msg"], "set_config_option failed", response_of(events, rid)["msg"])
    current = [o for o in ctx.snap(sid)["config_options"] if o["id"] == opt["id"]][0]["currentValue"]
    expect(current == new[0], "snapshot did not follow set_config_option", current)
    rid = "c" + secrets.token_hex(4)
    ctx.rpc(sid, {"jsonrpc": "2.0", "id": rid, "method": "session/set_config_option",
                  "params": {"sessionId": snap["acp"]["session_id"], "configId": "no-such-option", "value": "x"}})
    events, _ = ctx.follow(sid, lambda ev: response_of(ev, rid) is not None, after=head)
    expect("error" in response_of(events, rid)["msg"], "the adapter's error must be relayed in the response event")
    sid2 = ctx.create(config={"mode": other[0]})
    ctx.wait_state(sid2, "idle")
    expect(ctx.snap(sid2)["modes"]["currentModeId"] == other[0], "config.mode at create was not applied")
    sid3 = ctx.create(config={"no-such-option": "x"})
    ctx.wait_state(sid3, "idle")
    expect(hosts(ctx.all_events(sid3)[0], "config_failed"), "a refused create config must record config_failed and not fail the session")
    plain = ctx.create("test-acp-plain")
    ctx.wait_state(plain, "idle")
    ctx.attach(plain)
    reply = ctx.rpc(plain, {"jsonrpc": "2.0", "id": "x1", "method": "session/set_mode", "params": {"sessionId": "x", "modeId": "a"}}, expect_status=400)
    expect(reply.json.get("code") == "unsupported", "set_mode on an adapter without modes", reply.json)


@check
def controller_latest_wins(ctx):
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    a, b = "client-AAAAAAAAAA", "client-BBBBBBBBBB"
    expect(ctx.attach(sid, a, "A")["controller"]["client"] == a, "attach A")
    reply = ctx.http.post(f"/v1/acp/sessions/{sid}/rpc?client={b}", {"jsonrpc": "2.0", "id": "b1", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}]}})
    expect(reply.status == 409 and reply.json.get("code") == "not_controller" and reply.json["controller"]["client"] == a, "B is refused while A controls", reply.raw)
    for route in ("close", "delete"):
        r = ctx.http.post(f"/v1/acp/sessions/{sid}/{route}?client={b}", {})
        expect(r.status == 409, f"{route} by a non-controller: HTTP {r.status}")
    expect(ctx.snap(sid)["id"] == sid, "the refused delete deleted the session")
    expect(ctx.attach(sid, b, "B")["controller"]["client"] == b, "attach B takes over")
    r = ctx.http.post(f"/v1/acp/sessions/{sid}/rpc?client={a}", {"jsonrpc": "2.0", "id": "a1", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}]}})
    expect(r.status == 409, "A is refused after B took over")
    rpc_id, events = ctx.turn(sid, "from B", client=b)
    expect(stop_reason(events, rpc_id) == "end_turn", "B can prompt")
    changes = hosts(ctx.all_events(sid)[0], "controller_changed")
    expect([c["event"]["client"] for c in changes][-2:] == [a, b], "controller_changed events", changes)
    expect(ctx.http.get(f"/v1/acp/sessions/{sid}").status == 200, "reads need no client")
    bad = ctx.http.post(f"/v1/acp/sessions/{sid}/attach", {"client": "short"})
    expect(bad.status == 400, "client id shorter than 16 chars must be refused")
    bad = ctx.http.post(f"/v1/acp/sessions/{sid}/attach", {"client": "has space has space"})
    expect(bad.status == 400, "client id with a space must be refused")


def prompt_frame(rpc_id, text):
    return {"jsonrpc": "2.0", "id": rpc_id, "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": text}]}}


def started_turn(ctx, sid, directive, client=CLIENT):
    """A session that is idle and attached, with a turn running; returns (rpc_id, head before the turn)."""
    ctx.wait_state(sid, "idle")
    ctx.attach(sid, client)
    head = ctx.events(sid, 0, 0, 1)["head"]
    rpc_id = ctx.prompt(sid, directive, client=client)
    ctx.wait_state(sid, ("running", "requires_action"))
    return rpc_id, head


def queue_prompt(ctx, sid, text, client=CLIENT):
    """A prompt while a turn runs (docs/ACP.md 6.4): returns (rpc_id, the 202 body)."""
    rpc_id = "q" + secrets.token_hex(5)
    reply = ctx.rpc(sid, prompt_frame(rpc_id, text), client)
    return rpc_id, reply.json


def dropped(events, rpc_id):
    """(the synthesized response, the host queue_dropped event) of a queued prompt that was never sent; exactly one of each."""
    found = [e for e in events if e["kind"] == "response" and e["msg"].get("id") == rpc_id]
    expect(len(found) == 1, f"{len(found)} response events for a dropped queued prompt (exactly one is the rule)", [event_name(e) for e in events[-10:]])
    result = found[0]["msg"].get("result") or {}
    expect(result.get("stopReason") == "cancelled" and result.get("_meta", {}).get("phoneagent/synthesized") is True,
           "the response of a dropped queued prompt is a synthesized cancelled result", found[0]["msg"])
    marks = [e for e in hosts(events, "queue_dropped") if e["event"].get("request_id") == rpc_id]
    expect(len(marks) == 1, f"{len(marks)} queue_dropped events for one dropped prompt", [event_name(e) for e in events[-10:]])
    expect(result["_meta"].get("phoneagent/queue_dropped") == marks[0]["event"].get("why"), "the response and the host event must give the same reason", (result, marks[0]["event"]))
    expect(not [e for e in hosts(events, "turn_started") if e["event"].get("request_id") == rpc_id], "a dropped prompt must never start a turn")
    return found[0], marks[0]


@check
def send_next_queue_in_order(ctx):
    """docs/ACP.md 6.4 (replaces the old 409 turn_active): a prompt during a turn is accepted, recorded queued:true and sent only after the
    turn before it ended; the adapter never sees two at once (the fake answers -32603 to a second prompt during a turn)."""
    sid = ctx.create()
    first, head = started_turn(ctx, sid, fake(chunks=6, delay=0.2))
    second, body = queue_prompt(ctx, sid, "queued second")
    expect(body.get("accepted") is True and body.get("queued") is True and body.get("position") == 1, "202 body of a queued prompt", body)
    third, body = queue_prompt(ctx, sid, "queued third")
    expect(body.get("queued") is True and body.get("position") == 2, "position of the second queued prompt", body)
    snap = ctx.snap(sid)
    expect([q.get("request_id") for q in snap["send_next"]] == [second, third], "snapshot send_next", snap.get("send_next"))
    expect(ctx.limits.get("send_next_max", 8) >= 2, "limits.send_next_max", ctx.limits)
    again = ctx.rpc(sid, prompt_frame(second, "queued second"))
    expect(again.json.get("replayed") is True, "the same id and body again must be a replay", again.json)
    events, _ = ctx.follow(sid, lambda ev: len(hosts(ev, "turn_ended")) >= 3, after=head, timeout=40)
    flagged = [e for e in events if e["kind"] == "client" and e["msg"].get("id") in (second, third)]
    expect(len(flagged) == 2 and all(e.get("queued") is True for e in flagged), "the queued prompts must be recorded as client events with queued:true", [(e["seq"], e.get("queued")) for e in flagged])
    expect(not [e for e in events if e["kind"] == "client" and e["msg"].get("id") == first and e.get("queued")], "a prompt that found no turn must not be marked queued")
    order = [(host_type(e), e["event"].get("request_id"), bool(e["event"].get("from_queue"))) for e in events if host_type(e) in ("turn_started", "turn_ended")]
    expect(order == [("turn_started", first, False), ("turn_ended", first, False), ("turn_started", second, True), ("turn_ended", second, False),
                     ("turn_started", third, True), ("turn_ended", third, False)],
           "turns must run one after the other, the queued ones from the queue", order)
    ended = [e["seq"] for e in hosts(events, "turn_ended")]
    for rid, text in ((second, "queued second"), (third, "queued third")):
        expect(stop_reason(events, rid) == "end_turn", f"the queued prompt {text!r} was not answered end_turn")
        chunks = [e for e in updates(events, "agent_message_chunk") if text in json.dumps(e["msg"])]
        expect(chunks and all(e["seq"] > ended[0] for e in chunks), f"{text!r} was answered before the turn before it ended", [e["seq"] for e in chunks])
    expect(stop_reason(events, first) == "end_turn", "the running turn was disturbed")
    snap = ctx.wait_state(sid, "idle")
    expect(snap["send_next"] == [], "send_next after the queue ran", snap["send_next"])
    rpc_id, later = ctx.turn(sid, "after the queue")
    expect(stop_reason(later, rpc_id) == "end_turn" and not [e for e in later if e["kind"] == "client" and e.get("queued")], "a prompt to an idle session is not queued")


@check
def send_next_bound(ctx):
    """docs/ACP.md 6.4: at most limits.send_next_max wait; one more is 409 queue_full and is not recorded."""
    limit = ctx.limits.get("send_next_max", 8)
    expect(isinstance(limit, int) and 1 <= limit <= 64, "limits.send_next_max", limit)
    sid = ctx.create()
    first, head = started_turn(ctx, sid, fake(fault="hang_cancelable"))
    for n in range(limit):
        rid, body = queue_prompt(ctx, sid, f"waits {n}")
        expect(body.get("queued") is True and body.get("position") == n + 1, f"position of queued prompt {n}", body)
    reply = ctx.rpc(sid, prompt_frame("overflow", "one too many"), expect_status=409)
    expect(reply.json.get("code") == "queue_full", "code of a full queue", reply.json)
    snap = ctx.snap(sid)
    expect(len(snap["send_next"]) == limit, "send_next length", len(snap["send_next"]))
    expect(not [e for e in ctx.all_events(sid)[0] if e["kind"] == "client" and e["msg"].get("id") == "overflow"], "a refused prompt must not be recorded")


@check
def send_next_cancel_drops(ctx):
    """docs/ACP.md 6.4: Stop means stop. session/cancel cancels the running turn and everything queued behind it, each queued prompt answered once."""
    sid = ctx.create()
    first, head = started_turn(ctx, sid, fake(fault="hang_cancelable"))
    ids = [queue_prompt(ctx, sid, f"behind {n}")[0] for n in range(3)]
    ctx.rpc(sid, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": ctx.snap(sid)["acp"]["session_id"]}})
    events, _ = ctx.follow(sid, lambda ev: len(hosts(ev, "queue_dropped")) >= 3 and hosts(ev, "turn_ended"), after=head, timeout=20)
    expect(stop_reason(events, first) == "cancelled", "the running turn", stop_reason(events, first))
    for rid in ids:
        response, mark = dropped(events, rid)
        expect(mark["event"].get("why") == "cancelled", "why of a prompt dropped by session/cancel", mark["event"])
    expect([e["event"]["request_id"] for e in hosts(events, "queue_dropped")] == ids, "queue_dropped events in queue order", [e["event"] for e in hosts(events, "queue_dropped")])
    snap = ctx.wait_state(sid, "idle")
    expect(snap["send_next"] == [], "send_next after a cancel", snap["send_next"])
    first, head = started_turn(ctx, sid, fake(fault="hang_cancelable"))  # a close drops the queue as well
    rid = queue_prompt(ctx, sid, "behind the close")[0]
    ctx.http.post(f"/v1/acp/sessions/{sid}/close?client={CLIENT}", {})
    events, _ = ctx.follow(sid, lambda ev: hosts(ev, "queue_dropped") and hosts(ev, "turn_ended"), after=head, timeout=30)
    response, mark = dropped(events, rid)
    expect(mark["event"].get("why") == "closed", "why of a prompt dropped by close", mark["event"])


@check
def send_next_dequeue(ctx):
    """docs/ACP.md 6.4: _phoneagent/dequeue removes one queued prompt; the others still run."""
    sid = ctx.create()
    first, head = started_turn(ctx, sid, fake(chunks=8, delay=0.2))
    gone, _ = queue_prompt(ctx, sid, "dequeue me")
    kept, _ = queue_prompt(ctx, sid, "keep me")
    reply = ctx.rpc(sid, {"jsonrpc": "2.0", "method": "_phoneagent/dequeue", "params": {"requestId": gone}})
    expect(reply.json.get("removed") is True, "dequeue of a queued prompt", reply.json)
    reply = ctx.rpc(sid, {"jsonrpc": "2.0", "method": "_phoneagent/dequeue", "params": {"requestId": "no-such-prompt"}})
    expect(reply.json.get("removed") is False and reply.json.get("accepted") is True, "dequeue of an unknown id changes nothing", reply.json)
    events, _ = ctx.follow(sid, lambda ev: len(hosts(ev, "turn_ended")) >= 2, after=head, timeout=30)
    response, mark = dropped(events, gone)
    expect(mark["event"].get("why") == "dequeued", "why of a dequeued prompt", mark["event"])
    expect(stop_reason(events, kept) == "end_turn" and "echo: keep me" in text_of(events) and "dequeue me" not in text_of(events), "the other queued prompt must run, the removed one never")
    expect(ctx.wait_state(sid, "idle")["send_next"] == [], "send_next at the end")
    late = ctx.rpc(sid, {"jsonrpc": "2.0", "method": "_phoneagent/dequeue", "params": {"requestId": kept}})
    expect(late.json.get("removed") is False, "a prompt that was sent cannot be dequeued", late.json)


@check
def send_next_dropped_after_failed_turn(ctx):
    """docs/ACP.md 6.4: a queued prompt follows only a normal end. The adapter ends the turn `cancelled` by itself: the queue is dropped, why turn_ended."""
    sid = ctx.create()
    first, head = started_turn(ctx, sid, fake(chunks=5, delay=0.2, stop="cancelled"))
    behind, _ = queue_prompt(ctx, sid, "never sent")
    events, _ = ctx.follow(sid, lambda ev: hosts(ev, "queue_dropped") and hosts(ev, "turn_ended"), after=head, timeout=30)
    response, mark = dropped(events, behind)
    expect(mark["event"].get("why") == "turn_ended" and mark["event"].get("stop_reason") == "cancelled", "why and stop_reason", mark["event"])
    expect("never sent" not in text_of(events), "a dropped prompt reached the agent")
    snap = ctx.wait_state(sid, "idle")
    expect(snap["send_next"] == [], "send_next", snap["send_next"])
    rpc_id, again = ctx.turn(sid, "the session goes on")
    expect(stop_reason(again, rpc_id) == "end_turn", "the session is usable after a dropped queue")


@check
def send_next_restart_drops(ctx):
    """docs/ACP.md 6.4 (choice of 2 November 2026): a host restart drops the queue visibly, once per prompt."""
    if ctx.restart is None:
        raise Skip("no restart hook")
    sid = ctx.create()
    first, head = started_turn(ctx, sid, fake(fault="hang_cancelable"))
    behind, _ = queue_prompt(ctx, sid, "behind a turn the host loses")
    ctx.restart()
    snap = ctx.wait_state(sid, ("parked", "idle"), timeout=30)
    expect(snap["send_next"] == [], "send_next after the restart", snap["send_next"])
    events = ctx.all_events(sid)[0]
    response, mark = dropped(events, behind)
    expect(mark["event"].get("why") == "host_restarted", "why of a prompt dropped by a restart", mark["event"])
    expect(hosts(events, "host_restarted"), "host_restarted")
    rpc_id, again = ctx.turn(sid, "after the restart", timeout=40)
    expect(stop_reason(again, rpc_id) == "end_turn" and "behind a turn" not in text_of(again), "the session revives and the dropped prompt stays dropped")


def steering_frame(rpc_id, text, meta=None):
    params = {"prompt": [{"type": "text", "text": text}]}
    if meta is not None:
        params["_meta"] = meta
    return {"jsonrpc": "2.0", "id": rpc_id, "method": "_session/steering", "params": params}


@check
def steering_injected(ctx):
    """docs/ACP.md 6.5 on harness test-acp-full: the message joins the running turn; the broker adds idleBehavior promptRequired."""
    sid = ctx.create("test-acp-full")
    snap = ctx.wait_state(sid, "idle")
    expect(snap["acp"].get("steering") is True, "acp.steering of an adapter that announces _meta.steering.supported", snap["acp"])
    first, head = started_turn(ctx, sid, fake(chunks=20, delay=0.2))
    rid = "s" + secrets.token_hex(4)
    ctx.rpc(sid, steering_frame(rid, "turn left", {"steering": {"idleBehavior": "none", "queue": "followUp"}}))
    events, _ = ctx.follow(sid, lambda ev: response_of(ev, rid) is not None and "steered: turn left" in text_of(ev), after=head, timeout=20)
    expect((response_of(events, rid)["msg"].get("result") or {}).get("outcome") == "injected", "outcome", response_of(events, rid)["msg"])
    said = text_of(events)
    expect('"idleBehavior": "promptRequired"' in said, "the broker must add idleBehavior promptRequired (and overwrite the phone's)", said)
    expect('"queue": "followUp"' in said, "the phone's steering.queue must be passed on", said)
    expect([e for e in events if e["kind"] == "client" and e["msg"].get("method") == "_session/steering" and e["msg"].get("id") == rid], "the steering frame must be a client event")
    ctx.rpc(sid, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": snap["acp"]["session_id"]}})
    ctx.follow(sid, lambda ev: response_of(ev, first) is not None, after=head, timeout=15)
    expect(not [e for e in ctx.all_events(sid)[0] if host_type(e) == "turn_started" and e["event"].get("from_queue")], "steering must not queue or start a turn")


@check
def steering_refused(ctx):
    """docs/ACP.md 6.5: the checks and their order: unsupported, bad_request / unsupported_content, not_running."""
    plain = ctx.create()
    snap = ctx.wait_state(plain, "idle")
    ctx.attach(plain)
    expect(snap["acp"].get("steering") is False, "acp.steering of an adapter that does not announce it", snap["acp"])
    reply = ctx.rpc(plain, steering_frame("s1", "x"), expect_status=400)
    expect(reply.json.get("code") == "unsupported", "steering on an adapter without it", reply.json)
    sid = ctx.create("test-acp-full")
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    reply = ctx.rpc(sid, {"jsonrpc": "2.0", "id": "s2", "method": "_session/steering", "params": {"prompt": []}}, expect_status=400)
    expect(reply.json.get("code") == "bad_request", "an empty steering prompt", reply.json)
    reply = ctx.rpc(sid, {"jsonrpc": "2.0", "id": "s3", "method": "_session/steering", "params": {"prompt": [{"type": "audio", "data": "AA==", "mimeType": "audio/wav"}]}}, expect_status=400)
    expect(reply.json.get("code") == "unsupported_content", "audio the adapter does not take", reply.json)
    reply = ctx.rpc(sid, steering_frame("s4", "nobody is running"), expect_status=409)
    expect(reply.json.get("code") == "not_running", "steering without a running turn", reply.json)
    expect(not [e for e in ctx.all_events(sid)[0] if e["kind"] == "client" and e["msg"].get("method") == "_session/steering"], "a refused steering frame must not be recorded")


@check
def terminal_chunks_append_in_transcript(ctx):
    """docs/ACP.md 5.4 rule 2: command output chunks in _meta are appended, not replaced; live and transcript show the same output."""
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    rpc_id, live = ctx.turn(sid, fake(terminal_output={"chunks": ["he", "llo ", "world"], "exit": 0}))
    expect(stop_reason(live, rpc_id) == "end_turn", "turn")

    def pieces(events, key):
        out = []
        for e in updates(events, "tool_call_update") + updates(events, "tool_call"):
            meta = (e["msg"]["params"]["update"].get("_meta") or {}).get(key)
            if isinstance(meta, dict):
                out.append(meta["data"])
        return out

    expect(pieces(live, "terminal_output_delta") == ["he", "llo ", "world"], "the live log must carry every chunk as its own update", pieces(live, "terminal_output_delta"))
    rpc_id, more = ctx.turn(sid, fake(terminal_output={"chunks": ["x", "y"], "key": "terminal_output", "terminal_id": "t2"}))
    transcript = ctx.http.get(f"/v1/acp/sessions/{sid}/transcript?limit=500").json["events"]
    calls = updates(transcript, "tool_call")
    expect(len(calls) == 2 and not updates(transcript, "tool_call_update"), "one tool_call per command in the transcript", [event_name(e) for e in transcript])
    first = calls[0]["msg"]["params"]["update"]["_meta"]
    expect(first["terminal_output_delta"]["data"] == "hello world" and first["terminal_output_delta"]["terminal_id"] == "t1", "appended output of the first command", first)
    expect((first.get("terminal_exit") or {}).get("exit_code") == 0, "terminal_exit must survive the merge", first)
    expect("terminal_info" in first, "terminal_info must survive the merge", first)
    second = calls[1]["msg"]["params"]["update"]["_meta"]
    expect(second["terminal_output"]["data"] == "xy" and second["terminal_output"]["terminal_id"] == "t2", "appended output under the key it came with", second)
    expect("".join(pieces(live, "terminal_output_delta")) == first["terminal_output_delta"]["data"], "live and transcript must show the same output")


@check
def rpc_id_reuse(ctx):
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    head = ctx.events(sid, 0, 0, 1)["head"]
    rid = "dup-" + secrets.token_hex(4)
    frame = {"jsonrpc": "2.0", "id": rid, "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "once"}]}}
    first = ctx.rpc(sid, frame)
    again = ctx.rpc(sid, frame)
    expect(again.json.get("replayed") is True and again.json.get("seq") == first.json.get("seq"), "replayed answer", again.json)
    other = dict(frame, params={"prompt": [{"type": "text", "text": "different"}]})
    reply = ctx.rpc(sid, other, expect_status=422)
    expect(reply.json.get("code") == "id_reused", "id_reused code", reply.json)
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head)
    time.sleep(0.5)
    all_events = ctx.events(sid, head, 0, 1000)["events"]
    expect(len(hosts(all_events, "turn_started")) == 1 and len([e for e in all_events if e["kind"] == "client"]) == 1, "the prompt ran twice or was recorded twice")
    ctx.wait_state(sid, "idle")
    again = ctx.rpc(sid, frame)
    expect(again.json.get("replayed") is True, "a replay after the turn ended must still be a replay")
    expect(len(hosts(ctx.events(sid, head, 0, 1000)["events"], "turn_started")) == 1, "a late replay started a second turn")


@check
def unsupported_content_and_methods(ctx):
    sid = ctx.create()
    snap = ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    caps = (snap["acp"]["agent_capabilities"] or {}).get("promptCapabilities") or {}
    def p(blocks, rid="u" + secrets.token_hex(3)):
        return {"jsonrpc": "2.0", "id": rid, "method": "session/prompt", "params": {"prompt": blocks}}
    r = ctx.rpc(sid, p([]), expect_status=400)
    expect(r.json.get("code") in ("bad_request", "unsupported_content"), "empty prompt", r.json)
    if not caps.get("audio"):
        r = ctx.rpc(sid, p([{"type": "audio", "data": "AAAA", "mimeType": "audio/wav"}]), expect_status=400)
        expect(r.json.get("code") == "unsupported_content", "audio when not advertised", r.json)
    plain = ctx.create("test-acp-plain")
    ctx.wait_state(plain, "idle")
    ctx.attach(plain)
    r = ctx.rpc(plain, p([{"type": "image", "data": "AAAA", "mimeType": "image/png"}]), expect_status=400)
    expect(r.json.get("code") == "unsupported_content", "image on an adapter without image", r.json)
    rpc_id, events = ctx.turn(sid, "text still works")
    expect(stop_reason(events, rpc_id) == "end_turn", "text prompt")
    head = ctx.events(sid, 0, 0, 1)["head"]
    r = ctx.rpc(sid, p([{"type": "resource_link", "uri": "file:///tmp/x", "name": "x"}]), expect_status=202)
    ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head, timeout=20)
    for method in ("session/new", "session/load", "session/list", "session/fork", "fs/read_text_file", "authenticate", "terminal/create", "no/such", "$/cancel_request"):
        r = ctx.rpc(sid, {"jsonrpc": "2.0", "id": "x" + secrets.token_hex(3), "method": method, "params": {}}, expect_status=400)
        expect(r.json.get("code") == "unsupported_method", f"{method} code", r.json)
    for bad in ({"id": "z", "method": "session/prompt"}, {"jsonrpc": "1.0", "id": "z", "method": "session/prompt", "params": {}}, [1], "text", {"jsonrpc": "2.0", "id": {"a": 1}, "method": "session/prompt", "params": {}}):
        r = ctx.http.post(f"/v1/acp/sessions/{sid}/rpc?client={CLIENT}", bad)
        expect(r.status == 400, f"malformed frame {json.dumps(bad)[:50]}: HTTP {r.status}")
    r = ctx.http.post(f"/v1/acp/sessions/{sid}/rpc", p([{"type": "text", "text": "x"}]))
    expect(r.status in (400, 202, 409), "rpc without ?client= must not crash", r.raw[:100])
    r = ctx.http.post(f"/v1/acp/sessions/{sid}/rpc?client={CLIENT}", raw_body=b"{nope")
    expect(r.status == 400, "malformed JSON")


@check
def adapter_exit_mid_turn_then_revive(ctx):
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    epoch0 = ctx.snap(sid)["epoch"]
    head = ctx.events(sid, 0, 0, 1)["head"]
    rpc_id = ctx.prompt(sid, fake(chunks=["partial "], fault="exit"))
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head)
    exited = hosts(events, "adapter_exited")
    expect(exited and exited[0]["event"].get("during_turn") is True, "adapter_exited during_turn", [event_name(e) for e in events])
    expect(hosts(events, "turn_ended")[0]["event"]["stop_reason"] == "adapter_exited", "stop reason", hosts(events, "turn_ended"))
    expect_synthesized(events, rpc_id, cancelled=False)
    snap = ctx.wait_state(sid, "parked")
    expect(snap["last_turn"]["stop_reason"] == "adapter_exited" and snap["pending"] == [], "snapshot", snap["last_turn"])
    rpc_id, again = ctx.turn(sid, "back again", timeout=40)
    expect(stop_reason(again, rpc_id) == "end_turn", "revived turn")
    expect(hosts(again, "revived") and ctx.snap(sid)["epoch"] == epoch0 + 1, "revived event and new epoch", [event_name(e) for e in again])


def revive_variant(ctx, harness, how):
    sid = ctx.create(harness)
    snap = ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    ctx.turn(sid, "remember this")
    old_acp = ctx.snap(sid)["acp"]["session_id"]
    r = ctx.http.post(f"/v1/acp/sessions/{sid}/close?client={CLIENT}", {})
    expect(r.status == 200, f"close: HTTP {r.status}", r.raw[:200].decode("utf-8", "replace"))
    expect(ctx.wait_state(sid, "parked")["parked_at"], "parked_at")
    r = ctx.http.post(f"/v1/acp/sessions/{sid}/close?client={CLIENT}", {})
    expect(r.status == 200, "close is idempotent")
    head = ctx.events(sid, 0, 0, 1)["head"]
    rpc_id = ctx.prompt(sid, "second turn")
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head, timeout=40)
    expect(stop_reason(events, rpc_id) == "end_turn", "turn after revival")
    rev = hosts(events, "revived")
    expect(rev and rev[0]["event"]["how"] == how, f"revived how={how}", [e["event"] for e in hosts(events, "revived")] or [event_name(e) for e in events])
    expect(isinstance(rev[0]["event"].get("seconds"), (int, float)) and not isinstance(rev[0]["event"].get("seconds"), bool) and rev[0]["event"]["seconds"] >= 0,
           "revived must say how long the revival took (seconds)", rev[0]["event"])
    after = ctx.snap(sid)
    if how == "new":
        expect(hosts(events, "context_reset") and after["acp"]["context_reset"] is True and after["acp"]["session_id"] != old_acp, "context_reset", after["acp"])
    else:
        expect(after["acp"]["session_id"] == old_acp and not after["acp"]["context_reset"], "the ACP session id must stay", after["acp"])
    expect(not [e for e in events if e["kind"] == "update" and "echo: remember this" in json.dumps(e["msg"])], "the adapter's load replay leaked into the log")
    expect(len([e for e in ctx.all_events(sid)[0] if e["kind"] == "client"]) == 2, "the log lost or doubled a client event")


@check
def revive_by_load_resume_new(ctx):
    """docs/ACP.md 9.3 (order changed 2 November 2026): resume first where it is advertised, then load, then new."""
    revive_variant(ctx, "test-acp", "resume")  # the default fake advertises both
    revive_variant(ctx, "test-acp-resume", "resume")
    revive_variant(ctx, "test-acp-load", "load")
    revive_variant(ctx, "test-acp-new", "new")


@check
def revive_prefers_resume(ctx):
    """An adapter that offers both costs nothing for a replay the host would discard: the revival must be a resume, with the old state."""
    sid = ctx.create("test-acp")
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    ctx.turn(sid, fake(remember="saffron", chunks=["noted"]))
    ctx.http.post(f"/v1/acp/sessions/{sid}/close?client={CLIENT}", {})
    ctx.wait_state(sid, "parked")
    rpc_id, events = ctx.turn(sid, fake(recall=True), timeout=40)
    revived = hosts(events, "revived")
    expect(revived and revived[0]["event"]["how"] == "resume", "the revival of an adapter with both is a resume", [e["event"] for e in revived])
    expect("saffron" in text_of(events), "the conversation memory must come back by resume", text_of(events))


@check
def revive_timeout_falls_back_to_new(ctx):
    """docs/ACP.md 9.3 (2 November 2026): a revival call that does not answer within revive_wait is a failed call; after the last one the
    session starts fresh with a visible context_reset (why revive_timeout) instead of failing after the whole start timeout (Vibe after a
    restart in the middle of a tool). The fake `hangrevive` never answers session/resume or session/load; session/new works."""
    wait, start = ctx.limits.get("revive_wait"), ctx.limits["start_timeout"]
    expect(isinstance(wait, (int, float)) and not isinstance(wait, bool) and wait > 0, "limits.revive_wait", ctx.limits)
    if wait * 2 + 3 > start:
        raise Skip(f"revive_wait {wait} s twice does not fit in start_timeout {start} s on this server")
    sid = ctx.create("test-acp-hangrevive")
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    ctx.turn(sid, "before the stuck revival")
    old_acp = ctx.snap(sid)["acp"]["session_id"]
    ctx.http.post(f"/v1/acp/sessions/{sid}/close?client={CLIENT}", {})
    ctx.wait_state(sid, "parked")
    head = ctx.events(sid, 0, 0, 1)["head"]
    began = time.monotonic()
    rpc_id = ctx.prompt(sid, "after the stuck revival")
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head, timeout=start + 5)
    took = time.monotonic() - began
    expect(stop_reason(events, rpc_id) == "end_turn", "the prompt of a session whose revival hangs must still be answered", [event_name(e) for e in events[-10:]])
    resets = hosts(events, "context_reset")
    expect(len(resets) == 1 and resets[0]["event"].get("why") == "revive_timeout", "a visible context_reset naming the reason", [e["event"] for e in resets])
    revived = hosts(events, "revived")
    expect(revived and revived[0]["event"]["how"] == "new", "revived how", [e["event"] for e in revived])
    expect(took < start, f"the start took {took:.1f} s, not less than start_timeout {start} s")
    snap = ctx.snap(sid)
    expect(snap["acp"]["context_reset"] is True and snap["acp"]["session_id"] not in (None, old_acp) and snap["state"] == "idle", "snapshot after the fallback", snap)


@check
def revival_restores_config(ctx):
    """docs/ACP.md 9.3: an adapter that comes back on its own defaults (test-acp-forget) gets the session's settings back before the
    prompt that revived it is sent (found 1 November 2026: OMP's and Pi's defaults are Anthropic models)."""
    if not ctx.has_harness("test-acp-forget"):
        raise Skip("test-acp-forget not available")
    sid = ctx.create("test-acp-forget")
    snap = ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    acp_id = snap["acp"]["session_id"]
    chosen = {}   # option id -> value the session was set to
    for option in snap["config_options"]:
        if option.get("type", "select") != "select":
            continue
        values = [v for v, _ in ((x["value"], x.get("name")) for x in option["options"] if "value" in x)]
        other = [v for v in values if v != option["currentValue"]]
        if other:
            rid = "c" + secrets.token_hex(4)
            head = ctx.events(sid, 0, 0, 1)["head"]
            ctx.rpc(sid, {"jsonrpc": "2.0", "id": rid, "method": "session/set_config_option",
                          "params": {"sessionId": acp_id, "configId": option["id"], "value": other[0]}})
            events, _ = ctx.follow(sid, lambda ev: response_of(ev, rid) is not None, after=head)
            expect("error" not in response_of(events, rid)["msg"], "set_config_option failed", response_of(events, rid)["msg"])
            chosen[option["id"]] = other[0]
    mode = None
    modes = snap.get("modes") or {}
    other_modes = [m["id"] for m in modes.get("availableModes", []) if m["id"] != modes.get("currentModeId")]
    if other_modes:
        rid = "m" + secrets.token_hex(4)
        head = ctx.events(sid, 0, 0, 1)["head"]
        ctx.rpc(sid, {"jsonrpc": "2.0", "id": rid, "method": "session/set_mode", "params": {"sessionId": acp_id, "modeId": other_modes[0]}})
        events, _ = ctx.follow(sid, lambda ev: response_of(ev, rid) is not None, after=head)
        expect("error" not in response_of(events, rid)["msg"], "set_mode failed", response_of(events, rid)["msg"])
        mode = other_modes[0]
    expect(chosen or mode, "the fake offers nothing to change")
    ctx.turn(sid, "before close")
    expect(ctx.http.post(f"/v1/acp/sessions/{sid}/close?client={CLIENT}", {}).status == 200, "close")
    ctx.wait_state(sid, "parked")
    head = ctx.events(sid, 0, 0, 1)["head"]
    rpc_id = ctx.prompt(sid, "after the revival")
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head, timeout=40)
    expect(stop_reason(events, rpc_id) == "end_turn", "the turn after the revival")
    expect(hosts(events, "revived"), "no revived event")
    restored = {h["event"]["id"]: h["event"] for h in hosts(events, "config_restored")}
    for option_id, value in chosen.items():
        expect(option_id in restored and restored[option_id].get("to") == value, f"{option_id} was not restored to {value}", list(restored))
    if mode:
        expect("mode" in restored and restored["mode"].get("to") == mode, "the mode was not restored", list(restored))
    first_output = min((e["seq"] for e in updates(events, "agent_message_chunk")), default=None)
    expect(first_output is not None and all(h["seq"] < first_output for h in hosts(events, "config_restored")),
           "settings must be restored before the prompt is sent (before the turn's first output)")
    after = ctx.snap(sid)
    for option in after["config_options"]:
        if option["id"] in chosen:
            expect(option["currentValue"] == chosen[option["id"]], f"the snapshot shows {option['id']}={option['currentValue']}", chosen)
    if mode:
        expect(after["modes"]["currentModeId"] == mode, "the snapshot's mode")
    expect(not hosts(events, "config_failed"), "config_failed", hosts(events, "config_failed"))


@check
def revival_model_failure_is_fatal_for_the_prompt(ctx):
    """docs/ACP.md 9.3 (review round 1, S3-01): when the session's model cannot be put back after a revival (test-acp-stuck comes back on
    its default and refuses to set `model`), the pending prompt is NOT sent: the host records config_failed `model`, answers the prompt
    with a synthesized -32603 error that names config_failed, ends the turn `error`, and leaves the session idle with the adapter running.
    No agent output may follow (the fake echoes every prompt it receives)."""
    if not ctx.has_harness("test-acp-stuck"):
        raise Skip("test-acp-stuck not available")
    sid = ctx.create("test-acp-stuck")
    snap = ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    acp_id = snap["acp"]["session_id"]
    option = next((o for o in snap.get("config_options") or [] if o.get("id") == "model"), None)
    expect(option is not None and option.get("type", "select") == "select", "the fake offers no model option", snap.get("config_options"))
    other = [x["value"] for x in option["options"] if "value" in x and x["value"] != option["currentValue"]]
    expect(other, "the model option offers no other value")
    rid = "c" + secrets.token_hex(4)
    head = ctx.events(sid, 0, 0, 1)["head"]
    ctx.rpc(sid, {"jsonrpc": "2.0", "id": rid, "method": "session/set_config_option",
                  "params": {"sessionId": acp_id, "configId": "model", "value": other[0]}})
    events, _ = ctx.follow(sid, lambda ev: response_of(ev, rid) is not None, after=head)
    expect("error" not in response_of(events, rid)["msg"], "the first process takes the model", response_of(events, rid)["msg"])
    ctx.turn(sid, "before close")
    expect(ctx.http.post(f"/v1/acp/sessions/{sid}/close?client={CLIENT}", {}).status == 200, "close")
    ctx.wait_state(sid, "parked")
    head = ctx.events(sid, 0, 0, 1)["head"]
    rpc_id = ctx.prompt(sid, "this prompt must never reach the adapter")
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head, timeout=40)
    expect(hosts(events, "revived"), "no revived event", [event_name(e) for e in events])
    failed = [h for h in hosts(events, "config_failed") if h["event"].get("id") == "model"]
    expect(failed, "no config_failed for the model", [event_name(e) for e in events])
    expect(not [h for h in hosts(events, "config_restored") if h["event"].get("id") == "model"], "the model was reported restored")
    expect_synthesized(events, rpc_id, cancelled=False)
    error = response_of(events, rpc_id)["msg"]["error"]
    expect(str(error.get("message", "")).startswith("the model could not be restored") and error["data"].get("config_failed") == "model",
           "the answer must say the model could not be restored and carry data.config_failed", error)
    ended = hosts(events, "turn_ended")[-1]["event"]
    expect(ended.get("request_id") == rpc_id and ended.get("stop_reason") == "error", "turn_ended", ended)
    expect(not updates(events, "agent_message_chunk"), "the adapter received the prompt: it answered", [event_name(e) for e in events])
    after = ctx.wait_state(sid, "idle")
    expect((after.get("adapter") or {}).get("pid_alive") is True, "the adapter must still run", after.get("adapter"))
    expect((after.get("last_turn") or {}).get("stop_reason") == "error", "last_turn", after.get("last_turn"))


@check
def revival_without_config_options_is_fatal_for_the_prompt(ctx):
    """docs/ACP.md 9.3 (fix check C-01): an adapter that revives on its default model and says nothing about its options (test-acp-silent:
    the load result has no `configOptions` and no `modes` member) must not leave the host with the OLD options as if the adapter had confirmed
    them. The remembered model has to be established in the new adapter, confirmed by its own answer, before the prompt is sent. Either the
    host cannot confirm it and the prompt is NOT sent (config_failed `model`, a synthesized -32603 error naming config_failed, turn_ended
    `error`, no agent output, session idle with the adapter running), or the host sets it explicitly and the adapter's answer confirms it
    (config_restored `model` to the remembered value, before the turn's first output). A prompt that runs with neither is the failure."""
    if not ctx.has_harness("test-acp-silent"):
        raise Skip("test-acp-silent not available")
    sid = ctx.create("test-acp-silent")
    snap = ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    acp_id = snap["acp"]["session_id"]
    option = next((o for o in snap.get("config_options") or [] if o.get("id") == "model"), None)
    expect(option is not None and option.get("type", "select") == "select", "the fake offers no model option", snap.get("config_options"))
    other = [x["value"] for x in option["options"] if "value" in x and x["value"] != option["currentValue"]]
    expect(other, "the model option offers no other value")
    rid = "c" + secrets.token_hex(4)
    head = ctx.events(sid, 0, 0, 1)["head"]
    ctx.rpc(sid, {"jsonrpc": "2.0", "id": rid, "method": "session/set_config_option",
                  "params": {"sessionId": acp_id, "configId": "model", "value": other[0]}})
    events, _ = ctx.follow(sid, lambda ev: response_of(ev, rid) is not None, after=head)
    expect("error" not in response_of(events, rid)["msg"], "the first process takes the model", response_of(events, rid)["msg"])
    ctx.turn(sid, "before close")
    expect(ctx.http.post(f"/v1/acp/sessions/{sid}/close?client={CLIENT}", {}).status == 200, "close")
    ctx.wait_state(sid, "parked")
    head = ctx.events(sid, 0, 0, 1)["head"]
    rpc_id = ctx.prompt(sid, "this prompt must not run on an unconfirmed model")
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head, timeout=40)
    expect(hosts(events, "revived"), "no revived event", [event_name(e) for e in events])
    output = updates(events, "agent_message_chunk")
    restored = [h for h in hosts(events, "config_restored") if h["event"].get("id") == "model"]
    if output:  # the prompt ran: the model must have been set again and confirmed by the adapter before the first output
        expect(restored and restored[-1]["event"].get("to") == other[0],
               "the prompt ran without the model being confirmed by the new adapter (stale options taken for confirmation)", [event_name(e) for e in events])
        expect(all(h["seq"] < min(e["seq"] for e in output) for h in restored), "the model must be confirmed before the prompt is sent")
        expect(stop_reason(events, rpc_id) == "end_turn", "the turn")
        return
    expect([h for h in hosts(events, "config_failed") if h["event"].get("id") == "model"], "no output and no config_failed for the model",
           [event_name(e) for e in events])
    expect_synthesized(events, rpc_id, cancelled=False)
    error = response_of(events, rpc_id)["msg"]["error"]
    expect(error["data"].get("config_failed") == "model", "the answer must carry data.config_failed", error)
    ended = hosts(events, "turn_ended")[-1]["event"]
    expect(ended.get("request_id") == rpc_id and ended.get("stop_reason") == "error", "turn_ended", ended)
    after = ctx.wait_state(sid, "idle")
    expect((after.get("adapter") or {}).get("pid_alive") is True, "the adapter must still run", after.get("adapter"))


@check
def host_restart_marks_host_restarted(ctx):
    """Phase A: a running turn at restart. Phase B: a pending request at restart. (App mode has one live adapter, so the
    two cannot be live at once; the checks are the same on both backends.)"""
    if ctx.restart is None:
        raise Skip("no restart hook")
    s3 = ctx.create(title="restart-idle")
    ctx.wait_state(s3, "idle")
    ctx.attach(s3)
    rid = "beforerestart" + secrets.token_hex(3)
    frame = {"jsonrpc": "2.0", "id": rid, "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "idem"}]}}
    head = ctx.events(s3, 0, 0, 1)["head"]
    ctx.rpc(s3, frame)
    ctx.follow(s3, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head, timeout=40)
    s1 = ctx.create(title="restart-running")
    ctx.wait_state(s1, ("idle", "parked"))
    ctx.attach(s1)
    h1 = ctx.events(s1, 0, 0, 1)["head"]
    rpc_s1 = ctx.prompt(s1, fake(chunks=100, delay=0.3))
    ctx.follow(s1, lambda ev: updates(ev), after=h1)
    before = {s: ctx.events(s, 0, 0, 1000)["events"] for s in (s1, s3)}
    ctx.restart()
    for s in (s1, s3):
        expect(ctx.snap(s)["id"] == s, "a session was lost over the restart")
    after1 = ctx.snap(s1)
    expect(after1["state"] == "parked" and after1["last_turn"]["stop_reason"] == "host_restarted" and after1["turn"] is None, "running session after restart", after1["last_turn"])
    ev1 = ctx.events(s1, 0, 0, 1000)["events"]
    expect(hosts(ev1, "host_restarted") and hosts(ev1, "turn_ended")[-1]["event"]["stop_reason"] == "host_restarted", "events of the interrupted turn")
    expect_synthesized(ev1, rpc_s1, cancelled=False)
    for s in (s1, s3):  # every old event is still there, unchanged, with the same seq
        now = ctx.events(s, 0, 0, 1000)["events"]
        expect(now[:len(before[s])] == before[s], f"old events of {s} changed over the restart")
    expect(ctx.rpc(s3, frame).json.get("replayed") is True, "a prompt id used before the restart must still be a replay after it")
    seq_before = ctx.snap(s3)["head"]
    rpc_id, again = ctx.turn(s3, "after restart", timeout=40)
    expect(stop_reason(again, rpc_id) == "end_turn" and again[0]["seq"] > seq_before, "a session revives after the restart with continuing seq")
    rpc_id, again = ctx.turn(s1, "and the interrupted one", timeout=40)
    expect(stop_reason(again, rpc_id) == "end_turn", "interrupted session revives")
    # phase B
    s2 = ctx.create(title="restart-pending")
    ctx.wait_state(s2, ("idle", "parked"))
    ctx.attach(s2)
    rpc2, h2, snap2 = permission_turn(ctx, s2)
    old = ctx.events(s2, 0, 0, 1000)["events"]
    ctx.restart()
    after2 = ctx.snap(s2)
    expect(after2["pending"] == [] and after2["state"] == "parked", "pending request after restart", after2["pending"])
    now = ctx.events(s2, 0, 0, 1000)["events"]
    expect(hosts(now, "request_lost"), "no request_lost", [event_name(e) for e in now])
    expect(now[:len(old)] == old, "old events changed over the restart")
    listed = {s["id"] for s in ctx.http.get("/v1/acp/sessions").json["sessions"]}
    expect({s1, s2, s3} <= listed, "list after restart")


@check
def idle_park_and_revive(ctx):
    park = ctx.limits["idle_park"]
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    ctx.turn(sid, "warm")
    t0 = time.monotonic()
    snap = ctx.wait_state(sid, "parked", timeout=park + 10)
    took = time.monotonic() - t0
    expect(park - 1.0 <= took <= park + 6, f"parked after {took:.1f} s (idle_park {park})")
    parked = [e for e in ctx.all_events(sid)[0] if host_type(e) == "parked"]
    expect(parked and parked[-1]["event"]["why"] == "idle", "parked why=idle", parked)
    rpc_id, events = ctx.turn(sid, "wake up", timeout=40)
    expect(stop_reason(events, rpc_id) == "end_turn" and hosts(events, "revived"), "revival after the idle park")
    snap = ctx.snap(sid)
    expect(snap["state"] in ("idle", "running"), "state after the revival", snap["state"])
    # a running turn is never parked
    rpc_id = ctx.prompt(sid, fake(chunks=int(park * 8 + 10), delay=0.2))
    time.sleep(park + 1)
    expect(ctx.snap(sid)["state"] == "running", "a running turn was parked")
    ctx.rpc(sid, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": ctx.snap(sid)["acp"]["session_id"]}})
    ctx.wait_state(sid, ("idle", "parked"), timeout=15)


@check
def noise_and_framing_faults(ctx):
    """stderr noise, two frames in one write, a frame in three writes, and garbage lines must not disturb the turn."""
    for fault in ("stderr_noise", "coalesced_frames", "split_frame", "garbage"):
        sid = ctx.create(title=fault)
        ctx.wait_state(sid, "idle")
        ctx.attach(sid)
        rpc_id, events = ctx.turn(sid, fake(chunks=["alpha ", "beta ", "gamma"], fault=fault), timeout=40)
        expect(stop_reason(events, rpc_id) == "end_turn", f"{fault}: stop reason {stop_reason(events, rpc_id)}")
        text = text_of(events)
        expect("alphabetagamma" in text.replace(" ", "") and text.count("alpha") == 1, f"{fault}: the text is wrong", text)
        blob = json.dumps(events)
        expect(len(blob) < 200_000, f"{fault}: the events are {len(blob)} bytes: adapter stderr or noise leaked into the log")
        if fault == "garbage":
            expect(hosts(events, "protocol_error"), "garbage lines must be reported as protocol_error", [event_name(e) for e in events])
            expect(ctx.wait_state(sid, "idle")["state"] == "idle", "two bad lines in a row must not end the adapter")
        else:
            expect(not hosts(events, "protocol_error"), f"{fault}: protocol_error reported for valid frames", hosts(events, "protocol_error"))
        rpc_id, again = ctx.turn(sid, "still fine")
        expect(stop_reason(again, rpc_id) == "end_turn", f"{fault}: next turn")
    sid = ctx.create(title="dup_id")
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    rpc_id, events = ctx.turn(sid, fake(chunks=["ok"], fault="dup_id"), timeout=40)
    expect(stop_reason(events, rpc_id) == "end_turn", "dup_id: a wrong id before the real answer must not end or confuse the turn")
    expect(len([e for e in events if e["kind"] == "response"]) == 1, "dup_id: exactly one response event", [event_name(e) for e in events])


@check
def truncation_marker(ctx):
    """A text leaf over 256 KiB is cut and marked; the turn goes on."""
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    rpc_id = ctx.prompt(sid, fake(fault="big_frame"))
    # The frame is over the whole log cap (docs/ACP.md section 5.5): the host trims the turn's first events as it lands, so a poller
    # that follows from before the prompt may be told `gap` (it depends on how fast the poller is, which is why this reads what is
    # retained instead: from tail - 1, the oldest event kept).
    events, tail = [], 1
    end = time.monotonic() + 40
    while time.monotonic() < end and not events:
        tail = ctx.snap(sid)["tail"]
        page = ctx.events(sid, max(tail - 1, 0), 0, 1000)
        if not page["gap"] and hosts(page["events"], "turn_ended"):
            events = page["events"]
        else:
            time.sleep(0.2)
    expect(events, "the turn after big_frame did not end")
    expect(stop_reason(events, rpc_id) == "end_turn", "turn after big_frame")
    big = [e for e in updates(events) if len(json.dumps(e)) > 100_000]
    expect(len(big) == 1, "the big frame is missing", [len(json.dumps(e)) for e in updates(events)])
    frame = big[0]
    expect(len(json.dumps(frame)) <= 300 * 1024, f"the frame is {len(json.dumps(frame))} bytes: not truncated")
    update = frame["msg"]["params"]["update"]
    expect("…[truncated" in json.dumps(update, ensure_ascii=False) or "\\u2026[truncated" in json.dumps(update), "no truncation marker")
    expect(update["_meta"].get("phoneagent/truncated") is True, "_meta phoneagent/truncated", update.get("_meta"))
    expect(hosts(events, "truncated"), "no host truncated event")
    page = ctx.http.get(f"/v1/acp/sessions/{sid}/events?after={max(tail - 1, 0)}&limit=1000")
    expect(len(page.raw) <= 900 * 1024 + 8192, f"an events page is {len(page.raw)} bytes")


@check
def huge_frame_ends_adapter(ctx):
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    head = ctx.events(sid, 0, 0, 1)["head"]
    rpc_id = ctx.prompt(sid, fake(fault="huge_frame"))
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head, timeout=40)
    expect(hosts(events, "protocol_error"), "no protocol_error for a frame over max_frame_bytes", [event_name(e) for e in events])
    expect(hosts(events, "adapter_exited"), "the adapter must be ended")
    expect(hosts(events, "turn_ended")[0]["event"]["stop_reason"] in ("adapter_exited", "error"), "stop reason", hosts(events, "turn_ended"))
    expect_synthesized(events, rpc_id, cancelled=False)
    expect(len(json.dumps(events)) < 1_000_000, "the oversized frame ended up in the log")
    ctx.wait_state(sid, "parked")
    rpc_id, again = ctx.turn(sid, "alive?", timeout=40)
    expect(stop_reason(again, rpc_id) == "end_turn", "the session does not recover after a protocol error")


@check
def redaction_in_events_and_transcript(ctx):
    """Shared fixtures through the echo of a prompt; plus a secret split across two chunks and one in tool output."""
    expect(FIXTURES.is_file(), f"{FIXTURES} is missing")
    cases = json.loads(FIXTURES.read_text())["cases"]
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    failures = []
    for case in cases:
        rpc_id, events = ctx.turn(sid, case["input"], timeout=30)
        blob = json.dumps(events, ensure_ascii=False)
        for secret in case.get("must_not_contain", []):
            if secret in blob or json.dumps(secret)[1:-1] in blob:
                failures.append(f"{case['name']}: secret still in events")
                break
        for keep in case.get("must_contain", []):
            if not any(keep in json.dumps(e, ensure_ascii=False) or json.dumps(keep)[1:-1] in json.dumps(e) for e in updates(events)):
                failures.append(f"{case['name']}: benign text {keep!r} was damaged")
                break
    transcript = json.dumps(ctx.http.get(f"/v1/acp/sessions/{sid}/transcript?limit=500").json, ensure_ascii=False)
    for case in cases:
        for secret in case.get("must_not_contain", []):
            if secret in transcript or json.dumps(secret)[1:-1] in transcript:
                failures.append(f"{case['name']}: secret in the transcript")
    expect(not failures, f"{len(failures)} redaction failures", failures[:8])
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    rpc_id, events = ctx.turn(sid, fake(fault="secret"), timeout=30)
    live = json.dumps(events)
    secretish = re.compile(r"sk-ant-[A-Za-z]{16,}")
    tool_events = [e for e in updates(events) if e["msg"]["params"]["update"]["sessionUpdate"] in ("tool_call", "tool_call_update")]
    expect(tool_events and not secretish.search(json.dumps(tool_events)), "a secret in tool output reached the events")
    merged = json.dumps(ctx.http.get(f"/v1/acp/sessions/{sid}/transcript?limit=500").json)
    expect(not secretish.search(merged), "a secret split across chunks is in the merged transcript (redaction must run over the merged text)")
    client = [e for e in events if e["kind"] == "client"]
    expect(client, "client event")


OBJECT_CASES = HERE / "tests" / "acp_redaction_object_cases.json"


CASES_PER_SESSION = 16


def structured_cases_in_one_session(ctx, cases):
    """The cases through one session as the rawOutput of a completed tool call each; the failures (strings) found in the live events, the
    transcript, the snapshot and the log."""
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    failures, live = [], []
    for case in cases:
        rpc_id, events = ctx.turn(sid, fake(raw_output=case["input"], chunks=["done"], delay=0.01), timeout=30)
        expect(stop_reason(events, rpc_id) == "end_turn", f"{case['name']}: the turn")
        raw = [e["msg"]["params"]["update"] for e in updates(events, "tool_call") if "rawOutput" in e["msg"]["params"]["update"]]
        expect(len(raw) == 1, f"{case['name']}: the tool call with rawOutput was not recorded once", [event_name(e) for e in events])
        blob = json.dumps(raw[0], ensure_ascii=False)
        live.append((case, blob))
        for value in case.get("absent", []):
            if value in blob:
                failures.append(f"{case['name']}: {value!r} is still in the live event")
        for value in [] if "jsonrpc" in case["input"] else case.get("present", []):  # a whole frame (an elicitation request) is no tool output: the schema is not one here
            if value not in blob:
                failures.append(f"{case['name']}: {value!r} was damaged")
    # The prompt that carries the case is the user's own text, logged as sent (a string leaf cannot be masked by text rules): the
    # `client` events are left out; what the AGENT produced is what must be masked.
    transcript = ctx.http.get(f"/v1/acp/sessions/{sid}/transcript?limit=500").json
    agent_side = [e for e in transcript.get("events", []) if e.get("kind") != "client"]
    stored = json.dumps(agent_side, ensure_ascii=False) + json.dumps(ctx.snap(sid), ensure_ascii=False)
    stored += json.dumps([e for e in ctx.all_events(sid)[0] if e.get("kind") != "client"], ensure_ascii=False)
    for case, _ in live:
        for value in case.get("absent", []):
            if value in stored:
                failures.append(f"{case['name']}: {value!r} is in the transcript, snapshot or log")
    if deleted_ok(ctx, sid):  # the table needs more sessions than the host keeps (max_sessions): each is deleted once its batch is checked
        ctx.sessions.remove(sid)
    return failures


@check
def structured_credential_fields_masked(ctx):
    """Review round 1 (S1-02): a credential that is the VALUE of a sensitive key inside a structured frame is masked even when the bare value
    has no recognizable shape. The shared cases (tests/acp_redaction_object_cases.json, the same file both brokers' unit tests load) go through
    the fake agent as the `rawOutput` of a completed tool call; the live events, the snapshot and the transcript must not hold a value that
    is `absent`, and must still hold what is `present` (protocol identifiers, token counts, public ids)."""
    expect(OBJECT_CASES.is_file(), f"{OBJECT_CASES} is missing")
    cases = json.loads(OBJECT_CASES.read_text())["cases"]
    failures = []
    for start in range(0, len(cases), CASES_PER_SESSION):  # a session's log keeps a bounded tail: the table is run in sessions of its own
        failures += structured_cases_in_one_session(ctx, cases[start:start + CASES_PER_SESSION])
    expect(not failures, f"{len(failures)} structured-field failures", failures[:8])


@check
def title_is_redacted(ctx):
    """Review round 1 (S1-04): a title is text the user or the agent may fill with a credential; it is masked at create and wherever it is
    set (an adapter's session_info_update), in the snapshot, the list, the log and the transcript."""
    secret, later = "opaqueFAKEvalue123456", "opaqueFAKEvalue654321"
    reply = ctx.http.post("/v1/acp/sessions", {"harness": HARNESS, "title": marked(f"token={secret}")},
                          headers={"Idempotency-Key": secrets.token_urlsafe(16)})
    expect(reply.status == 201 and isinstance(reply.json, dict), f"create with a title that holds a credential: HTTP {reply.status}", reply.raw[:200].decode("utf-8", "replace"))
    sid = reply.json["id"]
    ctx.sessions.append(sid)
    ctx.wait_state(sid, "idle")
    snap = ctx.snap(sid)
    expect(isinstance(snap.get("title"), str) and snap["title"].startswith(MARK), "the redacted title must stay a title of this suite", snap.get("title"))
    expect(secret not in snap["title"], "the snapshot title holds the credential", snap["title"])
    listed = [s for s in ctx.http.get("/v1/acp/sessions").json["sessions"] if s["id"] == sid]
    expect(listed and secret not in str(listed[0].get("title")), "the listed title holds the credential", listed)
    ctx.attach(sid)
    rpc_id, events = ctx.turn(sid, fake(title=f"password={later}", chunks=["named"], delay=0.01))
    expect(stop_reason(events, rpc_id) == "end_turn", "the turn that sets a title")
    after = ctx.snap(sid)
    everything = json.dumps([after, ctx.http.get("/v1/acp/sessions").json, ctx.all_events(sid)[0],
                             ctx.http.get(f"/v1/acp/sessions/{sid}/transcript?limit=500").json], ensure_ascii=False)
    for value in (secret, later):
        expect(value not in everything, f"{value} (a credential in a title) is in the snapshot, list, log or transcript")


@check
def unknown_updates_pass_through(ctx):
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    rpc_id, events = ctx.turn(sid, fake(unknown_update=True, chunks=["known"]))
    expect(stop_reason(events, rpc_id) == "end_turn", "turn with unknown updates")
    unk = [e for e in updates(events) if e["msg"]["params"]["update"]["sessionUpdate"] == "x_unknown"]
    expect(len(unk) == 1, "unknown sessionUpdate was dropped or changed", [event_name(e) for e in updates(events)])
    expect(any(str(e["msg"]["params"]["update"]["sessionUpdate"]).startswith("_") or "_" in json.dumps(e["msg"]["params"]["update"]) for e in updates(events)), "the _-prefixed value must survive")
    tr = ctx.http.get(f"/v1/acp/sessions/{sid}/transcript").json["events"]
    expect([e for e in updates(tr) if e["msg"]["params"]["update"]["sessionUpdate"] == "x_unknown"], "the transcript dropped the unknown update")
    expect(not hosts(events, "protocol_error"), "an unknown update is not a protocol error")


@check
def auth_required_state(ctx):
    if not ctx.has_harness("test-acp-auth"):
        raise Skip("test-acp-auth not available")
    sid = ctx.create("test-acp-auth")
    snap = ctx.wait_state(sid, "failed", timeout=20)
    expect(snap["error"]["code"] == "auth_required" and snap["error"]["message"], "error", snap["error"])
    listed = [s for s in ctx.http.get("/v1/acp/sessions").json["sessions"] if s["id"] == sid][0]
    expect(listed["state"] == "failed" and listed["error"]["code"] == "auth_required", "list shows it", listed)
    r = ctx.http.post(f"/v1/acp/sessions/{sid}/rpc?client={CLIENT}", {"jsonrpc": "2.0", "id": "p1", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}]}})
    expect(r.status in (409, 202), "prompt on a failed session", r.raw[:100])


def tar_entries(data):
    names, offset = {}, 0
    while offset + 512 <= len(data):
        block = data[offset:offset + 512]
        if block == b"\0" * 512:
            if data[offset + 512:offset + 1024] == b"\0" * 512:
                return names, True
            offset += 512
            continue
        name = block[:100].split(b"\0")[0].decode()
        size = int(block[124:136].split(b"\0")[0].strip() or b"0", 8)
        names[name.removeprefix("./")] = data[offset + 512:offset + 512 + size]
        offset += 512 + ((size + 511) // 512) * 512
    return names, False


@check
def files_tar(ctx):
    payload = {"a.txt": b"alpha\n", "dir/b.bin": bytes(range(256))}
    sid = ctx.create(files={k: base64.b64encode(v).decode() for k, v in payload.items()})
    ctx.wait_state(sid, "idle")
    reply = ctx.http.get(f"/v1/acp/sessions/{sid}/files", timeout=60)
    expect(reply.status == 200 and "tar" in reply.headers.get("Content-Type", ""), "files reply", reply.status)
    names, complete = tar_entries(reply.raw)
    expect(complete, "no end-of-archive marker in the tar")
    for name, data in payload.items():
        expect(names.get(name) == data, f"{name} is missing or differs in the tar", sorted(names))
    expect(ctx.http.get(f"/v1/acp/sessions/0123456789abcdef/files").status == 404, "files of an unknown session")


def upload(ctx, sid, files, client=CLIENT, query=None):
    q = f"?client={client}" if query is None else query
    return ctx.http.post(f"/v1/acp/sessions/{sid}/files{q}", {"files": {n: base64.b64encode(d).decode() for n, d in files.items()}})


def echo_of(ctx, sid, blocks):
    """Sends a prompt of `blocks` and returns the text the agent said in that turn."""
    head = ctx.events(sid, 0, 0, 1)["head"]
    frame = {"jsonrpc": "2.0", "id": "u" + secrets.token_hex(4), "method": "session/prompt", "params": {"prompt": blocks}}
    ctx.rpc(sid, frame)
    events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head, timeout=30)
    return text_of(events)


@check
def upload_and_read(ctx):
    """A file the phone uploads is in the work directory and the agent reads it through a resource_link (docs/ACP.md 6.3)."""
    sid = ctx.create(title="upload")
    snap = ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    reply = upload(ctx, sid, {"notes.txt": b"hello upload\nsecond line\n", "sub dir/\u00e9.txt": b"x"})
    expect(reply.status == 200 and isinstance(reply.json, dict), "upload", reply)
    one, two = reply.json["files"]
    expect((one["name"], one["size"], one["renamed"]) == ("notes.txt", 25, False), "first file", one)
    expect((two["name"], two["renamed"]) == ("sub dir/\u00e9.txt", False), "second file", two)
    expect(one["path"].startswith("/") and os.path.dirname(one["path"]) == ctx.snap(sid).get("work_dir"), "path is in work_dir", [one["path"], ctx.snap(sid).get("work_dir")])
    expect(one["uri"].startswith("file:///") and " " not in two["uri"] and two["uri"].endswith("%C3%A9.txt"), "uri is percent-encoded", two["uri"])
    link = {"type": "resource_link", "uri": one["uri"], "name": one["name"], "mimeType": "text/plain", "size": one["size"]}
    said = echo_of(ctx, sid, [{"type": "text", "text": fake(read_links=True)}, link])
    expect("read 25 bytes" in said and "starts: hello upload" in said, "the agent could not read the uploaded file", said)
    if (((snap.get("acp") or {}).get("agent_capabilities") or {}).get("promptCapabilities") or {}).get("embeddedContext"):
        said = echo_of(ctx, sid, [{"type": "text", "text": "inline"}, {"type": "resource", "resource": {"uri": one["uri"], "mimeType": "text/plain", "text": "inline words"}}])
        expect("resource: " in said and "inline words" in said, "an embedded resource did not reach the agent", said)
    plain = ctx.create("test-acp-plain")
    ctx.wait_state(plain, "idle")
    ctx.attach(plain)
    r = ctx.rpc(plain, {"jsonrpc": "2.0", "id": "r1", "method": "session/prompt", "params": {"prompt": [
        {"type": "resource", "resource": {"uri": "file:///x", "text": "x"}}]}}, expect_status=400)
    expect(r.json.get("code") == "unsupported_content", "resource without embeddedContext", r.json)
    ctx.rpc(plain, {"jsonrpc": "2.0", "id": "r2", "method": "session/prompt", "params": {"prompt": [
        {"type": "resource_link", "uri": "file:///x", "name": "x"}]}})


@check
def upload_never_overwrites(ctx):
    """A name that exists is kept: the next free name is taken and `renamed` says so; nothing is written through a link or by a refused request."""
    sid = ctx.create(files={"x.ext": base64.b64encode(b"first").decode()})
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    reply = upload(ctx, sid, {"x.ext": b"second", "x-2.ext": b"third", "noext": b"n"})
    expect(reply.status == 200, "upload", reply)
    got = [(f["name"], f["renamed"]) for f in reply.json["files"]]
    expect(got == [("x-2.ext", True), ("x-2-2.ext", True), ("noext", False)] or got == [("x-2.ext", True), ("x-3.ext", True), ("noext", False)], "next free names", got)
    reply = upload(ctx, sid, {"x.ext": b"fourth", "noext": b"m"})
    expect(reply.status == 200 and all(f["renamed"] for f in reply.json["files"]), "second round renames both", reply)
    names, complete = tar_entries(ctx.http.get(f"/v1/acp/sessions/{sid}/files", timeout=60).raw)
    expect(names.get("x.ext") == b"first" and names.get("x-2.ext") == b"second" and names.get("noext") == b"n", "an uploaded file overwrote another", sorted(names))
    for f in reply.json["files"] + upload(ctx, sid, {"y": b"y"}).json["files"]:
        expect(f["name"] in tar_entries(ctx.http.get(f"/v1/acp/sessions/{sid}/files", timeout=60).raw)[0], "a stored file is not in the work directory", f)
    other = ctx.http.post(f"/v1/acp/sessions/{sid}/files?client=other-client-0123456789", {"files": {"a": "QQ=="}})
    expect(other.status == 409 and other.json.get("code") == "not_controller", "another client", other)
    ctx.http.post(f"/v1/acp/sessions/{sid}/attach", {"client": CLIENT, "name": "conformance"})
    names, _ = tar_entries(ctx.http.get(f"/v1/acp/sessions/{sid}/files", timeout=60).raw)
    expect("a" not in names, "a refused upload left a file")
    ctx.http.post(f"/v1/acp/sessions/{sid}/close?client={CLIENT}", {})
    ctx.wait_state(sid, "parked")
    reply = upload(ctx, sid, {"parked.txt": b"p"})
    expect(reply.status == 200, "upload into a parked session", reply)


@check
def upload_bad_names(ctx):
    """Names that leave the work directory, bad base64, too many files and a missing or foreign client are refused and write nothing."""
    sid = ctx.create(title="upload bad")
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    ok = base64.b64encode(b"x").decode()
    for files in ({"../x": ok}, {"a/../../x": ok}, {"/abs": ok}, {"": ok}, {"fine": ok, "../x": ok}, {"fine": ok, "b": "!!!!"}, {"b": "QQ"}, {"b": 5}, {},
                  {f"f{i}": ok for i in range(17)}):
        reply = ctx.http.post(f"/v1/acp/sessions/{sid}/files?client={CLIENT}", {"files": files})
        expect(reply.status == 400 and reply.json.get("code") == "bad_request", f"files {json.dumps(files)[:50]}: HTTP {reply.status}", reply.raw[:200])
    for body in ([], {"files": "x"}, {"files": []}):
        expect(ctx.http.post(f"/v1/acp/sessions/{sid}/files?client={CLIENT}", body).status == 400, f"body {body!r}")
    expect(ctx.http.post(f"/v1/acp/sessions/{sid}/files?client={CLIENT}", raw_body=b"{nope").status == 400, "malformed JSON")
    for query in ("", "?client=short"):
        reply = ctx.http.post(f"/v1/acp/sessions/{sid}/files{query}", {"files": {"a": ok}})
        expect(reply.status in (400, 404) if ctx.front_door else reply.status == 400, f"files{query or ' without client'}: HTTP {reply.status}")
    expect(ctx.http.post(f"/v1/acp/sessions/0123456789abcdef/files?client={CLIENT}", {"files": {"a": ok}}).status == 404, "unknown session")
    names, _ = tar_entries(ctx.http.get(f"/v1/acp/sessions/{sid}/files", timeout=60).raw)
    expect(not [n for n in names if n and n != "."], "a refused upload left files", sorted(names))
    expect(upload(ctx, sid, {f"f{i}": b"x" for i in range(16)}).status == 200, "16 files are allowed")


@check
def delete_removes_everything(ctx):
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    ctx.turn(sid, "to delete")
    other = ctx.create()
    r = ctx.http.post(f"/v1/acp/sessions/{sid}/delete?client={CLIENT}", {})
    expect(r.status == 200 and r.json.get("id") == sid and r.json.get("deleted") is True, "delete reply", r.raw)
    for path in (f"/v1/acp/sessions/{sid}", f"/v1/acp/sessions/{sid}/events?after=0", f"/v1/acp/sessions/{sid}/transcript", f"/v1/acp/sessions/{sid}/files"):
        expect(ctx.http.get(path).status == 404, f"GET {path} after delete")
    expect(sid not in {s["id"] for s in ctx.http.get("/v1/acp/sessions").json["sessions"]}, "deleted session listed")
    expect(ctx.http.post(f"/v1/acp/sessions/{sid}/delete?client={CLIENT}", {}).status == 404, "second delete")
    expect(ctx.http.post(f"/v1/acp/sessions/{sid}/rpc?client={CLIENT}", {"jsonrpc": "2.0", "id": "q", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}]}}).status == 404, "rpc after delete")
    ctx.wait_state(other, "idle")
    ctx.attach(other)
    head = ctx.events(other, 0, 0, 1)["head"]
    ctx.prompt(other, fake(chunks=100, delay=0.2))
    ctx.wait_state(other, "running")
    r = ctx.http.post(f"/v1/acp/sessions/{other}/delete?client={CLIENT}", {})
    expect(r.status == 200, f"delete of a running session: HTTP {r.status}")
    expect(ctx.http.get(f"/v1/acp/sessions/{other}").status == 404, "running session after delete")
    time.sleep(1)
    live = ctx.http.get("/v1/health").json.get("acp", {}).get("live")
    expect(not live, "an adapter is still live after its session was deleted", live)


def delete_with(ctx, sid, body=None):
    ctx.attach(sid)
    return ctx.http.post(f"/v1/acp/sessions/{sid}/delete?client={CLIENT}", body if body is not None else {})


@check
def delete_asks_the_harness(ctx):
    """docs/ACP.md 6.6: delete asks the harness to delete its own copy first; the answer says what happened."""
    sid = ctx.create("test-acp-full")  # the adapter is running (idle)
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    ctx.turn(sid, "to be deleted")
    r = delete_with(ctx, sid)
    expect(r.status == 200 and r.json.get("deleted") is True and r.json.get("harness_copy") == "deleted", "harness_copy of a session with a running adapter", r.json)
    parked = ctx.create("test-acp-full")  # the adapter is not running: a one-shot operation
    ctx.wait_state(parked, "idle")
    ctx.attach(parked)
    ctx.turn(parked, "to be deleted while parked")
    ctx.http.post(f"/v1/acp/sessions/{parked}/close?client={CLIENT}", {})
    ctx.wait_state(parked, "parked")
    r = delete_with(ctx, parked)
    expect(r.status == 200 and r.json.get("harness_copy") == "deleted", "harness_copy of a parked session", r.json)
    expect(ctx.http.get(f"/v1/acp/sessions/{parked}").status == 404, "the session must be gone")
    plain = ctx.create("test-acp")  # no sessionCapabilities.delete
    ctx.wait_state(plain, "idle")
    ctx.attach(plain)
    ctx.turn(plain, "nothing to ask")
    r = delete_with(ctx, plain)
    expect(r.status == 200 and r.json.get("harness_copy") == "unsupported", "harness_copy of an adapter without delete", r.json)
    nothing = ctx.create("test-acp-auth")  # session/new never succeeds: there is no adapter session to delete
    ctx.wait_state(nothing, "failed")
    r = delete_with(ctx, nothing)
    expect(r.status == 200 and r.json.get("harness_copy") == "none", "harness_copy of a session that never had an adapter session", r.json)


@check
def delete_keep(ctx):
    """docs/ACP.md 6.6: harness_copy keep leaves the harness's copy; anything else is 400."""
    sid = ctx.create("test-acp-full")
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    ctx.turn(sid, "keep the harness copy")
    r = delete_with(ctx, sid, {"harness_copy": "sometimes"})
    expect(r.status == 400 and r.json.get("code") == "bad_request", "a bad harness_copy value", r.json)
    expect(ctx.http.get(f"/v1/acp/sessions/{sid}").status == 200, "a refused delete must change nothing")
    r = delete_with(ctx, sid, {"harness_copy": "keep"})
    expect(r.status == 200 and r.json.get("harness_copy") == "kept" and isinstance(r.json.get("harness_copy_reason"), str) and r.json["harness_copy_reason"], "keep", r.json)
    expect(ctx.http.get(f"/v1/acp/sessions/{sid}").status == 404, "the host's files go whatever the harness copy does")


def harness_sessions(ctx, harness, query="", expect_status=200):
    reply = ctx.http.get(f"/v1/acp/harness-sessions?harness={harness}{query}", timeout=60)
    expect(reply.status == expect_status, f"GET harness-sessions?harness={harness}{query}: HTTP {reply.status}, wanted {expect_status}", reply.raw[:300].decode("utf-8", "replace"))
    return reply.json


def harness_entry(ctx, harness, acp_id):
    for entry in harness_sessions(ctx, harness).get("sessions", []):
        if entry.get("session_id") == acp_id:
            return entry
    return None


def session_with_history(ctx, harness="test-acp-full", words=("first question", "second question")):
    """A session of `harness` with turns behind it; returns (broker id, the adapter's own session id)."""
    sid = ctx.create(harness)
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    for word in words:
        ctx.turn(sid, word)
    return sid, ctx.snap(sid)["acp"]["session_id"]


@check
def harness_entries_say_what_can_be_imported_and_forked(ctx):
    """docs/ACP.md 6.7: every harness entry's adapter says can_import, can_fork (boolean, or null while unknown) and limit_note."""
    names = {h["name"]: h for h in ctx.harnesses(refresh=True)["harnesses"]}
    for name, h in names.items():
        adapter = h.get("adapter")
        if adapter is None:
            continue
        for key in ("can_import", "can_fork"):
            expect(key in adapter and (adapter[key] is None or isinstance(adapter[key], bool)), f"{name}: adapter.{key} is not a boolean or null", adapter)
        expect("limit_note" in adapter and (adapter["limit_note"] is None or isinstance(adapter["limit_note"], str)), f"{name}: adapter.limit_note", adapter)
    expect(names[HARNESS]["adapter"]["can_import"] is True, "test-acp: can_import is not true", names[HARNESS]["adapter"])
    expect(fork_enabled(ctx) or names[HARNESS]["adapter"]["can_fork"] is False, "test-acp: can_fork is not false while the fork flag is off", names[HARNESS]["adapter"])
    expect(names["test-acp-plain"]["adapter"]["can_import"] is False, "test-acp-plain: can_import is not false", names["test-acp-plain"]["adapter"])


@check
def importable_count_is_answered_from_memory(ctx):
    """docs/ACP.md 6.7: GET /v1/acp/importable answers 200 at once with {count, more, harnesses, scanned_at} even with nothing cached; a listing
    of a harness without a cwd filter fills it."""
    def number(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    def shaped(data):
        expect(isinstance(data, dict) and set(data) == {"count", "more", "harnesses", "scanned_at"}, "importable: the keys are count, more, harnesses, scanned_at", data)
        expect(data["count"] is None or (isinstance(data["count"], int) and not isinstance(data["count"], bool) and data["count"] >= 0), "importable.count: an integer or null", data)
        expect(isinstance(data["more"], bool), "importable.more: a boolean", data)
        expect(isinstance(data["harnesses"], dict) and all(isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and v >= 0 for k, v in data["harnesses"].items()),
               "importable.harnesses: harness name -> integer", data)
        expect(data["scanned_at"] is None or number(data["scanned_at"]), "importable.scanned_at: a number (epoch seconds) or null", data)
        expect((data["count"] is None) == (not data["harnesses"]) == (data["scanned_at"] is None), "importable: count, harnesses and scanned_at are null/empty together", data)
        expect(data["count"] is None or data["count"] == sum(data["harnesses"].values()), "importable.count is the sum of harnesses", data)

    reply = ctx.http.get("/v1/acp/importable")
    expect(reply.status == 200, f"GET importable: HTTP {reply.status}", reply.raw[:300].decode("utf-8", "replace"))
    shaped(reply.json)
    listed = ctx.http.get(f"/v1/acp/harness-sessions?harness={HARNESS}", timeout=60)
    if listed.status != 200:  # an adapter that does not list fills nothing
        return
    reply = ctx.http.get("/v1/acp/importable")
    expect(reply.status == 200, f"GET importable after a listing: HTTP {reply.status}", reply.raw[:300].decode("utf-8", "replace"))
    shaped(reply.json)
    expect(isinstance(reply.json["harnesses"].get(HARNESS), int) and isinstance(reply.json["count"], int), f"{HARNESS} is not counted after its listing", reply.json)
    expect(reply.json["scanned_at"] is not None and reply.json["scanned_at"] > 1_600_000_000, "importable.scanned_at is a wall-clock time", reply.json)


@check
def harness_sessions_listed(ctx):
    """docs/ACP.md 6.7: the harness's own sessions are listed (a one-shot adapter operation); keep leaves the copy, delete removes it."""
    sid, acp_id = session_with_history(ctx, words=("list me",))
    entry = harness_entry(ctx, "test-acp-full", acp_id)
    expect(entry is not None, "the adapter's own session is not listed", harness_sessions(ctx, "test-acp-full"))
    expect(isinstance(entry.get("cwd"), str) and "updated_at" in entry and "title" in entry and entry.get("imported") is None, "entry fields (imported null before an import)", entry)
    data = harness_sessions(ctx, "test-acp-full", "&cwd=/no/such/directory")
    expect(data.get("harness") == "test-acp-full" and not [s for s in data["sessions"] if s.get("session_id") == acp_id], "the cwd filter", data)
    harness_sessions(ctx, "test-acp-plain", expect_status=400)  # no sessionCapabilities.list
    reply = ctx.http.get("/v1/acp/harness-sessions?harness=no-such-harness")
    expect(reply.status == 400 and reply.json.get("code") == "unknown_harness", "unknown harness", reply.json)
    reply = ctx.http.get("/v1/acp/harness-sessions")
    expect(reply.status == 400, f"no harness: HTTP {reply.status}")
    r = delete_with(ctx, sid, {"harness_copy": "keep"})
    expect(r.json.get("harness_copy") == "kept", "keep", r.json)
    expect(harness_entry(ctx, "test-acp-full", acp_id) is not None, "keep must leave the harness's copy listed")
    other, other_acp = session_with_history(ctx, words=("remove me",))
    r = delete_with(ctx, other)
    expect(r.json.get("harness_copy") == "deleted", "delete asks the harness", r.json)
    expect(harness_entry(ctx, "test-acp-full", other_acp) is None, "the harness's own copy must be gone after delete")


@check
def import_with_history(ctx):
    """docs/ACP.md 6.7: a harness session becomes a parked session with its history (user messages as client events, imported:true)."""
    first, second = "first question", "second question"
    sid, acp_id = session_with_history(ctx, words=(first, second))
    r = delete_with(ctx, sid, {"harness_copy": "keep"})
    expect(r.json.get("harness_copy") == "kept", "keep", r.json)
    reply = ctx.http.post("/v1/acp/sessions/import", {"harness": "test-acp-full", "session_id": acp_id, "title": marked("imported")}, timeout=60)
    expect(reply.status == 201 and reply.json.get("imported") is True and reply.json.get("state") == "parked" and SESSION_ID.fullmatch(str(reply.json.get("id"))),
           f"import: HTTP {reply.status}", reply.raw[:300].decode("utf-8", "replace"))
    imported = reply.json["id"]
    ctx.sessions.append(imported)
    snap = ctx.snap(imported)
    expect(snap["state"] == "parked" and snap["acp"]["session_id"] == acp_id and snap["acp"]["context_reset"] is False and snap["harness"] == "test-acp-full", "the imported session", snap)
    events = ctx.all_events(imported)[0]
    users = [e for e in events if e["kind"] == "client" and e.get("imported") is True]
    expect([(e["msg"]["method"], e["msg"]["params"]["prompt"][0]["text"]) for e in users] == [("session/prompt", first), ("session/prompt", second)],
           "every replayed user message is one client event with imported:true", [(e["kind"], event_name(e)) for e in events])
    expect(all(str(e["msg"].get("id")).startswith("imp-") for e in users), "synthetic ids imp-<n>", [e["msg"].get("id") for e in users])
    agent = updates(events, "agent_message_chunk")
    expect("echo: " + first in text_of(events) and agent and all(e["msg"]["params"]["update"]["_meta"].get("phoneagent/imported") is True for e in agent),
           "the replayed agent output is in the log, marked imported", text_of(events))
    expect(not [e for e in events if e["kind"] == "response" or host_type(e) in ("turn_started", "turn_ended")], "an import makes no response or turn events")
    marks = hosts(events, "imported")
    expect(len(marks) == 1 and marks[0]["event"].get("harness_session_id") == acp_id and "cwd" in marks[0]["event"], "host imported event", [e["event"] for e in marks])
    expect(not [e for e in updates(events) if e["msg"]["params"]["update"]["sessionUpdate"] == "user_message_chunk"], "a replayed user chunk is turned into a client event, not kept as an update")
    again = ctx.http.post("/v1/acp/sessions/import", {"harness": "test-acp-full", "session_id": acp_id}, timeout=60)
    expect(again.status == 409 and again.json.get("code") == "already_imported" and again.json.get("id") == imported, "the same session twice", again.raw[:200].decode("utf-8", "replace"))
    expect((harness_entry(ctx, "test-acp-full", acp_id) or {}).get("imported") == imported, "the list names the broker session")
    ctx.attach(imported)
    rpc_id, events = ctx.turn(imported, fake(recall=True), timeout=40)
    revived = hosts(events, "revived")
    expect(stop_reason(events, rpc_id) == "end_turn" and revived and revived[0]["event"]["how"] in ("resume", "load"), "the imported session revives like any parked session", [e["event"] for e in revived])
    expect(ctx.snap(imported)["acp"]["session_id"] == acp_id, "the adapter session id stays")
    r = delete_with(ctx, imported)
    expect(r.json.get("harness_copy") == "deleted" and harness_entry(ctx, "test-acp-full", acp_id) is None, "delete of an imported session removes the harness copy too", r.json)


@check
def import_failed(ctx):
    """docs/ACP.md 6.7: a session the adapter cannot load is 422 import_failed and nothing is created; bad input is 400."""
    before = {s["id"] for s in ctx.http.get("/v1/acp/sessions").json["sessions"]}
    reply = ctx.http.post("/v1/acp/sessions/import", {"harness": "test-acp-full", "session_id": "fake-no-such-session"}, timeout=60)
    expect(reply.status == 422 and reply.json.get("code") == "import_failed" and isinstance(reply.json.get("error"), str), f"import of an unknown session: HTTP {reply.status}", reply.raw[:300].decode("utf-8", "replace"))
    expect({s["id"] for s in ctx.http.get("/v1/acp/sessions").json["sessions"]} == before, "a failed import must create nothing")
    for body in ({}, {"harness": "test-acp-full"}, {"session_id": "x"}, {"harness": "no-such-harness", "session_id": "x"}, {"harness": "test-acp-full", "session_id": 5}):
        reply = ctx.http.post("/v1/acp/sessions/import", body)
        expect(reply.status == 400, f"import {json.dumps(body)}: HTTP {reply.status}", reply.raw[:200].decode("utf-8", "replace"))


def fork_enabled(ctx):
    return "fork" in (ctx.limits.get("unstable") or [])


@check
def fork_flag_off(ctx):
    """docs/ACP.md 6.8: without the capability flag there is no fork route (404 not_found)."""
    if fork_enabled(ctx):
        raise Skip("the fork capability flag is on in this server")
    sid, acp_id = session_with_history(ctx, words=("not forkable",))
    reply = ctx.http.post(f"/v1/acp/sessions/{sid}/fork?client={CLIENT}", {})
    expect(reply.status == 404 and reply.json.get("code") == "not_found", f"fork with the flag off: HTTP {reply.status}", reply.raw[:200].decode("utf-8", "replace"))
    expect(not [e for e in ctx.harnesses()["harnesses"] if e.get("fork")], "no harness entry says fork:true while the flag is off")


@check
def fork_copy(ctx):
    """docs/ACP.md 6.8 (flag on): a parked copy with the source's transcript and the adapter's forked session; the source is untouched."""
    if not fork_enabled(ctx):
        raise Skip("the fork capability flag is off in this server")
    sid = ctx.create("test-acp-full")
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    ctx.turn(sid, fake(remember="saffron", chunks=["noted"]))
    ctx.turn(sid, "to be forked")
    source_acp = ctx.snap(sid)["acp"]["session_id"]
    reply = ctx.http.post(f"/v1/acp/sessions/{sid}/fork?client={CLIENT}", {"title": marked("fork")}, timeout=60)
    expect(reply.status == 201 and reply.json.get("state") == "parked" and reply.json.get("forked_from") == sid and SESSION_ID.fullmatch(str(reply.json.get("id"))),
           f"fork: HTTP {reply.status}", reply.raw[:300].decode("utf-8", "replace"))
    forked = reply.json["id"]
    ctx.sessions.append(forked)
    snap = ctx.snap(forked)
    expect(snap["state"] == "parked" and snap["acp"]["session_id"] not in (None, source_acp) and snap["harness"] == "test-acp-full", "the forked session", snap)
    events = ctx.all_events(forked)[0]
    marks = hosts(events, "forked")
    expect(len(marks) == 1 and marks[0]["event"].get("from") == sid, "host forked event", [e["event"] for e in marks])
    expect("to be forked" in json.dumps([e["msg"] for e in events if e["kind"] == "client"]) and "noted" in text_of(events), "the source's transcript is copied")
    ctx.attach(forked)
    rpc_id, again = ctx.turn(forked, fake(recall=True), timeout=40)
    expect(stop_reason(again, rpc_id) == "end_turn" and "saffron" in text_of(again), "the fork keeps the conversation memory", text_of(again))
    rpc_id, source = ctx.turn(sid, "the source goes on")
    expect(stop_reason(source, rpc_id) == "end_turn", "the source is untouched")
    plain = ctx.create("test-acp")  # no sessionCapabilities.fork
    ctx.wait_state(plain, "idle")
    ctx.attach(plain)
    reply = ctx.http.post(f"/v1/acp/sessions/{plain}/fork?client={CLIENT}", {})
    expect(reply.status == 400 and reply.json.get("code") == "unsupported", "fork of an adapter without it", reply.json)
    busy = ctx.create("test-acp-full")
    started_turn(ctx, busy, fake(fault="hang_cancelable"))
    reply = ctx.http.post(f"/v1/acp/sessions/{busy}/fork?client={CLIENT}", {})
    expect(reply.status == 409 and reply.json.get("code") == "turn_active", "fork while a turn runs", reply.json)


@check
def limits(ctx):
    lim = ctx.limits
    # sessions cap
    made = []
    for _ in range(lim["max_sessions"]):
        made.append(ctx.create(title="cap"))
    r = ctx.http.post("/v1/acp/sessions", {"harness": HARNESS}, headers={"Idempotency-Key": secrets.token_urlsafe(16)})
    expect(r.status == 409 and r.json.get("code") == "too_many_sessions", f"create over max_sessions: HTTP {r.status}", r.raw[:200].decode("utf-8", "replace"))
    gone = [sid for sid in made if deleted_ok(ctx, sid)]
    ctx.sessions = [s for s in ctx.sessions if s not in gone]  # a session whose delete failed stays owned: clean_up tries it again and reports it
    expect(len(gone) == len(made), f"the {len(made) - len(gone)} sessions made for the cap were not deleted")
    # long-poll cap
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    head = ctx.events(sid, 0, 0)["head"]
    results = []

    def poll():
        try:
            r = ctx.http.get(f"/v1/acp/sessions/{sid}/events?after={head}&wait=4", timeout=30)
            results.append(r)
        except Exception as error:
            results.append(error)

    threads = [threading.Thread(target=poll) for _ in range(lim["long_polls"] + 2)]
    for t in threads:
        t.start()
        time.sleep(0.05)
    for t in threads:
        t.join(30)
    busy = [r for r in results if isinstance(r, Reply) and r.status == 503]
    okay = [r for r in results if isinstance(r, Reply) and r.status == 200]
    expect(len(okay) == lim["long_polls"] and len(busy) == 2, f"{len(okay)} ok and {len(busy)} busy of {len(results)} polls (cap {lim['long_polls']})", [getattr(r, "status", repr(r)) for r in results])
    expect(all(r.json.get("code") == "busy" and r.json.get("retry_after") for r in busy), "503 busy needs code and retry_after", busy[0].raw)
    expect(ctx.http.get(f"/v1/acp/sessions/{sid}/events?after={head}").status == 200, "a normal poll right after the busy ones")
    # body cap
    big = b'{"jsonrpc":"2.0","id":"big","method":"session/prompt","params":{"prompt":[{"type":"text","text":"' + b"a" * (9 << 20) + b'"}]}}'
    ctx.attach(sid)
    r = ctx.http.post(f"/v1/acp/sessions/{sid}/rpc?client={CLIENT}", raw_body=big, timeout=60)
    expect(r.status in (413, 400), f"a 9 MiB body: HTTP {r.status}")
    if r.status == 413:
        expect(r.json.get("code") == "too_large", "413 code", r.json)
    # pending cap
    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    head = ctx.events(sid, 0, 0, 1)["head"]
    ctx.prompt(sid, fake(fault="pending_flood"))
    events, _ = ctx.follow(sid, lambda ev: hosts(ev, "protocol_error") or hosts(ev, "adapter_exited"), after=head, timeout=30)
    expect(hosts(events, "protocol_error"), "more than max_pending requests must end the adapter with protocol_error", [event_name(e) for e in events][:20])
    expect(len([e for e in events if e["kind"] == "request"]) <= lim["max_pending"], "more requests were accepted than max_pending")
    expect(ctx.wait_state(sid, "parked", timeout=15)["pending"] == [], "pending after the adapter ended")


@check
def jobs_unchanged(ctx):
    """A session beside jobs: jobs still pass; the app serializes (a job waits behind a running turn, parks an idle adapter)."""
    def submit(script):
        r = ctx.http.post("/v1/jobs", {"harness": "test-shell", "prompt": script, "timeout": 60}, headers={"Idempotency-Key": secrets.token_urlsafe(16)})
        expect(r.status == 201, f"submit job: HTTP {r.status}", r.raw[:200].decode("utf-8", "replace"))
        ctx.jobs.append(r.json["id"])
        return r.json["id"]

    def job(jid):
        return ctx.http.get(f"/v1/jobs/{jid}").json

    def wait_job(jid, limit=40):
        end = time.monotonic() + limit
        while time.monotonic() < end:
            j = job(jid)
            if j["state"] not in ("queued", "running"):
                return j
            time.sleep(0.2)
        raise AssertionError("job did not finish: " + json.dumps(job(jid))[:300])

    sid = ctx.create()
    ctx.wait_state(sid, "idle")
    ctx.attach(sid)
    ctx.turn(sid, "idle now")
    backend = ctx.backend
    j = wait_job(submit("echo job-while-idle"))
    expect(j["state"] == "exited" and j["exit"] == 0 and "job-while-idle" in j["log_tail"], "job beside an idle session", j)
    if backend == "app":
        snap = ctx.wait_state(sid, ("parked", "idle"))
        # the idle adapter must not be killed by the job's sweep without notice: either parked on purpose or untouched
        why = [e["event"].get("why") for e in ctx.all_events(sid)[0] if host_type(e) == "parked"]
        expect(snap["state"] == "parked" and why and why[-1] == "preempted" or snap["state"] == "idle", "idle adapter and a job", {"state": snap["state"], "why": why})
        head = ctx.events(sid, 0, 0, 1)["head"]
        rpc_id = ctx.prompt(sid, fake(chunks=25, delay=0.2))
        ctx.wait_state(sid, "running")
        jid = submit("echo after-turn")
        time.sleep(2.0)
        expect(job(jid)["state"] == "queued", "in app mode a job must wait behind a running turn", job(jid))
        events, _ = ctx.follow(sid, lambda ev: any(host_type(e) == "turn_ended" for e in ev), after=head, timeout=30)
        expect(stop_reason(events, rpc_id) == "end_turn", "the turn was disturbed by the waiting job")
        j = wait_job(jid)
        expect(j["state"] == "exited" and j["exit"] == 0, "the job after the turn", j)
    else:
        rpc_id = ctx.prompt(sid, fake(chunks=15, delay=0.2))
        ctx.wait_state(sid, "running")
        j = wait_job(submit("echo during-turn"))
        expect(j["state"] == "exited" and j["exit"] == 0 and "during-turn" in j["log_tail"], "in Linux mode a job runs beside a running turn", j)
        ctx.wait_state(sid, "idle", timeout=30)
    health = ctx.http.get("/v1/health").json
    expect(health["ok"] is True and "harnesses" in health and "acp" in health, "health keeps its job fields and adds acp", list(health))


# ---------------------------------------------------------------------------------------------------------
def deleted_ok(ctx, sid):
    """True only when the host confirms the delete (200) or says the session is already gone (404); a refusal (409 not_stopped, 500) or a
    transport failure is False."""
    try:
        return ctx.delete(sid) in (200, 404)
    except Exception:
        return False


def clean_up(ctx):
    """Deletes every session this check made. Returns the ids whose delete was refused or failed; those stay in ctx.sessions (still ours)."""
    left = [sid for sid in list(ctx.sessions) if not deleted_ok(ctx, sid)]
    ctx.sessions[:] = left
    return left


def is_ours(item):
    """A session this suite made: a test-acp* harness and the MARK every session of this suite carries in its title."""
    return (isinstance(item, dict) and str(item.get("harness") or "").startswith("test-acp") and str(item.get("title") or "").startswith(MARK)
            and isinstance(item.get("id"), str))


def purge(ctx):
    """Remove what an earlier, aborted run of this suite left, so max_sessions has room: only sessions that is_ours() says this suite
    made. Any other session of the backend, whoever controls it, is left alone."""
    try:
        listed = ctx.http.get("/v1/acp/sessions").json["sessions"]
    except Exception:
        return
    for item in listed:
        if not is_ours(item):
            continue
        try:
            ctx.delete(item["id"])
        except Exception:
            pass
    for jid in list(ctx.jobs):
        try:
            ctx.http.post(f"/v1/jobs/{jid}/cancel", {})
        except Exception:
            pass
    ctx.jobs.clear()


def verify_test_backend(ctx):
    """Before anything is changed, with or without --only: the backend must say it is a disposable test backend (the test-acp harness
    and the short timers). Reads the harness list only; raises NotATestBackend."""
    try:
        data = ctx.harnesses()
    except Exception as error:
        raise NotATestBackend(f"cannot read the harness list ({error}): nothing was changed on this backend") from None
    problem = test_mode_problem(data)
    if problem:
        raise NotATestBackend(f"{problem}: nothing was changed on this backend")


def run(ctx, only=None, output=None):
    """Runs the checks; returns [{check, result, seconds, detail}] and appends each line to output if given. Raises NotATestBackend,
    before it changes anything, if the backend is not a disposable test backend."""
    verify_test_backend(ctx)
    purge(ctx)
    results = []
    for function in CHECKS:
        if only and function.__name__ not in only:
            continue
        start = time.monotonic()
        try:
            function(ctx)
            result, detail = "PASS", None
        except Skip as skipped:
            result, detail = "SKIP", str(skipped)
        except AssertionError as error:
            result, detail = "FAIL", str(error)
        except Exception as error:  # a server that breaks a check must not stop the others
            result, detail = "FAIL", f"{type(error).__name__}: {error}"
        left = clean_up(ctx)
        if left:  # the functional result stands in the detail, but a check that leaves its session behind is not a pass
            result, detail = "FAIL", f"clean-up failed for {len(left)} session(s) {left}" + (f"; the check itself: {result} {detail}" if result != "PASS" else "")
        line = {"check": function.__name__, "result": result, "seconds": round(time.monotonic() - start, 1), "detail": detail,
                "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        results.append(line)
        print(json.dumps(line), flush=True)
        if output:
            with open(output, "a") as handle:
                handle.write(json.dumps(line) + "\n")
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", required=True)
    parser.add_argument("--token-file", required=True)
    parser.add_argument("--prefix", default="", help="path prefix of the backend, e.g. /vm through the phone listener")
    parser.add_argument("--front-door", action="store_true", help="the url is the phone listener or the phonelink.py bridge, not a backend (see Context)")
    parser.add_argument("--output")
    parser.add_argument("--only", nargs="+", choices=[f.__name__ for f in CHECKS])
    parser.add_argument("--allow-remote", action="store_true")
    args = parser.parse_args()
    token = pathlib.Path(os.path.expanduser(args.token_file)).read_text().strip()
    try:
        results = run(Context(args.url, token, prefix=args.prefix, allow_remote=args.allow_remote, front_door=args.front_door), args.only, args.output)
    except NotATestBackend as error:
        print(f"acp_conformance: {error}", file=sys.stderr)
        return 2
    failed = [r for r in results if r["result"] == "FAIL"]
    skipped = [r for r in results if r["result"] == "SKIP"]
    print(f"{len(results) - len(failed) - len(skipped)} passed, {len(failed)} failed, {len(skipped)} skipped", file=sys.stderr)
    return 1 if failed else (3 if args.only or skipped else 0)


if __name__ == "__main__":
    sys.exit(main())
