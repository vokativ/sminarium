#!/usr/bin/env python3
"""jobclient: client for the job API in docs/JOB_API.md (agentd in the Linux VM, the app's JobServer on the phone).

Library:
    client = JobClient("http://127.0.0.1:8765", token_file="~/.config/phone-based-agent/vm/agentd-token")
    job_id = client.submit("codex", "Write hello.txt", files={"numbers.txt": b"6 7\n"})
    job = client.wait(job_id)                        # final state, exit code, log tail
    client.download(job_id, "work.tar")              # the job's work directory, as the server's tar

The client does not unpack the archive: it is made from a directory an agent controls, and unpacking it safely is a
separate task (docs/JOB_API.md "Open points"). download() only checks that the stream arrived complete.

CLI (prints JSON; the token is read from a file and never printed):
    jobclient.py [--url URL] [--token-file FILE] health [--refresh]
    jobclient.py ... submit HARNESS PROMPT [--timeout S] [--file NAME=PATH ...]      -> {"id": ...}
    jobclient.py ... status ID | wait ID [--limit S] | cancel ID
    jobclient.py ... files ID OUT.tar
    jobclient.py ... settings [--block-lan on|off]
    jobclient.py ... run HARNESS PROMPT [--timeout S] [--file NAME=PATH ...] [--tar OUT.tar]
                     submit, wait, then (with --tar) download the work directory; prints the job either way, exits
                     0 only if it exited by itself with code 0 and (with --tar) its files were downloaded

The connection is plain HTTP with a bearer token, so the client refuses any host but loopback unless allow_remote is
set (--allow-remote). It ignores proxy variables and never follows redirects, so the token goes to that host only.
"""
import argparse
import base64
import contextlib
import functools
import http.client
import ipaddress
import json
import os
import pathlib
import re
import secrets
import socket
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_URL = "http://127.0.0.1:8765"
# Secrets live outside the repo (docs/TESTING.md "Runbook: the Linux VM"); same default as lab/linux-vm/agentd/tests/live/api.py.
DEFAULT_TOKEN_FILE = os.path.join(os.environ.get("PHONE_AGENT_VM_DIR", os.path.expanduser("~/.config/phone-based-agent/vm")),
                                  "agentd-token")
JOB_ID = re.compile(r"[0-9a-f]{16}")
IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9_-]{16,64}")
ACTIVE = ("queued", "running")  # every other state is final
MAX_JSON = 16 << 20  # a status reply is about 5 KB (4000-byte log tail)
MAX_ARCHIVE = 8 << 30  # work directory download
MAX_EXTENSION = 1 << 20  # one PAX or GNU long-name record (a path is at most a few KiB)
MAX_EXTENSION_CHAIN = 8  # extension records before one member (GNU tar writes at most three)


class ApiError(Exception):
    """A request the server refused (status is the HTTP code) or could not be sent (status is None)."""

    def __init__(self, status, message, body=None):
        super().__init__(f"HTTP {status}: {message}" if status else message)
        self.status, self.message, self.body = status, message, body


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # urllib would resend the Authorization header to wherever the redirect points


