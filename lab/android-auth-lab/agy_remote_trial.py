#!/usr/bin/env python3
"""Antigravity Remote Control trial on the tablet: start `agy --remote-control` in the lab app, record what its banner says, stop it.

    scripts/tablet python3 lab/android-auth-lab/agy_remote_trial.py --output <new>.jsonl [--seconds 600] [--hold 0] [--max-enter 4]

Needs the connected tablet, the lab APK (a debuggable build) with Antigravity already signed in, and no other session running. It sends
`--es action agyremote --ei seconds N` (AuthLabActivity), polls the session's status.json for up to 120 s until `remote_on` or
`not_enabled` shows or the session ends, prints the recorded fields, waits `--hold` seconds (default 0) for the owner to look at
the Antigravity dashboard on another device, sends `agyremotestop` and checks that the session ended with no surviving process.
A first-run screen of agy that waits for Enter (a theme choice, not a sign-in) gets Enter through `--es action agyremotekey --es key enter`, up to
`--max-enter` times (default 4), each screen's first words listed in `screens_passed`; a screen that mentions signing in, an account or a decision is
never passed: the runner stops pressing and the row says `NEEDS_OWNER`.
`--accept-terms-untick-data` (off by default; the owner's choice of 8 December 2026) handles agy's "Terms of Service & Data Use" screen: agy's Enter
toggles the focused item (space does nothing): with the cursor on the ticked box (`> [x]`, hint "enter Toggle") the runner sends `--es key toggle` (an Enter that the app takes only
then), requires `[ ]` within 5 s (else `TERMS_NOT_UNTICKED` and nothing else is pressed), tells the app (`agyremoteterms`), moves with `down` (up to 4) until the
cursor is on the buttons row, then `right` (up to 2) until it is on Done (`>  Previous       [Done]`: Previous and Done share a row), presses Enter,
and if a Confirm follows does the same once more. Enter is never pressed while the box shows `[x]` or the cursor is elsewhere; the app refuses it too.

The app keeps agy's output in memory and records only: account_line (the banner's email and plan), remote_on, hostname, not_enabled,
cli_version, remote_lines_seen (a count) and, if a first-run or trust screen came first, prompt_seen (its first words; never answered).
The link the banner prints is never written by the app, never read or printed here, and never put in the results row. This runner
also checks that no file of the session and no logcat line holds it, printing only counts. Only the owner opens the dashboard; this runner
does not sign anything in or out and does not open the link.

`--capture --capture-out PATH` (debuggable build): the app also keeps agy's raw pty bytes up to the banner (cut before the banner, at most 256 KB) and this runner pulls them
into PATH (a new file, 0600; deleted on the device, never printed, its size and link-prefix count recorded in the row) for tests/AgyReplay.java.

One row is appended to --output (a new file).
"""
import argparse
import os
import re
import secrets
import shlex
import json
import subprocess
import sys
import time

import runner_common
from run_suite import PACKAGE, adb, read_private, wake

ACTIVITY = f"{PACKAGE}/.AuthLabActivity"
# The link's prefix is built in two pieces and the device is asked for it as a pattern that does not contain it (`antigravity[.]google[.]com[/]r[/]`): adbd logs the
# command lines it is given, and a line with the literal prefix in it would be counted as a leak of the link.
LINK_MARK = "antigravity.google.com" + "/r/"
LINK_PATTERN = "'antigravity[.]google[.]com[/]r[/]'"
# What of status.json is read and printed: nothing outside this list is ever copied, so a field that did not exist when this was written cannot reach the output.
RECORDED = ("account_line", "remote_on", "hostname", "not_enabled", "cli_version", "remote_lines_seen", "prompt_seen", "prompt_seq", "needs_owner",
            "enters_sent", "enters_refused", "keys_sent", "capture_bytes", "capture_stopped", "terms_unticked", "terms_box", "focus_line", "bytes_seen", "last_output_age_s", "screen_tail", "terms_lines")
