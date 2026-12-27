#!/usr/bin/env python3
"""Overnight soak of Linux mode and the app (pass criteria: docs/LAUNCH_GATES.md; HARDENING_BACKLOG.md §10's long run).

Run it under the tablet lock for the whole night, in the background:

    scripts/tablet python3 lab/linux-vm/soak.py --output ~/.phone-based-agent-android-lab-auth/results/soak-<date>.jsonl \
        --artifacts private-artifacts/soak/<date> --until 06:00 --hours 7

One loop runs one piece of work at a time (an agentd job or an app cell) and takes samples and heartbeats in between:
- heartbeat every 60 s: agentd's GET /v1/health and an HTTPS fetch inside the VM (SSH as droid), both timed;
- every 15 min a real agentd job, rotating harness x task over vm_suite.py's ten tasks (the same fixtures and checks,
  verified here from /v1/jobs/<id>/files); every 2 h a CPU-heavy job (build zstd from GitHub, then compress 256 MB with
  every core) and a browser job (a page whose text JavaScript computes, read through the shared CDP browser);
- every 15 min, offset by half that, one cheap app cell: run_suite.py's harness route on a cheap task, started with the
  screen off; every 5 s while it runs the app's network block (dumpsys netpolicy), foreground service and wake lock are
  sampled, and the session's status.json fields are recorded;
- every 5 min an Android sample (battery, thermal status, wakefulness, Doze, the Terminal's process state and oom adj,
  crosvm and its RSS, free RAM, listeners on 8022/8765, new logcat lines about kills) and a VM sample (uptime, load,
  free -m, disk, services, warnings from the journal).

Outages: health failing twice in a row is an outage. The last Android sample and fresh diagnostics are recorded at
once (the Terminal app's logcat by PID, /proc/net/tcp*, its services). If the VM runs (crosvm alive) but a forwarded
port does not listen, that is backlog §21: the VM side stops, the row says needs_owner, and the soak itself does not
restart the Terminal app (it records the loss and stops the VM side; the session may restart it afterwards, AGENTS.md R5); the app side goes on, and each Android sample makes one health request, so the VM side resumes
(a "resumed" row) if the forward comes back by itself. Only if the VM is not running does the plan's recovery rule apply: the
Terminal is reopened through its launch intent and the time until health returns is measured. A job that fails is kept (log tail in its row, its files under --artifacts), never retried.

Settings: stay_on_while_plugged_in is read and saved, set to 0 so the screen goes off, and the saved value is put back
in a finally block (also on Ctrl-C, SIGTERM or an error); the values before, during and after are in the results.
agentd's block_lan is read, set to true (the soak proves the guard stays on; agentd's default is off, D18) and put back
the same way. Nothing else is changed. Every model is the suites' TEST_MODELS: agentd defaults to them, the app cells pass them.

--always-on is for an app with Always on turned on (the lab default is off): after a session the foreground service
must still be up and the wake lock released, instead of both gone.
"""
import argparse
import base64
import collections
import datetime
import hashlib
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "android-auth-lab"))
sys.path.insert(0, str(HERE.parent / "client"))
from jobclient import complete_tar  # noqa: E402
import run_suite  # noqa: E402
import vm_suite  # noqa: E402

VM_DIR = Path(os.environ.get("PHONE_AGENT_VM_DIR", "~/.config/phone-based-agent/vm")).expanduser()
APP = run_suite.PACKAGE
TERMINAL = "com.android.virtualization.terminal"
PORTS = (8022, 8765)
# The soak's rotations go through each list in turn (index % len, every harness meets every task once in len x tasks jobs). Mistral Vibe is
# not in them until the owner decides to spend Mistral quota on the soak; vm_suite.py and run_suite.py run it. Oh My Pi is paused
# (vm_suite.PAUSED_HARNESSES, D65, 16 November 2026), so it is in neither list.
VM_HARNESSES = [h for h in vm_suite.HARNESSES if h != "vibe"]
APP_HARNESSES = [h for h in run_suite.HARNESSES if h != "vibe" and h not in vm_suite.PAUSED_HARNESSES]
APP_TASKS = ["edit", "shell", "search", "csv", "web", "script"]  # the cheap ones: no clone, office or media tools
KILL_PATTERN = "PhantomProcess|excessive cpu|lowmemorykiller|crosvm|VmService|Killing .*virtualization"
# Not api.github.com: its 60 requests an hour without a token belong to the web task.
# A harness that stops on its provider's quota says so in its output. Such a failure is the result QUOTA, counted apart
# from PASS and FAIL (coordinator, 19 October 2026): a spent subscription is not a broken harness, and the rotation
# goes on, so the next ChatGPT jobs show when the quota is back. The owner's ChatGPT quota is shared with OMP's reviews.
QUOTA_PATTERN = re.compile(r"\b(?:hit|reached|exceeded)\b[^\n]{0,40}\b(?:usage|rate).limits?\b|\b(?:usage|rate).limits?\b[^\n]{0,30}\b(?:reached|exceeded)\b|\busage_limit_reached\b|\brate_limit_exceeded\b|\bquota.exceeded\b|\binsufficient_quota\b|\bexceeded your current quota\b|\bRESOURCE_EXHAUSTED\b|\b429\b[^\n]{0,12}\bToo Many Requests\b|\bstatus\b[^\n]{0,3}\b429\b|\bbilling_vibe_budget_exhausted\b|\bVibe budget exhausted\b", re.I)
FETCH_URL = "https://connectivitycheck.gstatic.com/generate_204"
ZSTD_TAG = "v1.5.7"
HEAVY_MB = 256
# The heavy job's input, made by the agent inside the VM and here again to check the result; written to stdout.
GEN_SOURCE = r"""import hashlib, sys
seed, size = sys.argv[1].encode(), int(sys.argv[2]) << 20
words = ("alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike november oscar papa quebec romeo "
         "sierra tango uniform victor whiskey xray yankee zulu north south east west river stone cloud field light shadow "
         "paper glass copper silver garden window market bridge harbor forest valley meadow summer winter autumn spring "
         "morning evening island castle engine signal").split()
out, written, i = sys.stdout.buffer, 0, 0
while written < size:
    line = (" ".join(words[b % len(words)] for b in hashlib.sha256(seed + i.to_bytes(8, "big")).digest()) + "\n").encode()
    out.write(line)
    written, i = written + len(line), i + 1
"""


def utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(argv, timeout=60, stdin=None):
    """(exit code, stdout, stderr) as text; never raises: -1 and the reason on a timeout or a missing program."""
    try:
        done = subprocess.run(argv, input=stdin, capture_output=True, timeout=timeout)
        return done.returncode, done.stdout.decode(errors="replace"), done.stderr.decode(errors="replace")
    except subprocess.TimeoutExpired:
        return -1, "", f"timed out after {timeout} s"
    except OSError as error:
        return -1, "", str(error)


def adb_shell(command, timeout=60):
    return run(["adb", "shell", command], timeout)[1]


def vm_shell(command, timeout=60, stdin=None):
    """As droid (it can read the system journal); the key and known_hosts as in docs/TESTING.md."""
    return run(["ssh", "-i", str(VM_DIR / "vmkey"), "-p", "8022", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                "-o", f"UserKnownHostsFile={VM_DIR / 'known_hosts'}", "droid@127.0.0.1", command], timeout, stdin)


# Run in the VM as `agent` (the browser's own user; never root, since jobs run as `agent` too and could plant links in
# the profile): how many URLs in the shared browser's History name this job's page. Chromium keeps the database open, so
# it is read from a copy of the database and its journals: named files only, opened without following a link, regular
# files only, at most 256 MB each.
HISTORY_SOURCE = r"""import os, sqlite3, stat, sys, tempfile
profile, limit = "/home/agent/.agent-browser/Default", 256 << 20
with tempfile.TemporaryDirectory() as copy:
    for name in ("History", "History-journal", "History-wal"):
        try:
            fd = os.open(os.path.join(profile, name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            continue
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                sys.exit("refused: " + name)
            with open(os.path.join(copy, name), "wb") as target:
                target.write(source.read(limit))
    db = os.path.join(copy, "History")
    print(sqlite3.connect(db).execute("select count(*) from urls where url like ?", ("%/jobs/" + sys.argv[1] + "/work/page.html%",)).fetchone()[0] if os.path.exists(db) else "missing")
"""


def vm_jobs_running():
    """Active agentd job scopes in the VM (each job runs in agentd-job-<id>.scope), or None if that cannot be read."""
    code, text, _ = vm_shell("systemctl list-units --type=scope --state=active,activating,deactivating --no-legend --plain "
                             "'agentd-job-*'", 30)  # no pipe: a failed systemctl must not read as "none"
    return len([line for line in text.splitlines() if "agentd-job-" in line]) if code == 0 else None


