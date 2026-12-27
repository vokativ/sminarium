#!/usr/bin/env python3
"""pba-browser on a device (D77, docs/BROWSER.md): the app's WebView browser driven by the command from a shell of an agent session.

No AI model, no sign-in, no quota. The app's adb-only `browsertest` action runs a shell script with a session's tool environment and
session marker, and BrowserHost.addTo puts pba-browser on its PATH, exactly as for an agent's shell (a job cannot run on an emulator:
ptyrun crashes under the arm64 translation, docs/TESTING.md). The script runs under /system/bin/sh, so it calls `sh <pba-browser path>`.

    python3 lab/pba_avd.py run --name pba-browser37 --port 5690 --data-size 22G -- \\
        python3 lab/android-auth-lab/browser_test.py --apk <auth-lab.apk> --output <new-file>.jsonl     (also --api 30 and --api 34)
    scripts/install-and-test --apk <auth-lab.apk> -- python3 lab/android-auth-lab/browser_test.py --apk <auth-lab.apk> --output <new>.jsonl

Each step is the request `pba-browser` would send (built by assets/pba-browser.py's own parser), written into the script and sent with
toybox `nc -U` to the socket named in PBA_BROWSER_SOCKET; the answers are printed by the client's own printer here. The client's Python
also runs once on the device (`sh $PBA text`); on an x86_64 emulator the arm64 toolset Python cannot link under the translation layer,
so that one step is recorded, not required, there. It installs the APK (`adb install -r`, sign-ins kept) and runs three phases:
  A: shot (phone, full page, tiles), shot (desktop), text (a value only JavaScript computes; the layout a media query picks), snapshot,
     a page in a subfolder that loads ../style.css, and refusals: http, a loopback https address, a file outside the app, a fetch from
     the page to the job server's loopback port;
  B (same session, page still open): click and fill with the handles A's snapshot gave, a password field refused, text, pdf, a stale handle;
  C (another session): a fresh browser (the localStorage A wrote is gone); then the real client once.
  L: live frames, takeover, WebView input (a tap is judged by the control under the finger: a version of 0, one the host does not know, a scroll, or a control that moved since the picture is refused 409, while a change of pixels alone, such as a running spinner, is not; Enter submits a one-field form; Backspace is exact; a password field and a one-time-code field are shown masked and refused), and release by the phone, by lease expiry and by session end (adb-only `browserlive`).
  P: the phone's picture of a page (the app's adb-only `browserpreview` action, BrowserHost.previewer: AcpPreview, GET .../preview): a page drawn in one picture 780 px wide
     with its scripts, its folder's stylesheet and files, the address rule, a hard link refused, a long page cut after 8 pictures with a line saying so, the time cap and a
     browser that works again after a timeout, a Cancel (a call whose phone has gone is dropped before it draws), and the wait a spinning page's cleanup puts on the next call, measured alone.
PASS needs every check; the rows go to --output (one JSON line per check plus a summary).
"""
import argparse
import contextlib
import base64
import datetime
import io
import json
import os
import pathlib
import re
import shlex
import struct
import subprocess
import sys
import socket
import tarfile
import threading
import tempfile
import time
import zlib

HERE = pathlib.Path(__file__).resolve().parent

PACKAGE = "com.vokativ.phoneagent.authlab"

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>PBA browser test</title><link rel="stylesheet" href="../style.css"></head>
<body style="margin:0;font-family:sans-serif">
<h1 id="h">Browser test</h1><p id="js">js: not run</p><p id="mode">mode: ?</p><p id="store">store: ?</p><p id="fetch">fetch: waiting</p><p id="idb">idb: ?</p><p id="cache">cache: ?</p><p id="sw">sw: ?</p>
<canvas id="c" width="300" height="120"></canvas>
<p id="css">css: ?</p>
<button id="b" onclick="document.getElementById('res').textContent='clicked:'+(41+1)">Click me</button>
<p id="res">not clicked</p><input id="q" type="text" placeholder="Your name" oninput="document.getElementById('echo').textContent='typed:'+this.value">
<input id="pw" type="password" placeholder="Secret"><p id="echo">typed: nothing</p>
<div style="height:5200px;background:linear-gradient(#fff,#cfe3ff)">tall</div><p>end of page</p>
<script>
document.getElementById('css').textContent = 'css: ' + (getComputedStyle(document.getElementById('css')).color == 'rgb(0, 0, 255)' ? 'loaded' : 'missing');
document.getElementById('js').textContent = 'js: value-' + (6 * 7 * 1000 + 17);
document.getElementById('mode').textContent = 'mode: ' + (matchMedia('(max-width: 600px)').matches ? 'MOBILE' : 'DESKTOP');
var had = localStorage.getItem('pba'); localStorage.setItem('pba', 'set');
document.getElementById('store').textContent = 'store: ' + (had || 'none');
var c = document.getElementById('c').getContext('2d'); c.fillStyle = '#ff0000'; c.fillRect(0, 0, 300, 120);
var idb = indexedDB.open('pba'); idb.onupgradeneeded = function () { document.getElementById('idb').textContent = 'idb: new'; };
idb.onsuccess = function () { if (document.getElementById('idb').textContent == 'idb: ?') document.getElementById('idb').textContent = 'idb: kept'; };
caches.keys().then(function (k) { document.getElementById('cache').textContent = 'cache: ' + (k.length ? 'kept' : 'none'); return caches.open('pba'); },
  function () { document.getElementById('cache').textContent = 'cache: unavailable'; });
navigator.serviceWorker ? navigator.serviceWorker.register('sw.js').then(function () { document.getElementById('sw').textContent = 'sw: REGISTERED'; },
  function () { document.getElementById('sw').textContent = 'sw: refused'; }) : (document.getElementById('sw').textContent = 'sw: none');
fetch('https://127.0.0.1:PROBE_PORT/fetch').catch(function () {}); var im = new Image(); im.src = 'https://127.0.0.1:PROBE_PORT/img.png';
fetch('https://127.0.0.1:8766/v1/health').then(function () { document.getElementById('fetch').textContent = 'fetch: REACHED'; },
  function () { document.getElementById('fetch').textContent = 'fetch: refused'; });
