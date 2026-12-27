#!/usr/bin/env python3
"""conformance: check that a job-API server behaves as docs/JOB_API.md says, using its test harness.

    python3 lab/client/conformance.py --url URL --token-file FILE --output results.jsonl [--only CHECK ...]
                                      [--toggle-settings] [--allow-remote]

The server must be in test mode: harness `test-shell` runs the prompt as a POSIX shell script in the job's work
directory (agentd: AGENTD_TEST_MODE=1; on the workstation: tests/workstation_agentd.py). Jobs run one at a time and
use no subscription quota; a full run takes about two minutes. Prints and appends one JSON line per check
(PASS/FAIL). Settings are only read and re-posted unchanged unless --toggle-settings, which switches LAN protection
off and back on; where health says lan_guard.state is "none" (the app: LAN protection is not built) it instead checks
that block_lan true is refused with 501 and changes nothing.

From the command line, with ANDROID_SERIAL set (scripts/tablet and install-and-test set it), a full run also appends one results-ledger
row (runner conformance, task conformance; backend vm for the agentd port 8765, else app; --backend overrides). Library use (run()) never writes.
"""
import argparse
import json
import os
import pathlib
import random
import secrets
import socket
import sys
import tarfile
import tempfile
import time
import urllib.parse

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "android-lab-common"))
import results_ledger  # noqa: E402
from jobclient import ACTIVE, JOB_ID, ApiError, JobClient, probe as jobclient_probe  # noqa: E402

TEST_HARNESS = "test-shell"
LOG_TAIL = 4000
CHECKS = []


def check(function):
    CHECKS.append(function)
    return function


def expect(condition, message, value=None):
    if not condition:
        raise AssertionError(message + ("" if value is None else ": " + json.dumps(value, default=str)[:600]))


def refused(status, call, *args, **kwargs):
    try:
        result = call(*args, **kwargs)
    except ApiError as error:
        expect(error.status == status, f"expected HTTP {status}, got {error.status}", error.body)
        expect(isinstance(error.body, dict) and isinstance(error.body.get("error"), str), "error body is not {error}",
               error.body)
        return error
    raise AssertionError(f"expected HTTP {status}, got a reply: {json.dumps(result)[:300]}")


def files_of(client, job_id):
    """The job's work directory as {name: bytes or None for directories and links}. Reads (never unpacks) the
    small archive of a job this module made."""
    with tempfile.TemporaryDirectory() as tmp:
        client.download(job_id, os.path.join(tmp, "work.tar"))
        with tarfile.open(os.path.join(tmp, "work.tar")) as tar:
            return {m.name.removeprefix("./"): tar.extractfile(m).read() if m.isfile() else None for m in tar}


def wait_running(client, job_id, marker, limit=30):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        job = client.job(job_id)
        if job["state"] == "running" and marker in job["log_tail"]:
            return job
        expect(job["state"] in ACTIVE, "job ended before it was cancelled", job)
        time.sleep(0.3)
    raise AssertionError(f"job did not print {marker!r} within {limit} s")


def succeeded(client, job_id, limit=60):
    """Wait for a fixture job that should simply work: its output counts only if it exited by itself with 0."""
    job = client.wait(job_id, limit=limit)
    expect(job["state"] == "exited" and job.get("exit") == 0 and job.get("timed_out") is False,
           "fixture job did not exit cleanly", job)
    return job


def sleepers(tag):
    """Shell that leaves two processes behind, one in its own session: `sleep tag` and `sleep tag+1`."""
    return f"(setsid sleep {tag} &); (sleep {tag + 1} &); "


def new_tag():
    return random.randint(10000, 99999) * 10 + 1  # tag and tag + 1 differ in the last digit only


def expect_gone(client, tag, what):
    """A later job checks that the sleepers of an earlier one are gone (same user, so pgrep sees them)."""
    pattern = f"sleep {tag // 10}[12]"  # matches both sleeps but not the probe's own command line
    probe = succeeded(client, client.submit(TEST_HARNESS, f"if pgrep -f '{pattern}' >/dev/null; then echo ALIVE; "
                                                          "else echo GONE; fi", timeout=60))
    expect(probe["log_tail"].strip() == "GONE", f"a process survived its {what} job", probe)


