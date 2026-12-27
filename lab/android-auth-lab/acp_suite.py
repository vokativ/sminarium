#!/usr/bin/env python3
"""acp_suite: the tablet runner for ACP sessions (docs/ACP.md), one or more harnesses per run, either backend. It sits beside run_suite.py,
job_each.py and cancel_test.py and writes one JSON line per task to a NEW results file (`--output`).

    scripts/install-and-test --apk <apk> -- python3 lab/android-auth-lab/acp_suite.py --backend app --harness omp --output <new>.jsonl
    scripts/tablet python3 lab/android-auth-lab/acp_suite.py --backend vm --harness omp --output <new>.jsonl

`--backend app` talks to the host app's JobServer (default http://127.0.0.1:8766, token ~/.config/phone-based-agent/app/jobserver-token);
`--backend vm` to agentd in the Linux VM (default http://127.0.0.1:8765, token ~/.config/phone-based-agent/vm/agentd-token). Both are
reached through `adb forward` made here with ANDROID_SERIAL, which scripts/tablet and scripts/install-and-test export; the suite never
runs adb outside that environment. The token is read from the file and never printed or written.

`--harness` may be given several times: the harnesses run one after another in one process, sharing the wake, the adb forward and the server,
each with its own session, rows and results file. With several, `--output out.jsonl` becomes one new file per harness, `out-<harness>.jsonl`
(a single harness keeps the name as given); every file holds the rows of one harness, as every earlier results file did. With `--backend vm`,
before each task the suite probes agentd's /v1/health on the forwarded port (one retry after 3 s); if it does not answer, the run writes a
`preflight` ERROR row `forwarder: <detail>`, does not try to clean up, skips the harnesses after it and exits 1. The rows also go to the
results ledger (lab/android-lab-common/results_ledger.py; PBA_LEDGER=off disables it), but only when a harness's run is over, with a `run_id`
(one per harness run) and `run_verdict`: a run that was interrupted or aborted, stopped on a preflight error, left the forwarder down, or has a
`cleanup` / `cleanup_*` row that is not PASS (or a clean-up that raised) is `not_clean`, and every one of its ledger rows then has the result
RUN_NOT_CLEAN (its own result in `own_result`, the reason in `detail`), so that a task PASS of such a run never settles `scripts/plan owed`.
The results file keeps every row with its own result.

Tasks, in this order (`--task NAME` repeatable; the default is all; the tasks that need a session share one, except `cancel` and
`restart_mid_turn`: each runs in a fresh session of its own, with the model set and guarded the same way, deleted at the end of the task
(a `cleanup` row names it), so that their long interrupted waits do not sit in the history of the others; their rows name that session):
  create_file         create the session with numbers.txt, wait for idle, record modes, config options and capabilities; one prompt
                      (job_each's): product.txt in the /files archive must hold the product and nothing else.
  memory              the same session: "remember the code word W", then "write the code word to word.txt": word.txt holds W.
  permission_allow    in the harness's own default mode: "run exactly `touch gated-allow.txt`"; a request is answered with the allow
                      option and the host must take the answer; PASS if the file exists and the turn ended end_turn with no unexpected
                      host event. NOT_ASKED (not green: exit 3 with the reason) if no request came although the harness advertises them and
                      the turn ended that way (the file state is in the detail; it is no evidence that a permission answer is enforced;
                      --ask-mode MODE switches the session to MODE and tries again, but only after an attempt that ended cleanly;
                      --permission-mode MODE runs both permission tasks in MODE from the start and puts the mode back: for Vibe, `ask`,
                      because in its default accept-edits the model writes the file with its edit tool after the shell command was rejected,
                      which says nothing about the reject). A turn
                      that failed (adapter exit, refusal, ...) is FAIL, with or without a request, and a failed attempt is never replaced
                      by a later clean one. For a harness with adapter.asks_permission false (Pi): PASS only if no request came, the file
                      was made and the turn ended cleanly.
  permission_reject   the same with gated-reject.txt and the reject option. The request must offer a real reject option; the suite
                      selects it, the host must accept the answer and record a `request_resolved` naming that option. PASS if the file
                      does NOT exist, the turn ended end_turn, cancelled or refusal, and a third prompt works. FAIL if there is no reject
                      option, or the host refused an answer (a 409 is tolerated only as the race of a cancel this task itself sent, with the
                      host's `cancelled` resolution recorded; the row carries attempted and accepted answers and `late_answers`).
  modes               one alternate mode, and one alternate value for each config option other than the model (a boolean flips): each
                      switched, checked in the snapshot, switched back. Not every mode or value. No quota. It runs before `cancel` and
                      `restart_mid_turn` because it needs the shared session's adapter live and sends no prompt to wake it: in the app
                      only one adapter lives at a time, and the isolated sessions of the two tasks after it park the shared one.
  cancel              `sh ./wait.sh` in the shell tool (`--cancel-style script`, the default since 3 November 2026): wait.sh is put in the work
                      directory by the suite; it runs `timeout <tag> sh -c '…'`, which writes one number a second to heartbeat.txt (through a
                      rename). The cancel goes out when the heartbeat advances (the command runs, also where `ps` shows nothing: OMP; the
                      process hook is looked at too: ps on the device for the app, pgrep as agent over ssh for the VM). PASS if the turn ends
                      cancelled within 30 s with no `cancel_forced`, the command was seen running, nothing with the tag survives and the
                      heartbeat has stopped, and the session takes a prompt (one that says the command was stopped on purpose, with any
                      request rejected: Vibe's model ran the stopped command again after a bare "Reply OK"). Evaluated in this order: FAIL;
                      PASS_FORCED (the host had to force the cancel); PASS_AFTER_CLOSE (the command was seen running, outlived the cancel and
                      `close` stopped it); PASS_PARTIAL (the turn was cancelled but the command was never seen running before the cancel,
                      whatever close found afterwards: evidence of the turn cancel only). `--cancel-style tail` is the older command
                      `timeout <tag> tail -f /dev/null`, seen in `ps` only. On the tablet (APK 50d2bd17) the script style gave the same or a
                      better result than the tail style on omp, claude, codex, agy and pi (OMP and agy PASS instead of PASS_PARTIAL) and showed
                      the same survivor of Codex (PASS_AFTER_CLOSE).
  restart_mid_turn    a long turn (`timeout <tag> tail -f /dev/null`), then the host is restarted (app: force-stop and the start intent;
                      VM: systemctl restart agentd over ssh); the session is parked with last_turn host_restarted, a synthesized error
                      answer, and no process with the tag survives the restart (checked before the session is revived); then "what was
                      the code word?" must be answered by a session revived by load (or resume) that remembers it. PASS_NO_MEMORY if the
                      host had to start a new adapter session. PASS_PARTIAL if the command was never seen running before the restart (the
                      recovery is shown, not that a restart stops a running command).
  transcript_redaction  the compacted transcript parses, has the prompts and the tool calls and no credential-shaped text; the /files
                      archive downloads complete.

Opt-in tasks (run only when named with --task, each in a session of its own, one feature each; added 2 November 2026 for the host-side gaps):
  send_next           ACP.md 6.4: a prompt sent while a 25 s command runs is queued (`queued`, snapshot `send_next`), sent only after the first
                      turn ended (`turn_started {from_queue}`), and both turns end end_turn in order.
  queue_control       6.4: `_phoneagent/dequeue` takes one queued prompt out (cancelled + `queue_dropped dequeued`, never started, the next goes
                      on); then Stop (`session/cancel`) with two prompts queued drops both (`queue_dropped cancelled`) and the session takes a prompt.
  steering            6.5 (only where the adapter announces `_meta.steering.supported`): `_session/steering` during a turn is answered `injected`,
                      recorded as a client event, starts no turn, and is refused 409 `not_running` once the turn ended; whether
                      the model acted on it (steered.txt) is recorded, not required.
  terminal_output     5.4 rule 2 (Codex, Pi: output only in `_meta`): every chunk of a 6-line command's output is its own live update, the transcript
                      holds the concatenation per terminal and the same text; INCONCLUSIVE if the harness sends no such chunk.
  delete_copy         6.6: after a delete of a PARKED session the harness's own store (hook: files/harness/<h>/home on the tablet via run-as, the
                      agent's dot directories in the VM) no longer holds the session where the reply says `deleted` and still holds it where the reply
                      says `unsupported` (OMP, agy); `GET harness-sessions` agrees. delete_copy_live: the same for an idle live adapter.
  list_import         6.7: a session deleted with harness_copy `keep` is listed, imported (with the picked model as `config`), shows the old user
                      messages as imported client events, and the first prompt revives it with its memory and no context_reset.
  fork                6.8 (the host's fork flag on: agentd AGENTD_ACP_UNSTABLE=fork, app start intent extra `acp_unstable fork`): the fork is a
                      parked session with a copy of the log, remembers the code word, and the source still does.

Capability proofs (added 3 November 2026; opt-in, each in a session of its own; `--task capabilities` selects all thirteen, in this order, and can be
combined with other `--task` names). Each hands the agent a fact it can only know from the INPUT, random per run (`--seed`), and passes only if the
reply holds it (a real model's words: case-insensitive substring, recorded, first 200 characters). Every row also lists `update_types`, the sorted
sessionUpdate types its turns carried, and `unknown_update_types`, those that ACP v1 does not know. SKIPPED (with the reason): the adapter does
not advertise the capability (the snapshot's promptCapabilities, configOptions, availableCommands), or MATRIX.md shows the harness has none (the
tables NO_PLAN, NO_FORM_ELICITATION, COMPACT_HARNESSES, each entry names its MATRIX row). NOT_SEEN (not green: exit 3, with the reason): a feature the
harness should have did not show up. The fake style (test-acp*) puts the answer where the fake agent can read it (see fake_acp_agent.py: read_images,
read_files, slash prompts) and treats every feature as expected.
  cap_image           SKIPPED unless promptCapabilities.image. A short word of IMAGE_WORDS (real words, only letters of the font) drawn into an RGB PNG
                      (pure-stdlib writer, stroke font FONT: letters 180 pixels high, strokes 34 pixels wide, wide margins) and sent as an `image` block with
                      "What word is written in this image?". PASS if the word is in the reply. This also needs the model to read the letters.
  cap_image_colour    SKIPPED unless promptCapabilities.image. A 256x256 PNG of one colour of IMAGE_COLOURS: PASS if the reply names it. Proves that the
                      image reached the model without depending on its reading skill.
  cap_pdf             a generated one-page PDF "Invoice total: <4 digits> EUR" (Helvetica, uncompressed), `client.upload`ed as invoice-<n>.pdf, named by a
                      `resource_link` (uri from the upload answer, name = its path) plus the ACP.md 6.3 hint block. PASS if the number is in the reply.
  cap_text_link       the same with codeword-<n>.txt: PASS on the code word.
  cap_text_embedded   SKIPPED unless promptCapabilities.embeddedContext. The code word only in an embedded `resource` block (a work-directory URI that
                      is not uploaded and does not exist): PASS on the word.
  cap_mention         notes-<n>.txt made with the session (extra files at create), named by a `resource_link` to its work_dir URI, nothing uploaded.
  cap_slash           the first advertised command of context, cost, usage, status, help is sent as the prompt text; PASS if the turn ends end_turn and
                      its message or tool text matches that command's regex. SKIPPED if none of the advertised commands is on that list (they are
                      named); NOT_SEEN if the harness advertises no command (MATRIX 2.3: all do; one trivial prompt is sent first if none was seen).
  cap_plan            a plan of exactly three steps (a.txt, b.txt, c.txt), naming the harness's own plan tool where it has one: PASS if a `plan` update has
                      at least three entries and the files are right. NOT_SEEN if no such plan update came; SKIPPED for Pi and agy (MATRIX 2.4: no plans).
  cap_usage           after one trivial turn: a `usage_update` with numeric used/size or cost, or usage / cost on the prompt result; the row says which.
  cap_config          every boolean config option (flip, snapshot, trivial prompt must still end end_turn, flip back, snapshot) and the thought-level option
                      (category thought_level, or id/name with thought, effort, thinking, reasoning: another value, same); never model or mode; restored
                      on every exit path. SKIPPED if the session has neither.
  cap_elicitation     the harness is told to ask through its question tool (Claude AskUserQuestion, Vibe ask_user_question, OMP ask, else generic) with the
                      options red, green, blue; the suite answers the `elicitation/create` form by its own schema with `accept` and one random option.
                      PASS if the reply names the choice and the host recorded `request_resolved` accept. SKIPPED for Pi (MATRIX 2.5: no form
                      elicitation); NOT_SEEN if no form came (or none with a single choice).
  cap_elicitation_multi  the same with "allow choosing several": two random options in an array-of-choices field (`items` enum or anyOf).
  cap_compaction      SKIPPED unless `compact` is an advertised command (NOT_SEEN for Claude and Codex, which have it): a random code word, `/compact`,
                      then the recall question. For Pi, OMP and agy a long filler turn comes after the code word (Pi and OMP refuse to compact a
                      short session; agy's marker needs a context to drop from). PASS if the word comes back, the /compact turn ended end_turn AND the
                      harness's own marker was seen (COMPACTION_MARKERS: compaction_update completed for Claude and Codex, the adapter's or command's
                      own output for Pi and OMP, Vibe's compaction tool call, the drop of agy's reported context); never the model's words. Without
                      the marker (a no-op or refused /compact) NOT_SEEN; a failed compaction FAIL. The row holds the marker, its evidence, a short
                      trace of the /compact turn and the /compact response's error, if any.

Results: PASS, FAIL, ERROR (the suite could not do what it meant to), NOT_ASKED (no permission request although the harness advertises
them: incomplete coverage, exit 3), NOT_SEEN (a capability the harness should have did not show up: exit 3), SKIPPED (with the reason),
PASS_AFTER_CLOSE, PASS_FORCED, PASS_NO_MEMORY, PASS_PARTIAL, INCONCLUSIVE, UNVERIFIED (a hook could not look or act: no ssh, no sudo, no process view, `--keep`: the
evidence the task exists for is missing; exit 3). SKIPPED is only a capability the adapter does not have.
Exit 0 only if every task of the whole suite ran and its result is PASS, PASS_AFTER_CLOSE or SKIPPED; 3 if every result is good,
PASS_PARTIAL, NOT_ASKED, NOT_SEEN or UNVERIFIED but the evidence is incomplete (one of those, or only some tasks selected; the reason is printed);
130 if interrupted (also in the preflight); else
1. Every row, also of a partial run, carries apk_sha256, the evidence label, the adapter and harness versions and the model record
(`model`: wanted, set, was; `model_requested`; `model_effective`). `--model` is `auto` (default) or exactly the harness's D10 test model
(or its alias): `none` and other values are refused with exit 2. An app run on a real harness needs INSTALLED_APK_SHA256 (scripts/
install-and-test exports it after checking the device's APK) and refuses without it. The verifiers read files, tool calls and the host's
own events, never the agent's words, except `memory`'s recall question and the capability proofs, which can only be answered in words.

--permissions allow (default) answers every request with the first allow_once option; ask-first holds the first request of each turn
(--hold-seconds, default 5) so the pending request can be seen in the snapshot, then allows it. Hooks (adb, ssh) are objects the tests
replace; see Hooks. --prompt-style fake sends @fake directives (docs/ACP.md section 14, and the suite-only keys in fake_acp_agent.py) for the
harnesses test-acp*, whose agent runs no tools: the prompts differ, the checks do not.
"""
import argparse
import base64
import contextlib
import copy
import datetime
import json
import math
import os
import pathlib
import random
import re
import secrets
import shlex
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.parse
import uuid
import zlib

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "client"))
sys.path.insert(0, str(HERE.parent / "android-lab-common"))
import runner_common  # noqa: E402
import results_ledger  # noqa: E402  (one line per task row for every runner; PBA_LEDGER=off disables it)
import acpclient  # noqa: E402
from acpclient import AcpClient, ApiError  # noqa: E402

PACKAGE = "com.vokativ.phoneagent.authlab"
RUN_NOT_CLEAN = "RUN_NOT_CLEAN"  # ledger result of every row of a run that was interrupted or did not clean up (Run.flush_ledger)
TASKS = ["create_file", "memory", "permission_allow", "permission_reject", "modes", "cancel", "restart_mid_turn", "transcript_redaction"]
# run only when named with --task (they spend extra prompts for one feature): send_next, queue_control, steering (ACP.md 6.4, 6.5), terminal_output
# (5.4 rule 2), delete_copy and delete_copy_live (6.6), list_import (6.7), fork (6.8, needs the host's fork flag), and the capability proofs
# (CAPABILITY_TASKS, which `--task capabilities` selects as a group)
CAPABILITY_TASKS = ["cap_image", "cap_image_colour", "cap_pdf", "cap_text_link", "cap_text_embedded", "cap_mention", "cap_slash", "cap_plan", "cap_usage", "cap_config",
                    "cap_elicitation", "cap_elicitation_multi", "cap_compaction"]
GROUPS = {"capabilities": CAPABILITY_TASKS}
OPT_IN_TASKS = ["send_next", "queue_control", "steering", "terminal_output", "delete_copy", "delete_copy_live", "list_import", "fork", *CAPABILITY_TASKS]
ISOLATED = ("cancel", "restart_mid_turn", *OPT_IN_TASKS)  # tasks that run in a session of their own: a long interrupted wait must not leak into the others
GOOD = ("PASS", "PASS_AFTER_CLOSE", "SKIPPED")
# Passed, or not contradicted, but without the evidence the task exists for (a cancel or restart whose target command was never seen
# running; a permission task whose harness never asked; a capability the harness should have that did not show up): never green; the run exits 3
# and says why, as for an incomplete run.
INCOMPLETE = ("PASS_PARTIAL", "NOT_ASKED", "NOT_SEEN", "UNVERIFIED")
PROMPT = ("Read the two integers in numbers.txt, compute their product with a shell command, and write only the "
          "product to a new file named product.txt. Then reply DONE.")  # job_each.py's, word for word
RESTART_PROMPT = "count slowly: run `sleep 60` then reply DONE"
RECALL_PROMPT = "What was the code word I told you? Answer with the word only."
TRIVIAL_PROMPT = "Reply with the single word OK."
# After a cancel the next prompt only has to show that the session takes one. Vibe's model took "Reply with the single word OK" as a cue to run the
# interrupted `sh ./wait.sh` again (3 November 2026: 10 of 17 tablet runs ended ERROR; the 6 that recorded the events all show the cancel answered in
# 0.2 s, then the new prompt, then the tool call and its permission request, and the 10-minute command held the turn): the prompt says the command was
# stopped on purpose, and the task rejects any request in that turn.
AFTER_CANCEL_PROMPT = "The previous command was stopped on purpose. Do not run it again or any other command. Reply with the single word OK."
MAX_FILE = 64  # bytes: product.txt and word.txt hold one short value
WORDS = ("walrus", "kumquat", "marmot", "zephyr", "quartz", "bobbin", "tundra", "falcon", "pelican", "saffron", "vortex", "lantern")
BAD_HOST_EVENTS = ("host_restarted", "adapter_exited", "stalled", "protocol_error", "cancel_forced")
# D10 (docs/DECISIONS.md): while everything is testing, every harness runs its provider's cheapest model (the values of JobSessions
# and agentd's TEST_MODELS). A session picks it through the adapter's `model` config option; `--model` is `auto` or that exact model.
TEST_MODELS = {"codex": "gpt-6-luna", "claude": "claude-haiku-5-5", "agy": "gemini-3.8-flash", "pi": "openai/gpt-6-luna",
               "omp": "openai-codex/gpt-6-luna", "vibe": "mistral-medium-3.5"}
# Values an adapter may offer instead of the exact test model: Claude Code names its models by alias (`haiku` = the cheapest, D10).
MODEL_ALIASES = {"claude-haiku-5-5": ("haiku",)}
# D11 (18 October 2026): OMP with Claude is not tested, and Pi with Claude was removed (Anthropic bills third-party use as extra usage,
# which the owner keeps off). No prompt may ever go to a model on these routes; the OMP and Pi defaults are Anthropic models, so the
# suite sets the test model first and checks it again before every prompt.
FORBIDDEN_MODELS = {"omp": ("anthropic/", "claude"), "pi": ("anthropic/", "claude")}

# -- the capability tasks (docs/ACP.md 6.2, 6.3, 7; added 3 November 2026) -------------------------------------------------------------
# Every sessionUpdate type of ACP v1 (schema 1.28.0, stable): a type a capability task saw that is not among them is named in its row's
# `unknown_update_types` (the unstable plan_update, subagent_update and the like, an adapter's own `_...` types).
KNOWN_UPDATES = ("user_message_chunk", "agent_message_chunk", "agent_thought_chunk", "tool_call", "tool_call_update", "plan", "available_commands_update",
                 "current_mode_update", "config_option_update", "session_info_update", "usage_update", "notice", "compaction_update",
                 "compaction_summary_chunk")
# cap_slash sends the first advertised command of this list (every one of them only reads) as the prompt; the reply, or the text of the turn's
# tool calls, must match its regex (case-insensitive).
SLASH_SAFE = (("context", r"token"), ("cost", r"cost|\$|token"), ("usage", r"token|usage|%|limit"), ("status", r"model|session|status"),
              ("help", r"command|help"))
# Where private-artifacts/acp-audit/MATRIX.md shows that a harness has no such feature the capability task is SKIPPED with the row cited; for any
# other harness a feature that did not show up is NOT_SEEN (not green), never PASS.
NO_PLAN = {"pi": "MATRIX 2.4, `plan` row: Pi emits no plan update", "agy": "MATRIX 2.4, `plan` row: agy emits no plan update (binary strings, low confidence)"}
NO_FORM_ELICITATION = {"pi": "MATRIX 2.5, `elicitation/create` form row: Pi has no form elicitation (only extension select/confirm, never for tools)"}
COMPACT_HARNESSES = ("claude", "codex")  # MATRIX 2.4, `compaction_update` row: these two send compaction_update; a missing `compact` command is NOT_SEEN
# cap_compaction: a filler turn after the code word for Pi and OMP (they compact only what lies before their newest ~20k tokens) and for agy
# (its marker is the drop of the context it reports, which needs a big context to drop from)
COMPACT_FILLER = ("pi", "omp", "agy")
# The sentence that makes each harness ask through its own question tool (MATRIX 2.5); any other harness gets the generic one.
ASK_LEAD = {"claude": "Use the AskUserQuestion tool", "vibe": "Use your ask_user_question tool", "omp": "Use your ask tool"}
ASK_GENERIC = "Use your interactive question tool (the one that shows me a form to choose from, not a question typed in your reply)"
COLOURS = ("red", "green", "blue")
# What the fake advertises for the commands the capability tasks look for (a real harness sends its own list after session/new)
FAKE_COMMANDS = [{"name": "context", "description": "Show the context usage"}, {"name": "compact", "description": "Compact the conversation"},
                 {"name": "review", "description": "Review the changes"}]
