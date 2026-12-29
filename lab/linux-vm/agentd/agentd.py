#!/usr/bin/env python3
"""agentd: runs agent harness jobs and ACP sessions inside the Android Linux VM for the phone app.

The app reaches it at 127.0.0.1:<port> on Android, through the Terminal app's port forwarding. Every request needs
`Authorization: Bearer <token>` (the root token in /etc/agentd/token, set at install, or the token of a client enrolled
with `sudo agentd-enroll`; while the root token file is missing or
blank, every request gets 503). One job runs at a time; the rest queue. Each job runs as the job user `agent` (no
sudo, no access to /etc/agentd; agentd refuses to start if it is root or in the sudo group) with no_new_privs, in its
own systemd scope (its own cgroup) under a timeout; when it ends, is cancelled or times out, everything left in the
scope is killed, including processes that used setsid or double-forked.

Layout: /var/lib/agentd/jobs/<id>/ is root-owned (0711) and holds prompt.txt, run.sh and log, written by agentd
only (O_EXCL|O_NOFOLLOW); the harness writes the log through the file descriptor it inherits. Only <id>/work/
belongs to the job user.

API (JSON unless noted):
  GET  /v1/health                         versions of installed harnesses (cached 5 min; ?refresh=1), browser
                                          CDP state, settings, LAN guard state, jobs that could not be stopped, and
                                          `vm_forwarder`: tasks, zombies and limit of the Terminal app's linux_vm_manager unit
  POST /v1/jobs   {harness, prompt, timeout?, files?: {name: base64}}  -> {id}
                  optional header Idempotency-Key: a retry with the same key and body gets 200 {id, replayed: true} and
                  makes no second job (422: other body; 409: the first request is still being handled); the key is
                  kept in <id>/idempotency for 24 hours, also across a restart (the job itself is then unknown: 404)
  GET  /v1/jobs/<id>                      state, exit code, seconds, stray processes killed, log tail
  GET  /v1/jobs/<id>/files                the job's work directory as a tar stream (application/x-tar, no
                                          Content-Length; read to the end of the connection)
  POST /v1/jobs/<id>/cancel               stop the job (a queued job never starts)
  GET  /v1/settings | POST /v1/settings {block_lan: bool}   (default false; 500, nothing saved, if the LAN guard fails)
  /v1/acp/…                               multi-turn ACP sessions (docs/ACP.md): acp_broker.py. Each adapter runs as the
                                          job user in its own scope (agentd-acp-<session>-<epoch>.scope) with stdio piped
                                          to agentd; the broker keeps a durable redacted log in /var/lib/agentd/acp/<id>/
  POST /v1/enroll {code, name}            the one route without a token: the code printed by `sudo agentd-enroll` gets the
                                          host app its own token (enrollment.py; docs/ACP.md section 12)
"""
import base64
import grp
import hashlib
import hmac
import http.server
import json
import os
import pathlib
import pwd
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:  # acp_broker.py, acp_redact.py, acp_asks.py and enrollment.py sit next to this file
    sys.path.insert(0, HERE)
import acp_broker  # noqa: E402
import enrollment  # noqa: E402

CONFIG = pathlib.Path(os.environ.get("AGENTD_CONFIG", "/etc/agentd"))
STATE = pathlib.Path(os.environ.get("AGENTD_STATE", "/var/lib/agentd"))
JOBS = STATE / "jobs"
RUNTIME = pathlib.Path(os.environ.get("AGENTD_RUNTIME", "/run/agentd"))  # the enrollment offer (tmpfs, root only)
USER = os.environ.get("AGENTD_USER", "agent")  # the job user; never the Terminal's `droid`, which has sudo
PRIVILEGED_GROUPS = ("root", "sudo")
GUARD = os.environ.get("AGENTD_LAN_GUARD", "/usr/local/sbin/agent-lan-guard")
# While everything is testing, jobs use each provider's cheapest model, so every job is cheap whoever starts it (owner
# decision, 18 October 2026; the same models as run_suite.py and vm_suite.py, checked by tests/test_agentd.py). Before
# real users the default becomes the user's choice or the harness's own (HARDENING_BACKLOG.md §22).
TEST_MODELS = {"chatgpt": "gpt-6-luna", "claude": "claude-haiku-5-5", "google": "gemini-3.8-flash",
               "mistral": "mistral-medium-3.5"}  # VM stays on Vibe 3.0.4 (D91 paused), whose built-in alias is mistral-medium-3.5
