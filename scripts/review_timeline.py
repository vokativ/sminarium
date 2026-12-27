"""review_timeline: the one timer of an owner review (docs/OWNER_REVIEW.md sections 2 and 3). Shared by scripts/review-capture (live) and
scripts/review-triage (afterwards); a module, not a script, so both import it and the workstation tests reach it without a device.

What is here, from the bottom:

  scrub / Redactor   every line that is written anywhere by the capture goes through ONE choke point. The repository's own redaction
                     (lab/linux-vm/agentd/acp_redact.py with lab/shared/acp_redaction_rules.json: tokens, keys, JWTs, Authorization and
                     Bearer values, ...) runs first. On top of it `scrub` masks what a sign-in adds and those rules cannot know: the
                     value of every query or fragment parameter of a URL (a callback address with `code=`), `code=`, `user_code`,
                     `device_code`, `state=` style pairs, device codes (ABCD-EFGHI), the rest of a "paste the code" prompt line, and any
                     opaque run of 20 or more letters and digits, which is what a pasted authorization code looks like. It over-masks on
                     purpose: a masked word costs a glance at the video, a leaked code costs a sign-in. If the shared rules cannot be
                     loaded the Redactor refuses to exist (RedactionUnavailable): nothing is ever written unredacted.
  events             {t (epoch seconds), src, text}: one line of one source. Sources: phone, tablet (their logcat, the app's tags),
                     login pty (the harness's terminal output of a sign-in, from the host's session directory), host state (the
                     host's session status, accounts, ACP session state and events), transcript (what the owner said).
  Sink               the live writer: debug-events.jsonl (the polled sources, for triage), live.log (every source, for the director,
                     with the wall clock and the video time), and optionally the terminal.
  HostFollower       polls the host app's files through `run-as` (plain commands only: Android 17 refuses compound scripts there) and turns
                     every change into events. It reads status.json, output.log, ACP state.json and log.jsonl, accounts.json and
                     last-error.json; never `input` (the pasted text), the token or a pairing file.
  LogcatTee          logcat in, a redacted file and the app's own lines out.
  FileTail           the same for a host that is a file (a fake host's PbaDebug output in a scripted dry run).
  merge / render     the sorted table of TIMELINE.md, and the ffmpeg drawtext filters that burn the video time and the wall time into
                     stills and clips.

Every time is an ESTIMATE good to the clock anchor's stated bound (review-capture's ANCHOR_ERROR_BOUND_S): the wall clock of a line is
exact to the poll (host files, one second) or to the device's own clock (logcat); the video time is wall time minus the anchor.
"""
import json
import pathlib
import re
import sys
import threading
import time
from datetime import datetime, timezone

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
AGENTD = REPO / "lab" / "linux-vm" / "agentd"

DEBUG_PROPERTY = "debug.pba.debuglog"  # read by the app (PhoneLink.Debug, JobServer.Debug); the capture sets it to 1 for the run
DEBUG_TAG = "PbaDebug"
# The app's own log tags (grep -rnE 'Log\.[a-z]\(' lab/android-auth-lab/src/*.java, plus PbaDebug, the review's debug lines).
APP_LOG_TAGS = ("PhoneAgent", "JobSessions", DEBUG_TAG)
SOURCES = ("phone", "tablet", "login pty", "host state", "shot", "transcript")
MASK = "<redacted>"
LINE_LIMIT = 300  # characters of one event line
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{4,80}")
TERMINAL_STATES = ("done", "failed", "cancelled", "timed_out", "exited", "stopped", "deleted")


class RedactionUnavailable(Exception):
    """The repository's redaction rules cannot be loaded: the capture must not write anything."""


# --- redaction --------------------------------------------------------------------------------------------------------------

CODE_WORDS = r"(?:code|token|secret|verifier|challenge|password|passwd|passphrase|passcode|otp|assertion|credential|key)"
# name=value pairs: a prefixed or compound name may use ':' too ("device_code: ABCD"); a bare code or key only '=' or a JSON quote
# ("exit code: 1" must survive). The value runs to a space, quote, ampersand, comma or bracket.
PAIR_COMPOUND = re.compile(
    r"(?P<name>\b[A-Za-z0-9]*[_-]?(?:user|device|authorization|auth|verification|access|refresh|id|session|client|api|bearer)[_-]?" + CODE_WORDS +
    r"s?\b|\b" + CODE_WORDS + r"[_-](?:verifier|challenge|value)\b)(?P<sep>[\"']?\s*[=:]\s*[\"']?)(?P<value>[^\s\"',;&}\])]+)", re.IGNORECASE)
