"""review_shots_post: after the capture. Turns what review-capture --shots saved (the screencap ring, the live bookmarks and spares, the phone's own
screenshot files) and the transcript into the owner's sign-in screenshots: one picture per request, mapped to an agent and a step, personal details
blurred, a contact sheet for his check. See scripts/review_shots.py (the live part) and docs/OWNER_REVIEW.md "Sign-in screenshots".

Run by scripts/review-triage and by `scripts/review-shots process`. Nothing here talks to a device or a network. original pictures (shots/<id>/private/original-<sha16>.png) are never
modified or copied out of the capture directory; no text read from a screen (OCR) is written to any file: shot.json holds kinds and boxes only.
"""
import argparse
import bisect
import concurrent.futures
import datetime
import hashlib
import html
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import unicodedata

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import review_shots as rs  # noqa: E402
import review_timeline as tl  # noqa: E402

MERGE_S = 8.0  # requests (a phrase, a bookmark, a key press) closer than this are one request
START_BACK_S = 1.7  # a live bookmark is stamped when the decode ends: the phrase began about decode time + this before it
START_BOUND_S = 0.7  # error of that estimate when a bookmark exists
FRAME_SLACK_S = 0.3  # the ring frame is the last one at or before the phrase start plus this
LOGIN_BEFORE_S = 30.0  # a login session counts for a shot from this long before it starts ...
LOGIN_AFTER_S = 20.0  # ... to this long after it ends
CANDIDATE_BEFORE_S, CANDIDATE_AFTER_S = 5.0, 2.5
STATUS_BAR_FRACTION = 0.05  # the status bar is never blurred (the clock and icons are fine); OCR hits wholly inside this top band (clock, battery digits) are ignored
KEYBOARD_MAX_FRACTION = 0.45  # the keyboard's top edge is looked for in this bottom part of the picture
KEYBOARD_STRIP_FRACTION = 0.065  # height of the keyboard's suggestion strip (clipboard chip, autofill, voice input): the one part of it that can show a pasted code
KEYBOARD_FALLBACK_TOP = 0.62  # where the strip is assumed to start when the keyboard's edge cannot be found in the picture (then it is twice as tall)
OWN_PACKAGE = "com.vokativ.phoneagent."  # our own apps: their fixed wording (sample codes, the loopback address) is not a personal detail
CELL_FRACTION, CELL_MIN, CELL_MAX = 0.45, 10, 40  # the mosaic's cell: this fraction of a box's short side, in pixels
PAD_TEXT = (0.25, 0.3)  # padding of a box, as a fraction of its height (x, y); less around an avatar (a square found by estimate) and at the left of a URL's path (the domain stays)
PAD = {"avatar": (0.1, 0.1), "url": (0.12, 0.3)}
OCR_WORKERS = 4
HARNESSES = ("codex", "claude", "agy", "pi", "omp", "vibe")
HARNESS_WORDS = {"codex": ("codex",), "claude": ("claude", "claude code"), "agy": ("antigravity",), "pi": ("pi",), "omp": ("oh my pi", "omp"),
                 "vibe": ("vibe", "mistral")}

EMAIL = re.compile(r"[\w.+-]+\s*@\s*[\w-]+(?:\s*\.\s*[\w-]+)+|@[\w-]+\.[A-Za-z]{2,}")
IPV4 = re.compile(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?::\d{2,5})?(?![\w.])")
DEVICE_CODE = re.compile(r"(?<![A-Za-z0-9])[A-Z0-9]{4}-[A-Z0-9]{4,5}(?![A-Za-z0-9])")
DIGIT_CODE = re.compile(r"(?<![\w.])\d{6,}(?![\w.])|(?<![\w.])\d{3}[ -]\d{3}(?![\w.])")  # a pairing or one-time code, an IMEI, an account number
PHONE = re.compile(r"\+\d[\d\s().-]{7,}\d")
URL_SECRET = re.compile(r"\S*[?&=#]\S*")
HOST_PATH = re.compile(r"[A-Za-z0-9][\w.-]*\.[A-Za-z]{2,}(?P<path>/\S+)")
SIGNED_IN_AS = re.compile(r"(?i)\b(?:signed in as|signing in as|logged in as|continue as)\b[\s:,]*(?P<rest>\S.*)$")
HELLO = re.compile(r"(?i)\b(?:hi|hello|welcome back|welcome)\b[\s:,]*(?P<rest>\S.*)$")  # only the capitalised word or two that follow: 'Welcome to X' stays
URL_HOST = re.compile(r"^(?:[A-Za-z][A-Za-z0-9+.-]*://)?(?:[\w.-]+\.[A-Za-z]{2,}|localhost|\d{1,3}(?:\.\d{1,3}){3})(?::\d{2,5})?")  # the part of an address that stays
LOOPBACK = re.compile(r"^(?:127(?:\.\d{1,3}){3}|0\.0\.0\.0)(?::\d{2,5})?$")  # this device itself: names no one (Pi's sign-in ends on http://127.0.0.1:1455)
PLACEHOLDER_CODE = re.compile(r"^(?:(?P<c>[A-Za-z0-9])(?P=c)*(?:[ -](?P=c)+)?|ABCD-(?:EFGH5?|12345?)|1234[ -]?5678|123[ -]?456|1234567?)$", re.IGNORECASE)  # a sample, not a real code
TEXT_KINDS = ("email", "device-code", "code", "url", "ip", "phone", "opaque", "name", "greeting")


# --- small file helpers ------------------------------------------------------------------------------------------------------------

def read_jsonl(path):
    rows = []
    try:
        for line in pathlib.Path(path).read_text(errors="replace").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append(row)
    except OSError:
        pass
    return rows


def write_json(path, data):
    path = pathlib.Path(path)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    os.replace(temp, path)


def tool(name, override, env):
    path = env.get(override) or shutil.which(name, path=env.get("PATH"))
    if not path:
        raise FileNotFoundError(f"{name} not found on PATH (set {override})")
    return path


# --- requests: what he asked for, from every source -----------------------------------------------------------------------------------

def transcript_requests(phrases, anchor):
    """[{"t", "bound_s", "source": "transcript", "said"}]: every transcript phrase that matches the trigger, at the START of the phrase."""
    out = []
    for row in phrases:
        matched = rs.match_trigger(row.get("text", ""))
        if matched:
            out.append({"t": anchor + float(row["start_s"]), "source": "transcript", "said": " ".join(str(row["text"]).split())[:160], "matched": matched})
    return out


def bookmark_requests(rows):
    """From shots/live-hits.jsonl: the live spotter's bookmarks. The phrase began about decode_s + START_BACK_S before the bookmark."""
    out = []
    for row in rows:
        detected = row.get("detected_epoch")
        if isinstance(detected, (int, float)):
            back = float(row.get("decode_s") or 0.0) + START_BACK_S
            out.append({"t": float(detected) - back, "source": "live", "said": str(row.get("heard") or "")[:160], "matched": row.get("matched"),
                        "spare": row.get("spare")})
    return out


def key_requests(times):
    """From session.json screenshot_times {name: workstation epoch}: a screenshot he took with the phone's keys is a request, at the moment of the press."""
    return [{"t": float(t), "source": "key", "file": name} for name, t in sorted(times.items(), key=lambda kv: kv[1])]


def merge_requests(requests, merge_s=MERGE_S):
    """One request per ask: neighbours within merge_s are merged; the time comes from the most exact source (key press, then a live bookmark, then
    the transcript); every source is kept in "sources"."""
    precision = {"key": 0, "live": 1, "transcript": 2}
    merged = []
    for request in sorted(requests, key=lambda r: r["t"]):
        if merged and request["t"] - merged[-1]["last"] < merge_s:
            group = merged[-1]
            group["items"].append(request)
            group["last"] = request["t"]
        else:
            merged.append({"items": [request], "last": request["t"]})
    out = []
    for group in merged:
        best = min(group["items"], key=lambda r: (precision[r["source"]], r["t"]))
        out.append({"t": best["t"], "time_from": best["source"], "sources": sorted({r["source"] for r in group["items"]}),
                    "said": next((r["said"] for r in group["items"] if r.get("said")), ""),
                    "key_file": next((r["file"] for r in group["items"] if r["source"] == "key"), None),
                    "spares": [r["spare"] for r in group["items"] if r.get("spare")]})
    return out


def ring_frames(folder):
    """[(epoch, path)] of shots/ring/<epoch-ms>.png, ordered."""
    frames = []
    folder = pathlib.Path(folder)
    if folder.is_dir():
        for path in folder.glob("*.png"):
            if path.stem.isdigit():
                frames.append((int(path.stem) / 1000.0, path))
    return sorted(frames)


def pick_ring_frame(frames, t, slack=FRAME_SLACK_S):
    """The index of the last frame at or before t + slack (a static screen saves one frame: the picture at the start of the phrase is the last
    one saved before it), or None when the ring began after t."""
    index = bisect.bisect_right([f[0] for f in frames], t + slack) - 1
    return index if index >= 0 else None


def candidates(frames, index, t):
    """Indexes of the frames within [t - CANDIDATE_BEFORE_S, t + CANDIDATE_AFTER_S] (the distinct screens around the ask), for `pick`."""
    return [i for i, (epoch, _) in enumerate(frames) if t - CANDIDATE_BEFORE_S <= epoch <= t + CANDIDATE_AFTER_S or i == index]


# --- mapping: which agent, which step ----------------------------------------------------------------------------------------------------

SESSION_LINE = re.compile(r"^session (?P<id>\S+?): (?P<rest>.*)$")
PTY_LINE = re.compile(r"^(?P<id>[^|\s]+)\| ?(?P<rest>.*)$")
END_STATE = re.compile(r"\bstate=(?:exited|done|failed|cancelled|timed_out|stopped|deleted)\b")
HARNESS_FIELD = re.compile(r"\bharness=(?P<h>[A-Za-z0-9_-]+)")
ACTION_FIELD = re.compile(r"\baction=(?P<a>[a-z_]+)")
PTY_STATES = (("signed-in", re.compile(r'"event":"done"|logged in|signed in|login (?:successful|complete)', re.IGNORECASE)),
              ("exchanging", re.compile(r"exchang|verifying|finishing", re.IGNORECASE)),
              ("code-prompt", re.compile(r'manual_code|paste (?:the )?(?:code|url|link)|enter (?:the )?code|authorization code', re.IGNORECASE)),
              ("link-shown", re.compile(r'auth_url|open (?:this|the) (?:url|link)|visit|https?://', re.IGNORECASE)))


def login_sessions(events):
    """[{"id", "harness", "action", "start", "end", "marks": [(t, state)]}] from debug-events.jsonl rows ({t, src, text}). A session starts at its first
    line that names a harness; it ends at the first line with state=exited/done/failed/...; `marks` are the terminal's states in order."""
    sessions = {}
    for row in sorted(events, key=lambda e: e["t"]):
        text = row["text"]
        if row["src"] == "host state":
            match = SESSION_LINE.match(text)
            if not match:
                continue
            session = sessions.setdefault(match.group("id"), {"id": match.group("id"), "harness": None, "action": None, "start": None, "end": None, "marks": []})
            rest = match.group("rest")
            named = HARNESS_FIELD.search(rest)
            if named and session["harness"] is None:
                session["harness"] = named.group("h")
                session["start"] = row["t"]
            action = ACTION_FIELD.search(rest)
            if action and session["action"] is None:
                session["action"] = action.group("a")
            if END_STATE.search(rest) and session["end"] is None:
                session["end"] = row["t"]
        elif row["src"] == "login pty":
            match = PTY_LINE.match(text)
            if match and match.group("id") in sessions:
                for name, pattern in PTY_STATES:
                    if pattern.search(match.group("rest")):
                        sessions[match.group("id")]["marks"].append((row["t"], name))
                        break
    return [s for s in sessions.values() if s["harness"] and s["start"] is not None and s["action"] == "login"]