def opener():
    """An opener that ignores proxy variables, follows no redirect and keeps to each request's deadline."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect, _DeadlineHandler)


def probe(url, method, headers, data=None, limit=30):
    """One request with exactly these headers (no token is added) under the client's rules: no proxy, no redirect,
    the whole exchange within limit seconds and the body within MAX_JSON. Returns (HTTP status, body bytes) for any
    status; conformance.py uses it to send wrong credentials."""
    deadline = time.monotonic() + limit
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    request.deadline, request.watchdogs = deadline, []
    try:
        try:
            reply = opener().open(request, timeout=limit)
        except urllib.error.HTTPError as error:
            reply = error
        try:
            chunks = []
            _read_body(reply, chunks.append, deadline, MAX_JSON, f"{method} {url}")
            return getattr(reply, "code", None) or reply.status, b"".join(chunks)
        finally:
            reply.close()
    finally:
        for timer in request.watchdogs:
            timer.cancel()


def _resolve(host, port, limit):
    """getaddrinfo within limit seconds: an IP literal needs no lookup; a name is resolved in a daemon thread, since
    getaddrinfo itself has no timeout. TimeoutError if the resolver does not answer in time."""
    try:
        address = ipaddress.ip_address(host)
        family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
        return [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (host, port))]
    except ValueError:
        pass
    result = {}

    def lookup():
        try:
            result["addresses"] = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
        except OSError as error:
            result["error"] = error

    thread = threading.Thread(target=lookup, daemon=True)
    thread.start()
    thread.join(limit)
    if thread.is_alive():
        raise TimeoutError(f"resolving {host} took longer than {limit:.1f} s")
    if "error" in result:
        raise result["error"]
    return result["addresses"]


class _DeadlineConnection(http.client.HTTPConnection):
    """A socket timeout only bounds each wait for data, so a server that trickles headers or body could hold a
    request forever. This connection fits name resolution and every connection attempt in the time left, then arms
    a timer that shuts the socket down at the request's deadline (time.monotonic()), which ends whatever read is
    blocked; the caller then reports TimeoutError."""

    def __init__(self, *args, deadline=None, watchdogs=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._deadline, self._watchdogs = deadline, watchdogs

    def _left(self):
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError(f"no connection to {self.host} by the deadline")
        return left

    def connect(self):
        if self._deadline is None:
            return super().connect()
        # socket.create_connection would resolve without a time limit and give each address the full timeout.
        last_error, self.sock = None, None
        for family, kind, proto, _, address in _resolve(self.host, self.port, self._left()):
            sock = socket.socket(family, kind, proto)
            try:
                sock.settimeout(self._left())
                sock.connect(address)
            except OSError as error:
                sock.close()
                last_error = error
                if time.monotonic() >= self._deadline:
                    break
                continue
            self.sock = sock
            break
        if self.sock is None:
            if time.monotonic() >= self._deadline:
                raise TimeoutError(f"no connection to {self.host} by the deadline")
            raise last_error or OSError(f"no address for {self.host}")
        self.sock.settimeout(self.timeout if isinstance(self.timeout, (int, float)) else None)  # gaps between bytes
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock = self.sock  # urllib drops self.sock once the response is open; the response still reads from it

        def expire():
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # already closed

        timer = threading.Timer(max(0.0, self._deadline - time.monotonic()), expire)
        timer.daemon = True
        timer.start()
        self._watchdogs.append(timer)


class _DeadlineHandler(urllib.request.HTTPHandler):
    def http_open(self, request):
        return self.do_open(functools.partial(_DeadlineConnection, deadline=getattr(request, "deadline", None),
                                              watchdogs=getattr(request, "watchdogs", None)), request)


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class JobClient:
    def __init__(self, url=DEFAULT_URL, token=None, token_file=None, allow_remote=False):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "http" or not parts.hostname or parts.path not in ("", "/") or parts.query or parts.fragment:
            raise ValueError(f"expected http://host:port, got {url!r}")
        if not allow_remote and not is_loopback(parts.hostname):
            raise ValueError(f"{parts.hostname} is not loopback; the token would cross the network in clear text "
                             "(allow_remote overrides)")
        if token is None:
            token = pathlib.Path(os.path.expanduser(token_file or DEFAULT_TOKEN_FILE)).read_text().strip()
        if not token or any(c in token for c in "\r\n"):
            raise ValueError("token is empty or not one line")
        self.url = url.rstrip("/")
        self._token = token
        self._opener = opener()

    def __repr__(self):
        return f"JobClient({self.url!r})"  # never the token

    @contextlib.contextmanager
    def _open(self, method, path, body=None, timeout=120, deadline=None, headers=None):
        """Send one request and yield the open reply. Everything (name lookup, connect, headers, body, an error body) ends by
        deadline (time.monotonic(); default timeout seconds from now) or raises TimeoutError. An error status
        raises ApiError with the server's {error} text, read within MAX_JSON."""
        deadline = time.monotonic() + timeout if deadline is None else deadline
        what = f"{method} {path}"
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.url + path, data=data, method=method, headers={
            **(headers or {}), "Authorization": "Bearer " + self._token, "Content-Type": "application/json"})
        request.deadline, request.watchdogs = deadline, []
        try:
            try:
                reply = self._opener.open(request, timeout=max(0.1, min(timeout, deadline - time.monotonic())))
            except urllib.error.HTTPError as error:
                chunks = []
                try:
                    _read_body(error, chunks.append, deadline, MAX_JSON, what)
                except ApiError as unreadable:
                    raise ApiError(error.code, f"{error.reason} (error body unreadable: {unreadable.message})") from None
                finally:
                    error.close()
                payload = b"".join(chunks)
                try:
                    parsed = json.loads(payload)
                except ValueError:
                    parsed = payload.decode("utf-8", "replace")
                message = parsed.get("error") if isinstance(parsed, dict) else None
                raise ApiError(error.code, message or str(parsed)[:200] or error.reason, parsed) from None
            except (urllib.error.URLError, OSError, http.client.HTTPException) as error:
                if time.monotonic() >= deadline or isinstance(getattr(error, "reason", error), TimeoutError):
                    raise TimeoutError(f"{what}: no reply by the deadline") from None
                raise ApiError(None, f"cannot reach {self.url}: {getattr(error, 'reason', error)}") from None
            with reply:
                yield reply
        finally:
            for timer in request.watchdogs:
                timer.cancel()

    def call(self, method, path, body=None, timeout=120, deadline=None, headers=None):
        """One request; returns the decoded JSON body or raises ApiError. The whole request ends by the deadline
        (time.monotonic(); default timeout seconds from now) or raises TimeoutError. headers are extra request headers."""
        deadline = time.monotonic() + timeout if deadline is None else deadline  # one value for open and read
        with self._open(method, path, body, timeout, deadline, headers) as reply:
            chunks = []
            _read_body(reply, chunks.append, deadline, MAX_JSON, f"{method} {path}")
            payload = b"".join(chunks)
        try:
            return json.loads(payload)
        except ValueError:
            raise ApiError(reply.status, "reply is not JSON", payload[:200]) from None

    @staticmethod
    def _job_path(job_id, suffix=""):
        if not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id):
            raise ValueError(f"not a job id: {job_id!r}")
        return f"/v1/jobs/{job_id}{suffix}"

    def health(self, refresh=False):
        return self.call("GET", "/v1/health" + ("?refresh=1" if refresh else ""), timeout=90)  # probes take up to 40 s

    def submit(self, harness, prompt, timeout=None, files=None, idempotency_key=None):
        """Queue a job; files maps a relative name (subdirectories allowed) to bytes. Returns the job id.

        Every call sends an Idempotency-Key (docs/JOB_API.md): a fresh random one unless idempotency_key is given. To
        retry after a timeout or a lost reply, call again with the same key and the same arguments (within an hour):
        a server that already made the job answers with its id and makes no second job. Never reuse a key for a
        different job (the server answers 422)."""
        key = secrets.token_urlsafe(16) if idempotency_key is None else idempotency_key
        if not isinstance(key, str) or not IDEMPOTENCY_KEY.fullmatch(key):
            raise ValueError("an Idempotency-Key is 16 to 64 characters of A-Z, a-z, 0-9, _ and -")
        body = {"harness": harness, "prompt": prompt}
        if timeout is not None:
            body["timeout"] = timeout
        if files:
            body["files"] = {name: base64.b64encode(data).decode() for name, data in files.items()}
        job_id = self.call("POST", "/v1/jobs", body, headers={"Idempotency-Key": key}).get("id")
        self._job_path(job_id)  # a server that returns something else is not this API
        return job_id

    def job(self, job_id, timeout=120, deadline=None):
        return self.call("GET", self._job_path(job_id), timeout=timeout, deadline=deadline)

    def cancel(self, job_id):
        return self.call("POST", self._job_path(job_id, "/cancel"), {})

    def wait(self, job_id, limit=None, poll=1.0):
        """Poll until the job is in a final state and return it. With a limit, every request (body included) and
        pause fits in the time left; a reply that is not complete by then is discarded and TimeoutError raised (the
        job keeps running on the server)."""
        deadline = None if limit is None else time.monotonic() + limit
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError(f"job {job_id} not finished after {limit} s")
            try:
                job = self.job(job_id, deadline=deadline)
            except ApiError as error:
                if error.status is None and deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError(f"job {job_id}: no answer within {limit} s") from None
                raise
            if job.get("state") not in ACTIVE:
                return job
            time.sleep(poll if deadline is None else max(0.0, min(poll, deadline - time.monotonic())))

    def download(self, job_id, destination, timeout=300, limit=3600, max_bytes=MAX_ARCHIVE):
        """Write the job's work directory (a tar stream read to the end of the connection) to a file; returns its
        size. The file is written to a new temporary file next to its final name (created exclusively, so no other
        file is touched) and renamed only once the stream is complete. timeout bounds each wait for data, limit the
        whole transfer (seconds), max_bytes its size: an agent fills the work directory, so it can be any size."""
        deadline = time.monotonic() + limit
        destination = pathlib.Path(destination)
        fd, name = tempfile.mkstemp(dir=destination.parent, prefix=f".{destination.name}.", suffix=".part")
        partial = pathlib.Path(name)
        try:
            with os.fdopen(fd, "wb") as out:
                with self._open("GET", self._job_path(job_id, "/files"), timeout=timeout,
                                deadline=deadline) as reply:
                    kind = reply.headers.get("Content-Type", "")
                    if kind != "application/x-tar":
                        raise ApiError(reply.status, f"expected application/x-tar, got {kind!r}")
                    _read_body(reply, out.write, deadline, max_bytes, f"files of job {job_id}")
            if not complete_tar(partial):
                raise ApiError(None, f"work directory of job {job_id}: the tar stream ended early")
            os.replace(partial, destination)
        finally:
            partial.unlink(missing_ok=True)
        return destination.stat().st_size

    def settings(self):
        return self.call("GET", "/v1/settings")

    def set_settings(self, block_lan):
        """Returns the saved settings. A server that cannot do what was asked refuses it as ApiError: 501 for true
        on the app, which has no LAN protection yet."""
        if not isinstance(block_lan, bool):
            raise ValueError("block_lan must be true or false")
        return self.call("POST", "/v1/settings", {"block_lan": block_lan}, timeout=180)