PAIR_BARE = re.compile(r"(?P<name>\b(?:code|key|token|secret|password|otp)s?)(?P<sep>(?:=|[\"']\s*:\s*[\"']))(?P<value>[^\s\"',;&}\])]+)", re.IGNORECASE)
# Anything with a '/' followed by ?query or #fragment (see `mask_url_tails`): every value is masked, every name kept ("...?code=<redacted>&state=<redacted>").
TOKEN = re.compile(r"[^\s'\"<>()]+")
DEVICE_CODE = re.compile(r"(?<![A-Za-z0-9])[A-Z0-9]{4}-[A-Z0-9]{4,5}(?![A-Za-z0-9])")
# What a pasted authorization code looks like: a long opaque run with letters and digits ("4/0A...", "abc...#def...", base64 with its '='
# padding). '/', '.' and an inner '=' stay out of the class, so a file path, a class name or a name=value pair ("started_utc=2026-11-12T09")
# is not swallowed whole; the run after the slash of a Google code still is.
OPAQUE = re.compile(r"(?<![A-Za-z0-9_\-+~#])(?=[A-Za-z0-9_\-+~#]*[0-9])(?=[A-Za-z0-9_\-+~#]*[A-Za-z])[A-Za-z0-9_\-+~#]{20,}={0,2}(?![A-Za-z0-9_\-+~#=])")
PROMPT = re.compile(r"(?i)(?P<head>\b(?:paste|enter|type|input|provide)\b[^\n:>?]{0,60}?\b(?:code|url|link|address|token|password|key)\b[^\n:>?]{0,40}?[:>?]\s*)\S.*$")


def _pairs(tail):
    out = []
    for part in re.split(r"([&;])", tail):
        if part in ("&", ";") or not part:
            out.append(part)
        elif "=" in part:
            out.append(part.partition("=")[0] + "=" + MASK)
        else:
            out.append(MASK)
    return "".join(out)


def _mask_url_tail(match):
    token = match.group(0)
    marks = [at for at in (token.find("?"), token.find("#")) if at >= 0]
    if not marks:
        return token
    at = min(marks)
    if "/" not in token[:at]:
        return token
    return token[:at + 1] + _pairs(token[at + 1:])


def mask_url_tails(text):
    """Every whitespace- or quote-delimited token that has a '/' before a '?' or '#' keeps everything up to the mark and has its query or fragment
    masked value by value. One linear pass over the tokens (a single regex over the whole shape took cubic time on a long run of slashes)."""
    return TOKEN.sub(_mask_url_tail, text)


# The app's paste lines (src/PasteShape.java in PR #123, "paste <where> <outcome> <shape>"): the shape holds no value by construction (fixed
# callback words and OAuth key names, everything else as "<length>"), but the prompt rule ("paste ... address ...:") and the bare `keys=` pair
# masked it (issue #125, R4-21). Only a shape that matches this strict grammar, word for word, is kept as it is; anything else on the line,
# and any line whose shape does not match exactly, goes through the normal masking.
_PASTE_WORDS = ("auth|callback|oauth|oauth2|oauth-callback|authorize|token|login|signin|sign-in|success|cb|api|accounts|v1|v2|codex")
_PASTE_KEYS = ("code|state|scope|error|error_description|error_uri|session_state|iss|authuser|hd|prompt|nonce|client_id|redirect_uri|"
               "response_type|code_challenge|code_challenge_method|id_token|access_token|token_type|expires_in")
_PASTE_PART = r"(?:<\d{1,6}>|(?:" + _PASTE_WORDS + r"))?"
_PASTE_KEY = r"(?:<\d{1,6}>|(?:" + _PASTE_KEYS + r")|…)"
PASTE_SHAPE = re.compile(
    r"(?P<head>\bpaste (?:phone|host) (?:sent|refused|accepted) )"
    r"(?P<shape>kind=code len=\d{1,7}"
    r"|kind=address scheme=[a-z][a-z0-9+.-]{0,15} host=(?:[A-Za-z0-9.\[\]:-]{1,64}|\?)(?: userinfo=yes)?"
    r" path=(?:-|(?:/" + _PASTE_PART + r"){1,8}(?:/…)?) keys=(?:-|" + _PASTE_KEY + r"(?:," + _PASTE_KEY + r"){0,16}) len=\d{1,7})$")


def scrub(text):
    """The sign-in-specific masking, one line. Idempotent. Never raises. A paste line's shape (PASTE_SHAPE) is kept; what precedes it is masked."""
    paste = PASTE_SHAPE.search(text)
    if paste:
        return _scrub(text[:paste.start("shape")]) + paste.group("shape")
    return _scrub(text)


def _scrub(text):
    text = mask_url_tails(text)
    for pattern in (PAIR_COMPOUND, PAIR_BARE):
        text = pattern.sub(lambda m: m.group("name") + m.group("sep") + MASK, text)
    text = DEVICE_CODE.sub(MASK, text)
    text = PROMPT.sub(lambda m: m.group("head") + MASK, text)
    return OPAQUE.sub(MASK, text)


