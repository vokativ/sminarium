"""The ACP broker of agentd (docs/ACP.md): multi-turn agent sessions for the phone, over adapter processes.

The broker is the one ACP v1 client of the adapters (stdio, newline-delimited JSON-RPC). It keeps a durable, numbered,
redacted log per session and serves it to the phone as POST (one frame in, 202) and a cursor long-poll (a page of events
out). Each adapter runs as the job user in its own systemd scope with no_new_privs, exactly like a job, but with stdin,
stdout and stderr as pipes to agentd.

Layout: /var/lib/agentd/acp/<id>/ is root-owned (0711); log.jsonl (one event per line), state.json (atomic), adapter.log
(the adapter's stderr, redacted, capped; the epoch before it is adapter.log.1) and idempotency are written by agentd only. The work directory is
<state>/acp-work/<id>/ (root-owned 0755 parent, the job user's directory: Codex's sandbox needs every parent of its cwd readable).

Everything that changes a session happens under one lock (`Broker.lock`); blocking work (starting an adapter, writing to its
stdin, stopping a scope) happens in threads outside it. `Broker.tick()` runs the timers; the ticker thread calls it. Time
comes from `Clock`, so tests drive the timers without sleeping.

Each session has one `Lifecycle` (docs/ACP.md section 9.7): the only holder of its adapter, the launch in flight, the slot, the
single stop operation and the list of open requests (the phone's prompt, its settings calls, the adapter's pending requests).
Launch and stop run on its worker threads and report back with their epoch; every request still open is answered by the
transition into `stopping`, before the stop runs.

This module never imports agentd: agentd passes itself as `host` (user_ids, drop_privileges, systemctl, stop_scope, guard_blocks
and subprocess are looked up on it at call time, which is how the workstation test launcher swaps them for the user manager).
"""
import array
import base64
import bisect
import collections
import copy
import hashlib
import itertools
import json
import os
import pathlib
import queue
import re
import secrets
import shlex
import shutil
import threading
import time
import urllib.parse

import acp_asks
import acp_redact

PROTOCOL_VERSION = 1
BROKER_VERSION = "1"
KIB, MIB = 1024, 1024 * 1024
LEAF_LIMIT = 256 * KIB  # a string leaf over this is cut (docs/ACP.md section 10)
SESSION_ID = re.compile(r"[0-9a-f]{16}")
CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{16,64}")
KEY_TEXT = re.compile(r"[A-Za-z0-9_-]{16,64}")
KEY_SECONDS = 24 * 3600
UPLOAD_MAX_FILES, UPLOAD_OVERHEAD = 16, 64 * 1024
RPC_ID_LIMIT = 256  # phone request ids remembered per session
ANSWER_LIMIT = 256
TITLE_LIMIT = 120
ADAPTER_LOG_LIMIT = MIB
OMIT_IMAGE_CHARS = 262144  # an image block of a prompt with more data than this is logged without it (docs/ACP.md section 10)
MERGED_TEXT_LIMIT = LEAF_LIMIT // 2  # a transcript text stops growing here (characters): one event stays well inside a page
QUEUE_FRAMES, QUEUE_BYTES = 256, 4 * MIB  # frames and bytes that may wait for an adapter's stdin (settings calls get 429 beyond); no frame is larger than this
SETTINGS_OUTSTANDING = 16  # set_mode / set_config_option calls one adapter may have unanswered
STUCK_RETRY_SECONDS, STUCK_TRIES = 60, 5  # a session whose scope could not be stopped: the timer's retries
DELETE_SECONDS = 60  # a delete that has not reached `gone` by then is refused (409 not_stopped) and changes nothing (docs/ACP.md 9.7)
OWNERSHIP = "ownership.json"  # in a session's directory, and per probe in probe-owners/: whether a scope may still exist (docs/ACP.md 9.7)
STATES = ("queued", "starting", "idle", "running", "requires_action", "parked", "failed")
# Protocol identifiers stay as the adapter wrote them (docs/ACP.md section 10); so does base64 `data`: RedactionRules.protocol_keys.
CHUNKS = ("agent_message_chunk", "agent_thought_chunk", "user_message_chunk")
LATEST = ("plan", "available_commands_update", "current_mode_update", "config_option_update", "session_info_update",
          "usage_update")
# THE switch (owner decision D65, 16 November 2026): Oh My Pi is paused, not deleted. A harness named here is not offered anywhere (the ACP adapter
# table, the needs and protection tables, the sign-in checks, the known-limits table, the job table of agentd.py) and a request that names it
# is answered like an unknown harness, with PAUSED_NOTE. Re-enable it by emptying this set; nothing else is removed.
PAUSED_HARNESSES = frozenset({"omp"})
PAUSED_NOTE = "OMP (Oh My Pi) is paused for now: it is not offered"


def offered(table):
    """`table` (harness name -> value) without the paused harnesses."""
    return {name: value for name, value in table.items() if name not in PAUSED_HARNESSES}


def unknown_harness(name, message="unknown harness"):
    """The 400 for a harness the broker does not offer: the paused ones say so."""
    if isinstance(name, str) and name in PAUSED_HARNESSES:
        return ApiError(400, "unknown_harness", f"harness {name} is paused: {PAUSED_NOTE}")
    return ApiError(400, "unknown_harness", message)


ACP_ADAPTERS = offered({  # harness -> adapter argv (resolved on the job user's PATH)
    "codex": ["codex-acp"],
    "claude": ["claude-agent-acp"],
    # a subcommand hidden until agy 1.5.0, measured on the tablet with agy 1.4.12 (the VM's 1.4.2 lacks it: resolve says so). `--disable-telemetry`
    # ("Disable telemetry for this server", Google's ACP guide) is what the app passes too (HarnessLaunch.AGY_ACP_ARGS, 12 November 2026; the flag is in 1.4.12's help as well).
    "agy": ["agy", "acp", "--disable-telemetry"],
    "pi": ["pi-acp"],
    "omp": ["omp", "acp"],
    "vibe": ["vibe-acp"],
})
NORMAL_STOPS = ("end_turn", "max_tokens", "max_turn_requests", "refusal")  # a turn that ends like this lets the next send-next prompt go (docs/ACP.md 6.4)
# harness -> the extension request that deletes its own copy of a session where `sessionCapabilities.delete` is not advertised
# (docs/ACP.md 6.6: read from Vibe's source, not run; a refusal only means the copy is kept)
HARNESS_DELETE_METHOD = {"vibe": "_session/delete"}
TERMINAL_KEYS = ("terminal_output", "terminal_output_delta")  # `_meta` keys of a tool_call_update that carry command output (docs/ACP.md 5.4 rule 2)
NOT_FOUND = re.compile(r"not[ _-]?found|no such|unknown session|does not exist", re.I)  # an adapter's "the session is not there": the copy is gone
REVIVE_ORDERS = ("resume", "load")  # which of the two revival calls is tried first (docs/ACP.md 9.3)
ONE_SHOT_INIT_SECONDS = 20  # the capability probe waits this long (real time) for an adapter's answer
WORK_OPS = ("import", "fork")  # the one-shot operations that make an adapter do work (not a listing or a delete): the LAN guard applies
IMPORT_CAPTURE_BYTES = 32 * MIB  # the replay frames (encoded) a one-shot keeps for an import: more is refused as too large (docs/ACP.md 6.7)
ONE_SHOT_WRITE_SECONDS = 30  # a one-shot adapter whose stdin still has our frames waiting after this long is given up on (its writer thread, not the wait, blocks)
EXCLUSIVE_OPS = ("list", "import", "fork")  # the one-shot operations of the routes: a second one is 409 busy, never waited for (docs/ACP.md 6.7)
OP_LOAD_FACTOR = 4  # an import or a fork waits this many times limits.harness_op_wait for its adapter: a load replays a whole conversation (Vibe's took 139 s)
LIST_MAX = 200  # entries of one GET /v1/acp/harness-sessions answer (docs/ACP.md 6.7)
IMPORT_CACHE_MAX = 1000  # the harness's own session ids the broker remembers per harness for GET /v1/acp/importable (docs/ACP.md 6.7)
IMPORT_SCAN_DEFAULT = 21600  # production: seconds between two scans of one harness's session list (agentd's AGENTD_ACP_IMPORT_SCAN); the Limits default is 0 = off
IMPORT_SCAN_RETRY = 600  # a scan that found the device or the one-shot slot busy, or failed, is tried again after this many seconds
IMPORT_SCAN_PAGES = 5  # pages of session/list one scan reads
# Harnesses the unattended idle scan never starts, name -> why (docs/HARDENING_BACKLOG.md §28: every agy run in the VM took the VM offline,
# ssh and agentd, on agy 1.5.6). Clear the entry only when §28 is cleared. A user's own listing or import of the harness is not affected.
SCAN_SKIP = {"agy": "docs/HARDENING_BACKLOG.md §28: every agy run in the VM took the VM offline (agy 1.5.6); the unattended scan must not start it"}
HARNESS_ID_LIMIT = 512  # characters of a harness's own session id that the broker takes (listing, import, fork and session/new)
WORST_SESSION_ID = "\x00" * HARNESS_ID_LIMIT  # the longest an id serializes: a control character is the 6 bytes \u0000, more than any other character (at most 4)
WORST_CALL_ID = 2 ** 63 - 1  # the widest id the broker gives its own call to an adapter (a counter per adapter, 19 digits)
CWD_LIMIT = 1024
CURSOR_LIMIT = 256
# What each real harness needs besides its adapter (docs/ACP.md section 13), for the job user `agent`, laptop style (D3):
# its own command ({harness} below is its absolute path on agent's PATH), a Node version, and the environment the adapter
# reads. No flag asks for a bypass or full-auto mode: every harness starts in its own default mode (S1).
ACP_NEEDS = offered({
    "codex": {"harness": "codex", "node": 22, "env": {"CODEX_PATH": "{harness}", "NO_BROWSER": "1"}},
    "claude": {"harness": "claude", "node": 22, "env": {"CLAUDE_CODE_EXECUTABLE": "{harness}"}},
    "pi": {"harness": "pi", "node": 22, "env": {"PI_ACP_PI_COMMAND": "{harness}"}},
    "omp": {"harness": None, "node": None, "env": {}},  # `omp acp` is the harness itself
    "vibe": {"harness": None, "node": None, "env": {}},
    "agy": {"harness": None, "node": None, "env": {}, "missing_reason": "needs agy 1.4.12 or newer (agy update)"},  # `agy acp` is hidden
})
# What a harness really enforces as run in the VM (docs/ACP.md section 13.2 rule 8): (asks_permission, enforces_modes, note). The
# phone shows these fields as they are. Codex's and Pi's values are measured (below); every other value is the expectation of a
# harness that asks like it does on a laptop and has NOT been measured in the VM yet (the tablet's app-mode measurements do not
# carry over: Codex there neither asks nor enforces, and that is not assumed here). A measurement changes one line. Test harnesses: ask and enforce.
ACP_PROTECTION = offered({
    # Measured in the VM on 2 November 2026 with codex 0.163.0: in its default mode (`agent`) Codex does NOT ask (its Guardian review
    # approves `touch` by itself and the file is written); in `read-only` mode it asks (one request per command; rejecting it leaves
    # no file). NOT measured: whether read-only blocks a write that has no approval path.
    "codex": (False, True, "Codex's default mode approves its own commands after an automatic review, so it does not ask before it "
                           "changes files; its read-only mode asks first."),
    "claude": (True, True, None),
    "agy": (True, True, None),
    "omp": (True, True, None),
    "vibe": (True, True, None),
    "pi": (False, None, "Pi does not ask before it runs tools."),  # Pi has no tool gate (S1); its modes are thinking levels
})


def protection(name):
    """asks_permission, enforces_modes and protection_note of a harness, as the dict the listing and the snapshot carry."""
    asks, enforces, note = ACP_PROTECTION.get(name, (True, True, None))
    return {"asks_permission": asks, "enforces_modes": enforces, "protection_note": note}


def advertises(caps, name):
    """True if the adapter's agentCapabilities carry `sessionCapabilities.<name>` (delete, list, resume, fork)."""
    return isinstance(caps, dict) and isinstance(caps.get("sessionCapabilities"), dict) and caps["sessionCapabilities"].get(name) is not None


def advertises_delete(caps):
    """True if the adapter's agentCapabilities carry `sessionCapabilities.delete` (docs/ACP.md 6.6)."""
    return advertises(caps, "delete")


def deletes_harness_copy(harness, caps):
    """`adapter.deletes_harness_copy` of the snapshot and of a harness entry: whether a delete can ask the harness to remove its own
    copy (the adapter advertises session delete, or the harness is in HARNESS_DELETE_METHOD); None while the capabilities are unknown."""
    if caps is None:
        return None
    return advertises_delete(caps) or harness in HARNESS_DELETE_METHOD

# Harnesses that load a session only under the directory it was recorded with (docs/ACP.md 6.7): name -> the note the phone shows.
OMP_CWD_NOTE = ("OMP loads a session only under the directory it was recorded with, so it cannot import or branch a session "
                "into a new work directory.")
# Pi 1.5.2 refuses a stored session whose recorded working directory is gone ("Stored session working directory does not exist"); pi-acp 0.0.34 reports that
# as "Cannot call write after a stream was destroyed" (13 November 2026, docs/ACP.md 6.7). An import's work directory is new, and a deleted session's is gone.
PI_CWD_NOTE = "Pi opens a stored session only while the directory it was recorded with still exists, and a deleted session's directory is gone, so it cannot import one."
CWD_BOUND = offered({"omp": OMP_CWD_NOTE, "pi": PI_CWD_NOTE})


def can_import_fork(harness, caps, flag, bound):
    """(can_import, can_fork, limit_note) of `adapter` in a harness entry and in the full snapshot (docs/ACP.md 6.7): the flags are None
    while the capabilities are unknown (the note is still set for a harness on the known-limits table, then the flags are false)."""
    note = bound.get(harness)
    if note is not None:
        return False, False, note
    if caps is None:
        return None, None, None
    can_import = advertises(caps, "list") and (caps.get("loadSession") is True or advertises(caps, "resume"))
    return can_import, bool(flag and advertises(caps, "fork")), None

TOOLS_SECONDS = 300  # how long the answer of the tools probe is kept (?refresh=1 asks again)
# Run as the job user in a scope: which of the commands are executable files on agent's PATH, the Node version, and the
# version line of the two native adapters. Printed as tab-separated lines; nothing else is read from agent's home.
TOOL_SCRIPT = r"""for c in "$@"; do
  p=$(command -v "$c" 2>/dev/null) || continue
  if [ -f "$p" ] && [ -x "$p" ]; then printf 'path\t%s\t%s\n' "$c" "$p"; fi
done
if v=$(node --version 2>/dev/null); then printf 'node\t%s\n' "$v"; fi
for c in @VERSIONED@; do
  p=$(command -v "$c" 2>/dev/null) || continue
  v=$(timeout 10 "$p" --version 2>/dev/null | head -n 1)
  if [ -n "$v" ]; then printf 'version\t%s\t%s\n' "$c" "$v"; fi
done
# agy's ACP server is a hidden subcommand (`agy acp`, agy 1.4.12 or newer): a command that answers it with "unexpected argument" lacks it.
if p=$(command -v agy 2>/dev/null) && [ -f "$p" ] && [ -x "$p" ]; then
  if timeout 10 "$p" acp --help </dev/null 2>&1 | grep -qi 'unexpected argument'; then printf 'missing\t%s\t%s\n' "$p" acp; fi
fi
""".replace("@VERSIONED@", " ".join(c for c in ("omp", "vibe-acp") if c not in PAUSED_HARNESSES))  # a command named like a harness that is paused is not run

# --- the sign-in check (owner, 13 November 2026): each agent's own command, run only when the phone asks ----------------------------
SIGNIN_SECONDS = 20  # one check's time limit (the version probe's); a timeout or a crash is "unknown", never "signed_out"
SIGNIN_OUT_BYTES = 200_000
# Each script prints `rc <exit code>`, then the command's output (read here, never logged or sent on). BROWSER, the colour and the updaters
# are set as for the adapters. Pi asks only the `openai` provider (what its tasks use).
_SIGNIN_RUN = 'out=$({} 2>&1 </dev/null); rc=$?; printf "rc %s\\n" "$rc"; printf "%s\\n" "$out" | head -c {}'
SIGNIN_SCRIPTS = offered({
    "codex": _SIGNIN_RUN.format("codex login status", SIGNIN_OUT_BYTES),
    "claude": _SIGNIN_RUN.format("claude auth status", SIGNIN_OUT_BYTES),
    "pi": _SIGNIN_RUN.format("pi auth check --provider openai", SIGNIN_OUT_BYTES),
    "omp": _SIGNIN_RUN.format("omp usage --json", SIGNIN_OUT_BYTES),
    "agy": _SIGNIN_RUN.format("agy models", SIGNIN_OUT_BYTES),
    # Vibe has no status command: its key line is looked for in its own file (the file is never printed).
    # no file: signed out (rc 1); a file that cannot be read or grep failing: rc 2, which is unknown; a readable file: grep's 0 (key) or 1 (none)
    "vibe": 'f="$HOME/.vibe/.env"; if [ ! -e "$f" ]; then printf "rc 1\\n"; elif [ ! -r "$f" ]; then printf "rc 2\\n"; '
            'else grep -q "^MISTRAL_API_KEY=." "$f" 2>/dev/null; r=$?; if [ "$r" -le 1 ]; then printf "rc %s\\n" "$r"; else printf "rc 2\\n"; fi; fi',
})
SIGNIN_HOW = offered({"codex": "its own status command", "claude": "its own status command", "pi": "its own check command",
              "omp": "its usage report", "agy": "its list of models", "vibe": "the key it stores"})
SIGNIN_ENV = {"BROWSER": "/bin/true", "NO_COLOR": "1", "PI_SKIP_VERSION_CHECK": "1", "PI_TELEMETRY": "0",
              "DISABLE_AUTOUPDATER": "1", "DISABLE_UPDATES": "1", "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}


def parse_signin(name, code, out):
    """"signed_in", "signed_out" or "unknown" from a check's script result: `code` is the script's own exit (None: it timed out) and `out`
    its text (`rc N`, then the command's output). The state comes from the command's exit code; the text is read only where the command has
    no exit code for it (OMP: its JSON `reports`; Antigravity: the words that say it is signed out). Anything else is unknown."""
    if code != 0 or name not in SIGNIN_SCRIPTS:
        return "unknown"
    head, _, text = out.partition("\n")
    parts = head.split()
    if len(parts) != 2 or parts[0] != "rc" or not parts[1].isdigit():
        return "unknown"
    rc = int(parts[1])
    if name in ("codex", "claude", "vibe"):
        return "signed_in" if rc == 0 else "signed_out" if rc == 1 else "unknown"
    if name == "pi":  # 0 ready, 1 not_ready, 2 invalid
        return "signed_in" if rc == 0 else "signed_out" if rc in (1, 2) else "unknown"
    if name == "omp":  # its exit code is 0 signed in or not: the report says which
        if rc != 0:
            return "unknown"
        try:
            reports = json.loads(text).get("reports")
        except (ValueError, AttributeError):
            return "unknown"
        return "unknown" if not isinstance(reports, list) else "signed_in" if reports else "signed_out"
    if rc == 0:  # agy
        return "signed_in"
    return "signed_out" if "please sign in" in text.lower() else "unknown"  # exit 1 is also what a network timeout gives


TEST_HARNESSES = {"test-acp": "default", "test-acp-resume": "resume", "test-acp-new": "new", "test-acp-plain": "plain",
                  "test-acp-auth": "auth", "test-acp-forget": "forget", "test-acp-stuck": "stuck", "test-acp-silent": "silent",
                  "test-acp-load": "load", "test-acp-full": "full", "test-acp-hangrevive": "hangrevive"}


class ApiError(Exception):
    def __init__(self, status, code, message, **extra):
        Exception.__init__(self, message)
        self.status, self.code, self.message, self.extra = status, code, message, extra

    def body(self):
        return dict(self.extra, error=self.message, code=self.code)


class Reply:
    """An answer: status and JSON body (dict or ready bytes), or `files`: the work directory to stream as a tar."""

    def __init__(self, status, body=None, files=None):
        self.status, self.body, self.files = status, body, files


class Clock:
    def wall(self):
        return time.time()

    def mono(self):
        return time.monotonic()


class Limits:
    """The effective limits and timers, published in GET /v1/acp/harnesses (docs/ACP.md section 9.5 and 10)."""
    FIELDS = (("live_adapters", 2), ("max_sessions", 200), ("max_pending", 64), ("long_polls", 8), ("log_bytes", 8 * MIB),
              ("max_frame_bytes", 8 * MIB), ("body_bytes", 8 * MIB), ("page_bytes", 900 * KIB), ("wait_max", 25),
              ("idle_park", 300), ("pending_ttl", 86400), ("cancel_grace", 30), ("stall", 1800), ("start_timeout", 120),
              ("term_grace", 5), ("send_next_max", 8), ("harness_op_wait", 30), ("revive_wait", 45), ("unstable", ()))
    # Read from AGENTD_ACP_<NAME> only when from_env gets test_mode (AGENTD_TEST_MODE=1). wait_max is in the list so a test can
    # shorten the 25 s long-poll cap; a production agentd never reads AGENTD_ACP_WAIT_MAX.
    TEST_OVERRIDES = ("idle_park", "pending_ttl", "cancel_grace", "stall", "start_timeout", "term_grace", "max_sessions",
                      "max_pending", "log_bytes", "max_frame_bytes", "send_next_max", "harness_op_wait", "revive_wait", "wait_max")
    INTEGERS = ("max_sessions", "max_pending", "log_bytes", "max_frame_bytes", "send_next_max")
    ENV_NAMES = {"send_next_max": "AGENTD_ACP_MAX_SEND_NEXT"}  # every other name is AGENTD_ACP_<NAME>

    # Not published (as_dict, GET /v1/acp/harnesses): the idle scan of the harnesses' own session lists (Broker.scan_pass, docs/ACP.md 6.7).
    # import_scan: seconds between two scans of one harness, 0 = off; import_scan_first: seconds from the broker's start to the first one.
    SCAN_FIELDS = (("import_scan", 0), ("import_scan_first", 300))

    def __init__(self, **values):
        for name, default in self.FIELDS + self.SCAN_FIELDS:
            setattr(self, name, values.pop(name, default))
        if values:
            raise TypeError(f"unknown limits {sorted(values)}")
        self.unstable = tuple(sorted(set(self.unstable)))  # the capability flags that are on (docs/ACP.md 6.8): "fork"

    @classmethod
    def from_env(cls, env, test_mode, import_scan=0):
        """AGENTD_ACP_MAX_LIVE, AGENTD_ACP_UNSTABLE (a comma list of capability flags), AGENTD_ACP_IMPORT_SCAN and AGENTD_ACP_IMPORT_SCAN_FIRST
        (seconds, unpublished) always; the timers and limits only in test mode (docs/ACP.md section 9.5). `import_scan` is the scan interval
        when AGENTD_ACP_IMPORT_SCAN is not set: 0 (off) unless the caller turns it on (agentd does)."""
        values = {"import_scan": import_scan}
        for name in ("import_scan", "import_scan_first"):
            if env.get("AGENTD_ACP_" + name.upper()):
                values[name] = max(0.0, float(env["AGENTD_ACP_" + name.upper()]))
        if env.get("AGENTD_ACP_MAX_LIVE"):
            values["live_adapters"] = max(1, min(int(env["AGENTD_ACP_MAX_LIVE"]), 8))
        values["unstable"] = [name.strip().lower() for name in env.get("AGENTD_ACP_UNSTABLE", "").split(",") if name.strip()]
        if test_mode:
            for name in cls.TEST_OVERRIDES:
                text = env.get(cls.ENV_NAMES.get(name) or "AGENTD_ACP_" + name.upper())
                if text:
                    number = float(text)
                    values[name] = int(number) if name in cls.INTEGERS else number
        return cls(**values)

    def as_dict(self):
        return {name: (list(self.unstable) if name == "unstable" else getattr(self, name)) for name, _ in self.FIELDS}


# --- redaction, truncation, ids ------------------------------------------------------------------------------------

def set_meta(container, key, value):
    meta = container.get("_meta")
    if not isinstance(meta, dict):
        meta = container["_meta"] = {}
    meta[key] = value


def clean_text(text, counter):
    """One string leaf: cut to LEAF_LIMIT bytes (UTF-8), then redacted."""
    if len(text) * 4 > LEAF_LIMIT:
        data = text.encode("utf-8", "replace")
        if len(data) > LEAF_LIMIT:
            kept = data[:LEAF_LIMIT].decode("utf-8", "ignore")
            text = f"{kept}…[truncated {len(data) - len(kept.encode())} bytes]"
            counter[0] += 1
    if acp_redact.pem_open(text):  # the key's body may come in the next leaves: the transcript must know (docs/ACP.md 5.4)
        counter.append("pem_open")
    return acp_redact.redact(text)


REDACTION_RULES_FILE = "acp_redaction_rules.json"


class RulesError(Exception):
    """The shared redaction rules are missing or invalid: no frame may be cleaned, so the broker is not started."""


class RedactionRules:
    """lab/shared/acp_redaction_rules.json, the one list of credential key names, protocol identifier keys and credential value shapes
    that the app's broker (AcpFrames.useRules) loads too. `sha256` is the digest of the file's bytes as read."""

    def __init__(self, data, sha256):
        if type(data) is not dict or type(data.get("version")) is not int or data["version"] != 1:
            raise RulesError("not a JSON object of version 1")
        self.sha256 = sha256
        self.parts = tuple(sorted(self.words(data, "credential_name_parts", True)))
        self.not_names = self.words(data, "not_credential_names", True)
        self.count_suffixes = tuple(sorted(self.words(data, "count_name_suffixes", True)))
        oauth = data.get("oauth")
        if type(oauth) is not dict:
            raise RulesError("oauth is missing")
        self.oauth_names = self.words(oauth, "ambiguous_names", True)
        self.oauth_siblings = self.words(oauth, "sibling_names", True)
        self.protocol_keys = self.words(data, "protocol_keys", False)
        schema = data.get("schema")
        if type(schema) is not dict:
            raise RulesError("schema is missing")
        request = schema.get("request")
        if type(request) is not dict or type(request.get("method")) is not str or not request["method"]:
            raise RulesError("schema.request.method is missing")
        self.schema_method = request["method"]
        path = request.get("path")
        if type(path) is not list or not path or any(type(step) is not str or not step for step in path):
            raise RulesError("schema.request.path is missing or holds a non-string or empty entry")
        self.schema_path = tuple(path)
        self.schema_name_maps = self.words(schema, "name_maps", False)
        self.schema_subschemas = self.words(schema, "subschema_keywords", False)
        self.shapes = self.value_shapes(data.get("value_shapes"))

    @staticmethod
    def value_shapes(section):
        """The compiled value shapes (acp_redact.Shapes): a start text and a non-empty list of {name, pattern} objects."""
        if type(section) is not dict or type(section.get("start")) is not str or not section["start"]:
            raise RulesError("value_shapes.start is missing")
        listed = section.get("shapes")
        if type(listed) is not list or not listed:
            raise RulesError("value_shapes.shapes is missing or empty")
        for item in listed:
            if type(item) is not dict or type(item.get("name")) is not str or type(item.get("pattern")) is not str or not item["pattern"]:
                raise RulesError("value_shapes.shapes holds an entry without a name and a pattern")
        try:
            return acp_redact.Shapes(section["start"], [item["pattern"] for item in listed])
        except re.error as error:
            raise RulesError(f"value_shapes: a pattern does not compile: {error}") from None

    @staticmethod
    def words(source, field, normalized):
        """A non-empty list of non-empty strings; a name list must already be in its normalized form, or it would never match."""
        items = source.get(field)
        if type(items) is not list or not items:
            raise RulesError(f"{field} is missing or empty")
        for item in items:
            if type(item) is not str or not item:
                raise RulesError(f"{field} holds a non-string or empty entry")
            if normalized and item != normal_key(item):
                raise RulesError(f"{field} entry {item!r} is not normalized (lower case, no _ or -)")
        return frozenset(items)


RULES = None  # the RedactionRules in force; None until load_redaction_rules succeeded (clean_text/sanitize then raise RulesError)


def default_rules_path():
    """The rules file install.sh copies next to this module; in a repository checkout, lab/shared/ where it lives."""
    here = pathlib.Path(__file__).resolve().parent
    for candidate in (here / REDACTION_RULES_FILE, here.parent.parent / "shared" / REDACTION_RULES_FILE):
        if candidate.is_file():
            return candidate
    return here / REDACTION_RULES_FILE


def load_redaction_rules(path=None):
    """Reads and installs the shared rules (default_rules_path() when no path is given). Raises RulesError, and leaves no rules in
    force, when the file is missing, unreadable or invalid: agentd then does not start the ACP broker (fail closed)."""
    global RULES
    RULES = None
    path = pathlib.Path(path) if path is not None else default_rules_path()
    try:
        raw = path.read_bytes()
        loaded = RedactionRules(json.loads(raw.decode("utf-8")), hashlib.sha256(raw).hexdigest())
    except RulesError as error:
        raise RulesError(f"{path}: {error}") from None
    except (OSError, ValueError) as error:  # ValueError: bad UTF-8 or JSON
        raise RulesError(f"{path}: {type(error).__name__}: {error}") from None
    RULES = loaded
    return loaded


def rules():
    """The rules in force; loads the default file on first use (a library user that never called load_redaction_rules)."""
    return RULES if RULES is not None else load_redaction_rules()


NOT_ALNUM = re.compile("[^a-z0-9]")


def normal_key(key):
    return NOT_ALNUM.sub("", key.lower())


def sensitive_key(key):
    """acp_redaction_rules.json (review S1-02, S2-01, R5-2-01): a key that names a credential whatever the value looks like: its normalized
    name (lower case, only a-z and 0-9) contains one of the rules' credential_name_parts (token, secret, password, auth, cookie ...:
    MISTRAL_API_KEY, AWS_ACCESS_KEY_ID, x-amz-security-token, Set-Cookie), and is not one of not_credential_names (author)."""
    name = normal_key(key)
    current = rules()
    return name not in current.not_names and any(part in name for part in current.parts)


def leaf_kinds(value):
    """(has a string, has a number) among the scalar leaves of a JSON value; booleans and null are neither."""
    if isinstance(value, str):
        return True, False
    if isinstance(value, bool) or value is None:
        return False, False
    if isinstance(value, (int, float)):
        return False, True
    text = number = False
    for item in (value.values() if isinstance(value, dict) else value):
        has_text, has_number = leaf_kinds(item)
        text, number = text or has_text, number or has_number
    return text, number


def credential_value(key, value):
    """Whether the value of a sensitive key is masked: it holds a string or a number. A value of only booleans and null is a flag
    (auth: {terminal: false}), and under a name that ends in a count suffix (inputTokens, max_tokens) a number is a count: only a string
    there is a credential."""
    has_text, has_number = leaf_kinds(value)
    if normal_key(key).endswith(rules().count_suffixes):
        return has_text
    return has_text or has_number


def oauth_part(record, key):
    """True for the ambiguous names 'access' and 'refresh' (a native OAuth record: {"access": "...", "refresh": "...", "expires": 1}) when
    the object around them says it is one: a sibling key from the rules' sibling names. {"access": "read-write", "path": "/x"} is not a
    credential. (Under a parent whose own name is a credential name, such as oauth or credentials, the whole value is masked by sensitive_key.)"""
    current = rules()
    return normal_key(key) in current.oauth_names and any(other != key and normal_key(other) in current.oauth_siblings for other in record)


def mask_leaves(value):
    """Every string, number and boolean below a sensitive key becomes <redacted>; the structure and the keys stay."""
    if isinstance(value, dict):
        return {key: mask_leaves(item) for key, item in value.items()}
    if isinstance(value, list):
        return [mask_leaves(item) for item in value]
    return acp_redact.MASK if isinstance(value, (str, int, float, bool)) else value


DATA, SCHEMA, NAMES, EMBEDDED = 0, 1, 2, 3  # sanitize(): an instance value; a JSON-schema object (its keys are keywords); a map from names to schemas; data below a schema keyword
BASE64_TEXT = re.compile(r"[A-Za-z0-9+/=\r\n]*")  # base64 and nothing else: the alphabet, padding and line breaks (AcpFrames.looksBase64)


def schema_trail(frame):
    """The keys that lead from a frame to its one schema (rules' `schema.request`: params.requestedSchema of an elicitation/create request),
    () for any other value. FC7-01: a key named requestedSchema or inputSchema anywhere else is an ordinary key."""
    current = rules()
    if isinstance(frame, dict) and frame.get("method") == current.schema_method and frame.get("id") is not None:
        return current.schema_path
    return ()


def child_mode(mode, key):
    """What the value under `key` is, given what its object is (rules' `schema`): in a schema, a name map (properties, $defs) holds field names
    whose values are schemas, a subschema keyword (items, oneOf) holds a schema, and every other keyword (default, enum, const, examples, x-*,
    _meta, an unknown one) holds data below a schema keyword (EMBEDDED: credential key names apply, the protocol-key and image exceptions do not). FC6-1-01: the KEYS of a name map are field names, not credential names (author_name,
    tokenizer, password_hint: masking their type would make the form unusable); nothing else in a schema is exempt from the key names."""
    current = rules()
    if mode == NAMES:
        return SCHEMA
    if mode == SCHEMA:
        return NAMES if key in current.schema_name_maps else SCHEMA if key in current.schema_subschemas else EMBEDDED
    return mode


def sanitize(value, counter, mode=DATA, trail=None):
    """A copy of a decoded frame with every string leaf redacted and cut, and the leaves under a credential key masked (the structure stays:
    objects and arrays are never replaced); counter[0] counts the cuts. `trail` (None: work it out from `value` as a frame) is the path of
    keys to the schema below, `mode` what the value is. Only the keys of a name map inside a schema are exempt from the credential key names,
    and only data outside a schema keeps its protocol identifiers and base64 images (every value in a schema goes through the text shapes)."""
    if isinstance(value, str):
        return clean_text(value, counter)
    if isinstance(value, list):
        inner = SCHEMA if mode == NAMES else mode
        return [sanitize(item, counter, inner, ()) for item in value]
    if isinstance(value, dict):
        if trail is None:
            trail = schema_trail(value)
        has_mime = "mimeType" in value
        out = {}
        for key, item in value.items():
            if mode != NAMES and ((sensitive_key(key) and credential_value(key, item)) or oauth_part(value, key)):
                out[key] = mask_leaves(item)
                continue
            if trail and trail[0] == key:
                below = SCHEMA if len(trail) == 1 else DATA
                out[key] = sanitize(item, counter, below, trail[1:])
                continue
            keep = mode == DATA and isinstance(item, str) and (key in rules().protocol_keys or (key == "data" and has_mime and BASE64_TEXT.fullmatch(item)))
            out[key] = item if keep else sanitize(item, counter, child_mode(mode, key), ())
        return out
    return value


ERROR_DATA_KEYS = ("details", "message", "error", "reason")
REASON_LIMIT = 300


def error_reason(error):
    """The words of a JSON-RPC error object for a reason text: its message, then ": " and its `data` (a non-empty string; the first
    string of details/message/error/reason of an object; else any other JSON value, compact), both redacted, the data left out when
    the message holds it already; at most REASON_LIMIT characters. "" if the error has neither."""
    text = acp_redact.redact(str(error.get("message") or ""))
    data = error.get("data")
    if isinstance(data, dict):
        data = next((data[key] for key in ERROR_DATA_KEYS if isinstance(data.get(key), str) and data[key]), data)
    if isinstance(data, str):
        data = sanitize(data, [0])
    elif data is not None:
        data = json.dumps(sanitize(data, [0]), separators=(",", ":"), ensure_ascii=False)
    if data and data not in text:
        text = f"{text}: {data}" if text else data
    return text[:REASON_LIMIT]


def omit_big_images(frame):
    """Review S4-01 and B-07: an image block of a logged prompt with more than OMIT_IMAGE_CHARS of data loses its data and says
    how much there was, and so does every later image block once the images kept in this frame add up to OMIT_IMAGE_CHARS; the
    adapter still gets the frame as sent (this works on the sanitized copy)."""
    params = frame.get("params") if frame.get("method") in ("session/prompt", "_session/steering") else None
    blocks = params.get("prompt") if isinstance(params, dict) else None
    kept = 0
    for block in blocks if isinstance(blocks, list) else ():
        data = block.get("data") if isinstance(block, dict) and block.get("type") == "image" else None
        if not isinstance(data, str):
            continue
        if len(data) > OMIT_IMAGE_CHARS or kept + len(data) > OMIT_IMAGE_CHARS:
            block["data"] = ""
            set_meta(block, "phoneagent/omitted_bytes", len(data))
        else:
            kept += len(data)


MEDIA_FILES = 256  # the files of one session's media directory
STRICT_BASE64 = re.compile(r"[A-Za-z0-9+/]*={0,2}")  # no line breaks
MEDIA_NAME = re.compile(r"[0-9a-f]{64}")
SPILL_CHARS = 512 * KIB  # an agent image block over this many base64 characters, or past this many in one update, goes to <session>/media
MEDIA_DIR = "media"
MEDIA_LIMIT = 64 * MIB  # the bytes of one session's media directory
MEDIA_URI = "pba-media:"
IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")
PAGE_RESERVE = KIB  # a page keeps this much of page_bytes for its envelope; an event over the rest is replaced by a host note


def image_signature(mime, head):
    """True if the first bytes of a file are those of the image type `mime` names (PNG, JPEG, GIF or WebP)."""
    if mime == "image/png":
        return head[:8] == b"\x89PNG\r\n\x1a\n"
    if mime == "image/jpeg":
        return head[:3] == b"\xff\xd8\xff"
    if mime == "image/gif":
        return head[:6] in (b"GIF87a", b"GIF89a")
    return mime == "image/webp" and head[:4] == b"RIFF" and head[8:12] == b"WEBP"


def update_images(update):
    """The image content block of a message or image blocks inside a tool result."""
    content = update.get("content")
    if isinstance(content, dict) and content.get("type") == "image":
        yield content
    elif isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "content":
                block = item.get("content")
                if isinstance(block, dict) and block.get("type") == "image":
                    yield block


def stat_regular(info):
    return (info.st_mode & 0o170000) == 0o100000


def store_media(session_dir, raw):
    """Write `raw` to <session dir>/media/<sha256 hex> and return that name, or None if it cannot be stored safely. Everything goes
    through descriptors without following links, and the directories must belong to the broker's own user; a file already there is
    reused. The session directory is the broker's (its adapter only gets the work directory)."""
    name = hashlib.sha256(raw).hexdigest()
    uid = os.geteuid()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    dfd = mfd = None
    temporary = None
    try:
        dfd = os.open(session_dir, flags)
        if os.fstat(dfd).st_uid != uid:
            return None
        try:
            os.mkdir(MEDIA_DIR, 0o700, dir_fd=dfd)
        except FileExistsError:
            pass
        mfd = os.open(MEDIA_DIR, flags, dir_fd=dfd)
        mode = os.fstat(mfd)
        if mode.st_uid != uid or mode.st_mode & 0o022:
            return None
        present = False
        try:
            there = os.stat(name, dir_fd=mfd, follow_symlinks=False)
            if not stat_regular(there):
                return None
            # A picture with this content is there and is reused, but the caps are still checked: a failed rollback may have left it over them.
            # One whose size is not the content's is a damaged copy (cut short, or grown): it is written again below, and rename replaces it.
            present = there.st_size == len(raw)
        except FileNotFoundError:
            pass
        if len(raw) > MEDIA_LIMIT:
            return None
        kept = []  # the other files of the digest namespace, the only ones the broker counts or removes
        with os.scandir(mfd) as entries:
            for entry in entries:
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if entry.name != name and MEDIA_NAME.fullmatch(entry.name) and stat_regular(info):
                    kept.append((info.st_mtime_ns, entry.name, info.st_size))
        kept.sort()
        total = sum(size for _, _, size in kept)
        if not present:
            temporary = f".{name}.{secrets.token_hex(4)}"
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=mfd)
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            os.rename(temporary, name, src_dir_fd=mfd, dst_dir_fd=mfd)
            temporary = None
        # Evict only now that the new picture is in place: a write that fails above leaves every earlier picture as it was (review of #175).
        # Only a removal that worked counts: a file that cannot be deleted still holds its place, and the next one is tried. If the caps cannot
        # be restored, a picture written just now goes too (nothing is left over the cap), and the picture reads as unavailable; one that was
        # already there stays (an earlier event may name it).
        left, size_left = len(kept), total
        for _, oldest, size in kept:
            if left < MEDIA_FILES and size_left + len(raw) <= MEDIA_LIMIT:
                break
            try:
                os.unlink(oldest, dir_fd=mfd)
            except OSError:
                continue
            left -= 1
            size_left -= size
        if left >= MEDIA_FILES or size_left + len(raw) > MEDIA_LIMIT:
            if not present:
                try:
                    os.unlink(name, dir_fd=mfd)
                except OSError:
                    pass
            return None
        return name
    except OSError:
        return None
    finally:
        if temporary is not None and mfd is not None:
            try:
                os.unlink(temporary, dir_fd=mfd)
            except OSError:
                pass
        for fd in (mfd, dfd):
            if fd is not None:
                os.close(fd)


