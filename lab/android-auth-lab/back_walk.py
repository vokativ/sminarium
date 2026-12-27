#!/usr/bin/env python3
"""Walks every row of docs/PHONE_CLIENT.md's Back audit on an emulator (ANDROID_SERIAL; emulators only), with Back sent as KEYCODE_BACK and,
where the API has gesture navigation, as a real left-edge swipe. It is the per-change old-Android check (22 November 2026): run it on API 29
(minSdk) and API 31 or 32 (the last before the Back API), under lab/pba_avd.py:

  python3 lab/pba_avd.py run --name pba-back29 --port 5592 --api 29 -- python3 lab/android-auth-lab/back_walk.py <client-only.apk> <out-dir>

`<client-only.apk>` is client_repack.py's copy of the auth lab APK (the full 1.7 GB one does not fit the default 6 GB data disk). Writes
results-<sdk>.jsonl (one row per audit row and Back method) into <out-dir>; exits 1 when a row is not PASS. The ACP row seeds notes.txt in the session's folder on the workstation host, so the open-file step is always walked. Refuses any
target but a pba-* emulator; screenshots of failures are never taken on a screen that can show a pairing offer. ROWS=row_home,row_away runs only those rows."""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import phone_client_test as p  # noqa: E402

APK, OUT = sys.argv[1], Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)
SERIAL = os.environ["ANDROID_SERIAL"]
dev = p.Device(SERIAL)
w = p.load_all_wording()
aw = p.away_words()
acp = p.load_wording(p.HERE / "src" / "AcpWording.java")  # the board's search words (AcpWording.BOARD_SEARCH_HINT, BOARD_NO_MATCH)
MODE = {"how": "key"}


def sh(cmd, timeout=120):
    return dev.shell(cmd, timeout=timeout)


def back_now():
    if MODE["how"] == "key":
        sh("input keyevent KEYCODE_BACK")
    else:
        width, height = dev.size()
        y, end = height // 2, int(width * 0.6)
        if dev.sdk() < 31:  # Android 10 has no `input motionevent`, Android 11 none with CANCEL (review of #147): one stroke there
            sh(f"input swipe 1 {y} {end} {y} 350")
        else:
            # A finger's swipe: down at the edge, moves, up. On Android 12 a back swipe sometimes left the system's back gesture armed, and the
            # NEXT touch anywhere (a tap on Settings 20 s later) became a second Back: `key_back_press` in the event log at that tap, and the
            # screen under Settings finished (22 November 2026: 5 of 39 Settings rows in a loop; the stepped swipe alone did not change it).
            sh(f"input motionevent DOWN 1 {y}")
            for x in (30, 90, 180, 300, 450, end):
                sh(f"input motionevent MOVE {x} {y}")
            sh(f"input motionevent UP {end} {y}")
            time.sleep(1.5)
            # A touch that is cancelled is never a tap or a gesture: it takes that state away (0 of 24 rows after it).
            sh(f"input motionevent DOWN {width // 2} {y}")
            sh(f"input motionevent CANCEL {width // 2} {y}")
    time.sleep(1.5)


p.back = lambda run: back_now()


def top():
    """The resumed activity on top: `topResumedActivity` from Android 13, `mResumedActivity` / `ResumedActivity` before (API 29 to 32)."""
    out = sh("dumpsys activity activities | grep -m1 -E 'topResumedActivity|mResumedActivity|ResumedActivity:'")
    found = re.search(r"\{[^ ]+ [^ ]+ ([^ }]+)", out)
    if not found:
        raise RuntimeError("no resumed activity in dumpsys: " + out.strip()[:200])
    return found.group(1)


def left_app(run):
    time.sleep(1.5)
    now = top()
    run.record("left the app (top: " + now + ")", p.PACKAGE not in now)


def peek(name):
    """A predictive back peek in progress: finger down at the left edge, dragged, screenshot while held, then lifted back at the edge (cancel)."""
    width, height = dev.size()
    y = height // 2
    sh(f"input motionevent DOWN 1 {y}")
    for x in (40, 120, 220, 320, int(width * 0.4)):
        sh(f"input motionevent MOVE {x} {y}")
        time.sleep(0.05)
    time.sleep(0.4)
    sh(f"screencap -p /sdcard/{name}.png")
    for x in (220, 60, 1):
        sh(f"input motionevent MOVE {x} {y}")
    sh(f"input motionevent UP 1 {y}")
    dev.adb("pull", f"/sdcard/{name}.png", str(OUT / f"{name}.png"))
    time.sleep(1.0)


