#!/usr/bin/env python3
"""Renders the usability review of a screen walk (docs/OWNER_REVIEW.md §7) as ONE self-contained HTML file the owner approves findings from.

    python3 lab/android-auth-lab/screen_walk_report.py <walk-dir> --findings <findings.json> [--previous <old-findings.json>] [--out EVALUATION.html]

--out defaults to <walk-dir>/EVALUATION.html (an existing file is replaced: it is derived from the findings). The file embeds its pictures
as base64 and has no external resource, no network use and no font, so it opens offline from a file: page. Only the appendix's links to the
walk's PNGs point outside it; they are relative to the output file and resolve while the walk directory stays where it was.

The report is the agent's OPINION about how a first-time user would fare, never PASS evidence (it uses none of TESTING.md's labels). The
reader is a non-technical person of 25 to 50 who uses a computer and a smartphone daily (mainstream SaaS, Office, files and folders), never
a terminal, may have used a chat assistant; who skims and taps, knows words with other meanings (host, board, session, token) and is wary
of anything that looks like phishing. Each finding is a PROPOSAL the owner can approve as it stands.

findings.json: a JSON list of at most 12 objects (the cap is the design: a longer list is refused and the overflow is printed):

    id         "U1", "U2" ... unique (the radio group is named after it, lower-case)
    severity   "stops" (stops them), "slows" (slows them) or "polish"
    scenario   the walk.jsonl row's scenario                step   its step (an integer)
    screen     the screen's name for the owner (usually walk.jsonl's `screen`)
    png        the screenshot, relative to the walk dir; it must exist there and be a PNG. null when the walk withheld the
               screen's screenshot (a pairing offer): the report says so instead of showing an image
    bounds     optional [x1, y1, x2, y2] in the PNG's pixels (a dump node's bounds): a red box is drawn over that spot
    now        what is wrong, at most 12 words
    proposed   the change, as the actual new wording where it is wording, at most 20 words
    why        one rubric line: why this trips the persona
    cost       "1 string", "layout", "new screen" ...
    rubric     the numbers (1 to 7) of the rubric questions of OWNER_REVIEW §7 the screen fails
    numbers    {name: value} of the walk.jsonl prescore numbers that are OUT of threshold, only those
    decision   optional, written by the agent when it records the owner's answer: "yes", "no" or "later"
    supersedes optional list of ids of the PREVIOUS run's findings that this one continues

Longer than the word limits is a warning on stderr, not a refusal.

Approval: each finding has Yes / No / Later radios (and a note field for No). "Copy decisions" puts `U1 yes; U2 no: <note>; U3 later` on the
clipboard and in a visible textarea (select it and copy where a browser refuses the clipboard on a file: page). A finding with no answer
is left out of the line: unanswered is not approved. The owner pastes the line into chat and the agent records it (findings.json + one
GitHub issue per run, OWNER_REVIEW §3).

--previous names the earlier run's findings.json. "Since last run" then has a row for each of its findings whose `decision` is "yes":
fixed (no finding of this run lists its id in `supersedes`), still there (one does and its `now` is the same text) or changed (one does and
its `now` is different).

The pictures are scaled to about 420 px wide with PIL when it can be imported (else the PNG is embedded as it is) and drawn from one
embedded copy per screen, so a thumbnail does not repeat the bytes.

Exit codes: 0 rendered; 2 refused (nothing is written) because of the arguments, the cap or a missing picture.
"""
import argparse
import base64
import datetime
import html
import io
import json
import os
import re
import struct
import sys
from pathlib import Path
from urllib.parse import quote

MAX_FINDINGS = 12
DISPLAY_WIDTH = 420  # the screenshot's width on the page, and the width it is downscaled to
THUMB_WIDTH = 80
MAX_NOW_WORDS = 12
MAX_PROPOSED_WORDS = 20
PERSONA = ("A non-technical person of 25 to 50 who uses a computer and a smartphone every day (SaaS, Office, files and folders), never a "
           "terminal; skims and taps; knows words like host, board, session and token with other meanings; is wary of anything that "
           "looks like phishing.")

