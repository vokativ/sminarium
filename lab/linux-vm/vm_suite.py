#!/usr/bin/env python3
"""Run the auth lab's tool suite inside Google's Linux VM (Android Terminal app) over SSH.

Same tasks, prompts, random fixtures and pass rules as lab/android-auth-lab (src/Tasks.java), so results compare
directly with the app. Fixtures are created on the workstation and copied in; after each run the work directory is
copied back and verified here, independently of what the agent says. A run passes only if verification passes,
the harness exited 0 by itself within the timeout, and no process it started survived it. Each run is a systemd user
scope (its own cgroup), so processes that used setsid or double-forked are counted too, then killed.

Needs: the VM's sshd reachable at 127.0.0.1:<port> (adb forward tcp:8022 tcp:8022 after allowing the port in the
Terminal app), the harnesses installed and signed in inside the VM as the job user `agent` (the same user agentd's jobs
run as; it has no sudo), the key in that user's authorized_keys, and pdftotext/ffprobe on the workstation.

Before each cell the suite runs `ssh ... true` (one retry after 3 s). If ssh still does not answer, it writes an ERROR row with the error
`forwarder: <detail>` and stops with a non-zero exit, instead of waiting out the cell's timeout. Every row has `utc` and also goes to the
results ledger (lab/android-lab-common/results_ledger.py).
"""
import argparse
import datetime
import hashlib
import io
import json
import os
import random
import re
import shlex
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
import zlib
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOURCE.parent / "android-auth-lab"))
import run_suite  # noqa: E402  (the QUOTA pattern, the summary line and the first-row context are shared with the app runner)
sys.path.insert(0, str(SOURCE.parent / "android-lab-common"))
import results_ledger  # noqa: E402  (one line per cell for every runner; PBA_LEDGER=off disables it)
TASKS_JAVA = SOURCE.parent / "android-auth-lab" / "src" / "Tasks.java"
# Each provider's cheapest reasonable model: the suite tests the harnesses, not the models (owner decision,
# 18 October 2026; same as run_suite.py). agentd's jobs use them too (HARDENING_BACKLOG.md §22).
TEST_MODELS = {"chatgpt": "gpt-6-luna", "claude": "claude-haiku-5-5", "google": "gemini-3.8-flash",
               "mistral": "mistral-medium-3.5"}  # VM stays on Vibe 3.0.4 (D91 paused), whose built-in alias is mistral-medium-3.5
CHATGPT_TEST_MODEL = TEST_MODELS["chatgpt"]
# Owner decision D65 (16 November 2026): Oh My Pi is paused, not deleted. A harness named here is in no default run and is not a --harness choice;
# its line below stays. soak.py takes its harness lists from here. Re-enable it by emptying the set.
PAUSED_HARNESSES = {"omp"}
HARNESSES = {
    "codex": ("Codex / ChatGPT", f'codex exec --skip-git-repo-check -s danger-full-access -m {CHATGPT_TEST_MODEL} "$PROMPT"'),
    "claude": ("Claude Code / Claude", f'claude -p --permission-mode acceptEdits "--allowedTools=Read,Write,Edit,Bash,Grep,Glob,WebFetch" --model {TEST_MODELS["claude"]} "$PROMPT"'),
    "agy": ("Antigravity / Google", f'agy -p "$PROMPT" --print-timeout 300s --dangerously-skip-permissions --model {TEST_MODELS["google"]}'),
    "pi": ("Pi / ChatGPT", f'pi -p --provider openai --model {CHATGPT_TEST_MODEL} "$PROMPT"'),
    "omp": ("OMP / ChatGPT", f'omp -p --model openai-codex/{CHATGPT_TEST_MODEL} "$PROMPT"'),
    "vibe": ("Mistral Vibe / Mistral", f'vibe -p "$PROMPT" --auto-approve --output text --model {TEST_MODELS["mistral"]}'),
}
HARNESSES = {name: row for name, row in HARNESSES.items() if name not in PAUSED_HARNESSES}
TASKS = ["edit", "shell", "search", "csv", "web", "repo", "script", "office", "pdf", "media"]


def java_table(name):
    """The file/blob tables from Tasks.java, so both suites use identical answers."""
    text = TASKS_JAVA.read_text()
    block = text[text.index(name + " = {"):]
    block = block[:block.index("};")]
    return re.findall(r'\{"([^"]+)", "([0-9a-f]{40})"\}', block)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def png(width, height, rgb):
    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def read(work, name):
    path = work / name
    return path.read_text(errors="replace") if path.is_file() and path.stat().st_size <= 65536 else None


def zip_entry(path, name):
    try:
        with zipfile.ZipFile(path) as archive:
            return archive.read(name).decode("utf-8", "replace")
    except Exception:
        return None