@check
def auth(ctx):
    """Every endpoint needs the bearer token, including an existing job's status, files and cancel: none or a wrong
    one gets 401 and no data, and a refused cancel leaves the job running."""
    c = ctx.client
    job_id = c.submit(TEST_HARNESS, "echo started; sleep 300", timeout=600)
    wait_running(c, job_id, "started")
    unauthorized(c.url, job_id, c._token)
    job = c.job(job_id)
    expect(job["state"] == "running", "a cancel without the token changed the job", job)  # run() cancels it


def unauthorized(url, job_id, token):
    """The right token under another scheme is refused too. (agentd also takes the bare token without a scheme,
    JOB_API.md "Where agentd differs"; that is not checked.)"""
    for method, path in (("GET", "/v1/health"), ("GET", "/v1/settings"), ("POST", "/v1/jobs"), ("POST", "/v1/settings"),
                         ("GET", f"/v1/jobs/{job_id}"), ("GET", f"/v1/jobs/{job_id}/files"),
                         ("POST", f"/v1/jobs/{job_id}/cancel"), ("GET", "/v1/jobs/0123456789abcdef")):
        for header in ({}, {"Authorization": "Bearer wrong-" + "x" * 30}, {"Authorization": "Basic Zm9vOmJhcg=="},
                       {"Authorization": "Basic " + token}, {"Authorization": "Token " + token}):
            data = b"{}" if method == "POST" else None  # {} changes nothing even if auth were missing
            # probe(): no proxy, no redirect (these carry the real token), bounded in time and size
            status, body = jobclient_probe(url + path, method, header, data)
            what = f"{method} {path} with {list(header) or 'no header'}"
            expect(status == 401, f"{what}: HTTP {status}")
            # The body is never put in the result: it could hold the token.
            expect(token.encode() not in body, f"{what}: the 401 body contains the token ({len(body)} bytes)")
            try:
                parsed = json.loads(body)
            except ValueError:
                parsed = None
            expect(isinstance(parsed, dict) and set(parsed) == {"error"} and isinstance(parsed["error"], str)
                   and token not in parsed["error"]  # also when sent as JSON \u escapes
                   and job_id not in parsed["error"],
                   f"{what}: the 401 body is not just {{\"error\": text}} without the token ({len(body)} bytes, "
                   "not shown)")


@check
def health(ctx):
    """Health has the documented fields and types."""
    body = ctx.client.health()
    expect(body.get("ok") is True, "ok is not true", body)
    harnesses = body.get("harnesses")
    expect(isinstance(harnesses, dict) and all(v is None or isinstance(v, str) for v in harnesses.values()),
           "harnesses is not {name: version or null}", harnesses)
    expect(isinstance(body.get("settings", {}).get("block_lan"), bool), "settings.block_lan is not a boolean", body)
    guard = body.get("lan_guard")
    expect(isinstance(guard, dict) and guard.get("state") in ("on", "off", "unknown", "none"), "lan_guard.state", guard)
    expect("error" in guard, "lan_guard.error missing", guard)
    expect(isinstance(body.get("service", {}), dict), "service is not an object", body)
    expect(isinstance(body.get("queue"), int) and body["queue"] >= 0, "queue is not a count", body)
    expect(isinstance(body.get("uncontained_jobs"), list), "uncontained_jobs is not a list", body)
    expect("browser_cdp" in body, "browser_cdp missing (null when there is no browser)", body)


