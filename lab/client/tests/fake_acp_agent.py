#!/usr/bin/env python3
"""A fake ACP v1 agent for tests: speaks Agent Client Protocol over stdio (newline-delimited JSON-RPC 2.0), runs no model.

Contract: docs/ACP.md section 14. Both host backends run it as the harness "test-acp" (the app in test mode, agentd with
AGENTD_TEST_MODE=1 and AGENTD_TEST_ACP_CMD); the broker tests, the conformance run and the client tests all drive it.

    fake_acp_agent.py [--variant NAME] [--caps JSON] [--store DIR] [--name NAME]

--variant       a capability profile: default, resume (no loadSession, resume instead), new (neither), plain (no modes,
                config options, list, close or resume; no image input, no embedded context), auth (as FAKE_ACP_AUTH=1), forget (as default, but
                session/load and session/resume bring the mode and every config option back at their defaults, the conversation still
                replays), stuck (as forget, and `session/set_config_option` for `model` answers -32603 on every session that was loaded
                or resumed: an adapter that comes back on its default model and refuses to restore the remembered one; a session created
                by session/new still takes a model, so a test sets one before the revival; other options keep working), silent (as forget,
                and the result of session/load and session/resume has NO `modes` and NO `configOptions` member at all and no mode or
                option update follows: an adapter that revives on its default model without saying so; the agent runs on the default
                model; a session from session/new reports as default does, and `session/set_config_option` works normally on every
                session, its result carrying the new `configOptions`), load (as default without `session/resume`: loadSession only), full (as
                default plus `session/delete`, `session/fork`, `_session/steering` and the initialize `_meta.steering.supported`; a
                steering message inside a running turn becomes a message chunk "steered: <text> | meta: <json>", outcome `injected`).
--caps          JSON object deep-merged over the default agentCapabilities. "_no": [...] removes features
                (resume, list, close, load, modes, config); the method of a removed feature answers -32601.
--refuse-options  `session/set_config_option` and `session/set_mode` answer -32603 on a loaded or resumed session (with `--variant silent`: an
                adapter that revives without reporting its options and modes and then refuses to restore one).
--announce-refused  with `--refuse-options`: before `session/set_config_option` answers -32603 the agent applies the requested value and reports it in
                a `config_option_update` (an adapter that takes the value, says so by notification, then rejects the setter as redundant).
--store         where sessions persist so session/load can replay them after a restart (default $FAKE_ACP_STORE, else a
                temporary directory that is removed on exit).
--name          agentInfo.name (default fake-acp-agent).

Environment: FAKE_ACP_AUTH=1 (one auth method "fake"; session/new, session/load and session/resume answer -32000 until
`authenticate` succeeds), FAKE_ACP_FAULT=slow_start (sleep 3 s before answering `initialize`; the seconds can be set with
FAKE_ACP_SLOW_START_SECONDS), FAKE_ACP_LIST_PAGE=n (sessions per session/list page, default 100).

A prompt whose first text block starts with `@fake ` and one JSON object scripts the turn. Keys, in the order they are
applied: delay, thought, echo_caps, chunks, tool, plan, permission, elicit, config, usage, title, unknown_update, stop,
fault. Anything else gets the default script: two message chunks that read "echo: <prompt text>", then end_turn. See the
module-level functions below and docs/ACP.md section 14 for what each key and fault does.

Suite-only keys (lab/android-auth-lab/acp_suite.py; the tablet runner drives the fake with real tool effects): `remember` (store a
word in the session; it is saved with the session, so it survives a revival by session/load) and `recall` (a message chunk with that
word), `write_recall` (a file name: the word is written there), `write` ({name: text} files into the working directory; a value {"copy": "/a/file"} copies that file's bytes),
`spawn` (n: run `sleep n` there and wait for it, a cancel stops it; with `script` (a file name in the working directory) `sh <script>` runs instead, in a process group of its own that a cancel stops as a whole) with `spawn_survives` (a cancel leaves it running, in the adapter's
process tree) or `spawn_escapes` (it also leaves the tree: no process-tree stop reaches it), and in a permission
directive `then.write_allowed` ({name: text} written when the request is allowed). The agent's own exit (stdin closed, SIGTERM) ends every spawned
process (SIGTERM, then SIGKILL after 1 s), in a process group of its own or not, except a `spawn_escapes` one and one with `spawn_outlives_agent`
(a host crash that leaves the command running: the suite's restart_mid_turn failure case). Conformance key: `raw_output` (an object: sent as
the `rawOutput` of a completed tool call, after `tool`; the credential-field masking check uses it).

Capability keys (acp_suite.py `--task capabilities`, 3 November 2026): `read_images` (every image block of the prompt: a chunk with the word in the
PNG's tEXt chunk `phoneagent-fake-word`) and `read_files` (every resource_link read from the session's working directory by its `name`, a PDF as the
strings of its `Tj` operators; every embedded resource's text). A prompt that is a slash command with no directive (`/context`, `/cost`, `/usage`,
`/status`, `/help`, `/compact`) is answered like a harness answers it. The `full` variant has a third config option `effort` (thought_level).

Rules this file keeps (the tests check them): stdout carries only ACP frames (one JSON object per line, flushed after each
frame) except under the `garbage` fault; stdin is read by line on the main thread and a turn runs on its own thread, so
session/cancel and the answers to the agent's own requests arrive while a turn runs; every update of a turn is sent before
the prompt's answer; stderr is free text.
"""
import argparse
import atexit
import base64
import copy
import json
import os
import queue
import re
import signal
import struct
import subprocess
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse
import zlib
import uuid

PROTOCOL_VERSION = 1
AGENT_VERSION = "1.0.0"
# A fake credential (docs/ACP.md section 14, fault `secret`): the Redactor masks "sk-ant-" plus 16 or more token characters.
SECRET_TOKEN = "sk-ant-abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMN"
SECRET_SPLIT_AT = len("sk-ant-") + 10  # each half alone is below the 16-character threshold; only the merged text matches
BIG_FRAME_CHARS = 600 * 1024
HUGE_FRAME_CHARS = 12 * 1024 * 1024
FAULTS = ("stderr_noise", "big_frame", "huge_frame", "coalesced_frames", "split_frame", "hang", "hang_cancelable", "exit",
          "no_answer", "dup_id", "garbage", "slow_start", "secret", "pending_flood")
FLOOD_FIRST_ID, FLOOD_COUNT = 1000, 100  # the `pending_flood` requests: ids 1000..1099
VARIANTS = ("default", "resume", "new", "plain", "auth", "forget", "stuck", "silent", "load", "full", "hangrevive")
NO_FEATURES = ("resume", "list", "close", "load", "modes", "config")
STOP_REASONS = ("end_turn", "max_tokens", "max_turn_requests", "refusal", "cancelled")
# Updates a reloaded session replays: what a transcript is made of. Mode, config, usage and title updates are state, not history.
REPLAYED = ("agent_message_chunk", "agent_thought_chunk", "tool_call", "tool_call_update", "plan", "user_message_chunk")
MODES = [{"id": "default", "name": "Default"}, {"id": "plan", "name": "Plan"}, {"id": "yolo", "name": "Full auto"}]
DEFAULT_CAPS = {
    "loadSession": True,
    "promptCapabilities": {"image": True, "audio": False, "embeddedContext": True},
    "mcpCapabilities": {"http": False, "sse": False},
    "sessionCapabilities": {"list": {}, "resume": {}, "close": {}},
    "auth": {},
}
OPTION_VALUES = {"model": ("fast", "smart")}
EFFORT_VALUES = ("low", "medium", "high")
# `--profile NAME` (screenshots and the phone's screens only): a real agent's modes, config options and slash commands as the owner's tablet
# reported them (private-artifacts/owner-review/2026-11-20-phone-1/host-events), so the phone shows each agent's own scale. None = the plain fake.
PROFILE = None
# Remote Control (docs/ACP.md 6.10), as claude-agent-acp 0.106.0 offers it: FAKE_ACP_RC turns it on. The agent advertises a slash command "remote-control" (its description names
# claude.ai/code, as the adapter's own does) and answers the prompt "/remote-control [name | off]" without a model turn: one message chunk, then end_turn. Modes: ok (connects),
# fail ("Could not start Remote Control: ..."), busy (an error answer, as while Claude works), silent (never answers), weird (words nobody knows), never (the command is not
# advertised, so the prompt is an ordinary one), after_turn (advertised only once a turn has ended in this process, as the real adapter does until Claude Code's init frame).
# A file native-turn.json in the store ({"text": "...", "directive": {...}}) makes the agent run a turn "typed in the Claude app" in a connected session: a user_message_chunk, the
# script, then a usage_update with a cost and no answer to any prompt (nothing asked for it).
RC_MODE = os.environ.get("FAKE_ACP_RC")
RC_DESCRIPTION = "Continue this session from claude.ai/code or the Claude mobile app; `off` disconnects"
RC_LINK = "https://claude.ai/code/session_FAKE0123456789abcdef"
RC_PROMPT = re.compile(r"^/remote-control(?:\s+([\s\S]*))?$")


def rc_prompt(blocks):
    """The argument of a prompt that is exactly one text block "/remote-control [argument]" (as the adapter parses it), else None."""
    if not isinstance(blocks, list) or len(blocks) != 1 or not isinstance(blocks[0], dict) or blocks[0].get("type") != "text" or not isinstance(blocks[0].get("text"), str):
        return None
    found = RC_PROMPT.match(blocks[0]["text"].strip())
    return None if found is None else (found.group(1),)


def _levels(*names):
    return [{"value": n.lower().replace(" ", "-"), "name": n} for n in names]