class Redactor:
    """acp_redact (the repository's rules) and then `scrub`, on one line or a whole text. Fails closed: the constructor raises
    RedactionUnavailable when the shared rules cannot be loaded, and a line the redaction cannot process becomes WITHHELD, never itself."""

    WITHHELD = "<redaction failed: line withheld>"
    LINE_MAX = 8192

    def __init__(self):
        try:
            if str(AGENTD) not in sys.path:
                sys.path.insert(0, str(AGENTD))
            import acp_redact
            self.acp = acp_redact
            self.acp.redact("probe Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123456789")  # loads and checks the shared rules file
        except Exception as why:  # RulesError, ImportError, a missing file: whatever it is, nothing may be written
            raise RedactionUnavailable(f"the redaction rules cannot be loaded ({type(why).__name__}: {str(why)[:100]})") from why

    def line(self, text):
        """One line, redacted. A line is cut to LINE_MAX characters first: the patterns are not made for megabyte lines, and what is cut is dropped,
        never written."""
        try:
            text = text.replace("\r", "").replace("\n", " ")
            if len(text) > self.LINE_MAX:
                text = text[:self.LINE_MAX] + " …"
            return scrub(self.acp.redact(scrub(text)))
        except Exception:
            return self.WITHHELD

    def text(self, text):
        return "\n".join(self.line(line) for line in text.splitlines())


# --- terminal text, times -----------------------------------------------------------------------------------------------------

ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][0-9A-B]|\x1b[@-Z\\-_=>]")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x0c\x0e-\x1f\x7f]")


def plain_lines(raw):
    """A terminal's output as readable lines: escapes and control characters dropped, '\\r' redraws split into lines, blanks and
    consecutive repeats removed."""
    text = CONTROL.sub("", ANSI.sub("", raw)).replace("\r\n", "\n").replace("\r", "\n")
    out = []
    for line in text.split("\n"):
        line = " ".join(line.split())
        if line and (not out or out[-1] != line):
            out.append(line)
    return out


def clock_text(epoch):
    """HH:MM:SS.mmm in UTC."""
    moment = datetime.fromtimestamp(epoch, timezone.utc)
    return moment.strftime("%H:%M:%S.") + f"{moment.microsecond // 1000:03d}"


def video_text(seconds):
    """[-]M:SS.t, or H:MM:SS.t from an hour on (the position in screen.mkv)."""
    sign = "-" if seconds < 0 else ""
    seconds = abs(seconds)
    minutes, secs = divmod(int(seconds * 10 + 0.5), 600)
    hours, minutes = divmod(minutes, 60)
    return f"{sign}{hours}:{minutes:02d}:{secs / 10:04.1f}" if hours else f"{sign}{minutes:02d}:{secs / 10:04.1f}"


def short(identifier):
    """The last 8 characters of a session id: the app's session directories start with the date, so their first characters are all alike."""
    return identifier if len(identifier) <= 8 else identifier[-8:]


def cut(text, limit=LINE_LIMIT):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


# --- events ---------------------------------------------------------------------------------------------------------------------

def make_event(t, source, text, **extra):
    return {"t": round(float(t), 3), "src": source, "text": cut(text), **extra}


def read_events(path):
    """The events of a debug-events.jsonl: bad lines skipped."""
    events = []
    try:
        lines = pathlib.Path(path).read_text(errors="replace").splitlines()
    except OSError:
        return events
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("t"), (int, float)) and isinstance(row.get("src"), str) and isinstance(row.get("text"), str):
            events.append(row)
    return events


def source_rank(source):
    return SOURCES.index(source) if source in SOURCES else len(SOURCES)


def merge(*streams):
    """One list sorted by time, then by source order, then by the order they came in."""
    flat = [event for stream in streams for event in stream]
    return [event for _, event in sorted(((index, e) for index, e in enumerate(flat)), key=lambda pair: (pair[1]["t"], source_rank(pair[1]["src"]), pair[0]))]


LOG_LINE = re.compile(r"^\s*(?P<t>\d{9,11}\.\d+)\s+\d+\s+\d+\s+(?P<level>[VDIWEFA])\s+(?P<tag>\S.*?)\s*:\s(?P<message>.*)$")
DISPLAYED = re.compile(r"Displayed\s+\S+")
PROCESS_NEWS = re.compile(r"ANR|died|killed|Start proc|crash|force[- ]?stop", re.IGNORECASE)


def logcat_event(label, line, packages, redact=None, shift=0.0):
    """The event of one `logcat -v threadtime -v epoch` line if it is one a review needs, else None: the app's own tags (PbaDebug shown by its
    message alone, the others with their tag), a crash (AndroidRuntime at error level), a screen coming up (ActivityTaskManager Displayed), the app's
    process starting, dying or being killed or not responding (ActivityManager), and any error line that names the app. The rest of the system's
    chatter, which names the app all the time (launcher icons, the uiautomator dumps), stays in the logcat file only. `shift` (seconds) is added to the
    device's time: the device clock's offset from the workstation, so that two devices' lines sort right."""
    match = LOG_LINE.match(line)
    if not match:
        return None
    tag, message, level = match.group("tag"), match.group("message"), match.group("level")
    named = any(p in line for p in packages)
    if tag == DEBUG_TAG:
        text = message
    elif (tag in APP_LOG_TAGS or (tag == "AndroidRuntime" and level in "EF") or (tag == "ActivityTaskManager" and DISPLAYED.search(message))
          or (tag == "ActivityManager" and named and PROCESS_NEWS.search(message)) or (level in "EF" and named)):
        text = f"{level} {tag}: {message}"
    else:
        return None
    return make_event(float(match.group("t")) + shift, label, redact(text) if redact else text)