def active_sessions(sessions, t):
    """Every login session that covers t (LOGIN_BEFORE_S before its start to LOGIN_AFTER_S after its end), nearest start first. Status checks, jobs and
    ACP sessions are not logins and never count."""
    covering = []
    for s in sessions:
        end = s["end"] if s["end"] is not None else float("inf")
        if s["start"] - LOGIN_BEFORE_S <= t <= end + LOGIN_AFTER_S:
            covering.append(s)
    return sorted(covering, key=lambda s: abs(t - s["start"]))


def host_state_at(session, t):
    """The last terminal state the host showed at or before t: link-shown, code-prompt, exchanging, signed-in; else None."""
    state = None
    for when, name in session["marks"]:
        if when <= t:
            state = name
    return state


def focus_at(samples, t):
    """The foreground sample nearest before t (samples = shots/ring/focus.jsonl rows ordered by t), else None."""
    times = [s["t"] for s in samples]
    index = bisect.bisect_right(times, t) - 1
    return samples[index] if index >= 0 else None


SHADE_WORDS = ("internet", "bluetooth", "flashlight", "airplane mode", "do not disturb", "auto-rotate", "battery saver", "hotspot", "dark theme", "clear all", "night light",
               "wi-fi", "mobile data", "quick share", "caught up", "no notifications")


def app_package(sample):
    """The package of the focused app (mFocusedApp) in a foreground sample, or None."""
    app = (sample or {}).get("app") or ""
    return app.partition("/")[0] or None


def sample_activity(sample):
    """The Activity of the screen he was looking at: the focus window's, or, when the focus window is the notification shade, the focused app's."""
    if not sample:
        return None
    if "NotificationShade" in (sample.get("activity") or "") or "StatusBar" in (sample.get("activity") or ""):
        app = sample.get("app") or ""
        return app.partition("/")[2].lstrip(".") or None
    return sample.get("activity")


def place_of(sample):
    """app | chrome | shade | other | unknown, from a foreground sample. The notification shade's window can keep the focus after it is closed, so when
    the focus window is the shade the place is the focused app's (and `shade` only when no app is known)."""
    if not sample:
        return "unknown"
    package, activity = sample.get("package") or "", sample.get("activity") or ""
    if "NotificationShade" in activity or "StatusBar" in activity:
        package = app_package(sample) or ""
        if not package:
            return "shade"
    if package == "com.android.chrome" or package.startswith("com.chrome") or package == "org.chromium.chrome":
        return "chrome"
    if package.startswith("com.vokativ.phoneagent"):
        return "app"
    return "other" if package else "unknown"


def slug(text, limit=24):
    return re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()).strip("-")[:limit] or "x"


def map_shot(t, sample, sessions, title_hint=None):
    """{"agent", "agent_source", "place", "state", "confidence"}: the agent from the one login session that covers t. Two logins of different agents
    covering t is "unknown" (ambiguous: the owner names it on the sheet), never the nearest. With none near, `title_hint` (a harness named in the
    picture's own title) is a guess, else "unknown". His words are not used (a wrong label is worse than a question)."""
    covering = active_sessions(sessions, t)
    place = place_of(sample)
    agents = sorted({s["harness"] for s in covering})
    if len(agents) > 1:
        return {"agent": "unknown", "agent_source": "ambiguous: " + ", ".join(agents) + " were all signing in", "place": place, "state": None, "confidence": "low"}
    if covering:
        session = covering[0]
        return {"agent": session["harness"], "agent_source": f"login session {session['id']}", "place": place,
                "state": host_state_at(session, t), "confidence": "high" if place != "unknown" else "medium"}
    if title_hint:
        return {"agent": title_hint, "agent_source": "title read from the picture (a guess)", "place": place, "state": None, "confidence": "low"}
    return {"agent": "unknown", "agent_source": "no sign-in was running", "place": place, "state": None, "confidence": "low"}


def step_name(order, mapped, activity=None):
    """`NN-<place>[-<activity>][-<state>]`, the file stem of an approved image; order counts within the agent."""
    parts = [f"{order:02d}", mapped["place"]]
    if mapped["place"] == "app" and activity:
        parts.append(slug(re.sub(r"Activity$", "", activity.rsplit(".", 1)[-1]), 16))
    if mapped["state"]:
        parts.append(mapped["state"])
    return "-".join(parts)


# --- finding personal details -----------------------------------------------------------------------------------------------------

def normalise(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).lower()


def parse_tsv(text):
    """Words of tesseract's TSV: [{"text","left","top","width","height","conf"}] with a real word and a confidence of 0 or more."""
    words = []
    for line in text.splitlines()[1:]:
        cells = line.split("\t")
        if len(cells) < 12 or not cells[11].strip():
            continue
        try:
            conf = float(cells[10])
            if conf < 0:
                continue
            words.append({"text": cells[11].strip(), "left": int(cells[6]), "top": int(cells[7]), "width": int(cells[8]), "height": int(cells[9]), "conf": conf})
        except ValueError:
            continue
    return words


def group_lines(words):
    """Words that sit on one visual line (centres within 0.6 of the taller word, a gap below 2.2 line heights) become one line:
    {"text", "words": [word...], "spans": [(start, end)], "box": [x1, y1, x2, y2]}. Tesseract's sparse mode splits one line into blocks."""
    ordered = sorted(words, key=lambda w: (w["top"] + w["height"] / 2, w["left"]))
    rows = []
    for word in ordered:
        centre = word["top"] + word["height"] / 2
        for row in rows:
            tall = max(word["height"], row["height"])
            last = row["words"][-1]
            if abs(centre - row["centre"]) <= 0.6 * tall and 0 <= word["left"] - (last["left"] + last["width"]) <= 2.2 * tall:
                row["words"].append(word)
                row["height"] = max(row["height"], word["height"])
                break
        else:
            rows.append({"words": [word], "centre": centre, "height": word["height"]})
    lines = []
    for row in rows:
        items = sorted(row["words"], key=lambda w: w["left"])
        text, spans = "", []
        for item in items:
            if text:
                text += " "
            spans.append((len(text), len(text) + len(item["text"])))
            text += item["text"]
        box = [min(w["left"] for w in items), min(w["top"] for w in items), max(w["left"] + w["width"] for w in items), max(w["top"] + w["height"] for w in items)]
        lines.append({"text": text, "words": items, "spans": spans, "box": box})
    return sorted(lines, key=lambda l: (l["box"][1], l["box"][0]))


def span_box(line, start, end):
    """The union box of what `line` shows in the character span [start, end): the words that overlap it, each WHOLE. A word only partly inside the span (the
    path after a host in one OCR word) is masked whole too: tesseract gives one box per word, and an even split by character count is wrong in a proportional
    font, so where the host ends cannot be measured; the host of such a word is blurred with the path (blur more, never less)."""
    boxes = []
    for w, (a, b) in zip(line["words"], line["spans"]):
        if not (a < end and b > start):
            continue
        left, right = w["left"], w["left"] + w["width"]
        boxes.append([left, w["top"], right, w["top"] + w["height"]])
    if not boxes:
        return None
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def load_terms(path):
    """The owner's private words to blur (names, workspace names), one per line; lines starting with # and blank lines are skipped. Normalised:
    lower case without accents, so an OCR that drops a diacritic still matches. A multi-word term also matches by each word of 3 letters or more."""
    terms = set()
    try:
        for line in pathlib.Path(path).read_text(errors="replace").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                terms.add(normalise(line))
                terms.update(w for w in normalise(line).split() if len(w) >= 3)
    except OSError:
        pass
    return terms


def exempt(kind, text, own_app):
    """True for what looks personal but is not: the loopback address anywhere, and (on our own app's screens) a sample code such as ABCD-EFGH or XXXX-XXXX."""
    if kind == "ip" and LOOPBACK.match(text):
        return True
    return own_app and kind in ("device-code", "code") and bool(PLACEHOLDER_CODE.match(text))


def url_tail(token):
    """Where in a URL-like token the blur starts: after the host (and port), so the domain stays; 0 when the token has no host (a bare 'code=abc')."""
    found = URL_HOST.match(token)
    return found.end() if found else 0


def greeting_span(line, match):
    """The character span to blur after a greeting: for 'signed in as' the rest of the line; for hi/hello/welcome the one or two capitalised words (a name)."""
    if match.re is SIGNED_IN_AS:
        return match.start("rest"), match.end("rest")
    taken = []
    for word, (a, b) in zip(line["words"], line["spans"]):
        if a < match.start("rest"):
            continue
        if len(taken) == 2 or not word["text"].strip(",.!:;")[:1].isupper():
            break
        taken.append((a, b))
        if word["text"][-1:] in ",.!:;":
            break
    return (taken[0][0], taken[-1][1]) if taken else None


def detect_text(lines, terms=(), own_app=False):
    """[{"kind", "box"}] of the personal details in OCR lines, one tight box per detail (the words that carry it, never the whole line): emails (with the
    name line above and a square for the avatar to the left), codes, URL paths and secrets (not the domain), IPv4 addresses, phone numbers, long opaque
    strings, the owner's terms, and what follows 'signed in as' (or a name after hello). `own_app`: the picture is one of our own app's screens, whose sample
    codes are not details (see `exempt`). Boxes are padded by the caller."""
    found = []

    def add(kind, line, start, end):
        box = span_box(line, start, end)
        if box:
            found.append({"kind": kind, "box": box})
        return box

    for line in lines:
        text = line["text"]
        for match in EMAIL.finditer(text):
            box = add("email", line, match.start(), match.end())
            if box:
                found.extend(account_card(lines, line, box))
        for pattern, kind in ((IPV4, "ip"), (DEVICE_CODE, "device-code"), (DIGIT_CODE, "code"), (PHONE, "phone"), (tl.OPAQUE, "opaque")):
            for match in pattern.finditer(text):
                if not exempt(kind, match.group(0), own_app):
                    add(kind, line, match.start(), match.end())
        for match in URL_SECRET.finditer(text):
            token = match.group(0)
            if "/" in token or "://" in token or "." in token:
                start = match.start() + url_tail(token)
                if start < match.end():
                    add("url", line, start, match.end())
        for match in HOST_PATH.finditer(text):
            add("url", line, match.start("path"), match.end("path"))
        for pattern in (SIGNED_IN_AS, HELLO):
            greeting = pattern.search(text)
            span = greeting_span(line, greeting) if greeting else None
            if span:
                add("greeting", line, span[0], span[1])
        if terms:
            for word, (a, b) in zip(line["words"], line["spans"]):
                token = normalise(re.sub(r"[^\w]", "", word["text"]))
                if token and any(token == term or (len(term) >= 4 and token.startswith(term)) for term in terms):
                    add("name", line, a, b)
    return found


def account_card(lines, line, box):
    """Around an email: the line right above it when short (the account's name) and a square for the avatar to the left of the text block, as tall as the
    block, centred on it and one third of its width away from the text."""
    height = max(1, box[3] - box[1])
    out = []
    top, left = box[1], box[0]
    for other in lines:
        if other is line:
            continue
        gap = box[1] - other["box"][3]  # from the email's own box: a photo read as a symbol can make the whole line's box taller
        if -0.2 * height <= gap <= 1.2 * height and other["box"][0] < box[2] and other["box"][2] > left - height and len(other["text"]) <= 48:
            out.append({"kind": "name", "box": list(other["box"])})
            top, left = min(top, other["box"][1]), min(left, other["box"][0])
    side = int(max(1.25 * (box[3] - top), 1.6 * height))
    right = left - int(0.35 * side)
    if right - side >= 0:  # room for an avatar at the left of the text block
        middle = (top + box[3]) // 2
        out.append({"kind": "avatar", "box": [right - side, middle - side // 2, right, middle - side // 2 + side]})
    return out


def pad_box(box, size, fx=PAD_TEXT[0], fy=PAD_TEXT[1]):
    width, height = size
    h = max(1, box[3] - box[1])
    return [max(0, int(box[0] - fx * h)), max(0, int(box[1] - fy * h)), min(width, int(box[2] + fx * h)), min(height, int(box[3] + fy * h))]


def clamp_box(box, size):
    x1, y1, x2, y2 = (int(round(v)) for v in box)
    return [max(0, min(x1, x2)), max(0, min(y1, y2)), min(size[0], max(x1, x2)), min(size[1], max(y1, y2))]


def joined(a, b, gap):
    """Two boxes are one blur when one lies mostly inside the other, or they sit on the same text row and touch (within `gap` pixels): neighbouring words
    of one detail. Two lines of text one above the other stay two boxes (a merged box would cover the empty space beside the shorter line)."""
    ix, iy = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    if ix > 0 and iy > 0 and ix * iy >= 0.5 * min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])):
        return True
    return iy >= 0.5 * min(a[3] - a[1], b[3] - b[1]) and ix >= -gap