</script></body></html>
"""
STYLE = "#css { color: #0000ff; font-size: 30px }\n"

def adb(*args, timeout=120, check=True):
    done = subprocess.run(["adb", *args], capture_output=True, text=True, timeout=timeout)
    if check and done.returncode:
        raise RuntimeError(f"adb {' '.join(args)}: {done.stdout}{done.stderr}")
    return done.stdout


def png_info(data, colours=False, rows=None, channel=0):
    """(width, height, has_red) of an 8-bit RGB or RGBA PNG; has_red: some pixel is pure-ish red (the page's canvas). With a list as
    `rows`, each row's channel `channel` (0 red, 1 green, 2 blue) is appended to it (for reading a drawn badge)."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos, idat, width = 8, b"", 0
    while pos < len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if kind == b"IHDR":
            width, height, depth, color = struct.unpack(">IIBB", body[:10])
        elif kind == b"IDAT":
            idat += body
        pos += 12 + length
    if depth != 8 or color not in (2, 6):
        return width, height, None
    bpp = 3 if color == 2 else 4
    raw, stride, prev, red = zlib.decompress(idat), width * bpp, bytearray(width * bpp), False
    rgb = [False, False, False]
    for y in range(height):
        f, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b, c = prev[i], prev[i - bpp] if i >= bpp else 0
            if f == 1: line[i] = (line[i] + a) & 255
            elif f == 2: line[i] = (line[i] + b) & 255
            elif f == 3: line[i] = (line[i] + (a + b) // 2) & 255
            elif f == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        for x in range(0, stride, bpp * (1 if colours else 1)):
            r, g, b = line[x], line[x + 1], line[x + 2]
            if r > 180 and g < 90 and b < 90:
                red = True
            if colours and g > 120 and r < 110 and b < 110:
                rgb[1] = True
            if colours and b > 160 and r < 110 and g < 130:
                rgb[2] = True
        if rows is not None:
            rows.append(bytes(line[x + channel] for x in range(0, stride, bpp)))  # one byte per pixel
        prev = line
    return (width, height, red, (red, rgb[1], rgb[2])) if colours else (width, height, red)


class Run:
    def __init__(self, output):
        self.output, self.failed = output, 0

    def row(self, row):
        row["utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        with open(self.output, "a") as out:
            out.write(json.dumps(row) + "\n")

    def check(self, name, ok, detail=""):
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""), flush=True)
        self.failed += not ok
        self.row({"type": "check", "name": name, "pass": bool(ok), "detail": str(detail)[:400]})



import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location("pba_browser", HERE / "assets" / "pba-browser.py")
client = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(client)
BASE = f"/data/user/0/{PACKAGE}/files/browsertest"


def request(argv, work):
    """The request pba-browser would send for argv, run from the device folder `work`."""
    old = os.getcwd()
    os.chdir(tempfile.gettempdir())
    try:
        req = client.parse(argv)
    finally:
        os.chdir(old)
    req["cwd"] = work
    if "out" in req:
        req["out"] = f"{work}/{pathlib.Path(argv[argv.index('-o') + 1]).name}"
    return req


def stage_files(run_id, files, folder):
    local = folder / f"{run_id}-in"
    for rel, data in files.items():
        (local / rel).parent.mkdir(parents=True, exist_ok=True)
        (local / rel).write_bytes(data)
    stage = f"/data/local/tmp/pbab-{run_id}"
    adb("push", str(local), stage)
    adb("shell", f"chmod -R a+rX {stage}")
    adb("shell", f"run-as {PACKAGE} sh -c 'mkdir -p files/browsertest/{run_id} && cp -R {stage}/. files/browsertest/{run_id}/'")
    adb("shell", f"rm -rf {stage}")


def phase_start(run_id, steps, files, folder, extra="", keep=False):
    """Starts a shell of session browsertest-<run_id> that sends each request of steps [(name, argv)]; returns ({name: request}, start time). phase_finish collects the answers."""
    work = f"{BASE}/{run_id}"
    lines = ['S="$PBA_BROWSER_SOCKET"; PBA=$(command -v pba-browser); echo "path: $PBA"']
    reqs = {}
    for i, (name, argv) in enumerate(steps):
        req = request(argv, work)
        reqs[name] = req
        b64 = base64.b64encode(json.dumps(req).encode()).decode()
        # Android 11's toybox nc (0.8.3) can stop after its first 4096-byte read when the host closes the socket right after a longer
        # answer (measured 24 November 2026: the same 6.6 KB answer twice in a row, 6641 bytes then 4096), so every step's answer here
        # stays well under 4 KB; agents use the Python client, which reads to the newline.
        lines.append(f"echo {b64} | /system/bin/base64 -d | /system/bin/nc -U \"$S\" > answer-{name}.json; echo \"{name} nc=$?\"")
    lines.append(extra)
    lines.append("echo done > finished.txt")
    script = "\n".join(lines) + "\n"
    if files:
        stage_files(run_id, files, folder)
    else:
        adb("shell", f"run-as {PACKAGE} mkdir -p files/browsertest/{run_id}")
    stale = " ".join(f"files/browsertest/{run_id}/answer-{name}.json" for name, _ in steps)
    adb("shell", f"run-as {PACKAGE} rm -f files/browsertest/{run_id}/exit files/browsertest/{run_id}/finished.txt {stale}")
    adb("shell", f"am start -f 0x10008000 -n {PACKAGE}/.AuthLabActivity --es action browsertest --es id {run_id}" + (" --es keep 1" if keep else "") + " --es script "
        + base64.b64encode(script.encode()).decode())
    return reqs, time.monotonic()


def phase_finish(run_id, steps, reqs, folder, started, limit=420):
    """Waits for the shell phase_start began to end (its `exit` file), then collects its answers; returns {name: (req, answer)} as phase does."""
    status = None
    while time.monotonic() - started < limit:
        time.sleep(2)
        done = subprocess.run(["adb", "exec-out", "run-as", PACKAGE, "cat", f"files/browsertest/{run_id}/exit"], capture_output=True, text=True)
        text = done.stdout.strip()
        if done.returncode == 0 and re.fullmatch(r"-?\d+|timeout|error .*", text):
            status = text
            break
    tar = subprocess.run(["adb", "exec-out", "run-as", PACKAGE, "tar", "cf", "-", "-C", f"files/browsertest/{run_id}", "."],
                         capture_output=True, timeout=300).stdout
    out = folder / run_id
    out.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(tar)) as archive:
        archive.extractall(out, filter="data")
    answers = {}
    for i, (name, _) in enumerate(steps):
        path = out / f"answer-{name}.json"  # one file per step name, so a later phase never overwrites an earlier answer
        try:
            answers[name] = json.loads(path.read_text())
        except (OSError, ValueError):
            answers[name] = {"ok": False, "error": "no answer"}
    log = (out / "log.txt").read_text(errors="replace") if (out / "log.txt").exists() else ""
    return reqs, answers, log, status, out, round(time.monotonic() - started, 1)


def phase(run_id, steps, files, folder, extra="", limit=420, keep=False):
    """Sends each request of steps [(name, argv)] from a shell of session browsertest-<run_id>; returns {name: (req, answer)} and the log."""
    reqs, started = phase_start(run_id, steps, files, folder, extra=extra, keep=keep)
    return phase_finish(run_id, steps, reqs, folder, started, limit=limit)


def printed(req, answer):
    """What the agent would see: the client's own printer."""
    buffer, errors = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(errors):
        code = client.show(req, answer)
    return code, buffer.getvalue() + errors.getvalue()


def local_file(folder, run_id, device_path):
    return folder / run_id / pathlib.Path(device_path).name


PREVIEW_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>PBA preview test</title><link rel="stylesheet" href="style.css"></head>
<body style="margin:0;font-family:sans-serif">
<h1>Preview test</h1><p id="js">js: not run</p><p id="store">store: ?</p><p id="data">data: ?</p><p id="hard">hard: ?</p><p id="net">net: ?</p>
<canvas id="c" width="300" height="120"></canvas><p id="css">css: ?</p>
<div style="height:300px;background:linear-gradient(#fff,#cfe3ff)">tall</div><p>end of page</p>
<script>
document.getElementById('css').textContent = 'css: ' + (getComputedStyle(document.getElementById('css')).color == 'rgb(0, 0, 255)' ? 'loaded' : 'missing');
document.getElementById('js').textContent = 'js: value-' + (6 * 7 * 1000 + 17);
var had = localStorage.getItem('pba'); localStorage.setItem('pba', 'set'); document.getElementById('store').textContent = 'store: ' + (had || 'none');
var c = document.getElementById('c').getContext('2d'); c.fillStyle = '#ff0000'; c.fillRect(0, 0, 300, 120);
fetch('data.txt').then(function (r) { return r.text(); }).then(function (t) { document.getElementById('data').textContent = 'data: ' + t.trim(); }, function () { document.getElementById('data').textContent = 'data: failed'; });
fetch('hard.txt').then(function (r) { document.getElementById('hard').textContent = 'hard: ' + r.status; }, function () { document.getElementById('hard').textContent = 'hard: failed'; });
fetch('https://127.0.0.1:8766/v1/health').then(function () { document.getElementById('net').textContent = 'net: REACHED'; }, function () { document.getElementById('net').textContent = 'net: refused'; });
</script></body></html>
"""
TALL_PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>PBA tall page</title></head>
<body style="margin:0"><h1>Tall</h1><div style="height:9000px;background:linear-gradient(#fff,#cfe3ff)">tall</div></body></html>
"""