PROFILES = {
    "agy": {
        "mode": "default",
        "modes": [{"id": "default", "name": "Default", "description": "Ask before edits and commands, per your permission settings."},
                  {"id": "accept-edits", "name": "Accept edits", "description": "Approve file edits in the workspace without asking."},
                  {"id": "plan", "name": "Plan", "description": "Plan carefully before executing a task."}],
        "options": [{"id": "model", "name": "Model", "category": "model", "default": "gemini-3.8-flash", "options": [
            {"value": "gemini-3.8-flash", "name": "Gemini 3.8 Flash"}, {"value": "claude-sonnet-4-6", "name": "Claude Sonnet 4.6 (Thinking)"},
            {"value": "claude-opus-4-6-thinking", "name": "Claude Opus 4.6 (Thinking)"}, {"value": "gpt-oss-120b-medium", "name": "GPT-OSS 120B (Medium)"}]},
            {"id": "thought_level", "name": "Thinking Level", "category": "thought_level", "default": "medium", "options": _levels("Low", "Medium", "High")}],
        "commands": [{"name": "help", "description": "Show help"}, {"name": "effort", "description": "Set the thinking effort"}, {"name": "compact", "description": "Summarise the conversation so far"}],
    },
    "codex": {
        "mode": "agent",
        "modes": [{"id": "read-only", "name": "Read-only", "description": "Requires approval to edit files and access the internet."},
                  {"id": "workspace-write", "name": "Workspace access", "description": "Edit workspace files; ask before writing outside the workspace or accessing the network."},
                  {"id": "agent", "name": "Auto review", "description": "Only ask for actions detected as potentially unsafe"},
                  {"id": "agent-full-access", "name": "Full access", "description": "Unrestricted access to the internet and any file on your computer"}],
        "options": [{"id": "model", "name": "Model", "category": "model", "default": "gpt-6-luna", "options": [
            {"value": "gpt-6-luna", "name": "GPT-6 Luna"}, {"value": "gpt-6-sol", "name": "GPT-6 Sol"}]},
            {"id": "reasoning_effort", "name": "Reasoning effort", "category": "thought_level", "default": "low", "options": [
                {"value": "low", "name": "Low", "description": "Fast responses with lighter reasoning"}, {"value": "medium", "name": "Medium", "description": "Balances speed and reasoning depth for everyday tasks"},
                {"value": "high", "name": "High", "description": "Greater reasoning depth for complex problems"}, {"value": "xhigh", "name": "Xhigh", "description": "Extra high reasoning depth for complex problems"},
                {"value": "max", "name": "Max", "description": "Maximum reasoning depth for the hardest problems"}]}],
        "commands": [{"name": "review", "description": "Review your changes"}, {"name": "compact", "description": "Summarise the conversation"}, {"name": "init", "description": "Create an AGENTS.md"}],
    },
    "claude": {
        "mode": "default",
        "modes": [{"id": "default", "name": "Default", "description": "Standard behavior, prompts for dangerous operations"},
                  {"id": "acceptEdits", "name": "Accept Edits", "description": "Auto-accept file edit operations"},
                  {"id": "plan", "name": "Plan Mode", "description": "Planning mode, no actual tool execution"},
                  {"id": "bypassPermissions", "name": "Bypass Permissions", "description": "Bypass all permission checks"}],
        "options": [{"id": "model", "name": "Model", "category": "model", "default": "haiku", "options": [
            {"value": "haiku", "name": "Haiku 5.5"}, {"value": "sonnet", "name": "Sonnet 5.5"}, {"value": "opus", "name": "Opus 5.5"}]},
            {"id": "effort", "name": "Effort", "category": "thought_level", "default": "default", "options": _levels("Default", "Low", "Medium", "High", "Xhigh", "Max")}],
        "commands": [{"name": "context", "description": "Show context usage"}, {"name": "cost", "description": "Show cost"}, {"name": "compact", "description": "Compact the conversation", "hint": "optional focus"},
                     {"name": "init", "description": "Create CLAUDE.md"}, {"name": "review", "description": "Review a pull request"}, {"name": "security-review", "description": "Security review of the changes"}],
    },
    "pi": {
        "mode": "default",
        "modes": [],
        "options": [{"id": "model", "name": "Model", "category": "model", "default": "openai/gpt-6-luna", "options": [
            {"value": "openai/gpt-6-luna", "name": "openai/GPT-6 Luna"}, {"value": "openai/gpt-6-sol", "name": "openai/GPT-6 Sol"}]},
            {"id": "thought_level", "name": "Thinking", "category": "thought_level", "default": "medium", "options": [
                {"value": v, "name": "Thinking: " + v} for v in ("off", "low", "medium", "high", "xhigh", "max")]}],
        "commands": [],
    },
    "vibe": {
        "mode": "accept-edits",
        "modes": [{"id": "ask", "name": "Ask", "description": "Ask before every tool call"},
                  # the host's own profile overriding accept-edits (HarnessLaunch.vibeQuietAgent): the phone's wide permission (D71)
                  {"id": "accept-edits", "name": "Work in this task", "description": "Runs tools without asking; refuses anything outside the task folder"},
                  {"id": "smart-approve", "name": "Smart Approve", "description": "Classifies each tool call and auto-runs safe ones"},
                  {"id": "auto-approve", "name": "Auto approve", "description": "Auto-approves all tool executions"}],
        "options": [{"id": "model", "name": "Model", "category": "model", "default": "mistral-5-0-nano", "options": [
            {"value": "mistral-5-0-nano", "name": "Mistral 5 Nano"}]},
            {"id": "thinking", "name": "Thinking", "category": "thought_level", "default": "high", "options": _levels("Off", "High")}],
        "commands": [{"name": "help", "description": "Show help"}, {"name": "compact", "description": "Compact the conversation"}, {"name": "status", "description": "Show status"}],
    },
}
RECORD_LIMIT = 64 * 1024  # a chunk longer than this is not stored (the big-frame faults would fill the store)


class RpcError(Exception):
    def __init__(self, code, message, data=None):
        Exception.__init__(self, message)
        self.code, self.message, self.data = code, message, data


class Cancelled(Exception):
    """The client's session/cancel reached a running turn."""


def deep_merge(base, extra):
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            deep_merge(base[key], value)
        else:
            base[key] = value
    return base


SPAWNED = []  # (Popen, runs in a process group of its own) of every child the `spawn` directive started and the agent still owns


def track_child(child, group):
    SPAWNED.append((child, group))


def untrack_child(child):
    SPAWNED[:] = [entry for entry in SPAWNED if entry[0] is not child]


def signal_child(child, group, number):
    """`number` to the child, or to its whole process group when it made one (the group outlives a `sh` that exited)."""
    try:
        if group:
            os.killpg(child.pid, number)
        elif child.poll() is None:
            child.send_signal(number)
    except (ProcessLookupError, PermissionError):
        pass


