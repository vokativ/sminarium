#!/usr/bin/env python3
"""Automated usability screen-walk of the phone client (docs/OWNER_REVIEW.md, the screen-walk add-on): runs phone_client_test.py's own
scenarios and, at every checkpoint (each expect, tap, absent and button check), takes a screenshot, saves the screen's dump and appends a
row of numbers about that screen. It passes or fails the scenarios exactly as phone_client_test.py does; what it adds is the evidence a
reviewer reads. It does NOT judge clarity: the pre-score below is counting only. Judgment is a separate step, where the agent reads the
PNGs against the rubric in docs/OWNER_REVIEW.md.

    python3 lab/android-auth-lab/screen_walk.py --serial TABLETSERIAL01
    python3 lab/android-auth-lab/screen_walk.py roles home --serial emulator-5576 --out /tmp/walk-1 --output <new-file>.jsonl

--out is the walk directory (default private-artifacts/owner-review/<YYYY-MM-DD>-<device>-<n>/walk/, the first n whose walk/ does not exist
yet; --device names it, default `emulator` on an emulator serial, else `phone`). It must not already hold a walk (walk.jsonl is created new,
O_EXCL). --output is optional: a new JSON-lines file with one results row per scenario, the same rows phone_client_test.py writes
(plus steps and walk), for the usual ledger-style evidence. Nothing is appended to the results ledger: a walk is not a test.

Scenarios are those of phone_client_test.py (its default set, in its order; pair_loopback never by default and refused on a serial that is
not an emulator). They run against the app's scripted fake link and change nothing on the device; see that file's header. The role the first
screen stores is reset at the end.

Layout under the walk directory:

    walk.jsonl                         one row per checkpoint
    <scenario>/<NN>-<slug>.png         the screen at the checkpoint (screencap in the device shell, pulled; see docs/TESTING.md)
    <scenario>/<NN>-<slug>.dump.json   its nodes: text, desc, clickable, bounds [left, top, right, bottom]

NN counts the scenario's checkpoints from 01. The slug is the text the check looked for, lower-cased and cut to letters and digits, with
a prefix for checks that are not a plain expect (tap-, absent-, button-, no-button-, one-of-). A screen that shows a pairing offer
(pba://pair/…), the pairing QR itself (its content description, even when the text below it is scrolled out of the dump) or FirstRunActivity's
pairing step is never saved as a picture (a note in its row says so) and the offer is blanked in its dump.

A row: scenario, step, kind, screen (the top activity read from the device, else the activity the scenario last launched; null if neither),
seconds (since the scenario began), checks (the check as phone_client_test.py records it), png and dump (paths under the walk directory;
png is null when withheld (a pairing offer, or the installed build not shown to protect its pairing windows: shot_trust, needs PBA_SHOTS_APK) or when the capture failed, with capture_error or withheld saying why), prescore.

The pre-score, deterministic and from the dump alone:

  text_tokens                 word-like tokens in all visible text (the nodes' text; not content descriptions)
  clickables                  nodes the dump marks clickable
  smallest_target_dp          the shortest side, in dp, of the smallest clickable node (px * 160 / the device's density, from `wm density`,
                              read once); null if the density or any clickable is missing
  clickables_without_label    clickable nodes with no text and no content description and no labelled node inside them: the nearest the
                              dump gets to "clickable image without a contentDescription", because parse_dump does not keep the class
  jargon_hits, jargon_words   how often JARGON_GLOSS and JARGON_REWRITE words occur in the text (whole words, case-insensitive, plural allowed),
                              and which ones: a list of "<word>:<tier>" entries, one per distinct word, tier "gloss" or "rewrite"
  jargon_rewrite              how often the "rewrite" tier alone occurs (the words that need new wording, not a gloss)
  longest_text_words/_chars   the longest single text node
  primary_buttons             clickable nodes whose text is the text of a button the app draws filled (PRIMARY_WORDING, PRIMARY_ACP_WORDING)
  single_primary              true for exactly one; false for two or more; null for none, because a primary button the lists do not
                              know would look the same, so null means "not detectable", never "no primary button"
  density_dpi                 the density used

Exit code 0 when every scenario is PASS or UNSUPPORTED.
"""
import argparse
import ast
import datetime
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "android-lab-common"))
import phone_client_test as pct  # noqa: E402
import shot_trust  # noqa: E402