def merge_boxes(regions, gap=6):
    """Boxes that are `joined` become one (the kinds are joined), until nothing joins any more."""
    merged = [{"box": list(r["box"]), "kinds": [r["kind"]]} for r in sorted(regions, key=lambda r: (r["box"][1], r["box"][0]))]
    again = True
    while again:
        again = False
        for i, one in enumerate(merged):
            for j in range(i + 1, len(merged)):
                two = merged[j]
                if joined(one["box"], two["box"], gap):
                    a, b = one["box"], two["box"]
                    one["box"] = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
                    one["kinds"] = sorted(set(one["kinds"]) | set(two["kinds"]))
                    del merged[j]
                    again = True
                    break
            if again:
                break
    return merged


def shade_open(lines):
    """True when the picture shows the quick-settings tiles of an expanded notification shade: at least three of their labels."""
    text = " ".join(line["text"] for line in lines).lower()
    return sum(1 for label in SHADE_WORDS if label in text) >= 3


def keyboard_top(image, size, env):
    """The y of the top edge of the on-screen keyboard, or None: the keyboard is a band of one colour along the picture's left edge (x = 3) from the bottom up;
    the run stops where the colour changes (the page above it). None when the band is under 15% of the height or never ends within KEYBOARD_MAX_FRACTION
    (a page of the same colour above it: the edge cannot be told)."""
    width, height = size
    done = subprocess.run([tool("ffmpeg", "FFMPEG_BIN", env), "-v", "error", "-i", str(image), "-vf", f"crop=1:{height}:3:0,format=rgb24", "-f", "rawvideo", "-"],
                          capture_output=True, env=env)
    data = done.stdout
    if done.returncode != 0 or len(data) != 3 * height:
        return None
    y = height - 8
    ref = data[3 * y:3 * y + 3]
    limit = int(height * (1 - KEYBOARD_MAX_FRACTION))
    while y > limit and all(abs(data[3 * (y - 1) + c] - ref[c]) <= 10 for c in range(3)):
        y -= 1
    return y if y > limit and height - y >= 0.15 * height else None


def is_own_app(sample):
    package = (sample or {}).get("package") or app_package(sample) or ""
    return package.startswith(OWN_PACKAGE)


def geometry_regions(size, sample, shade_is_open=False, keyboard_edge=None):
    """Regions that need no OCR: the keyboard's suggestion strip while the keyboard is up (a clipboard chip may show a pasted code; the keys and the rest of
    the keyboard are not details), the whole screen when the notification shade is open (seen in the picture, `shade_is_open`). The status bar is never
    blurred. `keyboard_edge` is the keyboard's top (see keyboard_top); None puts a taller strip at KEYBOARD_FALLBACK_TOP. [{"kind", "box"}]."""
    width, height = size
    if shade_is_open:
        return [{"kind": "shade", "box": [0, 0, width, height]}]
    if sample and sample.get("ime"):
        top, tall = (keyboard_edge, 1) if keyboard_edge is not None else (int(height * KEYBOARD_FALLBACK_TOP), 2)
        return [{"kind": "keyboard-strip", "box": [0, top, width, min(height, top + int(tall * height * KEYBOARD_STRIP_FRACTION))]}]
    return []


def is_pairing(sample, lines):
    """A pairing screen shows a live pairing code or a QR: withheld (no blurred copy), TESTING.md's rule for pairing offers."""
    activity = sample_activity(sample) or ""
    if re.search(r"Pair|Scan", activity):
        return True
    text = " ".join(l["text"] for l in lines).lower()
    return bool(re.search(r"pairing code|scan (?:this|the) (?:qr|code)|pair (?:a|this) phone", text))


def title_agent(lines, size):
    """A harness named in the picture's own title ('sign in to Pi'): a GUESS for a picture taken when no sign-in was running, else None."""
    for line in lines[:12]:
        found = re.search(r"(?i)sign(?:ed)?[ -]?in (?:to|with|for)\s+(.+)", line["text"])
        if found:
            target = normalise(found.group(1))
            for harness, words in HARNESS_WORDS.items():
                if any(re.search(rf"\b{re.escape(w)}\b", target) for w in words):
                    return harness
    return None


# --- OCR and blur: the tools -------------------------------------------------------------------------------------------------------

def ocr(image, env):
    """The words tesseract reads in `image`. [] when tesseract is missing (the caller says so on the sheet)."""
    binary = env.get("TESSERACT_BIN") or shutil.which("tesseract", path=env.get("PATH"))
    if not binary:
        raise FileNotFoundError("tesseract not found on PATH (set TESSERACT_BIN)")
    done = subprocess.run([binary, str(image), "stdout", "--psm", "11", "tsv"], capture_output=True, text=True, errors="replace",
                          env={**env, "OMP_THREAD_LIMIT": "1"})
    return parse_tsv(done.stdout)


def cell_size(width, height):
    return max(CELL_MIN, min(CELL_MAX, int(CELL_FRACTION * min(width, height))))


def blur_filter(boxes):
    """An ffmpeg filter_complex that pixelates each box and nothing else: the box is cropped, scaled down to a grid of cells (area average, so every cell is the
    mean colour of its square) and scaled back up without smoothing. A cell is 45% of the box's short side (10 to 40 pixels): a line of text 40 pixels tall
    ends up as two rows of cells, each wider than a letter, so no glyph survives, while the colours and the shape of the thing stay (an avatar is a few coloured
    blocks, a chip is a lighter block). A gaussian blur was not chosen: it keeps every stroke's position, so a small one stays readable and a large one can be
    partly undone by deconvolution; averaging into big cells throws that information away. With no box it only converts the picture (and so drops its metadata)."""
    count = len(boxes)
    if not count:
        return "[0:v]format=rgb24[out]", "out"
    parts = [f"[0:v]format=rgb24,split={count + 1}[base]" + "".join(f"[c{i}]" for i in range(count))]
    last = "base"
    for i, (x1, y1, x2, y2) in enumerate(boxes):
        w, h = x2 - x1, y2 - y1
        cell = cell_size(w, h)
        parts.append(f"[c{i}]crop={w}:{h}:{x1}:{y1},scale={-(-w // cell)}:{-(-h // cell)}:flags=area,scale={w}:{h}:flags=neighbor[p{i}]")
        parts.append(f"[{last}][p{i}]overlay={x1}:{y1}:format=rgb[o{i}]")  # rgb, not the default yuv420: the pixels outside the box must come out byte for byte
        last = f"o{i}"
    return ";".join(parts), last


def blur_image(src, dst, boxes, env):
    """Writes `dst`: `src` with every box pixelated (`blur_filter`) and every pixel outside the boxes unchanged; always re-encoded by ffmpeg, without metadata."""
    graph, last = blur_filter(boxes)
    done = subprocess.run([tool("ffmpeg", "FFMPEG_BIN", env), "-y", "-v", "error", "-i", str(src), "-filter_complex", graph, "-map", f"[{last}]",
                           "-map_metadata", "-1", "-frames:v", "1", str(dst)], capture_output=True, text=True, errors="replace", env=env)
    if done.returncode != 0 or not pathlib.Path(dst).is_file():
        raise RuntimeError("ffmpeg could not blur: " + (done.stderr.strip().splitlines() or ["no message"])[-1][:160])


def protect(original, blurred, sample, terms, env, ocr_words=None, manual=(), boxes=None):
    """Finds the personal details of one picture and writes `blurred` (each box pixelated, the rest untouched). `manual` are boxes the owner added by hand
    (`review-shots mask`) to what is found; `boxes`, when given, REPLACE what is found (the owner's final list from the sheet, `review-shots apply`): exactly
    those boxes, not merged. Returns {"regions": [{"kinds", "box"}], "flags": [...], "ocr_words": n}.
    flags: withheld (a pairing screen: no blurred copy), retake (the shade is open), leak? (the second OCR pass still reads a detail in the result),
    no-text (the OCR read nothing: a blank or secure window?), no-ocr (tesseract is missing: only the keyboard strip was blurred), manual-mask, owner-boxes."""
    size = rs.png_size(pathlib.Path(original).read_bytes()[:64])
    if size is None:
        raise ValueError("not a PNG")
    flags = []
    try:
        words = ocr_words if ocr_words is not None else ocr(original, env)
    except FileNotFoundError:
        words = []
        flags.append("no-ocr")
    lines = group_lines(words)
    if is_pairing(sample, lines):
        return {"regions": [], "flags": ["withheld"], "ocr_words": len(words)}
    opened = shade_open(lines)  # the notification shade holds the focus window even when it is closed on some builds (seen on the emulator): look at the picture
    own_app = is_own_app(sample)
    if opened:
        flags.append("retake")
    edge = keyboard_top(original, size, env) if (sample and sample.get("ime") and not opened) else None
    regions = geometry_regions(size, sample, opened, edge)
    # Nothing found below the keyboard's strip is dropped: the strip's edge may be a guess (see geometry_regions), and a detail read there is blurred.
    band = size[1] * STATUS_BAR_FRACTION

    def findings(found_lines):
        """The details in OCR lines as padded boxes, without those wholly in the status bar (the clock)."""
        out = []
        for r in detect_text(found_lines, terms, own_app):
            box = pad_box(r["box"], size, *PAD.get(r["kind"], PAD_TEXT))
            if box[3] > band:
                out.append({"kind": r["kind"], "box": box})
        return out

    if boxes is not None:
        flags.append("owner-boxes")
        merged = [{"kinds": ["manual"], "box": clamp_box(b, size)} for b in boxes]
    else:
        if not opened:
            regions += findings(lines)
        for box in manual:
            regions.append({"kind": "manual", "box": clamp_box(box, size)})
        if manual:
            flags.append("manual-mask")
        merged = merge_boxes(regions)
    merged = [m for m in merged if m["box"][2] > m["box"][0] and m["box"][3] > m["box"][1]]
    if not words and "no-ocr" not in flags:
        flags.append("no-text")
    blur_image(original, blurred, [m["box"] for m in merged], env)
    if "no-ocr" not in flags and not opened:
        def missed():
            """Details the second OCR pass still reads in the result, wherever they are: a recognised original detail that survives is a leak whatever its
            centre (a mosaic cell can span a large glyph, and a word can be only partly covered), so none is excused for lying inside a box."""
            return findings(group_lines(ocr(blurred, env)))
        extra = missed()
        if extra and boxes is None:  # the first pass missed them (the layout the OCR sees changes once the mosaic is in): add their boxes, blur again, look again
            regions += extra
            merged = merge_boxes(regions)
            blur_image(original, blurred, [m["box"] for m in merged], env)
            extra = missed()
        if extra:
            flags.append("leak?")
    return {"regions": merged, "flags": flags, "ocr_words": len(words)}


# --- the run ---------------------------------------------------------------------------------------------------------------------------

SCREENSHOT_STAMP = re.compile(r"Screenshot_(\d{8})-(\d{6})")