def load_media(session_dir, name):
    """The bytes of <session dir>/media/<name> if it is a regular file the broker owns whose content hashes to `name` (and is within the limit), else None.
    Descriptors without following links, as store_media does: a fork copies a picture only through this."""
    if not MEDIA_NAME.fullmatch(name):
        return None
    uid = os.geteuid()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    dfd = mfd = None
    try:
        dfd = os.open(session_dir, flags)
        if os.fstat(dfd).st_uid != uid:
            return None
        mfd = os.open(MEDIA_DIR, flags, dir_fd=dfd)
        mode = os.fstat(mfd)
        if mode.st_uid != uid or mode.st_mode & 0o022:
            return None
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=mfd)  # O_NONBLOCK: a FIFO in the directory must not make this open wait (the fork runs under the broker's lock)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat_regular(info) or info.st_size > MEDIA_LIMIT:
                return None
            raw = handle.read(MEDIA_LIMIT + 1)
        return raw if len(raw) <= MEDIA_LIMIT and hashlib.sha256(raw).hexdigest() == name else None
    except OSError:
        return None
    finally:
        for fd in (mfd, dfd):
            if fd is not None:
                os.close(fd)


def decode_image(block):
    """The bytes of an image block's base64 data if it is strictly valid and its signature matches its MIME type, else None."""
    data, mime = block["data"], block.get("mimeType")
    if not isinstance(mime, str) or mime not in IMAGE_TYPES or not STRICT_BASE64.fullmatch(data):
        return None
    if len(data) % 4 or len(data) // 4 * 3 > MEDIA_LIMIT:
        return None
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:
        return None
    return raw if raw and image_signature(mime, raw) else None


def spill_images(session_dir, frame, clean):
    """Move oversized images from the broker's redacted copy of an adapter update to its media directory."""
    params = clean.get("params") if clean.get("method") == "session/update" else None
    update = params.get("update") if isinstance(params, dict) else None
    if not isinstance(update, dict):
        return
    original = frame["params"]["update"]
    raw = original.get("rawOutput")
    duplicate = raw.get("result") if isinstance(raw, dict) else None
    clean_raw = update.get("rawOutput")
    left = SPILL_CHARS
    for source, block in zip(update_images(original), update_images(update)):
        uri = block.get("uri")
        if isinstance(uri, str) and uri.startswith(MEDIA_URI):
            block.pop("uri")
        meta = block.get("_meta")
        if isinstance(meta, dict):
            meta.pop("phoneagent/bytes", None)
        data = source.get("data")
        if not isinstance(data, str):
            continue
        if len(data) <= left:
            left -= len(data)
            continue
        decoded = decode_image(source)
        block["data"] = ""
        block.pop("uri", None)
        if isinstance(clean_raw, dict) and data == duplicate:
            clean_raw.pop("result", None)
        if decoded is not None:
            set_meta(block, "phoneagent/bytes", len(decoded))
            name = store_media(session_dir, decoded)
            if name:
                block["uri"] = MEDIA_URI + name


def bounded_event(event, limit):
    """`event` (a decoded one), or, if its serialization is over `limit` bytes, the host note that stands in for it (same seq, t and epoch)."""
    if len(encode_event(event)) <= limit:
        return event
    return {"seq": event.get("seq"), "t": event.get("t"), "epoch": event.get("epoch"), "kind": "host",
            "event": {"type": "oversized_event_omitted"}}


def bounded_line(line, limit):
    """`line` (one serialized event), or the host note for it if it is over `limit` bytes or does not parse as an event."""
    if len(line) <= limit:
        return line
    try:
        event = json.loads(line)
        if not isinstance(event, dict):
            raise ValueError
    except ValueError:
        event = {}
    return encode_event({"seq": event.get("seq"), "t": event.get("t"), "epoch": event.get("epoch"), "kind": "host",
                         "event": {"type": "oversized_event_omitted"}})


def mark_frame(frame, key):
    """Put a phoneagent/ flag on the frame itself (docs/ACP.md section 10): where the seq marker also goes."""
    params, result = frame.get("params"), frame.get("result")
    if isinstance(params, dict):
        update = params.get("update")
        set_meta(update if isinstance(update, dict) else params, key, True)
    elif isinstance(result, dict):
        set_meta(result, key, True)
    else:
        set_meta(frame, key, True)


def mark_truncated(frame):
    """Say on the frame itself that a leaf was cut (docs/ACP.md section 10)."""
    mark_frame(frame, "phoneagent/truncated")


def fault(error):
    """An exception for the journal: its type and errno, never its message (which may hold text of a frame)."""
    return f"{type(error).__name__}" + (f" errno {error.errno}" if getattr(error, "errno", None) else "")