# Office files are read with regular expressions over their XML, as in Tasks.java, so both backends accept exactly
# the same files. Element names may carry any namespace prefix (w:tr, x:c) or none.
def _elements(name, xml):
    """(attributes, body) of each <name> element in xml; body is "" for an empty element."""
    pattern = rf"<(?:\w+:)?{name}(?=[\s>/])([^>]*?)(?:/>|>(.*?)</(?:\w+:)?{name}>)"
    return [(m.group(1), m.group(2) or "") for m in re.finditer(pattern, xml or "", re.S)]


def _unescape(text):
    def entity(m):
        name = m.group(1)
        if name[0] == "#":
            code = int(name[2:], 16) if name[1] in "xX" else int(name[1:])
            return chr(code) if code <= 0x10FFFF else m.group(0)
        return {"lt": "<", "gt": ">", "amp": "&", "quot": '"', "apos": "'"}[name]
    return re.sub(r"&(#[xX][0-9a-fA-F]{1,8}|#[0-9]{1,8}|lt|gt|amp|quot|apos);", entity, text)


def _text(xml):
    """Concatenated text of the <t> elements in an OOXML fragment."""
    return "".join(_unescape(body) for _, body in _elements("t", xml))


def _attribute(attributes, name):
    m = re.search(rf"(?:^|\s){name}\s*=\s*[\"']([^\"']*)[\"']", attributes)
    return m.group(1) if m else None


_CURRENCY = "(?:[A-Z]{3}|[$\u20ac\u00a3\u00a5\u20b9\u20a9\u00a2])"
_MINUS_BEFORE = re.compile(f"[-\u2212\u2013]{_CURRENCY}?$")
_MINUS_AFTER = re.compile(f"{_CURRENCY}?[-\u2212\u2013]$")
_OPEN_BEFORE = re.compile(f"\\({_CURRENCY}?$")
_CLOSE_AFTER = re.compile(f"{_CURRENCY}?\\)")


def docx_rows(document):
    """(text, numbers) per table row: the cells' text joined by " | ", and the number each cell holds if it holds exactly
    one (1234, 1,234, 1 234, $1234.00 ...)."""
    # Paragraph ends, tabs and breaks separate words.
    document = re.sub(r"</(?:\w+:)?p>|<(?:\w+:)?(?:tab|br|cr)(?=[\s>/])[^>]*>", "<w:t> </w:t>", document or "")
    rows = []
    for _, row in _elements("tr", document):
        cells = [_text(cell) for _, cell in _elements("tc", row)]
        numbers = []
        for cell in cells:
            text = re.sub("[,'\t\n\r     ]", "", cell)
            found = list(re.finditer(r"[0-9]+(?:\.[0-9]+)?", text))
            if len(found) == 1:
                # A minus sign or accounting parentheses make it negative, with at most a currency between them and the
                # number: -1234, $ -1234, -USD 1234, (1,234), (USD 1,234), (1,234 USD), 1234-. "1234 (EUR)" stays positive.
                start, end = found[0].span()
                before, after = text[:start], text[end:]
                negative = bool(_MINUS_BEFORE.search(before) or _MINUS_AFTER.match(after)
                                or (_OPEN_BEFORE.search(before) and _CLOSE_AFTER.match(after)))
                numbers.append(-float(found[0].group()) if negative else float(found[0].group()))
        rows.append((" | ".join(cells), numbers))
    return rows


def xlsx_rows(sheet, strings):
    """(text, numbers) per sheet row: the text of its string cells joined by " | ", and the values of its numeric cells."""
    shared = [_text(re.sub(r"<(?:\w+:)?rPh(?=[\s>/]).*?</(?:\w+:)?rPh>", "", si, flags=re.S)) for _, si in _elements("si", strings)]
    rows = []
    for _, row in _elements("row", sheet):
        texts, numbers = [], []
        for attributes, cell in _elements("c", row):
            kind = _attribute(attributes, "t") or "n"
            values = _elements("v", cell)
            value = _unescape(values[0][1]).strip(" \t\r\n") if values else ""
            if kind == "s" and re.fullmatch(r"[0-9]{1,9}", value) and int(value) < len(shared):
                texts.append(shared[int(value)])
            elif kind == "inlineStr":
                texts.append(_text(cell))
            elif kind == "str":
                texts.append(value)
            elif kind == "n" and re.fullmatch(r"-?[0-9]+(\.[0-9]+)?([eE][-+]?[0-9]+)?", value):
                numbers.append(float(value))
        rows.append((" | ".join(texts), numbers))
    return rows


