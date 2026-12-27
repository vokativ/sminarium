"""A stub of the phone-facing ACP routes (docs/ACP.md sections 4 to 7), in-process, for the client tests.

It keeps real session state (a numbered log, a controller, pending requests, idempotency keys, a trimmed tail) so the client's
paths run against something that behaves like a host, and it can misbehave on command: drop a connection before or after it
handled a request, answer a chosen status, hold a request, cut a reply short, repeat events the client already has.

Not a host: no adapter, no redaction, a transcript compaction reduced to the chunk-merge rule. The conformance run
(lab/client/acp_conformance.py) is what checks the real backends.
"""
import base64
import collections
import http.server
import io
import json
import socket
import tarfile
import threading
import time
import urllib.parse

HARNESSES = ("test-acp", "omp")


class Session:
    def __init__(self, session_id, harness, title):
        self.id, self.harness, self.title = session_id, harness, title
        self.created = self.updated = time.time()
        self.state, self.error, self.epoch = "starting", None, 1
        self.log, self.next_seq, self.tail = [], 1, 1
        self.controller = None
        self.rpc = {}  # JSON-RPC id -> (body, seq)
        self.pending = {}  # request id -> {"frame", "since", "answered"}
        self.turn = None
        self.last_turn = None
        self.cancel = threading.Event()
        self.counter = 0
        self.uploaded = {}  # work-directory name -> bytes (POST files)

    @property
    def head(self):
        return self.next_seq - 1