# What the app saw of agy's terminal, to tell a silent process from a redrawing screen: total output bytes, seconds since the last byte, and the last distinct lines (link lines already dropped by the app).
OBSERVED = ("bytes_seen", "last_output_age_s", "screen_tail", "terms_lines")
ENDED = ("state", "cancelled", "clean_exit", "exit_code", "remote_timer_ended", "timed_out", "processes_stopped", "processes_stopped_millis",
         "unmarked_processes_stopped", "leftover_processes_stopped", "unmarked_leftover_processes_stopped", "surviving_processes", "error",
         "started_utc", "finished_utc")
WAIT_BANNER_SECONDS = 120


def status_of(session):
    try:
        return json.loads(read_private(f"files/sessions/{session}/status.json") or "{}")
    except json.JSONDecodeError:
        return {}


TRIAL_ID = None  # this run's launch id (set by main): every command that changes the trial carries it, and the app applies it only to the session that holds it


def find_session(trial_id):
    """The remote session (`<time>-agy-remote`) whose status.json echoes `trial_id`, or None: one run-as grep over every such directory (no cut by name), the matching directory's name
    printed. The session is found by its own id, never by whichever session changed `latest`."""
    scan = f"grep -l -E {shlex.quote(chr(34) + 'trial_id' + chr(34) + ': *' + chr(34) + trial_id + chr(34))} files/sessions/*-agy-remote/status.json"
    out = adb("shell", f"run-as {PACKAGE} sh -c {shlex.quote(scan)}", check=False)
    names = sorted({line.strip().split("/")[-2] for line in out.splitlines() if line.strip().endswith("/status.json") and line.count("/") >= 3})
    return names[-1] if names else None


def am(*extras):
    adb("shell", "am", "start", "-f", "0x10008000", "-n", ACTIVITY, *extras)


CAPTURE_FILE = "files/agy-remote-capture.bin"


def start(seconds, trial_id, attempts=3, wait=20, capture=False):
    """Launches the trial; returns (session id, None) or (None, why). The retries cover a launch dropped right after an install.
    capture asks the app (a debuggable build) for the raw pty bytes up to the banner (`--ez capture true`)."""
    for _ in range(attempts):
        am("--es", "action", "agyremote", "--ei", "seconds", str(seconds), "--es", "trial_id", trial_id, *(("--ez", "capture", "true") if capture else ()))
        for _ in range(wait):
            time.sleep(1)
            found = find_session(trial_id)
            if found:
                return found, None
    try:
        refused = json.loads(read_private("files/sessions/last-error.json") or "{}")
    except json.JSONDecodeError:
        refused = {}
    why = str(refused.get("error", ""))[:200] if refused.get("action") == "agyremote" else ""
    return None, why or "no session started"


def finished(status):
    return status.get("state") in ("exited", "failed")


KEYS = ("enter", "toggle", "space", "tab", "up", "down", "right", "left")
BOX_TICKED, BOX_OPEN = "[x]", "[ ]"
TERMS_POLL_SECONDS = 5
TERMS_DOWNS = 4
TERMS_RIGHTS = 2
BOX_FOCUS = re.compile(r"(?:^|\s)>\s*\[x\]", re.I)
BUTTON_FOCUS = re.compile(r"(?:^|\s)>\s*\[?\s*(?:done|confirm)\b", re.I)
# The item right after the cursor `>` anywhere in the row: agy draws ">  Previous       [Done]" (the buttons share one row, the focused one has the `>`).
FOCUS_ITEM = re.compile(r"(?:^|\s)>\s*\[?\s*(\w[\w ]*?)\]?(?:\s{2,}|$)")
BUTTON_ITEMS = ("previous", "done", "confirm", "next")