# The model an ACP session starts on unless its create body names one (docs/ACP.md section 4 `recommended_config`; D10, ends with
# the cheap-test-model rule): the same cheap models as above, spelled as each adapter offers them. OMP's and Pi's own defaults are
# Anthropic models (D11). Claude Code's alias `haiku` is its cheapest model. Checked against run_suite.py by tests/test_agentd.py.
ACP_RECOMMENDED = acp_broker.offered({
    "codex": {"model": TEST_MODELS["chatgpt"]},
    "claude": {"model": "haiku", "mode": "default"},
    "agy": {"model": TEST_MODELS["google"]},
    "pi": {"model": "openai/" + TEST_MODELS["chatgpt"]},
    "omp": {"model": "openai-codex/" + TEST_MODELS["chatgpt"]},
    "vibe": {"model": TEST_MODELS["mistral"]},
})
# The jobs' table: Oh My Pi is paused (acp_broker.PAUSED_HARNESSES, the one switch), so `omp` is not in it and a job that names it is refused.
HARNESSES = acp_broker.offered({
    "codex": f'codex exec --skip-git-repo-check -s danger-full-access -m {TEST_MODELS["chatgpt"]} "$PROMPT"',
    "claude": 'claude -p --permission-mode acceptEdits "--allowedTools=Read,Write,Edit,Bash,Grep,Glob,WebFetch" '
              f'--model {TEST_MODELS["claude"]} "$PROMPT"',
    # agy stops by itself after --print-timeout; run.sh sets PRINT_TIMEOUT to the job's timeout plus 30 s, so the job's
    # own timeout decides (as in the app since PR #23; vm_suite.py's lab tasks keep 300 s).
    "agy": f'agy -p "$PROMPT" --print-timeout "$PRINT_TIMEOUT" --dangerously-skip-permissions --model {TEST_MODELS["google"]}',
    "pi": f'pi -p --provider openai --model {TEST_MODELS["chatgpt"]} "$PROMPT"',
    "omp": f'omp -p --model openai-codex/{TEST_MODELS["chatgpt"]} "$PROMPT"',
    # --auto-approve approves every tool call (Vibe's default agent still asks before bash); --model takes the alias of a
    # [[models]] entry in the job user's ~/.vibe/config.toml (the VM operator creates it once, see vm_suite.py).
    "vibe": f'vibe -p "$PROMPT" --auto-approve --output text --model {TEST_MODELS["mistral"]}',
})
VERSIONS = {name: f"{name} --version" for name in HARNESSES}
TEST_MODE = os.environ.get("AGENTD_TEST_MODE") == "1"
if TEST_MODE:
    # Tests only: set by a runtime drop-in during testing, never by install.sh. The prompt runs as a bash script.
    HARNESSES["test-shell"] = 'bash -c "$PROMPT"'
    VERSIONS.update({"test-empty": "true", "test-slow": "sleep 120", "test-detached": "setsid sleep 600 & sleep 120"})
# Told to every real job so agents use the shared browser instead of launching their own.
BROWSER_NOTE = ("A Chromium browser is already running for you with the Chrome DevTools Protocol at http://127.0.0.1:9222 "
                "(Playwright: chromium.connect_over_cdp('http://127.0.0.1:9222')). Use it for web pages that need JavaScript.")
LOG_TAIL = 4000
TERM_GRACE, KILL_GRACE = 10, 15  # seconds from SIGTERM to SIGKILL, and from SIGKILL until agentd gives up waiting

jobs, lock, work_queue = {}, threading.Lock(), queue.Queue()
settings_lock = threading.Lock()  # settings.json and the LAN guard change together
guard = {"state": "unknown", "error": "not applied yet", "inputs": None, "at": None}
versions_cache = {"at": 0.0, "data": None}
versions_lock = threading.Lock()
uncontained = set()  # jobs whose processes could not be confirmed stopped; shown in /v1/health
KEY_SECONDS = 24 * 3600  # an Idempotency-Key is remembered this long after its job was made
KEY_TEXT = re.compile(r"[A-Za-z0-9_-]{16,64}")
keys = {}  # Idempotency-Key -> {"sha256", "id", "created", "pending"}; guarded by `lock`
BROKER = None  # the ACP broker (acp_broker.Broker), made by main()
enroll_state = {"key": None, "book": None}
enroll_lock = threading.Lock()


def log(message):
    print(message, file=sys.stderr, flush=True)  # the journal


def user_ids():
    entry = pwd.getpwnam(USER)
    return entry.pw_uid, entry.pw_gid, entry.pw_dir


def enrollments():
    """The enrollment book for the current CONFIG and RUNTIME directories (docs/ACP.md section 12)."""
    with enroll_lock:
        key = (str(CONFIG), str(RUNTIME))
        if enroll_state["key"] != key:
            enroll_state.update(key=key, book=enrollment.Enrollment(CONFIG, RUNTIME))
        return enroll_state["book"]


class AcpHost:
    """What the ACP broker uses of agentd, looked up when called: the workstation launcher replaces user_ids and
    subprocess.Popen after this module has loaded."""
    subprocess = subprocess

    @property
    def USER(self):
        return USER

    def user_ids(self):
        return user_ids()

    def drop_privileges(self, uid, gid):
        return drop_privileges(uid, gid)

    def systemctl(self, *args, timeout=30):
        return systemctl(*args, timeout=timeout)

    def stop_scope(self, unit, wait=None):
        return stop_scope(unit, wait)

    def guard_blocks(self):
        """Why no adapter may start or take a prompt now (the LAN guard rule of the jobs, docs/ACP.md section 9.4), or None."""
        return guard_blocks_jobs()


def drop_privileges(uid, gid):
    """setpriv argv: become the job user without PAM (a PAM session could move the job out of its scope). With
    no_new_privs, setuid programs (sudo, su) and file capabilities give nothing to the job or anything it starts."""
    return ["setpriv", f"--reuid={uid}", f"--regid={gid}", "--init-groups", "--no-new-privs"]


def job_user_problem():
    """Why the job user must not run jobs (root, or in a group that can become root), or None. A sudoers entry naming
    the user is not seen here; install.sh checks `sudo -l -U`, and no_new_privs makes sudo useless to a job anyway."""
    try:
        entry = pwd.getpwnam(USER)
    except KeyError:
        return f"job user {USER!r} does not exist; re-run install.sh"
    if entry.pw_uid == 0:
        return f"job user {USER!r} is root"
    groups = set(os.getgrouplist(USER, entry.pw_gid))
    found = []
    for name in PRIVILEGED_GROUPS:
        try:
            if grp.getgrnam(name).gr_gid in groups:
                found.append(name)
        except KeyError:  # no such group here
            pass
    return f"job user {USER!r} is in group {', '.join(found)}" if found else None