class Stub:
    def __init__(self, token="stub-token-" + "s" * 40, max_polls=8):
        self.token = token
        self.cond = threading.Condition()
        self.sessions = {}
        self.keys = {}
        self.requests = []  # every request handled: dict(method, path, query, body, headers)
        self.faults = collections.deque()
        self.max_polls, self.polls = max_polls, 0
        self.overlap = 0  # events <= after repeated at the head of each page (duplicate delivery)
        self.start_delay = 0.0
        self.fail_start = False
        self.tar_cut = False
        self.tar_type = "application/x-tar"
        self.turn_delay = 0.03
        self.ids = 0
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self.handler())
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        with self.cond:
            for session in self.sessions.values():
                session.cancel.set()
            self.cond.notify_all()

    # -- faults ---------------------------------------------------------------------------------------------------------

    def fault(self, action, match="", method=None, count=1, **options):
        """Apply `action` to the next `count` requests whose path contains `match` (and method, if given):
        reset (drop the connection, nothing handled), lose_reply (handle it, then drop the connection), status (answer
        options['status'] with options['body']), hold (sleep options['seconds'] before handling), cut (events or files: send
        half of the reply and close)."""
        with self.cond:
            for _ in range(count):
                self.faults.append(dict(options, action=action, match=match, method=method))

    def take_fault(self, method, path):
        with self.cond:
            for item in self.faults:
                if item["match"] in path and item["method"] in (None, method):
                    self.faults.remove(item)
                    return item
        return None

    # -- log ------------------------------------------------------------------------------------------------------------

    def new_session(self, harness="test-acp", title=None):
        with self.cond:
            self.ids += 1
            session = Session("%016x" % (0xabc0000000000000 + self.ids), harness, title)
            self.sessions[session.id] = session
            self.emit(session, "host", event={"type": "session_created"})
        return session

    def emit(self, session, kind, **fields):
        """Append an event (the caller holds self.cond or is single-threaded in a test) and wake the long-polls."""
        event = dict({"seq": session.next_seq, "t": time.time(), "epoch": session.epoch, "kind": kind}, **fields)
        session.next_seq += 1
        session.log.append(event)
        session.updated = event["t"]
        self.cond.notify_all()
        return event

    def say(self, session, text, message_id="m1"):
        with self.cond:
            return self.emit(session, "update", msg={"jsonrpc": "2.0", "method": "session/update", "params": {
                "sessionId": "acp-" + session.id, "update": {"sessionUpdate": "agent_message_chunk", "messageId": message_id,
                                                              "content": {"type": "text", "text": text}}}})

    def trim(self, session, upto):
        """Drop events with seq <= upto (the host's log cap): tail moves up."""
        with self.cond:
            session.log = [event for event in session.log if event["seq"] > upto]
            session.tail = session.log[0]["seq"] if session.log else session.next_seq

    def set_state(self, session, state, **host):
        with self.cond:
            session.state = state
            self.emit(session, "host", event=dict({"type": "state"}, state=state, **host))

    def make_ready(self, session):
        with self.cond:
            session.state = "idle"
            self.emit(session, "host", event={"type": "session_ready"})

    # -- views ------------------------------------------------------------------------------------------------------------

    def snapshot(self, session, lite=False):
        pending = [{"request_id": rid, "kind": "permission", "since": item["since"], "expires": item["since"] + 86400,
                    **({} if lite else {"frame": item["frame"]})} for rid, item in session.pending.items() if not item["answered"]]
        snap = {"id": session.id, "harness": session.harness, "title": session.title, "created": session.created, "updated": session.updated,
                "state": session.state, "attention": "permission" if pending else "none", "epoch": session.epoch, "head": session.head,
                "tail": session.tail, "adapter": {"name": "stub", "version": "1", "pid_alive": True}, "controller": session.controller,
                "turn": session.turn, "last_turn": session.last_turn, "pending": pending, "error": session.error, "parked_at": None,
                "queue_reason": None}
        return snap

    def transcript(self, session, before, limit):
        events = [event for event in session.log if before is None or event["seq"] < before]
        merged = []
        for event in events:
            update = ((event.get("msg") or {}).get("params") or {}).get("update") or {}
            if (merged and event["kind"] == "update" and update.get("sessionUpdate") == "agent_message_chunk"):
                last = merged[-1]
                before_update = ((last.get("msg") or {}).get("params") or {}).get("update") or {}
                if last["kind"] == "update" and before_update.get("sessionUpdate") == "agent_message_chunk" \
                        and before_update.get("messageId") == update.get("messageId"):
                    folded = (before_update.get("_meta") or {}).get("phoneagent/folded", [last["seq"], last["seq"]])
                    before_update["content"] = {"type": "text", "text": before_update["content"]["text"] + update["content"]["text"]}
                    before_update["_meta"] = {"phoneagent/folded": [folded[0], event["seq"]]}
                    last["seq"] = event["seq"]
                    continue
            merged.append(json.loads(json.dumps(event)))
        page = merged[-limit:]
        return {"head": session.head, "tail": session.tail, "more": len(merged) > len(page), "events": page}

    # -- turns ------------------------------------------------------------------------------------------------------------

    def run_turn(self, session, rpc_id, text):
        def finish(stop):
            with self.cond:
                self.emit(session, "response", msg={"jsonrpc": "2.0", "id": rpc_id, "result": {"stopReason": stop}})
                self.emit(session, "host", event={"type": "turn_ended", "request_id": rpc_id, "stop_reason": stop})
                session.last_turn = {"seq": session.turn["seq"], "stop_reason": stop, "started": session.turn["started"], "ended": time.time(),
                                     "seconds": 0.1, "usage": None, "error": None}
                session.turn = None
                session.state = "idle"
                session.pending = {key: item for key, item in session.pending.items() if item["answered"]}
                self.cond.notify_all()

        try:
            session.cancel.clear()
            if text.startswith("ask"):
                self.say(session, "may I? ")
                with self.cond:
                    session.counter += 1
                    request_id = "a%d" % session.counter
                    frame = {"jsonrpc": "2.0", "id": request_id, "method": "session/request_permission", "params": {
                        "sessionId": "acp-" + session.id, "toolCall": {"toolCallId": "t1", "title": "Run it"},
                        "options": [{"optionId": "allow-once", "name": "Allow once", "kind": "allow_once"},
                                    {"optionId": "reject-once", "name": "Reject once", "kind": "reject_once"}]}}
                    session.pending[request_id] = {"frame": frame, "since": time.time(), "answered": False, "choice": None}
                    session.state = "requires_action"
                    self.emit(session, "request", msg=frame)
                    while session.pending[request_id]["choice"] is None and not session.cancel.is_set():
                        self.cond.wait(0.05)
                    choice = session.pending[request_id]["choice"]
                    session.state = "running"
                if session.cancel.is_set() and choice is None:
                    finish("cancelled")
                    return
                self.say(session, "allowed" if choice and choice.startswith("allow") else "rejected")
                finish("end_turn")
            elif text.startswith("slow"):
                for number in range(30):
                    if session.cancel.wait(self.turn_delay * 3):
                        finish("cancelled")
                        return
                    self.say(session, "s%d " % number)
                finish("end_turn")
            else:
                self.say(session, "echo: ")
                time.sleep(self.turn_delay)
                self.say(session, text)
                finish("end_turn")
        except Exception:  # a stub bug must show up as a hung turn in the test, with the traceback on stderr
            import traceback
            traceback.print_exc()

    # -- HTTP -------------------------------------------------------------------------------------------------------------

    def handler(self):
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *args):
                pass

            def drop(self):
                try:
                    self.connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                self.close_connection = True

            def send_json(self, status, body, headers=None):
                payload = json.dumps(body).encode()
                self.send_raw(status, payload, "application/json", headers)

            def send_raw(self, status, payload, kind, headers=None, length=None):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                if length is not None or payload is not None:
                    self.send_header("Content-Length", str(len(payload) if length is None else length))
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(payload)

            def error(self, status, code, text="", **extra):
                self.send_json(status, dict({"error": text or code, "code": code}, **extra))

            def run(self):
                parts = urllib.parse.urlsplit(self.path)
                query = {key: values[-1] for key, values in urllib.parse.parse_qs(parts.query, keep_blank_values=True).items()}
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = None
                with stub.cond:
                    stub.requests.append({"method": self.command, "path": parts.path, "query": query, "body": body,
                                          "headers": dict(self.headers.items()), "raw": raw})
                fault = stub.take_fault(self.command, self.path)
                if fault:
                    action = fault["action"]
                    if action == "reset":
                        self.drop()
                        return
                    if action == "status":
                        extra = fault.get("headers") or {}
                        self.send_json(fault["status"], fault.get("body", {"error": "fault", "code": "fault"}), extra)
                        return
                    if action == "hold":
                        time.sleep(fault["seconds"])
                if self.headers.get("Authorization") != "Bearer " + stub.token:
                    self.error(401, "unauthorized")
                    return
                lose = fault is not None and fault["action"] == "lose_reply"
                cut = fault is not None and fault["action"] == "cut"
                if lose:
                    self.wfile = io.BytesIO()  # the request is handled, its reply never leaves
                try:
                    self.route(self.command, parts.path, query, body, cut)
                except BrokenPipeError:
                    return
                if lose:
                    self.drop()

            do_GET = do_POST = run

            def route(self, method, path, query, body, cut):
                segments = [part for part in path.split("/") if part]
                if segments[:2] != ["v1", "acp"] and path != "/v1/health":
                    self.error(404, "not_found")
                    return
                if path == "/v1/health":
                    self.send_json(200, {"ok": True, "acp": {"enabled": True, "harnesses": list(HARNESSES)}})
                elif segments == ["v1", "acp", "harnesses"] and method == "GET":
                    self.send_json(200, {"harnesses": [
                        {"name": "test-acp", "available": True, "adapter": {"name": "fake", "version": "1"}, "signed_in": None},
                        {"name": "omp", "available": False, "reason": "adapter not staged yet", "adapter": None, "signed_in": None}],
                        "limits": {"wait_max": 25}, "backend": "app", "refreshed": query.get("refresh") == "1"})
                elif segments == ["v1", "acp", "sessions"] and method == "POST":
                    self.create(body)
                elif segments == ["v1", "acp", "sessions"] and method == "GET":
                    with stub.cond:
                        items = [session for session in stub.sessions.values()
                                 if query.get("harness") in (None, session.harness) and query.get("state") in (None, session.state)]
                        items.sort(key=lambda session: -session.updated)
                        items = items[:int(query.get("limit", 100))]
                        self.send_json(200, {"sessions": [stub.snapshot(session, lite=True) for session in items]})
                elif len(segments) >= 4 and segments[2] == "sessions":
                    session = stub.sessions.get(segments[3])
                    if session is None:
                        self.error(404, "not_found", "no such session")
                        return
                    self.session_route(method, segments[4:], query, body, session, cut)
                else:
                    self.error(404, "not_found")

            def create(self, body):
                if not isinstance(body, dict) or body.get("harness") not in HARNESSES:
                    self.error(400, "unknown_harness", "unknown or unavailable harness")
                    return
                if body["harness"] == "omp":
                    self.error(400, "unknown_harness", "adapter not staged yet")
                    return
                key = self.headers.get("Idempotency-Key")
                with stub.cond:
                    if key and key in stub.keys:
                        first_body, first_id = stub.keys[key]
                        if first_body != body:
                            self.error(422, "key_reused", "the key was used with another request")
                        else:
                            self.send_json(200, {"id": first_id, "replayed": True})
                        return
                    if len(stub.sessions) >= 3 and body.get("title") == "overflow":
                        self.error(409, "too_many_sessions")
                        return
                    session = stub.new_session(body["harness"], body.get("title"))
                    if key:
                        stub.keys[key] = (body, session.id)
                if stub.fail_start:
                    with stub.cond:
                        session.state = "failed"
                        session.error = {"code": "auth_required", "message": "sign in first"}
                        stub.emit(session, "host", event={"type": "state", "state": "failed"})
                else:
                    threading.Timer(stub.start_delay, stub.make_ready, (session,)).start()
                self.send_json(201, {"id": session.id, "state": session.state})

            def session_route(self, method, tail, query, body, session, cut):
                if tail == [] and method == "GET":
                    with stub.cond:
                        self.send_json(200, stub.snapshot(session))
                elif tail == ["events"] and method == "GET":
                    self.events(query, session, cut)
                elif tail == ["transcript"] and method == "GET":
                    before = int(query["before"]) if "before" in query else None
                    with stub.cond:
                        self.send_json(200, stub.transcript(session, before, int(query.get("limit", 200))))
                elif tail == ["attach"] and method == "POST":
                    with stub.cond:
                        session.controller = {"client": body["client"], "name": body.get("name"), "since": time.time()}
                        stub.emit(session, "host", event={"type": "controller_changed", "client": body["client"], "name": body.get("name")})
                        self.send_json(200, stub.snapshot(session))
                elif tail == ["rpc"] and method == "POST":
                    self.rpc(query, body, session)
                elif tail == ["files"] and method == "POST":
                    self.upload(query, body, session)
                elif tail in (["close"], ["delete"]) and method == "POST":
                    if self.not_controller(query, session):
                        return
                    if tail == ["delete"]:
                        with stub.cond:
                            stub.sessions.pop(session.id, None)
                        self.send_json(200, {"id": session.id, "deleted": True})
                    else:
                        stub.set_state(session, "parked")
                        self.send_json(200, {"id": session.id, "state": "parked"})
                elif tail == ["files"] and method == "GET":
                    self.files(cut)
                else:
                    self.error(404, "not_found")

            def not_controller(self, query, session):
                client = query.get("client")
                if client is None:
                    self.error(400, "bad_request", "client is required")
                    return True
                if session.controller is not None and session.controller["client"] != client:
                    self.error(409, "not_controller", "another phone controls this session", controller=session.controller)
                    return True
                return False

            def events(self, query, session, cut):
                try:
                    after = int(query.get("after", 0))
                    wait = min(25.0, float(query.get("wait", 0)))
                    limit = min(1000, int(query.get("limit", 200)))
                except ValueError:
                    self.error(400, "bad_request")
                    return
                with stub.cond:
                    if after > session.head:
                        self.error(400, "bad_cursor", "after is beyond head")
                        return
                    if wait > 0:
                        if stub.polls >= stub.max_polls:
                            self.error(503, "busy", "too many long-polls", retry_after=1)
                            return
                        stub.polls += 1
                    try:
                        end = time.monotonic() + wait
                        while session.head <= after and wait > 0 and time.monotonic() < end and after + 1 >= session.tail:
                            stub.cond.wait(min(0.05, max(0.0, end - time.monotonic())))
                    finally:
                        if wait > 0:
                            stub.polls -= 1
                    gap = after + 1 < session.tail
                    events = [] if gap else [event for event in session.log if event["seq"] > after][:limit]
                    if stub.overlap and not gap:
                        older = [event for event in session.log if event["seq"] <= after][-stub.overlap:]
                        events = older + events
                    page = {"head": session.head, "tail": session.tail, "gap": gap, "epoch": session.epoch, "state": session.state,
                            "events": events}
                payload = json.dumps(page).encode()
                if cut:
                    self.send_raw(200, payload[:len(payload) // 2], "application/json", length=len(payload))
                else:
                    self.send_raw(200, payload, "application/json")

            def upload(self, query, body, session):
                """POST files: stores into session.uploaded, never over a name that exists (x.ext, x-2.ext, ...)."""
                if self.not_controller(query, session):
                    return
                files = body.get("files") if isinstance(body, dict) else None
                if not isinstance(files, dict) or not files or len(files) > 16:
                    self.error(400, "bad_request", "files: a map of name to base64, 1 to 16")
                    return
                try:
                    data = {name: base64.b64decode(text, validate=True) for name, text in files.items()}
                except (ValueError, TypeError):
                    self.error(400, "bad_request", "bad base64")
                    return
                out = []
                with stub.cond:
                    for name, raw in data.items():
                        stem, dot, extension = name.rpartition(".") if "." in name.strip(".") else (name, "", "")
                        taken, number = name, 1
                        while taken in session.uploaded:
                            number += 1
                            taken = f"{stem}-{number}{dot}{extension}"
                        session.uploaded[taken] = raw
                        path = "/work/" + taken
                        out.append({"name": taken, "path": path, "uri": "file://" + urllib.parse.quote(path), "size": len(raw), "renamed": number > 1})
                self.send_json(200, {"files": out})

            def rpc(self, query, frame, session):
                if self.not_controller(query, session):
                    return
                if not isinstance(frame, dict) or frame.get("jsonrpc") != "2.0":
                    self.error(400, "bad_request", "not a JSON-RPC 2.0 frame")
                    return
                method, rpc_id = frame.get("method"), frame.get("id")
                with stub.cond:
                    if method == "session/prompt":
                        if rpc_id in session.rpc:
                            first, seq = session.rpc[rpc_id]
                            if first != frame:
                                self.error(422, "id_reused", "the id was used with another frame")
                            else:
                                self.send_json(202, {"accepted": True, "seq": seq, "replayed": True})
                            return
                        if session.state in ("running", "requires_action"):
                            self.error(409, "turn_active", "a turn is running")
                            return
                        blocks = (frame.get("params") or {}).get("prompt")
                        if not blocks:
                            self.error(400, "bad_request", "an empty prompt")
                            return
                        if any(block.get("type") not in ("text", "resource_link") for block in blocks):
                            self.error(400, "unsupported_content", "this adapter takes no such content")
                            return
                        event = stub.emit(session, "client", client=query["client"], msg=frame)
                        session.rpc[rpc_id] = (frame, event["seq"])
                        session.turn = {"seq": event["seq"], "started": time.time(), "request_id": rpc_id}
                        session.state = "running"
                        text = " ".join(block.get("text", "") for block in blocks if block.get("type") == "text")
                        threading.Thread(target=stub.run_turn, args=(session, rpc_id, text), daemon=True).start()
                        self.send_json(202, {"accepted": True, "seq": event["seq"]})
                    elif method == "session/cancel":
                        event = stub.emit(session, "client", client=query["client"], msg=frame)
                        session.cancel.set()
                        self.send_json(202, {"accepted": True, "seq": event["seq"]})
                    elif method in ("session/set_mode", "session/set_config_option"):
                        if rpc_id in session.rpc:
                            first, seq = session.rpc[rpc_id]
                            self.send_json(202, {"accepted": True, "seq": seq, "replayed": True})
                            return
                        event = stub.emit(session, "client", client=query["client"], msg=frame)
                        session.rpc[rpc_id] = (frame, event["seq"])
                        stub.emit(session, "response", msg={"jsonrpc": "2.0", "id": rpc_id, "result": {}})
                        self.send_json(202, {"accepted": True, "seq": event["seq"]})
                    elif method is None and rpc_id in session.pending:
                        item = session.pending[rpc_id]
                        if item["answered"]:
                            self.error(409, "already_answered", "the request was answered")
                            return
                        outcome = (frame.get("result") or {}).get("outcome") or {}
                        options = [option["optionId"] for option in item["frame"]["params"]["options"]]
                        if outcome.get("outcome") == "selected" and outcome.get("optionId") not in options:
                            self.error(400, "bad_option", "not one of the request's options")
                            return
                        item["answered"] = True
                        item["choice"] = outcome.get("optionId") or "cancelled"
                        event = stub.emit(session, "client", client=query["client"], msg=frame)
                        stub.emit(session, "host", event={"type": "request_resolved", "request_id": rpc_id, "by": query["client"],
                                                          "outcome": outcome})
                        self.send_json(202, {"accepted": True, "seq": event["seq"]})
                    else:
                        self.error(400, "unsupported_method", "not a frame the host forwards")

            def files(self, cut):
                buffer = io.BytesIO()
                with tarfile.open(fileobj=buffer, mode="w", format=tarfile.GNU_FORMAT) as archive:
                    data = b"hello from the work directory\n"
                    info = tarfile.TarInfo("hello.txt")
                    info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))
                payload = buffer.getvalue()
                if cut or stub.tar_cut:
                    payload = payload[:512 + 512]  # the header and the data block, no end-of-archive marker
                # No Content-Length, as the real hosts: a stream read to the end of the connection.
                self.send_response(200)
                self.send_header("Content-Type", stub.tar_type)
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(payload)

        return Handler