def _read_body(reply, sink, deadline, max_bytes, what):
    """Copy a reply body to sink a chunk at a time, by the deadline (time.monotonic(), or None) and within max_bytes.
    A failure while reading is an ApiError like one while connecting; running out of time is TimeoutError."""
    total = 0
    expired = lambda: deadline is not None and time.monotonic() >= deadline
    while True:
        try:
            chunk = reply.read1(1 << 16)
        except (OSError, http.client.HTTPException) as error:  # a socket timeout between bytes, a reply cut short
            if expired():  # the watchdog shut the socket down
                raise TimeoutError(f"{what}: reply not complete by the deadline") from None
            raise ApiError(None, f"{what}: connection failed while reading the reply ({error})") from None
        if not chunk:
            if expired():  # a socket shut down by the watchdog reads as the end of the reply
                raise TimeoutError(f"{what}: reply not complete by the deadline")
            if reply.length:  # read1, unlike read, ends quietly when the connection closes before Content-Length
                raise ApiError(None, f"{what}: connection failed while reading the reply ({reply.length} bytes "
                                     "missing)")
            break
        total += len(chunk)
        if total > max_bytes:
            raise ApiError(None, f"{what}: reply larger than {max_bytes} bytes")
        sink(chunk)
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError(f"{what}: reply not complete by the deadline")
    if deadline is not None and time.monotonic() > deadline:
        raise TimeoutError(f"{what}: reply came after the deadline")


