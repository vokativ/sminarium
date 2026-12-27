#!/usr/bin/env python3
"""End-to-end pairing run: a throwaway pba- emulator is the phone, the tablet is the host. Every tablet call is made under the tablet lock.

  python3 lab/e2e/run.py run --apk <auth-lab.apk> [--port 5620] [--dry-run]    one run; waits in the tablet queue if the tablet is busy
  scripts/tablet python3 lab/e2e/run.py recover [--run-dir DIR]               after a run that died: tablet to its dashboard, this run's pairing
                                                                              revoked, its emulator stopped and AVD deleted
  python3 lab/e2e/run.py status                                               the tablet lock, the pba- AVDs, the last run's notes

`run` execs `scripts/install-and-test` (it takes the tablet lock itself, installs the APK on the tablet, checks the hash) around two processes:
  supervise   holds the run from first tablet call to last: preflight (tablet awake, host dashboard in front, the host's paired phones read
              and kept), then `lab/pba_avd.py run` (makes the AVD, boots it headless, deletes it on every exit path) with `steps` inside it,
              then, whatever happened to `steps`, the tablet cleanup. SIGINT, SIGTERM and SIGHUP go on to pba_avd.py and do not end supervise,
              so the cleanup always runs, with no clock but the adb timeouts; pba_avd.py's 5 s before SIGKILL apply to `steps` only.
  steps       the phone side, inside pba_avd.py: install on the emulator, role answered, code box opened, the short code and the address read
              from the tablet's Pair screen and typed into the phone (an emulator cannot find the tablet by mDNS); the host's one new phone recorded by its pairing id the moment the host stores it; Connected.
The host is read from its own pairing store file (run-as, the lab app is debuggable): ids, names, in pairing order, as the dashboard shows
them. The run's phone is revoked by id through the lab app's adb-only `phonelink unpair <id>` command, the store call behind the dashboard's
Unpair, and the file is read again until the id is gone. The run's pairing id is the one emulator the host gained during this lock hold;
only that id is ever unpaired. Nothing else on the tablet is changed: no task, no sign-in, and never a sign-out (no call to
POST /v1/accounts/<agent>/logout; only the owner signs out, D74).

The pairing code (the short code under the QR) never goes in a command line, a file or a screenshot: it is read from the tablet's screen text into memory, typed into
the phone through adb's stdin, and no screenshot is taken while a pairing screen shows. The lock is checked on the kernel's flock, not on
the holder record: see lock_held_by_caller. Each run is a new folder, private-artifacts/e2e/<UTC time to the microsecond>-<random>/
(git-ignored), with notes.md, state.json (replaced atomically) and screenshots, and its own AVD, pba-e2e-<the same id>.
Unit tests: python3 -m unittest lab/tests/test_e2e_run.py
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from xml.etree import ElementTree

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "lab" / "android-auth-lab"))
sys.path.insert(0, str(REPO / "lab"))

TABLET_SERIAL = os.environ.get("TABLET_SERIAL", "TABLETSERIAL01")
LOCK = os.environ.get("TABLET_LOCK", "/tmp/phone-agent-tablet.lock")
LOCK_FD = 9  # scripts/tablet-lock.sh takes the lock with flock on this descriptor, in the wrapper process
PACKAGE = "com.vokativ.phoneagent.authlab"
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
EMULATOR_MODEL = re.compile(r"sdk_gphone\w*")  # Build.MODEL of the emulator images, the name the host lists the phone under
OFFER_SCHEME = "pba://"
SHORT_CODE = re.compile(r"[0-9](?: ?[0-9]){5,}")  # redaction: any run of 6 or more digits (single spaces allowed), so a live code shown, typed alone or typed next to other digits is withheld (section 3.1)
SHOWN_CODE = re.compile(r"[0-9]{3} [0-9]{3}")  # reading and judging the host's display only, with fullmatch: ShortCode.display, two groups of three
ADDRESS = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}:\d{1,5}\b")  # the address and pairing port the host shows under it (an emulator cannot discover the host by mDNS)
SECRET_SCREENS = (".PairActivity", ".ScanActivity")  # a live pairing code (QR, text, typed box) is on these
STORE = "no_backup/pairing/devices.json"  # the host's PairingStore file (PhoneGateway: noBackupFilesDir/pairing), replaced atomically by the app
PAIRING_ID = re.compile(r"[0-9a-f]{16}")  # PairingStore.idOf: the first 16 hex characters of the SHA-256 of the phone's key pin
RUNS = REPO / "private-artifacts" / "e2e"


class Refused(RuntimeError):
    """A tablet or phone command was not allowed (no lock, wrong serial, wrong emulator). Nothing was sent to the device."""


class StepFailed(RuntimeError):
    pass


import phone_client_test as P  # noqa: E402  (lab helpers: Device, parse_dump, find, texts)
import pba_avd  # noqa: E402  (the AVD rules: names, lifecycle lock, delete)


# ---------- pure logic (unit-tested in lab/tests/test_e2e_run.py) ----------

def pid_chain(pid, proc="/proc"):
    """The pid and all its parents (from /proc/<pid>/stat)."""
    chain = []
    while pid and pid > 1 and pid not in chain:
        chain.append(pid)
        try:
            stat = Path(proc, str(pid), "stat").read_text()
        except OSError:
            break
        pid = int(stat.rsplit(")", 1)[1].split()[1])  # field 4: ppid
    return chain


def holds_flock(fdinfo):
    """True when /proc/<pid>/fdinfo/<fd> shows an exclusive flock held through that open file description (the kernel lists a lock there
    only for the description that took it, not for other descriptors of the same file)."""
    return any(line.startswith("lock:") and "FLOCK" in line.split() and "WRITE" in line.split() for line in fdinfo.splitlines())


def lock_held_by_caller(lock=LOCK, environ=os.environ, proc="/proc"):
    """True when one of this process's parents holds the tablet lock now: TABLET_LOCK_HELD=1 (scripts/tablet and install-and-test export
    it), and a parent's fd 9 (where scripts/tablet-lock.sh takes the lock) is the lock file itself and holds its exclusive flock. The
    wrappers' holder record is text for people and is not read."""
    if environ.get("TABLET_LOCK_HELD") != "1":
        return False
    try:
        mine = os.stat(lock)
    except OSError:
        return False
    for pid in pid_chain(os.getppid(), proc):
        try:
            theirs = os.stat(f"{proc}/{pid}/fd/{LOCK_FD}")
            fdinfo = Path(proc, str(pid), "fdinfo", str(LOCK_FD)).read_text()
        except OSError:
            continue
        if (theirs.st_dev, theirs.st_ino) == (mine.st_dev, mine.st_ino) and holds_flock(fdinfo):
            return True
    return False