def key_times(capture, session):
    """{file name: workstation epoch} of the screenshots he took with the phone's keys: session.json's screenshot_times (the device's mtime moved onto
    the workstation's clock by the measured offset); for an older capture, the time in the file name (the workstation's local zone)."""
    folder = capture / "screenshots"
    names = sorted(p.name for p in folder.glob("*.png")) if folder.is_dir() else []
    recorded = session.get("screenshot_times") if isinstance(session.get("screenshot_times"), dict) else {}
    offsets = (session.get("debug_log") or {}).get("clock_offsets") or {}
    shift = ((offsets.get(session.get("device") or "phone") or {}).get("offset_s")) or 0.0
    out = {}
    for name in names:
        if isinstance(recorded.get(name), (int, float)):
            out[name] = float(recorded[name]) + shift
            continue
        found = SCREENSHOT_STAMP.match(name)
        if found:
            try:
                out[name] = datetime.datetime.strptime(found.group(1) + found.group(2), "%Y%m%d%H%M%S").timestamp()
            except ValueError:
                pass
    return out


def utc_text(epoch):
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%H:%M:%S")


def video_frame(video, seconds, dst, env):
    done = subprocess.run([tool("ffmpeg", "FFMPEG_BIN", env), "-y", "-v", "error", "-ss", f"{max(0.0, seconds):.3f}", "-i", str(video), "-frames:v", "1", str(dst)],
                          capture_output=True, text=True, errors="replace", env=env)
    return done.returncode == 0 and pathlib.Path(dst).is_file() and pathlib.Path(dst).stat().st_size > 0


def ring_attempts(folder):
    """[(t0, t1)] of the successful screencap attempts in shots/ring/ring.jsonl (duplicates included: a skipped duplicate still proves the screen was
    looked at)."""
    return [(r["t0"], r["t1"]) for r in read_jsonl(pathlib.Path(folder) / rs.RING_LOG) if r.get("ok") and isinstance(r.get("t0"), (int, float))]


def choose_image(capture, request, ring, picks, anchor, env, dest, attempts=None):
    """Writes `dest` (the picture's first file, moved to its private original by process) for one request. Returns (source, frame epoch, candidate epochs, flags): source key|ring|live|video|None.
    A ring frame is the last one saved at or before the start of the ask; flag `ring-gap` when no screencap attempt succeeded in the 3 s before it (the
    frame may be stale, not proof of what was on the screen)."""
    flags = []
    t = request["t"]
    if request["key_file"]:
        shutil.copyfile(capture / "screenshots" / request["key_file"], dest)
        return "key", t, [], flags
    if ring:
        index = pick_ring_frame(ring, t)
        wanted = picks.get(request["id"])
        if wanted is not None:
            index = next((i for i, (epoch, _) in enumerate(ring) if int(round(epoch * 1000)) == wanted), index)
        if index is not None:
            shutil.copyfile(ring[index][1], dest)
            if attempts is not None and not any(t - 3.0 <= t1 <= t + FRAME_SLACK_S + 1.0 for _, t1 in attempts):
                flags.append("ring-gap")
            return "ring", ring[index][0], [int(round(ring[i][0] * 1000)) for i in candidates(ring, index, t)], flags
    for spare in request["spares"]:
        path = capture / rs.SHOTS_DIR / spare / "original.png"
        if path.is_file():
            shutil.copyfile(path, dest)
            request["spare_used"] = spare
            return "live", t, [], flags + ["after-the-ask"]
    video = capture / "screen.mkv"
    if video.is_file() and video_frame(video, t - anchor, dest, env):
        return "video", t, [], flags + ["low-res"]
    return None, t, [], flags + ["no-image"]


def private_original_path(shot_dir, sha):
    """Where a shot's full original lives: shots/<id>/private/original-<sha16>.png, a path no earlier sheet referenced (they pointed at shots/<id>/original.png)."""
    return pathlib.Path(shot_dir) / "private" / f"original-{sha[:16]}.png"


def shot_original(shot_dir, record):
    """The private original of a shot record (its original_sha256), or None when the record has none or the file is not there."""
    sha = (record or {}).get("original_sha256")
    path = private_original_path(shot_dir, sha) if sha else None
    return path if path and path.is_file() else None


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_json_file(path, default):
    try:
        return json.loads(pathlib.Path(path).read_text())
    except (OSError, ValueError):
        return default


def process(capture, env=None, terms_path=None, say=None, anchor=None):
    """Everything after the capture: requests, pictures, mapping, blur, SHOTS.md and shots-sheet.html. Returns (exit code, summary line). Originals of the
    capture (screenshots/, shots/ring/, shots/V*) are only read, and never deleted here (that is `cleanup`, after his answer); shots/S*/ are rebuilt
    each time; picks.json, masks.json, boxes.json (his final box lists, used while the picture is the one they were drawn on) and decisions.json are never overwritten."""
    env = dict(os.environ if env is None else env)
    say = say or (lambda text: print(f"review-shots: {text}", file=sys.stderr))
    capture = pathlib.Path(capture).resolve()
    try:
        session = json.loads((capture / "session.json").read_text())
        anchor = float(session["anchor_epoch"]) if anchor is None else float(anchor)
    except (OSError, ValueError, KeyError, TypeError):
        say(f"{capture} is not a capture directory (session.json with an anchor_epoch is needed)")
        return 2, None
    try:
        tool("ffmpeg", "FFMPEG_BIN", env)
    except FileNotFoundError as why:
        say(str(why))
        return 4, None
    refusal = legacy_approvals(capture)
    if refusal:
        say(refusal)
        return 2, None
    folder = capture / rs.SHOTS_DIR
    folder.mkdir(exist_ok=True)
    phrases = read_jsonl(capture / "transcript.jsonl")
    hits = read_jsonl(folder / rs.LIVE_HITS)
    requests = merge_requests(transcript_requests(phrases, anchor) + bookmark_requests(hits) + key_requests(key_times(capture, session)))
    for number, request in enumerate(requests, 1):
        request["id"] = f"S{number:02d}"
    ring = ring_frames(folder / rs.RING_DIR)
    attempts = ring_attempts(folder / rs.RING_DIR) if (folder / rs.RING_DIR / rs.RING_LOG).is_file() else None
    focus = sorted(read_jsonl(folder / rs.RING_DIR / "focus.jsonl"), key=lambda r: r.get("t", 0))
    picks = read_json_file(folder / "picks.json", {})
    masks = read_json_file(folder / "masks.json", {})
    owner_boxes = read_json_file(folder / "boxes.json", {})
    sessions = login_sessions(tl.read_events(capture / "debug-events.jsonl"))
    terms_path = terms_path or default_terms(capture)
    terms = load_terms(terms_path)
    bound = float(session.get("anchor_error_bound_s") or 2.0)

    prepared = []
    for request in requests:
        out = folder / request["id"]
        out.mkdir(mode=0o700, exist_ok=True)
        for old in out.iterdir():  # derived files only; an earlier page's original.png is handled below, never deleted unless it is the same picture
            if old.name != "original.png":
                shutil.rmtree(old) if old.is_dir() else old.unlink()
        incoming = out / "incoming.png"
        source, epoch, cands, flags = choose_image(capture, request, ring, picks, anchor, env, incoming, attempts)
        original = None
        if source:
            os.chmod(incoming, 0o600)
            original = private_original_path(out, sha256_file(incoming))  # a path no earlier page referenced
            original.parent.mkdir(mode=0o700, exist_ok=True)
            os.replace(incoming, original)
            legacy = out / "original.png"
            if legacy.is_file() and legacy.read_bytes() == original.read_bytes():
                legacy.unlink()
        prepared.append((request, out, source, epoch, cands, flags, original))

    def work(item):
        request, out, source, epoch, cands, flags, original = item
        if source is None:
            return {"regions": [], "flags": []}, None
        sample = focus_at(focus, request["t"]) if focus else None  # the context at the ask: an unchanged screen keeps its old file
        final = owner_boxes.get(request["id"])  # his own list from the sheet (`apply`): used only while the picture is the one it was drawn on
        use = final["boxes"] if final and final.get("original_sha256") == sha256_file(original) else None
        return protect(original, out / "blurred.png", sample, terms, env, manual=masks.get(request["id"], ()), boxes=use), sample

    with concurrent.futures.ThreadPoolExecutor(OCR_WORKERS) as pool:
        results = list(pool.map(lambda item: _safe(work, item), prepared))

    per_agent, shots, failures = {}, [], []
    for (request, out, source, epoch, cands, flags, original), result in zip(prepared, results):
        if isinstance(result, Exception):
            failures.append(f"{request['id']}: {result}")
            outcome, sample = {"regions": [], "flags": ["failed"]}, None
        else:
            outcome, sample = result
        extra = []
        if sample is not None and abs(request["t"] - sample["t"]) > STALE_FOCUS_S:
            extra.append("stale-focus")
        if source in ("ring", "live") and sample is None and focus:
            extra.append("no-focus")
        mapped = map_shot(request["t"], sample, sessions, None)  # the time of the ask, not of the (deduplicated) picture's first save
        if mapped["agent"] == "unknown" and mapped["agent_source"] == "no sign-in was running" and original:
            try:
                guess = title_agent(group_lines(ocr(original, env)), None)
            except FileNotFoundError:
                guess = None
            if guess:
                mapped = map_shot(request["t"], sample, sessions, guess)
        order = per_agent[mapped["agent"]] = per_agent.get(mapped["agent"], 0) + 1
        size = rs.png_size(original.read_bytes()[:64]) if original else None
        original_sha = sha256_file(original) if original else None
        shot_flags = sorted(set(flags + outcome["flags"] + extra))
        display = None
        if original_sha and not {"withheld", "failed"} & set(shot_flags):  # the page never points at the private original: a name by the picture's hash, never reused for another frame
            display = f"display-{original_sha[:16]}.png"
            shutil.copyfile(original, out / display)
            os.chmod(out / display, 0o600)
        blurred = out / "blurred.png"
        record = {"id": request["id"], "t_utc": utc_text(request["t"]), "t_epoch": round(request["t"], 3), "time_from": request["time_from"],
                  "time_bound_s": START_BOUND_S if request["time_from"] == "live" else (0.5 if request["time_from"] == "key" else bound),
                  "asked_by": request["sources"], "said": request["said"], "image_source": source, "frame_epoch": round(epoch, 3),
                  "image": {"width": size[0], "height": size[1]} if size else None, "agent": mapped["agent"], "agent_source": mapped["agent_source"],
                  "place": mapped["place"], "state": mapped["state"], "order": order,
                  "step": step_name(order, mapped, sample_activity(sample)), "confidence": mapped["confidence"],
                  "foreground": {k: (sample or {}).get(k) for k in ("package", "activity", "ime")} if sample else None,
                  "flags": shot_flags, "regions": outcome["regions"], "candidates_ms": cands,
                  "spare": request.get("spare_used"), "blurred": "blurred.png" if blurred.is_file() else None,
                  "blurred_sha256": sha256_file(blurred) if blurred.is_file() else None, "original_sha256": original_sha,
                  "bound_sha256": bound_fingerprint(original_sha, sha256_file(blurred)) if original_sha and blurred.is_file() else None, "display": display}
        write_json(out / "shot.json", record)
        shots.append(record)

    if not terms_path or not pathlib.Path(terms_path).is_file():
        say(f"no names file ({terms_path}): names are found only next to an email address; put his names, one per line, in that file")
    write_json(folder / "active.json", [s["id"] for s in shots])  # the shots of THIS run: an older derived shots/S*/ (a request a corrected transcript no longer has) is not one
    write_pages(capture, shots, bound)
    for failure in failures:
        say("could not process " + failure)
    flagged = sum(1 for s in shots if set(s["flags"]) & ATTENTION)
    line = (f"review-shots: {capture.name}: {len(shots)} shot(s) ({', '.join(f'{n} {k}' for k, n in sorted(count_by(shots, 'image_source').items()))}), "
            f"{flagged} flagged; open {capture / 'shots-sheet.html'}")
    return (1 if failures else 0), line


def _safe(work, item):
    try:
        return work(item)
    except Exception as why:  # one bad picture must not stop the others
        return why


def count_by(shots, key):
    counts = {}
    for shot in shots:
        label = shot[key] or "none"
        counts[label] = counts.get(label, 0) + 1
    return counts