SECRET_SCREENS = ("FirstRunActivity", "PairActivity", "ScanActivity")  # a pairing offer, a QR code or a pasted code can be on them


def shot(name):
    """A failure screenshot, never of a screen that can hold a live pairing offer or code (review of #147, 22 November 2026)."""
    try:
        now = top()
    except RuntimeError:
        return
    if now.endswith(SECRET_SCREENS) or any("pba://" in n["text"] or n["desc"] == w["QR_DESCRIPTION"] for n in dev.dump()):
        return
    sh(f"screencap -p /sdcard/{name}.png")
    dev.adb("pull", f"/sdcard/{name}.png", str(OUT / f"{name}.png"))


# ---- one function per audit row -----------------------------------------------------------------------------------------------------

def row_first_run(run):
    dev.launch("FirstRunActivity", fresh=True)
    run.tap(w["ROLE_DEVICE"])
    run.tap(w["CONTINUE"])  # intro -> the switch
    run.expect(w["ALWAYS_ON_SWITCH"])
    run.tap(w["CONTINUE"])
    run.expect("Step 2 of 4")
    back_now(); run.expect(w["ALWAYS_ON_SWITCH"])
    back_now(); run.expect(w["ALWAYS_ON_WITHOUT"]); run.absent(w["ALWAYS_ON_SWITCH"])
    back_now(); run.expect(w["ROLE_TITLE"])
    back_now(); left_app(run)


def row_host_pair_first_run(run):
    dev.launch("FirstRunActivity", fresh=True)
    p.first_run_to_pairing(run)
    back_now(); run.expect(w["APP_DONE"])  # step 4 -> step 3, "Get the app"
    dev.launch("FirstRunActivity", fresh=True)


def row_phone_pairing(run):
    p.phone(run, state="not_paired")
    run.expect(w["SCAN_OR_TYPE"])
    back_now(); run.expect(w["ROLE_TITLE"])


def row_scan(run):
    p.phone(run, state="not_paired")
    run.tap(w["SCAN_OR_TYPE"])
    time.sleep(2)
    run.expect(w["CODE_LABEL"])
    dev.hide_keyboard()
    if top().endswith("ScanActivity"):
        back_now()
    run.expect(w["SCAN_OR_TYPE"])


def row_home(run):
    p.phone(run)
    run.expect(w["NEW_TASK"])
    back_now(); left_app(run)


def device_tab(run):
    """Task-first home (New task is on the Tasks tab only) to the Device & Setup tab, where Sign-ins, Preferences and Away from home live."""
    run.expect(w["NEW_TASK"])
    p.open_device_tab(run)


def on_device_tab(run):
    """Home is on its Device & Setup tab: the Sign-ins row is there, New task and the sign-in list's own button are not."""
    run.expect(w["SIGN_INS_TITLE"])
    run.absent(w["NEW_TASK"])
    run.absent(w["BACK_TO_HOME"])
    run.record("home is on screen", top().endswith("PhoneActivity"), top())


def row_device_tab(run):
    p.phone(run)
    device_tab(run)
    on_device_tab(run)
    back_now(); run.expect(w["NEW_TASK"])  # Device & Setup -> Tasks, not out of the app
    run.absent(w["SIGN_INS_TITLE"])
    run.record("the Tasks tab is home, the app was not left", top().endswith("PhoneActivity"), top())
    back_now(); left_app(run)


def row_sign_in_list(run):
    p.phone(run)
    device_tab(run)
    run.tap(w["SIGN_INS_TITLE"]); run.expect(w["SIGN_IN_LIST_TITLE"])
    back_now(); on_device_tab(run)  # the tab it opened from
    back_now(); run.expect(w["NEW_TASK"])