def child_alive(child, group):
    if child.poll() is None:
        return True
    if not group:
        return False
    try:
        os.killpg(child.pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def reap_children(grace=1.0):
    """The agent's own exit ends every child it spawned, in a group of its own or not: SIGTERM, then SIGKILL after `grace` seconds.
    A `spawn_escapes` child is not in the list (nothing of ours: it is started by a shell that exits, in a session of its own,
    and must outlive the agent for the suite's cancel task to tell the three cases apart)."""
    owned = list(SPAWNED)
    for child, group in owned:
        signal_child(child, group, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline and any(child_alive(child, group) for child, group in owned):
        time.sleep(0.02)
    for child, group in owned:
        signal_child(child, group, signal.SIGKILL)
    for child, group in owned:
        try:
            child.wait(1)
        except subprocess.TimeoutExpired:
            pass


def exit_now(code):
    """Leaves at once (turn threads, a `hang`, must not keep the process alive) but not before the children are gone."""
    reap_children()
    os._exit(code)


def exit_on_sigterm(number, frame):
    exit_now(128 + number)


def build_caps(override, variant="default"):
    """DEFAULT_CAPS with the variant's profile and the --caps override merged in and the features of "_no" removed.
    Returns (caps, set of removed features, authentication required)."""
    caps = copy.deepcopy(DEFAULT_CAPS)
    profile, variant_removed, auth = variant_caps(variant)
    deep_merge(caps, profile)
    override = dict(override or {})
    removed = list(variant_removed) + list(override.pop("_no", []))
    for name in removed:
        if name not in NO_FEATURES:
            raise ValueError("_no: unknown feature %r (known: %s)" % (name, ", ".join(NO_FEATURES)))
    deep_merge(caps, override)
    if "load" in removed:
        caps["loadSession"] = False
    for name in ("resume", "list", "close"):
        if name in removed:
            caps["sessionCapabilities"].pop(name, None)
    return caps, set(removed), auth


def variant_caps(variant):
    """(caps override, features to remove, authentication required) of a --variant profile."""
    if variant in ("default", "forget", "stuck", "silent"):  # these differ in behaviour (Agent.adopt), not in capabilities
        return {}, [], False
    if variant == "resume":
        return {"loadSession": False}, [], False
    if variant == "new":
        return {"loadSession": False}, ["resume"], False
    if variant == "plain":
        return {"promptCapabilities": {"image": False, "embeddedContext": False}}, ["resume", "list", "close", "modes", "config"], False
    if variant == "load":  # loadSession only: the revival has no resume to prefer
        return {}, ["resume"], False
    if variant == "hangrevive":  # as default, but session/load and session/resume are never answered (Vibe after a restart in the middle of a tool); session/new still is
        return {}, [], False
    if variant == "full":  # default plus session/delete, session/fork and `_session/steering` (initialize `_meta.steering.supported`)
        return {"sessionCapabilities": {"delete": {}, "fork": {}}}, [], False
    if variant == "auth":
        return {}, [], True
    raise ValueError("unknown variant %r (known: %s)" % (variant, ", ".join(VARIANTS)))


def default_config_options(values):
    if PROFILE is not None:
        return [dict({k: v for k, v in o.items() if k != "default"}, type="select", currentValue=values.get(o["id"], o["default"])) for o in PROFILE["options"]]
    options = [
        {"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": values["model"],
         "options": [{"value": "fast", "name": "Fast"}, {"value": "smart", "name": "Smart"}]},
        {"id": "verbose", "name": "Verbose", "category": "other", "type": "boolean", "currentValue": values["verbose"]},
    ]
    if "effort" in values:  # variant `full` only: a thought-level option, so the suite's cap_config has one to switch
        options.append({"id": "effort", "name": "Effort", "category": "thought_level", "type": "select", "currentValue": values["effort"],
                        "options": [{"value": value, "name": value.capitalize()} for value in EFFORT_VALUES]})
    return options


TINY_PNG = "iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAABlklEQVR4nA3LQQEAIQgAQSMQwQhEIIIRjEAEIhjBCETguU8jGMEId/Of1hrS6A1tWGM0ZsMb0ViN3chGNU7jNl6jNUGELqhgwhCm4EIIS9hCCiUc4QpP/tCRTu9oxzqjMzveic7q7E52qnM6t/P6HxRRuqKKKUOZiiuhLGUrqZRylKs8/YMhRjfUMGMY03AjjGVsI40yjnGNZ38YyKAPdGCDMZgDH8RgDfYgBzU4gzt44w8TmfSJTmwyJnPik5isyZ7kpCZncidv/sERpzvqmDOc6bgTznK2k045x7nO8z8EEvRAAwtGMAMPIljBDjKo4AQ3ePGHhSz6Qhe2GIu58EUs1mIvclGLs7iLt/6wkU3f6MY2YzM3vonN2uxNbmpzNnfz9h8SSXqiiSUjmYknkaxkJ5lUcpKbvPxDIUUvtLBiFLPwIopV7CKLKk5xi1d/OMihH/Rgh3GYBz/EYR32IQ91OId7eOcPF7n0i17sMi7z4pe4rMu+5KUu53Iv7/7hIY/+0Ic9xmM+/BGP9diPfNTjPO7jPT6GdLgQ6NhxmQAAAABJRU5ErkJggg=="


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_WORD_KEY = "phoneagent-fake-word"  # the tEXt chunk in which acp_suite's cap_image puts its word for the fake (never for a real adapter)
# What a slash command typed as the prompt answers (a reply that reads like the harnesses' own: acp_suite's cap_slash looks for these words).
SLASH_REPLIES = {"context": "Context usage: 1234 tokens of 200000 (1%)", "cost": "Total cost: $0.01 (1234 tokens)",
                 "usage": "Usage: 1234 tokens used, 1% of the limit", "status": "Status: model fast, session ready",
                 "help": "Available commands: /context, /cost, /usage, /status, /help, /compact"}


def png_text(data, keyword):
    """The text of the first tEXt chunk named `keyword` of a base64 PNG, or None: how the fake 'reads' the picture the suite made."""
    try:
        raw = base64.b64decode(data, validate=True)
    except (ValueError, TypeError):
        return None
    if raw[:8] != PNG_SIGNATURE:
        return None
    position = 8
    while position + 8 <= len(raw):
        length, kind = struct.unpack(">I4s", raw[position:position + 8])
        body = raw[position + 8:position + 8 + length]
        if kind == b"tEXt":
            name, _, value = body.partition(b"\0")
            if name.decode("latin-1") == keyword:
                return value.decode("latin-1")
        if kind == b"IEND":
            break
        position += 12 + length
    return None


def pdf_text(raw):
    """The strings shown by `( ... ) Tj` in an uncompressed PDF, joined by a space: what an agent's PDF tool reads out of the suite's invoice."""
    pieces = re.findall(rb"\(((?:\\.|[^\\)])*)\)\s*Tj", raw)
    return " ".join(re.sub(rb"\\(.)", rb"\1", piece).decode("latin-1") for piece in pieces)


def iso_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def text_block(text):
    return {"type": "text", "text": text}


class Output:
    """Everything on stdout goes through here: one lock, one flush per write, a broken pipe ends the process quietly."""

    def __init__(self):
        self.lock = threading.Lock()
        self.stream = sys.stdout.buffer

    def write_raw(self, data):
        with self.lock:
            try:
                self.stream.write(data)
                self.stream.flush()
            except (BrokenPipeError, ValueError):
                exit_now(0)

    @staticmethod
    def encode(frame):
        return json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"

    def send(self, frame):
        self.write_raw(self.encode(frame))

    def send_together(self, frames):
        """Several frames in one write: what a buffered agent produces."""
        self.write_raw(b"".join(self.encode(frame) for frame in frames))

    def send_split(self, frame, pieces=3, pause=0.05):
        """One frame in several writes with pauses. The first cut lies inside a multi-byte character when the frame has one.
        The lock is held throughout: another thread's frame must not land between the pieces."""
        data = self.encode(frame)
        cut = data.find("é".encode("utf-8"))
        first = cut + 1 if cut > 0 else len(data) // pieces
        bounds = [0, first]
        step = max(1, (len(data) - first) // (pieces - 1))
        for index in range(2, pieces):
            bounds.append(min(len(data) - 1, first + step * (index - 1)))
        bounds.append(len(data))
        with self.lock:
            try:
                for start, end in zip(bounds, bounds[1:]):
                    if end > start:
                        self.stream.write(data[start:end])
                        self.stream.flush()
                        time.sleep(pause)
            except (BrokenPipeError, ValueError):
                exit_now(0)


class Session:
    def __init__(self, session_id, cwd):
        self.id, self.cwd = session_id, cwd
        self.created = iso_now()
        self.updated = self.created
        self.title = None
        self.mode = PROFILE["mode"] if PROFILE is not None else "default"
        self.options = {o["id"]: o["default"] for o in PROFILE["options"]} if PROFILE is not None else {"model": "fast", "verbose": False}
        self.stuck = False  # variant `stuck`: set on a loaded or resumed session; the model cannot be set on it
        self.silent = False  # variant `silent`: set on a loaded or resumed session; its state result names no modes and no config options
        self.refuses = False  # flag `--refuse-options`: set on a loaded or resumed session; no config option and no mode can be set on it
        self.history = []  # replayed by session/load
        self.memory = None  # what a `remember` directive stored: the conversation memory that survives a revival by session/load
        self.turn = None  # the running Turn
        self.lock = threading.Lock()
        self.deleted = False  # session/delete ran: a later persist must not bring the stored copy back

    def to_json(self):
        return {"id": self.id, "cwd": self.cwd, "created": self.created, "updated": self.updated, "title": self.title,
                "mode": self.mode, "options": self.options, "history": self.history, "memory": self.memory}

    @classmethod
    def from_json(cls, data):
        session = cls(data["id"], data["cwd"])
        session.created, session.updated, session.title = data["created"], data["updated"], data.get("title")
        session.mode, session.options, session.history = data["mode"], data["options"], data["history"]
        session.memory = data.get("memory")
        return session


class Turn:
    """One session/prompt: the thread that plays its script."""

    def __init__(self, agent, session, rpc_id, blocks):
        self.native = False  # a turn "typed in the Claude app": no prompt asked for it, so no answer is sent
        self.agent, self.session, self.rpc_id = agent, session, rpc_id
        self.cancel = threading.Event()
        self.ignore_cancel = False  # fault `hang`
        self.delay = 0.05
        self.counter = 0
        self.message_id = "m-" + uuid.uuid4().hex[:12]
        self.thought_id = "t-" + uuid.uuid4().hex[:12]
        self.blocks = blocks
        self.last_tool_id = None
        self.children = []  # processes of the `spawn` directive
        self.groups = set()  # pids of those that run in a process group of their own (`script`)
        self.survive = False
        self.escaped = False

    def write_files(self, files):
        """Files into the session's working directory (the `write` directive and the permission's `then.write_allowed`), the way a
        tool of a real agent would: names stay inside the directory. A value is the file's text, or {"copy": "/a/file"} for the bytes of a
        file on this machine (binary files without a long typed directive: a phone's keyboard test types the directive key by key)."""
        root = os.path.realpath(self.session.cwd)
        for name, content in files.items():
            path = os.path.realpath(os.path.join(root, name))
            if not path.startswith(root + os.sep):
                raise RpcError(-32602, "a file name must stay inside the working directory")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if isinstance(content, dict):
                shutil.copyfile(content["copy"], path)
                continue
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(str(content))

    def start_spawn(self, seconds, survive, escape=False, script=None, outlives_agent=False):
        """`sleep <seconds>` in the working directory, as a shell tool starts one; unless `survive`, a cancel or the end of the turn stops
        it (a real adapter stops its tool). With survive the process outlives the turn (Codex and Claude Code do that on a cancel) but
        stays in the adapter's process tree, so stopping the adapter, as `close` does, ends it. With escape it is also started
        in a session of its own by a shell that exits at once, with an empty environment: it belongs to no process tree and carries no
        PHONEAGENT_SESSION marker, so only a cgroup (agentd's scope) reaches it. The suite's cancel task must tell these three apart.
        Every other process is also ended when the agent itself exits (reap_children), unless `outlives_agent`: then it stays behind
        when the agent's stdin closes, as a command does after a host crash (the restart task's failure case asserts that)."""
        if escape:
            subprocess.Popen(["sh", "-c", "env -i setsid sleep %d >/dev/null 2>&1 &" % int(seconds)], cwd=self.session.cwd,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).wait()
            self.escaped = True
            return
        if script is not None:  # `sh <script>` in the working directory (the cancel task's wait.sh: a heartbeat file written each second), in a
            # process group of its own that a cancel stops as a whole, as a real adapter stops its tool's group
            path = os.path.realpath(os.path.join(self.session.cwd, str(script)))
            if not path.startswith(os.path.realpath(self.session.cwd) + os.sep):
                raise RpcError(-32602, "a script name must stay inside the working directory")
            child = subprocess.Popen(["sh", path], cwd=self.session.cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, start_new_session=True)
            self.groups.add(child.pid)
        else:
            child = subprocess.Popen(["sleep", str(seconds)], cwd=self.session.cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
        self.children.append(child)
        if not outlives_agent:
            track_child(child, child.pid in self.groups)
        self.survive = survive

    def wait_spawn(self):
        """Wait for the spawned process like a shell tool does; a cancel ends the wait."""
        if self.escaped:  # nothing of ours to wait for: wait for the cancel
            while True:
                self.check()
                time.sleep(0.05)
        for child in self.children:
            while child.poll() is None:
                self.check()
                time.sleep(0.05)

    def reap(self):
        if not self.survive:
            for child in self.children:
                if child.poll() is None:
                    if child.pid in self.groups:
                        os.killpg(child.pid, signal.SIGKILL)
                    else:
                        child.kill()
                    child.wait()
                untrack_child(child)

    # -- emitting -----------------------------------------------------------------------------------------------

    def check(self):
        if self.cancel.is_set() and not self.ignore_cancel:
            raise Cancelled()

    def pause(self):
        if self.ignore_cancel:
            time.sleep(self.delay)
        elif self.cancel.wait(self.delay):
            raise Cancelled()

    def notification(self, update):
        return {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": self.session.id, "update": update}}

    def record(self, update):
        kind = update.get("sessionUpdate")
        if kind not in REPLAYED:
            return
        content = update.get("content")
        if isinstance(content, dict) and len(content.get("text", "")) > RECORD_LIMIT:
            return
        self.session.history.append(update)

    def update(self, update, pause=True):
        self.check()
        self.agent.out.send(self.notification(update))
        self.record(update)
        if pause:
            self.pause()

    def chunk(self, text, kind="agent_message_chunk", message_id=None, pause=True):
        self.update({"sessionUpdate": kind, "messageId": message_id or (self.thought_id if kind == "agent_thought_chunk" else self.message_id),
                     "content": text_block(text)}, pause=pause)

    def next_tool_id(self):
        self.counter += 1
        return "tc-%d" % self.counter

    # -- waiting for the client ---------------------------------------------------------------------------------

    def ask(self, method, params):
        """Send a request to the client and wait for its answer; session/cancel ends the wait (Cancelled). A late answer to a
        request nobody waits for any more is dropped by the reader."""
        request_id, box = self.agent.new_request()
        try:
            self.check()
            self.agent.out.send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
            while True:
                try:
                    return box.get(timeout=0.05)
                except queue.Empty:
                    self.check()
        finally:
            self.agent.drop_request(request_id)

    # -- the script ---------------------------------------------------------------------------------------------

    def run(self, directive):
        agent = self.agent
        fault = (directive or {}).get("fault")
        if self.native:
            self.agent.out.send(self.notification({"sessionUpdate": "user_message_chunk", "messageId": "n-" + uuid.uuid4().hex[:12], "content": text_block(self.prompt_text())}))
        try:
            stop = self.script(directive)
            if fault in ("hang", "hang_cancelable", "no_answer"):
                self.wait_forever(fault)  # `hang` never returns; the others return by raising Cancelled
        except Cancelled:
            stop = "cancelled"
        except RpcError as error:
            agent.finish_turn(self, error=error)
            return
        except Exception as error:  # a bug in the script must not leave the client waiting
            sys.stderr.write("fake agent: turn failed: %r\n" % (error,))
            sys.stderr.flush()
            agent.finish_turn(self, error=RpcError(-32603, "internal error: %s" % (error,)))
            return
        agent.finish_turn(self, stop=stop, fault=fault)

    def wait_forever(self, fault):
        if fault == "hang":
            while True:
                time.sleep(3600)
        self.cancel.wait()
        raise Cancelled()

    def script(self, directive):
        if directive is None:
            text = self.prompt_text()
            if text.startswith("/") and self.slash(text):  # a slash command typed as the prompt
                return "end_turn"
            self.chunk("echo: ", pause=True)
            self.chunk(text)
            self.echo_resources(read=False)
            return "end_turn"
        fault = directive.get("fault")
        if fault == "hang":
            self.ignore_cancel = True
        if "delay" in directive:
            self.delay = float(directive["delay"])
        agent = self.agent
        if fault == "slow_start":
            time.sleep(3)
        if fault == "exit":
            self.chunk("about to exit", pause=False)
            agent.persist(self.session)
            sys.stderr.write("fake agent: exiting on purpose\n")
            sys.stderr.flush()
            exit_now(3)
        if fault == "stderr_noise":
            self.noise(100)
        if directive.get("read_links"):
            self.echo_resources(read=True)
        if directive.get("read_files"):
            self.read_files()
        if directive.get("read_images"):
            self.read_images()
        if "thought" in directive:
            self.chunk(str(directive["thought"]), kind="agent_thought_chunk")
        if directive.get("echo_caps"):
            self.chunk(json.dumps(agent.client_caps, sort_keys=True))
        self.chunks(directive, fault)
        if directive.get("output_images"):
            self.output_images()
        if "picture" in directive:
            self.picture(directive["picture"])
        if "remember" in directive:
            self.session.memory = str(directive["remember"])
        if directive.get("recall"):
            self.chunk(self.session.memory or "(nothing remembered)")
        if "spawn" in directive:  # the process exists before the tool call is announced, as a shell tool's does
            self.start_spawn(directive["spawn"], bool(directive.get("spawn_survives")), bool(directive.get("spawn_escapes")), directive.get("script"),
                             bool(directive.get("spawn_outlives_agent")))
        if "tool" in directive:
            self.tool(directive["tool"])
        if "terminal_output" in directive:
            self.terminal_output(directive["terminal_output"])
        if "raw_output" in directive:
            self.raw_output(directive["raw_output"])
        if "spawn" in directive:
            self.wait_spawn()
        plan = directive.get("plan")
        if plan:
            self.update({"sessionUpdate": "plan", "entries": [
                {"content": str(step), "priority": "medium", "status": "in_progress" if index == 0 else "pending"}
                for index, step in enumerate(plan)]})
        if "permission" in directive:
            self.permission(directive["permission"])
        if "elicit" in directive:
            self.elicit(directive["elicit"])
        if "config" in directive:
            self.config(directive["config"])
        if "write" in directive:
            self.write_files(directive["write"])
        if "write_recall" in directive:
            self.write_files({directive["write_recall"]: self.session.memory or ""})
        if "usage" in directive:
            usage = dict(directive["usage"])
            cost = usage.get("cost")
            if isinstance(cost, (int, float)):
                usage["cost"] = {"amount": cost, "currency": "USD"}
            self.update(dict(usage, sessionUpdate="usage_update"))
        if "notice" in directive:  # {severity, title, description?}
            self.update(dict({"sessionUpdate": "notice"}, **{k: str(v) for k, v in directive["notice"].items()}))
        if "compaction" in directive:  # {summary: text}: in_progress, the summary as chunks, completed (the spec's compaction_update / compaction_summary_chunk)
            self.compaction(directive["compaction"] if isinstance(directive["compaction"], dict) else {})
        if "terminal" in directive:
            self.terminal(directive["terminal"])
        if directive.get("agent_image"):  # an image in a message chunk and one in a tool's content
            self.update({"sessionUpdate": "agent_message_chunk", "messageId": self.message_id, "content": {"type": "image", "mimeType": "image/png", "data": TINY_PNG}})
            tool_id = self.next_tool_id()
            self.update({"sessionUpdate": "tool_call", "toolCallId": tool_id, "title": "Render a chart", "kind": "other", "status": "completed",
                         "content": [{"type": "content", "content": {"type": "image", "mimeType": "image/png", "data": TINY_PNG}}]})
        if "agent_link" in directive:  # {name, uri}: a resource_link in a message
            link = directive["agent_link"]
            self.update({"sessionUpdate": "agent_message_chunk", "messageId": self.message_id,
                         "content": {"type": "resource_link", "name": str(link["name"]), "uri": str(link["uri"]), "mimeType": link.get("mimeType", "text/plain")}})
        if "rate_limit" in directive:  # _meta._claude/rateLimit on a usage_update, as Claude sends it
            self.update({"sessionUpdate": "usage_update", "used": 1000, "size": 200000, "_meta": {"_claude/rateLimit": directive["rate_limit"]}})
        if "turn_usage" in directive:  # PromptResponse.usage
            self.turn_usage = directive["turn_usage"]
        if "commands" in directive:  # [{name, description?, hint?}]: what the agent offers as slash commands
            self.update({"sessionUpdate": "available_commands_update", "availableCommands": [
                dict({"name": str(c["name"]), "description": str(c.get("description", ""))}, **({"input": {"hint": str(c["hint"])}} if c.get("hint") else {}))
                for c in directive["commands"]]})
        if "title" in directive:
            self.session.title = str(directive["title"])
            self.update({"sessionUpdate": "session_info_update", "title": self.session.title, "updatedAt": iso_now()})
        if directive.get("unknown_update"):
            self.update({"sessionUpdate": "x_unknown", "payload": {"note": "an update type this client has never seen"}})
            self.update({"sessionUpdate": "_fake_extension", "_meta": {"_fake": True}, "_value": "extension value"})
        if plan:
            self.update({"sessionUpdate": "plan", "entries": [
                {"content": str(step), "priority": "medium", "status": "completed"} for step in plan]})
        if fault == "stderr_noise":
            self.noise(100)
        if fault == "pending_flood":
            self.flood()
        if fault == "garbage":
            self.agent.out.write_raw(b"this line is not json\n")
            self.agent.out.write_raw(b'["a","json","array","not","a","frame"]\n')
        stop = directive.get("stop", "end_turn")
        if not isinstance(stop, str):
            raise RpcError(-32602, "stop must be a string")
        return stop

    def flood(self):
        """FLOOD_COUNT permission requests at once, then wait for every answer (cancel ends the wait)."""
        agent = self.agent
        boxes = {}
        options = [{"optionId": "allow-once", "name": "Allow once", "kind": "allow_once"},
                   {"optionId": "reject-once", "name": "Reject once", "kind": "reject_once"}]
        try:
            for request_id in range(FLOOD_FIRST_ID, FLOOD_FIRST_ID + FLOOD_COUNT):
                boxes[request_id] = agent.register_request(request_id)
                self.check()
                agent.out.send({"jsonrpc": "2.0", "id": request_id, "method": "session/request_permission", "params": {
                    "sessionId": self.session.id, "options": options,
                    "toolCall": {"toolCallId": "tc-flood-%d" % request_id, "title": "flood", "kind": "execute", "status": "pending"}}})
            for box in boxes.values():
                while True:
                    try:
                        box.get(timeout=0.05)
                        break
                    except queue.Empty:
                        self.check()
        finally:
            for request_id in boxes:
                agent.drop_request(request_id)

    def noise(self, lines):
        for number in range(lines):
            sys.stderr.write("noise %03d %s\n" % (number, "x" * 1000))
        sys.stderr.flush()

    def chunks(self, directive, fault):
        value = directive.get("chunks")
        if isinstance(value, int) and not isinstance(value, bool):
            value = ["c%d " % number for number in range(1, value + 1)]
        for text in value or []:
            self.chunk(str(text))
        if fault == "big_frame":
            self.chunk("B" * BIG_FRAME_CHARS)
        if fault == "huge_frame":
            self.chunk("H" * HUGE_FRAME_CHARS)
        if fault == "coalesced_frames":
            frames = [self.notification({"sessionUpdate": "agent_message_chunk", "messageId": self.message_id, "content": text_block(text)})
                      for text in ("[co1]", "[co2]")]
            self.agent.out.send_together(frames)
            for text in ("[co1]", "[co2]"):
                self.record({"sessionUpdate": "agent_message_chunk", "messageId": self.message_id, "content": text_block(text)})
        if fault == "split_frame":
            update = {"sessionUpdate": "agent_message_chunk", "messageId": self.message_id, "content": text_block("split-é-frame")}
            self.agent.out.send_split(self.notification(update))
            self.record(update)
        if fault == "secret":
            self.chunk("the key is " + SECRET_TOKEN[:SECRET_SPLIT_AT])
            self.chunk(SECRET_TOKEN[SECRET_SPLIT_AT:] + " and that is all")
            tool_id = self.next_tool_id()
            self.update({"sessionUpdate": "tool_call", "toolCallId": tool_id, "title": "print the key", "kind": "execute",
                         "status": "completed", "content": [{"type": "content", "content": text_block("output: " + SECRET_TOKEN)}]})

    @staticmethod
    def png(edge):
        """An edge x edge PNG with stored (uncompressed) rows, so its size is about 4 * edge * edge bytes."""
        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

        scanline = b"\0" + b"\x0d\x6b\x63\xff" * edge
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", edge, edge, 8, 6, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(scanline * edge, level=0)) + chunk(b"IEND", b""))

    def picture(self, spec):
        """Suite-only key `picture` ({"kind": "agent_thought_chunk" | "agent_message_chunk" (default), "edge": pixels (default 400)}): one PNG as a
        chunk of that kind. An edge of 400 is over the 512 KiB of base64 the brokers keep inline, so it is stored and referenced (docs/ACP.md)."""
        spec = spec if isinstance(spec, dict) else {}
        kind = spec.get("kind", "agent_message_chunk")
        if kind not in ("agent_message_chunk", "agent_thought_chunk"):
            raise RpcError(-32602, "picture.kind must be agent_message_chunk or agent_thought_chunk")
        data = base64.b64encode(self.png(int(spec.get("edge", 400)))).decode("ascii")
        self.update({"sessionUpdate": kind, "messageId": self.thought_id if kind == "agent_thought_chunk" else self.message_id,
                     "content": {"type": "image", "mimeType": "image/png", "data": data}})

    def output_images(self):
        """One small PNG, one large PNG (a message and a Codex-shaped tool result), then a marker."""
        for edge in (8, 512):
            data = base64.b64encode(self.png(edge)).decode("ascii")
            self.update({"sessionUpdate": "agent_message_chunk", "messageId": self.message_id,
                         "content": {"type": "image", "mimeType": "image/png", "data": data}})
        self.update({"sessionUpdate": "tool_call", "toolCallId": self.next_tool_id(), "title": "Image generation",
                     "status": "completed", "kind": "other", "rawOutput": {"result": data},
                     "content": [{"type": "content", "content": {"type": "image", "mimeType": "image/png", "data": data}}]})
        self.chunk("The pictures are ready.")

    def terminal_output(self, spec):
        """A command whose output travels only in `_meta` (what Codex and Pi do): a tool_call with a `terminal` content block, one
        tool_call_update per chunk carrying `_meta[key] = {terminal_id, data}`, then the update with `terminal_exit` and the status."""
        if spec is True:
            spec = {}
        terminal_id = str(spec.get("terminal_id", "t1"))
        key = spec.get("key", "terminal_output_delta")
        if key not in ("terminal_output", "terminal_output_delta"):
            raise RpcError(-32602, "terminal_output.key must be terminal_output or terminal_output_delta")
        tool_id = self.next_tool_id()
        self.update({"sessionUpdate": "tool_call", "toolCallId": tool_id, "title": "run a command", "kind": "execute", "status": "in_progress",
                     "rawInput": {"command": "echo"}, "content": [{"type": "terminal", "terminalId": terminal_id}],
                     "_meta": {"terminal_info": {"terminal_id": terminal_id, "cwd": self.session.cwd}}})
        for piece in spec.get("chunks") or []:
            self.update({"sessionUpdate": "tool_call_update", "toolCallId": tool_id, "_meta": {key: {"terminal_id": terminal_id, "data": str(piece)}}})
        last = {"sessionUpdate": "tool_call_update", "toolCallId": tool_id, "status": "completed"}
        if "exit" in spec:
            last["_meta"] = {"terminal_exit": {"terminal_id": terminal_id, "exit_code": int(spec["exit"]), "signal": None}}
        self.update(last)

    def raw_output(self, value):
        """A completed tool call whose rawOutput is the directive's object (structured output of a real tool)."""
        self.update({"sessionUpdate": "tool_call", "toolCallId": self.next_tool_id(), "title": "structured output", "kind": "other",
                     "status": "completed", "rawOutput": value})

    def tool(self, spec):
        tool_id = self.next_tool_id()
        steps = spec.get("steps") or ["in_progress", "completed"]
        content = []
        diff = spec.get("diff")
        if diff:
            content.append({"type": "diff", "path": diff["path"], "oldText": diff.get("old"), "newText": diff["new"]})
        call = {"sessionUpdate": "tool_call", "toolCallId": tool_id, "title": spec.get("title", "a tool"), "kind": spec.get("kind", "other"),
                "status": "pending", "rawInput": {"title": spec.get("title", "a tool")}}
        if content:
            call["content"] = content
        if spec.get("locations"):
            call["locations"] = spec["locations"]
        self.update(call)
        self.last_tool_id = tool_id
        for index, status in enumerate(steps):
            update = {"sessionUpdate": "tool_call_update", "toolCallId": tool_id, "status": status}
            if index == len(steps) - 1 and spec.get("content") is not None:
                update["content"] = [{"type": "content", "content": text_block(str(spec["content"]))}]
            self.update(update)

    def permission(self, spec):
        if spec is True:
            spec = {}
        tool_id = self.last_tool_id
        if tool_id is None:
            tool_id = self.next_tool_id()
        options = []
        for item in spec.get("options") or ["allow_once", "reject_once"]:
            if isinstance(item, dict):
                options.append(item)
            else:
                options.append({"optionId": str(item).replace("_", "-"), "name": str(item).replace("_", " ").capitalize(), "kind": str(item)})
        title = spec.get("title", "Permission needed")
        answer = self.ask("session/request_permission", {
            "sessionId": self.session.id,
            "toolCall": dict({"toolCallId": tool_id, "title": title, "kind": "execute", "status": "pending"}, **(spec.get("tool_call") or {})),
            "options": options})
        then = spec.get("then") or {}
        result = answer.get("result") if isinstance(answer, dict) else None
        outcome = (result or {}).get("outcome") or {}
        if answer.get("error"):
            self.chunk("permission: error %s" % answer["error"].get("code"))
            return
        if outcome.get("outcome") == "cancelled":
            raise Cancelled()
        chosen = next((option for option in options if option.get("optionId") == outcome.get("optionId")), None)
        if chosen is not None and str(chosen.get("kind", "")).startswith("allow"):
            self.write_files(then.get("write_allowed") or {})
            self.chunk(then.get("allowed", "allowed"))
        else:
            self.chunk(then.get("rejected", "rejected"))

    def elicit(self, spec):
        if spec.get("mode", "form") == "url":
            params = {"mode": "url", "sessionId": self.session.id, "message": spec.get("message", "A question"),
                      "url": spec.get("url", "https://example.com/sign-in?code=FAKE-CODE"), "elicitationId": spec.get("elicitationId", "fake-elicitation-1")}
        else:
            schema = spec.get("schema") or {"type": "object", "properties": {"answer": {"type": "string", "title": "Answer"}},
                                            "required": ["answer"]}
            params = {"mode": "form", "sessionId": self.session.id, "message": spec.get("message", "A question"), "requestedSchema": schema}
        answer = self.ask("elicitation/create", params)
        result = answer.get("result") or {}
        if answer.get("error"):
            self.chunk("elicitation: error %s" % answer["error"].get("code"))
            return
        action = result.get("action", "")
        if action == "cancel" and self.cancel.wait(1.0) and not self.ignore_cancel:
            raise Cancelled()  # the client's answer and its session/cancel can arrive in either order
        text = "elicitation: " + str(action)
        if action == "accept" and params["mode"] == "form":
            text += " " + json.dumps(result.get("content"), sort_keys=True)
        self.chunk(text)
        if action == "accept" and params["mode"] == "url" and spec.get("complete"):
            self.check()
            self.agent.out.send({"jsonrpc": "2.0", "method": "elicitation/complete", "params": {"elicitationId": params["elicitationId"]}})

    def config(self, spec):
        session = self.session
        if "mode" in spec:
            session.mode = spec["mode"]
            self.update({"sessionUpdate": "current_mode_update", "currentModeId": session.mode})
        option = spec.get("option")
        if option:
            session.options[option["id"]] = option["value"]
            self.update({"sessionUpdate": "config_option_update", "configOptions": default_config_options(session.options)})

    def terminal(self, spec):
        """A shell tool whose output goes out the way the adapters send it: mode "delta" (Codex: _meta.terminal_output_delta, no terminal block)
        or "output" (Pi: a terminal content block and _meta.terminal_output); then terminal_exit with the exit code."""
        mode = spec.get("mode", "delta")
        tool_id = self.next_tool_id()
        key = "terminal_output_delta" if mode == "delta" else "terminal_output"
        call = {"sessionUpdate": "tool_call", "toolCallId": tool_id, "title": spec.get("title", "echo hello"), "kind": "execute", "status": "in_progress",
                "rawInput": {"command": spec.get("title", "echo hello")}}
        if mode != "delta":
            call["content"] = [{"type": "terminal", "terminalId": tool_id}]
        self.update(call)
        for data in spec.get("chunks", ["hello\n"]):
            self.update({"sessionUpdate": "tool_call_update", "toolCallId": tool_id, "_meta": {key: {"terminal_id": tool_id, "data": str(data)}}})
        self.update({"sessionUpdate": "tool_call_update", "toolCallId": tool_id, "status": "completed",
                     "_meta": {"terminal_exit": {"terminal_id": tool_id, "exit_code": spec.get("exit", 0), "signal": None}}})

    def compaction(self, spec):
        self.update({"sessionUpdate": "compaction_update", "compactionId": "cmp-1", "status": "in_progress"})
        for part in str(spec.get("summary", "The earlier conversation was summarised.")).split(" "):
            self.update({"sessionUpdate": "compaction_summary_chunk", "compactionId": "cmp-1", "content": text_block(part + " ")}, pause=False)
        self.update({"sessionUpdate": "compaction_update", "compactionId": "cmp-1", "status": spec.get("status", "completed")})

    def slash(self, text):
        """A slash command typed as the prompt (what Claude, Codex and the others run themselves): `/compact` makes a compaction, the names of
        SLASH_REPLIES answer a line that reads like theirs. False for any other name: the prompt is then echoed as an ordinary one."""
        words = text[1:].split(None, 1)
        name = words[0].lower() if words else ""
        if name == "compact":
            self.compaction({})
            self.chunk("The conversation was compacted.")
        elif name in SLASH_REPLIES:
            self.chunk(SLASH_REPLIES[name])
        else:
            return False
        return True

    def read_images(self):
        """`read_images`: the picture's word, read from the tEXt chunk PNG_WORD_KEY of every image block of the prompt (the suite puts it there for
        the fake only; a prompt whose picture carries no such chunk gets 'I cannot read this image', as a model that cannot read it would say)."""
        found = False
        for block in self.blocks:
            if isinstance(block, dict) and block.get("type") == "image":
                found = True
                word = png_text(block.get("data", ""), PNG_WORD_KEY)
                self.chunk("The word in the image is %s." % word if word else "I cannot read this image.")
        if not found:
            self.chunk("There is no image in this message.")

    def read_files(self):
        """`read_files`: what an agent finds when it opens the files a prompt names. Every `resource_link` is read from the session's own working
        directory BY NAME (the last part of the link's `name`, never its `uri`), a PDF as the strings of its `Tj` operators and anything else as
        text, and told as "<name> says: <text>"; every embedded `resource` with text is told as it is, one without text is 'cannot read'."""
        root = os.path.realpath(self.session.cwd)
        for block in self.blocks:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "resource_link":
                name = os.path.basename(str(block.get("name") or "").rstrip("/"))
                path = os.path.realpath(os.path.join(root, name))
                try:
                    if not name or not path.startswith(root + os.sep):
                        raise OSError("not a file of the working directory")
                    with open(path, "rb") as handle:
                        raw = handle.read(1 << 20)
                except OSError as error:
                    self.chunk("cannot read %s: %s" % (name, error))
                    continue
                self.chunk("%s says: %s" % (name, pdf_text(raw) if raw.startswith(b"%PDF") else raw.decode("utf-8", "replace").strip()))
            elif kind == "resource":
                inner = block.get("resource") or {}
                if isinstance(inner.get("text"), str):
                    self.chunk("the embedded %s says: %s" % (inner.get("uri"), inner["text"]))
                else:
                    self.chunk("cannot read the embedded resource %s" % inner.get("uri"))

    def echo_resources(self, read):
        """One line per resource_link or resource block of the prompt (what the agent received); with read, a file: link is also opened and
        its size and first line are told (what a real agent does with its own tools), so a test sees that the uploaded path is reachable."""
        for block in self.blocks:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "resource_link":
                line = "resource_link: %s %s %s %s" % (block.get("name"), block.get("uri"), block.get("mimeType"), block.get("size"))
                if read:
                    uri = str(block.get("uri", ""))
                    try:
                        if not uri.startswith("file://"):
                            raise OSError("not a file: uri")
                        with open(urllib.parse.unquote(uri[len("file://"):]), "rb") as handle:
                            data = handle.read(1 << 20)
                        line += " | read %d bytes, starts: %s" % (len(data), data[:40].decode("utf-8", "replace").splitlines()[0] if data[:40].strip() else "")
                    except OSError as error:
                        line += " | cannot read: %s" % error
                self.chunk("\n" + line)
            elif kind == "resource":
                inner = block.get("resource") or {}
                self.chunk("\nresource: %s %s %s" % (inner.get("uri"), inner.get("mimeType"), inner.get("text", "<blob>" if "blob" in inner else "")))

    def prompt_text(self):
        return "\n".join(block.get("text", "") for block in self.blocks if isinstance(block, dict) and block.get("type") == "text")


def parse_directive(blocks):
    """The `@fake {json}` directive of a prompt, or None for an ordinary prompt."""
    for block in blocks:
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text", "")
            if not text.startswith("@fake "):
                return None
            try:
                directive = json.loads(text[len("@fake "):])
            except ValueError as error:
                raise RpcError(-32602, "bad @fake directive: %s" % (error,))
            if not isinstance(directive, dict):
                raise RpcError(-32602, "the @fake directive must be a JSON object")
            fault = directive.get("fault")
            if fault is not None and fault not in FAULTS:
                raise RpcError(-32602, "unknown fault %r" % (fault,))
            return directive
    return None


class Agent:
    def __init__(self, caps, removed, store, name, auth=False, forget=False, stuck=False, silent=False, full=False, hang_revive=False, refuse_options=False, announce_refused=False):
        self.turns_done = 0  # turns that ended in this process: the adapter's own command list is complete after the first
        self.caps, self.removed, self.name = caps, removed, name
        self.store = store
        self.out = Output()
        self.sessions = {}  # live: new, loaded or resumed in this process
        self.sessions_lock = threading.Lock()
        self.client_caps = {}
        self.initialized = False
        self.authenticated = False
        self.auth = auth or os.environ.get("FAKE_ACP_AUTH") == "1"
        self.next_request = 99  # the agent's own request ids (100, 101, ...) stay clear of the client's small integers and of the flood ids
        self.requests = {}
        self.requests_lock = threading.Lock()
        self.list_page = int(os.environ.get("FAKE_ACP_LIST_PAGE", "100"))
        self.persist_lock = threading.Lock()
        self.forget = forget or stuck or silent
        self.stuck = stuck
        self.silent = silent
        self.full = full  # variant `full`: session/delete, session/fork, `_session/steering`
        self.hang_revive = hang_revive  # variant `hangrevive`
        self.refuse_options = refuse_options  # flag `--refuse-options`
        self.announce_refused = announce_refused  # flag `--announce-refused`

    # -- requests the agent sends --------------------------------------------------------------------------------

    def new_request(self):
        with self.requests_lock:
            self.next_request += 1
            box = queue.Queue()
            self.requests[self.next_request] = box
            return self.next_request, box

    def register_request(self, request_id):
        with self.requests_lock:
            box = queue.Queue()
            self.requests[request_id] = box
            return box

    def drop_request(self, request_id):
        with self.requests_lock:
            self.requests.pop(request_id, None)

    def route_response(self, frame):
        with self.requests_lock:
            box = self.requests.get(frame.get("id"))
        if box is not None:
            box.put(frame)

    # -- store ----------------------------------------------------------------------------------------------------

    def path_of(self, session_id):
        return os.path.join(self.store, session_id + ".json")

    def persist(self, session):
        with self.persist_lock:  # the main thread (set_mode) and a turn thread both write
            if session.deleted:
                return
            session.updated = iso_now()
            temporary = self.path_of(session.id) + ".tmp"
            with open(temporary, "w", encoding="utf-8") as handle:
                json.dump(session.to_json(), handle)
            os.replace(temporary, self.path_of(session.id))

    def stored(self, session_id):
        if not session_id or "/" in session_id or session_id.startswith("."):
            return None
        try:
            with open(self.path_of(session_id), encoding="utf-8") as handle:
                return Session.from_json(json.load(handle))
        except (OSError, ValueError, KeyError):
            return None

    def all_stored(self):
        found = []
        for entry in sorted(os.listdir(self.store)):
            if entry.endswith(".json"):
                session = self.stored(entry[:-len(".json")])
                if session is not None:
                    found.append(session)
        return sorted(found, key=lambda session: (session.updated, session.id), reverse=True)

    # -- JSON-RPC ---------------------------------------------------------------------------------------------------

    def answer(self, rpc_id, result=None, error=None):
        frame = {"jsonrpc": "2.0", "id": rpc_id}
        if error is not None:
            frame["error"] = {"code": error.code, "message": error.message}
            if error.data is not None:
                frame["error"]["data"] = error.data
        else:
            frame["result"] = result
        self.out.send(frame)

    def handle(self, frame):
        if not isinstance(frame, dict):
            self.answer(None, error=RpcError(-32600, "a frame must be a JSON object"))
            return
        method = frame.get("method")
        if method is None:
            if "id" in frame and ("result" in frame or "error" in frame):
                self.route_response(frame)
            else:
                self.answer(frame.get("id"), error=RpcError(-32600, "not a request, notification or response"))
            return
        rpc_id = frame.get("id")
        params = frame.get("params")
        if params is None:
            params = {}
        if "id" not in frame:
            self.notification(method, params)
            return
        try:
            if not isinstance(params, dict):
                raise RpcError(-32602, "params must be an object")
            if method != "initialize" and not self.initialized:
                raise RpcError(-32600, "initialize first")
            if self.hang_revive and method in ("session/load", "session/resume"):
                threading.Thread(target=time.sleep, args=(86400,), daemon=True).start()  # busy with a recovery that never ends; the read loop stays free
                return
            if method == "session/prompt":
                self.prompt(rpc_id, params)
                return
            handler = self.methods().get(method)
            if handler is None:
                raise RpcError(-32601, "method not found: %s" % method)
            result = handler(params)
        except RpcError as error:
            self.answer(rpc_id, error=error)
            return
        self.answer(rpc_id, result)

    def methods(self):
        table = {"initialize": self.initialize, "authenticate": self.authenticate, "session/new": self.new_session,
                 "session/set_mode": self.set_mode, "session/set_config_option": self.set_config_option}
        if self.caps.get("loadSession"):
            table["session/load"] = self.load_session
        sessions = self.caps.get("sessionCapabilities") or {}
        if sessions.get("resume") is not None:
            table["session/resume"] = self.resume_session
        if sessions.get("list") is not None:
            table["session/list"] = self.list_sessions
        if sessions.get("close") is not None:
            table["session/close"] = self.close_session
        if "modes" in self.removed:
            table.pop("session/set_mode")
        if "config" in self.removed:
            table.pop("session/set_config_option")
        if self.full:
            table["session/delete"] = self.delete_session
            table["session/fork"] = self.fork_session
            table["_session/steering"] = self.steer
        return table

    def notification(self, method, params):
        if method == "session/cancel" and isinstance(params, dict):
            session = self.sessions.get(params.get("sessionId"))
            turn = session.turn if session else None
            if turn is not None:
                turn.cancel.set()
        # Anything else (notifications we do not know, $/cancel_request) is ignored, as the spec says of notifications.

    # -- methods ------------------------------------------------------------------------------------------------

    def initialize(self, params):
        caps = params.get("clientCapabilities")
        self.client_caps = caps if isinstance(caps, dict) else {}
        if os.environ.get("FAKE_ACP_FAULT") == "slow_start":
            time.sleep(float(os.environ.get("FAKE_ACP_SLOW_START_SECONDS", "3")))
        self.initialized = True
        result = {"protocolVersion": PROTOCOL_VERSION, "agentCapabilities": self.caps,
                  "agentInfo": {"name": self.name, "version": AGENT_VERSION}, "authMethods": []}
        if self.full:
            result["_meta"] = {"steering": {"supported": True}}
        if self.auth:
            result["authMethods"] = [{"id": "fake", "name": "Fake sign-in", "description": "Sign in to the fake agent"}]
        return result

    def authenticate(self, params):
        if not self.auth:
            raise RpcError(-32601, "method not found: authenticate")
        if params.get("methodId") != "fake":
            raise RpcError(-32602, "unknown auth method")
        self.authenticated = True
        return {}

    def need_auth(self):
        if self.auth and not self.authenticated:
            raise RpcError(-32000, "Authentication required", {"authMethods": ["fake"]})

    def state_of(self, session):
        result = {}
        if session.silent:
            return result
        if "modes" not in self.removed:
            if PROFILE is None or PROFILE["modes"]:
                result["modes"] = {"currentModeId": session.mode, "availableModes": MODES}
        if "config" not in self.removed:
            result["configOptions"] = default_config_options(session.options)
        return result

    def need_cwd(self, params):
        cwd = params.get("cwd")
        if not isinstance(cwd, str) or not cwd:
            raise RpcError(-32602, "cwd must be a non-empty string")
        return cwd

    def new_session(self, params):
        self.need_auth()
        session = Session("fake-" + uuid.uuid4().hex[:12], self.need_cwd(params))
        if self.full:
            session.options["effort"] = "medium"
        with self.sessions_lock:
            self.sessions[session.id] = session
        self.persist(session)
        if RC_MODE:  # a real agent lists its slash commands right after session/new; this one's list holds Remote Control too (and comes at once, so a test need not wait)
            self.commands_update(session, float(os.environ.get("FAKE_ACP_RC_DELAY", "0.05")))
        elif PROFILE is not None and PROFILE["commands"]:  # a real agent lists its slash commands right after session/new
            threading.Timer(2.0, lambda: self.out.send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session.id, "update": {
                "sessionUpdate": "available_commands_update", "availableCommands": [
                    dict({"name": c["name"], "description": c.get("description", "")}, **({"input": {"hint": c["hint"]}} if c.get("hint") else {})) for c in PROFILE["commands"]]}}})).start()
        return dict(self.state_of(session), sessionId=session.id)

    def adopt(self, params):
        self.need_auth()
        session_id = params.get("sessionId")
        cwd = self.need_cwd(params)
        session = self.stored(session_id)
        if session is None:
            raise RpcError(-32002, "session not found", {"sessionId": session_id})
        session.cwd = cwd
        if self.forget:  # an adapter that does not keep what was set: the conversation replays, the settings do not come back
            session.mode = "default"
            session.options = {"model": "fast", "verbose": False}
        session.stuck = self.stuck
        session.silent = self.silent
        session.refuses = self.refuse_options
        return session

    def load_session(self, params):
        session = self.adopt(params)
        with self.sessions_lock:
            self.sessions[session.id] = session
        for update in session.history:
            self.out.send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session.id, "update": update}})
        if RC_MODE:
            self.commands_update(session, float(os.environ.get("FAKE_ACP_RC_DELAY", "0.05")))
        return self.state_of(session)

    def resume_session(self, params):
        session = self.adopt(params)
        with self.sessions_lock:
            self.sessions[session.id] = session
        if RC_MODE:
            self.commands_update(session, float(os.environ.get("FAKE_ACP_RC_DELAY", "0.05")))
        return self.state_of(session)

    def list_sessions(self, params):
        self.need_auth()
        cwd = params.get("cwd")
        found = [session for session in self.all_stored() if cwd in (None, session.cwd)]
        try:
            start = int(params.get("cursor") or 0)
            if start < 0:
                raise ValueError
        except (TypeError, ValueError):
            raise RpcError(-32602, "invalid cursor")
        page = found[start:start + self.list_page]
        result = {"sessions": [{"sessionId": session.id, "cwd": session.cwd, "title": session.title, "updatedAt": session.updated}
                               for session in page]}
        if start + self.list_page < len(found):
            result["nextCursor"] = str(start + self.list_page)
        return result

    def live(self, params):
        session = self.sessions.get(params.get("sessionId"))
        if session is None:
            raise RpcError(-32002, "session not found (not loaded in this process)", {"sessionId": params.get("sessionId")})
        return session

    def delete_session(self, params):
        """session/delete: the stored copy goes (a later session/list and session/load no longer know it); unknown ids are not an error."""
        self.need_auth()
        session_id = params.get("sessionId")
        with self.sessions_lock:
            live = self.sessions.pop(session_id, None)
        if live is not None:
            live.deleted = True
            if live.turn is not None:
                live.turn.cancel.set()
        if self.stored(session_id) is not None:
            try:
                os.remove(self.path_of(session_id))
            except OSError:
                pass
        return {}

    def fork_session(self, params):
        """session/fork: a new session with the source's history, memory, mode and options, in the cwd the client names."""
        self.need_auth()
        source_id = params.get("sessionId")
        source = self.sessions.get(source_id) or self.stored(source_id)
        if source is None:
            raise RpcError(-32002, "session not found", {"sessionId": source_id})
        forked = Session("fake-" + uuid.uuid4().hex[:12], self.need_cwd(params))
        forked.mode, forked.options, forked.title, forked.memory = source.mode, dict(source.options), source.title, source.memory
        forked.history = copy.deepcopy(source.history)
        with self.sessions_lock:
            self.sessions[forked.id] = forked
        self.persist(forked)
        return dict(self.state_of(forked), sessionId=forked.id)

    def steer(self, params):
        """`_session/steering`: inside a running turn the message becomes a chunk that shows what the agent received (text and `_meta`),
        outcome injected; with no turn it is `promptRequired` when the client said `_meta.steering.idleBehavior: "promptRequired"`, else
        `startedNewTurn` (what Claude and Codex do by default; the fake starts nothing)."""
        self.live(params)
        blocks = params.get("prompt")
        if not isinstance(blocks, list) or not blocks:
            raise RpcError(-32602, "prompt must be a non-empty array of content blocks")
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        text = "\n".join(block.get("text", "") for block in blocks if isinstance(block, dict) and block.get("type") == "text")
        turn = self.sessions[params["sessionId"]].turn
        if turn is not None:
            update = {"sessionUpdate": "agent_message_chunk", "messageId": turn.message_id,
                      "content": text_block("steered: %s | meta: %s" % (text, json.dumps(meta, sort_keys=True)))}
            self.out.send(turn.notification(update))
            turn.record(update)
            return {"outcome": "injected"}
        if (meta.get("steering") or {}).get("idleBehavior") == "promptRequired":
            return {"outcome": "promptRequired", "reason": "noRunningTurn"}
        return {"outcome": "startedNewTurn"}

    def close_session(self, params):
        session = self.live(params)
        if session.turn is not None:
            session.turn.cancel.set()
        with self.sessions_lock:
            self.sessions.pop(session.id, None)
        return {}

    def set_mode(self, params):
        session = self.live(params)
        mode = params.get("modeId")
        if session.refuses:
            raise RpcError(-32603, "no mode can be set on this session")
        if mode not in [item["id"] for item in MODES]:
            raise RpcError(-32602, "unknown mode %r" % (mode,))
        session.mode = mode
        self.persist(session)
        self.out.send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": session.id, "update": {"sessionUpdate": "current_mode_update", "currentModeId": mode}}})
        return {}

    def set_config_option(self, params):
        session = self.live(params)
        config_id, value = params.get("configId"), params.get("value")
        if session.refuses:
            if self.announce_refused and config_id in session.options:  # the value is in force and reported; only the setter is refused
                session.options[config_id] = value
                self.out.send({"jsonrpc": "2.0", "method": "session/update", "params": {
                    "sessionId": session.id, "update": {"sessionUpdate": "config_option_update", "configOptions": default_config_options(session.options)}}})
            raise RpcError(-32603, "no config option can be set on this session")
        if PROFILE is not None:
            known = {o["id"]: [c["value"] for c in o["options"]] for o in PROFILE["options"]}
            if config_id not in known or value not in known[config_id]:
                raise RpcError(-32602, "unknown config option or value %r=%r" % (config_id, value))
        elif config_id == "model":
            if session.stuck:
                raise RpcError(-32603, "the model cannot be set on this session")
            if value not in OPTION_VALUES["model"]:
                raise RpcError(-32602, "unknown value %r for model" % (value,))
        elif config_id == "verbose":
            if not isinstance(value, bool):
                raise RpcError(-32602, "verbose is a boolean")
        elif config_id == "effort" and "effort" in session.options:
            if value not in EFFORT_VALUES:
                raise RpcError(-32602, "unknown value %r for effort" % (value,))
        else:
            raise RpcError(-32602, "unknown config option %r" % (config_id,))
        session.options[config_id] = value
        self.persist(session)
        return {"configOptions": default_config_options(session.options)}

    def prompt(self, rpc_id, params):
        if RC_MODE and self.rc_offered():
            asked = rc_prompt(params.get("prompt"))
            if asked is not None:
                self.remote_control(rpc_id, self.live(params), asked[0])
                return
        session = self.live(params)
        blocks = params.get("prompt")
        if not isinstance(blocks, list):
            raise RpcError(-32602, "prompt must be an array of content blocks")
        directive = parse_directive(blocks)
        with session.lock:
            if session.turn is not None:
                raise RpcError(-32603, "a turn is already running in this session")
            turn = Turn(self, session, rpc_id, blocks)
            session.turn = turn
        user_text = turn.prompt_text()
        session.history.append({"sessionUpdate": "user_message_chunk", "messageId": "u-" + uuid.uuid4().hex[:12],
                                "content": text_block(user_text)})
        self.persist(session)
        threading.Thread(target=turn.run, args=(directive,), daemon=True).start()

    def finish_turn(self, turn, stop=None, fault=None, error=None):
        session = turn.session
        self.turns_done += 1
        turn.reap()
        try:
            self.persist(session)
        finally:
            session.turn = None
        if RC_MODE == "after_turn" and self.turns_done == 1:  # Claude Code's init frame has arrived: the adapter lists its own command now
            self.commands_update(session, 0.0)
        if turn.native:
            if error is None and stop != "cancelled":
                self.out.send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session.id, "update": {
                    "sessionUpdate": "usage_update", "used": 1200, "size": 200000, "cost": {"amount": 0.01, "currency": "USD"}}}})
            return
        if error is not None:
            self.answer(turn.rpc_id, error=error)
            return
        if fault == "dup_id":
            self.answer("wrong-id-" + str(turn.rpc_id), {"stopReason": stop})
        if fault == "coalesced_frames":
            self.out.send_together([turn.notification({"sessionUpdate": "agent_message_chunk", "messageId": turn.message_id,
                                                       "content": text_block("[co3]")}),
                                    {"jsonrpc": "2.0", "id": turn.rpc_id, "result": {"stopReason": stop}}])
            return
        result = {} if stop == "(none)" else {"stopReason": stop}  # "(none)": an answer with no stopReason at all (review of #147)
        if getattr(turn, "turn_usage", None):
            result["usage"] = turn.turn_usage
        self.answer(turn.rpc_id, result)

    # -- Remote Control (FAKE_ACP_RC) ------------------------------------------------------------------------------

    def rc_offered(self):
        return RC_MODE not in (None, "never") and (RC_MODE != "after_turn" or self.turns_done > 0)

    def commands_update(self, session, delay):
        """What a real agent lists as its slash commands: its own, and (when it offers it) Remote Control. One list, so a later one never drops the command."""
        commands = [dict({"name": c["name"], "description": c.get("description", "")}, **({"input": {"hint": c["hint"]}} if c.get("hint") else {}))
                    for c in (PROFILE["commands"] if PROFILE is not None else [])]
        if self.rc_offered():
            commands.append({"name": "remote-control", "description": RC_DESCRIPTION, "input": {"hint": "[session name | off]"}})
        threading.Timer(delay, lambda: self.out.send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session.id, "update": {
            "sessionUpdate": "available_commands_update", "availableCommands": commands}}})).start()

    def remote_control(self, rpc_id, session, argument):
        """`/remote-control` and `/remote-control off`, answered as the adapter does (dist/remote-control.js): no model turn, one message chunk, end_turn."""
        with open(os.path.join(self.store, "rc-calls.txt"), "a") as record:
            record.write("%s %s\n" % (session.id, "off" if (argument or "").strip().lower() == "off" else "connect"))
        if session.turn is not None or RC_MODE == "busy":
            raise RpcError(-32600, "Remote Control can't be changed while Claude is working. Try again when the turn ends.")
        if RC_MODE == "silent":
            return
        if (argument or "").strip().lower() == "off":
            session.rc_on = False
            text = "Remote Control is off. Run /remote-control to reconnect."
        elif RC_MODE == "fail":
            text = "Could not start Remote Control: Remote Control requires a claude.ai subscription. Run `claude auth login` to sign in with your claude.ai account."
        elif RC_MODE == "weird":
            text = "Something else entirely."
        else:
            session.rc_on = True
            text = "Remote Control is active. Continue this session from claude.ai/code or the Claude mobile app:\n\n%s\n\nRun /remote-control off to disconnect." % RC_LINK
        self.out.send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session.id, "update": {
            "sessionUpdate": "agent_message_chunk", "messageId": "rc-" + uuid.uuid4().hex[:8], "content": text_block(text)}}})
        self.answer(rpc_id, {"stopReason": "end_turn"})

    def watch_native_turns(self):
        path = os.path.join(self.store, "native-turn.json")
        while True:
            time.sleep(0.05)
            if not os.path.exists(path):
                continue
            with self.sessions_lock:
                targets = [s for s in self.sessions.values() if getattr(s, "rc_on", False) and s.turn is None]
            if not targets:
                continue
            try:
                with open(path) as handle:
                    spec = json.load(handle)
                os.remove(path)
            except (OSError, ValueError):
                continue
            session = targets[0]
            turn = Turn(self, session, None, [text_block(str(spec.get("text", "typed in the Claude app")))])
            turn.native = True
            with session.lock:
                if session.turn is not None:
                    continue
                session.turn = turn
            threading.Thread(target=turn.run, args=(spec.get("directive"),), daemon=True).start()

    # -- main loop --------------------------------------------------------------------------------------------------

    def serve(self):
        stdin = sys.stdin.buffer
        if RC_MODE:
            threading.Thread(target=self.watch_native_turns, daemon=True).start()
        while True:
            line = stdin.readline()
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                frame = json.loads(line)
            except ValueError:
                self.answer(None, error=RpcError(-32700, "parse error"))
                continue
            try:
                self.handle(frame)
            except Exception as error:  # a bug here must not stop the read loop
                sys.stderr.write("fake agent: %r\n" % (error,))
                sys.stderr.flush()
                if isinstance(frame, dict) and "id" in frame and "method" in frame:
                    self.answer(frame["id"], error=RpcError(-32603, "internal error"))
        self.out.stream.flush()
        exit_now(0)  # turn threads (a `hang`) must not keep the process alive