def _pax_size(records):
    """The size= value of a PAX extended header, or None. tarfile.ReadError if the records are malformed, ValueError
    for GNU sparse metadata (not a form a work-directory archive takes)."""
    size, position = None, 0
    while position < len(records):
        match = re.match(rb"(\d+) ", records[position:])
        length = int(match.group(1)) if match else 0
        record = records[position:position + length]
        if not match or length <= len(match.group(0)) or not record.endswith(b"\n") or b"=" not in record:
            raise tarfile.ReadError("malformed PAX header")
        key, value = record[len(match.group(0)):-1].split(b"=", 1)
        if key.startswith(b"GNU.sparse"):
            raise ValueError("GNU sparse members are not supported")
        if key == b"size":
            if not value.isdigit():
                raise tarfile.ReadError("malformed PAX size")
            size = int(value)
        position += length
    return size


# What the walk accepts: what GNU tar writes for a work directory (agentd runs `tar -cf -`), nothing else.
PAYLOAD_TYPES = (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.CONTTYPE)  # their size bytes of data follow
EMPTY_TYPES = (tarfile.LNKTYPE, tarfile.SYMTYPE, tarfile.CHRTYPE, tarfile.BLKTYPE, tarfile.DIRTYPE, tarfile.FIFOTYPE)
EXTENSION_TYPES = (tarfile.XHDTYPE, tarfile.GNUTYPE_LONGNAME, tarfile.GNUTYPE_LONGLINK)


