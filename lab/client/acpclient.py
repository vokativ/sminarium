#!/usr/bin/env python3
"""acpclient: client for the ACP session API in docs/ACP.md (the app's JobServer, agentd in the Linux VM, or either one
through the phonelink.py bridge).

Library:
    client = AcpClient("http://127.0.0.1:8765", token_file="~/.config/phone-based-agent/vm/agentd-token")
    session = Session.create(client, "pi", title="demo")       # POST /v1/acp/sessions with an Idempotency-Key
    session.wait_state("idle")                                  # the adapter starts in the background
    turn = session.run_turn("Write hello.txt")                  # the events of that turn, in order
    for event in client.follow(session.id, after=0):            # the cursor long-poll, with docs/ACP.md section 5's reconnect rules
        ...

The reconnect discipline (docs/ACP.md section 5) lives in Follower: the cursor is kept across failures, a failed or silent
request is retried with jittered, capped backoff, an empty answer counts as "the host is alive", an event with a seq the
client already has is dropped (never delivered twice), a `gap` answer (or a hole in the numbers) is healed by fetching the
transcript and continuing from its head, `503 busy` waits the host's retry_after. Nothing is lost and nothing repeats.

CLI (the token is read from a file and never printed; --json prints raw JSON, follow --json one event per line):
    acpclient.py [--url URL] [--prefix /vm] [--token-file FILE] [--client-id ID] [--take-over] COMMAND
    harnesses [--refresh] | create HARNESS [--title T] [--config K=V ...] [--no-forms] [--no-boolean] [--file NAME=PATH ...] [--key K]
    list [--harness H] [--state S] [--limit N] | show ID | attach ID [--name N]
    prompt ID TEXT... [--image PATH ...] [--link URI ...] [--follow] | follow ID [--after SEQ] [--until-turn-end] [--timeout S]
    answer ID REQUEST (OPTION_ID | --cancel | --accept [--content JSON] | --decline | --dismiss)
    cancel ID | mode ID MODE | config ID CONFIG VALUE | transcript ID [--before SEQ] [--limit N]
    close ID | delete ID | files ID OUT.tar

Exit codes: 0 ok; 1 a request failed (network, HTTP, bad reply); 2 usage; 3 timeout; 4 the turn or session ended badly (a stop
reason other than end_turn, or state failed); 5 another phone controls the session (rerun with --take-over); 130 interrupted.

The connection is plain HTTP with a bearer token, so the client refuses any host but loopback unless allow_remote is set
(--allow-remote). It ignores proxy variables and never follows redirects, so the token goes to that host only. Through the
phonelink.py bridge the token is not checked (any file will do) and --prefix /vm picks Linux mode.
"""
import argparse
import base64
import contextlib
import json
import mimetypes
import os
import pathlib
import random
import re
import secrets
import signal
import sys
import tarfile
import tempfile
import threading
import time

import jobclient
from jobclient import ApiError, JobClient, complete_tar

DEFAULT_URL = jobclient.DEFAULT_URL
DEFAULT_CLIENT_ID_FILE = os.path.join(os.path.dirname(jobclient.DEFAULT_TOKEN_FILE), "acp-client-id")
SESSION_ID = re.compile(r"[0-9a-f]{16}")
CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{16,64}")
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
IDEMPOTENCY_KEY = jobclient.IDEMPOTENCY_KEY
LONG_POLL_MAX = 25  # docs/ACP.md section 5.2
POLL_SLACK = 20  # seconds a held request may take beyond its wait (network, the phone listener, the host's 250 ms wake-up)
_NO_SESSION = object()  # AcpClient._path: a route that is not under a session
LONG_OPERATION_TIMEOUT = 200  # seconds: import and fork may run for minutes; the app's connection for them lives 180 s (JobServer.LONG_OPERATION_SECONDS), the broker's worst case is 170 s (docs/ACP.md 6.7)

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_TIMEOUT, EXIT_BAD_TURN, EXIT_NOT_CONTROLLER, EXIT_INTERRUPTED = 0, 1, 2, 3, 4, 5, 130


# What the phone's front door (PhoneListener, phonelink.route_allowed) takes in a query value: these characters as they are, and a percent-escape
# of any other printable ASCII character except "%" itself ("%25", "%2E", "%2F" and "%7F" are refused there so nothing is decoded twice or spells
# "..", review round 3 CLIENT-06). urllib's urlencode turns "/" into "%2F", which the door refuses, so queries are built here instead.
_QUERY_PLAIN = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~@:,/-")


def query_value(value):
    """One query value in the form the phone's front door takes: `/` stays, "+" "=" "&" "#" space and other printable characters are percent-escaped
    (so the host's single decoding gives back exactly `value`). A "%", a control or non-ASCII character cannot be carried through the door: ValueError."""
    text = str(value)
    out = []
    for char in text:
        if char in _QUERY_PLAIN:
            out.append(char)
        elif " " <= char <= "~" and char != "%":
            out.append("%%%02X" % ord(char))
        else:
            raise ValueError(f"the phone cannot carry this character in a query value: {char!r}")
    return "".join(out)


class AcpApiError(ApiError):
    """A refusal with the host's machine-readable code (docs/ACP.md section 11): `code` is its snake_case text or None."""

    def __init__(self, status, message, body=None):
        super().__init__(status, message, body)
        self.code = body.get("code") if isinstance(body, dict) else None
        self.retry_after = body.get("retry_after") if isinstance(body, dict) else None


class NotController(AcpApiError):
    """409 not_controller: another phone controls the session; `controller` is who. attach() takes over (latest wins)."""

    @property
    def controller(self):
        return self.body.get("controller") if isinstance(self.body, dict) else None


def _wrap(error):
    """An ApiError from jobclient as the matching AcpApiError."""
    if isinstance(error, AcpApiError):
        return error
    body = error.body
    cls = NotController if error.status == 409 and isinstance(body, dict) and body.get("code") == "not_controller" else AcpApiError
    return cls(error.status, error.message, body)


def _refused(error):
    """Whether the host answered a create with a final no (so it made nothing): an HTTP answer below 500 that is not "still handling the
    first try". No answer, a timeout, a 5xx or a reply with no id leave the question open."""
    return isinstance(error, ApiError) and error.status is not None and error.status < 500 and getattr(error, "code", None) != "idempotency_pending"


@contextlib.contextmanager
def _deferred_interrupts():
    """Holds SIGINT, SIGTERM and SIGHUP back while a request that makes a session is on the wire (main thread only), so that the id of the session
    is recorded before the interrupt is raised as KeyboardInterrupt, right after the block. A second signal raises at once: the wait is over and the
    session may be lost, which the caller's message names. Whatever the block raises, a held signal still wins. The three handlers are swapped with
    the signals blocked, going in and coming out, so a signal that arrives while they are being swapped waits for the swap to finish instead of
    leaving one of them replaced."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    numbers = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    held = []

    def hold(number, frame):
        if held:
            raise KeyboardInterrupt(signal.Signals(number).name)
        held.append(number)
        print("acpclient: interrupt noted; waiting for the host's answer so the new session can be deleted (send it again to stop waiting)", file=sys.stderr)

    def swap(handlers, replaced):
        """Installs `handlers` ({number: handler}) with the three signals blocked, noting what was there in `replaced` as it goes; the signals are
        let through only after every handler is in place, and a signal that raises on the way out leaves `replaced` complete."""
        before = signal.pthread_sigmask(signal.SIG_BLOCK, numbers)
        try:
            for number, handler in handlers.items():
                replaced[number] = signal.signal(number, handler)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, before)

    saved = {}
    try:
        swap({number: hold for number in numbers}, saved)
        yield
    finally:
        originals = dict(saved)
        for number, handler in originals.items():
            signal.signal(number, handler)  # plain restore: nothing here can be cut by a signal that is not blocked
        if held:
            raise KeyboardInterrupt(signal.Signals(held[0]).name)


def is_transient(error):
    """Whether repeating the same request later can succeed: no answer, a dropped connection, a listener or host that is busy,
    restarting or unreachable. Refusals that a retry cannot change (401, 403, 404, 400, 409, 413, 422, a backend with no ACP,
    a Linux mode that is not enrolled) are not."""
    if isinstance(error, TimeoutError):
        return True
    if not isinstance(error, ApiError):
        return False
    if error.status is None:
        return True
    code = error.body.get("code") if isinstance(error.body, dict) else None
    if code in ("acp_disabled", "not_enrolled"):
        return False
    return error.status in (500, 502, 503, 504)


def text_blocks(what):
    """Prompt content blocks from a string (one text block) or a list of blocks (checked to be a non-empty list of objects)."""
    if isinstance(what, str):
        if not what.strip():
            raise ValueError("an empty prompt")
        return [{"type": "text", "text": what}]
    if isinstance(what, (list, tuple)) and what and all(isinstance(block, dict) and isinstance(block.get("type"), str) for block in what):
        return list(what)
    raise ValueError("a prompt is a non-empty string or a non-empty list of content blocks")


def image_block(path):
    """An ACP image content block from a file (base64; the type from the file name)."""
    kind = mimetypes.guess_type(str(path))[0] or ""
    if not kind.startswith("image/"):
        raise ValueError(f"{path}: not an image file name (want .png, .jpg, ...)")
    return {"type": "image", "mimeType": kind, "data": base64.b64encode(pathlib.Path(path).read_bytes()).decode()}


def link_block(uri, name=None):
    return {"type": "resource_link", "uri": uri, "name": name or uri.rsplit("/", 1)[-1] or uri}


def load_client_id(path=None):
    """The phone's own id (docs/ACP.md section 3), made once and kept in a private file."""
    path = pathlib.Path(os.path.expanduser(path or os.environ.get("ACP_CLIENT_ID_FILE") or DEFAULT_CLIENT_ID_FILE))
    try:
        value = path.read_text().strip()
        if CLIENT_ID.fullmatch(value):
            return value
    except FileNotFoundError:
        pass
    value = secrets.token_urlsafe(18)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=".acp-client-id.")
    with os.fdopen(descriptor, "w") as handle:
        handle.write(value + "\n")
    os.replace(name, path)
    return value