@check
def job_lifecycle(ctx):
    """Input files land in the work directory (with subdirectories), the exit code and log come back, and the
    work directory comes back as tar with what the job wrote."""
    c = ctx.client
    a, b = random.randint(1000, 9999), random.randint(1000, 9999)
    job_id = c.submit(TEST_HARNESS, 'read a b < in/numbers.txt; echo $((a * b)) > product.txt; '
                                    'echo "hello from the job"; echo "to stderr" >&2; exit 3',
                      timeout=60, files={"in/numbers.txt": f"{a} {b}\n".encode(), "empty": b""})
    job = c.wait(job_id, limit=60)
    expect(job["state"] == "exited" and job["exit"] == 3 and job["timed_out"] is False, "final state", job)
    for key, kind in (("id", str), ("harness", str), ("timeout", int), ("created", (int, float)),
                      ("started", (int, float)), ("seconds", (int, float)), ("log_tail", str)):
        expect(isinstance(job.get(key), kind), f"{key} missing or wrong type", job)
    expect(job["id"] == job_id and job["harness"] == TEST_HARNESS and job["timeout"] == 60, "echoed fields", job)
    expect(job["stray_processes_killed"] in (0, None), "stray_processes_killed for a job that left nothing", job)
    expect("hello from the job" in job["log_tail"] and "to stderr" in job["log_tail"], "log tail", job)
    files = files_of(c, job_id)
    expect(files.get("product.txt", b"").strip() == str(a * b).encode(), "product.txt", files)
    expect(files.get("in/numbers.txt") == f"{a} {b}\n".encode() and files.get("empty") == b"", "input files", files)


@check
def log_tail(ctx):
    """log_tail is the last 4000 bytes of the job's output."""
    c = ctx.client
    job_id = c.submit(TEST_HARNESS, 'i=0; while [ $i -lt 600 ]; do echo "line $i of the log"; i=$((i+1)); done; '
                                    'echo END-OF-LOG', timeout=60)
    job = succeeded(c, job_id)
    tail = job["log_tail"].encode()
    expect(LOG_TAIL - 100 < len(tail) <= LOG_TAIL, f"log_tail is {len(tail)} bytes")
    expect(job["log_tail"].endswith("line 599 of the log\nEND-OF-LOG\n"), "log_tail does not end with the output",
           job["log_tail"][-80:])


@check
def bad_requests(ctx):
    """Malformed jobs get 400 with {error}, a body that is not a JSON object is never accepted, and unknown jobs
    and paths get 404."""
    c = ctx.client
    for body in ({"harness": "no-such-harness", "prompt": "true"}, {"harness": "omp", "prompt": "true"},  # omp (Oh My Pi) is paused (D65)
                 {"harness": TEST_HARNESS},
                 {"harness": TEST_HARNESS, "prompt": ""}, {"harness": TEST_HARNESS, "prompt": ["true"]},
                 {"prompt": "true"}, {"harness": TEST_HARNESS, "prompt": "true", "timeout": "soon"},
                 {"harness": TEST_HARNESS, "prompt": "true", "files": {"../outside": ""}},
                 {"harness": TEST_HARNESS, "prompt": "true", "files": {"a/../../outside": ""}},
                 {"harness": TEST_HARNESS, "prompt": "true", "files": {"/tmp/absolute": ""}},
                 {"harness": TEST_HARNESS, "prompt": "true", "files": {"bad-base64": "abc"}}):
        refused(400, c.submit_raw, body)  # tracked: a job a faulty server accepts is still cancelled
    for method, path in (("GET", "/v1/jobs/0123456789abcdef"), ("GET", "/v1/jobs/0123456789abcdef/files"),
                         ("POST", "/v1/jobs/0123456789abcdef/cancel"), ("GET", "/v1/jobs/not-an-id"),
                         ("GET", "/v1/nothing"), ("POST", "/v1/nothing")):
        refused(404, c.call, method, path, {} if method == "POST" else None)
    # A JSON body that is not an object must not be accepted. The contract says 400; agentd drops the connection
    # instead (JOB_API.md "Where agentd differs"). A dropped connection does not show that no job was made, so the
    # server must then be idle: nothing queued, and a marker job starts at once.
    dropped = False
    for path in ("/v1/jobs", "/v1/settings"):
        for body in ([], 1, "x"):
            try:
                result = c.call("POST", path, body)
            except ApiError as error:
                expect(error.status in (400, None), f"POST {path} {json.dumps(body)}: HTTP {error.status}", error.body)
                dropped = dropped or error.status is None
                continue
            if path == "/v1/jobs" and isinstance(result, dict):
                c.track(result.get("id"))
            raise AssertionError(f"POST {path} {json.dumps(body)} was accepted: {json.dumps(result)[:200]}")
    if dropped:
        expect(c.health()["queue"] == 0, "jobs queued after requests whose connection was dropped")
        marker = succeeded(c, c.submit(TEST_HARNESS, "true", timeout=60), limit=30)
        expect(marker["started"] - marker["created"] < 5, "a marker job waited: something was running", marker)