def check_serial(serial, tablet_serial, lock_ok):
    """The tablet serial is used only with the lock held; any other serial is the phone, which must be an emulator (`emulator-N`)."""
    if serial == tablet_serial:
        if not lock_ok:
            raise Refused(f"refusing to talk to the tablet {serial}: the tablet lock is not held by this process's caller")
        return "tablet"
    if re.fullmatch(r"emulator-\d+", serial or ""):
        return "phone"
    raise Refused(f"refusing serial {serial!r}: only the tablet ({tablet_serial}) and a pba emulator (emulator-N) are used here")


def resumed_component(dumpsys, package):
    """The resumed activity of `package` (".PairActivity"), read from `dumpsys activity activities`; None if another app is in front."""
    top = next((line for line in dumpsys.splitlines() if "topResumedActivity=" in line), "")
    if f"{package}/" not in top:
        return None
    return "." + re.match(r"\.?(\w+)", top.split(package + "/", 1)[1]).group(1)


def secret_screen(component, nodes):
    """True when a pairing code may be on screen: a pairing activity is resumed, or any text on the screen holds an offer."""
    return component in SECRET_SCREENS or any(OFFER_SCHEME in n["text"] + n["desc"] or SHORT_CODE.search(n["text"] + n["desc"]) for n in nodes)


def check_id(pid):
    """`pid` if it is a pairing id (16 lowercase hex characters), else StepFailed: an id is put in a tablet command line, never anything else."""
    if not isinstance(pid, str) or not PAIRING_ID.fullmatch(pid):
        raise StepFailed(f"not a pairing id: {pid!r}")
    return pid


class Phone(tuple):
    """A phone as the host's store lists it: the pair (id, name), with `paired_at` (epoch milliseconds, the host's clock) alongside."""

    def __new__(cls, pid, name, paired_at=0):
        phone = super().__new__(cls, (pid, name))
        phone.paired_at = paired_at
        return phone


def parse_store(text):
    """[Phone] of the host's PairingStore file, in pairing order; StepFailed for anything that is not that file."""
    try:
        phones = [Phone(p["id"], p["name"], int(p.get("paired_at") or 0)) for p in json.loads(text)["phones"]]
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise StepFailed(f"the host's pairing store could not be read ({type(error).__name__})") from None
    for pid, name in phones:
        check_id(pid)
        if not isinstance(name, str):
            raise StepFailed("the host's pairing store holds a phone without a name")
    return phones


_attempt_lock = threading.Lock()
_attempt_last_us = 0  # the microsecond of the id given last in this process


def attempt_id():
    """<UTC time to the microsecond>Z-<6 random hex>: sorted by name, attempts are in the order they started. Within one process no two ids get the
    same microsecond (a call in the microsecond of the last one, or after the clock stepped back, takes the next one): the random part only
    tells apart attempts of different processes, so it never decides an order."""
    global _attempt_last_us
    with _attempt_lock:
        _attempt_last_us = max(time.time_ns() // 1000, _attempt_last_us + 1)
        seconds, micros = divmod(_attempt_last_us, 1_000_000)
    return time.strftime("%Y%m%dT%H%M%S", time.gmtime(seconds)) + f"{micros:06d}Z-" + secrets.token_hex(3)


def new_pairing(before, phones):
    """The id of the one phone the host gained since `before` (ids), None if it gained none. Only an emulator's name counts; any other
    change (two new phones, a new phone with another name) is not this run's to touch: StepFailed."""
    new = [(pid, name) for pid, name in phones if pid not in before]
    if not new:
        return None
    if len(new) == 1 and EMULATOR_MODEL.fullmatch(new[0][1]):
        return new[0][0]
    raise StepFailed(f"the host gained {len(new)} phone(s) during this run, not one emulator; nothing was unpaired")


def utc(epoch_seconds):
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(epoch_seconds))