def dump(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def digest_of(frame):
    return hashlib.sha256(json.dumps(frame, sort_keys=True, separators=(",", ":")).encode("utf-8", "replace")).hexdigest()


def id_key(value):
    return json.dumps(value)


def valid_rpc_id(value):
    return isinstance(value, (str, int)) and not isinstance(value, bool)


def find_executable(name, dirs):
    if "/" in name:
        candidates = [name]
    else:
        candidates = [os.path.join(directory, name) for directory in dirs]
    for path in candidates:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


WORK_ROOT_NAME = "acp-work"
PAD_ROOT_NAME = "acp-pad"
PAD_FILE = "AGENTS.md"
# Harnesses whose preferences file is NOT written into the task folder but into a pad directory of its own, handed to the adapter as an
# additional directory (docs/ACP.md 6.9): Vibe loads a project AGENTS.md only from a trusted folder, and trusting the task folder lets the
# model write its own .vibe/config.toml or hooks there (measured 8 November 2026), so the folder stays untrusted.
PAD_HARNESSES = frozenset({"vibe"})
WORKSPACE_TRUST_STATUSES = ("trusted", "session", "untrusted")  # Vibe 3.0.4 app_server/_workspace.py


def work_dir_for(session_dir):
    """The work directory of the session whose private directory is <state>/acp/<id>: <state>/acp-work/<id>. It is not inside the
    session directory because the adapters' sandboxes need every parent of their cwd readable: Codex's bubblewrap fails with
    "Can't mkdir parents" under the root-only (0711) session directory. <state>/acp-work is root-owned 0755; only <id> belongs to the job
    user, so the log, state and tokens stay unreadable (measured in the VM, 2 November 2026)."""
    session_dir = pathlib.Path(session_dir)
    return session_dir.parent.parent / WORK_ROOT_NAME / session_dir.name


def relative_name(name):
    """A relative POSIX name normalised exactly like the app's JobServer.relative: empty and "." segments dropped, ".." resolved, None for an
    absolute name, a NUL, an escape above the root or nothing left. "./AGENTS.md" and "x/../AGENTS.md" are the preferences file too."""
    if not isinstance(name, str) or not name or name.startswith("/") or "\0" in name:
        return None
    parts = []
    for part in name.split("/"):
        if part in ("", "."):
            continue
        if part != "..":
            parts.append(part)
        elif not parts:
            return None
        else:
            parts.pop()
    return "/".join(parts) or None


def pad_dir_for(session_dir):
    """The pad directory of the session whose private directory is <state>/acp/<id>: <state>/acp-pad/<id>. Root-owned and read-only for the
    job user (0755 directory, 0644 file), so the model cannot add a .vibe/ there; only the broker writes it."""
    session_dir = pathlib.Path(session_dir)
    return session_dir.parent.parent / PAD_ROOT_NAME / session_dir.name


def chown_tree_bottom_up(root, uid, gid, mode):
    """Give the user a tree agentd just wrote: children first, the root last, every step relative to an open directory descriptor
    and without following links, so a name that was replaced meanwhile is refused (ELOOP) instead of followed. The caller keeps `root`
    root-owned and unreachable (0700) until this returns; the root gets `mode` only after it is the user's."""
    def walk(fd):
        for name in os.listdir(fd):
            if os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode & 0o170000 == 0o040000:
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                try:
                    walk(child)
                    os.fchown(child, uid, gid)
                finally:
                    os.close(child)
            else:
                os.chown(name, uid, gid, dir_fd=fd, follow_symlinks=False)
    top = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        walk(top)
        os.fchown(top, uid, gid)
        os.fchmod(top, mode)
    finally:
        os.close(top)


def atomic_write(path, data):
    """Replace path with data, whole or not at all, mode 0600, never through a symlink."""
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


def ownership_record(may_own, epoch, stopping, marker, units=None):
    """The content of an ownership.json: v 1, may_own (a scope may still exist), epoch, stopping (a stop was begun), marker (the
    exact scope unit of the last launch) and units (every scope that is owned: the marker, and the survivors a startup sweep named)."""
    return {"v": 1, "may_own": bool(may_own), "epoch": epoch, "stopping": bool(stopping), "marker": marker,
            "units": list(units) if units is not None else ([marker] if marker else [])}


def read_ownership(path):
    """The ownership record at `path` if it is exactly a v1 record, else None. None is UNKNOWN, and unknown is never read as
    "owns nothing": a missing, unreadable, unparsable, unrecognised or inconsistent record keeps its slot quarantined (docs/ACP.md 9.7)."""
    try:
        record = json.loads(pathlib.Path(path).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("v") != 1:
        return None
    marker, units = record.get("marker"), record.get("units")
    if (not isinstance(record.get("may_own"), bool) or not isinstance(record.get("stopping"), bool)
            or type(record.get("epoch")) is not int or record["epoch"] < 0
            or not (marker is None or isinstance(marker, str))
            or not (isinstance(units, list) and all(isinstance(unit, str) for unit in units))
            or (record["stopping"] and not record["may_own"])):
        return None
    return record


def update_of(event):
    """The session/update's `update` object of an event, or None."""
    if event.get("kind") != "update":
        return None
    params = (event.get("msg") or {}).get("params")
    update = params.get("update") if isinstance(params, dict) else None
    return update if isinstance(update, dict) else None


PREFERENCES_NOTE_KEY = "phoneagent/preferences"  # the phone's preferences note block (Preferences.NOTE_KEY in the app)


def carries_note(params):
    """True if a prompt holds the phone's preferences note block."""
    blocks = params.get("prompt") if isinstance(params, dict) else None
    return any(isinstance(b, dict) and isinstance(b.get("_meta"), dict) and b["_meta"].get(PREFERENCES_NOTE_KEY) is True
               for b in (blocks if isinstance(blocks, list) else []))


def user_title(params):
    """The first line of a prompt's first text block that is not the phone's preferences note, masked and cut like a title; "" if none."""
    blocks = params.get("prompt") if isinstance(params, dict) else None
    for block in blocks if isinstance(blocks, list) else []:
        if not isinstance(block, dict) or block.get("type") != "text" or not isinstance(block.get("text"), str):
            continue
        if isinstance(block.get("_meta"), dict) and block["_meta"].get(PREFERENCES_NOTE_KEY) is True:
            continue
        for line in block["text"].splitlines():
            if line.strip():
                return acp_redact.redact("".join(c for c in line.strip() if ord(c) >= 32))[:TITLE_LIMIT]
    return ""


def is_prompt(event):
    return event.get("kind") == "client" and (event.get("msg") or {}).get("method") == "session/prompt"


def starts_turn(event):
    """A turn starts at a client prompt that was not queued and at the host's turn_started of a queued prompt (docs/ACP.md 5.4 rule 3)."""
    if event.get("kind") == "client":
        return is_prompt(event) and event.get("queued") is not True
    host = event.get("event")
    return event.get("kind") == "host" and isinstance(host, dict) and host.get("type") == "turn_started" and host.get("from_queue") is True


def held_output(update, terminal):
    """The `_meta` key and chunk of a tool call's command output for `terminal`, or None."""
    meta = update.get("_meta")
    for name in TERMINAL_KEYS:
        held = meta.get(name) if isinstance(meta, dict) else None
        if isinstance(held, dict) and isinstance(held.get("data"), str) and held.get("terminal_id") == terminal:
            return name, held
    return None


def add_terminal_chunk(update, name, chunk, entries):
    """Command output is appended per terminal_id, in event order, never replaced (docs/ACP.md 5.4 rule 2). The parts are joined once
    (finish_terminals); the oldest are dropped while more than twice the cap is held, so a long command costs time linear in its output."""
    terminal = chunk.get("terminal_id")
    token = json.dumps(terminal, sort_keys=True)
    entry = entries.get(token)
    if entry is None:
        held = held_output(update, terminal)
        if held:
            entry = {"key": held[0], "parts": collections.deque([held[1]["data"]]), "chars": len(held[1]["data"]), "cut": False, "terminal": terminal}
        else:
            entry = {"key": name, "parts": collections.deque(), "chars": 0, "cut": False, "terminal": terminal}
            set_meta(update, name, copy.deepcopy(chunk))
        entries[token] = entry
    entry["parts"].append(chunk["data"])
    entry["chars"] += len(chunk["data"])
    if entry["chars"] > 2 * LEAF_LIMIT:
        while len(entry["parts"]) > 1 and entry["chars"] - len(entry["parts"][0]) >= LEAF_LIMIT:
            entry["chars"] -= len(entry["parts"].popleft())
            entry["cut"] = True


def finish_terminals(merged, tool_at, terminals, key):
    """The output of the tool call `key` is final: its parts are joined into the kept event, masked again (a credential split across
    chunks) and cut to LEAF_LIMIT bytes keeping the END (`_meta["phoneagent/terminal_cut"]`)."""
    entries = terminals.pop(key, None)
    event = merged[tool_at[key]] if entries and key in tool_at else None
    update = update_of(event) if event else None
    if update is None:
        return
    for entry in entries.values():
        held = update["_meta"].get(entry["key"])  # one `_meta` key holds one terminal: a later terminal with the same key name took it over
        if not (isinstance(held, dict) and held.get("terminal_id") == entry["terminal"]):
            continue
        data, cut = acp_redact.redact("".join(entry["parts"])), entry["cut"]
        raw = data.encode("utf-8", "replace")
        if len(raw) > LEAF_LIMIT:
            data, cut = raw[-LEAF_LIMIT:].decode("utf-8", "ignore"), True
        held["data"] = data
        if cut:
            set_meta(update, "phoneagent/terminal_cut", True)


def chunk_text(update):
    content = update.get("content")
    if isinstance(content, dict) and content.get("type") == "text" and isinstance(content.get("text"), str):
        return content["text"]
    return None


# --- the compacted log (docs/ACP.md section 5.4) ---------------------------------------------------------------

def compact_events(events):
    """The log in transcript form: the same event shape, fewer events. Does not change its input."""
    # Rule 2: a tool_call_update merges into its tool_call, which moves to the seq of its last update.
    merged, tool_at, terminals = [], {}, {}
    for event in events:
        update = update_of(event)
        kind = update.get("sessionUpdate") if update else None
        tool_id = update.get("toolCallId") if update else None
        key = (event.get("epoch"), tool_id)
        if kind == "tool_call" and isinstance(tool_id, str):
            finish_terminals(merged, tool_at, terminals, key)  # announced again: what was merged so far stays as it is
            merged.append(event)
            tool_at[key] = len(merged) - 1
        elif kind == "tool_call_update" and isinstance(tool_id, str) and key in tool_at and merged[tool_at[key]] is not None:
            base = copy.deepcopy(merged[tool_at[key]])
            merged[tool_at[key]] = None
            base_update = update_of(base)
            meta = base_update.get("_meta")
            folded = meta.get("phoneagent/folded") if isinstance(meta, dict) else None
            first = folded[0] if isinstance(folded, list) and folded else base["seq"]
            for name, value in update.items():  # given fields replace (a null too), omitted ones stay; _meta merges key by key
                if name == "_meta":
                    for meta_key, meta_value in (value.items() if isinstance(value, dict) else ()):
                        if meta_key in TERMINAL_KEYS and isinstance(meta_value, dict) and isinstance(meta_value.get("data"), str):
                            add_terminal_chunk(base_update, meta_key, meta_value, terminals.setdefault(key, {}))  # output appends
                        else:
                            set_meta(base_update, meta_key, meta_value)
                elif name not in ("sessionUpdate", "toolCallId"):
                    base_update[name] = copy.deepcopy(value)
            base.update(seq=event["seq"], t=event["t"], epoch=event.get("epoch"))
            set_meta(base_update, "phoneagent/seq", event["seq"])
            set_meta(base_update, "phoneagent/folded", [first, event["seq"]])
            merged.append(base)
            tool_at[key] = len(merged) - 1
        else:
            merged.append(event)
    for key in list(terminals):
        finish_terminals(merged, tool_at, terminals, key)
    merged = [event for event in merged if event is not None]
    # Rule 3: of each state-like update only the latest within a turn stays.
    turn, last_of = 0, {}
    turn_of = []
    for index, event in enumerate(merged):
        if starts_turn(event):
            turn += 1
        turn_of.append(turn)
        update = update_of(event)
        if update and update.get("sessionUpdate") in LATEST:
            last_of[(turn, update["sessionUpdate"])] = index
    kept = []
    for index, event in enumerate(merged):
        update = update_of(event)
        if update and update.get("sessionUpdate") in LATEST and last_of[(turn_of[index], update["sessionUpdate"])] != index:
            continue
        kept.append(event)
    # Rule 1: adjacent text chunks of one message merge; redaction runs again over the merged text (rule 5).
    out = []
    for event in kept:
        update = update_of(event)
        previous = update_of(out[-1]) if out else None
        if (update and previous and update.get("sessionUpdate") in CHUNKS
                and update.get("sessionUpdate") == previous.get("sessionUpdate")
                and update.get("messageId") == previous.get("messageId")
                and out[-1].get("epoch") == event.get("epoch")
                and chunk_text(update) is not None and chunk_text(previous) is not None
                and len(chunk_text(previous)) + len(chunk_text(update)) <= MERGED_TEXT_LIMIT):
            base = out[-1]
            if not base.get("_copied"):
                base = copy.deepcopy(base)
                base["_copied"] = True
                out[-1] = base
            base_update = update_of(base)
            first = (base_update.get("_meta") or {}).get("phoneagent/folded", [base["seq"], base["seq"]])[0]
            last_text = chunk_text(update)
            meta = base_update.get("_meta") or {}
            if meta.get("phoneagent/pem_open"):  # the text before ended inside a PEM private key: its body is masked here
                last_text, still_open = acp_redact.mask_open_pem(last_text)
            else:
                still_open = bool((update.get("_meta") or {}).get("phoneagent/pem_open"))
            base_update["content"]["text"] += last_text
            set_meta(base_update, "phoneagent/pem_open", True) if still_open else meta.pop("phoneagent/pem_open", None)
            base.update(seq=event["seq"], t=event["t"])
            set_meta(base_update, "phoneagent/seq", event["seq"])
            set_meta(base_update, "phoneagent/folded", [first, event["seq"]])
        else:
            out.append(event)
    for event in out:
        if event.pop("_copied", False):
            update = update_of(event)
            update["content"]["text"] = acp_redact.redact(update["content"]["text"])
    return out


class EventLog:
    """log.jsonl of one session: one event per line, `{"seq":N,…` first. An index of the lines is kept in memory
    (two arrays), loaded when the log is first needed and dropped when the session parks."""
    PREFIX = re.compile(rb'\{"seq":(\d+),')

    def __init__(self, path):
        self.path = pathlib.Path(path)
        self.seqs, self.offsets = array.array("Q"), array.array("Q")
        self.size, self.fd, self.loaded, self.generation = 0, None, False, 0

    def ensure(self):
        if self.loaded:
            return
        self.seqs, self.offsets = array.array("Q"), array.array("Q")
        data = self.read_file()
        pos = good = 0
        while pos < len(data):
            end = data.find(b"\n", pos)
            if end < 0:
                break  # a line cut by a crash
            found = self.PREFIX.match(data, pos)
            try:
                seq = int(found.group(1)) if found else json.loads(data[pos:end])["seq"]
            except (ValueError, KeyError, TypeError):
                break
            self.seqs.append(seq)
            self.offsets.append(pos)
            pos = good = end + 1
        if good < len(data):
            os.truncate(self.path, good)
        self.size, self.loaded = good, True

    def read_file(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            return b""
        with os.fdopen(fd, "rb") as handle:
            return handle.read()

    def last_line(self):
        """The last whole line of the file, read from its end, or None; a cut line at the end is removed."""
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "r+b") as handle:
            size = os.fstat(fd).st_size
            window = 64 * KIB
            while True:
                start = max(0, size - window)
                handle.seek(start)
                chunk = handle.read(size - start)
                end = chunk.rfind(b"\n")
                if end < 0:
                    if start == 0:
                        handle.truncate(0)
                        return None
                    window *= 2
                    continue
                if end != len(chunk) - 1:  # a cut line follows the last newline
                    handle.truncate(start + end + 1)
                    size = start + end + 1
                    chunk = chunk[:end + 1]
                begin = chunk.rfind(b"\n", 0, end)
                if begin < 0 and start > 0:
                    window *= 2
                    continue
                return chunk[begin + 1:end + 1]

    def first_line(self):
        """The first whole line of the file, or None: its seq is the oldest event kept (a trim moves it; state.json may not know)."""
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as handle:
            data = b""
            while chunk := handle.read(64 * KIB):
                data += chunk
                end = data.find(b"\n")
                if end >= 0:
                    return data[:end + 1]
        return None

    def append(self, line, seq):
        self.ensure()
        if self.fd is None:
            self.fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        data = line + b"\n"
        view = memoryview(data)
        while view:
            view = view[os.write(self.fd, view):]
        self.seqs.append(seq)
        self.offsets.append(self.size)
        self.size += len(data)

    def lines(self, first, last):
        """Raw lines with index first <= i < last."""
        if first >= last:
            return []
        end = self.offsets[last] if last < len(self.offsets) else self.size
        fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            data = os.pread(fd, end - self.offsets[first], self.offsets[first])
        finally:
            os.close(fd)
        return data.splitlines()

    def after(self, seq, limit, max_bytes):
        """Lines of the events with a seq above `seq`: at most `limit`, at most max_bytes (but at least one)."""
        self.ensure()
        first = bisect.bisect_right(self.seqs, seq)
        last = min(first + limit, len(self.seqs))
        if last > first + 1:
            limit_offset = self.offsets[first] + max_bytes
            end_offset = self.offsets[last] if last < len(self.offsets) else self.size
            if end_offset > limit_offset:  # the page would be too big: end it before the first line that does not fit
                last = max(first + 1, bisect.bisect_right(self.offsets, limit_offset, first + 1, last) - 1)
        return self.lines(first, last)

    def read_all(self):
        self.ensure()
        return [json.loads(line) for line in self.lines(0, len(self.seqs))]

    def rewrite(self, lines):
        """Replace the file with these lines (each without its newline), whole or not at all."""
        self.close()
        atomic_write(self.path, b"".join(line + b"\n" for line in lines))
        self.loaded = False
        self.generation += 1
        self.ensure()

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def drop(self):
        self.close()
        self.seqs, self.offsets, self.loaded = array.array("Q"), array.array("Q"), False


def encode_event(event):
    return dump(event).encode("utf-8", "replace")


# --- the adapter process -------------------------------------------------------------------------------------------

class Spec:
    """What to start: the launcher turns it into a process."""

    def __init__(self, session, epoch, argv, cwd, unit, env):
        self.session, self.epoch, self.argv, self.cwd, self.unit, self.env = session, epoch, argv, cwd, unit, env


class ScopeAdapter:
    """An adapter process in its own scope, stdio piped to agentd. The same interface is what the broker uses of a fake."""

    def __init__(self, process, unit, host):
        self.process, self.unit, self.host = process, unit, host
        self.pid = process.pid

    def write(self, data):
        self.process.stdin.write(data)
        self.process.stdin.flush()

    @staticmethod
    def close_pipe(pipe):
        """Close the raw file under a pipe: closing the buffered file waits for a thread that is blocked writing or reading in it."""
        try:
            getattr(pipe, "raw", pipe).close()
        except (OSError, ValueError):
            pass

    def readline(self, limit):
        return self.process.stdout.readline(limit)

    def read_stderr(self, size):
        return os.read(self.process.stderr.fileno(), size)

    def wait(self, timeout):
        try:
            return self.process.wait(timeout)
        except self.host.subprocess.TimeoutExpired:
            return None

    def terminate(self):
        self.host.systemctl("kill", "--signal=SIGTERM", self.unit)
        try:
            self.process.terminate()  # in case the scope is not registered yet
        except OSError:
            pass

    def kill(self):
        self.host.systemctl("kill", "--signal=SIGKILL", self.unit)
        try:
            self.process.kill()
        except OSError:
            pass

    def stop(self):
        """Kill what is left in the scope; True once it is confirmed inactive and empty."""
        return self.host.stop_scope(self.unit)

    def close(self):
        for pipe in (self.process.stdin, self.process.stdout, self.process.stderr):
            self.close_pipe(pipe)


class ScopeHandle:
    """What is left of an adapter once its process object is gone (found by the startup sweep, or named by a record): its scopes,
    for another stop. `session`: the exact scopes are not known, so every scope of that session is listed and stopped, and only a
    listing that worked and a stop of each can confirm."""

    def __init__(self, units, host, session=None):
        self.units, self.host, self.session = list(units), host, session

    def stop(self):
        units = list(self.units)
        if self.session:
            listing = self.host.systemctl("list-units", "--all", "--plain", "--no-legend", f"agentd-acp-{self.session}-*.scope")
            if not listing or listing.returncode != 0:
                return False
            units += [line.split()[0] for line in listing.stdout.splitlines() if line.strip()]
        return all([self.host.stop_scope(unit) for unit in dict.fromkeys(units)])


class ScopeLauncher:
    def __init__(self, host):
        self.host = host

    def run_script(self, script, args, env, timeout=30, unit=None):
        """Run `sh -c script sh args…` as the job user in a scope of its own (like a version probe of a job): (exit code or None,
        stdout text, whether the scope is confirmed stopped). The broker names the scope (`unit`) and records it before this runs."""
        host = self.host
        uid, gid, home = host.user_ids()
        unit = unit or f"agentd-acp-probe-{secrets.token_hex(6)}.scope"
        argv = ["systemd-run", "--scope", "--quiet", "--collect", f"--unit={unit}", "--", *host.drop_privileges(uid, gid), "env",
                *[f"{k}={v}" for k, v in env.items()], "sh", "-c", script, "sh", *args]
        process = host.subprocess.Popen(
            argv, stdin=host.subprocess.DEVNULL, stdout=host.subprocess.PIPE, stderr=host.subprocess.DEVNULL, cwd="/",
            start_new_session=True, env={"HOME": home, "USER": host.USER, "LOGNAME": host.USER, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
        contained = False
        try:
            out, _ = process.communicate(timeout=timeout)
            code = process.returncode
        except host.subprocess.TimeoutExpired:
            code, out = None, b""
        finally:
            contained = bool(host.stop_scope(unit, wait=5))
            process.kill()
        return code, (out or b"").decode("utf-8", "replace"), contained

    def start(self, spec):
        host = self.host
        uid, gid, home = host.user_ids()
        # systemd-run --scope puts this process, and so its descendants, in a new cgroup, then execs setpriv. Its own
        # environment has a fixed PATH (never the job user's: a systemd-run in ~/.local/bin would run as root); the job
        # user's variables are given by `env`, after the privileges are dropped.
        argv = ["systemd-run", "--scope", "--quiet", "--collect", f"--unit={spec.unit}", "--property=TimeoutStopSec=10", "--",
                *host.drop_privileges(uid, gid), "env", *[f"{k}={v}" for k, v in spec.env.items()], *spec.argv]
        process = host.subprocess.Popen(
            argv, stdin=host.subprocess.PIPE, stdout=host.subprocess.PIPE, stderr=host.subprocess.PIPE, cwd=spec.cwd,
            start_new_session=True, bufsize=64 * KIB,
            env={"HOME": home, "USER": host.USER, "LOGNAME": host.USER, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
        return ScopeAdapter(process, spec.unit, host)


class Adapter:
    """The broker's state about one adapter process (its epoch). Owned by the session's Lifecycle."""

    def __init__(self, proc, epoch, session=None):
        self.proc, self.epoch, self.pid, self.session = proc, epoch, proc.pid, session
        self.next_id = 1
        self.calls = {}  # our request id -> {"event", "response"} (internal) or {"phone_id", "method"} (forwarded)
        self.outbox = queue.Queue()
        self.exited, self.reader_done = threading.Event(), threading.Event()
        self.retired = False  # frames are ignored from now on (its stop has begun)
        self.threads = False  # its reader, stderr pump, writer and supervisor were started (an unpublished launch has none)
        self.discard = False  # during session/load: the replay is not logged
        self.stale_session = None  # the adapter session id of a revival call that timed out and was replaced by session/new: its late updates are dropped
        self.abandoned = set()  # ids of our requests that ran out of time: a late answer to one is ignored (docs/ACP.md 9.3)
        self.lines = 0
        self.noise_run = 0
        self.noise_logged_at = -1000
        self.queued_frames = self.queued_bytes = 0  # what the writer thread has not written to stdin yet
        self.queue_lock = threading.Lock()
        self.overflowed = False  # more waited for its stdin than the caps allow: its lifecycle was told to stop it and it takes nothing more
        self.err_done = threading.Event()  # the stderr pump has read to the end


class Lifecycle:
    """The one owner of a session's adapter (docs/ACP.md section 9.7): the adapter process (scope) and the launch in flight, the
    slot, the single stop operation and the list of open requests. Session code asks it to start(), stop(reason), delete(),
    shutdown() and adopt(result); nothing else changes these. Every transition runs under the broker's lock (the lock of every
    session change, so a transition and the answers it owes are one step) and never calls the launcher or a stop: those run on
    a worker thread of their own and report back with the epoch they belong to; a report with an old epoch is a retired result.

    gone         nothing held
    starting     slot, launch token (epoch n): a launch is in flight
    live         slot, adapter (epoch n)
    stopping     slot, the one stop operation, the adapter (or the launch still to be reaped)
    quarantined  slot, the adapter record: a stop could not be confirmed (failed/not_stopped)
    """
    GONE, STARTING, LIVE, STOPPING, QUARANTINED = "gone", "starting", "live", "stopping", "quarantined"

    def __init__(self, broker, session):
        self.broker, self.s, self.cond = broker, session, broker.cond
        self.state = self.GONE
        self.epoch = 0
        self.adapter = None  # the Adapter: live, or the one the stop is reaping
        self.handle = None  # an adopted scope of an earlier agentd: all a stop can still confirm
        self.launch = None  # the epoch of the launch in flight (the token)
        self.reserved = False  # the slot
        self.operation = None  # the one stop: {"why", "retry", "worker"}
        self.suspect = False  # a stop could not be confirmed (failed/not_stopped) until one is
        self.tries, self.retry_at = 0, 0.0  # the quarantine timer: tries so far (at most STUCK_TRIES), and when the next is due
        self.deleting = self.shut = False
        self.may_own = False  # ownership.json: a scope of this lifecycle may exist (a launch or a stop was begun, none confirmed gone)
        self.marker = None  # the exact scope unit of the last launch
        self.units = []  # every scope this lifecycle owns: the marker, and the survivors a startup sweep named
        self.unknown = False  # the record could not be read: what is owned is not known, so every scope of the session is asked about
        self.clearing = False  # containment is confirmed but the record could not be cleared: the slot stays until it can
        self.requests = collections.OrderedDict()  # (kind, key) -> info: kind is prompt, setting or pending

    # --- the open requests ----------------------------------------------------------------------------------------

    def open(self, kind, key, **info):
        """The phone's prompt, its settings calls and the adapter's pending requests stay open until answered."""
        self.requests[(kind, key)] = info

    def settle(self, kind, key):
        """True if the request was open and is closed now: the caller answers it. False: it was answered already."""
        return self.requests.pop((kind, key), None) is not None

    def requests_of(self, kind):
        return [(key, info) for (k, key), info in self.requests.items() if k == kind]

    # --- what it holds --------------------------------------------------------------------------------------------

    @property
    def live_adapter(self):
        return self.adapter if self.state == self.LIVE else None

    @property
    def quiet(self):
        """Nothing is in flight: no launch, no stop operation (a quarantine or a gone lifecycle only waits)."""
        return self.state in (self.GONE, self.QUARANTINED) and self.launch is None and self.operation is None

    def spawn(self, target, *args):
        threading.Thread(target=target, args=args, daemon=True, name=f"acp-lifecycle-{self.s.id}").start()

    # --- start ----------------------------------------------------------------------------------------------------

    def start(self):
        """gone -> starting, when admission is granted (the caller checked the slot and the guard; shutdown and delete refuse
        here). The ownership record (epoch and exact scope) is written first: nothing is launched that is not on disk (OSError:
        nothing started). Takes the slot and a new epoch and starts the launch on the worker. False: nothing started."""
        with self.cond:
            if self.state != self.GONE or self.shut or self.deleting or self.broker.stopping:
                return False
            before = (self.epoch, self.marker)
            self.epoch = self.s.epoch + 1
            self.marker = self.unit_for(self.epoch)
            try:
                self.record(may_own=True, units=[self.marker], strict=True)
            except OSError:
                self.epoch, self.marker = before
                raise
            self.s.epoch = self.epoch
            self.reserved = True
            self.launch = self.epoch
            self.state = self.STARTING
            self.spawn(self.run_launch, self.epoch)
            return True

    def run_launch(self, epoch):
        self.broker.hook("launch_begin", self, epoch)  # the ownership record is on disk; the launcher has not been called
        adapter, failure = self.broker.launch(self.s, epoch)
        self.broker.hook("launch_returned", self, epoch)
        with self.cond:
            adopted = self.launched(epoch, adapter, failure)
        if adopted:
            self.broker.run_handshake(self.s, adapter)

    def launched(self, epoch, adapter, failure):
        """The launch of `epoch` came back with an adapter, or failed ((code, message)). True: the adapter is live and the caller
        goes on with its handshake. A result of another epoch is retired: stopped, never published. A launch that returns after
        a stop was asked (stopping) hands its adapter to that stop; the launch token is released here and only here."""
        with self.cond:
            if self.launch != epoch or self.epoch != epoch:
                if adapter is not None:
                    self.broker.discard(adapter)
                return False
            self.launch = None
            if self.state == self.STARTING:
                if failure:
                    self.broker.settle_open(self.s, "start_failed", {"error": {"code": failure[0], "message": failure[1]}})
                    self._gone()
                    return False
                self.adapter, self.state = adapter, self.LIVE
                self.broker.run_adapter(self.s, adapter)
                return True
            if adapter is None:  # the stop that was waiting for the launch has nothing to reap
                self._gone()
            else:
                self.adapter = adapter
                self._reap()
            return False

    # --- stop -----------------------------------------------------------------------------------------------------

    def stop(self, reason, **info):
        """Every request still open is answered now (docs/ACP.md 9.7), then the one stop operation is elected: a live adapter, a
        launch in flight (reaped when it returns) or a quarantine (one more try) goes to stopping; a stopping lifecycle joins its
        stop. reason: park, close, delete, shutdown, exit, protocol_error, forced, start_failed, auth_required, retry."""
        with self.cond:
            state = self.state
            if state != self.QUARANTINED:  # a quarantine has answered everything already, and a new request cannot begin
                self.broker.settle_open(self.s, reason, info)
            if state == self.QUARANTINED and self.clearing:  # only the clearing of the record is left: try it again
                self._gone()
            elif state in (self.STARTING, self.LIVE, self.QUARANTINED):
                self.operation = {"why": reason, "retry": state == self.QUARANTINED, "worker": False}
                self.state = self.STOPPING
                self.record(stopping=True)  # write-ahead of the stop
                if state != self.STARTING:
                    self._reap()
            self.broker.save(self.s)
            self.cond.notify_all()

    def _reap(self):
        """The stop operation begins on the worker: the adapter is in hand."""
        operation, adapter, handle = self.operation, self.adapter, self.handle
        operation["worker"] = True
        if adapter is not None:
            adapter.retired = True
        self.spawn(self.run_stop, operation, adapter, handle)

    def run_stop(self, operation, adapter, handle):
        broker = self.broker
        broker.hook("stop_start", self, operation)
        if operation["why"] == "retry":
            broker.hook("retry_timer", self, operation)
        try:
            if adapter is not None:
                contained = broker.reap(adapter, operation["retry"])
            else:
                contained = handle is None or bool(handle.stop())
        except Exception as error:
            broker.log(f"acp: session {self.s.id}: stop: {fault(error)}")
            contained = False
        broker.hook("stop_end", self, operation)
        with self.cond:
            self.stopped(operation, contained)

    def stopped(self, operation, contained):
        """stopping -> gone (confirmed) or quarantined (not confirmed). The result of any other operation is retired."""
        if self.state != self.STOPPING or self.operation is not operation:
            return
        self.operation = None
        if contained:
            self._gone()
        else:
            self._quarantine()

    def _gone(self):
        if (self.may_own or self.unknown) and not self.record(may_own=False, units=[]):
            self._clearing()  # containment is confirmed but the record still says may_own: nothing is released
            return
        if self.adapter is not None:
            self.adapter.outbox.put(None)  # its writer ends
        self.adapter = self.handle = self.operation = None
        was_quarantined, self.suspect, self.tries, self.clearing = self.suspect, False, 0, False
        self.reserved = False
        self.state = self.GONE
        self.broker.gone(self.s, was_quarantined, self.epoch)

    def _clearing(self):
        """The record could not be cleared (retried by the timer, close and delete): the lifecycle is quarantined with its slot."""
        if self.adapter is not None:
            self.adapter.outbox.put(None)
        self.adapter = self.handle = self.operation = None
        self.clearing = True
        self._quarantine()

    def _quarantine(self):
        first, self.suspect = not self.suspect, True
        self.state = self.QUARANTINED
        self.retry_at = self.broker.clock.mono() + STUCK_RETRY_SECONDS
        if first:
            self.broker.quarantined(self.s, self.epoch)
        self.cond.notify_all()

    def exited(self, adapter, code):
        """The adapter's process ended on its own (its supervisor saw it): a stop like any other."""
        self.completion(adapter, lambda: self.stop("exit", code=code), starting=False)

    def tick(self, now):
        """The quarantine timer: one more try a minute, at most STUCK_TRIES; close and delete try as well."""
        if self.state == self.QUARANTINED and self.tries < STUCK_TRIES and now >= self.retry_at:
            self.tries += 1
            self.stop("retry")

    def shutdown(self):
        """No new start from now on; whatever is open is stopped."""
        with self.cond:
            self.shut = True
            self.stop("shutdown")

    def delete(self):
        """Stops and waits for gone; True once there (the lifecycle stays hidden for its caller to remove the session). One that is
        not gone within DELETE_SECONDS, or lands in quarantine, is False and changes nothing else: files and slot stay, the session
        is visible again. Called without the lock."""
        with self.cond:
            self.deleting = True
            self.broker.leave_queue(self.s)
            self.stop("delete")
        self.broker.hook("delete_wait", self, None)
        with self.cond:
            end = self.broker.clock.mono() + DELETE_SECONDS
            while self.state not in (self.GONE, self.QUARANTINED) and self.broker.clock.mono() < end:
                self.cond.wait(0.05)
            if self.state == self.GONE:
                return True
            self.deleting = False
            self.broker.save(self.s)
            return False

    # --- startup ---------------------------------------------------------------------------------------------------

    def restore(self):
        """A session whose record says a scope may exist, or says nothing it can be believed on (missing, damaged, unrecognised):
        quarantined, with its slot, until the startup containment result (adopt) says its scopes are gone; until then the recorded
        scopes (every scope of the session when none are recorded) are what a retry asks about."""
        s = self.s
        self.epoch, self.reserved, self.suspect, self.state = max(s.epoch, self.epoch), True, True, self.QUARANTINED
        self.may_own = True
        self.handle = self.recorded_handle()
        self.retry_at = self.broker.clock.mono() + STUCK_RETRY_SECONDS

    def adopt(self, units):
        """The startup containment result: `units` are this session's scopes the start sweep could not confirm stopped ([]: none,
        None: the sweep could not say). A quarantine is confirmed by [] (the record is cleared before the slot is released; if that
        cannot be written the slot stays) and kept by survivors, whose exact names are written to the record first. When the sweep
        could not say, a session whose record says a scope may exist is quarantined with what the record names until a stop confirms."""
        with self.cond:
            if self.state not in (self.GONE, self.QUARANTINED) or self.deleting:
                return
            now = self.broker.clock.mono()
            if units is None:
                if self.state == self.GONE and (self.may_own or self.unknown):
                    self._quarantine_with(self.recorded_handle(), now)
                elif self.state == self.QUARANTINED:
                    self.retry_at = now
                return
            if units:
                self.units = sorted(set(units) | set(self.units))
                self.record(may_own=True, units=self.units)  # the survivors are on disk before they are relied on
                self.handle = ScopeHandle(self.units, self.broker.host)
                if self.state == self.GONE:
                    self._quarantine_with(self.handle, now + STUCK_RETRY_SECONDS)
            elif self.state == self.QUARANTINED:
                self.clearing = False
                self._gone()
            elif self.may_own or self.unknown:
                if not self.record(may_own=False, units=[]):  # confirmed absent but not cleared: the slot stays
                    self.epoch, self.reserved = self.s.epoch, True
                    self._clearing()

    def _quarantine_with(self, handle, retry_at):
        self.epoch, self.reserved, self.suspect, self.state = max(self.s.epoch, self.epoch), True, True, self.QUARANTINED
        self.may_own, self.handle, self.retry_at = True, handle, retry_at
        self.broker.quarantined(self.s, self.epoch)

    # --- the one fence ---------------------------------------------------------------------------------------------

    DROPPED = object()

    def completion(self, adapter, fn, starting=True):
        """THE fence of every completion that carries the adapter it was issued for (a handshake step, a configuration answer, a
        frame the adapter wrote, a protocol error): `fn` runs under the lock only while that adapter is the one this lifecycle
        holds live (and, for a start step, while the session is still starting); otherwise nothing changes and DROPPED is returned.
        No code outside this class decides whether a completion is current."""
        with self.cond:
            if self.state == self.LIVE and self.adapter is adapter and (not starting or self.s.state == "starting"):
                return fn()
        return self.DROPPED

    def fail_start(self, epoch, code, message):
        """The start of `epoch` cannot finish (the handshake failed, the time ran out): the session fails and its adapter is
        stopped, if that epoch is still the one starting."""
        with self.cond:
            if self.s.state == "starting" and self.epoch == epoch and self.state in (self.STARTING, self.LIVE):
                self.stop("start_failed", error={"code": code, "message": message})

    # --- the ownership record --------------------------------------------------------------------------------------

    def unit_for(self, epoch):
        return f"agentd-acp-{self.s.id}-{epoch}.scope"

    def record(self, may_own=None, stopping=False, units=None, strict=False):
        """ownership.json (docs/ACP.md 9.7): written before the side effect it announces (the launch, the stop), rewritten
        may_own:false only once containment is confirmed, and before the slot is released. What this lifecycle believes changes only
        after the write succeeded. A failed write is fatal for a launch (`strict`: nothing may start unrecorded); for a stop the
        earlier record already says may_own; for a clearing it returns False and the caller keeps the slot. Only this lifecycle's
        own transitions call it: a completion of another epoch is dropped before it gets here."""
        new_may = self.may_own if may_own is None else may_own
        new_units = list(self.units if units is None else units)
        try:
            atomic_write(self.s.dir / OWNERSHIP, dump(ownership_record(new_may, self.epoch, stopping, self.marker, new_units)).encode())
        except OSError as error:
            if strict:
                raise
            self.broker.log(f"acp: session {self.s.id}: ownership record: {fault(error)}")
            return False
        self.may_own, self.units = new_may, new_units
        if new_units or not new_may:
            self.unknown = False  # the record names what is owned (or says nothing is)
        return True

    def recorded_handle(self):
        """What a stop can still confirm: the recorded scopes, or when the record does not name them (damaged, missing, no scope
        in it) every scope of this session."""
        if self.unknown or not self.units:
            return ScopeHandle(self.units, self.broker.host, session=self.s.id)
        return ScopeHandle(self.units, self.broker.host)

    def effect(self, adapter, fn):
        """The fence of an effect on a file the epochs share (the adapter's stderr log): `fn` runs under the lock only while this
        lifecycle still holds `adapter` (live, stopping or quarantined, never after gone, never for another epoch's adapter)."""
        with self.cond:
            if self.adapter is adapter and self.state != self.GONE:
                return fn()
        return self.DROPPED


class ProbeSlot:
    """The fence of one harness's probes, the probe counterpart of Lifecycle.completion: every probe takes a token (begin) and its
    answer is kept only while that token is still the newest; an older probe's answer is dropped."""

    def __init__(self, lock):
        self.lock, self.generation = lock, 0

    def begin(self):
        with self.lock:
            self.generation += 1
            return self.generation

    def completion(self, token, fn):
        with self.lock:
            if token == self.generation:
                return fn()
        return Lifecycle.DROPPED


class OneShot:
    """What one one-shot adapter operation found (Broker.one_shot): `started` (an adapter was launched), `init` (the initialize answer
    frame, or None), `answers` (one frame or None per step, in order: a step after a missing answer or an error is None), `updates` (the
    session/update notification frames, when captured), `contained` (its scope is confirmed stopped) and the probe record (`unit`,
    `path`) that the caller settles with probe_unit_done or probe_finished."""

    def __init__(self):
        self.started, self.init, self.answers, self.updates = False, None, [], []
        self.contained, self.unit, self.path = True, None, None
        self.captured, self.overflow = 0, False  # bytes of captured session/update frames; more than IMPORT_CAPTURE_BYTES: `overflow`
        self.requests = []  # (method, message) of the first ONE_SHOT_REQUESTS requests the adapter sent, in order; each was refused

    def note_request(self, frame):
        if len(self.requests) >= ONE_SHOT_REQUESTS:
            return
        params = frame.get("params") if isinstance(frame.get("params"), dict) else {}
        tool = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
        text = next((v for v in (params.get("message"), params.get("title"), tool.get("title")) if isinstance(v, str) and v), "")
        self.requests.append((acp_redact.redact(" ".join(frame["method"].split()))[:100], acp_redact.redact(" ".join(text.split()))[:100]))

    def explain(self, reason):
        """`reason` with ` [the adapter sent request: <method> "<message>"; refused]` for the first request, when the whole stays within REASON_LIMIT
        (the base reason is cut, not the suffix)."""
        if not self.requests or not reason:
            return reason
        suffix = f' [the adapter sent request: {self.requests[0][0]} "{self.requests[0][1]}"; refused]'
        if len(suffix) >= REASON_LIMIT:
            return reason
        return reason[:REASON_LIMIT - len(suffix)] + suffix


ONE_SHOT_REQUESTS = 5


# --- sessions ------------------------------------------------------------------------------------------------------

class Session:
    def __init__(self, session_id, harness, directory, now):
        self.id, self.harness, self.dir = session_id, harness, pathlib.Path(directory)
        self.work = work_dir_for(self.dir)
        self.pad = pad_dir_for(self.dir)
        self.log = EventLog(self.dir / "log.jsonl")
        self.title, self.created, self.updated = "", now, now
        self.state, self.error, self.parked_at, self.queue_reason = "queued", None, None, None
        self.epoch, self.head, self.tail = 0, 0, 1
        self.features = {"elicitation_form": True, "elicitation_url": True, "boolean_options": True}
        self.config, self.config_values = {}, {}
        self.acp = {"session_id": None, "protocol_version": None, "agent_capabilities": None, "context_reset": False, "steering": False}
        self.auth_methods, self.agent_info = [], None
        self.modes, self.config_options = None, None
        self.controller, self.turn, self.last_turn = None, None, None
        self.pending = collections.OrderedDict()  # request id "a<n>" -> entry
        self.next_request = 0
        self.answered = collections.OrderedDict()  # request id -> {"digest", "seq"}
        self.rpc_ids = collections.OrderedDict()  # id_key -> {"digest", "seq", "t"}
        self.prompts = 0
        self.send_next = []  # the prompts that wait for the running turn, in order: {"request_id", "seq", "since", "frame"} (docs/ACP.md 6.4)
        self.lost_queue = []  # what state.json listed of it at the last save (no frames): the restart's recovery drops them
        self.harness_deleting = False  # a delete is asking the harness to delete its copy (a second delete is refused until it ends)
        self.forking = False  # a fork is reading this session (a delete is refused until it ends)
        self.title_by_user = False  # the title is the user's own first line because that prompt carried the preferences note; the harness's title never replaces it; saved
        self.imported = False  # made by an import (docs/ACP.md 6.7): the listing says so of its harness session; saved
        # Not persisted:
        self.queued_prompt = None
        self.close_requested = self.expiring = False
        self.idle_since = self.last_output = self.starting_since = 0.0
        self.cancel = None  # {"since", "reason"}
        self.tool_calls = collections.OrderedDict()
        self.transcript_cache = None
        self.turn_text = acp_asks.TurnText()  # the newest message of the running turn, for the asks classifier (docs/ACP.md 8A); never saved
        self.trim_blocked = 0
        self.last_active = 0.0
        self.lc = None  # the Lifecycle (Broker.attach): the one owner of the adapter, the slot and the open requests
        self.lost_calls = []  # settings calls that were open at the last save of state.json (reconciled at start)
        self.unrestored = {}  # configId -> the value the phone had set and a revival could not put back (saved: the next revival wants it too)
        # (the adapter's scope ownership is the lifecycle's ownership.json, not part of this record)

    @property
    def attention(self):
        kinds = {entry["kind"] for entry in self.pending.values()}
        return "permission" if "permission" in kinds else ("elicitation" if kinds else "none")

    def state_record(self):
        return {
            "version": 1, "id": self.id, "harness": self.harness, "title": self.title, "created": self.created,
            "updated": self.updated, "state": self.state, "error": self.error, "parked_at": self.parked_at,
            "epoch": self.epoch, "head": self.head, "tail": self.tail, "features": self.features, "config": self.config,
            "config_values": self.config_values, "acp": self.acp, "auth_methods": self.auth_methods,
            "agent_info": self.agent_info, "modes": self.modes, "config_options": self.config_options,
            "controller": self.controller, "turn": self.turn, "last_turn": self.last_turn, "next_request": self.next_request,
            "pending_ids": list(self.pending), "answered": list(self.answered.items()),
            "rpc_ids": list(self.rpc_ids.items()), "prompts": self.prompts, "open_calls": self.open_calls(),
            "unrestored": self.unrestored, "imported": self.imported, "title_by_user": self.title_by_user,
            "send_next": [{"request_id": e["request_id"], "seq": e["seq"], "since": e["since"]} for e in self.send_next],
        }

    def open_calls(self):
        """The settings calls the adapter has not answered (the phone's id and method), saved for the restart's reconciliation."""
        return [{"phone_id": call["phone_id"], "method": call["method"]} for _, call in self.lc.requests_of("setting")]

    @classmethod
    def from_record(cls, record, directory):
        s = cls(record["id"], record["harness"], directory, record["created"])
        for name in ("title", "updated", "state", "error", "parked_at", "epoch", "head", "tail", "features", "config",
                     "config_values", "acp", "auth_methods", "agent_info", "modes", "config_options", "controller", "turn",
                     "last_turn", "next_request", "prompts", "imported", "title_by_user"):
            if name in record:
                setattr(s, name, record[name])
        s.answered = collections.OrderedDict((k, v) for k, v in record.get("answered", []))
        s.rpc_ids = collections.OrderedDict((k, v) for k, v in record.get("rpc_ids", []))
        s.lost_ids = list(record.get("pending_ids", []))
        s.lost_calls = [call for call in record.get("open_calls", []) if isinstance(call, dict) and "phone_id" in call]
        s.unrestored = dict(record["unrestored"]) if isinstance(record.get("unrestored"), dict) else {}
        s.lost_queue = [{"request_id": e["request_id"], "seq": e.get("seq"), "since": e.get("since")} for e in record.get("send_next", [])
                        if isinstance(e, dict) and valid_rpc_id(e.get("request_id"))]
        s.acp.setdefault("steering", False)
        s.features.setdefault("elicitation_url", True)  # a session saved before url mode has the default
        # (whether the adapter's scope may still exist is not here: it is the lifecycle's ownership.json)
        return s


# --- the broker ----------------------------------------------------------------------------------------------------

class Broker:
    def __init__(self, state_dir, host, limits=None, clock=None, launcher=None, test_mode=False, test_cmd=None,
                 test_store=None, log=None, recommended=None, sweep_pending=False, revive_first="resume", cwd_bound=None):
        if revive_first not in REVIVE_ORDERS:
            raise ValueError(f"revive_first must be one of {REVIVE_ORDERS}")
        rules()  # fail closed: no broker without the shared redaction rules (RulesError)
        self.revive_first = revive_first  # which revival call comes first: resume (the default) or load, the old order (test mode: AGENTD_ACP_REVIVE_FIRST)
        self.cwd_bound = dict(CWD_BOUND if cwd_bound is None else cwd_bound)  # the known-limits table (test mode: AGENTD_ACP_CWD_BOUND)
        self.op_active = False  # the one-shot adapter operation that is running (one at a time per backend, docs/ACP.md 6.6)
        self.op_kind = None  # what it is: "delete", "list", "import" or "fork" (EXCLUSIVE_OPS)
        # harness -> {configId: value}: what a create fills in for every key its `config` leaves out (docs/ACP.md section 4)
        self.recommended = {name: dict(values) for name, values in (recommended or {}).items()}
        self.dir = pathlib.Path(state_dir) / "acp"
        self.host = host
        self.limits = limits or Limits()
        self.clock = clock or Clock()
        self.launcher = launcher or ScopeLauncher(host)
        self.log = log or (lambda message: None)
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.sessions = {}
        self.waiting = []  # sessions waiting for a live-adapter slot, first in first out
        self.unowned = {}  # session id -> {"units", "path", "retry_at", "tries", "busy"}: scopes of an id without a session, held until confirmed stopped
        self.hooks = {}  # test seam, see hook()
        self.sweep_pending = sweep_pending  # agentd: the start sweep's verdict comes right after start(): sessions that may own a scope wait for it
        self.probe_owners = {}  # probe scope unit -> {"path", "retry_at", "tries", "busy"}: a probe's scope not yet confirmed stopped
        self.probe_slots = {}  # harness name -> ProbeSlot: the fence of its probes' results
        self.keys = {}  # Idempotency-Key -> {"sha256", "id", "created", "pending"}
        self.polls = 0
        self.stopping = False
        self.ticker = None
        self.probe_cache = {}
        self.importable = {}  # harness -> {"ids": set of its own session ids, "more": bool, "at": wall clock}: what its last listing or scan saw (GET /v1/acp/importable)
        self.scan_started = self.clock.mono()  # the idle scan: the broker's start, ...
        self.scan_next, self.scan_last = {}, {}  # ... per harness when it is next due and when its scan last began (broker clock), ...
        self.scan_busy = False  # ... and whether one runs (never two)
        self.scan_fails = {}  # harness -> consecutive busy or failed scans (the retry wait doubles with it)
        self.test_store = test_store
        self.defs = {name: {"argv": argv, "reason": None} for name, argv in ACP_ADAPTERS.items()}
        self.real = frozenset(self.defs)  # the names whose availability is asked of the job user's PATH
        self.tools_lock, self.tools_cache = threading.Lock(), None
        self.signin_lock = threading.Lock()  # one sign-in check at a time (post_signin_check)
        self.signins = self.load_signins()  # harness -> {state, checked_at, how}: the last check of each, kept across a restart
        if test_mode and test_cmd:
            for name, variant in TEST_HARNESSES.items():
                self.defs[name] = {"argv": [*shlex.split(test_cmd), "--variant", variant], "reason": None}

    @property
    def live(self):
        """The ids that hold a slot: exactly the lifecycles that are not gone."""
        with self.lock:
            return {s.id for s in self.sessions.values() if s.lc.reserved}

    @property
    def uncontained(self):
        with self.lock:
            return {s.id for s in self.sessions.values() if s.lc.suspect} | set(self.unowned) | set(self.probe_owners)

    def attach(self, s):
        s.lc = Lifecycle(self, s)
        return s

    # --- start and stop of the broker --------------------------------------------------------------------------

    def start(self, ticker=True):
        """Load the sessions on disk (the ones that were live are now parked, docs/ACP.md section 5.5) and run the timers
        (ticker=False: the caller calls tick(), as the tests do with a fake clock)."""
        with self.lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            os.chmod(self.dir, 0o711)
            self.load_probe_owners()
            self.load_sessions()
            self.load_keys()
            self.load_unowned()
        if ticker:
            self.ticker = threading.Thread(target=self.tick_loop, daemon=True, name="acp-ticker")
            self.ticker.start()

    def shutdown(self):
        """No new adapter starts from now on; every lifecycle is asked to stop (a launch in flight is stopped when it returns) and
        the timers end; waits (bounded) until no launch, stop or retry is in flight. agentd's service stop does not call it (systemd
        stops the scopes: agentd.service ExecStopPost); the workstation launcher and the tests do."""
        with self.cond:
            self.stopping = True
            for s in list(self.sessions.values()):
                s.lc.shutdown()
            end = time.monotonic() + 15
            while not all(s.lc.quiet for s in self.sessions.values()) and time.monotonic() < end:
                self.cond.wait(0.05)
        if self.ticker:
            self.ticker.join(2)

    def tick_loop(self):
        while not self.stopping:
            time.sleep(0.1)
            try:
                self.tick()
            except Exception as error:  # the timers must keep running
                self.log(f"acp ticker: {fault(error)}")

    def adopt_record(self, s, own):
        """What the ownership record says, believed only if it is exactly v1 and explains the session's epoch; anything else is
        unknown: the lifecycle may own a scope it cannot name, and every scope of the session is asked about."""
        lc = s.lc
        if own is None or own["epoch"] < s.epoch:
            lc.may_own, lc.unknown = True, True
            return
        s.epoch = own["epoch"]  # a launch that was recorded but whose state was not saved: its epoch is never reused
        lc.may_own, lc.marker, lc.units = own["may_own"], own["marker"], list(own["units"])
        lc.unknown = own["may_own"] and not own["units"]

    def settle_work_dirs(self):
        """Work directories live in <state>/acp-work/<id> (work_dir_for). A session of the earlier layout (<id>/work) is moved there;
        a work directory whose session is gone (a crash between the two mkdirs) is removed."""
        root = work_dir_for(self.dir / ("0" * 16)).parent
        root.mkdir(parents=True, exist_ok=True)
        os.chmod(root, 0o755)
        for entry in sorted(self.dir.iterdir()):
            old = entry / "work"
            if SESSION_ID.fullmatch(entry.name) and entry.is_dir() and not entry.is_symlink() and old.is_dir() and not old.is_symlink() \
                    and not (root / entry.name).exists():
                try:
                    os.rename(old, root / entry.name)
                except OSError as error:
                    self.log(f"acp: session {entry.name}: its work directory could not be moved ({type(error).__name__})")
        for entry in sorted(root.iterdir()):
            if SESSION_ID.fullmatch(entry.name) and not (self.dir / entry.name).is_dir() and entry.name not in self.retained_ids():
                shutil.rmtree(entry, ignore_errors=True)
        pads = pad_dir_for(self.dir / ("0" * 16)).parent
        for entry in sorted(pads.iterdir()) if pads.is_dir() else []:  # a pad directory whose session is gone (a crash between the two writes)
            if SESSION_ID.fullmatch(entry.name) and not (self.dir / entry.name).is_dir() and entry.name not in self.retained_ids():
                shutil.rmtree(entry, ignore_errors=True)

    def load_sessions(self):
        self.settle_work_dirs()
        retained = self.retained_ids()
        for entry in sorted(self.dir.iterdir()) if self.dir.exists() else []:
            if not SESSION_ID.fullmatch(entry.name) or not entry.is_dir() or entry.is_symlink() or entry.name in retained:
                continue
            placeholder = False
            try:
                record = json.loads((entry / "state.json").read_text())
                s = self.attach(Session.from_record(record, entry))
                self.adopt_record(s, read_ownership(entry / OWNERSHIP))
                masked = acp_redact.redact(s.title)[:TITLE_LIMIT] if isinstance(s.title, str) else ""
                if masked != s.title:  # a title saved before titles were masked: publish and keep only the masked one (review B-06)
                    s.title = masked
                    self.save(s)
                line = s.log.last_line()
                if line:
                    last = json.loads(line)
                    s.head, s.updated = max(s.head, last["seq"]), max(s.updated, last["t"])
                first = s.log.first_line()
                if first:  # a trim that the last save of state.json did not see: the cursors before it get a gap
                    s.tail = max(s.tail, json.loads(first)["seq"])
            except (OSError, ValueError, KeyError, TypeError) as error:
                self.log(f"acp: session {entry.name} unreadable ({type(error).__name__})")
                if not self.sweep_pending:
                    continue
                # Its metadata is missing or damaged but the directory is there: whatever it owned is not known. It is kept as a
                # quarantined placeholder (its record is believed if it is valid) until its scopes are confirmed stopped.
                placeholder = True
                s = self.attach(Session(entry.name, "unknown", entry, self.clock.wall()))
                s.state, s.error = "failed", {"code": "not_stopped", "message": "the session's state could not be read"}
                self.adopt_record(s, read_ownership(entry / OWNERSHIP))
                s.lc.unknown = s.lc.unknown or not s.lc.units
            self.sessions[s.id] = s
            self.recover(s)
            if placeholder:
                self.quarantined(s, s.epoch)
            elif self.sweep_pending and (s.lc.may_own or s.lc.unknown) and s.lc.state == Lifecycle.GONE:
                s.lc.restore()  # a launch or a stop was in flight, or the record cannot be believed: quarantined until the verdict
                self.quarantined(s, s.epoch)

    def recover(self, s):
        """A session that had an adapter lost it with the restart: say so, settle what it still owed the phone (what the durable
        log already answered is not answered again), end its turn, park it."""
        if s.lost_queue:  # first of all: what the phone sent to follow a turn the restart ended is dropped, visibly (docs/ACP.md 6.4)
            self.recover_queue(s)
        if s.lost_calls and s.state in ("parked", "failed"):  # settings calls open at a save made while the adapter was being stopped
            logged = self.logged_answers(s)
            for call in s.lost_calls:
                if id_key(call["phone_id"]) not in logged[0]:
                    self.emit(s, "response", msg=self.ended_call_response(call["phone_id"]))
            s.lost_calls = []
            self.save(s)
            s.log.drop()
        if s.state == "failed" and (s.error or {}).get("code") == "not_stopped":
            s.lc.restore()  # quarantined until the startup containment result (adopt_uncontained) says it is gone
            return
        if s.state in ("parked", "failed"):
            return
        if s.turn:
            s.lc.open("prompt", id_key(s.turn["request_id"]))  # the saved turn is an open request: recovery answers it once
        logged = self.logged_answers(s)
        key = id_key(s.turn["request_id"]) if s.turn else None
        if key in logged[0] or key in logged[1]:  # the log has the prompt's answer: a turn_ended it lacks follows it directly
            self.settle_turn(s, logged)
        self.host_event(s, "host_restarted")
        for request_id in getattr(s, "lost_ids", []):
            self.host_event(s, "request_lost", request_id=request_id)
        for call in s.lost_calls:
            if id_key(call["phone_id"]) not in logged[0]:
                self.emit(s, "response", msg=self.ended_call_response(call["phone_id"]))
        s.lost_calls = []
        if s.turn:
            self.settle_turn(s, logged)
        s.state, s.parked_at, s.queue_reason = "parked", self.clock.wall(), None
        self.save(s)
        s.log.drop()

    def recover_queue(self, s):
        """The prompts that waited for a turn when the host stopped: each one that the durable log has no response for gets the
        synthesized response and `queue_dropped {why: host_restarted}`, in queue order (docs/ACP.md 6.4); one the log answered
        already (state.json is written after the log) is not answered again."""
        lost, s.lost_queue = s.lost_queue, []
        answered = self.logged_answers(s, lost)[0]
        for entry in lost:
            if id_key(entry["request_id"]) not in answered:
                self.emit(s, "response", msg=self.queue_dropped_response(entry["request_id"], "host_restarted"))
                self.host_event(s, "queue_dropped", request_id=entry["request_id"], why="host_restarted")
        self.save(s)
        if s.state in ("parked", "failed"):
            s.log.drop()

    @staticmethod
    def ended_call_response(phone_id):
        """The answer to a settings call whose adapter ended first (docs/ACP.md section 5.3 rule 3a)."""
        return {"jsonrpc": "2.0", "id": phone_id,
                "error": {"code": -32603, "message": "the adapter ended before it answered", "data": {"synthesized": True}}}

    def logged_answers(self, s, queued=()):
        """What the durable log holds after the saved turn, open calls and queued prompts began, which state.json (written after the log)
        may not know yet: ({id_key: response event}, {id_key: turn_ended event})."""
        starts = [s.turn["seq"]] if s.turn else []
        starts += [entry["seq"] for entry in queued if isinstance(entry.get("seq"), int)]
        starts += [s.rpc_ids[id_key(call["phone_id"])]["seq"] for call in s.lost_calls if id_key(call["phone_id"]) in s.rpc_ids]
        responses, ended = {}, {}
        if not starts:
            return responses, ended
        first = min(starts)
        try:
            events = s.log.read_all()
        except (OSError, ValueError):
            return responses, ended
        for event in events:
            if event["seq"] <= first:
                continue
            msg, host = event.get("msg"), event.get("event")
            if event.get("kind") == "response" and isinstance(msg, dict) and "id" in msg:
                responses.setdefault(id_key(msg["id"]), event)
            elif event.get("kind") == "host" and isinstance(host, dict) and host.get("type") == "turn_ended":
                ended.setdefault(id_key(host.get("request_id")), event)
        return responses, ended

    def settle_turn(self, s, logged):
        """The saved turn after a restart: answered in the log already (response, maybe turn_ended): only what is missing is
        recorded and last_turn comes from the log; otherwise the host ends it (host_restarted)."""
        responses, ended = logged
        turn, key = s.turn, id_key(s.turn["request_id"])
        answer, closing = responses.get(key), ended.get(key)
        if answer is None and closing is None:
            return self.end_turn(s, "host_restarted")
        msg = answer["msg"] if answer else {}
        result, error = msg.get("result"), msg.get("error")
        usage = result.get("usage") if isinstance(result, dict) else None
        if closing:
            fields = closing["event"]
            s.last_turn = {"seq": turn["seq"], "stop_reason": fields.get("stop_reason"), "started": turn["started"],
                           "ended": closing["t"], "seconds": round(max(0.0, closing["t"] - turn["started"]), 3), "usage": usage,
                           "error": fields.get("error")}
            if "asks" in fields:  # the event was written live, with the flag: last_turn says what it said
                s.last_turn["asks"], s.last_turn["asks_signals"] = fields["asks"], fields.get("asks_signals", [])
            s.lc.settle("prompt", key)
            s.turn, s.cancel = None, None
            return
        stop, text = self.recovered_end(result, error)
        self.end_turn(s, stop, text, usage, answered=True, recovered=True)

    HOST_STOPS = ("adapter_exited", "adapter_stalled", "host_restarted")

    @classmethod
    def recovered_end(cls, result, error):
        """(stop_reason, error) of a turn that only its logged response says how it ended. The adapter's answer has `stopReason`;
        the host's own synthesized answer carries the stop reason in error.data (docs/ACP.md section 5.3 rule 3a)."""
        if isinstance(result, dict) and isinstance(result.get("stopReason"), str):
            return result["stopReason"], None
        if not isinstance(error, dict):
            return "error", None
        data = error["data"] if isinstance(error.get("data"), dict) else {}
        stop = data["stop_reason"] if data.get("synthesized") and isinstance(data.get("stop_reason"), str) else "error"
        if stop in cls.HOST_STOPS:
            return stop, None  # the host ended it: turn_ended carries no error object
        code = "config_failed" if data.get("config_failed") else (data.get("code") or error.get("code"))
        return stop, {"code": code, "message": str(error.get("message", ""))[:200]}

    def load_keys(self):
        now = self.clock.wall()
        for session_id, s in self.sessions.items():
            try:
                entry = json.loads((s.dir / "idempotency").read_text())
                key, sha, created = entry["key"], entry["sha256"], float(entry["created"])
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if isinstance(key, str) and KEY_TEXT.fullmatch(key) and isinstance(sha, str) and now - created < KEY_SECONDS:
                self.keys[key] = {"sha256": sha, "id": session_id, "created": created, "pending": False}

    # --- persistence and the event log -------------------------------------------------------------------------

    def save(self, s):
        if s.lc.deleting:  # the files of a session that is being deleted are not written again
            return
        atomic_write(s.dir / "state.json", dump(s.state_record()).encode("utf-8", "replace"))

    def emit(self, s, kind, **fields):
        """Append one event; returns it. The caller holds the lock."""
        seq = s.head + 1
        event = {"seq": seq, "t": self.clock.wall(), "epoch": s.epoch, "kind": kind, **fields}
        msg = event.get("msg")
        if kind == "update":
            set_meta(msg["params"]["update"], "phoneagent/seq", seq)
        s.log.append(encode_event(event), seq)
        s.head, s.updated = seq, event["t"]
        s.transcript_cache = None
        self.cond.notify_all()
        if s.log.size > self.limits.log_bytes:
            self.trim(s)
        return event

    def host_event(self, s, type_, **fields):
        return self.emit(s, "host", event={"type": type_, **fields})

    def trim(self, s):
        """The log is over its cap: rewrite its oldest part in transcript form, then drop the oldest whole turns. The current turn
        stays whole up to twice the cap; beyond that it is cut from its start, the newest event always staying (docs/ACP.md
        section 5.5 and 17, as the app's AcpLog.enforceCap). `tail` moves to the first event that is still in live form: a
        client behind it gets a gap and reads the transcript."""
        cap = self.limits.log_bytes
        if s.log.size < s.trim_blocked:
            return
        events = s.log.read_all()
        current = max((i for i, event in enumerate(events) if starts_turn(event)), default=0)  # before the first prompt: all current
        old, keep = events[:current], events[current:]
        compacted = compact_events(old) if any(event["seq"] >= s.tail for event in old) else old
        turns, group = [], []
        for event in compacted:
            if starts_turn(event) and group:
                turns.append(group)
                group = []
            group.append(event)
        turns.append(group)
        lines = [[encode_event(event) for event in group] for group in turns if group]
        size = sum(len(line) + 1 for group in lines for line in group) + sum(len(encode_event(e)) + 1 for e in keep)
        while size > cap and lines:
            size -= sum(len(line) + 1 for line in lines.pop(0))
        cut = False
        while size > 2 * cap and len(keep) > 1:  # one turn far over the cap: the oldest events of it go
            size -= len(encode_event(keep.pop(0))) + 1
            cut = True
        if (not old and not cut) or not keep:
            s.trim_blocked = s.log.size + cap // 4
            return
        s.log.rewrite([line for group in lines for line in group] + [encode_event(event) for event in keep])
        s.tail = max(s.tail, keep[0]["seq"])
        s.trim_blocked = s.log.size + cap // 4 if s.log.size > cap else 0

    # --- idempotency keys (the job rules) ----------------------------------------------------------------------

    def claim_key(self, key):
        """None: the key was free and is now reserved for the caller, who must release_key() it unless a session recorded
        it. Otherwise a copy of what is known: pending, or the session it made."""
        with self.lock:
            now = self.clock.wall()
            for old in [k for k, v in self.keys.items() if not v["pending"] and now - v["created"] >= KEY_SECONDS]:
                del self.keys[old]
            if key in self.keys:
                return dict(self.keys[key])
            self.keys[key] = {"sha256": None, "id": None, "created": now, "pending": True}
            return None

    def release_key(self, key):
        with self.lock:
            if key in self.keys and self.keys[key]["pending"]:
                del self.keys[key]

    # --- timers --------------------------------------------------------------------------------------------------

    def tick(self):
        """Run what is due: idle park, pending expiry, cancel grace, stall, start timeout (docs/ACP.md section 9.5)."""
        with self.lock:
            now = self.clock.mono()
            limits = self.limits
            for s in list(self.sessions.values()):
                if s.lc.deleting:
                    continue
                s.lc.tick(now)
                for request_id, entry in list(s.pending.items()):
                    if now >= entry["expires_mono"]:
                        self.expire(s, request_id)
                if s.state == "starting" and now - s.starting_since >= limits.start_timeout + 5:
                    s.lc.fail_start(s.lc.epoch, "adapter_start_timeout", "the adapter did not finish starting in time")
                elif s.cancel and s.turn and now - s.cancel["since"] >= limits.cancel_grace:
                    self.force(s)
                elif (s.state == "running" and s.turn and s.turn.get("forwarded") and not s.pending and not s.cancel
                      and now - s.last_output >= limits.stall):
                    self.host_event(s, "stalled")
                    self.send_cancel(s, "adapter_stalled")
                elif s.state == "idle" and not s.pending and s.lc.state == Lifecycle.LIVE \
                        and now - s.idle_since >= limits.idle_park:
                    self.park(s, "idle")
            for unit, owner in list(self.probe_owners.items()):  # a probe scope not yet confirmed stopped: one more try a minute
                if not owner["busy"] and owner["tries"] < STUCK_TRIES and now >= owner["retry_at"]:
                    owner["busy"], owner["tries"] = True, owner["tries"] + 1
                    threading.Thread(target=self.probe_retry, args=(unit,), daemon=True, name="acp-probe-retry").start()
            for session_id, owner in list(self.unowned.items()):  # a scope no session explains: the same
                if not owner["busy"] and owner["tries"] < STUCK_TRIES and now >= owner["retry_at"]:
                    owner["busy"], owner["tries"] = True, owner["tries"] + 1
                    threading.Thread(target=self.unowned_retry, args=(session_id,), daemon=True, name="acp-unowned-retry").start()
            cutoff = self.clock.wall() - KEY_SECONDS
            for s in self.sessions.values():
                for memory in (s.rpc_ids,):
                    for key in [k for k, v in memory.items() if v["t"] < cutoff]:
                        del memory[key]
            for key in [k for k, v in self.keys.items() if not v["pending"] and v["created"] < cutoff]:
                del self.keys[key]
            self.scan_pass(now)

    # --- harnesses -------------------------------------------------------------------------------------------------

    def agent_path(self):
        _, _, home = self.host.user_ids()
        return [f"{home}/.local/bin", "/usr/local/bin", "/usr/bin", "/bin"]

    def tools(self, refresh=False):
        """What the job user has: {"paths": {command: absolute path}, "node": "22.1.0" or None, "versions": {command: text}}.
        Asked of the job user's own PATH through a scope, at most every TOOLS_SECONDS (or on ?refresh=1), never per request."""
        with self.tools_lock:
            cached = self.tools_cache
            if cached and not refresh and self.clock.mono() - cached["at"] < TOOLS_SECONDS:
                return cached
            commands = set()
            for name in self.real:
                argv, need = self.defs[name]["argv"], ACP_NEEDS.get(name, {})
                commands.update(c for c in (argv[0] if argv else None, need.get("harness")) if c)
            found = {"at": self.clock.mono(), "paths": {}, "node": None, "versions": {}, "missing": {}}
            _, _, home = self.host.user_ids()
            env = {"PATH": ":".join(self.agent_path()), "HOME": home, "LANG": "C.UTF-8"}
            unit, path = f"agentd-acp-probe-{secrets.token_hex(6)}.scope", None
            try:
                path = self.probe_record(unit)  # write-ahead: the scope is on disk before it is launched
                code, out, contained = self.launcher.run_script(TOOL_SCRIPT, sorted(commands), env, unit=unit)
            except (OSError, AttributeError) as error:
                self.log(f"acp tools probe: {fault(error)}")
                code, out, contained = None, "", path is None  # no record: nothing was launched; a record: not known, so kept and retried
            if path is not None:
                self.probe_unit_done(unit, path, contained)
            for line in out.splitlines():
                parts = line.split("\t")
                if parts[0] == "path" and len(parts) == 3:
                    found["paths"][parts[1]] = parts[2]
                elif parts[0] == "node" and len(parts) == 2:
                    found["node"] = parts[1].lstrip("v")
                elif parts[0] == "version" and len(parts) == 3:
                    found["versions"][parts[1]] = acp_redact.redact(parts[2])[:60]
                elif parts[0] == "missing" and len(parts) == 3:  # the command lacks the subcommand the harness is started with
                    found["missing"][parts[1]] = parts[2]
            if code is None and cached:  # the probe itself failed: keep the last answer rather than hide every harness
                cached["at"] = self.clock.mono()
                return cached
            self.tools_cache = found
            return found

    def resolve(self, name, refresh=False):
        """(argv with an absolute command or None, reason or None). A real harness is available only if its adapter, its own
        command and the Node it needs are all there for the job user."""
        definition = self.defs.get(name)
        if definition is None:
            return None, "unknown harness"
        if definition["argv"] is None:
            return None, definition["reason"]
        if name not in self.real:  # a test harness: the command the test server was given
            found = find_executable(definition["argv"][0], self.agent_path())
            return ([found, *definition["argv"][1:]], None) if found else (None, f"{definition['argv'][0]} was not found")
        tools, need = self.tools(refresh), ACP_NEEDS.get(name, {})
        adapter = tools["paths"].get(definition["argv"][0])
        if adapter is None:
            return None, f"{definition['argv'][0]} is not installed for the agent user"
        if need.get("harness") and need["harness"] not in tools["paths"]:
            return None, f"{need['harness']} is not installed for the agent user"
        if len(definition["argv"]) > 1 and tools["missing"].get(adapter) == definition["argv"][1]:  # its ACP subcommand is not there
            return None, need.get("missing_reason") or f"{definition['argv'][0]} has no {definition['argv'][1]} subcommand"
        wanted = need.get("node")
        if wanted:
            if tools["node"] is None:
                return None, f"needs Node {wanted} or newer: Node is not installed for the agent user"
            digits = re.match(r"\d+", tools["node"])
            major = int(digits.group(0)) if digits else 0
            if major < wanted:
                return None, f"needs Node {wanted} or newer: found {major}"
        return [adapter, *definition["argv"][1:]], None

    def available_names(self):
        return [name for name in self.defs if self.resolve(name)[0]]

    def adapter_version(self, argv):
        """The installed adapter's version: package.json above its real path (a Node adapter), else its --version line."""
        tools = self.tools()
        for command, text in tools["versions"].items():
            if tools["paths"].get(command) == argv[0]:
                return text
        directory = os.path.dirname(os.path.realpath(argv[0]))
        for _ in range(5):
            try:
                with open(os.path.join(directory, "package.json")) as handle:
                    package = json.load(handle)
                if isinstance(package, dict) and isinstance(package.get("version"), str):
                    return package["version"][:40]
            except (OSError, ValueError):
                pass
            directory = os.path.dirname(directory)
        return None

    def agent_env(self, session_id, name=None):
        env = {"PATH": ":".join(self.agent_path()), "BROWSER": "/bin/true", "AGENT_BROWSER_CDP": "http://127.0.0.1:9222"}
        need = ACP_NEEDS.get(name, {}) if name in self.real else {}
        if need.get("env"):
            harness = self.tools()["paths"].get(need.get("harness") or "", "")
            env.update({k: v.replace("{harness}", harness) for k, v in need["env"].items()})
        if session_id:
            env["PHONEAGENT_SESSION"] = session_id
        if self.test_store:
            env["FAKE_ACP_STORE"] = str(self.test_store)
        return env

    def harnesses(self, refresh=False):
        entries = []
        probes = {}
        if refresh:
            self.tools(True)
        for name in self.defs:
            argv, reason = self.resolve(name)
            if argv:
                fingerprint = self.fingerprint(argv)
                cached = self.probe_cache.get(name)
                if refresh or not cached or cached["fingerprint"] != fingerprint:
                    probes[name] = (argv, fingerprint)
        threads = [threading.Thread(target=self.probe, args=(name, *item), daemon=True) for name, item in probes.items()]
        for thread in threads:
            thread.start()
        give_up = time.monotonic() + 30
        for thread in threads:
            thread.join(max(0.0, give_up - time.monotonic()))
        for name in self.defs:
            argv, reason = self.resolve(name)
            entry = {"name": name, "available": bool(argv), "adapter": None, "signed_in": self.signed_in_of(name),
                     "signed_in_checked_at": (self.signins.get(name) or {}).get("checked_at"),
                     "signed_in_checked_ago": self.checked_ago(name),
                     "recommended_config": dict(self.recommended.get(name, {})), **protection(name)}
            info = self.probe_cache.get(name, {}).get("info") if argv else None
            if argv and info is None:
                entry.update(available=False, reason="the adapter did not answer initialize")
            elif not argv:
                entry["reason"] = reason
            else:
                version = (self.adapter_version(argv) if name in self.real else None) or info["version"]
                caps = info.get("agent_capabilities")
                can_import, can_fork, limit_note = can_import_fork(name, caps, "fork" in self.limits.unstable, self.cwd_bound)
                entry["adapter"] = {"name": info["name"], "version": version, "deletes_harness_copy": deletes_harness_copy(name, caps),
                                    "can_import": can_import, "can_fork": can_fork, "limit_note": limit_note}
                entry.update({k: info[k] for k in ("protocol_version", "agent_capabilities", "auth_methods") if k in info})
                if "fork" in self.limits.unstable and advertises(info.get("agent_capabilities"), "fork"):
                    entry["fork"] = True  # docs/ACP.md 6.8: the flag is on and this adapter can fork
            entries.append(entry)
        return {"backend": "vm", "limits": self.limits.as_dict(), "harnesses": entries}

    def fingerprint(self, argv):
        try:
            info = os.stat(argv[0])
            return [argv[0], info.st_mtime_ns, info.st_size, argv[1:]]
        except OSError:
            return [argv[0], None, None, argv[1:]]

    def probe(self, name, argv, fingerprint):
        """Start the adapter, send only initialize, stop it: what it can do, without a model call. The probe's scope is written
        to probe-owners/ before it is launched and removed only when its stop is confirmed."""
        slot = self.probe_slots.setdefault(name, ProbeSlot(self.lock))
        gen = slot.begin()
        began = time.monotonic()
        done = self.one_shot(name, argv, expired=lambda: time.monotonic() - began >= ONE_SHOT_INIT_SECONDS)
        info = None
        if done.init and isinstance(done.init.get("result"), dict):
            result = done.init["result"]
            agent = result.get("agentInfo") if isinstance(result.get("agentInfo"), dict) else {}
            info = {"name": str(agent.get("name") or name), "version": agent.get("version"),
                    "protocol_version": result.get("protocolVersion"),
                    "agent_capabilities": sanitize(result.get("agentCapabilities") or {}, [0]),
                    "auth_methods": sanitize(result.get("authMethods") or [], [0])}
        self.probe_finished(name, gen, fingerprint, info, done.unit, done.path, done.contained)

    # --- the one-shot adapter operation (docs/ACP.md 6.6): the machinery of the probe, with requests after initialize -----

    def one_shot(self, name, argv, steps=(), capture=False, expired=lambda: False, cwd=None, work=False):
        """Start the adapter in a scope of its own (the probe's: write-ahead record in probe-owners/, no slot, no session), send
        `initialize`, then each of `steps` ((method, params), each one awaiting its response; the first one that has no result stops
        the rest), and stop it, confirming the scope. `steps` may be a function `steps(initialize result, ask)` that returns the list (it
        is called only after a good answer: the methods an operation uses depend on what the adapter advertises; `ask(method, params)`
        sends one more request at once and gives its response frame, or None). `capture`: the
        session/update notifications it sends are kept in `updates`. `cwd`: the adapter's working directory (default: agentd's own
        ACP directory). `work`: the steps bear work (an import's load, a fork's revival): the LAN guard rule is checked before the adapter is
        started and before each step, and nothing more is sent once it forbids. `expired()` ends every wait. Blocking: never call under the lock. The caller settles the probe record
        (probe_unit_done)."""
        done = OneShot()
        done.unit = unit = f"agentd-acp-probe-{secrets.token_hex(6)}.scope"
        if work and self.guard_problem():
            return done  # nothing was launched
        try:
            done.path = self.probe_record(unit)
            spec = Spec(None, 0, argv, str(cwd or self.dir), unit, self.agent_env(None, name))
            proc = self.launcher.start(spec)
        except OSError as error:
            self.log(f"acp one-shot {name}: {fault(error)}")
            return done  # nothing was launched
        done.started = True
        waiting, ended, ids = {}, threading.Event(), itertools.count(1)
        outbox, closing = queue.Queue(), threading.Event()
        backlog = [0, 0]  # frames and bytes queued for the writer thread, under backlog_lock
        backlog_lock = threading.Lock()

        def send(frame):
            """Queue one frame for the writer thread: nothing here waits on the pipe, so a stalled adapter cannot hold up a deadline or the
            stop. The queue is bounded (the same frame and byte caps as a session's); an adapter that does not read and makes more of our
            frames pile up than that is stopped."""
            data = (dump(frame) + "\n").encode("utf-8", "replace")
            with backlog_lock:
                if backlog[0] + 1 > QUEUE_FRAMES or backlog[1] + len(data) > QUEUE_BYTES:
                    overflow = True
                else:
                    overflow = False
                    backlog[0] += 1
                    backlog[1] += len(data)
            if overflow:
                ended.set()
                proc.terminate()
                raise OSError("the adapter does not read its input")
            outbox.put(data)

        def write_out():
            while not closing.is_set():
                try:
                    data = outbox.get(timeout=0.05)
                except queue.Empty:
                    continue
                try:
                    proc.write(data)
                except (OSError, ValueError):
                    ended.set()
                    return
                finally:
                    with backlog_lock:
                        backlog[0] -= 1
                        backlog[1] -= len(data)

        def read():
            try:
                while True:
                    line = proc.readline(self.limits.max_frame_bytes + 2)
                    if not line:
                        return
                    try:
                        frame = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(frame, dict):
                        continue
                    method = frame.get("method")
                    if isinstance(method, str) and "id" in frame:  # the adapter asks its client for something: nothing is offered
                        done.note_request(frame)
                        try:
                            send({"jsonrpc": "2.0", "id": frame["id"], "error": {"code": -32601, "message": "method not supported by this client"}})
                        except (OSError, ValueError):
                            pass
                    elif method == "session/update":
                        if capture:
                            done.captured += len(line)
                            if done.captured > IMPORT_CAPTURE_BYTES:  # the replay is too large to hold: nothing of it is kept, the adapter is stopped
                                done.updates.clear()
                                done.overflow = True
                                ended.set()
                                return
                            done.updates.append(frame)
                    elif method is None and type(frame.get("id")) is int and frame["id"] in waiting and ("result" in frame or "error" in frame):
                        waiting[frame["id"]]["frame"] = frame
                        waiting[frame["id"]]["event"].set()
            except (OSError, ValueError):
                pass
            finally:
                ended.set()

        def drain():
            try:
                while proc.read_stderr(65536):
                    pass
            except (OSError, ValueError):
                pass

        def ask(method, params):
            call_id = next(ids)
            entry = waiting[call_id] = {"event": threading.Event(), "frame": None}
            began = time.monotonic()
            try:
                send({"jsonrpc": "2.0", "id": call_id, "method": method, "params": params})
            except (OSError, ValueError):
                return None
            while not entry["event"].wait(0.05):
                # the operation's own deadline, and a deadline of this module's own for an adapter whose stdin does not drain
                with backlog_lock:
                    stuck = backlog[0] > 0 and time.monotonic() - began >= ONE_SHOT_WRITE_SECONDS
                if ended.is_set() or expired() or stuck:
                    break
            return entry["frame"]

        threading.Thread(target=read, daemon=True).start()
        threading.Thread(target=drain, daemon=True).start()
        threading.Thread(target=write_out, daemon=True).start()
        try:
            done.init = ask("initialize", {"protocolVersion": PROTOCOL_VERSION,
                                           "clientCapabilities": self.client_capabilities(self.default_features()),
                                           "clientInfo": {"name": "phoneagent-broker", "version": BROKER_VERSION}})
            proceed = isinstance(done.init, dict) and isinstance(done.init.get("result"), dict)
            todo = (steps(done.init["result"], ask) if proceed else []) if callable(steps) else steps
            for method, params in todo:
                proceed = proceed and not (work and self.guard_problem())
                frame = ask(method, params) if proceed else None
                done.answers.append(frame)
                proceed = proceed and isinstance(frame, dict) and isinstance(frame.get("result"), dict)
        finally:
            closing.set()
            done.contained = self.stop_proc(proc)
        return done

    def acquire_op(self, until, kind="delete"):
        """The one-shot operation slot of this backend (one at a time): waits until `until` (the broker clock) for it. "ok" (the slot
        is held now; release_op), "busy" (not had before then, or shutdown began) or "conflict" (`kind` is a listing, an import or
        a fork and another one of those runs: they never wait for each other, the route answers 409)."""
        with self.cond:
            while self.op_active and not self.stopping and self.clock.mono() < until:
                if kind in EXCLUSIVE_OPS and self.op_kind in EXCLUSIVE_OPS:
                    return "conflict"
                self.cond.wait(0.05)
            if self.op_active or self.stopping:
                return "busy"
            self.op_active, self.op_kind = True, kind
            return "ok"

    def release_op(self):
        with self.cond:
            self.op_active, self.op_kind = False, None
            self.cond.notify_all()

    def run_op(self, name, argv, steps, until, capture=False):
        """One one-shot operation (a delete), alone on this backend, with every wait ending at `until` (broker clock). None: the
        operation slot could not be had before then. Otherwise the OneShot, its probe record settled (the scope is retried until
        confirmed)."""
        if self.acquire_op(until) != "ok":
            return None
        try:
            done = self.one_shot(name, argv, steps, capture, expired=lambda: self.clock.mono() >= until)
        finally:
            self.release_op()
        self.probe_unit_done(done.unit, done.path, done.contained)
        return done

    def api_op(self, kind, name, argv, steps, capture=False, prepare=None, window=1):
        """The one-shot operation of a listing, an import or a fork (docs/ACP.md 6.7 and 6.8): another listing, import or fork that
        runs is `409 busy` at once; a delete in front of it is waited for inside `limits.harness_op_wait`, then `503 busy` with
        retry_after. `prepare()` runs once the slot is had and returns the adapter's working directory (the import's new work
        directory is made there). Every wait of the operation itself ends `window` times harness_op_wait after the slot was had.
        Returns the OneShot, its probe record settled."""
        wait = self.limits.harness_op_wait
        if kind in WORK_OPS:  # a load or a revival can rerun an interrupted tool (docs/ACP.md 9.3): the fail-closed guard rule applies
            refused = self.guard_problem()
            if refused:
                raise refused
        got = self.acquire_op(self.clock.mono() + wait, kind)
        if got != "ok":
            self.refuse_while_stopping()
            if got == "conflict":
                raise ApiError(409, "busy", "another adapter operation (listing, import or fork) is running; try again")
            raise ApiError(503, "busy", "the device is busy with another adapter operation; try again", retry_after=2)
        try:
            cwd = prepare() if prepare else None
            until = self.clock.mono() + wait * window
            done = self.one_shot(name, argv, steps, capture, expired=lambda: self.clock.mono() >= until, cwd=cwd,
                                 work=kind in WORK_OPS)
        finally:
            self.release_op()
        self.probe_unit_done(done.unit, done.path, done.contained)
        return done

    def probe_record(self, unit):
        """Write-ahead: the probe's scope is on disk (probe-owners/<id>.json, as a session's ownership.json) before it is launched."""
        path = self.dir / "probe-owners" / (unit[len("agentd-acp-probe-"):-len(".scope")] + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, dump(ownership_record(True, 0, False, unit)).encode())
        return path

    def probe_finished(self, name, token, fingerprint, info, unit, path, contained):
        """The one entry of a probe's result. The probe's own record is cleared only once its scope is confirmed stopped (the
        record first, then the owner), else the scope is retried; the answer replaces the cached one only through the harness's
        slot fence: if a newer probe began since, it is dropped."""
        self.probe_unit_done(unit, path, contained)
        slot = self.probe_slots.get(name)
        if slot is not None:
            slot.completion(token, lambda: self.probe_cache.__setitem__(name, {"fingerprint": fingerprint, "info": info}))

    def probe_unit_done(self, unit, path, contained):
        with self.lock:
            if not (contained and self.forget_probe(unit, path)):
                self.probe_owners[unit] = {"path": path, "retry_at": self.clock.mono() + STUCK_RETRY_SECONDS, "tries": 0, "busy": False}

    def forget_probe(self, unit, path):
        """The retained directories go first (the scope is confirmed stopped), then the probe's record, then the owner is forgotten.
        False: the record is still there and the owner stays."""
        owner = self.probe_owners.get(unit)
        for directory in owner.get("retain", ()) if owner else ():
            shutil.rmtree(directory, ignore_errors=True)
        try:
            if path is not None:
                pathlib.Path(path).unlink(missing_ok=True)
        except OSError as error:
            self.log(f"acp: probe record {unit}: {fault(error)}")
            return False
        self.probe_owners.pop(unit, None)
        return True

    def probe_retry(self, unit):
        try:
            confirmed = bool(self.host.stop_scope(unit))
        except Exception as error:
            self.log(f"acp: probe scope {unit}: {fault(error)}")
            confirmed = False
        with self.lock:
            owner = self.probe_owners.get(unit)
            if owner is None:
                return
            owner["busy"] = False
            if not (confirmed and self.forget_probe(unit, owner["path"])):
                owner["retry_at"] = self.clock.mono() + STUCK_RETRY_SECONDS

    def load_probe_owners(self):
        """Probes that were running when the last agentd ended: each is a scope to confirm stopped (the timer asks at once). The
        directories a record retains (retain_dirs) are kept with it."""
        for path in sorted((self.dir / "probe-owners").glob("*.json")) if (self.dir / "probe-owners").is_dir() else []:
            retain = []
            try:
                record = json.loads(path.read_text())
                marker = record.get("marker")
                listed = record.get("retain")
                retain = [d for i in listed if isinstance(i, str) and SESSION_ID.fullmatch(i)
                          for d in (self.dir / i, work_dir_for(self.dir / i), pad_dir_for(self.dir / i))] if isinstance(listed, list) else []
            except (OSError, ValueError, AttributeError):
                marker = None
            unit = marker if isinstance(marker, str) and marker.endswith(".scope") else f"agentd-acp-probe-{path.stem}.scope"
            self.probe_owners[unit] = {"path": path, "retry_at": self.clock.mono(), "tries": 0, "busy": False, "retain": retain}

    def retained_ids(self):
        """Session ids whose directories an unconfirmed one-shot still holds."""
        with self.lock:
            return {p.name for owner in self.probe_owners.values() for p in owner.get("retain", ())}

    def retain_dirs(self, unit, path, dirs):
        """Write the directories into the probe's record (the scope's write-ahead record) and its owner: they go only after a stop is
        confirmed (forget_probe), and a restart finds them there."""
        with self.lock:
            owner = self.probe_owners.get(unit)
            if owner is None:
                owner = self.probe_owners[unit] = {"path": path, "retry_at": self.clock.mono() + STUCK_RETRY_SECONDS, "tries": 0, "busy": False}
            owner["retain"] = [pathlib.Path(d) for d in dirs]
            try:
                if path is not None:  # session ids, not paths: the record is read by whichever state directory holds it
                    atomic_write(path, dump(dict(ownership_record(True, 0, False, unit), retain=sorted({pathlib.Path(d).name for d in dirs}))).encode())
            except OSError as error:
                self.log(f"acp: probe record {unit}: {fault(error)}")

    def stop_proc(self, proc):
        """The signal first, then the wait and the pipes: closing a pipe a thread is blocked in would delay the signal. True once
        the scope is confirmed stopped."""
        proc.terminate()
        if proc.wait(self.limits.term_grace) is None:
            proc.kill()
            proc.wait(5)
        contained = bool(proc.stop())
        proc.close()
        return contained

    @staticmethod
    def default_features():
        return {"elicitation_form": True, "elicitation_url": True, "boolean_options": True}

    @staticmethod
    def client_capabilities(features):
        """What the broker advertises to every adapter (docs/ACP.md section 6.2): no fs, no terminal."""
        session = {"notices": {}, "compaction": {}}
        if features.get("boolean_options"):
            session["configOptions"] = {"boolean": {}}
        caps = {"terminal": False, "auth": {"terminal": False}, "session": session}
        elicitation = {mode: {} for mode in ("form", "url") if features.get(f"elicitation_{mode}")}
        if elicitation:
            caps["elicitation"] = elicitation
        return caps

    def health(self):
        """The `acp` object of /v1/health. `live` is the busiest live session (the contract has one device); `live_sessions`
        lists them all, since Linux mode runs up to AGENTD_ACP_MAX_LIVE adapters."""
        available = self.available_names()  # may ask the job user's PATH: not under the lock
        with self.lock:
            live = [{"session": session_id, "state": self.sessions[session_id].state}
                    for session_id in sorted(self.live) if session_id in self.sessions]
            rank = {"requires_action": 0, "running": 1, "starting": 2, "idle": 3}
            return {"enabled": True, "harnesses": available, "live": min(live, key=lambda e: rank.get(e["state"], 9), default=None),
                    "live_sessions": live, "sessions": len(self.sessions), "limits": self.limits.as_dict(),
                    "uncontained": sorted(self.uncontained)}

    # --- HTTP entry --------------------------------------------------------------------------------------------

    def dispatch(self, method, path, query, body, known=None, key=None, digest=None):
        """Route one request below /v1/acp. Returns a Reply or raises ApiError. `known` is claim_key()'s answer."""
        try:
            return self.route(method, path, query, body, known, key, digest)
        except ApiError:
            raise
        except Exception as error:  # a broker fault: never the adapter's text
            self.log(f"acp: {method} {path}: {fault(error)}")
            raise ApiError(500, "internal", "internal error") from None

    def route(self, method, path, query, body, known, key, digest):
        query = {k: v[0] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
        if path == "/v1/acp/signins/check" and method == "POST":
            return self.post_signin_check(body)
        if path == "/v1/acp/harnesses" and method == "GET":
            return Reply(200, self.harnesses(query.get("refresh") == "1"))
        if path == "/v1/acp/harness-sessions" and method == "GET":
            return Reply(200, self.get_harness_sessions(query))
        if path == "/v1/acp/importable" and method == "GET":
            return Reply(200, self.get_importable())
        if path == "/v1/acp/sessions/import" and method == "POST":
            return self.post_import(body)
        if path == "/v1/acp/sessions":
            if method == "GET":
                return Reply(200, self.list_sessions(query))
            if method == "POST":
                return self.create(body, known, key, digest)
        found = re.fullmatch(r"/v1/acp/sessions/([0-9a-f]{16})(?:/([a-z]+))?", path)
        if found:
            session_id, action = found.groups()
            if action is None and method == "GET":
                return Reply(200, self.snapshot_of(session_id))
            if method == "GET" and action in ("events", "transcript", "files"):
                return getattr(self, "get_" + action)(session_id, query)
            if method == "POST" and (action in ("attach", "rpc", "close", "delete", "files") or (action == "fork" and "fork" in self.limits.unstable)):
                return getattr(self, "post_" + action)(session_id, query, body)
        raise ApiError(404, "not_found", "not found")

    def session(self, session_id):
        s = self.sessions.get(session_id)
        if s is None or s.lc.deleting:
            raise ApiError(404, "not_found", "no such session")
        return s

    # --- create, list, snapshot --------------------------------------------------------------------------------

    def create(self, body, known, key, digest):
        if known is not None:
            if known["pending"]:
                raise ApiError(409, "idempotency_pending", "the first request with this key is still being handled; ask again")
            if known["sha256"] != digest:
                raise ApiError(422, "key_reused", "that Idempotency-Key was used for a different request")
            return Reply(200, {"id": known["id"], "replayed": True})
        if not isinstance(body, dict):
            raise ApiError(400, "bad_request", "the body must be a JSON object")
        refused = self.guard_problem()
        if refused:
            raise refused
        harness = body.get("harness")
        if not isinstance(harness, str) or harness not in self.defs:
            raise unknown_harness(harness)
        argv, reason = self.resolve(harness)
        if not argv:
            raise ApiError(400, "unknown_harness", f"harness {harness} is not available: {reason}")
        title = self.title_of(body)
        config = body.get("config") or {}
        if not isinstance(config, dict) or not all(isinstance(k, str) and isinstance(v, (str, bool)) for k, v in config.items()):
            raise ApiError(400, "bad_request", "config: a map of option id to string or boolean")
        config = {**self.recommended.get(harness, {}), **config}  # explicit values win; `config: {}` still gets the defaults
        features = dict(self.default_features())
        given = body.get("features")
        if given is not None:
            if not isinstance(given, dict) or not all(k in features and isinstance(v, bool) for k, v in given.items()):
                raise ApiError(400, "bad_request", "features: elicitation_form, elicitation_url and boolean_options, booleans")
            features.update(given)
        files = body.get("files") or {}
        if not isinstance(files, dict):
            raise ApiError(400, "bad_request", "files: a map of name to base64")
        decoded = {}
        for name, data in files.items():
            if not isinstance(name, str) or not isinstance(data, str):
                raise ApiError(400, "bad_request", "files: a map of name to base64")
            try:
                decoded[name] = base64.b64decode(data, validate=True)
            except ValueError:
                raise ApiError(400, "bad_request", f"files: {name} is not base64") from None
        pad = None
        if harness in PAD_HARNESSES:  # the preferences file goes to the pad directory, not the task folder, whatever way its name is spelled
            named = [k for k in decoded if relative_name(k) == PAD_FILE]
            if len(named) > 1:
                raise ApiError(400, "bad_request", "files: AGENTS.md is given more than once")
            if named:
                pad = decoded.pop(named[0])
        with self.lock:
            self.refuse_while_stopping()
            if len(self.sessions) >= self.limits.max_sessions:
                raise ApiError(409, "too_many_sessions", "too many sessions; delete one first")
            session_id = secrets.token_hex(8)
            s = self.attach(Session(session_id, harness, self.dir / session_id, self.clock.wall()))
            s.title, s.features, s.config, s.config_values = title, features, config, dict(config)
            try:  # nothing runs yet: a failure here removes everything
                self.make_directories(s, decoded, pad)
                if key:
                    self.record_key(s, key, digest)
                s.last_active = self.clock.mono()
                self.sessions[session_id] = s
                self.host_event(s, "session_created")
                s.lc.record(may_own=False, units=[], strict=True)  # explicitly nothing owned yet: a missing record is not that
                self.save(s)  # durable before the session is admitted
            except BaseException:
                self.sessions.pop(session_id, None)
                shutil.rmtree(s.dir, ignore_errors=True)
                shutil.rmtree(s.work, ignore_errors=True)
                shutil.rmtree(s.pad, ignore_errors=True)
                if key:
                    self.keys.pop(key, None)
                raise
            try:
                self.waiting.append(s)
                s.queue_reason = "device_busy"
                self.schedule()
                if s.state == "queued":
                    self.host_event(s, "queued", reason="device_busy")
                self.save(s)
            except BaseException:  # a launch may be running: the session goes through its lifecycle's stop, never under it
                self.leave_queue(s)
                if key:
                    self.keys.pop(key, None)
                threading.Thread(target=self.remove_when_gone, args=(s,), daemon=True, name=f"acp-abandon-{s.id}").start()
                raise
            return Reply(201, {"id": session_id, "state": s.state})

    def refuse_while_stopping(self):
        """Once shutdown began no request is recorded: it could not be answered by a drain that has already run."""
        if self.stopping:
            raise ApiError(503, "shutting_down", "agentd is shutting down; try again when it is back")

    def remove_when_gone(self, s):
        """Remove a session that was abandoned after admission: only once its lifecycle is gone (a quarantine keeps it)."""
        if s.lc.delete():
            self.remove_session(s)

    def remove_session(self, s):
        """The lifecycle of `s` is gone and hidden: the session, its keys and its files go."""
        with self.cond:
            self.sessions.pop(s.id, None)
            for key in [k for k, v in self.keys.items() if v["id"] == s.id]:
                del self.keys[key]
            s.log.close()
            self.cond.notify_all()
            self.schedule()
        shutil.rmtree(s.dir, ignore_errors=True)
        shutil.rmtree(s.work, ignore_errors=True)
        shutil.rmtree(s.pad, ignore_errors=True)

    def make_directories(self, s, files, pad=None):
        s.dir.mkdir(mode=0o711)
        os.chmod(s.dir, 0o711)
        s.work.parent.mkdir(mode=0o755, exist_ok=True)
        os.chmod(s.work.parent, 0o755)
        s.work.mkdir(mode=0o700)  # root-owned and closed to the user until every file is written and owned
        os.chmod(s.work, 0o700)
        base = s.work.resolve()
        for name, data in files.items():
            target = (s.work / name).resolve()  # only agentd has written under work/ so far
            if not str(target).startswith(str(base) + os.sep):
                raise ApiError(400, "bad_request", f"bad file name {name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
        uid, gid, _ = self.host.user_ids()
        chown_tree_bottom_up(s.work, uid, gid, 0o755)
        if pad is not None:  # written before the adapter starts (schedule() comes later); never chowned: root-owned, the job user can only read it
            s.pad.parent.mkdir(mode=0o755, exist_ok=True)
            os.chmod(s.pad.parent, 0o755)
            s.pad.mkdir(mode=0o755)
            os.chmod(s.pad, 0o755)
            fd = os.open(s.pad / PAD_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
            with os.fdopen(fd, "wb") as handle:
                handle.write(pad)
            os.chmod(s.pad / PAD_FILE, 0o644)
        adapter_log = os.open(s.dir / "adapter.log", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        os.close(adapter_log)

    def record_key(self, s, key, digest):
        created = self.clock.wall()
        atomic_write(s.dir / "idempotency", json.dumps({"key": key, "sha256": digest, "created": created}).encode())
        self.keys[key] = {"sha256": digest, "id": s.id, "created": created, "pending": False}

    def list_sessions(self, query):
        try:
            limit = int(query.get("limit", 100))
            before = float(query["before"]) if "before" in query else None
        except ValueError:
            raise ApiError(400, "bad_request", "limit and before must be numbers") from None
        limit = max(1, min(limit, 200))
        with self.lock:
            rows = [s for s in self.sessions.values() if not s.lc.deleting
                    and query.get("harness") in (None, s.harness) and query.get("state") in (None, s.state)
                    and (before is None or s.updated < before)]
            rows.sort(key=lambda s: s.updated, reverse=True)
            return {"now": self.clock.wall(), "sessions": [self.snapshot(s, lite=True) for s in rows[:limit]]}

    def snapshot_of(self, session_id):
        with self.lock:
            return self.snapshot(self.session(session_id))

    def snapshot(self, s, lite=False):
        adapter = s.lc.live_adapter
        body = {
            "id": s.id, "harness": s.harness, "title": s.title, "created": s.created, "updated": s.updated,
            "state": s.state, "attention": s.attention, "epoch": s.epoch, "head": s.head, "tail": s.tail,
            "adapter": {"name": (s.agent_info or {}).get("name") or s.harness, "version": (s.agent_info or {}).get("version"),
                        "pid_alive": bool(adapter and not adapter.exited.is_set()),
                        **protection(s.harness)},
            "controller": s.controller,
            "turn": {k: s.turn[k] for k in ("seq", "started", "request_id")} if s.turn else None,
            "send_next": [{"request_id": e["request_id"], "seq": e["seq"], "since": e["since"]} for e in s.send_next],
            "last_turn": s.last_turn,
            "pending": [{k: v for k, v in dict(entry, request_id=rid).items() if k in
                         ("request_id", "kind", "since", "expires", "frame") and not (lite and k == "frame")}
                        for rid, entry in s.pending.items()],
            "error": s.error, "parked_at": s.parked_at, "queue_reason": s.queue_reason if s.state == "queued" else None,
        }
        if not lite:  # `now` (the host's clock, for the phone's "x minutes ago") is in the full snapshot, not in each list row
            body.update(now=self.clock.wall(), acp=s.acp, modes=s.modes, config_options=s.config_options, work_dir=str(s.work))
            caps = s.acp.get("agent_capabilities")
            body["adapter"]["deletes_harness_copy"] = deletes_harness_copy(s.harness, caps)
            body["adapter"]["can_import"], body["adapter"]["can_fork"], body["adapter"]["limit_note"] = can_import_fork(
                s.harness, caps, "fork" in self.limits.unstable, self.cwd_bound)
        return body

    # --- events, transcript, files ------------------------------------------------------------------------------

    def get_events(self, session_id, query):
        try:
            after = int(query.get("after", 0))
            limit = int(query.get("limit", 200))
            wait = float(query.get("wait", 0))
        except ValueError:
            raise ApiError(400, "bad_request", "after, limit and wait must be numbers") from None
        if after < 0 or limit < 1 or not 0 <= wait < float("inf"):  # a negative or non-numeric wait is an error, not 0
            raise ApiError(400, "bad_request", "after must not be negative, limit must be at least 1, wait must not be negative")
        limit, wait = min(limit, 1000), min(wait, self.limits.wait_max)
        deadline = time.monotonic() + wait
        counted = False
        with self.cond:
            try:
                s = self.session(session_id)
                while True:
                    if after > s.head:
                        raise ApiError(400, "bad_cursor", "after is beyond the session's head")
                    if s.head > after or time.monotonic() >= deadline:
                        break
                    if not counted:
                        if self.polls >= self.limits.long_polls:
                            raise ApiError(503, "busy", "too many long-polls", retry_after=2)
                        self.polls += 1
                        counted = True
                    self.cond.wait(min(0.25, max(0.0, deadline - time.monotonic())))
                    if s.lc.deleting or self.sessions.get(session_id) is not s:
                        raise ApiError(404, "not_found", "no such session")
                gap = after + 1 < s.tail
                lines = [] if gap else s.log.after(after, limit, self.limits.page_bytes - PAGE_RESERVE)
                head = (f'{{"now":{self.clock.wall()!r},"head":{s.head},"tail":{s.tail},"gap":{"true" if gap else "false"},'
                        f'"epoch":{s.epoch},"state":"{s.state}","events":[')
            finally:
                if counted:
                    self.polls -= 1
        limit = self.limits.page_bytes - PAGE_RESERVE
        return Reply(200, head.encode() + b",".join(bounded_line(line, limit) for line in lines) + b"]}")

    def get_transcript(self, session_id, query):
        try:
            before = int(query["before"]) if "before" in query else None
            limit = int(query.get("limit", 200))
        except ValueError:
            raise ApiError(400, "bad_request", "before and limit must be numbers") from None
        if limit < 1:
            raise ApiError(400, "bad_request", "limit must be at least 1")
        limit = min(limit, 1000)
        with self.lock:
            s = self.session(session_id)
            cache = s.transcript_cache
            if cache is None or cache[0] != (s.head, s.log.generation):
                cache = ((s.head, s.log.generation), compact_events(s.log.read_all()))
                s.transcript_cache = cache
            event_budget = self.limits.page_bytes - PAGE_RESERVE
            events = cache[1]
            end = len(events) if before is None else bisect.bisect_left(events, before, key=lambda e: e["seq"])
            start = end
            page, size = [], 0  # page: the serialized events, newest first; the reply is exactly these bytes (not a dict that agentd re-serializes with ASCII escapes, which is up to 3x longer for emoji)
            while start > 0 and end - start < limit:
                line = encode_event(bounded_event(events[start - 1], event_budget))
                size += len(line) + 1
                if page and size > event_budget:
                    break
                page.append(line)
                start -= 1
            page.reverse()
            more = start > 0
            oldest = cache[1][0]["seq"] if cache[1] else s.head
            head = (f'{{"now":{self.clock.wall()!r},"head":{s.head},"tail":{oldest},"more":{"true" if more else "false"},"events":[')
            return Reply(200, head.encode() + b",".join(page) + b"]}")

    def get_files(self, session_id, query):
        with self.lock:
            return Reply(200, files=self.session(session_id).work)

    # --- control ---------------------------------------------------------------------------------------------

    @staticmethod
    def client_param(query):
        client = query.get("client", "")
        if not CLIENT_ID.fullmatch(client):
            raise ApiError(400, "bad_request", "client: 16 to 64 characters of A-Z, a-z, 0-9, _ and -")
        return client

    def require_control(self, s, client):
        controller = s.controller
        if controller and controller["client"] != client:
            raise ApiError(409, "not_controller", "another client controls this session", controller=controller)

    def post_files(self, session_id, query, body):
        """POST files (docs/ACP.md section 6.3): the phone's files into the work directory. agentd runs as root and the adapter owns the
        directory, so every step goes through a directory descriptor with O_NOFOLLOW (a link the agent plants is refused, never followed),
        files are made with O_EXCL (never overwritten: the next free name is taken), and nothing is written unless every file passed."""
        client = self.client_param(query)
        files = body.get("files") if isinstance(body, dict) else None
        if not isinstance(files, dict) or not files:
            raise ApiError(400, "bad_request", "files: a map of name to base64, at least one")
        if len(files) > UPLOAD_MAX_FILES:
            raise ApiError(400, "bad_request", f"at most {UPLOAD_MAX_FILES} files in one request")
        budget, total, pending = max(0, self.limits.body_bytes - UPLOAD_OVERHEAD), 0, []
        for name, data in files.items():
            parts = [p for p in str(name).split("/") if p not in ("", ".")]
            if not isinstance(name, str) or not parts or name.startswith("/") or "\0" in name or ".." in parts:
                raise ApiError(400, "bad_request", f"bad file name {name}")
            if not isinstance(data, str):
                raise ApiError(400, "bad_request", f"the data of {name} must be base64 text")
            try:
                raw = base64.b64decode(data, validate=True)
            except ValueError:
                raise ApiError(400, "bad_request", f"bad base64 for {name}") from None
            total += len(raw)
            if total > budget:
                raise ApiError(413, "too_large", "the files are larger than this device takes in one request")
            pending.append((parts, raw))
        with self.cond:
            s = self.session(session_id)
            self.require_control(s, client)
            work = s.work
        uid, gid, _ = self.host.user_ids()
        made, stored = [], []  # (dir fd, name, is_dir) to undo
        try:
            root = os.open(work, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            raise ApiError(500, "internal", "cannot write the files") from None
        try:
            for parts, raw in pending:
                stored.append(self.upload_one(root, parts, raw, uid, gid, work, made))
        except ApiError:
            self.undo_uploads(root, made)
            raise
        except OSError:
            self.undo_uploads(root, made)
            raise ApiError(500, "internal", "cannot write the files") from None
        finally:
            os.close(root)
        return Reply(200, {"files": stored})

    @staticmethod
    def undo_uploads(root, made):
        """Removes what an upload made, newest first, again without following a link (the agent may have swapped a directory since)."""
        for path in reversed(made):
            directory = path.endswith("/")
            parts = path.rstrip("/").split("/")
            fds, fd = [], root
            try:
                for part in parts[:-1]:
                    fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                    fds.append(fd)
                if directory:
                    os.rmdir(parts[-1], dir_fd=fd)
                else:
                    os.unlink(parts[-1], dir_fd=fd)
            except OSError:
                pass
            finally:
                for each in fds:
                    os.close(each)

    def upload_one(self, root, parts, raw, uid, gid, work, made):
        fd, opened, relative = root, [], []
        try:
            for part in parts[:-1]:
                relative.append(part)
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                    made.append("/".join(relative) + "/")
                    os.chown(part, uid, gid, dir_fd=fd, follow_symlinks=False)
                except FileExistsError:
                    pass
                try:
                    fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)  # a link or a file here: refused
                except OSError:
                    raise ApiError(400, "bad_request", "bad file name " + "/".join(parts)) from None
                opened.append(fd)
            leaf = parts[-1]
            dot = leaf.rfind(".")
            stem, extension = (leaf[:dot], leaf[dot:]) if dot > 0 else (leaf, "")
            for attempt in range(1, 1000):
                candidate = leaf if attempt == 1 else f"{stem}-{attempt}{extension}"
                try:
                    handle = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644, dir_fd=fd)
                except FileExistsError:
                    continue
                with os.fdopen(handle, "wb") as out:
                    os.fchown(out.fileno(), uid, gid)
                    out.write(raw)
                stored = "/".join(relative + [candidate])
                made.append(stored)
                path = str(pathlib.Path(work) / stored)
                return {"name": stored, "path": path, "uri": "file://" + urllib.parse.quote(path, safe="/-._~"), "size": len(raw),
                        "renamed": attempt > 1}
            raise ApiError(409, "busy", "too many files with that name")
        finally:
            for each in opened:
                os.close(each)

    def post_attach(self, session_id, query, body):
        if not isinstance(body, dict) or not isinstance(body.get("client"), str) or not CLIENT_ID.fullmatch(body["client"]):
            raise ApiError(400, "bad_request", "client: 16 to 64 characters of A-Z, a-z, 0-9, _ and -")
        name = body.get("name", "")
        if not isinstance(name, str) or len(name) > 64 or any(ord(c) < 32 for c in name):
            raise ApiError(400, "bad_request", "name: at most 64 printable characters")
        with self.lock:
            s = self.session(session_id)
            if not s.controller or s.controller["client"] != body["client"]:
                s.controller = {"client": body["client"], "name": name, "since": self.clock.wall()}
                self.host_event(s, "controller_changed", client=body["client"], name=name)
                self.save(s)
            elif s.controller["name"] != name:
                s.controller["name"] = name
                self.save(s)
            return Reply(200, self.snapshot(s))

    def post_close(self, session_id, query, body):
        client = self.client_param(query)
        with self.cond:
            s = self.session(session_id)
            self.require_control(s, client)
            self.drop_queue(s, "closed")  # Stop everything: the prompts that wait behind the running turn go too (docs/ACP.md 6.4)
            lc = s.lc
            if lc.suspect:  # an earlier stop could not be confirmed: this is one more try (docs/ACP.md section 9.6)
                lc.stop("close")
                self.wait_stop(lc)
                return Reply(200, self.snapshot(s))
            if s.state in ("parked", "failed"):
                return Reply(200, self.snapshot(s))
            if s.state == "queued":
                self.leave_queue(s)
                self.abort_turn(s, "cancelled")
                self.set_parked(s, "closed")
            elif s.state == "starting":
                self.abort_turn(s, "cancelled")
                self.set_parked(s, "closed")
                lc.stop("close")
            elif s.state == "idle":
                self.park(s, "closed")
            else:  # a turn is running: cancel it as session/cancel would, and park when it ends or the grace runs out
                s.close_requested = True
                self.answer_pending_cancelled(s, client)
                self.send_cancel(s, "cancelled")
                end = time.monotonic() + min(20.0, self.limits.cancel_grace + self.limits.term_grace + 2)
                while s.state not in ("parked", "failed") and time.monotonic() < end and not self.stopping:
                    self.cond.wait(0.2)
            self.save(s)
            return Reply(200, self.snapshot(s))

    def post_delete(self, session_id, query, body):
        client = self.client_param(query)
        mode = "delete"
        if body not in (None, {}):
            mode = body.get("harness_copy", "delete") if isinstance(body, dict) else None
            if mode not in ("delete", "keep"):
                raise ApiError(400, "bad_request", 'the body is {"harness_copy": "delete" or "keep"}')
        with self.cond:
            s = self.sessions.get(session_id)
            if s is None:
                raise ApiError(404, "not_found", "no such session")
            if s.lc.deleting or s.harness_deleting or s.forking:
                raise ApiError(409, "busy", "this session is being deleted or forked")
            self.require_control(s, client)
            # if_empty=1 (issue #118, review round of PR #123): only a conversation nobody used. Decided under the same lock a prompt is accepted
            # under, and a prompt is refused once the claim is made (rpc_prompt), so a message can never get into a session whose delete is running.
            if query.get("if_empty") == "1" and (s.turn is not None or s.last_turn or s.send_next or s.pending):
                raise ApiError(409, "not_empty", "this conversation is not empty any more, so it was kept")
            s.harness_deleting = True
        try:
            adapter_id = s.acp.get("session_id")
            copy_result, reason = self.harness_copy(s, mode)  # first the harness's own copy (docs/ACP.md section 6.6) ...
            gone = s.lc.delete()  # ... then the adapter stops, waiting for gone; nothing else is touched when it cannot get there (9.7)
        finally:
            with self.cond:
                s.harness_deleting = False
        if not gone:
            raise ApiError(409, "not_stopped", "the adapter could not be confirmed stopped in time; nothing was deleted, try again later")
        self.remove_session(s)
        if copy_result == "deleted" and adapter_id:  # the harness's own copy is gone: it is no longer there to be brought in
            self.forget_importable(s.harness, adapter_id)
        answer = {"id": s.id, "deleted": True, "harness_copy": copy_result}
        if reason:
            answer["harness_copy_reason"] = reason
        return Reply(200, answer)

    def harness_copy(self, s, mode):
        """Ask the harness to delete its own copy of the session (docs/ACP.md section 6.6), never failing the delete: (result, reason) with
        result `deleted`, `kept`, `unsupported` or `none`. A live adapter (idle or in a turn) is asked directly; a parked session
        gets a one-shot adapter operation (initialize, then the one call). Every wait ends at `limits.harness_op_wait`. Called
        without the lock."""
        until = self.clock.mono() + self.limits.harness_op_wait
        with self.cond:
            session_id = s.acp.get("session_id")
            if not session_id:
                return "none", "the session never had an adapter session"
            if mode == "keep":
                return "kept", "keep requested"
            caps = s.acp.get("agent_capabilities")
            method = "session/delete" if advertises_delete(caps) else HARNESS_DELETE_METHOD.get(s.harness)
            if method is None:
                return "unsupported", "the adapter has no delete"
            lc = s.lc
            while lc.state == Lifecycle.STOPPING and self.clock.mono() < until and not self.stopping:  # a park that is just ending
                self.cond.wait(0.05)
            adapter = lc.live_adapter
            if self.stopping:
                return "kept", "agentd is shutting down"
            if lc.suspect:
                return "kept", "the adapter could not be confirmed stopped"
            if adapter is not None and s.state not in ("idle", "running", "requires_action"):
                return "kept", "the adapter was still starting"
            if adapter is None and lc.state != Lifecycle.GONE:
                return "kept", "the adapter was still starting or stopping"
        params = {"sessionId": session_id}
        if adapter is not None:
            return self.copy_outcome(self.call(s, adapter, method, params, deadline=until))
        argv, why = self.resolve(s.harness)
        if not argv:
            return "kept", f"the adapter is not available: {why}"
        done = self.run_op(s.harness, argv, [(method, params)], until)
        if done is not None and not done.contained:  # HOST-02: its scope is not confirmed stopped: nothing of the session is deleted
            raise ApiError(409, "not_stopped", "the adapter's one-shot operation could not be confirmed stopped; nothing was deleted, try again later")
        if done is None:
            return "kept", "the device is busy"
        if not done.started:
            return "kept", "the adapter could not be started"
        if isinstance(done.init, dict) and not isinstance(done.init.get("result"), dict):
            return "kept", done.explain(self.refusal_text(done.init))
        result, reason = self.copy_outcome(done.answers[0] if done.answers else None)
        return result, done.explain(reason) if result == "kept" else reason

    @staticmethod
    def refusal_text(frame):
        error = frame.get("error") if isinstance(frame, dict) else None
        text = error_reason(error) if isinstance(error, dict) else ""
        code = error.get("code") if isinstance(error, dict) else None
        return f"the adapter refused: {text or f'error {code}'}"

    @classmethod
    def copy_outcome(cls, frame):
        """The answer of the adapter to the delete call as (result, reason): success or "not found" means the copy is gone."""
        if not isinstance(frame, dict):
            return "kept", "the adapter did not answer in time"
        error = frame.get("error")
        if isinstance(error, dict):
            if error.get("code") != -32601 and (error.get("code") == -32002 or NOT_FOUND.search(str(error.get("message") or ""))):
                return "deleted", None
            return "kept", cls.refusal_text(frame)
        return "deleted", None

    # --- the harness's own sessions: list, import, fork (docs/ACP.md 6.7 and 6.8; the one-shot operation of 6.6) ------------

    def harness_argv(self, name):
        """The adapter command of the harness a route names; ApiError 400 for a missing, unknown or unavailable one."""
        if not isinstance(name, str) or not name:
            raise ApiError(400, "bad_request", "harness: the name of a harness")
        if name not in self.defs:
            raise unknown_harness(name)
        argv, reason = self.resolve(name)
        if not argv:
            raise ApiError(400, "unknown_harness", f"harness {name} is not available: {reason}")
        return argv

    @staticmethod
    def title_of(body):
        """The optional `title` of a body: at most TITLE_LIMIT characters, no control characters, masked like event text (a title
        may quote the first prompt: review S1-04); "" if there is none."""
        title = body.get("title", "")
        if not isinstance(title, str) or len(title) > TITLE_LIMIT or any(ord(c) < 32 for c in title):
            raise ApiError(400, "bad_request", f"title: text of at most {TITLE_LIMIT} characters")
        return acp_redact.redact(title)

    @staticmethod
    def frame_problem(frame):
        """Why a one-shot answer is not a result, in plain words (the adapter's own message, masked and cut), or None for a result."""
        if not isinstance(frame, dict):
            return "the adapter did not answer in time"
        error = frame.get("error")
        if isinstance(error, dict):
            text = error_reason(error)
            return text or f"the adapter answered with error {error.get('code')}"
        return None if isinstance(frame.get("result"), dict) else "the adapter's answer is not a result"

    def op_problem(self, done, step=None):
        """Why a one-shot operation did not get through initialize (and, with `step`, through that step), or None."""
        if not done.started:
            return "the adapter could not be started"
        problem = self.frame_problem(done.init)
        if problem is None and done.init["result"].get("protocolVersion") != PROTOCOL_VERSION:
            return "the adapter does not speak ACP version 1"
        if problem is None and step is not None:
            problem = self.frame_problem(done.answers[step] if step < len(done.answers) else None)
        return done.explain(problem)

    def adopt_init(self, s, result):
        """What an initialize result tells a session that has no adapter yet (an import's or a fork's): capabilities, the steering
        flag, authentication methods and the adapter's name, as the handshake keeps them."""
        caps = sanitize(result.get("agentCapabilities") if isinstance(result.get("agentCapabilities"), dict) else {}, [0])
        info = result.get("agentInfo") if isinstance(result.get("agentInfo"), dict) else {}
        meta = result.get("_meta") if isinstance(result.get("_meta"), dict) else {}
        s.acp.update(protocol_version=PROTOCOL_VERSION, agent_capabilities=caps,
                     steering=isinstance(meta.get("steering"), dict) and meta["steering"].get("supported") is True)
        s.auth_methods = sanitize(result.get("authMethods") if isinstance(result.get("authMethods"), list) else [], [0])
        s.agent_info = {"name": str(info.get("name") or s.harness)[:80], "version": acp_redact.redact(str(info.get("version") or ""))[:40] or None}

    def adapter_ids(self, harness):
        """{adapter session id: broker session id} of the sessions of `harness` that this host IMPORTED (an ordinary or forked session
        with the same adapter id does not count): what `imported` of a listing says and what `already_imported` checks. Called under
        the lock."""
        return {s.acp["session_id"]: s.id for s in self.sessions.values()
                if s.harness == harness and s.imported and s.acp.get("session_id") and not s.lc.deleting}

    def cache_importable(self, harness, ids, more, add=False):
        """Remember the harness's own session ids that a listing or a scan saw (GET /v1/acp/importable): the entry of `harness` is replaced
        (`add`: the ids of one more page join it), at most IMPORT_CACHE_MAX of them (the cap reached is `more`). `more`: the listing had a
        page it did not read."""
        with self.lock:
            entry = self.importable.get(harness) if add else None
            have = set(entry["ids"]) if entry else set()
            for harness_id in ids:
                if harness_id not in have and len(have) >= IMPORT_CACHE_MAX:
                    more = True
                    break
                have.add(harness_id)
            self.importable[harness] = {"ids": have, "more": bool(more), "at": self.clock.wall()}

    def forget_importable(self, harness, harness_id):
        with self.lock:
            entry = self.importable.get(harness)
            if entry is not None:
                entry["ids"].discard(harness_id)

    # --- the sign-in check -------------------------------------------------------------------------------------------

    def load_signins(self):
        """The stored results ({harness: {state, checked_at, how}}) of earlier checks; what cannot be read or has the wrong shape is dropped."""
        try:
            stored = json.loads((self.dir / "signins.json").read_text())
        except (OSError, ValueError):
            return {}
        found = {}
        for name, entry in (stored.items() if isinstance(stored, dict) else ()):
            if (name in SIGNIN_SCRIPTS and isinstance(entry, dict) and entry.get("state") in ("signed_in", "signed_out", "unknown")
                    and isinstance(entry.get("checked_at"), (int, float)) and not isinstance(entry.get("checked_at"), bool)):
                found[name] = {"state": entry["state"], "checked_at": entry["checked_at"], "how": SIGNIN_HOW[name]}
        return found

    def checked_ago(self, name):
        """Whole seconds since the last check of `name` by the broker's own clock (the phone's clock may differ), or None."""
        entry = self.signins.get(name)
        return max(0, int(self.clock.wall() - entry["checked_at"])) if entry else None

    def signed_in_of(self, name):
        """GET /harnesses `signed_in`: true or false from the last check, null when it never ran or could not tell."""
        entry = self.signins.get(name)
        return {"signed_in": True, "signed_out": False}.get(entry["state"]) if entry else None

    def post_signin_check(self, body):
        """POST /v1/acp/signins/check {harness}: runs that agent's own sign-in command now, as the job user in a scope of its own, one check
        at a time (not behind a running task: a check lasts seconds). A second request for the same agent that waited for the first gets the
        first's answer. A timeout, a crash or an answer that cannot be read is "unknown", never "signed_out". While the LAN guard rule forbids running
        an adapter (block_lan on, the guard not confirmed), no command starts: 503 guard_not_active. No model is asked."""
        name = body.get("harness") if isinstance(body, dict) else None
        if not isinstance(name, str) or name not in SIGNIN_SCRIPTS:
            raise unknown_harness(name, "no sign-in check for that harness")
        asked = self.clock.wall()
        with self.signin_lock:
            have = self.signins.get(name)
            if have and have["checked_at"] >= asked:
                return Reply(200, {"harness": name, **have})
            refused = self.guard_problem()  # the same fail-closed rule as every adapter start: OMP and Antigravity reach the network
            if refused:
                raise refused
            _, _, home = self.host.user_ids()
            env = {"PATH": ":".join(self.agent_path()), "HOME": home, "LANG": "C.UTF-8", **SIGNIN_ENV}
            unit, path = f"agentd-acp-probe-{secrets.token_hex(6)}.scope", None
            try:
                path = self.probe_record(unit)  # write-ahead, as for every probe scope
                code, out, contained = self.launcher.run_script(SIGNIN_SCRIPTS[name], [], env, timeout=SIGNIN_SECONDS, unit=unit)
            except (OSError, AttributeError) as error:
                self.log(f"acp sign-in check {name}: {fault(error)}")
                code, out, contained = None, "", path is None
            if path is not None:
                self.probe_unit_done(unit, path, contained)
            entry = {"state": parse_signin(name, code, out), "checked_at": self.clock.wall(), "how": SIGNIN_HOW[name]}
            with self.lock:
                self.signins[name] = entry
                stored = {k: dict(v) for k, v in self.signins.items()}
            try:
                self.dir.mkdir(parents=True, exist_ok=True)
                atomic_write(self.dir / "signins.json", dump(stored).encode())
            except OSError as error:
                self.log(f"acp sign-in check {name}: result not stored: {fault(error)}")
            return Reply(200, {"harness": name, **entry})

    def get_importable(self):
        """GET /v1/acp/importable (docs/ACP.md 6.7): how many of the harnesses' own sessions that the host last saw are not a session of this
        host yet, from memory: no adapter is started and the one-shot slot is not touched. Only a harness that is available now and not on the
        known-limits table is counted; `count` is None while none of those has anything cached."""
        with self.lock:
            names = [name for name in self.defs if name in self.importable and name not in self.cwd_bound]
        names = [name for name in names if self.resolve(name)[0]]  # may ask the job user's PATH (cached): not under the lock
        harnesses, more, at = {}, False, None
        with self.lock:
            for name in names:
                entry = self.importable.get(name)
                if entry is None:
                    continue
                taken = {s.acp.get("session_id") for s in self.sessions.values() if s.harness == name and not s.lc.deleting}  # imported, native or forked
                harnesses[name] = len(entry["ids"] - taken)
                more = more or entry["more"]
                at = entry["at"] if at is None else max(at, entry["at"])
        return {"count": sum(harnesses.values()) if harnesses else None, "more": more, "harnesses": harnesses, "scanned_at": at}

    def device_free(self):
        """No session holds an adapter, is starting one or waits for a place: a scan's adapter takes nothing from a user. Called under the lock."""
        return not self.waiting and all(s.lc.state == Lifecycle.GONE and not s.lc.reserved for s in self.sessions.values())

    def scan_pass(self, now):
        """The idle scan (docs/ACP.md 6.7), from tick() under the lock: when `limits.import_scan` is on and one harness is due (the one never
        scanned first, then the one scanned longest ago), its session list is read on a thread of its own, never two at once. A busy slot or a
        device that is not free puts that harness off by scan_retry() seconds; nothing here waits."""
        limits = self.limits
        if limits.import_scan <= 0 or self.stopping or self.scan_busy:
            return
        first = self.scan_started + limits.import_scan_first
        due = [name for name in self.defs if name not in self.cwd_bound and name not in SCAN_SKIP and self.scan_next.get(name, first) <= now]
        if not due:
            return
        name = min(due, key=lambda n: (n in self.scan_last, self.scan_last.get(n, 0.0)))  # min keeps the first of equals: the order of self.defs
        if self.op_active or not self.device_free():
            self.scan_next[name] = now + self.scan_retry(name)
            return
        self.scan_busy, self.scan_last[name] = True, now
        threading.Thread(target=self.scan_one, args=(name,), daemon=True, name="acp-import-scan").start()

    def scan_retry(self, name):
        """Seconds until a harness whose scan was busy or failed is tried again: IMPORT_SCAN_RETRY, doubled for each such scan in a row, up to 32 times the base."""
        with self.lock:
            fails = self.scan_fails.get(name, 0)
            self.scan_fails[name] = fails + 1
            return IMPORT_SCAN_RETRY * 2 ** min(fails, 5)

    def scan_good(self, name):
        """A scan that read the list, or a harness that cannot be scanned: the count of failures starts over; the seconds until its next scan."""
        with self.lock:
            self.scan_fails.pop(name, None)
        return self.limits.import_scan

    def scan_one(self, name):
        again = IMPORT_SCAN_RETRY
        try:
            again = self.scan_harness(name)
        except Exception as error:  # the timers must keep running
            self.log(f"acp import scan {name}: {fault(error)}")
            again = self.scan_retry(name)
        finally:
            with self.lock:
                self.scan_next[name] = self.clock.mono() + again
                self.scan_busy = False

    def scan_harness(self, name):
        """One scan: the adapter's initialize, then `session/list` (at most IMPORT_SCAN_PAGES pages) in one one-shot operation, as a listing
        without a cwd would, and the ids go into the cache. Skipped (no adapter, or one that cannot list and load or resume): nothing is
        started. Returns the seconds until this harness is due again."""
        argv, _ = self.resolve(name)
        if not argv:
            return self.scan_good(name)
        found = {"pages": [], "cursor": None, "problem": None, "skipped": False}

        def steps(init, ask):
            if not can_import_fork(name, init.get("agentCapabilities"), False, self.cwd_bound)[0]:
                found["skipped"] = True
                return []
            cursor = None
            for _ in range(IMPORT_SCAN_PAGES):
                frame = ask("session/list", {"cursor": cursor} if cursor else {})
                problem = self.frame_problem(frame)
                if problem:
                    found["problem"] = problem
                    return []
                found["pages"].append(frame["result"])
                cursor = frame["result"].get("nextCursor")
                if not isinstance(cursor, str) or not cursor:
                    cursor = None
                    break
            found["cursor"] = cursor
            return []

        if self.acquire_op(self.clock.mono(), "scan") != "ok":  # never waits for another one-shot
            return self.scan_retry(name)
        done = None
        try:
            with self.lock:
                free = self.device_free()
            if free:
                until = self.clock.mono() + self.limits.harness_op_wait * 2
                done = self.one_shot(name, argv, steps, expired=lambda: self.clock.mono() >= until)
        finally:
            self.release_op()
        if done is None:
            return self.scan_retry(name)
        self.probe_unit_done(done.unit, done.path, done.contained)
        problem = self.op_problem(done)
        if problem is None and found["skipped"]:
            return self.scan_good(name)
        if problem is None and not found["pages"]:
            problem = found["problem"]
        if problem:
            if done.started:  # an adapter that could not be started was logged by one_shot
                self.log(f"acp import scan {name}: {problem}")
            return self.scan_retry(name)
        ids = []
        for page in found["pages"]:
            for item in page.get("sessions") if isinstance(page.get("sessions"), list) else []:
                harness_id = item.get("sessionId") if isinstance(item, dict) else None
                if isinstance(harness_id, str) and 0 < len(harness_id) <= HARNESS_ID_LIMIT:
                    ids.append(harness_id)
        self.cache_importable(name, ids, found["cursor"] is not None or found["problem"] is not None)
        return self.scan_good(name)

    def check_importable(self, harness, harness_id):
        """409 already_imported {id} if a session of this host has that adapter session, 409 too_many_sessions at the cap."""
        with self.lock:
            taken = self.adapter_ids(harness).get(harness_id)
            if taken:
                raise ApiError(409, "already_imported", "this harness session is already a session of this host", id=taken)
            if len(self.sessions) >= self.limits.max_sessions:
                raise ApiError(409, "too_many_sessions", "too many sessions; delete one first")

    def new_parked(self, harness, title, pad=None):
        """A session with nothing running (an import's or a fork's): its directory and an empty work directory (owned by the job user)
        are made; it is not listed yet. Called under the lock; whoever gets it removes `s.dir` if it is never published."""
        self.refuse_while_stopping()
        if len(self.sessions) >= self.limits.max_sessions:
            raise ApiError(409, "too_many_sessions", "too many sessions; delete one first")
        session_id = secrets.token_hex(8)
        s = self.attach(Session(session_id, harness, self.dir / session_id, self.clock.wall()))
        try:
            self.make_directories(s, {}, pad)
        except BaseException:
            shutil.rmtree(s.dir, ignore_errors=True)
            shutil.rmtree(s.work, ignore_errors=True)
            shutil.rmtree(s.pad, ignore_errors=True)
            raise
        s.title, s.state, s.parked_at = title, "parked", s.created
        return s

    def publish_parked(self, s, write):
        """Admit a session made by new_parked: its ownership record (nothing is owned) and state.json are durable first, then it is
        listed, then `write()` puts its events into the log, then it is saved again. Any failure removes it. Called under the lock
        (the log of a big import is written while the session is not visible to a poll)."""
        try:
            s.lc.record(may_own=False, units=[], strict=True)
            self.save(s)
            self.sessions[s.id] = s
            write()
            s.last_active = self.clock.mono()
            self.save(s)
        except BaseException:
            self.sessions.pop(s.id, None)
            s.log.close()
            shutil.rmtree(s.dir, ignore_errors=True)
            shutil.rmtree(s.work, ignore_errors=True)
            shutil.rmtree(s.pad, ignore_errors=True)
            raise

    def refuse_uncontained(self, done, s, made):
        """HOST-02: a one-shot whose scope is not confirmed stopped may still be using the new session's directories. They are
        handed to its probe record (kept, listed in it, removed only once a stop confirms it), the session is never published, and the
        caller answers 409 not_stopped."""
        if done.contained:
            return
        if s is not None:
            self.retain_dirs(done.unit, done.path, [s.dir, s.work, s.pad])
        raise ApiError(409, "not_stopped", "the adapter could not be confirmed stopped; nothing was created, try again later")

    def drop_unpublished(self, s, published):
        """The directories (private and work) of a session that was never published go, unless a one-shot that is not confirmed
        stopped still holds them (retain_dirs)."""
        if published or s is None or s.id in self.retained_ids():
            return
        shutil.rmtree(s.dir, ignore_errors=True)
        shutil.rmtree(s.work, ignore_errors=True)
        shutil.rmtree(s.pad, ignore_errors=True)

    def get_harness_sessions(self, query):
        """GET /v1/acp/harness-sessions: the harness's own saved sessions by `session/list` (docs/ACP.md 6.7)."""
        name = query.get("harness")
        argv = self.harness_argv(name)
        params = {}
        cwd = query.get("cwd")
        if cwd is not None:
            if not (cwd.startswith("/") and len(cwd) <= CWD_LIMIT and cwd.isascii() and cwd.isprintable() and ".." not in cwd.split("/")):
                raise ApiError(400, "bad_request", "cwd: an absolute path of printable ASCII, no `..`")
            params["cwd"] = cwd
        cursor = query.get("cursor")
        if cursor is not None:
            if not (0 < len(cursor) <= CURSOR_LIMIT and cursor.isascii() and cursor.isprintable() and " " not in cursor):
                raise ApiError(400, "bad_request", "cursor: the opaque token of an earlier answer")
            params["cursor"] = cursor

        def steps(init, ask):
            return [("session/list", params)] if advertises(init.get("agentCapabilities"), "list") else []
        done = self.api_op("list", name, argv, steps)
        problem = self.op_problem(done)
        if problem:
            raise ApiError(502, "adapter_failed", problem)
        if not done.answers:
            raise ApiError(400, "unsupported", "the adapter does not list its sessions")
        problem = self.op_problem(done, 0)
        if problem:
            raise ApiError(502, "adapter_failed", problem)
        result = done.answers[0]["result"]
        with self.lock:
            imported = self.adapter_ids(name)
        entries, truncated = [], False
        for item in result.get("sessions") if isinstance(result.get("sessions"), list) else []:
            harness_id = item.get("sessionId") if isinstance(item, dict) else None
            if not isinstance(harness_id, str) or not 0 < len(harness_id) <= HARNESS_ID_LIMIT:
                continue
            if len(entries) >= LIST_MAX:
                truncated = True
                break
            stamp = item.get("updatedAt")
            entries.append({
                "session_id": harness_id,
                "cwd": acp_redact.redact(item["cwd"])[:CWD_LIMIT] if isinstance(item.get("cwd"), str) else None,
                "title": acp_redact.redact(item["title"])[:TITLE_LIMIT] if isinstance(item.get("title"), str) else None,
                "updated_at": sanitize(stamp, [0]) if isinstance(stamp, (str, int, float)) and not isinstance(stamp, bool) else None,
                "imported": imported.get(harness_id)})
        answer = {"harness": name, "sessions": entries}
        if isinstance(result.get("nextCursor"), str) and result["nextCursor"]:
            answer["next_cursor"] = result["nextCursor"]
        if truncated:
            answer["truncated"] = True
        if cwd is None:  # a listing with a cwd filter says nothing of what is not on the board yet (docs/ACP.md 6.7)
            self.cache_importable(name, [entry["session_id"] for entry in entries], "next_cursor" in answer or truncated, add=cursor is not None)
        return answer

    @staticmethod
    def harness_entry(caps, harness_id, ask):
        """The harness's own `session/list` entry of its session (at most 5 pages): the load answer carries neither its cwd nor its
        title. None if the adapter does not list, does not show the session or does not answer."""
        if not advertises(caps, "list"):
            return None
        cursor = None
        for _ in range(5):
            frame = ask("session/list", {"cursor": cursor} if cursor else {})
            result = frame.get("result") if isinstance(frame, dict) else None
            if not isinstance(result, dict):
                return None
            for item in result.get("sessions") if isinstance(result.get("sessions"), list) else []:
                if isinstance(item, dict) and item.get("sessionId") == harness_id:
                    return item
            cursor = result.get("nextCursor")
            if not isinstance(cursor, str) or not cursor:
                return None
        return None

    @staticmethod
    def replay_entries(frames):
        """What the replay of a session/load puts in the log, in order: ("update", frame) for every update but a user message, and
        ("client", text) for each replayed user message: the `user_message_chunk`s of one messageId (or adjacent ones with none) with
        their text blocks joined; other blocks are dropped, and a message with no text at all is left out (docs/ACP.md 6.7)."""
        entries, group = [], None
        for frame in frames:
            params = frame.get("params")
            update = params.get("update") if isinstance(params, dict) else None
            if not isinstance(update, dict):
                continue
            if update.get("sessionUpdate") != "user_message_chunk":
                entries.append(("update", frame))
                group = None
                continue
            if group is None or group["id"] != update.get("messageId"):
                group = {"id": update.get("messageId"), "texts": []}
                entries.append(("client", group["texts"]))
            text = chunk_text(update)
            if text is not None:
                group["texts"].append(text)
        return [(kind, "".join(item) if kind == "client" else item) for kind, item in entries if kind != "client" or item]

    def post_import(self, body):
        """POST /v1/acp/sessions/import {harness, session_id, title?}: a parked session made from one of the harness's own (docs/ACP.md 6.7)."""
        if not isinstance(body, dict):
            raise ApiError(400, "bad_request", "the body must be a JSON object")
        name = body.get("harness")
        argv = self.harness_argv(name)
        if name in self.cwd_bound:
            raise ApiError(400, "unsupported", self.cwd_bound[name])
        harness_id = body.get("session_id")
        if not isinstance(harness_id, str) or not 0 < len(harness_id) <= HARNESS_ID_LIMIT or any(ord(c) < 32 for c in harness_id):
            raise ApiError(400, "bad_request", "session_id: the harness's own session id, a non-empty text")
        title = self.title_of(body)
        wanted = body.get("config")
        if wanted is not None and (not isinstance(wanted, dict) or len(wanted) > 32
                                   or not all(isinstance(k, str) and isinstance(v, (str, bool)) for k, v in wanted.items())):
            raise ApiError(400, "bad_request", "config: a map of option id to string or boolean, at most 32")
        self.check_importable(name, harness_id)
        made, found = {}, {}

        def prepare():
            with self.lock:  # the wait for the slot may have been long: another session may have taken the id or the last place
                self.check_importable(name, harness_id)
                made["s"] = self.new_parked(name, title)
            return made["s"].work

        def steps(init, ask):
            caps = init.get("agentCapabilities")
            found["entry"] = self.harness_entry(caps, harness_id, ask)
            params = {"sessionId": harness_id, "cwd": str(made["s"].work), "mcpServers": []}  # never the harness's own cwd
            if isinstance(caps, dict) and caps.get("loadSession") is True:
                return [("session/load", params)]
            return [("session/resume", params)] if advertises(caps, "resume") else []
        published = False
        try:
            done = self.api_op("import", name, argv, steps, capture=True, prepare=prepare, window=OP_LOAD_FACTOR)
            self.refuse_uncontained(done, made.get("s"), made)
            if done.overflow:
                raise ApiError(422, "import_failed", "the history is too large to import")
            problem = self.op_problem(done)
            if problem:
                raise ApiError(422, "import_failed", problem)
            if not done.answers:
                raise ApiError(400, "unsupported", "the adapter can neither load nor resume a session")
            problem = self.op_problem(done, 0)
            if problem:
                raise ApiError(422, "import_failed", problem)
            s, frames = made["s"], done.updates
            entries = self.replay_entries(frames)
            with self.lock:
                self.check_importable(name, harness_id)
                self.refuse_while_stopping()
                self.adopt_init(s, done.init["result"])
                s.acp["session_id"], s.imported = harness_id, True
                if wanted:  # restored at the first revival, as the model is (docs/ACP.md 6.7, 9.3)
                    s.unrestored.update(wanted)
                    s.config_values.update(wanted)
                self.take_session(s, done.answers[0]["result"])
                entry = found.get("entry") or {}
                if not s.title and isinstance(entry.get("title"), str) and entry["title"].strip():  # the harness's own title: its list entry's
                    s.title = acp_redact.redact(entry["title"].strip())[:TITLE_LIMIT]
                if not s.title:  # else the last session_info_update of the replay
                    for frame in reversed(frames):
                        update = frame["params"]["update"] if isinstance(frame.get("params"), dict) and isinstance(frame["params"].get("update"), dict) else {}
                        if update.get("sessionUpdate") == "session_info_update" and isinstance(update.get("title"), str) and update["title"].strip():
                            s.title = acp_redact.redact(update["title"].strip())[:TITLE_LIMIT]
                            break
                cwd = entry.get("cwd")
                self.publish_parked(s, lambda: self.write_import(s, harness_id, cwd, entries))
                published = True
            return Reply(201, {"id": s.id, "state": "parked", "imported": True})
        finally:
            self.drop_unpublished(made.get("s"), published)

    def write_import(self, s, harness_id, cwd, entries):
        """The log of an imported session: `session_created`, `imported`, then the replay (docs/ACP.md 6.7): updates as the adapter sent
        them, marked `phoneagent/imported`, each replayed user message one `client` event with `imported:true`."""
        self.host_event(s, "session_created")
        self.host_event(s, "imported", harness_session_id=harness_id,
                        cwd=acp_redact.redact(cwd)[:CWD_LIMIT] if isinstance(cwd, str) else None, events=len(entries))
        number = 0
        for kind, item in entries:
            if kind == "client":
                number += 1
                clean, cuts = self.clean_frame(s, {"jsonrpc": "2.0", "id": f"imp-{number}", "method": "session/prompt",
                                                   "params": {"prompt": [{"type": "text", "text": item}]}})
                event = self.emit(s, "client", client="imported", msg=clean, imported=True)
            else:
                clean, cuts = self.clean_frame(s, item)
                set_meta(clean["params"]["update"], "phoneagent/imported", True)
                event = self.emit(s, "update", msg=clean)
            self.after_event(s, event, cuts)

    def post_fork(self, session_id, query, body):
        """POST /v1/acp/sessions/<id>/fork {title?}: a parked copy of a session, made by the adapter's `session/fork` (docs/ACP.md 6.8).
        Only reached with the capability flag on (route)."""
        client = self.client_param(query)
        if body is None:
            body = {}
        if not isinstance(body, dict):
            raise ApiError(400, "bad_request", "the body must be a JSON object")
        title = self.title_of(body)
        with self.cond:
            self.refuse_while_stopping()
            source = self.session(session_id)
            if source.harness_deleting or source.forking:
                raise ApiError(409, "busy", "this session is being deleted or forked")
            self.require_control(source, client)
            if source.harness in self.cwd_bound:
                raise ApiError(400, "unsupported", self.cwd_bound[source.harness])
            caps = source.acp.get("agent_capabilities")
            if caps is not None and not advertises(caps, "fork"):
                raise ApiError(400, "unsupported", "the adapter cannot fork a session")
            if source.turn is not None:
                raise ApiError(409, "turn_active", "a turn is running; fork when it has ended")
            source_id = source.acp.get("session_id")
            if caps is None or not source_id:
                raise ApiError(409, "not_ready", "the session has no adapter session yet")
            if len(self.sessions) >= self.limits.max_sessions:
                raise ApiError(409, "too_many_sessions", "too many sessions; delete one first")
            harness, source_cwd = source.harness, str(source.work)
            source.forking = True
            if source.state == "idle":
                # The source's own adapter still holds the harness session: Codex answers the fork "already has an active writer" and Vibe "Session is
                # already open" (measured in the VM on 3 November 2026). Park it first, as the app parks idle adapters for any one-shot; the one-shot
                # brings the source live again where it was made.
                self.park(source, "fork")
                self.wait_stop(source.lc)
                if source.lc.suspect or source.lc.state == Lifecycle.STOPPING:
                    source.forking = False
                    raise ApiError(409, "not_stopped", "the source session's adapter could not be stopped first")
        made, published = {}, False
        try:
            argv = self.harness_argv(harness)

            def prepare():
                pad = None
                if harness in PAD_HARNESSES and source.pad.is_dir():  # the fork keeps the preferences: its own copy, so every later revival sends it too
                    try:
                        pad = (source.pad / PAD_FILE).read_bytes()
                    except OSError:  # fail closed: a pad-less child would be published silently without its preferences, also on every later revival
                        raise ApiError(422, "fork_failed", "the source session's preferences file cannot be read, so nothing was forked") from None
                with self.lock:
                    made["s"] = self.new_parked(harness, title or source.title, pad)
                return made["s"].work

            def steps(init, ask):
                init_caps = init.get("agentCapabilities")
                if not advertises(init_caps, "fork"):
                    return []
                live = {"sessionId": source_id, "cwd": source_cwd, "mcpServers": []}  # the source is brought live where it was made
                if source.harness in PAD_HARNESSES and source.pad.is_dir():
                    live["additionalDirectories"] = [str(source.pad)]
                revive = [("session/resume", live)] if advertises(init_caps, "resume") else \
                    [("session/load", live)] if isinstance(init_caps, dict) and init_caps.get("loadSession") is True else []
                forked = {"sessionId": source_id, "cwd": str(made["s"].work), "mcpServers": []}
                if made["s"].pad.is_dir():
                    forked["additionalDirectories"] = [str(made["s"].pad)]
                return revive + [("session/fork", forked)]
            done = self.api_op("fork", harness, argv, steps, prepare=prepare, window=OP_LOAD_FACTOR)
            self.refuse_uncontained(done, made.get("s"), made)
            problem = self.op_problem(done)
            if problem:
                raise ApiError(422, "fork_failed", problem)
            if not done.answers:
                raise ApiError(400, "unsupported", "the adapter cannot fork a session")
            for step in range(len(done.answers)):
                problem = self.op_problem(done, step)
                if problem:
                    raise ApiError(422, "fork_failed", problem)
            result = done.answers[-1]["result"]
            if not isinstance(result.get("sessionId"), str) or not 0 < len(result["sessionId"]) <= HARNESS_ID_LIMIT:
                raise ApiError(422, "fork_failed", "the adapter's answer has no session id")
            s = made["s"]
            with self.lock:
                self.refuse_while_stopping()
                if self.sessions.get(source.id) is not source or source.lc.deleting:
                    raise ApiError(422, "fork_failed", "the source session was deleted meanwhile")
                self.adopt_init(s, done.init["result"])
                s.acp["session_id"] = result["sessionId"]
                s.features, s.config, s.config_values = dict(source.features), dict(source.config), dict(source.config_values)
                s.unrestored, s.next_request = dict(source.unrestored), source.next_request
                if source.modes is None and source.config_options is None:
                    self.take_session(s, result)
                else:  # the source's remembered settings: a revival of the copy puts them back
                    s.modes, s.config_options = copy.deepcopy(source.modes), copy.deepcopy(source.config_options)
                copied = [e for e in compact_events(source.log.read_all())
                          if not (e["kind"] == "host" and (e.get("event") or {}).get("type") == "session_created")]
                s.epoch = max([s.epoch] + [e.get("epoch") for e in copied if isinstance(e.get("epoch"), int)])
                self.publish_parked(s, lambda: self.write_fork(s, source, copied))
                published = True
            return Reply(201, {"id": s.id, "state": "parked", "forked_from": source.id})
        finally:
            with self.cond:
                source.forking = False
            self.drop_unpublished(made.get("s"), published)

    def write_fork(self, s, source, copied):
        """The log of a forked session: `session_created`, `forked {from, at_seq}`, then a copy of the source's compacted transcript
        (docs/ACP.md 6.8), renumbered from the new log's seq with the events' own time and epoch; a `phoneagent/folded` range names
        seqs that the new log does not have and goes. A picture the source spilled (`pba-media:`) is copied into the fork's own media
        directory, so it survives the source; one that cannot be copied loses its reference and stays an unavailable picture."""
        self.host_event(s, "session_created")
        self.host_event(s, "forked", **{"from": source.id, "at_seq": source.head})
        first = s.head + 1
        renumbered = {event["seq"]: first + index for index, event in enumerate(copied)}
        pictures = {}  # media name -> whether it is now in the fork's directory
        for old in copied:
            event = copy.deepcopy(old)
            update = update_of(event)
            if update is not None and isinstance(update.get("_meta"), dict):
                update["_meta"].pop("phoneagent/folded", None)
            for block in (update_images(update) if update is not None else ()):
                uri = block.get("uri")
                if not (isinstance(uri, str) and uri.startswith(MEDIA_URI)):
                    continue
                name = uri[len(MEDIA_URI):]
                if name not in pictures:
                    raw = load_media(source.dir, name)
                    pictures[name] = raw is not None and store_media(s.dir, raw) == name
                if not pictures[name]:
                    block.pop("uri")
            host = event.get("event")
            if event["kind"] == "host" and isinstance(host, dict) and "seq" in host:  # `truncated {seq}` names an event of the old log
                if host["seq"] in renumbered:
                    host["seq"] = renumbered[host["seq"]]
                else:
                    del host["seq"]
            self.emit(s, event.pop("kind"), **{k: v for k, v in event.items() if k != "seq"})
        s.updated = self.clock.wall()

    # --- the phone's frames ----------------------------------------------------------------------------------------

    def post_rpc(self, session_id, query, body):
        client = self.client_param(query)
        frame = body
        if not isinstance(frame, dict):
            raise ApiError(400, "bad_request", "the body must be one JSON-RPC frame")
        with self.cond:
            s = self.session(session_id)
            self.require_control(s, client)
            method, frame_id = frame.get("method"), frame.get("id")
            if method is not None and not isinstance(method, str):
                raise ApiError(400, "bad_request", "method must be a string")
            digest = digest_of(frame)
            if method is None:  # a response to a pending request of the agent
                return self.answer_pending(s, client, frame, digest)
            if "id" in frame:
                if not valid_rpc_id(frame_id):
                    raise ApiError(400, "bad_request", "id must be a string or an integer")
                seen = s.rpc_ids.get(id_key(frame_id))
                if seen:
                    if seen["digest"] != digest:
                        raise ApiError(422, "id_reused", "that request id was used for a different request")
                    return Reply(202, {"accepted": True, "seq": seen["seq"], "replayed": True})
            if method == "session/cancel" and "id" not in frame:
                return self.rpc_cancel(s, client, frame)
            if method == "_phoneagent/dequeue" and "id" not in frame:
                return self.rpc_dequeue(s, client, frame)
            if "id" not in frame:
                raise ApiError(400, "unsupported_method", f"{method} is not supported")
            if method == "session/prompt":
                return self.rpc_prompt(s, client, frame, digest)
            if method in ("session/set_mode", "session/set_config_option"):
                return self.rpc_setting(s, client, frame, digest)
            if method == "_session/steering":
                return self.rpc_steering(s, client, frame, digest)
            raise ApiError(400, "unsupported_method", f"{method} is not supported")

    def record_client(self, s, client, frame, digest=None, **extra):
        counter = [0]
        clean = sanitize(frame, counter)
        if counter[0]:
            mark_truncated(clean)
        omit_big_images(clean)
        event = self.emit(s, "client", client=client, msg=clean, **extra)
        if counter[0]:
            self.host_event(s, "truncated", seq=event["seq"])
        if digest and "id" in frame and valid_rpc_id(frame["id"]) and "method" in frame:
            s.rpc_ids[id_key(frame["id"])] = {"digest": digest, "seq": event["seq"], "t": self.clock.wall()}
            while len(s.rpc_ids) > RPC_ID_LIMIT:
                s.rpc_ids.popitem(last=False)
        return event

    def forwarded_bytes(self, s, method, params):
        """FC6-1-02: the size in bytes of the frame deliver will count for this prompt (or steering message), serialized, newline included. When
        it goes to the live adapter now (a prompt of an idle session with no turn; steering always) it is exact: the real session id and the
        adapter's next call id. Otherwise the session id may still change (a revival that falls back to session/new) and the call id is not
        known, so the worst a session id and a call id can take is counted instead."""
        adapter = s.lc.live_adapter
        now = adapter is not None and (method != "session/prompt" or (s.turn is None and s.state == "idle"))
        session_id = s.acp.get("session_id") if now else None
        if not isinstance(session_id, str):
            session_id = WORST_SESSION_ID
        outgoing = self.steering_params(params, session_id) if method == "_session/steering" else dict(params, sessionId=session_id)
        frame = {"jsonrpc": "2.0", "id": adapter.next_id if now else WORST_CALL_ID, "method": method, "params": outgoing}
        return len((dump(frame) + "\n").encode("utf-8", "replace"))

    @staticmethod
    def steering_params(params, session_id):
        meta = dict(params["_meta"]) if isinstance(params.get("_meta"), dict) else {}
        meta["steering"] = dict(meta["steering"] if isinstance(meta.get("steering"), dict) else {}, idleBehavior="promptRequired")
        return dict(params, sessionId=session_id, _meta=meta)  # the phone's own idleBehavior is overwritten

    def prompt_problem(self, s, params, method="session/prompt"):
        """Why a prompt (or, with method _session/steering, a steering message) cannot be sent (an ApiError), or None. text and resource_link
        are always allowed."""
        blocks = params.get("prompt") if isinstance(params, dict) else None
        if not isinstance(blocks, list) or not blocks:
            raise ApiError(400, "bad_request", "the prompt must be a non-empty list of content blocks")
        if self.forwarded_bytes(s, method, params) > QUEUE_BYTES:  # deliver would stop the adapter for a frame that never fits
            raise ApiError(413, "too_large", f"the prompt is larger than the {QUEUE_BYTES // MIB} MiB an adapter takes in one message")
        caps = (s.acp.get("agent_capabilities") or {}).get("promptCapabilities") or {}
        allowed = {"text", "resource_link"}
        allowed.update(name for name, flag in (("image", "image"), ("audio", "audio"), ("resource", "embeddedContext"))
                       if caps.get(flag) is True)
        for block in blocks:
            kind = block.get("type") if isinstance(block, dict) else None
            if kind not in allowed:
                raise ApiError(400, "unsupported_content", f"the adapter does not take {kind or 'this'} content")

    def rpc_prompt(self, s, client, frame, digest):
        if s.harness_deleting:
            raise ApiError(409, "busy", "this session is being deleted")  # a delete has claimed it: no message is accepted into it
        self.refuse_while_stopping()
        self.refuse_while_quarantined(s)
        self.prompt_problem(s, frame.get("params"))
        refused = self.guard_problem()  # also for a prompt that goes straight to a live adapter, and for one that waits for its turn
        if refused:
            raise refused
        if s.turn is not None:  # a turn exists (queued, starting, running, requires_action): this prompt follows it (docs/ACP.md 6.4)
            return self.queue_prompt(s, client, frame, digest)
        event = self.record_client(s, client, frame, digest)
        if not s.title and carries_note(frame.get("params")):  # with our preferences note in it, a harness titles the task by the note: the user's own words name it
            own = user_title(frame.get("params"))
            if own:
                s.title, s.title_by_user = own, True
                self.host_event(s, "title", title=s.title)
        s.prompts += 1
        s.turn = {"seq": event["seq"], "started": self.clock.wall(), "request_id": frame["id"], "forwarded": False}
        s.queued_prompt = frame
        s.lc.open("prompt", id_key(frame["id"]))
        s.expiring = False
        if s.state in ("parked", "failed"):
            s.error, s.parked_at = None, None
            s.state, s.queue_reason = "queued", "device_busy"
            self.host_event(s, "queued", reason="device_busy")
            self.waiting.append(s)
            self.schedule()
        elif s.state == "idle":
            self.send_queued(s)
        self.save(s)
        return Reply(202, {"accepted": True, "seq": event["seq"]})

    def rpc_cancel(self, s, client, frame):
        event = self.record_client(s, client, frame)
        self.drop_queue(s, "cancelled")  # Stop means stop: the running turn and everything queued behind it
        if s.queued_prompt is not None:  # the prompt has not reached the agent yet: it never will
            self.abort_turn(s, "cancelled")
            if s.state == "queued":
                self.leave_queue(s)
                self.set_parked(s, None)
        elif s.state in ("running", "requires_action"):
            self.answer_pending_cancelled(s, client)
            self.send_cancel(s, "cancelled")
        self.save(s)
        return Reply(202, {"accepted": True, "seq": event["seq"]})

    def rpc_setting(self, s, client, frame, digest):
        self.refuse_while_stopping()
        method, params = frame["method"], frame.get("params")
        if not isinstance(params, dict):
            raise ApiError(400, "bad_request", "params must be an object")
        if method == "session/set_mode":
            if not s.modes:
                raise ApiError(400, "unsupported", "the adapter has no modes")
            if not isinstance(params.get("modeId"), str):
                raise ApiError(400, "bad_request", "modeId must be a string")
        else:
            if not s.config_options:
                raise ApiError(400, "unsupported", "the adapter has no config options")
            if not isinstance(params.get("configId"), str) or "value" not in params:
                raise ApiError(400, "bad_request", "configId and value are required")
        adapter = s.lc.live_adapter
        if s.state not in ("idle", "running", "requires_action") or adapter is None:
            raise ApiError(409, "not_ready", "the adapter is not running; send a prompt to reopen the session")
        self.refuse_if_crowded(adapter, method, dict(params, sessionId=s.acp["session_id"]))
        event = self.record_client(s, client, frame, digest)
        self.forward(s, adapter, method, dict(params, sessionId=s.acp["session_id"]), {"phone_id": frame["id"], "method": method,
                                                                                       "params": params})
        s.lc.open("setting", id_key(frame["id"]), phone_id=frame["id"], method=method)
        self.save(s)
        return Reply(202, {"accepted": True, "seq": event["seq"]})

    def refuse_if_crowded(self, adapter, method, params):
        """`429 busy` when the adapter has too many settings-style calls open or too much waiting for its stdin (docs/ACP.md section 9.6),
        before anything is recorded; the caller holds the lock, so the count is exact."""
        open_settings = sum(1 for call in adapter.calls.values()
                            if call.get("kind") == "forward" and call.get("method") != "session/prompt")
        outgoing = {"jsonrpc": "2.0", "id": adapter.next_id, "method": method, "params": params}
        size = len((dump(outgoing) + "\n").encode("utf-8", "replace"))  # the frame the writer will count, newline included
        if (open_settings >= SETTINGS_OUTSTANDING or adapter.queued_frames >= QUEUE_FRAMES
                or adapter.queued_bytes + size > QUEUE_BYTES):
            raise ApiError(429, "busy", "the adapter has too many requests waiting; try again shortly", retry_after=2)

    def rpc_steering(self, s, client, frame, digest):
        """`_session/steering` (docs/ACP.md section 6.5): a message into the running turn, forwarded as a settings-style call (one
        terminal answer). The checks run in the contract's order. The adapter's `outcome` is relayed as the response event."""
        self.refuse_while_stopping()
        refused = self.guard_problem()  # steering is new work for the adapter, as a prompt is
        if refused:
            raise refused
        params = frame.get("params")
        if s.acp.get("steering") is not True:
            raise ApiError(400, "unsupported", "the adapter does not take steering messages")
        self.prompt_problem(s, params, "_session/steering")
        adapter = s.lc.live_adapter
        if adapter is None or s.state not in ("running", "requires_action") or not (s.turn and s.turn.get("forwarded")):
            raise ApiError(409, "not_running", "no turn has been sent to the adapter; send a prompt instead")
        outgoing = self.steering_params(params, s.acp["session_id"])
        self.refuse_if_crowded(adapter, "_session/steering", outgoing)
        event = self.record_client(s, client, frame, digest)
        self.forward(s, adapter, "_session/steering", outgoing, {"phone_id": frame["id"], "method": "_session/steering", "params": params})
        s.lc.open("setting", id_key(frame["id"]), phone_id=frame["id"], method="_session/steering")
        self.save(s)
        return Reply(202, {"accepted": True, "seq": event["seq"]})

    # --- send next (docs/ACP.md section 6.4) ---------------------------------------------------------------------

    def queue_prompt(self, s, client, frame, digest):
        """A prompt that arrives while a turn exists waits for it: recorded with `queued:true`, an open request of the lifecycle (one
        terminal answer: the adapter's, once it is sent, or the synthesized one of drop_queue), not yet a turn."""
        if len(s.send_next) >= self.limits.send_next_max:
            raise ApiError(409, "queue_full", f"{self.limits.send_next_max} prompts already wait for the running turn")
        event = self.record_client(s, client, frame, digest, queued=True)
        s.prompts += 1
        s.send_next.append({"request_id": frame["id"], "seq": event["seq"], "since": self.clock.wall(), "frame": frame})
        s.lc.open("queued", id_key(frame["id"]))
        self.save(s)
        return Reply(202, {"accepted": True, "seq": event["seq"], "queued": True, "position": len(s.send_next)})

    def rpc_dequeue(self, s, client, frame):
        """`_phoneagent/dequeue {requestId}`: removes one queued prompt; `removed:false` when it is not (or no longer) queued."""
        params = frame.get("params")
        wanted = params.get("requestId") if isinstance(params, dict) else None
        if not valid_rpc_id(wanted):
            raise ApiError(400, "bad_request", "params.requestId must be the string or integer id of a queued prompt")
        event = self.record_client(s, client, frame)
        entry = next((e for e in s.send_next if id_key(e["request_id"]) == id_key(wanted)), None)
        if entry is not None:
            self.drop_queue(s, "dequeued", only=entry)
        self.save(s)
        return Reply(202, {"accepted": True, "seq": event["seq"], "removed": entry is not None})

    @staticmethod
    def queue_dropped_response(request_id, why):
        """The one answer of a queued prompt that is never sent (docs/ACP.md 5.3 rule 3a and 6.4)."""
        return {"jsonrpc": "2.0", "id": request_id,
                "result": {"stopReason": "cancelled", "_meta": {"phoneagent/synthesized": True, "phoneagent/queue_dropped": why}}}

    def drop_queue(self, s, why, stop_reason=None, only=None):
        """Drop the queued prompts (`only`: that one), in queue order, each with its one synthesized response and a host
        `queue_dropped {request_id, why[, stop_reason]}`. A prompt the lifecycle no longer lists as open was answered already."""
        dropped = [e for e in s.send_next if only is None or e is only]
        if not dropped:
            return
        s.send_next = [e for e in s.send_next if not any(e is d for d in dropped)]
        for entry in dropped:
            if not s.lc.settle("queued", id_key(entry["request_id"])):
                continue
            self.emit(s, "response", msg=self.queue_dropped_response(entry["request_id"], why))
            fields = {"request_id": entry["request_id"], "why": why}
            if stop_reason is not None:
                fields["stop_reason"] = stop_reason
            self.host_event(s, "queue_dropped", **fields)
        self.save(s)

    def start_next(self, s):
        """The turn ended normally: the first queued prompt becomes the turn, on the same adapter and the same slot, the state staying
        `running` (no idle in between). True if a turn is running now; False if its guard check ended it (docs/ACP.md 6.4)."""
        entry = s.send_next.pop(0)
        key = id_key(entry["request_id"])
        s.lc.settle("queued", key)
        s.turn = {"seq": entry["seq"], "started": self.clock.wall(), "request_id": entry["request_id"], "forwarded": False}
        s.queued_prompt = entry["frame"]
        s.lc.open("prompt", key)
        s.state = "running"
        self.send_queued(s, from_queue=True)
        return s.turn is not None

    def answer_pending(self, s, client, frame, digest):
        request_id = frame.get("id")
        if not isinstance(request_id, str):
            raise ApiError(400, "bad_request", "a response answers a request id like a7")
        entry = s.pending.get(request_id)
        if entry is None:
            if request_id in s.answered or re.fullmatch(r"a[0-9]+", request_id) and int(request_id[1:]) <= s.next_request:
                # First answer wins (docs/ACP.md section 7), also when the second one is the same bytes.
                raise ApiError(409, "already_answered", "that request is no longer waiting for an answer")
            raise ApiError(400, "bad_request", "no such request")
        result, error = frame.get("result"), frame.get("error")
        if (result is None) == (error is None):
            raise ApiError(400, "bad_request", "a response needs a result or an error")
        if error is not None:
            if not isinstance(error, dict):
                raise ApiError(400, "bad_request", "error must be an object")
            outcome = "error"
        elif entry["kind"] == "permission":
            outcome = self.permission_outcome(entry, result)
        else:
            action = result.get("action") if isinstance(result, dict) else None
            if action not in ("accept", "decline", "cancel"):
                raise ApiError(400, "bad_request", "action must be accept, decline or cancel")
            outcome = action
        event = self.record_client(s, client, frame)
        adapter = entry["adapter"]
        reply = {"jsonrpc": "2.0", "id": entry["adapter_id"]}
        reply.update({"error": error} if error is not None else {"result": result})
        self.deliver(adapter, reply)
        self.resolve_pending(s, request_id, client, outcome, event["seq"], digest)
        self.save(s)
        return Reply(202, {"accepted": True, "seq": event["seq"]})

    @staticmethod
    def permission_outcome(entry, result):
        outcome = result.get("outcome") if isinstance(result, dict) else None
        kind = outcome.get("outcome") if isinstance(outcome, dict) else None
        if kind == "cancelled":
            return "cancelled"
        if kind != "selected":
            raise ApiError(400, "bad_request", "outcome must be cancelled or selected")
        options = (entry["frame"].get("params") or {}).get("options")
        known = [o.get("optionId") for o in options if isinstance(o, dict)] if isinstance(options, list) else []
        if outcome.get("optionId") not in known:
            raise ApiError(400, "bad_option", "optionId is not one of the request's options")
        return str(outcome["optionId"])

    def resolve_pending(self, s, request_id, client, outcome, seq=None, digest=None):
        self.drop_pending(s, request_id)
        if digest:
            s.answered[request_id] = {"digest": digest, "seq": seq}
            while len(s.answered) > ANSWER_LIMIT:
                s.answered.popitem(last=False)
        self.host_event(s, "request_resolved", request_id=request_id, by=client, outcome=outcome)
        if not s.pending and s.state == "requires_action":
            s.state = "running" if s.turn else "idle"
            s.last_output = self.clock.mono()
            if s.state == "idle":
                s.idle_since = self.clock.mono()
        self.cond.notify_all()

    def answer_pending_cancelled(self, s, client):
        """The spec's one case where the broker answers for the user: a cancel (docs/ACP.md section 6.2)."""
        for request_id, entry in list(s.pending.items()):
            self.deliver(entry["adapter"], {"jsonrpc": "2.0", "id": entry["adapter_id"], "result": self.cancelled_result(entry)})
            self.resolve_pending(s, request_id, client, "cancelled")

    @staticmethod
    def cancelled_result(entry):
        return {"outcome": {"outcome": "cancelled"}} if entry["kind"] == "permission" else {"action": "cancel"}

    def send_cancel(self, s, reason):
        """session/cancel to the adapter; the cancel grace starts. Everything queued behind the turn is dropped (docs/ACP.md 6.4)."""
        self.drop_queue(s, "closed" if s.close_requested else "cancelled")  # a cancel, a stall escalation, an expiry: all of it stops
        adapter = s.lc.live_adapter
        if adapter and s.acp["session_id"] and not (s.turn and s.cancel):  # one cancel per turn is forwarded
            self.deliver(adapter, {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": s.acp["session_id"]}})
        if s.turn and not s.cancel:
            s.cancel = {"since": self.clock.mono(), "reason": reason}

    # --- sending to the adapter ---------------------------------------------------------------------------------

    def deliver(self, adapter, frame):
        """The one enqueue point of everything sent to an adapter: at most QUEUE_FRAMES frames and QUEUE_BYTES bytes wait for its stdin.
        A frame beyond that, a single frame larger than QUEUE_BYTES on an empty queue included (R5-4-09), is dropped and the adapter is stopped through its lifecycle (TERM, the grace, KILL of its scope, confirmed
        or quarantined, as any other stop): it does not read what it must be answered, a reply it needs can no longer be sent, and one
        that also ignores SIGTERM must not be left running."""
        if adapter is not None:
            data = (dump(frame) + "\n").encode("utf-8", "replace")
            with adapter.queue_lock:
                if adapter.overflowed or adapter.queued_frames + 1 > QUEUE_FRAMES or adapter.queued_bytes + len(data) > QUEUE_BYTES:
                    first, adapter.overflowed = not adapter.overflowed, True
                else:
                    first = None
                    adapter.queued_frames += 1
                    adapter.queued_bytes += len(data)
            if first is None:
                adapter.outbox.put(data)
            elif first:  # the lock of the caller is held, and the stop is the lifecycle's: it runs on a thread of its own
                self.log(f"acp adapter {adapter.pid}: its stdin does not drain; stopping it")
                threading.Thread(target=self.stdin_stalled, args=(adapter.session, adapter), daemon=True, name="acp-stdin-overflow").start()

    def stdin_stalled(self, s, adapter):
        """The adapter does not drain its stdin (deliver's first overflow): a protocol error that ends it, a stop through its lifecycle."""
        with self.cond:  # a late thread: the event and the stop only count while this adapter is still the live one (FC5-2-01)
            s.lc.completion(adapter, lambda: self.protocol_error(s, adapter, "its stdin does not drain", end=True), starting=False)

    def forward(self, s, adapter, method, params, bookkeeping):
        call_id = adapter.next_id
        adapter.next_id += 1
        adapter.calls[call_id] = dict(bookkeeping, kind="forward")
        self.deliver(adapter, {"jsonrpc": "2.0", "id": call_id, "method": method, "params": params})

    def send_queued(self, s, from_queue=False):
        """The prompt that waited for the adapter goes out now."""
        frame = s.queued_prompt
        s.queued_prompt = None
        adapter = s.lc.live_adapter
        if frame is None or adapter is None:
            return
        blocked = self.guard_problem()  # the guard went down between the prompt and the adapter being ready
        if blocked:
            self.end_turn(s, "error", {"code": "guard_not_active", "message": blocked.message})
            return
        s.turn["forwarded"] = True
        s.turn["started"] = self.clock.wall()
        s.state, s.error, s.queue_reason = "running", None, None
        s.last_output = self.clock.mono()
        s.cancel = None
        s.turn_text.reset()
        self.host_event(s, "turn_started", request_id=frame["id"], **({"from_queue": True} if from_queue else {}))
        params = dict(frame["params"], sessionId=s.acp["session_id"])
        self.forward(s, adapter, "session/prompt", params, {"phone_id": frame["id"], "method": "session/prompt"})

    # --- slots, launch and stop: the session's side of its Lifecycle ---------------------------------------------------

    def leave_queue(self, s):
        if s in self.waiting:
            self.waiting.remove(s)

    def hook(self, name, lifecycle, info):
        """Test seam: a callable in `hooks` runs at launch_returned (the launch is back, nothing applied yet), stop_start and
        stop_end (on the stop's worker), retry_timer (a timer retry begins) and delete_wait (a delete is about to wait). Never
        called under the lock, so a test may block in it."""
        function = self.hooks.get(name)
        if function:
            function(lifecycle, info)

    def schedule(self):
        """Give free slots to the waiting sessions (none once shutdown began); park the least recently used idle adapter for the
        first that waits."""
        if self.stopping:
            return
        for s in list(self.waiting):
            if s.lc.state != Lifecycle.GONE or s.lc.deleting:
                continue  # its own old adapter is still being launched or stopped: one adapter per session at a time
            if len(self.live) + len(self.unowned) < self.limits.live_adapters:  # an unexplained scope holds a slot too
                self.waiting.remove(s)
                self.begin_start(s)
                continue
            victims = [v for v in self.sessions.values() if v.state == "idle" and not v.pending and v.lc.state == Lifecycle.LIVE
                       and not v.turn]
            if victims:
                self.park(min(victims, key=lambda v: v.last_active), "limit")
            break

    def begin_start(self, s):
        try:
            started = s.lc.start()
        except OSError as error:  # the ownership record could not be written: nothing was launched
            self.log(f"acp: session {s.id}: not started, the ownership record was not written: {fault(error)}")
            self.fail_state(s, "adapter_start_failed", "the session's state could not be saved")
            return
        if started:
            s.state, s.queue_reason = "starting", None
            s.starting_since = self.clock.mono()

    def launch(self, s, epoch):
        """The launch itself: on the lifecycle's worker, never under the lock. (Adapter, None), or (None, (code, message))."""
        try:
            blocked = self.guard_problem()
            if blocked:
                return None, ("guard_not_active", blocked.message)
            argv, reason = self.resolve(s.harness)
            if not argv:
                raise OSError(reason)
            spec = Spec(s.id, epoch, argv, str(s.work), s.lc.marker, self.agent_env(s.id, s.harness))
            return Adapter(self.launcher.start(spec), epoch, s), None
        except Exception as error:
            self.log(f"acp: session {s.id}: adapter did not start: {fault(error)}")
            return None, ("adapter_start_failed", "the adapter could not be started")

    def run_adapter(self, s, adapter):
        """The lifecycle adopted the launched adapter: its threads start (under the lock, they only start)."""
        adapter.threads = True
        self.host_event(s, "adapter_started", epoch=adapter.epoch, pid_alive=True)
        for target, name in ((self.reader, "read"), (self.stderr_pump, "err"), (self.writer, "write"), (self.supervise, "wait")):
            threading.Thread(target=target, args=(s, adapter), daemon=True, name=f"acp-{name}-{s.id}").start()

    def run_handshake(self, s, adapter):
        try:
            self.handshake(s, adapter)
        except Exception as error:
            self.log(f"acp: session {s.id}: start failed: {fault(error)}")
            self.handshake_failed(s, adapter, "adapter_start_failed", "the adapter failed while starting")

    def discard(self, adapter):
        """A launch result of an epoch the lifecycle no longer waits for: stopped, never published."""
        self.log("acp: a launch result of a retired epoch; stopping it")
        threading.Thread(target=self.reap, args=(adapter,), daemon=True, name="acp-stop-retired").start()

    def reap(self, adapter, retry=False):
        """The stop of an adapter, on a worker and never under the lock: the signal first (TERM, the grace, KILL), the pipes
        after (closing a pipe a thread is blocked in would delay the signal). True once its scope is confirmed stopped.
        `retry`: the signal and the pipes are done, only the confirmation is asked again."""
        proc = adapter.proc
        if not retry:
            if proc.wait(0) is None:
                proc.terminate()
                if proc.wait(self.limits.term_grace) is None:
                    proc.kill()
                    proc.wait(5)
            if adapter.threads and not (adapter.reader_done.wait(2.0) and adapter.err_done.wait(2.0)):
                proc.stop()  # something holds a pipe open: the scope stop kills it
                adapter.reader_done.wait(2.0)
                adapter.err_done.wait(2.0)
        contained = bool(proc.stop())
        if not retry:
            proc.close()
        return contained

    def set_parked(self, s, why):
        s.state, s.parked_at, s.queue_reason = "parked", self.clock.wall(), None
        s.expiring = s.close_requested = False
        s.transcript_cache = None  # a parked session keeps no compacted copy of its log in memory
        if why:
            self.host_event(s, "parked", why=why)
        self.cond.notify_all()

    def park(self, s, why):
        """Stop an idle adapter; the session stays and a prompt reopens it."""
        self.set_parked(s, why)
        s.close_requested = False
        s.lc.stop("park")
        s.log.drop()
        self.save(s)

    def fail_state(self, s, code, message):
        s.state, s.error, s.parked_at = "failed", {"code": code, "message": message}, None
        self.abort_turn(s, "error", {"code": code, "message": message})

    def handshake_failed(self, s, adapter, code, message):
        """A start failure the handshake of `adapter` reports, from its own thread: the lifecycle applies it only while that epoch is
        the one starting."""
        self.hook("handshake_failure", s.lc, adapter.epoch)
        s.lc.fail_start(adapter.epoch, code, message)

    def guard_problem(self):
        """An ApiError if the LAN guard rule forbids running an adapter now (agentd's guard_blocks_jobs: block_lan is on and the
        guard is not confirmed on), else None."""
        check = getattr(self.host, "guard_blocks", None)
        if check and check():
            return ApiError(503, "guard_not_active",
                            "the LAN guard is on but not active, so no session starts or takes a prompt until it is")
        return None

    @staticmethod
    def refuse_while_quarantined(s):
        if s.lc.suspect:
            raise ApiError(409, "not_stopped", "the old adapter could not be confirmed stopped; try again later")

    def wait_stop(self, lifecycle, seconds=20):
        """The caller holds the lock: wait (bounded) until the stop that is running has ended."""
        end = time.monotonic() + seconds
        while lifecycle.state == Lifecycle.STOPPING and time.monotonic() < end and not self.stopping:
            self.cond.wait(0.05)

    def settle_open(self, s, reason, info):
        """The session's side of a transition into stopping (docs/ACP.md 9.7): every open request is answered exactly once, now,
        before the stop runs. Settings calls get the synthesized error, pending requests are lost, the phone's prompt is ended
        by `reason`. A request is answered only while the lifecycle still lists it, so nothing is answered twice."""
        lc, error = s.lc, info.get("error")
        if reason == "shutdown":  # agentd stops with a turn and a queue: what waited behind the turn is dropped as a restart drops it
            self.drop_queue(s, "host_restarted")
        if reason == "forced":
            if s.turn:
                self.end_turn(s, info["stop_reason"])
            self.host_event(s, "cancel_forced")
        announced = reason == "shutdown" and s.state not in ("parked", "failed") and bool(s.turn or s.pending or lc.requests_of("setting"))
        if announced:  # a restart says host_restarted first, then loses the pending requests: nothing is left for it to answer
            self.host_event(s, "host_restarted")
            self.lose_pending(s)
        for key, call in lc.requests_of("setting"):
            lc.settle("setting", key)
            self.emit(s, "response", msg=self.ended_call_response(call["phone_id"]))
        if lc.adapter is not None:
            lc.adapter.calls.clear()
        self.lose_pending(s)
        if reason in ("exit", "protocol_error"):
            if s.state == "starting":
                self.fail_state(s, "adapter_start_failed", "the adapter exited while starting")
            else:
                fields = {"during_turn": s.turn is not None}
                code = info.get("code")
                if code is not None and code >= 0:
                    fields["code"] = code
                elif code is not None:
                    fields["signal"] = -code
                self.host_event(s, "adapter_exited", **fields)
                if s.turn:
                    self.end_turn(s, "adapter_exited")
                if s.state not in ("failed", "parked"):
                    self.set_parked(s, None)
        elif reason == "start_failed":
            if s.state == "starting":
                self.fail_state(s, error["code"], error["message"])
        elif reason == "quarantine":
            self.abort_turn(s, "error", error)
        elif reason == "shutdown":
            self.abort_turn(s, "host_restarted")
            if announced:
                self.set_parked(s, None)
        elif reason in ("park", "close", "delete"):
            self.abort_turn(s, "cancelled")
            if reason == "delete" and s.state not in ("failed", "parked"):  # a refused delete leaves a parked session behind
                self.set_parked(s, None)

    def quarantined(self, s, epoch):
        """A stop could not be confirmed: the session keeps its slot and shows failed/not_stopped until one is (docs/ACP.md 9.6)."""
        self.leave_queue(s)
        message = "the adapter could not be confirmed stopped; its processes may still run"
        self.settle_open(s, "quarantine", {"error": {"code": "not_stopped", "message": message}})  # a prompt that waited is answered
        self.host_event(s, "uncontained", epoch=epoch)
        s.state, s.parked_at, s.queue_reason = "failed", None, None
        s.error = {"code": "not_stopped", "message": message}
        s.transcript_cache = None
        s.log.drop()
        self.save(s)
        self.cond.notify_all()

    def gone(self, s, was_quarantined, epoch):
        """The lifecycle reached gone: its slot is free. A quarantine that is now confirmed ends (the session is parked); the
        waiting sessions are scheduled."""
        if was_quarantined:
            self.host_event(s, "contained", epoch=epoch)
            if s.state == "failed" and (s.error or {}).get("code") == "not_stopped":
                s.state, s.error, s.parked_at = "parked", None, self.clock.wall()
        if s.state in ("parked", "failed"):
            s.log.drop()  # a parked session keeps no index of its log in memory
        self.save(s)
        self.cond.notify_all()
        self.schedule()

    def adopt_uncontained(self, stuck):
        """The startup containment result (docs/ACP.md 9.7): `stuck` is {session id: [unit, …]} of the scopes the start sweep could
        not confirm stopped, {} when it confirmed all, None when it could not run. A session whose record says a scope may exist (or
        cannot be read) stays quarantined until a result confirms it; one with survivors is quarantined with their names persisted.
        A scope of an id without a session is held as unowned (its names persisted, a slot counted) until a stop confirms it."""
        with self.lock:
            known = stuck or {}
            now = self.clock.mono()
            for session_id, units in known.items():
                if session_id in self.sessions:
                    continue
                held = self.unowned.get(session_id)
                merged = sorted(set(units) | set(held["units"] if held else ()))
                path = self.dir / "unowned" / f"{session_id}.json"
                try:  # the names are on disk before they are relied on
                    path.parent.mkdir(parents=True, exist_ok=True)
                    atomic_write(path, dump({"v": 1, "units": merged}).encode())
                except OSError as error:
                    self.log(f"acp: unowned scope record {session_id}: {fault(error)}")
                self.unowned[session_id] = {"units": merged, "path": path, "retry_at": now + STUCK_RETRY_SECONDS, "tries": 0, "busy": False}
            for session_id in list(self.unowned):
                if stuck is None:
                    self.unowned[session_id]["retry_at"] = now  # the sweep could not say: ask again at once
                elif session_id not in known and not self.unowned[session_id]["busy"]:
                    self.forget_unowned(session_id)  # the sweep found nothing of it
            for s in list(self.sessions.values()):
                s.lc.adopt(None if stuck is None else known.get(s.id, []))
            for owner in self.probe_owners.values():  # a probe's scope is asked about at once, whatever the sweep said
                owner["retry_at"] = now
            self.schedule()

    def forget_unowned(self, session_id):
        """The record goes first; only then the owner. False if the record could not be removed (the owner stays, retried)."""
        owner = self.unowned.get(session_id)
        try:
            if owner is not None:
                pathlib.Path(owner["path"]).unlink(missing_ok=True)
        except OSError as error:
            self.log(f"acp: unowned scope record {session_id}: {fault(error)}")
            return False
        self.unowned.pop(session_id, None)
        return True

    def unowned_retry(self, session_id):
        owner = self.unowned.get(session_id)
        handle = ScopeHandle(owner["units"], self.host, session=None if owner["units"] else session_id)
        try:
            confirmed = bool(handle.stop())
        except Exception as error:
            self.log(f"acp: unowned scope {session_id}: {fault(error)}")
            confirmed = False
        with self.lock:
            owner = self.unowned.get(session_id)
            if owner is None:
                return
            owner["busy"] = False
            if confirmed and self.forget_unowned(session_id):
                self.schedule()  # the slot it held is free
            else:
                owner["retry_at"] = self.clock.mono() + STUCK_RETRY_SECONDS

    def load_unowned(self):
        """Scopes of ids without a session that an earlier startup named and nothing confirmed since: still held."""
        directory = self.dir / "unowned"
        for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
            try:
                units = json.loads(path.read_text())["units"]
                units = units if isinstance(units, list) and all(isinstance(unit, str) for unit in units) else []
            except (OSError, ValueError, KeyError, TypeError):
                units = []  # unreadable: every scope of that id is asked about
            self.unowned[path.stem] = {"units": units, "path": path, "retry_at": self.clock.mono(), "tries": 0, "busy": False}

    def lose_pending(self, s):
        """Requests the adapter left open will never be answered: one request_lost each."""
        for request_id in list(s.pending):
            s.lc.settle("pending", request_id)
            self.host_event(s, "request_lost", request_id=request_id)
        s.pending.clear()

    def drop_pending(self, s, request_id):
        s.lc.settle("pending", request_id)
        return s.pending.pop(request_id, None)

    def abort_turn(self, s, stop_reason, error=None):
        """End the turn of a prompt that never got to run (or has to stop now)."""
        s.queued_prompt = None
        if s.turn:
            self.end_turn(s, stop_reason, error)

    SYNTHESIZED_TEXT = {"adapter_exited": "the adapter exited during the turn", "adapter_stalled": "the adapter stopped answering",
                        "host_restarted": "the host restarted during the turn", "error": "the turn could not be run"}

    def synthesized_response(self, turn, stop_reason, error, extra=None):
        """The answer to the phone's prompt when the host, not the adapter, ends the turn: every request that expects an
        answer gets exactly one response event (docs/ACP.md section 5.3)."""
        frame = {"jsonrpc": "2.0", "id": turn["request_id"]}
        if stop_reason == "cancelled":
            frame["result"] = {"stopReason": "cancelled", "_meta": {"phoneagent/synthesized": True}}
        else:
            data = {"synthesized": True, "stop_reason": stop_reason, **(extra or {})}
            code = -32603
            if isinstance(error, dict) and error.get("code") == "auth_required":
                code, data["code"] = -32000, "auth_required"
            text = (error.get("message") if isinstance(error, dict) else None) or self.SYNTHESIZED_TEXT.get(stop_reason, "the turn ended")
            frame["error"] = {"code": code, "message": str(text)[:200], "data": data}
        return frame

    def end_turn(self, s, stop_reason, error=None, usage=None, answered=False, extra=None, keep_queue=False, recovered=False):
        turn = s.turn
        if turn is None:
            return
        ended = self.clock.wall()
        owed = s.lc.settle("prompt", id_key(turn["request_id"]))  # the one answer: a request the lifecycle no longer lists was answered
        if owed and not answered:  # the response event comes before turn_ended
            self.emit(s, "response", msg=self.synthesized_response(turn, stop_reason, error, extra))
        fields = {"request_id": turn["request_id"], "stop_reason": stop_reason}
        if error:
            fields["error"] = error
        # The asks flag (docs/ACP.md 8A): only a normal end of a turn this process ran is classified (a recovered one has lost its text). The
        # event and last_turn carry the tier and the names of the rules that fired, never any text.
        text = s.turn_text.take()
        classified = stop_reason == "end_turn" and not recovered
        asks, signals = acp_asks.classify(text) if classified else (None, [])
        if classified:
            fields["asks"], fields["asks_signals"] = asks, signals
        self.host_event(s, "turn_ended", **fields)
        s.last_turn = {"seq": turn["seq"], "stop_reason": stop_reason, "started": turn["started"], "ended": ended,
                       "seconds": round(max(0.0, ended - turn["started"]), 3), "usage": usage, "error": error}
        if classified:  # the keys exist only on a classified turn: a client reads their presence as "the host looked at this one"
            s.last_turn["asks"], s.last_turn["asks_signals"] = asks, signals
        s.turn, s.cancel = None, None
        if not keep_queue:  # any end but a normal one that goes on with the queue drops it (docs/ACP.md 6.4)
            self.drop_queue(s, "turn_ended", stop_reason)

    def force(self, s):
        """CANCEL_GRACE ran out: the adapter's tree is stopped and the turn ends (docs/ACP.md section 9.5)."""
        why = "closed" if s.close_requested else ("expired" if s.expiring else None)
        self.drop_queue(s, "cancelled")
        s.lc.stop("forced", stop_reason=s.cancel["reason"])  # answers the turn, the lost requests and the settings calls
        self.set_parked(s, why)
        s.close_requested = False
        s.log.drop()
        self.save(s)

    def expire(self, s, request_id):
        """The pending request is 24 h old (PENDING_TTL): answered cancelled, then the session ends its turn or parks."""
        entry = s.pending.get(request_id)
        if entry is None:
            return
        self.deliver(entry["adapter"], {"jsonrpc": "2.0", "id": entry["adapter_id"], "result": self.cancelled_result(entry)})
        self.drop_pending(s, request_id)
        self.host_event(s, "request_expired", request_id=request_id)
        s.expiring = True
        if s.turn:
            if not s.pending and s.state == "requires_action":
                s.state = "running"
            self.send_cancel(s, "cancelled")
        elif not s.pending and s.lc.live_adapter:
            self.park(s, "expired")
        self.save(s)
        self.cond.notify_all()

    # --- the handshake (docs/ACP.md section 9.1 and 9.3) ------------------------------------------------------------

    def call(self, s, adapter, method, params, deadline=None):
        """A request of the broker's own; the adapter's response frame, or None if it died or `deadline` (broker clock; default: the
        start time of the session) ran out."""
        with self.lock:
            call_id = adapter.next_id
            adapter.next_id += 1
            entry = adapter.calls[call_id] = {"kind": "internal", "event": threading.Event(), "response": None}
            self.deliver(adapter, {"jsonrpc": "2.0", "id": call_id, "method": method, "params": params})
            deadline = s.starting_since + self.limits.start_timeout if deadline is None else deadline
        while not entry["event"].wait(0.05):
            if adapter.exited.is_set() or adapter.retired or self.clock.mono() >= deadline:
                break
        with self.lock:
            if adapter.calls.pop(call_id, None) is not None:
                adapter.abandoned.add(call_id)  # nobody waits for it now: the adapter may still answer
        return entry["response"]

    @staticmethod
    def rpc_error_text(response):
        error = response.get("error") if response else None
        code = error.get("code") if isinstance(error, dict) else None
        return (error_reason(error) if isinstance(error, dict) else "") or f"the adapter answered with an error (code {code})"

    def handshake(self, s, adapter):
        lc, dropped = s.lc, Lifecycle.DROPPED

        def failed(code, message):
            self.handshake_failed(s, adapter, code, message)
            return False

        init = self.call(s, adapter, "initialize", {
            "protocolVersion": PROTOCOL_VERSION, "clientCapabilities": self.client_capabilities(s.features),
            "clientInfo": {"name": "phoneagent-broker", "version": BROKER_VERSION}})
        if init is None:
            return failed("adapter_start_timeout", "the adapter did not answer initialize in time") \
                if not adapter.exited.is_set() else None
        if isinstance(init.get("error"), dict):
            auth = init["error"].get("code") == -32000
            return failed("auth_required" if auth else "adapter_start_failed",
                          "the adapter needs a sign-in" if auth else self.rpc_error_text(init))
        result = init.get("result") if isinstance(init.get("result"), dict) else {}
        if result.get("protocolVersion") != PROTOCOL_VERSION:
            return failed("unsupported_protocol", "the adapter does not speak ACP version 1")
        caps = sanitize(result.get("agentCapabilities") if isinstance(result.get("agentCapabilities"), dict) else {}, [0])
        info = result.get("agentInfo") if isinstance(result.get("agentInfo"), dict) else {}
        meta = result.get("_meta") if isinstance(result.get("_meta"), dict) else {}
        steering = isinstance(meta.get("steering"), dict) and meta["steering"].get("supported") is True  # `_session/steering` (docs/ACP.md 6.5)

        def initialized():
            s.acp.update(protocol_version=PROTOCOL_VERSION, agent_capabilities=caps, steering=steering)
            s.auth_methods = sanitize(result.get("authMethods") if isinstance(result.get("authMethods"), list) else [], [0])
            s.agent_info = {"name": str(info.get("name") or s.harness)[:80], "version": acp_redact.redact(str(info.get("version") or ""))[:40] or None}
            known = {"options": copy.deepcopy(s.config_options), "mode": (s.modes or {}).get("currentModeId")}  # the last known settings
            for config_id, value in s.unrestored.items():  # what the phone chose beats what an adapter on its defaults reports
                held = [o for o in known["options"] or [] if isinstance(o, dict) and o.get("id") == config_id]
                if held:
                    held[0]["currentValue"] = value
                else:
                    known["options"] = (known["options"] or []) + [{"id": config_id, "currentValue": value, **({"type": "boolean"} if isinstance(value, bool) else {})}]
            return s.acp["session_id"], known
        got = lc.completion(adapter, initialized)
        if got is dropped:
            return
        existing, known = got
        params = {"cwd": str(s.work), "mcpServers": []}
        if s.harness in PAD_HARNESSES and s.pad.is_dir():  # on EVERY session/new, resume and load: a revival rebuilds the system prompt from what it is given
            params["additionalDirectories"] = [str(s.pad)]
        if existing is None:
            session = self.new_session(s, adapter, params)
            if session is None:
                return
        else:
            revive_from = self.clock.mono()  # the end of initialize: what the user waits for the old conversation counts from here
            how = None
            resume = isinstance(caps.get("sessionCapabilities"), dict) and caps["sessionCapabilities"].get("resume") is not None
            order = [("session/resume", resume), ("session/load", caps.get("loadSession") is True)]  # docs/ACP.md 9.3: resume first
            if self.revive_first == "load":
                order.reverse()
            offered = timed_out = False
            for method, wanted in order:
                if not wanted:
                    continue
                offered = True
                adapter.discard = method == "session/load"
                now = self.clock.mono()
                # a revival call that does not answer is a failed call: bounded by revive_wait and by what is left of the start budget
                response = self.call(s, adapter, method, dict(params, sessionId=existing),
                                     deadline=min(now + self.limits.revive_wait, s.starting_since + self.limits.start_timeout))
                if lc.completion(adapter, lambda: True) is dropped:
                    return
                if response and isinstance(response.get("result"), dict):
                    adapter.discard = False
                    how, session = method.split("/")[1], response["result"]
                    break
                if response and isinstance(response.get("error"), dict) and response["error"].get("code") == -32000:
                    adapter.discard = False
                    return failed("auth_required", "the adapter needs a sign-in")
                if response is None and not adapter.exited.is_set():
                    timed_out = True  # the call is abandoned; an abandoned load's replay stays discarded (discard) until session/new has answered, then stale_session drops it
                    adapter.stale_session = existing
                else:
                    adapter.discard = False
            if how is None:
                why = "revive_timeout" if timed_out else "revive_failed" if offered else "not_offered"
                session = self.new_session(s, adapter, params)
                adapter.discard = False
                if session is None:
                    return

                def reset():
                    s.acp["context_reset"] = True
                    self.host_event(s, "context_reset", why=why)
                if lc.completion(adapter, reset) is dropped:
                    return
                how = "new"

            seconds = round(max(0.0, self.clock.mono() - revive_from), 2)

            def revived():
                self.host_event(s, "revived", how=how, seconds=seconds)
                if how != "new":
                    self.take_session(s, session, keep=True)
                if how == "load":  # a resume answer carries no _meta (Vibe 3.0.4), a new one was recorded by new_session
                    self.trust_event(s, session, "load")
            if lc.completion(adapter, revived) is dropped:
                return
        if existing is None:
            refused = self.apply_config(s, adapter)
        else:
            refused = self.restore_settings(s, adapter, known, isinstance(session.get("configOptions"), list))
        if refused is dropped:
            return

        def ready():
            s.state, s.error, s.queue_reason = "idle", None, None
            s.idle_since = s.last_output = s.last_active = self.clock.mono()
            self.host_event(s, "session_ready")
            if refused and s.queued_prompt is not None:  # the model is not what the session had: the prompt does not go out
                s.queued_prompt = None
                self.end_turn(s, "error", {"code": "config_failed", "message": f"the model could not be restored: {refused}"},
                              extra={"config_failed": "model"})
            elif s.queued_prompt is not None:
                self.send_queued(s)
            self.save(s)
            self.cond.notify_all()
        lc.completion(adapter, ready)

    def new_session(self, s, adapter, params):
        response = self.call(s, adapter, "session/new", params)

        def adopt():
            if response is None:
                if not adapter.exited.is_set():
                    s.lc.stop("start_failed", error={"code": "adapter_start_timeout",
                                                     "message": "the adapter did not answer session/new in time"})
                return None
            if isinstance(response.get("error"), dict):
                auth = response["error"].get("code") == -32000
                s.lc.stop("start_failed", error={"code": "auth_required" if auth else "adapter_start_failed",
                                                 "message": "the adapter needs a sign-in" if auth else self.rpc_error_text(response)})
                return None
            result = response.get("result")
            if not isinstance(result, dict) or not isinstance(result.get("sessionId"), str) or not 0 < len(result["sessionId"]) <= HARNESS_ID_LIMIT:
                s.lc.stop("start_failed", error={"code": "adapter_start_failed",
                                                 "message": "the adapter's session/new answer has no sessionId"})
                return None
            s.acp["session_id"] = result["sessionId"]
            self.take_session(s, result)
            self.trust_event(s, result, "new")
            return result
        got = s.lc.completion(adapter, adopt)
        return None if got is Lifecycle.DROPPED else got

    def trust_event(self, s, result, method):
        """host workspace_trust {status, method}: Vibe's verdict on the folder, `_meta.workspace_trust.status` of its session/new and
        session/load answers (docs/ACP.md 6.9). Nothing is recorded when the adapter sends none."""
        meta = result.get("_meta") if isinstance(result, dict) else None
        trust = meta.get("workspace_trust") if isinstance(meta, dict) else None
        status = trust.get("status") if isinstance(trust, dict) else None
        if status in WORKSPACE_TRUST_STATUSES:  # a fixed vocabulary: an adapter's own string never becomes a host event
            self.host_event(s, "workspace_trust", status=status, method=method)

    def take_session(self, s, result, keep=False):
        """modes and configOptions from a session/new, load or resume result. keep: a load or resume answer that leaves one out
        says nothing about it, so the last known one stays."""
        modes = result.get("modes")
        if isinstance(modes, dict) or not keep:
            s.modes = sanitize(modes, [0]) if isinstance(modes, dict) else None
        options = result.get("configOptions")
        if isinstance(options, list) or not keep:
            s.config_options = sanitize(options, [0]) if isinstance(options, list) else None

    def restore_settings(self, s, adapter, known, reported_now=True):
        """After a revival and before the pending prompt: every option (and the mode) that the adapter reports differently from the
        last known value is set back (docs/ACP.md section 9.3, the D11 incident: an adapter may come back on its own default
        model). host config_restored {id, from, to} only when the adapter then reports the wanted value, else config_failed {id,
        error}. A model that cannot be put back is fatal for the pending prompt: the reason is returned and the prompt is not
        sent (review S3-01); for any other option the prompt is still sent. `reported_now`: this epoch's revival result carried
        configOptions; if not, nothing the previous epoch left in s.config_options counts as the adapter's value: the remembered
        model is set explicitly and must be confirmed by the answer's own configOptions (review C-01). Every change of the
        session is a completion of `adapter` (Lifecycle.completion): Lifecycle.DROPPED when its epoch is no longer the current one."""
        lc, dropped = s.lc, Lifecycle.DROPPED
        got = lc.completion(adapter, lambda: (
            {o["id"]: o for o in (s.config_options or []) if isinstance(o, dict) and isinstance(o.get("id"), str)} if reported_now else {},
            s.acp["session_id"]))
        if got is dropped:
            return dropped
        reported, session_id = got
        refused = []
        options = [o for o in known["options"] or [] if isinstance(o, dict) and isinstance(o.get("id"), str) and "currentValue" in o]
        if not reported_now:  # only the model can be asked for blind
            options = [o for o in options if o["id"] == "model"]
            if not options and isinstance(s.config_values.get("model"), str):
                options = [{"id": "model", "currentValue": s.config_values["model"]}]
        for option in options:
            have = reported.get(option["id"])
            if reported_now and have is not None and have.get("currentValue") == option["currentValue"]:
                continue
            want, why = option["currentValue"], None
            if reported_now and have is None:
                why = "the option is no longer offered"
            else:
                params = {"sessionId": session_id, "configId": option["id"]}
                params.update({"type": "boolean", "value": want} if option.get("type") == "boolean" else {"value": want})
                response = self.call(s, adapter, "session/set_config_option", params)

                def answered(response=response, option=option, want=want):
                    result = response.get("result") if response else None
                    if not isinstance(result, dict):
                        return "the adapter refused it" if response else "no answer"
                    listed = isinstance(result.get("configOptions"), list)
                    if listed:
                        s.config_options = sanitize(result["configOptions"], [0])
                    now = next((o.get("currentValue") for o in s.config_options or []
                                if isinstance(o, dict) and o.get("id") == option["id"]), None) if listed or reported_now else None
                    if not listed and not reported_now:
                        return "the adapter did not report its model"
                    if now != want:  # not what the adapter reports now: never say it was restored
                        return "the adapter did not take the value"
                    return None
                why = lc.completion(adapter, answered)
                if why is dropped:
                    return dropped

            def apply(option=option, have=have, want=want, why=why):
                if why is None:
                    self.host_event(s, "config_restored", id=option["id"], **{"from": have.get("currentValue") if have else None, "to": want})
                else:
                    self.host_event(s, "config_failed", id=option["id"], error=why)
                    if option["id"] == "model" and not refused:
                        refused.append(why)
                        s.unrestored["model"] = want
            if lc.completion(adapter, apply) is dropped:
                return dropped
        got = lc.completion(adapter, lambda: ((s.modes or {}).get("currentModeId"),
                                              [m.get("id") for m in (s.modes or {}).get("availableModes", []) if isinstance(m, dict)]))
        if got is dropped:
            return dropped
        now, modes = got
        want = known["mode"]
        if want and now and want != now and want in modes:
            response = self.call(s, adapter, "session/set_mode", {"sessionId": session_id, "modeId": want})

            def moded():
                if response and isinstance(response.get("result"), dict):
                    s.modes["currentModeId"] = want
                    self.host_event(s, "config_restored", id="mode", **{"from": now, "to": want})
                else:
                    self.host_event(s, "config_failed", id="mode", error="the adapter refused it" if response else "no answer")
            if lc.completion(adapter, moded) is dropped:
                return dropped
        if lc.completion(adapter, lambda: [s.unrestored.pop(k) for k in list(s.unrestored) if k != "model" or not refused]) is dropped:
            return dropped
        return refused[0] if refused else None

    def apply_config(self, s, adapter):
        """The create body's config, in the order of the adapter's options; "mode" falls back to set_mode. Lifecycle.DROPPED when
        the epoch that was applying it is no longer the current one."""
        dropped = Lifecycle.DROPPED
        got = s.lc.completion(adapter, lambda: (dict(s.config_values), [o for o in (s.config_options or [])
                                                                        if isinstance(o, dict) and isinstance(o.get("id"), str)],
                                                bool(s.modes)))
        if got is dropped:
            return dropped
        wanted, options, has_modes = got
        if not wanted:
            return None
        session_id = s.acp["session_id"]
        for option in options:
            if option["id"] not in wanted:
                continue
            value = wanted.pop(option["id"])
            boolean = option.get("type") == "boolean"
            if boolean != isinstance(value, bool):
                if self.config_failed(s, adapter, option["id"], "the value has the wrong type for this option") is dropped:
                    return dropped
                continue
            params = {"sessionId": session_id, "configId": option["id"]}
            params.update({"type": "boolean", "value": value} if boolean else {"value": value})
            if self.config_call(s, adapter, "session/set_config_option", params, option["id"]) is dropped:
                return dropped
        for name, value in wanted.items():
            if name == "mode" and has_modes and isinstance(value, str):
                done = self.config_call(s, adapter, "session/set_mode", {"sessionId": session_id, "modeId": value}, name)
            else:
                done = self.config_failed(s, adapter, name, "the adapter has no such option")
            if done is dropped:
                return dropped
        return None

    def config_call(self, s, adapter, method, params, name):
        return self.config_applied(s, adapter, method, params, name, self.call(s, adapter, method, params))

    def config_applied(self, s, adapter, method, params, name, response):
        """The answer to a settings call made while starting: published only for the epoch that made it."""
        def apply():
            result = response.get("result") if response else None
            if not isinstance(result, dict):
                self.config_failed_now(s, name, "the adapter refused it" if response else "no answer")
            elif method == "session/set_mode" and s.modes:
                s.modes["currentModeId"] = params["modeId"]
            elif isinstance(result.get("configOptions"), list):
                s.config_options = sanitize(result["configOptions"], [0])
        return s.lc.completion(adapter, apply)

    def config_failed(self, s, adapter, name, error):
        return s.lc.completion(adapter, lambda: self.config_failed_now(s, name, error))

    def config_failed_now(self, s, name, error):
        s.config_values.pop(name, None)
        self.host_event(s, "config_failed", id=name, error=error)

    # --- reading from the adapter ----------------------------------------------------------------------------------

    def writer(self, s, adapter):
        while True:
            data = adapter.outbox.get()
            if data is None:
                return
            try:
                adapter.proc.write(data)
            except (OSError, ValueError):
                return  # the adapter is gone or its stdin was closed; the supervisor handles the exit
            finally:
                with adapter.queue_lock:
                    adapter.queued_frames -= 1
                    adapter.queued_bytes -= len(data)

    def stderr_pump(self, s, adapter):
        """The adapter's stderr, redacted line by line with the stream's state (a private key's body lines, a value on the next
        line) and capped, into adapter.log; never into events or replies. The cap counts the file's own size, so every epoch
        shares it; a new epoch moves the old file to adapter.log.1 (one older file, replacing the one before): at most twice
        the cap stays on disk."""
        path = s.dir / "adapter.log"
        stream, state, lc = acp_redact.Stream(), {"fd": None, "written": 0}, s.lc
        self.hook("stderr_begin", lc, adapter.epoch)

        def opened():  # every effect on the shared file runs while this lifecycle still holds this adapter (Lifecycle.effect)
            try:
                if os.path.getsize(path) > 0:
                    os.replace(path, s.dir / "adapter.log.1")
            except OSError:
                pass
            try:
                state["fd"] = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                state["written"] = os.fstat(state["fd"]).st_size
            except OSError:
                state["fd"] = None
        lc.effect(adapter, opened)

        def store(data):
            def write():
                if state["fd"] is not None and state["written"] < ADAPTER_LOG_LIMIT:
                    state["written"] += os.write(state["fd"], data[:ADAPTER_LOG_LIMIT - state["written"]])
            if data:
                lc.effect(adapter, write)

        try:
            while True:
                chunk = adapter.proc.read_stderr(65536)
                if not chunk:
                    break
                if state["fd"] is not None and state["written"] < ADAPTER_LOG_LIMIT:  # at the cap: keep reading so the adapter never blocks
                    store(stream.feed(chunk))
            store(stream.finish())
        except (OSError, ValueError):
            pass
        finally:
            if state["fd"] is not None:
                os.close(state["fd"])
            adapter.err_done.set()

    def reader(self, s, adapter):
        limit = self.limits.max_frame_bytes
        try:
            while True:
                line = adapter.proc.readline(limit + 2)
                if not line:
                    break
                s.lc.completion(adapter, lambda: self.on_line(s, adapter, line, limit), starting=False)
        except (OSError, ValueError):
            pass
        except Exception as error:  # one bad frame must not end the reader
            self.log(f"acp: session {s.id}: reader: {fault(error)}")
        finally:
            adapter.reader_done.set()

    def supervise(self, s, adapter):
        """Watches the process: one that exits on its own is reported to the lifecycle once its output has been read (what it
        wrote before it exited is logged first). A process the lifecycle stops is reaped by the stop operation, not here."""
        while True:
            code = adapter.proc.wait(0.2)
            if code is not None:
                break
        adapter.exited.set()
        with self.cond:
            self.cond.notify_all()
        adapter.reader_done.wait(2.0)
        s.lc.exited(adapter, code)

    def protocol_error(self, s, adapter, detail, end=False):
        self.host_event(s, "protocol_error", detail=detail)
        if end:
            s.lc.completion(adapter, lambda: s.lc.stop("protocol_error"), starting=False)

    def noise(self, s, adapter, detail):
        """A line that is not a JSON object: logged at most once per 100 lines; three in a row end the adapter."""
        adapter.noise_run += 1
        if adapter.noise_run >= 3:
            self.protocol_error(s, adapter, detail, end=True)
        elif adapter.lines - adapter.noise_logged_at >= 100:
            adapter.noise_logged_at = adapter.lines
            self.protocol_error(s, adapter, detail)

    def on_line(self, s, adapter, line, limit):
        adapter.lines += 1
        if len(line) > limit + 1:
            self.protocol_error(s, adapter, "a frame over the size limit", end=True)
            return
        try:
            frame = json.loads(line)
        except ValueError:
            return self.noise(s, adapter, "a line that is not JSON")
        if not isinstance(frame, dict):
            return self.noise(s, adapter, "a line that is not a JSON object")
        adapter.noise_run = 0
        method, has_id = frame.get("method"), "id" in frame
        if isinstance(method, str) and has_id:
            self.on_request(s, adapter, frame)
        elif isinstance(method, str):
            self.on_notification(s, adapter, frame)
        elif has_id and ("result" in frame or "error" in frame):
            self.on_response(s, adapter, frame)
        else:
            self.protocol_error(s, adapter, "a frame that is neither request, notification nor response")

    def clean_frame(self, s, frame):
        counter = [0]
        clean = sanitize(frame, counter)
        spill_images(s.dir, frame, clean)
        if counter[0]:
            mark_truncated(clean)
        if "pem_open" in counter:
            mark_frame(clean, "phoneagent/pem_open")
        return clean, counter[0]

    def after_event(self, s, event, truncated):
        if truncated:
            self.host_event(s, "truncated", seq=event["seq"])

    def on_notification(self, s, adapter, frame):
        if frame["method"] == "elicitation/complete":
            params = frame.get("params")
            elicitation_id = params.get("elicitationId") if isinstance(params, dict) else None
            if not adapter.discard:
                # The adapter's own id is redacted and cut like any string leaf before it is logged or served (as the app's host() cleans its event).
                self.host_event(s, "elicitation_complete",
                                elicitation_id=sanitize(elicitation_id, [0]) if isinstance(elicitation_id, str) else None)
            return
        if frame["method"] != "session/update":
            return  # nothing else is part of what the phone shows
        params = frame.get("params")
        update = params.get("update") if isinstance(params, dict) else None
        if not isinstance(update, dict):
            return self.protocol_error(s, adapter, "a session/update without an update")
        if adapter.discard:
            return
        if adapter.stale_session is not None and params.get("sessionId") == adapter.stale_session != s.acp["session_id"]:
            return  # the late replay of a load the broker gave up on (docs/ACP.md 9.3)
        s.last_output = self.clock.mono()
        clean, cuts = self.clean_frame(s, frame)
        event = self.emit(s, "update", msg=clean)
        self.after_event(s, event, cuts)
        if self.apply_update(s, clean["params"]["update"]):
            self.save(s)  # a setting the adapter changed is saved now: a restart must not bring an older one back
        s.turn_text.note(clean["params"]["update"])

    def apply_update(self, s, update):
        """What the snapshot learns from an update; True if it was a setting (mode or config option)."""
        kind = update.get("sessionUpdate")
        if kind == "current_mode_update" and s.modes and isinstance(update.get("currentModeId"), str):
            s.modes["currentModeId"] = update["currentModeId"]
            return True
        if kind == "config_option_update" and isinstance(update.get("configOptions"), list):
            s.config_options = update["configOptions"]
            return True
        if kind == "session_info_update" and not s.title_by_user and isinstance(update.get("title"), str) and update["title"].strip():  # not over the user's own title
            s.title = acp_redact.redact(update["title"].strip())[:TITLE_LIMIT]  # masked first, then cut
            self.host_event(s, "title", title=s.title)
            return True  # a changed title is saved at once, like a setting
        elif kind in ("tool_call", "tool_call_update") and isinstance(update.get("toolCallId"), str):
            known = s.tool_calls.setdefault(update["toolCallId"], {})
            known.update({k: v for k, v in update.items() if k not in ("sessionUpdate", "_meta") and v is not None})
            s.tool_calls.move_to_end(update["toolCallId"])
            while len(s.tool_calls) > 256:
                s.tool_calls.popitem(last=False)
        return False

    def on_request(self, s, adapter, frame):
        method, params = frame["method"], frame.get("params")
        kind = {"session/request_permission": "permission", "elicitation/create": "elicitation"}.get(method)
        if kind is None or not isinstance(params, dict):
            return self.deliver(adapter, {"jsonrpc": "2.0", "id": frame["id"],
                                          "error": {"code": -32601, "message": "method not supported by this client"}})
        if kind == "elicitation":
            mode = params.get("mode")
            if mode not in ("form", "url"):
                refusal = "only form and url elicitation are supported"
            elif not s.features.get(f"elicitation_{mode}"):
                refusal = f"{mode} elicitation is not supported"
            elif mode == "url" and not all(isinstance(params.get(k), str) and params[k] for k in ("url", "elicitationId")):
                refusal = "url elicitation needs a url and an elicitationId"
            else:
                refusal = None
            if refusal:
                return self.deliver(adapter, {"jsonrpc": "2.0", "id": frame["id"], "error": {"code": -32602, "message": refusal}})
        if not (s.turn and s.turn.get("forwarded")) or adapter.discard:
            # As the app: a request outside a sent turn has nobody to ask; the spec's cancelled outcome ends it and nothing is pending.
            self.deliver(adapter, {"jsonrpc": "2.0", "id": frame["id"], "result": self.cancelled_result({"kind": kind})})
            return self.protocol_error(s, adapter, f"{method} outside a turn was answered cancelled")
        if len(s.pending) >= self.limits.max_pending:
            return self.protocol_error(s, adapter, "too many requests waiting for an answer", end=True)
        s.next_request += 1
        request_id = f"a{s.next_request}"
        clean, cuts = self.clean_frame(s, dict(frame, id=request_id))
        s.last_output = self.clock.mono()
        event = self.emit(s, "request", msg=clean)
        self.after_event(s, event, cuts)
        now, mono = self.clock.wall(), self.clock.mono()
        view = copy.deepcopy(clean)
        self.fill_tool_call(s, view)
        s.pending[request_id] = {"kind": kind, "since": now, "expires": now + self.limits.pending_ttl,
                                 "since_mono": mono, "expires_mono": mono + self.limits.pending_ttl, "frame": view,
                                 "adapter": adapter, "adapter_id": frame["id"]}
        s.lc.open("pending", request_id)
        if s.state in ("running", "idle"):
            s.state = "requires_action"
        self.save(s)
        self.cond.notify_all()

    def fill_tool_call(self, s, view):
        """Vibe's permission request names its tool call only by id: fill what the earlier tool_call event said (the log
        keeps the frame as the adapter sent it)."""
        call = (view.get("params") or {}).get("toolCall")
        if isinstance(call, dict) and isinstance(call.get("toolCallId"), str):
            for name, value in s.tool_calls.get(call["toolCallId"], {}).items():
                call.setdefault(name, copy.deepcopy(value))

    def on_response(self, s, adapter, frame):
        entry = adapter.calls.pop(frame["id"], None) if isinstance(frame["id"], int) else None
        if entry is None and isinstance(frame["id"], int) and frame["id"] in adapter.abandoned:
            adapter.abandoned.discard(frame["id"])  # the late answer to a call the broker gave up on: no state, no error
            return
        if entry is None:
            return self.protocol_error(s, adapter, "a response to a request nobody made")
        if entry["kind"] == "internal":
            entry["response"] = frame
            entry["event"].set()
            return
        if not s.lc.settle("prompt" if entry["method"] == "session/prompt" else "setting", id_key(entry["phone_id"])):
            return  # already answered by the transition into stopping: one answer only
        s.last_output = self.clock.mono()
        phone = dict(frame, id=entry["phone_id"])
        clean, cuts = self.clean_frame(s, phone)
        event = self.emit(s, "response", msg=clean)
        self.after_event(s, event, cuts)
        result = clean.get("result")
        method = entry["method"]
        if method == "session/prompt":
            self.prompt_answered(s, adapter, clean)
        elif isinstance(result, dict):
            if method == "session/set_mode" and s.modes:
                s.modes["currentModeId"] = entry["params"].get("modeId")
                s.config_values["mode"] = entry["params"].get("modeId")
            elif method == "session/set_config_option":
                if isinstance(result.get("configOptions"), list):
                    s.config_options = result["configOptions"]
                s.config_values[entry["params"]["configId"]] = entry["params"]["value"]
                s.unrestored.pop(entry["params"]["configId"], None)  # the phone chose it itself
        self.save(s)

    def prompt_answered(self, s, adapter, clean):
        if not s.turn:
            return
        result, error = clean.get("result"), clean.get("error")
        usage = result.get("usage") if isinstance(result, dict) else None
        if isinstance(result, dict) and isinstance(result.get("stopReason"), str):
            stop = result["stopReason"]
        else:
            stop = "error"
        text = {"code": error.get("code"), "message": str(error.get("message", ""))[:200]} if isinstance(error, dict) else None
        self.lose_pending(s)  # the adapter ended the turn: requests it left open are moot
        normal = isinstance(result, dict) and stop in NORMAL_STOPS
        self.end_turn(s, stop, text, usage, answered=True, keep_queue=normal)
        if isinstance(error, dict) and error.get("code") == -32000:  # the account ran out between turns: the sign-in card (docs/ACP.md 8)
            s.state, s.error, s.parked_at = "failed", {"code": "auth_required", "message": "the adapter needs a sign-in"}, None
            s.expiring = s.close_requested = False
            s.transcript_cache = None
            s.lc.stop("auth_required")
            s.log.drop()
            self.cond.notify_all()
            return
        if normal and s.send_next:  # a normal end goes on with the next queued prompt on the same adapter (docs/ACP.md 6.4)
            if s.close_requested:
                self.drop_queue(s, "closed")
            elif s.expiring:
                self.drop_queue(s, "cancelled")
            elif self.stopping:
                self.drop_queue(s, "turn_ended", stop)
            elif self.start_next(s):
                self.cond.notify_all()
                return
        now = self.clock.mono()
        s.state, s.idle_since, s.last_active = "idle", now, now
        if s.close_requested:
            s.close_requested = False
            self.park(s, "closed")
        elif s.expiring:
            self.park(s, "expired")
        else:
            self.schedule()
        self.cond.notify_all()
