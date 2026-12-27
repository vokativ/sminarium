#!/usr/bin/env python3
"""Stage 2 (P3) screen test of the phone client (docs/PHONE_CLIENT.md section 7.4): drives the app's own screens over adb with
`uiautomator dump` and `input tap`, finding every button and line by its text, which it reads from src/Wording.java (so the test never
holds a second copy of the words).

    python3 lab/android-auth-lab/phone_client_test.py --serial emulator-5576 --output <new-file>.jsonl
    python3 lab/android-auth-lab/phone_client_test.py roles states home signin_codex --serial emulator-5576 --output <new-file>.jsonl
    scripts/install-and-test --apk <apk> -- python3 lab/android-auth-lab/phone_client_test.py --serial TABLETSERIAL01 --output <new-file>.jsonl   # the tablet
    scripts/oppo install-and-test --apk <client-only.apk> --package com.vokativ.phoneagent.authlab.client -- \
        python3 lab/android-auth-lab/phone_client_test.py --serial OPPOSERIAL000001 --package com.vokativ.phoneagent.authlab.client --output <new-file>.jsonl   # the OPPO (D102, D104)

The OPPO as the client (D102, D104): the phone role's test copy (build.py --client-copy, then client_repack.py; its own application id and
storage, never signed in) runs every scenario but those of NOT_ON_LAB_DEVICE. The run starts by emptying the copy's data, saves the rotation and
status-bar settings it may change and puts them back, and ends by uninstalling the copy (the next install-and-test installs it fresh). A
scenario that pairs does so with the workstation test host (acp_emulator_host.py) through `adb reverse`, never with the tablet or the owner's
phones. Only on a serial of LAB_CLIENTS and only under that device's lock (scripts/oppo sets TABLET_LOCK_HELD and TABLET_SERIAL). Ledger
backend `oppo`.

A full default run (no scenario named) also appends one results-ledger row (runner phone_client_test, task all; backend emu on an emulator, else app).
Scenarios run in the order given (all of them by default); each appends one row to --output (JSON lines, a new file name every run)
with its result and every check it made. PASS: every check held. FAIL: one did not (the row lists it and the first texts on screen).
UNSUPPORTED: this device cannot do a step (a clipboard that the shell cannot set). ERROR: the script failed. Exit code 0 when every row
is PASS or UNSUPPORTED.

The phone screens run against the app's scripted fake link (src/ScriptedLink.java: canned replies, no network), switched on by the lab
extras `link=scripted state=<..> login=<..> host=<..> job=<..>` of PhoneActivity (the task screen takes the same link from it). The device
screens (`roles`) run the real listener: they open a pairing code, which is closed again when the screen is left. Nothing here signs in,
pairs, switches Always on or changes a setting: A2's
Continue is tapped without touching its switch. The role the first screen stores is reset at the end (`fresh`).

  roles            FirstRunActivity: A1 role choice (the two halves, each one column with its picture, words and button on one middle line, the pair centred), A2 Always on
                   (the intro, the pop-up warning, the notice at the switch, the technical fold-out; Back to the previous step from every step), A3 the screen-lock question (Set a screen lock opens Android's own page and
                   Back returns), the app step (placeholder store-link code), A4 the code (the QR's description, the short code typed instead of scanning shown under the QR (owner, 21 November 2026; docs/PHONE_CLIENT.md section 3.1),
                   Get a new code makes a different one, "Don't have the app yet?" (the placeholder store-link code), no paired list and no Wi-Fi line on it, no "Connected."), then
                   the next launch lands on the dashboard (note 34).
  roles_landscape  the same first run on its side (emulators only; UNSUPPORTED elsewhere): the whole QR on screen, square, the words beside it.
  host_states      the spare device's dashboard (note 34, wireframes W1 to W5) in every state HostScenes can make up (`--es scene`): the verdict, its one filled button,
                   what must not show (a green "Connected.", an address, a code), the Tasks card's four groups as on the phone, finished tasks included ("?", never 0, when unreadable), the honest sign-ins, Always on's
                   words, Tailscale said honestly; Settings and about (no Linux row while Linux mode is not offered, LinuxMode.OFFERED; Licences, and Back from one licence to the list;
                   "Change what this device is for" asks first). Changes nothing on the device. Also the verdict card's RAM headroom ("6.2 GB RAM free", Ready and Working only), the
                   Tasks card's capacity line ("up to 3 at once", or "<running> active · <in line> in line · up to 3 at once") and the calm Staying-on count ("4 of 4 fine").
  host_layout      the dashboard on its side (two columns) and upright (one), in three states (emulators only; UNSUPPORTED elsewhere).
  host_pair        NOT for the tablet (emulators only; UNSUPPORTED elsewhere): the first run's step 4 (with its visible Back, R5-04), a scan by this workstation as a phone ends on
                   "Paired with …" and Done, which lands on the dashboard with "last contact just now"; the same phone again from the dashboard's own Pair
                   screen ends there too; Unpair says what it did. Makes (and in the end removes) one pairing.
  roles_phone_landscape  the role screen on its side, then "This is the phone I carry" (emulators only): both halves with their placeholder
                   pictures and buttons fit, side by side and centred, and the phone's pairing screen says first what the other device must show; Back returns to the role screen.
  states           the four connection states of 3A.4: CONNECTED (a dot, no text), RECONNECTING (text and Try now, which reconnects),
                   the five-minute text, UNPAIRED (text and Pair, which opens the pairing screen), NOT_PAIRED (what the other device must
                   show first, the scan button, Back to the role screen), and the camera's reason before Android asks.
  home             the task-first home once a sign-in has worked (D94 item 4): the Tasks tab (the device line with its state and battery, Settings, New task pinned above the tab bar, the
                   board inline, no "All tasks" link) and the Device & Setup tab (Sign-ins as a count with marks, Preferences "8 on", Away from home; no More menu, no licences); the sign-in
                   cards and their account states, More agents with the opt-in notice, the device's health line.
  home_setup       home before any sign-in has worked (issue #118, R2-07): the device's name, one sign-in card, no New task, the board while
                   the device is not reached, only the Away row in Set up; then a sign-in that finishes turns home task first, and stays so on a
                   cold start (New task stays, "Can't check your tasks until Tablet answers."); a device whose Linux mode this phone is enrolled with is task first with no app sign-in
                   (its agents sign in inside Linux mode) while LinuxMode.OFFERED is true, and the sign-in setup while it is false (the case since 20 November 2026).
  signed_in        R6-55 to R6-59 (owner, 20 November 2026): home says the count (no shield grid, nothing about agents never tried), an agent that is
                   signed in opens its own screen from the list (state "checked 37 minutes ago", Use this agent now, Check again, Sign in again) and the sign-in does not
                   start; Antigravity says it cannot be checked; Back goes to the list, then home.
  sign_out         D74 (owner, 23 November 2026): Sign out on the signed-in agent screen, its confirm sheet, Cancel, Signing out..., Not signed in; the second confirm when a task of that agent runs; a failed sign-out; Vibe's key line.
  home_offers      R4-18: on the Device & Setup tab (which carries the attention dot's words while Tasks is open): key expiry open first and amber with its four actions, the preferences offer
                   waiting with a dot and one line, then open after the snooze; the away offer open; two offers at once (one open, the other a dot and a line); the Preferences row opens the list.
  home_landscape   emulators only: phone landscape is one centred column at a fixed maximum width.
  settings         Settings: Licences first (with the owner's sentence; opens the list), "Bring in an earlier conversation" (always there; opens the Import screen), About with the version, Refresh, "Change what this phone is for" with a confirmation.
  linux_check      NOT for the tablet (emulators and lab clients): New task against a made-up Linux-mode agentd (D64): the Linux choice with its one label and the "i", the "What is Linux mode?" modal
                   (its text, the Wikipedia links, a link opens the browser), a Check button per agent and nothing asked of the device until one is tapped, Signed in /
                   Not signed in / "Couldn't check just now", the "i" on the Import screen too. Makes (and in the end removes) one pairing. While Linux mode is not offered
                   (LinuxMode.OFFERED false, since 20 November 2026) it checks the opposite: none of that is on any screen and nothing is asked of agentd.
  health           battery low, unplugged, and Always on off, from the host's reply.
  signin_codex     the guide first (R2-12: the steps and their picture; no "I'm ready" yet), then the device code big on screen with
                   its copy button (R2-14), "I'm ready" (R2-13) and, after it, "come back to this app" (R2-15); Cancel names where it goes (R2-19).
  signin_codex_done  the same until the device says done: "Signed in.", then "Use this agent now" and "Sign in to another" (R2-16); the card flips.
  signin_use_now   "Use this agent now" leaves for an empty conversation with that agent.
  signin_claude    paste code: "Copied the code? Tap here (Paste)" with the picture of the page's Copy button (R2-17); an empty clipboard is said
                   so (where the shell can empty it); a pasted sentinel reaches "Signed in." and is never shown. UNSUPPORTED if the sentinel
                   cannot be put on the clipboard.
  signin_omp       Oh My Pi is paused (D65): it has no sign-in card, even under the more agents.
  signin_pi        Pi (ChatGPT) is a paste-the-address flow too, naming http://127.0.0.1:1455 (R2-20).
  signin_vibe      a link only: the steps say nothing is pasted back.
  signin_slow_start  nothing shows: "still waiting" after about 25 s (R2-18), then the device's sentence, Start again and the way back.
  signin_stale     a sign-in left open holds the device: "The Pi sign-in is still running on Tablet." (6b), Stop it and start this one, then this sign-in starts (R3-02).
  signin_busy      the device is busy with a task.
  signin_timeout   timed out: Start again.
  signin_failure   failed: the sentence and Start again.
  signin_lost      the device forgot the sign-in (404).
  task             PhoneActivity's New task button (the scripted device holds no conversations, so New task offers "Give one task"), the task screen (the agents with their sign-in marks, an empty prompt is refused), Send,
                   then "done" with the whole log, Save files and New task (the job ends by itself about eleven seconds after it starts, so "working" is checked by task_cancel). The files
                   picker is not driven: it is Android's own.
  task_cancel      a task that runs until it is cancelled: "working", Cancel and the log tail, then Cancel, then "stopped".
  task_fail        the device could not run the task.
  task_away_warning  a running one-shot task that loses the device away from home (this phone's Tailscale on, set up) says "<Device> can't be reached away from home: open Tailscale on it" (D82); with this phone's own Tailscale off it does not.
  task_on_home     a one-shot task that is running shows on home under Working on it with no ACP list, opens its screen, and is cancelled there.
  task_lost        the device forgot the task (404): the restart sentence, no Save files, New task.
  away_card        D31: a task that ends well offers "Use it when you're out?" under its result; Show me opens the guide (one screen: what it is in four lines, the
                   two folds, the numbered steps; Back to home at the bottom), the card is gone and home's away row says "Not yet. Tap to finish the setup.".
  away_only_home   the same card, Only at home: the card goes and home's away row still offers the setup (R2-08: one line while not set up).
  away_test        the guide's test step on the scripted phone: mobile data and no Wi-Fi passes and ticks the test step (and only it); Wi-Fi on, no mobile data, no
                   Tailscale address and no answer each say what to check and tick nothing; with no answer the result names the broken side (this phone's
                   Tailscale: not installed, off, no tunnel; or the device: another tailnet, no answer).
  away_failure     the long-outage sentence: on the device's Wi-Fi the ordinary one with one conditional line pointing to the setup after 5
                   minutes; off it (mobile data only) the sentence that points to the setup after about 30 seconds; with no validated
                   internet on the phone the sentence that says so, instead. Set up and away with this phone's Tailscale on: "can't be
                   reached away from home: open Tailscale on it" (D82), plus the "was off" line when the device last said so; with this
                   phone's own Tailscale off the older sentence about this phone stays.
  pair_loopback    NOT in the default set: the real thing on one device, which is both the agent device and the phone. It reads the
                   short code the lab command opens (A4's own is closed when A4 is left), types it in the scan screen's six boxes with the
                   device's own loopback address, pairs with the real PhoneLink, checks the connection
                   dot, the account list and the device's battery line through the real listener and job server, unpairs from the
                   device's list, and sees the phone say "unpaired". Makes (and in the end removes) one pairing of the device with itself
                   and the Keystore key "pba-phone": run it on emulators, or on the tablet only with the owner's say.
  pair_code        NOT in the default set (emulators and lab clients; needs JDK 17 on the workstation): the phone types the short code (6 digits, D75) into
                   six boxes and the address of a workstation host (acp_emulator_host.py): the field asks for the number keypad, 5 digits send
                   nothing (Done says six are needed; Backspace takes one back), a wrong code is refused by the exchange and stores nothing
                   and Try again opens empty boxes and the keypad (nothing pasted is taken, D100), the right one pairs with its sixth digit (no button)
                   and ends on "Paired with" and Connected; with the keyboard up the boxes and the sentence under them are above it.
  scan_screen      (emulators only) the scan screen with the camera allowed: the viewfinder is at most half the screen's height, the six boxes
                   are under it and on the screen with no scrolling, and with the keyboard up the boxes, their label and the sentence under
                   them are above it.
  scan_no_paste    (emulators only) no Paste button on the scan screen; a paste of six digits or of a pba:// link into the boxes is refused with
                   the sentence that says why (D100); a digit typed alone is taken; nothing is paired.
  scan_screen_small  scan_screen on a 480 x 800 phone at 240 dpi (the screen's own size is restored).
  scan_screen_landscape  scan_screen on a phone on its side: the camera on the left, the boxes on the right.
  acp_chooser      NOT in the default set (emulators and lab clients; needs JDK 17 on the workstation): pairs with a workstation host (acp_emulator_host.py,
                   the fake ACP agent, nothing signed in for sure), New task lists the agents with no message box and no Start, a tap opens the
                   empty conversation (the hint, Send, the back arrow, Options); leaving it discards it, so the board ("All tasks") is empty.
  acp_use_now      NOT in the default set: the real "Use this agent now" button on a host where two agents would show the chooser: a Codex sign-in
                   (the host's scripted one) finishes, its tap opens Codex's empty conversation at once, with no chooser (R2-16).
  acp_direct       NOT in the default set: the same with one agent signed in and the others signed out: New task opens its conversation directly; a scripted turn shows
                   the tool block folded to one line with "Finished", a tappable link, the details on tap; the board lists the task.
  acp_attach       NOT in the default set (D76): the files picker behind "Attach a document" offers a text file and greys out a voice note (`.wav`, `.m4a`) that a tap cannot take.
  acp_screen       NOT in the default set (issue #125): a host whose fake agent has thinking levels and takes no photos: the level slider ("Effort: Medium"), "No photos"
                   and what a tap says, a path of the task's folder in the workspace's words with the real path one tap away, the "Finished" line at the end of
                   a turn, "Extra commands", and Options with "Free up <device>" and "Where this task works". The turn's token counts are not in the conversation
                   ("Last turn:" is absent); Options shows them under "Usage" (owner, 27 November 2026).
  acp_approvals    NOT in the default set (emulators and lab clients; owner, 27 November 2026): three turns that ask permission for a multi-line command; after Allow this once,
                   Allow until the task ends and Don't allow the conversation shows one folded line each ("Allowed once", "Allowed until the task ends", "Denied"), no
                   "You chose" and no command anywhere on the page (the tool's title is "bash", the command is its rawInput); a tap opens the command in place (the newest line, a command
                   taller than the screen, stays in view), a second tap folds it; Options shows the token counts under "Usage".
  acp_big_picture  NOT in the default set: a fake agent sends a small picture and a picture larger than the phone's JSON reply limit; both
                   show as pictures (the large one is fetched from the host once its card is on screen), and the last message and "Finished" still reach the phone.
  acp_thought_picture  NOT in the default set (review of #175): a picture the agent sends inside a thought is stored by the host like any large one; the folded thought shows no picture,
                   and opening it shows the thought's words and the picture (the open row used to show only the words).
  acp_continue     NOT in the default set (D79, 24 November 2026; needs JDK 17): a host whose fake agent plays Claude's adapter with `/remote-control` (FAKE_ACP_RC=ok): New task first explains what
                   Continue in the Claude app sends ("Keep it on" / "Turn it off"); the task then says it is shown in the Claude app; a turn typed in the app (the host's fake) closes the message box
                   with "The Claude app is working on this task..." and the phone gets the pen back when it ends; Turn off disconnects ("Not shown in the Claude app"), Turn on connects again.
  files_search_back  NOT in the default set (emulators and real devices; PR #177): on the Files screen with the search box focused and the keyboard open (`input text a`, mInputShown=true),
                   what one Back does (closes the keyboard and keeps the search?) and what a second does (clears the search, stays on Files?). Both outcomes are in the row's notes. A real
                   device on USB is paired through `adb reverse` of the listener and pairing ports; its own keyboard is used as it is.
  acp_files_open   NOT in the default set (emulators and lab clients; backlog §37 Builds 1 and 2, docs/PHONE_CLIENT.md 6.5A and 6.5B): a fake agent writes report.pdf, chart.png, data.xlsx, notes/报告 é.txt,
                   notes/deep/a.md, node_modules/x/index.js and .env and names chart.png and report.pdf in its message. "Changed this turn" under "Finished"; the Files
                   screen: "The agent pointed you to these", folders first with counts, the generated folder folded (and out of the search until shown), breadcrumbs into
                   notes and back, a search for 报告 with its parent folder, no .env; report.pdf opens in the app's PDF view; chart.png in the zoom viewer, whose Save
                   writes to Pictures/Sminarium and whose Share opens the system chooser; data.xlsx, with no app for it, shows the sheet with Save and Share.
  acp_html_open    NOT in the default set (emulators and lab clients; the outputs work's Build 3, docs/PHONE_CLIENT.md "HTML pages"): a fake agent writes report.html; a fake page drawer on the workstation
                   host answers GET .../preview. The page opens as ONE picture that scrolls in the zoom viewer (no parts, no arrows; Save, Share), under it "Page text" and, last, "Open in this phone's
                   browser", which asks first; Save writes report.png (the host's two pictures one under the other) to Pictures/Sminarium, Share opens the chooser, the text view shows the page's text. Then, one host answer at a time,
                   no browser, too slow, busy and a page it cannot draw each open the file as text with a plain note, and a page with no text says so; last "Open the page" hands it to
                   the phone's own browser. The drawing itself (BrowserHost) is browser_test.py phase P on a device, not here.
  acp_browser_live  NOT in the default set (emulators and lab clients; docs/BROWSER.md "Live view and taking the page over", 7 December 2026): New task shows the Browser chip on a workstation host
                   with a fake browser but no page. The panel waits for the first page and clears the picture when the page goes away. With the panel open the host is asked for a frame about
                   once a second (3 to 7 in 5 s, counted in ROOT/browser-calls.log), none after the panel is closed or while the app is in the background. The frames come back when the app
                   is in front again.
  acp_browser_takeover  NOT in the default set (emulators and lab clients; same work): a tap on the picture before "Use the page" does nothing (the one-time hint, no input at the host); "Use the page" holds the page
                   (hold logged, "You have the page. The agent waits.", "Give it back" and the keys appear); a tap at the fake password field disables typing and Enter. In an ordinary field,
                   the fake logs the canary's length and then Enter, not the text; the canary isn't in any file under the host's folders or in logcat. A drag scrolls, and both "Give it back"
                   and closing the panel log a release, as does leaving the screen with the page held.
  acp_files_pictures  NOT in the default set (emulators and lab clients; owner's review of 27 November 2026): the Files screen's Pictures chip as a grid of previews grouped by folder (a label above each); png, jpg,
                   webp and gif open in the app's picture viewer, no other app; an SVG is drawn by the host and shown as a picture (no page text, no browser), Save and Share ask for the PNG or the
                   original and each lands with the right bytes; a long page is one picture that scrolls and Save writes it as one PNG, every pixel the host's four tiles one under the other.
  acp_last_task    NOT in the default set (issue #110): New task's line under each agent: "No tasks yet" on a fresh host; nothing within a minute of a task;
                   after a minute "Last task 1 min ago" under the agent that ran it, also for one whose conversation was deleted.
  acp_model_resting  NOT in the default set (D94): Free up -> Resting banner, change model & effort while Resting from Superpowers -> Change,
                   remember default model for new tasks, wake with updated model on next message, and verify new task starts on saved default.
  home_needs_you   NOT in the default set (R4-18): on a host with one agent signed in, "Nothing needs you." once the tasks were read; a task that asks for permission
                   then shows under Needs you directly below New task and that line goes.
  acp_import_entry  NOT in the default set (owner, 13 November 2026): on three fake hosts, the board's import line: a host with no earlier conversation (nothing shown), one with
                   three the scan found ("Found 3 earlier conversations on <device> · Bring them in", a tap opens the Import screen, Back returns), and an older host that lacks
                   GET /v1/acp/importable (nothing shown even though it holds three).
  report           NOT in the default set (emulators only; owner, 12 December 2026: in-app reports through a Google Form): Superpowers' Report and the one-shot task
                   screen's report entry open the sheet (the four reasons, the note, what is sent, Send disabled until a reason is picked); with airplane mode on and
                   Wi-Fi and mobile data off (checked: docs.google.com must not answer before Send is tapped), Send says in the sheet that the report was not sent,
                   keeps the note, works again, and offers the email draft. Never posts to the real form.
  away_unreachable  NOT in the default set, emulators and lab clients (owner's review of the Tailscale warning, 27 November 2026, D82): a workstation host as the tablet, its listener stopped, a silent address in
                   Tailscale's range, the phone "away" with its Tailscale on (`link=real away=away`). Home after 50 s in the background: no "Ready", "Last reached", the warning within 40 s; a
                   task opened while it is out of reach says it cannot load it, shows the warning and answers Refresh on screen; the Away screen dates its test and says "Right now".
                   Every sample of the screen is in the notes; the checks are made at the end.
  home_tabs_filter  NOT in the default set (emulators and lab clients; D94 item 4): on a host with two agents that each ran one task, the Tasks tab has its search box, the agent chips and the board's
                   groups; Device & Setup shows the Import shortcut and the Set-up rows, and Back from it is the Tasks tab, not the app; a search hides the other agent's task, its clear
                   button and Back each bring it back; an agent chip filters; a search with no match says "No matching tasks." and Clear filters restores everything; the full board
                   (AcpBoardActivity) filters the same way and its Back clears the search before it leaves; Back on the Tasks tab leaves the app.
"""
import argparse
import datetime
import hashlib
import json
import re
import os
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path
from xml.etree import ElementTree

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "android-lab-common"))
import results_ledger  # noqa: E402
import shot_trust  # noqa: E402
import runner_common  # noqa: E402

PACKAGE = "com.vokativ.phoneagent.authlab"
# The phone role's test copy for a lab device as the client (build.py --client-copy; owner, 13 December 2026, D104): own application id and storage, never
# signed in, so this runner may empty it at the start and uninstall it at the end. The fixture copy (…authlab.fixture) is never used here: on the OPPO it holds sign-ins.
CLIENT_PACKAGE = "com.vokativ.phoneagent.authlab.client"
OPPO_SERIAL = "OPPOSERIAL000001"  # the OPPO A15s (CPH2179, Android 11): the client of D102


def lab_clients():
    """The serials a client test copy may run on: the OPPO (OPPO_SERIAL in the environment replaces it, as in scripts/oppo)."""
    return (os.environ.get("OPPO_SERIAL") or OPPO_SERIAL,)


WORDING = HERE / "src" / "Wording.java"
# Texts of AcpWording that the scripted scenarios tap (load_wording reads Wording.java only).
ONE_SHOT_BUTTON = "Give one task"  # shown only where the device holds no conversations (issue #118, R2-24): the scripted device has no ACP list
OPEN_BOARD = "All tasks"
CONTINUE_TITLE = "Continue in the Claude app?"  # AcpWording.CONTINUE_TITLE
CONTINUE_CONNECTED = "Shown in the Claude app (Code tab)"  # AcpWording.CONTINUE_CONNECTED
CONTINUE_WATCHING = "The Claude app is working on this task. You can watch here, or press Stop."  # AcpWording.CONTINUE_WATCHING
CONTINUE_WATCHING_HINT = "The Claude app has this task right now"  # AcpWording.CONTINUE_WATCHING_HINT
IMPORT_BUTTON = "Bring in an earlier conversation"  # AcpWording.IMPORT_BUTTON: the Settings entry (always) and the Import screen's title
IMPORT_EXPLAIN_START = "These are past conversations your agents already have on "  # the Import screen's first sentence (AcpWording.importExplain; the device's name follows, R6-45)
IMPORT_FOUND = "Found 3 earlier conversations on "  # the board's line for three (AcpWording.importFound); the device's name and " · Bring them in" follow
# Texts of AcpWording the conversation scenarios look for (issue #118: New task opens an empty conversation).
WHICH_AGENT = "Pick an agent for this task"
STEP_2 = "Step 2 of 4"  # Wording.stepOf(2): the host first run's screen-lock step
NEW_TASK_HINT = "Describe the task in your own words"
CHECKING_AGENTS = "Checking which agents "
BOARD_EMPTY = "No tasks yet. Tap New task to start one."
BOARD_SEARCH_HINT = "Search tasks"  # AcpWording.BOARD_SEARCH_HINT without its closing ellipsis: the board's search box (its hint and its description)
BOARD_SEARCH_CLEAR = "Clear search"  # AcpWording.BOARD_SEARCH_CLEAR: the description of the search box's clear button
BOARD_NO_MATCH = "No matching tasks."  # AcpWording.BOARD_NO_MATCH: a search or an agent chip that matches no task
BOARD_CLEAR_FILTERS = "Clear filters"  # AcpWording.BOARD_CLEAR_FILTERS: the button under that line
OPTIONS = "Superpowers"
OPTIONS_CLOSE = "Close Superpowers"  # AcpWording.SUPERPOWERS_CLOSE: the description of the sheet's close button
SHEET_SPAN = (0.20, 0.80)  # the heights a swipe inside a bottom sheet runs between, as fractions of the sheet's scroll container: a touch above the sheet lands on the dimmed screen and closes it, one below its visible bottom lands in the pinned footer
SHEET_FALLBACK_SPAN = (0.70, 0.90)  # the same, as fractions of the display, when the dump shows no scroll container
FINISHED = "Finished"
TEST_AGENT = "Test agent"
ONE_SHOT_TITLE = "One task (no conversation)"  # the home row of a kept one-shot task, which shows whatever the ACP list did
ACP_WORDING = HERE / "src" / "AcpWording.java"  # the report sheet's words (scenario report)
REPORT_REASONS = ("Offensive or harmful output", "Sexual content", "Illegal or dangerous content", "A bug or other feedback")  # ReportForm.REASONS, the form's options
AcpWording_BACK = "Back"
AcpWording_IMPORT_SHOW = "Show its conversations"  # AcpWording.IMPORT_SHOW: the Import screen's button, drawn once its list of agents has loaded
# Texts of AcpWording and Wording for the Linux-mode screens (D64, 13 November 2026): the one label constant, the "i" and its modal, the check.
LINUX_LABEL = "Linux mode on your home device"  # AcpWording.BACKEND_LINUX
WHERE_RUN = "Where should it run?"  # AcpWording.WHERE_TITLE: New task's and the Import screen's choice of backend, shown only while LinuxMode.OFFERED
LINUX_INFO_DESCRIPTION = "What is Linux mode?"  # the "i" button's description and the modal's title
LINUX_INFO_HARNESSES = "Most people never need it, but it offers easier automatic upgrades of the harnesses"
CHECK_FAILED_WORDS = "Couldn't check just now"
CHECK_PREFIX = "Check the sign-in of "  # Wording.checkDescription: each Check button is named for its agent
BRAND_DISCLAIMER_FRAGMENT = "is not made by, or connected to, these companies"
CODEX_OPEN = "Open Codex with ChatGPT from OpenAI"  # the tile of a signed-in agent (R6-57): it opens the agent's own screen
CLEAR_TASK = "0x10008000"  # NEW_TASK | CLEAR_TASK
SENTINEL = "sentinelpaste4f1a9c"  # one word: put_on_clipboard selects it with a long press
POLL_S = 1.0


# ---- Wording, read from the one file -----------------------------------------------------------------------------------------------

def load_wording(path=WORDING):
    """{NAME: text} of every `static final String NAME = "..." + "...";` in Wording.java. The methods with arguments are not here: the
    scenarios look for the fixed part of those texts."""
    source = path.read_text(encoding="utf-8")
    words = {}
    for name, expression in re.findall(r"static final String (\w+) =\s*((?:\"(?:[^\"\\]|\\.)*\"\s*\+?\s*)+);", source):
        words[name] = "".join(json.loads(part) for part in re.findall(r"\"(?:[^\"\\]|\\.)*\"", expression)).replace("**", "")  # the screen shows Marked's words, not its marks
    return words


HOST_WORDING = HERE / "src" / "HostWording.java"
AWAY_WORDING = HERE / "src" / "AwayWording.java"


def away_words():
    """AwayWording.java's constants (Away from home, both devices): the guide, the home row's question and states."""
    return load_wording(AWAY_WORDING)


def load_all_wording():
    """Wording.java's words, and HostWording.java's (the spare device's dashboard, Pair and Settings screens) under the prefix HOST_: w["HOST_SETTINGS"]."""
    words = load_wording()
    words.update({"HOST_" + name: text for name, text in load_wording(HOST_WORDING).items()})
    return words


LINUX_MODE = HERE / "src" / "LinuxMode.java"


def linux_offered():
    """LinuxMode.OFFERED, read from the one file (owner, 20 November 2026, #140 R6-41, #141 R7-09: Linux mode is not offered to users for now). While it is
    false no screen of the phone sees the Linux backend (no choice of where to run, no label, no Check button), whatever the device reports."""
    found = re.search(r"static final boolean OFFERED = (true|false);", LINUX_MODE.read_text(encoding="utf-8"))
    if not found:
        raise RuntimeError("LinuxMode.OFFERED not found in " + str(LINUX_MODE))
    return found.group(1) == "true"


# ---- uiautomator dumps ---------------------------------------------------------------------------------------------------------------

def parse_dump(dump):
    """The nodes of a `uiautomator dump` as dicts {text, desc, bounds, clickable, scrollable}; [] if the dump is not one."""
    start, end = dump.find("<hierarchy"), dump.rfind("</hierarchy>")
    if start < 0 or end < 0:
        return []
    try:
        root = ElementTree.fromstring(dump[start:end + len("</hierarchy>")])
    except ElementTree.ParseError:
        return []
    nodes = []
    for node in root.iter("node"):
        bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds") or "")
        if not bounds:
            continue
        left, top, right, bottom = map(int, bounds.groups())
        nodes.append({"text": node.get("text") or "", "desc": node.get("content-desc") or "", "clickable": node.get("clickable") == "true",
                      "bounds": (left, top, right, bottom), "center": ((left + right) // 2, (top + bottom) // 2),
                      "editable": "EditText" in (node.get("class") or ""),  # a box's value may be a typed code: never saved or printed
                      "cls": node.get("class") or "",
                      "scrollable": node.get("scrollable") == "true",
                      "enabled": node.get("enabled") != "false"})
    return nodes


def find(nodes, text, field="text"):
    """The first node whose `field` equals `text`, else the first that contains it, else None. A button wins over a label of the same words.
    For `text`, a node with no text of its own is matched by its description: the sign-in tiles (R4-03) are buttons named that way."""
    def value(n):
        return n[field] or (n["desc"] if field == "text" else "")
    for exact in (True, False):
        matches = [n for n in nodes if value(n) and ((value(n) == text) if exact else (text in value(n)))]
        if matches:
            return next((n for n in matches if n["clickable"]), matches[0])
    return None


OFFER_TEXT = re.compile(r"pba://pair/1\?\S*")
SHORT_CODE = re.compile(r"[0-9](?: ?[0-9]){5,}")  # redaction: any run of 6 or more digits (single spaces allowed), so a live code shown, typed alone or typed next to other digits is withheld (section 3.1)
SHOWN_CODE = re.compile(r"[0-9]{3} [0-9]{3}")  # reading and judging the host's display only, with fullmatch: ShortCode.display, two groups of three


def redact_offers(text):
    """A pairing offer is a live one-time credential while it is open: every diagnostic keeps only its scheme (review of #147, 21 November 2026);
    the short code under the QR is one too."""
    return SHORT_CODE.sub("<code>", OFFER_TEXT.sub("pba://pair/1?<redacted>", text)) if isinstance(text, str) else text


def texts(nodes, limit=14):
    """The first non-empty texts on a screen, to say what was there when a check failed. A box's value is never among them: it may be a live
    pairing code in any format (critical fix check of #162 at b908de0)."""
    return [n["text"] or n["desc"] for n in nodes if (n["text"] or n["desc"]) and not n.get("editable")][:limit]


# ---- the device ----------------------------------------------------------------------------------------------------------------------

class Device:
    admitted = False  # admission() found the app empty and its data directories writable to the run: only then may clear_app remove what the run left
    owned_pin = None  # the device pin of the workstation host this run paired the app with (pair_with_host): clear_app removes state only while the app's pairing names it
    last_dump = ""  # what the last `uiautomator dump` printed, to tell a screen that could not be read from one that lacks a text
    lab = False  # lab_admission admitted this physical device with the client test copy: the run may change and restore its settings and empties the copy (D104)
    saved_settings = None  # [(namespace, key, value or None)] read by save_settings before the run changed any of them

    def __init__(self, serial, package=PACKAGE):
        self.serial, self.package = serial, package
        self.sleep = time.sleep
        self._size = None
        self._screen = None  # (width, height) as the last dump saw it

    def adb(self, *args, timeout=60):
        """(exit code, output); -1 and nothing on a timeout. Standard error is part of the output (`cmd` says "No shell command
        implementation." there, with exit code 0). stdin is closed so adb cannot eat the caller's."""
        try:
            done = subprocess.run(["adb", "-s", self.serial, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                                  timeout=timeout, stdin=subprocess.DEVNULL, encoding="utf-8")
            return done.returncode, done.stdout.replace("\r", "")
        except subprocess.TimeoutExpired:
            return -1, ""

    def shell(self, command, timeout=60):
        return self.adb("shell", command, timeout=timeout)[1]

    def read_screen(self):
        """One `uiautomator dump`: the nodes, [] when it gave no dump (it prints "null root node returned by UiTestAutomationBridge" while a window changes, and a screen that
        keeps updating can run it into its 30 s limit)."""
        self.last_dump = self.adb("exec-out", "uiautomator", "dump", "/dev/tty", timeout=30)[1]
        return parse_dump(self.last_dump)

    def dump(self):
        nodes = self.read_screen()
        for _ in range(2):  # a dump that failed says nothing about the screen (task_on_home on Android 10 ended on "on screen:" and nothing): ask again before a check fails on it
            if nodes:
                break
            self.sleep(1.0)
            nodes = self.read_screen()
        # Android's "Android App Compatibility" dialog (a debuggable app that is not 16 KB page-size compatible) covers the screen
        # each time the app opens. Only this dialog is ever dismissed, and only with OK ("Don't Show Again" is a lasting choice).
        if any(n["text"].lower() == "android app compatibility" for n in nodes):  # the Pixel 7 writes "Android app compatibility"
            ok = next((n for n in nodes if n["text"] == "OK" and n["clickable"]), None)
            if ok:
                self.tap_at(*ok["center"])
                self.sleep(0.8)
                nodes = self.read_screen()
        if nodes:
            self._screen = (max(n["bounds"][2] for n in nodes), max(n["bounds"][3] for n in nodes))
        return nodes

    def size(self):
        """(width, height) of the screen as it is turned now: the extent of the last dump (its root spans the display, so a swipe stays
        on screen in landscape too), else `wm size`, the natural size."""
        if self._screen:
            return self._screen
        if self._size is None:
            found = re.search(r"(\d+)x(\d+)", self.shell("wm size"))
            self._size = (int(found.group(1)), int(found.group(2))) if found else (1080, 1920)
        return self._size

    def tap_at(self, x, y):
        self.shell(f"input tap {x} {y}")


    def hide_keyboard(self):
        """Closes the on-screen keyboard if it is open (a swipe over it would type letters, and it covers the buttons below the box)."""
        if input_shown(self) is True:
            self.shell("input keyevent KEYCODE_BACK")
            self.sleep(0.8)

    def swipe(self, up, span=None, box=None):
        """A swipe between two heights of the screen (fractions, top then bottom; the page by default): up moves the finger from the bottom one to the top one.
        `box` (left, top, right, bottom): the fractions are of that area instead, and the swipe runs down its middle."""
        width, height = self.size()
        span = span or (0.30, 0.75)
        a, b = (span[1], span[0]) if up else (span[0], span[1])
        if box:
            left, top, right, bottom = box
            self.shell(f"input swipe {(left + right) // 2} {top + int((bottom - top) * a)} {(left + right) // 2} {top + int((bottom - top) * b)} 250")
            return
        self.shell(f"input swipe {width // 2} {int(height * a)} {width // 2} {int(height * b)} 250")

    def wake(self):
        self.shell("input keyevent KEYCODE_WAKEUP")

    def throwaway(self):
        """True where a scenario may lock the rotation and reset the app's own state: an emulator, or a lab client with the client test copy (the run restores what it changed)."""
        return self.lab or self.is_emulator()

    def is_emulator(self):
        # ro.boot.qemu from Android 11 on; the Android 10 images set only ro.kernel.qemu (22 November 2026)
        return self.serial.startswith("emulator-") and "1" in (self.shell("getprop ro.boot.qemu").strip(), self.shell("getprop ro.kernel.qemu").strip())

    def launch(self, activity, **extras):
        if extras.pop("fresh", False):
            self.shell(f"am start -W -f {CLEAR_TASK} -n {self.component('AuthLabActivity')} --es action reset_first_run", timeout=60)
        command = f"am start -W -f {CLEAR_TASK} -n {self.component(activity)}"
        for key, value in extras.items():
            command += f" --es {key} {value}" if not isinstance(value, bool) else f" --ez {key} {str(value).lower()}"
        for attempt in range(3):
            out = self.shell(command, timeout=60)
            if "Error" in out or "Exception" in out:
                raise RuntimeError("am start failed: " + out.strip()[:200])
            if not extras or self.started_with_extras(activity):
                return
        raise RuntimeError(f"{activity} kept losing its lab extras to another start of the app")

    def component(self, activity):
        """`am start -n` for one of the app's activities. The classes keep the app's own package (PACKAGE) under any application id (the fixture and the client
        test copy, build.py --fixture and --client-copy), so the short `<id>/.Class` form, which Android expands with the application id, names no class there."""
        return f"{self.package}/{PACKAGE}.{activity}"

    def started_with_extras(self, activity, settle=1.0):
        """True if the resumed screen is `activity` started with extras. Right after `adb install -r` (Android 16 and 17 emulator images),
        the system restarts the app's last task with a clear-task start that has no extras, a few tens of milliseconds after the install
        ends; when it lands after ours it replaces our screen, and a PhoneActivity started without link=scripted drops the scripted link
        and shows the real, unpaired one (the "pairing screen instead of home" of the first scenario after an install, 21 November 2026:
        logcat shows `START ... cmp=.../.PhoneActivity` from com.android.systemui right next to the shell's). So the launch waits a moment
        and reads the resumed activity's own intent; the caller starts it again if a start of the same screen without extras won. False only then."""
        self.sleep(settle)
        lines = self.shell("dumpsys activity activities", timeout=30).splitlines()
        top = next((line for line in lines if "topResumedActivity=" in line), None)
        if top is None or f".{activity}" not in top:  # "<id>/.Class", or "<id>/<PACKAGE>.Class" under another application id
            return True  # nothing to read, or the screen moved on by itself (a redirect): only a start of the same screen without extras is retried
        record = top.split("ActivityRecord{", 1)[1].split()[0]
        for at, line in enumerate(lines):
            if "Hist" in line and f"ActivityRecord{{{record} " in line:
                intent = next((follow for follow in lines[at + 1:at + 8] if "Intent {" in follow), None)
                return intent is None or "(has extras)" in intent
        return True

    def top_activity(self):
        """The resumed activity on top ("package/.Class"): `topResumedActivity` from Android 13, `mResumedActivity` / `ResumedActivity` before (API 29 to 32); "" when dumpsys names none."""
        out = self.shell("dumpsys activity activities | grep -m1 -E 'topResumedActivity|mResumedActivity|ResumedActivity:'")
        found = re.search(r"\{[^ ]+ [^ ]+ ([^ }]+)", out)
        return found.group(1) if found else ""

    @staticmethod
    def _worked(code, out):
        """`cmd <service>` answers "No shell command implementation." with exit code 0 when the service has no such command."""
        return code == 0 and not any(word in out for word in ("rror", "nknown", "xception", "No shell command"))

    def sdk(self):
        """The device's API level (ro.build.version.sdk), read once."""
        if getattr(self, "_sdk", None) is None:
            self._sdk = int(self.shell("getprop ro.build.version.sdk").strip() or 0)
        return self._sdk

    def type_exact(self, text, settle=None):
        """`input text '<text>'`, typed as given. On emulator images Gboard autocorrects or adds keys to what adb types even into a
        box that is not on screen (`acp` became `ACP`, `p` became `please`, 22 November 2026; on API 37 under load "to to to" for "env" and a stray "r"
        before "@fake", 25 November 2026), so there the text is typed with every input
        method disabled (the focused box then takes the keys itself) and the enabled list and the default are put back afterwards."""
        if not self.is_emulator():
            self.shell(f"input text '{text}'")
            if settle:
                settle()
            return
        self.hide_keyboard()  # closed first: once the input methods are off, a stale "shown" would make hide_keyboard press Back on the screen
        enabled = [line.strip() for line in self.shell("ime list -s").splitlines() if line.strip()]
        default = self.shell("settings get secure default_input_method").strip()
        for ime in enabled:
            self.shell(f"ime disable {ime}")
        try:
            self.sleep(0.8)
            self.shell(f"input text '{text}'")
            if settle:
                settle()  # `input text` returns before a loaded emulator has delivered every key: the input methods stay off until they are in
            else:
                self.sleep(0.8)
        finally:
            for ime in enabled:
                self.shell(f"ime enable {ime}")
            if default and default != "null":
                self.shell(f"ime set {default}")

    def rotate(self, how):
        """`wm user-rotation <how>` ("lock 1", "lock 0", "free"). Android 10 has no `wm user-rotation` (22 November 2026): there the same
        is done with the two settings it reads, accelerometer_rotation (0 = locked) and user_rotation."""
        out = self.shell(f"wm user-rotation {how}")
        if "Unknown command" not in out:
            return
        if how == "free":
            self.shell("settings put system accelerometer_rotation 1")
        else:
            self.shell(f"settings put system accelerometer_rotation 0; settings put system user_rotation {how.split()[1]}")

    def set_clipboard(self, text):
        """True if the shell could put `text` on the clipboard (`cmd clipboard set-text`, a newer Android than API 34's)."""
        return self._worked(*self.adb("shell", "cmd", "clipboard", "set-text", shlex.quote(text), timeout=15))  # quoted: adb joins its words into one device shell line

    def clear_clipboard(self):
        """True if the shell emptied the clipboard (`cmd clipboard clear`)."""
        return self._worked(*self.adb("shell", "cmd", "clipboard", "clear", timeout=15))


class Check(Exception):
    """A check that did not hold; carries the screen's first texts."""


class Run:
    """One scenario: checks made through it are recorded; the first failed check ends the scenario."""
    scenario = None  # the scenario's name (run_scenario sets it): pair_with_host serves a real device only to REAL_DEVICE_SCENARIOS

    def __init__(self, dev, words, wait=12.0):
        self.dev, self.w, self.wait = dev, words, wait
        self.checks, self.nodes, self.notes = [], [], []
        self.readable_reads = self.empty_reads = 0  # every dump this run made, readable or empty (fail_on_screen and nowhere need all of them, not the last)

    def record(self, name, ok, detail=""):
        detail = redact_offers(detail)  # the Pair screen shows the live offer as text (D71): it must never reach a results file
        self.checks.append({"check": redact_offers(name), "ok": bool(ok), **({"detail": detail} if detail else {})})
        if not ok:
            raise Check(name)

    def note(self, text):
        """Something this run could not exercise, kept in the row; not a failure."""
        self.notes.append(text)

    def put_on_clipboard(self, text):
        """Puts `text` on the clipboard: by the shell where Android allows it, else by typing it into the scan screen's address field (the one
        field there that takes any text; the code boxes take digits only) and copying it from there (a long press selects it, then copy; `text`
        must be one word). False if neither works (the field is not reachable, e.g. a camera permission dialog)."""
        if self.dev.set_clipboard(text):
            return True
        phone(self, state="not_paired")
        if not find(self.dev.dump(), self.w["SCAN_OR_TYPE"]):
            return False
        self.tap(self.w["SCAN_OR_TYPE"])
        self.dev.sleep(2)
        if self.seen(self.w["NOT_NOW"], scroll=False):  # a fresh install: the camera explanation covers the screen first
            self.tap(self.w["NOT_NOW"])
        if not self.seen(self.w["TYPE_ADDRESS"]):
            return False
        self.tap(self.w["TYPE_ADDRESS"])
        box = self.seen(self.w["ADDRESS_HINT"])
        if not box:
            return False
        self.dev.tap_at(*box["center"])
        self.dev.sleep(0.5)
        self.dev.type_exact(text)
        typed = self.seen(text)
        if not typed:
            return False
        # `input keycombination CTRL_LEFT A` types a plain "a" on Android 12 and Android 10 has no keycombination (22 November 2026): a long
        # press selects the word instead (the text is one word, no separators), and KEYCODE_COPY copies the selection.
        left, top, right, bottom = typed["bounds"]
        x, y = left + min(60, (right - left) // 2), (top + bottom) // 2
        self.dev.shell(f"input swipe {x} {y} {x} {y} 1200")
        self.dev.sleep(1)
        self.dev.shell("input keyevent KEYCODE_COPY")
        self.dev.sleep(0.5)
        # The proof that the clipboard holds it, not only the box: empty the box and paste it back.
        self.dev.shell("input keyevent KEYCODE_MOVE_END " + " ".join(["KEYCODE_DEL"] * (len(text) + 2)))
        self.dev.shell("input keyevent KEYCODE_PASTE")
        self.dev.sleep(1)
        found = self.seen(text) is not None
        self.dev.hide_keyboard()
        return found

    def look(self):
        self.nodes = self.dev.dump()
        if self.nodes:
            self.readable_reads += 1
        else:
            self.empty_reads += 1
        return self.nodes

    def sheet_scroller(self):
        """The bounds of the scroll container of the bottom sheet in the last dump: the smallest vertical scroll container on screen (the sheet's body is capped well
        below the page behind it, which scrolls too); None if the dump shows none."""
        found = [n["bounds"] for n in self.nodes if n.get("scrollable") and "Horizontal" not in n["cls"]]
        return min(found, key=lambda b: (b[2] - b[0]) * (b[3] - b[1])) if found else None

    def seen(self, text, field="text", scroll=True, sheet=False):
        """The node with `text` now or after scrolling down the page; the page is scrolled back to the top first. `sheet`: a bottom sheet is open, so every touch, the
        first above all, must stay inside it (one on the dimmed screen above it closes the sheet, one in its pinned footer taps a button): the swipes run between
        SHEET_SPAN of its scroll container as seen in the last dump, or SHEET_FALLBACK_SPAN of the display if the dump shows none."""
        def swipe(up):
            if not sheet:
                self.dev.swipe(up=up)
                return
            box = self.sheet_scroller()
            if box:
                self.dev.swipe(up=up, span=SHEET_SPAN, box=box)
            else:
                self.dev.swipe(up=up, span=SHEET_FALLBACK_SPAN)
        if find(self.look(), text, field):
            return find(self.nodes, text, field)
        if not scroll:
            return None
        for _ in range(5):
            swipe(False)
        for _ in range(8):
            if find(self.look(), text, field):
                return find(self.nodes, text, field)
            swipe(True)
            self.dev.sleep(0.3)
        return None

    def fail_on_screen(self, name, ticking, read_before):
        """A check that did not hold, with the screen's texts. One case is no result about the app: Android 10's and 12's uiautomator ends every dump of a screen that keeps
        updating with "could not get idle state" (the task screen's "N s so far" ticks each second; 11 s each, 20 of 20 on the API 29 emulator, 23 November 2026). Only a
        check its scenario declares as one on that screen (`ticking`), on an emulator below API 33, where not one read during the check worked, is UNSUPPORTED; anything
        else fails (review of #156: an unexpected unreadable screen must never turn a scenario green)."""
        if (ticking and not read_before and not self.nodes and "could not get idle state" in self.dev.last_dump
                and self.dev.is_emulator() and 0 < self.dev.sdk() < 33):  # an unknown SDK (0) is no old image
            self.record("the screen can be read (uiautomator: could not get idle state)", False, "UNSUPPORTED")
        self.record(name, False, "on screen: " + " | ".join(texts(self.nodes)))

    def expect(self, text, field="text", timeout=None, ticking=False):
        """Waits for `text` to be on screen (scrolling to find it); a check that records it. `ticking`: the screen keeps updating (see fail_on_screen)."""
        deadline = time.monotonic() + (self.wait if timeout is None else timeout)
        attempt, readable = 0, self.readable_reads
        while True:
            node = self.seen(text, field, scroll=attempt % 4 == 1)  # a sweep of the page only now and then: it takes seconds
            if node:
                self.record(f"shows {text[:70]!r}", True)
                return node
            if time.monotonic() >= deadline:
                self.fail_on_screen(f"shows {text[:70]!r}", ticking, self.readable_reads > readable)  # every viewport read during the check counts
            attempt += 1
            self.dev.sleep(POLL_S)

    def expect_row(self, title, timeout=None):
        """Waits for a node that holds `title` and is not an input box: the task's row (its description names the title), never the search box that was typed the same words."""
        deadline = time.monotonic() + (self.wait if timeout is None else timeout)
        while True:
            self.look()
            node = next((n for n in self.nodes if not n["editable"] and (title in n["text"] or title in n["desc"])), None)
            if node:
                self.record(f"shows a row for {title[:70]!r}", True)
                return node
            if time.monotonic() >= deadline:
                self.record(f"shows a row for {title[:70]!r}", False, "on screen: " + " | ".join(texts(self.nodes)))
            self.dev.sleep(POLL_S)

    def expect_any(self, *options, timeout=None):
        deadline = time.monotonic() + (self.wait if timeout is None else timeout)
        attempt = 0
        while True:
            for option in options:
                if self.seen(option, scroll=attempt % 4 == 1):
                    self.record(f"shows {option[:70]!r}", True)
                    return option
            if time.monotonic() >= deadline:
                self.record("shows one of " + " / ".join(o[:40] for o in options), False, "on screen: " + " | ".join(texts(self.nodes)))
            attempt += 1
            self.dev.sleep(POLL_S)

    def nowhere(self, text, field="text"):
        """A check that `text` is on no part of the page: swept from its top, and every viewport must have been read (an empty dump proves nothing, so it fails)."""
        before = self.empty_reads
        node = self.seen(text, field)
        self.record(f"does not show {text[:70]!r} anywhere on the page", node is None and self.empty_reads == before and bool(self.nodes),
                    "on screen: " + " | ".join(texts(self.nodes)))

    def absent(self, text, field="text"):
        self.look()
        self.record(f"does not show {text[:70]!r}", find(self.nodes, text, field) is None,
                    "on screen: " + " | ".join(texts(self.nodes)))

    def buttons(self, text):
        """The clickable nodes with exactly `text`. A label with the same words as a button (a heading, say) is not clickable, so a check on
        the button must look at clickable nodes only."""
        return [n for n in self.nodes if n["text"] == text and n["clickable"]]

    def expect_button(self, text):
        self.seen(text)  # scrolls to it when it is below the fold (a phone on its side)
        self.record(f"shows a button {text[:70]!r}", self.buttons(text), "on screen: " + " | ".join(texts(self.nodes)))

    def absent_button(self, text):
        self.look()
        self.record(f"shows no button {text[:70]!r}", not self.buttons(text), "on screen: " + " | ".join(texts(self.nodes)))

    def tap(self, text):
        node = self.expect(text)
        for _ in range(4):  # a node below the fold is in the dump with empty bounds, [0,0][0,0] (the OPPO's 720 x 1456 app area, 13 December 2026: "Show me"): a tap there hits the corner
            left, top, right, bottom = node["bounds"]
            if right > left and bottom > top:
                break
            self.dev.swipe(up=True, span=(0.35, 0.65))
            node = self.expect(text)
        self.dev.tap_at(*node["center"])
        self.dev.sleep(0.8)
        self.checks[-1]["check"] = f"taps {text[:70]!r}"


# ---- the scenarios -------------------------------------------------------------------------------------------------------------------

def phone(run, state="connected", login="ok", host="ok", job=None, away=None, accounts=None, keep_sign_ins=False, seed=None):
    extras = {"state": state, "login": login, "host": host}
    if job:
        extras["job"] = job
    if away:
        extras["away"] = away
    if seed:
        extras["seed"] = seed  # offers and reminders home shows at once: prefs_offer, away_offer, away_works, key_due
    if accounts:
        extras["accounts"] = accounts
    if keep_sign_ins:
        extras["keep_sign_ins"] = True  # the sign-ins this app remembers per device are not forgotten for this launch
    run.dev.launch("PhoneActivity", link="scripted", **extras)


def first_run_to_pairing(run, timeout=40):
    """From the first screen to the pairing code: the role, Always on (its switch is left alone), the screen lock (declined unless one is
    set), the app step. Returns when the code's text is on screen."""
    w = run.w
    run.tap(w["ROLE_DEVICE"])
    pass_always_on(run)
    # Step 1's Continue is still on screen for a moment after its tap: the choice is made only once step 2 is drawn, else a second Continue
    # lands on step 1 and the run is a step behind (back_walk API 31, row_host_pair_first_run, 23 November 2026).
    run.expect(STEP_2)
    run.tap(w["CONTINUE"] if run.seen(w["CONTINUE"], scroll=False) else w["LOCK_DECLINE"])
    run.tap(w["APP_DONE"])
    return show_code_text(run, timeout)


def code_field(run, timeout=None):
    """The six boxes' input field of the scan screen. It is found by its description, which says only how many digits are in ("6-digit code,
    3 of 6 entered"): the boxes are drawn and the field's text is masked, so no dump holds a digit of a live code."""
    return run.expect(run.w["CODE_FIELD"], field="desc", timeout=timeout)


def digits_in(run):
    """How many digits the six boxes hold now (0 to 6), None when the scan screen's field is not on the screen."""
    node = next((n for n in run.look() if n["desc"].startswith(run.w["CODE_FIELD"])), None)
    found = re.search(r"(\d) of 6 entered", node["desc"]) if node else None
    return int(found.group(1)) if found else None


def expect_digits(run, count, timeout=15):
    """Waits until the six boxes hold `count` digits (`input text` returns before a loaded emulator has delivered every key), then records it."""
    deadline = time.monotonic() + timeout
    while True:
        now = digits_in(run)
        if now == count:
            run.record(f"the boxes hold {count} of 6 digits", True)
            return
        if time.monotonic() >= deadline:
            run.record(f"the boxes hold {count} of 6 digits", False, f"they hold {now}")
        run.dev.sleep(0.5)


def type_digits(run, digits):
    """Types `digits` (never a live code: those go through type_secret) into the focused field with the keyboard left as it is. `type_exact` turns the input
    methods off on an emulator, and the keyboard goes down with them: a check that the keyboard covers nothing needs it up."""
    run.dev.shell(f"input text {digits}")


def pass_always_on(run):
    """Step 1 of the host's first run: Continue on the intro screen, then Continue again on the screen with the switch (the switch is left alone)."""
    run.tap(run.w["CONTINUE"])
    run.expect(run.w["ALWAYS_ON_SWITCH_TITLE"])  # waited for: the intro's own Continue is still found for a moment after its tap
    run.tap(run.w["CONTINUE"])


def show_code_text(run, timeout=40, different_from=None):
    """The short code of A4 (docs/PHONE_CLIENT.md section 3.1), shown under the QR once the code is drawn; returns its text, which is never recorded."""
    run.expect(run.w["QR_DESCRIPTION"], field="desc")
    deadline = time.monotonic() + timeout
    while True:
        node = next((n for n in run.look() if SHOWN_CODE.fullmatch(n["text"]) and n["text"] != different_from), None)
        if node:
            run.record("shows the short code under the QR", True)
            return node["text"]
        if time.monotonic() >= deadline:
            run.record("shows the short code under the QR", False, "on screen: " + " | ".join(texts(run.nodes)))
            return ""
        run.dev.sleep(POLL_S)


def scenario_roles(run):
    w, dev = run.w, run.dev
    dev.launch("FirstRunActivity", fresh=True)
    run.expect(w["ROLE_TITLE"])
    run.expect(w["ROLE_GLOSS"])
    run.expect(w["ROLE_ART_DEVICE"], field="desc")  # the picture of each half, each half with its own words and button
    run.expect(w["ROLE_ART_PHONE"], field="desc")
    run.expect(w["ROLE_DEVICE_CAPTION"])
    run.expect(w["ROLE_PHONE_CAPTION"])
    run.expect_button(w["ROLE_DEVICE"])
    run.expect_button(w["ROLE_PHONE"])
    role_columns_centred(run)
    run.tap(w["ROLE_DEVICE"])
    run.expect("Step 1 of 4")
    run.expect(w["ALWAYS_ON_TITLE"])
    run.expect(w["ALWAYS_ON"])  # what happens and what stops it, in short lines, before any switch
    run.expect(w["ALWAYS_ON_WITHOUT"])
    run.expect(w["ALWAYS_ON_HOME"])
    if run.seen(w["ALWAYS_ON_SWITCH"], scroll=False):  # one screen: the intro above the switch
        two_screens = False
    else:  # the intro is its own screen: the switch comes after Continue, and Back returns to the intro
        two_screens = True
        run.tap(w["CONTINUE"])
        run.expect(w["ALWAYS_ON_SWITCH_TITLE"])
    run.expect(w["NOTIFICATION_REASON"])  # said before Android's pop-up, which only the switch brings
    run.expect(w["ALWAYS_ON_SWITCH"])
    run.expect(w["ALWAYS_ON_SWITCH_NOTE"])  # and again at the switch itself
    run.absent(w["NOTIFICATION_TECH"])  # the technical reason is folded away until asked for
    run.tap(w["NOTIFICATION_TECH_TITLE"])
    run.expect(w["NOTIFICATION_TECH"])
    run.tap(w["CONTINUE"])  # the switch is left alone: this test never changes Always on
    run.expect("Step 2 of 4")
    # Back goes to the previous step and never out of the app (owner review 20 November 2026, #139 R5-04). The system's Back is the key event the gesture sends;
    # from Android 13 it reaches the screen as OnBackInvokedCallback (BackStepActivity), below that as onBackPressed.
    dev.shell("input keyevent KEYCODE_BACK")
    run.expect(w["ALWAYS_ON_SWITCH"])
    if two_screens:
        dev.shell("input keyevent KEYCODE_BACK")
        run.expect(w["ALWAYS_ON_WITHOUT"])
        run.absent(w["ALWAYS_ON_SWITCH"])
    dev.shell("input keyevent KEYCODE_BACK")
    run.expect(w["ROLE_TITLE"])
    run.tap(w["ROLE_DEVICE"])
    pass_always_on(run)
    run.expect("Step 2 of 4")
    run.tap("Back")  # the visible Back button does the same (its description is "Back")
    run.expect(w["ALWAYS_ON_SWITCH"])
    run.tap(w["CONTINUE"])
    run.expect("Step 2 of 4")
    run.expect(w["SCREEN_LOCK_TITLE"])
    run.expect(w["SCREEN_LOCK"])
    if run.expect_any(w["LOCK_IS_SET"], w["LOCK_NOT_SET"]) == w["LOCK_NOT_SET"]:
        run.expect_button(w["SET_SCREEN_LOCK"])
        run.tap(w["SET_SCREEN_LOCK"])  # Android's own screen opens; Back returns here
        dev.sleep(3)
        run.record("Set a screen lock leaves this app for Android's settings", find(run.look(), w["SCREEN_LOCK_TITLE"]) is None, "on screen: " + " | ".join(texts(run.nodes)))
        dev.shell("input keyevent KEYCODE_BACK")
        dev.sleep(1.5)
        run.expect(w["SCREEN_LOCK_TITLE"])
        run.expect_button(w["LOCK_DECLINE"])
    run.tap(w["CONTINUE"] if run.seen(w["CONTINUE"], scroll=False) else w["LOCK_DECLINE"])
    run.expect("Step 3 of 4")
    run.expect(w["APP_TITLE"])
    run.expect(w["APP_WHY"])
    run.expect(w["APP_QR_DESCRIPTION"], field="desc")
    run.expect(w["APP_ADDRESS"])  # the code opens sminarium.com, and the words say so
    dev.shell("input keyevent KEYCODE_BACK")  # Back from step 3 is step 2
    run.expect(w["SCREEN_LOCK_TITLE"])
    run.tap(w["CONTINUE"] if run.seen(w["CONTINUE"], scroll=False) else w["LOCK_DECLINE"])
    run.expect(w["APP_TITLE"])
    run.tap(w["APP_DONE"])
    run.expect("Step 4 of 4")
    run.expect(w["HOST_PAIR_TITLE"])
    dev.shell("input keyevent KEYCODE_BACK")  # Back from the pairing step is step 3, not the launcher
    run.expect(w["APP_TITLE"])
    run.tap(w["APP_DONE"])
    run.expect("Step 4 of 4")
    run.expect(w["HOST_PAIR_TITLE"])
    run.expect(w["PAIR_ON_DEVICE"])
    first = show_code_text(run)
    run.record("the typed code is 6 digits in two groups of three", SHOWN_CODE.fullmatch(first) is not None, f"{len(first)} characters")
    run.expect(w["TYPE_CODE_ON_PHONE"])
    run.absent("pba://pair/1?")  # the long link is no longer shown: the QR carries it
    run.absent("At home, the phone you carry talks to ")  # W3: the Pair screen holds the code and its words only
    run.expect(w["HOST_DONT_HAVE_APP"])
    run.absent("Connected.")
    run.tap(w["GET_NEW_CODE"])
    second = show_code_text(run, different_from=first)
    run.record("Get a new code makes a different code", bool(second) and second != first)
    run.absent("away from home")  # R1-08: the Tailscale block is not on the pairing screen
    # A device saved at the pairing step lands on the dashboard on every later launch (note 34): the code is only on the Pair screen.
    dev.launch("FirstRunActivity")
    run.expect(w["HOST_SETTINGS"])
    run.expect(w["HOST_PHONES"])
    run.absent(w["QR_DESCRIPTION"], field="desc")
    run.absent("pba://pair/1?")


ROLE_ART_ASPECT = 960 / 720  # width / height of assets/art/role-device.webp and role-phone.webp


def tallest_view_of(run, desc):
    """The node described `desc` at its tallest over a few scroll positions: a dump clips a node to the visible part of the page, so a picture
    half scrolled out looks shorter than it is. A swipe moves the page by less than the page's height and a picture is at most a third of it."""
    best = None
    for up in (None, False, True, True):
        if up is not None:
            run.dev.swipe(up=up)
            run.dev.sleep(0.5)
        node = find(run.look(), desc, "desc")
        if node and (best is None or node["bounds"][3] - node["bounds"][1] > best["bounds"][3] - best["bounds"][1]):
            best = node
    return best


def png_rows(data):
    """(width, height, channels, rows) of a screencap PNG (8-bit RGB or RGBA, not interlaced); rows are bytes. No PIL here."""
    import struct
    import zlib
    width, height, depth, kind = struct.unpack(">IIBB", data[16:26])
    if depth != 8 or kind not in (2, 6):
        raise ValueError(f"unexpected PNG: depth {depth}, colour type {kind}")
    channels, chunks, at = (3 if kind == 2 else 4), [], 8
    while at < len(data):
        size, name = struct.unpack(">I4s", data[at:at + 8])
        if name == b"IDAT":
            chunks.append(data[at + 8:at + 8 + size])
        at += 12 + size
    raw, stride, rows, prior = zlib.decompress(b"".join(chunks)), width * channels, [], bytearray(width * channels)
    for y in range(height):
        kind_of_filter, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for x in range(stride):
            a = line[x - channels] if x >= channels else 0
            b, c = prior[x], (prior[x - channels] if x >= channels else 0)
            if kind_of_filter == 1:
                line[x] = (line[x] + a) & 255
            elif kind_of_filter == 2:
                line[x] = (line[x] + b) & 255
            elif kind_of_filter == 3:
                line[x] = (line[x] + (a + b) // 2) & 255
            elif kind_of_filter == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(bytes(line))
        prior = line
    return width, height, channels, rows


def text_lines_centred(run, text):
    """Each drawn line of the words `text` is centred in their view: read from a screenshot taken right after a dump, the ink of every line
    has the same gap to the view's left and right edge (±6 px). The dump and screenshot used are those, over a few scroll positions, where the
    view is tallest, i.e. whole on screen (a dump clips a view to what is visible). Returns (ok, detail)."""
    run.expect(text)
    node, data = None, None
    for up in (None, False, True, True):
        if up is not None:
            run.dev.swipe(up=up)
            run.dev.sleep(0.5)
        seen = find(run.look(), text)
        if seen and (node is None or seen["bounds"][3] - seen["bounds"][1] > node["bounds"][3] - node["bounds"][1]):
            node = seen
            data = subprocess.run(["adb", "-s", run.dev.serial, "exec-out", "screencap", "-p"], stdout=subprocess.PIPE, timeout=30).stdout
    width, _, channels, rows = png_rows(data[data.find(b"\x89PNG"):])
    left, top, right, bottom = node["bounds"]
    background = rows[top][left * channels:left * channels + 3]
    lines, current = [], None
    for y in range(top, bottom):
        row = rows[y]
        ink = [x for x in range(left, min(right, width)) if sum(abs(row[x * channels + k] - background[k]) for k in range(3)) > 90]
        if ink:
            current = [min(ink), max(ink)] if current is None else [min(current[0], min(ink)), max(current[1], max(ink))]
        elif current is not None:
            lines.append(tuple(current))
            current = None
    if current is not None:
        lines.append(tuple(current))
    gaps = [(a - left, right - 1 - b) for a, b in lines]
    return bool(lines) and all(abs(l - r) <= 6 for l, r in gaps), f"view {node['bounds']}, lines (left gap, right gap) {gaps}"


def role_columns_centred(run):
    """#139 R5-02 (owner, 23 November 2026): each role half is one column whose picture, words and button share one middle line, and the pair
    is in the middle of the screen: side by side when the screen is on its side, else one under the other. The picture's view is only as wide
    as the picture drawn (it keeps its art's proportions), so a picture drawn at the left of a full-width view fails here; each drawn line of
    the words is read from a screenshot and must be centred in their view. Sideways the two columns line up (pictures, words and buttons
    each at one height) and, from the top of the page, both buttons are whole on screen."""
    w = run.w
    halves = []
    for art, caption, button in (("ROLE_ART_DEVICE", "ROLE_DEVICE_CAPTION", "ROLE_DEVICE"), ("ROLE_ART_PHONE", "ROLE_PHONE_CAPTION", "ROLE_PHONE")):
        nodes = [run.expect(w[art], field="desc"), run.expect(w[caption]), run.expect(w[button])]
        (cl, ct, cr, cb), (bl, bt, br, bb) = nodes[1]["bounds"], nodes[2]["bounds"]
        detail = " | ".join(str(n["bounds"]) for n in nodes)
        whole = tallest_view_of(run, w[art])["bounds"]
        run.record(f"the picture of {w[button]!r} is as wide as it is drawn", abs((whole[2] - whole[0]) / (whole[3] - whole[1]) / ROLE_ART_ASPECT - 1) <= 0.03,
                   f"{whole} {detail}")
        run.record(f"the words of {w[button]!r} are no wider than the button", cr - cl <= br - bl, detail)
        ok, lines = text_lines_centred(run, w[caption])
        run.record(f"each line of the words of {w[button]!r} is centred", ok, lines)
        middles = [(n["bounds"][0] + n["bounds"][2]) / 2 for n in nodes]
        run.record(f"picture, words and button of {w[button]!r} share one middle line", max(middles) - min(middles) <= 4, detail)
        halves.append(nodes[0]["bounds"])
    screen_width = max(n["bounds"][2] for n in run.nodes)  # the root node spans the display as it is now
    screen_height = max(n["bounds"][3] for n in run.nodes)
    left, right = min(b[0] for b in halves), max(b[2] for b in halves)
    run.record("the two halves are in the middle of the screen", abs((left + right) / 2 - screen_width / 2) <= screen_width * 0.03,
               f"halves {halves} on width {screen_width}")
    if screen_width > screen_height:
        run.record("on its side the halves sit side by side", halves[1][0] >= halves[0][2], f"halves {halves}")
        full = max(n["bounds"][3] - n["bounds"][1] for n in (find(run.look(), w["ROLE_DEVICE"]), find(run.nodes, w["ROLE_PHONE"])) if n)

        def capture(up):
            """The six views as they are on screen after moving the page to its top (`up` False) or its foot (True), and the screenshot of it."""
            for _ in range(4):
                run.dev.swipe(up=up)
            run.dev.sleep(0.8)
            nodes = run.look()
            data = subprocess.run(["adb", "-s", run.dev.serial, "exec-out", "screencap", "-p"], stdout=subprocess.PIPE, timeout=30).stdout
            seen = {key: find(nodes, w[key], "desc" if key.startswith("ROLE_ART") else "text")
                    for key in ("ROLE_ART_DEVICE", "ROLE_ART_PHONE", "ROLE_DEVICE_CAPTION", "ROLE_PHONE_CAPTION", "ROLE_DEVICE", "ROLE_PHONE")}
            return seen, {key: (n["bounds"][1], n["bounds"][3]) if n else None for key, n in seen.items()}, data

        # A phone on its side keeps its large pictures and the page scrolls to the words and buttons (owner, 24 November 2026): from the top the
        # pictures are whole and the words start under them (the cue that there is more); a tablet has everything in view.
        _, top_tops, _ = capture(False)
        picture = tallest_view_of(run, w["ROLE_ART_DEVICE"])
        run.record("on its side, from the top of the page, both pictures are whole and the words start on screen",
                   all(top_tops[k] for k in ("ROLE_ART_DEVICE", "ROLE_ART_PHONE", "ROLE_DEVICE_CAPTION", "ROLE_PHONE_CAPTION"))
                   and top_tops["ROLE_ART_DEVICE"][1] - top_tops["ROLE_ART_DEVICE"][0] >= picture["bounds"][3] - picture["bounds"][1] - 2
                   and top_tops["ROLE_DEVICE_CAPTION"][0] < screen_height, f"{top_tops} on height {screen_height}")
        density = int(run.dev.shell("wm density").split()[-1]) / 160.0
        picture_height = top_tops["ROLE_ART_DEVICE"][1] - top_tops["ROLE_ART_DEVICE"][0]
        buttons_at_top = all(top_tops[k] and top_tops[k][1] - top_tops[k][0] >= full - 2 for k in ("ROLE_DEVICE", "ROLE_PHONE"))
        if screen_height / density < 600:  # a phone on its side (about 411 dp high): large pictures, the page scrolls to the buttons
            run.record("a phone on its side keeps large pictures (33% of the screen's height, or what the short-screen cap leaves; the old small ones were 64 dp)",
                       picture_height >= min(screen_height * 0.33, screen_height - 250 * density - 4) and picture_height > 64 * density * 1.5, f"picture {picture_height} px on {screen_height} px at {density}")
            run.record("a phone on its side needs the page scrolled to reach the buttons", not buttons_at_top, f"{top_tops} on height {screen_height}")
        else:
            run.record("a tablet on its side shows both buttons without scrolling", buttons_at_top, f"{top_tops} on height {screen_height}")
        found, tops, data = capture(True)
        run.record("on its side, scrolled to the foot of the page, both buttons are whole on screen",
                   all(tops[k] and tops[k][1] - tops[k][0] >= full - 2 for k in ("ROLE_DEVICE", "ROLE_PHONE")), f"{tops}, a whole button is {full} px")
        # The dump clips to the display, not to the page's system-bar padding: in the screenshot each button's fill must reach as far below
        # its middle as above it (a button cut by the navigation bar's inset is flat and short at the bottom).
        _, height, channels, rows = png_rows(data[data.find(b"\x89PNG"):])
        reach = {}
        for key in ("ROLE_DEVICE", "ROLE_PHONE"):
            left, top, _, bottom = found[key]["bounds"]
            x, middle = left + (found[key]["bounds"][2] - left) // 8, (top + bottom) // 2
            fill = rows[middle][x * channels:x * channels + 3]
            same = lambda y: all(abs(rows[y][x * channels + k] - fill[k]) <= 6 for k in range(3))  # noqa: E731
            up = next((d for d in range(1, middle) if not same(middle - d)), middle)
            down = next((d for d in range(1, height - middle) if not same(middle + d)), height - middle)
            reach[key] = (up, down)
        run.record("on its side both buttons are drawn whole above the navigation bar", all(abs(u - d) <= 3 for u, d in reach.values()),
                   f"fill above and below the middle {reach}")
        run.record("on its side the two columns line up: pictures, words and buttons each at one height",
                   all(top_tops[a] and top_tops[b] and abs(top_tops[a][0] - top_tops[b][0]) <= 2 and abs(top_tops[a][1] - top_tops[b][1]) <= 2
                       for a, b in (("ROLE_ART_DEVICE", "ROLE_ART_PHONE"),))
                   and all(tops[a] and tops[b] and abs(tops[a][0] - tops[b][0]) <= 2 and abs(tops[a][1] - tops[b][1]) <= 2
                           for a, b in (("ROLE_DEVICE_CAPTION", "ROLE_PHONE_CAPTION"), ("ROLE_DEVICE", "ROLE_PHONE"))), f"{top_tops} {tops}")
    else:  # one under the other, on the same middle line (x only: the checks above may scroll the page between reads)
        run.record("upright the halves are on one middle line", abs((halves[0][0] + halves[0][2]) - (halves[1][0] + halves[1][2])) <= 8, f"halves {halves}")


def scenario_roles_landscape(run):
    """R1-06: the first run turned on its side (emulators only: it locks the rotation, a system setting). Both role buttons show, and on the
    pairing step the whole QR is on screen and square, with the words beside it; turned back, the same code is still there."""
    w, dev = run.w, run.dev
    if not dev.is_emulator():
        run.record("this is an emulator (the test locks the rotation)", False, "UNSUPPORTED")
    dev.rotate("lock 1")
    try:
        dev.sleep(1.5)
        dev.launch("FirstRunActivity", fresh=True)
        run.expect(w["ROLE_TITLE"])
        run.expect_button(w["ROLE_DEVICE"])  # both halves with their buttons, side by side
        run.expect_button(w["ROLE_PHONE"])
        role_columns_centred(run)
        first_run_to_pairing(run)
        code = run.expect(w["QR_DESCRIPTION"], field="desc", timeout=5)
        left, top, right, bottom = code["bounds"]
        screen_width = max(n["bounds"][2] for n in run.nodes)  # the root node spans the display as it is now
        screen_height = max(n["bounds"][3] for n in run.nodes)
        run.record("the screen is on its side", screen_width > screen_height, f"{screen_width}x{screen_height}")
        run.record("the whole QR is on screen", left >= 0 and top >= 0 and right <= screen_width and bottom <= screen_height and right - left == bottom - top,
                   f"bounds {code['bounds']} on {screen_width}x{screen_height}")
        run.record("the words are beside the code", run.expect(w["HOST_PAIR_TITLE"])["bounds"][0] >= right - 2)
        dev.rotate("lock 0")
        dev.sleep(2)
        run.expect(w["QR_DESCRIPTION"], field="desc")
        show_code_text(run, 10)
    finally:
        dev.rotate("free")


def forget_pairing(dev):
    """No pairing left by an earlier scenario (the fake-host ones pair the phone side): the order of scenarios cannot change what the first screens show."""
    dev.shell(f"am force-stop {dev.package}")
    dev.shell(f"run-as {dev.package} rm -f no_backup/phonelink/pairing.json")


def scenario_roles_phone_landscape(run):
    """R2-01: the role screen on a phone turned on its side (emulators only: it locks the rotation), then the phone's own way (R2-02, R2-03): the
    pairing screen says what the other device must show first, and Back is the role question again. Both halves keep their pictures and buttons."""
    w, dev = run.w, run.dev
    if not dev.is_emulator():
        run.record("this is an emulator (the test locks the rotation)", False, "UNSUPPORTED")
    forget_pairing(dev)
    dev.rotate("lock 1")
    try:
        dev.sleep(1.5)
        dev.launch("FirstRunActivity", fresh=True)
        run.expect(w["ROLE_TITLE"])
        art = run.expect(w["ROLE_ART_PHONE"], field="desc")  # the picture of each half (R1-01, reused)
        run.expect(w["ROLE_ART_DEVICE"], field="desc")
        screen_width = max(n["bounds"][2] for n in run.nodes)
        screen_height = max(n["bounds"][3] for n in run.nodes)
        run.record("the screen is on its side", screen_width > screen_height, f"{screen_width}x{screen_height}")
        run.record("the picture is wider than tall and fits the screen", art["bounds"][2] - art["bounds"][0] > art["bounds"][3] - art["bounds"][1]
                   and art["bounds"][3] - art["bounds"][1] < screen_height // 2, f"bounds {art['bounds']} on {screen_width}x{screen_height}")
        run.expect_button(w["ROLE_DEVICE"])
        run.expect_button(w["ROLE_PHONE"])
        role_columns_centred(run)
        run.tap(w["ROLE_PHONE"])
        run.expect(w["PAIR_PHONE_TITLE"])
        run.expect(w["PAIR_PHONE_FIRST"])
        run.expect_button(w["SCAN_OR_TYPE"])
        run.tap(w["BACK_TO_ROLE"])
        run.expect(w["ROLE_TITLE"])
        run.expect_button(w["ROLE_PHONE"])
    finally:
        dev.rotate("lock 0")
        dev.sleep(1)
        dev.rotate("free")


def scenario_states(run):
    w = run.w
    phone(run, state="connected")
    run.expect(w["STATE_CONNECTED"], field="desc")
    run.expect("Tablet")
    run.absent(w["TRY_NOW"])
    phone(run, state="reconnecting")  # a cold start: nothing answered yet and no sign-in remembered, so home is the setup form
    run.expect(w["STATE_RECONNECTING"], field="desc")
    run.expect("Reconnecting to Tablet")
    run.expect(OPEN_BOARD)  # the board and the header's Try now stay reachable while the state is unknown
    run.expect(w["SETUP_SIGN_IN_TITLE"])
    run.tap(w["TRY_NOW"])
    run.expect(w["STATE_CONNECTED"], field="desc")
    run.expect(w["NEW_TASK"])  # the device says a sign-in worked (Codex): home turns task first
    run.expect(w["TAB_TASKS"])  # task first: the board is inline on the Tasks tab (no "All tasks" link any more), the other tab holds the setup
    run.expect(w["TAB_DEVICE"])
    run.absent_button(OPEN_BOARD)
    run.absent(w["TRY_NOW"])
    phone(run, state="reconnecting_long")
    run.expect("Can't reach Tablet. Check it has power and Wi-Fi.")
    run.expect(w["TRY_NOW"])
    phone(run, state="unpaired")
    run.expect(w["UNPAIRED"])
    run.expect_button(w["PAIR"])
    run.expect_button(w["SETTINGS"])
    shot(run, "08-unpaired")
    run.tap(w["PAIR"])
    run.expect(w["SCAN_OR_TYPE"])
    run.expect(w["PAIR_PHONE_TITLE"])
    phone(run, state="not_paired")
    run.expect(w["PAIR_PHONE_FIRST"])  # R2-02: the other device must show a code first
    run.expect(w["PAIR_PHONE_STEPS"])
    run.expect_button(w["SCAN_OR_TYPE"])  # both ways in on the button, before the screen is opened (owner, 27 November 2026)
    run.absent(w["TRY_NOW"])
    run.absent(w["HOST_CHANGE_PURPOSE"])  # the phone's pairing screen has no "change what this device is for" (it is the spare device's Settings row)
    run.tap(w["SCAN_OR_TYPE"])
    run.expect(w["CAMERA_REASON"])  # R2-04: why the camera, before Android asks (the explanation, or the line under the viewfinder)
    if run.seen(w["NOT_NOW"], scroll=False):  # the explanation is a popup over the scan screen: closed, the scan screen is what is left
        run.tap(w["NOT_NOW"])
    run.expect(w["SCAN_TITLE"])
    run.expect(w["CODE_LABEL"])  # the six boxes are on the screen at once, with the camera's own words above or beside them
    code_field(run)
    expect_digits(run, 0)
    run.absent_button(w["PASTE"])  # pairing takes nothing pasted (owner, 12 December 2026, D100)
    run.expect_button(w["TYPE_ADDRESS"])
    phone(run, state="not_paired")
    run.tap(w["BACK_TO_ROLE"])  # R2-03: a plain Back to the role question
    run.expect(w["ROLE_TITLE"])
    run.expect_button(w["ROLE_PHONE"])


def scenario_home(run):
    w = run.w
    phone(run, state="connected")
    run.expect(w["NEW_TASK"])  # home is task first once a sign-in worked: the Tasks tab, with the one filled button pinned above the tab bar
    run.expect(w["TAB_TASKS"])
    run.expect(w["TAB_DEVICE"])
    run.absent(w["TASK_PROMPT_LABEL"])  # R2-07: the question belongs in the conversation, not on home
    run.absent(w["SETUP_SIGN_IN_TITLE"])
    run.expect("Tablet")  # the compact device card: its name ...
    run.expect("battery 72 %, charging")  # ... its state and battery in one line (R4-18) ...
    run.expect_button(w["SETTINGS"])  # ... and Settings
    run.absent(w["SIGN_INS_TITLE"])  # the Set-up rows are on the other tab
    run.absent(w["SETUP_TITLE"])
    run.absent(w["PREFERENCES_ROW"])
    shot(run, "01-home-signed-in")
    open_device_tab(run)
    run.expect("signed in")  # the summary: "N signed in", or "N signed in · K not confirmed"
    run.expect(w["PREFERENCES_ROW"])
    run.expect("8 on")  # the recommended list, every line on
    run.absent("not signed in")  # R6-55: home says the count and the signed-in agents' marks, no shield grid or legend
    run.absent(BRAND_DISCLAIMER_FRAGMENT)  # the companies are listed on the Sign in list, not on home
    run.dev.sleep(8)
    shot(run, "01b-home-device-and-setup")
    run.tap(w["SIGN_INS_TITLE"])
    run.expect(w["SIGN_IN_LIST_TITLE"])  # R6-19, R6-35: the list is titled "Sign in" and left by "Back to home"; the free-plans line is under it
    run.expect(w["SIGN_IN_CHOICES"])
    run.expect("ChatGPT from OpenAI")  # R2-10: each card is named by its account, "X from Company", and the agent under it
    run.expect("Claude from Anthropic")
    run.expect("Gemini from Google")
    run.expect("Le Chat from Mistral AI")
    run.expect("Agent: Codex")
    run.expect(CODEX_OPEN)  # signed in in the script's account list: its tile opens the agent's own screen (R6-57)
    run.expect(w["ACCOUNT_SIGNED_IN"])
    run.expect("Sign in to Claude Code with Claude from Anthropic")
    run.expect(w["ACCOUNT_SIGNED_OUT"])
    run.expect("Sign in to Antigravity with Gemini from Google")
    run.expect("Sign in to Antigravity with Gemini from Google. " + w["ACCOUNT_SIGNED_OUT"])  # never tried: not signed in, and no "not confirmed" nag (R6-56)
    run.absent("Sign in to Pi with ChatGPT from OpenAI")
    run.tap(w["SHOW_MORE_AGENTS"])
    run.expect(w["MAKER_PI"])
    run.expect("Sign in to Pi with ChatGPT from OpenAI")
    shot(run, "pi-not-signed-in-under-more")  # owner, 24 November 2026: an advanced agent that is not signed in stays under "Show more agents"
    run.absent("Sign in to Oh My Pi with ChatGPT from OpenAI")  # D65: Oh My Pi is paused, no card
    run.absent("Sign in to Pi with Claude")  # R2-11: no Pi with Claude card (Anthropic bills it as extra usage)
    run.expect(BRAND_DISCLAIMER_FRAGMENT)  # the disclaimer is under the list that names the companies
    run.tap(AcpWording_BACK)
    open_device_tab(run)  # "Back to home" lands on the Tasks tab (Android's Back would keep this one)
    run.expect("battery 72 %, charging")  # R4-18: the device line says its state and its battery in one line
    run.expect(away_words()["ROW_QUESTION"])  # R4-18, R6-06: the third Set-up row is a question; its state is under it
    run.expect(away_words()["ROW_NOT_SET_UP"])  # a scripted run starts with no away setup (PhoneActivity.useLink forgets it)
    run.absent_button("More")  # R2-06: no More menu on home
    run.absent_button(w["LICENCES_BUTTON"])  # R4-18: the licences left home; Settings holds them
    run.absent("Your preferences")  # R4-18: the foot link of PR #127 is the Preferences row now
    run.tap(w["SETTINGS"])
    run.expect(w["LICENCES_NOTE"])


def scenario_signed_in(run):
    """R6-57, R6-59, R6-56, R6-55 (owner, 20 November 2026): tapping an agent that is signed in opens its own screen (state, Use this agent now, Check again,
    Sign in again with the one-account sentence) and never starts the sign-in; Back goes to the list, then home. Antigravity cannot be checked and says so. With
    five agents in the account list home says the count, "not confirmed" only for the agent whose sign-in went through."""
    w = run.w
    phone(run, accounts="many")
    open_device_tab(run)  # the Sign-ins row is on the Device & Setup tab
    run.expect("4 signed in, 1 not confirmed")  # Codex, Claude Code, Pi and Mistral Vibe signed in; Antigravity's sign-in went through and only a task can confirm it
    run.absent("not signed in")  # no shield grid on home (R6-55)
    run.tap(w["SIGN_INS_TITLE"])
    run.expect(w["SIGN_IN_LIST_TITLE"])
    run.expect_button(w["BACK_TO_HOME"])
    # Owner, 24 November 2026
    run.expect("Open Pi with ChatGPT from OpenAI")
    run.absent(w["SHOW_MORE_AGENTS"])  # Pi was the only advanced agent (Oh My Pi is paused): nothing is left to show under More
    shot(run, "pi-signed-in-main-list")
    run.tap(CODEX_OPEN)
    run.expect("Signed in, checked 37 minutes ago")
    run.expect_button(w["USE_NOW"])
    run.expect_button(w["CHECK_AGAIN"])
    run.expect(w["ONE_ACCOUNT"])
    run.absent(w["GUIDE"])  # the sign-in did not start (R6-57)
    shot(run, "signed-in-codex")
    run.tap(w["CHECK_AGAIN"])
    run.expect(w["CHECK_STILL_SIGNED_IN"], timeout=40)
    back(run)  # Back is the list, not the Android home (R6-58)
    run.expect(w["SIGN_IN_LIST_TITLE"])
    run.tap("Open Antigravity with Gemini from Google")
    run.expect(w["ACCOUNT_SIGNED_IN_UNVERIFIED"])
    run.expect(w["CANT_CHECK_AGY"])
    run.absent_button(w["CHECK_AGAIN"])
    back(run)
    run.tap(w["BACK_TO_HOME"])
    run.expect(w["NEW_TASK"])
    phone(run, accounts="some")  # one agent signed in: the others are not mentioned
    open_device_tab(run)
    run.expect("1 signed in")
    run.absent("not confirmed")


def tap_to(run, text, then):
    """Taps `text` until `then` shows (at most three taps): on a loaded emulator a tap can land while the screen redraws and be lost."""
    for _ in range(3):
        run.tap(text)
        if run.seen(then, scroll=False):
            return
    run.expect(then)


def open_device_tab(run):
    """Home once a sign-in has worked (D94 item 4): the Set-up rows (Sign-ins, Preferences, Away from home and the offers) are on the Device & Setup tab; Tasks is the default.
    Stays where it is when Sign-ins is already on screen (that tab); otherwise taps the tab (again if the tap landed while home redrew) and waits for its Set up area."""
    w = run.w
    if not run.seen(w["SIGN_INS_TITLE"], scroll=False):
        for _ in range(3):
            run.tap(w["TAB_DEVICE"])
            if run.seen(w["SIGN_INS_TITLE"], scroll=False):
                break
    run.expect(w["SIGN_INS_TITLE"])
    run.expect(w["SETUP_TITLE"])


def open_sign_ins(run):
    """Home, once the account list has come, to the sign-in list, through the Device & Setup tab. On a loaded emulator the first tap can land while home redraws: tap again then."""
    w = run.w
    open_device_tab(run)
    run.expect("4 signed in, 1 not confirmed")
    tap_to(run, w["SIGN_INS_TITLE"], w["SIGN_IN_LIST_TITLE"])


def scenario_sign_out(run):
    """Sign out of an agent (D74, owner, 23 November 2026; docs/PHONE_CLIENT.md 5.6), against the scripted device: the button last on the signed-in
    screen, the confirm sheet (consequence first, local only, Pi unaffected), Cancel changes nothing, Signing out..., then Not signed in with what
    stayed and Sign in to Codex; a task of that agent: the second confirm "Stop the task and sign out"; a failed sign-out; Mistral Vibe's key line."""
    w = run.w
    phone(run, accounts="many")
    open_sign_ins(run)
    tap_to(run, CODEX_OPEN, w["SIGN_OUT"])
    shot(run, "01-signed-in-with-sign-out")
    tap_to(run, w["SIGN_OUT"], "Sign out of Codex?")
    run.expect("Codex stops working on Tablet until you sign in again.")
    run.expect("The sign-in is deleted from Tablet only. It is not cancelled at OpenAI.")
    run.expect("Pi has its own sign-in and is not affected.")
    shot(run, "02-confirm-sheet")
    run.tap(w["CANCEL"])
    run.expect("Signed in, checked 37 minutes ago")
    tap_to(run, w["SIGN_OUT"], "Sign out of Codex?")
    run.tap("Sign out of Codex")
    # "Signing out…" shows for the scripted device's two seconds: too short to read reliably on a loaded emulator, so it is not checked here.
    run.expect("Signed out of Codex on Tablet. Your tasks and files are still there.", timeout=20)
    run.expect(w["ACCOUNT_SIGNED_OUT"])
    run.expect_button("Sign in to Codex")
    run.expect("Your ChatGPT account and plan were not touched.")
    run.absent_button(w["USE_NOW"])
    shot(run, "04-signed-out")
    run.tap(w["BACK_TO_SIGN_INS"])
    run.expect(w["SIGN_IN_LIST_TITLE"])
    run.absent(CODEX_OPEN)  # the tile starts a sign-in now
    shot(run, "05-sign-ins-after")
    phone(run, accounts="many", job="signout_task")
    open_sign_ins(run)
    tap_to(run, CODEX_OPEN, w["SIGN_OUT"])
    tap_to(run, w["SIGN_OUT"], "Sign out of Codex?")
    run.tap("Sign out of Codex")
    run.expect(w["STOP_AND_SIGN_OUT_TITLE"], timeout=20)
    run.expect("The task Codex is working on stops now and cannot be resumed. Then Codex is signed out.")
    shot(run, "06-second-confirm-task-running")
    run.tap(w["STOP_AND_SIGN_OUT"])
    run.expect("Signed out of Codex on Tablet. Your tasks and files are still there.", timeout=20)
    phone(run, accounts="many", job="signout_fails")
    open_sign_ins(run)
    tap_to(run, CODEX_OPEN, w["SIGN_OUT"])
    tap_to(run, w["SIGN_OUT"], "Sign out of Codex?")
    run.tap("Sign out of Codex")
    run.expect(w["SIGN_OUT_UNPROVEN"], timeout=20)
    shot(run, "07-sign-out-failed")
    # A device whose app is older than the sign-out route answers 404 (24 November 2026, the real tablet): the phone says so, never "try again in a moment".
    phone(run, accounts="many", job="signout_missing")
    open_sign_ins(run)
    tap_to(run, CODEX_OPEN, w["SIGN_OUT"])
    tap_to(run, w["SIGN_OUT"], "Sign out of Codex?")
    run.tap("Sign out of Codex")
    run.expect("The app on Tablet is older and can't sign out yet. Update it, then try again. Nothing was changed.", timeout=20)
    run.absent(w["SIGN_OUT_FAILED"])
    shot(run, "07b-sign-out-older-device")
    phone(run, accounts="many")
    open_sign_ins(run)
    tap_to(run, "Open Mistral Vibe with Le Chat from Mistral AI", w["SIGN_OUT"])
    tap_to(run, w["SIGN_OUT"], w["SIGN_OUT_VIBE_KEY"])
    run.absent("has its own sign-in")
    shot(run, "08-confirm-sheet-vibe")
    run.tap(w["CANCEL"])


def scenario_home_setup(run):
    """R2-07: before any sign-in has worked, home is one sign-in card (no New task); a sign-in that finishes turns it task first, and the
    device is then remembered, so a cold start that is still reconnecting opens task first."""
    w = run.w
    phone(run, state="reconnecting", login="done", accounts="none")
    run.expect("Tablet")  # the device's name is the title
    run.expect(w["SETUP_SIGN_IN_TITLE"])
    run.expect(w["SETUP_SIGN_IN_WHY"])
    shot(run, "03-before-first-sign-in")
    run.expect_button(w["SIGN_IN"])
    run.absent_button(w["NEW_TASK"])
    run.absent(w["TASK_PROMPT_LABEL"])
    run.expect(OPEN_BOARD)  # not reached yet: the board stays reachable
    run.expect(away_words()["ROW_QUESTION"])  # the Away row is the one thing in Set up before a sign-in has worked
    run.absent(w["PREFERENCES_ROW"])
    run.tap(w["TRY_NOW"])
    run.expect(w["STATE_CONNECTED"], field="desc")
    run.dev.sleep(3)  # the account list has come: nothing has worked
    run.expect(w["SETUP_SIGN_IN_TITLE"])
    run.absent(OPEN_BOARD)
    run.absent_button(w["NEW_TASK"])
    run.tap(w["SIGN_IN"])
    run.expect(w["SIGN_IN_CHOICES"])
    run.tap("Sign in to Codex with ChatGPT from OpenAI")
    run.expect(w["GUIDE"])
    run.tap(w["GOT_IT_CONTINUE"])
    run.expect(w["SUCCESS_TITLE"], timeout=40)
    run.expect(w["USE_NOW"])  # R2-16: not straight back to the list
    run.tap(w["SIGN_IN_ANOTHER"])
    run.expect(w["ACCOUNT_SIGNED_IN"])
    run.tap(AcpWording_BACK)
    run.expect(w["NEW_TASK"])  # the first sign-in that worked: task first
    run.absent(w["SETUP_SIGN_IN_TITLE"])
    open_device_tab(run)  # the Sign-ins row is on the Device & Setup tab now
    phone(run, state="reconnecting", accounts="none", keep_sign_ins=True)  # a cold start of the same device, nothing answered yet
    run.expect(w["NEW_TASK"])  # New task stays while reconnecting after a sign-in has worked
    run.expect("Can't check your tasks until Tablet answers.")
    run.expect(w["TRY_NOW"])
    run.absent(w["SETUP_SIGN_IN_TITLE"])
    shot(run, "04-reconnecting")
    phone(run, accounts="none_linux")  # no app sign-in, but this phone is enrolled with the device's Linux mode (the scripted /gw/v1/info offers it)
    if linux_offered():  # its agents sign in inside Linux mode, which the app's account list cannot see: home is task first
        run.expect(w["NEW_TASK"], timeout=20)
        run.absent(w["SETUP_SIGN_IN_TITLE"])
    else:  # Linux mode is not offered (owner, 20 November 2026): no screen sees its backend, so an enrolment counts for nothing and home stays the sign-in setup
        run.expect(w["STATE_CONNECTED"], field="desc")
        run.dev.sleep(5)  # the account list and the backends have come: nothing has worked
        run.expect(w["SETUP_SIGN_IN_TITLE"])
        run.absent_button(w["NEW_TASK"])


def prefs_words():
    return load_wording(WORDING.with_name("PreferencesWording.java"))


def has_button(run, text):
    """A button with exactly `text` on the page, scrolling to find it (home is longer than one screen when an offer is open)."""
    node = run.expect(text)
    run.record(f"{text[:70]!r} is a button", bool(node["clickable"]), str(node))


def no_button(run, text):
    """No button with `text` anywhere on the page: a node scrolled out of view is not in the dump, so the page is swept, not only looked at."""
    node = run.seen(text)
    run.record(f"no button {text[:70]!r} on the page", not (node and node["clickable"]))


def scenario_home_offers(run):
    """R4-18: the three offers are states of their own Set-up rows. Key expiry first and amber, with all its actions; one row open at a time;
    every other pending offer a dot and one line; the permanent Preferences row opens the editable list."""
    w, dev, pw = run.w, run.dev, prefs_words()
    phone(run, seed="key_due,prefs_offer")
    run.expect(w["NEW_TASK"])
    tab = run.expect(w["TAB_DEVICE"], field="desc")  # on the Tasks tab, the other tab says an answer waits (key expiry and the preferences offer)
    run.record("the Device & Setup tab says an answer waits", w["OFFER_PENDING"] in tab["desc"], tab["desc"])
    open_device_tab(run)
    run.expect(w["AWAY_REMINDER_TITLE"])  # key expiry is open, on the Away row, amber
    run.expect("Passed the test on")
    for button in (away_words()["OPEN_MACHINES"], w["AWAY_REMINDER_EXPIRY_OFF"], w["AWAY_REMINDER_SIGNED_IN"], w["AWAY_REMINDER_LATER"]):
        has_button(run, button)  # all four actions stay
    run.expect("This app does not see that.")  # the shorter-expiry sentence stays
    run.expect(pw["PAD_CARD_TITLE"])  # the preferences offer waits: its one line
    no_button(run, pw["PAD_REVIEW"])  # ... and is not open while key expiry is
    shot(run, "05-key-expiry-due")  # the page ends on the open reminder
    run.tap(w["AWAY_REMINDER_LATER"])  # the snooze: key expiry goes, the waiting offer opens
    dev.sleep(1)
    run.absent(w["AWAY_REMINDER_TITLE"])
    has_button(run, pw["PAD_REVIEW"])
    has_button(run, pw["PAD_NOT_NOW"])
    shot(run, "07-preferences-offer")
    run.tap(pw["PAD_NOT_NOW"])
    dev.sleep(1)
    no_button(run, pw["PAD_REVIEW"])
    run.expect(w["PREFERENCES_ROW"])  # the row stays after the offer is answered
    phone(run, seed="away_offer")
    open_device_tab(run)
    run.expect(away_words()["ROW_QUESTION"])  # the away offer is open on its row, under the question (no title of its own)
    run.absent(w["AWAY_CARD_TITLE"])
    run.expect("Not set up yet")
    has_button(run, w["AWAY_SHOW"])
    has_button(run, w["AWAY_ONLY_HOME"])
    shot(run, "06-away-offer")
    run.tap(w["AWAY_ONLY_HOME"])  # the stored answer
    dev.sleep(1)
    no_button(run, w["AWAY_SHOW"])
    run.expect(away_words()["ROW_ONLY_HOME"])
    phone(run, seed="prefs_offer,away_offer")  # two offers: the first row opens, the other shows a dot and its line
    open_device_tab(run)
    has_button(run, pw["PAD_REVIEW"])
    run.expect(w["AWAY_CARD_TITLE"])
    no_button(run, w["AWAY_SHOW"])
    shot(run, "11-two-offers")
    run.tap(pw["PAD_REVIEW"])  # Review opens the list and answers the offer
    run.expect(pw["PAD_TITLE"])
    run.tap(pw["PAD_CLOSE"])
    has_button(run, w["AWAY_SHOW"])  # the next one opens
    run.tap(w["PREFERENCES_ROW"])  # the permanent row opens the editable list again
    run.expect(pw["PAD_TITLE"])
    run.expect(pw["PAD_ADD"])


def scenario_settings(run):
    """R4-18: Settings holds Licences (the first item), About with the version, Refresh and "Change what this phone is for" with a confirmation."""
    w = run.w
    phone(run)
    run.expect(w["NEW_TASK"])
    run.tap(w["SETTINGS"])
    run.expect(w["LICENCES_NOTE"])
    run.expect_button(w["LICENCES_BUTTON"])
    run.expect(w["ABOUT_TITLE"])
    run.expect("Sminarium, version ")
    run.expect(w["REFRESH_SETTING"])
    run.expect_button(IMPORT_BUTTON)  # the permanent entry (owner, 13 November 2026), whatever the board shows
    run.expect_button(w["CHANGE_ROLE"])
    shot(run, "09-settings")
    run.tap(IMPORT_BUTTON)
    run.expect(IMPORT_EXPLAIN_START)  # the Import screen
    shot(run, "09b-settings-import-opened")
    back(run)
    run.expect(w["ABOUT_TITLE"])
    run.tap(w["LICENCES_BUTTON"])
    run.expect(w["LICENCES_INTRO"])
    back(run)
    run.tap(w["CHANGE_ROLE"])
    run.expect(w["CHANGE_ROLE_RISK"])  # a confirmation, not a tap that acts; the risk first, in bold (R6-47)
    run.tap(w["CHANGE_ROLE_NO"].upper())  # an Android dialog's buttons are drawn in capitals
    run.absent(w["CHANGE_ROLE_RISK"])
    run.expect_button(w["REFRESH_SETTING"])
    run.tap(w["REFRESH_SETTING"])  # Refresh: back to home, which asks its device again
    run.expect(w["NEW_TASK"])
    run.tap(w["SETTINGS"])
    run.tap(w["CHANGE_ROLE"])
    run.tap(w["CHANGE_ROLE_YES"].upper())
    run.expect(w["ROLE_TITLE"])  # the first question again


def scenario_home_landscape(run):
    """R4-18: phone landscape is one column at a fixed maximum width (emulators only: it locks the rotation)."""
    w, dev = run.w, run.dev
    if not dev.is_emulator():
        run.record("this is an emulator (the test locks the rotation)", False, "UNSUPPORTED")
    dev.rotate("lock 1")
    try:
        dev.sleep(1.5)
        phone(run, seed="away_works")
        button = run.expect(w["NEW_TASK"])
        screen_width = max(n["bounds"][2] for n in run.nodes)
        screen_height = max(n["bounds"][3] for n in run.nodes)
        run.record("the screen is on its side", screen_width > screen_height, f"{screen_width}x{screen_height}")
        density = int(dev.shell("wm density").split()[-1]) / 160.0
        width = button["bounds"][2] - button["bounds"][0]
        run.record("one column: New task is no wider than the fixed maximum (560 dp less the padding)", width <= 560 * density, f"{width} px at {density}")
        run.record("the column is centred", abs((button["bounds"][0] + button["bounds"][2]) / 2 - screen_width / 2) < 4, f"{button['bounds']} on {screen_width}")
        shot(run, "02-home-landscape")
    finally:
        dev.rotate("free")


def scenario_health(run):
    phone(run, host="low")
    run.expect("Tablet battery low (9 %). Plug it in.")
    phone(run, host="unplugged")
    run.expect("battery 72 %, unplugged")
    phone(run, host="off")
    run.expect("Always on is off on Tablet.")


def send_task(run, job, away=None, seed=None):
    """Home, New task, the prompt (an empty one is refused first), Send. The scripted device answers the way `job` says."""
    w, dev = run.w, run.dev
    phone(run, job=job, away=away, seed=seed)
    run.tap(w["NEW_TASK"])  # the board's New task (the conversation path); this scenario drives the one-shot path behind its last button
    run.tap(ONE_SHOT_BUTTON)
    run.expect(w["TASK_WHICH_AGENT"])
    run.expect(w["ACCOUNT_SIGNED_IN"])  # the script's account list: Codex is confirmed; Claude is signed out and is not listed
    run.expect(w["NOT_SURE_YET"])  # Antigravity is not confirmed: a labelled group of its own, never mixed in with the confirmed
    run.expect("Antigravity")
    run.absent("Claude Code")
    run.expect(w["TASK_PROMPT_LABEL"])
    run.tap(w["SEND"])
    run.expect(w["TASK_EMPTY"])
    box = run.expect(w["TASK_PROMPT_HINT"])
    dev.tap_at(*box["center"])
    dev.sleep(0.5)
    dev.shell("input text 'list-the-files'")
    dev.hide_keyboard()
    run.tap(w["SEND"])


def scenario_task(run):
    """A task that ends well. The scripted job ends by itself about eleven polls, about eleven seconds, after it starts, and one screen read of the ticking progress
    line takes two to four seconds on an emulator (more under load): three reads for "working", Cancel and the log tail overran that window about every other run
    (the flaky `task` of issue #153, 22 November 2026). So what the screen shows while the job runs is checked by task_cancel, on a job that never ends; here the
    ending is what counts, whenever it is read: "done", the whole log, Save files, no Cancel."""
    w = run.w
    send_task(run, "ok")
    run.expect(w["TASK_FINISHED"], timeout=60)
    run.expect("Reading the files")  # the finished screen keeps the whole log, as plain text
    run.expect("All done.")
    run.expect(w["SAVE_FILES"])
    run.absent(w["CANCEL"])
    run.tap(w["NEW_TASK"])
    run.expect(w["TASK_PROMPT_LABEL"])
    run.absent(w["TASK_FINISHED"])


def scenario_task_on_home(run):
    """A one-shot task that is still running shows on home under Working on it although the scripted device offers no ACP list at all."""
    w = run.w
    try:
        send_task(run, "cancel")  # runs until it is cancelled
        run.expect(w["TASK_WORKING"], timeout=25, ticking=True)  # the task screen ticks each second: see Run.fail_on_screen
        back(run)
        run.expect(w["NEW_TASK"])
        run.expect(ONE_SHOT_TITLE, timeout=20)
        run.tap(ONE_SHOT_TITLE)  # the row opens the task screen
        run.expect(w["TASK_WORKING"], timeout=25, ticking=True)
        run.tap(w["CANCEL"])
        run.expect(w["TASK_STOPPED"], timeout=25)
    finally:
        phone(run)  # a scripted start forgets the kept task: one left running would show on the board of every later scenario


def scenario_task_cancel(run):
    """The running screen, on a job that never ends by itself (ScriptedLink job=cancel), so every check of it can take as long as a screen read takes: "working", Cancel,
    the log tail as plain text; then Cancel, "stopped"."""
    w = run.w
    send_task(run, "cancel")
    run.expect(w["TASK_WORKING"], timeout=25, ticking=True)  # the task screen ticks each second ("N s so far"): see Run.fail_on_screen
    run.expect(w["CANCEL"], ticking=True)
    run.expect("Reading the files", timeout=25, ticking=True)  # the log tail grows by a line every two polls
    run.tap(w["CANCEL"])
    run.expect(w["TASK_STOPPED"], timeout=25)
    run.absent(w["CANCEL"])
    run.expect(w["NEW_TASK"])


def scenario_task_away_warning(run):
    """D82, owner, 25 November 2026: a task that is running when the connection drops, away from home, with this phone's Tailscale on, names the device's Tailscale.
    ScriptedLink drops the link (40 s ago) right after the job poll that shows it running (away=dropjob), so the screen has shown "working" before the drop."""
    w = run.w
    warning = "Tablet can't be reached away from home: open Tailscale on it."
    send_task(run, "cancel", away="away,dropjob", seed="away_works")
    run.expect(w["TASK_WORKING"], timeout=40, ticking=True)  # the job is visibly running, not just waiting
    run.expect(warning, timeout=40, ticking=True)
    run.expect(w["CANCEL"], ticking=True)
    # Each of these must show the older reconnecting line without the warning, checked in the same screen read that shows the line.
    for extra, why in (("tsoff", "this phone's own Tailscale is off"), ("othertailnet", "this phone is on another tailnet"), ("notunnel", "this phone's Tailscale tunnel carries nothing")):
        send_task(run, "cancel", away="away,dropjob," + extra, seed="away_works")
        run.expect(w["TASK_WORKING"], timeout=40, ticking=True)
        node = run.expect("Reconnecting to Tablet", timeout=40, ticking=True)
        run.record(f"no device-Tailscale warning: {why}", warning not in (node.get("text") or ""))
    send_task(run, "cancel", away="away,dropqueued", seed="away_works")  # still queued when the link drops: not a running task
    node = run.expect("Reconnecting to Tablet", timeout=40, ticking=True)
    run.record("no device-Tailscale warning: the job is still queued", warning not in (node.get("text") or ""))


def scenario_task_fail(run):
    w = run.w
    send_task(run, "fail")
    run.expect("Tablet could not run this task. Check that it is on and has Wi-Fi, then tap New task to try again.", timeout=40)
    run.expect(w["NEW_TASK"])


def scenario_task_lost(run):
    w = run.w
    send_task(run, "lost")
    run.expect("Tablet restarted, so we don't know if this task finished. Check it before you send the task again.", timeout=25)
    run.absent(w["SAVE_FILES"])
    run.absent(w["CANCEL"])
    run.tap(w["NEW_TASK"])
    run.expect(w["TASK_PROMPT_LABEL"])


def back(run):
    run.dev.shell("input keyevent KEYCODE_BACK")
    run.dev.sleep(1.0)


def finished_task(run):
    """One scripted task that ends well; the screen then shows the away card (the first success of this run)."""
    send_task(run, "ok")
    run.expect(run.w["TASK_FINISHED"], timeout=40)


def scenario_away_card(run):
    w, aw = run.w, away_words()
    finished_task(run)
    run.expect(w["AWAY_CARD_TITLE"])
    run.expect("Away, it needs Tailscale, a free app, on this phone and on Tablet.")  # the card names the paired device (the scripted link's "Tablet")
    run.tap(w["AWAY_SHOW"])
    run.expect("At home, your phone reaches Tablet over Wi-Fi.")  # R6-49: one screen, what it is first
    run.expect(aw["INTRO_AWAY"])
    run.expect(aw["INTRO_BOTH"])
    run.expect(aw["STEP_THIS_PHONE"])  # then the numbered steps
    run.expect("Tailscale on Tablet")
    run.expect("Keep Tablet in Tailscale for good")
    run.expect("Recommended, but optional")  # R6-49: key expiry is recommended, optional
    run.tap("How it works")  # folded
    run.expect("Tailscale on each device signs in to your own private network.")
    run.tap("Good to know")
    run.expect(aw["GOOD_ONE_VPN"])
    run.expect(aw["GOOD_COMPANY"])
    run.expect(aw["BACK_HOME"])  # R6-54: Back to home at the bottom
    run.tap(aw["BACK_HOME"])
    run.expect(w["TASK_FINISHED"])
    run.absent(w["AWAY_CARD_TITLE"])  # Show me started the setup: the card is not offered again
    back(run)
    open_device_tab(run)  # the Away row of Set up is on the Device & Setup tab
    run.expect(aw["ROW_QUESTION"])  # R4-18, R6-06: the Away row of Set up, a question, now "Not yet. Tap to finish the setup."
    run.expect(aw["ROW_FINISH"])


def scenario_away_only_home(run):
    w = run.w
    finished_task(run)
    run.tap(w["AWAY_ONLY_HOME"])
    run.absent(w["AWAY_CARD_TITLE"])
    back(run)
    open_device_tab(run)
    run.absent(w["AWAY_CARD_TITLE"])
    run.expect(away_words()["ROW_QUESTION"])  # the answer is kept; the Away row still offers the setup
    run.expect(away_words()["ROW_ONLY_HOME"])


def to_guide(run, away):
    """Home with the scripted phone's network, then the Away row: the guide. The scripted Tailscale is on unless `away` says noapp or tsoff."""
    w, aw = run.w, away_words()
    phone(run, away=away)
    run.expect(w["NEW_TASK"])  # home has its task-first form (the script's account list says Codex is signed in) before the row is tapped
    open_device_tab(run)  # the Away row is one of the Set-up rows, on the Device & Setup tab
    run.tap(aw["ROW_QUESTION"])
    run.expect(aw["INTRO_AWAY"])


def tap_exact_button(run, text):
    """Taps the button whose words are exactly `text`, scrolling down to it. Run.tap would settle for a node that only contains the words
    ("Test it", the step's title, when the Test button is below the fold)."""
    for _ in range(8):
        node = next((n for n in run.look() if n["text"] == text and n["clickable"]), None)
        if node:
            run.dev.tap_at(*node["center"])
            run.dev.sleep(0.8)
            run.record(f"taps the button {text!r}", True)
            return
        run.dev.swipe(up=True)
        run.dev.sleep(0.3)
    run.record(f"taps the button {text!r}", False, "on screen: " + " | ".join(texts(run.nodes)))


def start_test(run):
    """Opens the Test step (the shortcut when the app can check everything before it, else the card) and taps Test."""
    aw = away_words()
    if not run.seen("Go to the test", scroll=False):
        run.tap(aw["STEP_TEST"])
    else:
        run.tap("Go to the test")
    tap_exact_button(run, aw["TEST"])


def scenario_away_test(run):
    w, aw = run.w, away_words()
    to_guide(run, "away")
    run.expect("Tailscale on Tablet")  # the scripted device has a Tailscale address: step 2 is ticked by the app and folded to its line
    run.expect("Checked by the app")  # step 1 too: the scripted phone has Tailscale on
    run.expect("Go to the test")  # the smooth path: everything the app can check is done
    run.absent("Passed")
    start_test(run)
    run.expect("It works. This phone reached Tablet through Tailscale.", timeout=20)
    run.expect("This phone reaches Tailscale: yes")  # R6-53: two checks, both said
    run.expect("Tablet answers: yes")
    run.expect("Passed")
    run.expect("It passed the test on")  # a day, not a claim about now (owner review, 27 November 2026); "Right now" is its own line
    run.expect("Right now: Tablet answers this phone.")
    run.expect("Direct connection")  # it answered at its own Tailscale address (owner, 28 November 2026: a little subtitle, as much as the user wants to know)
    shot(run, "20-away-test-direct")
    to_guide(run, "away,viaother")  # it answered at its home address while this phone is away: through another Tailscale device's subnet route
    start_test(run)
    run.expect("It works. This phone reached Tablet through Tailscale.", timeout=20)
    run.expect("Via another Tailscale device")
    run.absent("Not answering now")  # never, while it answers
    shot(run, "21-away-test-via-another-device")
    for away, sentence in (("home", "Wi-Fi is still on, so this would not show anything."), ("nodata", "Mobile data is off or not available."),
                           ("away,noaddr", "This phone does not know Tablet's Tailscale address yet."),
                           ("away,unreachable", "The problem is on Tablet. This phone is on Tailscale, but Tablet did not answer."),
                           ("away,noapp", "The problem is on this phone. Tailscale is not installed on it."),
                           ("away,tsoff", "The problem is on this phone. Tailscale is installed but not on."),
                           ("away,notunnel", "The problem is on this phone. Tailscale says it is on, but nothing gets through."),
                           ("away,othertailnet", "The problem is on Tablet. This phone is on Tailscale, but your network does not know the address saved for Tablet.")):
        to_guide(run, away)
        if away == "away,noaddr":  # no address yet: the screen says to keep Wi-Fi on and never says to turn it off
            run.tap(aw["STEP_TEST"])  # step 2 is the open one now; open the test step to read it
            run.expect("Not ready yet")
            run.absent(aw["TEST_READY"])
            tap_exact_button(run, aw["TEST"])
        else:
            start_test(run)
        run.expect(sentence, timeout=20)
        run.absent("Passed")  # nothing is ticked by a test that did not pass
        run.absent("It passed the test on")


def scenario_away_failure(run):
    w = run.w
    still = "Can't reach Tablet. Check it has power and Wi-Fi."
    phone(run, state="reconnecting_long")  # the scripted phone is on Wi-Fi whose subnet holds the device's address: maybe home
    run.expect(still)
    run.expect(w["AWAY_IF_NOT_HOME"])  # nothing is set up yet, so the ordinary sentence carries one conditional line
    run.expect_button(w["AWAY_PHONE_TITLE"])  # the outage block's button (home's own away line has other words)
    phone(run, state="reconnecting_long", away="away")  # mobile data only: not the device's Wi-Fi
    run.expect("This phone can't reach Tablet. If you're away from home, that needs a one-time setup, done at home: Use it away from home.")
    run.absent(still)
    run.absent(w["AWAY_IF_NOT_HOME"])
    run.expect(w["TRY_NOW"])
    # Owner, 28 October 2026: off the home Wi-Fi with working internet the sentence comes after about 30 seconds (the scripted state is 40 s in);
    # on the home Wi-Fi the wait stays 5 minutes; a phone with no internet of its own says so and does not point to Tailscale.
    no_internet = "This phone has no internet connection, so it cannot reach Tablet."
    phone(run, state="reconnecting_40s", away="away")
    run.expect("This phone can't reach Tablet. If you're away from home, that needs a one-time setup, done at home: Use it away from home.")
    phone(run, state="reconnecting_40s")  # on Wi-Fi that holds the device's address: maybe home, so nothing yet
    run.expect("Reconnecting to Tablet")
    run.absent(still)
    run.absent(w["AWAY_IF_NOT_HOME"])
    phone(run, state="reconnecting_40s", away="away,offline")  # mobile data that Android has not validated
    run.expect(no_internet)
    run.absent_button(w["AWAY_PHONE_TITLE"])  # no setup button in the outage block here
    run.absent(away_words()["OPEN_TAILSCALE"])
    run.expect(w["TRY_NOW"])
    phone(run, state="reconnecting_40s", away="nodata")  # no network at all
    run.expect(no_internet)
    phone(run, state="reconnecting_long", away="offline")  # Wi-Fi that may be home, no public internet: the home LAN may still reach the device
    run.expect(still)
    run.expect(w["AWAY_IF_NOT_HOME"])
    run.absent(no_internet)
    phone(run, state="reconnecting_40s", away="offline")
    run.expect("Reconnecting to Tablet")
    run.absent(no_internet)
    # D82, owner, 25 November 2026: set up, away, this phone's Tailscale on, the device out of reach: the device's side is named.
    device_side = "Tablet can't be reached away from home: open Tailscale on it."
    phone(run, state="reconnecting_40s", away="away", seed="away_works")
    run.expect(device_side)
    run.absent("Tailscale was off on it")
    run.absent(w["AWAY_IF_NOT_HOME"])
    phone(run, state="reconnecting_40s", away="away,hostoff", seed="away_works")
    run.expect(device_side + " Tailscale was off on it when this phone last saw it.")
    phone(run, state="reconnecting_40s", away="away,tsoff", seed="away_works")  # this phone's own Tailscale is off: its side first, as before
    run.absent(device_side)
    run.expect("Open Tailscale on this phone")
    phone(run, state="reconnecting_40s", seed="away_works")  # on the device's Wi-Fi: no away sentence at 40 s
    run.absent(device_side)


def begin(run, card, login="ok", mode="device_code", more=False):
    """Opens a card, reads the guide (R2-12: the steps and their picture first, nothing opens), continues. The home screen's own status check
    is usually still running when Continue is tapped; the scripted device holds the real one-session gate, so the sign-in must start (not
    "busy") once that check has been cancelled. `mode` is the flow's name, which picks the steps the guide lists; `more`: the card is under
    "Show more agents"."""
    w = run.w
    load_steps(w)
    phone(run, login=login)
    open_device_tab(run)  # home has one summary row, on the Device & Setup tab; the cards are on the list behind it
    run.tap(w["SIGN_INS_TITLE"])
    if more:
        run.tap(w["SHOW_MORE_AGENTS"])
    run.tap(card)
    if card == CODEX_OPEN:  # R6-57: a signed-in agent opens its own screen; the guide is one tap further ("Sign in again")
        run.expect(w["CHECK_AGAIN"])
        run.tap(w["SIGN_IN_AGAIN"])
    run.expect(w["GUIDE"])
    run.expect(w["MAKER_CODEX"] if card == CODEX_OPEN else w["GUIDE"])  # R6-09: who makes the agent, on the agent's own screen
    steps = STEPS[mode]
    run.expect("1. " + steps[0])
    run.expect(f"{len(steps)}. " + steps[-1])
    run.absent_button(w["PASTE"])  # the Codex step says "Paste the code" on the page: only the button must be absent
    run.absent_button(w["OPEN_PAGE"])  # nothing leaves for the browser before the sign-in has started and the user taps "I'm ready"
    run.tap(w["GOT_IT_CONTINUE"])  # R4-05


# The steps of each flow, from Wording (the same text the screen numbers).
STEPS = {}


def load_steps(w):
    STEPS["device_code"] = [w["STEP_OPEN_CODE"], w["STEP_CODE"], w["STEP_CONTINUE"], w["STEP_BACK"]]
    STEPS["paste_code"] = [w["STEP_OPEN"], w["STEP_CLAUDE"], w["STEP_COPY_CODE"], w["STEP_BACK_PASTE"]]
    STEPS["paste_url"] = [w["STEP_OPEN"], w["STEP_PI"], w["STEP_PI_ERROR"], w["STEP_COPY_ADDRESS"], w["STEP_BACK_PASTE"]]
    STEPS["open_link"] = [w["STEP_OPEN"], w["STEP_SIGN_IN_MISTRAL"], w["STEP_BACK_AUTO"]]


def i_am_ready(run, paste=None):
    """R2-13 and R2-15: the page opens only on this tap (the scripted link stays on screen), and the screen then says to come back.
    6c (owner, 12 November 2026), for a paste flow (`paste` is its button's label): before the tap "I'm ready" is the filled button and Paste is
    not shown; after it Paste is the filled button with its line, "I'm ready" is gone and "Open the page again" is a text button."""
    w = run.w
    run.absent(w["COME_BACK"])  # not before
    if paste:
        run.expect_button(w["OPEN_PAGE"])
        run.absent(paste)
        run.absent(w["PASTE_LINE"])
    run.tap(w["OPEN_PAGE"])
    if paste:
        run.expect_button(paste)
        run.expect(w["PASTE_LINE"])
        run.expect_button(w["OPEN_PAGE_AGAIN"])
        run.absent_button(w["OPEN_PAGE"])
    else:
        run.expect(w["COME_BACK"])
    shot(run, "signin-after-ready")


def scenario_signin_codex(run):
    w = run.w
    begin(run, CODEX_OPEN)
    run.expect(w["PROMPT_DEVICE_CODE"], timeout=20)
    run.expect("ABCD-EFGH")  # R2-14: the code is on screen, big, for as long as it waits
    run.expect(w["COPY_CODE"])
    run.expect("example.invalid")
    run.expect(w["OPEN_PAGE"])
    run.expect("Waiting for you. 20 minutes left.")
    run.absent_button(w["PASTE"])
    run.expect("1. " + w["STEP_OPEN_CODE"])  # the steps stay on screen next to the code
    shot(run, "signin-codex-code")
    run.tap(w["COPY_CODE"])
    run.expect(w["CODE_COPIED"])
    i_am_ready(run)
    run.expect("ABCD-EFGH")  # still there after the page was "opened"
    run.tap(w["CANCEL"])
    run.expect(w["CANCELLED"])
    run.expect(w["START_AGAIN"])
    run.expect_button(w["BACK_TO_SIGN_INS"])  # R2-19: the way out says where it goes
    run.absent("Done")
    shot(run, "signin-cancelled")
    run.tap(w["BACK_TO_SIGN_INS"])
    run.expect(w["SIGN_IN_LIST_TITLE"])
    run.expect(w["SIGN_IN_CHOICES"])


def scenario_signin_codex_done(run):
    w = run.w
    begin(run, CODEX_OPEN, login="done")
    run.expect(w["PROMPT_DEVICE_CODE"], timeout=20)
    run.expect(w["SUCCESS_TITLE"], timeout=40)  # R6-16: the celebration replaces "Signed in."
    # R2-16: after "Signed in." the user chooses, instead of being sent back to the list.
    run.expect_button(w["USE_NOW"])
    run.expect_button(w["SIGN_IN_ANOTHER"])
    run.absent(w["START_AGAIN"])
    run.absent_button(w["BACK_TO_SIGN_INS"])
    shot(run, "signin-signed-in")
    run.tap(w["SIGN_IN_ANOTHER"])
    run.expect(w["SIGN_IN_LIST_TITLE"])
    run.expect(w["ACCOUNT_SIGNED_IN"])


def scenario_signin_use_now(run):
    """R2-16: "Use this agent now" leaves the sign-in screen for an empty conversation with that agent (New task's screen, one agent named)."""
    w = run.w
    begin(run, CODEX_OPEN, login="done")
    run.expect(w["USE_NOW"], timeout=60)
    run.tap(w["USE_NOW"])
    run.dev.sleep(2)
    shot(run, "signin-use-now")
    run.absent(w["USE_NOW"])
    run.absent(w["SIGNED_IN"])
    # The scripted device cannot hold conversations, so New task says so and offers one task for that agent; with a real host (D's acp_direct) it is the empty conversation.
    run.expect_any(NEW_TASK_HINT, "cannot hold a conversation", timeout=30)


def scenario_signin_claude(run):
    w, dev = run.w, run.dev
    if dev.clear_clipboard():  # without a way to empty it, the message for an empty clipboard cannot be exercised
        begin(run, "Sign in to Claude Code with Claude from Anthropic", mode="paste_code")
        run.expect(w["PROMPT_PASTE"], timeout=20)
        i_am_ready(run, w["PASTE"])
        run.tap(w["PASTE"])
        run.expect(w["CLIPBOARD_EMPTY"], timeout=10)
    else:
        run.note("the empty-clipboard message was not exercised: the shell cannot empty the clipboard")
    if not run.put_on_clipboard(SENTINEL):
        run.record("the sentinel can be put on the clipboard", False, "UNSUPPORTED")
    begin(run, "Sign in to Claude Code with Claude from Anthropic", mode="paste_code")
    run.expect(w["PROMPT_PASTE"], timeout=20)
    i_am_ready(run, w["PASTE"])  # 6c: Paste becomes the main button once the page was opened
    run.expect(w["STEP_COPY_CODE"])  # R6-24: the page's Copy button and what it does
    shot(run, "signin-claude-paste")
    run.tap(w["PASTE"])
    run.expect_any(w["CHECKING"], w["SUCCESS_TITLE"], "Sending it to Tablet…", timeout=20)
    run.expect(w["SUCCESS_TITLE"], timeout=40)
    run.absent(SENTINEL)
    run.expect_button(w["USE_NOW"])
    run.tap(w["SIGN_IN_ANOTHER"])
    run.expect(w["SIGN_IN_LIST_TITLE"])


def scenario_signin_omp(run):
    """D65 (16 November 2026): Oh My Pi is paused, so the sign-in list has no card for it, not even under the more agents."""
    w = run.w
    phone(run)
    open_device_tab(run)
    run.tap(w["SIGN_INS_TITLE"])
    run.tap(w["SHOW_MORE_AGENTS"])
    run.expect("Sign in to Pi with ChatGPT from OpenAI")
    run.absent("Sign in to Oh My Pi with ChatGPT from OpenAI")


def scenario_signin_pi(run):
    """R2-20: Pi (ChatGPT) is a paste-the-address flow like Oh My Pi, and its help names the address Pi's browser ends on."""
    w = run.w
    begin(run, "Sign in to Pi with ChatGPT from OpenAI", mode="paste_url", more=True)
    run.expect(w["PROMPT_PASTE_URL_PI"], timeout=20)
    run.expect("http://127.0.0.1:1455", timeout=5)
    i_am_ready(run, w["PASTE_ADDRESS"])
    run.expect(w["STEP_PI_ERROR"])  # R6-20, R6-21: the page that will not load is the right result; how to copy its address
    run.absent_button(w["PASTE"])
    shot(run, "signin-pi-address")
    run.tap(w["PASTE_ADDRESS"])  # the clipboard holds whatever the earlier scenarios left; either answer is the device's to judge
    run.expect_any(w["CLIPBOARD_EMPTY_ADDRESS"], w["ADDRESS_REFUSED"], w["CHECKING"], w["SUCCESS_TITLE"], "Sending it to Tablet…", timeout=20)
    run.absent(w["CLIPBOARD_EMPTY"])  # the address flow never answers with the code sentences (owner, 12 November 2026)
    run.absent(w["CLIPBOARD_TOO_LONG"])


def scenario_signin_vibe(run):
    """Mistral Vibe: a link only; the steps say there is nothing to paste back."""
    w = run.w
    begin(run, "Sign in to Mistral Vibe with Le Chat from Mistral AI", mode="open_link")
    run.expect(w["PROMPT_OPEN_LINK"], timeout=20)
    run.expect(w["OPEN_PAGE"])
    run.absent_button(w["PASTE"])
    run.absent(w["PASTE_ADDRESS"])
    shot(run, "signin-vibe")
    run.tap(w["CANCEL"])
    run.expect(w["CANCELLED"])


def scenario_signin_slow_start(run):
    """R2-18: a sign-in that shows nothing says it is still waiting after about 25 seconds, and the device ends it with a sentence (the scripted
    device does so at 40 seconds; the real one at about 90), with Start again and the way back."""
    w = run.w
    begin(run, "Sign in to Antigravity with Gemini from Google", login="slow_start", mode="paste_code")
    run.expect("Asking Tablet to start the Antigravity sign-in", timeout=15)  # R4-06: what is happening, beside a moving ring
    run.absent(w["STILL_STARTING"])
    run.expect(w["STILL_STARTING"], timeout=30)
    shot(run, "signin-still-waiting")
    run.expect("The sign-in did not start in time, so it was stopped. Start again.", timeout=45)
    run.expect(w["START_AGAIN"])
    run.expect_button(w["BACK_TO_SIGN_INS"])
    shot(run, "signin-start-failed")


def scenario_signin_stale(run):
    """R3-02 (owner's live check, 12 November 2026): a sign-in an earlier attempt left open holds the device. The phone says another sign-in is still
    running (not "busy with a task"), offers to stop it, and after the tap the stale one is cancelled and this sign-in starts."""
    w = run.w
    begin(run, "Sign in to Antigravity with Gemini from Google", login="stale", mode="paste_code")
    run.expect("The Pi sign-in is still running on Tablet.", timeout=30)  # 6b: the agent is named
    run.expect(w["STOP_AND_START"])
    run.expect_button(w["BACK_TO_SIGN_INS"])
    run.absent(w["START_AGAIN"])
    run.absent("busy with a task")
    shot(run, "signin-stale")
    run.tap(w["STOP_AND_START"])
    run.expect(w["PROMPT_PASTE"], timeout=30)  # the stale one was cancelled, so this sign-in could start and is waiting for its code
    run.expect_button(w["OPEN_PAGE"])  # 6c: before the page was opened, "I'm ready" is the main button and Paste is not shown
    run.absent_button(w["PASTE"])
    run.absent(w["STOP_AND_START"])
    shot(run, "signin-stale-stopped")
    run.tap(w["CANCEL"])
    run.expect(w["CANCELLED"])


def ending(login, sentence):
    """A sign-in that ends the way `login` scripts it: the Wording sentence, Start again, and the way back to the list (R2-19: named, not "Done")."""
    def scenario(run):
        w = run.w
        begin(run, CODEX_OPEN, login=login)
        run.expect(w.get(sentence, sentence), timeout=45)  # a Wording constant, or the sentence itself where it names the scripted "Tablet"
        run.expect(w["START_AGAIN"])
        run.tap(w["BACK_TO_SIGN_INS"])
        run.expect(w["SIGN_IN_LIST_TITLE"])
    return scenario


def require_throwaway(dev, what):
    """Refuses (RuntimeError, before anything is changed) an emulator that is not a `pba-*` one: these scenarios grant and revoke the camera permission and
    reset the display size and density, which is not for the owner's AVD or another session's (AGENTS.md R8)."""
    lines = subprocess.run(["adb", "-s", dev.serial, "emu", "avd", "name"], capture_output=True, text=True, timeout=30).stdout.splitlines()
    name = lines[0].strip() if lines else ""
    if not name.startswith("pba-"):
        raise RuntimeError(f"{what} change the camera permission, the display or the rotation: they run only on a pba-* emulator, and {dev.serial} reports {name or 'no name'!r}")


def scan_screen_walk(run, sideways=False):
    """The scan screen with the camera allowed, as the owner's review of 27 November 2026 asked: the viewfinder takes at most half the screen's
    height (a phone upright; on its side it is beside the boxes and may take most of it), the six boxes are on the screen at once with no
    scrolling, and with the keyboard up, the boxes, their label and the sentence under them are all above it. Emulators only: it grants the
    camera permission to the app and takes it away again."""
    w, dev = run.w, run.dev
    if not dev.is_emulator():
        raise RuntimeError("the scan screen scenarios grant and revoke the camera permission: emulators only")
    require_throwaway(dev, "the scan screen scenarios")
    forget_pairing(dev)
    dev.shell(f"pm grant {dev.package} android.permission.CAMERA")
    try:
        phone(run, state="not_paired")
        run.tap(w["SCAN_OR_TYPE"])
        run.expect(w["SCAN_TITLE"])
        dev.sleep(4)  # the viewfinder takes the camera's own proportions a moment after the camera opens
        nodes = run.look()
        width = max(n["bounds"][2] for n in nodes)  # the root node spans the display as it is now
        height = max(n["bounds"][3] for n in nodes)
        run.record("the screen is on its side" if sideways else "the screen is upright", (width > height) == sideways, f"{width}x{height}")
        view = next((n for n in nodes if n["cls"].endswith("TextureView")), None)
        if view is None and dev.sdk() >= 33:  # the Android 12+ emulator images have a camera: a missing viewfinder there is a failure, not an image without one
            run.record("the viewfinder is on the screen", False, "on screen: " + " | ".join(texts(nodes)))
        if view is None:  # the Android 11 emulator image has no camera, and its dump shows no viewfinder: only the boxes are checked
            run.note("no viewfinder in the dump (no camera on this emulator image): its height was not checked")
        else:
            share = 0.8 if sideways else 0.5
            run.record(f"the viewfinder is at most {share:.0%} of the screen's height", view["bounds"][3] - view["bounds"][1] <= share * height + 2, f"{view['bounds'][3] - view['bounds'][1]} px of {height}")
        field = next((n for n in nodes if n["desc"].startswith(w["CODE_FIELD"])), None)  # from this one dump, with no scrolling: a field that is off screen is not found
        run.record("the six boxes are in the first dump of the screen", field is not None, "on screen: " + " | ".join(texts(nodes)))
        f_left, f_top, f_right, f_bottom = field["bounds"]
        density = int(re.findall(r"\d+", dev.shell("wm density").strip().splitlines()[-1])[0])
        whole = round(56 * density / 160)  # the boxes are 56 dp tall; the dump clips what is off screen, so a short node is a cut one
        run.record("the six boxes are on the screen at once, whole, with no scrolling", f_left >= 0 and f_top >= 0 and f_right <= width and f_bottom <= height and f_bottom - f_top >= whole - 2,
                   f"bounds {field['bounds']} on {width}x{height}, {whole} px tall when whole")
        if view is not None:
            left, top, right, bottom = view["bounds"]
            run.record("the boxes are beside the viewfinder" if sideways else "the boxes are under the viewfinder", f_left >= right - 2 if sideways else f_top >= bottom - 2,
                       f"viewfinder {view['bounds']}, boxes {field['bounds']}")
        dev.tap_at(*field["center"])
        dev.sleep(1.5)
        entry_above_keyboard(run, "the six boxes and their label", w["CODE_FIELD"], w["CODE_LABEL"])
        type_digits(run, "48291")  # no live code: five digits that are sent nowhere
        expect_digits(run, 5)
        dev.shell("input keyevent KEYCODE_ENTER")
        dev.sleep(2)  # the sentence is looked for in the unscrolled dump by entry_above_keyboard
        entry_above_keyboard(run, "the boxes and the sentence under them", w["CODE_FIELD"], "The code has 6 digits")
        dev.shell("input keyevent " + " ".join(["KEYCODE_DEL"] * 5))
        expect_digits(run, 0)
        dev.hide_keyboard()
    finally:
        dev.shell(f"pm revoke {dev.package} android.permission.CAMERA")


def scenario_scan_screen(run):
    scan_screen_walk(run)


FAKE_LINK = "pba://pair/1?h=10.0.2.99&p=8771&q=41234&s=" + "A" * 43 + "&k=" + "B" * 22 + "&n=Impostor"  # well formed, names no real device


def open_scan_screen(run):
    """The not-paired phone's scan screen, opened afresh, past the camera explanation of a fresh install."""
    w, dev = run.w, run.dev
    phone(run, state="not_paired")
    run.tap(w["SCAN_OR_TYPE"])
    run.expect(w["SCAN_TITLE"])
    dev.sleep(2)
    if run.seen(w["NOT_NOW"], scroll=False):
        run.tap(w["NOT_NOW"])


def fill_clipboard_on_scan_screen(run, text):
    """Puts `text` on the clipboard from the open scan screen and proves it is there: by the shell where the image allows it, else (API 37,
    11 December 2026) typed into the address field (the one field there that takes any text), selected whole with Ctrl+A and copied. Either
    way the clipboard is then pasted back into the emptied address field and must show `text` exactly (fix check 1 of PR #214: a stale clipboard
    must not pass for this one), and the field is emptied again. "ok" only after that round trip; "unsupported" only when the image could not
    copy a text that is not one word (no shell clipboard and Ctrl+A had no effect: the editor was there, the text was typed and seen, and the
    round trip did not bring it back); "failed" for anything else (fix check 2 of PR #214: only the known limit may be skipped)."""
    w, dev = run.w, run.dev
    by_shell = dev.set_clipboard(text)
    one_word = re.fullmatch(r"\w+", text) is not None
    run.tap(w["TYPE_ADDRESS"])
    box = run.seen(w["ADDRESS_HINT"])
    if box is None:
        return "failed"
    dev.tap_at(*box["center"])
    dev.sleep(0.5)
    wipe = "input keyevent KEYCODE_MOVE_END " + " ".join(["KEYCODE_DEL"] * (len(text) + 2))
    if not by_shell:
        dev.type_exact(text)
        typed = run.seen(text, scroll=False)
        if typed is None:
            return "failed"
        if one_word:  # one word: a long press selects it (Android 11 and 12 have no working Ctrl+A, 22 November 2026)
            left, top, right, bottom = typed["bounds"]
            x, y = left + min(60, (right - left) // 2), (top + bottom) // 2
            dev.shell(f"input swipe {x} {y} {x} {y} 1200")
        else:
            dev.shell("input keycombination KEYCODE_CTRL_LEFT KEYCODE_A")
        dev.sleep(0.5)
        dev.shell("input keyevent KEYCODE_COPY")
        dev.sleep(0.5)
        dev.shell(wipe)
        dev.sleep(0.5)
        if run.seen(text, scroll=False) is not None:
            return "failed"
    dev.shell("input keyevent KEYCODE_PASTE")  # the round trip: the address field takes any text
    dev.sleep(1)
    nodes = run.look()
    if not nodes:
        return "failed"  # an unreadable dump is a failure, never the image's limit
    shown = find(nodes, text)
    exact = shown is not None and shown["text"] == text
    dev.shell(wipe)
    dev.sleep(0.5)
    dev.hide_keyboard()
    if exact:
        return "ok" if run.seen(text, scroll=False) is None else "failed"
    return "unsupported" if not by_shell and not one_word and dev.sdk() < 33 else "failed"


def scenario_scan_no_paste(run):
    """Pairing takes nothing pasted (owner, 12 December 2026, D100; critical pairing review finding 1, the review round and fix check 1 of PR #214):
    the scan screen has no Paste button, and the keyboard's paste key in the six boxes, with six digits or a pba:// link on the clipboard (each
    proved there by a round trip through the address field), is refused with the sentence that says why, leaves 0 of 6 digits and starts no
    pairing; after each case Back shows the not-paired screen. A digit typed alone is still taken. Each case runs on a freshly opened scan
    screen with the sentence absent first. Both texts are made up and name no device. Not covered: a clip of several items (adb cannot make one);
    the app refuses every paste where it enters the field, before the items are split. Emulators only."""
    w, dev = run.w, run.dev
    if not dev.is_emulator():
        raise RuntimeError("scan_no_paste sets the clipboard: emulators only")
    require_throwaway(dev, "scan_no_paste")
    forget_pairing(dev)
    for label, text in (("six digits", PASTE_PROBE), ("a pairing link", FAKE_LINK)):
        open_scan_screen(run)
        run.absent_button(w["PASTE"])  # no Paste button on the pairing screen (sign-in Paste is another screen)
        filled = fill_clipboard_on_scan_screen(run, text)
        if filled == "unsupported":  # only the image's known limit: a text that is not one word, no shell clipboard, no Ctrl+A (below Android 13)
            run.note(f"{label} was not exercised on this image: it could not be put on the clipboard (no shell clipboard, no Ctrl+A)")
            dev.hide_keyboard()
            dev.shell("input keyevent KEYCODE_BACK")
            continue
        run.record(f"on the clipboard: {label} (pasted back into the address field exactly)", filled == "ok", filled)
        run.absent(w["CODE_NOT_PASTED"])
        field = code_field(run)
        dev.tap_at(*field["center"])
        dev.sleep(1)
        dev.shell("input keyevent KEYCODE_PASTE")
        dev.sleep(1.5)
        expect_digits(run, 0)
        run.expect(w["CODE_NOT_PASTED"], timeout=10)
        run.absent(w["PAIRING"])
        run.absent(w["FINDING"])
        run.expect(w["SCAN_TITLE"])  # still on the scan screen: nothing was sent
        dev.hide_keyboard()
        dev.shell("input keyevent KEYCODE_BACK")
        run.expect(w["SCAN_OR_TYPE"], timeout=15)  # the not-paired screen of the link this case ran on: no pairing was made
    open_scan_screen(run)
    dev.tap_at(*code_field(run)["center"])
    dev.sleep(1)
    type_digits(run, "4")  # one key at a time is still taken
    expect_digits(run, 1)
    dev.hide_keyboard()
    dev.clear_clipboard()
    dev.shell("input keyevent KEYCODE_BACK")
    run.expect(w["SCAN_OR_TYPE"], timeout=15)


def scenario_scan_screen_small(run):
    """The same on a small phone (480 x 800 at 240 dpi, 320 x 533 dp), then the screen's own size is restored."""
    dev = run.dev
    if not dev.is_emulator():
        raise RuntimeError("scan_screen_small changes the display size: emulators only")
    require_throwaway(dev, "scan_screen_small")
    dev.shell("wm size 480x800")
    dev.shell("wm density 240")
    try:
        dev.sleep(2)
        scan_screen_walk(run)
    finally:
        dev.shell("wm size reset")
        dev.shell("wm density reset")
        dev.sleep(2)


def scenario_scan_screen_landscape(run):
    """The same on a phone on its side: the camera on the left, the boxes on the right."""
    dev = run.dev
    if not dev.is_emulator():
        raise RuntimeError("scan_screen_landscape locks the rotation: emulators only")
    require_throwaway(dev, "scan_screen_landscape")
    dev.rotate("lock 1")
    try:
        dev.sleep(4)
        scan_screen_walk(run, sideways=True)
    finally:
        dev.rotate("lock 0")
        dev.sleep(1)
        dev.rotate("free")


def scenario_pair_loopback(run):
    w, dev = run.w, run.dev
    if not dev.is_emulator():
        raise RuntimeError("pair_loopback resets every pairing of the device it runs on: emulators only")
    # A clean start: the phone side forgets its pairing (the app is stopped first, so nothing rewrites the file), the device side its phones.
    dev.shell(f"am force-stop {dev.package}")
    dev.shell(f"run-as {dev.package} rm -f no_backup/phonelink/pairing.json")
    dev.shell(f"am start -f {CLEAR_TASK} -n {dev.component('AuthLabActivity')} --es action phonelink --es phonelink reset")
    dev.sleep(6)
    dev.launch("FirstRunActivity", fresh=True)
    first_run_to_pairing(run, timeout=60)
    dev.shell(f"run-as {dev.package} rm -f files/phonelink/offer.txt files/phonelink/code.txt")  # files from an earlier run are not this run's code
    # Leaving A4 closes its code (a code on an unwatched screen is a secret left lying about), so the code the phone side uses comes from
    # the lab command of PhoneGateway: it opens an offer and leaves the short code and its port where only this app and `run-as` can read them.
    dev.shell(f"am start -f {CLEAR_TASK} -n {dev.component('AuthLabActivity')} --es action phonelink --es phonelink status")
    dev.sleep(4)  # A4 has stopped (and closed its code) by now; an offer opened before that could be closed with it
    dev.shell(f"am start -f {CLEAR_TASK} -n {dev.component('AuthLabActivity')} --es action phonelink --es phonelink offer")
    parts, deadline = [], time.monotonic() + 60
    while len(parts) != 3 and time.monotonic() < deadline:  # "482 913 41234": the two groups of the code as shown, then its port
        dev.sleep(POLL_S)
        parts = dev.shell(f"run-as {dev.package} cat files/phonelink/code.txt").split()
    run.record("the lab command opened an offer", len(parts) == 3 and SHOWN_CODE.fullmatch(parts[0] + " " + parts[1]) is not None and parts[2].isdigit())
    code, port = parts[0] + parts[1], parts[2]
    dev.launch("PhoneActivity", link="real")
    run.live_offer = True  # a live code is typed below: screen_walk saves no screenshot until it is used
    run.expect(w["PAIR_PHONE_STEPS"])
    run.tap(w["SCAN_OR_TYPE"])
    dev.sleep(2)
    if run.seen(w["NOT_NOW"], scroll=False):  # a fresh install: the camera explanation comes first; the code is typed instead
        run.tap(w["NOT_NOW"])
    run.tap(w["TYPE_ADDRESS"])  # the device is this phone: asked for by its own address, not found by mDNS
    dev.tap_at(*run.expect(w["ADDRESS_HINT"])["center"])
    dev.sleep(1.5)
    dev.type_exact(f"127.0.0.1:{port}")
    dev.hide_keyboard()
    dev.tap_at(*code_field(run)["center"])
    dev.sleep(1)
    type_secret(dev, code)  # the sixth digit pairs: there is no button to press
    run.expect("Paired with", timeout=60)
    run.live_offer = False  # used: the offer is gone
    run.expect(w["STATE_CONNECTED"], field="desc", timeout=30)
    # The home device's battery, which comes through the listener's allow-list and the job server: part of the state line ("Ready · battery 82 %, charging"), or its own line
    # when the device gives no state word (Wording.deviceLine: the emulator's service is not running, "Always on is off on …", then "Battery 100 %, charging").
    run.expect_any(" %, charging", " %, unplugged", timeout=40)
    # Home leads with the sign-in card until a sign-in has worked with this device (R2-07), else with New task; either way the account list
    # behind it comes through the real link.
    first = run.expect_any(w["SETUP_SIGN_IN_TITLE"], w["TAB_DEVICE"], timeout=40)  # the tab bar is there only once a sign-in has worked
    if first == w["SETUP_SIGN_IN_TITLE"]:
        run.tap(w["SIGN_IN"])
    else:
        open_device_tab(run)
        run.tap(w["SIGN_INS_TITLE"])
    run.expect(w["SIGN_IN_CHOICES"])
    run.expect("Sign in to Codex with ChatGPT from OpenAI")
    back(run)
    dev.launch("HostActivity")  # the dashboard: the app's main screen once the first run is done
    run.expect(w["HOST_PHONES"])
    run.tap(w["UNPAIR"])
    run.expect(" until it scans a new code.")
    # The dialog is the active window, so the dump holds its buttons only (the theme may show them in capitals).
    buttons = [n for n in run.look() if n["text"].lower() == w["UNPAIR"].lower() and n["clickable"]]
    run.record("the dialog has an Unpair button", len(buttons) >= 1, f"{len(buttons)} Unpair buttons")
    dev.tap_at(*buttons[-1]["center"])
    run.expect("none paired")
    dev.launch("PhoneActivity", link="real")
    run.expect(w["UNPAIRED"], timeout=90)
    run.tap(w["PAIR"])
    run.expect(w["SCAN_OR_TYPE"])



# ---- conversations against a workstation host (issue #118; not in the default set) ---------------------------------------------------------
# acp_emulator_host.py runs the app's own broker with the fake ACP agent behind the real PhoneListener on this workstation; an emulator
# reaches it at 10.0.2.2, a real device on USB at its own 127.0.0.1 through `adb reverse` (pair_with_host). No model, no quota, nothing on the
# tablet. PBA_SHOTS (a directory) keeps a screenshot of each screen checked, on an emulator whose installed APK is the file PBA_SHOTS_APK (shot_trust.trusted).

def shot_withheld(run):
    """Why a screenshot is not taken now, or None. A note with a useful reason, not the safeguard: no capture can hold a pairing credential because the activities that can show one
    (PairActivity, ScanActivity) are FLAG_SECURE (Ui.secure), which the compositor enforces whatever this code sees. A pairing in progress (run.live_offer) and a screen that shows an
    offer, a code or cannot be read are left alone all the same."""
    if getattr(run, "live_offer", False):
        return "a pairing is in progress"
    nodes = run.dev.read_screen()  # a fresh dump: the last one the scenario read may be a screen ago
    if not nodes:
        return "the screen could not be read"
    for n in nodes:
        if n["desc"] == run.w["QR_DESCRIPTION"] or n["text"].startswith("pba://") or SHORT_CODE.search(n["text"] + " " + n["desc"]):
            return "a pairing offer or a typed code is on the screen"
    return None


def shot(run, name):
    """A screenshot into PBA_SHOTS: emulators only (a physical phone is a person's own, and its screen is never captured here), and only when shot_trust.trusted says the installed
    build protects its pairing windows: the same check screen_walk.py makes. The window checks (shot_trust.pairing_window_up) stay as extra: the capture is refused while a pairing
    window is the resumed or focused one, before AND after screencap, and the PNG is written only when both passed."""
    folder = os.environ.get("PBA_SHOTS")
    if not folder:
        return
    lab = not run.dev.is_emulator() and run.dev.lab
    if not run.dev.is_emulator() and not lab:
        run.note(f"screenshot {name} not taken: this is a physical device")
        return
    if lab and not inside(Path(folder), HERE.parents[1] / "private-artifacts"):
        run.note(f"screenshot {name} not taken: on a lab client PBA_SHOTS must be a folder under private-artifacts/ (a real device can show personal data)")
        return
    ok, why = shot_trust.trusted(run.dev)
    if not ok:
        run.note(f"screenshot {name} withheld: {why}")
        return
    why = shot_withheld(run) or shot_trust.pairing_window_up(run.dev)
    if why:
        run.note(f"screenshot {name} withheld: {why}")
        return
    if lab and not run.dev.top_activity().startswith(run.dev.package + "/"):  # only the client copy's own window, never the launcher, another app or the shade (review of #222)
        run.note(f"screenshot {name} withheld: the client test copy is not the resumed activity")
        return
    if lab:
        status_bar_demo(run.dev)
        data = lab_capture(run.dev)
        if data is None:
            run.note(f"screenshot {name} not taken: the raw capture could not be read")
            return
    else:
        data = subprocess.run(["adb", "-s", run.dev.serial, "exec-out", "screencap", "-p"], stdout=subprocess.PIPE, timeout=30).stdout
    why = shot_trust.pairing_window_up(run.dev) or (None if not lab or run.dev.top_activity().startswith(run.dev.package + "/") else "the client test copy left the front")
    if why:
        run.note(f"screenshot {name} withheld after the capture: {why}")
        return
    Path(folder).mkdir(parents=True, exist_ok=True)
    (Path(folder) / f"{name}.png").write_bytes(data)


PAIRING_FILE = "no_backup/phonelink/pairing.json"


def inside(path, folder):
    """True when `path`, resolved, is `folder` or below it."""
    try:
        path.resolve().relative_to(folder.resolve())
        return True
    except ValueError:
        return False


STATUS_BAR_DP = 48  # the top band blanked on a lab client's captures: Android's status bar is 24 to 48 dp tall; notifications and the clock stay out of the file


def status_bar_demo(dev):
    """Once per run on a lab client: the status bar's demo mode (no notification icons, a fixed clock and battery), with sysui_demo_allowed saved by save_settings
    and put back with the mode turned off by restore_settings. ColorOS may ignore it: the captured band is blanked anyway (lab_capture)."""
    if getattr(dev, "demo_mode", False):
        return
    dev.shell("settings put global sysui_demo_allowed 1")
    for extras in ("-e command enter", "-e command clock -e hhmm 1200", "-e command notifications -e visible false",
                   "-e command battery -e level 100 -e plugged false", "-e command network -e wifi show -e level 4"):
        dev.shell(f"am broadcast -a com.android.systemui.demo {extras}")
    dev.demo_mode = True


def lab_capture(dev):
    """A PNG of the screen from ONE raw `screencap`, with the top STATUS_BAR_DP band painted black, or None when the capture cannot be read."""
    data = subprocess.run(["adb", "-s", dev.serial, "exec-out", "screencap"], stdout=subprocess.PIPE, timeout=30).stdout
    if len(data) < 16:
        return None
    width, height = struct.unpack("<II", data[:8])
    header = len(data) - width * height * 4
    if header not in (12, 16) or width <= 0 or height <= 0:
        return None
    density = re.findall(r"\d+", (dev.shell("wm density").strip().splitlines() or [""])[-1])  # the override when there is one, else the physical density
    band = min(height, -(-STATUS_BAR_DP * (int(density[0]) if density else 480) // 160))
    pixels = bytearray(data[header:])
    pixels[:band * width * 4] = bytes(4) * (band * width)
    return png_rgba(width, height, pixels)


def png_rgba(width, height, pixels):
    """An RGBA PNG (8 bits per channel, no filter) of `pixels`, width x height x 4 bytes."""
    stride = width * 4
    raw = b"".join(b"\x00" + bytes(pixels[row * stride:(row + 1) * stride]) for row in range(height))

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")


# What a run on a person's phone must find and leave: the app's data holds no regular file at all, except under cache/ and code_cache/ (the system and the runtime make those), in its
# credential-encrypted directory AND in its device-protected one (Always on, Linux mode and the vault keep state there; `pm clear` wipes both). A fresh install that was never
# launched has none; a role, a pairing, a sign-in, a database or a task leaves one.
DISPOSABLE = ("cache/", "code_cache/")


def app_state(dev):
    """"absent" when the app is not installed, "empty" when neither of its data directories holds a regular file outside cache/ and code_cache/, a sentence naming what it holds,
    or None when that cannot be told: `pm path` and each `run-as <pkg> find <dir> -type f` are read with their exit status, and a failed or unreadable listing (run-as refusing a
    build that is not debuggable included) is unknown."""
    code, out = dev.adb("shell", f"pm path {dev.package}")
    if "package:" not in out:
        # Absent only when `pm path` itself said so (exit 1, no output) and the package list agrees. A timeout (-1, nothing), an adb error or a refused list is unknown, never "not installed".
        if code == 1 and not out.strip():
            code, out = dev.adb("shell", f"pm list packages {dev.package}")
            if code == 0 and f"package:{dev.package}" not in [line.strip() for line in out.splitlines()]:
                return "absent"
        return None
    held = []
    for root in ("./", f"/data/user_de/0/{dev.package}/"):
        code, out = dev.adb("shell", f"run-as {dev.package} find {root} -type f")
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        if code != 0 or any(not line.startswith(root) for line in lines):
            return None
        held += [line for line in lines if not line[len(root):].lstrip("/").startswith(DISPOSABLE)]
    return f"holds {len(held)} file(s), such as {', '.join(held[:3])}" if held else "empty"


def data_roots(dev):
    return ("./", f"/data/user_de/0/{dev.package}/")


def pairing_pin(dev):
    """The device pin named by the app's own pairing record (`run-as cat no_backup/phonelink/pairing.json`, its "device_pin"), or None when the record cannot be read."""
    code, out = dev.adb("shell", f"run-as {dev.package} cat {PAIRING_FILE}")
    if code != 0:
        return None
    try:
        pin = json.loads(out).get("device_pin")
    except (ValueError, AttributeError):
        return None
    return pin if isinstance(pin, str) and pin else None


def held_files(dev):
    """The regular files of the app's data outside cache/ and code_cache/, in both data directories, as `run-as find` names them. RuntimeError when a listing cannot be read."""
    held = []
    for root in data_roots(dev):
        code, out = dev.adb("shell", f"run-as {dev.package} find {root} -type f")
        if code != 0:
            raise RuntimeError(f"{dev.package} on {dev.serial}: its files under {root} cannot be listed, so none are removed (left for manual cleanup)")
        held += [line for line in (line.strip() for line in out.splitlines()) if line.startswith(root) and not line[len(root):].lstrip("/").startswith(DISPOSABLE)]
    return held


SIGN_IN_PROOF_FILE = "shared_prefs/sign_in_proof.xml"


def proof_pins(dev):
    """The device pins named (as preference keys) by the app's sign-in proof file, or None when it cannot be read or holds none."""
    code, out = dev.adb("shell", f"run-as {dev.package} cat {SIGN_IN_PROOF_FILE}")
    keys = set(re.findall(r'name="([^"]+)"', out)) if code == 0 else set()
    return keys or None


def clear_app(dev):
    """On a physical phone, removes the one file this run can prove it made: the app's pairing record, and only while it names `dev.owned_pin`, the device pin of the workstation host THIS
    run paired with (pair_with_host). Nothing else, ever: an empty preflight is not ownership of what the app holds later (the owner may pair it, choose a role or sign in after admission),
    and a matching pairing is no proof of the rest, so there is no sweep of the data directories. No `pm clear` either (ColorOS refuses it, and it would erase more than the run made).
    The app is stopped and its files listed; none outside cache/ and code_cache/ means nothing to do. With another pairing, none, or no host paired by this run, nothing is deleted. After
    the record is gone, any file that remains is the owner's or unproven: RuntimeError "left for manual cleanup: <files>", which is a FAILED row and exit 1. Keystore keys stay."""
    if not dev.admitted:
        raise RuntimeError(f"{dev.package} on {dev.serial} was not admitted as empty by this run: nothing in it is known to be this run's, so nothing is removed")
    dev.adb("shell", f"am force-stop {dev.package}")
    held = held_files(dev)
    if not held:
        return
    record = f"./{PAIRING_FILE}"
    mine, found = getattr(dev, "owned_pin", None), pairing_pin(dev) if record in held else None
    if mine and found == mine:
        dev.adb("shell", f"run-as {dev.package} rm -f {shlex.quote(record)}")
        # The sign-in proof the app writes when the scripted host reports an agent signed in (PhoneActivity.signInWorked): its entries are keyed by device pin, so a file whose
        # only keys are this run's host pin was made by this run and by nothing else.
        proof = f"./{SIGN_IN_PROOF_FILE}"
        if proof in held and proof_pins(dev) == {mine}:
            dev.adb("shell", f"run-as {dev.package} rm -f {shlex.quote(proof)}")
        held = held_files(dev)
        why = "the pairing record and the sign-in proof of this run's host were removed, and nothing else is proven to be this run's"
    else:
        why = ("this run paired with no host" if not mine else "it holds no readable pairing record" if not found else "its pairing is not with this run's host") + ", so nothing was removed"
    if held:
        raise RuntimeError(f"{dev.package} on {dev.serial} left for manual cleanup: {', '.join(held[:10])}{' and more' if len(held) > 10 else ''} ({why})")


def can_clean(dev):
    """True when `run-as` can write both of the app's data directories: the way clear_app removes what a run leaves."""
    de = f"/data/user_de/0/{dev.package}"
    code, _ = dev.adb("shell", f'run-as {dev.package} sh -c "test -w . && test -w {de}"')
    return code == 0


def admission(dev, names):
    """None when the run may start on `dev`, else why not. An emulator always may. A physical phone only for scenarios in REAL_DEVICE_SCENARIOS and only when the app is not installed or
    holds no state, and `run-as` can write its data directories (unknown, not installed or not cleanable is refused): the run starts on a fresh app and ends by removing the files
    it made (clear_app); the device is marked admitted then. Nothing is changed to find out."""
    if dev.is_emulator():
        return None
    outside = [name for name in names if name not in REAL_DEVICE_SCENARIOS]
    if outside:
        return f"{', '.join(outside)} run on emulators only (they write to shared storage or reset the app); {dev.serial} is not one"
    state = app_state(dev)
    if state is None:
        return f"cannot tell whether {dev.package} on {dev.serial} holds state (is the build debuggable?)"
    if state == "absent":
        return f"{dev.package} is not installed on {dev.serial}: the run does not install it, and a clean-up cannot be guaranteed"
    if state != "empty":
        return f"{dev.package} on {dev.serial} {state}: a run starts on an app with no state"
    if not can_clean(dev):
        return f"{dev.package} on {dev.serial} cannot be cleaned up afterwards (run-as cannot write its data directories)"
    dev.admitted = True
    return None


def lab_admission(dev, names, environ=None):
    """None when the run may start on a lab client with the client test copy (D104), else why not. Nothing is changed to find out. The serial must be one of
    lab_clients(), the run must hold that device's lock (scripts/oppo sets TABLET_LOCK_HELD=1 and TABLET_SERIAL to it: R4), the package must be CLIENT_PACKAGE
    and installed (scripts/oppo install-and-test installs it and checks its sha256), and `run-as` must write its data directories (the copy is emptied with it).
    No scenario of NOT_ON_LAB_DEVICE is admitted: those stay on the emulator track."""
    environ = os.environ if environ is None else environ
    if dev.package != CLIENT_PACKAGE:
        return f"a lab client runs only the client test copy {CLIENT_PACKAGE}, not {dev.package}"
    if dev.serial not in lab_clients():
        return f"{dev.serial} is not a lab client ({', '.join(lab_clients())}): the client test copy runs on emulators and the OPPO only"
    if environ.get("TABLET_LOCK_HELD") != "1" or environ.get("TABLET_SERIAL") != dev.serial:
        return (f"{dev.serial} is used only under its lock: scripts/oppo install-and-test --apk <client-only.apk> --package {CLIENT_PACKAGE} -- "
                "python3 lab/android-auth-lab/phone_client_test.py ...")
    blocked = [name for name in names if name in NOT_ON_LAB_DEVICE]
    if blocked:
        return "the emulator track (D104): " + "; ".join(f"{name} {NOT_ON_LAB_DEVICE[name]}" for name in blocked)
    code, out = dev.adb("shell", f"pm path {dev.package}")
    if code != 0 or "package:" not in out:
        return f"{dev.package} is not installed on {dev.serial}: scripts/oppo install-and-test installs it"
    if not can_clean(dev):
        return f"{dev.package} on {dev.serial}: run-as cannot write its data directories (is the build debuggable?)"
    dev.lab = True
    return None


def empty_client_copy(dev):
    """Removes everything the client test copy holds outside cache/, code_cache/ and the system's lib link, in both data directories, with the app stopped; then
    checks it is empty. Only ever CLIENT_PACKAGE on an admitted lab client: any other package is refused before adb is called. RuntimeError if anything is left."""
    if dev.package != CLIENT_PACKAGE or not dev.lab:
        raise RuntimeError(f"only the client test copy on an admitted lab client is emptied, not {dev.package} on {dev.serial}")
    dev.adb("shell", f"am force-stop {dev.package}")
    de = f"/data/user_de/0/{dev.package}"
    for root, keep in ((".", ("lib", "cache", "code_cache")), (de, ())):
        names = dev.shell(f"run-as {dev.package} ls -a {root}").split()
        gone = [name for name in names if name not in (".", "..") + keep and re.fullmatch(r"[A-Za-z0-9._-]+", name)]
        if gone:
            dev.adb("shell", f"run-as {dev.package} rm -rf " + " ".join(shlex.quote(f"{root}/{name}") for name in gone))
    state = app_state(dev)
    if state != "empty":
        raise RuntimeError(f"the client test copy on {dev.serial} could not be emptied: {state or 'its files cannot be listed'}")


# Settings a run on a lab client may change, read before the run and put back after it (AGENTS.md R5): the status bar's demo mode (screenshots, PBA_SHOTS), and the
# rotation in case a scenario turned it (none of the OPPO's track does: its shell cannot).
LAB_SETTINGS = (("system", "accelerometer_rotation"), ("system", "user_rotation"), ("global", "sysui_demo_allowed"))


def save_settings(dev):
    dev.saved_settings = [(space, key, value if value != "null" else None)
                          for space, key in LAB_SETTINGS for value in [dev.shell(f"settings get {space} {key}").strip()]]


def restore_settings(dev):
    """Puts back every setting save_settings read: its value, or deleted when it was unset. Returns what could not be put back (empty when all were)."""
    if getattr(dev, "demo_mode", False):
        dev.shell("am broadcast -a com.android.systemui.demo -e command exit")
        dev.demo_mode = False
    problems = []
    for space, key, value in dev.saved_settings or ():
        now = dev.shell(f"settings get {space} {key}").strip()
        if (now if now != "null" else None) == value:
            continue  # unchanged: nothing to write (ColorOS refuses `settings put system` from the shell anyway)
        dev.shell(f"settings put {space} {key} {shlex.quote(value)}" if value is not None else f"settings delete {space} {key}")
        now = dev.shell(f"settings get {space} {key}").strip()
        if (now if now != "null" else None) != value:
            problems.append(f"{space} {key} is {now!r}, was {value!r}")
    return problems


def finish_lab(dev):
    """The end of a run on a lab client: the settings put back, then the client test copy uninstalled (D104). Returns what went wrong, as sentences."""
    problems = restore_settings(dev)
    if dev.package != CLIENT_PACKAGE:  # never anything else: the fixture copy and the Play copy on the OPPO stay as they are
        return problems + [f"{dev.package} is not the client test copy: not uninstalled"]
    code, out = dev.adb("shell", f"pm uninstall {CLIENT_PACKAGE}", timeout=120)
    if code != 0 or "Success" not in out:
        problems.append(f"pm uninstall {CLIENT_PACKAGE}: {out.strip()[:200] or 'exit ' + str(code)}")
    return problems


def after_scan_tap(run, ready, patience=25):
    """After a tap on "Scan the code": a fresh install shows the camera explanation ("Not now") first, and on a loaded emulator it can come many seconds late (the first scenario of a
    fresh install stopped at the intro, 27 November 2026: the fixed 2 s wait looked before it came, and the next step then found no "Type the address"). Waits until the explanation is
    there (and taps Not now) or `ready` is; taps "Scan the code" again once if the screen has not moved after a while."""
    w, started, again = run.w, time.monotonic(), False
    while time.monotonic() - started < patience:
        if run.seen(w["NOT_NOW"], scroll=False):
            run.tap(w["NOT_NOW"])
            return
        if run.seen(ready, scroll=False):
            return
        if not again and time.monotonic() - started > 10 and run.seen(w["SCAN_OR_TYPE"], scroll=False):
            again = True
            run.tap(w["SCAN_OR_TYPE"])
        run.dev.sleep(1)


def pair_with_host(run, signed_in=None, extra_args=(), scripts=None, agentd=None, addresses=None):
    """A fresh pairing of the phone side with a new workstation host; the host is returned and must be closed. An emulator reaches the workstation at
    10.0.2.2. A real device on USB reaches it at its own 127.0.0.1 through `adb reverse` of the listener's port and of the pairing offer's two ports
    (the host removes them again when it closes). A real device is admitted by main() (admission) and cleaned by end_host (clear_app: its own files, no `pm clear`); only the scenarios of
    REAL_DEVICE_SCENARIOS are served."""
    import tempfile
    import acp_emulator_host
    import acp_testlib
    w, dev = run.w, run.dev
    real = not dev.is_emulator()
    where = "127.0.0.1" if real else "10.0.2.2"
    if real and not dev.lab and run.scenario not in REAL_DEVICE_SCENARIOS:  # before any change
        raise RuntimeError(f"{run.scenario or 'this scenario'} runs on emulators only: it was refused on {dev.serial}, which is not one")
    # Home leads with the sign-in card until a sign-in has worked (R2-07): the host also reports codex signed in on GET /v1/accounts, so these
    # scenarios start from the task-first home. The fake host has no such adapter, so New task never lists it. --service-state ready: its
    # /v1/health carries a service state, as the app's does, so the device line says "Ready" and not "did not answer yet".
    serve = list(acp_testlib.Server.DEFAULT) + (["--signed-in", signed_in] if signed_in else []) + ["--phone-signed-in", "codex", "--service-state", "ready"] + list(extra_args)
    if scripts:  # sign-in scripts of the fake host: {"codex.login.sh": text}
        folder = tempfile.mkdtemp(prefix="pba-118-logins-")
        for name, text in scripts.items():
            (Path(folder) / name).write_text(text)
        serve += ["--stub-logins", folder]
    addresses = tuple(where if address == "10.0.2.2" else address for address in addresses) if addresses else (where,)  # the workstation as this device reaches it
    host = acp_emulator_host.Host(tempfile.mkdtemp(prefix="pba-118-host-"), addresses=addresses, serve_args=serve, agentd=agentd)
    try:
        if real:
            dev.owned_pin = host.info["pin"]  # what the app's pairing record must name for the clean-up to be this run's
            host.reverse(dev.serial, host.port)  # the listener's own port; the offer's two ports follow once the offer exists
        dev.shell(f"am force-stop {dev.package}")
        if not real or dev.lab:  # a person's phone was admitted with no state: there is nothing to delete; the client test copy is the run's own
            dev.shell(f"run-as {dev.package} rm -f {PAIRING_FILE}")
        dev.launch("PhoneActivity", link="real")
        run.live_offer = True  # a live offer is typed below: screen_walk saves no screenshot until it is used
        run.tap(w["SCAN_OR_TYPE"])
        after_scan_tap(run, w["TYPE_ADDRESS"])
        code, port = host.short_offer()  # the short code and the host's port (D75): since PR #162 the long offer is no longer typed
        if real:
            host.reverse(dev.serial, host.pairing_port, port)
        run.tap(w["TYPE_ADDRESS"])
        address = run.expect(w["ADDRESS_HINT"])
        dev.tap_at(*address["center"])
        dev.sleep(1.5)  # the keyboard opens first: a key typed while it does was seen twice ("110.0.2.2", 24 November 2026)
        dev.type_exact(f"{where}:{port}")
        if real:  # the device's own keyboard may drop or change keys: the box is read back (an address is no secret)
            deadline = time.monotonic() + 15
            while not any(n["text"] == f"{where}:{port}" for n in run.look()):
                if time.monotonic() >= deadline:
                    run.record("the address was typed as given", False, "on screen: " + " | ".join(texts(run.nodes)))
                dev.sleep(0.5)
        dev.hide_keyboard()
        dev.tap_at(*code_field(run)["center"])  # the page moved when the address box opened: find the code boxes again
        dev.sleep(1)
        type_secret(dev, code.replace(" ", ""))  # the sixth digit pairs: there is no button to press
        run.expect("Paired with", timeout=60)
        run.live_offer = False  # used: the offer is gone
        run.expect(w["STATE_CONNECTED"], field="desc", timeout=30)
    except BaseException:
        for end in (lambda: clear_real(run), host.close):  # the app returned to no state first, then the tunnels and the host
            try:
                end()
            except Exception as error:  # the scenario's own failure stays the error; what could not be undone goes into the row
                run.note(f"host cleanup: {error}")
        raise
    return host


def clear_real(run):
    """On a person's phone: the files this run made are removed and the app is checked empty (clear_app). Nothing on an emulator or a lab client, whose copy the run empties itself."""
    if not run.dev.is_emulator() and not run.dev.lab:
        clear_app(run.dev)


def end_host(run, host):
    """The end of a scenario that paired with a workstation host: on a physical phone the app is cleared and checked FIRST, then the host closes (its tunnels, its processes). Both are
    tried whatever happens to the other; a failure of either is a FAILED check with the reason."""
    problems = []
    for end in (lambda: clear_real(run), host.close):
        try:
            end()
        except Exception as error:
            problems.append(f"{type(error).__name__}: {error}")
    if problems:
        run.record("the app was returned to no state and the test host was cleaned up", False, "; ".join(problems))


PASTE_PROBE = "703815"  # a made-up 6-digit code that is no offer's: scan_no_paste pastes it into the boxes, where it is refused


def scenario_pair_code(run):
    """The phone types the short code into six boxes (docs/PHONE_CLIENT.md section 3.1; owner, 24 November 2026, D75; the boxes
    and the pairing with the sixth digit, owner, 27 November 2026) and the address of a workstation host, as on Wi-Fi where the device cannot be
    found by mDNS. Five digits pair nothing; Backspace takes one back; a wrong code says so and Try again opens empty boxes (nothing pasted is taken since D100: scan_no_paste);
    the right code pairs with its sixth digit and no button. With the keyboard up, the boxes and what is said under them stay above it. The code
    is typed, never recorded: the boxes are drawn and the field's description only counts the digits."""
    import tempfile
    import acp_emulator_host
    import acp_testlib
    w, dev = run.w, run.dev
    if not dev.throwaway():
        raise RuntimeError("pair_code pairs the phone with a workstation host: emulators and lab clients only")
    where = "10.0.2.2" if dev.is_emulator() else "127.0.0.1"  # a lab client on USB reaches the workstation through `adb reverse`
    serve = list(acp_testlib.Server.DEFAULT) + ["--phone-signed-in", "codex", "--service-state", "ready"]
    host = acp_emulator_host.Host(tempfile.mkdtemp(prefix="pba-code-host-"), addresses=(where,), serve_args=serve)
    try:
        dev.shell(f"am force-stop {dev.package}")
        dev.shell(f"run-as {dev.package} rm -f no_backup/phonelink/pairing.json")
        dev.launch("PhoneActivity", link="real")
        run.live_offer = True  # a live code is typed below: screen_walk saves no screenshot until it is used
        run.tap(w["SCAN_OR_TYPE"])
        dev.sleep(2)
        if run.seen(w["NOT_NOW"], scroll=False):  # a fresh install: the camera explanation comes first; the code is typed instead
            run.tap(w["NOT_NOW"])
        box = code_field(run)
        expect_digits(run, 0)
        dev.tap_at(*box["center"])
        dev.sleep(1)
        pid = dev.shell(f"pidof {dev.package}").strip()
        resumed = dev.shell("dumpsys activity activities | grep -m1 -E 'topResumedActivity|mResumedActivity'")
        classes = scan_editor_classes(dev.shell("dumpsys input_method"), pid) if dev.package + "/" in resumed and ".ScanActivity" in resumed else None
        run.record("the scanner's code field asks for the number keypad", classes == {2}, "classes " + ",".join(sorted(map(str, classes))) if classes else "no active editor of the scanner")
        type_digits(run, "48291")  # 5 digits: nothing is sent, and the sixth box is still empty
        expect_digits(run, 5)
        run.absent(w["FINDING"])
        dev.shell("input keyevent KEYCODE_ENTER")  # the keyboard's Done on five digits: the sentence that says six are needed
        run.expect("The code has 6 digits, like 482 913.")
        entry_above_keyboard(run, "the five digits and the sentence", w["CODE_FIELD"], "The code has 6 digits")
        dev.shell("input keyevent KEYCODE_DEL")
        expect_digits(run, 4)  # Backspace moves back one box
        dev.shell("input keyevent KEYCODE_DEL KEYCODE_DEL KEYCODE_DEL KEYCODE_DEL")
        expect_digits(run, 0)
        if where == "127.0.0.1":
            host.reverse(dev.serial, host.port)
        code, port = host.short_offer()
        if where == "127.0.0.1":
            host.reverse(dev.serial, host.pairing_port, port)
        run.tap(w["TYPE_ADDRESS"])
        address = run.expect(w["ADDRESS_HINT"])
        dev.tap_at(*address["center"])
        dev.sleep(1.5)  # the keyboard opens first (pair_with_host)
        dev.type_exact(f"{where}:{port}")
        wrong = ("1" if code[0] != "1" else "2") + code[1:]
        dev.tap_at(*code_field(run)["center"])
        type_secret(dev, wrong.replace(" ", ""))  # one of the code's five tries; one digit off the live code, so typed as a secret too; the sixth digit sends it
        run.expect("The code did not match your spare phone or tablet.", timeout=60)
        run.expect_button(w["TRY_AGAIN"])
        run.record("a wrong code stores nothing", host.phones() == [])
        run.record("the keyboard is down while the answer is read", input_shown(dev) is False)
        run.tap(w["TRY_AGAIN"])
        expect_digits(run, 0)  # Try again after a refused code: empty boxes and the keypad
        run.absent_button(w["TRY_AGAIN"])
        run.record("the keypad is up for the next try", input_shown(dev) is True)
        dev.tap_at(*code_field(run)["center"])
        type_secret(dev, code.replace(" ", ""))  # without its space: the field ignores it; the sixth digit pairs, no button to press
        run.expect("Paired with", timeout=60)
        run.live_offer = False  # used: the offer is gone
        run.expect(w["STATE_CONNECTED"], field="desc", timeout=30)
        run.record("the host has the phone", len(host.phones()) == 1)
    finally:
        host.close()


def scan_editor_classes(dump, pid):
    """The input classes (the low 4 bits of inputType: 1 text, 2 number) of the editor the input method is bound to now, or None unless
    that binding is this app's: the current client (`mCurClient=` up to Android 13, `curClient=` later) must be the process `pid` and
    its served view an EditText or the scanner's own CodeField (an EditText that refuses a paste, D100). Kept apart from the history blocks (StartInputHistory and the like, by indentation), whose entries and
    a cached `curEditorInfo` of a cleared client can be stale (critical fix check of #162 at b908de0)."""
    clients = re.findall(r"^\s*(?:mCurClient|curClient)=ClientState\{[^}]*?\b(?:mPid|pid)=(\d+)", dump, re.M)
    if not pid or not clients or set(clients) != {pid} or not re.search(r"^\s*mServedView=(?:android\.widget\.EditText|[\w.]+\.ScanActivity\$CodeField)\{", dump, re.M):
        return None
    classes, skip_below = set(), None
    for line in dump.splitlines():
        indent = len(line) - len(line.lstrip())
        if skip_below is not None:
            if line.strip() and indent <= skip_below:
                skip_below = None
            else:
                continue
        if "History" in line:
            skip_below = indent
            continue
        classes |= {int(v, 16) & 0xF for v in re.findall(r"inputType=0x([0-9a-f]+)", line) if int(v, 16)}
    return classes or None


def type_secret(dev, text):
    """Types a live code into the focused box over adb's stdin (never on a workstation command line, where `ps` shows it; as
    lab/e2e/run.py GuardedDevice.type_secret). The output is not shown: it could echo the text."""
    done = subprocess.run(["adb", "-s", dev.serial, "shell", 'IFS= read -r t; input text "$t"'], input=text + "\n", text=True,
                          capture_output=True, timeout=120)
    if done.returncode != 0:
        raise RuntimeError(f"typing into {dev.serial} failed (exit {done.returncode})")


def type_text(run, text):
    """Types into the focused box: adb's `input text` takes %s for a space."""
    run.dev.type_exact(text.replace(" ", "%s"))


def type_long(run, text, timeout=90):
    """type_text for a long text: `input text` returns before an emulator has delivered every key, and a Send tapped meanwhile sends half a message
    (a truncated @fake directive, "Unterminated string", 24 November 2026). Returns once the box ends with the text's last characters."""
    tail = text[-12:]

    def delivered():
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if any(n["editable"] and n["text"].endswith(tail) for n in run.look()):
                return
            run.dev.sleep(0.5)
        run.record("the typed message reached the box", False, "its end never showed")
    run.dev.type_exact(text.replace(" ", "%s"), settle=delivered)


def scenario_acp_chooser(run):
    """Two or more agents: New task says what it waits for, lists the agents (no message box, no Start), a tap opens that agent's empty
    conversation with the hint, Send, the back arrow and Options; leaving it with nothing written discards it, so the board stays empty."""
    w, dev = run.w, run.dev
    host = pair_with_host(run)
    try:
        run.tap(w["NEW_TASK"])
        run.expect(WHICH_AGENT, timeout=40)
        shot(run, "01-new-task-chooser")
        run.expect("No tasks yet")  # issue #110: no session of any agent yet
        run.expect(w["NOT_SURE_YET"])
        run.absent("Start")
        run.absent(ONE_SHOT_BUTTON)
        run.absent("What should it do?")
        run.tap(TEST_AGENT)
        run.expect(NEW_TASK_HINT, timeout=40)
        run.expect(w["SEND"])
        run.expect(OPTIONS)
        run.expect("Back", field="desc")
        dev.sleep(2)
        shot(run, "02-empty-conversation")
        dev.hide_keyboard()
        run.tap(OPTIONS)
        run.expect("TASK ACTIONS")
        run.expect("Your preferences for this task")
        shot(run, "03-options")
        back(run)
        node = run.expect("Back", field="desc")
        dev.tap_at(*node["center"])  # leaves the empty conversation: it is discarded on the host
        dev.sleep(3)
        dev.launch("AcpBoardActivity")
        run.expect(OPEN_BOARD)
        run.expect("Back", field="desc")
        run.expect(BOARD_EMPTY, timeout=40)
        shot(run, "04-board-empty")
    finally:
        host.close()


def linux_hidden(run):
    """Linux mode is not offered (LinuxMode.OFFERED is false; owner, 20 November 2026, #140 R6-41, #141 R7-09): the made-up device reports its Linux mode and this
    phone is enrolled with it, and still no screen of the phone sees it. New task lists the agents at once (no "Where should it run?", no label, no "i", no Check
    button), the Import screen has no label and no "i" either, and nothing is asked of agentd."""
    import acp_emulator_host
    w, dev = run.w, run.dev
    agentd = acp_emulator_host.FakeAgentd(results={"codex": "signed_in", "pi": "signed_out", "agy": "unknown"}, delay=1.5)
    host = pair_with_host(run, agentd=agentd)
    try:
        run.tap(w["NEW_TASK"])
        run.expect(w["NOT_SURE_YET"], timeout=40)  # the agents of the app's own backend, which the fake host has not confirmed, come straight
        run.expect(TEST_AGENT)  # the list has loaded
        for text, field in ((WHERE_RUN, "text"), (LINUX_LABEL, "text"), ("In the app", "text"), (LINUX_INFO_DESCRIPTION, "desc"), (CHECK_PREFIX, "desc")):
            run.nowhere(text, field)  # the whole page from its top, not only what is in view
        shot(run, "linux-01-hidden")
        back(run)
        run.tap(w["SETTINGS"])
        run.expect(w["LICENCES_NOTE"])
        run.tap(IMPORT_BUTTON)
        run.expect(IMPORT_EXPLAIN_START)
        run.expect(AcpWording_IMPORT_SHOW, timeout=40)  # the form has loaded: the agents and their button come after the explanation
        run.nowhere(LINUX_LABEL)
        run.nowhere(LINUX_INFO_DESCRIPTION, field="desc")
        run.record("nothing at all was asked of the device's Linux mode, not even a read", agentd.calls == [], str(agentd.calls))
        shot(run, "linux-02-import-hidden")
    finally:
        host.close()


def scenario_linux_check(run):
    """Linux mode on New task (D64): the "Where should it run?" choice carries the one label constant and an "i"; the "i" opens "What is Linux
    mode?" with its text and Wikipedia links, and a link opens the phone's browser; the agents of Linux mode are "Not sure yet" with a Check
    button each and NOTHING is asked of the device until the user taps one; a check shows Signed in (and moves the agent up), Not signed in
    (listed apart, not chosen) or "Couldn't check just now" (never a guess); the Import screen has the "i" too. The device is a made-up agentd
    (acp_emulator_host.FakeAgentd), so no VM and no model. While Linux mode is not offered (LinuxMode.OFFERED, false since 20 November 2026) none of
    this is on any screen, and linux_hidden checks that instead."""
    if not linux_offered():
        return linux_hidden(run)
    import acp_emulator_host
    w, dev = run.w, run.dev
    agentd = acp_emulator_host.FakeAgentd(results={"codex": "signed_in", "pi": "signed_out", "agy": "unknown"}, delay=1.5)
    host = pair_with_host(run, agentd=agentd)
    try:
        run.tap(w["NEW_TASK"])
        run.expect(WHERE_RUN, timeout=40)
        run.expect(LINUX_LABEL)
        run.expect("In the app")
        run.absent("Debian)")  # the old label is gone
        run.expect(LINUX_INFO_DESCRIPTION, field="desc")
        shot(run, "linux-01-where")
        node = run.expect(LINUX_INFO_DESCRIPTION, field="desc")
        dev.tap_at(*node["center"])
        run.expect("Technically it is a virtual machine")
        run.expect(LINUX_INFO_HARNESSES)
        run.expect("Read more:")
        for link in ("Virtual machine", "Debian", "Linux", "Agent harness"):
            run.expect_button(link)
        shot(run, "linux-02-modal")
        run.tap("Agent harness")
        dev.sleep(3)
        focus = dev.shell("dumpsys window | grep -m1 mCurrentFocus")
        opened = PACKAGE not in focus
        run.record("a link opens the browser (the emulator may have none: then the screen says so)", opened or run.seen("no browser", scroll=False) is not None,
                   "focus: " + focus.strip())
        if not opened:
            run.note("this emulator has no browser: the link's own message was checked, not a browser")
        else:
            shot(run, "linux-03-browser")
            back(run)
        run.expect("Technically it is a virtual machine")  # back in the app, the modal is still there
        run.tap("CLOSE")
        run.absent("Technically it is a virtual machine")
        run.record("nothing was asked of the device by opening the screen or the modal", not [c for c in agentd.calls if c[0] == "POST"], str(agentd.calls))
        run.tap(LINUX_LABEL)
        run.expect(w["NOT_SURE_YET"], timeout=40)
        run.expect(w["CHECK_NOTE"])
        for name in ("Codex", "Claude Code", "Antigravity", "Pi", "Mistral Vibe"):
            run.expect(CHECK_PREFIX + name, field="desc")
        run.absent(CHECK_PREFIX + "Oh My Pi", field="desc")  # D65: paused
        shot(run, "linux-04-not-sure")
        run.record("still nothing asked: the list only reads what agentd stored", not [c for c in agentd.calls if c[0] == "POST"], str(agentd.calls))
        node = run.expect(CHECK_PREFIX + "Codex", field="desc")
        dev.tap_at(*node["center"])
        run.expect(w["ACCOUNT_CHECKING"], timeout=10)
        shot(run, "linux-05-checking")
        run.expect("Signed in. Checked just now", timeout=30)
        run.expect(CHECK_PREFIX + "Codex", field="desc")  # a result found by a check can be asked again
        run.record("one check, for Codex only", [c for c in agentd.calls if c[0] == "POST"] == [("POST", "/v1/acp/signins/check", "codex")], str(agentd.calls))
        node = run.expect(CHECK_PREFIX + "Pi", field="desc")
        dev.tap_at(*node["center"])
        run.expect("Not signed in. Sign in on ", timeout=30)
        run.expect(w["NOT_SIGNED_IN_GROUP"])
        node = run.expect(CHECK_PREFIX + "Antigravity", field="desc")
        dev.tap_at(*node["center"])
        run.expect(CHECK_FAILED_WORDS, timeout=30)
        shot(run, "linux-06-results")
        back(run)
        run.tap(w["SETTINGS"])
        run.expect(w["LICENCES_NOTE"])  # the owner's sentence, in the first card
        run.tap(IMPORT_BUTTON)
        run.expect(IMPORT_EXPLAIN_START)
        run.expect(LINUX_LABEL, timeout=40)
        run.expect(LINUX_INFO_DESCRIPTION, field="desc")
        shot(run, "linux-07-import")
    finally:
        host.close()


def scenario_acp_use_now(run):
    """R2-16, the real button: on a host with two agents (the fake one and Codex, wired to the fake agent), New task would show the chooser. A Codex
    sign-in that finishes (the host's scripted sign-in) offers "Use this agent now"; its tap opens Codex's empty conversation at once, with no chooser."""
    w, dev = run.w, run.dev
    scripts = {"codex.login.sh": "echo https://example.invalid/sign-in\necho ABCD-EFGH\nsleep 3\nexit 0\n", "codex.status.sh": "exit 0\n"}
    host = pair_with_host(run, extra_args=["--wired", "codex", "--proven", "codex"], scripts=scripts)
    try:
        first = run.expect_any(w["SIGN_IN"], w["TAB_DEVICE"], timeout=40)  # the tab bar is there only once a sign-in has worked; before it the sign-in card is home
        if first == w["SIGN_IN"]:
            run.tap(w["SIGN_IN"])
        else:
            open_device_tab(run)
            run.tap(w["SIGN_INS_TITLE"])
        run.tap(CODEX_OPEN)
        run.tap(w["SIGN_IN_AGAIN"])
        run.expect(w["GUIDE"])
        run.tap(w["GOT_IT_CONTINUE"])
        run.expect(w["SUCCESS_TITLE"], timeout=90)
        run.expect_button(w["USE_NOW"])
        run.tap(w["USE_NOW"])
        run.expect(NEW_TASK_HINT, timeout=90)
        run.absent(WHICH_AGENT)
        run.expect(w["SEND"])
        run.expect(OPTIONS)
        run.expect("Codex")  # the conversation is with the agent that was just signed in
        dev.sleep(2)
        shot(run, "09-use-now-empty-conversation")
        dev.hide_keyboard()
        node = run.expect("Back", field="desc")
        dev.tap_at(*node["center"])  # left unwritten: discarded on the host
        dev.sleep(3)
    finally:
        host.close()


def scenario_acp_direct(run):
    """Exactly one agent signed in: New task opens its empty conversation with no list; the first message runs a turn whose tool block folds
    to one line that says Finished, and whose web link is tappable; the board then lists the task."""
    w, dev = run.w, run.dev
    host = pair_with_host(run, signed_in="test-acp")
    try:
        run.tap(w["NEW_TASK"])
        run.expect(NEW_TASK_HINT, timeout=60)
        run.absent(WHICH_AGENT)
        dev.sleep(2)
        shot(run, "05-direct-empty-conversation")
        box = run.expect(NEW_TASK_HINT)
        dev.tap_at(*box["center"])
        dev.sleep(0.5)
        type_text(run, '@fake {"tool":{"title":"Run make","kind":"execute","content":"built"},"chunks":["See [the site](https://example.com) now."]}')
        dev.hide_keyboard()
        run.tap(w["SEND"])
        run.expect(FINISHED, timeout=40)
        run.expect("Run: Run make")
        run.expect("the site")
        shot(run, "06-turn-folded-tool-link")
        run.tap("Run: Run make")
        run.expect("built")
        shot(run, "07-tool-open")
        node = run.expect("Back", field="desc")
        dev.tap_at(*node["center"])
        dev.sleep(1)
        dev.launch("AcpBoardActivity")
        run.expect(OPEN_BOARD)
        run.expect("Done", timeout=40)
        shot(run, "08-board-with-task")
    finally:
        host.close()


def scenario_acp_screen(run):
    """Issue #125 and D94: on a host whose fake agent has thinking levels (variant full) and takes no photos: Superpowers holds the effort scale with the level
    named and Brain/model info; the '+' attach tray holds 'No photos' and a tap says why; a path of the session's folder is shown in the workspace's words and
    a tap shows the real one; the end of the turn is a 'Finished' line; Superpowers says what freeing the device does and names the folder; extra commands live
    in Superpowers and the '+' tray."""
    w, dev = run.w, run.dev
    no_photos = ["--agent-arg", "--caps", "--agent-arg", '{"promptCapabilities":{"image":false}}']
    host = pair_with_host(run, signed_in="test-acp-full", extra_args=no_photos)  # the harness name's suffix is the fake agent's variant: full has an `effort` thought-level option
    try:
        run.tap(w["NEW_TASK"])
        run.expect(NEW_TASK_HINT, timeout=60)
        run.expect("Test agent (full) \u00b7 Fast", timeout=60)
        dev.hide_keyboard()
        # Effort scale lives inside Superpowers: check the current label, stop description and cost explanation.
        run.tap(OPTIONS)
        run.expect("Effort: Medium")
        run.expect("Step 2 of 3", field="desc")
        run.expect("Higher thinks longer: slower, uses more of your plan.")
        shot(run, "10-effort-popup")
        back(run)
        plus = run.expect("Add photo, file, or command", field="desc")
        dev.tap_at(*plus["center"])
        run.expect("No photos")
        run.tap("No photos")
        run.expect("can't look at photos")
        shot(run, "10-conversation-empty-levels-no-photos")
        work = sorted(Path(host.server.dir).glob("acp/sessions/*/work"))
        run.record("the host made the session's folder", len(work) == 1, str(work))
        folder = str(work[0])
        box = run.expect(NEW_TASK_HINT)
        dev.tap_at(*box["center"])
        dev.sleep(0.5)
        directive = {"tool": {"title": "Read " + folder + "/AGENTS.md", "kind": "read", "content": "built", "locations": [{"path": folder + "/AGENTS.md", "line": 3}]},
                     "chunks": ["Context\n- " + folder + "/AGENTS.md\nAll done."], "commands": [{"name": "review", "description": "Look it over"}],
                     "turn_usage": {"inputTokens": 5800, "outputTokens": 657, "totalTokens": 6457, "cachedReadTokens": 28000}}
        type_text(run, "@fake " + json.dumps(directive, separators=(",", ":")))
        dev.hide_keyboard()
        run.tap(w["SEND"])
        run.expect("Workspace \u203a This task \u203a AGENTS.md", timeout=40)  # the agent's text, the path in the workspace's words
        run.expect("Finished \u00b7", timeout=40)  # the end of the turn is a line of its own
        shot(run, "11-conversation-finished")
        run.nowhere("Last turn:")  # the turn's token counts are not in the conversation (owner, 27 November 2026)
        run.tap("Workspace \u203a This task \u203a AGENTS.md")
        run.expect("Where this is")
        run.expect(folder + "/AGENTS.md", field="text")  # the real path, one tap away (the dialog; the sent message is hidden behind it)
        shot(run, "12-real-path")
        back(run)  # the dialog's buttons are drawn in capitals; Back closes it
        run.tap("Read: Read AGENTS.md")  # the tool block's line shows the path in the task's own words
        run.expect("AGENTS.md:3")
        shot(run, "13-tool-open")
        if dev.is_emulator():  # the same screen on its side: the bar must still leave the conversation room (the OPPO's shell cannot lock the rotation)
            dev.rotate("lock 1")
            try:
                dev.sleep(2.5)
                run.expect(OPTIONS)
                run.expect("AGENTS.md:3")
                shot(run, "15-landscape-tool-open")
                dev.sleep(1)
                shot(run, "16-landscape-finished")
            finally:
                dev.rotate("free")
                dev.sleep(2)
        run.tap(OPTIONS)
        run.tap("Extra commands")
        run.expect("Optional shortcuts")
        back(run)
        run.tap(OPTIONS)
        run.expect("Where this task works")
        run.expect("Your conversation is kept, and it continues when you come back.", field="desc")
        run.absent("Pause session")
        run.expect("Usage")  # the turn's token counts live here instead
        run.expect("Last turn: 5.8k in, 657 out, 28.0k from cache")
        shot(run, "14-options")
        back(run)
    finally:
        host.close()


def scenario_acp_approvals(run):
    """Owner, 27 November 2026: an approved command is one folded line, not the whole shell command in italics. Three
    turns each ask permission for a multi-line command (the tool's title is "bash"; the command is its rawInput, as Claude and Codex send it; the last one is
    taller than the screen); after Allow this once, Allow until the task ends and Don't allow the conversation shows "Allowed once", "Allowed until the task
    ends" and "Denied", never "You chose" or the command anywhere on the page. A tap on the newest line, at the bottom of the page, opens the command and keeps
    the line in view with the start of the command under it (review of #191: the page used to jump to the end); a second tap folds it. The turn's "Finished" line
    carries no token counts; Options has them under "Usage"."""
    w, dev = run.w, run.dev
    host = pair_with_host(run, signed_in="test-acp")
    try:
        run.tap(w["NEW_TASK"])
        run.expect(NEW_TASK_HINT, timeout=60)
        usage = {"inputTokens": 5800, "outputTokens": 657, "cachedReadTokens": 28000}
        session = {"optionId": "allow-session", "name": "Allow for the session", "kind": "allow_always"}
        tall = "cd books\n" + "\n".join("echo step-%02d" % n for n in range(30))
        asks = [("Allow this once", "Allowed once", ["allow_once", "reject_once"], "cd books\nsort -u n0.txt\nwc -l n0.txt"),
                ("Allow until the task ends", "Allowed until the task ends", [session, "reject_once"], "cd books\nsort -u n1.txt\nwc -l n1.txt"),
                ("Don't allow", "Denied", ["allow_once", "reject_once"], tall)]
        for index, (button, head, options, command) in enumerate(asks):
            box = run.expect(NEW_TASK_HINT if index == 0 else "Message to the agent", field="text" if index == 0 else "desc")
            dev.tap_at(*box["center"])
            dev.sleep(0.5)
            permission = {"title": "bash", "tool_call": {"rawInput": {"command": command}}, "options": options,
                          "then": {"allowed": "Done %d." % index, "rejected": "Skipped %d." % index}}
            type_long(run, "@fake " + json.dumps({"permission": permission, "turn_usage": usage}, separators=(",", ":")), timeout=180)
            dev.hide_keyboard()
            run.tap(w["SEND"])
            run.expect(button, timeout=60)
            if index == 0:
                shot(run, "20-approval-card")
            run.tap(button)
            run.expect("Finished \u00b7", timeout=40)
            run.expect("\u25b8 " + head)
        run.nowhere("You chose")  # swept from the top of the page; an unreadable screen fails
        run.nowhere("Last turn:")
        run.nowhere("sort -u n0.txt\nwc -l")  # the command's own lines are folded away (the sent message holds the command in one line, with a typed "\\n")
        run.nowhere("echo step-00\necho step-01")
        shot(run, "21-approvals-folded")
        run.tap("\u25b8 Denied")  # the newest line, at the bottom: it opens in place
        dev.sleep(1.5)
        line, start = run.seen("\u25be Denied", scroll=False), run.seen("cd books\necho step-00", scroll=False)
        run.record("the opened line and the start of its command are in view, not scrolled past", bool(line and start and start["bounds"][1] >= line["bounds"][1]),
                   "on screen: " + " | ".join(texts(run.nodes)))
        shot(run, "22-approval-open")
        run.tap("\u25be Denied")
        run.expect("\u25b8 Denied")
        run.nowhere("echo step-00\necho step-01")
        run.tap("\u25b8 Allowed once")
        run.expect("cd books\nsort -u n0.txt\nwc -l n0.txt")  # the whole command, one tap away
        run.tap("\u25be Allowed once")
        run.expect("\u25b8 Allowed once")
        run.nowhere("sort -u n0.txt\nwc -l")
        run.tap(OPTIONS)
        run.expect("Usage")
        run.expect("Last turn: 5.8k in, 657 out, 28.0k from cache")
        shot(run, "23-options-usage")
    finally:
        host.close()


def scenario_acp_thought_picture(run):
    """A large picture inside an agent_thought_chunk is stored by the host; opening the thought shows it (the open row showed only the words)."""
    w, dev = run.w, run.dev
    words = load_wording(HERE / "src" / "AcpWording.java")

    def no_picture(label):
        """The folded thought has no picture card of any kind: the thumbnail, loading, could-not-get, stored-on-the-device and too-large lines are each looked for
        in the same dump, so a card that changes from one to another between two sweeps cannot slip through. A readable dump is required."""
        forms = [(words["AGENT_IMAGE"], "desc"), ("Getting the picture from", "text"), ("Could not get the picture from", "text"),
                 ("A picture (", "text"), (words["IMAGE_NOT_SHOWN"], "text")]
        for _ in range(3):  # a few dumps a moment apart: a card mounted late still shows
            before = run.empty_reads
            run.look()
            shown = [text for text, field in forms if find(run.nodes, text, field)]
            run.record(f"{label}: no picture card (thumbnail or placeholder) in one dump", not shown and run.empty_reads == before and bool(run.nodes),
                       ("shows " + " | ".join(shown) + " ; " if shown else "") + "on screen: " + " | ".join(texts(run.nodes)))
            dev.sleep(1)
    host = pair_with_host(run, signed_in="test-acp-full")
    try:
        run.tap(w["NEW_TASK"])
        box = run.expect(NEW_TASK_HINT, timeout=60)
        dev.tap_at(*box["center"])
        dev.sleep(0.5)
        type_text(run, '@fake {"thought":"Sketching the idea","picture":{"kind":"agent_thought_chunk","edge":400},"chunks":["The sketch is done."]}')
        dev.hide_keyboard()
        run.tap(w["SEND"])
        run.expect("The sketch is done.", timeout=40)
        run.expect("Finished \u00b7", timeout=40)  # the picture comes after the message in the fake's turn: only the end of the turn says it has arrived
        no_picture("folded")  # the thought is folded (a readable screen is required)
        node = run.expect(words["SHOW_THOUGHT"], field="desc")
        dev.tap_at(*node["center"])
        dev.sleep(1)
        run.expect("Sketching the idea")
        run.expect(words["AGENT_IMAGE"], field="desc", timeout=40)  # a stored picture: fetched from the host once its card is on screen
        run.absent(words["IMAGE_NOT_SHOWN"])
        shot(run, "01-thought-picture")
        node = run.expect(words["HIDE_THOUGHT"], field="desc")  # folding it again takes the picture away
        dev.tap_at(*node["center"])
        dev.sleep(1)
        no_picture("re-folded")
    finally:
        host.close()


def scenario_acp_big_picture(run):
    """A real phone link reaches messages after a fake adapter returns an image larger than a JSON reply."""
    w, dev = run.w, run.dev
    host = pair_with_host(run, signed_in="test-acp-full", extra_args=["--max-frame-bytes", str(8 << 20)])
    try:
        run.tap(w["NEW_TASK"])
        box = run.expect(NEW_TASK_HINT, timeout=60)
        dev.tap_at(*box["center"])
        dev.sleep(0.5)
        type_text(run, '@fake {"output_images":true}')
        dev.hide_keyboard()
        run.tap(w["SEND"])
        run.expect("The pictures are ready.", timeout=40)
        picture = load_wording(HERE / "src" / "AcpWording.java")["AGENT_IMAGE"]
        run.expect(picture, field="desc")
        deadline = time.monotonic() + 40  # the large one is a stored picture: the card fetches it from the host once it is on screen, so it shows as a picture too
        while sum(1 for n in run.look() if n["desc"] == picture) < 2 and time.monotonic() < deadline:
            dev.sleep(POLL_S)
        run.record("both pictures show, the large one fetched from the host", sum(1 for n in run.nodes if n["desc"] == picture) >= 2, "on screen: " + " | ".join(texts(run.nodes, 20)))
        run.absent(load_wording(HERE / "src" / "AcpWording.java")["IMAGE_NOT_SHOWN"])
        run.expect("Finished \u00b7")
        shot(run, "01-big-picture-finished")
        dev.launch("AcpBoardActivity")
        run.expect("Done", timeout=40)
    finally:
        host.close()


def scenario_acp_continue(run):
    """D79: Continue in the Claude app on a workstation host whose fake agent answers /remote-control as the Claude adapter does (FAKE_ACP_RC=ok). The one explanation comes before the first
    task; the task says it is shown in the Claude app; a turn typed there (the fake agent plays one from a file in its store) closes the box and gives it back at the end; Off and On."""
    w, dev = run.w, run.dev
    previous = os.environ.get("FAKE_ACP_RC")
    os.environ["FAKE_ACP_RC"] = "ok"
    host = None
    try:
        host = pair_with_host(run, signed_in="claude", extra_args=["--wired", "claude", "--proven", "claude"])
        store = Path(host.server.dir) / "fake-agent-store"
        run.tap(w["NEW_TASK"])
        run.expect(CONTINUE_TITLE, timeout=60)  # one agent is signed in, so New task would open its conversation: the explanation comes first
        run.expect("Claude keeps a copy of the conversation")
        run.expect("it does not delete what Claude already holds")
        shot(run, "20-continue-explained")
        run.tap(run.expect_any("Keep it on", "KEEP IT ON"))
        run.expect(NEW_TASK_HINT, timeout=60)
        calls = store / "rc-calls.txt"
        asked = lambda: [word for word in (calls.read_text().split() if calls.exists() else []) if word in ("connect", "off")]  # what the fake agent was asked, in order
        def wait_calls(expected, what):
            deadline = time.monotonic() + 30
            while asked() != expected and time.monotonic() < deadline:
                dev.sleep(0.5)
            run.record(what, asked() == expected, str(asked()))
        def expect_continue_in_options(text, timeout=30):
            deadline = time.monotonic() + timeout
            while True:
                run.tap(OPTIONS)
                if run.seen(text, sheet=True):  # scrolls inside the sheet: the Claude app tile can sit below its fold
                    run.record(f"shows {text[:70]!r}", True)
                    return
                if time.monotonic() >= deadline:
                    run.expect(text, timeout=1)  # records the failure (or, if it now shows after all, the pass) and ends the helper
                    return
                if run.seen(OPTIONS_CLOSE, field="desc", scroll=False):  # Back on a sheet that is already gone would leave the task
                    back(run)
                dev.sleep(1.5)
        wait_calls(["connect"], "the host asked the adapter once to connect")
        expect_continue_in_options(CONTINUE_CONNECTED)
        shot(run, "21-continue-connected")
        back(run)
        # a turn typed in the Claude app
        (store / "native-turn.json").write_text(json.dumps({"text": "typed in the app", "directive": {"chunks": ["one ", "two ", "three ", "four ", "five ", "six "], "delay": 1.5}}))
        run.expect(CONTINUE_WATCHING, timeout=40)
        run.expect(CONTINUE_WATCHING_HINT)
        shot(run, "22-continue-app-has-the-turn")
        deadline = time.monotonic() + 90
        while run.seen(CONTINUE_WATCHING, scroll=False) and time.monotonic() < deadline:
            dev.sleep(1.5)
        run.absent(CONTINUE_WATCHING)
        shot(run, "23-continue-phone-has-it-back")
        # Off and On
        run.tap(OPTIONS)
        run.tap("Turn off")
        wait_calls(["connect", "off"], "the host asked to disconnect")
        expect_continue_in_options("Not shown in the Claude app")
        run.expect("Turn on")
        shot(run, "24-continue-off")
        run.tap("Turn on")
        wait_calls(["connect", "off", "connect"], "the host asked to disconnect and then to connect again")
        expect_continue_in_options(CONTINUE_CONNECTED)
        back(run)
    finally:
        if previous is None:
            os.environ.pop("FAKE_ACP_RC", None)
        else:
            os.environ["FAKE_ACP_RC"] = previous
        if host is not None:
            host.close()


# ---- what the agent made: the Files screen, open, save, share (backlog §37 Builds 1 and 2; emulators only, not in the default set) ---------

FILES_OPEN_MESSAGE = "Here are chart.png and report.pdf."
FILES_OPEN_NAMES = ["chart.png", "report.pdf", "data.xlsx", "\u62a5\u544a \u00e9.txt", "a.md"]  # what the line "Changed this turn" holds (the folded and the dot file are left out)


def chart_png():
    """A 120 x 80 PNG of four bars, made here (the fake agent copies it into the task's folder)."""
    bars = [((0x2f, 0x7d, 0x4f), 30), ((0xc0, 0x62, 0x2f), 55), ((0x3f, 0x6a, 0xa8), 40), ((0xa8, 0x43, 0x3a), 70)]
    rows = b"".join(b"\x00" + b"".join(bytes(colour if 80 - y <= height else (255, 255, 255)) * 30 for colour, height in bars) for y in range(80))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 120, 80, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b"")


def report_pdf():
    """A one-page PDF (Helvetica text, a correct cross-reference table), the smallest thing PdfRenderer draws."""
    stream = b"BT /F1 20 Tf 20 60 Td (Sminarium report) Tj ET"
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
               b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 240 120]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
               b"<</Length %d>>\nstream\n" % len(stream) + stream + b"\nendstream", b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    table = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return out + b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, table)


def files_open_directive(folder):
    """The fake agent's turn: it copies the three binary files made in `folder` into the task's folder, writes four text files (one with a UTF-8 name, one
    in a generated folder, one dot file) and sends a message that names two of them. Short on purpose: the directive is typed into the phone key by key."""
    made = {"report.pdf": report_pdf(), "chart.png": chart_png(), "data.xlsx": b"PK\x03\x04 not a real workbook"}
    files = {}
    for name, data in made.items():
        (Path(folder) / name).write_bytes(data)
        files[name] = {"copy": str(Path(folder) / name)}
    files.update({"notes/\u62a5\u544a \u00e9.txt": "A file with a UTF-8 name.", "notes/deep/a.md": "A note, deeper.", "node_modules/x/index.js": "x", ".env": "TOKEN=not-a-real-one"})
    return {"write": files, "chunks": [FILES_OPEN_MESSAGE]}


def system_chooser(dev, shown, timeout=15):
    """The focused or resumed screen's name when it is Android's chooser or resolver (`shown`), or "" when it is not; waits for that state."""
    deadline = time.monotonic() + timeout
    while True:
        out = dev.shell("dumpsys activity activities | grep -iE 'resumedactivity|focusedapp'; dumpsys window | grep -E 'mCurrentFocus|mFocusedWindow'")
        found = re.search(r"\S*(?:Chooser|Resolver)Activity\S*", out)
        if bool(found) == shown or time.monotonic() >= deadline:
            return found.group(0) if found else ""
        dev.sleep(1)


def leave_chooser(run, tries=3, back_to=None):
    """Back out of Android's chooser until it is gone. On Android 17 one Back can leave the share sheet up (acp_files_open at 86dfdaf, 25 November 2026: the next tap
    on "data.xlsx" hit the sheet's header); a chooser still up after `tries` Backs is a failed check. `back_to` (an activity's name, e.g. "AcpImageActivity"): the screen the share
    was started from. After one Back this waits for it to be the resumed one. Where the chooser's launcher (com.android.intentresolver/.ChooserActivityLauncher, a trampoline) stays on
    top (27 November 2026, API 37: a second Back then closed the launcher AND the viewer under it, leaving the Files list), the resolver's process is stopped instead of another Back
    (an emulator's system app, nothing of ours), which hands the screen back to the activity under it."""
    if back_to:
        back(run)
        deadline = time.monotonic() + 8
        while True:
            top = run.dev.shell("dumpsys activity activities | grep -iE 'resumedactivity'").strip()
            if back_to in top:
                return
            if time.monotonic() >= deadline:
                break
            run.dev.sleep(1)
        run.note(f"after Back the chooser's screen stayed on top ({top[:120]}): the resolver is stopped so that {back_to} comes back")
        run.dev.shell("am force-stop com.android.intentresolver")
        run.dev.sleep(2)
        return
    for number in range(tries):
        back(run)
        if not system_chooser(run.dev, False, timeout=3):
            return
    run.record("the system chooser closes on Back", False, system_chooser(run.dev, False, timeout=1))


MEDIA_ROW = re.compile(r"_id=(\d+), _display_name=(.*), relative_path=(.*)$")


def media_rows(dev, uri):
    """{_id: (display name, relative_path)} of the published rows of a MediaStore collection (`content query` does not list rows still pending). A query that failed
    (a non-zero exit, a refusal, any answer that is neither rows nor the empty answer) raises: an empty baseline taken from a failed query would let an earlier run's row count as new."""
    code, out = dev.adb("shell", f"content query --uri {uri} --projection _id:_display_name:relative_path")
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    rows = {}
    for line in lines:
        found = MEDIA_ROW.search(line)
        if found:
            rows[found.group(1)] = (found.group(2), found.group(3))
    unreadable = [line for line in lines if not line.startswith("Row:") and "No result found" not in line]
    if code != 0 or unreadable or (lines and not rows and not all("No result found" in line for line in lines)):
        raise RuntimeError(f"the MediaStore query of {uri} failed (exit {code}): " + " | ".join(lines)[:160])
    return rows


def content_bytes(dev, uri):
    """The bytes `content read` gives for a content URI (binary-clean through exec-out); None when it failed. `content` prints a provider's refusal on stdout and
    exits 0 (Android 11 refuses the shell a row another app owns): that is a failure too, not the row's bytes."""
    done = subprocess.run(["adb", "-s", dev.serial, "exec-out", "content", "read", "--uri", uri], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60, stdin=subprocess.DEVNULL)
    return done.stdout if done.returncode == 0 and not done.stdout.startswith(b"Error while accessing provider") else None


def shared_file_bytes(dev, where, shown):
    """The bytes of a published row read by its path in shared storage (the shell may read it there when the provider refuses it the row); None when it failed."""
    done = subprocess.run(["adb", "-s", dev.serial, "exec-out", "cat", f"/storage/emulated/0/{where.rstrip('/')}/{shown}"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60, stdin=subprocess.DEVNULL)
    return done.stdout if done.returncode == 0 else None


def saved_fresh(dev, uri, name, folder, before, expected, timeout=20):
    """(detail, ok): a row published by THIS save (its _id was not in `before`) named `name` (or `name (n)`, which the system makes of a name that was taken by an earlier run) under
    `folder`, whose bytes equal `expected`. A row of an earlier run never counts: it is the bytes that were just written that are compared."""
    stem, dot, extension = name.rpartition(".")
    pattern = re.compile(re.escape(stem) + r"( \(\d+\))?" + re.escape(dot + extension))
    deadline = time.monotonic() + timeout
    detail = "no new row"
    while True:
        for row_id, (shown, where) in sorted(media_rows(dev, uri).items(), key=lambda item: int(item[0])):
            if row_id in before or not pattern.fullmatch(shown) or where.rstrip("/") != folder.rstrip("/"):  # the exact folder: not Pictures/Sminarium-old/ or a folder inside it
                continue
            data = content_bytes(dev, f"{uri}/{row_id}")
            if data is None:
                data = shared_file_bytes(dev, where, shown)
            detail = f"row {row_id} {shown} in {where}: " + ("unreadable" if data is None else f"{len(data)} bytes sha256 {hashlib.sha256(data).hexdigest()[:16]}, expected {len(expected)} bytes sha256 {hashlib.sha256(expected).hexdigest()[:16]}")
            if data == expected:
                return detail, True
        if time.monotonic() >= deadline:
            return detail, False
        dev.sleep(1)


def rgb_rows(data):
    """(width, rows, opaque) of a PNG: each row as RGB bytes (the alpha of an RGBA picture dropped), and whether every alpha is 255."""
    width, _, channels, rows = png_rows(data)
    if channels == 3:
        return width, [bytes(row) for row in rows], True
    return width, [bytes(b for i, b in enumerate(row) if i % 4 != 3) for row in rows], all(a == 255 for row in rows for a in row[3::4])


def saved_stitched(dev, uri, name, folder, before, tiles, timeout=30):
    """(detail, ok): a row published by THIS save named `name` under `folder` that is ONE picture made of `tiles` (PNG bytes, from the top) one under the other: the width of the
    tiles, the sum of their heights, and every pixel the tile's own. A row of an earlier run never counts."""
    wanted_rows, width = [], None
    for tile in tiles:
        tile_width, rows, _ = rgb_rows(tile)
        width = tile_width if width is None else width
        wanted_rows += rows
    stem, dot, extension = name.rpartition(".")
    pattern = re.compile(re.escape(stem) + r"( \(\d+\))?" + re.escape(dot + extension))
    deadline = time.monotonic() + timeout
    detail = "no new row"
    while True:
        for row_id, (shown, where) in sorted(media_rows(dev, uri).items(), key=lambda item: int(item[0])):
            if row_id in before or not pattern.fullmatch(shown) or where.rstrip("/") != folder.rstrip("/"):
                continue
            data = content_bytes(dev, f"{uri}/{row_id}")
            if data is None:
                data = shared_file_bytes(dev, where, shown)
            if data is None:
                detail = f"row {row_id} {shown} in {where}: unreadable"
                continue
            got_width, got_rows, opaque = rgb_rows(data)
            detail = f"row {row_id} {shown} in {where}: {got_width}x{len(got_rows)}, expected {width}x{len(wanted_rows)}, opaque {opaque}"
            if got_width == width and got_rows == wanted_rows and opaque:
                return detail, True
        if time.monotonic() >= deadline:
            return detail, False
        dev.sleep(1)


def names_between(nodes, low, high, candidates):
    """The `candidates` named by a text or a description (a chip's "name, size. Open") between two nodes of one screen, top to bottom."""
    top, bottom = low["bounds"][3], high["bounds"][1]
    return [name for name in candidates if any(top <= n["bounds"][1] < bottom and (n["text"] == name or n["desc"].startswith(name + ", ")) for n in nodes)]


def tap_desc(run, description):
    """A control that has no text of its own (or whose text is a glyph) and is named by its description: the crumbs, the clear button, a row's menu."""
    node = run.expect(description, field="desc")
    run.dev.tap_at(*node["center"])
    run.dev.sleep(0.8)


def tap_button(run, text):
    """A dialog's button, drawn in capitals on some Android versions: found by either spelling."""
    run.tap(run.expect_any(text, text.upper()))


def scenario_acp_files_open(run):
    """Backlog §37 Builds 1 and 2 (docs/PHONE_CLIENT.md 6.5A, 6.5B) on a workstation host whose fake agent writes seven files in one turn (files_open_directive):
    the line under "Finished"; the Files screen (what the agent pointed to, folders first with counts, the folded generated folder, breadcrumbs, search with the
    parent folder, the dot file never listed); report.pdf in the PDF view; chart.png in the zoom viewer with Save to Pictures/Sminarium and Share to the system's
    chooser; data.xlsx, which nothing on a stock image opens, in the sheet with Save and Share (saved to Download/Sminarium). Android's `input text` cannot type
    the Chinese name: the app's own "Copy name" puts it on the clipboard and the search box takes it from there."""
    w, dev = run.w, run.dev
    aw = load_wording(HERE / "src" / "AcpWording.java")
    fw = load_wording(HERE / "src" / "AcpFilesWording.java")
    caps = str.upper  # the Files screen draws its section titles in capitals
    name_cn = FILES_OPEN_NAMES[3]
    fixtures = tempfile.mkdtemp(prefix="pbaf-")
    host = pair_with_host(run, signed_in="test-acp-full")
    try:
        run.tap(w["NEW_TASK"])
        box = run.expect(NEW_TASK_HINT, timeout=60)
        dev.tap_at(*box["center"])
        dev.sleep(0.5)
        type_long(run, "@fake " + json.dumps(files_open_directive(fixtures), separators=(",", ":")))  # ASCII only: the Chinese name is a \u escape the host decodes
        dev.hide_keyboard()
        run.tap(w["SEND"])
        run.expect("Finished \u00b7", timeout=90)
        work = sorted(Path(host.server.dir).glob("acp/sessions/*/work"))
        on_disk = sorted(str(p.relative_to(work[0])) for p in work[0].rglob("*") if p.is_file()) if len(work) == 1 else []
        run.record("the agent's files are in the session's folder", len(work) == 1 and len(on_disk) >= 7 and ".env" in on_disk and name_cn in "".join(on_disk), str(on_disk))
        run.look()
        run.record("the agent's message names chart.png and report.pdf", any(n["text"] == FILES_OPEN_MESSAGE for n in run.nodes))

        # 1. the line under "Finished"
        run.expect(fw["CHANGED_LINE_LABEL"], timeout=40)
        chips = sorted(n["desc"].split(", ")[0] for n in run.look() if n["desc"].endswith(". Open"))
        run.record("the line holds the five openable files, not the folded folder or the dot file", chips == sorted(FILES_OPEN_NAMES), str(chips))
        shot(run, "01-finished-changed-chips")

        # 2. the Files screen
        run.tap(OPTIONS)
        run.tap(aw["OP_FILES"])
        run.expect(fw["TITLE"], timeout=30)
        run.expect(caps(fw["POINTED"]), timeout=30)
        nodes = run.look()
        heads = [find(nodes, caps(fw[key])) for key in ("POINTED", "CHANGED", "BROWSE")]
        run.record("the screen shows 'pointed', 'changed this turn' and 'browse' in that order", all(heads) and heads[0]["bounds"][1] < heads[1]["bounds"][1] < heads[2]["bounds"][1],
                   "on screen: " + " | ".join(texts(nodes, 30)))
        pointed = names_between(nodes, heads[0], heads[1], FILES_OPEN_NAMES)
        run.record("'The agent pointed you to these' holds chart.png and report.pdf", sorted(pointed) == ["chart.png", "report.pdf"], str(pointed))
        changed = names_between(nodes, heads[1], heads[2], FILES_OPEN_NAMES)
        run.record("'Changed this turn' holds the other three", sorted(changed) == sorted(["data.xlsx", name_cn, "a.md"]), str(changed))
        shot(run, "02-files-top")
        run.expect("Folder notes, 2 files", field="desc")  # the folder first, with its recursive count
        run.expect(fw["SHOW_GENERATED"])
        run.expect("1 hidden: node_modules")
        nodes = run.look()
        positions = [(find(nodes, "Folder notes, 2 files", "desc") or {"bounds": (0, 0, 0, -1)})["bounds"][1],
                     (find(nodes, fw["SHOW_GENERATED"]) or {"bounds": (0, 0, 0, -1)})["bounds"][1]]
        first_file = min((n["bounds"][1] for n in nodes if n["text"] in ("chart.png", "report.pdf", "data.xlsx") and n["bounds"][1] > heads[2]["bounds"][3]), default=-1)
        if first_file < 0:  # the files of the folder are below the fold: one page down
            dev.swipe(up=True)
            dev.sleep(0.5)
            shot(run, "02-files-below")
        run.record("the folder comes first, then the folded generated row, then the files", 0 <= positions[0] < positions[1] and (first_file < 0 or positions[1] < first_file), str(positions + [first_file]))
        run.nowhere(".env")
        run.nowhere("index.js")

        # 3. the search: the generated folder is out of it until shown
        search = run.expect(fw["SEARCH_HINT"])
        dev.tap_at(*search["center"])
        dev.sleep(1.5)
        type_text(run, "index")
        dev.hide_keyboard()
        run.expect("No files match")
        run.expect(fw["GENERATED_NOT_SEARCHED"])
        shot(run, "03-search-generated-hidden")
        tap_desc(run, fw["CLEAR_SEARCH"])
        run.expect(fw["SHOW_GENERATED"])
        run.tap(fw["SHOW_GENERATED"])
        run.expect(fw["HIDE_GENERATED"], timeout=30)
        run.expect("Folder node_modules, 1 file", field="desc")
        shot(run, "04-generated-shown")
        search = run.expect(fw["SEARCH_HINT"])
        dev.tap_at(*search["center"])
        dev.sleep(1.5)
        type_text(run, "index")
        dev.hide_keyboard()
        run.expect("index.js", timeout=20)
        run.expect("\U0001F4C1 node_modules/x")  # the parent folder under a search result
        shot(run, "05-search-finds-generated")
        tap_desc(run, fw["CLEAR_SEARCH"])
        run.tap(fw["HIDE_GENERATED"])
        run.expect(fw["SHOW_GENERATED"])  # folded again, with no second request
        search = run.expect(fw["SEARCH_HINT"])
        dev.tap_at(*search["center"])
        dev.sleep(1.5)
        type_text(run, "env")
        dev.hide_keyboard()
        run.expect("No files match")
        tap_desc(run, fw["CLEAR_SEARCH"])

        # 4. the breadcrumb into notes and back; Copy name puts the Chinese name on the clipboard
        run.tap("notes")
        run.expect(caps(fw["IN_FOLDER"]))
        run.expect("Go to " + fw["ROOT"], field="desc")  # the root crumb is a link; the folder's own is the bold last part
        run.expect(name_cn)
        run.expect("Folder deep, 1 file", field="desc")
        shot(run, "06-folder-notes")
        tap_desc(run, fw["ROW_MENU"])  # the only file here is the Chinese-named one
        run.tap(fw["MENU_COPY_NAME"])
        dev.sleep(1)
        run.tap("deep")
        run.expect("a.md")
        run.expect("Go to notes", field="desc")
        shot(run, "07-folder-deep")
        tap_desc(run, "Go to notes")
        run.expect(name_cn)
        run.expect("Go to " + fw["ROOT"], field="desc")
        tap_desc(run, "Go to " + fw["ROOT"])
        run.expect(caps(fw["BROWSE"]))
        run.tap("notes")
        run.expect(caps(fw["IN_FOLDER"]))
        back(run)  # Back goes up one folder
        run.expect(caps(fw["BROWSE"]))

        # 5. the search finds the Chinese name, with its parent folder
        search = run.expect(fw["SEARCH_HINT"])
        dev.tap_at(*search["center"])
        dev.sleep(1.5)
        dev.set_clipboard(name_cn)  # where the shell may (API 33 and later); older Androids keep what the app's Copy name put there
        pasted = False
        for _ in range(5):  # a paste sent while the keyboard is still coming up is lost (API 37): ask again until the box holds the copied name
            dev.shell("input keyevent KEYCODE_PASTE")
            dev.sleep(1.5)
            if any(n["editable"] and n["text"] == name_cn for n in run.look()):
                pasted = True
                break
        if pasted:  # the whole name is the query; no key-event Back here: on API 37 an injected Back reached the screen and cleared the search
            run.record("the search box holds the query " + name_cn, any(n["editable"] and n["text"] == name_cn for n in run.look()), "on screen: " + " | ".join(texts(run.nodes, 20)))
        else:  # adb cannot type CJK and this image would not paste it: search by the extension; the UTF-8 name must still be found and drawn
            run.notes.append("the 报告 query could not be pasted on this image; searched for 'txt' instead (CJK search is covered by AcpFoldersCheck)")
            type_text(run, "txt")
            dev.sleep(0.8)
            dev.hide_keyboard()
        run.expect(name_cn, timeout=20)
        run.expect("\U0001F4C1 notes")  # the parent folder under the result
        shot(run, "08-search-chinese")
        tap_desc(run, fw["CLEAR_SEARCH"])

        # 6. a PDF opens in the app's own view
        run.tap("report.pdf")
        run.expect("report.pdf \u00b7 Page 1 of 1", timeout=60)  # the title bar: the name and AcpWording.openPage(1, 1)
        run.expect_button(aw["OPEN_SAVE"])
        run.expect_button(aw["OPEN_SHARE"])
        run.expect_button(aw["OPEN_OPEN_WITH"])
        shot(run, "09-pdf-view")
        back(run)
        run.expect(fw["TITLE"])

        # 7. a picture opens in the zoom viewer: Save writes to Pictures/Sminarium, Share opens the chooser
        run.tap("chart.png")
        run.expect(aw["AGENT_IMAGE"], field="desc", timeout=60)
        run.expect_button(aw["OPEN_SAVE"])
        shot(run, "10-image-viewer")
        images = "content://media/external/images/media"
        before = set(media_rows(dev, images))
        run.tap(aw["OPEN_SAVE"])
        detail, same = saved_fresh(dev, images, "chart.png", "Pictures/Sminarium", before, (work[0] / "chart.png").read_bytes())
        run.record("Save published a new MediaStore row for chart.png in Pictures/Sminarium whose bytes are the file's", same, detail)
        shot(run, "11-image-saved")
        run.tap(aw["OPEN_SHARE"])
        chooser = system_chooser(dev, True)
        run.record("Share opens the system chooser", bool(chooser), chooser)
        run.note("Share was checked only as far as the chooser opening: that the chosen app can read the shared URI, and its bytes, were not verified (needs a test receiver app); the viewer's image description is set before the bitmap loads, so seeing it does not prove the picture was drawn")
        shot(run, "12-chooser")
        back(run)
        run.record("Back closes the chooser", not system_chooser(dev, False))
        run.expect_button(aw["OPEN_SAVE"])  # the viewer again
        back(run)
        run.expect(fw["TITLE"])

        # 8. a file nothing on this phone opens: the sheet with Save and Share
        viewers = dev.shell("cmd package query-activities --brief -a android.intent.action.VIEW -d content://x/y -t application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        has_viewer = "No activities found" not in viewers and "/" in viewers
        run.tap("data.xlsx")
        if has_viewer:
            run.note("an app on this image opens .xlsx, so the 'no app' sheet was not checked: " + viewers.strip()[:200])
            dev.sleep(4)
            back(run)
        else:
            run.expect(aw["OPEN_NO_APP"], timeout=60)
            run.expect_any(aw["OPEN_SAVE"], aw["OPEN_SAVE"].upper())
            run.expect_any(aw["OPEN_SHARE"], aw["OPEN_SHARE"].upper())
            shot(run, "13-no-app-sheet")
            tap_button(run, aw["OPEN_SHARE"])
            chooser = system_chooser(dev, True)
            run.record("the sheet's Share opens the system chooser", bool(chooser), chooser)
            leave_chooser(run)
            run.expect(fw["TITLE"])  # the Files list again: "data.xlsx" is also the share sheet's own header, so a tap before it is gone lands in the sheet
            run.tap("data.xlsx")
            run.expect(aw["OPEN_NO_APP"], timeout=60)
            downloads = "content://media/external/downloads"
            before = set(media_rows(dev, downloads))
            tap_button(run, aw["OPEN_SAVE"])
            detail, same = saved_fresh(dev, downloads, "data.xlsx", "Download/Sminarium", before, (work[0] / "data.xlsx").read_bytes())
            run.record("the sheet's Save published a new MediaStore row for data.xlsx in Download/Sminarium whose bytes are the file's", same, detail)
    finally:
        host.close()
        shutil.rmtree(fixtures, ignore_errors=True)

HTML_OPEN_MESSAGE = "Here is report.html."
HTML_SOURCE = "<h1>Report</h1><p>The numbers.</p>"


def expect_ending(run, suffix, timeout=40):
    """A check that some text on screen ends with `suffix` (a sentence that begins with the device's name, which the scenario does not know); returns that text."""
    deadline = time.monotonic() + timeout
    while True:
        for node in run.look():
            if node["text"].endswith(suffix):
                run.record(f"shows a text ending {suffix[:60]!r}", True)
                return node["text"]
        if time.monotonic() >= deadline:
            run.record(f"shows a text ending {suffix[:60]!r}", False, "on screen: " + " | ".join(texts(run.nodes, 30)))
            return ""
        run.dev.sleep(POLL_S)


def scenario_acp_html_open(run):
    """Build 3 of the outputs work (docs/PHONE_CLIENT.md "HTML pages") on a workstation host whose fake agent writes report.html and whose fake page drawer (AcpServe --preview)
    answers GET .../preview with two small pictures and a text. A tap on the page in the Files screen opens it as ONE picture in the zoom viewer (the host's pictures one under the
    other, scrolled, no parts and no arrows), with Save and Share; under them, in the order the owner chose, "Page text" and "Open in this phone's browser", which asks first and does
    nothing on Cancel. Save writes the one picture to Pictures/Sminarium (every pixel the host's); Share opens the chooser; "Page text" shows what the host read from the page. Then the
    fallbacks, one host answer at a time (the fake reads its mode from a file): no browser, too slow, busy, a page it cannot draw: each opens the page's file as text with its own plain note and the
    "Open in this phone's browser" button; a page with no text says so. Last, "Open the page": the phone's own browser (or the message that no app opens it) comes next.
    What this does not run: BrowserHost's drawing itself (the fake draws nothing: browser_test.py phase P on the device and the tablet)."""
    w, dev = run.w, run.dev
    aw = load_wording(HERE / "src" / "AcpWording.java")
    fw = load_wording(HERE / "src" / "AcpFilesWording.java")
    host = pair_with_host(run, signed_in="test-acp-full", extra_args=["--preview", "ok"])
    mode_file = Path(host.server.dir) / "preview-mode"

    def open_report():
        run.tap("report.html")

    def to_files():
        run.expect(fw["TITLE"], timeout=30)

    try:
        run.tap(w["NEW_TASK"])
        box = run.expect(NEW_TASK_HINT, timeout=60)
        dev.tap_at(*box["center"])
        dev.sleep(0.5)
        type_long(run, "@fake " + json.dumps({"write": {"report.html": HTML_SOURCE, "other.html": HTML_SOURCE}, "chunks": [HTML_OPEN_MESSAGE]}, separators=(",", ":")))
        dev.hide_keyboard()
        run.tap(w["SEND"])
        run.expect("Finished \u00b7", timeout=90)
        work = sorted(Path(host.server.dir).glob("acp/sessions/*/work"))
        run.record("the agent's page is in the session's folder", len(work) == 1 and (work[0] / "report.html").read_text() == HTML_SOURCE, str(work))
        run.tap(OPTIONS)
        run.tap(aw["OP_FILES"])
        to_files()

        # 1. the page opens as a picture, in the zoom viewer, with Save and Share
        open_report()
        run.expect("Picture of the page report.html", field="desc", timeout=60)
        run.nowhere("Part 1 of 2")
        run.expect_button(aw["OPEN_SAVE"])
        run.expect_button(aw["OPEN_SHARE"])
        run.expect_button(aw["OPEN_PAGE_TEXT"])
        run.expect_button(aw["OPEN_BROWSER"])
        nodes = run.look()
        text_button, browser_button, save_button = (find(nodes, aw[name]) for name in ("OPEN_PAGE_TEXT", "OPEN_BROWSER", "OPEN_SAVE"))
        run.record("under the picture: Save and Share, and above them the page's text first and the phone's browser after it",
                   all((text_button, browser_button, save_button)) and text_button["bounds"][0] < browser_button["bounds"][0] and max(text_button["bounds"][3], browser_button["bounds"][3]) <= save_button["bounds"][1] + 4,
                   "on screen: " + " | ".join(texts(nodes, 30)))
        shot(run, "html-01-picture")
        calls = (Path(host.server.dir) / "preview-calls.log").read_text().splitlines()
        run.record("the host was asked once, for report.html, as the session's own page", len(calls) == 1 and calls[0].endswith(" work report.html"), str(calls))
        run.nowhere(aw["OPEN_PREVIOUS"], field="desc")  # no parts and no arrows: one picture that scrolls
        run.nowhere(aw["OPEN_NEXT"], field="desc")

        # 2. Save writes ONE picture (the host's tiles one under the other), named for the page, to Pictures/Sminarium; Share opens the chooser
        session = work[0].parent
        listed = host.server.get(f"/v1/acp/sessions/{session.name}/preview?path=report.html")[1]
        tiles = [(session / "media" / tile["media"]).read_bytes() for tile in listed["tiles"]]
        images = "content://media/external/images/media"
        before = set(media_rows(dev, images))
        run.tap(aw["OPEN_SAVE"])
        detail, same = saved_stitched(dev, images, "report.png", "Pictures/Sminarium", before, tiles)
        run.record("Save published a new MediaStore row report.png in Pictures/Sminarium: one picture, the host's two pictures one under the other, every pixel equal", same, detail)
        run.tap(aw["OPEN_SHARE"])
        chooser = system_chooser(dev, True)
        run.record("Share opens the system chooser", bool(chooser), chooser)
        leave_chooser(run, back_to="AcpImageActivity")
        run.expect_button(aw["OPEN_SAVE"])

        # 3. the page's text, second
        run.tap(aw["OPEN_PAGE_TEXT"])
        run.expect("Hello from the fake page \u00e9", timeout=40)
        run.expect("report (text).txt")
        run.nowhere(HTML_SOURCE)
        shot(run, "html-03-page-text")
        back(run)
        run.expect_button(aw["OPEN_PAGE_TEXT"])  # the viewer again

        # 4. the phone's own browser, last, behind a question that says where the page runs; Cancel does nothing
        run.tap(aw["OPEN_BROWSER"])
        run.expect(aw["OPEN_BROWSER_QUESTION"], timeout=20)
        shot(run, "html-04-browser-question")
        tap_button(run, aw["OPEN_CANCEL"])
        dev.sleep(1)
        resumed = dev.shell("dumpsys activity activities | grep -iE 'resumedactivity'")
        run.record("Cancel leaves the viewer on screen and starts no browser", "AcpImageActivity" in resumed, resumed.strip()[:200])
        back(run)
        to_files()

        # 4b. two pages whose pictures and text are the same bytes are kept once by the phone, and saved and shown under the name of the page being looked at (not the first one's)
        run.tap("other.html")
        run.expect("Picture of the page other.html", field="desc", timeout=60)
        other_tiles = [(session / "media" / tile["media"]).read_bytes() for tile in listed["tiles"]]
        before = set(media_rows(dev, images))
        run.tap(aw["OPEN_SAVE"])
        detail, same = saved_stitched(dev, images, "other.png", "Pictures/Sminarium", before, other_tiles)
        run.record("the same pictures opened from another page are saved under that page's name (other.png, not report.png), as one picture", same, detail)
        run.tap(aw["OPEN_PAGE_TEXT"])
        run.expect("Hello from the fake page \u00e9", timeout=40)
        run.expect("other (text).txt")
        back(run)
        back(run)
        to_files()
        # 5. what the host cannot do: the page's file as text, with a plain note each time
        notes = (("unavailable", " has no browser to draw pages with. Here is the page as text."), ("timeout", None), ("busy", " is busy drawing another page. Here is the page as text. Try the picture again in a moment."),
                 ("fail", " could not draw this page. Here is the page as text."))
        for mode, ending in notes:
            mode_file.write_text(mode)
            open_report()
            if mode == "timeout":
                told = expect_ending(run, ". Here is the page as text.", timeout=40)
                run.record("the note for a page that took too long says so", told.startswith("The page took too long to draw on "), told)
            else:
                expect_ending(run, ending, timeout=40)
            run.expect(HTML_SOURCE, timeout=30)
            run.expect_button(aw["OPEN_BROWSER"])
            shot(run, f"html-05-fallback-{mode}")
            back(run)
            to_files()
        mode_file.write_text("notext")
        open_report()
        run.expect("Picture of the page report.html", field="desc", timeout=60)
        run.tap(aw["OPEN_PAGE_TEXT"])
        run.expect(aw["OPEN_PAGE_NO_TEXT"], timeout=40)
        run.expect(HTML_SOURCE)
        back(run)
        back(run)
        to_files()

        # 5c. a page whose text the host cut at 100,000 characters says so above the text (the stored text is far under the text screen's own 256 KB cut)
        mode_file.write_text("textcut")
        open_report()
        run.expect("Picture of the page report.html", field="desc", timeout=60)
        run.tap(aw["OPEN_PAGE_TEXT"])
        run.expect("Hello from the fake page \u00e9", timeout=40)
        run.expect(aw["OPEN_PAGE_TEXT_CUT"])
        run.nowhere(aw["OPEN_TEXT_CUT"])
        back(run)
        back(run)
        to_files()
        # 6. last: "Open the page" hands it to the phone's own browser (this phone's, not the app's); the scenario ends here
        mode_file.write_text("ok")
        open_report()
        run.expect("Picture of the page report.html", field="desc", timeout=60)
        run.tap(aw["OPEN_BROWSER"])
        run.expect(aw["OPEN_BROWSER_QUESTION"], timeout=20)
        tap_button(run, aw["OPEN_BROWSER_YES"])
        # Positive evidence only: a readable dump that names a browser, a chooser or the resolver, or the app's own "no app opens it" message on screen with a readable dump. An empty or
        # unreadable dump, a launcher (the app crashed) or any other screen is a failed handoff.
        handed, resumed = False, ""
        for _ in range(6):
            dev.sleep(2)
            resumed = dev.shell("dumpsys activity activities | grep -iE 'resumedactivity'")
            run.look()
            readable = "resumedactivity" in resumed.lower()
            browser_up = readable and "AcpImageActivity" not in resumed and re.search(r"chrome|browser|ResolverActivity|ChooserActivity", resumed, re.I) is not None
            handed = browser_up or (readable and find(run.nodes, aw["OPEN_NO_APP"]) is not None)
            if handed:
                break
        run.record("'Open the page' leaves the viewer: the phone's own browser comes up, or the message that no app opens it", handed, resumed.strip()[:200] + " | on screen: " + " | ".join(texts(run.nodes, 12)))
        run.note("the phone's own browser was started on this image: " + resumed.strip()[:160])
        dev.shell("am force-stop com.android.chrome")
    finally:
        host.close()


BROWSER_CANARY = "pba-canary-pw"  # sent to an ordinary field; the fake must not log or store it
BROWSER_PICTURE_SIZE = (780, 1688)  # the fake host's pictures (AcpServe --browser)


def browser_calls(host):
    """The fake browser's call log, one dict per line (the typed text is never in it, only text_len)."""
    log = Path(host.server.dir) / "browser-calls.log"
    return [json.loads(line) for line in log.read_text().splitlines() if line.strip()] if log.exists() else []


def browser_count(host, call):
    return sum(1 for entry in browser_calls(host) if entry["call"] == call)


def browser_wait(run, host, what, test, timeout=30):
    """Polls `test()` (no screen dump: the picture refreshes while it runs) until it holds; a check that records it, with the last calls the host logged when it does not."""
    deadline = time.monotonic() + timeout
    while not test():
        if time.monotonic() >= deadline:
            run.record(what, False, "the host's last calls: " + str([(c["call"], c.get("type") or c.get("key")) for c in browser_calls(host)[-8:]]))
        run.dev.sleep(0.5)
    run.record(what, True)


def browser_node(nodes, text, field="text"):
    """The node whose `field` is exactly `text`: the panel's words are sentences that other lines contain a part of ("Use the page" and "Use the page to tap on it")."""
    return next((n for n in nodes if n[field] == text), None)


def browser_see(run, text, field="text", timeout=30, gone=False, on_screen=None):
    """Waits until `text` is on screen (or, with `gone`, no longer is). Reads the screen without scrolling it: a swipe on the picture would be a scroll of the page.
    An absence only counts on a readable screen: an empty dump (the screen mid-change) is not 'gone', and with `on_screen` the dump must also show that marker text
    (the chat screen's Superpowers button), so a different screen than the one asked about cannot pass for it."""
    deadline = time.monotonic() + timeout
    while True:
        nodes = run.look()
        node = browser_node(nodes, text, field)
        readable = bool(nodes) and (on_screen is None or find(nodes, on_screen) is not None)
        if (node is None) == gone and (readable or not gone):
            run.record(f"{'no longer shows' if gone else 'shows'} {text[:70]!r}", True)
            return node
        if time.monotonic() >= deadline:
            run.record(f"{'no longer shows' if gone else 'shows'} {text[:70]!r}", False, "on screen: " + " | ".join(texts(run.nodes, 30)))
        run.dev.sleep(POLL_S)


def browser_tap(run, text, field="text"):
    node = browser_see(run, text, field)
    run.dev.tap_at(*node["center"])
    run.dev.sleep(0.8)
    run.checks[-1]["check"] = f"taps {text[:70]!r}"


def browser_point(node, x, y):
    """Where fractions (x, y) of the page's picture are on screen: the picture is fitted whole inside its view and centred, so the view may have bands beside it."""
    left, top, right, bottom = node["bounds"]
    width, height = right - left, bottom - top
    scale = min(width / BROWSER_PICTURE_SIZE[0], height / BROWSER_PICTURE_SIZE[1])
    shown_w, shown_h = BROWSER_PICTURE_SIZE[0] * scale, BROWSER_PICTURE_SIZE[1] * scale
    return int(left + (width - shown_w) / 2 + x * shown_w), int(top + (height - shown_h) / 2 + y * shown_h)


def open_browser_panel(run, host, aw):
    """Open a task and its Live Browser panel from Superpowers. No frame requests should go out before Live Browser is tapped."""
    w = run.w
    run.tap(w["NEW_TASK"])
    run.expect(NEW_TASK_HINT, timeout=60)
    run.expect("Test agent (full) \u00b7 Fast", timeout=60)
    run.dev.sleep(2)
    run.record("the browser was not asked for anything before the panel was opened", browser_calls(host) == [], str(browser_calls(host))[:300])
    run.tap(OPTIONS)
    run.expect(aw["TILE_BROWSER"], timeout=60)
    run.record("the browser was not asked for anything when Superpowers opened", browser_calls(host) == [], str(browser_calls(host))[:300])
    run.tap(aw["TILE_BROWSER"])


def reopen_browser_panel(run, aw):
    """Reopen the full-screen browser via the Quiet Card's Watch button when shown, else via Superpowers."""
    if browser_node(run.look(), aw["BROWSER_WATCH"]) is not None:
        browser_tap(run, aw["BROWSER_WATCH"])
        return
    run.tap(OPTIONS)
    run.tap(aw["TILE_BROWSER"])


def scenario_acp_browser_live(run):
    """On the workstation fake, a supported task starts with no page, gains one without a conversation event, and loses it again. Count frame requests while open, closed and in the
    background from the fake's call log. The real BrowserHost's drawing is not exercised here."""
    dev = run.dev
    aw = load_wording(HERE / "src" / "AcpWording.java")
    host = pair_with_host(run, signed_in="test-acp-full", extra_args=["--browser", "slowhold"])  # this mode has no page until the fixture writes page.html
    try:
        open_browser_panel(run, host, aw)
        browser_see(run, aw["BROWSER_WAITING"])
        browser_see(run, aw["BROWSER_PICTURE"], field="desc", gone=True)
        browser_wait(run, host, "the open panel keeps asking even before the page exists", lambda: browser_count(host, "frame") >= 2)
        first = [c for c in browser_calls(host) if c["call"] == "frame"]
        run.record("a plain read asks as no holder (no client)", bool(first) and all(c["client"] is None for c in first), str(first[:2]))
        page = Path(host.server.dir) / "acp" / "sessions" / first[0]["session"] / "page.html"
        page.write_text(HTML_SOURCE, encoding="utf-8")  # the task itself does not emit an event
        browser_see(run, aw["BROWSER_PICTURE"], field="desc", timeout=40)
        browser_see(run, aw["BROWSER_OPEN"])
        shot(run, "browser-01-panel")

        before = browser_count(host, "frame")
        dev.sleep(5)
        asked = browser_count(host, "frame") - before
        run.record(f"with the panel open about one frame a second (3 to 7 in 5 s): {asked}", 3 <= asked <= 7)

        page.unlink()
        browser_see(run, aw["BROWSER_WAITING"])
        browser_see(run, aw["BROWSER_PICTURE"], field="desc", gone=True)
        page.write_text(HTML_SOURCE, encoding="utf-8")
        browser_see(run, aw["BROWSER_PICTURE"], field="desc", timeout=40)

        browser_tap(run, aw["BROWSER_HIDE"], field="desc")  # closes the panel
        browser_see(run, aw["BROWSER_PICTURE"], field="desc", gone=True)
        dev.sleep(1.5)  # a request already on its way may still land
        settled = browser_count(host, "frame")
        dev.sleep(4)
        run.record("after the panel closed no frame was asked for in 4 s", browser_count(host, "frame") == settled, f"{browser_count(host, 'frame') - settled} more")

        # While closed, the Quiet Card updates on navigation and disappears when the page closes without polling frames.
        page.write_text("<!-- url: https://beta.example/two --><title>Beta Page</title>" + HTML_SOURCE, encoding="utf-8")
        run.tap(OPTIONS)
        run.tap("Refresh")
        browser_see(run, "beta.example", timeout=20)
        browser_see(run, "Beta Page", timeout=20)
        page.unlink()
        run.tap(OPTIONS)
        run.tap("Refresh")
        browser_see(run, aw["BROWSER_WATCH"], gone=True, timeout=20, on_screen=aw["SEND"])
        page.write_text("<!-- url: https://alpha.example/one --><title>Alpha Page</title>" + HTML_SOURCE, encoding="utf-8")
        run.tap(OPTIONS)
        run.tap("Refresh")
        browser_see(run, "alpha.example", timeout=20)
        browser_see(run, "Alpha Page", timeout=20)
        run.record("closed Quiet Card metadata updates sent zero frame requests", browser_count(host, "frame") == settled, f"{browser_count(host, 'frame') - settled} more")

        reopen_browser_panel(run, aw)  # opens it again
        browser_see(run, aw["BROWSER_PICTURE"], field="desc", timeout=40)
        reopened = browser_count(host, "frame")
        browser_wait(run, host, "the panel asks again once it is open", lambda: browser_count(host, "frame") >= reopened + 2, timeout=20)

        dev.shell("input keyevent KEYCODE_HOME")
        dev.sleep(2.5)
        settled = browser_count(host, "frame")
        dev.sleep(4)
        run.record("with the app in the background no frame was asked for in 4 s", browser_count(host, "frame") == settled, f"{browser_count(host, 'frame') - settled} more")

        dev.shell(f"am start -n {dev.component('PhoneActivity')}")  # no extras, no new task: the conversation comes back to the front
        browser_wait(run, host, "with the app in front again the frames come back", lambda: browser_count(host, "frame") >= settled + 2, timeout=30)
        browser_see(run, aw["BROWSER_PICTURE"], field="desc", timeout=30)
    finally:
        host.close()


def scenario_acp_browser_takeover(run):
    """Taking the page over, on the workstation fake host (AcpServe --browser always, whose call log and fake page are the evidence): before "Use the page" a tap on the picture sends nothing and shows
    the one-time hint; "Use the page" logs a hold and shows "You have the page. The agent waits." with "Give it back", the typing box and Backspace, Enter, Back and Reload; a tap at the fake password
    field (y about 0.5) is logged as a tap, but typing and Enter are disabled and send nothing. A drag logs a scroll. In an ordinary field the fake logs the length of the typed text and then
    Enter. The canary is in no file under the host's folders and not in logcat. "Give it back", closing the panel and leaving the screen all log the release.
    The screen is read only when the picture is still: nothing here dumps it while frames are being swapped."""
    dev = run.dev
    aw = load_wording(HERE / "src" / "AcpWording.java")
    host = pair_with_host(run, signed_in="test-acp-full", extra_args=["--browser", "always"])
    try:
        open_browser_panel(run, host, aw)
        browser_see(run, aw["BROWSER_OPEN"])
        picture = browser_see(run, aw["BROWSER_PICTURE"], field="desc")

        # 1. before the page is taken a tap does nothing but tell how to take it
        dev.tap_at(*browser_point(picture, 0.5, 0.2))
        browser_see(run, aw["BROWSER_HINT_TAP"], timeout=15)
        run.record("a tap on the picture before taking the page sent no input", browser_count(host, "input") == 0, str(browser_calls(host))[:300])

        # 2. take it
        browser_tap(run, aw["BROWSER_TAKE"])
        browser_see(run, aw["BROWSER_MINE"], timeout=40)
        calls = browser_calls(host)
        holds = [c for c in calls if c["call"] == "hold"]
        run.record("Use the page logged one hold from this phone", len(holds) >= 1 and bool(holds[0]["client"]) and bool(holds[0]["session"]), str(holds[:2]))
        client = holds[0]["client"]
        browser_see(run, aw["BROWSER_GIVE"])
        browser_see(run, aw["BROWSER_KEY_ENTER"], timeout=20)
        for key in ("BROWSER_KEY_BACKSPACE", "BROWSER_KEY_ENTER", "BROWSER_KEY_BACK", "BROWSER_KEY_RELOAD"):
            run.record(f"a button {aw[key]!r} while holding", any(n["text"] == aw[key] and n["clickable"] for n in run.nodes), "on screen: " + " | ".join(texts(run.nodes, 30)))
        shot(run, "browser-02-held")
        browser_wait(run, host, "the frames of the holder carry its client id (they keep the hold alive)", lambda: any(c["call"] == "frame" and c["client"] == client for c in browser_calls(host)), timeout=15)

        # 3. A password field disables the typing box and Enter.
        picture = browser_see(run, aw["BROWSER_PICTURE"], field="desc")
        dev.tap_at(*browser_point(picture, 0.5, 0.5))
        browser_wait(run, host, "the tap was logged near y 0.5, by this phone",
                     lambda: any(c["call"] == "input" and c["type"] == "tap" and c["client"] == client and c["y"] is not None and abs(c["y"] - 0.5) < 0.03 for c in browser_calls(host)), timeout=15)
        field = browser_see(run, aw["BROWSER_PASSWORD_BLOCKED"], field="desc", timeout=20)
        enter = browser_node(run.nodes, aw["BROWSER_KEY_ENTER"])
        backspace = browser_node(run.nodes, aw["BROWSER_KEY_BACKSPACE"])
        run.record("the password field shows the explanatory banner and disables typing, Enter, and Backspace",
                   browser_node(run.nodes, aw["BROWSER_PASSWORD_BANNER"]) is not None
                   and field["editable"] and not field["enabled"]
                   and enter is not None and not enter["enabled"]
                   and backspace is not None and not backspace["enabled"])
        dev.tap_at(*field["center"])
        dev.tap_at(*enter["center"])
        dev.tap_at(*backspace["center"])
        dev.sleep(2)
        blocked = [c for c in browser_calls(host) if c["call"] == "input" and (c["type"] == "text" or c["key"] in ("Enter", "Backspace"))]
        run.record("neither text, Enter, nor Backspace was sent to the password field", not blocked)
        shot(run, "browser-03-password")

        # 4. a drag is a scroll: a finger moving up shows content further down (dy positive)
        picture = browser_see(run, aw["BROWSER_PICTURE"], field="desc")
        (x, y0), (_, y1) = browser_point(picture, 0.5, 0.75), browser_point(picture, 0.5, 0.25)
        dev.shell(f"input swipe {x} {y0} {x} {y1} 400")
        browser_wait(run, host, "a swipe up on the picture was logged as a scroll with a positive dy",
                     lambda: any(c["call"] == "input" and c["type"] == "scroll" and (c["dy"] or 0) > 0 for c in browser_calls(host)), timeout=15)
        # A tap on the picture from before the scroll is refused (409 stale_frame) by design, so wait for the phone to ask for a new picture after the scroll and show it.
        def frame_after_scroll():
            calls = browser_calls(host)
            scrolls = [i for i, c in enumerate(calls) if c["call"] == "input" and c["type"] == "scroll"]
            return bool(scrolls) and any(c["call"] == "frame" for c in calls[scrolls[-1] + 1:])
        browser_wait(run, host, "the phone asked for a new picture after the scroll", frame_after_scroll, timeout=15)
        dev.sleep(1.5)

        # 5. Focus an ordinary field. The fake logs the text length and then the Enter key.
        picture = browser_see(run, aw["BROWSER_PICTURE"], field="desc")
        dev.tap_at(*browser_point(picture, 0.5, 0.35))
        browser_wait(run, host, "the ordinary field was tapped", lambda: any(
            c["call"] == "input" and c["type"] == "tap" and c["client"] == client and c["y"] is not None and abs(c["y"] - 0.35) < 0.03
            for c in browser_calls(host)), timeout=15)
        dev.shell("logcat -c")
        field = browser_see(run, aw["BROWSER_TYPE_DESCRIPTION"], field="desc")
        enter = browser_node(run.nodes, aw["BROWSER_KEY_ENTER"])
        run.record("the ordinary field enables typing and Enter again", field["editable"] and field["enabled"] and enter is not None and enter["enabled"])
        dev.tap_at(*field["center"])
        dev.sleep(1.5)
        dev.type_exact(BROWSER_CANARY)
        dev.sleep(1)
        dev.hide_keyboard()
        browser_tap(run, aw["BROWSER_KEY_ENTER"])
        browser_wait(run, host, "the fake logged a text input and the key Enter",
                     lambda: any(c["call"] == "input" and c["type"] == "text" for c in browser_calls(host)) and any(c["call"] == "input" and c["type"] == "key" and c["key"] == "Enter" for c in browser_calls(host)), timeout=20)
        texts_sent = [c for c in browser_calls(host) if c["call"] == "input" and c["type"] == "text"]
        run.record(f"the fake logged {len(BROWSER_CANARY)} characters, not their text", [c["text_len"] for c in texts_sent] == [len(BROWSER_CANARY)] and all("text" not in c for c in texts_sent))
        order = [c["type"] for c in browser_calls(host) if c["call"] == "input" and c["type"] in ("text", "key")]
        run.record("the text came before the key Enter", order[-2:] == ["text", "key"], str(order))
        leaked = []
        for folder in (Path(host.server.dir), host.state):
            for path in folder.rglob("*"):
                if path.is_file() and BROWSER_CANARY.encode() in path.read_bytes():
                    leaked.append(str(path.relative_to(folder)))
        run.record("what was typed is in no file under the host's folders", leaked == [], str(leaked))
        status, logs = dev.adb("logcat", "-d", "-v", "brief", timeout=30)
        # adbd logs every shell command it runs ("adbd service requested '…input text 'pba-canary-pw''", seen on API 37, 8 December 2026):
        # that is this test typing, not the app, the keyboard or the system logging what the user typed, so only adbd's own lines are left out.
        found = [line[:300] for line in logs.splitlines() if BROWSER_CANARY in line and not line.startswith("I/adbd ")]
        run.record("what was typed is not in the phone's log", status == 0 and not found, str(found[:6]))

        # 6. give it back
        browser_tap(run, aw["BROWSER_GIVE"])
        browser_wait(run, host, "Give it back logged a release from this phone", lambda: any(c["call"] == "release" and c["client"] == client for c in browser_calls(host)), timeout=15)
        browser_see(run, aw["BROWSER_OPEN"], timeout=30)
        browser_see(run, aw["BROWSER_TAKE"])
        browser_see(run, aw["BROWSER_TYPE_DESCRIPTION"], field="desc", gone=True)

        # 7. closing the panel while holding gives the page back as well
        releases = browser_count(host, "release")
        browser_tap(run, aw["BROWSER_TAKE"])
        browser_see(run, aw["BROWSER_MINE"], timeout=40)
        browser_tap(run, aw["BROWSER_HIDE"], field="desc")
        browser_wait(run, host, "closing the panel while holding logged a release", lambda: browser_count(host, "release") > releases, timeout=15)

        # 7b. Quiet Card appears docked inside chat with Watch and Use the page; tapping Use the page opens full-screen takeover, and Android Back closes it without leaving chat.
        browser_see(run, aw["BROWSER_WATCH"], timeout=20)
        take_card = browser_see(run, aw["BROWSER_TAKE"], timeout=20)
        releases = browser_count(host, "release")
        holds = browser_count(host, "hold")
        dev.tap_at(*take_card["center"])
        browser_wait(run, host, "Use the page on the quiet card logged a hold", lambda: browser_count(host, "hold") > holds, timeout=15)
        browser_see(run, aw["BROWSER_MINE"], timeout=30)
        browser_see(run, aw["BROWSER_GIVE"], timeout=20)
        back(run)
        browser_wait(run, host, "Back from full-screen browser logged a release", lambda: browser_count(host, "release") > releases, timeout=15)
        browser_see(run, aw["BROWSER_WATCH"], timeout=20)

        # 8. leaving the screen gives the page back without waiting for the lease.
        reopen_browser_panel(run, aw)
        browser_see(run, aw["BROWSER_PICTURE"], field="desc")
        releases = browser_count(host, "release")
        browser_tap(run, aw["BROWSER_TAKE"])
        browser_see(run, aw["BROWSER_MINE"], timeout=40)
        dev.shell("input keyevent KEYCODE_HOME")
        browser_wait(run, host, "leaving the screen while holding logged a release", lambda: browser_count(host, "release") > releases, timeout=8)
    finally:
        host.close()


PICTURES_MESSAGE = "Here are the pictures."
PICTURES_SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 120" width="200" height="120"><rect width="200" height="120" fill="#e9e3d4"/><circle cx="100" cy="60" r="40"/></svg>'


def pictures_fixtures(folder):
    """The picture files of the pictures scenario, made here (ImageMagick turns the 120 x 80 chart into the other formats; the fake agent copies them into the task's folder):
    a.png, b.jpg, c.webp, d.gif at the top, sub/e.png, sub/deep/f.jpg, an SVG and a long page. Returns {path in the task: file made here}."""
    folder = Path(folder)  # a short path: the directive is typed key by key
    chart = folder / "a.png"
    chart.write_bytes(chart_png())
    made = {"a.png": chart, "sub/deep/cred.png": chart}  # cred.png (deep, so the top folder's grid still fits one screen): a picture that decodes fine (the case of a clean listing whose file was replaced by another picture)
    for index, name in enumerate(("b.jpg", "c.webp", "d.gif", "sub/e.png", "sub/deep/f.jpg")):
        target = folder / name.rsplit("/", 1)[-1]
        subprocess.run(["magick", str(chart), "-rotate", str(90 * (index % 4)), "-modulate", str(100 + 20 * index), str(target)], check=True, capture_output=True)
        made[name] = target
    return made



def screen_pixels(dev, points):
    """[(r, g, b) or None] for each (x, y) of `points`, all from ONE raw `screencap`."""
    data = subprocess.run(["adb", "-s", dev.serial, "exec-out", "screencap"], stdout=subprocess.PIPE, timeout=30).stdout
    if len(data) < 16:
        return [None] * len(points)
    width, height = struct.unpack("<II", data[:8])
    header = len(data) - width * height * 4
    if header not in (12, 16):
        return [None] * len(points)
    return [tuple(data[header + (y * width + x) * 4:header + (y * width + x) * 4 + 3]) if 0 <= x < width and 0 <= y < height else None for x, y in points]


def cache_has_key(dev, key):
    """True when the app's export cache holds a copy recorded under the cache key `key` ("file:a.png", "thumb:a.png"): the key is stored base64url-encoded without padding in each copy's `meta`. None when the cache could not be read."""
    import base64
    coded = base64.urlsafe_b64encode(key.encode()).decode().rstrip("=")
    out = dev.shell(f"run-as {dev.package} sh -c 'ls cache/outputs >/dev/null 2>&1 && echo OK; grep -l -x {coded} cache/outputs/*/meta 2>/dev/null'")
    return None if "OK" not in out else "meta" in out.replace("OK", "")


def cache_holds(dev, marker):
    """True when some file of the app's export cache (cache/outputs, read inside the app's sandbox) holds `marker`; None when the cache could not be read."""
    out = dev.shell(f"run-as {dev.package} sh -c 'ls cache/outputs >/dev/null 2>&1 && echo OK; grep -rl {marker} cache/outputs 2>/dev/null'")
    return None if "OK" not in out else bool([line for line in out.splitlines() if line.startswith("cache/outputs")])


def screen_pixel(dev, x, y):
    """(r, g, b) of one pixel of the screen, from a raw `screencap` (the header is whatever precedes width x height x 4 bytes: 12 or 16), or None when it cannot be read."""
    data = subprocess.run(["adb", "-s", dev.serial, "exec-out", "screencap"], stdout=subprocess.PIPE, timeout=30).stdout
    if len(data) < 16:
        return None
    width, height = struct.unpack("<II", data[:8])
    header = len(data) - width * height * 4
    if header not in (12, 16) or not (0 <= x < width and 0 <= y < height):
        return None
    at = header + (y * width + x) * 4
    return tuple(data[at:at + 3])


def AcpWording_failed_prefix(aw):
    """The start of AcpWording.imageLoadFailed ("Could not get the picture from <device>."), which the viewer toasts when an export is refused."""
    return "Could not get the picture"


def desc_node(nodes, name):
    """The node of a picture cell or a chip: a description that begins with `name, `."""
    return next((n for n in nodes if n["desc"].startswith(name + ", ")), None)


def scenario_acp_files_pictures(run):
    """The owner's review of 27 November 2026 (docs/PHONE_CLIENT.md "The Files screen", "HTML pages") on a workstation host with a fake agent that writes a.png, b.jpg, c.webp, d.gif,
    sub/e.png, sub/deep/f.jpg, art.svg and long.html, and a fake page drawer (AcpServe --preview long: four tiles of one tall page). (1) The Pictures chip shows every picture of the task
    as a grid of previews, a small folder label above each folder's grid. (2) A tap on a png, jpg, webp or gif opens the app's picture viewer (Save, Share, no other app). (3) An SVG is
    drawn by the host and shown as a picture: no page text and no browser; Save and Share ask for the PNG or the original file, and each is saved with the right bytes. (4) A long page is ONE
    picture that scrolls; Save writes it as one PNG, every pixel the host's four tiles one under the other."""
    w, dev = run.w, run.dev
    aw = load_wording(HERE / "src" / "AcpWording.java")
    fw = load_wording(HERE / "src" / "AcpFilesWording.java")
    caps = str.upper
    fixtures = tempfile.mkdtemp(prefix="p", dir="/tmp")
    made = pictures_fixtures(fixtures)
    files = {name: {"copy": str(path)} for name, path in made.items()}
    files["art.svg"] = PICTURES_SVG
    files["long.html"] = "<p>x</p>"
    files["sub/deep/bad.png"] = "NOTAPICTUREMARKER"  # a "picture" that is not one: the grid must not leave its bytes in the export cache
    host = pair_with_host(run, signed_in="test-acp-full", extra_args=["--preview", "long"])
    images = "content://media/external/images/media"
    downloads = "content://media/external/downloads"

    def to_files():
        run.expect(fw["TITLE"], timeout=30)

    def resumed():
        return dev.shell("dumpsys activity activities | grep -iE 'resumedactivity'")

    try:
        run.tap(w["NEW_TASK"])
        box = run.expect(NEW_TASK_HINT, timeout=60)
        dev.tap_at(*box["center"])
        dev.sleep(0.5)
        type_long(run, "@fake " + json.dumps({"write": files, "chunks": [PICTURES_MESSAGE]}, separators=(",", ":")))
        dev.hide_keyboard()
        run.tap(w["SEND"])
        run.expect("Finished \u00b7", timeout=90)
        work = sorted(Path(host.server.dir).glob("acp/sessions/*/work"))
        run.record("the agent's pictures are in the session's folder", len(work) == 1 and all((work[0] / name).is_file() for name in list(made) + ["art.svg", "long.html"]), str(work))
        session = work[0].parent
        run.tap(OPTIONS)
        run.tap(aw["OP_FILES"])
        to_files()

        # 1. the Pictures chip: every picture of the task, a grid of previews under a small label for each folder
        run.tap(fw_group(fw, 1))
        run.expect(caps(fw["ROOT"] + " (top level)"), timeout=30)
        run.expect(caps("sub"))
        nodes = run.look()
        labels = {name: find(nodes, caps(name)) for name in (fw["ROOT"] + " (top level)", "sub", "sub/deep")}
        cells = {name: desc_node(nodes, name) for name in ("a.png", "b.jpg", "c.webp", "d.gif", "art.svg", "e.png", "f.jpg")}
        run.record("a label for each folder, the task's top first, then sub, then sub/deep", all(labels.values()) and labels[fw["ROOT"] + " (top level)"]["bounds"][1] < labels["sub"]["bounds"][1] < labels["sub/deep"]["bounds"][1],
                   "on screen: " + " | ".join(texts(nodes, 40)))
        top, sub, deep = (labels[name]["bounds"][1] for name in (fw["ROOT"] + " (top level)", "sub", "sub/deep")) if all(labels.values()) else (0, 0, 0)
        run.record("the top folder's grid holds a.png, b.jpg, c.webp, d.gif and art.svg under its label, e.png is under sub, f.jpg under sub/deep (every cell is a square, not a row)",
                   all(cells.values()) and all(top < cells[n]["bounds"][1] < sub for n in ("a.png", "b.jpg", "c.webp", "d.gif", "art.svg")) and sub < cells["e.png"]["bounds"][1] < deep and cells["f.jpg"]["bounds"][1] > deep
                   and all(abs((cells[n]["bounds"][2] - cells[n]["bounds"][0]) - (cells[n]["bounds"][3] - cells[n]["bounds"][1])) <= 2 for n in cells),
                   str({n: c["bounds"] if c else None for n, c in cells.items()}))
        # the previews are real: the first cell (a.png, the chart of four coloured bars) shows the chart's own orange and blue, read from the screen; a grid whose thumbnails never loaded fails here
        cell = cells["a.png"]["bounds"]
        probe = [(cell[0] + (cell[2] - cell[0]) * i // 8, cell[1] + (cell[3] - cell[1]) * j // 8) for i in range(1, 8) for j in range(1, 8)]
        near = lambda px, want: px is not None and all(abs(a - b) <= 45 for a, b in zip(px, want))
        for _ in range(20):
            pixels = screen_pixels(dev, probe)
            if any(near(px, (0xc0, 0x62, 0x2f)) for px in pixels) and any(near(px, (0x3f, 0x6a, 0xa8)) for px in pixels):
                break
            dev.sleep(1)
        run.record("a.png's cell shows the chart's orange and blue bars (a real preview, not a blank or icon square)", any(near(px, (0xc0, 0x62, 0x2f)) for px in pixels) and any(near(px, (0x3f, 0x6a, 0xa8)) for px in pixels), f"{pixels[:6]}")
        # The preview's source bytes are the preview's own. Observed (the app logs each outcome in a debuggable build): the request for cred.png (a picture that decodes) finished with a preview, the
        # request for bad.png (not a picture) finished and failed; afterwards NO copy of any grid picture is in the export cache under file: (what Save, Share and the offline fallback find) and none
        # stays under thumb: (a preview's source is deleted at once, so it cannot push the user's own copies out of the cache's cap).
        def thumb_log():
            return dev.shell("logcat -d -s PbaThumbs:I")
        for _ in range(30):
            if "preview made for sub/deep/cred.png" in thumb_log() and "no preview for sub/deep/bad.png" in thumb_log():
                break
            dev.sleep(1)
        run.record("the request for cred.png (decodable) ended with a preview, and the request for bad.png ended with none (both observed in the app's log, not assumed)",
                   "preview made for sub/deep/cred.png" in thumb_log() and "no preview for sub/deep/bad.png" in thumb_log(), thumb_log()[-300:])
        names = ("sub/deep/cred.png", "a.png", "sub/deep/bad.png")
        run.record("no file: copy of cred.png, a.png or bad.png exists and no thumb: copy is left: the grid left nothing that Save, Share or the offline fallback could pick up under the listing's old secret hint",
                   all(cache_has_key(dev, prefix + name) is False for name in names for prefix in ("file:", "thumb:")), str([(p_, n_, cache_has_key(dev, p_ + n_)) for n_ in names for p_ in ("file:", "thumb:")]))
        run.record("the bytes of bad.png, which no preview could decode, are not in the app's export cache at all", cache_holds(dev, "NOTAPICTUREMARKER") is False, str(cache_holds(dev, "NOTAPICTUREMARKER")))
        svg_cell = cells["art.svg"]["bounds"]
        svg_pixels = screen_pixels(dev, [(svg_cell[0] + (svg_cell[2] - svg_cell[0]) * i // 8, svg_cell[1] + (svg_cell[3] - svg_cell[1]) * j // 8) for i in range(1, 8) for j in range(1, 8)])
        run.record("the SVG's square is a type icon, not a preview: none of the chart's colours (an icon-only cell stays a placeholder)", not any(near(px, (0xc0, 0x62, 0x2f)) or near(px, (0x3f, 0x6a, 0xa8)) for px in svg_pixels) and "art.svg" not in thumb_log(), f"{svg_pixels[:4]}; no preview was even asked for art.svg: {'art.svg' not in thumb_log()}")
        shot(run, "pictures-01-grid")

        # 2. a tap on a png, jpg, webp or gif: the app's own viewer, no other app
        for name in ("a.png", "b.jpg", "c.webp", "d.gif"):
            node = desc_node(run.look(), name)
            dev.tap_at(*node["center"])
            run.expect(aw["AGENT_IMAGE"], field="desc", timeout=60)
            run.expect_button(aw["OPEN_SAVE"])
            run.expect_button(aw["OPEN_SHARE"])
            run.absent(aw["IMAGE_NOT_SHOWN"])
            focus = resumed()
            run.record(f"{name} opens in the app's picture viewer, not another app", "AcpImageActivity" in focus and not re.search(r"Chooser|Resolver|chrome|gallery|photos", focus, re.I), focus.strip()[:200])
            if name == "b.jpg":
                shot(run, "pictures-02-viewer-jpg")
            back(run)
            run.expect(caps(fw["ROOT"] + " (top level)"), timeout=30)

        # 3. an SVG: drawn on the device, shown as a picture, the PNG or the original on Save and Share
        dev.tap_at(*desc_node(run.look(), "art.svg")["center"])
        run.expect("Picture of the page art.svg", field="desc", timeout=60)
        run.expect_button(aw["OPEN_SAVE"])
        run.expect_button(aw["OPEN_SHARE"])
        run.absent_button(aw["OPEN_PAGE_TEXT"])
        run.absent_button(aw["OPEN_BROWSER"])
        calls = (Path(host.server.dir) / "preview-calls.log").read_text().splitlines()
        run.record("the host drew art.svg (one call, the session's own file)", len(calls) == 1 and calls[0].endswith(" work art.svg"), str(calls))
        shot(run, "pictures-03-svg-viewer")
        listed = host.server.get(f"/v1/acp/sessions/{session.name}/preview?path=art.svg")[1]
        run.record("the host sends no text for a picture", "text" not in listed, str(listed))
        svg_tiles = [(session / "media" / tile["media"]).read_bytes() for tile in listed["tiles"]]
        before = set(media_rows(dev, images))
        run.tap(aw["OPEN_SAVE"])
        run.expect(aw["OPEN_SVG_WHICH"], timeout=20)
        run.expect(aw["OPEN_SVG_PICTURE"])
        run.expect(aw["OPEN_SVG_FILE"])
        shot(run, "pictures-04-svg-which")
        tap_button(run, aw["OPEN_SVG_PICTURE"])
        detail, same = saved_stitched(dev, images, "art.png", "Pictures/Sminarium", before, svg_tiles)
        run.record("Save > the picture published art.png in Pictures/Sminarium: the host's drawing as one picture", same, detail)
        before = set(media_rows(dev, downloads))
        run.tap(aw["OPEN_SAVE"])
        run.expect(aw["OPEN_SVG_WHICH"], timeout=20)
        tap_button(run, aw["OPEN_SVG_FILE"])
        detail, same = saved_fresh(dev, downloads, "art.svg", "Download/Sminarium", before, PICTURES_SVG.encode())
        run.record("Save > the original published art.svg in Download/Sminarium with the file's own bytes", same, detail)
        run.record("positive control for the cache search: the SVG just saved is found in the export cache by its own text", cache_holds(dev, "circle") is True, str(cache_holds(dev, "circle")))
        run.tap(aw["OPEN_SHARE"])
        run.expect(aw["OPEN_SVG_WHICH"], timeout=20)
        tap_button(run, aw["OPEN_SVG_FILE"])
        chooser = system_chooser(dev, True)
        run.record("Share > the original opens the system chooser", bool(chooser), chooser)
        leave_chooser(run, back_to="AcpImageActivity")
        if not run.seen(aw["OPEN_SAVE"], scroll=False):  # API 37: the share sheet's launcher took the viewer with it; the picture is opened again (the viewer itself is checked above)
            run.record("note: the viewer was gone after the share sheet closed (API 37 chooser launcher); reopened", True, "")
            dev.tap_at(*desc_node(run.look(), "art.svg")["center"])
            run.expect("Picture of the page art.svg", field="desc", timeout=60)
        run.tap(aw["OPEN_SAVE"])
        run.expect(aw["OPEN_SVG_WHICH"], timeout=20)
        tap_button(run, aw["OPEN_CANCEL"])
        run.expect_button(aw["OPEN_SAVE"])  # Cancel leaves the viewer as it was
        # the agent writes other bytes of the SAME length under the name after the picture was drawn: the original is not exported (the phone holds the hash of what was drawn); the picture still is
        replaced = PICTURES_SVG.replace("e9e3d4", "e9e3d5")
        run.record("the replacement has the same length as what was drawn", len(replaced) == len(PICTURES_SVG) and replaced != PICTURES_SVG, "")
        (work[0] / "art.svg").write_text(replaced)
        before = set(media_rows(dev, downloads))
        dev.shell("logcat -c")
        run.tap(aw["OPEN_SAVE"])
        run.expect(aw["OPEN_SVG_WHICH"], timeout=20)
        tap_button(run, aw["OPEN_SVG_FILE"])
        told = run.seen(AcpWording_failed_prefix(aw), scroll=False) or any(AcpWording_failed_prefix(aw) in (n["text"] or "") for n in run.look())  # the toast of the refused fetch
        for _ in range(8):
            if told:
                break
            dev.sleep(1)
            told = any(AcpWording_failed_prefix(aw) in (n["text"] or "") for n in run.look())
        detail, same = saved_fresh(dev, downloads, "art.svg", "Download/Sminarium", before, replaced.encode(), timeout=5)
        rejected = "download rejected: sha256 differs for art.svg" in dev.shell("logcat -d -s PbaOpen:I")  # the app logs the very refusal of the hash check: this attempt fetched the replacement and refused it
        refused_ok = rejected and not same and "no new row" in detail
        run.record("Save > the original of a file replaced by same-length bytes since it was drawn publishes nothing (the app's own refusal toast is recorded in the detail when the dump shows it)", refused_ok, f"hash refusal logged by the app: {rejected}; toast seen: {bool(told)}; {detail}")
        run.expect_button(aw["OPEN_SAVE"])
        # the differential: the SAME attempt, with the file put back to the bytes that were drawn, works. So the refusal above was the content (the hash), not a stalled fetch or a tap that missed
        (work[0] / "art.svg").write_text(PICTURES_SVG)
        before = set(media_rows(dev, downloads))
        run.tap(aw["OPEN_SAVE"])
        run.expect(aw["OPEN_SVG_WHICH"], timeout=20)
        tap_button(run, aw["OPEN_SVG_FILE"])
        detail, same = saved_fresh(dev, downloads, "art.svg", "Download/Sminarium", before, PICTURES_SVG.encode(), timeout=30)
        run.record("the same Save > original, once the file holds the drawn bytes again, publishes it: the refusal was the bytes, not the transfer", refused_ok and same, f"refused before: {refused_ok}; {detail}")
        back(run)
        to_files()

        # 4. a long page is one picture that scrolls; Save writes it as one PNG
        run.tap(fw_group(fw, 0))
        run.tap("long.html")
        run.expect("Picture of the page long.html", field="desc", timeout=60)
        dev.sleep(2)
        shot(run, "pictures-05-long-top")
        seen_now = run.look()  # one dump for the viewer's bounds and for the absences (a dump that failed has no viewer, so the check cannot pass on it); no sweep: swipes here scroll the picture
        viewer_node = find(seen_now, "Picture of the page long.html", "desc")
        run.record("no parts and no arrows in a readable dump of the viewer", viewer_node is not None and find(seen_now, aw["OPEN_PREVIOUS"], "desc") is None and find(seen_now, aw["OPEN_NEXT"], "desc") is None and find(seen_now, "Part 1 of 4") is None, "on screen: " + " | ".join(texts(seen_now, 20)))
        viewer = viewer_node["bounds"]  # (left, top, right, bottom): the picture view, whatever the screen's size
        right = viewer[2] - 60  # right of the written "TILE n": the gradient only
        top_px = screen_pixel(dev, right, viewer[1] + 80)
        run.record("the top of the page shows the first tile's colours (the host's gradient starts at about 255, 120, 80)", top_px is not None and all(abs(a - b) <= 30 for a, b in zip(top_px, (255, 120, 80))), f"{top_px}")
        for step in range(60):  # to the end of the page: until the last tile's colour shows (a tablet scales the page taller than a phone does)
            dev.swipe(up=True)
            dev.sleep(0.5)
            if step % 5 == 4:
                px = screen_pixel(dev, right, viewer[3] - 80)
                if px is not None and all(abs(a - b) <= 30 for a, b in zip(px, (55, 220, 230))):
                    break
        dev.sleep(3)  # the tiles that came into view are fetched and decoded
        end_px = screen_pixel(dev, right, viewer[3] - 80)
        run.record("the end of the page shows the LAST tile's colours (the gradient ends at about 55, 220, 230): a later tile that is blank or black fails this", end_px is not None and all(abs(a - b) <= 30 for a, b in zip(end_px, (55, 220, 230))), f"{end_px}")
        shot(run, "pictures-06-long-scrolled")
        listed = host.server.get(f"/v1/acp/sessions/{session.name}/preview?path=long.html")[1]
        tiles = [(session / "media" / tile["media"]).read_bytes() for tile in listed["tiles"]]
        before = set(media_rows(dev, images))
        run.tap(aw["OPEN_SAVE"])
        detail, same = saved_stitched(dev, images, "long.png", "Pictures/Sminarium", before, tiles, timeout=60)
        run.record("Save published long.png in Pictures/Sminarium: one picture, the host's four tiles one under the other, every pixel equal", same, detail)
    finally:
        host.close()
        shutil.rmtree(fixtures, ignore_errors=True)


def fw_group(fw, number):
    """The label of the Files screen's type chip number `number` (0 All, 1 Pictures, ...), read from AcpFilesWording's chip list."""
    source = (HERE / "src" / "AcpFilesWording.java").read_text(encoding="utf-8")
    return re.search(r'GROUP = \{([^}]*)\}', source).group(1).replace('"', "").split(", ")[number].strip()


def input_shown(dev):
    """True or False when `dumpsys input_method` (read alone, with its own exit status, not through a pipe) succeeded and every mInputShown field in it says the same thing; None when it
    did not (a timeout, a failed or partial dump, no such field, fields that disagree)."""
    code, out = dev.adb("shell", "dumpsys input_method")
    if code != 0:
        return None
    states = set(re.findall(r"\bmInputShown=(true|false)\b", out))
    return states == {"true"} if len(states) == 1 else None


IME_FRAME = re.compile(r"type=(?:ime|ITYPE_IME)\b[^\n]*?\bframe=\[(\d+),(\d+)\]\[(\d+),(\d+)\][^\n]*?\bvisible=true")


def keyboard_top(dev):
    """The top edge, in pixels, of the on-screen keyboard now: the input-method insets source `dumpsys window` lists (`type=ime frame=[l,t][r,b] ...
    visible=true`; `ITYPE_IME` on Android 11). None when no keyboard is up or the dump could not be read."""
    code, out = dev.adb("shell", "dumpsys window", timeout=60)
    if code != 0:
        return None
    tops = [int(found.group(2)) for found in IME_FRAME.finditer(out)]
    return min(tops) if tops else None


def entry_above_keyboard(run, what, *labels, timeout=10):
    """With the keyboard up (the keypad is opened by a tap on the boxes), every one of `labels` (a text on the screen, or the description of a node) is on the
    screen and ends above the keyboard's top edge: nothing the user needs is under it (owner, 27 November 2026). Waits for the page to follow the keyboard (it scrolls the entry into view)."""
    deadline = time.monotonic() + timeout
    whole = whole_field_height(run.dev) if run.w["CODE_FIELD"] in labels else 0
    while True:
        top, nodes, bad = keyboard_top(run.dev), run.look(), []
        if top is None:
            bad.append("no keyboard frame")
        for label in labels:
            if label == run.w["CODE_FIELD"]:  # the field itself (its description), never the label above it that has the same words in its text
                node = next((n for n in nodes if n["desc"].startswith(label)), None)
                if node is not None and node["bounds"][3] - node["bounds"][1] < whole - 2:
                    bad.append(f"{label[:30]!r} is cut: {node['bounds'][3] - node['bounds'][1]} px of {whole}")
            else:
                node = next((n for n in nodes if n["text"].startswith(label)), None)
            if node is None:
                bad.append(f"{label[:30]!r} not on screen")
            elif top is not None and node["bounds"][3] > top:
                bad.append(f"{label[:30]!r} ends at {node['bounds'][3]}, below the keyboard's top {top}")
        if not bad or time.monotonic() >= deadline:
            run.record(f"with the keyboard up, {what} are above it", not bad, "; ".join(bad))
            return
        run.dev.sleep(0.7)


def whole_field_height(dev):
    """The height in pixels of the six boxes when none of them is cut off (56 dp at the display's density now)."""
    density = int(re.findall(r"\d+", dev.shell("wm density").strip().splitlines()[-1])[0])
    return round(56 * density / 160)


def keyboard_state(run, when):
    """True or False, read from `dumpsys input_method`; a state that cannot be read FAILS the row (it is never taken for a closed keyboard)."""
    shown = input_shown(run.dev)
    run.record(f"the keyboard state could be read {when} (mInputShown=true or false)", shown is not None, "dumpsys input_method gave no mInputShown")
    return shown


def scenario_files_search_back(run):
    """What Back does on the Files screen with the search box focused and the on-screen keyboard open (PR #177): the screen's Back is designed as "out of the
    search, then up a folder, then leave", and on an Android 17 emulator an injected Back with the keyboard open cleared the search. Pairs with a workstation host
    (an emulator at 10.0.2.2, a real device on USB through `adb reverse`), one fake turn writes notes/a.txt and b.txt, Options > Files, a tap on the search box,
    `a` typed with `input text` (no input method is switched off: the keyboard stays open, `mInputShown=true`), then ONE Back, then a second. Both outcomes are
    written into the row's notes whatever they are; the checks say whether the design held: the first Back closed the keyboard and kept the search text, the
    second cleared the search and stayed on Files."""
    w, dev = run.w, run.dev
    aw = load_wording(HERE / "src" / "AcpWording.java")
    fw = load_wording(HERE / "src" / "AcpFilesWording.java")
    host = pair_with_host(run, signed_in="test-acp-full")
    try:
        run.tap(w["NEW_TASK"])
        box = run.expect(NEW_TASK_HINT, timeout=60)
        dev.tap_at(*box["center"])
        dev.sleep(0.5)
        type_long(run, "@fake " + json.dumps({"write": {"notes/a.txt": "a", "b.txt": "b"}, "chunks": ["Done."]}, separators=(",", ":")))
        dev.hide_keyboard()
        run.tap(w["SEND"])
        run.expect("Finished \u00b7", timeout=90)
        run.tap(OPTIONS)
        run.tap(aw["OP_FILES"])
        run.expect(fw["TITLE"], timeout=30)
        search = run.expect(fw["SEARCH_HINT"])
        dev.tap_at(*search["center"])
        deadline = time.monotonic() + 6
        while not input_shown(dev) and time.monotonic() < deadline:
            dev.sleep(0.5)
        dev.sleep(1.0)
        dev.shell("input text a")  # not type_exact: that switches the input methods off on an emulator, and then no keyboard is left to close
        dev.sleep(1.5)
        before = keyboard_state(run, "after the tap on the search box")
        run.record("the keyboard is open with the search box focused (mInputShown=true)", before, f"mInputShown={str(before).lower()}")
        shot(run, "search-back-1-keyboard-open")

        def state():
            """(keyboard shown, search text or "" while only the hint shows, on the Files screen), read together."""
            shown = keyboard_state(run, "when the state was read")
            nodes = run.look()
            edit = next((n for n in nodes if n["editable"] and n["text"] not in ("", fw["SEARCH_HINT"])), None)
            files = bool(edit or find(nodes, fw["TITLE"]) or find(nodes, fw["SEARCH_HINT"]) or find(nodes, fw["CLEAR_SEARCH"], "desc"))
            return shown, edit["text"] if edit else "", files

        typed = state()
        back(run)
        dev.sleep(1.0)
        first = state()
        shot(run, "search-back-2-after-first-back")
        back(run)
        dev.sleep(1.0)
        second = state()
        shot(run, "search-back-3-after-second-back")
        run.note(f"typed a: keyboard shown {typed[0]}, search text {typed[1]!r}, on Files {typed[2]}; "
                 f"first Back: keyboard shown {first[0]}, search text {first[1]!r}, on Files {first[2]}; "
                 f"second Back: keyboard shown {second[0]}, search text {second[1]!r}, on Files {second[2]}; "
                 f"Android {dev.shell('getprop ro.build.version.release').strip()} (API {dev.sdk()}), {'emulator' if dev.is_emulator() else 'real device'}")
        run.record("the typed letter is in the search box", typed[1].lower() == "a", f"search text {typed[1]!r}")
        run.record("one Back closes the keyboard and keeps the search", not first[0] and first[1].lower() == "a" and first[2],
                   f"keyboard shown {first[0]}, search text {first[1]!r}, on Files {first[2]}")
        run.record("a second Back clears the search and stays on Files", not second[0] and second[1] == "" and second[2],
                   f"keyboard shown {second[0]}, search text {second[1]!r}, on Files {second[2]}")
    finally:
        end_host(run, host)


def scenario_acp_attach(run):
    """D76 (24 November 2026): "Attach a document" does not take a recording. Fixtures made on the workstation: a text file, a `.wav` and an `.m4a`
    voice note, an audio-only `.3gp` (Android types it `video/3gpp`, so the picker offers it) and a real `.3gp` video. First Android's own picker,
    opened WITHOUT the filter, must list every fixture, so a later absence is the app's doing. Then in the app's picker the text file is enabled and
    both voice notes are shown and disabled (DocumentsUI greys out files outside EXTRA_MIME_TYPES rather than hiding them); a tap on one takes
    nothing. The audio-only `.3gp` is picked and refused with "Voice notes aren't supported yet." (its tracks are read from the bytes); the real
    video and the text file are taken and show as the app's chips."""
    import math
    import subprocess
    import tempfile
    import wave
    w, dev = run.w, run.dev
    note, wav, m4a, voice3gp, video3gp = "d76-notes.txt", "d76-voice-note.wav", "d76-voice-note.m4a", "d76-voice-only.3gp", "d76-video.3gp"
    work = Path(tempfile.mkdtemp(prefix="pba-d76-"))
    with wave.open(str(work / wav), "wb") as out:  # one second of a 440 Hz tone: a valid recording
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(b"".join(int(8000 * math.sin(2 * math.pi * 440 * i / 16000)).to_bytes(2, "little", signed=True) for i in range(16000)))
    made = [subprocess.run(args, capture_output=True, text=True) for args in (
        ["ffmpeg", "-v", "error", "-y", "-i", str(work / wav), "-c:a", "aac", str(work / m4a)],
        ["ffmpeg", "-v", "error", "-y", "-i", str(work / wav), "-c:a", "aac", "-f", "3gp", str(work / voice3gp)],
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=176x144:rate=10:duration=1", "-i", str(work / wav),
         "-c:v", "mpeg4", "-c:a", "aac", "-shortest", "-f", "3gp", str(work / video3gp)])]
    run.record("the fixtures were made", all(m.returncode == 0 for m in made) and all((work / n).exists() for n in (m4a, voice3gp, video3gp)),
               " ".join(m.stderr[:120] for m in made))
    names = (note, wav, m4a, voice3gp, video3gp)
    (work / note).write_text("hello\n")
    host = pair_with_host(run, signed_in="test-acp-full")

    def open_downloads():
        run.expect_any("Recent", "Downloads", "Download", timeout=30)  # the system's picker is up
        dev.sleep(2)
        run.tap("Show roots")  # the drawer: Recent lists only some files, the folder lists every one
        dev.sleep(1)
        run.tap("Downloads")
        dev.sleep(2)

    def rows():
        nodes = dev.dump()
        return {name: [n for n in nodes if n["text"] == name] for name in names}

    def open_attach_doc():
        if not run.seen("Attach a document", scroll=False):
            plus = run.expect("Add photo, file, or command", field="desc")
            dev.tap_at(*plus["center"])
            dev.sleep(0.5)
        run.tap("Attach a document")

    def pick(name):
        open_attach_doc()
        open_downloads()
        found = rows()
        run.record(f"{name} is on the picker's screen and can be picked", bool(found[name]) and all(n["enabled"] for n in found[name]))
        run.tap(name)

    try:
        dev.shell("mkdir -p /sdcard/Download")
        for name in names:
            code, said = dev.adb("push", str(work / name), f"/sdcard/Download/{name}")
            run.record(f"{name} was put in Download", code == 0, said[-120:])
            dev.shell(f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d file:///sdcard/Download/{name} >/dev/null")
        dev.shell("am start -a android.intent.action.OPEN_DOCUMENT -t '*/*' -c android.intent.category.OPENABLE")  # the same picker with no filter
        open_downloads()
        unfiltered = rows()
        run.record("an unfiltered picker lists every fixture on one screen", all(unfiltered[name] for name in names),
                   str({name: len(found) for name, found in unfiltered.items()}))
        back(run)
        run.tap(w["NEW_TASK"])
        run.expect(NEW_TASK_HINT, timeout=60)
        dev.hide_keyboard()
        open_attach_doc()
        open_downloads()
        shot(run, "20-picker-no-audio")
        found = rows()
        # Android's picker (DocumentsUI) greys out files outside EXTRA_MIME_TYPES rather than hiding them (seen 24 November 2026): both voice notes
        # must be on this screen (the same screen listed them unfiltered) and disabled
        run.record("the app's picker shows both voice notes greyed out and the text file enabled",
                   all(found[name] and not any(n["enabled"] for n in found[name]) for name in (wav, m4a)) and found[note] and all(n["enabled"] for n in found[note]),
                   str({name: [n["enabled"] for n in nodes] for name, nodes in found.items()}))
        dev.tap_at(*found[m4a][0]["center"])  # a tap on the greyed-out voice note takes nothing: the picker stays
        dev.sleep(2)
        run.record("a tap on the voice note takes nothing", any(n["text"] == note for n in dev.dump()))
        run.tap(note)  # a text file is taken as before
        run.expect(note + " \u00b7 6 bytes", timeout=30)  # the attachment chip, not the picker's row
        pick(voice3gp)  # typed video/3gpp, so the picker offers it: the bytes say it is only sound
        run.expect("Voice notes aren't supported yet.", timeout=30)
        composer = [n["text"] for n in dev.dump() if n["text"]]  # one readable snapshot holds the refusal and no chip of the recording
        run.record("the recording was refused and not attached", "Voice notes aren't supported yet." in composer
                   and not any(t.startswith(voice3gp + " \u00b7") for t in composer), " | ".join(composer)[:300])
        pick(video3gp)  # a real video in the same container is taken
        run.expect(video3gp + " \u00b7", timeout=30)
        run.expect(note + " \u00b7 6 bytes")  # the text file is still attached
        run.absent("Voice notes aren't supported yet.")
    finally:
        dev.shell("rm -f " + " ".join(f"/sdcard/Download/{name}" for name in names))
        host.close()


def scenario_acp_last_task(run):
    """Issue #110: under each agent on New task a line says when its last task ran. A fresh host: "No tasks yet". A task is run with Test agent,
    and one with Test agent (resume) whose conversation is then deleted from its Options. Within the first minute no "Last task" line shows (the user
    has just done it); after a minute both say "Last task N min ago", the deleted one from the time the phone kept, and the next agent "No tasks yet"."""
    w, dev = run.w, run.dev
    resume, after = TEST_AGENT + " (resume)", TEST_AGENT + " (new)"
    host = pair_with_host(run)

    def new_task():
        dev.launch("PhoneActivity", link="real")
        run.tap(w["NEW_TASK"])
        run.expect(WHICH_AGENT, timeout=40)

    def one_task(agent):
        run.tap(agent)
        box = run.expect(NEW_TASK_HINT, timeout=40)
        dev.tap_at(*box["center"])
        dev.sleep(0.5)
        type_text(run, '@fake {"chunks":["All done."]}')
        dev.hide_keyboard()
        run.tap(w["SEND"])
        run.expect(FINISHED, timeout=60)

    def card_line(title, below):
        """The text under `title` in its card: the nodes between its title and the next card's title `below`."""
        top, bottom = find(run.nodes, title), find(run.nodes, below)
        if not (top and bottom):
            return []
        return [n["text"] for n in run.nodes if top["bounds"][1] < n["bounds"][1] < bottom["bounds"][1] and n["text"]]

    try:
        run.tap(w["NEW_TASK"])
        run.expect(WHICH_AGENT, timeout=40)
        run.expect("No tasks yet")
        shot(run, "20-no-tasks-yet")
        one_task(TEST_AGENT)
        node = run.expect("Back", field="desc")
        dev.tap_at(*node["center"])
        dev.sleep(1)
        new_task()
        run.expect("No tasks yet", timeout=30)  # the lines are read after the list is drawn: wait for them before checking one is absent
        run.absent("Last task")  # inside the first minute: nothing said
        one_task(resume)
        dev.hide_keyboard()
        run.tap(OPTIONS)
        delete_btn = run.expect("Delete this task from", field="desc")
        dev.tap_at(*delete_btn["center"])
        dev.sleep(1)
        confirm = next((n for n in dev.dump() if n["clickable"] and n["text"].lower().startswith("delete this task from")), None)
        run.record("the delete dialog's button", confirm is not None)
        dev.tap_at(*confirm["center"])
        run.expect(w["NEW_TASK"], timeout=40)  # deleted: the conversation closes onto home
        dev.sleep(65)
        new_task()
        run.expect("Last task 1 min ago", timeout=30)
        dev.sleep(1)
        run.nodes = dev.dump()
        mine, deleted, unused = card_line(TEST_AGENT, resume), card_line(resume, after), card_line(after, TEST_AGENT + " (plain)")
        said = lambda lines: any(t.startswith("Last task ") and t.endswith(" min ago") for t in lines)
        run.record("Test agent's card says when its task ran", said(mine), str(mine))
        run.record("the deleted conversation's agent still says when its task ran", said(deleted), str(deleted))
        run.record("the next agent's own card says No tasks yet", "No tasks yet" in unused, str(unused))
        shot(run, "21-last-task-ago")
    finally:
        host.close()


def scenario_acp_model_resting(run):
    """D94: Free up -> Resting banner; change model and effort from Superpowers -> Change while Resting; remember default model for new tasks; wake with updated model on next message."""
    w, dev = run.w, run.dev
    host = pair_with_host(run, signed_in="test-acp-full")
    try:
        run.tap(w["NEW_TASK"])
        run.expect(NEW_TASK_HINT, timeout=60)
        run.expect("Test agent (full) \u00b7 Fast", timeout=60)
        box = run.expect(NEW_TASK_HINT)
        dev.tap_at(*box["center"])
        dev.sleep(0.5)
        type_text(run, "hello")
        dev.hide_keyboard()
        run.tap(w["SEND"])
        run.expect("echo: hello", timeout=40)
        run.expect("Finished \u00b7", timeout=40)

        run.tap(OPTIONS)
        run.tap("Free up")
        dev.sleep(1)
        confirm = next((n for n in dev.dump() if n["clickable"] and n["text"].lower() == "free up"), None)
        run.record("the free up dialog's button", confirm is not None, str([n["text"] for n in run.look() if n["clickable"]]))
        dev.tap_at(*confirm["center"])
        run.expect("Resting \u00b7 Next message wakes Test agent (full) on Fast (Medium)", timeout=40)
        run.expect("Reply to wake with Fast\u2026")
        shot(run, "01-resting-banner")

        run.tap(OPTIONS)
        shot(run, "02-superpowers-resting")
        run.tap("Change")
        run.expect("Test agent (full) \u00b7 Model")
        run.expect("Applies on your next message")
        run.expect("Save for next message")
        run.tap("Smart")
        high_pill = run.expect("Effort: High. Step 3 of 3", field="desc")
        dev.tap_at(*high_pill["center"])
        run.tap("Use Smart as default for new Test agent (full) tasks")
        shot(run, "03-model-sheet-resting")
        run.tap("Save for next message")

        run.expect("Resting \u00b7 Next message wakes Test agent (full) on Smart (High)", timeout=40)
        run.expect("Reply to wake with Smart\u2026")
        shot(run, "04-resting-updated")

        box = run.expect("Message to the agent", field="desc")
        dev.tap_at(*box["center"])
        dev.sleep(0.5)
        type_text(run, "Wake up")  # a real phone's keyboard capitalises the composer's first letter (the OPPO, D104)
        dev.hide_keyboard()
        run.tap(w["SEND"])
        run.expect("echo: Wake up", timeout=60)
        run.expect("Finished \u00b7", timeout=40)
        run.expect("Test agent (full) \u00b7 Smart")

        run.tap(OPTIONS)
        run.expect("Effort: High", timeout=20)
        back(run)

        back_btn = run.expect("Back", field="desc")
        dev.tap_at(*back_btn["center"])
        run.expect(w["NEW_TASK"], timeout=30)
        run.tap(w["NEW_TASK"])
        run.expect(NEW_TASK_HINT, timeout=60)
        run.expect("Test agent (full) \u00b7 Smart", timeout=60)
        shot(run, "05-new-task-default-smart")
    finally:
        host.close()


def scenario_home_needs_you(run):
    """R4-18, on a host with one agent signed in (the fake one): once the tasks were read and none waits, home says "Nothing needs you."; a task that
    asks for permission then shows under Needs you directly below New task, and that line is gone."""
    w, dev = run.w, run.dev
    host = pair_with_host(run, signed_in="test-acp")
    try:
        run.expect(w["NOTHING_NEEDS_YOU"], timeout=60)
        shot(run, "00-home-nothing-needs-you")
        run.tap(w["NEW_TASK"])
        run.expect(NEW_TASK_HINT, timeout=60)
        box = run.expect(NEW_TASK_HINT)
        dev.tap_at(*box["center"])
        dev.sleep(0.5)
        type_text(run, "@fake " + json.dumps({"permission": {"title": "Run make"}, "chunks": ["Waiting for you."]}, separators=(",", ":")))
        dev.hide_keyboard()
        run.tap(w["SEND"])
        dev.sleep(8)
        dev.launch("PhoneActivity", link="real")
        run.expect("Needs you", timeout=60)
        run.absent(w["NOTHING_NEEDS_YOU"])
        run.expect_button(w["NEW_TASK"])
        shot(run, "10-home-needs-you")
    finally:
        host.close()


def new_task_with(run, agent, text):
    """From a fresh home: New task, `agent` in the chooser, `text` as the one message (it becomes the task's title) and the turn to its end."""
    w, dev = run.w, run.dev
    dev.launch("PhoneActivity", link="real")
    run.tap(w["NEW_TASK"])
    run.expect(WHICH_AGENT, timeout=40)
    run.tap(agent)
    box = run.expect(NEW_TASK_HINT, timeout=40)
    dev.tap_at(*box["center"])
    dev.sleep(0.5)
    type_text(run, text)
    dev.hide_keyboard()
    run.tap(w["SEND"])
    run.expect(FINISHED, timeout=60)


def tap_described(run, description):
    """Taps the control whose content description is exactly `description` (a filter chip, the search box's clear button): the words of a chip are also in the rows' agent tags, so a
    tap by text could land on a row."""
    node = run.expect(description, field="desc")
    run.record(f"{description!r} is the control's own description", node["desc"] == description, node["desc"])
    run.dev.tap_at(*node["center"])
    run.dev.sleep(0.8)
    run.checks[-1]["check"] = f"taps {description[:70]!r}"


def type_in_search(run, text):
    """Types into the board's search box (found by its description), then closes the keyboard."""
    box = run.expect(BOARD_SEARCH_HINT, field="desc")
    run.dev.tap_at(*box["center"])
    run.dev.sleep(0.5)
    type_text(run, text)
    run.dev.hide_keyboard()


def wait_gone(run, text, timeout=15, page=False, gone_from=None):
    """`text` leaves the screen within `timeout` seconds (a filter redraws the board in place, a moment after the key or the tap). An empty dump is no answer: only a readable
    screen without `text` counts. With `page`, the whole page is swept too (a task row filtered out can sit below the fold, where one viewport would not show it), every
    viewport read. With `gone_from` (an activity's class name, or the app's package) the resumed activity must be named by dumpsys and no longer be that one, as back_walk.py's
    top() check does: a dialog laid over the same screen would show no `text` either."""
    deadline = time.monotonic() + timeout
    while True:
        before = run.empty_reads
        nodes = run.look()
        top = run.dev.top_activity() if gone_from is not None else ""
        if nodes and not find(nodes, text) and (gone_from is None or (top and gone_from not in top)):
            if not page:
                break
            if run.seen(text) is None and run.empty_reads == before and run.nodes:
                for _ in range(5):
                    run.dev.swipe(up=False)  # back to the top of the page for the next check
                break
        if time.monotonic() >= deadline:
            run.record(f"{text[:70]!r} goes", False, ("on screen: " + " | ".join(texts(run.nodes))) if run.nodes else "the screen could not be read")
        run.dev.sleep(POLL_S)
    run.record(f"{text[:70]!r} is gone", True)


def scenario_home_tabs_filter(run):
    """D94 item 4 on a workstation host with two agents that each ran one task (Test agent: "Alpha report"; Test agent (resume): "Beta budget"). The Tasks tab has the search box, the
    agent chips (All (2) and one per agent) and the board's groups; Device & Setup has the Import shortcut and the Set-up rows, hides New task, and Back from it is the Tasks tab, not
    the app. A search hides the other agent's task; the clear button, and Back, bring it back. An agent chip filters; a search that matches nothing says "No matching tasks." and Clear
    filters restores everything. The full board (AcpBoardActivity) filters the same way, and its Back clears the search first and then leaves. Back on the Tasks tab leaves the app."""
    w, dev = run.w, run.dev
    resume = TEST_AGENT + " (resume)"
    alpha, beta = "Alpha report", "Beta budget"
    host = pair_with_host(run)
    try:
        new_task_with(run, TEST_AGENT, alpha)
        new_task_with(run, resume, beta)
        dev.launch("PhoneActivity", link="real")
        # The Tasks tab.
        run.expect(w["NEW_TASK"], timeout=60)
        run.expect(w["TAB_TASKS"])
        run.expect(w["TAB_DEVICE"])
        run.expect(alpha, timeout=60)
        run.expect(beta)
        run.expect("Done")  # the board's groups are inline, not behind an "All tasks" link
        run.absent_button(OPEN_BOARD)
        run.expect(BOARD_SEARCH_HINT, field="desc")
        run.expect("All (2), selected", field="desc")
        run.expect(TEST_AGENT, field="desc")
        run.expect(resume, field="desc")
        run.absent(w["SIGN_INS_TITLE"])
        shot(run, "30-tasks-tab")
        # The other tab, and Back from it.
        run.tap(w["TAB_DEVICE"])
        run.expect(w["SETUP_TITLE"])
        run.expect(IMPORT_BUTTON)
        run.expect(w["SIGN_INS_TITLE"])
        run.expect(w["PREFERENCES_ROW"])
        run.absent_button(w["NEW_TASK"])  # New task is pinned on the Tasks tab only
        run.absent(alpha)
        shot(run, "31-device-and-setup-tab")
        back(run)
        run.expect(w["NEW_TASK"])  # Back from Device & Setup is the Tasks tab: the app is still in front
        run.expect(alpha)
        run.absent(w["SETUP_TITLE"])
        # A search, its clear button, and Back.
        type_in_search(run, "Alpha")
        wait_gone(run, beta, page=True)
        run.expect(alpha)
        shot(run, "32-search-alpha")
        tap_described(run, BOARD_SEARCH_CLEAR)
        run.expect(beta, timeout=15)
        run.expect(alpha)
        type_in_search(run, "Beta")
        wait_gone(run, alpha, page=True)
        run.expect(beta)
        back(run)  # an active search: the first Back clears it
        run.expect(alpha, timeout=15)
        run.expect(beta)
        run.expect(w["NEW_TASK"])
        # A search opens a folded group (the saved fold applies again when it clears): fold Done by its header, then search for a task's exact title.
        run.tap("Done")
        wait_gone(run, alpha, page=True)
        wait_gone(run, beta, page=True)
        type_in_search(run, alpha)
        run.expect_row(alpha, timeout=15)  # the task's row, not the search box that holds its title
        run.absent(beta)
        tap_described(run, BOARD_SEARCH_CLEAR)
        wait_gone(run, alpha, page=True)  # the search is gone: Done is folded again
        run.tap("Done")
        run.expect(alpha, timeout=15)
        run.expect(beta)
        # An agent chip, then a search that matches nothing.
        tap_described(run, TEST_AGENT)
        wait_gone(run, beta, page=True)
        run.expect(alpha)
        run.expect(TEST_AGENT + ", selected", field="desc")
        type_in_search(run, "zzzz")
        run.expect(BOARD_NO_MATCH)
        run.expect_button(BOARD_CLEAR_FILTERS)
        run.absent(alpha)
        shot(run, "33-no-match")
        run.tap(BOARD_CLEAR_FILTERS)
        run.expect(alpha, timeout=15)
        run.expect(beta)
        run.expect("All (2), selected", field="desc")
        run.absent("zzzz")  # the search box is empty again
        run.absent(BOARD_NO_MATCH)
        # The full board filters the same way, and Back clears the search before it leaves.
        dev.launch("AcpBoardActivity")
        run.expect(OPEN_BOARD)
        run.expect(alpha, timeout=40)
        run.expect(beta)
        run.expect(BOARD_SEARCH_HINT, field="desc")
        tap_described(run, resume)
        wait_gone(run, alpha, page=True)
        run.expect(beta)
        tap_described(run, "All (2)")
        run.expect(alpha, timeout=15)
        type_in_search(run, "Beta")
        wait_gone(run, alpha, page=True)
        shot(run, "34-board-search")
        back(run)
        run.expect(alpha, timeout=15)  # the search is cleared and the board is still there
        run.expect(OPEN_BOARD)
        back(run)
        wait_gone(run, OPEN_BOARD, timeout=10, gone_from=".AcpBoardActivity")  # the second Back leaves the board
        # Back on the Tasks tab, with no search, leaves the app.
        dev.launch("PhoneActivity", link="real")
        run.expect(w["NEW_TASK"], timeout=60)
        back(run)
        wait_gone(run, w["NEW_TASK"], timeout=10, gone_from=dev.package)  # the app is no longer in front
    finally:
        host.close()


# A Tailscale-range address (100.64.0.0/10) that nothing answers: the emulator's route to it silently drops the packets, as a tailnet path to a tablet whose Tailscale is off does.
SILENT_TAILNET = "100.127.255.1"
AWAY_WARNING = "can't be reached away from home: open Tailscale on it."


def watch(run, seconds, marks, label, stop_when=None):
    """Reads the screen about every 2 s for up to `seconds` and returns ({name: first second it was on screen}, {name: last second}) for the texts in `marks` ({name: text}).
    Every sample goes into the run's notes: the before and after timelines of the owner's review of 27 November 2026."""
    start = time.monotonic()
    first, last = {}, {}
    while True:
        nodes = run.look()
        elapsed = time.monotonic() - start  # taken when the read has ended: a slow read that began before a deadline cannot credit text that appeared after it
        seen = sorted(name for name, text in marks.items() if find(nodes, text))
        for name in seen:
            first.setdefault(name, round(elapsed, 1))
            last[name] = round(elapsed, 1)
        run.note(f"{label} t+{elapsed:4.1f}s: " + ((", ".join(seen) or "(none of them)") if nodes else "(screen not readable)"))
        if elapsed >= seconds or (stop_when is not None and stop_when(first)):
            return first, last
        run.dev.sleep(1)


def scenario_away_unreachable(run):
    """Owner's review of the Tailscale warning, 27 November 2026 (PR #182, D82): the tablet cannot be reached over the tailnet and the app is open away from home.
    The workstation host is the tablet; its listener is stopped, and the address it lists besides the emulator's own is a silent one in Tailscale's range, so the
    phone's connection attempts time out as they do against a tablet whose Tailscale is off. The phone's real connection is kept; only where the phone is
    ("away", this phone's Tailscale on) is scripted (`link=real away=away`, the away test seeded as passed 3 days ago).
      home       the app comes back to the front 50 s after the outage began: home must not say Ready, must say when the tablet was last reached, and the D82 sentence
                 must show within 40 s;
      task       a task opened while the tablet is out of reach says it cannot load it (not "Loading..." for ever), shows the D82 sentence, and Refresh answers on screen;
      away       the Away screen does not present the old test as the present state, and says what is true now.
    Every sample of the screen is in the row's notes; the checks are made after all three have been watched, so a failing build still shows all three timelines."""
    w, dev = run.w, run.dev
    host = pair_with_host(run, signed_in="test-acp", addresses=("10.0.2.2", SILENT_TAILNET))
    try:
        run.expect(w["NOTHING_NEEDS_YOU"], timeout=60)
        run.tap(w["NEW_TASK"])
        run.expect(NEW_TASK_HINT, timeout=60)
        box = run.expect(NEW_TASK_HINT)
        dev.tap_at(*box["center"])
        dev.sleep(0.5)
        type_text(run, "@fake " + json.dumps({"chunks": ["Done."]}, separators=(",", ":")))
        dev.hide_keyboard()
        run.tap(w["SEND"])
        run.expect("Finished \u00b7", timeout=40)
        sessions = sorted(p.name for p in Path(host.server.dir).glob("acp/sessions/*") if p.is_dir())
        run.record("the host made the one session this scenario opens later", len(sessions) == 1, str(sessions))
        session = sessions[0]
        # Away from home, this phone's Tailscale on, the tablet answering: home says Ready. The phone must also have learned the silent address (the host lists it on /gw/v1/info).
        dev.launch("PhoneActivity", link="real", away="away", seed="away_works")
        run.expect(w["DEVICE_READY"], timeout=60)
        deadline = time.monotonic() + 45
        while SILENT_TAILNET not in dev.shell(f"run-as {dev.package} cat {PAIRING_FILE}"):
            if time.monotonic() >= deadline:
                run.record("the phone learned the tablet's tailnet address from its answer", False)
            dev.sleep(2)
        shot(run, "01-home-ready")

        # --- home: the app is in the background while the tablet goes out of reach, and comes back to the front ---
        dev.shell("input keyevent KEYCODE_HOME")
        dev.sleep(1)
        host.listener_stop()
        run.note("the host's listener stopped; the app stays in the background for 50 s")
        dev.sleep(50)
        dev.shell(f"am start -n {dev.component('PhoneActivity')}")  # no extras and no new task: the same screen comes back (onResume), with what it showed before
        home_marks = {"ready": w["DEVICE_READY"], "checking": "Checking", "reconnecting": "Reconnecting to", "last_reached": "Last reached", "warning": AWAY_WARNING}
        home_first, home_last = watch(run, 80, home_marks, "home", stop_when=lambda first: "warning" in first)
        shot(run, "02-home-unreachable")

        # --- task: a cold start with the tablet down, then a task opened by its id ---
        dev.shell(f"am force-stop {dev.package}")
        dev.launch("PhoneActivity", link="real", away="away", seed="away_works")
        dev.sleep(3)
        dev.shell(f"am start -n {dev.component('AcpSessionActivity')} --es backend app --es id {session}")
        task_marks = {"loading": "Loading\u2026", "model_starting": "Model: getting ready", "cant_reach": "Can't reach", "cannot_load": "Can't load this task", "warning": AWAY_WARNING}
        task_first, task_last = watch(run, 80, task_marks, "task", stop_when=lambda first: "warning" in first)
        shot(run, "03-task-unreachable")
        run.tap(OPTIONS)
        run.expect("Refresh")
        run.tap("Refresh")
        refresh_first, _ = watch(run, 45, {"trying": "again\u2026", "still": "Still can't reach"}, "refresh", stop_when=lambda first: "still" in first)  # a loaded machine reads the screen only every 10 to 30 s
        shot(run, "04-task-refresh")

        # --- the Away screen ---
        dev.launch("AwayActivity")
        away_marks = {"works_claim": "Your connection works.", "passed_dated": "Passed on", "right_now": "Right now:", "cannot": "this phone can't reach", "silent": "Not answering now"}
        away_first, _ = watch(run, 12, away_marks, "away")
        shot(run, "05-away")

        problems = []

        def want(name, ok, detail):
            run.note(("ok     " if ok else "FAILED ") + name + ": " + detail)
            if not ok:
                problems.append(name)

        def within(seen, limit):
            return seen is not None and seen <= limit

        want("home: Ready is gone within 8 s of the app coming back", home_last.get("ready", -1) <= 8, f"last seen at {home_last.get('ready')}")
        said_down = [t for t in (home_first.get("reconnecting"), home_first.get("warning")) if t is not None]  # after 30 s of outage the header's words are the D82 sentence, not "Reconnecting to ..."
        want("home: it says it cannot reach the tablet within 10 s (the header or the sentence)", bool(said_down) and min(said_down) <= 10, f"first seen at {said_down}")
        want("home: it says when the tablet was last reached", "last_reached" in home_first, f"first seen at {home_first.get('last_reached')}")
        want("home: the D82 sentence shows within 40 s", within(home_first.get("warning"), 40), f"first seen at {home_first.get('warning')}")
        want("task: it says it cannot load within 12 s", within(task_first.get("cannot_load"), 12), f"first seen at {task_first.get('cannot_load')}")
        want("task: no \"Loading...\" after that", "loading" not in task_last or task_last["loading"] <= task_first.get("cannot_load", 0) + 1, f"last seen at {task_last.get('loading')}")
        want("task: no \"Model: getting ready\" for a task that cannot load", "model_starting" not in task_last or task_last["model_starting"] <= 12, f"last seen at {task_last.get('model_starting')}")
        want("task: the D82 sentence shows within 40 s", within(task_first.get("warning"), 40), f"first seen at {task_first.get('warning')}")
        want("task: Refresh ends with its failure on screen (\"Still can't reach\"), not with the spinner text", "still" in refresh_first, f"{refresh_first}")
        want("away: the old test is not claimed as the present state", "works_claim" not in away_first, f"{away_first}")
        want("away: the test result shows its date", "passed_dated" in away_first, f"{away_first}")
        want("away: it says what is true right now: the silent tablet cannot be reached", "cannot" in away_first, f"{away_first}")
        want("away: the tablet's step loses its tick", "silent" in away_first, f"{away_first}")
        run.record("the review's expectations all held (each is in the notes)", not problems, "; ".join(problems))
    finally:
        host.close()


def scenario_report(run):
    """The in-app report (Play's AI-content rule; owner, 12 December 2026: a Google Form, the email draft as the fallback). Opt-in and emulator only: it switches airplane
    mode on so the send FAILS, and never posts to the real form. Part 1, the session screen: Superpowers' Report opens the sheet (title, the four reasons, the note,
    the sentence on what is sent, Send disabled); Cancel closes it. Part 2, the one-shot task screen (scripted device, no network needed): a finished task shows
    the report entry; the sheet's Send stays disabled until a reason is picked; with airplane mode on, Send says the report was not sent and offers the email."""
    w, dev = run.w, run.dev
    words = load_wording(ACP_WORDING)
    if not dev.is_emulator():
        raise RuntimeError("report switches airplane mode on: it runs only on a pba-* emulator")

    def send_button():
        return next((n for n in run.look() if n["clickable"] and n["text"].lower() == words["REPORT_SEND"].lower()), None)

    def check_sheet(where):
        run.expect(words["REPORT_TITLE"])
        run.expect(words["REPORT_REASON"])
        for reason in REPORT_REASONS:
            run.expect(reason)
        run.expect(words["REPORT_NOTE_HINT"], field="desc")
        run.expect(words["REPORT_EXPLAIN"])
        button = send_button()
        run.record(f"{where}: Send is there and disabled before a reason is picked", button is not None and not button["enabled"], str(button))

    host = pair_with_host(run, signed_in="test-acp-full")
    try:
        run.tap(w["NEW_TASK"])
        run.expect(NEW_TASK_HINT, timeout=60)
        box = run.expect(NEW_TASK_HINT)
        dev.tap_at(*box["center"])
        dev.sleep(0.5)
        type_text(run, "hello")
        dev.hide_keyboard()
        run.tap(w["SEND"])
        run.expect("echo: hello", timeout=40)
        run.tap(OPTIONS)
        entry = run.seen(words["REPORT_SESSION"], field="desc", sheet=True)
        run.record("the session's Superpowers sheet has the report entry", entry is not None)
        dev.tap_at(*entry["center"])
        dev.sleep(1)
        check_sheet("session")
        shot(run, "01-report-sheet-session")
        cancel = next((n for n in run.look() if n["clickable"] and n["text"].lower() == w["CANCEL"].lower()), None)
        dev.tap_at(*cancel["center"])
        dev.sleep(1)
        run.absent(words["REPORT_TITLE"])
    finally:
        host.close()

    send_task(run, "ok")
    run.expect(w["TASK_FINISHED"], timeout=60)
    run.tap(words["REPORT_SESSION"])
    check_sheet("task")
    found = {key: dev.shell(f"settings get global {key}").strip() for key in ("airplane_mode_on", "wifi_on", "mobile_data")}
    run.note(f"network settings found: {found}")
    dev.shell("cmd connectivity airplane-mode enable")
    dev.shell("svc wifi disable")
    dev.shell("svc data disable")
    try:
        offline, seen = False, ""
        for _ in range(20):  # the form must be out of reach before Send is tapped: airplane mode alone may leave Wi-Fi on, and a failed ping alone proves little
            dev.sleep(1)
            settings = {key: dev.shell(f"settings get global {key}").strip() for key in ("airplane_mode_on", "wifi_on", "mobile_data")}
            default = dev.shell("dumpsys connectivity | grep -m1 'Active default network'").strip()
            seen = f"{settings} {default!r}"
            if settings == {"airplane_mode_on": "1", "wifi_on": "0", "mobile_data": "0"} and default.endswith("none"):
                offline = True
                break
        run.record("the emulator has no network (airplane mode on, Wi-Fi and data off, no default network) before Send, so no test reaches the real form", offline, seen)
        run.tap(REPORT_REASONS[3])
        button = send_button()
        run.record("Send is enabled once a reason is picked", button is not None and button["enabled"], str(button))
        note = run.expect(words["REPORT_NOTE_HINT"], field="desc")
        dev.tap_at(*note["center"])
        dev.sleep(0.5)
        dev.shell("input text 'TEST-emulator-offline'")
        dev.hide_keyboard()
        shot(run, "02-report-sheet-task-picked")
        dev.tap_at(*send_button()["center"])
        run.expect(words["REPORT_FAILED_TITLE"], timeout=40)  # in the sheet itself: offline, an immediate DNS failure
        run.expect(words["REPORT_TITLE"])  # the sheet stays
        run.expect("TEST-emulator-offline")  # with the note the user typed
        button = send_button()
        run.record("Send works again after a failed send", button is not None and button["enabled"], str(button))
        shot(run, "03-report-not-sent")
        run.absent(words["REPORT_SENT"])
        fallback = next((n for n in run.look() if n["clickable"] and n["text"].lower() == words["REPORT_OPEN"].lower()), None)  # dialog buttons are drawn in capitals
        run.record("the failure offers the email draft", fallback is not None, str([n["text"] for n in run.nodes if n["clickable"]]))
        dev.tap_at(*fallback["center"])
        dev.sleep(3)
        front = dev.shell("dumpsys activity activities | grep -m1 -E 'topResumedActivity|mResumedActivity'")
        alive = bool(dev.shell(f"pidof {dev.package}").strip())
        # The emulator images used here have Gmail, so an email app must be in front: a tap that did nothing (the sheet still in front) or no answer fails.
        run.record("Write an email opens an email app in front of the app, and the app is still running",
                   alive and bool(front.strip()) and dev.package not in front, front.strip())
        shot(run, "04-report-email-fallback")
    finally:
        dev.shell("cmd connectivity airplane-mode " + ("enable" if found.get("airplane_mode_on") == "1" else "disable"))
        if found.get("wifi_on", "1") != "0":
            dev.shell("svc wifi enable")
        if found.get("mobile_data", "1") != "0":
            dev.shell("svc data enable")
        phone(run)


def scenario_acp_import_entry(run):
    """Owner, 13 November 2026: the board shows "Bring in an earlier conversation" only while the device holds conversations that are not on the board yet,
    with one line saying how many. Three hosts (the app's own broker with the fake agent; --import-scan 2 lets its idle scan fill the count within seconds):
    nothing stored: no entry; three stored: "Found 3 earlier conversations on <device> · Bring them in", a tap opens the Import screen; an older host that
    has no importable route (--no-importable) and holds three: no entry."""
    w, dev = run.w, run.dev
    sys.path.insert(0, str(HERE / "tests"))
    import test_acp_gaps
    scan = ["--import-scan", "2"]

    def board_after(host, seconds):
        dev.sleep(seconds)  # past the scan: the host knows by now, and the board asks again each time it comes in front
        dev.launch("AcpBoardActivity")
        run.expect(OPEN_BOARD)
        run.expect(BOARD_EMPTY, timeout=40)
        dev.sleep(3)

    host = pair_with_host(run, signed_in="test-acp", extra_args=scan)
    try:
        board_after(host, 8)
        run.absent(IMPORT_FOUND, field="text")
        run.absent_button(IMPORT_BUTTON)
        shot(run, "20-board-nothing-to-bring-in")
    finally:
        host.close()
    host = pair_with_host(run, signed_in="test-acp", extra_args=scan)
    try:
        for index in range(3):
            test_acp_gaps.store_session(host.server, f"emu-{index}", title=f"Earlier {index}", updated=f"2026-11-02T10:0{index}:00Z")
        board_after(host, 10)
        run.expect(IMPORT_FOUND, timeout=30)
        run.expect(" \u00b7 Bring them in")
        shot(run, "21-board-found-three")
        run.tap(IMPORT_FOUND)
        run.expect(IMPORT_EXPLAIN_START)
        shot(run, "22-import-screen-from-the-board")
        back(run)
        run.expect(OPEN_BOARD)
    finally:
        host.close()
    host = pair_with_host(run, signed_in="test-acp", extra_args=scan + ["--no-importable"])
    try:
        for index in range(3):
            test_acp_gaps.store_session(host.server, f"old-{index}", title=f"Earlier {index}", updated=f"2026-11-02T10:0{index}:00Z")
        board_after(host, 10)
        run.absent(IMPORT_FOUND, field="text")
        run.absent_button(IMPORT_BUTTON)
        shot(run, "23-board-old-host-no-entry")
    finally:
        host.close()

def _unsupported(run):
    return any(c.get("detail") == "UNSUPPORTED" for c in run.checks)


# ---- the spare device's dashboard, Pair and Settings screens (note 34; the host dashboard PR) ----------------------------------------------
# HostActivity draws made-up states for the lab (HostScenes, `--es scene <name>`, DUMP-protected): nothing is paired, switched or saved by them. Where the
# screen's own wording is needed the key has the prefix HOST_ (HostWording.java), e.g. w["HOST_SETTINGS"].

# The verdict's first line, by name.
HOST_VERDICTS = {
    "ready": "Ready for tasks", "working": " is working", "checking": "Checking a sign-in", "waiting": " waiting for your answer.", "always_off": "Always on is off.",
    "limited": "Android is limiting this app.", "lps": "Low Power Standby is pausing this app.", "notifications_off": "Notifications are off.",
    "battery_low": "Battery is at 14 %.", "no_phone": "No phone is paired yet.", "no_signin": "Ready, but no agent is signed in.", "refused": "Always on could not start.",
    "not_running": "Always on is not running.", "starting": "Getting ready",
}
# scene -> (the verdict it shows, the label of the one filled button it has or None)
HOST_SCENES = {
    "idle": ("ready", None), "working": ("working", None), "checking": ("checking", None), "waiting": ("waiting", None), "always_off": ("always_off", "Turn on Always on"),
    "limited": ("limited", "Open settings for this app"), "lps": ("lps", "Open battery settings"), "notifications_off": ("notifications_off", "Open notification settings"),
    "battery_low": ("battery_low", None), "no_phone": ("no_phone", "Pair a phone"), "no_phone_after": ("no_phone", "Pair a phone"), "no_signin": ("no_signin", None),
    "refused": ("refused", "Start"), "not_running": ("not_running", "Start"), "starting": ("starting", None), "wrong": ("limited", "Open settings for this app"),
}
# The labels a fix may have; "Pair a phone" is also the Phones section's own button and "Start" the Always on row's, so those two are checked only where they are expected.
HOST_FIX_LABELS = ("Turn on Always on", "Open settings for this app", "Open battery settings", "Open notification settings")
# The dashboard's polish (HostScenes: 6_500_000 kB free, a limit of 3 tasks at once): the verdict card's RAM headroom (HostWording.freeMemory) shows on Ready and Working only, and not when
# the amount is unreadable; the Tasks card's heading carries the capacity (HostWording.tasksCapacity: "up to 3 at once", with tasks holding a slot or in line "<active> active · <in line> in line · "
# first; active counts every task holding one of the slots, a task waiting for the user's approval included); the Staying-on count reads "4 of 4 fine" (HostWording.stayingCount) when
# every row is fine and "3 of 4" in the scenes that break one. The waiting and linux scenes set a limit of 2 so that their line has full slots and a queue.
HOST_RAM_FREE = "6.2 GB RAM free"
HOST_RAM_SCENES = ("idle", "working", "linux")  # the scenes whose verdict is Ready or Working
HOST_CAPACITY_IDLE = "up to 3 at once"
HOST_CAPACITY = {"working": "1 active \u00b7 0 in line \u00b7 up to 3 at once", "waiting": "2 active \u00b7 2 in line \u00b7 up to 2 at once",
                 "linux": "2 active \u00b7 1 in line \u00b7 up to 2 at once", "tasks": "3 active \u00b7 2 in line \u00b7 up to 3 at once"}
HOST_ALL_FINE = "4 of 4 fine"
HOST_NOT_FINE = ("always_off", "limited", "lps", "notifications_off", "refused", "not_running", "starting", "wrong")  # one Staying-on row is not fine: "3 of 4"


def host_ram(run, name):
    """The verdict card's RAM line in scene `name`; read at once, with the page at its top."""
    if name in HOST_RAM_SCENES:
        run.expect(HOST_RAM_FREE)
    else:
        run.absent("RAM free")


def host_capacity_and_count(run, name):
    """The Tasks card's capacity and the Staying-on count in scene `name`."""
    capacity = HOST_CAPACITY.get(name, HOST_CAPACITY_IDLE)
    node = run.expect(capacity)
    run.record(f"the Tasks card says {capacity!r}", node["text"] == capacity, node["text"])
    run.expect(run.w["HOST_STAYING_ON"])  # its count is on the heading's own line, in the same view
    if name in HOST_NOT_FINE:
        run.expect("3 of 4")
        run.absent(HOST_ALL_FINE)
    else:
        run.expect(HOST_ALL_FINE)


def host_scene(run, name, **extras):
    run.dev.launch("HostActivity", scene=name, **extras)
    run.expect(run.w["HOST_SETTINGS"])  # the title line's Settings button: the page is drawn


def scenario_host_states(run):
    """Every state of the dashboard (note 34 wireframes W1 to W5): its verdict, its one filled button, what must not show, and the Settings and about screen."""
    w, dev = run.w, run.dev
    for name, (verdict, fix) in HOST_SCENES.items():
        host_scene(run, name)
        run.expect(HOST_VERDICTS[verdict])
        host_ram(run, name)
        for other, text in HOST_VERDICTS.items():
            if other != verdict and not (verdict == "working" and other == "waiting"):
                run.absent(text)
        if fix:
            run.expect_button(fix)
        for label in HOST_FIX_LABELS:
            if label != fix:
                run.absent_button(label)
        run.absent("Connected.")
        run.absent("pba://")
        for key in ("HOST_TASKS", "HOST_PHONES", "HOST_SIGN_INS", "HOST_STAYING_ON", "HOST_AWAY", "BRAND_DISCLAIMER"):
            run.expect(w[key])
        host_capacity_and_count(run, name)
        shot(run, f"host-{name}")
    # W5: no phone paired, and after the last one was unpaired.
    host_scene(run, "no_phone")
    run.expect("none paired")
    run.absent(w["HOST_UNPAIRED_LAST"])
    host_scene(run, "no_phone_after")
    run.expect(w["HOST_UNPAIRED_LAST"])
    # W1: two phones with their last contact, the honest sign-ins, Always on and its rows, Tailscale said honestly.
    host_scene(run, "idle")
    run.expect("2 paired")
    run.expect("Daily phone")
    run.expect("Android Emulator")
    run.expect("(sdk_gphone64_x86_64)")
    run.expect("last contact 2 min ago")
    run.record("an older phone shows a date, not 'online'", any(re.fullmatch(r"last contact \d+ \w{3}", t) for t in texts(run.look(), limit=200)), " | ".join(texts(run.nodes)))
    run.expect("2 signed in \u00b7 1 not confirmed")
    run.expect("Codex")
    run.expect("Claude Code")
    run.expect(w["HOST_SIGN_IN_NOT_CONFIRMED"])
    run.expect("2 more: sign in from your phone")  # five agents offered (OMP paused, D65): three listed above, two folded
    run.expect(w["HOST_LEGEND_NOT_CONFIRMED"])
    # The Tasks card shows the phone's four groups, finished tasks included (#141 R7-02): the scene holds five finished tasks.
    for group in ("Needs you", "Working on it", "Didn't finish", "Done"):
        run.expect(group)
    run.expect("Done, 5")
    run.expect("Needs you, 0")
    run.expect(w["HOST_ALWAYS_ON"])
    run.expect("On. Your agents stay ready when no task is running.")
    run.expect(w["HOST_NOTIFICATIONS"])
    run.expect(w["HOST_BATTERY_AND_MEMORY"])
    run.expect(w["HOST_SCREEN_LOCK"])
    run.expect("Tailscale is on.")  # #141 R7-05: the card says where Tailscale stands here (made up by the scene), its name and address, and how it works
    run.expect("Name: pixel-tablet.tail1234.ts.net")
    run.expect(away_words()["CARD_HOW"])
    run.expect(away_words()["OPEN_TAILSCALE"])
    # Linux mode is counted only when enrolled and answering; the sign-in cache can be unreadable, and then no count says 0.
    # Linux mode is not offered for now (owner, 20 November 2026, #140 R6-41, #141 R7-09): its counts are in the card, but nothing says "Linux mode".
    host_scene(run, "linux")
    host_ram(run, "linux")
    run.expect("Working on it, 3")
    host_capacity_and_count(run, "linux")
    run.absent("Linux mode")
    run.absent(w["HOST_LINUX_SIGN_INS"])
    host_scene(run, "tasks")
    host_ram(run, "tasks")
    run.expect("Needs you, 2")
    run.expect("Working on it, 3")
    run.expect("Didn't finish, 1")
    run.expect("Done, 5")
    host_capacity_and_count(run, "tasks")
    run.expect("2 are waiting in line.")
    shot(run, "host-tasks")
    host_scene(run, "unreadable")
    host_ram(run, "unreadable")
    run.expect("Needs you, unknown")
    run.expect(w["HOST_TASKS_UNREADABLE"])
    run.absent("Needs you, 0")
    host_capacity_and_count(run, "unreadable")
    # Settings and about (W4). A device that cannot have Linux mode has no Linux row; the lab's "supported" draws it, read only.
    dev.launch("HostSettingsActivity")
    run.expect(w["HOST_SETTINGS_TITLE"])
    run.expect(w["HOST_AGENTS_ON_DEVICE"])
    run.expect(w["HOST_LICENCES"])
    run.expect(w["HOST_CHANGE_PURPOSE"])
    run.expect_any(w["HOST_UPDATES_PLAY"], w["HOST_UPDATES_OTHER"])
    shot(run, "host-settings")
    run.absent(w["HOST_LINUX_MODE"])
    dev.launch("HostSettingsActivity", linux="supported")  # Linux mode is not offered for now (owner, 20 November 2026, #141 R7-09): even this lab flag draws no row
    run.expect(w["HOST_LICENCES"])
    dev.sleep(2)  # the capability probe would run off the main thread
    run.absent(w["HOST_LINUX_MODE"])
    run.expect(w["HOST_LICENCES_NOTE"])  # the owner's licences sentence under the Licences row (D64)
    run.expect(w["HOST_CHANGE_PURPOSE_NOTE"])  # each of the two rows has its own line (#141 R7-13)
    run.tap(w["HOST_LICENCES"])
    run.expect("(MIT)")
    run.tap("(MIT)")  # one licence opens; Back returns to the list, not out of the screen
    dev.shell("input keyevent KEYCODE_BACK")
    run.expect(w["LICENCES_INTRO"])
    back(run)
    run.tap(w["HOST_CHANGE_PURPOSE"])
    run.expect(w["HOST_CHANGE_PURPOSE_ASK"])  # asked before anything is reset
    dev.shell("input keyevent KEYCODE_BACK")
    run.expect(w["HOST_SETTINGS_TITLE"])


def scenario_host_layout(run):
    """Landscape draws two columns and portrait one (W1, W2) (emulators only: it locks the rotation)."""
    w, dev = run.w, run.dev
    if not dev.is_emulator():
        run.record("this is an emulator (the test locks the rotation)", False, "UNSUPPORTED")
    try:
        for orientation, name in ((1, "landscape"), (0, "portrait")):
            dev.rotate(f"lock {orientation}")
            dev.sleep(1.5)
            for scene in ("idle", "wrong", "no_phone"):
                host_scene(run, scene)
                phones, staying = run.expect(w["HOST_PHONES"]), run.expect(w["HOST_STAYING_ON"])
                width = max(n["bounds"][2] for n in run.nodes)
                height = max(n["bounds"][3] for n in run.nodes)
                run.record(f"the screen is {name}", (width > height) == (name == "landscape"), f"{width}x{height}")
                if name == "landscape":
                    run.record(f"{scene}: Phones and Staying on are side by side", staying["bounds"][0] > width // 3 and abs(staying["bounds"][1] - phones["bounds"][1]) < 200,
                               f"Phones {phones['bounds']} Staying on {staying['bounds']}")
                else:
                    run.record(f"{scene}: one column", abs(staying["bounds"][0] - phones["bounds"][0]) < 20, f"Phones {phones['bounds']} Staying on {staying['bounds']}")
                shot(run, f"host-{scene}-{name}")
    finally:
        dev.rotate("free")


def scenario_host_pair(run):
    """The Pair screen, for real (emulators only: it makes, and removes, one pairing of this device with a workstation phone): the first run's step 4 has the code
    on it only, a scan ends on "Paired with" and Done, which lands on the dashboard with the phone's last contact; the same phone pairing again from the
    dashboard's own Pair screen ends there too; Unpair then says what it did."""
    w, dev = run.w, run.dev
    if not dev.is_emulator():
        run.record("this is an emulator (the test pairs a workstation phone)", False, "UNSUPPORTED")
    import tempfile
    sys.path.insert(0, str(HERE.parent / "client"))
    import phonelink
    forget_pairing(dev)
    dev.shell(f"am start -f {CLEAR_TASK} -n {dev.component('AuthLabActivity')} --es action phonelink --es phonelink reset")
    dev.sleep(6)
    dev.launch("FirstRunActivity", fresh=True)
    first_run_to_pairing(run)  # the first run's step 4: the visible Back (R5-04, the back API) goes to step 3, never out of the app
    run.expect("Step 4 of 4")
    run.expect(w["HOST_BACK"], field="desc")
    run.expect(w["HOST_DONT_HAVE_APP"])
    run.tap(w["HOST_DONT_HAVE_APP"])
    run.expect(w["APP_QR_DESCRIPTION"], field="desc")
    run.expect(w["APP_ADDRESS"])
    run.absent("Connected.")
    state = Path(tempfile.mkdtemp(prefix="host-pair-"))
    forwards = []
    try:
        phone_key = phonelink.Phone(state / "phone")

        def pair_through(name):
            # The short code and the address under it (an emulator cannot discover the Pair screen by mDNS); the workstation phone types them, over an adb forward.
            code = show_code_text(run)
            hint = run.expect("If your phone cannot find this device", timeout=40)["text"]
            pairing_port = int(re.search(r"\d+\.\d+\.\d+\.\d+:(\d+)", hint).group(1))  # the first place: the short code's port
            dev.adb("forward", "tcp:18772", f"tcp:{pairing_port}")
            forwards.append(18772)
            return phonelink.pair_with_code(phone_key, code, "127.0.0.1", 18772, name)

        pair_through("Workstation phone")
        run.expect("Paired with Workstation phone", timeout=30)
        run.absent("pba://pair/1?")  # the code is gone, replaced by the success message
        run.absent(w["TYPE_CODE_ON_PHONE"])
        shot(run, "host-pair-done")
        run.tap(w["HOST_PAIRED_DONE"])
        run.expect(w["HOST_SETTINGS"])  # the dashboard
        run.expect("Workstation phone")
        run.expect("last contact just now")
        run.expect("1 paired")
        # The same phone again, from the dashboard's own Pair screen: the paired count does not change, and the screen still ends on "Paired with".
        run.tap(w["HOST_PAIR_A_PHONE"])
        run.expect(w["HOST_PAIR_TITLE"])
        run.expect(w["HOST_BACK"], field="desc")
        run.expect(w["QR_DESCRIPTION"], field="desc")
        pair_through("Workstation phone again")
        run.expect("Paired with Workstation phone again", timeout=30)
        run.tap(w["HOST_PAIRED_DONE"])
        run.expect("1 paired")
        # Unpair: the dialog, then the line about what unpairing does.
        run.tap(w["UNPAIR"])
        buttons = [n for n in run.look() if n["text"].lower() == w["UNPAIR"].lower() and n["clickable"]]
        run.record("the dialog has an Unpair button", len(buttons) >= 1, f"{len(buttons)} Unpair buttons")
        dev.tap_at(*buttons[-1]["center"])
        run.expect("none paired")
        run.expect(w["HOST_UNPAIRED_LAST"])
        shot(run, "host-unpaired")
    finally:
        for local in forwards:
            dev.adb("forward", "--remove", f"tcp:{local}")
        shutil.rmtree(state, ignore_errors=True)
        dev.shell(f"am start -f {CLEAR_TASK} -n {dev.component('AuthLabActivity')} --es action phonelink --es phonelink reset")


SCENARIOS = {
    "roles": scenario_roles,
    "roles_landscape": scenario_roles_landscape,
    "host_states": scenario_host_states,
    "host_layout": scenario_host_layout,
    "host_pair": scenario_host_pair,
    "roles_phone_landscape": scenario_roles_phone_landscape,
    "scan_screen": scenario_scan_screen,
    "scan_no_paste": scenario_scan_no_paste,
    "scan_screen_small": scenario_scan_screen_small,
    "scan_screen_landscape": scenario_scan_screen_landscape,
    "states": scenario_states,
    "home": scenario_home,
    "home_setup": scenario_home_setup,
    "signed_in": scenario_signed_in,
    "sign_out": scenario_sign_out,
    "home_offers": scenario_home_offers,
    "home_landscape": scenario_home_landscape,
    "settings": scenario_settings,
    "linux_check": scenario_linux_check,
    "health": scenario_health,
    "signin_codex": scenario_signin_codex,
    "signin_codex_done": scenario_signin_codex_done,
    "signin_claude": scenario_signin_claude,
    "signin_omp": scenario_signin_omp,
    "signin_pi": scenario_signin_pi,
    "signin_vibe": scenario_signin_vibe,
    "signin_use_now": scenario_signin_use_now,
    "signin_slow_start": scenario_signin_slow_start,
    "signin_stale": scenario_signin_stale,
    "signin_busy": ending("busy", "Tablet is busy with a task. Try again when it is done."),
    "signin_timeout": ending("timeout", "TIMED_OUT"),
    "signin_failure": ending("failure", "FAILED"),
    "signin_lost": ending("lost", "This sign-in was lost, for example because Tablet restarted. Start again."),
    "task": scenario_task,
    "task_cancel": scenario_task_cancel,
    "task_away_warning": scenario_task_away_warning,
    "task_on_home": scenario_task_on_home,
    "task_fail": scenario_task_fail,
    "task_lost": scenario_task_lost,
    "away_card": scenario_away_card,
    "away_only_home": scenario_away_only_home,
    "away_test": scenario_away_test,
    "away_failure": scenario_away_failure,
    "pair_loopback": scenario_pair_loopback,
    "pair_code": scenario_pair_code,
    "acp_chooser": scenario_acp_chooser,
    "acp_use_now": scenario_acp_use_now,
    "acp_direct": scenario_acp_direct,
    "acp_screen": scenario_acp_screen,
    "acp_approvals": scenario_acp_approvals,
    "acp_big_picture": scenario_acp_big_picture,
    "acp_thought_picture": scenario_acp_thought_picture,
    "acp_files_open": scenario_acp_files_open,
    "acp_html_open": scenario_acp_html_open,
    "acp_browser_live": scenario_acp_browser_live,
    "acp_browser_takeover": scenario_acp_browser_takeover,
    "acp_files_pictures": scenario_acp_files_pictures,
    "files_search_back": scenario_files_search_back,
    "acp_attach": scenario_acp_attach,
    "acp_continue": scenario_acp_continue,
    "acp_last_task": scenario_acp_last_task,
    "acp_model_resting": scenario_acp_model_resting,
    "home_needs_you": scenario_home_needs_you,
    "home_tabs_filter": scenario_home_tabs_filter,
    "acp_import_entry": scenario_acp_import_entry,
    "report": scenario_report,
    "away_unreachable": scenario_away_unreachable,
}
# Not in the default set: they pair with a workstation host (emulators; pair_loopback and pair_code too) and some push to shared storage.
OPT_IN = ("pair_loopback", "pair_code", "acp_chooser", "acp_use_now", "acp_direct", "acp_screen", "acp_approvals", "acp_big_picture", "acp_thought_picture", "acp_files_open", "acp_html_open", "acp_browser_live", "acp_browser_takeover", "acp_files_pictures", "files_search_back", "acp_attach", "acp_continue", "acp_last_task", "acp_model_resting", "home_needs_you", "home_tabs_filter", "acp_import_entry", "away_unreachable", "report")
# The only opt-in scenario made for a person's own phone on USB: it writes nothing to shared storage and removes the pairing it made. Any other opt-in scenario is refused a
# serial that is not an emulator, before it changes anything (critical review of #178: acp_attach pushes to and deletes under /sdcard/Download).
REAL_DEVICE_SCENARIOS = ("files_search_back",)
DEFAULT = [name for name in SCENARIOS if name not in OPT_IN]
EMULATOR_ONLY = ("scan_screen", "scan_no_paste", "scan_screen_small", "scan_screen_landscape")  # in the default set, but only on an emulator: they grant the camera, resize the display, lock the rotation
# The emulator track of D104 (owner, 13 December 2026): what a lab client (the OPPO with the client test copy) does not run, each with the reason the
# plan and a refusal repeat. Everything else runs there, the opt-in scenarios included.
NOT_ON_LAB_DEVICE = {
    "scan_screen": "grants the camera permission with pm grant, which ColorOS refuses; it waits for the owner's one tap on the OPPO (after 27 December 2026)",
    "scan_no_paste": "opens the scan screen, which asks for the camera first; it waits for the owner's one tap on the OPPO (after 27 December 2026)",
    "scan_screen_small": "changes the display size and density (an emulator-only check of a small phone)",
    "scan_screen_landscape": "grants the camera permission with pm grant, which ColorOS refuses, and locks the rotation",
    "pair_loopback": "pairs the device with itself on the listener's ports, which the OPPO's fixture copy (the host test copy, with sign-ins) may hold",
    "host_pair": "makes this device the host of a workstation phone: a host test, and the tablet is the host (D102)",
}
# ColorOS 11 on the OPPO has no `wm user-rotation`, and `settings put system` needs WRITE_SETTINGS, which the shell lacks while "Disable permission monitoring" is
# off (13 December 2026): the shell cannot lock the rotation there, so the landscape scenarios stay on the emulator track until the owner turns that option on.
ROTATION = "locks the rotation, which the OPPO's shell cannot (ColorOS: no wm user-rotation, and settings put system is refused without WRITE_SETTINGS)"
SHARED = "writes files into the device's shared storage (Download, Pictures), where the OPPO's other copies and its owner keep theirs (review of #222)"
NOT_ON_LAB_DEVICE.update({
    "acp_attach": "pushes fixed file names into /sdcard/Download and deletes them again, which could overwrite or remove a file of the same name (review of #222)",
    "acp_files_open": SHARED, "acp_files_pictures": SHARED + "; it also clears logcat", "acp_html_open": SHARED,
    "acp_browser_takeover": "clears logcat, the device's log of every app (review of #222)",
    "task_away_warning": "reads the task screen while it ticks, which Android 11's uiautomator cannot (UNSUPPORTED is no pass, review of #222)",
    "task_on_home": "reads the task screen while it ticks, which Android 11's uiautomator cannot (UNSUPPORTED is no pass, review of #222)",
    "report": "turns on airplane mode and turns off Wi-Fi and mobile data, which would cut the OPPO off from adb and from its owner's network (#221 merged with #222)",
    "task_cancel": "reads the task screen while it ticks; on the OPPO the reads came back empty 3 times of 4 (13 December 2026)",
    "home_tabs_filter": "types its searches through the OPPO's Gboard, which the shell cannot switch off (WRITE_SECURE_SETTINGS); a search for 'Alpha' matched nothing (13 December 2026)",
})
NOT_ON_LAB_DEVICE.update({"roles_landscape": ROTATION, "roles_phone_landscape": ROTATION, "home_landscape": ROTATION, "host_layout": ROTATION,
                          "scan_screen_landscape": NOT_ON_LAB_DEVICE["scan_screen_landscape"]})

def utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_scenario(dev, words, name, wait):
    run = Run(dev, words, wait)
    run.scenario = name
    row = {"scenario": name, "time_utc": utc()}
    started = time.monotonic()
    try:
        SCENARIOS[name](run)
        row["result"] = "PASS"
    except Check:
        row["result"] = "UNSUPPORTED" if _unsupported(run) else "FAIL"
        try:
            shot(run, f"zz-{name}-failed")  # PBA_SHOTS only: the screen the failed check looked at
        except (OSError, subprocess.SubprocessError):
            pass
    except Exception as error:  # the script itself failed
        row["result"], row["error"] = "ERROR", redact_offers(f"{type(error).__name__}: {error}")
    row["checks"], row["seconds"] = run.checks, round(time.monotonic() - started, 1)
    if run.notes:
        row["notes"] = run.notes
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scenarios", nargs="*", metavar="scenario", help="default: all, in the order of the list above")
    parser.add_argument("--serial", required=True, help="the adb target; this runner never picks one for you")
    parser.add_argument("--package", default=PACKAGE)
    parser.add_argument("--output", required=True, help="a new JSON-lines file")
    parser.add_argument("--wait", type=float, default=12.0, help="seconds to wait for a text before a check fails")
    args = parser.parse_args(argv)
    names = args.scenarios or DEFAULT
    unknown = [n for n in names if n not in SCENARIOS]
    if unknown:
        parser.error("unknown scenario: " + ", ".join(unknown))
    dev = Device(args.serial, args.package)
    lab = args.package == CLIENT_PACKAGE and not dev.is_emulator()  # the client test copy on a physical device: only a lab client under its lock (D104)
    if not args.scenarios and not dev.is_emulator():
        skip = NOT_ON_LAB_DEVICE if lab else EMULATOR_ONLY  # the default walk of a physical phone leaves out what grants permissions and resizes the display
        names = [n for n in names if n not in skip]
    refusal = lab_admission(dev, names) if lab else admission(dev, names)  # before any action on the device: nothing is woken, cleared, launched or reset on a refused one
    if refusal:
        print("refused: " + refusal, file=sys.stderr)
        return 2
    real = not dev.is_emulator()
    output = runner_common.resolve_output(args.output)
    runner_common.reserve_new(output)
    words = load_all_wording()
    dev.wake()
    if dev.lab:
        def stop(signum, _frame):  # SIGTERM or SIGHUP (scripts/oppo's caller gone): the finally below still puts the settings back and uninstalls the copy
            raise KeyboardInterrupt(f"signal {signum}")
        for each in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(each, stop)
        try:
            save_settings(dev)  # before anything can change one
            empty_client_copy(dev)  # an earlier run cut short may have left state: the copy is this runner's own (D104)
        except BaseException as error:  # a refusal, Ctrl-C, SIGTERM or SIGHUP: the copy is uninstalled all the same (review of #222)
            for each in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(each, signal.SIG_IGN)  # the clean-up is not cut short by a second signal
            problems = finish_lab(dev)
            print("refused: " + str(error) + ("; " + "; ".join(problems) if problems else ""), file=sys.stderr)
            return 2
    failed = False
    started = time.monotonic()
    try:
        for name in names:
            row = run_scenario(dev, words, name, args.wait)
            # on a lab client every scenario must pass: an UNSUPPORTED there (e.g. signin_claude without clipboard access) is not tested, so no "all" PASS
            failed |= row["result"] not in (("PASS",) if dev.lab else ("PASS", "UNSUPPORTED"))  # (review of #222)
            with open(output, "a", encoding="utf-8") as stream:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"{row['result']:<12}{name}  ({row['seconds']} s)", flush=True)
    finally:
        if dev.lab:  # a lab client: its settings put back and the client test copy uninstalled (D104)
            for each in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(each, signal.SIG_IGN)  # the clean-up is not cut short by a second signal (review of #222)
            problems = finish_lab(dev)
            if problems:
                failed = True
                print("FAILED to leave the lab client as it was found: " + "; ".join(problems), file=sys.stderr)
        elif real:  # an admitted physical phone: the app ends as it began, with no state (the scenario's own cleanup is checked once more)
            try:
                clear_app(dev)
            except RuntimeError as error:
                failed = True
                print("FAILED to leave the phone as it was found: " + str(error), file=sys.stderr)
        else:
            dev.clear_clipboard()
            try:
                dev.launch("FirstRunActivity", fresh=True)  # the role the test stored goes back to "not chosen yet"
            except RuntimeError:
                pass
    if not args.scenarios:  # a subset is not the "all" the planner owes
        sha = os.environ.get("INSTALLED_APK_SHA256")
        error = results_ledger.append(backend="oppo" if dev.lab else "app" if real else "emu", runner="phone_client_test", harness=None,
                                      task="all", result="FAIL" if failed else "PASS", seconds=round(time.monotonic() - started, 1),
                                      build={"apk_sha256": sha} if sha else {}, file=output)
        if error:
            print("warning: " + error, file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