def write_new(path, data, mode=0o644):
    """Create a root-owned file that must not exist yet; never follows a symlink."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(fd)


class KeyRecordError(OSError):
    """The Idempotency-Key record of a new job could not be written."""


def idempotency_key(value):
    """The key in an Idempotency-Key header value (the quotes are optional), or None if it is not 16 to 64 of [A-Za-z0-9_-]."""
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1]
    return value if KEY_TEXT.fullmatch(value) else None


def claim_key(key):
    """Look a key up before the request's body is read. None: the key was free and is now reserved for the caller, who
    must release_key() it unless a job recorded it. Otherwise a copy of what is known: pending (the first request is
    still being handled) or the job it made. A record older than 24 hours is forgotten."""
    with lock:
        now = time.time()
        for old in [k for k, v in keys.items() if not v["pending"] and now - v["created"] >= KEY_SECONDS]:
            del keys[old]
        if key in keys:
            return dict(keys[key])
        keys[key] = {"sha256": None, "id": None, "created": now, "pending": True}
        return None


def release_key(key):
    """Drop the reservation of a request that made no job; a key a job recorded stays."""
    with lock:
        if key in keys and keys[key]["pending"]:
            del keys[key]


def load_keys():
    """At start: the records under 24 hours old in the job directories, so that a replay after a restart finds its job id."""
    now = time.time()
    for record in JOBS.glob("*/idempotency"):
        try:
            entry = json.loads(record.read_text())
            key, sha, created = entry["key"], entry["sha256"], float(entry["created"])
            if not (re.fullmatch(r"[0-9a-f]{16}", record.parent.name) and isinstance(key, str) and KEY_TEXT.fullmatch(key)
                    and isinstance(sha, str)) or now - created >= KEY_SECONDS:
                continue
        except (OSError, ValueError, KeyError, TypeError):
            continue  # not a record; the job's directory is not ours to judge
        if key not in keys or keys[key]["created"] < created:
            keys[key] = {"sha256": sha, "id": record.parent.name, "created": created, "pending": False}


def log_tail(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except (FileNotFoundError, OSError):
        return ""
    with os.fdopen(fd, "rb") as handle:
        handle.seek(max(0, os.fstat(fd).st_size - LOG_TAIL))
        return handle.read(LOG_TAIL).decode("utf-8", "replace")


# --- settings and LAN guard -------------------------------------------------------------------------------------

def settings():
    """Default off (D18, 19 October 2026) only when settings.json is MISSING, or is a JSON object without the key block_lan.
    A present block_lan that is a JSON boolean is used as is; a present one that is not a boolean (1, "true", null, ...)
    may have been meant as true, so it counts as on (logged). A file that exists but is empty, whitespace-only, truncated,
    not JSON, not an object, unreadable or a directory also errs on the guard-on side (logged)."""
    try:
        data = json.loads((CONFIG / "settings.json").read_text())
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as error:  # JSONDecodeError and UnicodeDecodeError are ValueErrors
        log(f"settings.json unreadable ({error}); treating the LAN guard as ON")
        return {"block_lan": True}
    if "block_lan" not in data:
        return {"block_lan": False}
    if not isinstance(data["block_lan"], bool):
        log(f"settings.json has an invalid block_lan ({data['block_lan']!r}); treating the LAN guard as ON")
        return {"block_lan": True}
    return {"block_lan": data["block_lan"]}


def save_settings(values):
    temporary = CONFIG / f".settings.{secrets.token_hex(4)}"
    try:
        write_new(temporary, json.dumps(values).encode(), 0o600)
        os.replace(temporary, CONFIG / "settings.json")
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def guard_inputs():
    try:
        result = subprocess.run([GUARD, "inputs"], capture_output=True, text=True, timeout=30)
        return json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def guard_unchanged(block):
    """True if the live rules are the ones agentd's setting asks for, as last applied; False if they were changed,
    were applied for the other setting, or cannot be checked."""
    try:
        return subprocess.run([GUARD, "check", "on" if block else "off"], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def apply_lan_guard(block):
    """Apply the guard; returns None on success or the error. Caller holds settings_lock."""
    inputs = guard_inputs() if block else None
    try:
        result = subprocess.run([GUARD, "on" if block else "off"], capture_output=True, text=True, timeout=60)
        code, error = result.returncode, (result.stderr or result.stdout).strip()[-2000:]
    except (OSError, subprocess.TimeoutExpired) as exc:
        code, error = -1, repr(exc)
    with lock:
        guard["at"] = time.time()
        if code == 0:
            guard.update(state="on" if block else "off", error=None, inputs=inputs)
            return None
        # Exit 1: the guard left the previous rules in place. Anything else: the rules are unknown.
        if code != 1:
            guard["state"] = "unknown"
        guard["error"] = f"agent-lan-guard {'on' if block else 'off'} failed (exit {code}): {error}"
    log("LAN GUARD FAILURE: " + guard["error"])
    return guard["error"]


def guard_blocks_jobs():
    """Fail closed: while the LAN should be blocked and the guard is not confirmed on, no job may run."""
    with lock:
        state, error = guard["state"], guard["error"]
    if settings()["block_lan"] and state != "on":
        return f"LAN guard is not active ({error}); jobs are refused until it is"
    return None


def recheck_uncontained():
    """Clear jobs whose scope is now confirmed gone; called by the watcher."""
    for job_id in sorted(uncontained):
        if stop_scope(unit_of(job_id), wait=2):
            log(f"job {job_id}: its processes are gone now")
            uncontained.discard(job_id)


def stop_leftover_scopes():
    """At startup: stop scopes a previous agentd left; those that cannot be confirmed stopped stay listed. Returns the ACP
    sessions whose adapter scopes could not be confirmed stopped: {session id: [unit, …]} ({} when every scope is gone), or None
    when the scopes could not be listed (the broker then keeps every session it has quarantined: docs/ACP.md 9.7)."""
    systemctl("stop", "--no-block", "agentd-probe-*.scope", "agentd-acp-probe-*.scope")
    result = systemctl("list-units", "--all", "--plain", "--no-legend", "agentd-job-*.scope")
    units = [line.split()[0] for line in result.stdout.splitlines() if line.strip()] if result and result.returncode == 0 else []
    for unit in units:
        match = re.fullmatch(r"agentd-job-([0-9a-f]{16})\.scope", unit)
        if match and not stop_scope(unit):
            uncontained.add(match.group(1))
    result = systemctl("list-units", "--all", "--plain", "--no-legend", "agentd-acp-*.scope")
    if not result or result.returncode != 0:
        return None
    units = [line.split()[0] for line in result.stdout.splitlines() if line.strip()]
    stuck = {}
    for unit in units:
        match = re.fullmatch(r"agentd-acp-([0-9a-f]{16})-[0-9]+\.scope", unit)
        if match and not stop_scope(unit):
            stuck.setdefault(match.group(1), []).append(unit)
    return stuck


def watch_guard():
    """Re-apply when the guard is not in the wanted state, its inputs (gateway, DNS, DHCP server, directly connected
    networks) changed, or its rules were changed by something else (until re-applied, jobs are refused)."""
    while True:
        time.sleep(60)
        try:
            with settings_lock:
                block = settings()["block_lan"]
                with lock:
                    state, applied = guard["state"], guard["inputs"]
                if state == ("on" if block else "off") and not guard_unchanged(block):
                    log("LAN guard rules were changed outside agentd; re-applying")
                    with lock:
                        guard.update(state="unknown", error="rules changed outside agentd")
                    state = "unknown"
                if state != ("on" if block else "off") or (block and guard_inputs() not in (None, applied)):
                    apply_lan_guard(block)
            recheck_uncontained()
        except Exception as error:  # the watcher must keep running
            log(f"guard watcher: {error!r}")


# --- jobs --------------------------------------------------------------------------------------------------------

def unit_of(job_id):
    return f"agentd-job-{job_id}.scope"


def systemctl(*args, timeout=30):
    try:
        return subprocess.run(["systemctl", *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        log(f"systemctl {' '.join(args)}: {error!r}")
        return None


def scope_processes(unit, timeout=30):
    """PIDs in the unit's cgroup: [] if the unit or its cgroup is gone, None if that cannot be determined."""
    result = systemctl("show", "--property=ControlGroup", "--value", unit, timeout=timeout)
    if not result or result.returncode != 0:
        return None
    group = result.stdout.strip()
    if not group:
        return []
    try:
        return [int(p) for p in pathlib.Path(f"/sys/fs/cgroup{group}/cgroup.procs").read_text().split()]
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        return None