def browser_visits(job_id):
    """Visits to the job's page in the shared browser's History (PR #10's evidence that the shared browser was
    used), or None if it could not be read. Chromium writes History a few seconds late, so it is read up to 3 times."""
    for attempt in range(3):
        code, text, _ = vm_shell(f"sudo -n -u agent python3 - {job_id}", 60, HISTORY_SOURCE.encode())
        if code == 0 and text.strip().isdigit() and int(text) > 0:
            return int(text)
        time.sleep(10)
    return int(text) if code == 0 and text.strip().isdigit() else None


def sections(text):
    """Splits the output of a command list whose parts start with '==name' lines."""
    found, name = {}, None
    for line in text.splitlines():
        if line.startswith("==") and re.fullmatch(r"==\w+", line.strip()):
            name = line.strip()[2:]
            found[name] = []
        elif name:
            found[name].append(line)
    return {key: "\n".join(lines) for key, lines in found.items()}


def read_private(path):
    return run(["adb", "exec-out", "run-as", APP, "cat", path], 30)[1]


def latest_session():
    """The app's latest session id, or None if it could not be read (a failed read is not "no new session")."""
    text = read_private("files/sessions/latest").strip()
    return text if re.fullmatch(r"\d{8}T\d{6}Z-[\w.-]+", text) else None


# --- Android-side parsers --------------------------------------------------------------------------------------------

def parse_battery(text):
    def field(name):
        match = re.search(rf"^\s*{name}: (.+)$", text, re.M)
        return match.group(1).strip() if match else None
    level, temperature = field("level"), field("temperature")
    return {"level": int(level) if level and level.isdigit() else None,
            "temp_c": int(temperature) / 10 if temperature and re.fullmatch(r"-?\d+", temperature) else None,
            "ac": field("AC powered") == "true", "usb": field("USB powered") == "true", "status": field("status")}


def parse_thermal(text):
    status = re.search(r"Thermal Status: (\d+)", text)
    temperatures = {}
    if "Current temperatures from HAL:" in text:
        for line in text.split("Current temperatures from HAL:", 1)[1].splitlines()[1:]:
            match = re.search(r"mValue=(-?[\d.]+), mType=(-?\d+), mName=([^,]+)", line)
            if not match:
                break
            temperatures[match.group(3)] = round(float(match.group(1)), 1)
    return {"status": int(status.group(1)) if status else None, "temps": temperatures}


def parse_listeners(text):
    """The ports of PORTS in LISTEN state (0A) in /proc/net/tcp and tcp6."""
    ports = set()
    for line in text.splitlines():
        parts = line.split()
        if len(parts) > 3 and parts[3] == "0A" and ":" in parts[1]:
            try:
                ports.add(int(parts[1].rsplit(":", 1)[1], 16))
            except ValueError:
                pass
    return sorted(p for p in ports if p in PORTS)


