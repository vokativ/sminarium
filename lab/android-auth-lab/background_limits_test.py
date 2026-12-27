#!/usr/bin/env python3
"""Do harness sessions survive Android's child-process limit? (docs/PHONE_FLOW.md section 3, docs/flow-research/11)

Android keeps the processes a normal app starts (a harness's shell, git, node ...) in one pool shared by all apps, 32 in
total, and kills the oldest when it is full. Developer options has a switch, "Disable child process restrictions", that turns
that off. This runner runs harness tasks while it counts the app's processes every 0.3 s, once with the device as found and,
only with --switch-restrictions, a second time with the switch in the other state. The switch is put back.

    scripts/tablet python3 lab/android-auth-lab/background_limits_test.py --output <new-file>.jsonl
    scripts/tablet python3 lab/android-auth-lab/background_limits_test.py --switch-restrictions --i-am-the-owner-present \\
        --output <new-file>.jsonl
    scripts/tablet python3 lab/android-auth-lab/background_limits_test.py --check-toggle --output <new-file>.jsonl

--check-toggle changes no setting: it opens Developer options, scrolls to the switch and records whether it was found, where, and
what state it shows (the only tap it can make is OK on the system's "Android App Compatibility" dialog when that covers the
screen). Run it first on a new device (a Samsung's screen differs from a Pixel's).

Each task is one `run_suite.py --harness H --task T` call; the suite's own rows go to `<output stem>-<phase>-suite.jsonl`.
Rows of --output (JSON lines, appended; use a new file name every run), in order: `start` (device, the switch's state: what to
set by hand if this run is killed), then per phase `phase_start`, one `run` per harness and task (result, seconds, peak
processes of the app's user and peak that are not zygote children, taken from samples every 0.3 s), `phase_end`
(phantom-process log lines, exit reasons from `dumpsys activity exit-info`), then `toggle_tap` and `restrictions_switched`
around the second phase, `restored`, and one `summary`.

PASS rule (the `summary` row; exit code 0 only on PASS): there is at least one run; every run of every phase has result PASS, which
needs run_suite's own row to say PASS AND run_suite to have exited 0 (its exit also covers restoring its own settings), the app's
user to be found and the process count to have been read at least once and to have seen the app's own processes (a run whose
sampler saw nothing is ERROR, not PASS); no log line of a phase says the system killed or trimmed phantom processes (the line
pattern is [INFERENCE] about the wording in Android's PhantomProcessList; run_suite's PASS is the real proof, the lines are extra
evidence); and, if the switch was changed, it is back in the state it started in. If the second state cannot be reached the
summary says `phase_b_skipped` and the result is INCOMPLETE (exit 1): nothing was measured in the second state.

An unset property counts as restrictions ON (Android's default; [INFERENCE] for makers that never set it). A property that cannot
be read (adb failing) stops the run before anything is changed.

Peak counts are the app's own processes; the 32 cap is shared by every app, so a low peak here does not promise headroom on a phone
full of other apps.

Safety: switching the Developer options toggle is a system setting change: only with --switch-restrictions AND
--i-am-the-owner-present (AGENTS.md R5: a setting change is fine if you put it back and say so). Without --switch-restrictions the runner never taps the toggle,
whatever it reads. A change is undone in a finally block (also on Ctrl-C, SIGTERM and SIGHUP; the children, run_suite.py, are
stopped with SIGINT first so that their own restore runs) and the property is read back; a failed restore is reported in the
`restored` row (`ok: false`) and the exit code. A run killed by SIGKILL, or a lost host, runs no clean-up: the `start` row says what
to set by hand. Only the phantom-process property is checked after a flip: a tap on a wrong row would not be noticed, which is why
the switch is located by its label and only tapped when exactly one switch sits beside that label.
A device that is not an emulator must be used under scripts/tablet or scripts/install-and-test (TABLET_LOCK_HELD is set there).
"""
import argparse
import json
import os
import re
import sys
import threading
import time
import xml.etree.ElementTree as ET

