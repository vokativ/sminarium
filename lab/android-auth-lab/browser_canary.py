#!/usr/bin/env python3
"""One Claude Code canary for pba-browser (D77, docs/BROWSER.md): the agent makes an HTML page and looks at it. Uses one prompt of the
Claude subscription; run it once per change to the browser, on the tablet, inside one install-and-test hold:

    scripts/install-and-test --apk <auth-lab.apk> -- python3 lab/android-auth-lab/browser_canary.py --output <new-file>.jsonl

Starts the app's job server (no test mode), reads its token with run-as into memory (never printed), forwards a free port, submits one
`claude` job and downloads its work folder. PASS (files on disk, never the agent's words alone): the job exited 0 and not timed out, no
stray process; `look.png` (or tiles `look-N.png`) exists and is a PNG 780 px wide (phone width); `seen.txt` exists, names the page's
title and describes at least two of the three bar colours the page's JavaScript draws (red, green, blue), which the agent can only know
from the picture or the code it wrote, and the PNGs, decoded, hold red, green and blue pixels (the page was drawn, not a blank picture).
The prompt names the colours, so those words alone do not prove the agent looked; the real proof is `code.txt`: badge.html's script
draws a 4-digit number it picks at random while it renders, the verifier reads it back from `badge.png`'s pixels, and the agent must
write the same number; the agent's own words are kept for a person to read.
"""
import argparse
import hashlib
import datetime
import json
import os
import pathlib
import re
import struct
import subprocess
import sys
import tarfile
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "client"))
from jobclient import JobClient  # noqa: E402
from browser_test import png_info  # noqa: E402

PACKAGE = "com.vokativ.phoneagent.authlab"
SEGMENTS = {"0": "abcdef", "1": "bc", "2": "abged", "3": "abgcd", "4": "fgbc", "5": "afgcd", "6": "afgedc", "7": "abc", "8": "abcdefg", "9": "abfgcd"}
# Segment centres in CSS px relative to a digit's top-left (x0, y0): width 40, height 80, stroke 8.
CENTRES = {"a": (20, 4), "b": (36, 22), "c": (36, 58), "d": (20, 76), "e": (4, 58), "f": (4, 22), "g": (20, 40)}

# The number exists only in the rendered page: the page's script draws four digits it picks with crypto.getRandomValues while it runs,
# so neither the prompt, nor any file, nor the page's source holds it. The verifier reads the digits back from badge.png's pixels and
# compares them with code.txt.
BADGE = """<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"><title>Badge</title></head>
<body style="margin:0;background:#fff"><canvas id="c" width="300" height="120" style="display:block;width:300px;height:120px"></canvas>
<script>
var seg = {0:"abcdef",1:"bc",2:"abged",3:"abgcd",4:"fgbc",5:"afgcd",6:"afgedc",7:"abc",8:"abcdefg",9:"abfgcd"};
var r = {a:[8,0,24,8], g:[8,36,24,8], d:[8,72,24,8], f:[0,8,8,32], b:[32,8,8,32], e:[0,40,8,32], c:[32,40,8,32]};
var x = document.getElementById("c").getContext("2d"); x.fillStyle = "#000"; x.fillRect(0, 0, 300, 120); x.fillStyle = "#fff";
var n = new Uint32Array(4); crypto.getRandomValues(n);
for (var i = 0; i < 4; i++) { var d = n[i] % 10, x0 = 20 + 60 * i, y0 = 20;
  seg[d].split("").forEach(function (s) { var q = r[s]; x.fillRect(x0 + q[0], y0 + q[1], q[2], q[3]); }); }
</script></body></html>"""


def read_badge(path):
    """The four digits drawn in badge.png (a phone-width shot: 2 output px per CSS px), or None."""
    rows = []
    try:
        info = png_info(path.read_bytes(), rows=rows)
    except Exception:  # a broken or unsupported PNG is a failed check, not a crash before the results row
        return None
    if not info or info[0] != 780 or len(rows) < int(120 * 780 / 390):
        return None
    scale = info[0] / 390
    lookup = {v: k for k, v in SEGMENTS.items()}
    code = ""
    for i in range(4):
        lit = "".join(sorted(s for s, (cx, cy) in CENTRES.items()
                             if rows[int((20 + cy) * scale)][int((20 + 60 * i + cx) * scale)] > 128))
        digit = next((k for k, v in SEGMENTS.items() if "".join(sorted(v)) == lit), None)
        if digit is None:
            return None
        code += digit
    return code


PROMPT = (
    "Make a small web page index.html in this folder: the title 'Fruit prices 2026', a table of three fruits with prices, and below it a bar "
    "chart drawn with JavaScript on a <canvas>: one red, one green and one blue bar. Then look at the page the way a phone shows it: run "
    "`pba-browser shot index.html -o look.png` (it prints the picture's path; `pba-browser --help` explains it) and open that picture "
    "with your image tool. Write into seen.txt three or four sentences on what you saw in the picture: the title, the table and the "
    "colours of the bars, and anything that looks wrong. Finally take a picture of badge.html (already in this folder) with "
    "`pba-browser shot badge.html -o badge.png`, look at it, and write the 4-digit number it shows into code.txt. Then reply DONE."
)