def parse_meminfo(text):
    values = dict(re.findall(r"^(\w+):\s+(\d+) kB", text, re.M))
    return {key: int(values[key]) // 1024 for key in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree") if key in values}


def parse_crosvm(text):
    """[{pid, rss_mb, etime, name}] for crosvm processes in `ps -A -o PID,RSS,ETIME,NAME`."""
    found = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 4 and "crosvm" in parts[3] and parts[0].isdigit() and parts[1].isdigit():
            found.append({"pid": int(parts[0]), "rss_mb": int(parts[1]) // 1024, "etime": parts[2], "name": parts[3]})
    return found


def parse_process(text, oom_score_adj=""):
    """The Terminal's process state from its own record in `dumpsys activity processes <package>` (the same UID's
    WebView sandbox has a record there too), and its oom adj from /proc/<pid>/oom_score_adj."""
    record = re.search(rf"\*APP\* UID \d+ ProcessRecord\{{\w+ \d+:{re.escape(TERMINAL)}/[^\n]*\n((?:[ \t]+[^\n]*\n?)*?)\s+curProcState=(\d+)", text)
    adj = oom_score_adj.strip()
    return {"proc_state": int(record.group(2)) if record else None, "oom_adj": int(adj) if re.fullmatch(r"-?\d+", adj) else None,
            "running": record is not None}


def held_wake_locks(power):
    """The active-lock section only: Android 13+ also prints a history that still names released locks."""
    section = re.search(r"^Wake Locks: size=\d+\n((?:[ \t]+\S.*\n)*)", power, re.M)
    return section.group(1) if section else ""


# --- Scheduling ------------------------------------------------------------------------------------------------------

class Every:
    """Due once per period from `first`; periods missed while the loop was busy are skipped, not caught up."""
    def __init__(self, period, first):
        self.period, self.next, self.skipped = period, first, 0

    def close(self, until):
        """At the end: the periods up to `until` that never fired (the last work ran past them) count as skipped."""
        while self.next <= until:
            self.next += self.period
            self.skipped += 1

    def due(self, now):
        if now < self.next:
            return False
        while self.next <= now:
            self.next += self.period
            self.skipped += 1
        self.skipped -= 1  # the one that fires now
        return True


def vm_rotation(index):
    """(harness, task) of the index-th VM job: each harness meets every task once in len(VM_HARNESSES) x 10 jobs, and every
    len(VM_HARNESSES) consecutive jobs have different harnesses."""
    count = len(VM_HARNESSES)
    return VM_HARNESSES[index % count], vm_suite.TASKS[(index // count + 2 * (index % count)) % 10]


def app_rotation(index):
    count = len(APP_HARNESSES)
    return APP_HARNESSES[index % count], APP_TASKS[(index // count + index % count) % len(APP_TASKS)]


# --- agentd ----------------------------------------------------------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect is an error: the bearer token must never follow it


class Agentd:
    """agentd over the forwarded port. Like lab/client/jobclient.py, it never uses a proxy from the environment and
    never follows a redirect, so the token goes only to 127.0.0.1."""
    def __init__(self, port=8765):
        self.base = f"http://127.0.0.1:{port}"
        self.token = (VM_DIR / "agentd-token").read_text().strip()  # never printed or recorded
        # As lab/client/jobclient.py: a malformed token must fail here, with a message that does not contain it,
        # not later in http.client, whose error would quote the whole header.
        if not re.fullmatch(r"[\x21-\x7e]+", self.token):
            raise SystemExit("the agentd token file is empty or not one printable line")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)

    def request(self, method, path, body=None, timeout=30):
        data = json.dumps(body).encode() if body is not None else None
        return urllib.request.Request(self.base + path, data=data, method=method,
                                      headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})

    def call(self, method, path, body=None, timeout=30):
        """(status, JSON body); raises on connection errors."""
        try:
            with self.opener.open(self.request(method, path, body), timeout=timeout) as reply:
                return reply.status, json.loads(self.bounded(reply) or b"null")
        except urllib.error.HTTPError as error:
            try:
                return error.code, json.loads(self.bounded(error) or b"null")
            except ValueError:
                return error.code, None

    @staticmethod
    def bounded(reply, limit=8 << 20):
        data = reply.read(limit + 1)
        if len(data) > limit:
            raise ValueError(f"reply larger than {limit} bytes")
        return data

    def files(self, job_id, target, timeout=60, total=600, limit=1 << 30):
        """The job's files, with a socket timeout, a deadline for the whole transfer and a size limit (a stalled or
        endless stream must not hold the loop)."""
        deadline, size = time.monotonic() + total, 0
        with self.opener.open(self.request("GET", f"/v1/jobs/{job_id}/files"), timeout=timeout) as reply, open(target, "wb") as out:
            # read1, not read: read(n) on agentd's close-delimited stream waits to fill n bytes, so a slow stream would
            # hold it far past the deadline; read1 returns whatever has arrived, and the socket timeout bounds a stall.
            while chunk := reply.read1(1 << 16):
                size += len(chunk)
                if size > limit or time.monotonic() > deadline:
                    raise ValueError(f"files transfer over {limit} bytes or {total} s")
                out.write(chunk)


def generated_digest(seed, megabytes):
    """SHA-256 and size of GEN_SOURCE's output, made here the same way the agent makes it in the VM."""
    process = subprocess.Popen([sys.executable, "-I", "-c", GEN_SOURCE, seed, str(megabytes)], stdout=subprocess.PIPE)
    return stream_digest(process)


def stream_digest(process, limit=None, total=600):
    """SHA-256 and size of a process's output; (None, size) if it fails, writes more than `limit` bytes or runs past
    `total` seconds (then it is killed), so a job's file cannot hold the loop with an endless decode."""
    digest, size, deadline = hashlib.sha256(), 0, time.monotonic() + total
    with process:
        while chunk := process.stdout.read1(1 << 20):
            digest.update(chunk)
            size += len(chunk)
            if (limit is not None and size > limit) or time.monotonic() > deadline:
                process.kill()
                return None, size
    return (digest.hexdigest(), size) if process.returncode == 0 else (None, size)


def heavy_task(rng, megabytes=HEAVY_MB):
    seed = format(rng.getrandbits(64), "x")
    prompt = ("Run these shell commands in the current directory, in this order, each until it has finished. Some take a few "
              "minutes; wait for them. Do not change the commands.\n"
              f"1. git clone --depth 1 --branch {ZSTD_TAG} https://github.com/facebook/zstd.git zstd-src\n"
              '2. make -C zstd-src -j"$(nproc)" zstd\n'
              f"3. python3 gen.py {seed} {megabytes} > data.txt\n"
              "4. ./zstd-src/programs/zstd -19 -T0 -f data.txt -o data.txt.zst\n"
              "5. ./zstd-src/programs/zstd -t data.txt.zst\n"
              "6. ./zstd-src/programs/zstd --version > zstd-version.txt\n"
              "7. rm data.txt\n"
              "Then reply with DONE.")

    def verify(work):
        binary, packed = work / "zstd-src" / "programs" / "zstd", work / "data.txt.zst"
        head = binary.read_bytes()[:20] if binary.is_file() else b""
        checks = {"version": ZSTD_TAG in (vm_suite.read(work, "zstd-version.txt") or ""),
                  "elf_aarch64": head[:4] == b"\x7fELF" and head[18:20] == b"\xb7\x00",  # e_machine 183, EM_AARCH64
                  "zst_present": packed.is_file()}
        if checks["zst_present"]:
            expected = generated_digest(seed, megabytes)
            got = stream_digest(subprocess.Popen(["zstd", "-dcq", str(packed)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL),
                                limit=(expected[1] or 0) + 1)
            checks["roundtrip"] = got == expected and expected[0] is not None
            checks["zst_mb"] = round(packed.stat().st_size / (1 << 20), 1)
        return {"pass": all(checks.get(k) for k in ("version", "elf_aarch64", "zst_present", "roundtrip")), **checks}
    return prompt, {"gen.py": GEN_SOURCE.encode()}, verify


def browser_task(rng):
    """As agentd/tests/live/e2e.py: the answer exists only after the page's script has run."""
    a, b = rng.randint(100000, 999999), rng.randint(1000, 9999)
    expected = f"value-{a * b}"
    page = ("<!doctype html><html><body><p id=\"out\">loading</p><script>\n"
            f"document.getElementById('out').textContent = 'value-' + ({a} * {b});</script></body></html>")
    prompt = ("Open the file page.html in the current directory in a browser that runs JavaScript, read the text that the page "
              "shows in the element with id out after its script has run, and write exactly that text to a file named answer.txt. "
              "The raw HTML does not contain the answer; it is computed by JavaScript. Then reply with DONE.")
    return prompt, {"page.html": page.encode()}, lambda w: {"pass": (vm_suite.read(w, "answer.txt") or "").strip() == expected}


class VMJob:
    """One agentd job, polled from the loop until it ends, then verified from its files."""
    def __init__(self, soak, kind, index, harness, task, built, timeout):
        prompt, files, self.verify = built
        self.soak, self.timeout = soak, timeout
        self.row = {"type": kind, "index": index, "harness": harness, "task": task, "submitted": utc()}
        self.id, self.done, self.cancel_sent, self.launched = None, None, False, False
        self.body = {"harness": harness, "prompt": prompt, "timeout": timeout,
                     "files": {n: base64.b64encode(d).decode() for n, d in files.items()}}

    def launch(self):
        """Submits the job. Called only once this object is the loop's current work, so an interruption during the
        submit still reaches cancel() below."""
        self.launched = True
        now = time.monotonic()
        self.deadline, self.next_poll = now + self.timeout + 180, now + 5
        try:
            status, reply = self.soak.agentd.call("POST", "/v1/jobs", self.body, timeout=120)
        except Exception as error:
            # No reply: agentd may have accepted the job anyway (it records and queues it before answering), and
            # an empty scope list does not prove otherwise (the worker may not have started it yet). The latch holds
            # back new work until agentd's job directories since then are seen to have ended (Soak.blocker).
            self.soak.unconfirmed_submit = self.soak.unconfirmed_submit or int(time.time()) - 120
            self.finish("ERROR", error=f"submit failed: {type(error).__name__}: {error}"[:300], uncertain=True)
            return
        if status not in (200, 201) or not isinstance(reply, dict) or not re.fullmatch(r"[0-9a-f]{16}", str(reply.get("id"))):  # agentd: 201
            self.finish("ERROR", error=f"submit answered {status}: {json.dumps(reply)[:300]}")
            return
        self.id = self.row["job"] = reply["id"]

    def finish(self, result, **fields):
        self.row.update(result=result, finished=utc(), **fields)
        self.done = self.row

    def poll(self, now):
        if self.done or now < self.next_poll:
            return self.done
        self.next_poll = now + 5
        try:
            status, job = self.soak.agentd.call("GET", f"/v1/jobs/{self.id}")
        except Exception as error:
            if now > self.deadline and not self.cancel_sent:
                self.send_cancel(now)
            elif now > self.deadline:
                self.finish("ERROR", uncertain=True,
                            error=f"agentd unreachable past the deadline and a cancel; the job's end is not known: {type(error).__name__}: {error}"[:300])
            return self.done
        if status == 404:
            self.finish("ERROR", error="agentd no longer knows the job (restarted?)")
        elif status != 200:
            if now > self.deadline:
                self.finish("ERROR", error=f"job status answered {status}")
        elif job.get("state") in ("queued", "running", "cancelling"):
            if now > self.deadline and not self.cancel_sent:
                self.send_cancel(now)
            elif now > self.deadline:
                self.finish("ERROR", uncertain=True, error="the job did not stop within 120 s of a cancel", state=job.get("state"))
        else:
            self.verify_files(job)
        return self.done

    def send_cancel(self, now):
        """Once, at the deadline; the job stays this loop's current work for 120 s more, until its end is seen."""
        self.cancel_sent, self.deadline, self.row["cancelled_by_soak"] = True, now + 120, True
        try:
            self.soak.agentd.call("POST", f"/v1/jobs/{self.id}/cancel")
        except Exception:
            pass

    def verify_files(self, job):
        stray = job.get("stray_processes_killed")
        clean = job.get("state") == "exited" and job.get("exit") == 0 and not job.get("timed_out") and stray == 0
        with tempfile.TemporaryDirectory() as local:
            archive, work = Path(local) / "files.tar", Path(local) / "work"
            try:
                self.soak.agentd.files(self.id, archive)
                # No Content-Length: a dropped connection looks like the end, and tarfile takes some cut archives
                # as shorter valid ones (JOB_API.md). Require the end-of-archive marker, as lab/client does.
                if not complete_tar(archive):
                    raise ValueError("the files archive is incomplete (no end-of-archive marker)")
                work.mkdir()
                with tarfile.open(archive) as tar:
                    tar.extractall(work, filter="data")
                verdict = self.verify(work)
                if self.row["type"] == "browser":  # the answer alone could be computed without a browser
                    verdict["shared_browser_visits"] = browser_visits(self.id)
                    verdict["pass"] = verdict["pass"] and bool(verdict["shared_browser_visits"])
            except Exception as error:
                verdict = {"pass": False, "error": f"fetching or verifying the files failed: {type(error).__name__}: {error}"[:300]}
            result = "PASS" if clean and verdict.get("pass") else "FAIL"
            if result != "PASS":
                kept = self.soak.artifacts / "jobs"
                kept.mkdir(parents=True, exist_ok=True)
                try:
                    (kept / f"{self.id}.log").write_text(job.get("log_tail") or "")
                    if archive.is_file():
                        shutil.copyfile(archive, kept / f"{self.id}.tar")  # a copy works across filesystems
                except OSError as error:
                    verdict["artifact_error"] = f"keeping the failed job's files failed: {error}"[:200]
        self.finish(result, state=job.get("state"), exit=job.get("exit"), timed_out=job.get("timed_out"),
                    seconds=job.get("seconds"), stray=stray, verify=verdict, error=job.get("error"),
                    **({"log_tail": (job.get("log_tail") or "")[-600:]} if result != "PASS" else {}))
        if result == "FAIL" and QUOTA_PATTERN.search(job.get("log_tail") or ""):
            self.row["quota_text"] = True
            # QUOTA only when the provider's limit is the whole story: supervised cleanly, files fetched.
            if job.get("state") == "exited" and not job.get("timed_out") and stray == 0 and not verdict.get("error"):
                self.row["result"] = "QUOTA"

    def cancel(self):
        """At the end of the soak: cancel, then wait up to 60 s for agentd to report the job ended. Returns its state."""
        if self.done or not self.launched:
            return None
        if not self.id:  # interrupted during the submit: agentd may have accepted it; its scope shows
            return {"job": None, "submit_interrupted": True, "active_job_scopes": vm_jobs_running()}
        state = None
        try:
            self.soak.agentd.call("POST", f"/v1/jobs/{self.id}/cancel", timeout=10)
            for _ in range(12):
                state = self.soak.agentd.call("GET", f"/v1/jobs/{self.id}", timeout=10)[1].get("state")
                if state not in ("queued", "running", "cancelling"):
                    break
                time.sleep(5)
        except Exception as error:
            state = f"unknown: {type(error).__name__}"
        return {"job": self.id, "state": state}


# --- The app ---------------------------------------------------------------------------------------------------------

def app_sample(uid):
    """Screen, lock screen, Doze, the app's process and network state, its foreground service and wake lock (as
    screen_off_test.py, in one adb call with a timeout)."""
    out = sections(adb_shell(f"echo ==power; dumpsys power; echo ==keyguard; dumpsys window | grep isKeyguardShowing; "
                             f"echo ==deep; dumpsys deviceidle get deep; echo ==uid; am get-uid-state {uid}; "
                             f"echo ==net; dumpsys netpolicy | grep 'UID={uid} '; "
                             f"echo ==services; dumpsys activity services {APP} | grep isForeground; echo ==end", 30))
    power = out.get("power", "") + "\n"
    net = re.search(r"procState=([A-Z_ ]+?),.*effective=([A-Z_,]+)\}", out.get("net", ""))
    wakefulness = re.search(r"mWakefulness=(\w+)", power)
    # Valid only if adb ran it all and the power state came back: a failed observation is unknown, not "no service".
    valid = "end" in out and wakefulness is not None and re.search(r"^Wake Locks: size=\d+", power, re.M) is not None
    return {"valid": valid, "wakefulness": wakefulness.group(1) if wakefulness else None,
            "keyguard": "isKeyguardShowing=true" in out.get("keyguard", ""), "deep_idle": out.get("deep", "").strip(),
            "uid_state": out.get("uid", "").strip(), "net_procstate": net.group(1).strip() if net else None,
            "net_blocked": net.group(2) if net else None, "foreground_service": "isForeground=true" in out.get("services", ""),
            "wake_lock": "phoneagent:session" in held_wake_locks(power)}


def status_of(session):
    try:
        return json.loads(read_private(f"files/sessions/{session}/status.json") or "{}")
    except json.JSONDecodeError:
        return {}


STATUS_FIELDS = ("state", "result", "exit_code", "clean_exit", "cancelled", "timed_out", "foreground_service",
                 "surviving_processes", "error", "model", "started_utc", "finished_utc")


class AppCell:
    """One run_suite.py cell started with the screen as it is (off, normally), polled until it ends. Unlike
    run_suite.py it does not wake the device: running with the screen off is what this tests."""
    def __init__(self, soak, index, key, task, timeout, always_on=False):
        _, harness, extras = run_suite.HARNESSES[key]
        self.soak, self.uid, self.timeout, self.always_on = soak, soak.app_uid, timeout, always_on
        self.row = {"type": "app", "index": index, "harness": key, "task": task, "started": utc()}
        self.command = ["adb", "shell", "am", "start", "-f", "0x10008000", "-n", f"{APP}/.AuthLabActivity",
                        "--es", "action", "run", "--es", "harness", harness, "--es", "task", task]
        for name, value in extras.items():
            self.command += ["--es", name, value]
        self.state, self.session, self.samples, self.done, self.starts, self.previous = "starting", None, [], None, 0, None
        self.next_poll = self.issued = 0

    def launch(self):
        """Sends the run intent; called once this object is the loop's current work (see VMJob.launch). Not sent
        unless the app's latest session can be read first, since a new session is recognised by a change in it."""
        self.previous = latest_session()
        if self.previous is None:
            self.finish({}, "NOT_STARTED")
            self.row["error"] = "the app's latest session could not be read; no run intent sent"
            return
        self.start(time.monotonic())

    def start(self, now):
        self.starts += 1
        run(self.command, 30)
        self.issued, self.next_poll = now, now + 2

    def poll(self, now):
        if self.done or now < self.next_poll:
            return self.done
        if self.state == "starting":
            latest = latest_session()
            if latest is None:  # unreadable: never a reason to send the run intent again
                if now > self.issued + 60:
                    self.soak.unconfirmed_start = self.previous
                    self.finish({}, "NOT_STARTED")
                    self.row["error"] = "the app's latest session could not be read after the start"
                    return self.done
                self.next_poll = now + 2
                return None
            if latest != self.previous:
                self.session, self.state = latest, "running"
                self.deadline = now + self.timeout
                self.row["session"] = latest
                self.next_poll = now  # the first sample at once, so a short session is sampled too
                return None
            elif now > self.issued + 20:
                if self.starts >= 3:  # as run_suite.py: a start right after another is occasionally dropped
                    # Not seeing a new session is not proof that none started (the read may have failed): keep
                    # the start unconfirmed until a read of `latest` settles it (Soak.blocker, and at the end).
                    self.soak.unconfirmed_start = self.previous
                    self.finish({}, "NOT_STARTED")
                    return self.done
                self.start(now)
                return None
            self.next_poll = now + 2
        elif self.state == "running":
            status = status_of(self.session)
            if status.get("state") in ("exited", "failed"):
                self.state, self.next_poll = "ending", now + 3
                return None
            # A sample during which the session ended mixes in idle readings, so it is kept only if the session is
            # still running afterwards (as screen_off_test.py).
            reading = app_sample(self.uid)
            if reading["valid"] and status_of(self.session).get("state") not in ("exited", "failed"):
                self.samples.append({**reading, "state": status.get("state")})
            if now > self.deadline:
                run(["adb", "shell", "am", "start", "-f", "0x10008000", "-n", f"{APP}/.AuthLabActivity", "--es", "action", "cancel"], 30)
                self.row["cancelled_by_soak"] = True
                self.state, self.cancelled_at = "cancelling", now
            self.next_poll = now + 5
        elif self.state == "cancelling":
            # A cancel only sets a flag (SessionRunner.cancel); the session is over when status.json says so.
            if status_of(self.session).get("state") in ("exited", "failed"):
                self.state, self.next_poll = "ending", now + 3
            elif now > self.cancelled_at + 120:
                self.soak.unresolved_app = self.session
                self.row.update(uncertain=True, error="the session had not ended 120 s after the cancel")
                self.finish(status_of(self.session), "ERROR")
            else:
                self.next_poll = now + 5
        elif self.state == "ending":
            self.finish(status_of(self.session))
        return self.done

    def finish(self, status, result=None):
        running = [s for s in self.samples if s.get("state") == "running"]
        after = app_sample(self.uid) if self.session else {}
        service = status.get("foreground_service") or {}
        blocked = sorted({s["net_blocked"] for s in running if s["net_blocked"]})
        # Idle again after the session: the service and the wake lock gone; with Always on the service still up (state
        # ready, no session) and only the wake lock gone.
        idle_key = "service_kept_when_idle" if self.always_on else "dropped_when_idle"
        idle = None if not after.get("valid") else (after["foreground_service"] == self.always_on and not after["wake_lock"])
        checks = {"task_pass": status.get("result") == "PASS",
                  "foreground": service.get("state") == "foreground" if isinstance(service, dict) else False,
                  "never_blocked": all(s["net_blocked"] == "NONE" for s in running) if running else None,
                  "wake_lock_taken": service.get("wake_lock") is True if isinstance(service, dict) and service else False,
                  # Seen in every valid sample while it ran: the service in the foreground and the wake lock held.
                  "service_held_while_running": all(s["foreground_service"] and s["wake_lock"] for s in running) if running else None,
                  "no_survivors": not status.get("surviving_processes"),
                  idle_key: idle}
        if result is None:
            # No sample while it ran means no evidence about the network block or the screen: not a PASS.
            result = "FAIL" if False in checks.values() else "INCOMPLETE" if None in checks.values() else "PASS"
        self.row.update(result=result, finished=utc(), status={k: status.get(k) for k in STATUS_FIELDS if k in status},
                        verify=status.get("verify"), samples=len(running), net_blocked=blocked,
                        screen=sorted({s["wakefulness"] for s in running if s["wakefulness"]}),
                        screen_off=bool(running) and all(s["wakefulness"] in ("Asleep", "Dozing", "Dreaming") for s in running),
                        keyguard=any(s["keyguard"] for s in running), uid_states=sorted({s["uid_state"] for s in running}),
                        deep_idle=sorted({s["deep_idle"] for s in running}), fgs_seen=any(s["foreground_service"] for s in running),
                        wake_lock_seen=any(s["wake_lock"] for s in running), after_end=after, checks=checks)
        if result != "PASS":
            self.row["tail"] = (status.get("screen_tail") or "")[-600:]
            if result == "FAIL" and QUOTA_PATTERN.search(self.row["tail"]):
                self.row["quota_text"] = True
                # QUOTA only when every check but the task's passed (service, network, survivors, cleanup).
                if all(v is True for k, v in checks.items() if k != "task_pass") and not status.get("timed_out"):
                    self.row["result"] = "QUOTA"
        self.done = self.row

    def cancel(self):
        if not self.done and self.starts and not self.session:
            # Interrupted between the run intent and seeing its session: a session may have started since.
            latest = read_private("files/sessions/latest").strip()
            self.session = latest if latest and latest != self.previous else None
            if not self.session:
                return {"session": None, "start_interrupted": True}
        if not self.done and self.session:
            run(["adb", "shell", "am", "start", "-f", "0x10008000", "-n", f"{APP}/.AuthLabActivity", "--es", "action", "cancel"], 30)
            for _ in range(12):
                state = status_of(self.session).get("state")
                if state in ("exited", "failed"):
                    break
                time.sleep(5)
            return {"session": self.session, "state": state}
        return None


# --- The soak --------------------------------------------------------------------------------------------------------

class Soak:
    def __init__(self, args, out):
        self.args, self.out, self.rows = args, out, []
        self.artifacts = Path(args.artifacts)
        self.artifacts.mkdir(parents=True, exist_ok=True)
        self.agentd, self.rng = Agentd(), random.SystemRandom()
        self.app_uid = None
        self.failures, self.first_failure, self.last_recovery, self.recoveries = 0, None, None, 0
        self.vm_stopped = None  # set at a backlog §21 stop: no more heartbeats, VM samples or VM jobs
        self.unresolved_app, self.beats_suppressed = None, 0  # an app session not seen to end; heartbeats not taken
        self.unconfirmed_start = None  # `latest` before an app start that was never seen to take effect
        self.unconfirmed_submit = None  # epoch (minus a margin) of a VM submit that got no reply
        self.guard = (None, None)  # the LAN guard's state and the block_lan setting, from the last good heartbeat
        self.lan_before = None  # block_lan as agentd had it before the soak set it
        self.last_android, self.logcat_since, self.vm_since = None, None, None
        self.vm_uptime, self.crosvm_pids, self.versions = None, None, None
        self.vm_index, self.app_index = args.vm_start, args.app_start

    def write(self, row):
        row.setdefault("t", utc())
        if self.agentd.token in json.dumps(row):  # a backstop: no error text may carry the token into the results
            row = json.loads(json.dumps(row).replace(self.agentd.token, "<token>"))
        self.rows.append(row)
        self.out.write(json.dumps(row, sort_keys=True) + "\n")
        self.out.flush()
        print(f"{row['t']} {row['type']:9} " + " ".join(f"{k}={row[k]}" for k in ("harness", "task", "result", "health_ok", "action", "needs_owner", "error")
                                                         if k in row and row[k] is not None), flush=True)

    def heartbeat(self):
        row, started = {"type": "heartbeat"}, time.monotonic()
        try:
            status, health = self.agentd.call("GET", "/v1/health", timeout=20)
            ok = status == 200 and isinstance(health, dict) and health.get("ok") is True
            row.update(health_ok=ok, health_ms=round((time.monotonic() - started) * 1000))
            if ok:
                self.guard = (health.get("lan_guard") or {}).get("state"), (health.get("settings") or {}).get("block_lan")
                row.update(browser=bool(health.get("browser_cdp")), guard=self.guard[0], block_lan=self.guard[1],
                           queue=health.get("queue"), uncontained=len(health.get("uncontained_jobs") or []))
                if health.get("harnesses") != self.versions:
                    self.versions = row["versions"] = health.get("harnesses")
            else:
                row["error"] = f"health answered {status}"
        except Exception as error:
            row.update(health_ok=False, error=f"{type(error).__name__}: {error}"[:200])
        started = time.monotonic()
        code, text, err = vm_shell(f"curl -sS -o /dev/null -w '%{{http_code}}' --max-time 20 {FETCH_URL}", 40)
        row.update(fetch_ok=code == 0 and text.strip() == "204", fetch_ms=round((time.monotonic() - started) * 1000))
        if not row["fetch_ok"]:
            row["fetch_error"] = (text + " " + err).strip()[-200:]
        if row["health_ok"]:
            self.failures, self.first_failure = 0, None
        else:
            self.failures += 1
            self.first_failure = self.first_failure or row.get("t") or utc()
            row["probe"] = self.probe()
        self.write(row)
        if self.failures >= 2:
            self.recover()

    def probe(self):
        """Is the VM up (crosvm alive), and do the Terminal app's forwarded ports listen? crosvm and listening are None
        (unknown) unless adb answered and both the process list and the socket tables came back with their headers:
        a failed observation must never read as "the VM is gone"."""
        code, text, err = run(["adb", "shell", f"echo ==ps; ps -A -o PID,RSS,ETIME,NAME; echo ==tcp; cat /proc/net/tcp /proc/net/tcp6; "
                                               f"echo ==pid; pidof {TERMINAL}; echo ==end"], 30)
        out = sections(text)
        complete = ("end" in out and re.search(r"^\s*PID\s+RSS\s+\S+\s+NAME", out.get("ps", ""), re.M) is not None
                    and out.get("tcp", "").count("local_address") == 2)
        if not complete:
            return {"crosvm": None, "listening": None, "terminal_pid": None, "error": (err or f"adb exit {code}, output incomplete").strip()[-200:]}
        crosvm = parse_crosvm(out["ps"])
        return {"crosvm": crosvm, "debian": any(p["name"] == "crosvm_debian" for p in crosvm),
                "listening": parse_listeners(out["tcp"]), "terminal_pid": out.get("pid", "").strip() or None}

    def recover(self):
        """Health failed twice in a row. The diagnostics are captured at once, then it depends on what the probe shows:
        - the VM runs but a forwarded port does not listen (backlog §21; §21 proper when neither does): the VM side of
          the soak stops here and the owner is told (AGENTS.md R5). The soak itself does not reopen, restart or swipe the Terminal app: it records the loss and stops the VM side; the session may restart it afterwards (R5);
          the app side goes on;
        - the VM is not running: the plan's rule, reopen the Terminal through its launch intent and time the return of
          health (at most --max-recoveries times, one per --recover-every);
        - the VM runs and both ports listen, so agentd itself does not answer: recorded, nothing is reopened."""
        now = time.monotonic()
        if self.last_recovery is not None and now - self.last_recovery < self.args.recover_every:
            return
        self.last_recovery = now
        probe = self.probe()
        # The Debian VM only: Android runs protected VMs of its own (pd_vm, tartarus_vm) under other crosvm names.
        vm_up = None if probe["crosvm"] is None else probe["debian"]  # None: the probe failed
        event = {"type": "outage", "first_failure": self.first_failure, "last_android": self.last_android, "probe": probe,
                 "vm_up": vm_up, "s21": bool(vm_up) and not probe["listening"]}
        folder = self.artifacts / f"outage-{utc().replace(':', '')}"
        folder.mkdir(parents=True, exist_ok=True)
        pid = probe["terminal_pid"].split()[0] if probe["terminal_pid"] else None
        captures = {"logcat-terminal.txt": f"logcat -d -b main,system,crash --pid={pid}" if pid else None,
                    "logcat-all.txt": "logcat -d -b main,system,crash,events -v epoch",
                    "proc-net-tcp.txt": "cat /proc/net/tcp /proc/net/tcp6",
                    "terminal-services.txt": f"dumpsys activity services {TERMINAL}",
                    "terminal-processes.txt": f"dumpsys activity processes {TERMINAL}"}
        for name, command in captures.items():
            if command:
                (folder / name).write_text(adb_shell(command, 120))
        event["artifacts"] = str(folder)
        if vm_up is None:
            event.update(action="none: the probe failed, so the VM's state is unknown; the Terminal app was not touched",
                         needs_owner=True)
        elif vm_up and set(probe["listening"]) != set(PORTS):
            self.vm_stopped = utc()
            event.update(action="VM side stopped (backlog §21); the Terminal app was not touched", needs_owner=True)
        elif vm_up:
            event["action"] = "none: the VM runs and its ports listen, but agentd does not answer"
        elif self.recoveries >= self.args.max_recoveries:
            event.update(action="none: the reopen limit is reached", needs_owner=True)
        else:
            self.recoveries += 1
            event.update(action="reopened the Terminal (launch intent): the VM was not running", attempt=self.recoveries)
            run(["adb", "shell", "monkey", "-p", TERMINAL, "-c", "android.intent.category.LAUNCHER", "1"], 30)
            opened, back = time.monotonic(), None
            while time.monotonic() - opened < self.args.recover_wait:
                time.sleep(5)
                run(["adb", "forward", "tcp:8765", "tcp:8765"], 15)
                run(["adb", "forward", "tcp:8022", "tcp:8022"], 15)
                try:
                    if self.agentd.call("GET", "/v1/health", timeout=10)[0] == 200:
                        back = round(time.monotonic() - opened, 1)
                        break
                except Exception:
                    pass
            event.update(recovered=back is not None, seconds_to_health=back, after=self.probe())
            if back is not None:
                self.failures, self.first_failure = 0, None
        self.write(event)

    def android_sample(self):
        device_now = adb_shell("date +%s", 15).strip()
        since = self.logcat_since or (str(int(device_now) - 300) if device_now.isdigit() else None)
        logcat = (f"logcat -d -b main,system,crash,events -v epoch -T {since}.000 | grep -E '{KILL_PATTERN}' | tail -n 60"
                  if since else "true")
        out = sections(adb_shell(
            f"echo ==battery; dumpsys battery; echo ==thermal; dumpsys thermalservice; echo ==power; dumpsys power | grep -E 'mWakefulness=|mStayOn='; "
            f"echo ==keyguard; dumpsys window | grep isKeyguardShowing; echo ==deep; dumpsys deviceidle get deep; "
            f"echo ==proc; dumpsys activity processes {TERMINAL}; echo ==oom; cat /proc/$(pidof {TERMINAL})/oom_score_adj; echo ==services; dumpsys activity services {TERMINAL} | grep -E 'ServiceRecord|isForeground'; "
            f"echo ==ps; ps -A -o PID,RSS,ETIME,NAME; echo ==mem; cat /proc/meminfo; echo ==tcp; cat /proc/net/tcp /proc/net/tcp6; "
            f"echo ==logcat; {logcat}", 90))
        if device_now.isdigit():
            self.logcat_since = device_now
        wakefulness = re.search(r"mWakefulness=(\w+)", out.get("power", ""))
        crosvm = parse_crosvm(out.get("ps", ""))
        row = {"type": "android", "battery": parse_battery(out.get("battery", "")), "thermal": parse_thermal(out.get("thermal", "")),
               "wakefulness": wakefulness.group(1) if wakefulness else None, "keyguard": "isKeyguardShowing=true" in out.get("keyguard", ""),
               "deep_idle": out.get("deep", "").strip(), "terminal": parse_process(out.get("proc", ""), out.get("oom", "")),
               "terminal_fgs": "isForeground=true" in out.get("services", ""), "crosvm": crosvm,
               "mem_mb": parse_meminfo(out.get("mem", "")), "listening": parse_listeners(out.get("tcp", "")),
               # adbd logs each shell command it runs, this sample's own (with the pattern in it) among them.
               "logcat": [line[:300] for line in out.get("logcat", "").splitlines() if line.strip() and " adbd " not in line]}
        pids = sorted(p["pid"] for p in crosvm if p["name"] == "crosvm_debian")  # Android runs protected VMs of its own
        if self.crosvm_pids is not None and pids != self.crosvm_pids:
            row["crosvm_changed"] = {"before": self.crosvm_pids, "after": pids}
        self.crosvm_pids = pids
        self.last_android = row
        self.write(row)
        if self.vm_stopped:
            self.check_resume(row)

    def check_resume(self, sample):
        """After a backlog §21 stop: one health request per Android sample, nothing else (the Terminal app is not
        touched). If agentd answers through the forwarded port again, the VM side resumes and the time is recorded."""
        try:
            back = self.agentd.call("GET", "/v1/health", timeout=20)[0] == 200
        except Exception:
            back = False
        if back:
            self.write({"type": "resumed", "stopped_at": self.vm_stopped, "listening": sample["listening"]})
            self.vm_stopped, self.failures, self.first_failure = None, 0, None

    def vm_sample(self):
        since = f"--since @{self.vm_since}" if self.vm_since else "--since -5min"
        code, text, err = vm_shell(
            "echo ==date; date +%s; echo ==uptime; cat /proc/uptime; echo ==load; cat /proc/loadavg; echo ==nproc; nproc; "
            "echo ==free; free -m; echo ==df; df -Pm / /home; echo ==active; systemctl is-active agentd agent-browser; "
            f"echo ==journal; sudo -n journalctl -u agentd -u agent-browser -p warning {since} --no-pager -q -o short-iso | tail -n 40; "
            f"echo ==kernel; sudo -n journalctl -k -p warning {since} --no-pager -q -o short-iso | tail -n 20", 60)
        if code != 0:
            self.write({"type": "vm", "error": (err or text).strip()[-200:] or f"ssh exited {code}"})
            return
        out = sections(text)
        memory = re.search(r"^Mem:\s+(\d+)\s+(\d+)\s+(\d+)\s+\d+\s+\d+\s+(\d+)", out.get("free", ""), re.M)
        swap = re.search(r"^Swap:\s+(\d+)\s+(\d+)", out.get("free", ""), re.M)
        uptime = float(out.get("uptime", "0").split()[0] or 0) if out.get("uptime", "").strip() else None
        row = {"type": "vm", "uptime_s": uptime, "load": out.get("load", "").split()[:3], "nproc": out.get("nproc", "").strip(),
               "mem_mb": {"total": int(memory.group(1)), "used": int(memory.group(2)), "available": int(memory.group(4))} if memory else None,
               "swap_used_mb": int(swap.group(2)) if swap else None,
               "disk": [line.split()[4] + " " + line.split()[5] for line in out.get("df", "").splitlines()[1:] if len(line.split()) >= 6],
               "active": out.get("active", "").split(), "journal": out.get("journal", "").splitlines()[-40:],
               "kernel": out.get("kernel", "").splitlines()[-20:]}
        if uptime is not None and self.vm_uptime is not None and uptime < self.vm_uptime:
            row["restarted"] = True
        self.vm_uptime = uptime if uptime is not None else self.vm_uptime
        if out.get("date", "").strip().isdigit():
            self.vm_since = out["date"].strip()
        self.write(row)

    def final_check(self):
        """At the end: what is still running, observed rather than assumed. agentd job scopes in the VM (None if
        the VM cannot be asked, which does not count as clean) and the state of the app's latest session."""
        if self.unconfirmed_submit is not None:
            self.settle_submit()
        latest = latest_session()
        status = status_of(latest) if latest else {}
        return {"vm_job_scopes": vm_jobs_running(), "app_latest": latest, "app_latest_state": status.get("state"),
                "app_latest_survivors": status.get("surviving_processes")}

    def settle_submit(self):
        """A submit that got no reply is settled only by looking: every agentd job directory created since then
        (root-owned, listed through droid's sudo) must be known to agentd as ended, or be gone from it. Returns why
        it is not settled, or None (and clears the latch)."""
        code, text, _ = vm_shell(f"sudo -n find /var/lib/agentd/jobs -mindepth 1 -maxdepth 1 -type d "
                                 f"-newermt @{self.unconfirmed_submit} -printf '%f\\n'", 30)
        if code != 0:
            return "a submit got no reply, and agentd's jobs cannot be listed to settle it"
        for job_id in re.findall(r"^[0-9a-f]{16}$", text, re.M):
            try:
                status, job = self.agentd.call("GET", f"/v1/jobs/{job_id}", timeout=20)
            except Exception:
                return f"a submit got no reply, and job {job_id} cannot be read"
            ended = status == 200 and isinstance(job, dict) and job.get("state") in ("exited", "failed", "cancelled")
            if status == 404:
                # agentd writes run.sh last, then registers the job: a 404 means "never will" only once run.sh is
                # over a minute old (agentd restarted and forgot it). Without run.sh, creation may still be running.
                code, out, _ = vm_shell(f"sudo -n stat -c %Y /var/lib/agentd/jobs/{job_id}/run.sh && date +%s", 30)
                times = out.split()
                ended = code == 0 and len(times) == 2 and all(t.isdigit() for t in times) and int(times[1]) - int(times[0]) > 60
            if not ended:  # a 401/503, a malformed reply or an unknown state is no evidence that it ended
                state = job.get("state") if status == 200 and isinstance(job, dict) else f"HTTP {status}"
                return f"a submit got no reply, and job {job_id} is not seen to have ended ({state})"
        self.write({"type": "settled", "since": self.unconfirmed_submit, "jobs": re.findall(r"^[0-9a-f]{16}$", text, re.M)})
        self.unconfirmed_submit = None
        return None

    def blocker(self, kind):
        """Why work of this kind must not start now, or None. One piece of work at a time: an app session not seen to
        end, or a job still running in the VM (one whose end was not confirmed, or one agentd accepted although the
        reply was lost), holds back what would run beside it."""
        if self.unconfirmed_start is not None:
            latest = latest_session()
            if latest is None:
                return "an app start is unconfirmed and the app's latest session cannot be read"
            if latest != self.unconfirmed_start:
                self.unresolved_app = latest  # it did start after all: wait for it to end
            self.unconfirmed_start = None
        if self.unconfirmed_submit is not None:
            unsettled = self.settle_submit()
            if unsettled:
                return unsettled
        if self.unresolved_app:
            if status_of(self.unresolved_app).get("state") not in ("exited", "failed"):
                return f"app session {self.unresolved_app} has not ended"
            self.unresolved_app = None
        if kind != "app" and self.vm_stopped:
            return "VM side stopped (backlog §21)"
        if kind != "app" and self.failures >= 2:
            return "agentd unreachable (outage)"
        if kind != "app" and self.guard != ("on", True):
            # The plan runs with the LAN guard on: the soak sets it at its start and, here, requires what the heartbeats see.
            return f"the LAN guard is not on (state {self.guard[0]}, block_lan {self.guard[1]})"
        busy = vm_jobs_running() if not self.vm_stopped else None
        if kind != "app" and busy is None:
            return "cannot check the VM for running jobs"
        if busy:
            return f"{busy} agentd job scope(s) still active in the VM"
        return None

    def next_vm_job(self, kind):
        if kind == "heavy":
            return VMJob(self, "heavy", None, self.args.heavy_harness, "zstd", heavy_task(self.rng), 1800)
        if kind == "browser":
            return VMJob(self, "browser", None, self.args.browser_harness, "page", browser_task(self.rng), 600)
        harness, task = vm_rotation(self.vm_index)
        self.vm_index += 1
        return VMJob(self, "job", self.vm_index - 1, harness, task, vm_suite.make_task(task, self.rng), 600)

    def next_app_cell(self):
        harness, task = app_rotation(self.app_index)
        self.app_index += 1
        return AppCell(self, self.app_index - 1, harness, task, self.args.app_timeout, self.args.always_on)

    def turn_lan_guard_on(self):
        """Remember agentd's block_lan and set it to true. Raises if it cannot be read or set (the run must not go on
        with the guard off: it would report the guard criterion as failed all night)."""
        status, current = self.agentd.call("GET", "/v1/settings")
        if status != 200 or not isinstance(current, dict) or not isinstance(current.get("block_lan"), bool):
            raise RuntimeError(f"could not read agentd's block_lan (HTTP {status})")
        self.lan_before = current["block_lan"]
        status, saved = self.agentd.call("POST", "/v1/settings", {"block_lan": True}, timeout=180)
        if status != 200 or saved != {"block_lan": True}:
            raise RuntimeError(f"could not turn agentd's LAN guard on (HTTP {status})")

    def restore_lan_guard(self):
        """Put block_lan back as it was; the value agentd then reports, or None. Never raises."""
        if self.lan_before is None:
            return None
        try:
            status, saved = self.agentd.call("POST", "/v1/settings", {"block_lan": self.lan_before}, timeout=180)
            return saved.get("block_lan") if status == 200 and isinstance(saved, dict) else None
        except Exception:
            return None

    def start_record(self, saved, during):
        repo = hashlib.sha256((HERE / "agentd" / "agentd.py").read_bytes()).hexdigest()
        _, vm_hash, _ = vm_shell("sha256sum /opt/agentd/agentd.py", 30)
        _, vm_models, _ = vm_shell("grep -m1 '^TEST_MODELS = ' /opt/agentd/agentd.py", 30)
        apk = adb_shell(f"pm path {APP}", 15).strip().splitlines()
        apk_hash = adb_shell(f"sha256sum {apk[0][len('package:'):]}", 30).split()[:1] if apk else []
        self.write({"type": "start", "stay_on_while_plugged_in": {"before": saved, "during": during},
                    "block_lan": {"before": self.lan_before, "during": True},
                    "screen_off_timeout": adb_shell("settings get system screen_off_timeout", 15).strip(),
                    "phantom_restrictions": adb_shell("getprop persist.sys.fflag.override.settings_enable_monitor_phantom_procs", 15).strip(),
                    "build": adb_shell("getprop ro.build.id", 15).strip(), "agentd_sha256": {"repo": repo, "vm": vm_hash.split()[:1]},
                    "agentd_test_models_match": vm_models.strip() == "TEST_MODELS = " + json.dumps(run_suite.TEST_MODELS),
                    "app_apk_sha256": apk_hash, "test_models": run_suite.TEST_MODELS, "args": vars(self.args),
                    "until": self.end_wall})

    def loop(self, deadline):
        a, start = self.args, time.monotonic()
        timers = {"heartbeat": Every(a.heartbeat, start), "android": Every(a.android_every, start + 5),
                  "vm": Every(a.vm_every, start + 10), "job": Every(a.job_every, start + a.job_offset),
                  "app": Every(a.job_every, start + a.job_offset + a.job_every / 2),
                  "heavy": Every(a.heavy_every, start + a.heavy_offset), "browser": Every(a.heavy_every, start + a.browser_offset)}
        pending, self.current, self.timers = collections.deque(), None, timers
        while True:
            now = time.monotonic()
            for name in ("heartbeat", "android", "vm"):
                if not timers[name].due(now):
                    continue
                if self.vm_stopped and name != "android":
                    self.beats_suppressed += name == "heartbeat"  # unanswered for the availability count
                else:
                    getattr(self, {"heartbeat": "heartbeat", "android": "android_sample", "vm": "vm_sample"}[name])()
            if time.monotonic() < deadline:  # fresh: the observations above take time
                for kind in ("job", "app", "heavy", "browser"):
                    if timers[kind].due(time.monotonic()):
                        if kind in pending:  # still waiting from the last period: one is enough
                            self.write({"type": "missed", "kind": kind})
                        else:
                            pending.append(kind)
            if self.current is not None and self.current.poll(time.monotonic()):
                self.write(self.current.done)
                self.current = None
            if self.current is None and pending and time.monotonic() < deadline:
                kind = pending.popleft()
                blocker = self.blocker(kind)
                if blocker:
                    self.write({"type": "skipped", "kind": kind, "error": blocker})
                elif time.monotonic() >= deadline:  # the blocker's checks can cross it too
                    pending.clear()
                else:
                    self.current = self.next_app_cell() if kind == "app" else self.next_vm_job(kind)
                    self.current.launch()
            if time.monotonic() >= deadline and self.current is None:
                timers["heartbeat"].close(deadline)  # heartbeats the final work kept from running are unanswered
                return
            time.sleep(1)


def summarize(rows):
    def share(items):  # QUOTA rows are reported apart, not as failures
        items = [r for r in items if r.get("result") != "QUOTA"]
        return f"{sum(r.get('result') == 'PASS' for r in items)}/{len(items)}"
    beats = [r for r in rows if r["type"] == "heartbeat"]
    answered = sum(1 for r in beats if r.get("health_ok"))
    # Heartbeat periods that passed while the loop was busy (a long verification, an outage's diagnostics) count as
    # unanswered: availability is not claimed for time that was not measured.
    skipped = sum((r.get("heartbeats_skipped") or 0) + (r.get("heartbeats_suppressed") or 0) for r in rows if r["type"] == "end")
    jobs, extra = [r for r in rows if r["type"] == "job"], [r for r in rows if r["type"] in ("heavy", "browser")]
    apps, android, vm = [r for r in rows if r["type"] == "app"], [r for r in rows if r["type"] == "android"], [r for r in rows if r["type"] == "vm"]
    outages = [r for r in rows if r["type"] == "outage"]
    kills = [line for r in android for line in r.get("logcat", []) if re.search(r"Killing|lowmemorykiller|excessive cpu", line)
             and re.search(r"crosvm|virtualization", line)]
    thermal = [r["thermal"]["status"] for r in android if r.get("thermal", {}).get("status") is not None]
    restarts = sum(1 for r in vm if r.get("restarted")) + sum(1 for r in android if r.get("crosvm_changed"))
    summary = {
        "type": "summary", "heartbeats": len(beats), "heartbeats_skipped": skipped, "health_answered": answered,
        "fetch_ok": sum(1 for r in beats if r.get("fetch_ok")), "jobs": share(jobs), "heavy": share([r for r in extra if r["type"] == "heavy"]),
        "browser": share([r for r in extra if r["type"] == "browser"]), "app_cells": share(apps),
        "app_never_blocked": sum(1 for r in apps if (r.get("checks") or {}).get("never_blocked")),
        "app_screen_off": share([r for r in apps if r.get("screen_off")]) if apps else "0/0",
        "outages": len(outages), "s21": sum(1 for r in outages if r.get("s21")),
        "resumed": [r["t"] for r in rows if r["type"] == "resumed"],
        "vm_stopped": next((r["t"] for r in outages if r.get("action", "").startswith("VM side stopped")), None),
        "reopened": sum(1 for r in outages if "attempt" in r), "recovered": sum(1 for r in outages if r.get("recovered")), "vm_restarts": restarts, "kill_lines": kills[:20],
        "thermal_max": max(thermal) if thermal else None,
        "battery_temp_max": max((r["battery"]["temp_c"] for r in android if r["battery"].get("temp_c") is not None), default=None),
        "mem_available_min_mb": min((r["mem_mb"]["MemAvailable"] for r in android if "MemAvailable" in r.get("mem_mb", {})), default=None),
        "crosvm_rss_max_mb": max((p["rss_mb"] for r in android for p in r.get("crosvm", [])), default=None),
        "quota": sum(1 for r in rows if r.get("result") == "QUOTA"),
        "skipped": sum(1 for r in rows if r["type"] == "skipped"), "missed": sum(1 for r in rows if r["type"] == "missed")}
    jobs = [r for r in jobs if r.get("result") != "QUOTA"]
    passed = sum(1 for r in jobs if r.get("result") == "PASS")
    end = next((r for r in rows if r["type"] == "end"), {})
    summary["criteria"] = {  # the plan's pass criteria, and the run itself: to its deadline, cleaned up, setting restored
        "ran_to_the_deadline": end.get("outcome") == "finished",
        "setting_restored": end.get("restored") is True,
        # Clean only if seen to be clean at the end: no agentd job scope (a VM that cannot be asked is not clean)
        # and the app's latest session ended.
        "nothing_left_running": bool(end) and not end.get("unresolved_app") and not end.get("cancelled_in_flight")
                                and end.get("unconfirmed_start") is None and end.get("unconfirmed_submit") is None
                                and (end.get("final_check") or {}).get("vm_job_scopes") == 0
                                and (end.get("final_check") or {}).get("app_latest_state") in ("exited", "failed")
                                # A process that outlived a session's sweep may still run: never clean.
                                and not (end.get("final_check") or {}).get("app_latest_survivors")
                                and not any((r.get("status") or {}).get("surviving_processes") for r in apps),
        "health_99": bool(beats) and answered >= 0.99 * (len(beats) + skipped), "no_vm_restarts": restarts == 0,
        "vm_side_ran_to_the_end": not any(r.get("action", "").startswith("VM side stopped") for r in outages)
                                  and not any(r.get("vm_stopped") for r in rows if r["type"] == "end"),
        "jobs_95": bool(jobs) and passed >= 0.95 * len(jobs),
        "lan_guard_on": any(r.get("health_ok") for r in beats)
                        and all(r.get("guard") == "on" and r.get("block_lan") is True for r in beats if r.get("health_ok")),
        "heavy_and_browser_all": {r["type"] for r in extra} == {"heavy", "browser"} and all(r.get("result") in ("PASS", "QUOTA") for r in extra)
                                 and {r["type"] for r in extra if r.get("result") == "PASS"} == {"heavy", "browser"},
        "below_moderate": bool(thermal) and max(thermal) < 2,  # THERMAL_STATUS_MODERATE
        "no_kills": not kills}
    return summary


def until_deadline(until, hours):
    """Monotonic deadline and its wall-clock time: the next `until` (HH:MM, local) or `hours` from now, whichever is first."""
    now = datetime.datetime.now().astimezone()
    end = now + datetime.timedelta(hours=hours)
    if until:
        hour, minute = map(int, until.split(":"))
        at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if at <= now:
            at += datetime.timedelta(days=1)
        end = min(end, at)
    return time.monotonic() + (end - now).total_seconds(), end.isoformat(timespec="seconds")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", required=True, help="JSON lines results file (appended)")
    parser.add_argument("--artifacts", required=True, help="directory for outage captures and failed jobs' files (private)")
    parser.add_argument("--hours", type=float, default=7)
    parser.add_argument("--until", help="local HH:MM to stop at, if before --hours")
    parser.add_argument("--heartbeat", type=int, default=60)
    parser.add_argument("--job-every", type=int, default=900, help="VM job period; the app cells run at the same period, offset by half")
    parser.add_argument("--job-offset", type=int, default=60)
    parser.add_argument("--heavy-every", type=int, default=7200, help="period of the CPU-heavy job and of the browser job")
    parser.add_argument("--heavy-offset", type=int, default=1500)
    parser.add_argument("--browser-offset", type=int, default=3300)
    parser.add_argument("--android-every", type=int, default=300)
    parser.add_argument("--vm-every", type=int, default=300)
    parser.add_argument("--app-timeout", type=int, default=660)
    parser.add_argument("--heavy-harness", default="claude", choices=VM_HARNESSES)
    parser.add_argument("--browser-harness", default="claude", choices=VM_HARNESSES)
    parser.add_argument("--recover-wait", type=int, default=300, help="seconds to wait for health after reopening the Terminal")
    parser.add_argument("--recover-every", type=int, default=900, help="at most one reopen per this many seconds")
    parser.add_argument("--max-recoveries", type=int, default=4, help="at most this many reopens (VM not running); then needs_owner")
    parser.add_argument("--vm-start", type=int, default=0, help="rotation index of the first VM job (to resume)")
    parser.add_argument("--app-start", type=int, default=0, help="rotation index of the first app cell (to resume)")
    parser.add_argument("--always-on", action="store_true",
                        help="the app has Always on turned on: after a session its service must still be up (wake lock released)")
    args = parser.parse_args()
    assert run_suite.TEST_MODELS == vm_suite.TEST_MODELS, "the two suites' TEST_MODELS differ"
    if not os.environ.get("ANDROID_SERIAL"):
        sys.exit("run it under scripts/tablet (ANDROID_SERIAL is not set)")
    # SIGTERM and SIGHUP end the run like Ctrl-C, so the finally block below restores the setting.
    def interrupt(signum, frame):
        raise KeyboardInterrupt(signal.Signals(signum).name)
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, interrupt)
    saved = adb_shell("settings get global stay_on_while_plugged_in", 15).strip()
    if not re.fullmatch(r"\d+|null", saved):
        sys.exit(f"could not read stay_on_while_plugged_in ({saved!r}); nothing changed")
    uid = re.search(r"uid:(\d+)", adb_shell(f"pm list packages -U {APP}", 15))
    if not uid:
        sys.exit(f"{APP} is not installed; nothing changed")
    for port in PORTS:
        run(["adb", "forward", f"tcp:{port}", f"tcp:{port}"], 15)
    deadline, end_wall = until_deadline(args.until, args.hours)
    with open(args.output, "a") as out:
        soak = Soak(args, out)
        soak.app_uid, soak.end_wall, soak.current = uid.group(1), end_wall, None
        outcome = "finished"
        try:
            soak.turn_lan_guard_on()
            adb_shell("settings put global stay_on_while_plugged_in 0", 15)  # owner-approved for this soak only
            soak.start_record(saved, adb_shell("settings get global stay_on_while_plugged_in", 15).strip())
            soak.loop(deadline)
            soak.android_sample()
            soak.vm_sample()
        except KeyboardInterrupt:
            outcome = "interrupted"
        except Exception as error:
            outcome = f"error: {type(error).__name__}: {error}"[:300]
            raise
        finally:
            in_flight = final = None
            try:
                if soak.current is not None:
                    in_flight = soak.current.cancel()
                final = soak.final_check()
            finally:
                adb_shell("settings delete global stay_on_while_plugged_in" if saved == "null"
                          else f"settings put global stay_on_while_plugged_in {saved}", 15)
                after = adb_shell("settings get global stay_on_while_plugged_in", 15).strip()
                lan_after = soak.restore_lan_guard()
                timers = getattr(soak, "timers", {})
                soak.write({"type": "end", "outcome": outcome, "stay_on_while_plugged_in": {"before": saved, "after": after},
                            "block_lan": {"before": soak.lan_before, "after": lan_after},
                            "restored": after == saved and lan_after == soak.lan_before,
                            "cancelled_in_flight": in_flight, "vm_stopped": soak.vm_stopped,
                            "heartbeats_skipped": timers["heartbeat"].skipped if "heartbeat" in timers else None,
                            "heartbeats_suppressed": soak.beats_suppressed, "unresolved_app": soak.unresolved_app,
                            "unconfirmed_start": soak.unconfirmed_start, "unconfirmed_submit": soak.unconfirmed_submit,
                            "final_check": final})
                soak.write(summarize(soak.rows))


if __name__ == "__main__":
    main()