def stop_scope(unit, wait=None):
    """Kill everything in the cgroup; True once the scope is confirmed inactive and empty. Never raises."""
    deadline = time.monotonic() + (KILL_GRACE if wait is None else wait)
    left = lambda: max(1.0, deadline - time.monotonic())  # every systemctl call shares the budget
    while True:
        systemctl("kill", "--signal=SIGKILL", unit, timeout=left())
        # --no-block: a scope that cannot stop must not hold this call for systemd's own stop timeout.
        systemctl("stop", "--no-block", unit, timeout=left())
        result = systemctl("show", "--property=ActiveState", "--value", unit, timeout=left())
        active = result.stdout.strip() if result and result.returncode == 0 else None
        processes = scope_processes(unit, timeout=left()) if active in ("inactive", "failed") else None
        if processes == []:
            systemctl("reset-failed", unit, timeout=left())
            return True
        if time.monotonic() > deadline:
            log(f"{unit}: could not confirm that it stopped (state {active}, processes {processes})")
            return False
        time.sleep(0.5)


def run_jobs():
    while True:
        job_id = work_queue.get()
        try:
            run_job(job_id)
        except Exception as error:  # a broken job must not stop the queue
            log(f"job {job_id}: {error!r}")
            contained = stop_scope(unit_of(job_id))
            with lock:
                jobs[job_id].update(state="failed", error=repr(error))
                jobs[job_id].pop("pid", None)
                if not contained:
                    uncontained.add(job_id)