def row_guide_and_running(run):
    p.phone(run)
    device_tab(run)
    run.tap(w["SIGN_INS_TITLE"])
    run.tap("Sign in to Claude Code with Claude from Anthropic")
    run.expect(w["GUIDE"])
    back_now(); run.expect(w["SIGN_IN_LIST_TITLE"])
    p.begin(run, CARD_CODEX_GUIDE, mode="paste_code")  # a running sign-in
    time.sleep(3)
    back_now(); run.expect(w["SIGN_IN_LIST_TITLE"])


CARD_CODEX_GUIDE = "Sign in to Claude Code with Claude from Anthropic"


def row_signed_in(run):
    p.phone(run, accounts="many")
    device_tab(run)
    run.tap(w["SIGN_INS_TITLE"])
    run.tap(p.CODEX_OPEN)
    run.expect(w["CHECK_AGAIN"])
    back_now(); run.expect(w["SIGN_IN_LIST_TITLE"])


def row_settings_licences(run):
    p.phone(run)
    run.tap(w["SETTINGS"]); run.expect(w["ABOUT_TITLE"])
    run.tap(w["LICENCES_BUTTON"]); run.expect(w["LICENCES_INTRO"])
    run.tap("(MIT)")
    run.absent(w["LICENCES_INTRO"])
    back_now(); run.expect(w["LICENCES_INTRO"])
    back_now(); run.expect(w["ABOUT_TITLE"])
    back_now(); run.expect(w["NEW_TASK"])


def row_away(run):
    p.to_guide(run, None)  # opens Device & Setup, taps the Away row
    back_now(); on_device_tab(run)  # the screen it came from: home, on the tab it was left on
    back_now(); run.expect(w["NEW_TASK"])


def row_task(run):
    p.send_task(run, "ok")
    run.expect(w["TASK_FINISHED"], timeout=40)
    back_now(); run.expect(w["NEW_TASK"])


def row_host_dashboard_settings_pair(run):
    p.host_scene(run, "no_phone")
    run.tap(w["HOST_PAIR_A_PHONE"]); run.expect(w["HOST_PAIR_TITLE"])
    back_now(); run.expect(w["HOST_PAIR_A_PHONE"])
    run.tap(w["HOST_SETTINGS"]) if run.seen(w["HOST_SETTINGS"], scroll=False) else run.dev.tap_at(*run.expect(w["HOST_SETTINGS"], field="desc")["center"])
    run.expect(w["HOST_SETTINGS_TITLE"])
    run.tap(w["HOST_LICENCES"]); run.tap("(MIT)")
    back_now(); run.expect(w["LICENCES_INTRO"])
    back_now(); run.expect(w["HOST_SETTINGS_TITLE"])
    back_now(); run.expect(w["HOST_PAIR_A_PHONE"])
    back_now(); left_app(run)


def make_task(run, text="hello"):
    """New task -> a message -> Send -> the fake agent's echo, on a workstation host with one agent: the task is on the board."""
    run.tap(w["NEW_TASK"]); run.expect(p.NEW_TASK_HINT, timeout=60)
    dev.hide_keyboard()
    box = run.expect(p.NEW_TASK_HINT); dev.tap_at(*box["center"]); time.sleep(0.5)
    p.type_text(run, text)
    dev.hide_keyboard()
    run.tap(w["SEND"]); run.expect("echo: " + text, timeout=60); time.sleep(3)


def home_with_task(run):
    """From a paired home: one task made and the conversation left by Back, so home's Tasks tab and the board list it."""
    run.expect(w["NEW_TASK"])
    make_task(run)
    for _ in range(3):  # the message box can raise the keyboard again once the session is ready: Android's first Back would only close it
        time.sleep(1)
        dev.hide_keyboard()
    back_now(); run.expect(w["NEW_TASK"])
    run.record("conversation -> home", top().endswith("PhoneActivity"), top())


def open_board(run):
    """All tasks is a Home button only before a sign-in has worked (the inline Tasks tab replaced it): the board is started over home, as a test can (the activity is exported to adb)."""
    sh(f"am start -W -n {p.PACKAGE}/.AcpBoardActivity")
    run.expect(p.OPEN_BOARD)
    run.record("board open", top().endswith("AcpBoardActivity"), top())