class AcpClient(JobClient):
    """Calls docs/ACP.md section 4. prefix is "" for a backend or the app through the bridge, "/vm" for Linux mode through the
    phone listener or the bridge. client_id names this phone (16 to 64 of A-Za-z0-9_-; default: a fresh random one). With
    auto_attach, a mutating call that finds another controller takes control and repeats once (latest wins).

    The client keeps the ids of the sessions it made (create, import, fork) until the host says it deleted them, and `delete_made()`
    deletes exactly those: a test that makes tasks on a real host calls it on every way out (see made() and delete_made())."""

    def __init__(self, url=DEFAULT_URL, token=None, token_file=None, client_id=None, allow_remote=False, prefix="",
                 auto_attach=False, sleep=time.sleep, clock=time.monotonic, rng=None):
        super().__init__(url, token=token, token_file=token_file, allow_remote=allow_remote)
        if client_id is None:
            client_id = secrets.token_urlsafe(18)
        if not CLIENT_ID.fullmatch(client_id):
            raise ValueError("a client id is 16 to 64 characters of A-Z, a-z, 0-9, _ and -")
        if prefix not in ("", "/vm"):
            raise ValueError('prefix is "" (the app, or a backend) or "/vm" (Linux mode through the phone listener)')
        self.client_id, self.prefix, self.auto_attach = client_id, prefix, auto_attach
        self._sleep, self._clock = sleep, clock
        self._rng = rng if rng is not None else random.Random()
        self._made = {}  # session id -> "create" | "import" | "fork": made by this client, not yet seen deleted
        self._unconfirmed = {}  # Idempotency-Key -> create body: a create that got no final answer, so the host may have made it

    def __repr__(self):
        return f"AcpClient({self.url!r}, prefix={self.prefix!r}, client_id={self.client_id!r})"  # never the token

    # -- plumbing -----------------------------------------------------------------------------------------------------

    def _path(self, tail, session_id=_NO_SESSION, query=None):
        if session_id is not _NO_SESSION and (not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id)):
            raise ValueError(f"not a session id: {session_id!r}")
        path = f"{self.prefix}/v1/acp{tail}" if session_id is _NO_SESSION else f"{self.prefix}/v1/acp/sessions/{session_id}{tail}"
        pairs = [(key, value) for key, value in (query or {}).items() if value is not None]
        return path + ("?" + "&".join(f"{key}={query_value(value)}" for key, value in pairs) if pairs else "")

    def acall(self, method, path, body=None, timeout=120, deadline=None, headers=None):
        """JobClient.call with the errors as AcpApiError."""
        try:
            return self.call(method, path, body, timeout=timeout, deadline=deadline, headers=headers)
        except ApiError as error:
            raise _wrap(error) from None

    def backoff(self, failures, cap=15.0, base=0.5):
        """Seconds to wait after `failures` failed attempts in a row: base * 2^(failures-1) up to cap, then jittered to between
        half of that and all of it, so phones that lost the host together do not return together."""
        step = min(cap, base * (2 ** max(0, failures - 1)))
        return step * (0.5 + 0.5 * self._rng.random())

    def _repeating(self, call, attempts, cap=15.0, base=0.5):
        """call() with up to `attempts` tries; a transient failure waits (backoff, or the host's retry_after) and tries again.
        Only for requests that are safe to repeat (idempotency key, JSON-RPC id, or by nature)."""
        failures = 0
        while True:
            try:
                return call()
            except (ApiError, TimeoutError) as error:
                failures += 1
                if not is_transient(error) or failures >= attempts:
                    raise
                delay = self.backoff(failures, cap, base)
                retry_after = getattr(error, "retry_after", None)
                if isinstance(retry_after, (int, float)) and not isinstance(retry_after, bool):
                    delay = max(delay, min(float(retry_after), 60.0))
                self._sleep(delay)

    def health(self, refresh=False):
        return self.acall("GET", f"{self.prefix}/v1/health" + ("?refresh=1" if refresh else ""), timeout=90)

    # -- routes -------------------------------------------------------------------------------------------------------

    def harnesses(self, refresh=False):
        """GET /v1/acp/harnesses: {harnesses:[...], limits, backend}. refresh=True re-probes the adapters (spends no quota)."""
        return self.acall("GET", self._path("/harnesses", query={"refresh": "1" if refresh else None}), timeout=120)

    def create(self, harness, title=None, config=None, features=None, files=None, key=None, attempts=4):
        """POST /v1/acp/sessions. Returns the reply {id, state} (a repeat of the same key: {id, replayed: true}). Every call
        sends an Idempotency-Key (fresh and random unless key is given), so a lost reply is repeated safely: a transient failure
        is retried with the same key, and `409 idempotency_pending` (the first try is still being handled) waits and asks again.
        files maps a relative name to bytes."""
        key = secrets.token_urlsafe(16) if key is None else key
        if not isinstance(key, str) or not IDEMPOTENCY_KEY.fullmatch(key):
            raise ValueError("an Idempotency-Key is 16 to 64 characters of A-Z, a-z, 0-9, _ and -")
        body = {"harness": harness}
        if title is not None:
            body["title"] = title
        if config:
            body["config"] = dict(config)
        if features:
            body["features"] = dict(features)
        if files:
            body["files"] = {name: base64.b64encode(data).decode() for name, data in files.items()}
        self._unconfirmed[key] = body  # kept from before the first byte is sent: a Ctrl-C or a lost reply must not lose the session's id
        try:
            reply = self._post_create(key, body, attempts)
        except (ApiError, TimeoutError) as error:
            if _refused(error):
                self._unconfirmed.pop(key, None)
            raise
        if not isinstance(reply, dict) or not SESSION_ID.fullmatch(str(reply.get("id"))):
            raise AcpApiError(None, "the host's reply to create has no session id", reply)
        self._made[reply["id"]] = "create"  # recorded before the key is dropped: an interrupt between the two lines still leaves a record
        self._unconfirmed.pop(key, None)
        return reply

    def _post_create(self, key, body, attempts):
        failures = 0
        while True:
            try:
                return self.acall("POST", self._path("/sessions"), body, headers={"Idempotency-Key": key})
            except (ApiError, TimeoutError) as error:
                failures += 1
                pending = getattr(error, "code", None) == "idempotency_pending"
                if failures >= attempts or not (pending or is_transient(error)):
                    raise
                self._sleep(1.0 if pending else self.backoff(failures))

    def sessions(self, harness=None, state=None, limit=None, before=None):
        """GET /v1/acp/sessions: the list of snapshot-lites, newest updated first."""
        return self.acall("GET", self._path("/sessions", query={"harness": harness, "state": state, "limit": limit, "before": before}))["sessions"]

    def snapshot(self, session_id):
        return self.acall("GET", self._path("", session_id))

    def events(self, session_id, after=0, wait=0, limit=None):
        """One cursor long-poll: {head, tail, gap, epoch, state, events}. wait (at most 25 s) holds the request until an event
        or the end of the time; the request's own deadline is wait plus slack. An empty `events` is an answer, not an error."""
        if not (isinstance(after, int) and not isinstance(after, bool) and after >= 0):
            raise ValueError("after is a non-negative integer")
        wait = max(0.0, min(float(wait), LONG_POLL_MAX))
        wait_text = None if wait == 0 else (str(int(wait)) if wait == int(wait) else f"{wait:.3f}")
        page = self.acall("GET", self._path("/events", session_id, {"after": after, "wait": wait_text, "limit": limit}), timeout=wait + POLL_SLACK)
        if not isinstance(page, dict) or not isinstance(page.get("events"), list):
            raise AcpApiError(None, "the host's events answer has no events list", page)
        return page

    def follow(self, session_id, after=0, **options):
        """A Follower: iterate it for the session's events in seq order from after, reconnecting as docs/ACP.md section 5
        requires. See Follower for the options."""
        return Follower(self, session_id, after, **options)

    def transcript(self, session_id, before=None, limit=None):
        """GET .../transcript: {head, tail, more, events}, the compacted log, newest page by default."""
        return self.acall("GET", self._path("/transcript", session_id, {"before": before, "limit": limit}))

    def attach(self, session_id, name=None):
        """Take control (latest wins). Returns the snapshot."""
        body = {"client": self.client_id}
        if name:
            body["name"] = name
        return self.acall("POST", self._path("/attach", session_id), body)

    def _mutate(self, session_id, call):
        try:
            return call()
        except NotController:
            if not self.auto_attach:
                raise
            self.attach(session_id)
            return call()

    def rpc(self, session_id, frame, attempts=3):
        """POST one JSON-RPC frame to .../rpc. Returns the host's 202 body {accepted, seq[, replayed]}; the JSON-RPC answer to a
        request arrives later as a `response` event. A transient failure repeats the same frame (the host keys requests by their
        JSON-RPC id, so a repeat is `replayed`, never done twice). NotController if another phone controls the session."""
        if not isinstance(frame, dict) or frame.get("jsonrpc") != "2.0":
            raise ValueError("a JSON-RPC 2.0 frame is an object with jsonrpc 2.0")
        path = self._path("/rpc", session_id, {"client": self.client_id})
        return self._mutate(session_id, lambda: self._repeating(lambda: self.acall("POST", path, frame), attempts))

    def upload(self, session_id, files, attempts=3):
        """POST .../files?client=<id>: put files (a map of relative name to bytes) into the session's work directory (docs/ACP.md 6.3).
        Returns the list [{name, path, uri, size, renamed}] in the order of `files`; a name already taken is never overwritten, the host
        says the name it used. A transient failure repeats the request (a repeat after a lost answer stores the files again under the
        next free names, never over the first). NotController if another phone controls the session."""
        if not isinstance(files, dict) or not files:
            raise ValueError("files: a map of relative name to bytes, at least one")
        body = {"files": {name: base64.b64encode(data).decode() for name, data in files.items()}}
        path = self._path("/files", session_id, {"client": self.client_id})
        return self._mutate(session_id, lambda: self._repeating(lambda: self.acall("POST", path, body), attempts))["files"]

    def request(self, session_id, method, params, rpc_id=None):
        """A JSON-RPC request with a fresh random id (or rpc_id: the same id with the same body is safe to send again).
        Returns the 202 body plus {"id": the id used}."""
        rpc_id = rpc_id if rpc_id is not None else "p-" + secrets.token_urlsafe(12)
        if not isinstance(rpc_id, (str, int)) or isinstance(rpc_id, bool):
            raise ValueError("a JSON-RPC id is a string or an integer")
        reply = self.rpc(session_id, {"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params})
        return dict(reply, id=rpc_id)

    def prompt(self, session_id, text_or_blocks, rpc_id=None):
        """Send session/prompt. Returns {accepted, seq, id[, replayed]}; the turn's events follow on the cursor and its
        stopReason arrives as the `response` event with this id."""
        return self.request(session_id, "session/prompt", {"sessionId": session_id, "prompt": text_blocks(text_or_blocks)}, rpc_id)

    def cancel(self, session_id):
        """Send the session/cancel notification (a no-op for an idle or parked session)."""
        return self.rpc(session_id, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": session_id}})

    def set_mode(self, session_id, mode_id):
        return self.request(session_id, "session/set_mode", {"sessionId": session_id, "modeId": mode_id})

    def set_config_option(self, session_id, config_id, value):
        """A boolean value is sent as {type: boolean, value}, anything else as the option's value id."""
        params = {"sessionId": session_id, "configId": config_id}
        if isinstance(value, bool):
            params["type"] = "boolean"
        params["value"] = value
        return self.request(session_id, "session/set_config_option", params)

    def answer(self, session_id, request_id, option_id=None, outcome=None, action=None, content=None):
        """Answer a pending request (docs/ACP.md section 7); exactly one of:
        option_id: a permission option ("allow-once"); outcome="cancelled": a permission request, cancelled;
        action: an elicitation answer, "accept" (with content, a dict), "decline" or "cancel".
        First answer wins: 409 already_answered is raised, except after a repeat of a request whose first try may have landed,
        when it is returned as {"accepted": None, "already_answered": True}."""
        if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
            raise ValueError(f"not a request id: {request_id!r}")
        chosen = [name for name, value in (("option_id", option_id), ("outcome", outcome), ("action", action)) if value is not None]
        if len(chosen) != 1:
            raise ValueError("give exactly one of option_id, outcome, action")
        if option_id is not None:
            result = {"outcome": {"outcome": "selected", "optionId": option_id}}
        elif outcome is not None:
            if outcome != "cancelled":
                raise ValueError('outcome is "cancelled" (use option_id to select)')
            result = {"outcome": {"outcome": "cancelled"}}
        else:
            if action not in ("accept", "decline", "cancel"):
                raise ValueError("action is accept, decline or cancel")
            result = {"action": action}
            if content is not None:
                if action != "accept":
                    raise ValueError("content goes with accept")
                result["content"] = content
        frame = {"jsonrpc": "2.0", "id": request_id, "result": result}
        path = self._path("/rpc", session_id, {"client": self.client_id})
        state = {"uncertain": False}  # set once a try failed in a way that may still have landed

        def once():
            try:
                return self.acall("POST", path, frame)
            except (ApiError, TimeoutError) as error:
                if is_transient(error):
                    state["uncertain"] = True
                elif getattr(error, "code", None) == "already_answered" and state["uncertain"]:
                    return {"accepted": None, "already_answered": True}
                raise

        return self._mutate(session_id, lambda: self._repeating(once, 3))

    def close(self, session_id):
        """Park the session now (cancels a running turn). Idempotent."""
        path = self._path("/close", session_id, {"client": self.client_id})
        return self._mutate(session_id, lambda: self.acall("POST", path, {}))

    def delete(self, session_id, harness_copy=None):
        """Delete the session's log, work directory and keys. By default the host first asks the harness to delete its own copy
        (docs/ACP.md 6.6); harness_copy="keep" skips that. The reply says what happened: {id, deleted, harness_copy, harness_copy_reason?}.
        A session this client made is struck from made() once the host says `deleted`; a 404 does not strike it here (with auto_attach it may come
        from the attach, not the delete route): delete_made() decides that with a delete-only request."""
        reply = self._mutate(session_id, lambda: self._delete_route(session_id, harness_copy))
        if isinstance(reply, dict) and reply.get("deleted") is True:
            self._made.pop(session_id, None)
        return reply

    def _delete_route(self, session_id, harness_copy=None):
        path = self._path("/delete", session_id, {"client": self.client_id})
        return self.acall("POST", path, {} if harness_copy is None else {"harness_copy": harness_copy}, timeout=120)

    def dequeue(self, session_id, request_id):
        """Remove one prompt that waits behind a running turn (docs/ACP.md 6.4). Returns the 202 body: {accepted, seq, removed}."""
        return self.rpc(session_id, {"jsonrpc": "2.0", "method": "_phoneagent/dequeue", "params": {"requestId": request_id}})

    def steer(self, session_id, text_or_blocks, queue=None, rpc_id=None):
        """Send a message INTO the running turn (`_session/steering`, docs/ACP.md 6.5; only where snapshot acp.steering is true). The
        adapter's answer ({outcome: injected|promptRequired|failed}) arrives as the `response` event with the returned id."""
        params = {"sessionId": session_id, "prompt": text_blocks(text_or_blocks)}
        if queue:
            params["_meta"] = {"steering": {"queue": queue}}
        return self.request(session_id, "_session/steering", params, rpc_id)

    def harness_sessions(self, harness, cwd=None, cursor=None):
        """GET /v1/acp/harness-sessions: the harness's own saved sessions {harness, sessions:[{session_id, cwd, title, updated_at, imported}],
        next_cursor?, truncated?} (docs/ACP.md 6.7). Starts the harness's adapter on the host for this one call."""
        path = self._path("/harness-sessions", query={"harness": harness, "cwd": cwd, "cursor": cursor})
        return self.acall("GET", path, timeout=120)

    def importable(self):
        """GET /v1/acp/importable: {count, more, harnesses:{name: n}, scanned_at} (docs/ACP.md 6.7): how many of the harnesses' own sessions the host
        last saw (a listing or its idle scan) are not a session of the host yet; `count` and `scanned_at` are null until it has seen any. Answers at
        once from the host's memory and starts no adapter."""
        return self.acall("GET", self._path("/importable"), timeout=30)

    def import_session(self, harness, session_id, title=None, config=None):
        """POST /v1/acp/sessions/import: a parked session with the harness session's history. `config` (configId -> value) is the
        wanted settings put back at the first revival (docs/ACP.md 6.7). Returns {id, state, imported}."""
        body = {"harness": harness, "session_id": session_id}
        if title is not None:
            body["title"] = title
        if config is not None:
            body["config"] = config
        with _deferred_interrupts():  # the new session's id is recorded before an interrupt is raised
            reply = self.acall("POST", self._path("/sessions/import"), body, timeout=LONG_OPERATION_TIMEOUT)
            self._note(reply, "import")
        return reply

    def fork(self, session_id, title=None):
        """POST .../fork (unstable ACP session/fork; only when the host's capability flag is on, docs/ACP.md 6.8). Returns {id, state, forked_from}."""
        path = self._path("/fork", session_id, {"client": self.client_id})
        with _deferred_interrupts():
            reply = self._mutate(session_id, lambda: self.acall("POST", path, {} if title is None else {"title": title}, timeout=LONG_OPERATION_TIMEOUT))
            self._note(reply, "fork")
        return reply

    # -- what this client made ----------------------------------------------------------------------------------------

    def _note(self, reply, how):
        if isinstance(reply, dict) and SESSION_ID.fullmatch(str(reply.get("id"))):
            self._made[reply["id"]] = how

    def made(self):
        """The ids, sorted, of the sessions this client made (create, import, fork) and the host has not yet said it deleted. Only
        these: a session is never found by its title, by a list or by a pattern."""
        return sorted(self._made)

    def unconfirmed(self):
        """How many creates ended with no final answer (a lost reply, a timeout, a Ctrl-C): the host may have made the session, and
        delete_made() asks again with the same Idempotency-Key to learn its id."""
        return len(self._unconfirmed)

    def delete_made(self, attempts=3):
        """Deletes, by id, every session this client made and has not seen deleted, and nothing else. A create that got no final answer
        is asked again with its own Idempotency-Key and the same body: the host answers with the id of the session it made, or
        (it never saw the first try) makes one now, which is deleted at once. A session another phone took control of is ours:
        control is taken back, then it is deleted (a 404 to that attach is not "deleted": only the delete route tells an absent session
        from one another delete is still handling). A 404 of the delete route counts as deleted; any other failure is tried `attempts` times and then
        reported. Returns {"deleted": [ids], "left": {id or "create <key start>": reason}}; what is left stays in made() and
        unconfirmed(). Ctrl-C (or SIGTERM turned into one) does not stop the sweep: the rest is tried once, then the interrupt is
        raised; a second interrupt is raised at once."""
        state = {"interrupted": None, "attempts": attempts}

        def run(step):
            for _ in (0, 1):  # the second try only after a first interrupt cut the step short
                try:
                    return step(state["attempts"])
                except KeyboardInterrupt as stop:
                    if state["interrupted"] is not None:
                        raise
                    state["interrupted"], state["attempts"] = stop, 1

        deleted, left = [], {}
        for key in list(self._unconfirmed):
            try:
                run(lambda n, key=key: self._recover(key, n))
            except (ApiError, TimeoutError) as error:
                left["create " + key[:6]] = f"{type(error).__name__}: {error}"
        for session_id in sorted(self._made):
            try:
                run(lambda n, session_id=session_id: self._delete_owned(session_id, n))
                deleted.append(session_id)
            except (ApiError, TimeoutError) as error:
                left[session_id] = f"{type(error).__name__}: {error}"
        if state["interrupted"] is not None:
            raise state["interrupted"]
        return {"deleted": deleted, "left": left}

    def _recover(self, key, attempts):
        body = self._unconfirmed.get(key)
        if body is None:
            return  # an earlier try got as far as recording the id and was cut before it returned: nothing left to recover
        try:
            reply = self._post_create(key, body, attempts)
        except ApiError as error:
            if _refused(error):
                self._unconfirmed.pop(key, None)  # the host says it made nothing
                return
            raise
        if not isinstance(reply, dict) or not SESSION_ID.fullmatch(str(reply.get("id"))):
            raise AcpApiError(None, "the host's reply to create has no session id", reply)
        self._made[reply["id"]] = "create"
        self._unconfirmed.pop(key, None)

    def _delete_owned(self, session_id, attempts):
        """One owned session, by the delete route alone (no auto-attach in between, so a 404 is the delete route's own answer: 404 absent, 409
        another delete is still handling it)."""
        failures = 0
        while True:
            try:
                try:
                    reply = self._delete_route(session_id)
                except NotController:
                    try:
                        self.attach(session_id)
                    except AcpApiError as error:
                        if error.status != 404:
                            raise
                        # attach does not know it (the Linux backend answers 404 to attach while another delete is under way, which may still fail):
                        # that is not "deleted"; the delete route decides.
                    reply = self._delete_route(session_id)
                if isinstance(reply, dict) and reply.get("deleted") is True:
                    self._made.pop(session_id, None)
                    return
                raise AcpApiError(None, "the host did not confirm the delete", reply)
            except (ApiError, TimeoutError) as error:
                if isinstance(error, ApiError) and error.status == 404:
                    self._made.pop(session_id, None)  # the delete route does not know it: already gone
                    return
                failures += 1
                if failures >= attempts:
                    raise
                self._sleep(self.backoff(failures))

    def files(self, session_id, destination, timeout=300, limit=3600, max_bytes=jobclient.MAX_ARCHIVE):
        """Write the session's work directory (the host's tar stream, read to the end of the connection) to a file; returns its
        size. As JobClient.download: a new temporary file next to the final name, renamed only once the stream ends with the tar's
        end-of-archive marker (the host sends no Content-Length, so a dropped connection looks like a normal end)."""
        deadline = self._clock() + limit
        destination = pathlib.Path(destination)
        fd, name = tempfile.mkstemp(dir=destination.parent, prefix=f".{destination.name}.", suffix=".part")
        partial = pathlib.Path(name)
        try:
            with os.fdopen(fd, "wb") as out:
                try:
                    with self._open("GET", self._path("/files", session_id), timeout=timeout, deadline=deadline) as reply:
                        kind = reply.headers.get("Content-Type", "")
                        if kind != "application/x-tar":
                            raise ApiError(reply.status, f"expected application/x-tar, got {kind!r}")
                        jobclient._read_body(reply, out.write, deadline, max_bytes, f"files of session {session_id}")
                except ApiError as error:
                    raise _wrap(error) from None
            if not complete_tar(partial):
                raise AcpApiError(None, f"work directory of session {session_id}: the tar stream ended early")
            os.replace(partial, destination)
        finally:
            partial.unlink(missing_ok=True)
        return destination.stat().st_size


class Follower:
    """The events of one session from a cursor on, in order, as a generator: `for event in Follower(client, id, after)`.

    The rules of docs/ACP.md section 5:
    * the cursor is the seq of the last event handed out and survives every failure; each poll asks `after=cursor`, so a retry
      can only return what is still missing;
    * an event whose seq is not above the cursor is dropped (duplicate delivery after a retry never reaches the caller), and
      events are handed out only in strict seq order;
    * `gap: true`, or a hole in the numbers, means the log was trimmed past the cursor: the follower fetches the newest transcript
      page, yields a client-side marker {"kind": "resync", "head", "tail", "more", "from"} and then the transcript's (compacted)
      events, and continues with after = transcript.head;
    * an answer with no events is "the host is alive and idle", not an error: the failure count resets; with wait=0 the follower
      pauses poll_floor seconds before asking again, so it never spins;
    * a failed request (no connection, reset, timeout, 5xx, 503 busy) waits client.backoff(failures) (jittered, capped at
      backoff_cap; at least the host's retry_after) and asks again with the same cursor; a refusal a retry cannot change
      (401, 403, 404 not_found, 400 bad_cursor, ...) is raised;
    * deadline (time.monotonic()) ends the wait with TimeoutError; stop() ends it quietly after the current request.

    Attributes for a UI: cursor, head, tail, state, epoch (from the last answer), connected, failures (in a row), reconnects,
    gaps, last_ok (the clock at the last answer). on_retry(error, delay, failures) and on_connected() are optional callbacks."""

    def __init__(self, client, session_id, after=0, wait=LONG_POLL_MAX, limit=None, deadline=None, backoff_base=0.5, backoff_cap=15.0,
                 max_failures=None, poll_floor=0.25, on_retry=None, on_connected=None):
        if not (isinstance(after, int) and not isinstance(after, bool) and after >= 0):
            raise ValueError("after is a non-negative integer")
        self.client, self.session_id, self.cursor = client, session_id, after
        self.wait, self.limit, self.deadline = wait, limit, deadline
        self.backoff_base, self.backoff_cap, self.max_failures, self.poll_floor = backoff_base, backoff_cap, max_failures, poll_floor
        self.on_retry, self.on_connected = on_retry, on_connected
        self.head = self.tail = self.state = self.epoch = self.last_ok = None
        self.connected, self.failures, self.reconnects, self.gaps = False, 0, 0, 0
        self._stopped = False

    def stop(self):
        self._stopped = True

    def __iter__(self):
        return self._run()

    def _left(self):
        return None if self.deadline is None else self.deadline - self.client._clock()

    def _check_deadline(self):
        left = self._left()
        if left is not None and left <= 0:
            raise TimeoutError(f"no event wanted by the deadline (cursor {self.cursor})")

    def _pause(self, seconds):
        left = self._left()
        if left is not None and seconds >= left:
            self.client._sleep(max(0.0, left))
            raise TimeoutError(f"deadline reached while waiting to reconnect (cursor {self.cursor})")
        self.client._sleep(seconds)

    def _fetch(self, call):
        """call() until it answers; transient failures wait and repeat, anything else is raised."""
        while True:
            if self._stopped:
                return None
            self._check_deadline()
            try:
                answer = call()
            except (ApiError, TimeoutError) as error:
                if not is_transient(error):
                    raise
                self.failures += 1
                self.connected = False
                if self.max_failures is not None and self.failures > self.max_failures:
                    raise
                delay = self.client.backoff(self.failures, self.backoff_cap, self.backoff_base)
                retry_after = getattr(error, "retry_after", None)
                if isinstance(retry_after, (int, float)) and not isinstance(retry_after, bool):
                    delay = max(delay, min(float(retry_after), 60.0))
                if self.on_retry:
                    self.on_retry(error, delay, self.failures)
                self._pause(delay)
                continue
            if not self.connected and self.failures:
                self.reconnects += 1
            reconnected = self.failures > 0
            self.failures, self.connected, self.last_ok = 0, True, self.client._clock()
            if reconnected and self.on_connected:
                self.on_connected()
            return answer

    def _run(self):
        client = self.client
        while not self._stopped:
            self._check_deadline()
            wait = self.wait
            left = self._left()
            if left is not None:
                wait = min(wait, max(0.0, left - 1.0))
            page = self._fetch(lambda: client.events(self.session_id, self.cursor, wait, self.limit))
            if page is None:
                return
            self.head, self.tail, self.state, self.epoch = page.get("head"), page.get("tail"), page.get("state"), page.get("epoch")
            resync = bool(page.get("gap"))
            delivered = 0
            if not resync:
                for event in page["events"]:
                    seq = event.get("seq") if isinstance(event, dict) else None
                    if not isinstance(seq, int) or isinstance(seq, bool):
                        raise AcpApiError(None, "an event without a seq", event)
                    if seq <= self.cursor:
                        continue  # delivered before (a retry after a lost answer, or an overlapping page)
                    if seq != self.cursor + 1:
                        resync = True  # a hole: the host trimmed between our polls
                        break
                    self.cursor = seq
                    delivered += 1
                    yield event
                    if self._stopped:
                        return
            if resync:
                yield from self._resync()
                continue
            if not delivered and (wait or 0) == 0:
                self._pause(self.poll_floor)

    def _resync(self):
        self.gaps += 1
        page = self._fetch(lambda: self.client.transcript(self.session_id))
        if page is None:
            return
        old = self.cursor
        head = page.get("head")
        if not isinstance(head, int) or isinstance(head, bool):
            raise AcpApiError(None, "the transcript has no head", page)
        self.cursor = head  # before the yields: a consumer that stops half way must not make the next run fetch the transcript again
        yield {"kind": "resync", "head": head, "tail": page.get("tail"), "more": bool(page.get("more")), "from": old}
        for event in page.get("events", []):
            yield event


class Session:
    """One session as a handle: the client, the id, and a cursor of the events this handle has seen."""

    def __init__(self, client, session_id, cursor=0):
        if not SESSION_ID.fullmatch(session_id):
            raise ValueError(f"not a session id: {session_id!r}")
        self.client, self.id, self.cursor = client, session_id, cursor

    @classmethod
    def create(cls, client, harness, **kwargs):
        return cls(client, client.create(harness, **kwargs)["id"])

    def snapshot(self):
        return self.client.snapshot(self.id)

    @property
    def state(self):
        return self.snapshot()["state"]

    def wait_state(self, *states, timeout=60.0, fail_on=("failed",)):
        """Block until the snapshot's state is one of `states`; returns the snapshot. Held by the events long-poll (the host wakes
        it at every event), so a change is noticed within a quarter second. TimeoutError at the time limit. A state in
        `fail_on` that was not asked for raises RuntimeError with the session's error (default: failed)."""
        end = self.client._clock() + timeout
        while True:
            snap = self.snapshot()
            if snap["state"] in states:
                return snap
            if snap["state"] in fail_on:
                raise RuntimeError(f"session {self.id} is {snap['state']}: {snap.get('error')}")
            left = end - self.client._clock()
            if left <= 0:
                raise TimeoutError(f"session {self.id} is still {snap['state']} after {timeout:g} s (wanted {', '.join(states)})")
            self.client.events(self.id, snap["head"], wait=min(LONG_POLL_MAX, left), limit=1)

    def wait_for(self, predicate, timeout=60.0, **options):
        """Follow from this handle's cursor until predicate(event) is true; returns that event (the cursor moves past it).
        TimeoutError at the time limit."""
        deadline = self.client._clock() + timeout
        for event in self.client.follow(self.id, self.cursor, deadline=deadline, **options):
            if isinstance(event.get("seq"), int):
                self.cursor = max(self.cursor, event["seq"])
            if predicate(event):
                return event
        raise TimeoutError("the event stream ended")

    def run_turn(self, text_or_blocks, on_request=None, timeout=300.0, rpc_id=None):
        """Send a prompt and collect the events of that turn, from the recorded prompt to `turn_ended` (or to an error answer to
        the prompt). on_request(event) is called for each agent request (permission, elicitation) and returns None (leave it
        pending) or keyword arguments for AcpClient.answer, for example {"option_id": "allow-once"}. Without it a request stays
        pending until the time limit. Returns the list of events; TimeoutError at the limit; NotController, ApiError as raised."""
        deadline = self.client._clock() + timeout
        after = self.snapshot()["head"]
        reply = self.client.prompt(self.id, text_or_blocks, rpc_id)
        first = reply.get("seq") or 0
        collected = []
        for event in self.client.follow(self.id, after, deadline=deadline):
            if event.get("kind") == "resync":
                continue
            seq = event.get("seq")
            if isinstance(seq, int):
                self.cursor = max(self.cursor, seq)
                if seq < first:
                    continue
            collected.append(event)
            kind = event.get("kind")
            if kind == "request" and on_request is not None:
                kwargs = on_request(event)
                if kwargs:
                    self.client.answer(self.id, event["msg"]["id"], **kwargs)
            elif kind == "response" and (event.get("msg") or {}).get("id") == reply["id"] and "error" in event["msg"]:
                return collected  # the adapter refused the prompt
            elif turn_ended(event) is not None and event["event"].get("request_id") == reply["id"]:
                return collected  # this prompt's turn: recorded right after its response (docs/ACP.md section 5.3 rule 3); another request's end is history
        raise TimeoutError("the event stream ended")

    def prompt(self, text_or_blocks, rpc_id=None):
        return self.client.prompt(self.id, text_or_blocks, rpc_id)

    def cancel(self):
        return self.client.cancel(self.id)

    def attach(self, name=None):
        return self.client.attach(self.id, name)

    def set_mode(self, mode_id):
        return self.client.set_mode(self.id, mode_id)

    def set_config_option(self, config_id, value):
        return self.client.set_config_option(self.id, config_id, value)

    def answer(self, request_id, **kwargs):
        return self.client.answer(self.id, request_id, **kwargs)

    def transcript(self, before=None, limit=None):
        return self.client.transcript(self.id, before, limit)

    def close(self):
        return self.client.close(self.id)

    def delete(self):
        return self.client.delete(self.id)

    def files(self, destination, **kwargs):
        return self.client.files(self.id, destination, **kwargs)

    def upload(self, files, **kwargs):
        return self.client.upload(self.id, files, **kwargs)


# -- the readable view -------------------------------------------------------------------------------------------------

def _block_text(block):
    if not isinstance(block, dict):
        return "?"
    kind = block.get("type")
    if kind == "text":
        return block.get("text", "")
    if kind == "resource_link":
        return f"[link {block.get('uri', '')}]"
    if kind == "resource":
        return f"[resource {((block.get('resource') or {}).get('uri')) or ''}]"
    return f"[{kind}]"


class Renderer:
    """Turns events into readable lines: message text streams inline, tool calls show their status, plans their steps, requests
    their options and how to answer them. One instance per followed session (it remembers tool titles and the open line)."""

    def __init__(self, out=None, session_id="ID", show_thoughts=True):
        self.out = out if out is not None else sys.stdout
        self.session_id, self.show_thoughts = session_id, show_thoughts
        self.open_kind = None  # the kind of text line that is still open, or None
        self.tools = {}

    def write(self, text):
        self.out.write(text)
        self.out.flush()

    def line(self, text):
        self.end_text()
        self.write(text + "\n")

    def end_text(self):
        if self.open_kind is not None:
            self.write("\n")
            self.open_kind = None

    def text(self, kind, prefix, text):
        if self.open_kind != kind:
            self.end_text()
            self.write(prefix)
            self.open_kind = kind
        self.write(text)
        if text.endswith("\n"):
            self.open_kind = None

    def feed(self, event):
        kind = event.get("kind")
        if kind == "update":
            self.update(event["msg"]["params"]["update"])
        elif kind == "request":
            self.request(event["msg"])
        elif kind == "client":
            self.client_frame(event.get("msg") or {})
        elif kind == "response":
            msg = event.get("msg") or {}
            if "error" in msg:
                error = msg["error"]
                self.line(f"[response error {error.get('code')}] {error.get('message')}")
        elif kind == "host":
            self.host(event.get("event") or {})
        elif kind == "resync":
            self.line(f"[resync] missed events were trimmed; showing the transcript up to seq {event.get('head')}"
                      + (" (older items omitted)" if event.get("more") else ""))
        else:
            self.line(f"[{kind}] {json.dumps(event, separators=(',', ':'))[:200]}")

    def update(self, update):
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            self.text("agent", "", _block_text(update.get("content")))
        elif kind == "agent_thought_chunk":
            if self.show_thoughts:
                self.text("thought", "(thinking) ", _block_text(update.get("content")))
        elif kind == "user_message_chunk":
            self.text("user", "you> ", _block_text(update.get("content")))
        elif kind == "tool_call":
            self.tools[update.get("toolCallId")] = {"title": update.get("title") or update.get("name") or "tool", "kind": update.get("kind")}
            self.line(f"[tool] {self.tools[update.get('toolCallId')]['title']} ({update.get('kind') or 'other'}) {update.get('status') or 'pending'}")
            self.tool_content(update.get("content"))
        elif kind == "tool_call_update":
            tool = self.tools.setdefault(update.get("toolCallId"), {"title": update.get("title") or update.get("toolCallId") or "tool"})
            if update.get("title"):
                tool["title"] = update["title"]
            status = update.get("status")
            if status or update.get("content"):
                self.line(f"[tool] {tool['title']} {status or 'updated'}")
                self.tool_content(update.get("content"))
        elif kind == "plan":
            marks = {"completed": "x", "in_progress": ">", "pending": " "}
            self.line("[plan]")
            for entry in update.get("entries") or []:
                self.write(f"  [{marks.get(entry.get('status'), '?')}] {entry.get('content')}\n")
        elif kind == "current_mode_update":
            self.line(f"[mode] {update.get('currentModeId')}")
        elif kind == "config_option_update":
            options = ", ".join(f"{o.get('id')}={o.get('currentValue')}" for o in update.get("configOptions") or [])
            self.line(f"[config] {options}")
        elif kind == "usage_update":
            cost = update.get("cost")
            self.line(f"[usage] {update.get('used')}/{update.get('size')}" + (f" {cost.get('amount')} {cost.get('currency')}" if isinstance(cost, dict) else ""))
        elif kind == "session_info_update":
            if update.get("title"):
                self.line(f"[title] {update['title']}")
        elif kind == "available_commands_update":
            self.line(f"[commands] {len(update.get('availableCommands') or [])} available")
        elif kind == "notice":
            self.line(f"[notice] {update.get('message') or update.get('text') or json.dumps(update)[:160]}")
        elif kind in ("compaction_update", "compaction_summary_chunk"):
            self.line(f"[compaction] {kind.split('_', 1)[1]}")
        else:
            self.line(f"[update {kind}]")

    def tool_content(self, content):
        for item in content or []:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "diff":
                old, new = item.get("oldText") or "", item.get("newText") or ""
                self.write(f"    diff {item.get('path')} ({len(old.splitlines())} -> {len(new.splitlines())} lines)\n")
            elif item.get("type") == "content":
                lines = _block_text(item.get("content")).splitlines()
                for text in lines[:6]:
                    self.write(f"    | {text[:120]}\n")
                if len(lines) > 6:
                    self.write(f"    | ... {len(lines) - 6} more lines\n")
            elif item.get("type") == "terminal":
                self.write(f"    terminal {item.get('terminalId')}\n")

    def request(self, msg):
        params, request_id = msg.get("params") or {}, msg.get("id")
        if msg.get("method") == "session/request_permission":
            tool = params.get("toolCall") or {}
            self.line(f"[REQUEST {request_id}] permission: {tool.get('title') or tool.get('toolCallId') or 'a tool'}"
                      + (f" ({tool['kind']})" if tool.get("kind") else ""))
            options = ", ".join(f"{o.get('optionId')} ({o.get('kind')})" for o in params.get("options") or [])
            self.write(f"  options: {options}\n  answer: acpclient.py answer {self.session_id} {request_id} <option> | --cancel\n")
        elif msg.get("method") == "elicitation/create" and params.get("mode") == "url":
            self.line(f"[REQUEST {request_id}] sign-in link: {params.get('message')}")
            self.write(f"  open in a browser: {params.get('url')}\n"
                       f"  answer: acpclient.py answer {self.session_id} {request_id} --accept (you opened it) | --decline | --dismiss\n")
        elif msg.get("method") == "elicitation/create":
            self.line(f"[REQUEST {request_id}] question: {params.get('message')}")
            schema = params.get("requestedSchema") or {}
            required = set(schema.get("required") or [])
            for name, prop in (schema.get("properties") or {}).items():
                self.write(f"  field {name}{'*' if name in required else ''}: {prop.get('type')}"
                           + (f" ({prop['title']})" if prop.get("title") else "") + "\n")
            self.write(f"  answer: acpclient.py answer {self.session_id} {request_id} --accept --content '{{...}}' | --decline | --dismiss\n")
        else:
            self.line(f"[REQUEST {request_id}] {msg.get('method')}")

    def client_frame(self, msg):
        method = msg.get("method")
        if method == "session/prompt":
            blocks = (msg.get("params") or {}).get("prompt") or []
            self.line("you> " + " ".join(_block_text(block) for block in blocks))
        elif method == "session/cancel":
            self.line("[cancel requested]")
        elif method == "session/set_mode":
            self.line(f"[you set mode {(msg.get('params') or {}).get('modeId')}]")
        elif method == "session/set_config_option":
            params = msg.get("params") or {}
            self.line(f"[you set {params.get('configId')}={params.get('value')}]")
        elif "result" in msg:
            self.line(f"[you answered {msg.get('id')}]")
        else:
            self.line(f"[you sent {method}]")

    def host(self, info):
        kind = info.get("type")
        if kind == "turn_ended":
            extra = f" ({info['error']})" if info.get("error") else ""
            self.line(f"[turn ended: {info.get('stop_reason')}]{extra}")
        else:
            details = " ".join(f"{key}={json.dumps(value) if not isinstance(value, str) else value}" for key, value in info.items() if key != "type")
            self.line(f"[host] {kind}" + (f" {details}" if details else ""))


def turn_ended(event):
    """The stop reason if event is `host turn_ended`, else None."""
    if event.get("kind") == "host" and (event.get("event") or {}).get("type") == "turn_ended":
        return event["event"].get("stop_reason") or "?"
    return None


def _ends_turn(event, target, floor):
    """Whether `event` is the end of the turn a CLI call waits for. `target` is that turn's request id; with None the turn is whichever
    one started after the cursor `floor` (nothing ran at that cursor, so a `turn_ended` above it belongs to a later turn). Replayed
    history after a resync (the transcript's older turns, which end below the floor or carry another request id) never ends the wait."""
    if turn_ended(event) is None:
        return False
    if target is not None:
        return event["event"].get("request_id") == target
    seq = event.get("seq")
    return isinstance(seq, int) and not isinstance(seq, bool) and seq > floor


# -- the CLI -----------------------------------------------------------------------------------------------------------

def _pairs(specs, what):
    out = {}
    for spec in specs or []:
        name, sep, value = spec.partition("=")
        if not sep or not name:
            raise ValueError(f"{what} wants NAME=VALUE, got {spec!r}")
        out[name] = value
    return out


def _config_value(text):
    return {"true": True, "false": False}.get(text, text)


def _age(seconds):
    if seconds < 90:
        return f"{int(seconds)}s"
    if seconds < 5400:
        return f"{int(seconds // 60)}m"
    if seconds < 172800:
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 86400)}d"


def format_snapshot(snap, now=None):
    now = time.time() if now is None else now
    lines = [f"{snap['id']}  {snap.get('harness')}  {snap.get('state')}"
             + (f"  needs you: {snap['attention']}" if snap.get("attention") not in (None, "none") else "")
             + (f"  \"{snap['title']}\"" if snap.get("title") else "")]
    lines.append(f"  head {snap.get('head')} tail {snap.get('tail')} epoch {snap.get('epoch')} updated {_age(max(0, now - snap.get('updated', now)))} ago")
    if snap.get("controller"):
        lines.append(f"  controller: {snap['controller'].get('name') or snap['controller'].get('client')}")
    if snap.get("turn"):
        lines.append(f"  turn running since seq {snap['turn'].get('seq')}")
    if snap.get("last_turn"):
        last = snap["last_turn"]
        lines.append(f"  last turn: {last.get('stop_reason')} in {last.get('seconds')} s" + (f", error {last['error']}" if last.get("error") else ""))
    for pending in snap.get("pending") or []:
        lines.append(f"  pending {pending.get('request_id')}: {pending.get('kind')}")
    if snap.get("error"):
        lines.append(f"  error: {snap['error'].get('code')}: {snap['error'].get('message')}")
    if snap.get("queue_reason"):
        lines.append(f"  waiting: {snap['queue_reason']}")
    return "\n".join(lines)


def main(argv=None, out=None, err=None):
    out = sys.stdout if out is None else out
    err = sys.stderr if err is None else err
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", default=os.environ.get("ACP_URL") or os.environ.get("JOBAPI_URL", DEFAULT_URL))
    parser.add_argument("--prefix", default=os.environ.get("ACP_PREFIX", ""), choices=("", "/vm"), help="/vm: Linux mode through the phone listener or the bridge")
    parser.add_argument("--token-file", default=os.environ.get("ACP_TOKEN_FILE") or os.environ.get("JOBAPI_TOKEN_FILE") or jobclient.DEFAULT_TOKEN_FILE)
    parser.add_argument("--client-id", help="this phone's id (default: kept in a file, made once)")
    parser.add_argument("--client-id-file", default=None)
    parser.add_argument("--allow-remote", action="store_true", help="allow a host that is not loopback")
    parser.add_argument("--take-over", action="store_true", help="if another phone controls the session, take control first (latest wins)")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="raw JSON instead of the readable view")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("health", parents=[common])
    harnesses = commands.add_parser("harnesses", parents=[common])
    harnesses.add_argument("--refresh", action="store_true")
    create = commands.add_parser("create", parents=[common])
    create.add_argument("harness")
    create.add_argument("--title")
    create.add_argument("--config", action="append", metavar="ID=VALUE")
    create.add_argument("--no-forms", action="store_true", help="this client cannot render forms (elicitation_form false)")
    create.add_argument("--no-boolean", action="store_true", help="no boolean config options (boolean_options false)")
    create.add_argument("--file", action="append", metavar="NAME=PATH")
    create.add_argument("--key", help="Idempotency-Key (default: a random one)")
    listing = commands.add_parser("list", parents=[common])
    listing.add_argument("--harness")
    listing.add_argument("--state")
    listing.add_argument("--limit", type=int)
    for name in ("show", "cancel", "close", "delete"):
        commands.add_parser(name, parents=[common]).add_argument("id")
    attach = commands.add_parser("attach", parents=[common])
    attach.add_argument("id")
    attach.add_argument("--name", default="acpclient")
    prompt = commands.add_parser("prompt", parents=[common])
    prompt.add_argument("id")
    prompt.add_argument("text", nargs="*")
    prompt.add_argument("--image", action="append", metavar="PATH")
    prompt.add_argument("--link", action="append", metavar="URI")
    prompt.add_argument("--follow", action="store_true", help="show the turn live and exit by how it ended")
    prompt.add_argument("--timeout", type=float, default=3600.0)
    follow = commands.add_parser("follow", parents=[common])
    follow.add_argument("id")
    follow.add_argument("--after", type=int, help="the last seq already seen (default 0; with --until-turn-end: the current turn's start)")
    follow.add_argument("--until-turn-end", action="store_true")
    follow.add_argument("--timeout", type=float)
    follow.add_argument("--no-thoughts", action="store_true")
    answer = commands.add_parser("answer", parents=[common])
    answer.add_argument("id")
    answer.add_argument("request")
    answer.add_argument("option", nargs="?")
    kind = answer.add_mutually_exclusive_group()
    kind.add_argument("--cancel", action="store_true", help="permission request: cancelled")
    kind.add_argument("--accept", action="store_true", help="elicitation: accept")
    kind.add_argument("--decline", action="store_true")
    kind.add_argument("--dismiss", action="store_true", help="elicitation: cancel")
    answer.add_argument("--content", help="JSON object for --accept")
    mode = commands.add_parser("mode", parents=[common])
    mode.add_argument("id")
    mode.add_argument("mode")
    config = commands.add_parser("config", parents=[common])
    config.add_argument("id")
    config.add_argument("config")
    config.add_argument("value")
    transcript = commands.add_parser("transcript", parents=[common])
    transcript.add_argument("id")
    transcript.add_argument("--before", type=int)
    transcript.add_argument("--limit", type=int)
    files = commands.add_parser("files", parents=[common])
    files.add_argument("id")
    files.add_argument("tar")
    args = parser.parse_args(argv)

    def show(value):
        print(json.dumps(value, indent=1), file=out)

    try:
        client = AcpClient(args.url, token_file=args.token_file, client_id=args.client_id or load_client_id(args.client_id_file),
                           allow_remote=args.allow_remote, prefix=args.prefix, auto_attach=args.take_over)
        command = args.command
        if command == "health":
            show(client.health())
        elif command == "harnesses":
            reply = client.harnesses(args.refresh)
            if args.json:
                show(reply)
            else:
                print(f"backend: {reply.get('backend')}", file=out)
                for item in reply.get("harnesses", []):
                    what = "available" if item.get("available") else f"unavailable ({item.get('reason', 'no reason given')})"
                    adapter = item.get("adapter") or {}
                    print(f"  {item.get('name'):<16} {what}" + (f"  {adapter.get('name')} {adapter.get('version')}" if adapter else ""), file=out)
        elif command == "create":
            features = {}
            if args.no_forms:
                features["elicitation_form"] = False
            if args.no_boolean:
                features["boolean_options"] = False
            files_in = {name: pathlib.Path(path).read_bytes() for name, path in _pairs(args.file, "--file").items()}
            config_in = {name: _config_value(value) for name, value in _pairs(args.config, "--config").items()}
            reply = client.create(args.harness, args.title, config_in or None, features or None, files_in or None, args.key)
            show(reply) if args.json else print(reply["id"] + ("  (replayed)" if reply.get("replayed") else f"  {reply.get('state', '')}"), file=out)
        elif command == "list":
            items = client.sessions(args.harness, args.state, args.limit)
            if args.json:
                show(items)
            else:
                now = time.time()
                for item in items:
                    mark = "!" if item.get("attention") not in (None, "none") else " "
                    print(f"{item['id']} {mark} {item.get('state', ''):<16} {item.get('harness', ''):<14} {_age(max(0, now - item.get('updated', now))):>4}  {item.get('title') or ''}", file=out)
        elif command == "show":
            snap = client.snapshot(args.id)
            show(snap) if args.json else print(format_snapshot(snap), file=out)
        elif command == "attach":
            show(client.attach(args.id, args.name))
        elif command == "prompt":
            blocks = ([{"type": "text", "text": " ".join(args.text)}] if args.text else []) + [image_block(p) for p in args.image or []] \
                + [link_block(u) for u in args.link or []]
            if args.follow:
                return _prompt_follow(client, args, blocks, out, err)
            show(client.prompt(args.id, blocks))
        elif command == "follow":
            return _follow(client, args, out, err)
        elif command == "answer":
            return _answer(client, args, show)
        elif command == "cancel":
            show(client.cancel(args.id))
        elif command == "mode":
            show(client.set_mode(args.id, args.mode))
        elif command == "config":
            show(client.set_config_option(args.id, args.config, _config_value(args.value)))
        elif command == "transcript":
            page = client.transcript(args.id, args.before, args.limit)
            if args.json:
                show(page)
            else:
                renderer = Renderer(out, args.id)
                for event in page["events"]:
                    renderer.feed(event)
                renderer.end_text()
                print(f"-- head {page['head']}, tail {page['tail']}" + (", older items exist (--before)" if page.get("more") else ""), file=out)
        elif command == "close":
            show(client.close(args.id))
        elif command == "delete":
            show(client.delete(args.id))
        elif command == "files":
            show({"tar": args.tar, "bytes": client.files(args.id, args.tar)})
    except NotController as error:
        who = (error.controller or {}).get("name") or (error.controller or {}).get("client") or "another phone"
        print(f"acpclient: {who} controls this session; rerun with --take-over to take control", file=err)
        return EXIT_NOT_CONTROLLER
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
    except TimeoutError as error:
        print(f"acpclient: {error}", file=err)
        return EXIT_TIMEOUT
    except (ApiError, ValueError, OSError, tarfile.TarError, RuntimeError) as error:
        print(f"acpclient: {error}", file=err)
        return EXIT_ERROR
    return EXIT_OK