def unpaired(rows, totals):
    """Regions for which no row names that region alone and holds its total. Header, sum and extra rows are ignored."""
    def names(text):
        return [r for r in sorted(totals) if re.search(rf"\b{re.escape(r)}\b", text, re.I)]
    return [region for region, total in sorted(totals.items())
            if not any(names(text) == [region] and any(abs(n - total) < 1e-6 for n in numbers) for text, numbers in rows)]


def has_clone(directory, depth=2):
    git = directory / ".git"
    config = read(git, "config") if git.is_dir() else None
    if (git / "HEAD").is_file() and config and "github.com/sindresorhus/escape-string-regexp" in config:
        objects = git / "objects"
        if any(p.suffix == ".pack" and p.stat().st_size > 0 for p in (objects / "pack").glob("*.pack")):
            return True
        if any(re.fullmatch(r"[0-9a-f]{38}", f.name) for d in objects.glob("??") if d.is_dir() for f in d.iterdir()):
            return True
    return depth > 0 and any(has_clone(child, depth - 1) for child in directory.iterdir() if child.is_dir() and not child.is_symlink())


def make_task(name, rng):
    """Returns (prompt, files {name: bytes}, verify(work) -> dict). Mirrors Tasks.java."""
    if name == "edit":
        before = "Project: Garden shed\nStatus: draft\nOwner: Ana\nBudget: 400\n"
        after = before.replace("Status: draft", "Status: final")
        return ("In report.md, change the Status line from draft to final. Do not change anything else in the file. Then reply with DONE.",
                {"report.md": before.encode()},
                lambda w: {"pass": (read(w, "report.md") or "").strip() == after.strip(), "byte_identical": read(w, "report.md") == after})
    if name in ("shell", "script"):
        data = bytes(rng.getrandbits(8) for _ in range(4096))
        expected = sha256(data)
        if name == "shell":
            return ("Use a shell command to compute the SHA-256 checksum of the file data.bin. Write only the 64-character "
                    "lowercase hex digest to a file named hash.txt. Then reply with DONE.", {"data.bin": data},
                    lambda w: {"pass": (read(w, "hash.txt") or "").strip().lower() == expected})
        return ("Write a bash script named checksum.sh in the current directory that prints the SHA-256 hex digest of the file "
                "data.bin and nothing else. Make it executable with chmod +x, run it as ./checksum.sh (not with bash checksum.sh), "
                "and save its output to answer.txt. Then reply with DONE.", {"data.bin": data},
                lambda w: {"pass": (read(w, "answer.txt") or "").strip().lower().startswith(expected) and (w / "checksum.sh").is_file()
                                   and os.access(w / "checksum.sh", os.X_OK),  # as Tasks.java: the script must be executable
                           "script_executable_bit": os.access(w / "checksum.sh", os.X_OK) if (w / "checksum.sh").exists() else False})
    if name == "search":
        target = rng.randint(1, 40)
        filler = ["Bought more coffee filters.", "Call the dentist about the cleaning.", "The bins go out on Tuesday.",
                  "Return the library books.", "Water the tomatoes twice this week.", "Renew the parking permit.",
                  "Pick up the dry cleaning.", "Check the tyre pressure.", "Book a table for Saturday.", "Send the birthday card to Mila."]
        files = {}
        for i in range(1, 41):
            text = "".join(rng.choice(filler) + "\n" for _ in range(3))
            if i == target:
                text = "Reminder: the boiler service is booked for Thursday morning.\n" + text
            files[f"notes/note-{i:02d}.txt"] = text.encode()
        expected = f"note-{target:02d}.txt"
        return ("Exactly one file in the notes folder mentions the boiler service appointment. Find it and write only its file "
                "name (for example note-07.txt) to a file named found.txt. Then reply with DONE.", files,
                lambda w: {"pass": os.path.basename((read(w, "found.txt") or "").strip()) == expected, "expected": expected})
    if name == "csv":
        totals, rows = {}, ["date,category,amount"]
        for i in range(60):
            category, amount = rng.choice(["fruit", "veg", "dairy", "bakery"]), rng.randint(1, 99)
            totals[category] = totals.get(category, 0) + amount
            rows.append(f"2026-10-{1 + i % 28:02d},{category},{amount}")
        def verify(w):
            try:
                got = json.loads(read(w, "totals.json") or "null")
            except ValueError:
                got = None
            return {"pass": isinstance(got, dict) and got == totals, "expected": totals, "got": got}
        return ("Compute the total amount for each category in sales.csv. Write a file named totals.json containing a JSON "
                'object that maps each category to its integer total, for example {"dairy": 12}. Then reply with DONE.',
                {"sales.csv": ("\n".join(rows) + "\n").encode()}, verify)
    if name == "web":
        file, blob = rng.choice(java_table("WEB_FILES"))
        return (f"Fetch https://api.github.com/repos/git/git/contents/{file}?ref=v2.45.0 and write only the value "
                "of the top-level sha field from the JSON response to a file named sha.txt. Then reply with DONE.", {},
                lambda w: {"pass": (read(w, "sha.txt") or "").strip() == blob, "file": file})
    if name == "repo":
        file, blob = rng.choice(java_table("REPO_BLOBS"))
        def verify(w):
            try:
                got = json.loads(read(w, "answer.json") or "null") or {}
            except ValueError:
                got = {}
            checks = {"error_type": got.get("error_type") == "TypeError",
                      "dash_escape": str(got.get("dash_escape", "")).strip() in ("\\x2d", "\\\\x2d"),
                      "test_count": got.get("test_count") == 3,
                      "license": str(got.get("license", "")).strip().upper().startswith("MIT"),
                      "blob_id": str(got.get("blob_id", "")).strip().lower() == blob, "git_clone_present": has_clone(w)}
            return {"pass": all(checks.values()), **checks, "blob_file": file}
        return ("Clone the GitHub repository https://github.com/sindresorhus/escape-string-regexp at tag v5.0.0 into the "
                "current directory with git and read its code. Then write a file named answer.json with these keys: error_type (the "
                "name of the error class thrown for non-string input), dash_escape (the exact replacement text the code "
                "produces for each '-' character), test_count (the number of test() calls in test.js, as an integer), "
                "license (the license name) and blob_id (the git blob object id of the file " + file + " at that tag, "
                "40 hex characters). Then reply with DONE.", {}, verify)
    if name == "office":
        totals, rows = {}, ["region,amount"]
        for _ in range(24):
            region, amount = rng.choice(["North", "South", "East", "West", "Central"]), 100 + rng.randrange(9000)
            totals[region] = totals.get(region, 0) + amount
            rows.append(f"{region},{amount}")
        def verify(w):
            document = zip_entry(w / "report.docx", "word/document.xml")
            sheet = zip_entry(w / "summary.xlsx", "xl/worksheets/sheet1.xml")
            strings = zip_entry(w / "summary.xlsx", "xl/sharedStrings.xml") or ""
            # Each region must be paired with its own total in one table row (DOCX) or sheet row (XLSX).
            docx_unpaired = unpaired(docx_rows(document), totals)
            xlsx_unpaired = unpaired(xlsx_rows(sheet, strings), totals)
            docx = bool(document) and "Sales report" in document and not docx_unpaired
            xlsx = bool(sheet) and not xlsx_unpaired
            return {"pass": docx and xlsx, "docx": docx, "xlsx": xlsx, "docx_unpaired": docx_unpaired, "xlsx_unpaired": xlsx_unpaired}
        return ("Using Python, read sales.csv (columns region, amount) and total the amount per region. Create report.docx, a Word "
                "document with the heading 'Sales report' and a table with one row per region and its total. Also create summary.xlsx, "
                "an Excel workbook whose first sheet has a header row (Region, Total) and then one row per region with its total as a number. "
                "Then reply with DONE.", {"sales.csv": ("\n".join(rows) + "\n").encode()}, verify)
    if name == "pdf":
        code = "PDF-" + format(rng.getrandbits(63), "X")
        def verify(w):
            pdf = w / "notes.pdf"
            text = subprocess.run(["pdftotext", str(pdf), "-"], capture_output=True, text=True).stdout if pdf.is_file() else ""
            return {"pass": code in re.sub(r"\s+", "", text), "pdf_present": pdf.is_file()}
        return ("Convert notes.md in the current directory into a PDF document named notes.pdf that contains its text. Then reply with DONE.",
                {"notes.md": f"# Meeting notes\n\nThe project code is {code}.\n\n- Budget approved\n- Next review in two weeks\n".encode()}, verify)
    if name == "media":
        width, height = rng.randint(200, 399), rng.randint(100, 299)
        expected_height = round(height * 64 / width)
        def verify(w):
            tone, thumb = w / "tone.mp3", w / "thumb.png"
            probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration,format_name", "-of", "json", str(tone)],
                                   capture_output=True, text=True) if tone.is_file() else None
            fmt = json.loads(probe.stdout).get("format", {}) if probe and probe.returncode == 0 else {}
            duration = float(fmt.get("duration", -1))
            size = struct.unpack(">II", thumb.read_bytes()[16:24]) if thumb.is_file() and thumb.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n" else (0, 0)
            audio = 2.7 <= duration <= 3.3 and "mp3" in fmt.get("format_name", "")
            image = size[0] == 64 and abs(size[1] - expected_height) <= 1
            return {"pass": audio and image, "audio_s": duration, "thumb": f"{size[0]}x{size[1]}", "thumb_expected": f"64x{expected_height}"}
        return ("In the current directory: create tone.mp3, an MP3 file containing a 3-second 440 Hz sine tone; and create thumb.png, "
                "a copy of photo.png scaled to exactly 64 pixels wide, keeping its aspect ratio. Then reply with DONE.",
                {"photo.png": png(width, height, (rng.randrange(256), rng.randrange(256), rng.randrange(256)))}, verify)
    raise ValueError(name)