def press_key(key):
    """The app's test keys, taken only by the live remote session. The app refuses Enter unless the screen waits for it or the terms box is confirmed unticked with the
    cursor on Done or Confirm; `toggle` (an Enter) only while the terms box is ticked with the cursor on it and the hint "Toggle" was seen."""
    assert key in KEYS
    am("--es", "action", "agyremotekey", "--es", "key", key, "--es", "trial_id", TRIAL_ID)


def press_enter():
    press_key("enter")


def focus_of(status):
    """The app's `focus_line`: the latest screen line that starts with the cursor `>`, or ''."""
    value = status.get("focus_line")
    return value if isinstance(value, str) else ""


def box_on_cursor(focus):
    """True when the cursor is on the ticked data-sharing box ("> [x] Yes, I agree ...")."""
    return bool(BOX_FOCUS.search(focus or ""))


def on_button(focus):
    """True when the cursor `>` is right before Done or Confirm (`> Done`, `> [Done]`, `[Previous]    > Done`), anywhere in the row, never when it is before Previous."""
    return bool(BUTTON_FOCUS.search(focus or ""))


def focus_item(focus):
    """The item right after the cursor `>` ("Previous" in ">  Previous       [Done]"), lower case, or None (a box row has none)."""
    match = FOCUS_ITEM.search(focus or "")
    return match.group(1).strip().lower() if match else None


def on_buttons_row(focus):
    """True when the cursor is on one of the buttons (Previous, Done, Confirm, Next)."""
    return focus_item(focus) in BUTTON_ITEMS


def toggle_hint(tail):
    """True when the screen tail shows agy's hint ("↑/↓ Navigate · enter Toggle"); on the first draw agy writes "Toggle" as a line of its own (tablet,
    8 December 2026), so the word alone counts, as in the app's own check (AgyRemoteScreen.TOGGLE_HINT)."""
    return any(re.search(r"\btoggle\b", str(line), re.I) for line in tail or [])


CONFIRM_BUTTON = re.compile(r"(?:>\s*|\[)\s*confirm\b", re.I)


def confirm_button(focus):
    """True when the current focus row shows a Confirm button (`>  Confirm`, `[Confirm]`), not agy's own hint row ("enter Confirm")."""
    return bool(CONFIRM_BUTTON.search(focus or ""))


def first_words(tail):
    """The first eight words of the last line that is not a link line, masked like the app's: for the row's `screen_after`."""
    for line in reversed([str(line) for line in tail or []]):
        text = line.strip()
        if text and "[link line dropped]" not in text and "antigravity" not in text.lower() and "http" not in text.lower():
            words = ["<email>" if "@" in w else "<token>" if re.search(r"[A-Za-z0-9_-]{24,}", w) else w for w in text.split()[:8]]
            return " ".join(words)[:80]
    return ""


def tail_of(session):
    tail = status_of(session).get("screen_tail")
    return tail if isinstance(tail, list) else []


def wait_for(check, seconds=TERMS_POLL_SECONDS, pause=0.5):
    """Re-reads until check() is truthy; returns its value or None after `seconds`."""
    deadline = time.time() + seconds
    while True:
        value = check()
        if value:
            return value
        if time.time() >= deadline:
            return None
        time.sleep(pause)


