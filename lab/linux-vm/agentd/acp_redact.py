"""Masks credentials in ACP frames before the broker logs or serves them (docs/ACP.md section 10).

A Python port of the token and field-value shapes of the app's Redactor.java (lab/android-auth-lab/src/Redactor.java),
which is the reference: every pattern below is the Java one, written for Python's `re` (3.11 or later: possessive
quantifiers). Both are checked against the same fixtures (lab/client/tests/acp_redaction_fixtures.json).

Ported: the token shapes (TOKENS), every field form (FIELD_FORMS: JSON, Python and YAML values, name=value, escaped quotes,
URL userinfo, command-line flags, .netrc, XML elements, OMP's {"type":"api","key":..}, Authorization, Bearer, Basic), the
escape-sequence canon (a colour code inside a credential does not hide it; the escapes outside it stay), the payload of
OSC strings, and the merging of overlapping spans.

Beyond the Java static `Redactor.redact` (checked with the real class on 1 November 2026, lab/client/tests/acp_redaction_pem_cases.json):
a PEM private key inside one string is masked whole, from its BEGIN line to its END line, or to the end of the string when it
has no END. The Java static method masks only the BEGIN line; the app masks the body lines only in its byte stream
(Redactor.Stream, "taint 3"), which the ACP leaves do not go through. The owner asked for parity with what the stream does.
A key whose body arrives in later leaves (message chunks) is not masked live, as for any credential split across frames
(docs/ACP.md section 10, known gap); the transcript redacts the merged text, so it is masked there.

The shapes of lab/shared/acp_redaction_rules.json (R5-2-01: AWS key ids and their secrets, unsigned JWTs, more providers) are applied on top of
TOKENS and the field forms, as the app's Redactor.useShapes does: the broker loads that file (acp_broker.load_redaction_rules) and
redact() asks acp_broker.rules() for the shapes on every use, so it raises RulesError, and never returns raw text, when the file is missing or invalid.

Not ported, because a frame is one complete string and not a byte stream: the previews and the ISO-8859-1 byte handling. The
streaming state (a credential cut at a line end taints the next line, a PEM block masks its body lines) lives in `Stream`,
which the broker uses for the adapter's stderr: a line-by-line `redact` would let the body of a private key through.
"""
import re

MASK = "<redacted>"
# Shown instead of text the patterns could not process: withheld, never stored raw.
WITHHELD = "<redaction failed: output withheld>"
FLAGS = re.ASCII  # Java's (?i), \s and \w are ASCII-only unless asked otherwise

class Shapes:
    """The value shapes of the shared rules file, compiled: `start` is the text that {START} stands for, each shape a pattern in the syntax
    Java and Python both read ((?<v>...) is Java's spelling of a named group; Python spells it (?P<v>...)). A shape with a group v masks that
    group, any other the whole match. `plain` are the shapes without a group: they also take part in telling whether a credential could
    continue past the end of a line (Stream.cut_end), as TOKENS does."""

    def __init__(self, start, patterns):
        self.start = start
        self.each = []
        for pattern in patterns:
            compiled = re.compile(pattern.replace("{START}", start).replace("(?<v>", "(?P<v>"), FLAGS)
            self.each.append((compiled, "v" in compiled.groupindex))
        self.plain = tuple(compiled for compiled, grouped in self.each if not grouped)

    def spans(self, text):
        found = []
        for compiled, grouped in self.each:
            for hit in compiled.finditer(text):
                found.append(hit.span("v") if grouped else hit.span())
        return found


def shapes():
    """The value shapes of the rules in force (acp_broker.rules(), which loads the shared file on first use and raises RulesError, so
    that nothing is ever redacted, or written, without them). Imported here because acp_broker imports this module."""
    import acp_broker
    return acp_broker.rules().shapes


ESCAPES = re.compile(r"\x1B\[[0-?]*+[ -/]*+[@-~]|\x1B[\]P_^][^\x07\x1B]*+(?:\x07|\x1B\\)"
                     r"|\x1B[()*+][0-9A-Za-z]|\x1B[=>78MDEHcNO]", FLAGS)
OSC = re.compile(r"\x1B[\]P_^](?P<p>[^\x07\x1B]*+)(?:\x07|\x1B\\)", FLAGS)

# Where a generic token may start: not inside a word, or right after a written-out \n, \t or a %xx escape.
START = r"(?:(?<![A-Za-z0-9])|(?<=\\[nrtbf])|(?<=%[0-9A-Fa-f]{2}))"

