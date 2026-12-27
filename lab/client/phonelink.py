"""The workstation as a paired phone (docs/PHONE_CLIENT.md sections 2, 3 and 7.2).

Pairs this machine with a device's listener (TLS 1.3, both sides prove a key) and runs a loopback bridge, so the existing
`jobclient.py` and `conformance.py` can run through the listener unchanged:

    workstation client --plain HTTP, 127.0.0.1--> bridge --TLS 1.3, pinned device, our client key--> device listener --> job server

Uses only the standard library and the `openssl` command (the key, the certificate and the pin). The pairing record and the key
live in one directory, by default ~/.config/phone-based-agent/phone/ (private, mode 700). Nothing is printed that would let
someone pair: the QR text and the code are read from a file or standard input, and never echoed.

    python3 lab/client/phonelink.py pair --offer-file offer.txt --host 127.0.0.1 --port 18771 --pairing-port 18900
    python3 lab/client/phonelink.py call GET /v1/health
    python3 lab/client/phonelink.py bridge --listen 18766          # then: conformance.py --url http://127.0.0.1:18766 --token-file <any file>
    # Behind the bridge: /v1/... (the app), /vm/v1/... (Linux mode), the ACP routes of docs/ACP.md section 4 included, long-polls too
    # (acpclient.py --url http://127.0.0.1:18766 [--prefix /vm]). The bridge relays only the routes in ROUTES (the listener's table) and
    # answers anything else 404 itself.
    python3 lab/client/phonelink.py unpair

Not the daily phone's client: that is src/PhoneLink.java. This file exists so the device's listener can be driven from the
workstation, with no Android in the loop on this side, the way a laptop would drive it.
"""
import argparse
import base64
import hashlib
import http.server
import json
import os
import pathlib
import re
import socket
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading

DEFAULT_DIR = pathlib.Path.home() / ".config/phone-based-agent/phone"
PORTS = (8771, 8772, 8773, 8774)
MAX_REPLY = 1 << 30  # a /files archive may be large; the bridge streams it, it is never held
PIN = re.compile(r"[A-Za-z0-9_-]{43}")
MAX_BODY = 8 << 20  # the listener's request limit (docs/ACP.md section 6.2); the bridge refuses more before it sends anything
MAX_DRAIN = 64 << 20  # a refused request's body is read and dropped up to this much, so the refusal reaches a caller still sending
DRAIN_SILENCE = 1.0  # ... but not past this many seconds without a byte from the caller
READ_TIMEOUT = 60  # seconds a reply may stay silent (Phone.connect's setting)
LONG_POLL_MAX = 25  # docs/ACP.md section 5.2: a held events request answers by now
LOAD_TIMEOUT = 180  # POST .../import and .../fork: the host's own worst case stays below it (ACP.md 6.7, 6.8); the listener, JobServer and the phone use the same 180 s
FILES_TIMEOUT = 300  # a work-directory archive may pause while the host packs it