def accept_terms(session):
    """The owner's choice of 8 December 2026: accept agy's terms with the data-sharing box UNTICKED. agy 1.5.25: Enter toggles the focused item, up/down move
    (space does nothing). Returns the row's `terms` dict (`keys`, `focus_lines` seen, `stopped` when it did not finish). Enter on Done/Confirm only when the box is
    confirmed `[ ]` and the cursor is on that button; nothing is pressed once `[ ]` cannot be confirmed."""
    keys, focus_lines = [], []
    terms = {"unticked_confirmed": False, "keys": keys, "focus_lines": focus_lines}

    def note(status):
        line = focus_of(status)
        if line and (not focus_lines or focus_lines[-1] != line):
            focus_lines.append(line)

    def stop(why):
        terms["stopped"] = why
        return terms

    def seen():
        status = status_of(session)
        note(status)
        return status

    status = seen()
    if status.get("terms_box") != BOX_OPEN:
        ready = wait_for(lambda: (lambda st: st.get("terms_box") == BOX_TICKED and box_on_cursor(focus_of(st)) and toggle_hint(st.get("screen_tail")))(seen()))
        if not ready:
            return stop("terms_not_unticked")
        press_key("toggle")
        keys.append("toggle")
        if not wait_for(lambda: seen().get("terms_box") == BOX_OPEN):
            return stop("terms_not_unticked")
    am("--es", "action", "agyremoteterms", "--es", "trial_id", TRIAL_ID)
    if not wait_for(lambda: seen().get("terms_unticked")):
        return stop("terms_not_unticked")
    terms["unticked_confirmed"] = True

    def move(key):
        before = focus_of(seen())
        press_key(key)
        keys.append(key)
        wait_for(lambda: focus_of(seen()) != before, 3)

    def reach(target):
        """down until the cursor is on the buttons row (up to 4), then right until it is on `target` (up to 2), re-reading after each; None when reached, else why not."""
        downs = rights = 0
        while True:
            status = seen()
            if status.get("terms_box") == BOX_TICKED:
                return "terms_not_unticked"  # ticked again: no key but the owner's
            item = focus_item(focus_of(status))
            if item == target:
                return None
            if item in BUTTON_ITEMS:
                if rights >= TERMS_RIGHTS:
                    return "terms_focus_not_found"
                rights += 1
                move("right")
            else:
                if downs >= TERMS_DOWNS:
                    return "terms_focus_not_found"
                downs += 1
                move("down")

    for target in ("done", "confirm"):  # Done, then at most one Confirm
        why = reach(target)
        if why:
            return stop(why)
        status = seen()
        box = status.get("terms_box")
        if box != BOX_OPEN and not (target == "confirm" and box is None):
            return stop("terms_not_unticked")  # Enter only with the box confirmed [ ] (a Confirm screen may have no box)
        if not on_button(focus_of(status)):
            return stop("terms_focus_not_found")
        before = focus_of(status)
        press_enter()
        keys.append("enter")
        wait_for(lambda: focus_of(seen()) != before, 3)
        time.sleep(1)
        status = seen()
        # A Confirm round only from the current state: the terms screen is still active (the app forgets it when agy leaves it) and the focus row has a Confirm button.
        if not (status.get("terms_unticked") and confirm_button(focus_of(status))):
            break
    terms["screen_after"] = first_words(tail_of(session))
    return terms


def wait_banner(session, max_enter, accept=False, terms=None):
    """Waits for remote_on, not_enabled, the session's end, a screen that is the owner's (needs_owner) or the time. A first-run screen that waits for Enter
    (`prompt_seq` grew and `prompt_seen` is set) gets one Enter, up to max_enter in all; its first words (masked by the app, never a link) are listed.
    With accept (--accept-terms-untick-data) the terms screen is handled by accept_terms once; its dict is stored in `terms`.
    Returns (status, screens_passed, stopped) with stopped None, "needs_owner", "terms_not_unticked", "terms_focus_not_found" or "max_enter"."""
    deadline = time.time() + WAIT_BANNER_SECONDS
    status = status_of(session)
    passed = []
    last_seq = 0
    stopped = None
    while time.time() < deadline:
        status = status_of(session)
        if status.get("remote_on") or status.get("not_enabled") or finished(status):
            break
        if accept and terms is not None and not terms and status.get("terms_box") is not None:
            terms.update(accept_terms(session))
            if terms.get("stopped"):
                stopped = terms["stopped"]
                break
            continue
        if status.get("needs_owner"):  # signing in, an account or a decision: never passed
            stopped = "needs_owner"
            break
        seq = status.get("prompt_seq") or 0
        screen = status.get("prompt_seen")
        if screen and seq > last_seq:
            if len(passed) >= max_enter:
                stopped = "max_enter"
                break
            passed.append(screen)
            last_seq = seq
            press_enter()
        time.sleep(2)
    return status, passed, stopped