TOKENS = re.compile("|".join([
    r"sk-ant-[A-Za-z0-9_-]{16,}",
    START + r"sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}",
    r"ya29\.[A-Za-z0-9_-]{16,}",
    START + r"1//[A-Za-z0-9_-]{20,}",
    r"AIza[0-9A-Za-z_-]{35}",
    r"gh[pousr]_[A-Za-z0-9]{30,}",
    r"github_pat_[A-Za-z0-9_]{22,}",
    r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
    r"glpat-[A-Za-z0-9_-]{20,}",
    r"xox[abposre]-[A-Za-z0-9-]{20,}",
    START + r"npm_[A-Za-z0-9]{30,}",
    START + r"hf_[A-Za-z0-9]{30,}",
    r"pypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{40,}",
    START + r"[sr]k_(?:live|test)_[A-Za-z0-9]{20,}",
    START + r"hvs\.[A-Za-z0-9_-]{20,}",
    START + r"AKIA[0-9A-Z]{16}",
    START + r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----",
]), FLAGS)

NAMES = (r"secret|password|passwd|[a-z0-9_-]{0,64}(?:token|secret|api[_-]?key|password|passwd"
         r"|secret[_-]?(?:access[_-]?)?key(?:[_-]?base)?|private[_-]?key|(?:signing|encryption|master|licen[cs]e"
         r"|service[_-]?account|session|auth|access|deploy)[_-]?key(?:[_-]?id)?|key[_-]?data)")
Q = r"""(?:\\\\)*+\\?["'`]"""
DECO = r"[*`]*+"
NAME_START = r"(?<![A-Za-z0-9_-])"
SEP = r"(?:=>|[=:]|%3[DdAa])"
PI_P = ("(?:" + Q + r"(?:access|refresh)" + Q + r"\s*+:\s*+" + Q + "|" + NAME_START
        + r"""(?:access|refresh)\s*+[=:]\s*+["'`])""")
KV_P = NAME_START + DECO + "(?:" + NAMES + """)['"`*]*+\\s*+""" + SEP + """\\s*+['"`*]*+"""
KV_NAME = NAME_START + DECO + "(?:" + NAMES + r")[*`]*+\s*+" + SEP + r"\s*+(?:[A-Z][A-Za-z]*+\()?"
JSON_NAME = DECO + Q + "(?:" + NAMES + ")" + Q + DECO + r"\s*+" + SEP + r"\s*+" + DECO

FLAG_WORD = r"(?:--?[a-z0-9-]{0,64}(?:token|secret|password|passwd|api-?key|bearer)|--auth)"
USER_FLAG = r"(?:-u|-a|--user|--auth|--proxy-user)"
AUTHORIZATION = r"""(?i:(?:proxy-)?authorization)['"`*]*+\s*+[:=]\s*+['"`*]*+"""

# (pattern, case-insensitive): the value to mask is group "v".
FIELD_SPECS = [
    # A double-quoted value: up to its own closing quote, with JSON's backslash escapes.
    (JSON_NAME + r'''"(?P<v>(?:[^"\\]|\\.){4,}+)''', True),
    # A value in escaped quotes (JSON inside a JSON string): up to the next backslash.
    (JSON_NAME + r'''(?:\\\\)*+\\"(?P<v>[^"\\]{8,})''', True),
    # Single quotes (Python, YAML) and backticks (markdown).
    (JSON_NAME + r"""'(?P<v>(?:[^'\\]|\\.){4,}+)""", True),
    (JSON_NAME + r"`(?P<v>[^`]{8,})", True),
    (PI_P + r"""(?P<v>[^"'`\\\s]{16,})""", True),
    (KV_P + r"""(?P<v>[^\s'"`&#;,}]{8,})""", True),
    (KV_NAME + r'''"(?P<v>(?:[^"\\]|\\.){4,}+)''', True),
    (KV_NAME + r"""'(?P<v>(?:[^'\\]|\\.){4,}+)""", True),
    # URL userinfo: the password in scheme://user:password@host.
    (r"""(?<![A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]{0,20}+://[^\s/@:'"`]{0,256}+:(?P<v>[^\s/@'"`]++)@""", False),
    # A credential as a command-line argument (curl -u user:pass, --password x, --token x).
    (r"""(?<![A-Za-z0-9_-])""" + FLAG_WORD + r"""[= ]\s*+(?P<v>[^\s'"`<$-][^\s'"`]{7,})""", True),
    (r"""(?<![A-Za-z0-9_])""" + USER_FLAG + r"""[= ]\s*+[^\s:'"`]++:(?P<v>(?![0-9]++(?:\s|$)|\$)[^\s'"`]{4,})""", False),
    (r"""(?<![A-Za-z0-9_-])""" + FLAG_WORD + r'''[= ]\s*+"(?P<v>(?![$<-])(?:[^"\\]|\\.){4,}+)''', True),
    (r"""(?<![A-Za-z0-9_-])""" + FLAG_WORD + r"""[= ]\s*+'(?P<v>(?![$<-])[^']{4,}+)""", True),
    (r"""(?<![A-Za-z0-9_])""" + USER_FLAG + r"""[= ]\s*+['"][^\s:'"`]++:(?P<v>(?![0-9]++['"]|\$)[^'"]{4,}+)""", False),
    # .netrc
    (r"""(?<![A-Za-z0-9_])login\s++\S++\s++password\s++(?P<v>[^\s'"`]{4,})""", True),
    # XML elements (<password>, maven settings.xml, <SessionToken>) and OMP's {"type":"api","key":"..."}.
    ("<(?:" + NAMES + r")(?:\s[^>]{0,256}+)?>\s*+(?P<v>[^<\s]{4,})", True),
    (r'''"type"\s*+:\s*+"api"\s*+,\s*+"key"\s*+:\s*+"(?P<v>(?:[^"\\]|\\.){4,}+)''', False),
    # Any Authorization scheme: the credential after the scheme word, 12 characters or more.
    (AUTHORIZATION + r"(?:[A-Za-z][A-Za-z0-9-]*+\s++)?(?P<v>[A-Za-z0-9._~+/-]{12,}=*)", False),
    (START + r"(?i:Bearer)[*`]*+\s++[*`]*+(?P<v>[A-Za-z0-9._~+/-]{16,}=*)", False),
    # Basic after Authorization (any base64); elsewhere only base64 with a digit, + / or padding.
    (AUTHORIZATION + r"(?i:basic)\s++(?P<v>[A-Za-z0-9+/]{8,}={0,2})", False),
    (START + r"(?i:basic)\s++(?P<v>(?=[A-Za-z]*+[0-9+/=])[A-Za-z0-9+/]{12,}={0,2})", False),
]
FIELD_FORMS = [re.compile(text, FLAGS | (re.IGNORECASE if ignore_case else 0)) for text, ignore_case in FIELD_SPECS]