# What the bridge relays: the same table as PhoneListener.ROUTES (src/PhoneListener.java) and nothing else, so a client behind
# the bridge cannot ask the device for what a real phone could not. Keep the two in step; test_phonelink.py compares them
# route by route against the Java listener. Each row: method, whole-path regex (matched in full, nothing decoded or trimmed),
# app-only (not on "/vm"), and the query keys with the pattern each value must match (None: any query is passed on, as the
# job API's routes always did; {}: none). One more route than the Java table: GET /gw/v1/info, which the listener answers itself.
_ID = r"[0-9a-f]{16}"
_INTEGER, _SECONDS, _TIME = r"[0-9]{1,18}", r"[0-9]{1,2}(\.[0-9]{1,3})?", r"[0-9]{1,12}(\.[0-9]{1,9})?"
_CLIENT, _NAME, _STATE, _FLAG = r"[A-Za-z0-9_-]{16,64}", r"[a-z0-9_-]{1,40}", r"[a-z_]{1,32}", r"[01]"
# harness-sessions (docs/ACP.md 6.7): cwd is an absolute path of printable ASCII (no "..", at most 1024 characters as sent), cursor the adapter's opaque token (at most
# 256). Plain characters, or a percent-escape of a printable one that does not decode to ".", "/" or "%" (PhoneListener.ESCAPED), so nothing can spell ".." or a second path.
_ESCAPED = r"%(?!2[eEfF5]|7[fF])[2-7][0-9A-Fa-f]"
_CWD = r"(?!.*\.\.)(?=.{1,1024}$)/(?:[A-Za-z0-9._~@:,=+/-]|" + _ESCAPED + ")*"
_CURSOR = r"(?=.{1,256}$)(?:[A-Za-z0-9._~@:,=+/-]|" + _ESCAPED + ")+"
_ACP = "/v1/acp"
ROUTES = [
    ("GET", "/v1/health", False, None), ("GET", "/v1/settings", False, None), ("GET", "/v1/accounts", True, None),
    ("GET", f"/v1/jobs/{_ID}", False, None), ("GET", f"/v1/jobs/{_ID}/files", False, None),
    ("GET", f"/v1/logins/{_ID}", True, None),
    ("POST", "/v1/jobs", False, None), ("POST", "/v1/settings", False, None), ("POST", "/v1/logins", True, None),
    ("POST", f"/v1/jobs/{_ID}/cancel", False, None), ("POST", f"/v1/logins/{_ID}/(input|cancel)", True, None),
    ("GET", _ACP + "/harnesses", False, {"refresh": _FLAG}),
    ("POST", _ACP + "/sessions", False, {}),
    ("GET", _ACP + "/harness-sessions", False, {"harness": _NAME, "cwd": _CWD, "cursor": _CURSOR}),
    ("GET", _ACP + "/importable", False, {}),
    ("POST", _ACP + "/sessions/import", False, {}),
    ("GET", _ACP + "/sessions", False, {"harness": _NAME, "state": _STATE, "limit": _INTEGER, "before": _TIME}),
    ("GET", f"{_ACP}/sessions/{_ID}", False, {}),
    ("GET", f"{_ACP}/sessions/{_ID}/events", False, {"after": _INTEGER, "wait": _SECONDS, "limit": _INTEGER}),
    ("GET", f"{_ACP}/sessions/{_ID}/transcript", False, {"before": _INTEGER, "limit": _INTEGER}),
    ("GET", f"{_ACP}/sessions/{_ID}/files", False, {}),
    ("GET", f"{_ACP}/sessions/{_ID}/browser/frame", True, {"since": _INTEGER, "client": _CLIENT}),
    ("POST", f"{_ACP}/sessions/{_ID}/browser/(hold|release|input)", True, {"client": _CLIENT}),
    ("POST", f"{_ACP}/sessions/{_ID}/attach", False, {}),
    ("POST", f"{_ACP}/sessions/{_ID}/files", False, {"client": _CLIENT}),
    ("POST", f"{_ACP}/sessions/{_ID}/rpc", False, {"client": _CLIENT}),
    ("POST", f"{_ACP}/sessions/{_ID}/close", False, {"client": _CLIENT}),
    ("POST", f"{_ACP}/sessions/{_ID}/delete", False, {"client": _CLIENT}),
    ("POST", f"{_ACP}/sessions/{_ID}/fork", False, {"client": _CLIENT}),
]
_COMPILED = [(method, re.compile(path), app_only, None if query is None else {k: re.compile(v) for k, v in query.items()})
             for method, path, app_only, query in ROUTES]


def route_allowed(method, target):
    """True if the bridge may relay this request: `target` is the request line's path with its query, as sent. The rules are
    PhoneListener.route's: the path matches a row exactly ("/vm" is taken off first and then app-only rows do not apply), and the
    query, if the row fixes its keys, has no unknown or repeated key, no key without a value and no value off its pattern."""
    path, has_query, raw = target.partition("?")
    if method == "GET" and path == "/gw/v1/info":
        return not has_query
    vm = path.startswith("/vm/")
    backend_path = path[3:] if vm else path
    for row_method, pattern, app_only, query in _COMPILED:
        if row_method != method or (vm and app_only):
            continue
        if pattern.fullmatch(backend_path):
            if query is None or not has_query:
                return True
            if raw == "":
                return False
            seen = set()
            for pair in raw.split("&"):
                key, equals, value = pair.partition("=")
                if not equals or not key or key in seen or key not in query or not query[key].fullmatch(value):
                    return False
                seen.add(key)
            return True
    return False


