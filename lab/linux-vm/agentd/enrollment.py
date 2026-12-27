"""How the host app gets its own agentd token (docs/ACP.md section 12), shared by agentd and `agentd-enroll`.

The root token in /etc/agentd/token never leaves the VM. Instead the user runs `sudo agentd-enroll` in the Terminal: it
writes an offer (the SHA-256 of a 12-character code, an expiry, an attempt counter) to <runtime>/enroll.json and prints the
code. The app sends the code to POST /v1/enroll; agentd compares hashes in constant time, and on a match makes a random
128-bit token, stores only its SHA-256 in <config>/tokens.d/<id> (with the device name and the time) and returns the token
once. A wrong code costs the caller one second and one of five attempts; the fifth voids the offer. Everything is written
whole or not at all (temporary file, fsync, rename) and never through a symlink. Every change of the offer (the CLI's new
offer, a submission's attempt count, its removal) holds an flock on the runtime directory, so agentd and `agentd-enroll`,
two processes, cannot overwrite or remove each other's offer from a stale read.
"""
import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import pathlib
import re
import secrets
import time

# A-Z without I, L and O, and 2-9: nothing that reads as another character. 31 symbols, 12 characters: 59.5 bits.
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 12
OFFER_SECONDS = 300
MAX_ATTEMPTS = 5
WRONG_CODE_SECONDS = 1.0  # what a wrong code costs its caller; other requests are not held up (one thread per request)
NAME_LIMIT = 64
ID_TEXT = re.compile(r"[0-9a-f]{16}")


class EnrollError(Exception):
    def __init__(self, status, code, message):
        Exception.__init__(self, message)
        self.status, self.code, self.message = status, code, message


def normalize(code):
    """What the user typed or the app sent, as the comparison form: upper case, without spaces and dashes."""
    return re.sub(r"[\s-]", "", code).upper()


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def new_code():
    return "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))