def preview(run_id, path, folder, files=None, millis=None, limit=180, cancel_after=None):
    """The phone's picture of the page `path` of the device folder files/browsertest/<run_id>/ (the app's adb-only `browserpreview` action, BrowserHost.previewer):
    returns (preview.json as a dict, the local folder holding tile-<n>.png). `files` {relative path: bytes} are put in the folder first.
    `cancel_after`: the phone's Cancel arrives this many ms after the request."""
    base = f"files/browsertest/{run_id}"
    if files:
        local = folder / f"{run_id}-in"
        for rel, data in files.items():
            (local / rel).parent.mkdir(parents=True, exist_ok=True)
            (local / rel).write_bytes(data)
        stage = f"/data/local/tmp/pbap-{run_id}"
        adb("push", str(local), stage)
        adb("shell", f"chmod -R a+rX {stage}")
        adb("shell", f"run-as {PACKAGE} sh -c 'mkdir -p {base} && cp -R {stage}/. {base}/'")
        adb("shell", f"rm -rf {stage}")
    adb("shell", f"run-as {PACKAGE} sh -c 'rm -f {base}/preview.json {base}/tile-*.png'")
    adb("shell", f"am start -f 0x10008000 -n {PACKAGE}/.AuthLabActivity --es action browserpreview --es id {run_id} --es path {path}" + (f" --es millis {millis}" if millis else "") + (f" --es cancel_after {cancel_after}" if cancel_after else ""))
    started, result = time.monotonic(), None
    while time.monotonic() - started < limit and result is None:
        time.sleep(2)
        done = subprocess.run(["adb", "exec-out", "run-as", PACKAGE, "cat", f"{base}/preview.json"], capture_output=True, text=True)
        if done.returncode == 0 and done.stdout.strip().endswith("}"):
            result = json.loads(done.stdout)
    tar = subprocess.run(["adb", "exec-out", "run-as", PACKAGE, "tar", "cf", "-", "-C", base, "."], capture_output=True, timeout=300).stdout
    out = folder / f"{run_id}-{path.replace('/', '_')}-{int(time.time() * 1000) % 100000}"
    out.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(tar)) as archive:
        archive.extractall(out, filter="data")
    return result or {"ok": False, "why": "NO RESULT"}, out