class Anchor:
    """The clock anchor as the live view knows it: wall-clock epoch of screen.mkv's t=0 (an estimate) and its stated bound."""

    def __init__(self, epoch=None, bound=2.0):
        self.epoch, self.bound = epoch, bound


class Sink:
    """Where every followed line lands: each event is redacted once more here, then appended to live.log (all sources: the director's
    view, flushed per line) and, when `persist`, to debug-events.jsonl (the polled sources: what triage merges with the logcat files and
    the transcript). `terminal`, if given, also gets every live line. Thread-safe."""

    HEADER = ("# live view of the review: wall clock (UTC), video time (an estimate: wall time minus the clock anchor, +/-{bound:g} s), source, line\n"
              "# sources: phone, tablet (logcat, the app's tags), login pty (the harness's terminal in a sign-in), host state (sessions, accounts, ACP), shot (a spoken screenshot request)\n")

    def __init__(self, directory, redactor, anchor, terminal=None, clock=time.time):
        directory = pathlib.Path(directory)
        self.redactor, self.anchor, self.terminal, self.clock = redactor, anchor, terminal, clock
        self.lock = threading.Lock()
        self.live = open(directory / "live.log", "a", encoding="utf-8")
        self.events = open(directory / "debug-events.jsonl", "a", encoding="utf-8")
        self.live.write(self.HEADER.format(bound=anchor.bound))
        self.live.flush()
        self.count = 0

    def emit(self, t, source, text, persist=True):
        text = cut(self.redactor.line(text))
        event = make_event(t, source, text)
        with self.lock:
            self.count += 1
            if persist:
                self.events.write(json.dumps(event, ensure_ascii=False) + "\n")
                self.events.flush()
            line = live_line(event, self.anchor.epoch)
            self.live.write(line + "\n")
            self.live.flush()
            if self.terminal is not None:
                self.terminal(line)

    def close(self):
        with self.lock:
            self.live.close()
            self.events.close()


def live_line(event, anchor_epoch):
    video = "v~" + video_text(event["t"] - anchor_epoch) if anchor_epoch is not None else "v?"
    return f"{clock_text(event['t'])}  {video:<11} {event['src']:<10}  {event['text']}"


# --- logcat ---------------------------------------------------------------------------------------------------------------------

class LogcatTee(threading.Thread):
    """Reads one device's `adb logcat` output, writes it to `path` redacted (line for line) and puts the app's lines into the live view
    (from `since` on). The thread ends when the stream closes (the process was stopped)."""

    def __init__(self, stream, path, label, redactor, sink, packages, since=None, shift=0.0):
        super().__init__(daemon=True)
        self.stream, self.path, self.label, self.redactor, self.sink, self.packages = stream, path, label, redactor, sink, packages
        self.shift = shift  # the device clock's offset: the live view is on the workstation's clock, the file keeps the device's own times
        self.since = since  # logcat first dumps its buffer (history): only lines from this epoch on go into the live view; the file keeps all

    def run(self):
        with open(self.path, "w", encoding="utf-8") as out:
            for raw in iter(self.stream.readline, b""):
                line = self.redactor.line(raw.decode("utf-8", "replace").rstrip("\r\n"))
                out.write(line + "\n")
                out.flush()
                event = logcat_event(self.label, line, self.packages, shift=self.shift)
                if event is not None and (self.since is None or event["t"] >= self.since):
                    self.sink.emit(event["t"], event["src"], event["text"], persist=False)
        self.stream.close()


class FileTail(threading.Thread):
    """Follows a text file that a host which is not the tablet writes (a fake host on the workstation in a scripted dry run; its `PbaDebug <epoch> <line>`
    output on standard error): every complete line becomes an event of `label` at the time stamped on it (a line with no stamp: its arrival time),
    polled every `interval` seconds."""

    STAMPED = re.compile(r"^" + DEBUG_TAG + r" (?P<t>\d{9,11}\.\d{3}) (?P<text>.*)$")  # the app's standard-error form: PbaDebug <epoch seconds> <line>

    def __init__(self, path, label, sink, interval=0.2):
        super().__init__(daemon=True)
        self.path, self.label, self.sink, self.interval = pathlib.Path(path), label, sink, interval
        self.halt = threading.Event()
        self.offset = 0

    def drain(self):
        try:
            with open(self.path, "rb") as handle:
                handle.seek(self.offset)
                data = handle.read()
        except OSError:
            return
        end = data.rfind(b"\n")
        if end < 0:
            return
        self.offset += end + 1
        arrived = time.time()
        for raw in data[:end + 1].decode("utf-8", "replace").splitlines():
            match = self.STAMPED.match(raw)
            at, line = (float(match.group("t")), match.group("text")) if match else (arrived, raw.removeprefix(DEBUG_TAG + " "))  # no stamp: on arrival
            if line.strip():
                self.sink.emit(at, self.label, line)

    def run(self):
        while not self.halt.wait(self.interval):
            self.drain()

    def finish(self):
        self.halt.set()
        if self.is_alive():
            self.join(5)
        self.drain()