REPO = HERE.parent.parent
ACP_WORDING = HERE / "src" / "AcpWording.java"
PREFERENCES_WORDING = HERE / "src" / "PreferencesWording.java"  # the preferences' words (issue #125); their filled buttons are listed with the ACP ones
OWNER_REVIEW = REPO / "private-artifacts" / "owner-review"

# Heuristic flag lists of words a person who is not a developer may not know, not a standard and not a reading-level measure. A hit is a
# reason for a reviewer to look at the sentence, nothing more. The tiers come from the persona of docs/OWNER_REVIEW.md section 7 (a 25-50
# year old daily computer user: SaaS, Office, folders, a phone, never a terminal; 10 November 2026). Words that persona knows (account, sign in,
# device, code, QR code, Wi-Fi, notification, link, paste, VPN, app, password, browser) are tolerated and are in neither list.
# GLOSS: fine once the screen explains it in a plain sentence.
JARGON_GLOSS = ("agent", "pair", "paired", "session", "task", "board")
# REWRITE: not to be shown at all; the sentence needs new wording.
JARGON_REWRITE = ("host", "daemon", "terminal", "shell", "token", "localhost", "port", "SSH", "TLS", "API", "harness", "ACP", "tailnet",
                  "exit node")

# Names (in Wording.java and AcpWording.java) of the buttons the app draws filled with Ui.Kind.PRIMARY (grep of src/, 10 November 2026).
# The one filled button of a screen is pct's own convention; the dump does not show a button's style, so its words stand in for it.
PRIMARY_WORDING = ("CONTINUE", "GOT_IT_CONTINUE", "OPEN_PAGE", "USE_NOW", "START_AGAIN", "OPEN_APP_SETTINGS", "PAIR", "SCAN_OR_TYPE", "NEW_TASK", "SEND")
PRIMARY_AWAY_WORDING = ("GET_TAILSCALE", "TEST")  # the Away from home guide's filled buttons, in AwayWording.java
PRIMARY_ACP_WORDING = ("NEW_TASK", "SEND", "OPEN_SIGN_IN", "MENTION", "SEND_ANSWER", "LINK_OPEN", "PAD_ADD", "PAD_SAVE", "MODEL_APPLY", "MODEL_SAVE_RESTING")

OFFER_PREFIX = "pba://"
OFFER_WITHHELD = "[pairing offer withheld]"
# The short code under the QR (docs/PHONE_CLIENT.md section 3.1) is a live credential too: phone_client_test.SHORT_CODE, in any field.
SHORT_CODE = pct.SHORT_CODE
_WORDING = pct.load_all_wording()
# The QR is a view of its own with this content description: on a narrow screen it can be in view while the pba:// text below it is not.
QR_DESCRIPTION = _WORDING["QR_DESCRIPTION"]
# FirstRunActivity's pairing step (A4) is known by its title and its line; the steps before it by their titles.
PAIRING_STEP_TEXTS = frozenset(_WORDING[n] for n in ("HOST_PAIR_TITLE", "PAIR_ON_DEVICE"))
EARLIER_STEP_TEXTS = frozenset(_WORDING[n] for n in ("ROLE_TITLE", "ALWAYS_ON_TITLE", "SCREEN_LOCK_TITLE", "APP_TITLE"))
FIRST_RUN = "FirstRunActivity"
PAIR_SCREEN = "PairActivity"
SCAN_SCREEN = "ScanActivity"  # the six boxes (and the paste): a code typed into them is on the screen until it is used
TOKEN = re.compile(r"\w+")
# What Run.record is called with by the checks that look at a screen: (kind, the rest of the name).
CHECKS = (("shows a button ", "button"), ("shows no button ", "no-button"), ("shows one of ", "one-of"), ("does not show ", "absent"),
          ("taps ", "tap"), ("shows ", "expect"))