def unrecorded_pairing(before, phones, submitted_at=None):
    """What `recover` says about a run that submitted a code but recorded no id (it was SIGKILLed in the second between the host storing the
    pairing and the run saving its id; a known limit: the phone's key is in its Android Keystore and the app does not report it). It never
    unpairs then: another session may have paired since. It lists every phone gained since preflight that looks like a pba emulator, with
    the time the host paired it and the time the run submitted its code, and the one command that unpairs it by hand; None if there is none."""
    suspects = [phone for phone in phones if phone[0] not in before and EMULATOR_MODEL.fullmatch(phone[1])]
    if not suspects:
        return None  # no emulator paired since preflight: nothing of this run's is left on the host
    lines = [f"  {pid} ({name}, paired {utc(getattr(phone, 'paired_at', 0) / 1000)}): scripts/tablet adb shell am start -W -f 0x10008000 -n "
             f"{PACKAGE}/.AuthLabActivity --es action phonelink --es phonelink unpair --es phonelink_id {pid}" for phone in suspects for pid, name in [phone]]
    when = (f" The tablet's clock read {utc(submitted_at)} just before the run typed the code's last digit (the same clock as the pairing times below)."
            if submitted_at else " The run recorded no tablet time for its submission, so the times below cannot be compared with it.")
    return ("the run submitted a code but recorded no pairing id, so its pairing cannot be told from another session's; nothing was unpaired."
            f"{when} Emulator pairings made since its preflight follow (pairing times on the tablet's clock). Unpair one by hand only once you "
            "have identified it as the run's (no other session pairing then); then run recover again:\n" + "\n".join(lines))


# ---------- device access (every tablet call goes through the guard) ----------

class GuardedDevice(P.Device):
    def __init__(self, serial, role, lock_ok=None):
        super().__init__(serial, PACKAGE)
        self.role, self.lock_ok = role, lock_ok

    def guard(self):
        kind = check_serial(self.serial, TABLET_SERIAL, lock_held_by_caller() if self.lock_ok is None else self.lock_ok)
        if kind != self.role:
            raise Refused(f"{self.serial} is a {kind}, not a {self.role}")

    def adb(self, *args, timeout=60):
        self.guard()
        return super().adb(*args, timeout=timeout)

    def type_secret(self, text):
        """Types `text` into the focused field. It travels over adb's stdin to the emulator's shell, so it is in no host command line (`ps`
        shows every local user the arguments) and in no file."""
        self.guard()
        done = subprocess.run(["adb", "-s", self.serial, "shell", 'IFS= read -r t; input text "$t"'], input=text + "\n", text=True,
                              capture_output=True, timeout=120)
        if done.returncode != 0:
            raise StepFailed(f"typing into {self.serial} failed (exit {done.returncode})")  # the output is not shown: it could echo the text

    def screencap(self, path):
        self.guard()
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as out:
            subprocess.run(["adb", "-s", self.serial, "exec-out", "screencap", "-p"], stdout=out, timeout=60, check=True, stdin=subprocess.DEVNULL)


class Run:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.folder, 0o700)
        self.state_path = self.folder / "state.json"
        self.state = {}
        self.load()
        self.tablet = GuardedDevice(TABLET_SERIAL, "tablet")
        self.phone = None

    def load(self):
        """state.json as it is on disk now (`steps` and `supervise` take turns writing it; neither runs while the other does)."""
        self.state = json.loads(self.state_path.read_text()) if self.state_path.exists() else {}
        return self.state

    def save(self):
        """Replaces state.json atomically (a complete temporary file, then rename): a kill mid-write leaves the last whole checkpoint."""
        temporary = self.folder / ".state.json.tmp"
        temporary.write_text(json.dumps(self.state, indent=1))
        os.replace(temporary, self.state_path)

    def note(self, text):
        line = f"{time.strftime('%H:%M:%S', time.gmtime())} {text}"
        print(line, flush=True)
        with open(self.folder / "notes.md", "a", encoding="utf-8") as out:
            out.write(line + "\n")

    def shot(self, dev, name):
        """A screenshot into the run folder (0600), never while a pairing screen shows."""
        if secret_screen(resumed(dev), dev.dump()):
            self.note(f"screenshot {name}: not taken, a pairing screen is showing")
            return
        dev.screencap(self.folder / name)


def resumed(dev):
    return resumed_component(dev.shell("dumpsys activity activities", timeout=30), PACKAGE)