@check
def timeout_bounds(ctx):
    """timeout defaults to 600 s and is clamped to 10..3600 s."""
    c = ctx.client
    for asked, expected in ((None, 600), (1, 10), (99999, 3600), (45, 45)):
        job = c.wait(c.submit(TEST_HARNESS, "true", timeout=asked), limit=30)
        expect(job["timeout"] == expected and job["state"] == "exited" and job["exit"] == 0,
               f"timeout {asked} should become {expected}", job)


@check
def cancel_running(ctx):
    """Cancelling a running job answers "cancelling", then the job ends "cancelled" and everything it started is
    gone."""
    c, tag = ctx.client, new_tag()
    job_id = c.submit(TEST_HARNESS, sleepers(tag) + "echo started; sleep 300", timeout=600)
    wait_running(c, job_id, "started")
    reply = c.cancel(job_id)
    expect(reply == {"id": job_id, "state": "cancelling"}, "cancel reply", reply)
    job = c.wait(job_id, limit=40)
    expect(job["state"] == "cancelled" and job["timed_out"] is False, "final state", job)
    expect(job["seconds"] < 40, "cancel took too long", job)
    again = c.cancel(job_id)
    expect(again == {"id": job_id, "state": "cancelled"}, "cancelling a cancelled job again", again)
    expect_gone(c, tag, "cancelled")


@check
def cancel_queued(ctx):
    """A job cancelled while queued never starts, even after the job before it ends."""
    c = ctx.client
    blocker = c.submit(TEST_HARNESS, "echo blocking; sleep 300", timeout=600)
    wait_running(c, blocker, "blocking")
    queued = c.submit(TEST_HARNESS, "touch ran-marker", timeout=60)
    expect(c.job(queued)["state"] == "queued", "second job is not queued behind the first", c.job(queued))
    expect(c.health()["queue"] >= 1, "health.queue does not count the queued job")
    reply = c.cancel(queued)
    expect(reply == {"id": queued, "state": "cancelled"}, "cancel reply for a queued job", reply)
    c.cancel(blocker)
    c.wait(blocker, limit=40)
    time.sleep(2)  # give a wrongly started job time to run
    job = c.job(queued)
    expect(job["state"] == "cancelled" and "started" not in job and "exit" not in job, "queued job ran", job)
    expect("ran-marker" not in files_of(c, queued), "queued job's prompt ran")


@check
def timeout_kills(ctx):
    """A job that ignores SIGTERM, with children that ignore it too, is killed after its timeout; it ends "exited"
    with timed_out true and everything it started is gone."""
    c, tag = ctx.client, new_tag()
    job_id = c.submit(TEST_HARNESS, "trap '' TERM; " + sleepers(tag) + "echo started; sleep 300", timeout=10)
    job = c.wait(job_id, limit=10 + 45)
    expect(job["state"] == "exited" and job["timed_out"] is True, "final state", job)
    expect(10 <= job["seconds"] < 10 + 40, "seconds", job)
    expect_gone(c, tag, "timed-out")


@check
def stray_processes(ctx):
    """Processes a job leaves behind, even in their own session, are killed when it exits and counted."""
    c, tag = ctx.client, new_tag()
    job = succeeded(c, c.submit(TEST_HARNESS, sleepers(tag) + "sleep 0.5; echo started", timeout=60))
    expect(job["stray_processes_killed"] is None or job["stray_processes_killed"] >= 2, "stray count", job)
    expect_gone(c, tag, "finished")