def wait_end(session, limit):
    deadline = time.time() + limit
    status = status_of(session)
    while time.time() < deadline:
        status = status_of(session)
        if finished(status):
            return status
        time.sleep(1)
    return status_of(session)


LINK_MARKERS = ("://", "www.", "http", "antigravity.google", "?p=c%2f")
DROPPED = "[link line dropped]"
DEVICE_CODE = re.compile(r"[A-Z0-9]{4}-[A-Z0-9]{4,5}")
TOKEN_RUN = re.compile(r"[A-Za-z0-9_-]{24,}")


def is_link(line):
    text = str(line).lower()
    return any(mark in text for mark in LINK_MARKERS)


def mask(line):
    """A device code and a 24+ character token-like run masked, 120 characters at most: what any recorded string goes through."""
    return TOKEN_RUN.sub("<token>", DEVICE_CODE.sub("<code>", str(line)))[:120]


def safe_lines(lines):
    """The app's rows as recorded here: a row with a URL (or the dashboard link) is replaced by a marker, so is the row right after one when it has no
    spaces (a wrapped rest); the rest masked. A second drop on this side, before anything is printed or written."""
    out = []
    after_link = False
    for line in lines:
        text = str(line)
        if is_link(text) or text == DROPPED or (after_link and text.strip() and " " not in text.strip()):
            out.append(DROPPED)
            after_link = True
        else:
            out.append(mask(text))
            after_link = False
    return out


def recorded(status):
    out = {key: status.get(key) for key in RECORDED if key in status}
    for field in ("screen_tail", "terms_lines"):
        if isinstance(out.get(field), list):
            out[field] = safe_lines(out[field])
    prompt = out.get("prompt_seen")
    if isinstance(prompt, str):
        out["prompt_seen"] = DROPPED if is_link(prompt) else mask(prompt)[:80]
    focus = out.get("focus_line")
    if isinstance(focus, str):
        out["focus_line"] = None if is_link(focus) else mask(focus)[:80]
    return out


ESCAPES = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[\]P_^][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()*+][0-9A-Za-z]|\x1b[=>78MDEHcNO]")


def link_marks(data):
    """How many times the dashboard link's prefix is in the bytes once the terminal escapes (CSI, OSC ...) are taken out: a link split by escapes counts."""
    return ESCAPES.sub(b"", data).count(LINK_MARK.encode())


def pull_capture(path):
    """Copies the raw capture of the session off the device into `path` (0600) and deletes it there; never prints it. The app cuts the capture before the banner;
    if the link's prefix is in it nevertheless (escapes stripped), the local file is deleted again. Returns (bytes, link marks, deleted)."""
    data = subprocess.run(["adb", "exec-out", "run-as", PACKAGE, "cat", CAPTURE_FILE], capture_output=True).stdout
    adb("shell", "run-as", PACKAGE, "rm", "-f", CAPTURE_FILE, check=False)
    marks = link_marks(data)
    if marks:
        os.unlink(path)
        return len(data), marks, True
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(data)
    os.chmod(path, 0o600)
    return len(data), 0, False


def run_command(*args):
    """(exit status, stdout) of a host command; a command that cannot even start is (None, '')."""
    try:
        done = subprocess.run(list(args), capture_output=True, text=True, errors="replace")
    except OSError:
        return None, ""
    return done.returncode, done.stdout


GREP_MARK = "PBA_GREP_RC="