def write_atomic(path, data):
    """Replace path with data, whole or not at all, mode 0600; never follows a symlink."""
    path = pathlib.Path(path)
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def read_private(path):
    """The JSON object in a file that only this process's user can touch, or None (missing, a link, loose permissions,
    someone else's, not JSON). A planted file must not turn into a credential."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        if not (info.st_mode & 0o170000 == 0o100000 and info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0
                and info.st_size < 4096):
            return None
        try:
            data = json.loads(handle.read(4096))
        except ValueError:
            return None
    return data if isinstance(data, dict) else None


class Enrollment:
    def __init__(self, config, runtime, clock=time.time, sleep=time.sleep):
        self.offer_path = pathlib.Path(runtime) / "enroll.json"
        self.tokens_dir = pathlib.Path(config) / "tokens.d"
        self.clock, self.sleep = clock, sleep

    # --- the offer (written by agentd-enroll as root) ------------------------------------------------------------

    @contextlib.contextmanager
    def exclusive(self, create=False):
        """The offer's read-modify-write, one at a time on the machine: an flock on the runtime directory, which both the
        server and the CLI open (flock locks belong to the open file, so this also orders threads of one process). Without
        a runtime directory there is no offer to protect, unless `create` makes it."""
        directory = self.offer_path.parent
        if create:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        except FileNotFoundError:
            yield
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)  # closing releases the lock

    def create_offer(self):
        """A new offer, replacing any open one: (code, expires). The code is shown once and never stored."""
        code, expires = new_code(), self.clock() + OFFER_SECONDS
        with self.exclusive(create=True):
            write_atomic(self.offer_path, json.dumps({"sha256": digest(code), "expires": expires, "attempts": 0}).encode())
        return code, expires

    def void_offer(self):
        self.offer_path.unlink(missing_ok=True)

    def offer_open(self):
        """Seconds left on a valid open offer, or None."""
        offer = read_private(self.offer_path)
        if not self.valid_offer(offer):
            return None
        left = offer["expires"] - self.clock()
        return left if left > 0 else None

    @staticmethod
    def valid_offer(offer):
        return (isinstance(offer, dict) and isinstance(offer.get("sha256"), str) and len(offer["sha256"]) == 64
                and isinstance(offer.get("expires"), (int, float)) and not isinstance(offer["expires"], bool)
                and isinstance(offer.get("attempts"), int) and not isinstance(offer["attempts"], bool))

    # --- POST /v1/enroll -----------------------------------------------------------------------------------------

    def submit(self, body):
        """Handle the request body (already parsed). Returns {"token", "id"} or raises EnrollError. A wrong code and a
        missing offer answer only after WRONG_CODE_SECONDS."""
        code, name = body.get("code") if isinstance(body, dict) else None, body.get("name") if isinstance(body, dict) else None
        if not isinstance(code, str) or not isinstance(name, str):
            raise EnrollError(400, "bad_request", "code and name must be strings")
        code = normalize(code)
        name = name.strip()
        if len(code) != CODE_LENGTH:
            raise EnrollError(400, "bad_request", f"the code has {CODE_LENGTH} characters")
        if len(name) > NAME_LIMIT or any(ord(c) < 32 or ord(c) == 127 for c in name):
            raise EnrollError(400, "bad_request", f"name: at most {NAME_LIMIT} printable characters")
        failure = None
        with self.exclusive():
            offer = read_private(self.offer_path)
            if not self.valid_offer(offer) or self.clock() >= offer["expires"] or offer["attempts"] >= MAX_ATTEMPTS:
                if offer is not None or self.offer_path.exists():
                    self.void_offer()  # expired, voided or damaged: gone for good
                failure = EnrollError(404, "no_offer", "no enrollment is open")
            elif hmac.compare_digest(digest(code), offer["sha256"]):
                issued = self.issue(name or "unnamed")
                self.void_offer()
                return issued
            else:
                attempts = offer["attempts"] + 1
                if attempts >= MAX_ATTEMPTS:
                    self.void_offer()
                else:
                    write_atomic(self.offer_path, json.dumps(dict(offer, attempts=attempts)).encode())
                failure = EnrollError(401, "bad_code", "wrong code")
        self.sleep(WRONG_CODE_SECONDS)  # outside the lock: it slows the guesser, not the other requests
        raise failure

    def issue(self, name):
        self.tokens_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        token, client_id = secrets.token_hex(16), secrets.token_hex(8)
        record = {"sha256": digest(token), "name": name, "created": self.clock()}
        write_atomic(self.tokens_dir / client_id, json.dumps(record).encode())
        return {"token": token, "id": client_id}

    # --- enrolled tokens -----------------------------------------------------------------------------------------

    def records(self):
        """[(id, record)] of the enrolled clients."""
        found = []
        try:
            names = sorted(os.listdir(self.tokens_dir))
        except OSError:
            return found
        for name in names:
            if ID_TEXT.fullmatch(name):
                record = read_private(self.tokens_dir / name)
                if record and isinstance(record.get("sha256"), str) and len(record["sha256"]) == 64:
                    found.append((name, record))
        return found

    def accepts(self, token):
        """True if token (str) is an enrolled client's. Every record is compared, whatever the outcome."""
        given = digest(token)
        matched = False
        for _, record in self.records():
            matched |= hmac.compare_digest(given, record["sha256"])
        return matched

    def count(self):
        return len(self.records())

    def listing(self):
        return [(client_id, str(record.get("name", ""))) for client_id, record in self.records()]

    def revoke(self, client_id):
        """True if that client was enrolled."""
        if not ID_TEXT.fullmatch(client_id):
            return False
        try:
            (self.tokens_dir / client_id).unlink()
            return True
        except FileNotFoundError:
            return False

    def revoke_all(self):
        """How many were removed (every file named like an id, valid record or not)."""
        removed = 0
        try:
            names = os.listdir(self.tokens_dir)
        except OSError:
            return 0
        for name in names:
            if ID_TEXT.fullmatch(name) and self.revoke(name):
                removed += 1
        return removed