class Canon:
    """Text without its escape sequences, and for each character of it the offset in the original."""

    def __init__(self, original):
        self.original = original
        if "\x1b" not in original:
            self.text, self._raw = original, None
            return
        out, offsets, at = [], [], 0
        for found in ESCAPES.finditer(original):
            out.append(original[at:found.start()])
            offsets.extend(range(at, found.start()))
            at = found.end()
        out.append(original[at:])
        offsets.extend(range(at, len(original)))
        self.text, self._raw = "".join(out), offsets

    def start(self, i):
        """Original offset where canonical position i starts (escapes before it are outside)."""
        if self._raw is None:
            return i
        return self._raw[i] if i < len(self.text) else len(self.original)

    def end(self, i):
        """Original offset just after canonical position i - 1 (escapes after it are outside)."""
        if self._raw is None:
            return i
        if i == 0:
            return self._raw[0] if self.text else len(self.original)
        return self._raw[i - 1] + 1


PEM_BEGIN = re.compile(START + r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----", FLAGS)
PEM_END = re.compile(r"-----END [A-Z ]*-----", FLAGS)


def spans(canon):
    found = []
    if "\x1b" in canon.original:
        for osc in OSC.finditer(canon.original):  # a hyperlink's target, a window title
            base = osc.start("p")
            found.extend((base + a, base + b) for a, b in spans(Canon(osc.group("p"))))
    for pem in PEM_BEGIN.finditer(canon.text):  # the whole block: BEGIN line, body, END line (or the rest of the string)
        end = PEM_END.search(canon.text, pem.end())
        found.append((canon.start(pem.start()), canon.end(end.end()) if end else len(canon.original)))
    for token in TOKENS.finditer(canon.text):
        found.append((canon.start(token.start()), canon.end(token.end())))
    for form in FIELD_FORMS:
        for field in form.finditer(canon.text):
            found.append((canon.start(field.start("v")), canon.end(field.end("v"))))
    for start, end in shapes().spans(canon.text):
        found.append((canon.start(start), canon.end(end)))
    return found


def apply(text, found):
    if not found:
        return text
    found.sort()
    out, at, i = [], 0, 0
    while i < len(found):
        start, end = max(at, found[i][0]), found[i][1]
        i += 1
        while i < len(found) and found[i][0] <= end:
            end = max(end, found[i][1])
            i += 1
        if end <= start:
            continue
        out.append(text[at:start])
        out.append(MASK)
        at = end
    out.append(text[at:])
    return "".join(out)


def redact(text):
    """The text with every credential shape masked; if the patterns fail on it, WITHHELD (never the raw text)."""
    if not text:
        return text
    try:
        return apply(text, spans(Canon(text)))
    except (RecursionError, MemoryError, RuntimeError):
        return WITHHELD + ("\n" if text.endswith(("\n", "\r")) else "")


def pem_open(text):
    """True if the text ends inside a PEM private key block: a BEGIN line with no END line after it."""
    if "PRIVATE KEY" not in text:
        return False
    canon, last = Canon(text), None
    for last in PEM_BEGIN.finditer(canon.text):
        pass
    return last is not None and PEM_END.search(canon.text, last.end()) is None


def mask_open_pem(text):
    """The text that follows a leaf which ended inside a PEM block, with the block's body and END line dropped: the earlier leaf's
    mask stands for them. Returns (the rest, whether a block is still open at its end). The transcript merge uses it
    (docs/ACP.md section 5.4)."""
    if not text:
        return text, True
    end = PEM_END.search(text)
    if not end:
        return "", True
    rest = text[end.end():]
    return redact(rest), pem_open(rest)


VALUE_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-./+=~%")
GAP_CHARS = frozenset(" \t\r\n=:'\"`*\\")  # what may stand between a field's name and its value
STOP_CHARS = frozenset("'\"`&#;,}")  # end a value (the field value grammar)
# A field's name and separator (maybe an opening quote) at the end of a line, with no value yet: the value is on the next line.
UNFINISHED = re.compile("(?:" + JSON_NAME + "|" + KV_P + "|" + AUTHORIZATION + "|" + START + r"(?i:Bearer)[*`]*+)\s*+$",
                        FLAGS | re.IGNORECASE)
PAD = "A" * 80


def continues(char):
    return not char.isspace() and char != "\x1b" and char not in STOP_CHARS


class Stream:
    """The adapter's stderr (bytes) redacted line by line, with the state a single string does not have; the Python side of
    the app's Redactor.Stream. `taint`: 0 none; 1 a credential was cut at the end of the last line and its rest is masked at
    the start of the next; 2 a field name came and its value has not; 3 inside a PEM private key: every line is masked up to
    its END line (or for good, when it has none). Fail closed: a tail that could be the start of a credential is masked,
    never written raw. feed() returns what may be written now; finish() what is left."""
    HOLD = 64 * 1024  # a longer line is released without its end
    LINE = 8192  # characters of a line that are kept

    def __init__(self):
        self.held, self.taint = b"", 0

    def feed(self, data):
        held, out, at = self.held + data, [], 0
        while (end := held.find(b"\n", at)) >= 0:
            out.append(self.emit(held[at:end], last=False))
            at = end + 1
        self.held = held[at:]
        if len(self.held) > self.HOLD:
            out.append(self.emit(self.held, last=False, forced=True))
            self.held = b""
        return b"".join(out)

    def finish(self):
        held, self.held = self.held, b""
        return self.emit(held, last=True) if held else b""

    def emit(self, raw, last, forced=False):
        try:
            text = self.line(raw.decode("utf-8", "replace"), last, forced)
        except (RecursionError, MemoryError, RuntimeError):
            self.taint, text = 0, WITHHELD
        return (text[:self.LINE] + "\n").encode("utf-8", "replace")

    def line(self, text, last, forced):
        canon = Canon(text)
        t, carried, self.taint = canon.text, self.taint, 0
        if carried == 3:  # inside a PEM block: the line is withheld whole, the END line included
            self.taint = 0 if "-----END" in t or last else 3
            return MASK if t.strip() else text
        found = spans(canon)
        if pem_open(text):  # the BEGIN line: spans() has masked it to the end of the line
            self.taint = 0 if last else 3
            return apply(text, found)
        following = 0
        if carried:  # the rest of a credential cut at the end of the last line (taint 1), or the value of a field (taint 2)
            start = 0
            while carried == 2 and start < len(t) and (t[start].isspace() or t[start] in GAP_CHARS):
                start += 1
            end = start
            while end < len(t) and continues(t[end]):
                end += 1
            if end > start:
                found.append((canon.start(start), canon.end(end)))
            if end == len(t) and not last:  # a blank line ends a cut value; a field still waiting for its value keeps waiting
                following = 1 if end > start else (2 if carried == 2 else 0)
        if not following and not last and t.strip():
            following = self.cut_end(canon, found, forced)
        self.taint = following
        return apply(text, found)

    def cut_end(self, canon, found, forced):
        """What the next line must know about the end of this one: 2 for a field without its value, 1 (and the tail masked)
        for a token that stops where more characters would complete it, or, after a forced release, for any value run."""
        t = canon.text
        if UNFINISHED.search(t[-300:]):
            return 2
        start = len(t)
        while start > 0 and (t[start - 1] in VALUE_CHARS or (forced and continues(t[start - 1]))):
            start -= 1
        run = t[start:]
        if not run or canon.end(len(t)) <= max((b for _, b in found), default=-1):  # nothing, or a whole credential was masked
            return 0
        probe = None
        if len(run) >= 8:
            probe = TOKENS.match(run + PAD) or next(filter(None, (shape.match(run + PAD) for shape in shapes().plain)), None)
        if forced or (probe and probe.end() > len(run)):
            found.append((canon.start(start), canon.end(len(t))))
            return 1
        return 0