# --- the host app's files --------------------------------------------------------------------------------------------------------

STAT_LINE = re.compile(r"^(?P<mtime>\d+),(?P<size>\d+),(?P<path>\S+)$")
QUIET_KEYS = {"argv", "screen_tail", "links", "device_codes", "verify", "result", "vault", "id", "terminal", "cwd"}
EVENT_SKIP = {"seq", "t", "epoch", "kind", "text", "content", "params", "result", "data", "prompt", "message", "title", "meta"}
MAX_PER_POLL = 12  # lines of one session's terminal output shown per poll; the rest is counted
CHUNK = 65536


def parse_stat(text):
    """{path: (mtime, size)} from `stat -c %Y,%s,%n` lines (anything else, such as an error line, is skipped)."""
    found = {}
    for line in text.replace("\r", "").splitlines():
        match = STAT_LINE.match(line.strip())
        if match:
            found[match.group("path")] = (int(match.group("mtime")), int(match.group("size")))
    return found


def scalar(value):
    return isinstance(value, (str, int, float, bool)) or value is None


def summarize_status(status):
    """{key: short text} of a login or job session's status.json: its scalars (no argv, no screen text, no link, no code), the counts of the
    link and code lists, and the key names of the objects."""
    out = {}
    for key, value in status.items():
        if key in QUIET_KEYS and key not in ("links", "device_codes"):
            continue
        if key in ("links", "device_codes"):
            out[f"{key}_seen"] = str(len(value)) if isinstance(value, list) else "?"
        elif scalar(value):
            out[key] = cut(value, 60)
        elif isinstance(value, list):
            out[key] = f"[{len(value)}]"
    return out


def summarize_acp_state(state):
    """The ACP session's state.json reduced to what a timeline needs: state, attention, controller, the turn, the queues, the error."""
    out = {}
    for key in ("harness", "state", "attention", "controller", "parked_at"):
        if key in state and scalar(state[key]):
            out[key] = cut(state[key], 40)
    turn = state.get("turn")
    out["turn"] = str(turn.get("seq")) if isinstance(turn, dict) else "none"
    for key in ("pending", "settings_pending", "send_next"):
        if isinstance(state.get(key), (list, dict)):
            out[key] = str(len(state[key]))
    if state.get("error"):
        out["error"] = cut(state["error"], 120)
    return out


TEXT_KEYS = ("text", "content", "prompt", "message", "title", "data")


def _text_length(value):
    """The characters of text below `value` (a string, or the strings under "text" keys in nested objects and lists), never the text."""
    if isinstance(value, str):
        return len(value)
    if isinstance(value, dict):
        return sum(len(item) if key == "text" and isinstance(item, str) else _text_length(item) if isinstance(item, (dict, list)) else 0
                   for key, item in value.items())
    if isinstance(value, list):
        return sum(_text_length(item) for item in value)
    return 0


def _short_scalars(record, skip=()):
    return [f"{key}={value}" for key, value in record.items()
            if key not in skip and key not in TEXT_KEYS and scalar(value) and value is not None and len(str(value)) <= 60]


def summarize_acp_event(event):
    """One line of an ACP log.jsonl (AcpSession.emit: {seq, t, epoch, kind, ...}): its sequence number and kind, then by envelope
    - host: event.type and the event's short scalars (adapter_exited, stalled, turn_ended with its reason, ...);
    - client / update / request / response: the JSON-RPC payload in `msg`: its method, the update's sessionUpdate kind, a response's
      stopReason or error code, and the length of the text it carries;
    - anything else: its short top-level scalars. Never the text, the content or the params themselves: only their length."""
    parts = [f"#{event.get('seq', '?')}", str(event.get("kind", "?"))]
    inner = event.get("event")
    msg = event.get("msg")
    if isinstance(inner, dict):
        parts.append(str(inner.get("type", "?")))
        parts += _short_scalars(inner, skip=("type",))
    elif isinstance(msg, dict):
        if isinstance(msg.get("method"), str):
            parts.append(msg["method"][:60])
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        update = params.get("update") if isinstance(params.get("update"), dict) else {}
        if isinstance(update.get("sessionUpdate"), str):
            parts.append(f"update={update['sessionUpdate'][:40]}")
        result = msg.get("result") if isinstance(msg.get("result"), dict) else {}
        if isinstance(result.get("stopReason"), str):
            parts.append(f"stopReason={result['stopReason'][:40]}")
        error = msg.get("error") if isinstance(msg.get("error"), dict) else None
        if error is not None:
            parts.append(f"error={error.get('code', '?')}")
        length = _text_length(params) + _text_length(result)
        if length:
            parts.append(f"text_len={length}")
        if event.get("queued") is True:
            parts.append("queued")
    else:
        parts += _short_scalars(event, skip=EVENT_SKIP)
        length = sum(_text_length(event.get(key)) for key in TEXT_KEYS)
        if length:
            parts.append(f"text_len={length}")
    return " ".join(parts)