def main(argv=None):
    parser = argparse.ArgumentParser(description="A fake ACP v1 agent for tests (docs/ACP.md section 14).")
    parser.add_argument("--variant", default="default", choices=VARIANTS, help="a capability profile")
    parser.add_argument("--caps", help="JSON object merged over agentCapabilities; \"_no\": [...] removes features")
    parser.add_argument("--store", default=os.environ.get("FAKE_ACP_STORE"), help="where sessions persist")
    parser.add_argument("--name", default="fake-acp-agent")
    parser.add_argument("--profile", choices=sorted(PROFILES), help="a real agent's modes, options and commands (screenshots and the phone's screens)")
    parser.add_argument("--announce-refused", action="store_true", help="with --refuse-options: a refused session/set_config_option first reports the requested value in a config_option_update")
    parser.add_argument("--refuse-options", action="store_true", help="session/set_config_option answers -32603 for every option on a loaded or resumed session (with --variant silent: an adapter that omits its options and refuses a restore)")
    args = parser.parse_args(argv)
    if args.profile:
        global PROFILE
        PROFILE = PROFILES[args.profile]
        MODES[:] = PROFILE["modes"]
    try:
        override = json.loads(args.caps) if args.caps else {}
        if not isinstance(override, dict):
            raise ValueError("--caps must be a JSON object")
        caps, removed, auth = build_caps(override, args.variant)
    except ValueError as error:
        parser.error(str(error))
    store = args.store
    if store:
        os.makedirs(store, exist_ok=True)
    else:
        store = tempfile.mkdtemp(prefix="fake-acp-")
        atexit.register(shutil.rmtree, store, True)
    signal.signal(signal.SIGTERM, exit_on_sigterm)
    atexit.register(reap_children)
    Agent(caps, removed, store, args.name, auth, forget=args.variant == "forget", stuck=args.variant == "stuck",
          silent=args.variant == "silent", full=args.variant == "full",
          hang_revive=args.variant == "hangrevive", refuse_options=args.refuse_options, announce_refused=args.announce_refused).serve()


if __name__ == "__main__":
    main()