def count_files(status, out):
    """Files holding the link from `grep -rl` run through `run-as sh -c '...; echo PBA_GREP_RC=$?'`. The marker is printed only after grep ran: 0 = matches (counted),
    1 = none (0), a missing marker or any other value (run-as failed, an unreadable directory, grep never started) is None: not checked."""
    if status != 0:
        return None
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    marks = [line for line in lines if line.startswith(GREP_MARK)]
    if len(marks) != 1 or lines[-1] != marks[0] or marks[0][len(GREP_MARK):] not in ("0", "1"):
        return None
    return len(lines) - 1


def count_logcat(status, out):
    """Logcat lines holding the link, adbd's own record of our command lines left out; None when `adb logcat -d` did not succeed."""
    if status != 0:
        return None
    lines = 0
    for line in out.splitlines():
        if LINK_MARK not in line:
            continue
        tag = re.match(r"^[VDIWEF]/(\S+?)\s*:", line)
        if tag and tag.group(1) == "adbd":
            continue
        lines += 1
    return lines


def link_counts(session):
    """(files, logcat lines) holding the dashboard link: counts only, the files' names and the lines are never kept. A surface that could not be read is None, never 0: the check
    is then unverified. grep -l prints file names, which are counted here and dropped; logcat is read here, filtered here and only counted."""
    scan = f"grep -rl -e {LINK_PATTERN} files/sessions/{session}; echo {GREP_MARK}$?"  # stderr is not kept: run_command reads stdout only
    files = count_files(*run_command("adb", "shell", f"run-as {PACKAGE} sh -c {shlex.quote(scan)}"))
    lines = count_logcat(*run_command("adb", "logcat", "-d", "-v", "tag"))
    return files, lines


def link_check(count):
    """True (read, none found), False (found) or "unverified" (the surface could not be read)."""
    return "unverified" if count is None else count == 0