def read_timeout_for(method, target):
    """How long a reply may stay silent before the bridge gives up on the device, by route: a held events request answers within
    LONG_POLL_MAX seconds of its wait= (plus the host's own slack), an archive may pause while it is packed."""
    path, _, raw = target.partition("?")
    if method == "GET" and path.endswith("/events"):
        wait = re.search(r"(?:^|&)wait=([0-9]{1,2}(?:\.[0-9]{1,3})?)(?:&|$)", raw)
        return max(READ_TIMEOUT, min(float(wait.group(1)) if wait else 0, LONG_POLL_MAX) + 35)
    if method == "GET" and path.endswith("/files"):
        return FILES_TIMEOUT
    if method == "POST" and re.search(r"/v1/acp/(?:sessions/import|sessions/[0-9a-f]{16}/fork)$", path):
        return LOAD_TIMEOUT
    return READ_TIMEOUT


class LinkError(Exception):
    """A plain-language failure: the device cannot be reached, is not the paired one, or has refused this phone."""


class NotPaired(LinkError):
    """The device answered 403: this phone is not paired (any more)."""


def pin_of_der_certificate(der):
    """The pin of a DER certificate, as Tls.pin does: base64url, no padding, of the SHA-256 of its public key's DER (SPKI)."""
    pem = ssl.DER_cert_to_PEM_cert(der)
    pubkey = subprocess.run(["openssl", "x509", "-pubkey", "-noout"], input=pem, capture_output=True, text=True, check=True).stdout
    spki = subprocess.run(["openssl", "pkey", "-pubin", "-outform", "DER"], input=pubkey.encode(), capture_output=True, check=True).stdout
    return base64.urlsafe_b64encode(hashlib.sha256(spki).digest()).rstrip(b"=").decode()