def adb(*args, timeout=60):
    return subprocess.run(["adb", *args], capture_output=True, text=True, timeout=timeout)


def png_size(path):
    data = path.read_bytes()[:24]
    return struct.unpack(">II", data[16:24]) if data[:8] == b"\x89PNG\r\n\x1a\n" else None


def colours_drawn(shots):
    """(red, green, blue) seen anywhere in the pictures: a blank or unrendered PNG has none of them."""
    found = [False, False, False]
    for path in shots:
        info = png_info(path.read_bytes(), colours=True)
        if info:
            found = [a or b for a, b in zip(found, info[3])]
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", required=True)
    parser.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args()
    if os.path.exists(args.output):
        sys.exit(f"{args.output} exists: use a new file")
    adb("shell", f"am start -f 0x10008000 -n {PACKAGE}/.AuthLabActivity --es action jobserver")
    token = ""
    for _ in range(30):
        time.sleep(2)
        token = adb("exec-out", "run-as", PACKAGE, "cat", "files/jobserver/token").stdout.strip()
        if re.fullmatch(r"[0-9a-f]{64}", token):
            break
    if not re.fullmatch(r"[0-9a-f]{64}", token):
        sys.exit("no job server token")
    # adb picks the local port itself (tcp:0) and prints it, so no other program can take it in between; a failed forward stops here,
    # before the token is ever sent.
    done = adb("forward", "tcp:0", "tcp:8766")
    if done.returncode != 0 or not done.stdout.strip().isdigit():
        sys.exit(f"adb forward failed: {done.stdout}{done.stderr}")
    port = int(done.stdout.strip())
    try:
        client = JobClient(f"http://127.0.0.1:{port}", token=token)
        started = time.monotonic()
        job_id = client.submit("claude", PROMPT, timeout=args.timeout, files={"badge.html": BADGE.encode()})
        job = client.wait(job_id, limit=args.timeout + 120)
        folder = pathlib.Path(tempfile.mkdtemp(prefix="browser-canary-"))
        client.download(job_id, folder / "work.tar")
        with tarfile.open(folder / "work.tar") as tar:
            tar.extractall(folder / "work", filter="data")
    finally:
        adb("forward", "--remove", f"tcp:{port}")
    work = folder / "work"
    shots = sorted(p for p in work.rglob("look*.png"))
    sizes = [png_size(p) for p in shots]
    seen_path = next(iter(work.rglob("seen.txt")), None)
    seen = seen_path.read_text(errors="replace") if seen_path else ""
    badge_path = next(iter(work.rglob("badge.png")), None)
    badge_code = read_badge(badge_path) if badge_path else None
    # The app's own record of the pictures pba-browser wrote (files/browser-shots.jsonl, outside the job's folder): badge.png must be one
    # of them, drawn from the badge.html this runner supplied (its SHA-256 as served), not an image made some other way.
    record = adb("exec-out", "run-as", PACKAGE, "cat", "files/browser-shots.jsonl").stdout
    page_sha = hashlib.sha256(BADGE.encode()).hexdigest()
    png_sha = hashlib.sha256(badge_path.read_bytes()).hexdigest() if badge_path else None
    recorded = False
    for line in record.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("page_sha256") == page_sha and any(s.get("sha256") == png_sha for s in row.get("shots", [])):
            recorded = True
    code_path = next(iter(work.rglob("code.txt")), None)
    code_answer = re.sub(r"\D", "", code_path.read_text(errors="replace")) if code_path else ""
    colours = sum(1 for c in ("red", "green", "blue") if re.search(rf"\b{c}\b", seen, re.I))
    checks = {
        "job exited 0, not timed out": job.get("state") == "exited" and job.get("exit") == 0 and not job.get("timed_out"),
        "no stray process (an explicit 0)": job.get("stray_processes_killed") == 0,
        "the screenshot exists at phone width (780 px)": bool(sizes) and all(s and s[0] == 780 for s in sizes),
        "the picture really shows the chart: red, green and blue pixels decoded from the PNGs": all(colours_drawn(shots)),
        "seen.txt names the title": "fruit prices" in seen.lower(),
        "badge.png exists and its drawn digits can be read": badge_code is not None,
        "the app recorded badge.png as drawn by pba-browser from the supplied badge.html": recorded,
        "code.txt holds the number drawn in badge.png (picked at random while the page rendered)": badge_code is not None and code_answer == badge_code,
        "seen.txt describes the bar colours (2 of 3 at least)": colours >= 2,
    }
    passed = all(checks.values())
    row = {"type": "browser_canary", "utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "job": job_id,
           "harness": "claude", "pass": passed, "checks": checks, "seconds": round(time.monotonic() - started, 1), "shots": [str(p) for p in shots],
           "sizes": sizes, "seen": seen[:2000], "job_status": job, "evidence": str(folder)}
    with open(args.output, "a") as out:
        out.write(json.dumps(row) + "\n")
    for name, ok in checks.items():
        print(("PASS " if ok else "FAIL ") + name)
    print("seen.txt:\n" + seen)
    print(("PASS" if passed else "FAIL") + f"  evidence {folder}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