def search_no_match(run):
    """Types a word no task has into the search box: 'No matching tasks.'; the keyboard is closed again (its own Back is not what is walked)."""
    box = run.expect(acp["BOARD_SEARCH_HINT"], timeout=60)  # the box shows once the board has a task
    dev.tap_at(*box["center"]); time.sleep(1.5)
    p.type_text(run, "zzqq")
    dev.hide_keyboard()
    run.expect(acp["BOARD_NO_MATCH"], timeout=30)


def search_cleared(run):
    run.expect(acp["BOARD_SEARCH_HINT"])  # an empty box shows its hint again
    run.absent(acp["BOARD_NO_MATCH"])


def row_home_search(run):
    host = p.pair_with_host(run, signed_in="test-acp-full")
    try:
        home_with_task(run)
        search_no_match(run)
        back_now(); search_cleared(run)  # Back clears the search first
        run.expect(w["NEW_TASK"])
        run.record("the search's Back did not leave home", top().endswith("PhoneActivity"), top())
        back_now(); left_app(run)  # then the root: out of the app
    finally:
        host.close()


def row_board_search(run):
    host = p.pair_with_host(run, signed_in="test-acp-full")
    try:
        home_with_task(run)
        open_board(run)
        search_no_match(run)
        back_now(); search_cleared(run)  # Back clears the search first
        run.record("the search's Back did not leave the board", top().endswith("AcpBoardActivity"), top())
        back_now(); run.expect(w["NEW_TASK"])  # the second one leaves the board for the screen before
        run.record("board -> home", top().endswith("PhoneActivity"), top())
    finally:
        host.close()


def row_acp(run):
    host = p.pair_with_host(run, signed_in="test-acp-full")
    try:
        run.expect(w["NEW_TASK"])
        open_board(run)
        back_now(); run.expect(w["NEW_TASK"])
        run.record("board -> home", top().endswith("PhoneActivity"), top())
        run.tap(w["SETTINGS"]); run.tap(p.IMPORT_BUTTON); run.expect("Which agent's conversations?")
        back_now(); run.expect(w["ABOUT_TITLE"])
        back_now(); run.expect(w["NEW_TASK"])
        device_tab(run)  # Import has its own shortcut on the Device & Setup tab
        run.tap(p.IMPORT_BUTTON); run.expect("Which agent's conversations?")
        back_now(); on_device_tab(run)
        run.absent("Which agent's conversations?")
        back_now(); run.expect(w["NEW_TASK"])
        run.tap(w["NEW_TASK"]); run.expect(p.NEW_TASK_HINT, timeout=60)
        dev.hide_keyboard()
        run.record("new task open", top().endswith("AcpSessionActivity") or top().endswith("AcpNewActivity"), top())
        # The message box can raise the keyboard again once the session is ready, after the hide above; Android's first Back then closes
        # the keyboard and only the second leaves the screen (seen 1 of 5 on API 31, mInputShown=true before that Back; 22 November 2026).
        # The row tests the screen's Back, so the keyboard is closed right before it, once the screen has settled.
        for _ in range(3):
            time.sleep(1)
            dev.hide_keyboard()
        run.record("no keyboard before Back", "mInputShown=true" not in sh("dumpsys input_method | grep mInputShown"))
        back_now(); run.expect(w["NEW_TASK"])  # New task's own Back: home
        run.record("new task -> home", top().endswith("PhoneActivity"), top())
        make_task(run)
        work = sorted(Path(host.server.dir).glob("acp/sessions/*/work"))
        run.record("the host made the session's folder", len(work) == 1, str(work))
        (work[0] / "notes.txt").write_text("seeded by back_walk.py: the file Back leaves\n")  # so the open-file step always has a file
        run.tap(p.OPTIONS)
        if run.seen("Files"):
            run.tap("Files"); time.sleep(4)
            run.record("files open", top().endswith("AcpFilesActivity"), top())
            seeded = run.expect("notes.txt")
            dev.tap_at(*seeded["center"]); time.sleep(2.5)
            run.expect("Copy text")  # since #177 a text file opens in its own screen (AcpTextActivity) on the app backend, not inside the list
            run.record("an open file is its own screen", top().endswith("AcpTextActivity"), top())
            back_now(); run.absent("Copy text")
            run.record("an open file -> the list", top().endswith("AcpFilesActivity"), top())
            run.expect("notes.txt")
            back_now()
            run.record("files -> session", top().endswith("AcpSessionActivity"), top())
        else:
            run.record("Files entry in Options", False, "missing")
        back_now()
        run.record("session -> home (the screen before)", top().endswith("PhoneActivity"), top())
    finally:
        host.close()