def acp_wording():
    """The words of AcpWording.java and PreferencesWording.java, one dict (the PAD_ names are unique to the second)."""
    return {**pct.load_wording(ACP_WORDING), **pct.load_wording(PREFERENCES_WORDING)}


def primary_texts(words, acp_words):
    """The texts of the app's filled buttons, from the two wording files."""
    away = pct.load_wording(pct.WORDING.with_name("AwayWording.java"))
    return frozenset([words[name] for name in PRIMARY_WORDING] + [acp_words[name] for name in PRIMARY_ACP_WORDING] + [away[name] for name in PRIMARY_AWAY_WORDING])


def scenario_names(requested, emulator):
    """The scenarios to walk: those named, else phone_client_test's default set. pair_loopback pairs the device with itself and must only
    run where that is harmless, so ValueError for it on anything but an emulator. ValueError for an unknown name."""
    names = list(requested) or [n for n in pct.DEFAULT if emulator or n not in pct.EMULATOR_ONLY]
    unknown = [n for n in names if n not in pct.SCENARIOS]
    if unknown:
        raise ValueError("unknown scenario: " + ", ".join(unknown))
    if not emulator and any(n in pct.EMULATOR_ONLY for n in requested):
        raise ValueError("the scan screen scenarios grant the camera and change the display: they are for emulators only")
    if "pair_loopback" in names and not emulator:
        raise ValueError("pair_loopback pairs the device with itself: it is for emulators only")
    return names


def default_walk_dir(date, device, root=OWNER_REVIEW):
    """<root>/<date>-<device>-<n>/walk for the first n whose walk directory does not exist yet (the review directory itself may)."""
    n = 1
    while (root / f"{date}-{device}-{n}" / "walk").exists():
        n += 1
    return root / f"{date}-{device}-{n}" / "walk"


# ---- the pre-score -------------------------------------------------------------------------------------------------------------------

def redact(nodes):
    """The nodes with every pairing offer blanked, in text and description: a QR's text and the short code are secrets that must not be saved
    or printed (review of #162). A box's value is blanked whatever it holds: a code typed or pasted in any format (spaces, hyphens, next to
    other digits) is not something a pattern can be trusted to catch (critical fix check of #162 at b908de0)."""
    def clean(value):
        return OFFER_WITHHELD if value.startswith(OFFER_PREFIX) else SHORT_CODE.sub(OFFER_WITHHELD, value)
    return [{**n, "text": OFFER_WITHHELD if n.get("editable") and n["text"] else clean(n["text"]), "desc": clean(n["desc"])} for n in nodes]


def has_offer(nodes):
    """True if the pairing QR view, a pairing offer's text or a short code is among the nodes."""
    return any(n["desc"] == QR_DESCRIPTION or n["text"].startswith(OFFER_PREFIX) or SHORT_CODE.search(n["text"] + " " + n["desc"]) for n in nodes)


def scrub(check):
    """A copy of a check with any pairing offer or short code in its detail (the first texts on screen when it failed) blanked."""
    if "detail" not in check:
        return dict(check)
    return {**check, "detail": SHORT_CODE.sub(OFFER_WITHHELD, re.sub(r"pba://.*?(?= \| |$)", OFFER_WITHHELD, check["detail"], flags=re.S))}


def _inside(inner, outer):
    return inner[0] >= outer[0] and inner[1] >= outer[1] and inner[2] <= outer[2] and inner[3] <= outer[3]