def diff_text(old, new):
    """'k=v' for each key that is new or changed."""
    return " ".join(f"{key}={value}" for key, value in new.items() if old.get(key) != value)


class Watched:
    """What the follower remembers of one session directory."""

    def __init__(self):
        self.out_offset = 0
        self.last_partial = None
        self.partial_emitted = False
        self.summary = {}
        self.seen_stat = {}
        self.terminal = False
        self.skipping = False


class HostFollower:
    """Polls the host app's files and turns changes into events (source "login pty" for a sign-in's terminal output, "host state" for the
    rest). `run_as(*args)` runs one plain command in the app's sandbox and returns (ok, stdout bytes); `emit(t, source, text)` takes the lines.
    The first poll is the baseline: sessions that already exist are not replayed, only what changes after it is shown (and a session that
    was still running then is summarised once). A host that cannot be read (no run-as) stops the follower with `failure` set."""

    SESSIONS, ACP = "files/sessions", "files/jobserver/acp/sessions"
    ACCOUNTS, LAST_ERROR = "files/jobserver/accounts.json", "files/sessions/last-error.json"
    RECENT = 300  # seconds: a session untouched for longer is baseline only, not fetched at the first poll

    def __init__(self, run_as, emit, clock=time.time, shift=0.0):
        self.run_as, self.emit, self.clock = run_as, emit, clock
        self.shift = shift  # the host clock's offset: the ACP events carry the host's own time
        self.logins, self.acps = {}, {}
        self.accounts, self.accounts_stat, self.last_error_stat = {}, None, None
        self.first = True
        self.failure = None
        self.polls = 0

    # -- reading ---------------------------------------------------------------------------------------------------
    def names(self, directory):
        """The session ids in a directory of the app's files; none when the directory is not there yet (a fresh app has no sessions)."""
        ok, out = self.run_as("ls", directory)
        return sorted(name for name in out.decode("utf-8", "replace").split() if SESSION_ID.fullmatch(name)) if ok else []

    def stat(self, paths):
        found = {}
        for at in range(0, len(paths), 40):
            ok, out = self.run_as("stat", "-c", "%Y,%s,%n", *paths[at:at + 40])
            found.update(parse_stat(out.decode("utf-8", "replace")))
        return found

    def cat(self, path):
        ok, out = self.run_as("cat", path)
        return out if ok else None

    def json(self, path):
        raw = self.cat(path)
        try:
            value = json.loads(raw) if raw else None
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def tail(self, path, offset):
        ok, out = self.run_as("tail", "-c", f"+{offset + 1}", path)
        return out[:CHUNK] if ok else None

    # -- one pass --------------------------------------------------------------------------------------------------
    def poll(self):
        now = self.clock()
        if self.first and not self.run_as("ls", "files")[0]:
            self.failure = "the host app's files cannot be read (run-as failed: is the app debuggable?)"
            return False
        logins, acps = self.names(self.SESSIONS), self.names(self.ACP)
        paths = [self.ACCOUNTS, self.LAST_ERROR]
        for name in logins:
            paths += [f"{self.SESSIONS}/{name}/status.json", f"{self.SESSIONS}/{name}/output.log"]
        for name in acps:
            paths += [f"{self.ACP}/{name}/state.json", f"{self.ACP}/{name}/log.jsonl"]
        stats = self.stat(paths)
        for name in logins:
            self.login(name, stats, now)
        for name in acps:
            self.acp(name, stats, now)
        self.files(stats, now)
        self.first = False
        self.polls += 1
        return True

    def login(self, name, stats, now):
        status_path, log_path = f"{self.SESSIONS}/{name}/status.json", f"{self.SESSIONS}/{name}/output.log"
        if status_path not in stats:
            return
        watch = self.logins.get(name)
        if watch is None:
            watch = self.logins[name] = Watched()
            if self.first:  # the baseline: what was written before the capture started is not replayed
                watch.out_offset = stats[log_path][1] if log_path in stats else 0
                if now - stats[status_path][0] > self.RECENT:
                    watch.terminal = True
                    watch.seen_stat[status_path] = stats[status_path]
        if not watch.terminal or watch.seen_stat.get(status_path) != stats[status_path]:
            watch.seen_stat[status_path] = stats[status_path]
            status = self.json(status_path)
            if status is not None:
                summary = summarize_status(status)
                text = diff_text(watch.summary, summary)
                if text:
                    self.emit(now, "host state", f"session {short(name)}: {text}")
                watch.summary = summary
                watch.terminal = str(status.get("state", "")) in TERMINAL_STATES
        if log_path in stats:
            self.output(name, watch, log_path, stats[log_path][1], now)

    def output(self, name, watch, path, size, now):
        if size < watch.out_offset:
            watch.out_offset, watch.last_partial, watch.partial_emitted = 0, None, False
        if size <= watch.out_offset:
            return
        raw = self.tail(path, watch.out_offset)
        if raw is None or not raw:
            return
        end = raw.rfind(b"\n")
        if end < 0 and len(raw) >= CHUNK:  # a line longer than a read (a TUI redraw with no newline): shown cut, and the follower moves on
            end = len(raw) - 1
        complete, partial = (raw[:end + 1], raw[end + 1:]) if end >= 0 else (b"", raw)
        lines = plain_lines(complete.decode("utf-8", "replace"))
        rest = partial.decode("utf-8", "replace")
        if complete:
            watch.out_offset += len(complete)
            watch.last_partial, watch.partial_emitted = None, False
        shown = lines[:MAX_PER_POLL]
        for line in shown:
            self.emit(now, "login pty", f"{short(name)}| {line}")
        if len(lines) > len(shown):
            self.emit(now, "login pty", f"{short(name)}| (+{len(lines) - len(shown)} more lines)")
        tail_lines = plain_lines(rest)
        if tail_lines:  # an unfinished line (a prompt waits for input without a newline): shown once it has been the same for a poll
            text = tail_lines[-1]
            if text == watch.last_partial and not watch.partial_emitted:
                self.emit(now, "login pty", f"{short(name)}| [no newline] {text}")
                watch.partial_emitted = True
            elif text != watch.last_partial:
                watch.last_partial, watch.partial_emitted = text, False

    def acp(self, name, stats, now):
        state_path, log_path = f"{self.ACP}/{name}/state.json", f"{self.ACP}/{name}/log.jsonl"
        if state_path not in stats:
            return
        watch = self.acps.get(name)
        new = watch is None
        if new:
            watch = self.acps[name] = Watched()
            if self.first and log_path in stats:
                watch.out_offset = stats[log_path][1]
        mtime, size = stats[state_path]
        baseline_old = self.first and now - mtime > self.RECENT
        if watch.seen_stat.get(state_path) != (mtime, size):
            watch.seen_stat[state_path] = (mtime, size)
            if not baseline_old:
                state = self.json(state_path)
                if state is not None:
                    summary = summarize_acp_state(state)
                    text = diff_text(watch.summary, summary)
                    if text:
                        self.emit(now, "host state", f"acp {short(name)}: {text}")
                    watch.summary = summary
        if log_path in stats and stats[log_path][1] < watch.out_offset:  # rewritten shorter (AcpLog.enforceCap): read it from the start
            watch.out_offset, watch.skipping = 0, False
        if log_path in stats and stats[log_path][1] > watch.out_offset:
            raw = self.tail(log_path, watch.out_offset)
            if raw:
                end = raw.rfind(b"\n")
                if end < 0 and len(raw) >= CHUNK:  # one record longer than a read: skipped, so the follower never wedges on it
                    watch.out_offset += len(raw)
                    watch.skipping = True
                    self.emit(now, "host state", f"acp {short(name)}: a record over {CHUNK // 1024} KiB was skipped")
                elif end >= 0:
                    watch.out_offset += end + 1
                    lines = raw[:end + 1].decode("utf-8", "replace").splitlines()
                    if watch.skipping and lines:  # the rest of the skipped record
                        lines, watch.skipping = lines[1:], False
                    for line in lines:
                        try:
                            event = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(event, dict):
                            t = event.get("t")
                            t = t / 1000.0 if isinstance(t, (int, float)) and t > 1e11 else t
                            t = t + self.shift if isinstance(t, (int, float)) else t  # the host's clock onto the workstation's
                            when = t if isinstance(t, (int, float)) and now - 3600 < t <= now + 5 else now
                            self.emit(when, "host state", f"acp {short(name)} {summarize_acp_event(event)}")


    def files(self, stats, now):
        if self.ACCOUNTS in stats and stats[self.ACCOUNTS] != self.accounts_stat:
            self.accounts_stat = stats[self.ACCOUNTS]
            data = self.json(self.ACCOUNTS) or {}
            rows = data.get("accounts") if isinstance(data.get("accounts"), list) else []
            current = {row["harness"]: (f"{row.get('state', '?')}", f"provider={row.get('provider') or '-'}", row.get("checked"))
                       for row in rows if isinstance(row, dict) and isinstance(row.get("harness"), str)}
            if self.first:
                self.emit(now, "host state", "accounts at start: " + ", ".join(f"{h}={v[0]}" for h, v in current.items()))
            else:
                for harness, (state, provider, checked) in current.items():
                    before = self.accounts.get(harness)
                    if before is None or before[:2] != (state, provider):
                        self.emit(now, "host state", f"account {harness}: " + (f"{before[0]} -> " if before else "") + f"{state} {provider}")
                    elif before[2] != checked:
                        self.emit(now, "host state", f"account {harness}: checked again, still {state}")
            self.accounts = current
        if self.LAST_ERROR in stats and stats[self.LAST_ERROR] != self.last_error_stat:
            self.last_error_stat = stats[self.LAST_ERROR]
            data = None if self.first else self.json(self.LAST_ERROR)
            if data:
                self.emit(now, "host state", "last error: " + " ".join(f"{k}={cut(data.get(k), 120)}" for k in ("action", "harness", "error", "time_utc") if k in data))