def default_terms(capture):
    """private-artifacts/voice-shots/pii-terms.txt next to the owner-review directory (the capture lives in private-artifacts/owner-review/<run>)."""
    return os.environ.get("REVIEW_SHOTS_TERMS") or str(capture.parent.parent / "voice-shots" / "pii-terms.txt")


def mask(capture, shot_id, boxes, env=None):
    """Adds hand-drawn boxes (x1,y1,x2,y2 in the picture's own pixels) to a shot (shots/masks.json), then processes again. Returns (code, line)."""
    capture = pathlib.Path(capture).resolve()
    folder = capture / rs.SHOTS_DIR
    if not (folder / shot_id / "shot.json").is_file():
        return 1, f"{shot_id}: no such shot"
    try:
        parsed = [[int(v) for v in box.split(",")] for box in boxes]
        if any(len(b) != 4 for b in parsed):
            raise ValueError
    except ValueError:
        return 2, "a box is x1,y1,x2,y2 in pixels of the full-resolution picture, for example 120,300,900,380"
    masks = read_json_file(folder / "masks.json", {})
    masks[shot_id] = masks.get(shot_id, []) + parsed
    write_json(folder / "masks.json", masks)
    kept = read_json_file(folder / "boxes.json", {})
    original = shot_original(folder / shot_id, read_json_file(folder / shot_id / "shot.json", {}))
    owned = kept.get(shot_id)
    note = ""
    if isinstance(owned, dict) and original and owned.get("original_sha256") == sha256_file(original):
        # his own list from the sheet replaces what is found, and masks.json is not replayed over it (he may have removed those boxes on purpose): the new box joins HIS list
        owned["boxes"] = list(owned.get("boxes") or []) + parsed
        write_json(folder / "boxes.json", kept)
        note = " (added to the box list he set on the sheet)"
    code, line = process(capture, env=env)
    return code, f"{shot_id}: {len(masks[shot_id])} hand-drawn box(es){note}; " + (line or "")


def unanswered(capture, shots):
    """Ids of the shots without a successful answer: the latest decision for the id must have been applied (an `ok` that approve() refused is not an
    answer) and an `ok` must still match the picture on disk."""
    latest = {}
    for decision in read_json_file(pathlib.Path(capture) / "decisions.json", []):
        latest[decision.get("id")] = decision
    out = []
    for shot in shots:
        decision = latest.get(shot["id"])
        picture = pathlib.Path(capture) / rs.SHOTS_DIR / shot["id"] / "blurred.png"
        on_disk = sha256_file(picture) if picture.is_file() else None
        if not decision or not decision.get("applied") or decision.get("decision") == "reblur" or (decision.get("decision") == "ok" and (
                on_disk is None or decision.get("sha256") != on_disk or on_disk != shot.get("blurred_sha256"))):  # a reblur made a new picture: he looks again
            out.append(shot["id"])
    return out


def approved_files(capture, shot_id, to):
    """The approved pictures of this run's shot, from every manifest.json this tool can find: the default approved/ tree, `to`, and the destinations recorded in the
    capture's approved-to.json (honoured only while it names this capture's resolved path, so a copy of the directory inherits nothing). Read-only: nothing
    here, or anywhere in this tool, deletes an approved picture. A manifest entry naming this capture's directory name and shot counts, also an older one."""
    capture = pathlib.Path(capture).resolve()
    roots = [capture.parent.parent / "voice-shots" / "approved", pathlib.Path(to)]
    recorded = read_json_file(capture / "approved-to.json", {})
    if isinstance(recorded, dict) and recorded.get("capture") == str(capture):
        roots += [pathlib.Path(p) for p in recorded.get("to", []) if isinstance(p, str)]
    seen, found = set(), []
    for root in roots:
        if root.resolve() in seen:
            continue
        seen.add(root.resolve())
        manifest = read_json_file(root / "manifest.json", [])
        for entry in manifest if isinstance(manifest, list) else []:
            if isinstance(entry, dict) and entry.get("run") == capture.name and entry.get("shot") == shot_id and isinstance(entry.get("file"), str):
                found.append(root / entry["file"])
    return found


def remember_destination(capture, to):
    """Notes where this capture's pictures were approved to (approved-to.json, bound to the capture's resolved path), so a later refusal can find it."""
    capture = pathlib.Path(capture).resolve()
    recorded = read_json_file(capture / "approved-to.json", {})
    known = recorded.get("to", []) if isinstance(recorded, dict) and recorded.get("capture") == str(capture) else []
    here = str(pathlib.Path(to).resolve())
    if here not in known:
        write_json(capture / "approved-to.json", {"capture": str(capture), "to": known + [here]})


def legacy_approvals(capture):
    """A refusal line when the capture holds approvals.json (the earlier destination format, no longer read), else None."""
    if (pathlib.Path(capture) / "approvals.json").exists():
        return ("this capture has approvals.json, the earlier format of approved destinations, which this tool no longer reads: nothing was done. "
                "Check by hand where its pictures were approved to, then move approvals.json out of the capture directory")
    return None


def active_ids(capture):
    """The shot ids of the LAST `process` (shots/active.json), or None when the list is missing."""
    ids = read_json_file(pathlib.Path(capture) / rs.SHOTS_DIR / "active.json", None)
    return ids if isinstance(ids, list) else None


def video_advice(capture):
    """Lines for `cleanup --video`: this tool never deletes screen.mkv. It prints the command and what makes deleting it safe or not."""
    capture = pathlib.Path(capture)
    return [f"screen.mkv is NOT deleted: no command of this tool deletes it. If you decide to, run: rm {capture / 'screen.mkv'}",
            "safe only when: every item has frame.png and clip.mkv and every transcript phrase has phrases/NNNN.png (review-triage checks that), and you "
            "accepted every shot (no shot needs the low-resolution video fallback again)",
            "not safe when: you may still retake a shot, correct the transcript (request numbers S01, S02 … are reassigned from it, so an old decision can "
            "name another request) or reprocess: the video is the only recovery evidence"]


def cleanup(capture, ring=False, video=False, now=None):
    """After the owner's answer: deletes the ring frames and live spares no shot uses (`ring`; refuses until every shot has an accepted decision). `video` deletes
    nothing: screen.mkv is never deleted by this tool, it prints the manual command and when that is safe. Returns (exit code, lines)."""
    capture = pathlib.Path(capture).resolve()
    lines = []
    if ring:
        shots = active_shots(capture)
        if shots is None:
            return 3, ["not deleted: no list of this run's shots (shots/active.json): run `review-shots process` first"]
        undecided = unanswered(capture, shots)
        if undecided:
            return 3, [f"not deleted: no decision yet for {', '.join(undecided)} (answer the sheet, `review-shots approve`)"]
        removed = prune_unpicked(capture / rs.SHOTS_DIR, shots)
        lines.append(f"deleted {removed} ring frame(s) and spare(s) that no shot uses")
    if video:
        lines += video_advice(capture)
    return 0, lines or ["nothing asked: pass --ring and/or --video"]


def prune_unpicked(folder, shots):
    """Deletes the ring frames and live spares that no shot uses (they are scratch: his whole phone screen, once a second). Key-press screenshots stay
    (they are his). Returns the number of files removed."""
    keep = {round(s["frame_epoch"], 3) for s in shots if s["image_source"] == "ring"}
    removed = 0
    for epoch, path in ring_frames(folder / rs.RING_DIR):
        if round(epoch, 3) not in keep:
            path.unlink(missing_ok=True)
            removed += 1
    used = {s["spare"] for s in shots if s.get("spare")}
    for spare in folder.glob("V*"):
        if spare.is_dir() and spare.name not in used:
            shutil.rmtree(spare, ignore_errors=True)
            removed += 1
    return removed


STALE_FOCUS_S = 5.0  # a foreground sample older than this (before the picture) may describe another screen
ATTENTION = {"leak?", "withheld", "retake", "no-text", "no-ocr", "failed", "no-image", "ring-gap", "stale-focus", "no-focus"}

FLAG_TEXT = {
    "leak?": "the second text pass still reads something in the blurred picture: LOOK CLOSELY",
    "withheld": "a pairing screen: no blurred copy is made",
    "retake": "the notification shade was open: take it again",
    "no-text": "no text was read: a blank or secure window?",
    "no-ocr": "tesseract is missing: only the keyboard strip was blurred",
    "failed": "processing failed",
    "no-image": "no picture exists for this request",
    "low-res": "cut from the video (two thirds of the resolution)",
    "after-the-ask": "taken after he stopped speaking (no ring frame): the screen may have moved on",
    "ring-gap": "the ring had no good screencap in the 3 s before this picture: it may be stale",
    "stale-focus": "the foreground sample is old: the app or place named here may be wrong",
    "no-focus": "no foreground sample: the place is unknown",
    "manual-mask": "boxes drawn by hand were added",
    "owner-boxes": "the boxes are the ones he set on the sheet (review-shots apply), not mine",
}


def shots_md(name, shots, bound):
    out = [f"# Sign-in screenshots: {name}", "", "Private: `original.png` never leaves this directory, and `shots-sheet.html` shows the originals: it stays here too. Only `blurred.png` is a candidate to publish, and only after the owner approves it.", "",
           "Open `shots-sheet.html` to check them: each shot shows the original with my proposed boxes, and the proposed blur. Answer in one line: `S1 ok#<hash>; S2 retake: <why>; S3 drop; S4 reblur#<hash> boxes=x1,y1,x2,y2/...` "
           "(the sheet's Copy button writes it; `review-shots apply`, or `review-shots approve` when it has no reblur).", "",
           f"Times are estimates (a live bookmark +/-{START_BOUND_S:g} s, a key press +/-0.5 s, a transcript phrase +/-{bound:g} s: the clock anchor's bound). "
           "The ring looks once a second: a step shorter than that can be missing.", "",
           "| id | UTC | agent | step | picture | asked by | flags |", "|---|---|---|---|---|---|---|"]
    for shot in shots:
        out.append(f"| {shot['id']} | {shot['t_utc']} | {shot['agent']} ({shot['confidence']}) | {shot['step']} | {shot['image_source'] or 'none'} | "
                   f"{', '.join(shot['asked_by'])} | {', '.join(shot['flags']) or '-'} |")
    return "\n".join(out) + "\n"


SHEET_STYLE = """
body{font:15px system-ui;margin:1.5rem;max-width:1250px}
.private{background:#fde;border:1px solid #c58;padding:.4rem .6rem;border-radius:6px}
.shot{border:1px solid #bbb;border-radius:8px;padding:.6rem;margin:0 0 1.4rem}
h2{font-size:14px;margin:.1rem 0 .4rem}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:.8rem}.big .pair{grid-template-columns:1fr}
figure{margin:0}figcaption{font-size:12px;color:#555;margin-top:.2rem}
.stage{position:relative;line-height:0}
.stage img,.blur img{width:100%;height:auto;display:block;border:1px solid #ddd}
.stage svg{position:absolute;inset:0;width:100%;height:100%;touch-action:none;cursor:crosshair;user-select:none}
.box{fill:rgba(230,0,0,.07);stroke:#e00;stroke-width:2;vector-effect:non-scaling-stroke}
.box:hover{fill:rgba(230,0,0,.35)}
.k-avatar{stroke:#a3c;fill:rgba(160,50,200,.08)}.k-name,.k-greeting{stroke:#e80;fill:rgba(240,130,0,.08)}.k-url{stroke:#08c;fill:rgba(0,130,200,.08)}
.k-keyboard-strip{stroke:#080;fill:rgba(0,140,0,.08)}.k-manual{stroke:#05f;fill:rgba(0,80,255,.1)}
.drag{fill:rgba(0,80,255,.15);stroke:#05f;stroke-width:2;stroke-dasharray:6 3;vector-effect:non-scaling-stroke}
.edited{border-color:#05f;box-shadow:0 0 0 2px #cdf}
.flag{color:#a00;font-weight:600}.meta{font-size:12px;padding-left:1rem}.answer{color:#060}
.tools{margin:.4rem 0;font-size:13px}.tools button{margin-right:.3rem}.count{color:#555}
.checks label{display:block;font-size:13px}.none{padding:2rem;background:#eee}
.pick{margin-top:.3rem}.note{width:22rem}
#bar{position:sticky;bottom:0;background:#fff;border-top:2px solid #888;padding:.5rem 0}
#out{width:100%;height:4rem}#warn{color:#a60}
"""