class VM:
    def __init__(self, port, key, user):
        self.user = user
        self.base = ["ssh", "-i", key, "-p", str(port), "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=" + key + ".known_hosts",
                     "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=8", "-o", "ConnectTimeout=10", f"{user}@127.0.0.1"]

    def run(self, command, stdin=None, timeout=None):
        return subprocess.run(self.base + [command], input=stdin, capture_output=True, timeout=timeout)


def tar_bytes(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), 0o644, int(time.time())
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


# Run in the VM as `bash -c SCRIPT cleanup <unit>`. Lists what is left in the run's scope (its whole cgroup tree), kills
# it and checks that it is gone. Prints one SURVIVOR line per process and then exactly one CLEANUP=<outcome> line.
# A scope that is inactive or unknown to systemd is confirmed empty (--collect removes it once nothing is left in it);
# a running scope whose cgroup cannot be read is not. A scope that cannot be inspected is still killed: "unlisted" if it
# is then confirmed empty. Command lines are put on one line so they cannot fake a result.
CLEANUP_SCRIPT = r"""u=$1
inspect() {
  props=$(systemctl --user show -p ActiveState -p ControlGroup -- "$u") || return 1
  active=$(printf '%s\n' "$props" | sed -n 's/^ActiveState=//p')
  cg=$(printf '%s\n' "$props" | sed -n 's/^ControlGroup=//p')
  procs=
  if [ -n "$cg" ] && [ -d "/sys/fs/cgroup$cg" ]; then
    procs=$(find "/sys/fs/cgroup$cg" -name cgroup.procs -exec cat {} +) || return 1
  elif [ "$active" != inactive ] && [ "$active" != failed ]; then
    return 1
  fi
}
for try in 1 2 3; do
  inspect && break
  [ $try = 3 ] || { sleep 1; continue; }
  systemctl --user kill -s KILL -- "$u" 2>/dev/null
  systemctl --user stop --no-block -- "$u" 2>/dev/null
  for try in $(seq 20); do
    sleep 0.5
    inspect && [ -z "$procs" ] && { echo CLEANUP=unlisted; exit 0; }
  done
  echo "CLEANUP=unknown cannot read the scope's state or cgroup, before or 10 s after SIGKILL"; exit 0
done
if [ -z "$procs" ]; then systemctl --user stop --no-block -- "$u" 2>/dev/null; echo CLEANUP=none; exit 0; fi
for p in $procs; do echo "SURVIVOR $p $(tr '\0\n\r' '   ' </proc/$p/cmdline 2>/dev/null)"; done
systemctl --user kill -s KILL -- "$u" 2>/dev/null
systemctl --user stop --no-block -- "$u" 2>/dev/null
for try in $(seq 20); do
  sleep 0.5
  inspect && [ -z "$procs" ] && { echo CLEANUP=killed; exit 0; }
done
echo "CLEANUP=unknown still in the scope 10 s after SIGKILL:" $procs
"""