# --- the table of TIMELINE.md ---------------------------------------------------------------------------------------------------

def table_cell(value):
    return " ".join(str(value if value is not None else "").split()).replace("|", "\\|")


def transcript_events(phrases, anchor):
    """The owner's phrases as events: wall time = anchor + start (an estimate), video time exact (carried as video_s)."""
    return [make_event(anchor + p["start_s"], "transcript", f'he said: "{p["text"]}"', video_s=round(p["start_s"], 2)) for p in phrases]


def render_timeline(name, events, anchor, bound, duration=None, notes=()):
    """TIMELINE.md: one table, sorted by time. Wall time is UTC; the video time of a transcript row is exact, of every other row it is wall time
    minus the anchor, so good to the bound. A row outside the recording (before it started or after it ended) carries a '*'."""
    out = [f"# Timeline: {name}", "",
           "Private: never leaves private-artifacts/.", "",
           f"One table of everything that was followed, sorted by wall-clock time (UTC). The video time is the position in screen.mkv: for the "
           f"owner's words it is exact; for every other line it is the wall time minus the clock anchor, an estimate good to +/-{bound:g} s "
           f"(the stated bound of the anchor, not a measurement). A '*' marks a line outside the recording.", "",
           "Sources: phone and tablet = the device's logcat (the app's tags, crashes, screens), login pty = the terminal of a sign-in on the host, "
           "host state = the host's sessions, accounts and ACP sessions, transcript = what he said. A device's logcat times are moved onto the "
           "workstation's clock by that device's measured offset (session.json debug_log.clock_offsets; the logcat files keep the device's own times).", ""]
    out += [f"{note}" for note in notes] + ([""] if notes else [])
    out += ["| wall (UTC) | video | source | line |", "|---|---|---|---|"]
    for event in merge(events):
        video = event["video_s"] if "video_s" in event else event["t"] - anchor
        outside = video < 0 or (duration is not None and video > duration)
        out.append(f"| {clock_text(event['t'])} | {video_text(video)}{'*' if outside else ''} | {event['src']} | {table_cell(event['text'])} |")
    return "\n".join(out) + "\n"