def prescore(nodes, density, primary):
    """The numbers of the module docstring for one screen. `density` is dpi or None; `primary` the texts of the filled buttons."""
    leaves = [n["text"] for n in nodes if n["text"].strip()]
    text = "\n".join(leaves)
    words = []
    hits = rewrite = 0
    for tier, vocabulary in (("gloss", JARGON_GLOSS), ("rewrite", JARGON_REWRITE)):
        for word in vocabulary:
            count = len(re.findall(rf"\b{re.escape(word)}s?\b", text, re.IGNORECASE))
            if count:
                words.append(f"{word}:{tier}")
                hits += count
                if tier == "rewrite":
                    rewrite += count
    clickable = [n for n in nodes if n["clickable"]]
    sides = [min(r - l, b - t) for l, t, r, b in (n["bounds"] for n in clickable) if r > l and b > t]
    unlabelled = [n for n in clickable if not n["text"] and not n["desc"]
                  and not any(m is not n and (m["text"] or m["desc"]) and _inside(m["bounds"], n["bounds"]) for m in nodes)]
    filled = [n for n in clickable if n["text"] in primary]
    return {
        "text_tokens": sum(len(TOKEN.findall(t)) for t in leaves),
        "clickables": len(clickable),
        "smallest_target_dp": round(min(sides) * 160 / density, 1) if density and sides else None,
        "clickables_without_label": len(unlabelled),
        "jargon_hits": hits,
        "jargon_words": words,
        "jargon_rewrite": rewrite,
        "longest_text_words": max((len(TOKEN.findall(t)) for t in leaves), default=0),
        "longest_text_chars": max((len(t) for t in leaves), default=0),
        "primary_buttons": len(filled),
        "single_primary": None if not filled else len(filled) == 1,
        "density_dpi": density,
    }


def slug(kind, text):
    """The file-name part for a checkpoint: the text looked for as lower-case letters and digits, with a kind prefix unless a plain expect."""
    base = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40].strip("-") or "screen"
    return base if kind == "expect" else f"{kind}-{base}"


def classify(name):
    """(kind, the text the check looked for) from a Run.record name, or None for a check that is not about a screen."""
    for prefix, kind in CHECKS:
        if name.startswith(prefix):
            rest = name[len(prefix):]
            try:
                value = ast.literal_eval(rest)
                rest = value if isinstance(value, str) else rest
            except (ValueError, SyntaxError):
                pass
            return kind, rest
    return None


# ---- the device ----------------------------------------------------------------------------------------------------------------------

class WalkDevice(pct.Device):
    """phone_client_test's Device with what a walk adds: screenshots, the density and the top activity."""

    def __init__(self, serial, package=pct.PACKAGE):
        super().__init__(serial, package)
        self._density = None

    def screenshot(self, dest):
        """True if the screen is now in the file `dest` (its directory must exist). Not `exec-out screencap`: on an emulator with two
        displays that prepends a text warning to the PNG (docs/TESTING.md); so a file on the device, pulled, then removed."""
        remote = f"/sdcard/screen_walk_{os.getpid()}.png"
        try:
            if self.adb("shell", "screencap", "-p", remote, timeout=30)[0] != 0:
                return False
            return self.adb("pull", remote, str(dest), timeout=60)[0] == 0 and Path(dest).is_file() and Path(dest).stat().st_size > 0
        finally:
            self.adb("shell", "rm", "-f", remote, timeout=15)

    def density(self):
        """The screen density in dpi (an override wins over the physical one), read once; None if `wm density` did not say."""
        if self._density is None:
            out = self.shell("wm density", timeout=15)
            found = re.search(r"Override density:\s*(\d+)", out) or re.search(r"Physical density:\s*(\d+)", out)
            self._density = int(found.group(1)) if found else 0
        return self._density or None

    def top_activity(self):
        """The resumed activity as `.Name` of this package or `package/Class` of another one; None if the device did not say."""
        out = self.shell("dumpsys activity activities | grep -m1 -E 'topResumedActivity|mResumedActivity'", timeout=15)
        found = re.search(r"([\w.]+)/(\.?[\w.$]+)", out)
        if not found:
            return None
        package, cls = found.groups()
        if package == self.package:
            return cls.lstrip(".")
        return f"{package}/{cls}"


# ---- the walk ------------------------------------------------------------------------------------------------------------------------