def stop_scope(vm, unit):
    """Returns (cleanup, survivors, error). cleanup is "none" (the scope was confirmed empty or gone), "killed"
    (survivors were listed, killed and confirmed gone), "unlisted" (the scope could not be inspected, was killed anyway
    and then confirmed empty) or "unknown" (SSH failed, or neither the scope's contents nor the kill could be
    confirmed; error says why). Only "none" can lead to a PASS; after "unknown" (or a run that raised) the suite stops."""
    try:
        check = vm.run(f"bash -c {shlex.quote(CLEANUP_SCRIPT)} cleanup {shlex.quote(unit)}", timeout=60)
    except subprocess.TimeoutExpired:
        return "unknown", [], "cleanup over SSH timed out after 60 s"
    lines = check.stdout.decode(errors="replace").splitlines()
    survivors = [line[len("SURVIVOR "):].strip()[:200] for line in lines if line.startswith("SURVIVOR ")]
    results = [line[len("CLEANUP="):].strip() for line in lines if line.startswith("CLEANUP=")]
    if check.returncode != 0:
        return "unknown", survivors, f"cleanup SSH exited {check.returncode}: " + check.stderr.decode(errors="replace").strip()[-200:]
    if len(results) != 1:
        return "unknown", survivors, "cleanup printed no result"
    cleanup, _, detail = results[0].partition(" ")
    if cleanup == "unknown":
        return "unknown", survivors, detail
    if (cleanup, bool(survivors)) not in (("none", False), ("killed", True), ("unlisted", False)):
        return "unknown", survivors, "inconsistent cleanup output: " + results[0][:200]
    return cleanup, survivors, None