# --- the timer burned into the video -------------------------------------------------------------------------------------------------

SAFE_STAMP = re.compile(r"[0-9A-Za-z :.+/\-]+")
BOX = "fontcolor=white:fontsize=h/48:box=1:boxcolor=black@0.65:boxborderw=6:x=8:y=8"


def stamp_text(video_s, anchor, bound):
    """'v 01:23.4  w 10:20:30.4Z  +/-2s': the video time and the wall time of a frame."""
    wall = clock_text(anchor + video_s)[:-2]
    return f"v {video_text(video_s)}  w {wall}Z  +/-{bound:g}s"


def still_filter(width, video_s, anchor, bound):
    """The -vf of a still: scaled to `width` (never up), the stamp burned in at the top. The text is static (one frame)."""
    text = stamp_text(video_s, anchor, bound)
    if not SAFE_STAMP.fullmatch(text):
        raise ValueError("unsafe stamp text")
    return f"scale='min({width},iw)':-2,drawtext=text='{text.replace(':', chr(92) + ':')}':{BOX}"


def clip_filter(lo, anchor, bound):
    """The -vf of a clip cut with -ss lo before -i: the frames' timestamps start at 0 there, so drawtext adds the cut start itself (the offset
    argument of its pts function): video time = lo + pts, wall time = anchor + lo + pts, both read off the frame by ffmpeg. (Shifting the
    timestamps with setpts and back looked the same but left the video stream starting at `lo` beside a copied audio track.)"""
    text = (r"v %{pts\:hms\:" + f"{lo:.3f}" + r"}  w %{pts\:gmtime\:" + f"{anchor + lo:.3f}" + r"\:%H\\\:%M\\\:%S}Z  +/-" + f"{bound:g}s")
    return f"drawtext=text='{text}':{BOX}"