SHEET_SCRIPT = r"""
const DATA = JSON.parse(document.getElementById('data').textContent);
const state = {};
const needed = 4;
const cardOf = id => document.querySelector('.shot[data-id="' + id + '"]');
const kindClass = kind => 'k-' + String(kind).replace(/[^a-z-]/g, '');
const pack = id => state[id].boxes.map(b => b.b);
const edited = id => JSON.stringify(pack(id)) !== state[id].base;
for (const id of Object.keys(DATA)) {
  const boxes = DATA[id].boxes.map(b => ({b: b.box.slice(), kinds: b.kinds.slice()}));
  state[id] = {boxes, undo: [], drag: null, start: JSON.stringify(boxes), base: JSON.stringify(boxes.map(b => b.b))};
}
function rect(cls, b, tip) {
  return '<rect class="' + cls + '" x="' + b[0] + '" y="' + b[1] + '" width="' + (b[2] - b[0]) + '" height="' + (b[3] - b[1]) + '">' + (tip ? '<title>' + tip + '</title>' : '') + '</rect>';
}
function draw(id) {
  const s = state[id], card = cardOf(id);
  let out = '';
  s.boxes.forEach(b => { out += rect('box ' + kindClass(b.kinds[0]), b.b, b.kinds.join(', ') + ': click to remove'); });
  if (s.drag) out += rect('drag', s.drag, '');
  card.querySelector('svg').innerHTML = out;
  card.querySelector('.count').textContent = s.boxes.length + (s.boxes.length === 1 ? ' box' : ' boxes') + (edited(id) ? ', changed from the proposal' : '');
  card.classList.toggle('edited', edited(id));
}
function change(id, fn) {
  const s = state[id];
  s.undo.push(JSON.stringify(s.boxes));
  fn(s);
  draw(id);
  const radio = cardOf(id).querySelector('input[type=radio][value^="reblur"]');
  if (radio && !radio.disabled) radio.checked = true;
  line();
}
function line() {
  const parts = [], open = [], unused = [];
  document.querySelectorAll('.shot').forEach(card => {
    const id = card.dataset.id, pick = card.querySelector('input[type=radio]:checked');
    if (!pick) return;
    let text = id + ' ' + pick.value;
    if (pick.value.startsWith('reblur')) {
      text += ' boxes=' + (state[id].boxes.length ? pack(id).map(b => b.join(',')).join('/') : 'none');
    } else if (state[id] && edited(id)) {
      unused.push(id);
    }
    if (pick.value.startsWith('ok')) {
      const ticked = card.querySelectorAll('.checks input:checked').length;
      if (ticked < needed || card.dataset.opened !== '1') { open.push(id); return; }
      const agent = card.querySelector('.agent');
      if (agent && agent.value) text += ' agent=' + agent.value;
    }
    const note = card.querySelector('.note').value.trim();
    if (note && (pick.value === 'retake' || pick.value === 'drop')) text += ': ' + note;
    parts.push(text);
  });
  const out = parts.join('; ');
  document.getElementById('out').value = out;
  const warn = [];
  if (open.length) warn.push('Not counted as ok yet (open the blurred picture and tick all four boxes): ' + open.join(', '));
  if (unused.length) warn.push('You changed boxes but did not choose reblur, so the change is not sent: ' + unused.join(', '));
  document.getElementById('warn').textContent = warn.join('. ');
  return out;
}
document.querySelectorAll('.shot svg').forEach(svg => {
  const id = svg.closest('.shot').dataset.id, d = DATA[id];
  let start = null;
  const at = e => { const r = svg.getBoundingClientRect(); return [Math.max(0, Math.min(d.w, Math.round((e.clientX - r.left) * d.w / r.width))), Math.max(0, Math.min(d.h, Math.round((e.clientY - r.top) * d.h / r.height)))]; };
  const span = (a, b) => [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[0], b[0]), Math.max(a[1], b[1])];
  svg.addEventListener('pointerdown', e => {
    if (e.button !== 0) return;
    start = {p: at(e), x: e.clientX, y: e.clientY, drag: false};
    svg.setPointerCapture(e.pointerId);
    e.preventDefault();
  });
  svg.addEventListener('pointermove', e => {
    if (!start) return;
    if (!start.drag && Math.hypot(e.clientX - start.x, e.clientY - start.y) > 6) start.drag = true;
    if (start.drag) { state[id].drag = span(start.p, at(e)); draw(id); }
  });
  svg.addEventListener('pointerup', e => {
    if (!start) return;
    const s = state[id], was = start, end = at(e);
    start = null;
    s.drag = null;
    if (was.drag) {
      const b = span(was.p, end);
      if (b[2] - b[0] >= 8 && b[3] - b[1] >= 8) change(id, t => t.boxes.push({b, kinds: ['manual']})); else draw(id);
      return;
    }
    let best = -1, area = Infinity;
    s.boxes.forEach((box, i) => {
      const [x1, y1, x2, y2] = box.b, size = (x2 - x1) * (y2 - y1);
      if (end[0] >= x1 && end[0] <= x2 && end[1] >= y1 && end[1] <= y2 && size < area) { best = i; area = size; }
    });
    if (best >= 0) change(id, t => t.boxes.splice(best, 1));
  });
  svg.addEventListener('pointercancel', () => { start = null; state[id].drag = null; draw(id); });
  draw(id);
});
document.addEventListener('click', e => {
  const button = e.target.closest('button[data-act]');
  if (!button) return;
  const card = button.closest('.shot'), id = card.dataset.id, s = state[id];
  if (button.dataset.act === 'undo' && s.undo.length) { s.boxes = JSON.parse(s.undo.pop()); draw(id); line(); }
  if (button.dataset.act === 'reset') change(id, t => { t.boxes = JSON.parse(t.start); });
  if (button.dataset.act === 'big') card.classList.toggle('big');
});
document.addEventListener('change', line);
document.querySelectorAll('.shot a').forEach(a => a.addEventListener('click', () => { a.closest('.shot').dataset.opened = '1'; line(); }));
document.getElementById('copy').addEventListener('click', () => { const t = line(); if (navigator.clipboard) navigator.clipboard.writeText(t).catch(() => {}); document.getElementById('out').select(); });
line();
"""


def latest_decisions(capture):
    """{shot id: the latest decision record} from decisions.json."""
    latest = {}
    for decision in read_json_file(pathlib.Path(capture) / "decisions.json", []):
        latest[decision.get("id")] = decision
    return latest


def sheet_html(name, shots, answers=None):
    """The one page per capture, `shots-sheet.html`, for the owner's check: for each shot the ORIGINAL with my proposed boxes drawn over it (click a box to
    remove it, drag to add one, undo) beside the proposed blurred picture, and a decision (ok, retake, drop, reblur). It names the pictures by relative
    path (shots/S01/original.png), so it works only in the capture directory, which is private; nothing is loaded from a network and no text read from a
    screen is in it: the boxes' kinds and positions only. `answers`: {shot id: the latest decision record}, shown under the shot."""
    answers = answers or {}
    cards, data = [], {}
    for shot in shots:
        sid = shot["id"]
        flags = "".join(f'<li class="flag">{html.escape(FLAG_TEXT.get(f, f))}</li>' for f in shot["flags"])
        image = shot.get("image")
        withheld = "withheld" in shot["flags"]
        shown = None if withheld else shot["blurred"] and f'shots/{sid}/{shot["blurred"]}'
        if withheld:  # a pairing screen: its live offer must never be drawn on the page, not even from the private original
            left = right = '<div class="none">withheld: this screen held a pairing offer, so no picture of it is shown. Retake it or drop it.</div>'
        else:
            display = shot.get("display")  # a copy of the original named by its own hash, made only for a frame that passed the withholding checks
            if image and display:
                data[sid] = {"w": image["width"], "h": image["height"], "boxes": [{"box": r["box"], "kinds": r["kinds"]} for r in shot["regions"]]}
                left = (f'<figure><div class="stage"><img src="shots/{sid}/{html.escape(display)}" loading="lazy" alt="{sid} original">'
                        f'<svg viewBox="0 0 {image["width"]} {image["height"]}" preserveAspectRatio="none"></svg></div>'
                        "<figcaption>original, with the boxes I would blur: click a box to remove it, drag to add one</figcaption></figure>")
            else:
                left = '<div class="none">no picture to show</div>'
            if shown:
                right = (f'<figure class="blur"><a href="{html.escape(shown)}" target="_blank"><img src="{html.escape(shown)}" loading="lazy" alt="{sid} proposed blur"></a>'
                         "<figcaption>my proposed blur (click to open it full size)</figcaption></figure>")
            else:
                right = '<div class="none">no blurred copy (withheld or no picture)</div>'
        agent = ('<label>agent <select class="agent"><option value=""></option>' + "".join(f"<option>{h}</option>" for h in HARNESSES) + "</select></label>"
                 if shot["agent"] == "unknown" and not withheld else "")
        checks = "".join(f'<label><input type="checkbox"> {html.escape(c)}</label>' for c in (
            "face or avatar blurred", "no name, email, code, link or number left", "no notification or autofill strip", "agent and step are right"))
        fingerprint = shot.get("blurred_sha256")
        ok_value = "ok" if not fingerprint else "ok#" + fingerprint[:16] + ("!" if set(shot["flags"]) & ATTENTION else "")
        bound = shot.get("bound_sha256")  # the reblur line is bound to the original he marked AND the blurred picture he saw
        reblur_value = "reblur" if not bound else "reblur#" + bound[:16]
        editable = sid in data  # the editor needs the display image and its state
        can_reblur = "" if (editable and image and shown and not set(shot["flags"]) & BLOCKING) else " disabled"
        answer = answers.get(sid)
        said = (f'<li class="answer">last answer: {html.escape(str(answer.get("decision")))}' + ("" if answer.get("applied") else " (refused)") + "</li>") if answer else ""
        if withheld:  # only the notice and retake / drop: no picture, no boxes, no ok
            tools, checks, agent = "", "", ""
            picks = (f'<label><input type="radio" name="{sid}" value="retake"> retake</label> '
                     f'<label><input type="radio" name="{sid}" value="drop"> drop</label> ')
        else:
            tools = "" if not editable else ('<div class="tools"><button type="button" data-act="undo">undo</button><button type="button" data-act="reset">back to my proposal</button>'
                     '<button type="button" data-act="big">bigger</button> <span class="count"></span></div>')
            checks = f'<div class="checks">{checks}</div>'
            picks = (f'<label><input type="radio" name="{sid}" value="{ok_value}"> ok</label> '
                     f'<label><input type="radio" name="{sid}" value="retake"> retake</label> '
                     f'<label><input type="radio" name="{sid}" value="drop"> drop</label> '
                     f'<label><input type="radio" name="{sid}" value="{reblur_value}"{can_reblur}> reblur (use the boxes as they are now)</label> ')
        cards.append(
            f'<section class="shot" data-id="{sid}" data-opened="0"><h2>{sid} · {utc_text(shot["t_epoch"])} UTC · '
            f'{html.escape(shot["agent"])} ({shot["confidence"]}) · {html.escape(shot["step"])}</h2><div class="pair">{left}{right}</div>'
            f'<ul class="meta"><li>picture: {shot["image_source"] or "none"}, asked by {html.escape(", ".join(shot["asked_by"]))}'
            f'{" · said: " + html.escape(shot["said"]) if shot["said"] else ""}</li>{flags}{said}</ul>'
            f'{tools}{agent}{checks}'
            f'<div class="pick">{picks}'
            f'<input class="note" type="text" placeholder="why (for retake or drop)"></div></section>')
    payload = json.dumps(data).replace("<", "\\u003c")
    return ("<!doctype html><meta charset=utf-8><title>Sign-in screenshots " + html.escape(name) + "</title>"
            f"<style>{SHEET_STYLE}</style>"
            f"<h1>Sign-in screenshots: {html.escape(name)}</h1>"
            '<p class="private"><b>Private.</b> This page shows the ORIGINAL pictures: keep it in this capture directory (private-artifacts), never share or publish it.</p>'
            "<p>For each shot: left, the original with the boxes I propose to blur; right, the result. Click a box to remove it, drag on the picture to draw a "
            "box I missed, undo if you slipped. Then choose: <b>ok</b> (the proposal is fine: open the blurred picture, tick the four boxes), <b>retake</b>, "
            "<b>drop</b>, or <b>reblur</b> (blur exactly the boxes you see now; it is chosen for you when you change a box). Copy the line at the bottom and paste it in chat; "
            "I apply it and make this page again so you can look once more. A line carries the picture's fingerprint: if the picture is made again, the old line is refused.</p>"
            + "".join(cards) + '<div id="bar"><button id="copy">Copy decisions</button> <span id="warn"></span><br><textarea id="out" readonly></textarea></div>'
            f'<script type="application/json" id="data">{payload}</script><script>{SHEET_SCRIPT}</script>')