ROWS = [row_first_run, row_host_pair_first_run, row_phone_pairing, row_scan, row_home, row_device_tab, row_sign_in_list, row_guide_and_running,
        row_signed_in, row_settings_licences, row_away, row_task, row_host_dashboard_settings_pair, row_home_search, row_board_search, row_acp]


def check_target():
    """Only a throwaway emulator: an `emulator-` serial whose AVD is named pba-* (lab/pba_avd.py makes them). Never the tablet or the owner's AVD."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import pba_avd
    name = pba_avd.avd_name(SERIAL) if SERIAL.startswith("emulator-") else None
    if not (name and pba_avd.NAME.match(name)):
        sys.exit(f"back_walk: {SERIAL} is not a pba-* emulator (AVD {name!r}); run it under lab/pba_avd.py")


def main():
    check_target()
    for attempt in range(5):
        subprocess.run(["adb", "wait-for-device"], timeout=300)
        time.sleep(10)
        done = subprocess.run(["adb", "install", "-r", "-g", APK], capture_output=True, text=True)
        print(done.stdout[-300:], done.stderr[-300:], flush=True)
        if "Success" in done.stdout:
            break
    else:
        sys.exit("back_walk: the APK did not install; no row was walked")
    sh("cmd overlay enable-exclusive --category com.android.internal.systemui.navbar.gestural")
    time.sleep(5)
    subprocess.run(["adb", "wait-for-device"], timeout=300)
    sdk = sh("getprop ro.build.version.sdk").strip()
    nav = sh("settings get secure navigation_mode").strip()
    sh("settings put global window_animation_scale 1; settings put global transition_animation_scale 1")
    results = []
    only = os.environ.get("ROWS")
    for how in ("key", "swipe"):
        MODE["how"] = how
        for row in ROWS:
            if only and row.__name__ not in only.split(","):
                continue
            run = p.Run(dev, w)
            try:
                row(run); status = "PASS"
            except p.Check as failed:
                status = "FAIL " + str(failed) + " :: " + (run.checks[-1].get("detail", "") if run.checks else "")
            except Exception as error:  # noqa: BLE001
                status = "ERROR " + repr(error)[:300]
            if status != "PASS":
                shot(f"fail-{sdk}-{how}-{row.__name__}")
            line = {"sdk": sdk, "nav": nav, "how": how, "row": row.__name__, "status": status, "notes": run.notes}
            print(json.dumps(line), flush=True)
            results.append(line)
    if int(sdk) >= 33 and not only:  # the peeks: an in-app step (host setup step 2 -> step 1) and a root (phone home -> launcher)
        dev.launch("FirstRunActivity", fresh=True)
        run = p.Run(dev, w)
        run.tap(w["ROLE_DEVICE"]); run.tap(w["CONTINUE"]); run.tap(w["CONTINUE"]); run.expect("Step 2 of 4")
        peek("peek-in-app-step2-to-step1")
        p.phone(run); run.expect(w["NEW_TASK"]); time.sleep(3)
        peek("peek-root-home-to-launcher")
        p.phone(run); device_tab(run); run.tap(w["SIGN_INS_TITLE"]); run.expect(w["SIGN_IN_LIST_TITLE"])
        peek("peek-in-app-signins-to-home")
        p.phone(run); device_tab(run); on_device_tab(run)
        peek("peek-in-app-device-tab-to-tasks")
        p.phone(run); run.tap(w["SETTINGS"]); run.expect(w["ABOUT_TITLE"]); time.sleep(2)
        peek("peek-cross-activity-settings-to-home")
    dev.launch("FirstRunActivity", fresh=True)
    (OUT / f"results-{sdk}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in results))
    return 0 if all(r["status"] == "PASS" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