def session_files(session):
    """File names in the session directory (the session's own names, no content)."""
    return sorted(adb("shell", "run-as", PACKAGE, "ls", f"files/sessions/{session}", check=False).split())


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seconds", type=int, default=600, help="the session's own time limit, 60..1800 (default 600)")
    parser.add_argument("--hold", type=int, default=0, help="seconds to keep the tunnel on after the banner for the owner to look at the dashboard (default 0)")
    parser.add_argument("--output", required=True, help="a new JSON lines file: one row")
    parser.add_argument("--accept-terms-untick-data", action="store_true",
                        help="the owner's choice of 8 December 2026: accept agy's terms screen with the data-sharing box unticked (default off)")
    parser.add_argument("--capture", action="store_true",
                        help="debuggable build: also keep agy's raw pty bytes up to the banner (cut before the banner) and pull them into --capture-out for tests/AgyReplay.java")
    parser.add_argument("--capture-out", help="where --capture puts the raw bytes (a new file, mode 0600; never printed)")
    parser.add_argument("--max-enter", type=int, default=4, help="most Enter presses for agy's first-run screens (default 4); 0 presses none")
    arguments = parser.parse_args()
    if not 60 <= arguments.seconds <= 1800:
        parser.error("--seconds must be 60..1800")
    if arguments.hold < 0:
        parser.error("--hold must be 0 or more")
    if arguments.max_enter < 0:
        parser.error("--max-enter must be 0 or more")
    if arguments.capture and not arguments.capture_out:
        parser.error("--capture needs --capture-out PATH")
    if arguments.capture_out and not arguments.capture:
        parser.error("--capture-out needs --capture")
    capture_out = None
    if arguments.capture:
        try:
            capture_out = runner_common.resolve_output(arguments.capture_out)
            runner_common.reserve_new(capture_out)
        except (ValueError, FileExistsError) as error:
            parser.error(str(error))
    try:
        output = runner_common.resolve_output(arguments.output)
        runner_common.reserve_new(output)
    except (ValueError, FileExistsError) as error:
        parser.error(str(error))
    runner_common.install_termination_handlers()

    wake()
    global TRIAL_ID
    trial_id = TRIAL_ID = secrets.token_hex(8)  # this run's launch id: the app stores it and `agyremotestop` stops only the live session that holds it
    session, why = None, None
    row = {"test": "agy_remote_trial", "seconds": arguments.seconds, "hold": arguments.hold, "trial_id": trial_id, "max_enter": arguments.max_enter, "accept_terms_untick_data": arguments.accept_terms_untick_data, "session": None}
    terms = {}
    banner = {}
    passed = []
    stopped = None
    ended = {}
    try:
        session, why = start(arguments.seconds, trial_id, capture=arguments.capture)  # inside the clean-up: an interrupt during the launch still sends the stop
        row["session"] = session
        if session is None:
            row["result"] = "NOT_STARTED"
            row["error"] = why
        else:
            banner, passed, stopped = wait_banner(session, arguments.max_enter, arguments.accept_terms_untick_data, terms)
            row["recorded"] = recorded(banner)
            print(json.dumps({**row["recorded"], "screens_passed": passed}), flush=True)
            if banner.get("remote_on") and arguments.hold and not finished(banner):
                print(f"remote control is on; holding {arguments.hold} s for the owner to look at the Antigravity dashboard", flush=True)
                deadline = time.time() + arguments.hold
                while time.time() < deadline and not finished(status_of(session)):
                    time.sleep(min(5, max(0.0, deadline - time.time())))
    finally:
        if session is None:
            # Interrupted (or failed) before the session id was seen: the launch may still have started agy. `agyremotestop` carries this run's own id, so it stops the live remote session
            # this run launched and nothing else (another trial's session, or none, stays).
            try:
                am("--es", "action", "agyremotestop", "--es", "trial_id", trial_id)
            except Exception:
                pass
        else:
            if not finished(status_of(session)):
                am("--es", "action", "agyremotestop", "--es", "trial_id", trial_id)
            ended = wait_end(session, 60)
    if session is not None:
        final = {key: value for key, value in recorded(ended).items() if not (key == "prompt_seen" and value is None)}  # the last values, after the tunnel closed
        row["recorded"] = {**row.get("recorded", {}), **final}
        row["screens_passed"] = passed
        if terms:
            row["terms"] = terms
        if stopped:
            row["stopped_because"] = stopped
        row["ended"] = {key: ended.get(key) for key in ENDED}
        files, logcat_lines = link_counts(session)
        names = session_files(session)
        row["files"] = names
        if capture_out:
            captured, marks, deleted = pull_capture(capture_out)
            row["capture"] = {"deleted_link_found": True} if deleted else {"bytes": captured, "link_marks": marks}
            print(json.dumps(row["capture"]), flush=True)
        row["link_in_session_files"] = files
        row["link_in_logcat_lines"] = logcat_lines
        row["checks"] = {
            "ended": finished(ended),
            "no_survivors": not ended.get("surviving_processes"),
            "no_raw_output_file": "output.log" not in names and "screen.txt" not in names,
            "no_link_in_session_files": link_check(files),
            "no_link_in_logcat": link_check(logcat_lines),
        }
        if row["recorded"].get("remote_on"):
            row["result"] = "REMOTE_ON"
        elif row["recorded"].get("not_enabled"):
            row["result"] = "NOT_ENABLED"
        elif stopped and stopped.startswith("terms_"):
            row["result"] = stopped.upper()
        elif stopped == "needs_owner" or row["recorded"].get("needs_owner"):
            row["result"] = "NEEDS_OWNER"
        elif passed:
            row["result"] = "PROMPT_SEEN"
        else:
            row["result"] = "NO_BANNER"
        print(json.dumps({key: row["recorded"].get(key) for key in OBSERVED}), flush=True)
    with open(output, "a") as out:
        out.write(json.dumps(row) + "\n")
    print(f"{row['result']:12} {json.dumps(row.get('checks'))}", flush=True)
    return 0 if session is not None and all(value is True for value in row["checks"].values()) else 1


if __name__ == "__main__":
    sys.exit(main())