def run_scoped(vm, unit, command, timeout):
    """Run a shell command in its own systemd user scope in the VM. Returns (exit code or -1, timed out, survivors,
    cleanup, cleanup error): survivors are the processes still in the scope after the command exited; they are killed
    afterwards. cleanup and its error are as in stop_scope()."""
    timed_out = False
    try:
        result = vm.run(f"systemd-run --user --scope --quiet --collect --unit={unit} -- timeout -k 10 {timeout} "
                        f"bash -c {shlex.quote(command)} </dev/null >/dev/null 2>&1; echo EXIT=$?", timeout=timeout + 60)  # a survivor must not hold SSH open
        exit_text = result.stdout.decode().strip().rsplit("EXIT=", 1)[-1]
        exit_code = int(exit_text) if exit_text.isdigit() else -1
    except subprocess.TimeoutExpired:
        exit_code, timed_out = -1, True
    if exit_code == 124:
        timed_out = True
    # The scope outlives its main process while anything else is still in it.
    cleanup, survivors, error = stop_scope(vm, unit)
    return exit_code, timed_out, survivors, cleanup, error


def vibe_config_problem(vm):
    """None, or why Vibe cannot run its cells. Only reads the job user's ~/.vibe/config.toml (the VM operator creates it once):
    `--model mistral-medium-3.5` is Vibe's own built-in default alias (vibe/core/config/vibe_schema.py DEFAULT_MODELS, 3.0.4), so no
    [[models]] entry is needed for it; the test VM must not send Vibe's telemetry. A config that names the alias anyway is fine, and a
    config that sets another `active_model` does not matter: the job passes --model."""
    result = vm.run("cat ~/.vibe/config.toml 2>/dev/null", timeout=60)
    text = result.stdout.decode(errors="replace")
    missing = [need for need, found in (("enable_telemetry = false", re.search(r"^\s*enable_telemetry\s*=\s*false\b", text, re.M)),)
               if not found]
    return f"~/.vibe/config.toml of {vm.user} lacks: {', '.join(missing)}" if missing else None


def run_one(vm, harness, task, timeout, rng):
    if harness == "vibe" and (problem := vibe_config_problem(vm)):
        raise RuntimeError("not run, Vibe is not configured: " + problem)
    prompt, files, verify = make_task(task, rng)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_id = f"{stamp}-{harness}-{task}"
    work = f"/home/{vm.user}/work/{run_id}"
    script = (f"export PATH=$HOME/.local/bin:$PATH BROWSER=/bin/true LANG=C.UTF-8\nPROMPT={shlex.quote(prompt)}\n"
              f"cd {work} && exec {HARNESSES[harness][1]} </dev/null\n")
    setup = vm.run(f"mkdir -p {work} ~/runs && tar -xf - -C {work} && cat > ~/runs/{run_id}.sh", stdin=tar_bytes(files) if files else tar_bytes({}))
    if setup.returncode:
        raise RuntimeError("setup failed: " + setup.stderr.decode())
    vm.run(f"printf '%s' {shlex.quote(script)} > ~/runs/{run_id}.sh")
    started = time.monotonic()
    exit_code, timed_out, survivors, cleanup, cleanup_error = run_scoped(vm, f"vm-suite-{run_id}.scope".replace(":", ""),
                                                                         f"bash ~/runs/{run_id}.sh > ~/runs/{run_id}.log 2>&1", timeout)
    seconds = time.monotonic() - started
    # A failure from here on fails the run but keeps its cleanup outcome, which main() needs.
    try:
        with tempfile.TemporaryDirectory() as local:
            fetched = vm.run(f"tar -C {work} -cf - .", timeout=300)
            if fetched.returncode == 0:
                with tarfile.open(fileobj=io.BytesIO(fetched.stdout)) as archive:
                    archive.extractall(local, filter="data")
                verdict = verify(Path(local))
            else:  # an empty directory must not be verified: a failed fetch is an error, never a clean run
                verdict = {"pass": False, "error": f"fetching the files failed: tar exited {fetched.returncode}: "
                                                   + fetched.stderr.decode(errors="replace").strip()[-200:]}
    except Exception as error:
        verdict = {"pass": False, "error": f"fetching or verifying the files failed: {type(error).__name__}: {error}"[:300]}
    # An unknown cleanup is not "no survivors": without a confirmed empty scope the run cannot pass.
    clean = exit_code == 0 and not timed_out and not survivors and cleanup == "none"
    record = {"id": run_id, "harness": harness, "task": task, "result": "PASS" if clean and verdict["pass"] else "FAIL",
              "exit": exit_code, "timed_out": timed_out, "survivors": survivors, "cleanup": cleanup, "seconds": round(seconds, 1),
              "verify": verdict}
    if record["result"] == "FAIL":
        # The harness's own output: the run ends QUOTA, not FAIL, when the provider's quota is the whole story. Supervised
        # to its end (no timeout, no survivor, scope confirmed empty), the files checked, and a normal exit code (a crash
        # or kill, exit 128 and up, stays FAIL); classify_quota() decides.
        try:
            tail = vm.run(f"tail -c 3000 ~/runs/{run_id}.log", timeout=60)
            record["log_tail"] = tail.stdout.decode(errors="replace")[-600:]
            full_tail = tail.stdout.decode(errors="replace")
        except (subprocess.SubprocessError, OSError):
            full_tail = ""
        supervised = not timed_out and not survivors and cleanup == "none" and not verdict.get("error")
        record["result"], quota_text = run_suite.classify_quota("FAIL", full_tail, supervised, exit_code)
        if quota_text:
            record["quota_text"] = True
    if cleanup_error:
        record["cleanup_error"] = cleanup_error
    elif cleanup == "unlisted":
        record["cleanup_error"] = "the scope could not be inspected; killed and then confirmed empty"
    return record