class Phone:
    """This machine's identity and its pairing record."""

    def __init__(self, directory=DEFAULT_DIR):
        self.dir = pathlib.Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        self.key, self.cert = self.dir / "phone.key", self.dir / "phone.crt"
        self.record = self.dir / "pairing.json"

    def ensure_identity(self):
        """An ECDSA P-256 key and a self-signed certificate, made once. Dates are far out and never checked by the device."""
        if self.key.exists() and self.cert.exists():
            return
        subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(self.key)], check=True, capture_output=True)
        os.chmod(self.key, 0o600)
        subprocess.run(["openssl", "req", "-new", "-x509", "-key", str(self.key), "-out", str(self.cert), "-days", "36500",
                        "-subj", "/CN=workstation"], check=True, capture_output=True)

    def pairing(self):
        if not self.record.exists():
            return None
        return json.loads(self.record.read_text())

    def save(self, data):
        temporary = self.record.with_suffix(".tmp")
        temporary.write_text(json.dumps(data) + "\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, self.record)

    def forget(self):
        self.record.unlink(missing_ok=True)

    def context(self, device_pin):
        """A TLS 1.3 client context that presents our certificate and accepts only the server whose pin is device_pin."""
        self.ensure_identity()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_3
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE  # the pin below is the identity; names and dates are never checked
        context.load_cert_chain(str(self.cert), str(self.key))
        return context

    def connect(self, address, port, device_pin, timeout=5):
        """One TLS connection that has passed the pin check, or LinkError."""
        raw = socket.create_connection((address, port), timeout=timeout)
        try:
            tls = self.context(device_pin).wrap_socket(raw, server_hostname=None)
        except (ssl.SSLError, OSError) as error:
            raw.close()
            raise LinkError(f"no TLS service at {address}:{port} ({error})")
        der = tls.getpeercert(binary_form=True)
        if not der or pin_of_der_certificate(der) != device_pin:
            tls.close()
            raise LinkError(f"{address}:{port} is not the paired device")
        tls.settimeout(60)
        return tls


def open_connection(phone, pairing):
    """Phase one: the first stored address and port whose TLS handshake passes the pin check. Nothing is sent on it.

    Only here may the next place be tried: a closed port, another service and another key all fail before any request exists."""
    last = None
    ports = [pairing.get("last_port")] + [p for p in PORTS if p != pairing.get("last_port")] if pairing.get("last_port") else list(PORTS)
    for address in pairing["addresses"]:
        for port in ports:
            try:
                return phone.connect(address, port, pairing["device_pin"]), address, port
            except (LinkError, OSError) as error:
                last = error
    raise LinkError(f"could not reach the device ({last})")


def read_reply(tls, stream=None):
    """Reads one HTTP/1.0 reply to the end. Returns (status, header_text, body or None when streamed).

    The head must be complete and the body at least as long as its Content-Length, or LinkError: a reply cut short is a failure,
    never a success with part of the data (review N6). A 403 is NotPaired."""
    MAX_HEAD = 65536
    buffer = b""
    while True:
        end = buffer.find(b"\r\n\r\n")
        if end >= 0:
            if end > MAX_HEAD:
                raise LinkError("the reply head is too large")
            break
        if len(buffer) > MAX_HEAD:  # no end of head yet and already over the limit
            raise LinkError("the reply head is too large")
        chunk = tls.recv(65536)
        if not chunk:
            raise LinkError("the connection ended before a complete reply head")
        buffer += chunk  # body bytes that arrive with the end of the head are kept in `rest` and never counted against the limit (review N8)
    head, _, rest = buffer.partition(b"\r\n\r\n")
    text = head.decode("latin-1")
    match = re.match(r"HTTP/1\.\d (\d{3})", text)
    if not match:
        raise LinkError("the device answered with something that is not HTTP")
    status = int(match.group(1))
    if status == 403:
        raise NotPaired("this phone is not paired with the device (or was unpaired)")
    # [ \t\r]: the head has CRLF line ends and Python's $ stops only before \n, so a trailing \r must be allowed (review N6; the
    # first version of this pattern never matched, and a reply cut short was returned as a success).
    declared = re.search(r"(?im)^content-length:[ \t]*([0-9]{1,12})[ \t\r]*$", text)
    total = len(rest)
    data = [rest]
    if stream is not None:
        stream.write(rest)
    while True:
        chunk = tls.recv(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_REPLY:
            raise LinkError("the reply is larger than the limit")
        if stream is not None:
            stream.write(chunk)
        else:
            data.append(chunk)
    if declared and total < int(declared.group(1)):
        raise LinkError("the reply was cut short")
    return status, text, None if stream is not None else b"".join(data)


def request(phone, pairing, method, path, body=None, headers=None, stream=None, read_timeout=None):
    """One request, sent once. Phase one finds a connection (open_connection); phase two writes the request and reads the reply on
    that connection only. A failure in phase two is final: the request may have arrived, and trying another address would send it
    again, which for POST /v1/jobs is a second paid job (review N1). A retry by the caller is safe with an Idempotency-Key header (the job server answers it with the first job's id, docs/JOB_API.md); the bridge passes that header through.

    Returns (status, reply_headers_text, body_bytes), or with `stream` (a writable binary file) writes the reply body to it and
    returns (status, headers_text, None). Raises NotPaired for a 403 from the device and LinkError otherwise. The silence allowed on the
    reply is read_timeout (seconds) if given, else read_timeout_for(method, path): every caller, the bridge, the command line and a
    direct call alike, gets the route's own limit (a held events request wait + slack, an archive 300 s, an import or a fork 180 s)."""
    tls, address, port = open_connection(phone, pairing)
    tls.settimeout(read_timeout or read_timeout_for(method, path))
    with tls:
        payload = body or b""
        lines = [f"{method} {path} HTTP/1.0"]
        for name, value in (headers or {}).items():
            lines.append(f"{name}: {value}")
        if payload:
            lines.append(f"Content-Length: {len(payload)}")
        lines.append("Connection: close")
        try:
            tls.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + payload)
            return read_reply(tls, stream)
        except (OSError, ssl.SSLError) as error:
            raise LinkError(f"the connection to {address}:{port} failed after the request was sent: {error}")


def parse_offer(text):
    """The QR text: pba://pair/1?h=<addresses>&p=<port>&q=<pairing port>&s=<pin>&k=<code>&n=<name>."""
    from urllib.parse import parse_qs, urlsplit
    parts = urlsplit(text.strip())
    if parts.scheme != "pba" or parts.netloc != "pair" or parts.path != "/1":
        raise LinkError("this is not a pairing code for this app")
    values = {key: value[0] for key, value in parse_qs(parts.query).items()}
    if not PIN.fullmatch(values.get("s", "")) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", values.get("k", "")) or not values.get("h"):
        raise LinkError("the pairing code is damaged")
    return {"addresses": values["h"].split(","), "port": int(values["p"]), "pairing_port": int(values["q"]),
            "pin": values["s"], "code": values["k"], "name": values.get("n", "Device")}


def pair(phone, offer, name, host=None, port=None, pairing_port=None):
    """Pairs with the device in the offer. host, port and pairing_port replace the offer's (for an adb forward)."""
    phone.ensure_identity()
    addresses = [host] if host else offer["addresses"]
    reply = None
    for address in addresses:
        try:
            tls = phone.connect(address, pairing_port or offer["pairing_port"], offer["pin"])
        except (LinkError, OSError) as error:
            reply = error
            continue
        with tls:
            body = json.dumps({"code": offer["code"], "name": name}).encode()
            tls.sendall(b"POST /gw/v1/pair HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
            data = b""
            while True:
                chunk = tls.recv(65536)
                if not chunk:
                    break
                data += chunk
        head, _, payload = data.partition(b"\r\n\r\n")
        status = int(re.match(rb"HTTP/1\.\d (\d{3})", head).group(1))
        if status == 401:
            raise LinkError("the code was wrong or has expired: get a new one on the device")
        if status != 200:
            raise LinkError(f"the device refused to pair ({status})")
        answer = json.loads(payload)
        record = {"device_name": answer.get("device_name", offer["name"]), "device_pin": offer["pin"],
                  "addresses": [host] if host else answer.get("addresses") or offer["addresses"],
                  "last_port": port or answer.get("port") or offer["port"]}
        phone.save(record)
        return record
    raise LinkError(f"could not reach the device to pair ({reply})")


# --- the short code: SPAKE2 over P-256, as src/Spake2.java (docs/PHONE_CLIENT.md section 3.1) ---
# A second implementation of the same exchange, for tests and for driving a device's Pair screen from the workstation: it is checked against
# RFC 9382's vectors and against the Java listener (test_phonelink.py). Variable time, which is fine for a test client.
_P = 0xffffffff00000001000000000000000000000000ffffffffffffffffffffffff
_ORDER = 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551
_A, _B = _P - 3, 0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b
_G = (0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296, 0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5)
IDENTITY_PHONE, IDENTITY_DEVICE = b"pba-phone", b"pba-device"
SHORT_DIGITS, SHORT_LENGTH = "0123456789", 6


def _ec_add(p, q):
    if p is None:
        return q
    if q is None:
        return p
    if p[0] == q[0]:
        if (p[1] + q[1]) % _P == 0:
            return None
        slope = (3 * p[0] * p[0] + _A) * pow(2 * p[1], -1, _P) % _P
    else:
        slope = (q[1] - p[1]) * pow(q[0] - p[0], -1, _P) % _P
    x = (slope * slope - p[0] - q[0]) % _P
    return x, (slope * (p[0] - x) - p[1]) % _P


def _ec_mul(point, k):
    result = None
    while k:
        if k & 1:
            result = _ec_add(result, point)
        point = _ec_add(point, point)
        k >>= 1
    return result


def _on_curve(point):
    return point is not None and 0 <= point[0] < _P and 0 <= point[1] < _P and (point[1] * point[1] - (point[0] ** 3 + _A * point[0] + _B)) % _P == 0


def _decompress(hex_text):
    raw = bytes.fromhex(hex_text)
    x = int.from_bytes(raw[1:], "big")
    y = pow((x ** 3 + _A * x + _B) % _P, (_P + 1) // 4, _P)
    if (y & 1) != (raw[0] == 3):
        y = _P - y
    return x, y


_M = _decompress("02886e2f97ace46e55ba9dd7242579f2993b64e16ef3dcab95afd497333d8fa12f")
_N = _decompress("03d8bbd6c639c62937b04d997f38c3770719c629d7014d49a24b4f98baa1292b49")


def _encode(point):
    return b"\x04" + point[0].to_bytes(32, "big") + point[1].to_bytes(32, "big")


def _decode(raw):
    if len(raw) != 65 or raw[0] != 4:
        raise LinkError("the device sent a point that is not one")
    point = (int.from_bytes(raw[1:33], "big"), int.from_bytes(raw[33:], "big"))
    if not _on_curve(point):
        raise LinkError("the device sent a point that is not one")
    return point


def short_code_normalise(text):
    """What a person typed, as the code: spaces and hyphens ignored; anything but 6 ASCII digits refused (ShortCode.normalise)."""
    code = re.sub(r"[\s-]", "", text)
    if len(code) != SHORT_LENGTH or any(c not in SHORT_DIGITS for c in code):
        raise LinkError("this is not a short pairing code")
    return code


def short_code_scalar(code):
    """w: SHA-512 of the domain tag and the normalised code, mod the group order (Spake2.passwordScalar)."""
    return int.from_bytes(hashlib.sha512(b"pba-pair-code/1\0" + code.encode()).digest(), "big") % _ORDER


def pair_aad(device_pin, phone_pin):
    """The key schedule's additional data (ShortCode.aad): the two pins as each side saw them."""
    return b"pba-pair/1\0" + device_pin.encode() + b"\0" + phone_pin.encode()


def spake2_message(first, w, scalar):
    """pA (first) or pB, uncompressed."""
    return _encode(_ec_add(_ec_mul(_G, scalar), _ec_mul(_M if first else _N, w)))


def spake2_keys(first, w, scalar, peer_message, identity_a=IDENTITY_PHONE, identity_b=IDENTITY_DEVICE, aad=b""):
    """The transcript, Ke, the two confirmation keys and the two confirmations (RFC 9382 sections 3.3 and 4)."""
    import hmac
    mine = spake2_message(first, w, scalar)
    peer = _decode(peer_message)
    shared = _ec_mul(_ec_add(peer, _ec_mul(_N if first else _M, _ORDER - w)), scalar)
    if shared is None:
        raise LinkError("the device sent a point that is not usable")
    p_a, p_b = (mine, peer_message) if first else (peer_message, mine)
    tt = b"".join(len(part).to_bytes(8, "little") + part for part in (identity_a, identity_b, p_a, p_b, _encode(shared), w.to_bytes(32, "big")))
    digest = hashlib.sha256(tt).digest()
    prk = hmac.new(bytes(32), digest[16:], hashlib.sha256).digest()
    okm = hmac.new(prk, b"ConfirmationKeys" + aad + b"\x01", hashlib.sha256).digest()
    kc_a, kc_b = okm[:16], okm[16:]
    return {"tt": tt, "ke": digest[:16], "kc_a": kc_a, "kc_b": kc_b,
            "confirm_a": hmac.new(kc_a, tt, hashlib.sha256).digest(), "confirm_b": hmac.new(kc_b, tt, hashlib.sha256).digest()}


PAIR_REPLY_MAX = 64 << 10  # a pairing answer is a few hundred bytes; an endpoint that has proved nothing yet gets no more than this
PAIR_REPLY_SECONDS = 30  # nor longer than this in total, however slowly it sends


def _post_json(tls, path, body):
    """One request on the pairing port and its whole reply: bounded in size and in total time, and refused if it is shorter than its
    Content-Length (critical round of #162: the first connection's peer has not yet proved anything). Each read may wait only for what is
    left of the deadline, and an end of the reply that comes after it is not accepted (its fix check)."""
    import time
    data = json.dumps(body).encode()
    tls.sendall(b"POST " + path.encode() + b" HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: " + str(len(data)).encode() + b"\r\nConnection: close\r\n\r\n" + data)
    reply, deadline = b"", time.monotonic() + PAIR_REPLY_SECONDS
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise LinkError("the pairing answer took too long")
        tls.settimeout(left)
        try:
            chunk = tls.recv(65536)
        except (socket.timeout, TimeoutError):
            raise LinkError("the pairing answer took too long") from None
        if time.monotonic() > deadline:
            raise LinkError("the pairing answer took too long")
        if not chunk:
            break
        reply += chunk
        if len(reply) > PAIR_REPLY_MAX:
            raise LinkError("the pairing answer was too large")
    head, separator, payload = reply.partition(b"\r\n\r\n")
    status = re.match(rb"HTTP/1\.\d (\d{3})", head)
    length = re.search(rb"(?im)^content-length:\s*(\d+)\s*$", head)
    if not separator or not status or (length and len(payload) != int(length.group(1))):
        raise LinkError("the pairing answer was not understood")
    try:
        return int(status.group(1)), json.loads(payload) if payload.strip() else {}
    except ValueError:
        raise LinkError("the pairing answer was not understood")


def pair_with_code(phone, typed_code, host, pairing_port, name, port=None):
    """Pairs with the device that shows the short code, found at host:pairing_port (the Pair screen's address; an adb forward may stand in). The
    first connection accepts any device key and records its pin; the pairing is stored only after the device's confirmation verified, and the
    second request is pinned to that key (as PhoneLink.pairWithCode)."""
    import hmac
    code = short_code_normalise(typed_code)
    w = short_code_scalar(code)
    phone.ensure_identity()
    my_pin = pin_of_der_certificate(ssl.PEM_cert_to_DER_cert(phone.cert.read_text()))
    scalar = 1 + int.from_bytes(os.urandom(40), "big") % (_ORDER - 1)
    try:
        raw = socket.create_connection((host, pairing_port), timeout=5)
        tls = phone.context(None).wrap_socket(raw, server_hostname=None)
    except (ssl.SSLError, OSError) as error:
        raise LinkError(f"no TLS service at {host}:{pairing_port} ({error})")
    with tls:
        tls.settimeout(60)
        device_pin = pin_of_der_certificate(tls.getpeercert(binary_form=True))
        status, answer = _post_json(tls, "/gw/v1/pair/code/begin", {"x": spake2_message(True, w, scalar).hex()})
    if status == 429:
        raise LinkError("this code has had all its tries: get a new one on the device")
    if status != 200:
        raise LinkError(f"the device refused to pair ({status})")
    keys = spake2_keys(True, w, scalar, bytes.fromhex(answer["y"]), aad=pair_aad(device_pin, my_pin))
    if not hmac.compare_digest(keys["confirm_b"], bytes.fromhex(answer["confirm"])):
        raise LinkError("the code did not match this device")
    tls = phone.connect(host, pairing_port, device_pin)
    with tls:
        status, answer = _post_json(tls, "/gw/v1/pair/code/finish", {"session": answer["session"], "confirm": keys["confirm_a"].hex(), "name": name})
    if status != 200:
        raise LinkError(f"the device did not accept the code ({status})")
    record = {"device_name": answer.get("device_name", "Device"), "device_pin": device_pin, "addresses": [host], "last_port": port or answer.get("port")}
    phone.save(record)
    return record


class Bridge(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """A loopback HTTP server whose every request is relayed over TLS to the device, as this paired phone."""
    daemon_threads = True
    allow_reuse_address = True


def make_handler(phone):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *args):  # no request log: bodies can hold prompts
            pass

        def refuse(self, status, text, code):
            """An error as the backends send them: {"error": text, "code": snake_case} (docs/ACP.md section 11)."""
            body = json.dumps({"error": text, "code": code}).encode()
            self.send_response_only(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def discard_body(self):
            """Reads and drops the request body that a refusal leaves unread (up to MAX_DRAIN, and until the caller is silent for
            DRAIN_SILENCE seconds), after the refusal was sent. A server that closes with unread data resets the connection, and
            the caller's own send of a large body then fails with a broken pipe instead of delivering the 4xx the bridge just wrote."""
            try:
                remaining = min(int(self.headers.get("Content-Length") or 0), MAX_DRAIN)
            except ValueError:
                return
            try:
                self.wfile.flush()
                self.connection.settimeout(DRAIN_SILENCE)
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        return
                    remaining -= len(chunk)
            except OSError:  # includes the silence timeout: the caller sent less than it said
                pass

        def relay(self):
            if not route_allowed(self.command, self.path):  # fail closed, as the listener does
                self.refuse(404, "not found", "not_found")
                self.discard_body()
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self.refuse(400, "bad Content-Length", "bad_request")
                return
            if length < 0:
                self.refuse(400, "bad Content-Length", "bad_request")
                return
            if length > MAX_BODY:
                self.refuse(413, "the request body is over 8 MiB", "too_large")
                self.discard_body()
                return
            body = self.rfile.read(length) if length else b""
            pairing = phone.pairing()
            if pairing is None:
                self.refuse(503, "this workstation is not paired", "not_paired")
                return
            headers = {name: self.headers[name] for name in ("Content-Type", "Idempotency-Key") if self.headers.get(name)}
            try:
                # The reply is streamed into a temporary file first so a refusal is sent as a clean status, not as half a body.
                with tempfile.TemporaryFile() as spool:
                    status, head, _ = request(phone, pairing, self.command, self.path, body, headers, stream=spool)
                    spool.seek(0)
                    self.send_response_only(status)
                    for line in head.split("\r\n")[1:]:
                        name = line.split(":", 1)[0].lower()
                        if name in ("content-type", "content-length"):
                            self.send_header(*[part.strip() for part in line.split(":", 1)])
                    self.send_header("Connection", "close")
                    self.end_headers()
                    while True:
                        chunk = spool.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the caller closed first (a client's own deadline, as for a long-poll it gave up on); nobody is left to answer
            except NotPaired as error:
                self.refuse(403, str(error), "not_paired")
            except LinkError as error:
                self.refuse(502, str(error), "bad_gateway")

        do_GET = do_POST = relay

    return Handler


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dir", default=str(DEFAULT_DIR), help="where the key and the pairing record are kept")
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("pair", help="pair with a device from its offer")
    p.add_argument("--offer-file", help="a file holding the QR text (default: read one line from standard input)")
    p.add_argument("--name", default="Workstation")
    p.add_argument("--host", help="use this address instead of the offer's (an adb forward is 127.0.0.1)")
    p.add_argument("--port", type=int, help="the main port to remember (default: the offer's)")
    p.add_argument("--pairing-port", type=int, help="the pairing port to use (default: the offer's)")
    c = commands.add_parser("call", help="one request, printed as status and body")
    c.add_argument("method", choices=("GET", "POST"))
    c.add_argument("path")
    c.add_argument("--body", help="a JSON body for POST")
    b = commands.add_parser("bridge", help="a loopback HTTP server that relays to the device")
    b.add_argument("--listen", type=int, default=18766)
    commands.add_parser("status", help="show the pairing record without the full pin")
    commands.add_parser("unpair", help="ask the device to remove this workstation, then forget the pairing here")
    arguments = parser.parse_args(argv)
    phone = Phone(arguments.dir)
    try:
        if arguments.command == "pair":
            text = pathlib.Path(arguments.offer_file).read_text() if arguments.offer_file else sys.stdin.readline()
            record = pair(phone, parse_offer(text), arguments.name, arguments.host, arguments.port, arguments.pairing_port)
            print(f"paired with {record['device_name']} (pin {record['device_pin'][:8]}...)")
        elif arguments.command == "call":
            pairing = phone.pairing() or sys.exit("not paired: run `pair` first")
            status, _, body = request(phone, pairing, arguments.method, arguments.path, arguments.body.encode() if arguments.body else None,
                                      {"Content-Type": "application/json"} if arguments.body else None)
            print(status, body.decode("utf-8", "replace"))
        elif arguments.command == "bridge":
            if phone.pairing() is None:
                sys.exit("not paired: run `pair` first")
            server = Bridge(("127.0.0.1", arguments.listen), make_handler(phone))
            print(f"bridge on http://127.0.0.1:{arguments.listen} (any token); Ctrl-C to stop", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
        elif arguments.command == "status":
            pairing = phone.pairing()
            print("not paired" if pairing is None else json.dumps({**pairing, "device_pin": pairing["device_pin"][:8] + "..."}))
        elif arguments.command == "unpair":
            pairing = phone.pairing() or sys.exit("not paired")
            status, _, _ = request(phone, pairing, "POST", "/gw/v1/unpair", b"{}", {"Content-Type": "application/json"})
            if status != 200:
                sys.exit(f"the device did not unpair this workstation ({status})")
            phone.forget()
            print("unpaired")
    except NotPaired as error:
        sys.exit(f"{error}")
    except LinkError as error:
        sys.exit(f"{error}")


if __name__ == "__main__":
    main()