SEVERITIES = ("stops", "slows", "polish")
SEVERITY_LABEL = {"stops": "stops them", "slows": "slows them", "polish": "polish"}
CHOICES = ("yes", "no", "later")
RUBRIC = {1: "Can a first-time user tell what this screen is for within 5 seconds, from title and buttons alone?",
          2: "Is there exactly one filled button, and does a skimmer tap it correctly?",
          3: "Does the vocabulary fit the persona's tiers (tolerated / gloss required / rewrite)? False friends count as failures.",
          4: "Do errors say what happened, what to do, and is the way back the primary button?",
          5: "Is anything consequential (spending the subscription, granting access, unpairing) explained and guarded?",
          6: "Where the screen departs from ChatGPT/SaaS conventions, does it match the pattern or say in one line why not?",
          7: "Is every code-paste or approve-on-another-device step free of scam-smell (who asks, why, what it grants)?"}
REQUIRED = ("id", "severity", "scenario", "step", "screen", "png", "now", "proposed", "why", "cost", "rubric", "numbers")
ID_PATTERN = re.compile(r"U\d+")
DIR_NAME = re.compile(r"(\d{4}-\d{2}-\d{2})-(.+)-\d+$")  # <date>-<device>-<n>, screen_walk.default_walk_dir's naming
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class Refused(ValueError):
    """The input cannot become a report; the message says why."""


# ---- reading the input ---------------------------------------------------------------------------------------------------------------

def read_json(path, what):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise Refused(f"{what} {path} cannot be read: {error}")


def read_walk(walk_dir):
    """The rows of walk.jsonl (a list of dicts)."""
    path = Path(walk_dir) / "walk.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        raise Refused(f"{path} cannot be read: {error}")
    try:
        return [json.loads(line) for line in lines if line.strip()]
    except ValueError as error:
        raise Refused(f"{path} is not JSON lines: {error}")