@check
def files_archive(ctx):
    """/files is a complete tar of the work directory: files with their content, and links stored as links with
    their targets (the server never follows them, even to /etc)."""
    c = ctx.client
    job_id = c.submit(TEST_HARNESS, "mkdir -p d/e; echo inside > d/e/f.txt; ln -s /etc/hostname absolute-link; "
                                    "ln -s ../../.. escaping-link; ln -s d/e/f.txt inner-link", timeout=60)
    succeeded(c, job_id)
    with tempfile.TemporaryDirectory() as tmp:
        tar = os.path.join(tmp, "work.tar")
        c.download(job_id, tar)  # checks that the stream is complete
        with tarfile.open(tar, "r:") as archive:  # this check's own small archive; read, never unpacked
            members = {m.name.removeprefix("./"): m for m in archive}
            content = archive.extractfile(members["d/e/f.txt"]).read() if "d/e/f.txt" in members else None
    expect(content == b"inside\n", "d/e/f.txt", sorted(members))
    links = {name: (m.issym(), m.linkname) for name, m in members.items() if name.endswith("-link")}
    expect(links == {"absolute-link": (True, "/etc/hostname"), "escaping-link": (True, "../../.."),
                     "inner-link": (True, "d/e/f.txt")}, "links not stored as links with their targets", links)


@check
def settings(ctx):
    """GET /v1/settings is {block_lan}; POST answers with the saved settings, which health reports too. While
    lan_guard.state is "none" there is no LAN protection to switch: block_lan stays false, POST true is 501, POST
    false is 200."""
    c, changed = ctx.client, False
    current = c.settings()
    expect(set(current) == {"block_lan"} and isinstance(current["block_lan"], bool), "settings", current)
    unavailable = c.health()["lan_guard"]["state"] == "none"
    if unavailable:
        expect(current == {"block_lan": False}, "block_lan is not false while lan_guard.state is none", current)
        if ctx.toggle_settings:
            try:
                c.set_settings(True)
            except ApiError as error:
                expect(error.status == 501, f"POST block_lan true: HTTP {error.status}", error.body)
            else:
                raise AssertionError("POST block_lan true was accepted while lan_guard.state is none")
        states = [False]
    else:
        states = [not current["block_lan"], current["block_lan"]] if ctx.toggle_settings else [current["block_lan"]]
    try:
        for wanted in states:
            changed = changed or wanted != current["block_lan"]
            reply = c.set_settings(wanted)
            expect(reply == {"block_lan": wanted}, "POST reply", reply)
            expect(c.settings() == {"block_lan": wanted}, "GET after POST")
            health = c.health()
            expect(health["settings"] == {"block_lan": wanted}, "health.settings", health["settings"])
            expect(health["lan_guard"]["state"] == ("none" if unavailable else "on" if wanted else "off"),
                   "lan_guard.state", health["lan_guard"])
    finally:
        if changed:  # put it back without trusting a GET: reading may be what just failed
            try:  # the POST reply is the saved settings (JOB_API.md), so it is the confirmation
                reply = c.set_settings(current["block_lan"])
                restored = True if reply == current else f"server answered {reply}"
            except Exception as error:
                restored = repr(error)
            if restored is not True:
                raise AssertionError(f"LAN protection NOT restored to block_lan={current['block_lan']}: {restored}; "
                                     "set it by hand")


def keyed_post(c, key, data):
    """POST /v1/jobs with exactly these body bytes and this Idempotency-Key value (as sent: with quotes or not).
    Returns (HTTP status, the JSON reply or None). A job id in the reply is tracked for clean_up; a request that fails
    without any reply may have made a job nobody can identify, which makes the run uncertain."""
    headers = {"Authorization": "Bearer " + c._token, "Content-Type": "application/json", "Idempotency-Key": key}
    try:
        status, payload = jobclient_probe(c.url + "/v1/jobs", "POST", headers, data)
    except Exception:
        c.uncertain = True
        raise
    try:
        reply = json.loads(payload)
    except ValueError:
        reply = None
    if isinstance(reply, dict) and "id" in reply:
        c.track(reply["id"])
    return status, reply