import run_suite
from always_on_test import is_emulator
from runner_common import AdbError, adb as _adb, install_termination_handlers, resolve_output, run_child, sibling

PACKAGE = run_suite.PACKAGE
PROP = "persist.sys.fflag.override.settings_enable_monitor_phantom_procs"
LABEL = "Disable child process restrictions"
CAP = 32
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_TASKS = ["repo", "media"]
SAMPLE_SECONDS = 0.3
SUITE_TIMEOUT = 800  # run_suite's own per-task timeout is 660 s


# ---- parsing (no device) -----------------------------------------------------------------------------------------

def restrictions(prop_text):
    """'on' or 'off' for the value of PROP; None for anything else. 'false' means monitoring is off, which is what
    switching "Disable child process restrictions" on writes. Unset (empty) counts as on."""
    value = prop_text.strip().lower()
    if value in ("", "true"):
        return "on"
    if value == "false":
        return "off"
    return None


def uid_user(pm_text, package):
    """The `ps` USER of the package, `u0_a<n>`, from `pm list packages -U` ('package:p uid:10301'); None if not installed
    or not a user-0 app uid."""
    match = re.search(rf"package:{re.escape(package)}\s+uid:(\d+)", pm_text)
    if not match or not 10000 <= int(match.group(1)) < 20000:
        return None
    return f"u0_a{int(match.group(1)) - 10000}"


def count_processes(ps_text, user):
    """(all, children) for `ps -A -o PID,PPID,USER,NAME` output: the processes of `user`, and those whose parent is not a
    zygote (the ones Android counts as phantom processes: started by the app, not forked by the system). None when the text is not
    a process table (no header with PID and USER): an unsupported `ps` or an error message must not count as zero processes."""
    lines = ps_text.splitlines()
    if not lines or "PID" not in lines[0] or "USER" not in lines[0]:
        return None
    rows = [line.split(None, 3) for line in lines[1:] if line.strip()]
    rows = [r for r in rows if len(r) == 4]
    zygotes = {r[0] for r in rows if "zygote" in r[3]}
    mine = [r for r in rows if r[2] == user]
    return len(mine), len([r for r in mine if r[1] not in zygotes])


PHANTOM_LINE = re.compile(r"phantom", re.I)
KILL_LINE = re.compile(r"(kill\w*|trim\w*)\b.*phantom|phantom.*\b(exceed\w*|too many|trim\w*|kill\w*)", re.I)
NOISE_LINE = re.compile(r"Stale PhantomProcessRecord|disable_phantom_process_monitor|PhantomProcessRecord .* died", re.I)


def phantom_lines(log_text):
    """(all lines that mention phantom processes, those that say the system killed or trimmed them). The first group is
    evidence; the toggle's own metrics line, 'Stale ... removing' and a child's ordinary death are never counted as a kill."""
    mentions = [ln.strip() for ln in log_text.splitlines() if PHANTOM_LINE.search(ln)]
    kills = [ln for ln in mentions if KILL_LINE.search(ln) and not NOISE_LINE.search(ln)]
    return mentions, kills


def exit_reasons(exit_info_text):
    return [name for _, name in re.findall(r"reason=(\d+)\s*\(([A-Z_]+)\)", exit_info_text)]