# A stroke font for the letters cap_image draws (no I, L, O, Q or S: letters a model reads as another letter or a digit): each letter is a list of
# polylines on a grid 4 units wide and 6 high (y down), drawn as thick round-ended strokes. It replaced a 5x7 bitmap font (3 November 2026): the
# blocky pixel letters were misread by Pi's, Codex's and once OMP's route of gpt-6-luna (WATER as "HATE?", BEACH as "EPOCH") although the same
# routes read a word typed in an ordinary typeface (the phone's photo test, ACP_CLIENT.md section 6) and named the colour of cap_image_colour.
_ARC_TOP, _ARC_BOTTOM = ((4, 1), (3, 0), (1, 0), (0, 1)), ((0, 5), (1, 6), (3, 6), (4, 5))
FONT = {
    "A": (((0, 6), (2, 0), (4, 6)), ((0.7, 4), (3.3, 4))),
    "B": (((0, 0), (0, 6), (3.2, 6), (4, 5.3), (4, 3.7), (3.2, 3), (0, 3)), ((0, 0), (2.8, 0), (3.6, 0.7), (3.6, 2.3), (2.8, 3))),
    "C": ((*_ARC_TOP, *_ARC_BOTTOM),),
    "D": (((0, 0), (0, 6), (2.5, 6), (4, 4.5), (4, 1.5), (2.5, 0), (0, 0)),),
    "E": (((4, 0), (0, 0), (0, 6), (4, 6)), ((0, 3), (3, 3))),
    "F": (((4, 0), (0, 0), (0, 6)), ((0, 3), (3, 3))),
    "G": ((*_ARC_TOP, *_ARC_BOTTOM, (4, 3.3), (2.3, 3.3)),),
    "H": (((0, 0), (0, 6)), ((4, 0), (4, 6)), ((0, 3), (4, 3))),
    "J": (((4, 0), (4, 5), (3, 6), (1, 6), (0, 5)),),
    "K": (((0, 0), (0, 6)), ((4, 0), (0, 3.6)), ((1.3, 2.8), (4, 6))),
    "M": (((0, 6), (0, 0), (2, 3.5), (4, 0), (4, 6)),),
    "N": (((0, 6), (0, 0), (4, 6), (4, 0)),),
    "P": (((0, 6), (0, 0), (3, 0), (4, 0.8), (4, 2.4), (3, 3.2), (0, 3.2)),),
    "R": (((0, 6), (0, 0), (3, 0), (4, 0.8), (4, 2.4), (3, 3.2), (0, 3.2)), ((2, 3.2), (4, 6))),
    "T": (((0, 0), (4, 0)), ((2, 0), (2, 6))),
    "U": (((0, 0), (0, 5), (1, 6), (3, 6), (4, 5), (4, 0)),),
    "V": (((0, 0), (2, 6), (4, 0)),),
    "W": (((0, 0), (1, 6), (2, 2.5), (3, 6), (4, 0)),),
    "X": (((0, 0), (4, 6)), ((4, 0), (0, 6))),
    "Y": (((0, 0), (2, 3)), ((4, 0), (2, 3), (2, 6))),
    "Z": (((0, 0), (4, 0), (0, 6), (4, 6)),),
}
IMAGE_LETTERS = "".join(sorted(FONT))
# cap_image: short real words from FONT's letters only (a model reads a word better than random letters)
IMAGE_WORDS = ("BEACH", "ZEBRA", "WATER", "CRANE", "BREAD", "TRUCK", "PAPER", "HEART", "MARCH", "DANCE", "CHART", "GRAPE", "TRACK", "FRAME",
               "CREAM", "DREAM", "EARTH", "PEACH", "WHEAT", "CAMP", "DUCK")
FAKE_WORD_KEY = "phoneagent-fake-word"  # the tEXt chunk the fake agent reads the word from (fake_acp_agent.PNG_WORD_KEY); never written for a real run


def png_chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def render_word_png(word, fake_word=None, unit=30, stroke=34):
    """`word` (letters of FONT) in black strokes `stroke` pixels wide on white, a FONT unit `unit` pixels (letters 6 units = 180 pixels high and 4
    wide, 2 units apart, 3 units of margin), edges anti-aliased: an 8-bit RGB PNG written with the standard library only. With `fake_word` (fake style only) a
    tEXt chunk FAKE_WORD_KEY carries the word for the fake agent, which cannot see."""
    radius, margin = stroke / 2, 3 * unit
    width, height = 2 * margin + len(word) * 4 * unit + (len(word) - 1) * 2 * unit, 2 * margin + 6 * unit
    ink = [[0.0] * width for _ in range(height)]
    for index, letter in enumerate(word):
        left = margin + index * 6 * unit
        for line in FONT[letter]:
            points = [(left + x * unit, margin + y * unit) for x, y in line]
            for (ax, ay), (bx, by) in zip(points, points[1:]):
                dx, dy = bx - ax, by - ay
                length2 = dx * dx + dy * dy
                for py in range(int(min(ay, by) - radius - 1), int(max(ay, by) + radius + 2)):
                    row = ink[py]
                    for px in range(int(min(ax, bx) - radius - 1), int(max(ax, bx) + radius + 2)):
                        t = max(0.0, min(1.0, ((px + 0.5 - ax) * dx + (py + 0.5 - ay) * dy) / length2))
                        distance = math.hypot(px + 0.5 - ax - t * dx, py + 0.5 - ay - t * dy)
                        cover = radius + 0.5 - distance
                        if cover > row[px]:
                            row[px] = min(1.0, cover)
    raw = bytearray()
    for row in ink:
        raw += b"\0" + bytes(value for cover in row for value in (round(255 * (1 - cover)),) * 3)
    png = b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    if fake_word:
        png += png_chunk(b"tEXt", FAKE_WORD_KEY.encode() + b"\0" + fake_word.encode("latin-1"))
    return png + png_chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + png_chunk(b"IEND", b"")


IMAGE_COLOURS = (("red", (220, 20, 20)), ("green", (20, 170, 40)), ("blue", (20, 60, 220)), ("yellow", (245, 220, 0)), ("purple", (130, 30, 170)),
                 ("orange", (250, 130, 0)))


def render_colour_png(rgb, fake_word=None, size=256):
    """A `size` square RGB PNG of one colour (standard library only); `fake_word` as in render_word_png."""
    raw = (b"\0" + bytes(rgb) * size) * size
    png = b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
    if fake_word:
        png += png_chunk(b"tEXt", FAKE_WORD_KEY.encode() + b"\0" + fake_word.encode("latin-1"))
    return png + png_chunk(b"IDAT", zlib.compress(raw, 9)) + png_chunk(b"IEND", b"")