def active_shots(capture):
    """The shot.json records of the shots of the LAST `process` (shots/active.json, in its order), or None when that list is missing (a capture processed
    before the list existed: process it again). A derived shots/S*/ that an earlier run left behind is not read."""
    ids = read_json_file(pathlib.Path(capture) / rs.SHOTS_DIR / "active.json", None)
    if not isinstance(ids, list):
        return None
    records = (read_json_file(pathlib.Path(capture) / rs.SHOTS_DIR / str(i) / "shot.json", None) for i in ids)
    return [r for r in records if r]


def write_pages(capture, shots=None, bound=None):
    """Writes SHOTS.md and shots-sheet.html in the capture directory from `shots` (the shot.json records), or from the last process's active list."""
    capture = pathlib.Path(capture)
    if shots is None:
        shots = active_shots(capture)
        if shots is None:
            raise ValueError("no list of this run's shots (shots/active.json): run `review-shots process` first")
    if bound is None:
        bound = float(read_json_file(capture / "session.json", {}).get("anchor_error_bound_s") or 2.0)
    (capture / "SHOTS.md").write_text(shots_md(capture.name, shots, bound))
    (capture / "shots-sheet.html").write_text(sheet_html(capture.name, shots, latest_decisions(capture)))


# --- the owner's answer: approve and publish ------------------------------------------------------------------------------------------------

DECISION = re.compile(r"^\s*S?0*(?P<n>\d+)\s+(?P<word>ok|retake|drop|reblur)(?:#(?P<hash>[0-9a-f]{8,64})(?P<ack>!)?)?(?=\s|:|$)\s*(?P<rest>.*)$", re.IGNORECASE)
BOXES = re.compile(r"boxes=(?P<field>none|\d+,\d+,\d+,\d+(?:[ \t]*/[ \t]*\d+,\d+,\d+,\d+)*)(?=\s|$)")  # the whole field, or no match; a note after it starts with '--'

BLOCKING = {"withheld", "retake", "failed", "no-image"}
NEEDS_ACK = ATTENTION - BLOCKING


def parse_decisions(text):
    """[(shot id, word, note, agent override, hash or None, acknowledged flags, boxes or None)] from 'S1 ok#ab12cd34ef56ab78; S2 retake: reason; S3 drop;
    S4 ok#...! agent=pi; S5 reblur#ab12cd34ef56ab78 boxes=10,20,300,60/40,900,500,980'. `ok#<hash>` is the fingerprint of the blurred picture he looked at; a
    trailing `!` says he saw the flags the sheet showed. A reblur carries the final list of boxes in pixels of the full-resolution picture (`boxes=none`:
    nothing blurred), x1,y1,x2,y2 each, joined by '/'; `boxes` is None for the other words."""
    out = []
    for part in re.split(r"[;\n]", text):
        found = DECISION.match(part)
        if not found:
            if part.strip():
                raise ValueError(f"cannot read {part.strip()!r}: use the sheet's Copy button, or write 'S1 ok', 'S2 retake: why' or 'S3 drop'")
            continue
        rest = found.group("rest").strip().lstrip(":").strip()
        agent = re.search(r"\bagent=([a-z]+)\b", rest)
        if agent:
            rest = (rest[:agent.start()] + rest[agent.end():]).strip()
        word, boxes = found.group("word").lower(), None
        if word == "reblur":
            if len(re.findall(r"\bboxes=", rest)) != 1:  # exactly one field per decision: a second one would be read as a note and its boxes dropped
                raise ValueError(f"cannot read {part.strip()!r}: a reblur has exactly one 'boxes=x1,y1,x2,y2/x1,y1,x2,y2' or 'boxes=none' (the sheet's Copy button writes it); nothing was applied")
            listed = BOXES.search(rest)
            if not listed or rest[:listed.start()].strip(" :") or (rest[listed.end():].strip() and not rest[listed.end():].strip().startswith("--")):
                raise ValueError(f"cannot read {part.strip()!r}: the boxes are 'x1,y1,x2,y2' joined by '/' (spaces only around the '/'), or 'boxes=none'; a note goes after them, "
                                 "introduced by '--'; nothing was applied")
            field = listed.group("field").strip()
            boxes = [] if field == "none" else [[int(v) for v in p.split(",")] for p in re.split(r"\s*/\s*", field)]
            rest = rest[listed.end():].strip()[2:]
        out.append((f"S{int(found.group('n')):02d}", word, rest.lstrip(":").strip(), agent.group(1) if agent else None,
                    (found.group("hash") or "").lower() or None, bool(found.group("ack")), boxes if word == "reblur" else None))
    ids = [d[0] for d in out]
    twice = sorted({i for i in ids if ids.count(i) > 1})
    if twice:
        raise ValueError(f"{', '.join(twice)} appear more than once in the line: one decision per shot; nothing was applied")
    return out


def approve(capture, text, to=None, allow_flagged=False, bind_current=False, now=None):
    """Records the owner's decisions in decisions.json and copies the BLURRED pictures he approved to <to>/<agent>/<step>.png with a manifest.json that
    carries each file's sha256. Returns (exit code, lines). An ok must carry the fingerprint of the picture he looked at (`ok#hash`, from the sheet): if the
    file changed since (processed again, edited) it is refused. A typed 'S1 ok' without a fingerprint needs bind_current (the sheet in the capture directory
    is the one he looked at, no processing since). A shot that is withheld, to retake or has no picture cannot be approved; one with flags needs his `!`
    or allow_flagged. Nothing is copied unless the file's current hash equals the one recorded when it was made. A line with a reblur is for `apply`."""
    try:
        decisions = parse_decisions(text)
    except ValueError as why:
        return 2, [str(why)]
    if any(d[1] == "reblur" for d in decisions):
        return 2, ["a reblur needs `review-shots apply` (it draws the blurred picture again from the boxes in the line); approve only records ok, retake and drop"]
    return approve_items(capture, decisions, to, allow_flagged, bind_current, now)