LIVE_PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body { margin: 0; height: 3000px; background: linear-gradient(#fff,#fa8); font: 24px sans-serif }
button, input, output { position: absolute; left: 20px; width: 330px; height: 54px; font: inherit }
button { top: 85px } #name { top: 255px } #secret { top: 355px } output { top: 430px; height: auto; font-size: 16px } #otp { top: 510px } #query { top: 590px }
#mover, #shy, #twin-a, #twin-b { height: 40px } #mover { top: 150px } #shy { top: 200px; width: 150px } #twin-a, #twin-b { top: 655px; width: 150px }
#wrap { position: absolute; display: block; left: 200px; top: 655px; width: 150px; height: 40px } #inner { position: static; width: 100%; height: 100% }
#spin { position: absolute; left: 20px; top: 20px; width: 30px; height: 30px; box-sizing: border-box; border: 5px solid #36c; border-top-color: #fff; border-radius: 50%; animation: spin 1s linear infinite paused }
@keyframes spin { to { transform: rotate(360deg) } }
</style>
<div id="spin"></div>
<button id="button">Click me</button>
<button id="mover">Move it</button><button id="shy">Shy</button>
<button id="twin-a">Twin A</button><button id="twin-b">Twin B</button>
<a id="wrap" href="#w"><button id="inner">Inner</button></a>
<input id="name" placeholder="Your name"><input id="secret" type="password" placeholder="Secret">
<output id="echo"></output>
<input id="otp" autocomplete="one-time-code" placeholder="Code">
<form id="search"><input id="query" placeholder="Search"></form>
<script>
var nameField = document.getElementById('name'), secret = document.getElementById('secret'), otp = document.getElementById('otp'), shy = document.getElementById('shy');
var spin = document.getElementById('spin'), clicks = 0, hits = 0, sent = 0;
function report() {
  document.title = 'Clicks ' + clicks + '; Scroll ' + Math.round(scrollY) + (hits ? '; Hit ' + hits : '') + (inners ? '; Inner ' + inners : '') + (sent ? '; Sent ' + sent : '');
  document.getElementById('echo').textContent = document.title + '; name: [' + nameField.value + ']; password: [' + secret.value + ']; otp: [' + otp.value + ']';
}
// The spinner turns for ever from the first click on (not before: the first checks need a page that holds still), so every later picture differs in pixels from the one before it.
document.getElementById('button').onclick = function () { clicks++; spin.style.animationPlayState = 'running'; report(); };
// A control that moves by itself, 1.5 s after the first tap on Move it.
document.getElementById('mover').onclick = function () { setTimeout(function () { shy.style.left = '200px'; }, 1500); };
shy.onclick = function () { hits++; report(); };
// A button inside a link of exactly its size: one tap, one control (the click must not follow the link).
var inners = 0;
document.getElementById('inner').onclick = function (event) { event.preventDefault(); inners++; report(); };
document.getElementById('search').onsubmit = function (event) { event.preventDefault(); sent++; report(); };
nameField.oninput = secret.oninput = otp.oninput = window.onscroll = report;
report();
</script>"""


def live_action(run_id, stem, **extras):
    """One call of the app's adb-only `browserlive` action for the lab session run_id (16 hex digits); returns files/browsertest/<run_id>/<stem>.json as a dict."""
    base = f"files/browsertest/{run_id}"
    adb("shell", f"run-as {PACKAGE} rm -f {base}/{stem}.json")
    args = "".join(f" --es {key} {shlex.quote(str(value))}" for key, value in extras.items())
    adb("shell", f"am start -f 0x10008000 -n {PACKAGE}/.AuthLabActivity --es action browserlive --es id {run_id}{args}")
    until = time.monotonic() + 90
    while time.monotonic() < until:
        text = adb("exec-out", "run-as", PACKAGE, "cat", f"{base}/{stem}.json", check=False)
        if text.strip().endswith("}"):
            return json.loads(text)
        time.sleep(0.4)
    return {"ok": False, "code": "no_result"}


def after_preview_phase(run, folder, stamp):
    """What the tablet showed after browser_test: phase P's previews (the time-cap call last, a page that never lets go) left the browser closed by a cleanup that was not confirmed, and the next
    agent's `pba-browser shot` and every frame failed until the app restarted. A new agent session's first call must now clear that itself (BrowserHost.retryCleanup), then a frame must work."""
    page = b"<!doctype html><meta charset='utf-8'><title>After P</title><p>The page after phase P.</p>"
    q_id = f"q-{stamp}"
    _, answers, _, status, _, _ = phase(q_id, [("after_p_shot", ["shot", "page.html", "-o", "after_p.png"])], {"page.html": page}, folder, keep=True)
    shot = answers["after_p_shot"]
    run.check("after phase P: a new agent session's first shot is served without an app restart", status == "0" and bool(shot.get("ok")), [status, {k: v for k, v in shot.items() if k != "text"}])
    live_id = f"{int(stamp) + 1:016x}"
    stage_files(live_id, {"page.html": page}, folder)
    try:
        opened = live_action(live_id, "live-open", page="page.html")
        run.check("after phase P: the agent's page opens in the same browser", bool(opened.get("ok")) and opened.get("title") == "After P", opened)
        frame = live_action(live_id, "live-1", call="frame", n=1, since=0, client="after-p-phone") if opened.get("ok") else {}
        run.check("after phase P: a frame of that page works (no 501)", bool(frame.get("ok")) and frame.get("jpeg_bytes", 0) > 0, frame)
    finally:
        live_action(live_id, "live-end", end=1)


def live_phase(run, folder, stamp):
    run_id = f"{int(stamp):016x}"
    client_id, other = "live-lab-phone-a", "live-lab-phone-b"
    result_no = 0

    def device_text(name):
        return adb("exec-out", "run-as", PACKAGE, "cat", f"files/browsertest/{run_id}/{name}", check=False)

    def action(stem, **extras):
        return live_action(run_id, stem, **extras)

    def call(what, **extras):
        nonlocal result_no
        result_no += 1
        extras.setdefault("client", client_id)
        return action(f"live-{result_no}", call=what, n=result_no, **extras)

    def look(matches):
        for _ in range(4):
            frame = call("frame", since=0)
            if frame.get("ok") and matches(frame):
                break
        return frame

    def retryable(result):
        # "The tap did not go through" and "The page is changing" are refusals of the press, not of the picture: the phone looks again and taps again.
        return result.get("status") == 409 and result.get("code") == "stale_frame" and any(s in result.get("message", "") for s in ("did not go through", "page is changing"))

    def tap(y, version=None, x=0.45):
        # A tap names the picture it was made on (a version of 1 or more): the one the caller saw, else a frame fetched just now. A retryable refusal is tried again, up to 3 taps in all, each after a fresh frame.
        attempts = []
        for _ in range(3):
            if version is None or attempts:
                version = call("frame", since=0).get("version", 0)
            result = call("input", type="tap", x=x, y=y / 844, version=version)
            attempts.append(result.get("path") or result.get("code"))
            if not retryable(result):
                break
        run.check("L: tap delivery", bool(result.get("ok")) and result.get("path") in ("tap native", "tap script"), {"attempts": attempts, "last": result})

    def type_at_caret(text):
        result = call("input", type="text", text_b64=base64.b64encode(text.encode()).decode())
        run.check("L: text input", bool(result.get("ok")) and result.get("path") == "text script", result.get("code", ""))

    def hold():
        result = call("hold", name="Lab phone")
        run.check("L: phone takes the browser", (result.get("state") or {}).get("holder", {}).get("client") == client_id, result)

    def start_shot(name):
        steps = [(name, ["shot", "-o", f"{name}.png"])]
        reqs, started = phase_start(run_id, steps, None, folder, keep=True)

        def finish():
            _, answers, _, status, out, _ = phase_finish(run_id, steps, reqs, folder, started, limit=90)
            path = out / f"answer-{name}.json"
            return answers[name], status, path.read_bytes() if path.exists() else b""

        return finish

    def device_has(name):
        # `adb exec-out` merges the remote stderr into stdout, so a cat of a missing file returns "cat: …: No such file" (non-empty).
        done = subprocess.run(["adb", "shell", f"run-as {PACKAGE} test -e files/browsertest/{run_id}/{name} && echo yes"], capture_output=True, text=True, timeout=60)
        return done.stdout.strip() == "yes"

    def waiting(name):
        until = time.monotonic() + 8
        while "path:" not in device_text("log.txt") and time.monotonic() < until:
            time.sleep(0.3)
        time.sleep(2)
        log = device_text("log.txt")
        return "path:" in log and f"{name} nc=" not in log and not device_has("exit")

    stage_files(run_id, {"live.html": LIVE_PAGE.encode()}, folder)
    ended = False
    try:
        opened = action("live-open", page="live.html")
        run.check("L: open the agent's page without a socket call", bool(opened.get("ok")) and "Clicks 0" in opened.get("title", ""), opened)
        if not opened.get("ok"):
            return
        frame = look(lambda f: f.get("jpeg_bytes", 0) > 3000)
        run.check("L: live frame is a 780 x 1688 JPEG of this session's page",
                  bool(frame.get("ok")) and (frame.get("width"), frame.get("height")) == (780, 1688)
                  and abs(frame.get("css_width", 0) - 390) <= 1 and abs(frame.get("css_height", 0) - 844) <= 1
                  and frame.get("mime") == "image/jpeg" and frame.get("jpeg_bytes", 0) > 3000 and frame.get("url") == "live.html", frame)
        for _ in range(4):
            again = call("frame", since=frame.get("version", 0))
            if again.get("unchanged"):
                break
            frame = again
        run.check("L: an unchanged frame has the same version and no picture", again.get("unchanged") is True
                  and again.get("version") == frame.get("version") and "jpeg_bytes" not in again, again)
        hold()
        conflict = call("hold", client=other, name="Other phone")
        run.check("L: a second phone gets 409 held", conflict.get("status") == 409 and conflict.get("code") == "held", conflict)
        rejected = call("input", client=other, type="tap", x=0.45, y=0.1, version=frame.get("version", 0))
        run.check("L: another phone's input gets 409 not_held", rejected.get("status") == 409 and rejected.get("code") == "not_held", rejected)
        finish = start_shot("wait_shot")
        run.check("L: an agent's shot waits while the phone holds the page", waiting("wait_shot"))

        tap(110, frame.get("version", 0))
        clicked = look(lambda f: f.get("title", "").startswith("Clicks 1;"))
        run.check("L: tap changes the page exactly once, with a new picture version", clicked.get("title", "").startswith("Clicks 1;")
                  and clicked.get("version", 0) > frame.get("version", 0) and clicked.get("jpeg_sha256") != frame.get("jpeg_sha256"), clicked)
        unknown = call("input", type="tap", x=0.45, y=282 / 844, version=1)
        run.check("L: a tap on a picture the host never published (or no longer keeps) gets 409 stale_frame", unknown.get("status") == 409 and unknown.get("code") == "stale_frame", unknown)
        zero = call("input", type="tap", x=0.45, y=282 / 844, version=0)
        run.check("L: a tap with version 0 (no picture seen) gets 409 stale_frame", zero.get("status") == 409 and zero.get("code") == "stale_frame", zero)
        # The host judges a tap by the control under the finger, not by the picture's pixels. Take a picture, let the page move the Shy button by itself, and tap where it was.
        before = call("frame", since=0)
        tap(170, before.get("version", 0))
        time.sleep(2)
        moved_tap = call("input", type="tap", x=95 / 390, y=220 / 844, version=before.get("version", 0))
        run.check("L: a tap at the old position of a control that has since moved gets 409 stale_frame", moved_tap.get("status") == 409 and moved_tap.get("code") == "stale_frame", moved_tap)
        # A native press is hit-tested by the compositor, whose layout may lag the page's: the host refuses such a tap (409) rather than replaying it, and after two unconfirmed presses in a row it takes this page's taps by script.
        tap(220, x=275 / 390)
        hit = look(lambda f: "; Hit 1" in f.get("title", ""))
        run.check("L: with a fresh picture, a tap at the control's new position lands on it (the tap may be native or script)", "; Hit 1" in hit.get("title", ""), hit.get("title"))
        tap(675, x=275 / 390)
        nested = look(lambda f: "; Inner 1" in f.get("title", ""))
        run.check("L: a tap on a button inside a link of exactly its size lands on it (nested controls are one chain, not an ambiguity)", "; Inner 1" in nested.get("title", ""), nested.get("title"))
        # Only pixels changed since an older picture (the click's echo, the spinner that has turned since the first click): its tap lands, the control under it did not move.
        older = call("frame", since=0)
        call("frame", since=0)
        landed = call("input", type="tap", x=0.45, y=282 / 844, version=older.get("version", 0))
        run.check("L: a tap on an older picture lands when the control under it did not move (pixels alone changed)", bool(landed.get("ok")) and landed.get("path") in ("tap native", "tap script"), landed)
        # Two buttons of one size stacked on each other: the picture cannot say which was under the finger, so the tap is refused.
        twins = call("frame", since=0)
        stacked = call("input", type="tap", x=95 / 390, y=675 / 844, version=twins.get("version", 0))
        run.check("L: a tap on two stacked buttons of one size gets 409 stale_frame", stacked.get("status") == 409 and stacked.get("code") == "stale_frame", stacked)
        plain = look(lambda f: f.get("editable"))
        run.check("L: a focused plain field is editable but not password", plain.get("editable") is True and plain.get("password") is False)
        typed = "live-plain-sample"
        type_at_caret(typed)
        backspace = call("input", type="key", key="Backspace")
        run.check("L: Backspace deletes from the plain field", bool(backspace.get("ok")) and backspace.get("path") == "key script", backspace)
        named = look(lambda f: f.get("editable"))
        tap(382, named.get("version", 0))
        secret = look(lambda f: f.get("password"))
        run.check("L: a focused password field is masked and not editable", secret.get("editable") is False and secret.get("password") is True)
        refused = call("input", type="text", text_b64=base64.b64encode(b"live-secret-sample").decode())
        run.check("L: typing into the password field is refused", refused.get("status") == 400 and refused.get("code") == "bad_input", refused)
        key_refused = call("input", type="key", key="Backspace")
        run.check("L: Backspace into the password field is refused", key_refused.get("status") == 400 and key_refused.get("code") == "bad_input", key_refused)
        tap(537, secret.get("version", 0))
        otp = look(lambda f: f.get("password"))
        run.check("L: a focused one-time-code field (by its autocomplete) is masked and not editable", otp.get("editable") is False and otp.get("password") is True, otp)
        otp_refused = call("input", type="text", text_b64=base64.b64encode(b"live-otp-sample").decode())
        run.check("L: typing into the one-time-code field is refused", otp_refused.get("status") == 400 and otp_refused.get("code") == "bad_input", otp_refused)
        otp_key = call("input", type="key", key="Backspace")
        run.check("L: Backspace into the one-time-code field is refused", otp_key.get("status") == 400 and otp_key.get("code") == "bad_input", otp_key)
        tap(617, otp.get("version", 0))
        query = look(lambda f: f.get("editable"))
        run.check("L: a focused field of a one-field form is editable", query.get("editable") is True and query.get("password") is False, query)
        entered = call("input", type="key", key="Enter")
        run.check("L: Enter is delivered to the field", bool(entered.get("ok")) and entered.get("path") == "key script", entered)
        submitted = look(lambda f: re.search(r"; Sent [0-9]+$", f.get("title", "")))
        run.check("L: Enter submits the one-field form exactly once (the page's submit handler put Sent 1 in the title)", submitted.get("title", "").endswith("; Sent 1"), submitted.get("title"))
        # Blur the focused field before scrolling; the gesture starts below the controls.
        tap(710, submitted.get("version", 0))
        scrolled = call("input", type="scroll", x=0.5, y=0.85, dx=0, dy=0.35)
        moved = look(lambda f: re.search(r"Scroll [1-9][0-9]+", f.get("title", "")))
        run.check("L: a drag scrolls the page down", bool(scrolled.get("ok")) and scrolled.get("path") in ("scroll native", "scroll script")
                  and re.search(r"Scroll [1-9][0-9]+", moved.get("title", "")) is not None, [scrolled, moved.get("title")])
        before_scroll = call("input", type="tap", x=0.45, y=710 / 844, version=submitted.get("version", 0))
        run.check("L: a tap on the picture from before the scroll gets 409 stale_frame (the page moved under it)", before_scroll.get("status") == 409 and before_scroll.get("code") == "stale_frame", before_scroll)
        release = call("release")
        run.check("L: release removes the holder", bool(release.get("ok")) and "holder" not in (release.get("state") or {}), release)
        shot, status, _ = finish()
        run.check("L: the waiting shot answers ok after release", status == "0" and bool(shot.get("ok")), [status, shot])
        _, read, _, status, _, _ = phase(run_id, [("live_text", ["text"]), ("live_snapshot", ["snapshot"])], None, folder, keep=True)
        echo = read["live_text"].get("text", "")
        fields = re.search(r"name: \[(.*?)\]; password: \[(.*?)\]; otp: \[(.*?)\]", echo)
        run.check("L: the plain field holds exactly the typed text minus the one Backspace; the password and one-time-code fields hold nothing", status == "0"
                  and fields is not None and fields.groups() == (typed[:-1], "", "") and "live-secret" not in echo and "live-otp" not in echo, [status, echo[:300]])
        snapshot = read["live_snapshot"]
        labels = {e.get("label") for e in snapshot.get("elements", [])}
        run.check("L: the snapshot lists field labels, not their values", {"Your name", "Secret"} <= labels
                  and "live-plain-sampl" not in json.dumps(snapshot) and "live-secret" not in json.dumps(snapshot))

        hold()
        held_at = time.monotonic()
        lease = start_shot("lease_shot")
        shot, status, raw = lease()  # do not renew while the shot waits
        elapsed = time.monotonic() - held_at
        run.check("L: a silent phone loses its hold after 30 seconds and the shot goes through",
                  25 < elapsed < 65 and status == "0" and bool(shot.get("ok")), [round(elapsed, 1), status, shot])
        run.check("L: the waiting agent got a keep-alive space before the answer", raw.startswith(b" ") and raw.strip().startswith(b"{"))
        late = call("input", type="key", key="Escape")
        run.check("L: input after the lease expires gets 409 not_held", late.get("status") == 409 and late.get("code") == "not_held", late)

        # A cleanup that was not confirmed closes the browser; the next agent call tries it again (BrowserHost.retryCleanup), a phone's frame never does, and a
        # browser whose origin list cannot be trusted stays closed. The failure is made by the adb-only, debuggable-build-only `taint` extra.
        marked = action("live-taint", taint="cleanup")
        run.check("L: the lab can mark the browser closed after a failed cleanup", bool(marked.get("ok")), marked)
        closed_frame = call("frame", since=0)
        run.check("L: a phone's frame of a browser closed by a failed cleanup gets 501 browser_unavailable and does not retry", closed_frame.get("status") == 501 and closed_frame.get("code") == "browser_unavailable", closed_frame)
        still_closed = call("frame", since=0)
        run.check("L: the phone's frame still gets 501 (it never cleared the taint)", still_closed.get("status") == 501 and still_closed.get("code") == "browser_unavailable", still_closed)
        _, retried, _, status, _, _ = phase(run_id, [("retry_shot", ["shot", "live.html", "-o", "retry.png"])], None, folder, keep=True)
        run.check("L: after a failed cleanup the next agent call wipes again and is served", status == "0" and bool(retried["retry_shot"].get("ok")), [status, retried["retry_shot"]])
        after_retry = look(lambda f: f.get("jpeg_bytes", 0) > 3000)
        run.check("L: a frame works after the agent's retry", bool(after_retry.get("ok")) and after_retry.get("jpeg_bytes", 0) > 3000, after_retry)
        marked = action("live-taint", taint="inventory")
        run.check("L: the lab can mark the browser closed by an unreliable origin list", bool(marked.get("ok")), marked)
        _, refused_shot, _, status, _, _ = phase(run_id, [("inventory_shot", ["shot", "live.html", "-o", "inventory.png"])], None, folder, keep=True)
        run.check("L: an unreliable origin list keeps even an agent's call refused", status == "0" and refused_shot["inventory_shot"].get("ok") is False
                  and "closed until the app restarts" in refused_shot["inventory_shot"].get("error", ""), [status, refused_shot["inventory_shot"]])
        inventory_frame = call("frame", since=0)
        run.check("L: a phone's frame is refused 501 under an unreliable origin list", inventory_frame.get("status") == 501 and inventory_frame.get("code") == "browser_unavailable", inventory_frame)
        cleared = action("live-taint", taint="clear")
        run.check("L: the lab opens the browser again after the origin-list check", bool(cleared.get("ok")), cleared)

        hold()
        last = start_shot("end_shot")
        run.check("L: another agent shot is waiting before session end", waiting("end_shot"))
        result = action("live-end", end=1)
        ended = bool(result.get("ok"))
        closed, status, _ = last()
        run.check("L: ending the session answers the waiting call that the browser was closed",
                  ended and status == "0" and "browser was closed" in closed.get("error", ""), [result, closed])
        missing = call("frame", since=0)
        run.check("L: the ended session has no frame (404 no_page)", missing.get("status") == 404 and missing.get("code") == "no_page", missing)
    finally:
        if not ended:
            action("live-end", end=1)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apk", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--no-install", action="store_true", help="the APK is already installed (it is still named in the results)")
    args = parser.parse_args()
    if os.path.exists(args.output):
        sys.exit(f"{args.output} exists: use a new file")
    serial = os.environ.get("ANDROID_SERIAL", "")
    if not serial:
        sys.exit("set ANDROID_SERIAL (pba_avd.py run and scripts/install-and-test do)")
    run = Run(args.output)
    api = adb("shell", "getprop ro.build.version.sdk").strip()
    abi = adb("shell", "getprop ro.product.cpu.abi").strip()
    webview = re.search(r"Current WebView package \(name, version\): \((.*)\)", adb("shell", "dumpsys webviewupdate"))
    run.row({"type": "start", "serial": serial, "api": api, "abi": abi, "webview": webview.group(1) if webview else None, "apk": args.apk})
    if not args.no_install:
        print(adb("install", "-r", args.apk, timeout=1200).strip().splitlines()[-1])
    stamp = str(int(time.time()))
    folder = pathlib.Path(tempfile.mkdtemp(prefix="browser-test-"))
    # A listener on the workstation, reached from the device's 127.0.0.1:<port> through `adb reverse`: the page's fetch and image to it
    # must never connect (the address rule), so it counts connection attempts.
    probe = socket.socket(); probe.bind(("127.0.0.1", 0)); probe.listen(16); probe.settimeout(0.2)
    probe_port = probe.getsockname()[1]
    adb("reverse", f"tcp:{probe_port}", f"tcp:{probe_port}")
    hits = []

    def count():
        while not stop.is_set():
            try:
                conn, _ = probe.accept(); hits.append(1); conn.close()
            except OSError:
                pass
    stop = threading.Event(); threading.Thread(target=count, daemon=True).start()
    files = {"site/page.html": PAGE.replace("PROBE_PORT", str(probe_port)).encode(), "style.css": STYLE.encode(), "site/sw.js": b"self.addEventListener('fetch', function () {});"}

    a_id = f"a-{stamp}"
    steps_a = [
        ("shot_phone", ["shot", "site/page.html", "--full", "-o", "phone.png"]),
        ("shot_desk", ["shot", "--width", "1280", "--desktop", "-o", "desk.png"]),
        ("text_phone", ["text", "site/page.html"]),
        ("text_desk", ["text", "site/page.html", "--width", "1280", "--desktop"]),
        # A shot, not text: a big answer (Wikipedia's text is 6.6 KB) is cut at 4096 bytes by Android 11's toybox nc (see phase()).
        ("public", ["shot", "https://en.m.wikipedia.org/wiki/Singapore", "-o", "public.png"]),
        ("snapshot", ["snapshot", "site/page.html"]),
        ("http", ["text", "http://example.com/"]),  # the snapshot's page stays open: these are refused before any load
        ("loopback", ["text", "https://127.0.0.1:8766/v1/health"]),
        ("outside", ["text", "/proc/self/environ"]),
    ]
    extra = '/system/bin/sh "$PBA" text site/page.html > client.txt 2>&1; echo "client exit=$?" >> client.txt'
    reqs, ans, log, status, out_a, seconds = phase(a_id, steps_a, files, folder, keep=True)
    run.row({"type": "phase", "phase": "A", "status": status, "seconds": seconds, "log": log[-3000:], "answers": {k: {x: y for x, y in v.items() if x != "text"} for k, v in ans.items()}})
    run.check("phase A ran to the end", status == "0" and (out_a / "finished.txt").exists(), status)
    run.check("pba-browser is first on the session's PATH", "/files/pba-bin/pba-browser" in log, log[:200])
    shots = [local_file(folder, a_id, p) for p in ans["shot_phone"].get("files", [])]
    infos = [png_info(p.read_bytes()) if p.exists() else None for p in shots]
    run.check("full phone shot is several 780 px tiles", len(shots) >= 3 and all(i and i[0] == 780 for i in infos), infos)
    run.check("tiles are at most 1500 px high", bool(infos) and all(i and i[1] <= 1500 for i in infos), infos)
    run.check("the canvas JavaScript drew is in the first tile", bool(infos and infos[0] and infos[0][2]), infos[:1])
    desk = [local_file(folder, a_id, p) for p in ans["shot_desk"].get("files", [])]
    desk_info = png_info(desk[0].read_bytes()) if desk and desk[0].exists() else None
    run.check("desktop shot of the open page is 1280 px wide", bool(desk_info and desk_info[0] == 1280), [ans["shot_desk"], desk_info])
    text_phone = ans["text_phone"].get("text", "")
    run.check("text has the value only JavaScript computes", "js: value-42017" in text_phone, text_phone[:300])
    run.check("the stylesheet from ../ loaded (preview folder is the work folder)", "css: loaded" in text_phone, text_phone[:300])
    run.check("phone width picks the mobile layout", "mode: MOBILE" in text_phone, text_phone[:300])
    run.check("--width 1280 picks the desktop layout", "mode: DESKTOP" in ans["text_desk"].get("text", ""), ans["text_desk"].get("text", "")[:300])
    run.check("the page's fetch to the job server's loopback port was refused", "fetch: refused" in text_phone, text_phone[:400])
    run.check("localStorage set earlier in the session is seen", "store: set" in text_phone, text_phone[:300])
    shown = printed(reqs["text_phone"], ans["text_phone"])[1]
    run.check("the agent sees the file path, never the virtual origin", "site/page.html" in shown and "pba.invalid" not in json.dumps(ans), shown[:200])
    public = ans["public"]
    public_png = [local_file(folder, a_id, p) for p in public.get("files", [])]
    public_info = png_info(public_png[0].read_bytes()) if public_png and public_png[0].exists() else None
    with open(public_png[0], "rb") if public_png and public_png[0].exists() else open(os.devnull, "rb") as handle:
        public_bytes = handle.read()
    run.check("a public https page loads and draws (control: the rules do not refuse everything)",
              bool(public.get("ok") and "Singapore" in public.get("title", "") and public_info and public_info[0] == 780 and len(public_bytes) > 20000),
              [{k: v for k, v in public.items() if k != "text"}, public_info, len(public_bytes)])
    elements = ans["snapshot"].get("elements", [])
    by_label = {e.get("label"): e.get("handle") for e in elements}
    run.check("snapshot lists the button and the fields with handles", all(k in by_label for k in ("Click me", "Your name", "Secret")), elements[:6])
    for name, words in (("http", "Only https pages open"), ("loopback", "is refused"), ("outside", "No readable file")):
        code, text = printed(reqs[name], ans[name])
        run.check(f"{name} is refused with exit 1", code == 1 and words in text, text[:200])
    steps_b = [
        ("click", ["click", by_label.get("Click me") or "0.0"]),
        ("fill", ["fill", by_label.get("Your name") or "0.0", "Ada"]),
        ("fill_pw", ["fill", by_label.get("Secret") or "0.0", "hunter2"]),
        ("text_after", ["text"]),
        ("shot_after", ["shot", "-o", "after.png"]),
        ("pdf", ["pdf", "site/page.html", "-o", "page.pdf"]),
        ("stale", ["click", "999.1"]),
    ]
    reqs_b, ans_b, log_b, status_b, out_b, _ = phase(a_id, steps_b, None, folder)
    run.check("phase B ran to the end (and ended the session)", status_b == "0", status_b)
    after_end = phase(a_id, [("after_end", ["text"])], None, folder, keep=True)
    ended = after_end[1]["after_end"]
    run.check("the after-end phase ran to the end", after_end[3] == "0", after_end[3])
    run.check("a session reusing an ended session's id starts fresh: no page open", "No page is open" in ended.get("error", ""), ended)
    run.row({"type": "phase", "phase": "B", "status": status_b, "answers": {k: {x: y for x, y in v.items() if x != "text"} for k, v in ans_b.items()}})
    after = ans_b["text_after"].get("text", "")
    run.check("click changed the page", ans_b["click"].get("ok") and "clicked:42" in after, [ans_b["click"], after[:300]])
    run.check("fill typed into the field (input event fired)", ans_b["fill"].get("ok") and "typed:Ada" in after, [ans_b["fill"], after[:300]])
    run.check("fill refuses a password field", "does not fill password" in ans_b["fill_pw"].get("error", ""), ans_b["fill_pw"])
    after_png = [local_file(folder, a_id, p) for p in ans_b["shot_after"].get("files", [])]
    after_info = png_info(after_png[0].read_bytes()) if after_png and after_png[0].exists() else None
    run.check("a shot without --full is one picture of the visible part (780 x 1688)", len(after_png) == 1 and after_info and after_info[:2] == (780, 1688),
              [ans_b["shot_after"], after_info])
    pdf = local_file(folder, a_id, ans_b["pdf"].get("files", ["none"])[0])
    pdf_bytes = pdf.read_bytes() if pdf.exists() else b""
    run.check("pdf is a PDF with several pages", pdf_bytes[:5] == b"%PDF-" and ans_b["pdf"].get("pages", 0) >= 3, ans_b["pdf"])
    run.check("a stale handle is refused", "No element 999.1" in ans_b["stale"].get("error", ""), ans_b["stale"])

    # C reuses A's session id after B ended it, so the page gets the same preview origin: everything A's page stored must be gone.
    c_id = a_id
    reqs_c, ans_c, log_c, status_c, out_c, _ = phase(c_id, [("text", ["text", "site/page.html"])], files, folder, extra=extra)
    run.check("phase C ran to the end", status_c == "0", status_c)
    text_c = ans_c["text"].get("text", "")
    run.check("same origin, next session: localStorage, IndexedDB and Cache Storage are gone", all(w in text_c for w in ("store: none", "idb: new", "cache: none")), text_c[:400])
    run.check("service workers are refused", "sw: refused" in text_phone and "sw: refused" in text_c, [text_phone[:300], text_c[:300]])

    live_phase(run, folder, stamp)

    # P: the phone's picture of a page (AcpPreview, GET .../preview), drawn by the same browser with no session of an agent: the page's scripts, its own folder, the address
    # rule, a hard link refused, a long page cut with a line saying so, the time cap, and a browser that is not left stuck by a timeout.
    p_id = f"p-{stamp}"
    adb("shell", f"run-as {PACKAGE} sh -c 'mkdir -p files/browsertest/{p_id}/prev && echo outside > files/browsertest/{p_id}-outside.txt'")
    # A second link to a file outside the folder: Android's protected hardlinks refuse it to the shell on some images (API 37: "Permission denied"). That platform refusal alone is a skipped check, said so
    # in a note; any other failure of the setup fails, and a link that was made is proven an inode of two links before its refusal is credited.
    link_out = adb("shell", f"run-as {PACKAGE} sh -c 'ln files/browsertest/{p_id}-outside.txt files/browsertest/{p_id}/prev/hard.txt 2>&1; echo status=$?'", check=False)
    link_status = int((re.findall(r"status=(\d+)", link_out) or ["-1"])[-1])
    p_files = {"prev/page.html": PREVIEW_PAGE.encode(), "prev/style.css": STYLE.encode(), "prev/data.txt": b"plain data\n", "prev/tall.html": TALL_PAGE.encode()}
    first, first_dir = preview(p_id, "prev/page.html", folder, files=p_files)
    run.row({"type": "preview", "page": "prev/page.html", "result": {k: v for k, v in first.items() if k != "text"}})
    run.check("a page is drawn for the phone", bool(first.get("ok")) and first.get("title") == "PBA preview test", first)
    tiles = sorted(first_dir.glob("tile-*.png"), key=lambda t: int(re.search(r"(\d+)", t.name).group(1)))
    tile_info = [png_info(t.read_bytes()) for t in tiles]
    run.check("the pictures are 780 px wide with the heights the answer gives; the red canvas is in the first (not a blank page)",
              bool(tiles) and len(tiles) == len(first.get("heights", [])) and all(i and i[0] == 780 and i[1] == h for i, h in zip(tile_info, first.get("heights", []))) and tile_info[0][2], [tile_info, first.get("heights")])
    run.check("a short page at a phone's width is not cut, and its pictures are at most 1500 px high", first.get("page_cut") is False and first.get("width") == 780 and all(h <= 1500 for h in first.get("heights", [9999])), first)
    words = first.get("text", "")
    run.check("the page's text has the value only JavaScript computes, and the stylesheet of its folder loaded", "js: value-42017" in words and "css: loaded" in words, words[:300])
    run.check("the page read a file of its own folder", "data: plain data" in words, words[:300])
    if link_status == 0:
        stats = adb("shell", f"run-as {PACKAGE} sh -c 'stat -c \"%i %h\" files/browsertest/{p_id}-outside.txt files/browsertest/{p_id}/prev/hard.txt 2>&1'", check=False).split("\n")
        stats = [line for line in stats if line.strip()]
        same = len(stats) == 2 and stats[0] == stats[1] and stats[0].split()[1] == "2"
        run.check("the hard-link fixture exists: the two names are one inode with two links, as the page ran", same, stats)
        run.check("a hard link to a file outside the folder is not served to the page", same and "hard: 404" in words, words[:300])
    elif "Permission denied" in link_out or "Operation not permitted" in link_out:
        run.row({"type": "note", "name": "hard link not made", "note": "the platform refuses the shell a hard link here (" + link_out.strip()[:80] + "); the refusal is checked by the broker's own tests (HostPreviewTest) only"})
    else:
        run.check("the hard-link fixture could be set up (any refusal other than the platform's own fails)", False, link_out.strip()[:200])
    run.check("the page's request to the job server's loopback port was refused", "net: refused" in words, words[:300])
    run.check("the phone's call took well under its time cap", first.get("millis", 99999) < 20000, first.get("millis"))
    again, _ = preview(p_id, "prev/page.html", folder)
    run.check("the same page again: nothing a page stored survives the call (a fresh browser each time)", "store: none" in again.get("text", "") and "store: none" in words, [again.get("text", "")[:200], words[:200]])
    tall, tall_dir = preview(p_id, "prev/tall.html", folder)
    tall_tiles = sorted(tall_dir.glob("tile-*.png"), key=lambda t: int(re.search(r"(\d+)", t.name).group(1)))
    rows = []
    last_info = png_info(tall_tiles[-1].read_bytes(), rows=rows, channel=2) if tall_tiles else None
    run.row({"type": "preview", "page": "prev/tall.html", "result": {k: v for k, v in tall.items() if k != "text"}})
    run.check("a page of 9,000 px is cut after 8 pictures, each at most 1500 px, and says so", bool(tall.get("ok")) and tall.get("page_cut") is True and len(tall_tiles) == 8
              and all(h <= 1500 for h in tall.get("heights", [0])) and last_info and last_info[0] == 780, [tall.get("heights"), tall.get("page_cut"), last_info])
    bottom = rows[-3] if rows else b""
    run.check("the last picture of a cut page ends with the grey band (its bottom rows are one light grey; the page's own gradient is bluer there)", bool(bottom) and all(222 <= b <= 242 for b in bottom), list(bottom[:10]))
    missing, _ = preview(p_id, "prev/missing.html", folder)
    run.check("a page that is not there is a plain failure", missing.get("ok") is False and missing.get("why") == "FAILED", missing)
    late, _ = preview(p_id, "prev/page.html", folder, millis=1)
    run.check("a call whose time is up answers TIMEOUT at once", late.get("ok") is False and late.get("why") == "TIMEOUT" and late.get("millis", 99999) < 10000, late)
    after_late, _ = preview(p_id, "prev/page.html", folder)
    run.check("the browser works again after a timeout", bool(after_late.get("ok")) and "js: value-42017" in after_late.get("text", ""), {k: v for k, v in after_late.items() if k != "text"})
    # A page that never lets go of its thread: the call ends by its own time (5 s here, the wait for the renderer included, never one fixed 20 s wait of the main thread), the cleanup that follows
    # has its own bound, and the next call is served after it (or, if the cleanup could not be confirmed, refused with the plain sentence: never left waiting).
    # The phone's Cancel (1 ms after the request): the call is dropped before anything is drawn (CANCELLED, at once), and the browser serves the next call.
    cancelled, _ = preview(p_id, "prev/page.html", folder, cancel_after=1)
    run.check("a call whose phone has gone is dropped before it draws anything (CANCELLED, well under its time)", cancelled.get("ok") is False and cancelled.get("why") == "CANCELLED" and cancelled.get("millis", 99999) < 5000, cancelled)
    after_cancel, _ = preview(p_id, "prev/page.html", folder)
    run.check("the browser serves the next call after a Cancel", bool(after_cancel.get("ok")) and "js: value-42017" in after_cancel.get("text", ""), {k: v for k, v in after_cancel.items() if k != "text"})
    # An SVG picture (the owner's review of 27 November 2026): drawn through the same call as a page, but never loaded as a document, so none of its scripts runs. The SVG's script would turn the
    # green square red and reach for the loopback port; the same drawing placed in a page (the positive control) does run it and comes out red. The picture has no text of its own.
    svg_body = ('<rect id="r" width="200" height="100" fill="#00aa00"/><script>document.getElementById("r").setAttribute("fill", "#ff0000");'
                'fetch("https://127.0.0.1:8766/v1/health").then(function () { document.title = "reached"; });</script>')
    svg_files = {"prev/art.svg": f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 100" width="200" height="100">{svg_body}</svg>'.encode(),
                 "prev/control.html": f'<!doctype html><meta charset="utf-8"><body style="margin:0"><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 100" width="780" height="390">{svg_body}</svg></body>'.encode()}
    drawn_svg, svg_dir = preview(p_id, "prev/art.svg", folder, files=svg_files)
    svg_tiles = sorted(svg_dir.glob("tile-*.png"), key=lambda t: int(re.search(r"(\d+)", t.name).group(1)))
    svg_info = png_info(svg_tiles[0].read_bytes(), colours=True) if svg_tiles else None
    run.check("an SVG is drawn as a picture 780 px wide with no text of its own", bool(drawn_svg.get("ok")) and svg_info is not None and svg_info[0] == 780 and not drawn_svg.get("text"), {k: v for k, v in drawn_svg.items() if k != "text"})
    run.check("the SVG's own script did not run: its square is still green, not red", svg_info is not None and svg_info[3][1] and not svg_info[2], svg_info)
    run.check("the SVG filled the picture's width and kept its shape (780 x 390)", bool(svg_tiles) and svg_info is not None and svg_info[:2] == (780, drawn_svg.get("heights", [0])[0]) and abs(svg_info[1] - 390) <= 4, [svg_info, drawn_svg.get("heights")])
    control, control_dir = preview(p_id, "prev/control.html", folder, files=None)
    control_tiles = sorted(control_dir.glob("tile-*.png"), key=lambda t: int(re.search(r"(\d+)", t.name).group(1)))
    control_info = png_info(control_tiles[0].read_bytes(), colours=True) if control_tiles else None
    run.check("positive control: the same drawing inside a page does run its script (red), so the green above is the SVG's containment", control_info is not None and control_info[2], control_info)
    after_svg, _ = preview(p_id, "prev/page.html", folder)
    run.check("a page is drawn normally after an SVG (nothing of it is left)", bool(after_svg.get("ok")) and "js: value-42017" in after_svg.get("text", ""), {k: v for k, v in after_svg.items() if k != "text"})
    broken, _ = preview(p_id, "prev/bad.svg", folder, files={"prev/bad.svg": b"this is not a picture"})
    run.check("an SVG that does not decode is a failed draw (FAILED), not a blank picture", broken.get("ok") is False and broken.get("why") == "FAILED", broken)
    after_broken, _ = preview(p_id, "prev/page.html", folder)
    run.check("a page is drawn normally after a broken SVG", bool(after_broken.get("ok")) and "js: value-42017" in after_broken.get("text", ""), {k: v for k, v in after_broken.items() if k != "text"})
    spin_started = time.monotonic()
    spin, _ = preview(p_id, "prev/spin.html", folder, files={"prev/spin.html": b"<!doctype html><title>spin</title><script>while (true) {}</script>"}, millis=5000)
    run.check("a page that never lets go answers inside its time plus the 3 s grace, not after a fixed 20 s wait", spin.get("ok") is False and spin.get("why") in ("TIMEOUT", "FAILED") and spin.get("millis", 99999) < 9500, spin)
    after_spin, _ = preview(p_id, "prev/page.html", folder)
    run.check("the next call after it is served: the cleanup was bounded (it ran, or failed closed with the plain sentence)",
              bool(after_spin.get("ok")) or (after_spin.get("why") == "UNAVAILABLE" and "closed until" in after_spin.get("message", "")),
              {k: v for k, v in after_spin.items() if k != "text"})
    # The wait the cleanup of the spin call put on the call after it, measured on its own (the app's clock from the start of the call, so no adb start or poll is in it): behind the cleanup
    # (at most the 8 s of CLEANUP_MILLIS, a second of slack) and, when the browser is still open, the draw the same page took before. A page that never lets go cannot be wiped, so the
    # browser may then be closed for good (UNAVAILABLE, answered once the cleanup has ended): the wait is bounded either way.
    allowed = 9000 + (after_cancel.get("millis", 0) if after_spin.get("ok") else 0)
    run.check("the call after the spin waited at most one cleanup budget (8 s + 1 s of slack) behind it", after_spin.get("millis", 99999) < allowed, {"after_spin": after_spin.get("millis"), "plain": after_cancel.get("millis"), "allowed": allowed})
    both = time.monotonic() - spin_started
    run.check("both calls together took under 60 s: the 5 s call, at most 3 s of grace, a cleanup of at most 8 s, and the next call (each also pays the adb start and a 2 s poll)", both < 60, round(both, 1))
    after_preview_phase(run, folder, stamp)
    adb("shell", f"run-as {PACKAGE} rm -f files/browsertest/{p_id}-outside.txt", check=False)
    stop.set(); time.sleep(0.3)
    # Note: the probe port is not 443, so the port rule refuses these before the address rule; tests/BrowserRulesCheck.java covers the
    # address rule itself. The positive control shows the listener does count a connection that is made.
    run.check("the page never connected to the probe on the device's 127.0.0.1", not hits, len(hits))
    stop.clear(); threading.Thread(target=count, daemon=True).start()
    adb("shell", f"echo x | nc -w 2 127.0.0.1 {probe_port}", check=False); time.sleep(1); stop.set(); time.sleep(0.3)
    run.check("positive control: a shell connection to the probe is counted", len(hits) >= 1, len(hits))
    adb("reverse", "--remove", f"tcp:{probe_port}", check=False)
    client_txt = (out_c / "client.txt").read_text(errors="replace") if (out_c / "client.txt").exists() else ""
    client_ok = "js: value-42017" in client_txt and "client exit=0" in client_txt
    if abi.startswith("arm64"):
        run.check("the real client (toolset Python) prints the page text", client_ok, client_txt[:300])
    else:
        run.row({"type": "note", "name": "real client on an x86_64 emulator", "ran": client_ok, "output": client_txt[:400]})

    bins = adb("shell", f"run-as {PACKAGE} ls files/pba-bin", check=False)
    run.check("the command files are in files/pba-bin", "pba-browser" in bins and "pba_browser.py" in bins, bins)
    sockets = adb("shell", "cat /proc/net/unix | grep -c webview_devtools_remote", check=False).strip()
    run.row({"type": "note", "webview_devtools_sockets": sockets, "note": "the lab build is debuggable, so WebView opens its debug socket by itself"})
    run.row({"type": "summary", "pass": run.failed == 0, "failed": run.failed, "api": api, "abi": abi, "evidence": str(folder)})
    print(("PASS" if run.failed == 0 else f"FAIL ({run.failed})") + f"  evidence {folder}")
    return 0 if run.failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