def _answer(client, args, show):
    chosen = [args.option is not None, args.cancel, args.accept, args.decline, args.dismiss]
    if sum(chosen) != 1:
        raise ValueError("give exactly one of OPTION_ID, --cancel, --accept, --decline, --dismiss")
    if args.content is not None and not args.accept:
        raise ValueError("--content goes with --accept")
    if args.option is not None:
        show(client.answer(args.id, args.request, option_id=args.option))
    elif args.cancel:
        show(client.answer(args.id, args.request, outcome="cancelled"))
    elif args.accept:
        content = json.loads(args.content) if args.content is not None else None
        if content is not None and not isinstance(content, dict):
            raise ValueError("--content must be a JSON object")
        show(client.answer(args.id, args.request, action="accept", content=content))
    else:
        show(client.answer(args.id, args.request, action="decline" if args.decline else "cancel"))
    return EXIT_OK


def _stream(client, session_id, after, args, out, err, stop_at_turn_end, deadline, request_id=None):
    """Print events until the turn ends (if asked), the deadline passes or the stream is interrupted. Returns an exit code. The turn
    waited for is `request_id` (a prompt's own request, or the turn running when a follow began), else the first turn that starts after
    the cursor `after`; events replayed by a resync are shown but never complete the wait (_ends_turn)."""
    renderer = None if args.json else Renderer(out, session_id, show_thoughts=not getattr(args, "no_thoughts", False))

    def retrying(error, delay, failures):
        print(f"acpclient: connection lost ({error}); retrying in {delay:.1f} s", file=err, flush=True)

    def connected():
        print("acpclient: connected", file=err, flush=True)

    follower = client.follow(session_id, after, deadline=deadline, on_retry=retrying, on_connected=connected)
    code = EXIT_OK
    try:
        for event in follower:
            if renderer is None:
                print(json.dumps(event, separators=(",", ":")), file=out, flush=True)
            else:
                renderer.feed(event)
            if stop_at_turn_end and _ends_turn(event, request_id, after):
                reason = turn_ended(event)
                code = EXIT_OK if reason == "end_turn" else EXIT_BAD_TURN
                break
            if stop_at_turn_end and request_id is not None and event.get("kind") == "response" \
                    and (event.get("msg") or {}).get("id") == request_id and "error" in event["msg"]:
                code = EXIT_BAD_TURN  # the adapter refused the prompt; no turn follows
                break
            if stop_at_turn_end and follower.state == "failed":
                code = EXIT_BAD_TURN
                break
    except TimeoutError as error:
        print(f"acpclient: {error}", file=err)
        code = EXIT_TIMEOUT
    finally:
        if renderer is not None:
            renderer.end_text()
    return code


def _follow(client, args, out, err):
    deadline = None if args.timeout is None else client._clock() + args.timeout
    after, request_id = args.after, None
    if after is None:
        after = 0
        if args.until_turn_end:  # wait for a turn: the running one from its start, else the next one
            snap = client.snapshot(args.id)
            if snap.get("turn"):
                after, request_id = max(0, snap["turn"]["seq"] - 1), snap["turn"].get("request_id")
            else:
                after = snap["head"]
    return _stream(client, args.id, after, args, out, err, args.until_turn_end, deadline, request_id=request_id)


def _prompt_follow(client, args, blocks, out, err):
    after = client.snapshot(args.id)["head"]
    reply = client.prompt(args.id, blocks)
    print(json.dumps({"id": reply["id"], "seq": reply.get("seq"), "replayed": bool(reply.get("replayed"))}), file=err, flush=True)
    return _stream(client, args.id, max(after, 0), args, out, err, True, client._clock() + args.timeout, request_id=reply["id"])


if __name__ == "__main__":
    sys.exit(main())