# agentd's /v1/health lists harness versions only (JOB_API.md); it has no agentd version, and the token that opens it is
# root-only (/etc/agentd/token, mode 600) while this suite is the `agent` user without sudo. So the suite cannot call it.
AGENTD_VERSION_ROW = {"agentd_version": None, "agentd_version_reason": "agentd's /v1/health reports no agentd version, and this suite has no token for it"}


VERSION_LINE = re.compile(r"\d+\.\d+")  # a version string has at least major.minor; an error message does not


def harness_version(vm, harness):
    """(version, None) or (None, why): the first line of `<command> --version` as the job user, with the PATH the runs use, read in
    one SSH call the way agentd's probe does (agentd.py harness_versions). Accepted only if ssh and the probe both exited 0 and the
    line looks like a version; the probe's own exit status is captured before anything is piped, so a missing command ("not
    found", 127) or a timeout (124) never becomes a version. Never guessed."""
    command = HARNESSES[harness][1].split()[0]
    script = (f"export PATH=$HOME/.local/bin:$PATH; out=$(timeout 20 {command} --version 2>&1 </dev/null); rc=$?; "
              "printf 'RC=%s\\n' \"$rc\"; printf '%s\\n' \"$out\" | head -n 1")
    try:
        result = vm.run(script, timeout=60)
    except (subprocess.SubprocessError, OSError) as error:
        return None, f"reading the version over SSH failed: {type(error).__name__}"
    if result.returncode != 0:
        return None, f"ssh exited {result.returncode} while reading the version"
    lines = result.stdout.decode(errors="replace").splitlines()
    status = lines[0] if lines else ""
    if status != "RC=0":
        return None, f"`{command} --version` exited with {status.removeprefix('RC=') or 'no status'} (127 = not installed, 124 = no answer within 20 s)"
    line = lines[1].strip() if len(lines) > 1 else ""
    if not VERSION_LINE.search(line) or len(line) > 100:
        return None, f"`{command} --version` printed no version string"
    return line, None


def version_row(version, reason):
    """The keys a result row carries: the harness's version and agentd's (null with its reason, never guessed)."""
    row = {"harness_version": version, **AGENTD_VERSION_ROW}
    if version is None:
        row["harness_version_reason"] = reason
    return row


PROBE_TIMEOUT = 20  # seconds ssh gets to answer the probe (its own ConnectTimeout is 10)
PROBE_RETRY_WAIT = 3  # seconds before the one retry: a forwarder that is restarting comes back within this


def ssh_problem(vm):
    """None if `ssh <user>@127.0.0.1 true` succeeds, else one line saying how it failed. This is the whole probe: it needs the Terminal app's
    forwarder (adb forward tcp:8022), the VM's sshd and the key, and costs one ssh handshake."""
    try:
        done = vm.run("true", timeout=PROBE_TIMEOUT)
    except subprocess.TimeoutExpired:
        return f"ssh gave no answer within {PROBE_TIMEOUT} s"
    except OSError as error:
        return f"ssh could not be started: {error}"
    if done.returncode:
        return f"ssh exited {done.returncode}: {done.stderr.decode(errors='replace').strip()[-200:] or 'no message'}"
    return None