class WalkRun(pct.Run):
    """A Run that saves the screen at each of its screen checks. The checks and their outcome are untouched: a capture that fails is a note
    in the walk row, never a failed scenario."""

    def __init__(self, dev, words, wait, walk_dir, scenario, primary):
        super().__init__(dev, words, wait)
        self.walk_dir, self.scenario, self.primary = Path(walk_dir), scenario, primary
        self.folder = self.walk_dir / scenario
        self.folder.mkdir(parents=True, exist_ok=True)
        self.step, self.activity, self.tapping, self.pairing = 0, None, False, False
        self._trust = None  # shot_trust.trusted for this device, read once per scenario: it hashes the installed APK
        self.started = time.monotonic()
        real = dev.launch

        def launch(activity, **extras):
            self.activity, self.pairing = activity, False
            return real(activity, **extras)
        dev.launch = launch  # the scenario's known activity, for when the device does not say which one is on top

    def pairing_step(self, nodes, screen):
        """True while the Pair screen (PairActivity, the code's only place since note 34) is on top, or FirstRunActivity is on a step that still shows a code: known
        from the step's own texts once seen, and kept until a screen of an earlier step or another activity shows, so the QR is not photographed when its text and
        the title are scrolled out of the dump."""
        if (screen or "").endswith(PAIR_SCREEN):
            self.pairing = True
            return True
        if not (screen or "").endswith(FIRST_RUN):
            self.pairing = False
            return False
        shown = {n["text"] for n in nodes} | {n["desc"] for n in nodes}
        if shown & PAIRING_STEP_TEXTS:
            self.pairing = True
        elif shown & EARLIER_STEP_TEXTS:
            self.pairing = False
        return self.pairing

    def trust(self):
        """(True, "") only when shot_trust.trusted shows that the installed build sets FLAG_SECURE on its pairing windows (the check phone_client_test.shot makes too); else (False, why):
        no picture is saved then, whatever screen it would be."""
        if self._trust is None:
            self._trust = shot_trust.trusted(self.dev)
        return self._trust

    def close(self):
        self.dev.__dict__.pop("launch", None)

    def tap(self, text):
        self.tapping = True
        try:
            super().tap(text)
        finally:
            self.tapping = False

    def record(self, name, ok, detail=""):
        found = classify(name)
        if found:
            kind, subject = found
            if self.tapping and ok and kind == "expect":  # Run.tap renames this check right after; the row says what it will say
                kind, name = "tap", f"taps {name[len('shows '):]}"
            self.capture(kind, subject, {"check": name, "ok": bool(ok), **({"detail": detail} if detail else {})})
        super().record(name, ok, detail)

    def capture(self, kind, subject, check):
        self.step += 1
        stem = f"{self.step:02d}-{slug(kind, subject)}"
        row = {"scenario": self.scenario, "step": self.step, "kind": kind, "screen": None, "seconds": None, "checks": [scrub(check)],
               "png": None, "dump": None}
        try:
            nodes = redact(self.nodes)
            row["seconds"] = round(time.monotonic() - self.started, 1)
            read = self.dev.top_activity()
            row["screen"] = read or self.activity
            pairing = self.pairing_step(self.nodes, row["screen"])  # always evaluated: it keeps the step the screen is on
            if has_offer(self.nodes) or pairing:
                row["withheld"] = "a pairing offer is on this screen"
            elif getattr(self, "live_offer", False) or not self.nodes or not read or row["screen"].endswith(SCAN_SCREEN):
                # A pairing in progress (pair_with_host sets live_offer from the tap on Scan to "Paired with") and a screen whose
                # resumed activity could not be read are never saved: the last launched activity is no proof (review of #147).
                # Fail closed (review of #147, 22 November 2026): the scan screen's six boxes hold a typed code until it is sent (the sixth digit sends it),
                # and a screen whose dump or activity could not be read cannot be shown to be free of one.
                row["withheld"] = "the screen could not be checked for a pairing offer"
            elif not self.trust()[0]:
                row["withheld"] = "screenshot protection of the installed build is not established: " + self.trust()[1]
            elif self.dev.screenshot(self.folder / f"{stem}.png"):
                row["png"] = f"{self.scenario}/{stem}.png"
            else:
                row["capture_error"] = "the screenshot could not be taken or pulled"
            dump = self.folder / f"{stem}.dump.json"
            dump.write_text(json.dumps([{"text": n["text"], "desc": n["desc"], "clickable": n["clickable"], "bounds": list(n["bounds"])}
                                        for n in nodes], ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            row["dump"] = f"{self.scenario}/{stem}.dump.json"
            row["prescore"] = prescore(nodes, self.dev.density(), self.primary)
        except Exception as error:  # the walk's own trouble, kept in the row
            row["capture_error"] = f"{type(error).__name__}: {error}"
        with open(self.walk_dir / "walk.jsonl", "a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def walk_scenario(dev, words, primary, name, wait, walk_dir):
    """phone_client_test.run_scenario for a WalkRun: the same row, plus `steps` (checkpoints captured) and `walk` (the scenario's folder)."""
    run = WalkRun(dev, words, wait, walk_dir, name, primary)
    row = {"scenario": name, "time_utc": pct.utc()}
    started = time.monotonic()
    try:
        pct.SCENARIOS[name](run)
        row["result"] = "PASS"
    except pct.Check:
        row["result"] = "UNSUPPORTED" if pct._unsupported(run) else "FAIL"
    except Exception as error:  # the script itself failed
        row["result"], row["error"] = "ERROR", f"{type(error).__name__}: {error}"
    finally:
        run.close()
    row["checks"], row["seconds"], row["steps"], row["walk"] = [scrub(c) for c in run.checks], round(time.monotonic() - started, 1), run.step, name + "/"
    if run.notes:
        row["notes"] = run.notes
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scenarios", nargs="*", metavar="scenario", help="default: phone_client_test's default set, in its order")
    parser.add_argument("--serial", required=True, help="the adb target; this runner never picks one for you")
    parser.add_argument("--package", default=pct.PACKAGE)
    parser.add_argument("--out", help="the walk directory (default: private-artifacts/owner-review/<date>-<device>-<n>/walk, first free n)")
    parser.add_argument("--device", help="the device part of the default directory name (default: emulator on an emulator serial, else phone)")
    parser.add_argument("--output", help="a new JSON-lines file for one results row per scenario")
    parser.add_argument("--wait", type=float, default=12.0, help="seconds to wait for a text before a check fails")
    args = parser.parse_args(argv)
    if not shutil.which("adb"):
        parser.error("adb is not on PATH: install the Android platform tools")
    dev = WalkDevice(args.serial, args.package)
    code, out = dev.adb("get-state", timeout=15)
    if code != 0:
        parser.error(f"adb cannot reach {args.serial}: {out.strip() or 'no answer'} (see `adb devices`)")
    try:
        names = scenario_names(args.scenarios, dev.is_emulator())
        walk_dir = Path(args.out).resolve() if args.out else default_walk_dir(datetime.date.today().isoformat(),
                                                                              args.device or ("emulator" if args.serial.startswith("emulator-") else "phone"))
        output = pct.runner_common.resolve_output(args.output) if args.output else None
        walk_dir.mkdir(parents=True, exist_ok=True)
        if output:
            pct.runner_common.reserve_new(output)
        pct.runner_common.reserve_new(walk_dir / "walk.jsonl")
    except FileExistsError as error:
        parser.error(f"{error.filename} already exists: a walk and its results file are new every run")
    except ValueError as error:
        parser.error(str(error))
    words = pct.load_all_wording()
    primary = primary_texts(words, acp_wording())
    dev.wake()
    failed, steps = False, 0
    try:
        for name in names:
            row = walk_scenario(dev, words, primary, name, args.wait, walk_dir)
            failed |= row["result"] not in ("PASS", "UNSUPPORTED")
            steps += row["steps"]
            if output:
                with open(output, "a", encoding="utf-8") as stream:
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"{row['result']:<12}{name}  ({row['steps']} steps, {row['seconds']} s)", flush=True)
    finally:
        dev.clear_clipboard()
        try:
            dev.launch("FirstRunActivity", fresh=True)  # the role the walk stored goes back to "not chosen yet"
        except RuntimeError:
            pass
    print(f"walk: {walk_dir}  ({steps} steps; pre-score numbers only, nothing here judges clarity)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