def scan_tar(path):
    """Walk a plain tar's 512-byte headers and return the offset of the end-of-archive marker; used only to tell a
    complete download from one cut short. It is not a safety check for unpacking (this client does not unpack).
    Only the forms GNU tar writes for a work directory are accepted; anything else (PAX global or Solaris headers,
    GNU sparse members, data after a header type that has none, negative sizes) is ValueError. Each extension
    record read (PAX, GNU long name or link) is at most MAX_EXTENSION bytes, at most MAX_EXTENSION_CHAIN before one
    member. tarfile.ReadError: the archive is cut short or not a tar."""
    chain = 0
    pax_size = None
    with open(path, "rb") as handle:
        file_size = os.fstat(handle.fileno()).st_size
        offset = 0
        while True:
            handle.seek(offset)
            header = handle.read(512)
            if len(header) < 512:
                raise tarfile.ReadError("archive ends inside a header")
            if header == bytes(512):
                return offset
            if tarfile.nti(header[148:156]) not in tarfile.calc_chksums(header):
                raise tarfile.ReadError(f"bad header checksum at offset {offset}")
            kind, size = header[156:157], tarfile.nti(header[124:136])
            if size < 0:
                raise ValueError(f"{path}: negative size at offset {offset}")
            if kind in EXTENSION_TYPES:
                chain += 1
                if size > MAX_EXTENSION or chain > MAX_EXTENSION_CHAIN:
                    raise ValueError(f"{path}: extension header over the limit ({size} bytes, {chain} in a row)")
                records = handle.read(size)
                if len(records) < size:
                    raise tarfile.ReadError("archive ends inside an extension header")
                if kind == tarfile.XHDTYPE:
                    try:
                        pax_size = _pax_size(records)
                    except ValueError as error:
                        raise ValueError(f"{path}: {error}") from None
                offset += 512 + -(-size // 512) * 512
                continue
            if pax_size is not None:  # a PAX size= record overrides the header's size field
                size = pax_size
            chain, pax_size = 0, None
            directory_by_name = kind == tarfile.AREGTYPE and header[:100].rstrip(b"\0").endswith(b"/")
            if kind in EMPTY_TYPES or directory_by_name:
                if size != 0:
                    raise ValueError(f"{path}: a {kind!r} header with size {size} at offset {offset}")
            elif kind not in PAYLOAD_TYPES:
                raise ValueError(f"{path}: unsupported header type {kind!r} at offset {offset}")
            offset += 512 + -(-size // 512) * 512
            if offset > file_size:
                raise tarfile.ReadError("archive ends inside a member's data")


def complete_tar(path):
    """True if the file is a plain tar whose last member is followed by the end-of-archive marker (two zero blocks).
    The server sends no Content-Length, so a dropped connection looks like a normal end; and tarfile reads an archive
    cut inside a header as a shorter, valid one. ValueError: not the kind of tar a work directory gives."""
    try:
        end = scan_tar(path)
    except tarfile.TarError:
        return False
    with open(path, "rb") as handle:
        handle.seek(end)
        return handle.read(1024) == bytes(1024)


def _read_files(specs):
    files = {}
    for spec in specs or []:
        name, sep, path = spec.partition("=")
        if not sep or not name:
            raise ValueError(f"--file wants NAME=PATH, got {spec!r}")
        files[name] = pathlib.Path(path).read_bytes()
    return files


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", default=os.environ.get("JOBAPI_URL", DEFAULT_URL))
    parser.add_argument("--token-file", default=os.environ.get("JOBAPI_TOKEN_FILE", DEFAULT_TOKEN_FILE))
    parser.add_argument("--allow-remote", action="store_true", help="allow a host that is not loopback")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("health").add_argument("--refresh", action="store_true")
    for name in ("submit", "run"):
        command = commands.add_parser(name)
        command.add_argument("harness")
        command.add_argument("prompt")
        command.add_argument("--timeout", type=int)
        command.add_argument("--file", action="append", metavar="NAME=PATH")
        if name == "run":
            command.add_argument("--limit", type=float, help="give up waiting after this many seconds")
            command.add_argument("--tar", metavar="OUT.tar", help="download the work directory to this file")
    for name in ("status", "cancel"):
        commands.add_parser(name).add_argument("id")
    wait = commands.add_parser("wait")
    wait.add_argument("id")
    wait.add_argument("--limit", type=float)
    files = commands.add_parser("files")
    files.add_argument("id")
    files.add_argument("tar")
    commands.add_parser("settings").add_argument("--block-lan", choices=("on", "off"))
    args = parser.parse_args(argv)

    def show(value):
        print(json.dumps(value, indent=1))

    try:
        client = JobClient(args.url, token_file=args.token_file, allow_remote=args.allow_remote)
        if args.command == "health":
            show(client.health(args.refresh))
        elif args.command == "submit":
            show({"id": client.submit(args.harness, args.prompt, args.timeout, _read_files(args.file))})
        elif args.command == "status":
            show(client.job(args.id))
        elif args.command == "wait":
            show(client.wait(args.id, args.limit))
        elif args.command == "cancel":
            show(client.cancel(args.id))
        elif args.command == "settings":
            show(client.settings() if args.block_lan is None else client.set_settings(args.block_lan == "on"))
        elif args.command == "files":
            show({"tar": args.tar, "bytes": client.download(args.id, args.tar)})
        elif args.command == "run":
            job_id = client.submit(args.harness, args.prompt, args.timeout, _read_files(args.file))
            print(json.dumps({"id": job_id}), file=sys.stderr, flush=True)
            job = client.wait(job_id, args.limit)
            ok = (job.get("state") == "exited" and type(job.get("exit")) is int and job["exit"] == 0
                  and job.get("timed_out") is False)  # all three stated by the server, not assumed
            if args.tar:
                try:
                    job["tar"] = {"path": args.tar, "bytes": client.download(job_id, args.tar)}
                except (ApiError, ValueError, OSError, TimeoutError, tarfile.TarError) as error:
                    job["download_error"] = str(error)  # the job's own result is still shown
                    ok = False
            show(job)
            return 0 if ok else 2
    except (ApiError, ValueError, OSError, TimeoutError, tarfile.TarError) as error:
        print(f"jobclient: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