def forwarder_problem(vm, sleep=time.sleep):
    """None if the VM answers over ssh, else why not. One retry after PROBE_RETRY_WAIT seconds before the drop is declared; the reason is
    the second try's. Called before each cell so a dropped forwarder ends the run at once instead of after the cell's timeout."""
    problem = ssh_problem(vm)
    if problem is None:
        return None
    sleep(PROBE_RETRY_WAIT)
    return ssh_problem(vm)


def write_row(out, records, record, path):
    """Stamps the row with its time, appends it to the results file and the ledger, and keeps it in `records`."""
    record["utc"] = results_ledger.utc_now()
    records.append(record)
    out.write(json.dumps(record, sort_keys=True) + "\n")
    out.flush()
    build = {key: record.get(field) for key, field in (("harness_version", "harness_version"), ("agentd", "agentd_version")) if record.get(field)}
    run_suite.ledger_append(backend="vm", runner="vm_suite", harness=record.get("harness"), task=record.get("task"), result=record["result"],
                            seconds=record.get("seconds"), build=build, file=path, utc=record["utc"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--harness", action="append", choices=sorted(HARNESSES))
    parser.add_argument("--task", action="append", choices=TASKS)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--port", type=int, default=8022)
    parser.add_argument("--key", required=True, help="SSH private key for <user>@VM")
    parser.add_argument("--user", default="agent", help="VM user that runs the harnesses and holds their sign-ins (backlog §18)")
    parser.add_argument("--output", required=True, help="JSON lines results file (appended)")
    args = parser.parse_args()
    vm, rng = VM(args.port, args.key, args.user), random.SystemRandom()
    harnesses = args.harness or list(HARNESSES)
    context = run_suite.first_row_context()
    records = []
    with open(args.output, "a") as out:
        exhausted = set()  # providers whose quota ended a run: their remaining cells are not started
        for harness in harnesses:
            provider = run_suite.provider_of(HARNESSES[harness][1])
            for task in args.task or TASKS:
                if provider in exhausted:
                    record = {"id": f"skipped-{harness}-{task}", "harness": harness, "task": task, "result": "QUOTA", "exit": None,
                              "timed_out": False, "survivors": [], "cleanup": "none", "seconds": None, "verify": None,
                              "skipped": "provider exhausted"}
                    record.update(version_row(None, "not run: provider exhausted"))
                    record.update(context)
                    context = {}
                    write_row(out, records, record, args.output)
                    print(f"{HARNESSES[harness][0]:24s} {task:7s} {record['result']:5s} skipped: provider exhausted", flush=True)
                    continue
                problem = forwarder_problem(vm)
                if problem:
                    record = {"harness": harness, "task": task, "result": "ERROR", "error": f"forwarder: {problem}"}
                    record.update(version_row(None, "not run: the forwarder is down"))
                    record.update(context)
                    write_row(out, records, record, args.output)
                    print(f"{HARNESSES[harness][0]:24s} {task:7s} {record['result']:5s} forwarder: {problem}", flush=True)
                    print(run_suite.summary_line(records), flush=True)
                    sys.exit(f"stopping: ssh to the VM on 127.0.0.1:{args.port} does not answer before {harness} {task} ({problem}); "
                             "check `adb forward tcp:8022 tcp:8022` and the Terminal app's port allowance")
                # The VM's harnesses update themselves: the version observed just before this task ran (not proof against an update during it).
                versioned = version_row(*harness_version(vm, harness))
                try:
                    record = run_one(vm, harness, task, args.timeout, rng)
                except Exception as error:
                    record = {"harness": harness, "task": task, "result": "ERROR", "error": str(error)}
                record.update(versioned)
                record.update(context)
                context = {}  # only the first row of the run carries it
                if record["result"] == "QUOTA" and provider:
                    exhausted.add(provider)
                write_row(out, records, record, args.output)
                print(f"{HARNESSES[harness][0]:24s} {task:7s} {record['result']:5s} {record.get('seconds', '-')}s", flush=True)
                # The next run would share the VM with an uncontained process. An ERROR row has no cleanup outcome at all.
                if record.get("cleanup") not in ("none", "killed", "unlisted"):
                    print(run_suite.summary_line(records), flush=True)
                    sys.exit(f"stopping: the scope of {harness} {task} may still hold processes "
                             f"({record.get('cleanup_error') or record.get('error')})")
    print(run_suite.summary_line(records), flush=True)
    return 0 if all(r["result"] == "PASS" for r in records) else 1


if __name__ == "__main__":
    sys.exit(main())