class SlowRequest:
    """POST /v1/jobs with an Idempotency-Key whose body arrives in two parts: the headers and all but the last `hold`
    bytes now, the rest at finish(). Until then the server is handling the request, and must hold the key."""

    def __init__(self, c, key, data, hold=8):
        self.client, self.rest = c, data[-hold:]
        parts = urllib.parse.urlsplit(c.url)
        self.sock = socket.create_connection((parts.hostname, parts.port), timeout=30)
        head = (f"POST /v1/jobs HTTP/1.1\r\nHost: {parts.netloc}\r\nAuthorization: Bearer {c._token}\r\n"
                f"Content-Type: application/json\r\nIdempotency-Key: {key}\r\nContent-Length: {len(data)}\r\n"
                "Connection: close\r\n\r\n").encode()
        self.sock.sendall(head + data[:-hold])

    def abandon(self):
        self.sock.close()

    def finish(self):
        """Send the rest and read the reply: (HTTP status, the JSON reply or None)."""
        try:
            self.sock.sendall(self.rest)
            chunks = []
            while len(b"".join(chunks)) < 1 << 20:
                chunk = self.sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
            head, _, payload = b"".join(chunks).partition(b"\r\n\r\n")
            status = int(head.split()[1])
        except Exception:
            self.client.uncertain = True
            raise
        finally:
            self.sock.close()
        try:
            reply = json.loads(payload)
        except ValueError:
            reply = None
        if isinstance(reply, dict) and "id" in reply:
            self.client.track(reply["id"])
        return status, reply


@check
def idempotency(ctx):
    """POST /v1/jobs with an Idempotency-Key: the first request makes the job (201), the same key and body bytes
    again is 200 {id, replayed: true} and makes nothing, the same key with other bytes is 422, a key still being
    handled is 409 (the first request's body is held back to keep it so), and a request that fails (400, or a
    connection that ends mid-body) leaves no record, so a corrected retry with that key works. A running job holds
    the queue, so the queue length shows whether a request made a job. (A restart is checked by each server's own tests.)"""
    c = ctx.client
    holder = c.submit(TEST_HARNESS, "echo started; sleep 300", timeout=600)
    wait_running(c, holder, "started")

    def queued(expected, what):
        expect(c.health()["queue"] == expected, f"{what}: the queue should hold {expected} job(s)", c.health())

    def request(prompt, timeout=60):
        return json.dumps({"harness": TEST_HARNESS, "prompt": prompt, "timeout": timeout}).encode()

    queued(0, "before the first request")
    k1, body = secrets.token_urlsafe(16), request("true")
    status, first = keyed_post(c, k1, body)
    expect(status == 201 and isinstance(first, dict) and set(first) == {"id"} and JOB_ID.fullmatch(first["id"] or ""),
           f"the first request with a key should be 201 {{id}}, got HTTP {status}", first)
    queued(1, "after the first request")
    for sent in (k1, '"' + k1 + '"'):
        status, again = keyed_post(c, sent, body)
        expect(status == 200 and again == {"id": first["id"], "replayed": True},
               f"a replay with key {sent!r} should be 200 {{id, replayed: true}}, got HTTP {status}", again)
    queued(1, "after replays")

    # The hash is over the exact bytes: other content, and the same content written differently, are both a mismatch.
    for other in (request("echo other"), body.replace(b'", "', b'",  "')):
        expect(other != body and json.loads(other) is not None, "test setup: the bytes should differ")
        status, reply = keyed_post(c, k1, other)
        expect(status == 422 and isinstance(reply, dict) and isinstance(reply.get("error"), str) and "id" not in reply,
               f"the same key with other body bytes should be 422 {{error}}, got HTTP {status}", reply)
    queued(1, "after mismatches")

    # A key that is not 16 to 64 of [A-Za-z0-9_-] is refused, and makes no job.
    for bad in ("short", "x" * 65, "a" * 15 + "!", '"' + "a" * 16, "a" * 16 + '"', "a b " * 5):
        status, reply = keyed_post(c, bad, request("true"))
        expect(status == 400 and isinstance(reply, dict) and isinstance(reply.get("error"), str) and "id" not in reply,
               f"Idempotency-Key {bad!r} should be 400 {{error}}, got HTTP {status}", reply)
    queued(1, "after refused keys")

    # A failed request leaves no record: the same key with a good body then makes a job.
    k2 = secrets.token_urlsafe(16)
    status, reply = keyed_post(c, k2, json.dumps({"harness": TEST_HARNESS}).encode())
    expect(status == 400 and isinstance(reply, dict) and "id" not in reply, f"a job without a prompt: HTTP {status}", reply)
    status, second = keyed_post(c, k2, request("true", 61))
    expect(status == 201 and isinstance(second, dict) and second.get("id") not in (None, first["id"]),
           f"the key of a refused request should be free, got HTTP {status}", second)
    queued(2, "after the corrected retry")

    # A connection that ends mid-body made no job and holds no key.
    k3, lost_body = secrets.token_urlsafe(16), request("true", 62)
    lost = SlowRequest(c, k3, lost_body)
    time.sleep(1)
    lost.abandon()
    deadline = time.monotonic() + 10
    while True:
        status, third = keyed_post(c, k3, lost_body)
        if status != 409 or time.monotonic() > deadline:
            break
        time.sleep(0.5)  # the server has not noticed the closed connection yet
    expect(status == 201 and isinstance(third, dict) and third.get("id") not in (None, first["id"], second["id"]),
           f"the key of a request cut off mid-body should be free, got HTTP {status}", third)
    queued(3, "after the cut-off request")

    # Last, because it needs the server to see a request that is not complete: a key being handled is 409, whoever
    # asks, and the first request still makes its job. (A proxy that reads a whole body before it forwards it, like
    # the phone listener's bridge, hides the request until then: through it, this step is the one that differs.)
    k4, slow_body = secrets.token_urlsafe(16), request("true", 63)
    slow = SlowRequest(c, k4, slow_body)
    try:
        time.sleep(1)  # the server has read the headers by now
        for data in (slow_body, request("echo other")):
            status, reply = keyed_post(c, k4, data)
            expect(status == 409 and isinstance(reply, dict) and isinstance(reply.get("error"), str) and "id" not in reply,
                   f"a key still being handled should be 409 {{error}}, got HTTP {status}", reply)
        queued(3, "while the first request was held")
        status, fourth = slow.finish()
    finally:
        slow.abandon()
    expect(status == 201 and isinstance(fourth, dict) and JOB_ID.fullmatch(fourth.get("id") or ""),
           f"the held first request should still be 201 {{id}}, got HTTP {status}", fourth)
    status, again = keyed_post(c, k4, slow_body)
    expect(status == 200 and again == {"id": fourth["id"], "replayed": True}, f"replay after the 409: HTTP {status}", again)
    queued(4, "after the held request")