def png_size(data):
    """(width, height) of a PNG from its header, or None if the bytes are not a PNG."""
    if len(data) < 24 or not data.startswith(PNG_SIGNATURE) or data[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", data[16:24])


def finding_png(walk_dir, relative):
    """The bytes of a finding's PNG. Refused if the path leaves the walk dir, does not exist or is not a PNG."""
    root = Path(walk_dir).resolve()
    path = (root / relative).resolve()
    if root != path and root not in path.parents:
        raise Refused(f"png {relative!r} is outside the walk dir")
    if not path.is_file():
        raise Refused(f"png {relative!r} does not exist in {walk_dir}")
    data = path.read_bytes()
    if png_size(data) is None:
        raise Refused(f"png {relative!r} is not a PNG file")
    return data


def words(text):
    return len(text.split())


def check_findings(findings, walk_dir, warn=lambda message: None):
    """The findings, validated: a list of at most MAX_FINDINGS dicts with every field, a PNG that exists, unique ids. Raises Refused."""
    if not isinstance(findings, list):
        raise Refused("findings.json must be a list")
    if len(findings) > MAX_FINDINGS:
        raise Refused(f"{len(findings)} findings: the cap is {MAX_FINDINGS}, {len(findings) - MAX_FINDINGS} too many; keep the "
                      f"{MAX_FINDINGS} that matter most to the persona")
    seen = set()
    for n, finding in enumerate(findings, 1):
        if not isinstance(finding, dict):
            raise Refused(f"finding {n} is not an object")
        missing = [key for key in REQUIRED if key not in finding]
        if missing:
            raise Refused(f"finding {n} lacks {', '.join(missing)}")
        fid = finding["id"]
        if not isinstance(fid, str) or not ID_PATTERN.fullmatch(fid):
            raise Refused(f"finding {n}: id {fid!r} must look like U1")
        if fid in seen:
            raise Refused(f"id {fid} is used twice")
        seen.add(fid)
        if finding["severity"] not in SEVERITIES:
            raise Refused(f"{fid}: severity {finding['severity']!r} is not one of {', '.join(SEVERITIES)}")
        if not isinstance(finding["step"], int) or isinstance(finding["step"], bool):
            raise Refused(f"{fid}: step must be an integer")
        for key in ("scenario", "screen", "now", "proposed", "why", "cost"):
            if not isinstance(finding[key], str) or not finding[key].strip():
                raise Refused(f"{fid}: {key} must be a non-empty string")
        if finding["png"] is not None and (not isinstance(finding["png"], str) or not finding["png"].strip()):
            raise Refused(f"{fid}: png must be a non-empty string or null (a withheld screenshot)")
        rubric = finding["rubric"]
        if not isinstance(rubric, list) or any(r not in RUBRIC or isinstance(r, bool) for r in rubric):
            raise Refused(f"{fid}: rubric must be a list of question numbers {min(RUBRIC)} to {max(RUBRIC)}")
        if not isinstance(finding["numbers"], dict):
            raise Refused(f"{fid}: numbers must be an object")
        bounds = finding.get("bounds")
        if bounds is not None and (not isinstance(bounds, list) or len(bounds) != 4 or
                                   any(not isinstance(v, (int, float)) or isinstance(v, bool) for v in bounds)):
            raise Refused(f"{fid}: bounds must be [x1, y1, x2, y2]")
        if finding.get("decision") not in (None, *CHOICES):
            raise Refused(f"{fid}: decision must be one of {', '.join(CHOICES)}")
        supersedes = finding.get("supersedes", [])
        if not isinstance(supersedes, list) or any(not isinstance(s, str) for s in supersedes):
            raise Refused(f"{fid}: supersedes must be a list of ids")
        if finding["png"] is not None:
            finding_png(walk_dir, finding["png"])
        if words(finding["now"]) > MAX_NOW_WORDS:
            warn(f"{fid}: 'now' has {words(finding['now'])} words (limit {MAX_NOW_WORDS})")
        if words(finding["proposed"]) > MAX_PROPOSED_WORDS:
            warn(f"{fid}: 'proposed' has {words(finding['proposed'])} words (limit {MAX_PROPOSED_WORDS})")
    return findings


def check_previous(previous):
    if not isinstance(previous, list) or any(not isinstance(p, dict) or not isinstance(p.get("id"), str) for p in previous):
        raise Refused("the previous findings.json must be a list of findings with ids")
    return previous


def id_number(fid):
    return int(fid[1:])


def severity_order(findings):
    """Stops them, then slows them, then polish; by id number within a tier."""
    return sorted(findings, key=lambda f: (SEVERITIES.index(f["severity"]), id_number(f["id"])))


def screens(ordered):
    """The findings grouped by screenshot, each group in the order its first finding appears: [(png, [findings])]."""
    groups = {}
    for finding in ordered:
        groups.setdefault(finding["png"], []).append(finding)
    return list(groups.items())


def walk_context(walk_dir, today=None):
    """(date, device, apk sha or None) for the header: the review directory's name (<date>-<device>-<n>) and session.json beside walk/."""
    root = Path(walk_dir).resolve()
    match = DIR_NAME.match(root.parent.name)
    date = match.group(1) if match else (today or datetime.date.today()).isoformat()
    device = match.group(2) if match else "unknown"
    sha = None
    session = root.parent / "session.json"
    if session.is_file():
        try:
            data = json.loads(session.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if isinstance(data, dict):
            device = data.get("device") or device
            sha = data.get("installed_apk_sha256")
    return date, device, sha


# ---- the decision line ---------------------------------------------------------------------------------------------------------------

def decision_line(answers):
    """'U1 yes; U2 no: <note>; U3 later' from [(id, choice or None, note)] in table order; a finding with no answer is left out (unanswered
    is not approved). The page's script builds the same line from the radios."""
    parts = []
    for fid, choice, note in answers:
        if choice not in CHOICES:
            continue
        parts.append(f"{fid} no: {note.replace(';', ',').strip()}" if choice == "no" else f"{fid} {choice}")
    return "; ".join(parts)


def example_line(ordered):
    """The pattern for the textarea's placeholder, with this run's first three ids."""
    return decision_line([(f["id"], choice, "") for f, choice in zip(ordered, CHOICES)])


# ---- pictures ------------------------------------------------------------------------------------------------------------------------

def load_pil():
    """PIL's Image module, or None when it cannot be imported."""
    try:
        from PIL import Image
    except ImportError:
        return None
    return Image


def embed_png(data, pil=None):
    """(bytes, width, height) of the PNG to embed: scaled to DISPLAY_WIDTH wide with PIL when it is importable and the picture is wider,
    else the bytes as they are. `pil` is PIL's Image module or None."""
    width, height = png_size(data)
    if pil is None or width <= DISPLAY_WIDTH:
        return data, width, height
    try:
        image = pil.open(io.BytesIO(data))
        image.load()
        scaled = image.resize((DISPLAY_WIDTH, max(1, round(height * DISPLAY_WIDTH / width))), pil.LANCZOS)
        out = io.BytesIO()
        scaled.save(out, format="PNG", optimize=True)
    except Exception:  # a PNG PIL cannot handle is embedded as it is
        return data, width, height
    return out.getvalue(), scaled.width, scaled.height


def displayed_size(width, height):
    """(w, h) the screenshot is shown at: DISPLAY_WIDTH wide, or its own width if narrower."""
    shown = min(DISPLAY_WIDTH, width)
    return shown, max(1, round(height * shown / width))


def mark_box(bounds, real, shown):
    """(left, top, width, height) in displayed pixels of a node's bounds, from the PNG's real size to the displayed size."""
    scale = shown[0] / real[0]
    x1, y1, x2, y2 = bounds
    return round(x1 * scale), round(y1 * scale), max(1, round((x2 - x1) * scale)), max(1, round((y2 - y1) * scale))


# ---- the page ------------------------------------------------------------------------------------------------------------------------

def e(text):
    """Every text of a finding or a walk row goes through this."""
    return html.escape(str(text), quote=True)


STYLE = """
body{font:15px/1.45 system-ui,sans-serif;margin:0;padding:0 1.5rem 3rem;color:#1b1b1b;background:#fff}
h1{font-size:1.5rem;margin:1.2rem 0 .3rem} h2{font-size:1.2rem;margin:2rem 0 .6rem} h3{font-size:1rem;margin:0 0 .3rem}
.meta{color:#444;margin:.2rem 0} .rule{font-weight:600}
table{border-collapse:collapse;width:100%} th,td{border:1px solid #ccc;padding:.4rem .5rem;vertical-align:top;text-align:left}
thead th{position:sticky;top:0;background:#f0f0f0;z-index:2}
.sev-stops td:first-child{border-left:6px solid #c62828} .sev-slows td:first-child{border-left:6px solid #ef8f00}
.sev-polish td:first-child{border-left:6px solid #888}
.tier{font-size:.8rem;border:1px solid #999;border-radius:3px;padding:0 .3rem;white-space:nowrap}
.choice{display:block;white-space:nowrap} .note{width:9rem;margin-top:.2rem}
.screen{display:flex;gap:1.5rem;align-items:flex-start;flex-wrap:wrap}
.shot{position:relative;flex:none;border:1px solid #999;line-height:0} .shot svg{display:block}
.mark{position:absolute;border:3px solid #d50000;box-sizing:border-box;background:rgba(213,0,0,.08)}
.mark b{position:absolute;left:-3px;top:-1.4rem;background:#d50000;color:#fff;font-size:.75rem;line-height:1.1rem;padding:0 .3rem}
.notes{flex:1;min-width:20rem} article{border-top:1px solid #ccc;padding:.5rem 0 .8rem}
dl{margin:0} dt{font-weight:600;float:left;clear:left;width:5.5rem} dd{margin:0 0 .25rem 5.5rem}
textarea{width:100%;box-sizing:border-box;font:inherit;height:3.5rem}
button{font:inherit;padding:.4rem 1rem;margin-right:.8rem} details{margin:.4rem 0} summary{cursor:pointer}
.fixed{color:#1b5e20;font-weight:600} .still{color:#c62828;font-weight:600} .changed{color:#8a5a00;font-weight:600}
"""

SCRIPT = """
(function () {
  var table = document.getElementById('decisions-table');
  var area = document.getElementById('decisions');
  var status = document.getElementById('copy-status');
  var ids = table.getAttribute('data-ids').split(' ');
  function line() {
    var parts = [];
    ids.forEach(function (id) {
      var name = id.toLowerCase();
      var picked = document.querySelector('input[name="' + name + '"]:checked');
      if (!picked) { return; }
      if (picked.value === 'no') {
        var note = document.getElementById('note-' + name);
        parts.push(id + ' no: ' + (note ? note.value.replace(/;/g, ',').trim() : ''));
      } else {
        parts.push(id + ' ' + picked.value);
      }
    });
    return parts.join('; ');
  }
  function refresh() { area.value = line(); status.textContent = ''; }
  table.addEventListener('change', refresh);
  table.addEventListener('input', refresh);
  document.getElementById('copy').addEventListener('click', function () {
    refresh();
    function fallback() {
      area.focus(); area.select();
      status.textContent = 'Select and copy the text below by hand (Ctrl+C).';
    }
    try {
      navigator.clipboard.writeText(area.value).then(function () { status.textContent = 'Copied. Paste it into the chat.'; }, fallback);
    } catch (error) { fallback(); }
  });
})();
"""


def screenshot_markup(index, png_bytes, real, pil, findings, defs):
    """The <svg> + mark boxes of one screen; appends its embedded image to `defs`. The <image> is always sized in the screenshot's ORIGINAL
    pixels, whatever the embedded bitmap's size (PIL may downscale it), so every view of it - this one and the decision-table thumbnail - uses
    the same viewBox: 0 0 real width, real height."""
    data, _, _ = embed_png(png_bytes, pil)
    defs.append(f'<image id="shot-{index}" width="{real[0]}" height="{real[1]}" '
                f'href="data:image/png;base64,{base64.b64encode(data).decode("ascii")}"/>')
    shown = displayed_size(*real)
    marks = "".join(
        '<div class="mark" data-id="{id}" style="left:{0}px;top:{1}px;width:{2}px;height:{3}px"><b>{id}</b></div>'.format(
            *mark_box(f["bounds"], real, shown), id=e(f["id"])) for f in findings if f.get("bounds"))
    svg = (f'<svg width="{shown[0]}" height="{shown[1]}" viewBox="0 0 {real[0]} {real[1]}" role="img" '
           f'aria-label="{e(findings[0]["screen"])}"><use href="#shot-{index}"/></svg>')
    return f'<div class="shot" style="width:{shown[0]}px">{svg}{marks}</div>'


def thumbnail_markup(index, real, finding):
    width = THUMB_WIDTH
    height = max(1, round(real[1] * width / real[0]))
    return (f'<a href="#screen-{index}"><svg width="{width}" height="{height}" viewBox="0 0 {real[0]} {real[1]}" role="img" '
            f'aria-label="{e(finding["screen"])}"><use href="#shot-{index}"/></svg></a>')


def row_markup(finding, index, real):
    fid, name = finding["id"], finding["id"].lower()
    radios = "".join(f'<label class="choice"><input type="radio" name="{name}" value="{c}"> {c.capitalize()}</label>' for c in CHOICES)
    thumb = (f'<span class="withheld" title="the screenshot of this screen is withheld (a pairing offer)">withheld</span>'
             if finding["png"] is None else thumbnail_markup(index, real, finding))
    return (f'<tr id="row-{e(fid)}" class="sev-{finding["severity"]}">'
            f'<td><a href="#{e(fid)}">{e(fid)}</a><br><span class="tier">{SEVERITY_LABEL[finding["severity"]]}</span></td>'
            f'<td>{thumb}</td>'
            f'<td>{e(finding["now"])}</td><td>{e(finding["proposed"])}</td><td>{e(finding["cost"])}</td>'
            f'<td>{radios}<input class="note" type="text" id="note-{name}" placeholder="note if No" aria-label="note for {e(fid)}"></td></tr>')


def finding_markup(finding, row):
    numbers = "".join(f"<li>{e(k)}: {e(v)}</li>" for k, v in finding["numbers"].items())
    out_of_threshold = f"<dt>Numbers</dt><dd><ul>{numbers}</ul></dd>" if numbers else ""
    failed = "".join(f"<li>{n}. {e(RUBRIC[n])}</li>" for n in sorted(set(finding["rubric"]))) or "<li>none flagged</li>"
    prescore = json.dumps(row["prescore"], indent=1, ensure_ascii=False) if row and row.get("prescore") else "no prescore row in walk.jsonl"
    return (f'<article id="{e(finding["id"])}"><h3>{e(finding["id"])} <span class="tier">{SEVERITY_LABEL[finding["severity"]]}</span> '
            f'<small>cost: {e(finding["cost"])}</small></h3><dl>'
            f'<dt>Now</dt><dd>{e(finding["now"])}</dd><dt>Proposed</dt><dd>{e(finding["proposed"])}</dd>'
            f'<dt>Why</dt><dd>{e(finding["why"])}</dd>{out_of_threshold}</dl>'
            f'<details><summary>Rubric and all numbers</summary><p>Rubric questions this screen fails:</p><ul>{failed}</ul>'
            f'<p>Every pre-score number of this screen:</p><pre>{e(prescore)}</pre></details></article>')


def since_last_run(previous, current):
    """[(old finding, state, [new ids])] for each previous finding whose decision was yes. State: fixed (nothing of this run continues it),
    still there (a finding that does has the same `now`) or changed (one does, with another `now`)."""
    rows = []
    for old in previous:
        if old.get("decision") != "yes":
            continue
        successors = [f for f in current if old["id"] in f.get("supersedes", [])]
        if not successors:
            state = "fixed"
        elif any(f["now"] == old.get("now") for f in successors):
            state = "still there"
        else:
            state = "changed"
        rows.append((old, state, [f["id"] for f in successors]))
    return rows


def new_links(ids):
    return ", ".join(f'<a href="#{e(i)}">{e(i)}</a>' for i in ids) or "-"


def since_markup(previous, current):
    rows = since_last_run(previous, current)
    if not rows:
        body = '<p>No finding of the last run was approved.</p>'
    else:
        css = {"fixed": "fixed", "still there": "still", "changed": "changed"}
        lines = "".join(
            f'<tr class="since"><td>{e(old["id"])}</td><td>{e(old.get("now", ""))}<br><small>{e(old.get("proposed", ""))}</small></td>'
            f'<td class="{css[state]}">{state}</td><td>{new_links(ids)}</td></tr>'
            for old, state, ids in rows)
        body = f'<table><thead><tr><th>Last run</th><th>Approved finding</th><th>Now</th><th>This run</th></tr></thead><tbody>{lines}</tbody></table>'
    return f'<section id="since"><h2>Since last run</h2>{body}</section>'


def appendix_markup(rows, walk_dir, out_dir):
    items = []
    for row in rows:
        label = f'{e(row.get("scenario"))} {e(row.get("step"))} {e(row.get("kind", ""))} {e(row.get("screen") or "")}'
        if row.get("png"):
            href = quote(os.path.relpath(Path(walk_dir).resolve() / row["png"], Path(out_dir).resolve()).replace(os.sep, "/"))
            items.append(f'<li>{label} <a href="{href}">{e(row["png"])}</a></li>')
        else:
            why = row.get("withheld") or row.get("capture_error") or "no picture"
            items.append(f"<li>{label} (no picture: {e(why)})</li>")
    return ("<!-- Links below are relative to this file and resolve only while the walk directory stays where it was. -->"
            f'<details id="all-steps"><summary>All steps ({len(items)})</summary><ul>{"".join(items)}</ul></details>')


def render(walk_dir, findings, previous=None, out_dir=None, today=None, pil=None):
    """The report's HTML. `findings` must have passed check_findings; `pil` is PIL's Image module or None."""
    walk_dir = Path(walk_dir)
    out_dir = Path(out_dir) if out_dir else walk_dir
    ordered = severity_order(findings)
    rows = read_walk(walk_dir)
    by_step = {(r.get("scenario"), r.get("step")): r for r in rows}
    date, device, sha = walk_context(walk_dir, today)
    groups = screens(ordered)
    defs, reals, index_of = [], {}, {}
    sections = []
    for index, (png, group) in enumerate(groups, 1):
        if png is None:
            shot = ('<div class="shot withheld-shot"><p>Screenshot withheld: this screen holds a pairing offer, '
                    'so the walk never saves it (docs/TESTING.md rule).</p></div>')
        else:
            data = finding_png(walk_dir, png)
            reals[png], index_of[png] = png_size(data), index
            shot = screenshot_markup(index, data, reals[png], pil, group, defs)
        first = group[0]
        notes = "".join(finding_markup(f, by_step.get((f["scenario"], f["step"]))) for f in group)
        sections.append(f'<section id="screen-{index}"><h2>{e(first["screen"])} <small>{e(first["scenario"])}, step {e(first["step"])}'
                        f'</small></h2><div class="screen">{shot}<div class="notes">{notes}</div></div></section>')
    table_rows = "".join(row_markup(f, index_of.get(f["png"]), reals.get(f["png"])) for f in ordered)
    ids = " ".join(f["id"] for f in ordered)
    n = len(ordered)
    header = (f'<h1>Usability review of the phone app</h1>'
              f'<p class="meta">{e(date)} &middot; device {e(device)} &middot; APK sha256 {e(sha or "not recorded")}</p>'
              f'<p class="meta">Reader: {e(PERSONA)}</p>'
              f'<p class="meta">This is opinion, not PASS evidence.</p>'
              f'<p class="meta">{n} proposal{"" if n == 1 else "s"}, most serious first. Answer each one Yes, No or Later, then press '
              f'Copy decisions and paste the line into the chat. <span class="rule">Unanswered is not approved.</span></p>')
    table = (f'<table id="decisions-table" data-ids="{e(ids)}"><thead><tr><th>ID</th><th>Screen</th><th>What is wrong</th>'
             f'<th>Proposed change</th><th>Cost</th><th>Decision</th></tr></thead><tbody>{table_rows}</tbody></table>')
    copy = (f'<p><button type="button" id="copy">Copy decisions</button><span id="copy-status" aria-live="polite"></span></p>'
            f'<textarea id="decisions" readonly placeholder="{e(example_line(ordered))}" aria-label="decisions"></textarea>')
    since = since_markup(previous, ordered) if previous is not None else ""
    return ('<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>Usability review {e(date)} {e(device)}</title><style>{STYLE}</style></head><body>'
            f'<svg width="0" height="0" style="position:absolute" aria-hidden="true"><defs>{"".join(defs)}</defs></svg>'
            f'{header}{table}{copy}{since}{"".join(sections)}{appendix_markup(rows, walk_dir, out_dir)}'
            f'<script>{SCRIPT}</script></body></html>\n')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("walk_dir", help="the walk directory (holds walk.jsonl and the per-scenario PNGs)")
    parser.add_argument("--findings", required=True, help="this run's findings.json")
    parser.add_argument("--previous", help="the earlier run's findings.json, for the 'Since last run' section")
    parser.add_argument("--out", help="the HTML file to write (default <walk-dir>/EVALUATION.html)")
    args = parser.parse_args(argv)
    walk_dir = Path(args.walk_dir)
    out = Path(args.out) if args.out else walk_dir / "EVALUATION.html"
    try:
        if not walk_dir.is_dir():
            raise Refused(f"{walk_dir} is not a directory")
        findings = check_findings(read_json(args.findings, "findings"), walk_dir, lambda m: print(f"warning: {m}", file=sys.stderr))
        previous = check_previous(read_json(args.previous, "previous findings")) if args.previous else None
        page = render(walk_dir, findings, previous, out.resolve().parent, pil=load_pil())
    except Refused as error:
        print(f"refused: {error}", file=sys.stderr)
        return 2
    out.write_text(page, encoding="utf-8")
    print(f"{out} ({len(findings)} proposals, {len(page) // 1024} KiB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