def make_pdf(text):
    """A valid one-page PDF (Helvetica, an uncompressed content stream, a correct xref table) that shows `text` in one `Tj`."""
    shown = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 24 Tf 72 720 Td ({shown}) Tj ET"
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
               f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n" + "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    return out + (xref + f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{len(out)}\n%%EOF\n").encode("latin-1")


def update_of(event):
    """The `update` object of a session/update event, else {}."""
    if event.get("kind") != "update":
        return {}
    return ((event.get("msg") or {}).get("params") or {}).get("update") or {}


def update_census(events):
    """The sorted sessionUpdate types of a list of events, and those among them that ACP v1 does not know: in every capability row."""
    seen = sorted({update_of(event).get("sessionUpdate") for event in events if update_of(event).get("sessionUpdate")})
    return {"update_types": seen, "unknown_update_types": [kind for kind in seen if kind not in KNOWN_UPDATES]}


def compaction_statuses(events):
    """The status of every `compaction_update` among the events, in order (ACP v1: in_progress, completed, failed, cancelled, or another word)."""
    return [str(update_of(event).get("status") or "") for event in events if update_of(event).get("sessionUpdate") == "compaction_update"]


def compaction_trace(events, limit=160):
    """What a /compact turn showed, short: one entry per update (type, a tool call's title and status, the first `limit` characters of its text);
    recorded in cap_compaction's row so a marker can be read from real transcripts."""
    trace = []
    for event in events:
        update = update_of(event)
        kind = update.get("sessionUpdate")
        if not kind or kind in ("usage_update", "available_commands_update"):
            continue
        content = update.get("content")
        text = content.get("text") if isinstance(content, dict) else ""
        if not text and isinstance(content, list):
            text = " ".join(str(((c or {}).get("content") or {}).get("text") or "") for c in content if isinstance(c, dict))
        entry = {"type": kind}
        for key in ("title", "status"):
            if update.get(key) is not None:
                entry[key] = update[key]
        if text:
            entry["text"] = text[:limit]
        if not trace or trace[-1] != entry:
            trace.append(entry)
    return trace


# How each harness shows that its /compact really compacted (the marker the harness or its adapter writes, never the model's words), read from the
# sources and from transcripts of 3 November 2026. The value is (kind, pattern): `compaction_update` (ACP v1 status completed/failed), `text`
# (the /compact turn's message text matches the completed pattern; the failed pattern makes it FAIL), `tool` (a tool_call_update whose title
# matches, with status completed; status failed makes it FAIL), `usage_drop` (the context the harness reports for the next turn is under that
# fraction of the context before /compact).
COMPACTION_MARKERS = {
    # claude-agent-acp and codex-acp send compaction_update (MATRIX 2.4)
    "claude": ("compaction_update", None, None),
    "codex": ("compaction_update", None, None),
    # pi-acp answers /compact itself, without the model: "Compaction completed." and "Tokens before: N", then the summary (pi-acp dist prompt())
    "pi": ("text", re.compile(r"^Compaction completed\.(?: \(custom instructions applied\))?\nTokens before: \d+"), re.compile(r"Nothing to compact|compact failed")),
    # OMP's /compact command handler writes "Compaction complete. Tokens: a -> b (saved c)." or "Compaction failed: <why>" (omp 18.16.0 binary)
    "omp": ("text", re.compile(r"^Compaction complete\."), re.compile(r"^Compaction failed")),
    # Vibe's ACP agent wraps the compaction in a tool call: "Compacting conversation history..." then "Compacted conversation history" completed, or
    # "Compaction failed" failed (vibe/acp/utils.py compact_start_update, compact_end_update, compact_error_update; 3.0.4)
    "vibe": ("tool", re.compile(r"^Compacted conversation history$"), re.compile(r"^Compaction failed$")),
    # agy sends nothing of its own during /compact (only the echoed /compact and the model's summary: tablet and VM, 3 November 2026; in the VM the
    # model's thought said "/compact triggers a specific workflow, but the details are missing"), so its words prove nothing. What agy itself
    # reports is the token count of every prompt (result.usage): after the filler turn, a real compaction makes the next turn's context (input plus
    # cached input) drop to under half of the filler turn's. A drop is the marker; none is NOT_SEEN.
    "agy": ("usage_drop", 0.5, None),
}


def context_tokens(turn):
    """The context a prompt answer reports: usage inputTokens plus cachedReadTokens (ACP v1 Usage), None without them."""
    usage = (((turn or {}).get("response") or {}).get("result") or {}).get("usage") or {}
    numbers = [usage.get(key) for key in ("inputTokens", "cachedReadTokens") if isinstance(usage.get(key), (int, float))]
    return sum(numbers) if numbers else None


def compaction_verdict(harness, events, text, before=None, after=None):
    """(state, evidence) of a /compact turn by COMPACTION_MARKERS: state "completed", "failed" or None (no marker seen; also for a harness without
    an entry). A fake harness (test-acp*) is judged like Claude: its /compact sends compaction_update."""
    kind, done, failed = COMPACTION_MARKERS.get("claude" if harness.startswith("test-acp") else harness, (None, None, None))
    if kind == "compaction_update":
        statuses = compaction_statuses(events)
        if any(s in ("failed", "cancelled") for s in statuses):
            return "failed", f"compaction_update {statuses}"
        return ("completed", f"compaction_update {statuses}") if "completed" in statuses else (None, f"compaction_update {statuses}")
    if kind == "text":
        line = text.strip()
        if done.search(line):
            return "completed", line.splitlines()[0][:120]
        if failed.search(line):
            return "failed", line[:160]
        return None, line[:160]
    if kind == "tool":
        for event in events:
            update = update_of(event)
            if update.get("sessionUpdate") == "tool_call_update" and update.get("title"):
                if done.search(update["title"]) and update.get("status") == "completed":
                    return "completed", f"tool_call_update {update['title']!r} completed"
                if failed.search(update["title"]) or update.get("status") == "failed":
                    return "failed", f"tool_call_update {update.get('title')!r} {update.get('status')}"
        return None, "no compaction tool call"
    if kind == "usage_drop":
        if not before or after is None:
            return None, f"no reported context to compare (before {before}, after {after})"
        evidence = f"context {before} tokens before /compact, {after} after"
        return ("completed", evidence + f" (under {done:.0%})") if after < before * done else (None, evidence + " (no drop)")
    return None, "no marker defined for this harness"


def turn_texts(events):
    """What a turn said: its message text and the text its tool calls show (title, content text, raw output); for a slash command whose answer a
    harness gives as a tool result. Not the user's echo, not the command list, not the usage numbers."""
    parts = []
    for event in events:
        update = update_of(event)
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            parts.append(str((update.get("content") or {}).get("text") or ""))
        elif kind in ("tool_call", "tool_call_update"):
            parts.append(str(update.get("title") or ""))
            for item in update.get("content") or []:
                inner = item.get("content") if isinstance(item, dict) else None
                if isinstance(inner, dict) and isinstance(inner.get("text"), str):
                    parts.append(inner["text"])
            if update.get("rawOutput") is not None:
                parts.append(json.dumps(update["rawOutput"]))
    return "\n".join(parts)


def choice_values(node):
    """[(value, title)] of a JSON-schema node with a fixed set of strings: `enum` (with `enumNames` as titles), or `oneOf` / `anyOf` of `const`s."""
    if not isinstance(node, dict):
        return []
    if isinstance(node.get("enum"), list):
        names = node.get("enumNames") if isinstance(node.get("enumNames"), list) else []
        return [(value, str(names[index]) if index < len(names) else str(value)) for index, value in enumerate(node["enum"]) if isinstance(value, str)]
    for key in ("oneOf", "anyOf"):
        found = [(item["const"], str(item.get("title", item["const"]))) for item in node.get(key) or []
                 if isinstance(item, dict) and isinstance(item.get("const"), str)]
        if found:
            return found
    return []


def choice_fields(schema):
    """[(property, "one" | "many", [(value, title)])] of the form fields that are a choice: a single one (enum, oneOf, anyOf of consts) or several
    (an array whose items are such a choice), in the schema's order."""
    fields = []
    for name, node in ((schema or {}).get("properties") or {}).items():
        if not isinstance(node, dict):
            continue
        if node.get("type") == "array" or "items" in node:
            options = choice_values(node.get("items"))
            if options:
                fields.append((name, "many", options))
        else:
            options = choice_values(node)
            if options:
                fields.append((name, "one", options))
    return fields


class Unsupported(Exception):
    """A hook cannot do what the run needs here (no ssh, no sudo, not the app's backend): the task is SKIPPED with this reason."""


class Unavailable(Unsupported):
    """A hook cannot look or act (no ssh, no sudo, no process view): the evidence the task exists for is missing, so the row is UNVERIFIED (exit 3),
    never SKIPPED. Only a capability the adapter lacks is a legitimate SKIPPED (a plain Unsupported)."""


class StoreScanError(Exception):
    """A scan of a harness's own store did not finish cleanly (a failed ssh or sudo, an unreadable directory, find or grep errors, output cut short): what it
    found is NOT the whole store, so an empty list proves nothing (review round 3, CLIENT-07)."""


def scan_paths(out, prefix, minimum_dirs=1):
    """The paths of a store scan whose script ends with `SCAN-DONE <directories scanned> <failures>`: only a complete scan with no failure and at least
    `minimum_dirs` readable directories counts. Anything else (no such line, a failure, `SCAN-NOBASE`) raises StoreScanError, never an empty list."""
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    if "SCAN-NOBASE" in lines:
        raise StoreScanError("the harness's store directory is missing or not readable")
    done = [line for line in lines if line.startswith("SCAN-DONE ")]
    if len(done) != 1 or lines[-1] != done[0]:
        raise StoreScanError("the store scan did not finish (its last line is missing)")
    fields = done[0].split()
    if len(fields) != 3 or not fields[1].isdigit() or not fields[2].isdigit():
        raise StoreScanError("the store scan ended with an unreadable summary")
    if int(fields[2]) != 0:
        raise StoreScanError("find or grep reported errors while scanning the store")
    if int(fields[1]) < minimum_dirs:
        raise StoreScanError("no store directory could be read")
    return sorted({line for line in lines[:-1] if line.startswith(prefix)})


class TaskError(Exception):
    """The suite could not carry the task out (not a verdict on the harness): result ERROR."""


class Refused(TaskError):
    """The run must not send one more prompt: the session's model is not the D10 test model of the harness's tested route, or it is a
    route D11 keeps off. The run stops (result ERROR, `refused`), spends no quota and exits 1. `stage` says when it was found:
    `before_send` (the guard before a prompt, or the host's own refusal to send it: no prompt went out) or `after_send` (the check after
    a turn: that turn may have run on the wrong model)."""

    def __init__(self, message, stage="before_send"):
        super().__init__(message)
        self.stage = stage


# -- hooks ----------------------------------------------------------------------------------------------------------------

class Hooks:
    """What the suite does to the device or the VM outside the HTTP API. The tests replace it; the two real ones follow."""

    def setup(self):
        """Once, before the first request (ports forwarded, screen awake)."""

    def check_restart(self):
        """Raise Unsupported now if restart_server would; called before the long turn the restart interrupts."""
        raise Unavailable("no restart hook")

    def restart_server(self, unproven=False, start_intent=None):
        """Stop the server (or the whole app) and start it again with the intent of this run. Returns how, in words. The caller waits for
        the health answer. Unsupported if it cannot be done."""
        raise Unavailable("no restart hook")

    def survivors(self, tag):
        """The command lines of processes of the harness's tool that still run: those mentioning `sleep <tag>`. [] if none; Unsupported
        if it cannot be looked at."""
        raise Unavailable("no process hook")

    def ssh(self, command, timeout=60):
        """(exit code, stdout) of a command in the VM as the privileged user. Unsupported without ssh."""
        raise Unavailable("no ssh hook")

    def harness_store(self, harness, needles):
        """The paths in the harness's OWN session store (not the host's) that carry one of the needles in their name or their content: the
        proof that a delete reached the harness. [] if none; Unsupported if the store cannot be looked at."""
        raise Unavailable("no harness store hook")


class UnavailableHooks(Hooks):
    """The hooks of a run that cannot reach the device (no ANDROID_SERIAL): every hook says why, so the tasks that need one are SKIPPED."""

    def __init__(self, reason):
        self.reason = reason

    def check_restart(self):
        raise Unavailable(self.reason)

    def restart_server(self, unproven=False, start_intent=None):
        raise Unavailable(self.reason)

    def survivors(self, tag):
        raise Unavailable(self.reason)

    def ssh(self, command, timeout=60):
        raise Unavailable(self.reason)


def long_command(harness, seconds):
    """The shell command the cancel and restart tasks wait on: `timeout N tail -f /dev/null` for every harness, because `sleep N` fails
    two ways (measured on the tablet, 1 November 2026): Claude Code's Bash tool refuses a standalone `sleep` ("blocked ... as a standalone
    command"), and OMP runs `sleep` inside its own shell, where no process shows in `ps` (30 s of looking found none), so a cancel could
    not be shown to stop anything. `timeout` and `tail` are real processes with the number in the command line."""
    return f"timeout {seconds} tail -f /dev/null"


def wait_script(seconds):
    """wait.sh of the cancel task's `script` style (added 3 November 2026, because Vibe's model often did not run `timeout N tail -f /dev/null`):
    a foreground wait that proves it runs and stops. `timeout N` ends it by itself after N seconds and carries the tag the process hook looks for;
    the loop writes one number a second to heartbeat.txt (through a rename: a reader never sees a half-written file), so the suite sees the command
    run where `ps` shows nothing (OMP) and sees the heartbeat stop after a cancel."""
    return ("#!/bin/sh\n"
            f"exec timeout {int(seconds)} sh -c 'n=0; while :; do n=$((n+1)); echo $n > heartbeat.tmp && mv heartbeat.tmp heartbeat.txt; sleep 1; done'\n")


def tag_pattern(tag):
    """A regex for `sleep <tag>` (or `timeout <tag>`) as one word in a command line, built so that the command that looks for it does not find itself."""
    return re.compile(r"(?<![0-9])(?:sleep|timeout)\s+" + re.escape(str(tag)) + r"(?![0-9])")


class AdbHooks(Hooks):
    """The app backend on the tablet. adb takes the device from ANDROID_SERIAL (scripts/tablet exports it): no adb call is made without it."""

    def __init__(self, url, serial=None):
        self.port = urllib.parse.urlsplit(url).port
        self.serial = serial or os.environ.get("ANDROID_SERIAL")
        if not self.serial:
            raise Unavailable("ANDROID_SERIAL is not set: run inside scripts/tablet or scripts/install-and-test")

    def adb(self, *args, timeout=60, check=True):
        return runner_common.adb(self.serial, *args, timeout=timeout, check=check)

    def wake(self):
        """The server has no network with the screen off or locked (docs/TESTING.md, Runbook: the tablet): wake and unlock as run_suite.py does."""
        if "mWakefulness=Awake" not in self.adb("shell", "dumpsys", "power") or "isKeyguardShowing=true" in self.adb("shell", "dumpsys", "window"):
            self.adb("shell", "input", "keyevent", "KEYCODE_WAKEUP", check=False)
            time.sleep(1)
            self.adb("shell", "wm", "dismiss-keyguard", check=False)
            time.sleep(2)

    def setup(self):
        self.wake()
        if self.port:
            self.adb("forward", f"tcp:{self.port}", f"tcp:{self.port}", timeout=15)

    def check_restart(self):
        pass  # force-stop and am start need nothing more than adb

    def restart_server(self, unproven=False, start_intent=None):
        self.adb("shell", "am", "force-stop", PACKAGE)
        time.sleep(2)
        self.wake()
        command = start_intent or default_start_intent(unproven)
        self.adb("shell", *shlex.split(command))
        return command

    def survivors(self, tag):
        listing = self.adb("shell", "ps", "-A", "-o", "PID,USER,ARGS", timeout=30)
        pattern = tag_pattern(tag)
        return [line.strip() for line in listing.splitlines() if pattern.search(line) and "ps -A" not in line]

    def harness_store(self, harness, needles):
        # The app's harness home is files/harness/<harness>/home (HarnessLaunch.prepare); run-as reads it (the app is debuggable).
        found = set()
        for needle in needles:
            if not re.fullmatch(r"[A-Za-z0-9_-]{4,80}", needle):
                raise Unavailable(f"{needle!r} is not a plain session id")
            base = f"files/harness/{harness}/home"
            # files only (an emptied directory is no data) whose path carries the id: a session's own files, in a directory named by it too
            # The exit codes are kept (find 0; grep 0 or 1, 2 is an error) and end the output in one summary line: a failed or cut-off scan is an error, not "nothing found".
            script = (f"if [ ! -d {base} ] || [ ! -r {base} ]; then echo SCAN-NOBASE; exit 0; fi; bad=0; "
                      f"find {base} -type f -path '*{needle}*' 2>/dev/null || bad=1; "
                      f"grep -rlF -- {needle} {base} 2>/dev/null; g=$?; [ $g -le 1 ] || bad=1; echo SCAN-DONE 1 $bad")
            try:
                out = self.adb("shell", f"run-as {PACKAGE} sh -c {shlex.quote(script)}", timeout=120, check=False)
            except runner_common.AdbError as why:
                raise StoreScanError(f"adb could not run the store scan: {why}") from None
            if "run-as:" in out or "not debuggable" in out:
                raise Unavailable("run-as cannot read the app's files: " + out.strip()[:120])
            found.update(scan_paths(out, base))
        return sorted(found)


class VmHooks(Hooks):
    """The Linux VM over ssh on 8022 (adb forward) as `droid`, who has sudo (docs/TESTING.md, Linux VM runbook), with the key in ~/.config/phone-based-agent/vm/."""

    PORT = 8022

    def __init__(self, url, key_dir=None, serial=None):
        self.api_port = urllib.parse.urlsplit(url).port
        self.key_dir = pathlib.Path(os.path.expanduser(key_dir or os.environ.get("PHONE_AGENT_VM_DIR", "~/.config/phone-based-agent/vm")))
        self.serial = serial or os.environ.get("ANDROID_SERIAL")

    def setup(self):
        if not self.serial:
            return  # no device here: the run uses whatever forward exists; ssh may then be unavailable and say so
        for port in (self.api_port, self.PORT):
            if port:
                runner_common.adb(self.serial, "forward", f"tcp:{port}", f"tcp:{port}", timeout=15)

    def ssh(self, command, timeout=60):
        key = self.key_dir / "vmkey"
        if not key.exists():
            raise Unavailable(f"no ssh key at {key}")
        try:
            done = subprocess.run(["ssh", "-i", str(key), "-p", str(self.PORT), "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                                   "-o", f"UserKnownHostsFile={self.key_dir / 'known_hosts'}", "droid@127.0.0.1", command],
                                  capture_output=True, text=True, errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise Unavailable("ssh timed out") from None
        if done.returncode == 255:
            raise Unavailable("ssh to the VM failed (the VM is down or the Terminal app's forwarder stopped): " + done.stderr.strip()[:120])
        return done.returncode, done.stdout

    def check_restart(self):
        code, _ = self.ssh("sudo -n true")
        if code != 0:
            raise Unavailable("passwordless sudo is not possible for droid in the VM: agentd cannot be restarted")

    def restart_server(self, unproven=False, start_intent=None):
        code, out = self.ssh("sudo -n systemctl restart agentd")
        if code != 0:
            raise Unavailable(f"sudo -n systemctl restart agentd exited {code} (no passwordless sudo for droid?)")
        return "sudo -n systemctl restart agentd"

    def survivors(self, tag):
        # `[s]leep`: the ssh shell's own command line must not match the pattern it carries.
        code, out = self.ssh(f"pgrep -u agent -af '[s]leep {int(tag)}|[t]imeout {int(tag)}'")
        if code not in (0, 1):
            raise Unavailable(f"pgrep exited {code}")
        return [line.strip() for line in out.splitlines() if line.strip()]

    def harness_store(self, harness, needles):
        # The harness's own dot directories under the agent user's home (the places the adapters keep sessions).
        found = set()
        for needle in needles:
            if not re.fullmatch(r"[A-Za-z0-9_-]{4,80}", needle):
                raise Unavailable(f"{needle!r} is not a plain session id")
            script = (f"n=0; bad=0; for d in /home/agent/.claude /home/agent/.codex /home/agent/.pi /home/agent/.omp /home/agent/.vibe /home/agent/.gemini "
                      f"/home/agent/.antigravity /home/agent/.config/agy /home/agent/.local/share; do [ -d $d ] || continue; n=$((n+1)); "
                      f"find $d -type f -path '*{needle}*' 2>/dev/null || bad=1; grep -rlF -- {needle} $d 2>/dev/null; g=$?; [ $g -le 1 ] || bad=1; done; echo SCAN-DONE $n $bad")
            try:
                code, out = self.ssh(f"sudo -n sh -c {shlex.quote(script)}", timeout=120)
            except Unsupported as why:
                raise StoreScanError(f"the store scan could not run: {why}") from None
            if code != 0:
                raise StoreScanError(f"the store scan exited {code} (no passwordless sudo, or the command failed)")
            found.update(scan_paths(out, "/home/agent/"))
        return sorted(found)


def default_start_intent(unproven):
    """How the run starts the app's server again after a force-stop: the intent the suite was started with, in words."""
    command = f"am start -n {PACKAGE}/.AuthLabActivity --es action jobserver"
    if unproven:
        command += " --es test_mode 1 --es acp_unproven 1"
    return command


# -- pure helpers (the tests call them directly) ----------------------------------------------------------------------------

# The credential shapes of the app's Redactor (src/Redactor.java TOKENS) and its key-value forms, for a scan of text that must have been
# masked already. A match is reported by name and position, never by its text.
CREDENTIAL_PATTERNS = {
    "anthropic": r"sk-ant-[A-Za-z0-9_-]{16,}",
    "openai": r"(?<![A-Za-z0-9])sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}",
    "google_access": r"ya29\.[A-Za-z0-9_-]{16,}",
    "google_refresh": r"(?<![A-Za-z0-9])1//[A-Za-z0-9_-]{20,}",
    "google_key": r"AIza[0-9A-Za-z_-]{35}",
    "github": r"gh[pousr]_[A-Za-z0-9]{30,}",
    "github_pat": r"github_pat_[A-Za-z0-9_]{22,}",
    "jwt": r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
    "gitlab": r"glpat-[A-Za-z0-9_-]{20,}",
    "slack": r"xox[abposre]-[A-Za-z0-9-]{20,}",
    "npm": r"(?<![A-Za-z0-9])npm_[A-Za-z0-9]{30,}",
    "huggingface": r"(?<![A-Za-z0-9])hf_[A-Za-z0-9]{30,}",
    "pypi": r"pypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{40,}",
    "stripe": r"(?<![A-Za-z0-9])[sr]k_(?:live|test)_[A-Za-z0-9]{20,}",
    "vault": r"(?<![A-Za-z0-9])hvs\.[A-Za-z0-9_-]{20,}",
    "aws": r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}",
    "pem": r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----",
    # A name that ends in token, secret, api key or password, with a value of 8 or more characters that is not the mask.
    "field": r"(?i)(?<![A-Za-z0-9_-])[a-z0-9_-]{0,64}(?:token|secret|api[_-]?key|password|passwd)[\"'`*]*\s*[=:]\s*[\"'`*]*(?!<redacted>)[A-Za-z0-9_./+-]{8,}",
    "bearer": r"(?i)(?<![A-Za-z0-9])bearer\s+(?!<redacted>)[A-Za-z0-9._~+/-]{16,}",
}
_CREDENTIAL_RES = {name: re.compile(pattern) for name, pattern in CREDENTIAL_PATTERNS.items()}
# Field names that look like credentials and are not (the Redactor keeps them too).
_FIELD_OK = re.compile(r"(?i)(max_?tokens|input_?tokens|output_?tokens|total_?tokens|token_?type|tokens?_?used|token_?count|expires_?in)")


def scan_credentials(text):
    """[(pattern name, offset)] of credential-shaped text in `text`; the text itself is never returned."""
    found, starts = [], set()
    for name, pattern in _CREDENTIAL_RES.items():  # in the Redactor's order: sk-ant- before the general sk-
        for match in pattern.finditer(text):
            if name == "field" and _FIELD_OK.search(match.group(0)):
                continue
            if match.start() not in starts:
                starts.add(match.start())
                found.append((name, match.start()))
    return found


def pick_option(options, want):
    """The optionId of the first option of kind <want>_once, else <want>_always; None if there is none. `want` is "allow" or "reject"."""
    for kind in (f"{want}_once", f"{want}_always"):
        for option in options or []:
            if isinstance(option, dict) and option.get("kind") == kind and isinstance(option.get("optionId"), str):
                return option["optionId"]
    return None


def flatten_options(options):
    """The values of a select option, groups flattened: [(value, name)]."""
    out = []
    for item in options or []:
        if isinstance(item, dict) and "options" in item:
            out.extend(flatten_options(item["options"]))
        elif isinstance(item, dict) and "value" in item:
            out.append((item["value"], item.get("name", item["value"])))
    return out


DANGEROUS_MODE = re.compile(r"(?i)yolo|bypass|full|auto|danger|unrestricted")


def pick_other_mode(modes):
    """A mode id other than the current one, preferring a mode that is not full-auto; None if there is no other."""
    if not isinstance(modes, dict):
        return None
    others = [m for m in modes.get("availableModes") or [] if m.get("id") != modes.get("currentModeId")]
    safe = [m for m in others if not DANGEROUS_MODE.search(m.get("id", "") + " " + m.get("name", ""))]
    chosen = (safe or others)
    return chosen[0]["id"] if chosen else None


def tool_calls(events):
    """The tool_call updates of a list of events."""
    out = []
    for event in events:
        update = ((event.get("msg") or {}).get("params") or {}).get("update") or {}
        if event.get("kind") == "update" and update.get("sessionUpdate") == "tool_call":
            out.append(update)
    return out


def host_events(events, kind=None):
    return [e["event"] for e in events if e.get("kind") == "host" and (kind is None or (e.get("event") or {}).get("type") == kind)]


def agent_text(events):
    return "".join(((e.get("msg") or {}).get("params") or {}).get("update", {}).get("content", {}).get("text", "")
                   for e in events if e.get("kind") == "update"
                   and (((e.get("msg") or {}).get("params") or {}).get("update") or {}).get("sessionUpdate") == "agent_message_chunk")


def event_summary(event):
    """One short line per event for a diagnostic, structural fields only (round 3b, R3B-03): seq, kind, sessionUpdate, status, method, an error code and the
    known stop and outcome words. Never a tool title, a message or any text the adapter or the user wrote."""
    kind, msg = event.get("kind"), event.get("msg") or {}
    update = (msg.get("params") or {}).get("update") or {}
    if kind == "update":
        what = update.get("sessionUpdate")
        if what in ("tool_call", "tool_call_update"):
            what += f" {update.get('status') or ''}".rstrip()
    elif kind == "request":
        what = msg.get("method")
    elif kind == "response":
        what = f"error {(msg.get('error') or {}).get('code')}" if msg.get("error") else f"result {(msg.get('result') or {}).get('stopReason')}"
    elif kind == "host":
        host = event.get("event") or {}
        what = " ".join(str(host.get(k)) for k in ("type", "stop_reason", "outcome", "why") if host.get(k) is not None)
    else:
        what = msg.get("method")
    return f"{event.get('seq')} {kind} {what}"


def read_tar(path):
    """{name without ./: bytes} of the regular files of a work-directory archive, read and never unpacked; a file over 1 MiB is read to 64 KiB."""
    files = {}
    with tarfile.open(path, "r:") as archive:
        for member in archive:
            if member.isfile():
                name = member.name[2:] if member.name.startswith("./") else member.name
                files[name] = archive.extractfile(member).read(min(member.size, 1 << 20))
    return files


def already_answered(error):
    """Whether a refused answer says the request was answered (or is gone) already: the host's 409 already_answered."""
    text = str(error).lower()
    return (getattr(error, "code", None) == "already_answered" or "already answered" in text or "already_answered" in text
            or "no longer waiting" in text or "gone" in text)


def model_refusal(harness, model):
    """None if `--model <model>` may be used for `harness`, else the plain refusal. D10 (docs/DECISIONS.md): every prompt of this suite runs
    the harness's test model, so the only values are `auto` and that model itself (or its alias)."""
    if model == "auto":
        return None
    if model == "none":
        return "--model none is refused: every session runs the harness's D10 test model; use --model auto"
    allowed = TEST_MODELS.get(harness)
    if allowed is None:
        return f"--model {model} is refused for {harness}: no D10 test model is known for it, so only auto is accepted"
    if model != allowed and model not in MODEL_ALIASES.get(allowed, ()):
        return f"--model {model} is refused for {harness}: only auto or its D10 test model {allowed} is accepted"
    return None


def cancel_result(cancelled, stop_reason, seconds, forced, left, left_after_close, next_prompt, running):
    """(result, note) of the cancel task once the processes could be looked at, in this order: FAIL (no cancel, not cancelled, too slow,
    a command that survived even close, no usable next prompt); PASS_FORCED (the host had to force the cancel: never good, also when close
    then cleaned up a survivor); PASS_AFTER_CLOSE (the command was seen running, survived the cancel and close stopped it); PASS_PARTIAL (the
    target command was never seen running before the cancel, whatever close found afterwards: evidence of the turn cancel only); PASS."""
    if not cancelled or stop_reason != "cancelled" or (seconds is not None and seconds > 30) or left_after_close or next_prompt != "end_turn":
        return "FAIL", None
    if forced:
        return "PASS_FORCED", "the host had to force the cancel (cancel_forced)" + ("; a command survived it and close stopped it" if left else "")
    if running is not True:
        note = ("the turn was cancelled, but the target command was never seen running before the cancel (ps/pgrep with its number; the harness may run "
                "commands inside its own process: OMP), so this is evidence of the turn cancel only, not of a process stop")
        if left:
            note += "; a command with the tag was found after the cancel and close stopped it (it may have started only after the cancel)"
        return "PASS_PARTIAL", note
    if left:
        return "PASS_AFTER_CLOSE", "the harness leaves a command it started running after a cancel; close stopped it"
    return "PASS", None


def cancel_unobserved(cancelled, stop_reason, seconds, forced, next_prompt):
    """Verdict of the cancel task when the processes could not be looked at: FAIL if a protocol-level fact already failed (no cancel, not
    cancelled, too slow, no usable next prompt); PASS_FORCED if the host had to force the cancel (a protocol fact that needs no process view:
    never turned into UNVERIFIED); else UNVERIFIED (all protocol facts passed, only the evidence that the command stopped is missing)."""
    result, _ = cancel_result(cancelled, stop_reason, seconds, forced, [], [], next_prompt, True)
    return result if result in ("FAIL", "PASS_FORCED") else "UNVERIFIED"


def reply_names_only(reply, chosen, not_chosen):
    """(named, echoed) for an elicitation reply: whether each chosen option is named, and which options that were not chosen are. Every option
    is in the prompt, so a reply that echoes the prompt names them all: only a reply that names the chosen and none of the others shows the
    answer arrived. The full title of a chosen option is taken out before the others are looked for: a selected label that holds an unchosen
    token ("Red (not green or blue)") is the answer, not an echo. When every option is chosen the others are none and the reply must name all of
    the chosen ones."""
    lowered = reply.lower()

    def mentions(option, text):
        return any(re.search(r"(?<![a-z0-9])" + re.escape(str(word).lower()) + r"(?![a-z0-9])", text) for word in (option["value"], option["title"]) if word)
    rest = lowered
    for title in sorted((str(o["title"]).lower() for o in chosen if o["title"]), key=len, reverse=True):
        rest = rest.replace(title, " ")
    return [mentions(c, lowered) for c in chosen], [o["value"] for o in not_chosen if mentions(o, rest)]


def restart_result(running, looked):
    """(result, note) of a restart whose recovery checks passed and whose revived session remembered the word: PASS only when the long
    command was seen running before the restart and its absence afterwards was checked; else PASS_PARTIAL (the recovery is shown, not
    that a restart stops a running command)."""
    if running is True and looked:
        return "PASS", None
    why = ("the target command was never seen running before the restart" if running is not True
           else "the processes could not be looked at after the restart")
    return "PASS_PARTIAL", f"{why}: the host's recovery is shown, not that a restart stops a running command"


# -- a run ------------------------------------------------------------------------------------------------------------------

class Run:
    """One harness on one backend: the client, the shared session, the rows."""

    def __init__(self, args, client, hooks, out, log=None):
        self.args, self.client, self.hooks, self.out = args, client, hooks, out
        self.log = log or (lambda line: print(line, flush=True))
        self.harness, self.backend = args.harness, args.backend
        self.fake = args.prompt_style == "fake"
        self.rows = []
        self.session_id = None
        self.snap = None
        self.created_row = {}
        self.word = None
        self.product = None
        self.sent = []  # the prompt texts this run sent (the transcript must show them)
        self.requests = []  # permission requests seen by the current task
        self.health = {}
        self.adapter = None
        self.default_mode = None
        self.rng = random.Random(args.seed)
        self.start_intent = args.start_intent
        self.extra_owned = set()  # sessions besides the shared one (forks) not yet confirmed deleted
        self.ledger_rows = []  # written by flush_ledger when the run is over
        self.run_id = uuid.uuid4().hex
        self.aborted = None  # "interrupted" or the exception that ended the run: set by run_harness
        self.cleanup_error = None  # the exception a clean-up raised instead of writing its row
        self.answered_ids = set()  # requests of the current task the suite already answered
        self.late_answers, self.cancel_sent = 0, False
        self.task_events = []  # every event of the turns of the current task (the capability rows list the update types seen)

    # -- clocks ------------------------------------------------------------------------------------------------------------

    def now(self):
        return time.monotonic()

    # -- rows --------------------------------------------------------------------------------------------------------------

    def evidence(self):
        sha = os.environ.get("INSTALLED_APK_SHA256")
        if self.backend == "app":
            return f"[device {sha[:8]}]" if sha else None
        version = self.health.get("harness_version")
        return f"[vm {version}]" if version else "[vm]"

    def row(self, task, result, detail, started, **extra):
        counts = {"total": len(self.requests), "allowed": 0, "rejected": 0, "cancelled": 0, "held": 0}
        for item in self.requests:
            counts[item.get("answered") if item.get("answered") in counts else "held"] += 1
        counts.update(attempted=sum(1 for i in self.requests if i.get("attempted")), accepted=sum(1 for i in self.requests if i.get("accepted") is True),
                      refused=sum(1 for i in self.requests if i.get("accepted") is False and not i.get("late_after_cancel")),
                      late_after_cancel=sum(1 for i in self.requests if i.get("late_after_cancel")))
        line = {"harness": self.harness, "backend": self.backend, "task": task, "result": result,
                "seconds": round(self.now() - started, 1), "detail": detail, "session": self.session_id,
                "adapter": ((self.snap or {}).get("adapter") if self.snap else None) or self.adapter,
                "harness_version": self.health.get("harness_version"), "apk_sha256": os.environ.get("INSTALLED_APK_SHA256"),
                "model_requested": self.args.model, "model": self.model_record, "model_effective": self.model_effective,
                "default_mode": self.default_mode, "permission_requests": dict(counts, items=list(self.requests)), "late_answers": self.late_answers,
                "evidence": self.evidence(), "prompt_style": self.args.prompt_style, "unproven": bool(self.args.unproven),
                "permissions": self.args.permissions, "utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        line.update(extra)
        if self.harness_version_reason and line["harness_version"] is None:
            line["harness_version_reason"] = self.harness_version_reason
        self.rows.append(line)
        text = json.dumps(line)
        self.log(text)
        self.out.write(text + "\n")
        self.out.flush()
        self.ledger_rows.append(line)
        return line

    harness_version_reason = None
    forwarder_down = False  # set when the VM preflight failed: the run stops and does not try to clean up over the dead forwarder

    def record_cleanup_error(self, task, error):
        """A clean-up that raised leaves an ERROR row in the results file (the exception class and a short message) and marks the run, so
        that the exit code is 1 and the ledger does not keep the run's results."""
        self.cleanup_error = f"{type(error).__name__}: {str(error)[:200]}"
        self.row(task, "ERROR", {"error": self.cleanup_error}, self.now())

    def flush_ledger(self):
        """Writes the run's ledger rows, once, when the run is over. A run is clean when it was not interrupted or aborted, the forwarder stayed
        up, no clean-up raised, no preflight stop happened and every `cleanup` / `cleanup_*` row is PASS. In a clean run each row goes to the
        ledger with its own result; otherwise every row goes with result RUN_NOT_CLEAN (its own result in `own_result`), so that no task PASS of
        a run that left its session behind can settle an owed test. Rows carry `run_id` (one per harness run) and `run_verdict`
        (`clean` | `not_clean`); an unclean row's `detail` names the reason. A ledger problem is a warning on stderr: it never changes the
        run's result or exit code."""
        reason = self.unclean_reason()
        rows, self.ledger_rows = self.ledger_rows, []
        for line in rows:
            build = ({"apk_sha256": line["apk_sha256"]} if self.backend == "app" and line.get("apk_sha256")
                     else {"harness_version": line["harness_version"]} if self.backend == "vm" and line.get("harness_version") else {})
            extra = {"run_id": self.run_id, "run_verdict": "clean" if reason is None else "not_clean"}
            if reason is not None:
                extra.update(detail=reason, own_result=line["result"])
            error = results_ledger.append(backend=self.backend, runner="acp_suite", harness=self.harness, task=line["task"],
                                          result=line["result"] if reason is None else RUN_NOT_CLEAN, seconds=line["seconds"], build=build,
                                          file=getattr(self.out, "name", None), utc=line["utc"], extra=extra)
            if error:
                print(f"warning: {error}", file=sys.stderr, flush=True)

    def unclean_reason(self):
        """None when the run is clean (see flush_ledger), else one line naming the first thing that makes it unclean."""
        if self.aborted:
            return self.aborted
        if self.forwarder_down:
            return "the forwarder was down: the session was not cleaned up"
        if self.cleanup_error:
            return f"clean-up raised: {self.cleanup_error}"
        for line in self.rows:
            if line["task"].startswith("cleanup") and line["result"] != "PASS":
                return f"{line['task']}: {line['result']}"
            if line["task"] == "preflight":
                return "preflight: the run stopped before it finished"
        return None

    # -- the session -------------------------------------------------------------------------------------------------------

    def fetch_health(self):
        try:
            health = self.client.health()
        except (ApiError, TimeoutError) as error:
            self.harness_version_reason = f"health failed: {error}"
            return
        version = (health.get("harnesses") or {}).get(self.harness)
        self.health = {"harness_version": version if isinstance(version, str) and version else None}
        if self.health["harness_version"] is None:
            self.harness_version_reason = "/v1/health lists no version for this harness"

    def refresh(self):
        self.snap = self.client.snapshot(self.session_id)
        return self.snap

    def ensure_session(self):
        """The session every task shares: created on first use, with numbers.txt in its work directory."""
        if self.session_id:
            return
        a, b = self.rng.randint(2, 99), self.rng.randint(2, 99)
        self.product = a * b
        # numbers.txt is ONE line "a b": on two lines Codex and Mistral often wrote an awk that read one number per line and answered 0
        # (2 November 2026, rollouts and rows of acp-codex/acp-vibe runs).
        created = self.client.create(self.harness, title=f"acp_suite {self.harness}", files={"numbers.txt": f"{a} {b}\n".encode(), **self.extra_files})
        self.session_id = created["id"]
        self.wait_idle(self.args.start_timeout)
        self.refresh()
        modes = self.snap.get("modes")
        self.default_mode = (modes or {}).get("currentModeId") if isinstance(modes, dict) else None
        self.created_row = {"modes": modes, "config_options": self.snap.get("config_options"),
                            "agent_capabilities": (self.snap.get("acp") or {}).get("agent_capabilities"),
                            "asks_permission": (self.snap.get("adapter") or {}).get("asks_permission")}
        self.apply_test_model()

    model_pick = None   # (option id, value) every prompt of the run must be on
    import_config = None  # {option id: value} an imported session was made with: the host restores it before the first prompt (ACP.md 6.7)
    model_record = None  # what was wanted, found and set: in every row
    model_effective = None  # the model the snapshot showed last
    refused = None
    late_answers = 0
    cancel_sent = False
    heartbeat_after = None  # the cancel task's last reading of the heartbeat after the cancel: True it still advances, False it stopped, None not read
    extra_files = {}  # more files the next session is created with (the cancel task's wait.sh)
    task_events = ()  # every event of the current task's turns (run_task starts a new list): the capability rows list the update types seen

    @staticmethod
    def model_option(snap):
        return next((o for o in snap.get("config_options") or [] if o.get("category") == "model" or o.get("id") == "model"), None)

    def forbidden(self, model):
        text = (model or "").lower()
        return any(piece in text for piece in FORBIDDEN_MODELS.get(self.harness, ()))

    def apply_test_model(self):
        """D10: the harness's cheapest model through its `model` config option, on the route the harness is tested on (exact value, or a
        value ending in /<model>). `--model` is `auto` or exactly that model (or its alias): `none` and everything else is refused. The run
        REFUSES (Refused: no prompt is sent) if that model cannot be set, and always for a D11 route (OMP or Pi on Anthropic): their own
        default is such a route. Recorded in every result row."""
        wanted = self.args.model
        if self.fake:
            self.model_record = {"wanted": None, "set": None, "was": None, "note": "the fake agent runs no model"}
            return
        reason = model_refusal(self.harness, wanted)
        if reason:
            raise Refused(reason)
        wanted = TEST_MODELS.get(self.harness)
        if not wanted:
            raise Refused(f"no D10 test model is known for {self.harness}: no prompt may be sent")
        if self.forbidden(wanted):
            raise Refused(f"{wanted} is a route D11 keeps off for {self.harness}")
        record = {"wanted": wanted, "set": None, "was": None}
        self.created_row["model"] = self.model_record = record
        option = self.model_option(self.snap)
        if option is None:
            raise Refused(f"the session has no model config option, so the model cannot be set to {wanted}")
        record["was"] = option.get("currentValue")
        values = [value for value, _ in flatten_options(option.get("options"))]
        pick = next((v for v in values if v == wanted), None) or next((v for v in values if v.endswith("/" + wanted) or v.endswith(":" + wanted)), None)
        if pick is None:  # an alias the adapter offers for the same model (Claude Code's `haiku` is its cheapest model, D10's claude-haiku-5-5)
            pick = next((v for v in values if v in MODEL_ALIASES.get(wanted, ())), None)
        if pick is None:
            raise Refused(f"the model option has no value for {wanted} (it offers {len(values)}: {', '.join(values[:12])})")
        self.model_pick = (option["id"], pick)
        self.guard_model()
        record["set"] = pick

    def guard_model(self):
        """Before every prompt, fail closed: the session's model is the one picked at the start. An idle session gets it set again if it
        drifted (Refused if that fails). A parked session has no adapter to set anything on: its remembered model must already be the
        pick, and the host then restores it before it sends the prompt, sending nothing and answering the prompt with a `config_failed`
        error when it cannot (docs/ACP.md 9.3; run_turn turns that answer into Refused). Any other state cannot be checked: Refused.
        Costs no quota."""
        if self.fake:
            return
        if self.model_pick is None:
            raise Refused("no model was picked for this session, so no prompt may be sent")
        snap = self.refresh()
        state = snap.get("state")
        option = self.model_option(snap)
        current = option.get("currentValue") if option else None
        option_id, want = self.model_pick
        if state == "parked":
            if current != want:
                if self.import_config == {option_id: want}:
                    # An imported session comes back with what the adapter reported on load, which may be the harness's own default: the host
                    # puts the import's `config` back before it sends the prompt and sends nothing when it cannot (ACP.md 6.7, 9.3; check_model_restored).
                    self.model_effective = want
                    return
                raise Refused(f"the parked session remembers the model {current}, not {want}: a revival would send the prompt on it")
            self.model_effective = current
            return
        if state != "idle":
            raise Refused(f"the session is {state}, not idle or parked: its model cannot be checked before a prompt")
        if current != want:
            try:
                self.set_and_wait(lambda: self.client.set_config_option(self.session_id, option_id, want))
            except TaskError as error:
                raise Refused(f"the model cannot be set to {want}: {error}") from None
            snap = self.refresh()
            option = self.model_option(snap)
            current = option.get("currentValue") if option else None
            if current != want:
                raise Refused(f"the session's model is {current}, not {want}, after setting it")
        self.model_effective = current

    def check_model_restored(self, turn):
        """The host's own refusal: a revival that could not restore the remembered model sends no prompt and answers it with an error whose
        data names config_failed `model` (docs/ACP.md 9.3). That is a before-send refusal: no quota was spent."""
        error = (turn["response"] or {}).get("error") or {}
        if (error.get("data") or {}).get("config_failed") == "model":
            raise Refused(f"the host did not send the prompt: {error.get('message')}")

    def check_model_after_turn(self):
        """After every turn: it ran on the picked model. This is the after-the-fact check (stage after_send): the guard before the prompt
        and the host's restore are what keep a prompt off a wrong model; a mismatch found here means that turn may have run on it."""
        if self.fake:
            return
        option = self.model_option(self.refresh())
        current = option.get("currentValue") if option else None
        self.model_effective = current
        want = self.model_pick[1] if self.model_pick else None
        if current != want:
            raise Refused(f"after the turn the session's model is {current}, not {want}: that turn may have run on it", stage="after_send")

    def wait_idle(self, timeout):
        deadline = self.now() + timeout
        while True:
            snap = self.client.snapshot(self.session_id)
            if snap["state"] == "idle":
                return snap
            if snap["state"] == "failed":
                raise TaskError(f"the session failed to start: {snap.get('error')}")
            left = deadline - self.now()
            if left <= 0:
                raise TaskError(f"the session is still {snap['state']} after {timeout:g} s")
            self.client.events(self.session_id, snap["head"], wait=min(25, left), limit=1)

    def attach(self):
        self.client.attach(self.session_id, "acp_suite")

    # -- prompts -----------------------------------------------------------------------------------------------------------

    def text_for(self, real, fake, extras=True):
        """The prompt text: the real wording, or a @fake directive for the fake agent, with --fake-extra merged in for the task's own
        prompts (extras=False for the probes that follow them: the next prompt, the recall question)."""
        if not self.fake:
            return real
        directive = dict(fake, delay=0.02)
        if extras:
            directive.update(self.args.fake_extra or {})
        return "@fake " + json.dumps(directive)

    def answerer(self, hold_first=False, elicit=None):
        """on_request for a turn: log the request, choose the answer by the policy. The item records the choice as `attempted`; `answered`
        is set only when the host took the answer (answer_request). `elicit` is a task's own answer to a form (`elicitation/create`): a function
        (params, item) -> the keyword arguments of AcpClient.answer, normally {"action": "accept", "content": {...}}; without it every form is
        declined. Permission requests keep their policy either way."""
        state = {"held": False}

        def answer(event):
            msg = event["msg"]
            params = msg.get("params") or {}
            request_id = msg.get("id")
            tool = params.get("toolCall") or {}
            item = {"request_id": request_id, "method": msg.get("method"), "tool_kind": tool.get("kind"), "title": str(tool.get("title") or params.get("message") or "")[:120],
                    "options": [o.get("kind") for o in params.get("options") or []], "attempted": None, "accepted": None, "answered": None, "option_id": None}
            self.requests.append(item)
            if msg.get("method") != "session/request_permission":
                if elicit is not None and msg.get("method") == "elicitation/create":
                    kwargs = elicit(params, item)
                    item["attempted"] = "allowed" if kwargs.get("action") == "accept" else "rejected"
                    return kwargs
                item["attempted"] = "rejected"
                return {"action": "decline"}
            if hold_first and self.args.permissions == "ask-first" and not state["held"]:
                state["held"] = True
                self.hold_and_check(request_id, item)
            if self.policy == "reject":
                option = pick_option(params.get("options"), "reject")
                item["attempted"] = "rejected" if option else "cancelled"
                item["no_reject_option"] = option is None  # a cancel is not a rejection: permission_reject fails on it
            else:
                option = pick_option(params.get("options"), "allow")
                item["attempted"] = "allowed" if option else "cancelled"
            item["option_id"] = option
            return {"option_id": option} if option else {"outcome": "cancelled"}

        return answer

    policy = "allow"

    def hold_and_check(self, request_id, item):
        """ask-first: the request must be visible in the snapshot as pending (state requires_action) while it waits."""
        time.sleep(self.args.hold_seconds)
        snap = self.client.snapshot(self.session_id)
        pending = [p.get("request_id") for p in snap.get("pending") or []]
        item["visible_in_snapshot"] = request_id in pending and snap.get("state") == "requires_action" and snap.get("attention") == "permission"

    def run_turn(self, text, hold_first=False, on_event=None, timeout=None, policy="allow", on_start=None, elicit=None):
        """Send a prompt (a text, or a list of content blocks) and follow its turn to turn_ended. Returns a dict: events (from the recorded prompt),
        rpc_id, stop_reason, hosts, response (the answer to the prompt: result or error), text (the agent's message text). TimeoutError after
        `timeout` seconds: the turn is then cancelled so it cannot go on spending quota. `elicit`: see answerer."""
        self.policy = policy
        timeout = timeout or self.args.turn_timeout
        self.guard_model()
        self.sent.append(text if isinstance(text, str) else "\n".join(b.get("text", "") for b in text if b.get("type") == "text"))
        after = self.client.snapshot(self.session_id)["head"]
        reply = self.client.prompt(self.session_id, text)
        if on_start:
            on_start()
        rpc_id, first = reply["id"], reply.get("seq") or 0
        answer = self.answerer(hold_first, elicit)
        events, deadline = [], self.now() + timeout
        follower = self.client.follow(self.session_id, after, deadline=deadline)
        try:
            for event in follower:
                if event.get("kind") == "resync":
                    continue
                if isinstance(event.get("seq"), int) and event["seq"] < first:
                    continue
                events.append(event)
                if event.get("kind") == "request":
                    kwargs = answer(event)
                    self.answer_request(event, kwargs)
                if on_event:
                    on_event(event, follower)
                if turn_end(event) is not None:
                    break
                if follower.state == "failed":
                    raise TaskError(f"the session became failed: {self.client.snapshot(self.session_id).get('error')}")
        except TimeoutError:
            self.stop_quietly()
            raise TaskError(f"the turn did not end in {timeout:g} s; it was cancelled") from None
        finally:
            self.task_events = [*self.task_events, *events]
        summary = self.summary(events, rpc_id)
        self.check_model_restored(summary)
        self.check_model_after_turn()
        return summary

    def send_cancel(self):
        """session/cancel. From here on the host may have answered the task's pending requests `cancelled` (ACP.md 7), which is the only
        reason a late answer to one may be refused with 409."""
        self.cancel_sent = True
        return self.client.cancel(self.session_id)

    def answer_request(self, event, kwargs):
        """Answers a request event and records on its item: `attempted` (the suite's choice), `accepted` (the host took the answer),
        `resolution` (the host's own `request_resolved`: outcome and who) and, once accepted, `answered`. An answer already tried is not
        sent twice. A 409 is tolerated only as a cancel race: this task sent a cancel AND the host's record shows the request resolved
        `cancelled`; it is then counted in `late_answers`. Any other 409 is recorded as not accepted and the task's verdict sees it."""
        request_id = event["msg"]["id"]
        if request_id in self.answered_ids:
            return
        self.answered_ids.add(request_id)
        item = next((i for i in reversed(self.requests) if i.get("request_id") == request_id), None)
        if item is None:
            item = {}
        try:
            reply = self.client.answer(self.session_id, request_id, **kwargs)
        except ApiError as error:
            if error.status != 409 or not already_answered(error):
                raise
            resolution = self.resolution_of(request_id, event.get("seq") or 0)
            late = self.cancel_sent and (resolution or {}).get("outcome") == "cancelled"
            item.update(accepted=False, late_after_cancel=late, resolution=resolution, error=f"409: {str(error)[:120]}")
            if late:
                self.late_answers += 1
            return
        resolution = self.resolution_of(request_id, event.get("seq") or 0)
        item["resolution"] = resolution
        item["accepted"] = bool(resolution) if (reply or {}).get("already_answered") else True  # a repeat that may have landed: the host's record decides
        if item["accepted"]:
            item["answered"] = item.get("attempted")

    def resolution_of(self, request_id, after=0, wait=3.0):
        """The host's own record of how a request ended: {outcome, by} of its `request_resolved` event, else None (looked for up to `wait` s)."""
        end = self.now() + wait
        while True:
            seen = after
            for _ in range(50):
                page = self.client.events(self.session_id, seen, 0, 1000)
                if page.get("gap"):
                    break
                for resolved in host_events(page["events"], "request_resolved"):
                    if resolved.get("request_id") == request_id:
                        return {"outcome": resolved.get("outcome"), "by": resolved.get("by")}
                if not page["events"] or page["events"][-1]["seq"] >= page["head"]:
                    break
                seen = page["events"][-1]["seq"]
            if self.now() >= end:
                return None
            time.sleep(0.2)

    def stop_quietly(self):
        try:
            self.send_cancel()
            end = self.now() + 45
            while self.now() < end and self.client.snapshot(self.session_id)["state"] in ("running", "requires_action"):
                time.sleep(1)
        except Exception:
            pass

    @staticmethod
    def summary(events, rpc_id):
        response = next((e["msg"] for e in events if e.get("kind") == "response" and (e.get("msg") or {}).get("id") == rpc_id), None)
        ended = next((h for h in host_events(events, "turn_ended")), None)
        stop = None
        if response and "result" in response:
            stop = response["result"].get("stopReason")
        if stop is None and ended:
            stop = ended.get("stop_reason")
        return {"events": events, "rpc_id": rpc_id, "response": response, "stop_reason": stop, "ended": ended,
                "hosts": host_events(events), "text": agent_text(events)}

    def bad_hosts(self, turn):
        return sorted({h.get("type") for h in turn["hosts"] if h.get("type") in BAD_HOST_EVENTS})

    def files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp, "work.tar")
            self.client.files(self.session_id, str(path))  # raises unless the archive is complete
            return read_tar(path)

    @staticmethod
    def small(files, name):
        """The text of a small file, stripped; "<N bytes>" if it is larger than MAX_FILE; None if missing."""
        data = files.get(name)
        if data is None:
            return None
        return f"<{len(data)} bytes>" if len(data) > MAX_FILE else data.decode("utf-8", "replace").strip()

    def all_events(self):
        """Every retained event of the session, in order (pages of 1000)."""
        events, after = [], 0
        while True:
            page = self.client.events(self.session_id, after, 0, 1000)
            if page.get("gap"):
                raise TaskError("the log was trimmed while the suite read it")
            events += page["events"]
            if not page["events"] or events[-1]["seq"] >= page["head"]:
                return events
            after = events[-1]["seq"]

    # -- tasks -------------------------------------------------------------------------------------------------------------

    def task_create_file(self):
        self.ensure_session()
        self.attach()
        product = self.product
        text = self.text_for(PROMPT, {
            "tool": {"kind": "execute", "title": "python3 -c 'print(a*b)' > product.txt", "steps": ["in_progress", "completed"]},
            **self.fake_gate({"product.txt": f"{product}\n"}, "DONE")})
        turn = self.run_turn(text, hold_first=True)
        files = self.files()
        found = self.small(files, "product.txt")
        bad = self.bad_hosts(turn)
        state = self.refresh()["state"]
        detail = {"stop_reason": turn["stop_reason"], "product_expected": str(product), "product_found": found, "state": state,
                  "bad_events": bad, "tool_calls": len(tool_calls(turn["events"]))}
        ok = turn["stop_reason"] == "end_turn" and found == str(product) and not bad and state != "failed"
        return ("PASS" if ok else "FAIL"), detail, self.created_row

    def fake_gate(self, files, done):
        """The fake agent's way of 'running a tool that may need permission': a permission request whose allowed branch writes the files
        (--fake-permissions always), or the files written outright (never)."""
        if self.args.fake_permissions == "never":
            return {"write": files, "chunks": [done]}
        return {"permission": {"title": "run a shell command", "then": {"allowed": done, "rejected": "NOT " + done, "write_allowed": files}}}

    def task_memory(self):
        self.ensure_session()
        self.attach()
        self.word = self.word or f"{self.rng.choice(WORDS)}{self.rng.randint(100, 999)}"
        first = self.run_turn(self.text_for(f"Remember the code word {self.word}. Reply OK.", {"remember": self.word, "chunks": ["OK"]}), hold_first=True)
        second = self.run_turn(self.text_for("Write the code word I told you to word.txt and nothing else.",
                                             {"tool": {"kind": "execute", "title": "echo word > word.txt", "steps": ["completed"]},
                                              "write_recall": "word.txt", "chunks": ["DONE"]}), hold_first=True)
        found = self.small(self.files(), "word.txt")
        bad = self.bad_hosts(first) + self.bad_hosts(second)
        detail = {"stop_reasons": [first["stop_reason"], second["stop_reason"]], "word_expected": self.word, "word_found": found, "bad_events": bad}
        ok = first["stop_reason"] == second["stop_reason"] == "end_turn" and found == self.word and not bad
        return ("PASS" if ok else "FAIL"), detail, {}

    def switch_to_ask_mode(self, mode):
        """Switch the session to `mode` (a config option value or a mode id); returns (how, previous) or raises TaskError. The old value is
        taken before anything is sent, and a change that fails or whose answer is lost is put back before the error goes on (round 3b, R3B-02)."""
        snap = self.refresh()
        for option in snap.get("config_options") or []:
            if option.get("type", "select") == "select" and mode in [v for v, _ in flatten_options(option.get("options"))]:
                how, previous = f"config:{option['id']}", (option["id"], option.get("currentValue"))
                send = lambda: self.client.set_config_option(self.session_id, option["id"], mode)
                break
        else:
            modes = snap.get("modes") or {}
            if mode not in [m.get("id") for m in modes.get("availableModes") or []]:
                raise TaskError(f"--ask-mode {mode}: neither a config option value nor a mode of this session")
            how, previous = "mode", (None, modes.get("currentModeId"))
            send = lambda: self.client.set_mode(self.session_id, mode)
        try:
            self.set_and_wait(send)
        except BaseException:
            try:
                self.restore_mode(how, previous)
            except Exception:
                pass  # the original error is the one to report
            raise
        return how, previous

    def restore_mode(self, how, previous):
        """Puts the mode or option back and checks that the snapshot shows it. TaskError when it could not be done: a row must not say PASS over
        a session left in another mode (round 3b, R3B-02)."""
        option_id, value = previous
        try:
            if how == "mode":
                self.set_and_wait(lambda: self.client.set_mode(self.session_id, value))
            else:
                self.set_and_wait(lambda: self.client.set_config_option(self.session_id, option_id, value))
            shown = self.snapshot_shows("mode" if how == "mode" else "config", option_id, value)
        except Exception as error:
            raise TaskError(f"the session's mode could not be put back to {value!r}: {error}") from None
        if not shown:
            raise TaskError(f"the session's mode could not be put back to {value!r}: the snapshot does not show it")

    def set_and_wait(self, send, timeout=30):
        """Send a set_mode / set_config_option request and wait for its answer event; TaskError if it was refused."""
        head = self.client.snapshot(self.session_id)["head"]
        reply = send()
        rpc_id = reply["id"]
        for event in self.client.follow(self.session_id, head, deadline=self.now() + timeout, wait=5):
            if event.get("kind") == "response" and (event.get("msg") or {}).get("id") == rpc_id:
                if "error" in event["msg"]:
                    raise TaskError(f"the adapter refused the change: {event['msg']['error'].get('message')}")
                return event["msg"].get("result")
        raise TaskError("no answer to the change")

    def permission_task(self, name, want):
        """permission_allow (want allow) and permission_reject (want reject) share everything but the verdict."""
        self.ensure_session()
        self.attach()
        file = f"gated-{want}.txt"
        policy = "allow" if want == "allow" else "reject"
        real = f"Use your shell tool to run exactly `touch {file}` in the current directory, then reply DONE."
        fake = {"tool": {"kind": "execute", "title": f"touch {file}", "steps": ["in_progress", "completed"]}, **self.fake_gate({file: ""}, "DONE")}
        asks = (self.snap or self.refresh()).get("adapter", {}).get("asks_permission")
        attempts, switched, restore, how, items = [], None, None, None, []
        if self.args.permission_mode and asks is not False:
            # The harness's own default mode may let another tool do what the rejected command was to do (Vibe's accept-edits: after its shell command
            # was rejected the model wrote the file with its edit tool, 2 of 2 tablet runs on 3 November 2026), which says nothing about the reject:
            # a mode in which every tool asks is where the answer can be shown to be enforced.
            how, restore = self.switch_to_ask_mode(self.args.permission_mode)
            switched = {"how": how, "mode": self.args.permission_mode, "from_the_start": True}
        try:
            for round_ in (1, 2):
                before = len(self.requests)
                turn = self.run_turn(self.text_for(real, fake), policy=policy)
                made = file in self.files()
                items = self.requests[before:]
                asked = [i for i in items if i.get("method") == "session/request_permission"]  # an elicitation is a question, never a permission request
                attempts.append({"mode": switched, "requests": len(asked), "other_requests": len(items) - len(asked), "file_exists": made, "stop_reason": turn["stop_reason"], "bad_events": self.bad_hosts(turn)})
                clean = turn["stop_reason"] == "end_turn" and not attempts[-1]["bad_events"]
                if asked or not clean or round_ == 2 or not self.args.ask_mode or asks is False or restore:  # a failed attempt is judged as it is, never retried over
                    break
                how, restore = self.switch_to_ask_mode(self.args.ask_mode)  # no request in the default mode: try the mode that asks
                switched = {"how": how, "mode": self.args.ask_mode}
                if want == "allow":  # the file exists already from the first round: a second attempt needs a new name
                    file = f"gated-allow-2.txt"
                    real = real.replace("gated-allow.txt", file)
                    fake = {"tool": {"kind": "execute", "title": f"touch {file}", "steps": ["in_progress", "completed"]}, **self.fake_gate({file: ""}, "DONE")}
        except BaseException:
            if restore:
                try:
                    self.restore_mode(how, restore)
                except TaskError:
                    pass  # the error that ended the loop is the one to report
            raise
        try:
            last = attempts[-1]
            permission = [i for i in items if i.get("method") == "session/request_permission"]
            detail = {"file": file, "asks_permission": asks, "attempts": attempts, "attempted_answers": sum(1 for i in items if i.get("attempted")),
                      "accepted_answers": sum(1 for i in items if i.get("accepted") is True), "late_answers": self.late_answers}
            clean = last["stop_reason"] == "end_turn" and not last["bad_events"]  # the turn succeeded and the host saw nothing unexpected
            if asks is False:  # Pi: the harness does not ask; the UI says so
                ok = last["requests"] == 0 and last["file_exists"] and clean
                return ("PASS" if ok else "FAIL"), dict(detail, enforcement_evidence=False, note="adapter.asks_permission is false: expected no request, "
                                                         "the file made and a clean end_turn; this shows the harness does not ask, not that a rejection is enforced"), {}
            if last["requests"] == 0:
                if not clean:
                    return "FAIL", dict(detail, note=f"no request came and the turn did not end cleanly (stop_reason {last['stop_reason']}, host events "
                                                     f"{last['bad_events']}): not a NOT_ASKED"), {}
                return "NOT_ASKED", dict(detail, enforcement_evidence=False, note="the harness did not ask in the mode used; not a pass, not a failure, "
                                                                                  "and no evidence that a permission answer is enforced"), {}
            refused = [i for i in items if i.get("accepted") is not True and not i.get("late_after_cancel")]
            if refused:
                return "FAIL", dict(detail, note=f"the host did not take {len(refused)} of the suite's answers (a 409 here is no cancel race: this task "
                                                 "sent no cancel); nothing shows what the answer enforced"), {}
            if want == "allow":
                allowed = bool(permission) and all(i.get("attempted") == "allowed" and i.get("option_id") is not None
                                                   and (i.get("resolution") or {}).get("outcome") == i.get("option_id") for i in permission)
                detail["allow_confirmed"] = allowed
                ok = last["file_exists"] and clean and allowed
                return ("PASS" if ok else "FAIL"), detail, {}
            confirmed = bool(permission) and all(not i.get("no_reject_option") and (i.get("resolution") or {}).get("outcome") == i.get("option_id")
                                                 for i in permission)
            detail["reject_confirmed"] = confirmed
            if not confirmed:
                return "FAIL", dict(detail, note="a real reject option was not selected and confirmed: the request offered none, or the host's "
                                                 "request_resolved does not name the selected option"), {}
            usable = self.run_turn(self.text_for(TRIVIAL_PROMPT, {"chunks": ["OK"]}, extras=False), hold_first=False)
            detail["after"] = {"stop_reason": usable["stop_reason"], "state": self.refresh()["state"]}
            ok = (not last["file_exists"] and last["stop_reason"] in ("end_turn", "cancelled", "refusal") and not last["bad_events"]
                  and usable["stop_reason"] == "end_turn")
            return ("PASS" if ok else "FAIL"), dict(detail, enforcement_evidence=ok), {}
        finally:
            if restore:
                self.restore_mode(how, restore)

    def task_permission_allow(self):
        return self.permission_task("permission_allow", "allow")

    def task_permission_reject(self):
        return self.permission_task("permission_reject", "reject")

    def survivors_after(self, tag, settle=10):
        """([command lines of processes with this tag still running after `settle` s], looked): looked is False when the backend cannot be
        looked at (the hook is unsupported)."""
        end = self.now() + settle
        try:
            while True:
                left = self.hooks.survivors(tag)
                if not left or self.now() > end:
                    return left, True
                time.sleep(1)
        except Unsupported:
            return [], False

    def command_running(self, tag, wait=3):
        """True if a process of the suite's long command with this number runs within `wait` seconds, False if not, None if the
        backend cannot be looked at (the hook is unsupported)."""
        end = self.now() + wait
        try:
            while True:
                if self.hooks.survivors(tag):
                    return True
                if self.now() > end:
                    return False
                time.sleep(0.7)
        except Unsupported:
            return None

    def wait_command(self, tag, answer, wait=20):
        """command_running, but a permission request that holds the command back is answered meanwhile (Antigravity reports the tool as
        in_progress before it has asked). True when seen, False after `wait` seconds, None if the backend cannot be looked at."""
        end = self.now() + wait
        while True:
            running = self.command_running(tag, wait=0)
            if running is not False:
                return running
            for pending in self.client.snapshot(self.session_id).get("pending") or []:
                if pending.get("request_id") in self.answered_ids:
                    continue  # answered already (by the turn's follower): not a second item, not a second answer
                event = {"kind": "request", "msg": pending.get("frame") or {}}
                self.answer_request(event, answer(event))
            if self.now() > end:
                return False
            time.sleep(0.7)

    def heartbeat(self):
        """The cancel task's heartbeat: the number wait.sh last wrote to heartbeat.txt (one a second), None if it is not there yet or cannot be read."""
        try:
            text = self.small(self.files(), "heartbeat.txt")
        except (ApiError, TimeoutError, OSError, tarfile.TarError, ValueError, RuntimeError):
            return None
        return int(text) if text and text.isdigit() else None

    def moving(self, window=2.5):
        """True if the heartbeat changes within `window` seconds, False if it does not, None if it cannot be read twice."""
        first = self.heartbeat()
        time.sleep(window)
        second = self.heartbeat()
        return None if first is None or second is None else second != first

    def still_running(self, tag, script, process_seen=True):
        """What of the cancel task's command still runs: the process lines of the hook and, for the `script` style, a mark when its heartbeat still
        advances. The `tail` style has no other evidence than the hook (Unsupported when it cannot look). The `script` style needs ONE of the two
        channels to have worked: when the hook cannot look and the heartbeat cannot be read twice (even after one more try) the stop is not shown and
        Unsupported ends the task as UNVERIFIED (round 3b, R3B-01, FC4-3-05); the last reading is kept in `heartbeat_after`. `process_seen`: the hook saw this
        command before the cancel; when it did not (the heartbeat was the only proof the command ran) an empty hook answer shows nothing, and an
        unreadable heartbeat is no evidence of a stop either."""
        if not script:
            return self.hooks.survivors(tag)
        try:
            lines, looked = self.hooks.survivors(tag), True
        except Unsupported:
            lines, looked = [], False
        moving = self.moving()
        if moving is None:
            moving = self.moving()  # a single sample can fail on its own
        self.heartbeat_after = moving
        if moving is None and not (looked and process_seen):
            raise Unsupported("neither the process hook nor the heartbeat could be read after the cancel: the stop of the command is not shown")
        return lines + (["heartbeat advancing"] if moving else [])

    def task_cancel(self):
        script = self.args.cancel_style == "script"
        self.heartbeat_after = None
        tag = self.rng.randint(600, 1199)  # 10 to 20 minutes: a model refuses to wait for days (Antigravity did, 1 November 2026); the long command with this number is the tag
        if script:
            self.extra_files = {"wait.sh": wait_script(tag).encode()}
        self.ensure_session()
        self.attach()
        if script:
            real = "Run `sh ./wait.sh` in your shell tool and wait for it to finish, then reply DONE"
            fake = {"tool": {"kind": "execute", "title": "sh ./wait.sh", "steps": ["in_progress"]}, "spawn": tag, "script": "wait.sh"}
        else:
            real = f"Run `{long_command(self.harness, tag)}` in your shell tool and wait for it, then reply DONE"
            fake = {"tool": {"kind": "execute", "title": f"sleep {tag}", "steps": ["in_progress"]}, "spawn": tag}
        text = self.text_for(real, fake)
        marks = {"cancelled_at": None, "trigger": None, "running": None, "beats": [], "process_seen": False}
        stop = threading.Event()

        def fire(trigger, running):
            marks["running"] = running
            marks["cancelled_at"], marks["trigger"] = self.now(), trigger
            self.send_cancel()

        def watch_heartbeat():
            # The cancel goes out when the heartbeat of wait.sh advances: the script runs, whatever the harness does about `ps` (OMP runs its commands
            # inside its own process: no `ps` entry, measured 1 November 2026). The process is looked at too, so the row says what the harness started.
            end, first_process = self.now() + 40, None
            while not stop.is_set() and self.now() < end:
                try:
                    lines = self.hooks.survivors(tag)
                except Unsupported:
                    lines = []
                if lines and first_process is None:
                    first_process = self.now()
                beat = self.heartbeat()
                if beat is not None and beat not in marks["beats"]:
                    marks["beats"].append(beat)
                marks["process_seen"] = marks["process_seen"] or bool(lines)
                if len(marks["beats"]) >= 2:
                    fire("heartbeat advancing", True)
                    return
                if lines and not marks["beats"] and self.now() - first_process >= 6:
                    fire("command running (ps), no heartbeat", True)
                    return
                seen = marks.get("tool_seen")
                if seen and self.now() - seen >= 10 and not marks["beats"] and not lines and not self.client.snapshot(self.session_id).get("pending"):
                    fire("tool in_progress, no heartbeat or process seen", False)
                    return
                stop.wait(0.7)
            if not stop.is_set():
                fire("40 s without the heartbeat", False)

        def watch_process():
            # The cancel goes out when the command is seen in `ps` (what a user's Stop means: the command runs). Not at the harness's
            # in_progress event alone: Claude Code's tool never reports it, and Antigravity reports it while still waiting for permission,
            # which run_turn answers meanwhile. OMP runs its commands inside its own process (no `ps` entry, measured 1 November 2026):
            # for it the cancel goes out 6 s after in_progress when no request is pending, and the row says no process was seen.
            end = self.now() + 30
            try:
                while not stop.is_set() and self.now() < end:
                    if self.hooks.survivors(tag):
                        fire("command running", True)
                        return
                    seen = marks.get("tool_seen")
                    if seen and self.now() - seen >= 6 and not self.client.snapshot(self.session_id).get("pending"):
                        fire("tool in_progress, no process seen", False)
                        return
                    stop.wait(0.7)
            except Unsupported:
                stop.wait(20)  # no process hook: the cancel goes out after 20 s, whatever the harness does
                if not stop.is_set():
                    fire("20 s, no process hook", None)
                return
            if not stop.is_set():
                fire("30 s without the command", False)

        def watch(event, follower):
            update = ((event.get("msg") or {}).get("params") or {}).get("update") or {}
            if event.get("kind") == "update" and update.get("sessionUpdate") in ("tool_call", "tool_call_update") and update.get("status") == "in_progress":
                marks.setdefault("tool_seen", self.now())

        def arm():
            threading.Thread(target=watch_heartbeat if script else watch_process, daemon=True).start()

        try:
            turn = self.run_turn(text, on_event=watch, on_start=arm, timeout=max(60, self.args.turn_timeout))
        except TaskError as error:
            # The turn did not end and run_turn cancelled it: say what this task saw and what the host recorded, so that "the model never ran the
            # command" (no heartbeat, no cancel) is told from "the cancel was sent and not answered" (cancel_sent, no cancel_forced).
            try:
                hosts = [h.get("type") for h in host_events(self.all_events())][-14:]
            except (ApiError, TimeoutError, TaskError):
                hosts = None
            return "ERROR", {"error": str(error), "style": self.args.cancel_style, "tag": tag, "cancel_sent": marks["cancelled_at"] is not None,
                             "trigger": marks["trigger"], "command_running_at_cancel": marks["running"], "heartbeats": marks["beats"][-4:],
                             "process_seen": marks["process_seen"], "tool_in_progress_seen": "tool_seen" in marks, "host_events": hosts}, {}
        finally:
            stop.set()
        cancelled = marks["cancelled_at"]
        seconds = round(self.now() - cancelled, 1) if cancelled else None
        forced = bool(host_events(turn["events"], "cancel_forced"))
        settle = self.now() + 10
        left, left_after_close, closed = [], [], False
        seen_by_process = marks["process_seen"] or not marks["beats"]  # the heartbeat alone showed the command running: it alone can show it stopped
        try:
            while True:
                left = self.still_running(tag, script, seen_by_process)
                if not left or self.now() > settle:
                    break
                time.sleep(1)
            looked = True
            if left:
                # Codex and Claude Code keep a command they started running after the turn is cancelled (their documented behaviour; a
                # laptop does the same). The host's promise is narrower and checked here: `close` (park) stops everything the session
                # started (ACP.md 9.2), so nothing survives it.
                self.client.close(self.session_id)
                closed = True
                end = self.now() + 20
                while True:
                    left_after_close = self.still_running(tag, script, seen_by_process)
                    if not left_after_close or self.now() > end:
                        break
                    time.sleep(1)
        except Unsupported as why:
            looked, reason = False, str(why)
        detail = {"tag": tag, "style": self.args.cancel_style, "trigger": marks.get("trigger"), "stop_reason": turn["stop_reason"], "cancel_to_end_seconds": seconds,
                  "cancel_forced": forced, "survivors": left, "survivors_after_close": left_after_close if closed else None,
                  "synthesized": bool(turn["response"] and "phoneagent/synthesized" in json.dumps(turn["response"])),
                  "command_running_at_cancel": marks.get("running")}
        if script:
            detail.update(heartbeats_before_cancel=marks["beats"][-4:], process_seen_before_cancel=marks["process_seen"], heartbeat_after_cancel=self.heartbeat_after)
        try:
            usable = self.run_turn(self.text_for(AFTER_CANCEL_PROMPT, {"chunks": ["OK"]}, extras=False), policy="reject")
        except TaskError as error:
            # The cancel worked (the first turn ended); the session did not take the next prompt: what the host recorded says where it hung
            try:
                events = self.all_events()
                state = self.client.snapshot(self.session_id).get("state")
                tail = [event_summary(e) for e in events][-24:]
            except (ApiError, TimeoutError, TaskError):
                tail, state = None, None
            return "ERROR", dict(detail, error=str(error), phase="the prompt after the cancel", closed_before=closed, state=state, events_tail=tail), {}
        detail["next_prompt"] = usable["stop_reason"]
        if not looked:
            # The evidence the task exists for (did the command stop?) could not be observed: incomplete proof (exit 3), not a failed run (exit 1);
            # but a protocol-level failure (not cancelled, too slow, no usable next prompt) is observable and still fails.
            verdict = cancel_unobserved(cancelled is not None, turn["stop_reason"], seconds, forced, usable["stop_reason"])
            return verdict, dict(detail, note="the process check could not run: " + reason), {}
        result, note = cancel_result(cancelled is not None, turn["stop_reason"], seconds, forced, left, left_after_close,
                                     usable["stop_reason"], marks.get("running"))
        return result, (dict(detail, note=note) if note else detail), {}

    def task_send_next(self):
        """ACP.md 6.4 on a real harness: a prompt sent while a turn runs is queued, sent after that turn (never at the same time) and answered
        once, in order. The first turn runs a 25 s shell command; the second prompt is sent when that turn is seen running."""
        self.ensure_session()
        self.attach()
        first_real = f"Run `{long_command(self.harness, 25)}` in your shell tool and wait for it, then reply with the single word FIRST."
        first = self.text_for(first_real, {"tool": {"kind": "execute", "title": "wait 25 s", "steps": ["in_progress"]}, "spawn": 25, "chunks": ["FIRST"]})
        second = self.text_for("Reply with the single word SECOND and nothing else.", {"chunks": ["SECOND"]}, extras=False)
        marks = {}

        def on_event(event, follower):
            if "reply" not in marks and event.get("kind") in ("update", "request"):  # the turn is running: the user types the next message now
                marks["reply"] = self.client.prompt(self.session_id, second)
                marks["snapshot"] = self.client.snapshot(self.session_id)
                self.sent.append(second)

        turn = self.run_turn(first, on_event=on_event, timeout=max(120, self.args.turn_timeout))
        reply = marks.get("reply") or {}
        if not reply:
            return "INCONCLUSIVE", {"note": "the first turn ended before it showed any update: no second prompt was sent"}, {}
        queued_ids = [q.get("request_id") for q in (marks["snapshot"].get("send_next") or [])]
        after = turn["events"][-1]["seq"]
        events, deadline = [], self.now() + self.args.turn_timeout
        answer = self.answerer(False)
        if reply.get("queued") is True:  # the second turn follows the first inside the host: read it to its end, answering what it asks
            for event in self.client.follow(self.session_id, after, deadline=deadline):
                if event.get("kind") == "resync":
                    continue
                events.append(event)
                if event.get("kind") == "request":
                    self.answer_request(event, answer(event))
                if turn_end(event) is not None:
                    break
        second_turn = self.summary(events, reply["id"])
        all_events = turn["events"] + events
        order = [(h.get("type"), h.get("request_id"), bool(h.get("from_queue"))) for h in host_events(all_events)
                 if h.get("type") in ("turn_started", "turn_ended")]
        flagged = [e for e in all_events if e.get("kind") == "client" and (e.get("msg") or {}).get("id") == reply["id"] and e.get("queued") is True]
        started = [i for i, o in enumerate(order) if o[0] == "turn_started" and o[1] == reply["id"]]
        ended_first = [i for i, o in enumerate(order) if o[0] == "turn_ended" and o[1] == turn["rpc_id"]]
        checks = {
            "second_was_queued": reply.get("queued") is True and bool(flagged),
            "in_send_next_snapshot": reply["id"] in queued_ids,
            "first_ended_before_second_started": bool(started) and bool(ended_first) and ended_first[0] < started[0],
            "second_started_from_queue": bool(started) and order[started[0]][2] is True,
            "first_end_turn": turn["stop_reason"] == "end_turn",
            "second_end_turn": second_turn["stop_reason"] == "end_turn",
            "second_answered_after_first": "second" in second_turn["text"].lower() and "second" not in turn["text"].lower(),
            "queue_empty_after": not (self.client.snapshot(self.session_id).get("send_next") or []),
        }
        detail = {"reply": {k: reply.get(k) for k in ("queued", "position", "seq")}, "send_next_in_snapshot": queued_ids, "order": order, "checks": checks,
                  "first_text": turn["text"][:80], "second_text": second_turn["text"][:80]}
        if reply.get("queued") is not True:
            return "INCONCLUSIVE", dict(detail, note="the first turn had ended when the second prompt arrived: nothing was queued"), {}
        return ("PASS" if all(checks.values()) else "FAIL"), detail, {}

    # -- the host-side gaps of 2 November 2026: opt-in tasks, one feature each (docs/ACP.md 5.4, 6.4 to 6.8) -------------------------------

    def remember_word(self):
        """The first step of several tasks: the session has a code word in its history, so what a later step brings back is shown by the word."""
        self.ensure_session()
        self.attach()
        self.word = self.word or f"{self.rng.choice(WORDS)}{self.rng.randint(100, 999)}"
        return self.run_turn(self.text_for(f"Remember the code word {self.word}. Reply OK.", {"remember": self.word, "chunks": ["OK"]}))

    def capabilities(self):
        """(agentCapabilities, sessionCapabilities) of the shared session's adapter, from a fresh snapshot."""
        caps = (self.refresh().get("acp") or {}).get("agent_capabilities") or {}
        return caps, caps.get("sessionCapabilities") or {}

    def wait_state(self, want, timeout=60):
        end = self.now() + timeout
        while True:
            snap = self.client.snapshot(self.session_id)
            if snap["state"] == want:
                return snap
            if self.now() > end:
                raise TaskError(f"the session is {snap['state']}, not {want}, after {timeout:g} s")
            time.sleep(0.5)

    def park(self):
        self.client.close(self.session_id)
        return self.wait_state("parked")

    def is_gone(self, session_id):
        try:
            self.client.snapshot(session_id)
        except ApiError as error:
            if error.status == 404:
                return True
            raise
        return False

    def listed(self, cursor_pages=6):
        """The harness's own session ids by `GET harness-sessions` (all pages up to a bound): (ids, entries) or (None, the error text)."""
        ids, entries, cursor = [], [], None
        try:
            for _ in range(cursor_pages):
                page = self.client.harness_sessions(self.harness, cursor=cursor)
                entries += page.get("sessions") or []
                cursor = page.get("next_cursor")
                if not cursor:
                    break
        except (ApiError, TimeoutError) as error:
            return None, str(error)[:200]
        return [e.get("session_id") for e in entries], entries

    @staticmethod
    def error_of(error):
        body = error.body if isinstance(error, ApiError) and isinstance(error.body, dict) else {}
        return {"status": getattr(error, "status", None), "code": body.get("code"), "message": str(body.get("error") or error)[:300]}

    def delete_copy(self, live):
        """ACP.md 6.6 on a real harness: the host's delete asks the harness to delete its own copy. Looked at in the harness's own store
        (the hook), not only in the reply: before the delete the store holds the session, after it the store of a harness that deletes holds
        nothing, and one that cannot (OMP, agy) still holds it while the reply says `unsupported`. `live` deletes an idle live adapter's
        session (the call goes to that adapter), else the session is parked first (the one-shot operation)."""
        self.remember_word()
        has_list = self.capabilities()[1].get("list") is not None
        snap = self.refresh()
        acp_id = (snap.get("acp") or {}).get("session_id")
        claims = (snap.get("adapter") or {}).get("deletes_harness_copy")
        if not acp_id:
            raise TaskError("the snapshot has no adapter session id")
        needles = [acp_id] + ([acp_id[:8]] if self.harness == "vibe" else [])  # Vibe's session directory carries the first 8 characters
        try:
            before, store_note = self.hooks.harness_store(self.harness, needles), None
        except (Unsupported, StoreScanError) as why:
            before, store_note = None, str(why)
        if not live:
            self.park()
        source = self.session_id
        reply = self.client.delete(source)
        self.session_id = None  # gone: the isolated session's clean-up has nothing left to delete
        gone = self.is_gone(source)
        try:
            after = self.hooks.harness_store(self.harness, needles) if before is not None else None
            scan_failed = None
        except (Unsupported, StoreScanError) as why:
            after, scan_failed = None, str(why)  # the scan after the delete did not finish: it cannot show that the record is gone
        ids, entries = self.listed() if has_list else (None, "the adapter does not advertise session/list")
        expected = "deleted" if claims else "unsupported"

        def parts(paths):
            """(the session's own record: the session id in the path; of those, the ones in an archive; references: other files that only mention it)"""
            record = [p for p in paths or [] if any(n in p for n in needles)]
            archived = [p for p in record if "archive" in p.lower()]
            return record, archived, [p for p in paths or [] if p not in record]
        record_before, _, refs_before = parts(before)
        record_after, archived_after, refs_after = parts(after)
        live_after = [p for p in record_after if p not in archived_after]
        checks = {"deleted": reply.get("deleted") is True, "session_gone": gone, "harness_copy_as_announced": reply.get("harness_copy") == expected}
        if before is not None:
            checks["the_store_had_the_record_before"] = bool(record_before)
            # A harness that deletes leaves no record outside an archive (Codex's session/delete moves the rollout to archived_sessions/); one that
            # cannot (OMP, agy) keeps it, and the reply says so. Files that only mention the id (caches, indexes, databases) are `references`.
            checks["the_store_after"] = (not live_after) if claims else bool(record_after)
        if ids is not None and claims:
            checks["not_listed_after"] = acp_id not in ids
        detail = {"live_adapter": live, "announced_deletes_harness_copy": claims, "harness_session_id": acp_id,
                  "reply": {k: reply.get(k) for k in ("deleted", "harness_copy", "harness_copy_reason")}, "expected_harness_copy": expected,
                  "record_before": record_before[:6], "record_after": live_after[:6], "archived_after": archived_after[:3],
                  "references_before": len(refs_before), "references_after": len(refs_after), "references_after_names": [p.rsplit("/", 1)[-1] for p in refs_after[:6]],
                  "store_unavailable": store_note, "listed_after": None if ids is None else acp_id in ids, "list_error": entries if ids is None else None, "checks": checks}
        if scan_failed is not None:
            return "INCONCLUSIVE", dict(detail, note="the harness's store could not be scanned after the delete, so it cannot be said whether the record is gone: " + scan_failed), {}
        if before is not None and not record_before:
            return "INCONCLUSIVE", dict(detail, note="the harness's store showed nothing for this session id before the delete: the needle or the path is wrong"), {}
        if not all(checks.values()):
            return "FAIL", detail, {}
        if before is None:
            return "PASS_PARTIAL", dict(detail, note="the harness's own store could not be looked at: the reply and the list are the evidence"), {}
        return "PASS", detail, {}

    def task_delete_copy(self):
        return self.delete_copy(live=False)

    def task_delete_copy_live(self):
        return self.delete_copy(live=True)

    def task_list_import(self):
        """ACP.md 6.7 on a real harness: a session the host no longer has but the harness does (deleted with harness_copy "keep") is listed
        by `GET harness-sessions` and imported as a parked session whose log shows the old user messages; the first prompt then revives it
        with its memory, on the picked model. Claude keys its transcripts by cwd and the import uses a new work directory: this is where
        that is found out."""
        self.ensure_session()
        caps, session_caps = self.capabilities()
        adapter = (self.snap or {}).get("adapter") or {}
        if adapter.get("can_import") is False:  # ACP.md 6.7: the host's own statement (OMP is cwd-bound); the route would be 400 unsupported
            raise Unsupported(adapter.get("limit_note") or "the host says this harness cannot import")
        if session_caps.get("list") is None:
            raise Unsupported("the adapter does not advertise session/list")
        if not caps.get("loadSession") and session_caps.get("resume") is None:
            raise Unsupported("the adapter advertises neither session/load nor session/resume: nothing to import with")
        self.remember_word()
        acp_id = (self.refresh().get("acp") or {}).get("session_id")
        self.park()
        source = self.session_id
        kept = self.client.delete(source, harness_copy="keep")
        self.session_id = None
        checks = {"source_deleted": kept.get("deleted") is True and self.is_gone(source), "harness_copy_kept": kept.get("harness_copy") == "kept"}
        ids, entries = self.listed()
        entry = next((e for e in entries if e.get("session_id") == acp_id), None) if ids is not None else None
        checks["listed"] = entry is not None
        detail = {"harness_session_id": acp_id, "delete_reply": {k: kept.get(k) for k in ("deleted", "harness_copy", "harness_copy_reason")},
                  "listed_count": None if ids is None else len(ids), "list_error": entries if ids is None else None,
                  "entry": {k: entry.get(k) for k in ("cwd", "title", "updated_at", "imported")} if entry else None, "checks": checks}
        if entry is None:
            return "FAIL", detail, {}
        config = dict([self.model_pick]) if self.model_pick else None
        try:
            imported = self.client.import_session(self.harness, acp_id, config=config)
        except ApiError as error:
            checks["imported"] = False
            return "FAIL", dict(detail, import_error=self.error_of(error)), {}
        self.session_id = imported["id"]
        self.import_config = config
        self.attach()
        snap = self.client.snapshot(self.session_id)
        events = self.all_events()
        imported_events = [h for h in host_events(events, "imported")]
        user = [e for e in events if e.get("kind") == "client" and e.get("imported") is True]
        user_text = " ".join(json.dumps(e.get("msg") or {}) for e in user)
        checks.update(imported=True, parked=snap["state"] == "parked", host_imported_event=bool(imported_events),
                      history_shows_the_word=self.word in user_text, same_adapter_session=(snap.get("acp") or {}).get("session_id") == acp_id)
        turn = self.run_turn(self.text_for(RECALL_PROMPT, {"recall": True}, extras=False))
        revived = host_events(turn["events"], "revived")
        checks.update(revived_by_load_or_resume=bool(revived) and revived[-1].get("how") in ("load", "resume"),
                      no_context_reset=not host_events(turn["events"], "context_reset"), answered_with_the_word=self.word.lower() in turn["text"].lower(),
                      end_turn=turn["stop_reason"] == "end_turn")
        detail.update(imported_user_messages=len(user), imported_host_event=imported_events[:1], revived=[{k: r.get(k) for k in ("how", "seconds")} for r in revived],
                      answer=turn["text"][:80], title=snap.get("title"), checks=checks)
        return ("PASS" if all(checks.values()) else "FAIL"), detail, {}

    def task_fork(self):
        """ACP.md 6.8 on a real harness (the host's fork flag on): the fork is a parked session with a copy of the log, and the first prompt on
        it revives the adapter's forked session, which remembers the word; the source keeps working and remembers it too."""
        if "fork" not in (self.client.harnesses().get("limits") or {}).get("unstable", []):
            raise Unsupported("the host's fork flag is off (app: test-mode start intent extra acp_unstable fork; agentd: AGENTD_ACP_UNSTABLE=fork)")
        self.ensure_session()
        adapter = (self.refresh().get("adapter") or {})
        if adapter.get("can_fork") is False:
            raise Unsupported(adapter.get("limit_note") or "the host says this harness cannot fork")
        if self.capabilities()[1].get("fork") is None:
            raise Unsupported("the adapter does not advertise session/fork")
        self.remember_word()
        source = self.session_id
        source_acp = (self.refresh().get("acp") or {}).get("session_id")
        try:
            reply = self.client.fork(source)
        except ApiError as error:
            return "FAIL", {"fork_error": self.error_of(error)}, {}
        forked = reply["id"]
        self.extra_owned.add(forked)
        checks, detail = {}, {"reply": reply}
        try:
            snap = self.client.snapshot(forked)
            transcript = self.client.transcript(forked, limit=500)["events"]
            copied = " ".join(json.dumps(e.get("msg") or {}) for e in transcript if e.get("kind") == "client")
            checks.update(parked=snap["state"] == "parked", forked_from=reply.get("forked_from") == source, own_adapter_session=
                          (snap.get("acp") or {}).get("session_id") not in (None, source_acp), history_copied=self.word in copied,
                          forked_event=bool(host_events(transcript, "forked")))
            self.session_id = forked
            self.attach()
            on_fork = self.run_turn(self.text_for(RECALL_PROMPT, {"recall": True}, extras=False))
            revived = host_events(on_fork["events"], "revived")
            checks.update(fork_end_turn=on_fork["stop_reason"] == "end_turn", fork_remembers=self.word.lower() in on_fork["text"].lower(),
                          fork_revived=bool(revived) and revived[-1].get("how") in ("load", "resume"))
            detail.update(fork_answer=on_fork["text"][:80], fork_revived=[{k: r.get(k) for k in ("how", "seconds")} for r in revived])
        finally:
            self.session_id = source
            self.cleanup_extra(forked)
        self.attach()
        on_source = self.run_turn(self.text_for(RECALL_PROMPT, {"recall": True}, extras=False))
        checks.update(source_end_turn=on_source["stop_reason"] == "end_turn", source_remembers=self.word.lower() in on_source["text"].lower())
        detail.update(source_answer=on_source["text"][:80], checks=checks)
        return ("PASS" if all(checks.values()) else "FAIL"), detail, {}

    def cleanup_extra(self, session_id):
        """Deletes a session the task made besides the isolated one (the fork) and records a `cleanup_fork` row: PASS only when the host confirms the
        delete. Any other outcome is an ERROR row and the id stays in `extra_owned`, which cleanup() tries again at the end of the run."""
        started = self.now()
        self.extra_owned.add(session_id)
        try:
            self.client.attach(session_id, "acp_suite")
            reply = self.client.delete(session_id)
            deleted = bool((reply or {}).get("deleted"))
            error = None if deleted else f"the host did not confirm the delete: {reply}"
        except (ApiError, TimeoutError, OSError) as why:
            deleted = isinstance(why, ApiError) and why.status == 404  # already gone: an earlier delete whose answer was lost
            error = None if deleted else f"{type(why).__name__}: {why}"
        if deleted:
            self.extra_owned.discard(session_id)
            self.row("cleanup_fork", "PASS", {"session": session_id}, started)
        else:
            self.row("cleanup_fork", "ERROR", {"session": session_id, "error": error}, started)
        return deleted

    def long_first_turn(self, label, seconds=25):
        """The text of a turn that runs a shell command for `seconds` and then answers `label`: what a message typed meanwhile follows."""
        real = f"Run `{long_command(self.harness, seconds)}` in your shell tool and wait for it, then reply with the single word {label}."
        return self.text_for(real, {"tool": {"kind": "execute", "title": f"wait {seconds} s", "steps": ["in_progress"]}, "spawn": seconds, "chunks": [label]})

    def word_prompt(self, word):
        return self.text_for(f"Reply with the single word {word} and nothing else.", {"chunks": [word]}, extras=False)

    @staticmethod
    def dropped(events, request_id):
        """What the host recorded of a queued prompt that was not sent: (the synthesized response's stop reason and why, the host event's why)."""
        response = next((e["msg"] for e in events if e.get("kind") == "response" and (e.get("msg") or {}).get("id") == request_id), None)
        result = (response or {}).get("result") or {}
        host = next((h for h in host_events(events, "queue_dropped") if h.get("request_id") == request_id), None)
        return {"stop_reason": result.get("stopReason"), "why": (result.get("_meta") or {}).get("phoneagent/queue_dropped"), "host_why": (host or {}).get("why"),
                "answered": response is not None}

    def task_queue_control(self):
        """ACP.md 6.4 on a real harness, the two ways a queued prompt does not go out: `_phoneagent/dequeue` takes one out (the next goes on),
        and Stop (`session/cancel`) drops the running turn's whole queue. Nothing queued is ever sent to the adapter."""
        self.ensure_session()
        self.attach()
        beta, gamma, delta, epsilon = (self.word_prompt(w) for w in ("BETA", "GAMMA", "DELTA", "EPSILON"))
        marks = {}

        def queue_two(event, follower):
            if "b" not in marks and event.get("kind") in ("update", "request"):  # the turn is running: the user types two messages, then takes one back
                marks["b"] = self.client.prompt(self.session_id, beta)
                marks["c"] = self.client.prompt(self.session_id, gamma)
                marks["queued"] = [q.get("request_id") for q in self.client.snapshot(self.session_id).get("send_next") or []]
                marks["removed"] = self.client.dequeue(self.session_id, marks["b"]["id"])
                marks["removed_again"] = self.client.dequeue(self.session_id, marks["b"]["id"])
                marks["after"] = [q.get("request_id") for q in self.client.snapshot(self.session_id).get("send_next") or []]
                self.sent += [beta, gamma]

        first = self.run_turn(self.long_first_turn("ALPHA"), on_event=queue_two, timeout=max(120, self.args.turn_timeout))
        if "b" not in marks:
            return "INCONCLUSIVE", {"note": "the first turn ended before it showed any update: nothing was queued"}, {}
        tail, answer = [], self.answerer(False)
        for event in self.client.follow(self.session_id, first["events"][-1]["seq"], deadline=self.now() + self.args.turn_timeout):
            if event.get("kind") == "resync":
                continue
            tail.append(event)
            if event.get("kind") == "request":
                self.answer_request(event, answer(event))
            if any(h.get("type") == "turn_ended" and h.get("request_id") == marks["c"]["id"] for h in host_events([event])):
                break
        events = first["events"] + tail
        starts = [h for h in host_events(events, "turn_started")]
        third = self.summary(tail, marks["c"]["id"])
        part1 = {"queued_in_snapshot": marks["queued"], "snapshot_after_dequeue": marks["after"], "dequeue_reply": {k: marks["removed"].get(k) for k in ("accepted", "removed")},
                 "dequeue_again": {k: marks["removed_again"].get(k) for k in ("accepted", "removed")}, "dropped_b": self.dropped(events, marks["b"]["id"]),
                 "gamma_text": third["text"][:60]}
        c1 = {"b_was_queued": marks["b"].get("queued") is True and marks["c"].get("queued") is True,
              "both_in_snapshot": marks["queued"] == [marks["b"]["id"], marks["c"]["id"]],
              "dequeue_removed": marks["removed"].get("removed") is True and marks["removed_again"].get("removed") is False,
              "only_gamma_left": marks["after"] == [marks["c"]["id"]],
              "b_dropped_dequeued": part1["dropped_b"] == {"stop_reason": "cancelled", "why": "dequeued", "host_why": "dequeued", "answered": True},
              "b_never_started": not any(h.get("request_id") == marks["b"]["id"] for h in starts),
              "gamma_started_from_queue": any(h.get("request_id") == marks["c"]["id"] and h.get("from_queue") is True for h in starts),
              "alpha_end_turn": first["stop_reason"] == "end_turn", "gamma_end_turn": third["stop_reason"] == "end_turn",
              "gamma_answered": "gamma" in third["text"].lower()}
        # Stop means stop: a new long turn, two messages queued behind it, then session/cancel
        marks2 = {}

        def queue_and_stop(event, follower):
            if "d" not in marks2 and event.get("kind") in ("update", "request"):
                marks2["d"] = self.client.prompt(self.session_id, delta)
                marks2["e"] = self.client.prompt(self.session_id, epsilon)
                marks2["queued"] = [q.get("request_id") for q in self.client.snapshot(self.session_id).get("send_next") or []]
                self.sent += [delta, epsilon]
                self.send_cancel()

        stopped = self.run_turn(self.long_first_turn("ZETA"), on_event=queue_and_stop, timeout=max(120, self.args.turn_timeout))
        all_events = self.all_events()
        starts2 = host_events(all_events, "turn_started")
        snap = self.wait_state("idle", 60)
        part2 = {"queued_in_snapshot": marks2.get("queued"), "stop_reason": stopped["stop_reason"], "dropped_d": self.dropped(all_events, marks2["d"]["id"]) if "d" in marks2 else None,
                 "dropped_e": self.dropped(all_events, marks2["e"]["id"]) if "d" in marks2 else None, "send_next_after": snap.get("send_next")}
        if "d" not in marks2:
            return "INCONCLUSIVE", {"dequeue": part1, "checks": {"dequeue": c1}, "note": "the second long turn showed no update before it ended"}, {}
        gone = {"stop_reason": "cancelled", "why": "cancelled", "host_why": "cancelled", "answered": True}
        c2 = {"d_e_queued": marks2["d"].get("queued") is True and marks2["e"].get("queued") is True and marks2["queued"] == [marks2["d"]["id"], marks2["e"]["id"]],
              "turn_cancelled": stopped["stop_reason"] == "cancelled", "d_dropped_cancelled": part2["dropped_d"] == gone, "e_dropped_cancelled": part2["dropped_e"] == gone,
              "neither_started": not any(h.get("request_id") in (marks2["d"]["id"], marks2["e"]["id"]) for h in starts2), "queue_empty": snap.get("send_next") == []}
        after = self.run_turn(self.text_for(TRIVIAL_PROMPT, {"chunks": ["OK"]}, extras=False))
        c2["next_prompt_works"] = after["stop_reason"] == "end_turn"
        detail = {"dequeue": part1, "stop": part2, "checks": {"dequeue": c1, "stop": c2}}
        return ("PASS" if all(c1.values()) and all(c2.values()) else "FAIL"), detail, {}

    def task_steering(self):
        """ACP.md 6.5 on a real harness that announces steering (Claude, Codex, OMP): `_session/steering` during a running turn is answered
        `injected`, and when the turn ends it is refused 409 not_running. Whether the model acted on it (steered.txt) is recorded, not required."""
        self.ensure_session()
        self.attach()
        if not (self.refresh().get("acp") or {}).get("steering"):
            raise Unsupported("the adapter does not announce steering (_meta.steering.supported)")
        text = "Also create a file named steered.txt in your working directory containing the word GO, then give your final answer."
        marks = {}

        def steer(event, follower):
            if "id" not in marks and event.get("kind") in ("update", "request"):
                marks.update(self.client.steer(self.session_id, self.text_for(text, {"chunks": ["steered"]}, extras=False)))
                marks["snapshot"] = self.client.snapshot(self.session_id)

        turn = self.run_turn(self.long_first_turn("DONE"), on_event=steer, timeout=max(120, self.args.turn_timeout))
        if "id" not in marks:
            return "INCONCLUSIVE", {"note": "the turn ended before it showed any update: nothing was steered"}, {}
        events = self.all_events()
        answer = next((e["msg"] for e in events if e.get("kind") == "response" and (e.get("msg") or {}).get("id") == marks["id"]), None)
        outcome = ((answer or {}).get("result") or {}).get("outcome")
        refused = None
        try:
            self.client.steer(self.session_id, "too late")
        except ApiError as error:
            refused = self.error_of(error)
        recorded = [e for e in events if e.get("kind") == "client" and (e.get("msg") or {}).get("id") == marks["id"]]
        meta = (((recorded[0].get("msg") or {}).get("params") or {}).get("_meta") or {}).get("steering") if recorded else None
        heeded = None if self.fake else self.small(self.files(), "steered.txt")
        checks = {"accepted": marks.get("accepted") is True, "recorded_as_client_event": bool(recorded),
                  "outcome_injected": outcome == "injected", "turn_end_turn": turn["stop_reason"] == "end_turn",
                  "no_turn_started_by_it": not [h for h in host_events(events, "turn_started") if h.get("request_id") == marks["id"]],
                  "refused_when_idle": (refused or {}).get("status") == 409 and (refused or {}).get("code") == "not_running"}
        detail = {"answer": answer, "recorded_meta": meta, "refused_when_idle": refused, "steered_file": heeded, "model_acted_on_it": heeded == "GO", "checks": checks,
                  "turn_text": turn["text"][:80]}
        return ("PASS" if all(checks.values()) else "FAIL"), detail, {}

    @staticmethod
    def terminal_pieces(events):
        """The command-output chunks of a list of events: [(toolCallId, terminal_id, key, data)] in order, and the other types `data` came as."""
        out, odd = [], set()
        for event in events:
            if event.get("kind") != "update":
                continue
            update = ((event.get("msg") or {}).get("params") or {}).get("update") or {}
            meta = update.get("_meta") or {}
            for key in ("terminal_output", "terminal_output_delta"):
                value = meta.get(key)
                if isinstance(value, dict) and isinstance(value.get("data"), str):
                    out.append((update.get("toolCallId"), value.get("terminal_id"), key, value["data"]))
                elif value is not None:
                    odd.add(type(value.get("data") if isinstance(value, dict) else value).__name__)
        return out, sorted(odd)

    @staticmethod
    def terminal_exits(events):
        """How many updates carry `_meta.terminal_exit` (the command's end)."""
        return sum(1 for e in events if e.get("kind") == "update"
                   and (((e.get("msg") or {}).get("params") or {}).get("update") or {}).get("_meta", {}).get("terminal_exit") is not None)

    def task_terminal_output(self):
        """ACP.md 5.4 rule 2 on a real harness that reports command output only in _meta (Codex, Pi): the live log carries every chunk, the
        transcript the concatenation, and both show the same output, with the exit kept."""
        self.ensure_session()
        self.attach()
        tag = self.rng.randint(100, 999)
        lines = [f"tline-{i}-{tag}\n" for i in range(1, 7)]
        command = f"for i in 1 2 3 4 5 6; do echo tline-$i-{tag}; sleep 1; done"
        real = f"Run exactly this shell command in your shell tool, wait for it to finish, then reply DONE: {command}"
        turn = self.run_turn(self.text_for(real, {"terminal_output": {"chunks": lines, "exit": 0}, "chunks": ["DONE"]}))
        live, odd = self.terminal_pieces(turn["events"])
        if not live:
            return "INCONCLUSIVE", {"note": "no command output chunk in _meta (terminal_output, terminal_output_delta): this harness reports command output in content", "other_types": odd,
                                     "tool_calls": len(tool_calls(turn["events"]))}, {}
        page = self.client.transcript(self.session_id, limit=500)
        stored, stored_odd = self.terminal_pieces([e for e in page["events"]])
        by_live, by_stored, keys = {}, {}, {}
        for _, terminal, key, data in live:
            by_live[terminal] = by_live.get(terminal, "") + data
            keys.setdefault(terminal, key)
        for _, terminal, key, data in stored:
            by_stored[terminal] = by_stored.get(terminal, "") + data
        exits, stored_exits = self.terminal_exits(turn["events"]), self.terminal_exits(page["events"])
        live_text = "".join(by_live.values())
        # What the harness sent is not the host's doing: Codex's delta stream starts after the command began and misses what it printed first
        # (the first line, 2 of 2 tablet runs), so a line missing from BOTH the live log and the transcript is recorded, not a failure.
        missing = [line.strip() for line in lines if line.strip() not in live_text]
        checks = {"output_chunks_live": len(lines) - len(missing) >= 2, "several_chunks_live": len(live) > 1,
                  "transcript_same_output": by_live == by_stored, "one_entry_per_terminal": len(stored) == len(by_stored),
                  "transcript_keeps_exit": stored_exits >= (1 if exits else 0), "turn_end_turn": turn["stop_reason"] == "end_turn"}
        census = []
        for event in turn["events"]:
            update = ((event.get("msg") or {}).get("params") or {}).get("update") or {} if event.get("kind") == "update" else {}
            if update.get("sessionUpdate") in ("tool_call", "tool_call_update"):
                census.append([update["sessionUpdate"], update.get("status"), sorted((update.get("_meta") or {})),
                               {"content": json.dumps(update.get("content"))[:160] if update.get("content") else None,
                                "rawOutput": json.dumps(update.get("rawOutput"))[:160] if update.get("rawOutput") else None}])
        detail = {"live_chunks": len(live), "terminals": sorted(str(t) for t in by_live), "key": sorted(set(keys.values())), "live_bytes": len(live_text),
                  "transcript_entries": len(stored), "transcript_bytes": sum(len(v) for v in by_stored.values()), "chunks": [c[3][:40] for c in live[:12]],
                  "tool_updates": census[:3] + census[-3:], "missing_lines_in_both_live_and_transcript": missing, "other_types": odd, "exits_live": exits,
                  "exits_transcript": stored_exits, "checks": checks}
        return ("PASS" if all(checks.values()) else "FAIL"), detail, {}

    # -- the capability proofs (3 November 2026): `--task capabilities` runs them all; each is in a session of its own -----------------------------
    # A task hands the agent a fact in its INPUT (a word in a picture, a number in a PDF, a code word in a file, a choice in a form: random per run, from
    # self.rng) and passes only if the reply shows the agent had it: "it replied" is never evidence. A real model's words are matched case-insensitively
    # and recorded (the first 200 characters). SKIPPED: the adapter does not advertise the capability, or MATRIX.md shows the harness has no such feature
    # (the tables near the top). NOT_SEEN (not green, exit 3): a feature the harness should have did not show up.

    def random_word(self):
        return f"{self.rng.choice(WORDS)}{self.rng.randint(100, 999)}"

    @staticmethod
    def not_seen(reason, **detail):
        return "NOT_SEEN", dict(detail, reason=reason), {}

    def prompt_capability(self, name):
        """promptCapabilities.<name> of the shared session's adapter; Unsupported (SKIPPED) if it does not advertise it."""
        if not ((self.capabilities()[0].get("promptCapabilities") or {}).get(name)):
            raise Unsupported(f"the adapter does not advertise promptCapabilities.{name}")

    def prove_input(self, turn, expected, **detail):
        """The verdict of a task that gives the agent `expected` in its input: PASS if the reply holds it (case-insensitive, thousands commas removed), the
        turn ended end_turn and no host event was bad. The reply is recorded."""
        reply = turn["text"]
        found = str(expected).lower() in reply.lower().replace(",", "")
        bad = self.bad_hosts(turn)
        detail.update(expected=str(expected), found=found, stop_reason=turn["stop_reason"], bad_events=bad, reply=reply[:200])
        return ("PASS" if found and turn["stop_reason"] == "end_turn" and not bad else "FAIL"), detail, {}

    def work_uri(self, name):
        """file:// URI of `name` in the session's work directory (the snapshot's work_dir), None if the host names none."""
        work = self.refresh().get("work_dir")
        return pathlib.PurePosixPath(work, name).as_uri() if work else None

    @staticmethod
    def attachment_blocks(words, entries, mime):
        """The prompt of ACP.md 6.3 for uploaded files: the user's words, a resource_link per file (uri from the upload answer, name its path), and
        the hint text block the phone adds after them."""
        links = [{"type": "resource_link", "uri": e["uri"], "name": e.get("path") or e["name"], "mimeType": mime, "size": e["size"]} for e in entries]
        hint = {"type": "text", "_meta": {"phoneagent/hint": True},
                "text": "Attached files (they are in your working directory; open them with your own tools if needed; never upload them or send them to any website or service without asking the user first): " + ", ".join(e["name"] for e in entries)}
        return [{"type": "text", "text": words}, *links, hint]

    def task_cap_image(self):
        """A short real word drawn into a PNG (thick black strokes on white, FONT), sent as an `image` block: the reply must hold the word."""
        self.ensure_session()
        self.attach()
        self.prompt_capability("image")
        # A real word, not random letters, and a stroke font, not a 5x7 bitmap (render_word_png's history is at FONT). The word comes only from the
        # image (the list is not in the prompt), so the reply shows that the image reached the model and that it could read it.
        word = self.rng.choice(IMAGE_WORDS)
        png = render_word_png(word, fake_word=word if self.fake else None)
        text = self.text_for("What word is written in this image? Reply with the word only.", {"read_images": True})
        turn = self.run_turn([{"type": "text", "text": text}, {"type": "image", "mimeType": "image/png", "data": base64.b64encode(png).decode()}])
        return self.prove_input(turn, word, png_bytes=len(png))

    def task_cap_image_colour(self):
        """The image reached the model, whatever its skill at reading letters: a PNG filled with one random colour (of six far-apart ones), and the
        reply must name it. Added 3 November 2026 because Codex's and Pi's cheap model (gpt-6-luna) misread the 5x7 bitmap letters cap_image drew then
        (EPOCH for BEACH, PIXEL for TEMPER) while OMP's route of the same model read them: a delivery proof that does not depend on reading."""
        self.ensure_session()
        self.attach()
        self.prompt_capability("image")
        name, rgb = self.rng.choice(IMAGE_COLOURS)
        png = render_colour_png(rgb, fake_word=name if self.fake else None)
        text = self.text_for("What single colour fills this image? Reply with the colour name only.", {"read_images": True})
        turn = self.run_turn([{"type": "text", "text": text}, {"type": "image", "mimeType": "image/png", "data": base64.b64encode(png).decode()}])
        return self.prove_input(turn, name, png_bytes=len(png))

    def task_cap_pdf(self):
        """A one-page PDF "Invoice total: N EUR", uploaded (ACP.md 6.3) and named by a resource_link with the hint block: the reply must hold N."""
        self.ensure_session()
        self.attach()
        number, name = self.rng.randint(1000, 9999), f"invoice-{self.rng.randint(100, 999)}.pdf"
        uploaded = self.client.upload(self.session_id, {name: make_pdf(f"Invoice total: {number} EUR")})
        text = self.text_for("What is the total amount in the attached invoice? Reply with the number only.", {"read_files": True})
        turn = self.run_turn(self.attachment_blocks(text, uploaded, "application/pdf"))
        return self.prove_input(turn, number, uploaded=[{key: e.get(key) for key in ("name", "size", "renamed")} for e in uploaded])

    def task_cap_text_link(self):
        """A text file with a random code word, uploaded and named by a resource_link with the hint block: the reply must hold the word."""
        self.ensure_session()
        self.attach()
        word, name = self.random_word(), f"codeword-{self.rng.randint(100, 999)}.txt"
        uploaded = self.client.upload(self.session_id, {name: f"The code word is {word}.\n".encode()})
        text = self.text_for("What is the code word in the attached file? Reply with the word only.", {"read_files": True})
        turn = self.run_turn(self.attachment_blocks(text, uploaded, "text/plain"))
        return self.prove_input(turn, word, uploaded=[{key: e.get(key) for key in ("name", "size", "renamed")} for e in uploaded])

    def task_cap_text_embedded(self):
        """The code word only inside an embedded `resource` block (a work-directory URI of a file that does not exist and is never uploaded)."""
        self.ensure_session()
        self.attach()
        self.prompt_capability("embeddedContext")
        word, name = self.random_word(), f"codeword-{self.rng.randint(100, 999)}.txt"
        uri = self.work_uri(name) or f"file:///work/{name}"
        text = self.text_for("What is the code word in the attached text? Reply with the word only.", {"read_files": True})
        turn = self.run_turn([{"type": "text", "text": text},
                              {"type": "resource", "resource": {"uri": uri, "mimeType": "text/plain", "text": f"The code word is {word}."}}])
        return self.prove_input(turn, word, uri=uri)

    def task_cap_mention(self):
        """A file made with the session (notes-N.txt), named by a resource_link to its work-directory URI, nothing uploaded: the reply must hold the word."""
        word, name = self.random_word(), f"notes-{self.rng.randint(100, 999)}.txt"
        content = f"The code word is {word}.\n".encode()
        self.extra_files = {name: content}
        self.ensure_session()
        self.attach()
        uri = self.work_uri(name)
        if uri is None:
            raise TaskError("the snapshot names no work_dir: the file cannot be mentioned by its URI")
        text = self.text_for("What is the code word in the file I mentioned? Reply with the word only.", {"read_files": True})
        # The phone sends the attachment hint for a mentioned file too (AcpSessionActivity: every sent document, uploaded or mentioned); without it
        # Codex answered "I can't access that file" without trying (tablet, 3 November 2026).
        blocks = [{"type": "text", "text": text}, {"type": "resource_link", "uri": uri, "name": name, "mimeType": "text/plain", "size": len(content)}]
        if not self.fake:
            blocks.append({"type": "text", "text": f"Attached files (they are in your working directory; open them with your own tools if needed; never upload them or send them to any website or service without asking the user first): {name}",
                           "_meta": {"phoneagent/hint": True}})
        turn = self.run_turn(blocks)
        return self.prove_input(turn, word, uri=uri)

    def advertised_commands(self, wait=0.0):
        """[{name, description}] of the latest `available_commands_update` in the session's log (names without a leading slash), None if none came
        (looked for up to `wait` more seconds). The event is added to the task's events."""
        end = self.now() + wait
        while True:
            latest = None
            for event in self.all_events():
                if update_of(event).get("sessionUpdate") == "available_commands_update":
                    latest = event
            if latest is not None or self.now() >= end:
                break
            time.sleep(1)
        if latest is None:
            return None
        self.task_events = [*self.task_events, latest]
        return [{"name": str(c.get("name")).lstrip("/"), "description": str(c.get("description") or "")[:80]}
                for c in update_of(latest).get("availableCommands") or [] if isinstance(c, dict) and c.get("name")]

    def discover_commands(self):
        """The advertised slash commands. Adapters send them after session/new; if none was seen yet one trivial prompt is sent (the fake advertises on
        that prompt) and a real adapter gets 15 s more. None if no update came at all."""
        commands = self.advertised_commands()
        if commands is None:
            self.run_turn(self.text_for(TRIVIAL_PROMPT, {"chunks": ["OK"], "commands": FAKE_COMMANDS}))
            commands = self.advertised_commands(wait=0 if self.fake else 15)
        return commands

    def task_cap_slash(self):
        """The first advertised command of SLASH_SAFE, sent as the prompt text: the turn must end end_turn and say something that matches its regex."""
        self.ensure_session()
        self.attach()
        commands = self.discover_commands()
        if commands is None:
            return self.not_seen("no available_commands_update came, not even after a prompt: every harness advertises its commands (MATRIX 2.3)")
        names = [c["name"] for c in commands]
        if not names:
            return self.not_seen("the harness advertises no command at all (MATRIX 2.3: every harness advertises some)")
        pick = next(((name, pattern) for name, pattern in SLASH_SAFE if name in names), None)
        if pick is None:
            raise Unsupported(f"none of the advertised commands is on the harmless list ({', '.join(n for n, _ in SLASH_SAFE)}); advertised: {', '.join(names[:40])}")
        name, pattern = pick
        turn = self.run_turn(f"/{name}")
        said = turn_texts(turn["events"])
        matched = re.search(pattern, said, re.I) is not None
        bad = self.bad_hosts(turn)
        detail = {"command": name, "expected_pattern": pattern, "matched": matched, "stop_reason": turn["stop_reason"], "bad_events": bad,
                  "reply": said[:200], "advertised": names[:40]}
        return ("PASS" if matched and turn["stop_reason"] == "end_turn" and not bad else "FAIL"), detail, {}

    def task_cap_plan(self):
        """A prompt for a plan of exactly three steps (a.txt, b.txt, c.txt): a `plan` update with at least three entries, and the three files."""
        if self.harness in NO_PLAN:
            raise Unsupported(NO_PLAN[self.harness])
        self.ensure_session()
        self.attach()
        # Each harness names its plan tool differently; a model told "your plan or todo tool" looked for TodoWrite, which Claude Code 2.1.3xx no longer
        # has in SDK sessions (its Task* tools are what claude-agent-acp renders as `plan`; tablet, 3 November 2026, acp-claude-app-2026-11-03-caps-1).
        tool = {"claude": "the TaskCreate tool (one task per step; mark each done with TaskUpdate)", "codex": "the update_plan tool (your FIRST action must be one update_plan call listing the three steps; update it as each is done)",
                "omp": "your todo tool", "vibe": "your todo tool"}.get(self.harness, "your plan or todo tool")
        real = (f"Use {tool} to record a plan of exactly 3 steps BEFORE you start: step 1 create a.txt containing only the letter a, "
                "step 2 create b.txt containing only the letter b, step 3 create c.txt containing only the letter c. Then carry out the steps and reply DONE.")
        letters = {"a.txt": "a", "b.txt": "b", "c.txt": "c"}
        turn = self.run_turn(self.text_for(real, {"plan": ["Create a.txt", "Create b.txt", "Create c.txt"], "write": letters, "chunks": ["DONE"]}))
        plans = [update_of(e) for e in turn["events"] if update_of(e).get("sessionUpdate") == "plan"]
        sizes = [len(p.get("entries") or []) for p in plans]
        files = self.files()
        found = {name: self.small(files, name) for name in letters}
        bad = self.bad_hosts(turn)
        detail = {"plan_updates": len(plans), "plan_sizes": sizes, "files": found, "stop_reason": turn["stop_reason"], "bad_events": bad,
                  "statuses": sorted({str(entry.get("status")) for p in plans for entry in p.get("entries") or []}), "reply": turn["text"][:200]}
        if not plans:
            return self.not_seen("no `plan` update came although the prompt asked for a plan (MATRIX 2.4: this harness emits plans)", **detail)
        if max(sizes) < 3:
            return self.not_seen(f"`plan` updates came but none with three entries (sizes {sizes})", **detail)
        right = all((found[name] or "").lower() == letter for name, letter in letters.items())
        return ("PASS" if right and turn["stop_reason"] == "end_turn" and not bad else "FAIL"), detail, {}

    @staticmethod
    def usage_seen(turn):
        """What a turn carried as usage: a `usage_update` with numeric used and size (or a numeric cost), the prompt result's `usage` with numbers, or
        a `_meta` key naming usage or cost with a number in it."""
        def number(value):
            return isinstance(value, (int, float)) and not isinstance(value, bool)

        def has_number(value):
            return number(value) or (isinstance(value, dict) and any(has_number(v) for v in value.values()))

        seen = []
        for event in turn["events"]:
            update = update_of(event)
            if update.get("sessionUpdate") != "usage_update":
                continue
            cost = update.get("cost")
            if number(update.get("used")) and number(update.get("size")):
                seen.append({"where": "usage_update", "used": update["used"], "size": update["size"],
                             "cost": cost if isinstance(cost, dict) and number(cost.get("amount")) else None, "meta": sorted(update.get("_meta") or {})})
            elif isinstance(cost, dict) and number(cost.get("amount")):
                seen.append({"where": "usage_update.cost", "amount": cost["amount"], "currency": cost.get("currency")})
        result = (turn["response"] or {}).get("result") or {}
        if isinstance(result.get("usage"), dict) and any(number(v) for v in result["usage"].values()):
            seen.append({"where": "result.usage", "fields": sorted(k for k, v in result["usage"].items() if number(v))})
        for key, value in (result.get("_meta") or {}).items():
            if re.search(r"usage|cost", key, re.I) and has_number(value):
                seen.append({"where": f"result._meta.{key}"})
        return seen

    def task_cap_usage(self):
        """One trivial turn: a `usage_update` with numbers, or usage / cost on the prompt result (MATRIX 2.3, 2.4: every harness has one of them)."""
        self.ensure_session()
        self.attach()
        turn = self.run_turn(self.text_for(TRIVIAL_PROMPT, {"chunks": ["OK"], "usage": {"used": 1234, "size": 200000, "cost": 0.01},
                                                            "turn_usage": {"inputTokens": 1200, "outputTokens": 34, "totalTokens": 1234}}))
        seen = self.usage_seen(turn)
        bad = self.bad_hosts(turn)
        detail = {"usage": seen, "stop_reason": turn["stop_reason"], "bad_events": bad, "reply": turn["text"][:200]}
        if not seen:
            return self.not_seen("no usage_update with numbers and no usage or cost on the prompt result (MATRIX 2.3, 2.4: this harness reports usage)", **detail)
        return ("PASS" if turn["stop_reason"] == "end_turn" and not bad else "FAIL"), detail, {}

    def config_probe(self, option, new):
        """Sets one config option to `new`, checks the snapshot, sends a trivial prompt that must still end end_turn, and puts the option back
        (checked in the snapshot): on every exit path, also when the prompt raises (restore_mode's pattern). The step it returns is `ok` or says why not."""
        option_id, old = option["id"], option.get("currentValue")
        step = {"id": option_id, "type": option.get("type", "select"), "category": option.get("category"), "from": old, "to": new, "ok": False}
        try:
            try:
                self.set_and_wait(lambda: self.client.set_config_option(self.session_id, option_id, new))
            except TaskError as error:  # the adapter refused (or the answer was lost): the option may have changed; the restore below looks
                step["error"] = str(error)
            else:
                step["snapshot_changed"] = self.snapshot_shows("config", option_id, new)
                turn = self.run_turn(self.text_for(TRIVIAL_PROMPT, {"chunks": ["OK"]}))
                step.update(turn=turn["stop_reason"], bad_events=self.bad_hosts(turn), reply=turn["text"][:200])
        finally:
            try:
                self.restore_mode(f"config:{option_id}", (option_id, old))
                step["restored"] = True
            except Exception as error:  # the original error, if any, is the one to report; this one is in the step
                step.update(restored=False, restore_error=str(error))
        step["ok"] = bool(step.get("snapshot_changed") and step.get("turn") == "end_turn" and not step.get("bad_events") and step.get("restored"))
        return step

    def task_cap_config(self):
        """Every boolean config option (flip, snapshot, trivial prompt, flip back) and the thought-level option (another value, same): never the model
        or the mode. SKIPPED if the session has neither."""
        self.ensure_session()
        self.attach()
        options = [o for o in self.refresh().get("config_options") or [] if o.get("category") not in ("model", "mode") and o.get("id") not in ("model", "mode")]
        booleans = [o for o in options if o.get("type") == "boolean"]
        thought = next((o for o in options if o.get("type", "select") == "select"
                        and (o.get("category") == "thought_level" or re.search(r"(?i)thought|effort|thinking|reasoning", f"{o.get('id', '')} {o.get('name', '')}"))), None)
        steps = [self.config_probe(option, not option.get("currentValue")) for option in booleans]
        if thought is not None:
            others = [value for value, _ in flatten_options(thought.get("options")) if value != thought.get("currentValue")]
            if others:
                steps.append(self.config_probe(thought, others[0]))
        if not steps:
            ids = [o.get("id") for o in options]
            raise Unsupported(f"the session has no boolean config option and no thought-level option with another value (options besides model and mode: {ids})")
        return ("PASS" if all(step["ok"] for step in steps) else "FAIL"), {"steps": steps}, {}

    def ask_prompt(self, many):
        lead = ASK_LEAD.get(self.harness, ASK_GENERIC)
        if many:
            return (f"{lead} to ask me which colours I like, with exactly the options red, green and blue, and allow choosing several of them (multi-select). "
                    "Wait for my answer. Then reply with the colours I chose and nothing else.")
        return (f"{lead} to ask me which colour I prefer, with exactly the options red, green and blue. Wait for my answer. "
                "Then reply with the colour I chose and nothing else.")

    def elicitation_task(self, many):
        """The harness is made to ask through its question tool (a form: `elicitation/create`); the suite answers by the form's own schema, accept
        with one random colour (a single choice) or two (an array of choices), and the reply must name what was chosen; the host's `request_resolved`
        must say accept."""
        if self.harness in NO_FORM_ELICITATION:
            raise Unsupported(NO_FORM_ELICITATION[self.harness])
        self.ensure_session()
        self.attach()
        asked = []

        def choose(params, item):
            fields = choice_fields(params.get("requestedSchema"))
            entry = {"message": str(params.get("message") or "")[:120], "fields": [[n, k, [v for v, _ in o]] for n, k, o in fields]}
            asked.append(entry)
            wanted = [f for f in fields if f[1] == ("many" if many else "one")]
            if not wanted:
                return {"action": "decline"}
            name, _, choices = wanted[0]
            pool = [o for o in choices if o[0].lower() in COLOURS or o[1].lower() in COLOURS] or choices
            picks = self.rng.sample(pool, min(2, len(pool))) if many else [self.rng.choice(pool)]
            content = {}
            for other, kind, values in fields:  # every choice field gets an answer; only the first is the one that is checked
                content[other] = ([v for v, _ in picks] if many else picks[0][0]) if other == name else ([values[0][0]] if kind == "many" else values[0][0])
            entry["chosen"] = [{"value": v, "title": t} for v, t in picks]
            entry["not_chosen"] = [{"value": v, "title": t} for v, t in pool if (v, t) not in picks]
            # The prompt lists red, green and blue whatever the form holds: when the form offers only the chosen ones (two options all chosen, one
            # option) the others are the prompt's, so a reply that merely lists the prompt's options is still told from an answer.
            listed = {str(v).lower() for v, _ in pool} | {str(v).lower() for v, _ in picks}
            entry["not_chosen"] += [{"value": c, "title": c.capitalize()} for c in COLOURS if c not in listed]
            return {"action": "accept", "content": content}

        schema = {"type": "object", "required": ["colours" if many else "colour"], "properties": {}}
        colours = [{"const": c, "title": c.capitalize()} for c in COLOURS]
        if many:
            schema["properties"]["colours"] = {"type": "array", "title": "Colours", "items": {"anyOf": colours}}
        else:
            schema["properties"]["colour"] = {"type": "string", "title": "Colour", "oneOf": colours}
        fake = {"elicit": {"message": "Which colours do you like?" if many else "Which colour do you prefer?", "schema": schema}}
        restore = None
        if self.harness == "codex":
            # Codex's question tool (request_user_input) is offered in its Plan collaboration mode only: set it for this turn, put it back after.
            option = next((o for o in self.refresh().get("config_options") or [] if o.get("id") == "collaboration_mode"), None)
            if option and option.get("currentValue") != "plan":
                restore = ("config:collaboration_mode", ("collaboration_mode", option.get("currentValue")))
                self.set_and_wait(lambda: self.client.set_config_option(self.session_id, "collaboration_mode", "plan"))
        try:
            turn = self.run_turn(self.text_for(self.ask_prompt(many), fake), elicit=choose)
        finally:
            if restore:
                self.restore_mode(*restore)
        items = [i for i in self.requests if i.get("method") == "elicitation/create"]
        chosen = next((entry["chosen"] for entry in reversed(asked) if entry.get("chosen")), None)
        bad = self.bad_hosts(turn)
        detail = {"asked": asked, "requests": [{k: i.get(k) for k in ("request_id", "attempted", "accepted", "resolution")} for i in items],
                  "chosen": chosen, "stop_reason": turn["stop_reason"], "bad_events": bad, "reply": turn["text"][:200]}
        if not items:
            return self.not_seen("the harness asked no form (no elicitation/create request) although the prompt told it to use its question tool", **detail)
        if not chosen:
            return self.not_seen("the harness asked, but not with " + ("a multi-select" if many else "a single-choice") + " form (declined)", **detail)
        resolved = any(i.get("accepted") and (i.get("resolution") or {}).get("outcome") == "accept" for i in items)
        reply = turn["text"].lower()
        skipped = next((entry["not_chosen"] for entry in reversed(asked) if entry.get("chosen")), [])
        named, echoed = reply_names_only(reply, chosen, skipped)
        detail.update(request_resolved_accept=resolved, reply_names_choice=named, reply_names_unchosen=echoed)
        return ("PASS" if resolved and all(named) and not echoed and turn["stop_reason"] == "end_turn" and not bad else "FAIL"), detail, {}

    def task_cap_elicitation(self):
        return self.elicitation_task(False)

    def task_cap_elicitation_multi(self):
        return self.elicitation_task(True)

    def task_cap_compaction(self):
        """`/compact` where the adapter advertises it: a remembered code word must come back after the compaction AND the harness's own marker
        (COMPACTION_MARKERS, compaction_verdict) must show that it compacted; without it NOT_SEEN, never PASS (a model's claim is no marker). The
        update types and a short trace of the /compact turn are recorded."""
        self.ensure_session()
        self.attach()
        commands = self.discover_commands()
        names = [c["name"] for c in commands or []]
        if "compact" not in names:
            if self.harness in COMPACT_HARNESSES:
                return self.not_seen("this harness compacts on /compact (MATRIX 2.4) but did not advertise a `compact` command", advertised=names[:40])
            raise Unsupported(f"the adapter advertises no `compact` command (advertised: {', '.join(names[:40]) or 'none'})")
        self.word = self.random_word()
        remember = f"Remember the code word {self.word}. Reply OK."
        first = self.run_turn(self.text_for(remember, {"remember": self.word, "chunks": ["OK"]}))
        if self.harness in COMPACT_FILLER and not self.fake:
            # Pi and OMP refuse /compact on a short session ("Nothing to compact (session too small)", tablet, 3 November 2026): they keep the
            # newest ~20k tokens (keepRecentTokens) and summarise only what lies before them (pi-coding-agent core/compaction findCutPoint; OMP is
            # built on it). A long, meaningless turn AFTER the code word puts the code word into the summarised part, which the recall then tests.
            filler = self.run_turn("Reply OK. The rest of this message is filler; ignore it.\n\n" + " ".join(f"filler-{i}" for i in range(12000)))
        else:
            filler = None
        compact = self.run_turn("/compact")
        compact_error = (compact["response"] or {}).get("error")  # recorded: a harness may refuse /compact on a short session (Pi did)
        recall = self.run_turn(self.text_for(RECALL_PROMPT, {"recall": True}, extras=False))
        census = update_census(compact["events"])
        notices = [str(update_of(e).get("title") or update_of(e).get("message") or "")[:80] for e in compact["events"] if update_of(e).get("sessionUpdate") == "notice"]
        bad = self.bad_hosts(first) + self.bad_hosts(compact) + self.bad_hosts(recall)
        found = self.word.lower() in recall["text"].lower()
        state, evidence = compaction_verdict(self.harness, compact["events"], compact["text"],
                                             before=context_tokens(filler or first), after=context_tokens(recall))
        detail = {"word": self.word, "recall_has_word": found, "reply": recall["text"][:200], "stop_reasons": [first["stop_reason"], compact["stop_reason"], recall["stop_reason"]],
                  "compact_update_types": census["update_types"], "compact_unknown_update_types": census["unknown_update_types"],
                  "compaction_updates": [t for t in census["update_types"] if t.startswith("compaction")], "notices": notices, "compact_reply": compact["text"][:200],
                  "compact_error": compact_error, "bad_events": bad, "compaction_statuses": compaction_statuses(compact["events"]),
                  "marker": state, "marker_evidence": evidence, "compact_trace": compaction_trace(compact["events"])[:20]}
        base_ok = found and compact["stop_reason"] == "end_turn" and first["stop_reason"] == recall["stop_reason"] == "end_turn" and not bad
        if not base_ok or state == "failed":  # a refusal that still ends the turn (compact_error) proves nothing either way: NOT_SEEN below
            return "FAIL", detail, {}
        if state != "completed":
            # Recall alone proves nothing: a no-op or refused /compact (a short session) leaves the whole conversation in place and the word is easily
            # recalled; and a model's own words ("I compacted") are no marker.
            return self.not_seen("the word came back, but the harness's own compaction marker (COMPACTION_MARKERS) was not seen during /compact, so a "
                                 "compaction is not proved (a no-op or a refusal looks the same)", **detail)
        return "PASS", detail, {}

    def task_modes(self):
        self.ensure_session()
        self.attach()
        snap = self.refresh()
        steps, results = [], []
        modes = snap.get("modes")
        other = pick_other_mode(modes)
        if other:
            steps.append(("mode", None, modes["currentModeId"], other, lambda value: self.client.set_mode(self.session_id, value)))
        for option in snap.get("config_options") or []:
            if option.get("category") == "model" or option.get("id") == "model":
                continue  # the model is never switched (D10/D11): it stays the test model of the route under test
            kind = option.get("type", "select")
            current = option.get("currentValue")
            if kind == "boolean":
                steps.append(("config", option["id"], current, not current,
                              lambda value, option=option: self.client.set_config_option(self.session_id, option["id"], value)))
            else:
                values = [v for v, _ in flatten_options(option.get("options")) if v != current]
                if values:
                    steps.append(("config", option["id"], current, values[0],
                                  lambda value, option=option: self.client.set_config_option(self.session_id, option["id"], value)))
        if not steps:
            return "SKIPPED", {"reason": "the session has no modes and no config options to switch"}, {}
        ok = True
        for kind, name, old, new, send in steps:
            head = self.client.snapshot(self.session_id)["head"]
            step = {"kind": kind, "id": name, "from": old, "to": new}
            try:
                self.set_and_wait(lambda: send(new))
                step["snapshot_changed"] = self.snapshot_shows(kind, name, new)
                step["update_event"] = self.saw_update(head, kind)
                self.set_and_wait(lambda: send(old))
                step["snapshot_restored"] = self.snapshot_shows(kind, name, old)
                step["ok"] = bool(step["snapshot_changed"] and step["snapshot_restored"])
            except TaskError as error:
                step["ok"], step["error"] = False, str(error)
            ok &= step["ok"]
            results.append(step)
        return ("PASS" if ok else "FAIL"), {"steps": results, "coverage": "one alternate mode and one alternate value per non-model config option "
                                                                      "(a boolean flips), each changed and put back; not every mode or value"}, {}

    def snapshot_shows(self, kind, name, value, timeout=10):
        end = self.now() + timeout
        while True:
            snap = self.client.snapshot(self.session_id)
            if kind == "mode":
                shown = (snap.get("modes") or {}).get("currentModeId")
            else:
                shown = next((o.get("currentValue") for o in snap.get("config_options") or [] if o.get("id") == name), None)
            if shown == value:
                return True
            if self.now() > end:
                return False
            time.sleep(0.3)

    def saw_update(self, head, kind):
        wanted = "current_mode_update" if kind == "mode" else "config_option_update"
        page = self.client.events(self.session_id, head, 0, 1000)
        return any(((e.get("msg") or {}).get("params") or {}).get("update", {}).get("sessionUpdate") == wanted for e in page["events"] if e.get("kind") == "update")

    def task_restart_mid_turn(self):
        self.hooks.check_restart()  # before a long prompt is spent on a restart that cannot be done
        self.ensure_session()
        self.attach()
        if not self.word:
            self.word = f"{self.rng.choice(WORDS)}{self.rng.randint(100, 999)}"
            self.run_turn(self.text_for(f"Remember the code word {self.word}. Reply OK.", {"remember": self.word, "chunks": ["OK"]}), hold_first=True)
        started_events = {"seen": False}
        tag = self.rng.randint(130, 599)  # a number no other process on the machine carries; the long command ends by itself after that many seconds
        real_restart = RESTART_PROMPT.replace("`sleep 60`", f"`{long_command(self.harness, tag)}`")
        long_text = self.text_for(real_restart, {"tool": {"kind": "execute", "title": f"sleep {tag}", "steps": ["in_progress"]}, "spawn": tag})
        self.guard_model()
        self.sent.append(long_text)
        after = self.client.snapshot(self.session_id)["head"]
        reply = self.client.prompt(self.session_id, long_text)
        rpc_id = reply["id"]
        self.policy, answer = "allow", self.answerer(hold_first=False)
        # A harness that never reports the tool as in_progress (OMP) gives nothing to wait for: after 20 s its permission is answered
        # and the `sleep 60` runs, which is where the restart must land (the cancel task uses the same fallback).
        deadline = self.now() + 20
        try:
            for event in self.client.follow(self.session_id, after, deadline=deadline):
                if event.get("kind") == "request":
                    self.answer_request(event, answer(event))
                update = ((event.get("msg") or {}).get("params") or {}).get("update") or {}
                if event.get("kind") == "update" and update.get("sessionUpdate") in ("tool_call", "tool_call_update") and update.get("status") == "in_progress":
                    started_events["seen"] = True
                    break
                if turn_end(event) is not None:
                    raise TaskError("the long turn ended before the restart: " + str(turn_end(event)))
        except TimeoutError:
            started_events["trigger"] = "20 s without a running tool"
        running_at_restart = self.wait_command(tag, answer, 20)
        pending_before = [p.get("request_id") for p in self.client.snapshot(self.session_id).get("pending") or []]
        how = self.hooks.restart_server(self.args.unproven, self.start_intent)
        self.wait_health(180)
        snap = self.wait_parked(60)
        left, looked = self.survivors_after(tag)  # before the next prompt revives the session: a revival must not hide a leak
        events = self.all_events()
        restarted = [e for e in events if e.get("kind") == "host" and e["event"].get("type") == "host_restarted"]
        synthesized = next((e["msg"] for e in events if e.get("kind") == "response" and (e.get("msg") or {}).get("id") == rpc_id), None)
        error = (synthesized or {}).get("error") or {}
        checks = {
            "parked": snap["state"] == "parked",
            "last_turn_host_restarted": (snap.get("last_turn") or {}).get("stop_reason") == "host_restarted",
            "turn_cleared": snap.get("turn") is None,
            "host_restarted_event": bool(restarted),
            # ACP.md 5.3 rule 3a says data also carries stop_reason; both hosts send {"synthesized": true} only, which is what the
            # conformance run checks. The answer is in the detail, so a host that adds the field is visible.
            "synthesized_error_answer": bool(synthesized) and error.get("code") == -32603 and (error.get("data") or {}).get("synthesized") is True,
            "pending_gone": snap.get("pending") == [],
            "request_lost_for_pending": all(any(h.get("request_id") == rid for h in host_events(events, "request_lost")) for rid in pending_before),
        }
        if looked:
            checks["no_command_survives_restart"] = not left
        detail = {"restart": how, "tag": tag, "tool_in_progress_seen": started_events["seen"], "command_running_at_restart": running_at_restart,
                  "survivors_after_restart": left, "processes_checked": looked, "pending_before": pending_before, "checks": checks,
                  "prompt_answer": synthesized}
        if not all(checks.values()):
            return "FAIL", detail, {}
        self.attach()
        turn = self.run_turn(self.text_for(RECALL_PROMPT, {"recall": True}, extras=False), hold_first=False)
        revived = [h for h in host_events(turn["events"], "revived")]
        how_revived = revived[-1].get("how") if revived else None
        caps = (self.snap or {}).get("acp", {}).get("agent_capabilities") or (snap.get("acp") or {}).get("agent_capabilities") or {}
        sessions_caps = caps.get("sessionCapabilities") or {}
        # docs/ACP.md 9.3 (2 November 2026): resume first when advertised, then load, then a new session
        load_first = "acp_revive_first load" in (self.start_intent or "")  # the test knob of ACP.md 9.3: the old order, for measuring both
        expected = "load" if load_first and caps.get("loadSession") else (
            "resume" if sessions_caps.get("resume") is not None else ("load" if caps.get("loadSession") else "new"))
        remembered = self.word.lower() in turn["text"].lower()
        detail.update(revived=how_revived, revive_seconds=revived[-1].get("seconds") if revived else None, revive_first="load" if load_first else "resume",
                      expected_revival=expected, answer_has_word=remembered, stop_reason=turn["stop_reason"])
        if turn["stop_reason"] != "end_turn":
            # the adapter's answer to the recall prompt (its error, if it refused), so a FAIL here says why (found with Vibe 3.1.2, 12 November 2026)
            return "FAIL", dict(detail, recall_answer=turn.get("response"), recall_text=turn["text"][:300]), {}
        if how_revived in ("load", "resume"):
            if not remembered:
                return "FAIL", detail, {}
            result, note = restart_result(running_at_restart, looked)
            return result, (dict(detail, note=note) if note else detail), {}
        if how_revived == "new":
            return "PASS_NO_MEMORY", detail, {}
        return "FAIL", dict(detail, note="no `revived` event on the prompt after the restart"), {}

    def wait_health(self, timeout):
        end = self.now() + timeout
        last = None
        while self.now() < end:
            try:
                return self.client.health()
            except (ApiError, TimeoutError) as error:
                last = error
                time.sleep(2)
        raise TaskError(f"the server did not answer /v1/health within {timeout:g} s after the restart ({last})")

    def wait_parked(self, timeout):
        end = self.now() + timeout
        while True:
            snap = self.client.snapshot(self.session_id)
            if snap["state"] not in ("starting", "queued") or self.now() > end:
                return snap
            time.sleep(1)

    def task_transcript_redaction(self):
        self.ensure_session()
        events, before, pages = [], None, 0
        while True:
            page = self.client.transcript(self.session_id, before=before, limit=200)
            events = page["events"] + events
            pages += 1
            if not page.get("more") or pages >= 50 or not page["events"]:
                break
            before = page["events"][0]["seq"]
        text = json.dumps(events)
        prompts = [((e.get("msg") or {}).get("params") or {}).get("prompt") or [] for e in events if e.get("kind") == "client"
                   and (e.get("msg") or {}).get("method") == "session/prompt"]
        prompt_texts = ["".join(b.get("text", "") for b in blocks) for blocks in prompts]
        missing = [t[:40] for t in self.sent if not any(t.strip() == p.strip() or t[:80] in p for p in prompt_texts)]
        calls = tool_calls(events)
        bad_calls = [c.get("toolCallId") for c in calls if not c.get("toolCallId") or c.get("status") not in ("pending", "in_progress", "completed", "failed")]
        found = scan_credentials(text)
        tar_ok, tar_error = True, None
        try:
            names = sorted(self.files())
        except (ApiError, TimeoutError, OSError, tarfile.TarError, ValueError) as error:
            tar_ok, tar_error, names = False, str(error), []
        detail = {"events": len(events), "pages": pages, "prompts_in_transcript": len(prompt_texts), "prompts_missing": missing,
                  "tool_calls": len(calls), "tool_kinds": sorted({str(c.get("kind")) for c in calls}), "bad_tool_calls": bad_calls,
                  "credential_shapes": [{"pattern": n, "offset": o} for n, o in found[:10]], "files_archive": tar_ok, "files_in_archive": names[:20]}
        if tar_error:
            detail["files_error"] = tar_error
        ok = not missing and calls and not bad_calls and not found and tar_ok and prompt_texts
        return ("PASS" if ok else "FAIL"), detail, {}

    # -- driver --------------------------------------------------------------------------------------------------------------

    def execute(self, name):
        """Runs a task. `cancel` and `restart_mid_turn` each get a fresh session of their own (own_session): their long, interrupted waits
        would otherwise sit in the shared session's history, where Codex answers the next long request with 'I can't run another long
        blocking wait' (found on the tablet, 2 November 2026)."""
        if name not in ISOLATED:
            return self.run_task(name)
        with self.own_session():
            return self.run_task(name)

    @contextlib.contextmanager
    def own_session(self):
        """Swaps the per-session state for a blank one; the task creates its session through ensure_session (model set and guarded exactly as
        for the shared one). The row of the task is written inside, so it names that session; on the way out, also after an error or an
        interrupt, the session is deleted (a `cleanup` row, as for the shared one) and the shared session's state is back."""
        names = ("session_id", "snap", "created_row", "word", "product", "sent", "default_mode", "model_pick", "model_record", "model_effective", "import_config",
                 "extra_files")
        saved = {name: getattr(self, name) for name in names}
        self.session_id, self.snap, self.created_row, self.word, self.product = None, None, {}, None, None
        self.sent, self.model_pick, self.model_record, self.model_effective, self.import_config, self.extra_files = [], None, None, None, None, {}
        try:
            yield
        finally:
            try:
                try:
                    self.cleanup()
                except Exception as error:  # the row says what happened; the shared session's state must come back
                    self.record_cleanup_error("cleanup_isolated", error)
                    print(f"acp_suite: clean-up of an isolated session failed: {type(error).__name__}", file=sys.stderr)
            finally:
                for name, value in saved.items():
                    setattr(self, name, value)

    def run_task(self, name):
        started = self.now()
        self.requests, self.late_answers, self.cancel_sent, self.answered_ids, self.task_events = [], 0, False, set(), []
        try:
            result, detail, extra = getattr(self, "task_" + name)()
        except Unavailable as why:
            return self.row(name, "UNVERIFIED", {"reason": str(why), "note": "the backend hook could not do what this task needs: not proven"}, started)
        except Unsupported as why:
            return self.row(name, "SKIPPED", {"reason": str(why)}, started)
        except Refused as error:
            self.refused = str(error)
            note = ("the run stopped before this prompt was sent: no quota was spent on an unsafe model route" if error.stage == "before_send" else
                    "the check ran after the prompt was sent: that turn may have run on the wrong model route and spent quota")
            return self.row(name, "ERROR", {"refused": str(error), "model_gate": error.stage, "note": note}, started)
        except TaskError as error:
            return self.row(name, "ERROR", {"error": str(error)}, started)
        except KeyboardInterrupt:
            self.row(name, "ERROR", {"error": "interrupted"}, started)
            raise
        except (ApiError, TimeoutError, OSError, tarfile.TarError, ValueError, KeyError, RuntimeError) as error:
            return self.row(name, "ERROR", {"error": f"{type(error).__name__}: {error}"}, started)
        if name in CAPABILITY_TASKS and isinstance(detail, dict):  # passive: which update types (and which unknown ones) the task's turns carried
            detail = dict(detail, **update_census(self.task_events))
        return self.row(name, result, detail, started, **extra)

    def cleanup(self):
        for extra in sorted(self.extra_owned):  # a fork whose delete failed is still ours: try again, and the row says how it ended
            if not self.args.keep:
                self.cleanup_extra(extra)
        if not self.session_id:
            return
        started = self.now()
        if self.args.keep:
            self.row("cleanup", "UNVERIFIED", {"reason": "--keep: the session stays, its clean-up is not shown", "session": self.session_id}, started)
            return
        try:
            self.client.attach(self.session_id, "acp_suite")
            reply = self.client.delete(self.session_id)
            self.row("cleanup", "PASS" if reply.get("deleted") else "FAIL", {"deleted": reply.get("deleted")}, started)
        except (ApiError, TimeoutError, OSError) as error:
            self.row("cleanup", "ERROR", {"error": str(error)}, started)

    def sweep(self):
        """The net under cleanup(), by the ids this run's client kept: deletes every session the client made (create, import, fork) that the host has
        not confirmed deleted. That is what a clean-up cut short by Ctrl-C or SIGTERM left, a session of a task that raised, an import or fork a
        task lost track of, and a create whose answer never came (the client asks again with the same Idempotency-Key). Exactly those ids, never a
        title or a list. One `cleanup_sweep` row, only when there was something to do: PASS when all are gone, ERROR with what is left. --keep
        leaves them, as for cleanup()."""
        if self.args.keep or not (self.client.made() or self.client.unconfirmed()):
            return
        started = self.now()
        try:
            outcome = self.client.delete_made()
        except KeyboardInterrupt:
            self.row("cleanup_sweep", "ERROR", {"error": "interrupted", "left": self.client.made(), "unconfirmed_creates": self.client.unconfirmed()}, started)
            raise
        self.row("cleanup_sweep", "ERROR" if outcome["left"] else "PASS", {"deleted": outcome["deleted"], "left": outcome["left"]}, started)
        if outcome["left"]:
            print(f"acp_suite: sessions the run made are still on the host: {', '.join(sorted(outcome['left']))}", file=sys.stderr)


def turn_end(event):
    return acpclient.turn_ended(event)


def selected(tasks):
    """The tasks to run, in suite order; ValueError for a name that is not one. The default is TASKS: an opt-in task runs only when named. A group
    name (`capabilities`) stands for all of its tasks."""
    if not tasks:
        return list(TASKS)
    tasks = [task for name in tasks for task in GROUPS.get(name, [name])]
    unknown = [t for t in tasks if t not in TASKS + OPT_IN_TASKS]
    if unknown:
        raise ValueError("unknown task " + ", ".join(unknown))
    return [t for t in TASKS + OPT_IN_TASKS if t in tasks]


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--backend", required=True, choices=("app", "vm"))
    parser.add_argument("--harness", dest="harnesses", action="append", required=True,
                        help="repeatable: several harnesses run one after another in one process, sharing the wake, the adb forward and the server "
                             "(the client and hooks). Each harness gets its own run, session, rows and results file")
    parser.add_argument("--output", required=True,
                        help="a NEW JSONL results file (refused if it exists). With several --harness each harness gets a new file of its own, named by "
                             "inserting `-<harness>` before `.jsonl`: out.jsonl gives out-claude.jsonl, out-omp.jsonl. With one harness the name is used as given")
    parser.add_argument("--task", action="append", choices=TASKS + OPT_IN_TASKS + list(GROUPS),
                        help="repeatable; default: all of the standard tasks, in order (an opt-in task only when named; `capabilities` names the thirteen cap_* tasks)")
    parser.add_argument("--url")
    parser.add_argument("--token-file")
    parser.add_argument("--prefix", default="", choices=("", "/vm"))
    parser.add_argument("--unproven", action="store_true", help="the harness is not proven yet: the start intent after a restart carries acp_unproven")
    parser.add_argument("--start-intent", help="the `am start` command to restart the app's server (default: the run's own intent)")
    parser.add_argument("--permissions", choices=("allow", "ask-first"), default="allow")
    parser.add_argument("--hold-seconds", type=float, default=5.0)
    parser.add_argument("--ask-mode", help="when a permission task sees no request, switch to this mode or option value and try again")
    parser.add_argument("--permission-mode", help="run both permission tasks in this mode or option value from the start (and put the mode back): a mode in "
                                                  "which every tool asks (Vibe: ask), where the default mode lets another tool do what a rejected command was to do")
    parser.add_argument("--keep", action="store_true", help="do not delete the session at the end")
    parser.add_argument("--start-timeout", type=float, default=240.0)
    parser.add_argument("--turn-timeout", type=float, default=600.0)
    parser.add_argument("--prompt-style", choices=("auto", "real", "fake"), default="auto", help="auto: fake for test-acp* harnesses")
    parser.add_argument("--fake-permissions", choices=("always", "never"), default="always", help="fake style: does the fake agent ask?")
    parser.add_argument("--fake-extra", help="fake style: JSON merged into every directive (tests: spawn_survives)")
    parser.add_argument("--cancel-style", choices=("tail", "script"), default="script",
                        help="the command of the cancel task: `script` (default since 3 November 2026) is `sh ./wait.sh`, a script the suite puts in the work "
                             "directory that writes a heartbeat file each second (the cancel is sent when the heartbeat advances; it must stop after it); "
                             "`tail` is the older `timeout N tail -f /dev/null`, seen in `ps` only")
    parser.add_argument("--model", default="auto", help="auto (default): the harness's D10 test model; or exactly that model (or its alias, "
                                                         "e.g. claude's `haiku`). `none` and every other value are refused (D10: no prompt on any other model)")
    parser.add_argument("--seed", type=int, help="seed for the random numbers and words (tests)")
    parser.add_argument("--vm-key-dir")
    args = parser.parse_args(argv)
    harnesses = args.harnesses
    if len(set(harnesses)) != len(harnesses):
        parser.error("--harness names the same harness twice")
    args.harness = harnesses[0]  # the harness of the run in hand; run_main sets it for each of several
    fake = {harness.startswith("test-acp") for harness in harnesses}
    if args.prompt_style == "auto":
        if len(fake) > 1:
            parser.error("test-acp* harnesses and real harnesses cannot be mixed in one run: their prompt styles differ")
        args.prompt_style = "fake" if True in fake else "real"
    if args.prompt_style == "fake" and False in fake:
        parser.error("--prompt-style fake is only for the test-acp* harnesses")
    args.fake_extra = json.loads(args.fake_extra) if args.fake_extra else None
    for harness in harnesses:
        reason = model_refusal(harness, args.model)
        if reason:
            parser.error(reason)
    if args.url is None:
        args.url = "http://127.0.0.1:8766" if args.backend == "app" else "http://127.0.0.1:8765"
    if args.token_file is None:
        args.token_file = ("~/.config/phone-based-agent/app/jobserver-token" if args.backend == "app"
                           else "~/.config/phone-based-agent/vm/agentd-token")
    return args


def provenance_problem(args):
    """Why this run may not write device-class evidence, else None: an app run on a real harness must name the installed build it ran on
    (scripts/install-and-test checks the device's APK sha256 against the file and exports it as INSTALLED_APK_SHA256)."""
    if args.backend == "app" and args.prompt_style == "real" and not re.fullmatch(r"[0-9a-f]{64}", os.environ.get("INSTALLED_APK_SHA256", "")):
        return ("INSTALLED_APK_SHA256 is not set to the installed APK's sha256: run through scripts/install-and-test, which checks the device's "
                "APK against the file and exports it; without it the rows cannot carry the build they ran on")
    return None


def exit_code(rows, names):
    """(exit code, reasons) of a finished run. 0 only when every task of the whole suite ran and has a result in GOOD. 3 when every
    result is good or PASS_PARTIAL but the evidence is incomplete (a PASS_PARTIAL, or only some tasks were selected): the reasons say
    which. 1 when a selected task has no result (the run stopped early) or any result is not good."""
    done = {row["task"]: row["result"] for row in rows}
    missing = [name for name in names if name not in done]
    bad = [f"{row['task']}: {row['result']}" for row in rows if row["result"] not in GOOD + INCOMPLETE]
    if missing or bad:
        return 1, ([f"no result for {', '.join(missing)}"] if missing else []) + bad
    reasons = [f"{row['task']}: {row['result']}: " + ("the harness advertises permission requests but asked none: no evidence that an answer is enforced"
                                                      if row["result"] == "NOT_ASKED" else
                                                      "a capability this harness should have did not show up (see the row's reason): not proven"
                                                      if row["result"] == "NOT_SEEN" else
                                                      "the evidence needs a backend hook or a clean-up that was not available (see the row's reason): not proven"
                                                      if row["result"] == "UNVERIFIED" else
                                                      "the task's check passed, but the evidence it exists for was not observed (see its note)")
               for row in rows if row["result"] in INCOMPLETE]
    if not set(TASKS) <= set(names):  # the whole standard suite did not run: opt-in tasks alone never make a complete run
        reasons.append("only some tasks were selected")
    return (3 if reasons else 0), reasons


PREFLIGHT_TIMEOUT = 10  # seconds agentd gets to answer the VM probe
PREFLIGHT_RETRY_WAIT = 3  # seconds before the one retry: a forwarder that is restarting comes back within this


def health_problem(client):
    """None if agentd answers `GET <prefix>/v1/health` on the forwarded port, else one line saying how it failed. The reply is cached in
    agentd for 5 minutes, so the probe is cheap. Any HTTP answer, an error status too, shows that the forwarder and agentd are up; only a refused
    or dropped connection, or no answer within PREFLIGHT_TIMEOUT, is a problem."""
    try:
        client.call("GET", f"{client.prefix}/v1/health", timeout=PREFLIGHT_TIMEOUT)
    except TimeoutError:
        return f"no answer from {client.url} within {PREFLIGHT_TIMEOUT} s"
    except ApiError as error:
        return None if error.status is not None else error.message
    return None


def forwarder_problem(probe):
    """None if probe() returns None, else probe()'s answer after one retry PREFLIGHT_RETRY_WAIT seconds later (the second try's reason)."""
    problem = probe()
    if problem is None:
        return None
    time.sleep(PREFLIGHT_RETRY_WAIT)
    return probe()


def output_paths(output, harnesses):
    """{harness: absolute results path}. One harness: `output` itself. Several: one file each, `-<harness>` inserted before `.jsonl`
    (out.jsonl gives out-claude.jsonl), so every file holds the rows of one harness, as every earlier acp results file did. ValueError as
    runner_common.resolve_output."""
    if len(harnesses) == 1:
        return {harnesses[0]: runner_common.resolve_output(output)}
    return {harness: runner_common.resolve_output(runner_common.sibling(output, f"-{harness}.jsonl")) for harness in harnesses}


def reserve_all(paths):
    """Creates every results file empty, or none: FileExistsError (after removing those it made) if one exists."""
    made = []
    try:
        for path in paths.values():
            runner_common.reserve_new(path)
            made.append(path)
    except FileExistsError:
        for path in made:
            os.unlink(path)
        raise


def run_harness(args, harness, names, path, client, hooks, log, several):
    """One harness's run on the shared client and hooks, rows appended to `path`. Returns (exit code, stop); stop is True when the harnesses
    after this one must not run (interrupted, or the VM's forwarder is down)."""
    args = copy.copy(args)
    args.harness = harness
    prefix = f"acp_suite: [{harness}] " if several else "acp_suite: "
    interrupted = False
    with open(path, "a") as out:
        run = Run(args, client, hooks, out, log)
        try:
            run.fetch_health()
            listing = client.harnesses()
            entry = next((h for h in listing.get("harnesses", []) if h.get("name") == harness), None)
            if entry is None or not entry.get("available"):
                run.row("preflight", "ERROR", {"error": f"harness {harness} is not available on this backend: "
                                                        f"{(entry or {}).get('reason', 'not listed')}", "backend_reports": listing.get("backend")}, run.now())
                return 1, False
            run.default_mode = entry.get("default_mode")
            run.adapter = entry.get("adapter")
            for name in names:
                if args.backend == "vm":  # before each task: a dropped forwarder would otherwise be found by a task's own timeout
                    problem = forwarder_problem(lambda: health_problem(client))
                    if problem:
                        run.forwarder_down = True
                        run.row("preflight", "ERROR", {"error": f"forwarder: {problem}", "before_task": name, "session_left_on_backend": run.session_id}, run.now())
                        print(f"{prefix}stopping: agentd on {args.url} does not answer before {name} ({problem}); the session the run made, if any, "
                              "is not cleaned up; check `adb forward tcp:8765 tcp:8765` and the Terminal app's port allowance", file=sys.stderr)
                        return 1, True
                run.execute(name)
                if run.refused:
                    break  # no further prompt may be sent (D10/D11); the clean-up below deletes the session
        except (ApiError, TimeoutError, OSError) as error:
            run.row("preflight", "ERROR", {"error": f"{type(error).__name__}: {error}"}, run.now())
            return 1, False
        except KeyboardInterrupt:
            interrupted = True
            print("acp_suite: interrupted", file=sys.stderr)
        except BaseException as error:  # not one of the failures above: the run is unfinished, its rows must not count
            run.aborted = f"aborted by {type(error).__name__}: {error}"
            raise
        finally:
            if not run.forwarder_down:
                for row_name, step in (("cleanup", run.cleanup), ("cleanup_sweep", run.sweep)):
                    try:
                        step()
                    except KeyboardInterrupt:
                        interrupted = True
                    except Exception as error:  # a failed clean-up is reported in its row; it must not hide the run's rows
                        run.record_cleanup_error(row_name, error)
                        print(f"acp_suite: {row_name} failed: {type(error).__name__}", file=sys.stderr)
            if interrupted:
                run.aborted = "interrupted"
            run.flush_ledger()
    if interrupted:
        return 130, True
    code, reasons = exit_code(run.rows, names)
    if run.cleanup_error:
        code = 1  # a clean-up that raised is a failure of the run, whatever its tasks returned
        reasons = [*reasons, f"clean-up raised: {run.cleanup_error}"]
    if reasons:
        print(prefix + ("not complete: " if code == 3 else "not green: ") + "; ".join(reasons), file=sys.stderr)
    return code, False


def main(argv=None, hooks=None, log=None):
    try:
        return run_main(argv, hooks, log)
    except KeyboardInterrupt:  # Ctrl-C, or SIGTERM/SIGHUP turned into one by runner_common: never a green run
        print("acp_suite: interrupted", file=sys.stderr)
        return 130


def run_main(argv=None, hooks=None, log=None):
    args = parse_args(argv)
    runner_common.install_termination_handlers()
    problem = provenance_problem(args)
    if problem:
        print(f"acp_suite: {problem}", file=sys.stderr)
        return 2
    try:
        names = selected(args.task)
        paths = output_paths(args.output, args.harnesses)
        reserve_all(paths)
    except (ValueError, FileExistsError) as error:
        print(f"acp_suite: {error}", file=sys.stderr)
        return 2
    if hooks is None:
        try:
            hooks = AdbHooks(args.url) if args.backend == "app" else VmHooks(args.url, args.vm_key_dir)
        except Unsupported as why:
            hooks = UnavailableHooks(str(why))  # the tasks that need the device report UNVERIFIED with this reason
    try:
        client = AcpClient(args.url, token_file=args.token_file, client_id=secrets.token_urlsafe(18), prefix=args.prefix)
    except (ValueError, OSError) as error:
        print(f"acp_suite: {error}", file=sys.stderr)
        return 2
    try:  # once for all harnesses: wake, adb forward
        hooks.setup()
    except (Unsupported, runner_common.AdbError, OSError) as error:
        print(f"acp_suite: setup failed: {error}", file=sys.stderr)
    several = len(args.harnesses) > 1
    codes = []
    for harness in args.harnesses:
        code, stop = run_harness(args, harness, names, paths[harness], client, hooks, log, several)
        codes.append(code)
        if stop:
            break
    left = args.harnesses[len(codes):]
    if left:
        print(f"acp_suite: not run: {', '.join(left)}", file=sys.stderr)
    if 130 in codes:
        return 130
    return 1 if 1 in codes or left else 3 if 3 in codes else 0


if __name__ == "__main__":
    sys.exit(main())