class Tracked:
    """The client, remembering every job it submits so that run() can stop what a failed check left behind."""

    def __init__(self, client):
        self._client, self.submitted, self.uncertain = client, [], False

    def __getattr__(self, name):
        return getattr(self._client, name)

    def submit(self, *args, **kwargs):
        try:
            job_id = self._client.submit(*args, **kwargs)
        except Exception as error:
            # Only an error status (with the server's {error}) says no job was made. A lost, cut or unusable reply
            # may follow a job the server queued: it cannot be identified, so the run must not go on (no retry).
            if not (isinstance(error, ApiError) and error.status is not None and error.status >= 400):
                self.uncertain = True
            raise
        self.submitted.append(job_id)
        return job_id

    def submit_raw(self, body):
        """POST /v1/jobs with a hand-made body, tracked like submit(): an id in the reply is kept for clean_up(),
        and an accepted reply without a usable id, or no reply, makes the run uncertain."""
        try:
            reply = self._client.call("POST", "/v1/jobs", body)
        except Exception as error:
            if not (isinstance(error, ApiError) and error.status is not None and error.status >= 400):
                self.uncertain = True
            raise
        self.track(reply.get("id") if isinstance(reply, dict) else None)
        return reply

    def track(self, job_id):
        """Keep a job id a server returned; one that is not an id means a job may exist that cannot be stopped."""
        if isinstance(job_id, str) and JOB_ID.fullmatch(job_id):
            if job_id not in self.submitted:
                self.submitted.append(job_id)
        else:
            self.uncertain = True