def approve_items(capture, decisions, to=None, allow_flagged=False, bind_current=False, now=None):
    """`approve` for parsed decisions (ok, retake, drop). Returns (exit code, lines)."""
    capture = pathlib.Path(capture).resolve()
    refusal = legacy_approvals(capture)
    if refusal:
        return 2, [refusal]
    to = pathlib.Path(to) if to else capture.parent.parent / "voice-shots" / "approved"
    lines, code = [], 0
    session = read_json_file(capture / "session.json", {})
    manifest_path = to / "manifest.json"
    manifest = read_json_file(manifest_path, [])
    stamp = (now or datetime.datetime.now(datetime.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    record = []
    ids = active_ids(capture)
    if ids is None:
        return 2, ["no list of this run's shots (shots/active.json): run `review-shots process` on this capture first; nothing was recorded"]
    for shot_id, word, note, override, shown_hash, acked, _boxes in decisions:
        path = capture / rs.SHOTS_DIR / shot_id / "shot.json"
        if shot_id not in ids or not path.is_file():
            lines.append(f"{shot_id}: " + ("no such shot" if not path.is_file() else "not one of this run's shots (shots/active.json)"))
            record.append({"id": shot_id, "decision": word, "applied": False, "at": stamp})
            code = 1
            continue
        shot = json.loads(path.read_text())
        entry = {"id": shot_id, "decision": word, "note": note, "at": stamp, "applied": word != "ok"}
        if word == "ok":
            flags = set(shot["flags"])
            agent = override or shot["agent"]
            blurred = capture / rs.SHOTS_DIR / shot_id / "blurred.png"
            current = sha256_file(blurred) if blurred.is_file() else None
            problem = None
            if flags & BLOCKING or not shot.get("blurred") or current is None:
                problem = f"not approved ({', '.join(sorted(flags & BLOCKING)) or 'no blurred picture'}): take it again"
            elif current != shot.get("blurred_sha256"):
                problem = "the blurred picture changed since it was made: process it again and look again"
            elif shown_hash is None and not bind_current:
                problem = "no fingerprint: use the sheet's Copy button (or say the sheet in the capture directory is the one he saw: --bind-current)"
            elif shown_hash is not None and not current.startswith(shown_hash):
                problem = "the picture is not the one he looked at (its fingerprint changed): look at the new sheet"
            elif flags & NEEDS_ACK and not (acked or allow_flagged):
                problem = f"flagged ({', '.join(sorted(flags & NEEDS_ACK))}): approve it from the sheet after looking, or pass --allow-flagged"
            elif agent == "unknown":
                problem = f"which agent? answer 'S{int(shot_id[1:])} ok agent=<{'|'.join(HARNESSES)}>'"
            if not problem:
                other = [p for p in approved_files(capture, shot_id, to) if p.resolve() != (to / agent / f"{shot['step']}.png").resolve()]
                if other:
                    problem = f"refused, it is already approved as {other[0]} and this would be another file: remove that one by hand, then answer again"
            if problem:
                lines.append(f"{shot_id}: {problem}")
                code = 1
            else:
                dest = to / agent / f"{shot['step']}.png"
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(blurred, dest)
                key = f"{agent}/{dest.name}"
                manifest = [m for m in manifest if m.get("file") != key]
                remember_destination(capture, to)
                manifest.append({"file": key, "agent": agent, "step": shot["step"], "run": capture.name, "shot": shot_id, "t_utc": shot["t_utc"],
                                 "picture": shot["image_source"], "flags": shot["flags"], "sha256": current, "bound_to": "fingerprint" if shown_hash else "current-sheet",
                                 "apk_sha256": session.get("installed_apk_sha256"), "approved_at": stamp})
                entry["applied"] = True
                entry["sha256"] = current
                lines.append(f"{shot_id}: approved -> {dest}")
        else:
            held = approved_files(capture, shot_id, to)
            if held:  # nothing approved is ever deleted by this tool: the owner removes it by hand
                lines.append(f"{shot_id}: refused, it is approved as {held[0]}: remove that file and its manifest.json entry by hand, then answer again")
                entry["applied"] = False
                code = 1
            else:
                lines.append(f"{shot_id}: {word}" + (f" ({note})" if note else ""))
        record.append(entry)
    if manifest or manifest_path.exists():
        to.mkdir(parents=True, exist_ok=True)
        write_json(manifest_path, manifest)
    write_json(capture / "decisions.json", read_json_file(capture / "decisions.json", []) + record)
    return code, lines


PROTECT_FLAGS = {"withheld", "retake", "leak?", "no-text", "no-ocr", "manual-mask", "owner-boxes"}  # the flags protect() sets: a reblur recomputes them


def bound_fingerprint(original_sha, blurred_sha):
    """What a reblur line is bound to: the original he marked and the blurred picture he saw (replacing either makes an old line stale)."""
    return hashlib.sha256(f"{original_sha}:{blurred_sha}".encode()).hexdigest()


def reblur_shot(capture, shot_id, boxes, shown_hash, bind_current, terms, env, to, lines):
    """Draws blurred.png of one shot again from exactly `boxes` (his final list). Refuses, with a line saying why, when the shot is withheld, to retake, failed or
    has no picture (a reblur must never clear a flag that blocks it), when the original or the blurred picture on disk is not the one the line was made from (the
    fingerprint binds both), or without a fingerprint unless bind_current. On success it rewrites shot.json (regions, flags, fingerprints), keeps the list in
    shots/boxes.json (so a later `process` of the same picture gives the same result). It also refuses a shot that has an approved picture anywhere
    `approved_files` looks: it never deletes one, the owner removes it by hand. Returns True when done."""
    folder = capture / rs.SHOTS_DIR / shot_id
    shot = read_json_file(folder / "shot.json", None)
    if shot is None:
        lines.append(f"{shot_id}: no such shot")
        return False
    held = approved_files(capture, shot_id, to)
    if held:
        lines.append(f"{shot_id}: refused, it is approved as {held[0]}: remove that file and its manifest.json entry by hand, then answer again")
        return False
    original, blurred = shot_original(folder, shot), folder / "blurred.png"
    current = sha256_file(blurred) if blurred.is_file() else None
    original_now = sha256_file(original) if original else None
    old_flags = set(shot["flags"])
    bound = bound_fingerprint(original_now, current) if original_now and current else None
    problem = None
    if old_flags & BLOCKING or not original_now or not shot.get("image") or current is None:
        problem = f"no blurred copy to draw again ({', '.join(sorted(old_flags & BLOCKING)) or 'no picture'}): take it again"
    elif current != shot.get("blurred_sha256"):
        problem = "the blurred picture changed since it was made: process it again and look again"
    elif original_now != shot.get("original_sha256"):
        problem = "the original changed since the proposal was made: process it again and look again"
    elif shown_hash is None and not bind_current:
        problem = "no fingerprint: use the sheet's Copy button (or say the sheet in the capture directory is the one he saw: --bind-current)"
    elif shown_hash is not None and not bound.startswith(shown_hash):
        problem = "the picture is not the one he looked at (its fingerprint changed): look at the new sheet"
    if problem:
        lines.append(f"{shot_id}: {problem}")
        return False
    size = (shot["image"]["width"], shot["image"]["height"])
    clean = [b for b in (clamp_box(box, size) for box in boxes) if b[2] > b[0] and b[3] > b[1]]
    temp = folder / "blurred.new.png"
    try:
        outcome = protect(original, temp, shot.get("foreground"), terms, env, boxes=clean)
        if "withheld" in outcome["flags"]:
            raise ValueError("it looks like a pairing screen: withheld")
        if sha256_file(original) != original_now:
            raise ValueError("the original changed while it was drawn")
        os.replace(temp, blurred)
    except (ValueError, RuntimeError, OSError) as why:
        temp.unlink(missing_ok=True)
        lines.append(f"{shot_id}: could not draw it again ({why})")
        return False
    before = {tuple(r["box"]): r["kinds"] for r in shot["regions"]}
    shot["regions"] = [{"kinds": before.get(tuple(r["box"]), ["manual"]), "box": r["box"]} for r in outcome["regions"]]
    shot["flags"] = sorted((old_flags - PROTECT_FLAGS) | set(outcome["flags"]) | (old_flags & BLOCKING))
    shot["blurred"], shot["blurred_sha256"] = "blurred.png", sha256_file(blurred)
    shot["bound_sha256"] = bound_fingerprint(original_now, shot["blurred_sha256"])
    write_json(folder / "shot.json", shot)
    kept = read_json_file(capture / rs.SHOTS_DIR / "boxes.json", {})
    kept[shot_id] = {"original_sha256": original_now, "boxes": clean}
    write_json(capture / rs.SHOTS_DIR / "boxes.json", kept)
    lines.append(f"{shot_id}: blurred again from {len(clean)} box(es)" + (" (LOOK CLOSELY: leak?)" if "leak?" in shot["flags"] else "") + "; look at the new sheet")
    return True


def apply(capture, text, to=None, allow_flagged=False, bind_current=False, env=None, now=None):
    """The owner's one line from the sheet: `reblur` shots are drawn again from exactly his boxes (their decision is recorded as applied, but it is not an
    answer: he looks at the new picture and answers again); ok, retake and drop are recorded like `approve` does, with the same checks (`approve_items`).
    Then SHOTS.md and shots-sheet.html are made again. Returns (exit code, lines): 0 when every item was done, 1 when something was refused, 2 for a line
    that cannot be read, 4 when ffmpeg is missing."""
    capture = pathlib.Path(capture).resolve()
    env = dict(os.environ if env is None else env)
    try:
        decisions = parse_decisions(text)
    except ValueError as why:
        return 2, [str(why)]
    try:
        tool("ffmpeg", "FFMPEG_BIN", env)
    except FileNotFoundError as why:
        return 4, [str(why)]
    if active_shots(capture) is None:
        return 2, ["no list of this run's shots (shots/active.json): run `review-shots process` on this capture first; nothing was applied"]
    refusal = legacy_approvals(capture)
    if refusal:
        return 2, [refusal]
    old = [r["id"] for r in active_shots(capture) if "display" not in r]
    if old:
        return 2, [f"{', '.join(old)} were processed by an earlier version (no display copy): run `review-shots process` on this capture first; nothing was applied"]
    to = pathlib.Path(to) if to else capture.parent.parent / "voice-shots" / "approved"
    stamp = (now or datetime.datetime.now(datetime.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    terms = load_terms(default_terms(capture))
    lines, code, record = [], 0, []
    ids = active_ids(capture) or []
    for shot_id, word, note, _agent, shown_hash, _acked, boxes in decisions:
        if word != "reblur":
            continue
        if shot_id not in ids:
            lines.append(f"{shot_id}: not one of this run's shots (shots/active.json): nothing was done")
            done = False
        else:
            done = reblur_shot(capture, shot_id, boxes, shown_hash, bind_current, terms, env, to, lines)
        code = code or (0 if done else 1)
        record.append({"id": shot_id, "decision": "reblur", "note": note, "at": stamp, "applied": done, "boxes": len(boxes)})
    if record:
        write_json(capture / "decisions.json", read_json_file(capture / "decisions.json", []) + record)
    rest = [d for d in decisions if d[1] != "reblur"]
    if rest:
        rest_code, rest_lines = approve_items(capture, rest, to, allow_flagged, bind_current, now)
        code, lines = code or rest_code, lines + rest_lines
    write_pages(capture)
    return code, lines + [f"made again: {capture / 'shots-sheet.html'}"]


def publish(source, dest, overwrite=False):
    """Copies an approved/ tree (the PNGs and manifest.json) into the repository for a pull request. Returns (exit code, lines). It never runs git. Every
    PNG must be in the manifest with a matching sha256: a file that was changed or added after the approval is refused."""
    source, dest = pathlib.Path(source), pathlib.Path(dest)
    manifest = read_json_file(source / "manifest.json", None)
    if not manifest:
        return 2, [f"{source} has no manifest.json: nothing was approved there"]
    known = {m["file"]: m.get("sha256") for m in manifest}
    pngs = sorted(source.rglob("*.png"))
    for png in pngs:
        key = str(png.relative_to(source))
        if key not in known or known[key] != sha256_file(png):
            return 1, [f"{key} is not what was approved (not in the manifest, or its fingerprint changed): nothing was copied"]
    lines = []
    for png in pngs:
        target = dest / png.relative_to(source)
        if target.exists() and not overwrite:
            return 1, lines + [f"{target} exists: pass --overwrite"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(png, target)
        lines.append(f"copied {target}")
    shutil.copyfile(source / "manifest.json", dest / "manifest.json")
    return 0, lines + ["copied manifest.json (git add it yourself; nothing was committed)"]


def pick(capture, shot_id, where, env=None):
    """Chooses another ring frame for a shot: 'prev', 'next' or an epoch in milliseconds from its candidates_ms, saved in shots/picks.json; then process runs again."""
    capture = pathlib.Path(capture).resolve()
    path = capture / rs.SHOTS_DIR / shot_id / "shot.json"
    shot = read_json_file(path, None)
    if shot is None:
        return 1, f"{shot_id}: no such shot"
    options = shot.get("candidates_ms") or []
    current = int(round(shot["frame_epoch"] * 1000))
    if where in ("prev", "next"):
        if current not in options:
            return 1, f"{shot_id}: it was not taken from the ring (no other frame to choose)"
        index = options.index(current) + (-1 if where == "prev" else 1)
        if not 0 <= index < len(options):
            return 1, f"{shot_id}: there is no {where} frame ({len(options)} around it)"
        chosen = options[index]
    else:
        chosen = int(where)
        if chosen not in options:
            return 1, f"{shot_id}: {where} is not one of its {len(options)} frames"
    picks_path = capture / rs.SHOTS_DIR / "picks.json"
    picks = read_json_file(picks_path, {})
    picks[shot_id] = chosen
    write_json(picks_path, picks)
    code, line = process(capture, env=env)
    return code, f"{shot_id}: now frame {chosen}; " + (line or "")


def main(argv):
    parser = argparse.ArgumentParser(prog="review-shots", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("process")
    p.add_argument("dir")
    p.add_argument("--terms")
    a = sub.add_parser("approve")
    a.add_argument("dir")
    a.add_argument("decisions")
    a.add_argument("--to")
    a.add_argument("--allow-flagged", action="store_true")
    a.add_argument("--bind-current", action="store_true", help="the owner answered in chat from the sheet now in the capture directory (no processing since)")
    y = sub.add_parser("apply", help="his one line from the sheet: draw the reblur shots again from his boxes, record ok/retake/drop, make the sheet again")
    y.add_argument("dir")
    y.add_argument("decisions")
    y.add_argument("--to")
    y.add_argument("--allow-flagged", action="store_true")
    y.add_argument("--bind-current", action="store_true", help="a line without fingerprints: the sheet in the capture directory is the one he looked at")
    u = sub.add_parser("publish")
    u.add_argument("--from", dest="source", required=True)
    u.add_argument("--to", required=True)
    u.add_argument("--overwrite", action="store_true")
    k = sub.add_parser("pick")
    k.add_argument("dir")
    k.add_argument("shot")
    k.add_argument("where", help="prev, next, or a frame time in ms from the shot's candidates")
    m = sub.add_parser("mask")
    m.add_argument("dir")
    m.add_argument("shot")
    m.add_argument("box", nargs="+", help="x1,y1,x2,y2 in pixels of the full-resolution picture")
    c = sub.add_parser("cleanup")
    c.add_argument("dir")
    c.add_argument("--ring", action="store_true", help="delete ring frames and spares no shot uses")
    c.add_argument("--video", action="store_true", help="print the command to delete screen.mkv by hand and when that is safe (this tool never deletes it)")
    args = parser.parse_args(argv)
    if args.command == "process":
        code, line = process(args.dir, terms_path=args.terms)
        if line:
            print(line)
        return code
    if args.command == "approve":
        code, lines = approve(args.dir, args.decisions, args.to, args.allow_flagged, args.bind_current)
    elif args.command == "apply":
        code, lines = apply(args.dir, args.decisions, args.to, args.allow_flagged, args.bind_current)
    elif args.command == "publish":
        code, lines = publish(args.source, args.to, args.overwrite)
    elif args.command == "pick":
        code, line = pick(args.dir, args.shot, args.where)
        lines = [line]
    elif args.command == "mask":
        code, line = mask(args.dir, args.shot, args.box)
        lines = [line]
    else:
        code, lines = cleanup(args.dir, args.ring, args.video)
    for line in lines:
        print(line)
    return code