def wait_for(dev, text, seconds):
    for _ in range(seconds // 2 + 1):
        node = P.find(dev.dump(), text)
        if node:
            return node
        time.sleep(2)
    return None


def tap(dev, text, required=True, scroll=False):
    """Taps the node showing `text`. With `scroll` it must be a clickable one, and the screen is swiped up to three times (a viewport-
    relative swipe, Device.swipe) to bring it into view: a long phone list pushes the dashboard's buttons down."""
    for _ in range(4 if scroll else 1):
        nodes = dev.dump()
        node = P.find(nodes, text)
        if node and (node["clickable"] or not scroll):
            dev.tap_at(*node["center"])
            time.sleep(1.5)
            return node
        if scroll:
            dev.swipe(True)
            time.sleep(1)
    if required:
        seen = P.texts([n for n in nodes if OFFER_SCHEME not in n["text"] + n["desc"] and not SHORT_CODE.search(n["text"] + n["desc"])], 14)  # never a pairing code, whole or in part
        raise StepFailed(f"no {text!r} on {dev.serial}; screen: {seen}")
    return None


def launch(dev, component, tries=3):
    """A clean start of `component`, read back as the resumed activity. Android restarts the app's last task about 100 ms after
    `adb install -r` (logcat: START from com.android.systemui); if that lands after our start, the wrong screen is in front: start again."""
    for _ in range(tries):
        out = dev.shell(f"am start -W -f 0x10008000 -n {PACKAGE}/.{component}", timeout=60)
        if "Error" in out or "Exception" in out:
            raise StepFailed("am start failed: " + out.strip()[:200])
        time.sleep(1.5)
        if resumed(dev) == "." + component:
            return
    raise StepFailed(f"{component} did not stay in front after {tries} starts")


def to_dashboard(t):
    """Brings the host dashboard (HostActivity) to the front, the screen woken first: Back out of any screen of the app above it (a pairing
    screen closes its offer when it is left), or start HostActivity when another app is in front."""
    t.shell("input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard")
    for _ in range(8):
        where = resumed(t)
        if where == ".HostActivity":
            return
        if where is None:
            t.shell(f"am start -n {PACKAGE}/.HostActivity", timeout=60)
        else:
            t.shell("input keyevent KEYCODE_BACK")
        time.sleep(1.5)
    raise StepFailed("the tablet did not reach the host dashboard")


def host_phones(t):
    """The host's paired phones, [(id, name)] in pairing order, read from the app's own store file (run-as; the lab app is debuggable). The
    file is the app's, replaced atomically on every pair and unpair; no other app can write it, and no reply has to be matched to a request."""
    code, out = t.adb("shell", f"run-as {PACKAGE} cat {STORE}", timeout=30)
    if code != 0:
        if "No such file" in out:
            return []  # no phone has ever paired with this install
        raise StepFailed(f"run-as could not read the host's pairing store (exit {code})")
    return parse_store(out)


def host_unpair(t, pid):
    """Unpairs the phone `pid` through the lab app's adb-only `phonelink unpair <id>` command (AuthLabActivity, DUMP permission; the store
    call behind the dashboard's Unpair, which also closes that phone's connections), then reads the store file until the id is gone.
    The activity starts in a new, cleared task (`-f 0x10008000`): without it, when an AuthLabActivity is already in the app's task, Android delivers
    the intent to that instance ("intent has been delivered to currently running top-most instance", result code 3) and nothing is unpaired
    (seen 24 November 2026, 16:21, by lab/e2e/screenoff_reach.py)."""
    t.shell(f"am start -W -f 0x10008000 -n {PACKAGE}/.AuthLabActivity --es action phonelink --es phonelink unpair --es phonelink_id "
            f"{shlex.quote(check_id(pid))}", timeout=60)
    for _ in range(15):
        time.sleep(2)
        phones = host_phones(t)
        if pid not in [p for p, _ in phones]:
            return phones
    raise StepFailed(f"the host still holds the run's pairing {pid} 30 s after the unpair")


def edit_box(dev, index=0):
    """Centre of the index-th EditText on the phone's screen, None if there is none (parse_dump drops the class, so the dump is read again here)."""
    xml = dev.adb("exec-out", "uiautomator", "dump", "/dev/tty", timeout=30)[1]
    try:
        root = ElementTree.fromstring(xml[xml.find("<hierarchy"):xml.rfind("</hierarchy>") + 12])
    except ElementTree.ParseError:
        return None
    boxes = [n for n in root.iter("node") if n.get("class", "").endswith("EditText")]
    if index >= len(boxes):
        return None
    left, top, right, bottom = map(int, re.findall(r"\d+", boxes[index].get("bounds")))
    return (left + right) // 2, (top + bottom) // 2


def code_box(dev):
    """Centre of the scanner's six boxes (the field whose description starts "6-digit code"), None if it is not on the screen. Never the first EditText:
    with the address field open and focused that one may be the only editor in view, and the live code would be typed into it."""
    node = next((n for n in dev.dump() if n["desc"].startswith("6-digit code")), None)
    return node["center"] if node else None


# ---------- the phone side (inside pba_avd.py) ----------

def bind_phone(serial, avd):
    """The phone is the emulator pba_avd.py started for this run: the serial it exported, answering to this run's AVD name."""
    if os.environ.get("ANDROID_SERIAL") != serial:
        raise Refused(f"ANDROID_SERIAL is {os.environ.get('ANDROID_SERIAL')!r}, not {serial}: not the emulator pba_avd.py started for this run")
    reported = pba_avd.avd_name(serial)
    if reported != avd:
        raise Refused(f"{serial} reports the AVD {reported!r}, not {avd}")


def phone_up(run, apk):
    ph = run.phone
    model = ph.shell("getprop ro.product.model").strip()
    if not EMULATOR_MODEL.fullmatch(model):
        raise StepFailed(f"{ph.serial} reports the model {model!r}: not an emulator image")
    code, out = ph.adb("install", "-r", str(apk), timeout=900)
    if code != 0 or "Success" not in out:
        raise StepFailed(f"install on {ph.serial} failed: {out.strip()[-200:]}")
    time.sleep(10)  # the restart of the last task after an install (see launch)
    enable_request_log(ph)
    launch(ph, "FirstRunActivity")
    tap(ph, "This is the phone I carry")
    run.note(f"phone-up: APK on {ph.serial} ({model}), role answered")


def enable_request_log(ph):
    """Switches on the app's own per-request line (PhoneLink.Debug, tag PbaDebug), the proof that the phone completed a reply on the main port
    (main_port_answered), and reads the property back: a write the emulator refused stops the run here, before any code is opened (second
    critical fix check of #162). A debug.* system property on this run's throwaway emulator, which pba_avd.py deletes after the run."""
    ph.shell("setprop debug.pba.debuglog 1")
    value = ph.shell("getprop debug.pba.debuglog").strip()
    if value != "1":
        raise StepFailed(f"{ph.serial} did not take debug.pba.debuglog=1 (it reads {value!r}): the run could not prove a main-port reply")


def open_paste_box(ph):
    """Gets the phone to the scanner's code boxes from wherever it is. A refused short code leaves the scanner open (the keyboard is down, Try again
    is shown): Back is pressed until no field is left (at most three times; review of #162), and the step fails if the scanner is still there. Then
    the front door again: the button that scans or types the code, and Not now to the camera question, which comes back until Android's own
    question has been asked. Returns the centre of the code field (the six boxes)."""
    for _ in range(3):
        if not edit_box(ph):
            break
        ph.shell("input keyevent KEYCODE_BACK")
        time.sleep(1.5)
    else:
        if edit_box(ph):
            raise StepFailed("the phone's scanner did not close")
    tap(ph, "Scan the code or type the 6-digit code")
    tap(ph, "Not now", required=False)
    for _ in range(5):
        box = code_box(ph)
        if box:
            return box
        time.sleep(1.5)
    raise StepFailed("no code box on the phone")


def read_offer(t, stale=None):
    """The short code and the address the tablet shows under the QR: (code, "ip:port"). First time: Pair a phone from the dashboard. A retry (`stale` is the
    code that failed): Get a new code on the pairing screen that is still open. The code is made off the UI thread, so poll. Both are read from the tablet's
    screen text into memory only."""
    if stale:
        tap(t, "Get a new code")
    else:
        to_dashboard(t)  # the screen may have slept while the phone was being set up
        tap(t, "Pair a phone", scroll=True)
    for _ in range(27):  # about 40 s
        nodes = t.dump()
        code = next((n["text"] for n in nodes if SHOWN_CODE.fullmatch(n["text"]) and n["text"] != stale), None)
        address = next((m.group(0) for n in nodes for m in [ADDRESS.search(n["text"] + " " + n["desc"])] if m), None)
        if code and address:
            return code, address
        time.sleep(1.5)
    raise StepFailed("no short code and address on the tablet")


# A completed answer on the main port, from the phone's own log: PhoneLink.Debug writes "link <METHOD> <route> -> <status> ..." once the whole
# reply has been read, pinned to the paired device's key ("no answer" when it was not). The pairing routes are the pairing port's, not proof.
MAIN_PORT_ANSWER = re.compile(r"link (?:GET|POST) (?!/gw/v1/pair)/\S* -> 2\d\d ")


def main_port_answered(ph, seconds=60):
    """True once the phone has read a whole 2xx reply from a main-port route of the paired device (critical round of #162 and its fix check:
    the phone shows Connected straight after pairing, and a host log line only proves a handshake). One monotonic deadline; each read of the
    log is capped by what is left of it, so a wedged shell cannot hold the tablet lock for longer."""
    deadline = time.monotonic() + seconds
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        if MAIN_PORT_ANSWER.search(ph.shell("logcat -d -s PbaDebug:I", timeout=max(1, min(15, int(left))))):
            return True
        time.sleep(min(2, max(0, deadline - time.monotonic())))


def await_pairing(run, ph, t, seconds=30):
    """After a code was submitted: reads the host's store about once a second, and the moment the host holds the one new emulator, records
    its id before anything else. The id only exists once the host has stored the pairing (the phone's key is in its Android Keystore and the
    app does not report it), so this second or so is the only time a SIGKILL of the run leaves `recover` without the id. Then the phone must
    show Connected and must have read a whole reply on the main port. None if the host stored nothing (a refused or expired code)."""
    for _ in range(seconds):
        pid = new_pairing(run.state["phones_before"], host_phones(t))
        if pid:
            run.state["pairing_id"] = pid
            run.save()
            if not wait_for(ph, "Connected", 30):
                raise StepFailed(f"the host stored the phone's pairing {pid}, but the phone does not show Connected")
            if not main_port_answered(ph):
                raise StepFailed(f"the phone shows Connected, but it never read a whole reply from the host's main port (pairing {pid})")
            return pid
        time.sleep(1)
    return None


def pair(run, avd):
    ph, t = run.phone, run.tablet
    stale = None
    for attempt in (1, 2):
        box = open_paste_box(ph)
        code, address = read_offer(t, stale)
        bind_phone(ph.serial, avd)  # the code goes to this run's emulator or nowhere
        run.state.update(submitted=True)  # from here the host may hold a pairing of this run's: the cleanup looks for it
        run.save()
        stale = code  # in memory only: a retry must not take the same code again
        tap(ph, "Type the address")  # an emulator is behind a NAT of its own: it cannot find the tablet by mDNS, so it is told where the tablet is
        address_box = edit_box(ph, 1)
        if not address_box:
            raise StepFailed("no address field on the phone")
        ph.tap_at(*address_box)
        time.sleep(1)
        ph.type_secret(address)
        time.sleep(1)
        box = code_box(ph)  # the page moved for the keyboard: the six boxes are found again, by description; the typed address field is never mistaken for them
        if not box:
            raise StepFailed("the six boxes are not on the phone's screen: the code is not typed")
        run.state["submitted_at_tablet"] = int(t.shell("date +%s", timeout=15).strip() or 0)  # the host's clock, as its paired_at is
        run.save()
        ph.tap_at(*box)
        time.sleep(1)
        ph.type_secret(code.replace(" ", ""))  # the field ignores the space; adb's `input text` would need %s for it. The sixth digit sends the code: no button
        pid = await_pairing(run, ph, t)
        if pid:
            break
        run.note("pair: the host stored no pairing for this code; one more code")
    else:
        raise StepFailed("the host stored no pairing after two codes")
    to_dashboard(t)  # leaves the pairing screen: its offer is closed
    run.note(f"pair: the host stored the phone's pairing {pid}; the phone shows Connected")
    run.shot(ph, "03-phone-connected.png")


def cmd_steps(args):
    require_lock("steps")
    serial = f"emulator-{args.port}"
    bind_phone(serial, args.avd)
    run = Run(args.run_dir)
    if run.state.get("avd") != args.avd or run.state.get("phones_before") is None:
        raise SystemExit("steps: this run folder has no preflight of this run; start the run with `lab/e2e/run.py run`")
    run.phone = GuardedDevice(serial, "phone")
    try:
        phone_up(run, args.apk)
        pair(run, args.avd)
    except Exception as error:  # noqa: BLE001 - reported; supervise's cleanup follows and the exit status says it failed
        run.note(f"FAILED: {type(error).__name__}: {error}")
        return 1
    return 0


# ---------- the tablet side (supervise, recover) ----------

def revoke_run_pairing(run, same_hold):
    """Unpairs this run's pairing by its id and reads the host's store again: the id must be gone. The id is the one `steps` recorded; if `steps`
    died after submitting a code and before recording it, the cleanup in the same lock hold (`same_hold`) takes the one emulator the host
    gained since preflight: only this run's code was open during the hold. `recover` comes in a later hold, when another session may have
    paired since: there an unrecorded id is refused, never guessed. `cleaned` is written only once the store no longer holds the run's id
    and HostActivity is back in front (the unpair command shows AuthLabActivity); on a failure the dashboard is still tried."""
    t = run.tablet
    to_dashboard(t)  # a pairing screen left open closes its offer first: no pairing can complete after the read below
    try:
        state = run.load()
        if state.get("cleaned") or not state.get("submitted"):
            run.note("cleanup: nothing to revoke (no code was submitted, or the run is cleaned up already)")
        else:
            phones = host_phones(t)
            pid = state.get("pairing_id")
            if pid is None and not same_hold:
                message = unrecorded_pairing(state["phones_before"], phones, state.get("submitted_at_tablet"))
                if message:
                    raise StepFailed(message)
            elif pid is None:
                pid = new_pairing(state["phones_before"], phones)
            else:
                pid = check_id(pid)
            if pid is None or pid not in [p for p, _ in phones]:
                run.note("cleanup: the host holds no pairing of this run")
            else:
                left = host_unpair(t, pid)
                run.note(f"cleanup: unpaired the run's pairing {pid}; the host's store holds {len(left)} phone(s), none of them this run's")
    except BaseException:
        try:
            to_dashboard(t)
        except Exception as error:  # noqa: BLE001 - the first failure is the one reported
            run.note(f"cleanup: the dashboard was not brought back either: {error}")
        raise
    to_dashboard(t)  # a failure here leaves the run not cleaned: recover tries again
    state["cleaned"] = True
    run.save()


def avd_home_of(state):
    """The AVD home the run's AVD was made in (recorded by `supervise`; a later shell may have another ANDROID_AVD_HOME)."""
    return Path(state["avd_home"]) if state.get("avd_home") else pba_avd.avd_home()


def avd_gone(name, home):
    return not (home / f"{name}.ini").exists() and not (home / f"{name}.avd").exists()


def remove_avd(run, name):
    """Stops an emulator still running this run's AVD and deletes the AVD, holding pba_avd's lifecycle lock for it all the way: a live
    `pba_avd.py run` holds that lock, so its emulator is never stopped from here, and only an emulator that reports exactly `name` is."""
    pba_avd.check_name(name)
    home = avd_home_of(run.state)
    if not home.is_dir():
        run.note(f"recover: no AVD directory {home}; nothing to delete")
    else:
        lock = pba_avd.acquire_lock(name, home)
        try:
            devices = subprocess.run(["adb", "devices"], capture_output=True, text=True, timeout=30, check=False, stdin=subprocess.DEVNULL).stdout
            for serial in re.findall(r"^(emulator-\d+)\s", devices, re.M):
                if pba_avd.avd_name(serial) == name:
                    subprocess.run(["adb", "-s", serial, "emu", "kill"], timeout=30, check=False, stdin=subprocess.DEVNULL)
            for _ in range(30):
                if not pba_avd.running_emulators(name):
                    break
                time.sleep(1)
            freed = pba_avd.delete(name, home)
        finally:
            pba_avd.release_lock(lock, name, home)
        run.note(f"recover: AVD {name} " + ("was already gone" if freed == 0 else "deleted"))


def wait_forwarding(child, stopped=()):
    """Waits for `child`. SIGINT, SIGTERM and SIGHUP to this process go on to it (pba_avd.py cleans up its emulator on them) and do not end
    this wait; afterwards they stay ignored, so the tablet cleanup that follows cannot be cut short by an impatient second signal. A signal
    in `stopped` (one that came before the child started) is passed on at once."""
    def forward(number, frame):
        try:
            child.send_signal(number)
        except ProcessLookupError:
            pass
    for number in SIGNALS:
        signal.signal(number, forward)
    if stopped:
        forward(stopped[0], None)
    try:
        return child.wait()
    finally:
        for number in SIGNALS:
            signal.signal(number, signal.SIG_IGN)


def cmd_supervise(args):
    require_lock("supervise")
    pba_avd.check_name(args.avd)
    stopped = []  # a signal during preflight: noted, and no emulator is made
    for number in SIGNALS:
        signal.signal(number, lambda number, frame: stopped.append(number))
    run = Run(args.run_dir)
    if run.state:
        raise SystemExit(f"supervise: {run.folder} holds an earlier attempt; every run gets a new folder from `lab/e2e/run.py run`")
    run.state = {"avd": args.avd, "avd_home": str(pba_avd.avd_home()), "port": args.port, "phones_before": None}
    run.save()
    status = 1
    try:
        t = run.tablet
        if t.adb("get-state", timeout=20)[1].strip() != "device":
            raise StepFailed("the tablet is not in the device state")
        to_dashboard(t)
        run.state["phones_before"] = [pid for pid, _ in host_phones(t)]
        run.save()
        to_dashboard(t)
        run.note(f"preflight: tablet awake, host dashboard in front, {len(run.state['phones_before'])} phone(s) paired (left as they are)")
        run.shot(t, "00-tablet-dashboard-before.png")
        if stopped:
            raise StepFailed(f"stopped by signal {stopped[0]} before the emulator was made")
        command = [sys.executable, str(REPO / "lab" / "pba_avd.py"), "run", "--name", args.avd, "--port", str(args.port), "--data-size", "22G",
                   "--", sys.executable, str(Path(__file__).resolve()), "steps", "--run-dir", str(run.folder), "--port", str(args.port),
                   "--avd", args.avd, "--apk", args.apk]
        status = wait_forwarding(subprocess.Popen(command, cwd=REPO, stdin=subprocess.DEVNULL), stopped)
        run.note(f"pba_avd.py run (the phone side): exit {status}")
    except Exception as error:  # noqa: BLE001 - reported; the cleanup below still runs
        run.note(f"FAILED: {type(error).__name__}: {error}")
    for number in SIGNALS:
        signal.signal(number, signal.SIG_IGN)
    try:
        revoke_run_pairing(run, same_hold=True)
        run.shot(run.tablet, "09-tablet-dashboard-after.png")
    except Exception as error:  # noqa: BLE001
        status = status or 1
        run.note(f"cleanup FAILED: {type(error).__name__}: {error}; run `scripts/tablet python3 lab/e2e/run.py recover --run-dir {run.folder}`")
    return status


def run_to_recover(runs=None):
    """The one run folder with something left: its tablet cleanup did not finish (no `cleaned` in its state), or its AVD is still on disk
    (a recover killed after the unpair, a failed delete). None when nothing is left. Several: SystemExit, name one with --run-dir (runs queue
    for the tablet, so the newest started is not always the one that died)."""
    pending = []
    for path in sorted((runs or RUNS).glob("*/state.json")):
        try:
            state = json.loads(path.read_text())
        except ValueError:
            state = {}
        if not state.get("cleaned") or (state.get("avd") and not avd_gone(state["avd"], avd_home_of(state))):
            pending.append(path.parent)
    if len(pending) > 1:
        raise SystemExit("recover: several runs have something left; name one with --run-dir:\n  " + "\n  ".join(map(str, pending)))
    return pending[0] if pending else None


def cmd_recover(args):
    require_lock("recover")
    folder = args.run_dir or run_to_recover()
    if folder is None:
        print("recover: every run folder is cleaned up; nothing to do (name one with --run-dir to check it again)")
        return 0
    run = Run(folder)
    run.note(f"recover: run folder {run.folder}")
    status = 0
    try:
        revoke_run_pairing(run, same_hold=False)
    except Exception as error:  # noqa: BLE001
        status = 1
        run.note(f"recover FAILED on the tablet: {type(error).__name__}: {error}")
    if run.state.get("avd"):
        try:
            remove_avd(run, run.state["avd"])
        except (pba_avd.Refused, OSError, subprocess.SubprocessError) as error:
            status = 1
            run.note(f"recover FAILED on the AVD {run.state['avd']}: {error}")
    return status


# ---------- entry points ----------

def require_lock(command):
    if not lock_held_by_caller():
        raise SystemExit(f"{command}: the tablet lock is not held by this process's caller; use `lab/e2e/run.py run` (recover: under scripts/tablet)")


def new_attempt(runs=None):
    """A new run folder, made here so that no other attempt can have it, and the AVD name of the same id (attempt_id)."""
    runs = runs or RUNS
    runs.mkdir(parents=True, exist_ok=True)
    while True:
        attempt = attempt_id()
        try:
            (runs / attempt).mkdir(mode=0o700)
        except FileExistsError:
            continue
        return runs / attempt, "pba-e2e-" + attempt.lower()


def cmd_run(args):
    """--apk is required and is the only APK used: the runner never picks one. Its sha256 is printed. On the tablet, install-and-test skips the
    install when the installed APK has the same sha256; INSTALL_FORCE is dropped so the runner never forces a reinstall."""
    apk = Path(args.apk).resolve()
    if not apk.is_file():
        raise SystemExit(f"no such APK: {apk}")
    digest = hashlib.sha256()
    with open(apk, "rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    if args.dry_run:  # nothing is made: the id shown is not reserved
        attempt = attempt_id()
        folder, avd = RUNS / attempt, "pba-e2e-" + attempt.lower()
    else:
        folder, avd = new_attempt()
    command = [str(REPO / "scripts" / "install-and-test"), "--apk", str(apk), "--package", PACKAGE, "--", sys.executable,
               str(Path(__file__).resolve()), "supervise", "--run-dir", str(folder), "--port", str(args.port), "--avd", avd, "--apk", str(apk)]
    print(f"APK {apk} sha256 {digest.hexdigest()} (the tablet keeps its copy when it has this sha256)", flush=True)
    if args.dry_run:
        print(" ".join(command))
        return 0
    print(f"run folder {folder}; scripts/install-and-test takes the tablet lock and waits in the queue if it is busy", flush=True)
    os.chdir(REPO)
    environ = {key: value for key, value in os.environ.items() if key != "INSTALL_FORCE"}
    environ["TABLET_WHY"] = os.environ.get("TABLET_WHY") or "e2e pairing run (lab/e2e/run.py)"
    # exec, not a child: a Python parent would SIGKILL install-and-test (the lock holder) 0.25 s after a Ctrl-C and free the tablet mid-cleanup
    os.execve(command[0], command, environ)


def cmd_status(args):
    print(subprocess.run([str(REPO / "scripts" / "tablet"), "--status"], cwd=REPO, capture_output=True, text=True, check=False).stdout.rstrip())
    subprocess.run([sys.executable, str(REPO / "lab" / "pba_avd.py"), "list"], cwd=REPO, check=False)
    runs = sorted(RUNS.glob("*/notes.md"))
    if runs:
        print(f"last run: {runs[-1].parent}")
        print("\n".join(runs[-1].read_text().splitlines()[-5:]))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    runner = sub.add_parser("run", help="one run, under the tablet lock")
    runner.add_argument("--apk", required=True, help="the auth-lab APK: installed on the tablet and on the phone emulator")
    runner.add_argument("--port", type=int, default=5620, help="the emulator's even console port")
    runner.add_argument("--dry-run", action="store_true", help="print the command, run nothing")
    runner.set_defaults(func=cmd_run)
    for name, func in (("supervise", cmd_supervise), ("steps", cmd_steps)):  # inside `run`; not by hand
        inner = sub.add_parser(name, help=argparse.SUPPRESS)
        inner.add_argument("--run-dir", required=True)
        inner.add_argument("--port", type=int, required=True)
        inner.add_argument("--avd", required=True)
        inner.add_argument("--apk", required=True)
        inner.set_defaults(func=func)
    recover = sub.add_parser("recover", help="after a run that died (run it under scripts/tablet)")
    recover.add_argument("--run-dir", help="the run folder to recover (default: the newest)")
    recover.set_defaults(func=cmd_recover)
    sub.add_parser("status", help="lock, AVDs, last run").set_defaults(func=cmd_status)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