class Context:
    def __init__(self, client, toggle_settings=False):
        self.client, self.toggle_settings = Tracked(client), toggle_settings


def clean_up(client):
    """Cancel the jobs a check left queued or running and wait until they are final. Returns (ids not final, ids
    that ended "failed"): no check expects a failed job, and agentd marks one failed when its processes could not be
    confirmed stopped."""
    left, failed = [], []
    for job_id in client.submitted:
        try:
            if client.job(job_id)["state"] in ACTIVE:
                client.cancel(job_id)
            if client.wait(job_id, limit=60)["state"] == "failed":
                failed.append(job_id)
        except Exception:
            left.append(job_id)
    client.submitted.clear()
    return left, failed


def run(ctx, only=None, output=None):
    """Run the checks; returns [{check, result, seconds, detail}] and appends each line to output if given. After
    each check, jobs it left queued or running are cancelled; if one cannot be brought to a final state, the run
    stops there (later checks would only queue behind it), as it does after a submit whose outcome is unknown."""
    results = []
    for function in CHECKS:
        if only and function.__name__ not in only:
            continue
        start = time.monotonic()
        try:
            function(ctx)
            result, detail = "PASS", None
        except AssertionError as error:
            result, detail = "FAIL", str(error)
        except Exception as error:  # a server that breaks a check must not stop the others
            result, detail = "FAIL", f"{type(error).__name__}: {error}"
        left, failed = clean_up(ctx.client)
        if failed:
            result, detail = "FAIL", f"{detail or 'checks passed'}; jobs ended failed: {failed}"
        if left:
            result, detail = "FAIL", f"{detail or 'checks passed'}; jobs not stopped after the check: {left}; run stopped"
        if ctx.client.uncertain:
            left = left or ["unknown"]
            result, detail = "FAIL", (f"{detail or 'checks passed'}; a submit failed without a reply from the server, "
                                      "so a job may be queued that this run cannot identify or stop; run stopped "
                                      "(cleanup not confirmed: check the server's queue)")
        line = {"check": function.__name__, "result": result, "seconds": round(time.monotonic() - start, 1),
                "detail": detail, "url": ctx.client.url, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        results.append(line)
        print(json.dumps(line), flush=True)
        if output:
            with open(output, "a") as handle:
                handle.write(json.dumps(line) + "\n")
        if left:
            break
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", required=True)
    parser.add_argument("--token-file", required=True)
    parser.add_argument("--output", help="JSONL file to append results to")
    parser.add_argument("--only", nargs="+", choices=[f.__name__ for f in CHECKS])
    parser.add_argument("--toggle-settings", action="store_true", help="switch LAN protection off and back on")
    parser.add_argument("--allow-remote", action="store_true")
    parser.add_argument("--backend", choices=["app", "vm"], help="ledger backend; default vm for a URL on port 8765 (agentd), else app")
    args = parser.parse_args()
    client = JobClient(args.url, token_file=args.token_file, allow_remote=args.allow_remote)
    started = time.monotonic()
    results = run(Context(client, args.toggle_settings), args.only, args.output)
    passed = sum(r["result"] == "PASS" for r in results)
    print(f"{passed}/{len(results)} passed", file=sys.stderr)
    if os.environ.get("ANDROID_SERIAL") and not args.only:  # a subset is not the conformance the planner owes
        backend = args.backend or ("vm" if urllib.parse.urlparse(args.url).port == 8765 else "app")
        sha = os.environ.get("INSTALLED_APK_SHA256")
        error = results_ledger.append(backend=backend, runner="conformance", harness=None, task="conformance",
                                      result="PASS" if passed == len(results) == len(CHECKS) else "FAIL",
                                      seconds=round(time.monotonic() - started, 1),
                                      build={"apk_sha256": sha} if sha and backend == "app" else {}, file=args.output)
        if error:
            print("warning: " + error, file=sys.stderr)
    if passed != len(results):
        return 1
    if len(results) != len(CHECKS):  # --only: the checks that ran passed, but that is not conformance
        print(f"only {len(results)} of {len(CHECKS)} checks ran: not a conformance result", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