def run_job(job_id):
    job, directory, unit = jobs[job_id], JOBS / job_id, unit_of(job_id)
    with lock:
        if job["state"] != "queued":  # cancelled while queued: it never starts
            return
        job.update(state="running", started=time.time())
    refused = guard_blocks_jobs()
    if refused:
        with lock:
            job.update(state="failed", error=refused, seconds=0)
        return
    uid, gid, home = user_ids()
    log_fd = os.open(directory / "log", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o640)
    try:
        # systemd-run --scope puts this process (and so all its descendants) in a new cgroup, then execs setpriv.
        process = subprocess.Popen(
            ["systemd-run", "--scope", "--quiet", "--collect", f"--unit={unit}", "--property=TimeoutStopSec=10", "--",
             *drop_privileges(uid, gid), "/bin/bash", str(directory / "run.sh")],
            stdin=subprocess.DEVNULL, stdout=log_fd, stderr=subprocess.STDOUT, start_new_session=True,
            env={"HOME": home, "USER": USER, "LOGNAME": USER, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    finally:
        os.close(log_fd)
    with lock:
        job["pid"] = process.pid
    deadline, reason, code, term_at, kill_at = time.monotonic() + job["timeout"], None, None, None, None
    abandoned = False
    while True:
        try:
            code = process.wait(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            pass
        with lock:
            cancelled = job.get("cancel_requested", False)
        now = time.monotonic()
        if reason is None and (cancelled or now > deadline):
            reason, term_at = ("cancelled" if cancelled else "timeout"), now
            systemctl("kill", "--signal=SIGTERM", unit)
            process.terminate()  # in case the scope is not registered yet; safe until we reap it
        elif term_at and not kill_at and now > term_at + TERM_GRACE:
            kill_at = now
            systemctl("kill", "--signal=SIGKILL", unit)
            process.kill()
        elif kill_at and now > kill_at + KILL_GRACE:
            # Still alive after SIGKILL (e.g. stuck in uninterruptible I/O): stop waiting so the queue goes on.
            log(f"job {job_id}: still running {KILL_GRACE}s after SIGKILL; giving up on it")
            threading.Thread(target=process.wait, daemon=True).start()  # reap it if it ever exits
            abandoned = True
            break
    # Nothing a job started may outlive it.
    stray = scope_processes(unit)
    contained = stop_scope(unit)
    with lock:
        job.pop("pid", None)
        job.update(exit=code, timed_out=reason == "timeout", seconds=round(time.time() - job["started"], 1),
                   stray_processes_killed=None if stray is None else len([p for p in stray if p != process.pid]))
        if not contained:
            uncontained.add(job_id)
            job.update(state="failed", error=f"could not confirm that the job's processes stopped ({unit})")
        elif abandoned:  # its scope went away later, but it never exited when told to
            job.update(state="failed", error=f"the job did not exit within {KILL_GRACE}s of SIGKILL")
        else:
            job["state"] = "cancelled" if reason == "cancelled" else "exited"


def create_job(request, key=None, digest=None):
    harness, prompt = request.get("harness"), request.get("prompt")
    if isinstance(harness, str) and harness in acp_broker.PAUSED_HARNESSES:
        raise ValueError(f"harness {harness} is paused: {acp_broker.PAUSED_NOTE}")
    if harness not in HARNESSES or not isinstance(prompt, str) or not prompt:
        raise ValueError("harness and prompt required")
    timeout = max(10, min(int(request.get("timeout", 600)), 3600))
    job_id = secrets.token_hex(8)
    directory, work = JOBS / job_id, JOBS / job_id / "work"
    directory.mkdir(mode=0o711)  # root-owned: the user can reach work/ but cannot create or replace anything here
    os.chmod(directory, 0o711)
    try:
        work.mkdir(mode=0o700)  # root-owned and closed to the user until every file is written and owned
        os.chmod(work, 0o700)
        for name, data in (request.get("files") or {}).items():
            target = (work / name).resolve()  # only agentd has written under work/ so far
            if not str(target).startswith(str(work.resolve()) + os.sep):
                raise ValueError("bad file name " + name)
            target.parent.mkdir(parents=True, exist_ok=True)
            write_new(target, base64.b64decode(data))
        uid, gid, _ = user_ids()
        acp_broker.chown_tree_bottom_up(work, uid, gid, 0o755)
        text = prompt if harness.startswith("test-") else prompt + "\n\n" + BROWSER_NOTE
        write_new(directory / "prompt.txt", text.encode())
        write_new(directory / "run.sh", ("export PATH=$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin BROWSER=/bin/true "
                                         "LANG=C.UTF-8 AGENT_BROWSER_CDP=http://127.0.0.1:9222\n"
                                         f"PROMPT=$(cat {directory / 'prompt.txt'}) PRINT_TIMEOUT={timeout + 30}s\n"
                                         f"cd {work} && exec {HARNESSES[harness]} </dev/null\n").encode())
    except Exception:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    created = time.time()
    with lock:
        if key:  # the record goes in with the job, before the 201
            try:
                write_new(directory / "idempotency.tmp", json.dumps({"key": key, "sha256": digest, "created": created}).encode(), 0o600)
                os.replace(directory / "idempotency.tmp", directory / "idempotency")
                try:
                    dir_fd = os.open(str(directory), os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(dir_fd)
                    finally:
                        os.close(dir_fd)
                except OSError:
                    pass
            except OSError as error:
                shutil.rmtree(directory, ignore_errors=True)
                raise KeyRecordError(f"cannot record the Idempotency-Key: {error}") from None
            keys[key] = {"sha256": digest, "id": job_id, "created": created, "pending": False}
        jobs[job_id] = {"id": job_id, "harness": harness, "state": "queued", "timeout": timeout, "created": created}
    work_queue.put(job_id)
    return job_id


# The Terminal app's guest agent (linux_vm_manager.service) starts one socat per forwarded connection (every ssh login, every HTTP
# request to this port) and never waits for it: each one stays a zombie in the unit's cgroup until TasksMax is full, and then no
# new connection gets through until the VM restarts (measured 2 November 2026; docs/LINUX_VM_MODE.md "The forwarder leak").
# agentd-forwarder-fix installs a drop-in that stops the leak; health reports the numbers either way.
FORWARDER_CGROUP = pathlib.Path("/sys/fs/cgroup/system.slice/linux_vm_manager.service")
FORWARDER_DROPIN = pathlib.Path("/etc/systemd/system/linux_vm_manager.service.d/sigchld-ignore.conf")
FORWARDER_WARN_FRACTION = 0.5


def vm_forwarder():
    """The forwarder unit's task count, its limit and how many of its children are zombies ({"readable": false} where the cgroup is
    not there: not the VM). `warning` is plain words once the tasks pass half of the limit."""
    try:
        tasks = int((FORWARDER_CGROUP / "pids.current").read_text())
        limit_text = (FORWARDER_CGROUP / "pids.max").read_text().strip()
        pids = [p for p in (FORWARDER_CGROUP / "cgroup.procs").read_text().split() if p.isdigit()]
    except (OSError, ValueError):
        return {"readable": False}
    limit = int(limit_text) if limit_text.isdigit() else None
    zombies = 0
    for pid in pids:
        try:
            with open(f"/proc/{pid}/stat", "rb") as stat:
                zombies += stat.read().rpartition(b")")[2].split()[:1] == [b"Z"]
        except OSError:
            pass  # gone meanwhile
    installed = FORWARDER_DROPIN.exists()
    warning = None
    if limit and tasks >= limit * FORWARDER_WARN_FRACTION:
        warning = (f"The Terminal app's forwarder (linux_vm_manager) holds {tasks} of {limit} tasks, {zombies} of them dead socat processes "
                   f"it never cleaned up; at {limit} no new connection reaches the VM until it restarts. "
                   + ("The fix is installed but not running yet: sudo agentd-forwarder-fix restart." if installed
                      else "Fix: sudo agentd-forwarder-fix install, then sudo agentd-forwarder-fix restart."))
    return {"readable": True, "tasks": tasks, "tasks_max": limit, "zombies": zombies, "mitigation_installed": installed, "warning": warning}


def harness_versions(refresh=False):
    with versions_lock:
        if versions_cache["data"] is not None and not refresh and time.time() - versions_cache["at"] < 300:
            return versions_cache["data"]
        found = {}

        uid, gid, home = user_ids()

        def probe(name, command):
            # Its own scope, like a job, so whatever the probe starts (even with setsid) is killed with it, and no
            # leftover process can keep the pipes open.
            unit = f"agentd-probe-{secrets.token_hex(6)}.scope"
            try:
                process = subprocess.Popen(
                    ["systemd-run", "--scope", "--quiet", "--collect", f"--unit={unit}", "--", *drop_privileges(uid, gid),
                     "bash", "-lc", command],
                    text=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    start_new_session=True, env={"HOME": home, "USER": USER, "LOGNAME": USER, "PATH": "/usr/bin:/bin"})
            except OSError:
                found[name] = None
                return
            try:
                out, err = process.communicate(timeout=20)
                lines = (out or err or "").strip().splitlines()
                found[name] = lines[0].strip() if process.returncode == 0 and lines else None
            except subprocess.TimeoutExpired:
                found[name] = None
            finally:
                stop_scope(unit, wait=5)
                process.kill()
                try:
                    process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    log(f"version probe {name}: pipes still open after its scope was stopped")

        threads = [threading.Thread(target=probe, args=item, daemon=True) for item in VERSIONS.items()]
        for thread in threads:
            thread.start()
        give_up = time.monotonic() + 40
        for thread in threads:
            thread.join(max(0.0, give_up - time.monotonic()))
        versions_cache.update(at=time.time(), data={name: found.get(name) for name in VERSIONS})
        return versions_cache["data"]


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "agentd/1"
    timeout = 60

    def log_message(self, *args):
        pass

    def reply(self, status, body, content_type="application/json", headers=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def authorized(self):
        try:
            expected = (CONFIG / "token").read_text().strip()
        except (OSError, ValueError) as error:  # missing, unreadable or not text
            expected = ""
            # Type and errno only: a UnicodeDecodeError's repr holds the file's bytes, which may be the token.
            log(f"token file unreadable ({type(error).__name__}, errno {getattr(error, 'errno', None)})")
        if not expected:
            # Fail closed: an empty token would match a request without one.
            self.reply(503, {"error": "agentd has no valid token; re-run install.sh"})
            return False
        given = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if hmac.compare_digest(given.encode(), expected.encode()):  # bytes: a non-ASCII header is a mismatch, not a crash
            return True
        if given and enrollments().accepts(given):  # a token the host app got by enrollment (compared by SHA-256)
            return True
        self.reply(401, {"error": "unauthorized"})
        return False

    def content_length(self):
        """The body length one Content-Length header declares: a plain non-negative number, 0 when there is no header; None
        for anything else (a sign, a second header, text): such a request is refused before a byte of its body is read."""
        values = self.headers.get_all("Content-Length") or []
        if len(values) > 1:
            return None
        text = values[0].strip() if values else "0"
        return int(text or "0") if text.isascii() and (text.isdigit() or not text) else None

    def raw_body(self):
        length = self.content_length()
        if length is None:
            self.close_connection = True
            raise ValueError("bad Content-Length")
        if length > 64 << 20:
            raise ValueError("request too large")
        data = self.rfile.read(length)
        if len(data) != length:
            raise ValueError("request body cut short")
        return data

    def stream_files(self, work):
        """The work directory as a tar stream, made by tar running as the user (it never follows the user's links
        with root's rights) and sent as it is produced, so memory use does not grow with the directory."""
        uid, gid, home = user_ids()
        tar = subprocess.Popen(["tar", "-C", str(work), "-cf", "-", "."], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               user=uid, group=gid, extra_groups=[], env={"PATH": "/usr/bin:/bin", "HOME": home})
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-tar")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            while chunk := tar.stdout.read(1 << 16):
                self.wfile.write(chunk)
        finally:
            tar.kill()
            tar.wait()

    def do_GET(self):
        if not self.authorized():
            return
        path, _, query = self.path.partition("?")
        if path == "/v1/health":
            try:
                browser = json.loads(urllib.request.urlopen("http://127.0.0.1:9222/json/version", timeout=3).read()).get("Browser")
            except Exception:
                browser = None
            with lock:
                lan_guard = dict(guard)
            return self.reply(200, {"ok": True, "harnesses": harness_versions("refresh=1" in query), "browser_cdp": browser,
                                    "settings": settings(), "lan_guard": lan_guard, "queue": work_queue.qsize(),
                                    "uncontained_jobs": sorted(uncontained), "enrolled_clients": enrollments().count(),
                                    "vm_forwarder": vm_forwarder(), "acp": BROKER.health() if BROKER else {"enabled": False}})
        if path.startswith("/v1/acp/"):
            return self.acp("GET", path, query)
        if path == "/v1/settings":
            return self.reply(200, settings())
        match = re.fullmatch(r"/v1/jobs/([0-9a-f]{16})(/files)?", path)
        if not match or match.group(1) not in jobs:
            return self.reply(404, {"error": "not found"})
        job_id = match.group(1)
        if match.group(2):
            return self.stream_files(JOBS / job_id / "work")
        with lock:
            job = {k: v for k, v in jobs[job_id].items() if k not in ("pid", "cancel_requested")}
        return self.reply(200, {**job, "log_tail": log_tail(JOBS / job_id / "log")})

    def do_POST(self):
        path, _, query = self.path.partition("?")
        if path == "/v1/enroll":  # the one route without a token: the code is the credential (docs/ACP.md section 12)
            return self.enroll()
        if not self.authorized():
            return
        if path.startswith("/v1/acp/"):
            headers = self.headers.get_all("Idempotency-Key") if path == "/v1/acp/sessions" else None
            key = idempotency_key(headers[0]) if headers is not None and len(headers) == 1 else None
            if headers is not None and not key:
                return self.reply(400, {"error": "Idempotency-Key must be 16 to 64 characters of A-Z, a-z, 0-9, _ and -", "code": "bad_request"})
            known = BROKER.claim_key(key) if key and BROKER else None  # reserved before the body is read, as for jobs
            try:
                return self.acp("POST", path, query, key, known)
            finally:
                if key and known is None and BROKER:
                    BROKER.release_key(key)  # a request that made no session leaves no record of its key
        headers = self.headers.get_all("Idempotency-Key") if path == "/v1/jobs" else None
        key = idempotency_key(headers[0]) if headers is not None and len(headers) == 1 else None
        known = claim_key(key) if key else None  # reserved before the body is read: a second request meanwhile is 409
        try:
            return self.post(path, key, known, keyed=headers is not None)
        finally:
            if key and known is None:
                release_key(key)  # a request that made no job leaves no record of its key

    def acp(self, method, path, query, key=None, known=None):
        """/v1/acp/…: the broker answers; this method only reads the body and writes the reply."""
        if BROKER is None:
            return self.reply(503, {"error": "ACP sessions are not enabled", "code": "acp_disabled"})
        body, digest = None, None
        if method == "POST":
            length = self.content_length()
            if length is None:
                self.close_connection = True
                return self.reply(400, {"error": "bad Content-Length", "code": "bad_request"})
            if length > BROKER.limits.body_bytes:
                # Read and drop what the client is still sending (up to the job API's own limit), so that it sees the 413
                # and not a broken pipe; a body beyond that is not read at all.
                left = length if length <= 64 << 20 else 0
                self.connection.settimeout(2)  # a client that sends nothing more gets its 413 after 2 s
                try:
                    while left > 0:
                        chunk = self.rfile.read(min(left, 1 << 16))
                        if not chunk:
                            break
                        left -= len(chunk)
                except OSError:
                    pass
                self.close_connection = True
                return self.reply(413, {"error": "request too large", "code": "too_large"})
            raw = self.rfile.read(length)
            if len(raw) != length:
                return self.reply(400, {"error": "request body cut short", "code": "bad_request"})
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return self.reply(400, {"error": "the body is not JSON", "code": "bad_request"})
            digest = hashlib.sha256(raw).hexdigest() if key else None
        try:
            result = BROKER.dispatch(method, path, query, body, known, key, digest)
        except acp_broker.ApiError as error:
            extra = {"Retry-After": str(error.extra["retry_after"])} if "retry_after" in error.extra else None
            return self.reply(error.status, error.body(), headers=extra)
        if result.files is not None:
            return self.stream_files(result.files)
        return self.reply(result.status, result.body)

    def enroll(self):
        length = self.content_length()
        if length is None:
            self.close_connection = True
            return self.reply(400, {"error": "bad Content-Length", "code": "bad_request"})
        if length > 4096:
            self.close_connection = True
            return self.reply(413, {"error": "request too large", "code": "too_large"})
        raw = self.rfile.read(length)
        try:
            request = json.loads(raw or b"{}")
        except ValueError:
            return self.reply(400, {"error": "the body is not JSON", "code": "bad_request"})
        try:
            issued = enrollments().submit(request)
        except enrollment.EnrollError as error:
            return self.reply(error.status, {"error": error.message, "code": error.code})
        log(f"enrolled client {issued['id']}")  # the id only: never the token
        return self.reply(200, issued, headers={"Cache-Control": "no-store"})

    def post(self, path, key, known, keyed):
        try:
            raw = self.raw_body()
            request = json.loads(raw or b"{}")
        except ValueError as error:
            return self.reply(400, {"error": str(error)})
        if keyed and not key:
            return self.reply(400, {"error": "Idempotency-Key must be 16 to 64 characters of A-Z, a-z, 0-9, _ and -"})
        if known is not None:
            if known["pending"]:
                return self.reply(409, {"error": "the first request with this key is still being handled; ask again"})
            if known["sha256"] != hashlib.sha256(raw).hexdigest():
                return self.reply(422, {"error": "that Idempotency-Key was used for a different request"})
            return self.reply(200, {"id": known["id"], "replayed": True})
        if path == "/v1/settings":
            with settings_lock:
                current = settings()
                wanted = dict(current, block_lan=bool(request.get("block_lan", current["block_lan"])))
                error = apply_lan_guard(wanted["block_lan"])
                if error:
                    return self.reply(500, {"error": error, "settings": current})
                try:
                    save_settings(wanted)
                except OSError as save_error:
                    # Keep the live rules and the saved setting the same: put the rules back as they were.
                    rollback = apply_lan_guard(current["block_lan"])
                    return self.reply(500, {"error": f"settings not saved ({save_error}); LAN guard "
                                                     + (f"rollback failed: {rollback}" if rollback else "rolled back"),
                                            "settings": current})
            return self.reply(200, wanted)
        if path == "/v1/jobs":
            refused = guard_blocks_jobs()
            if refused:
                return self.reply(503, {"error": refused})
            try:
                job_id = create_job(request, key, hashlib.sha256(raw).hexdigest() if key else None)
            except KeyRecordError as error:
                return self.reply(500, {"error": str(error)})
            except (ValueError, TypeError, OSError) as error:
                return self.reply(400, {"error": str(error)})
            return self.reply(201, {"id": job_id})
        match = re.fullmatch(r"/v1/jobs/([0-9a-f]{16})/cancel", path)
        if match and match.group(1) in jobs:
            with lock:
                job = jobs[match.group(1)]
                if job["state"] == "queued":
                    job["state"] = "cancelled"
                elif job["state"] == "running":
                    job["cancel_requested"] = True  # the runner stops the scope and sets the state
                state = "cancelling" if job["state"] == "running" else job["state"]
            return self.reply(200, {"id": job["id"], "state": state})
        return self.reply(404, {"error": "not found"})


def start_broker(stuck):
    """The ACP broker: its sessions are loaded from STATE/acp and its timers run. `stuck` is the startup containment result of
    stop_leftover_scopes(): {session id: [unit, …]} of scopes that could not be confirmed stopped, or None if they could not be
    listed. A session saved as failed/not_stopped stays quarantined until it says that scope is gone."""
    global BROKER
    # The shared redaction rules (acp_redaction_rules.json, installed next to acp_broker.py): without them no frame can be masked, so there is
    # no ACP broker (every /v1/acp route is 503 acp_disabled) and jobs run as before. Test mode may name another file.
    try:
        acp_broker.load_redaction_rules(os.environ.get("AGENTD_TEST_ACP_RULES") if TEST_MODE else None)
    except acp_broker.RulesError as error:
        log(f"ACP SESSIONS ARE OFF: {error}")
        return
    # The idle scan of the harnesses' session lists (docs/ACP.md 6.7) is on by default in production, off in test mode (AGENTD_ACP_IMPORT_SCAN sets either).
    limits = acp_broker.Limits.from_env(os.environ, TEST_MODE, import_scan=0 if TEST_MODE else acp_broker.IMPORT_SCAN_DEFAULT)
    test_cmd = os.environ.get("AGENTD_TEST_ACP_CMD") if TEST_MODE else None
    store = None
    if test_cmd:  # the fake agent keeps its sessions here, so session/load works after a park; the job user writes it
        store = STATE / "acp-test-store"
        store.mkdir(exist_ok=True)
        os.chmod(store, 0o1777)
    recommended = {name: dict(values) for name, values in ACP_RECOMMENDED.items()}
    if TEST_MODE and os.environ.get("AGENTD_TEST_RECOMMENDED"):  # tests only: {"test-acp": {"model": "smart"}, ...}
        recommended.update(json.loads(os.environ["AGENTD_TEST_RECOMMENDED"]))
    revive_first = os.environ.get("AGENTD_ACP_REVIVE_FIRST", "resume") if TEST_MODE else "resume"  # test mode only: "load" is the old order
    cwd_bound = None  # the default known-limits table (omp, pi)
    if TEST_MODE and os.environ.get("AGENTD_ACP_CWD_BOUND"):  # tests only: a comma list of harness names replaces it
        cwd_bound = {n.strip(): acp_broker.OMP_CWD_NOTE for n in os.environ["AGENTD_ACP_CWD_BOUND"].split(",") if n.strip()}
    BROKER = acp_broker.Broker(STATE, AcpHost(), limits, test_mode=TEST_MODE, test_cmd=test_cmd, test_store=store, log=log,
                               recommended=recommended, sweep_pending=True, revive_first=revive_first, cwd_bound=cwd_bound)  # a session that may own a scope waits for the verdict below
    BROKER.start()
    BROKER.adopt_uncontained(stuck)


def main():
    problem = job_user_problem()
    if problem:
        sys.exit(f"agentd: {problem}; not starting")
    JOBS.mkdir(parents=True, exist_ok=True)
    os.chmod(JOBS, 0o711)
    load_keys()
    stuck = stop_leftover_scopes()
    start_broker(stuck)
    with settings_lock:
        if apply_lan_guard(settings()["block_lan"]):
            log("LAN GUARD NOT APPLIED AT STARTUP; jobs are refused until the watcher manages to apply it")
    threading.Thread(target=run_jobs, daemon=True).start()
    threading.Thread(target=watch_guard, daemon=True).start()
    port = int(os.environ.get("AGENTD_PORT", "8765"))
    http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