def find_compat_dialog_ok(ui_xml):
    """(x, y) of the OK button of the system's "Android App Compatibility" dialog when it is on screen, else None. Android shows it
    over whatever is in front each time a debuggable app that is not 16 KB page-size compatible is opened (the Pixel Tablet,
    Android 17, 22 October 2026: it covered Settings and hid the Developer options row). Only this dialog, and only OK (button2;
    button1 is "Don't Show Again", a lasting choice): the runner never taps another dialog."""
    try:
        root = ET.fromstring(ui_xml)
    except ET.ParseError:
        return None
    if not any((n.get("text") or "").lower() == "android app compatibility" for n in root.iter("node")):  # Pixel 7: "Android app compatibility"
        return None
    for node in root.iter("node"):
        box = parse_bounds(node.get("bounds"))
        if node.get("text") == "OK" and node.get("resource-id") == "android:id/button2" and box:
            return (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
    return None


def visible_texts(ui_xml, limit=8):
    """The first `limit` non-empty texts on a `uiautomator dump`, to say what was on screen when a search gave up; [] when the
    dump is empty or does not parse (the stale or failed dump case)."""
    try:
        root = ET.fromstring(ui_xml)
    except ET.ParseError:
        return []
    return [n.get("text") for n in root.iter("node") if n.get("text")][:limit]


def scroll_area(ui_xml):
    """(x, top, bottom) of the largest scrollable node in a `uiautomator dump`: where to swipe (the middle of the list, a
    quarter in from its top and bottom edges); None if nothing scrolls or the dump does not parse."""
    try:
        root = ET.fromstring(ui_xml)
    except ET.ParseError:
        return None
    boxes = [parse_bounds(n.get("bounds")) for n in root.iter("node") if n.get("scrollable") == "true"]
    boxes = [b for b in boxes if b and b[2] > b[0] and b[3] > b[1]]
    if not boxes:
        return None
    left, top, right, bottom = max(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
    return (left + right) // 2, top + (bottom - top) // 4, bottom - (bottom - top) // 4


def parse_bounds(text):
    match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", text or "")
    return tuple(map(int, match.groups())) if match else None


def find_toggle(ui_xml, label=LABEL):
    """The switch of the settings row titled `label` in a `uiautomator dump`: {"x", "y", "checked"} (the switch's centre and
    whether it shows on), or None when the label or its switch is not on screen, or when it is not clear which switch is the label's.
    The row is the label's nearest clickable ancestor (a settings row is one clickable container holding the texts and the switch;
    with none, the label's parent). The label's parent is taken to be its text block (title and summary), and a switch counts only if
    its centre sits at the middle of that block (within 15 % of its height: a settings row centres its switch on its texts) and
    within 1.5 label heights of the label itself (the Pixel's is 0.85: its summary sits below the title), the block is not much taller
    than a row (at most 8 times the label's own height: the Pixel's is 4), and exactly one switch qualifies. The tap is also checked
    afterwards (set_restrictions undoes one that changed nothing).
    A container that spans several rows, or a layout this cannot read, finds nothing rather than a neighbouring row's switch; the
    caller then skips the second phase and says so."""
    try:
        root = ET.fromstring(ui_xml)
    except ET.ParseError:
        return None
    parent = {child: node for node in root.iter() for child in node}
    for node in root.iter("node"):
        if node.get("text") != label:
            continue
        block = parse_bounds(parent[node].get("bounds")) if node in parent else None
        own = parse_bounds(node.get("bounds"))
        ancestor = node
        while ancestor is not None and ancestor.get("clickable") != "true":
            ancestor = parent.get(ancestor)
        row = ancestor if ancestor is not None else parent.get(node)
        if block is None or own is None or row is None:
            continue
        height, centre = block[3] - block[1], (block[1] + block[3]) / 2
        own_centre, own_height = (own[1] + own[3]) / 2, max(own[3] - own[1], 1)
        if height <= 0 or height > 8 * own_height:
            continue
        matches = []
        for candidate in row.iter("node"):
            box = parse_bounds(candidate.get("bounds"))
            if not (candidate.get("checkable") == "true" and box):
                continue
            middle = (box[1] + box[3]) / 2
            if abs(middle - centre) <= 0.15 * height and abs(middle - own_centre) <= 1.5 * own_height:
                matches.append({"x": (box[0] + box[2]) // 2, "y": (box[1] + box[3]) // 2, "checked": candidate.get("checked") == "true"})
        if len(matches) == 1:
            return matches[0]
    return None


def diff_screens(before_xml, after_xml):
    """(same layout, centres of the switches whose state changed) between two `uiautomator dump`s of one screen. Same layout means the
    same switches at the same bounds and the same texts at the same bounds: a dialog or a new screen is not the same layout, and then
    the changed list is empty-handed evidence at best. Dumps that do not parse are a different layout."""
    def read(xml):
        try:
            root = ET.fromstring(xml)
        except ET.ParseError:
            return None
        switches = {n.get("bounds"): n.get("checked") == "true" for n in root.iter("node") if n.get("checkable") == "true" and n.get("bounds")}
        texts = {(n.get("text"), n.get("bounds")) for n in root.iter("node") if n.get("text")}
        return switches, texts
    before, after = read(before_xml), read(after_xml)
    if before is None or after is None:
        return False, []
    same = set(before[0]) == set(after[0]) and before[1] == after[1]
    changed = []
    for bounds in set(before[0]) & set(after[0]):
        if before[0][bounds] != after[0][bounds]:
            box = parse_bounds(bounds)
            changed.append(((box[0] + box[2]) // 2, (box[1] + box[3]) // 2))
    return same, sorted(changed)


def judge_run(suite_result, suite_exit, user, samples, peak_total):
    """The result of one run: run_suite's row result, unless the measurement itself is not valid. ERROR when run_suite wrote no row,
    when it passed but exited non-zero (it failed to restore its own settings), or when the app's user was not found, the process
    count was never read, or never saw one process of the app (a task cannot run without the app's processes)."""
    if suite_result is None:
        return "ERROR"
    if suite_result == "PASS" and suite_exit != 0:
        return "ERROR"
    if user is None or samples == 0 or peak_total == 0:
        return "ERROR"
    return suite_result


def judge(runs, kill_lines, restored, phase_b_skipped):
    """PASS only if there was a run, every run passed, nothing says phantom processes were killed, the switch is back, and the second
    phase ran when it was asked for. INCOMPLETE when the second phase was asked for and not reached (a measurement is missing)."""
    if not runs or not restored or kill_lines or any(r["result"] != "PASS" for r in runs):
        return "FAIL"
    return "INCOMPLETE" if phase_b_skipped else "PASS"


def check_arguments(args, environ, emulator):
    """A message if the run must not start, else None."""
    if not emulator and not environ.get("TABLET_LOCK_HELD"):
        return "this is not an emulator: run this under scripts/tablet or scripts/install-and-test (AGENTS.md R4)"
    if args.switch_restrictions and not args.i_am_the_owner_present:
        return "--switch-restrictions changes a Developer options setting: only with --i-am-the-owner-present"
    if args.check_toggle and args.switch_restrictions:
        return "--check-toggle changes no setting and cannot be combined with --switch-restrictions"
    return None


# ---- the device --------------------------------------------------------------------------------------------------

class Device:
    def __init__(self, serial):
        self.dump_message, self.last_screen, self.last_xml, self.strays = "", None, "", []
        self.serial = serial
        self.sleep = time.sleep
        self.area = (540, 600, 1800)  # until a dump says where the list scrolls: a phone-sized guess

    def adb(self, *args, timeout=60, check=True):
        return _adb(self.serial, *args, timeout=timeout, check=check)

    def prop(self):
        return self.adb("shell", "getprop", PROP).strip()

    def user(self):
        return uid_user(self.adb("shell", "pm", "list", "packages", "-U", PACKAGE), PACKAGE)

    def swipe(self, up, duration=300):
        x, top, bottom = self.area
        start, end = (bottom, top) if up else (top, bottom)
        self.adb("shell", "input", "swipe", str(x), str(start), str(x), str(end), str(duration))

    def dump_ui(self):
        """The screen's `uiautomator dump`; remembers where its list scrolls, so swipes land inside it whatever the rotation or
        pane layout (a tablet in landscape shows a second pane)."""
        self.adb("shell", "rm", "-f", "/sdcard/ui.xml")  # a failed dump must not leave the previous screen to be read as this one
        self.dump_message = self.adb("shell", "uiautomator", "dump", "/sdcard/ui.xml", check=False).strip()
        xml = self.adb("shell", "cat", "/sdcard/ui.xml", check=False)
        self.area = scroll_area(xml) or self.area
        return xml

    def open_developer_options(self):
        run_suite.wake()  # screen on and unlocked: the screen sleeps between phases
        self.adb("shell", "am", "start", "-a", "android.settings.APPLICATION_DEVELOPMENT_SETTINGS")
        self.sleep(3)
        dialog = find_compat_dialog_ok(self.dump_ui())
        if dialog:  # it covers Settings: dismiss it, then learn where the list scrolls
            self.adb("shell", "input", "tap", str(dialog[0]), str(dialog[1]))
            self.sleep(1)
            self.dump_ui()
        for _ in range(8):  # to the top, whatever the list was showing
            self.swipe(up=False, duration=250)
            self.sleep(0.4)

    def locate_toggle(self):
        """Scroll down through Developer options until the switch is on screen: {"x", "y", "checked"} or None. A debuggable
        app's "Android App Compatibility" dialog (16 KB page size) that covers the screen is dismissed with OK first. When it gives
        up, `last_screen` holds what the last dump said (uiautomator's own message and the first texts on screen)."""
        for _ in range(16):
            xml = self.dump_ui()
            found = find_toggle(xml)
            if found:
                self.last_xml = xml
                return found
            dialog = find_compat_dialog_ok(xml)
            if dialog:
                self.adb("shell", "input", "tap", str(dialog[0]), str(dialog[1]))
                self.sleep(1)
                continue
            self.last_screen = {"dump_message": self.dump_message, "texts": visible_texts(xml)}
            self.swipe(up=True)
            self.sleep(0.8)
        return None

    def tap_point(self, x, y):
        self.adb("shell", "input", "tap", str(x), str(y))

    def tap_toggle(self, want):
        """Open Developer options, find the switch and tap it once, wait up to 6 s for the property to become `want`, then dump
        Settings again and compare it with the dump the tap was aimed from, whether or not the property followed:
          * the property is as wanted and exactly the intended switch changed: done;
          * the property is not as wanted and nothing changed: done, nothing to undo;
          * the property is not as wanted, the layout is the same and exactly one switch changed: that switch is tapped again at ITS OWN
            position (not the stale point) and the dump is compared once more; identical again means undone;
          * anything else (a dialog or new layout, several switches changed, an undo that did not verify, or an exception in between)
            leaves a note in `strays` saying what to look at; nothing more is tapped. A tap's note exists from before the tap until its
            screen comparison has passed, so an exception cannot leave a change unrecorded. main reports strays as not restored.
        Returns (what was found or None, whether a stray tap was undone)."""
        try:
            self.open_developer_options()
            found = self.locate_toggle()
            if not found:
                return None, False
            aimed_from, point = self.last_xml, (found["x"], found["y"])
            note = f"a tap at {point} was not verified against the screen"
            self.strays.append(note)
            self.tap_point(*point)
            for _ in range(6):
                if restrictions(self.prop()) == want:
                    break
                self.sleep(1)
            reached = restrictions(self.prop()) == want
            same, changed = diff_screens(aimed_from, self.dump_ui())
            undone = False
            if reached and same and changed == [point]:
                self.strays.remove(note)
                return found, False
            if not reached and same and not changed:
                self.strays.remove(note)  # the tap changed nothing at all
                return found, False
            if not reached and same and len(changed) == 1:
                self.tap_point(*changed[0])
                self.sleep(2)
                same, changed = diff_screens(aimed_from, self.dump_ui())
                undone = same and not changed
                if undone:
                    self.strays.remove(note)
                    return found, True
            self.strays.append(f"a tap at {point} {'changed the property' if reached else 'did not change the property'} and left the Settings screen "
                               f"different ({'same layout' if same else 'new layout'}, {len(changed)} switch(es) changed, "
                               f"{'intended one among them' if point in changed else 'not the intended one'}): look at Developer options")
            self.strays.remove(note)  # the diagnostic is on record first: an interrupt between the two lines must not leave nothing
            return found, False
        finally:
            self.adb("shell", "input", "keyevent", "KEYCODE_HOME", check=False)

    def probe_toggle(self):
        try:
            self.open_developer_options()
            return self.locate_toggle()
        finally:
            self.adb("shell", "input", "keyevent", "KEYCODE_HOME", check=False)

    def set_restrictions(self, want, emit):
        """Put the switch in `want` ('on'/'off'). Each attempt opens Developer options and taps the switch once; a tap that found the
        switch ends the attempts (tap_toggle has already waited for the property and undone a tap that changed nothing); only an
        attempt that did not find the switch is tried again, at most three times. True if the property ends as wanted."""
        for attempt in range(1, 4):
            if restrictions(self.prop()) == want:
                return True
            found, undone = self.tap_toggle(want)
            row = {"event": "toggle_tap", "attempt": attempt, "found": found, "undone": undone, "prop_now": self.prop()}
            if not found:
                row["last_screen"] = self.last_screen  # what Settings showed when the scroll gave up
            emit(row)
            if found:
                break
        return restrictions(self.prop()) == want


class Sampler(threading.Thread):
    """Counts the app user's processes every 0.3 s until stopped. A `ps` that fails or does not print a process table is counted in
    `errors` and not as zero processes."""

    def __init__(self, dev, user):
        super().__init__(daemon=True)
        self.dev, self.user, self.halt = dev, user, False
        self.peak_total = self.peak_children = self.samples = self.errors = 0

    def run(self):
        while not self.halt:
            try:
                counts = count_processes(self.dev.adb("shell", "ps", "-A", "-o", "PID,PPID,USER,NAME", timeout=20), self.user)
            except AdbError:
                counts = None
            if counts is None:
                self.errors += 1
            else:
                self.peak_total, self.peak_children = max(self.peak_total, counts[0]), max(self.peak_children, counts[1])
                self.samples += 1
            time.sleep(SAMPLE_SECONDS)


# ---- the run -----------------------------------------------------------------------------------------------------

def utc():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def suite_row(path, before, harness, task):
    """The row run_suite appended to `path` for this harness and task: exactly one new line after the `before` lines it had, parsing as
    JSON, naming this harness and task. None otherwise (no row, several, an unparsable one, or one for another cell): the caller
    reports that as ERROR rather than taking whatever line comes next."""
    try:
        with open(path) as handle:
            lines = handle.read().splitlines()
    except OSError:
        return None
    if len(lines) != before + 1:
        return None
    try:
        row = json.loads(lines[before])
    except ValueError:
        return None
    return row if isinstance(row, dict) and row.get("harness") == harness and row.get("task") == task else None


def line_count(path):
    try:
        with open(path) as handle:
            return len(handle.read().splitlines())
    except OSError:
        return 0


def run_phase(dev, name, args, emit):
    """Runs every harness and task once with the sampler; returns (run rows, phantom kill lines). Raises AdbError when the app's
    user cannot be found (nothing could be measured)."""
    suite_out = sibling(args.output, f"-{name}-suite.jsonl")
    user = dev.user()
    if user is None:
        raise AdbError(f"{PACKAGE} is not installed as a user-0 app: nothing to measure")
    emit({"event": "phase_start", "phase": name, "prop": dev.prop(), "restrictions": restrictions(dev.prop()), "user": user})
    dev.adb("logcat", "-c")
    runs = []
    for harness in args.harness or list(run_suite.HARNESSES):
        for task in args.task or DEFAULT_TASKS:
            sampler = Sampler(dev, user)
            sampler.start()
            started = time.time()
            first = line_count(suite_out)
            try:
                code, out, err, timed_out = run_child([sys.executable, os.path.join(HERE, "run_suite.py"), "--harness", harness,
                                                       "--task", task, "--output", suite_out], HERE, SUITE_TIMEOUT)
            finally:
                sampler.halt = True
                sampler.join(timeout=30)
            row = suite_row(suite_out, first, harness, task)
            suite_result = row["result"] if row else None
            run = {"event": "run", "phase": name, "harness": harness, "task": task,
                   "result": judge_run(suite_result, None if timed_out else code, user, sampler.samples, sampler.peak_total),
                   "suite_result": suite_result, "suite_exit": code, "user": user,
                   "peak_uid_processes": sampler.peak_total, "peak_child_processes": sampler.peak_children, "cap_all_apps": CAP,
                   "samples": sampler.samples, "sample_errors": sampler.errors, "seconds": round(time.time() - started)}
            if timed_out:
                run["error"] = f"run_suite did not finish in {SUITE_TIMEOUT} s and was stopped"
            elif run["result"] == "ERROR":
                run["error"] = (out[-200:] + err[-200:]).strip() or "the process count was never read, or never saw the app"
            emit(run)
            runs.append(run)
    mentions, kills = phantom_lines(dev.adb("logcat", "-d", "-b", "all", "-v", "brief", timeout=120))
    reasons = exit_reasons(dev.adb("shell", "dumpsys", "activity", "exit-info", PACKAGE, timeout=60))
    emit({"event": "phase_end", "phase": name, "prop": dev.prop(), "phantom_log_lines": mentions[:12], "phantom_log_count": len(mentions),
          "phantom_kill_lines": kills[:12], "exit_reasons_seen": sorted(set(reasons)), "exit_reason_count": len(reasons)})
    return runs, kills


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--serial", default=os.environ.get("ANDROID_SERIAL"), help="adb serial (default: $ANDROID_SERIAL, which scripts/tablet sets)")
    parser.add_argument("--harness", action="append", choices=sorted(run_suite.HARNESSES), help="default: the five standard routes (OMP is paused, D65)")
    parser.add_argument("--task", action="append", choices=run_suite.TASKS, help="default: repo and media")
    parser.add_argument("--switch-restrictions", action="store_true", help="also run with the switch in the other state (changes a Developer options setting, put back)")
    parser.add_argument("--i-am-the-owner-present", action="store_true", help="required by --switch-restrictions")
    parser.add_argument("--check-toggle", action="store_true", help="only find the switch in Developer options and record it; changes no setting")
    parser.add_argument("--output", required=True, help="JSON lines results file (appended); use a new file name every run")
    return parser


def restore_stay_on(dev, baseline):
    """Reads stay_on_while_plugged_in and, if run_suite.py left it other than `baseline` (the first reading; 'null' means unset), puts
    it back and reads again. (ok, value read last): any failure is (False, ...). run_suite's own restore is `check=False` and not read
    back, so a failure there would otherwise be invisible."""
    now = None
    try:
        now = dev.adb("shell", "settings", "get", "global", "stay_on_while_plugged_in").strip()
        if now != baseline:
            if baseline == "null":
                dev.adb("shell", "settings", "delete", "global", "stay_on_while_plugged_in")
            else:
                dev.adb("shell", "settings", "put", "global", "stay_on_while_plugged_in", baseline)
            now = dev.adb("shell", "settings", "get", "global", "stay_on_while_plugged_in").strip()
        return now == baseline, now
    except (Exception, SystemExit):
        return False, now


def restore_switch(dev, before, emit):
    """Puts the Developer options switch back to what `before` (the property's first reading) says, and decides from a fresh read
    whether it is: (restored, property read back, error text). A failed or mismatching final read is not restored; nothing the
    tapping reported counts. Any failure ends in (False, ...) rather than escaping, so the summary and exit code still say so."""
    after = None
    try:
        if restrictions(dev.prop()) != restrictions(before):
            dev.set_restrictions(restrictions(before), emit)
        after = dev.prop()
        return restrictions(after) == restrictions(before), after, None
    except (Exception, SystemExit) as error:  # SystemExit: run_suite.wake gives up on a screen that will not stay on
        return False, after, f"{type(error).__name__}: {error}"


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.output = resolve_output(args.output)  # once, before anything else: run_suite.py runs in another directory
    except ValueError as error:
        parser.error(str(error))
    if not args.serial:
        parser.error("no device: pass --serial, or run under scripts/tablet (it sets ANDROID_SERIAL)")
    os.environ["ANDROID_SERIAL"] = args.serial  # run_suite.py and its adb calls use it
    install_termination_handlers()
    dev = Device(args.serial)

    def getprop(name):
        return dev.adb("shell", "getprop", name, timeout=15).strip()

    problem = check_arguments(args, os.environ, is_emulator(args.serial, getprop))
    if problem:
        parser.error(problem)
    try:  # the per-phase suite files this run will append to: the same final-symlink rule as --output, before any child runs
        for phase in ("A-as-found", "B-other-state") if args.switch_restrictions else ("A-as-found",):
            resolve_output(sibling(args.output, f"-{phase}-suite.jsonl"))
    except ValueError as error:
        parser.error(str(error))

    def emit(row):
        row["at_utc"] = utc()
        with open(args.output, "a") as out:
            out.write(json.dumps(row) + "\n")
        print(json.dumps(row)[:330], flush=True)

    before = dev.prop()  # raises if adb cannot read it: nothing has been changed yet
    stay_on = dev.adb("shell", "settings", "get", "global", "stay_on_while_plugged_in").strip()  # run_suite.py changes it per task; raises if unreadable
    emit({"event": "start", "prop_before": before, "restrictions_before": restrictions(before), "android": getprop("ro.build.version.release"),
          "sdk": getprop("ro.build.version.sdk"), "maker": getprop("ro.product.manufacturer"), "model": getprop("ro.product.model"),
          "stay_on_while_plugged_in": stay_on,
          "to_restore_by_hand": f"Developer options > Disable child process restrictions: {PROP} was {before!r} (false = the switch is on); "
                                f"run_suite.py sets stay_on_while_plugged_in to 15 while a task runs and restores {stay_on!r}",
          **run_suite.first_row_context()})
    if args.check_toggle:
        found = dev.probe_toggle()
        emit({"event": "toggle_probe", "found": found})
        return 0 if found else 1
    if restrictions(before) is None:
        emit({"event": "summary", "result": "ERROR", "error": f"{PROP} reads {before!r}: not true, false or unset; nothing was run"})
        return 1
    runs, kills, skipped, toggled = [], [], False, False
    try:
        phase_runs, phase_kills = run_phase(dev, "A-as-found", args, emit)
        runs, kills = runs + phase_runs, kills + phase_kills
        if args.switch_restrictions:
            want = "off" if restrictions(before) == "on" else "on"
            toggled = True  # from the first tap on, the finally block puts the switch back
            ok = dev.set_restrictions(want, emit)
            emit({"event": "restrictions_switched", "wanted": want, "ok": ok, "prop_now": dev.prop()})
            if ok:
                phase_runs, phase_kills = run_phase(dev, "B-other-state", args, emit)
                runs, kills = runs + phase_runs, kills + phase_kills
            else:
                skipped = True
    finally:
        restored = True
        stay_ok, stay_now = restore_stay_on(dev, stay_on)  # run_suite.py changes it per task and its own restore is not read back
        if not stay_ok:
            restored = False
            emit({"event": "stay_on_not_restored", "baseline": stay_on, "now": stay_now})
        if toggled:  # never touched without --switch-restrictions, whatever the property reads
            restored, after, error = False, None, "interrupted before the restore was verified"
            try:
                restored, after, error = restore_switch(dev, before, emit)
            finally:  # also on Ctrl-C: the row says what is known, and strays always count
                if dev.strays:  # a tap hit something else (or was never verified) and could not be undone: not everything the run changed is back
                    restored, error = False, "; ".join(filter(None, [error, *dev.strays]))
                emit({"event": "restored", "prop_before": before, "prop_after": after, "ok": restored and stay_ok, "switch_ok": restored, "stay_on_ok": stay_ok,
                      **({"error": error} if error else {})})
        restored = restored and stay_ok  # the verdict covers everything the run changed: the switch, and the stay-awake setting run_suite.py touches
    result = judge(runs, kills, restored, skipped)
    emit({"event": "summary", "result": result, "runs": len(runs), "passed": sum(r["result"] == "PASS" for r in runs),
          "phantom_kill_lines": len(kills), "restored": restored, "phase_b_skipped": skipped,
          "peak_child_processes": max([r["peak_child_processes"] for r in runs] or [0])})
    return 0 if result == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
