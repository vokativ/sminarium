"""Tests for scripts/review_shots.py, the live part of the sign-in screenshots (docs/OWNER_REVIEW.md "Sign-in screenshots"): the trigger phrase, the
spotter on synthetic audio with a fake speech-to-text, the screencap ring, the voice tap's bookmark, beep and stream handling, and the bounded stop.
Nothing touches a device, an audio server or a network: adb is a function, pactl is replaced, the players are stubs.

A real speech clip is needed to test faster-whisper itself. There is no text-to-speech on the workstation (nothing may be installed), so that test
runs only when REVIEW_SHOTS_CLIP_YES (a clip with the phrase) and REVIEW_SHOTS_CLIP_NO (one without it) name 16 kHz mono s16le files, and the whisper
venv exists; it is skipped otherwise.

Run: python3 -m unittest discover -s scripts/tests
"""
import io
import json
import math
import os
import pathlib
import random
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib
from array import array
from contextlib import redirect_stdout

from common import REPO

sys.path.insert(0, str(REPO / "scripts"))
import review_shots as rs  # noqa: E402

RATE = rs.RATE
CHUNK = int(RATE * 0.1)


def make_png(width=48, height=48, seed=1):
    """A valid PNG of random pixels (incompressible, so it is bigger than the 1000-byte floor the ring wants of a real screencap)."""
    rng = random.Random(seed)
    raw = b"".join(b"\x00" + rng.randbytes(width * 3) for _ in range(height))

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))
    return rs.PNG_SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def tone(frequency, seconds, amplitude=8000):
    samples = array("h", (int(amplitude * math.sin(2 * math.pi * frequency * i / RATE)) for i in range(int(seconds * RATE))))
    return samples.tobytes()


def silence(seconds):
    return b"\x00\x00" * int(seconds * RATE)


def fake_speech_to_text(pcm):
    """A stand-in for whisper: a loud 440 Hz tone is 'take a screenshot', a loud 880 Hz tone is other talk, anything quiet is nothing."""
    samples = array("h")
    samples.frombytes(pcm)
    words = []
    for start in range(0, len(samples) - CHUNK + 1, CHUNK):
        part = samples[start:start + CHUNK]
        if rs.rms(part) < 1000:
            continue
        crossings = sum(1 for a, b in zip(part, part[1:]) if (a < 0) != (b < 0))
        words.append("Okay, take a screenshot." if crossings / CHUNK < 0.08 else "and then we look at the next screen")
    return " ".join(dict.fromkeys(words))


def run_spotter(audio, transcribe=fake_speech_to_text, **kwargs):
    """Feeds `audio` in 100 ms pieces, running a decode whenever one is due. Returns (hits, the spotter)."""
    spotter = rs.Spotter(transcribe, **kwargs)
    hits = []
    for start in range(0, len(audio), CHUNK * 2):
        spotter.feed(audio[start:start + CHUNK * 2])
        while spotter.due():
            hit = spotter.run_due()
            if hit:
                hits.append(hit)
    return hits, spotter


class TriggerTest(unittest.TestCase):
    def test_the_phrases_that_fire(self):
        for text, expected in (("Okay, take a screenshot.", "take a screenshot"), ("now make a screenshot please", "make a screenshot"),
                               ("Grab the screenshot!", "grab the screenshot"), ("take a screen shot", "take a screen shot"),
                               ("take a screen-shot of this", "take a screen-shot"), ("screenshot now", "screenshot now"),
                               ("Screenshot, please.", "screenshot, please"), ("screenshot please", "screenshot please"), ("capture this screenshot", "capture this screenshot"),
                               ("take screenshot", "take screenshot"), ("TAKE A SCREENSHOT", "take a screenshot")):
            self.assertEqual(rs.match_trigger(text), expected, text)

    def test_talk_about_screenshots_does_not_fire(self):
        for text in ("Can we paste the screenshot into the input box?", "the screenshot in", "we can actually take screenshots next time",
                     "I put the screenshot in the document", "screenshot", "screenshots are nice", "a screenshotting tool", "", "paste the screenshot here",
                     "send the screenshot that I took", "look at this screenshot",
                     "don't take a screenshot", "do not take a screenshot yet", "never make a screenshot of this", "I won't take a screenshot",
                     "without a screenshot it is hard", None):
            self.assertIsNone(rs.match_trigger(text), text)

    def test_a_request_after_a_negation_in_an_earlier_sentence_still_fires(self):
        self.assertEqual(rs.match_trigger("No, that is the wrong one. Okay, take a screenshot."), "take a screenshot")


class SpotterTest(unittest.TestCase):
    def test_the_phrase_fires_once(self):
        hits, _ = run_spotter(silence(3) + tone(440, 1.3) + silence(3))
        self.assertEqual(len(hits), 1, hits)
        self.assertEqual(hits[0]["matched"], "take a screenshot")
        self.assertTrue(3.0 < hits[0]["audio_s"] < 6.0, hits[0])
        self.assertEqual(set(hits[0]), {"audio_s", "matched", "decode_s"})  # what he said is not kept

    def test_the_same_clip_without_the_phrase_fires_never(self):
        hits, spotter = run_spotter(silence(3) + tone(880, 1.3) + silence(3))
        self.assertEqual(hits, [])
        self.assertGreater(spotter.decodes, 0)  # it did listen

    def test_silence_and_quiet_noise_never_decode(self):
        calls = []
        hits, spotter = run_spotter(silence(5) + tone(440, 2, amplitude=150) + silence(2), transcribe=lambda pcm: calls.append(1) or "take a screenshot")
        self.assertEqual((hits, calls), ([], []))

    def test_a_second_phrase_inside_the_cooldown_is_the_same_ask_and_one_after_it_is_a_new_one(self):
        hits, _ = run_spotter(silence(2) + tone(440, 1.3) + silence(2) + tone(440, 1.3) + silence(3))
        self.assertEqual(len(hits), 1, hits)
        hits, _ = run_spotter(silence(2) + tone(440, 1.3) + silence(8) + tone(440, 1.3) + silence(3))
        self.assertEqual(len(hits), 2, hits)

    def test_speech_that_ends_during_a_decode_gets_another_decode(self):
        spotter = rs.Spotter(lambda pcm: "")
        spotter.feed(silence(1))
        spotter.feed(tone(880, 1.0))
        self.assertTrue(spotter.due())
        spotter.run_due()
        self.assertFalse(spotter.due())  # everything heard was in that decode
        spotter.feed(tone(880, 0.5))  # more speech arrives after the decode began
        self.assertTrue(spotter.due())

    def test_the_decode_window_never_reaches_before_a_hit(self):
        seen = []

        def record(pcm):
            seen.append(len(pcm) // 2 / RATE)
            return "take a screenshot" if len(seen) == 1 else ""
        spotter = rs.Spotter(record)
        spotter.feed(silence(1) + tone(440, 1.5))
        self.assertIsNotNone(spotter.run_due())
        spotter.feed(tone(880, 1.0))
        spotter.run_due()
        self.assertLessEqual(seen[1], 1.05)  # only the audio since the hit, not the phrase again

    def test_a_slow_decode_leaves_no_gap_before_the_next_one(self):
        # A starved CPU (found in the emulator dry run of 14 November 2026): the decode that follows a slow one must reach back over what came in meanwhile.
        spotter = rs.Spotter(fake_speech_to_text)
        spotter.feed(silence(1) + tone(880, 1.0))
        self.assertIsNone(spotter.run_due())
        spotter.feed(tone(440, 1.3) + tone(880, 6.0))  # the phrase is more than 4.5 s before the end of what has arrived
        hit = spotter.run_due()
        self.assertIsNotNone(hit)
        self.assertEqual(hit["matched"], "take a screenshot")

    def test_the_window_is_never_longer_than_ten_seconds(self):
        seen = []
        spotter = rs.Spotter(lambda pcm: seen.append(len(pcm) // 2 / RATE) or "")
        spotter.feed(silence(0.5) + tone(880, 1.0))
        spotter.run_due()
        spotter.feed(silence(0.3) + tone(880, 11.0))
        spotter.run_due()
        self.assertLessEqual(seen[-1], 10.01)

    def test_the_decode_statistics_carry_numbers_only(self):
        notes = []
        spotter = rs.Spotter(fake_speech_to_text, on_decode=lambda *a: notes.append(a))
        spotter.feed(silence(1) + tone(440, 1.3))
        spotter.run_due()
        self.assertEqual(len(notes), 1)
        took, words, matched, window = notes[0]
        self.assertEqual((words, matched), (4, "take a screenshot"))
        self.assertTrue(all(isinstance(v, (int, float, str)) for v in notes[0]))

    def test_the_level_meter(self):
        spotter = rs.Spotter(lambda pcm: "")
        self.assertIsNone(spotter.level_db())
        spotter.feed(tone(440, 0.3, amplitude=16384))
        self.assertAlmostEqual(spotter.level_db(), -6.0, delta=0.2)

    def test_listen_prints_json_lines_without_the_words(self):
        audio = silence(2) + tone(440, 1.3) + silence(2)
        out = io.StringIO()
        with redirect_stdout(out):
            code = rs.listen([], stdin=io.BytesIO(audio), transcribe=fake_speech_to_text)
        self.assertEqual(code, 0)
        events = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([e["event"] for e in events if e["event"] != "status"], ["ready", "hit", "end"])
        hit = next(e for e in events if e["event"] == "hit")
        self.assertEqual(hit["matched"], "take a screenshot")
        self.assertNotIn("text", hit)
        self.assertNotIn("screenshot.", out.getvalue())  # the decoded sentence is nowhere in the output

    @unittest.skipUnless(os.environ.get("REVIEW_SHOTS_CLIP_YES") and os.environ.get("REVIEW_SHOTS_CLIP_NO"), "needs real speech clips (see the module docstring)")
    def test_real_whisper_on_real_speech(self):
        python = rs.find_whisper_python(dict(os.environ))
        if python is None:
            self.skipTest("faster-whisper is not importable")
        for clip, expected in ((os.environ["REVIEW_SHOTS_CLIP_YES"], 1), (os.environ["REVIEW_SHOTS_CLIP_NO"], 0)):
            done = subprocess.run([python, str(REPO / "scripts" / "review-shots"), "listen"], input=pathlib.Path(clip).read_bytes(), capture_output=True,
                                  env={**os.environ, "HF_HUB_OFFLINE": "1"}, timeout=600)
            self.assertEqual(done.returncode, 0, done.stderr.decode()[-300:])
            hits = [json.loads(line) for line in done.stdout.decode().splitlines() if '"hit"' in line]
            self.assertEqual(len(hits), expected, (clip, hits))


class PureHelpersTest(unittest.TestCase):
    def test_png_size(self):
        self.assertEqual(rs.png_size(make_png(48, 20)), (48, 20))
        self.assertIsNone(rs.png_size(b"not a png at all, not at all"))
        self.assertIsNone(rs.png_size(b""))

    def test_parse_focus(self):
        text = ("  mCurrentFocus=null\n  mFocusedApp=null\n"
                "  mCurrentFocus=Window{da156e4 u0 com.android.chrome/com.google.android.apps.chrome.Main}\n"
                "  mFocusedApp=ActivityRecord{246352866 u0 com.android.chrome/com.google.android.apps.chrome.Main t9}\n"
                "      mInputShown=true\n")
        focus = rs.parse_focus(text)
        self.assertEqual((focus["package"], focus["activity"], focus["ime"]), ("com.android.chrome", "com.google.android.apps.chrome.Main", True))
        shade = rs.parse_focus("mCurrentFocus=Window{abc u0 NotificationShade}\nmFocusedApp=ActivityRecord{1 u0 com.vokativ.phoneagent.authlab/.PhoneActivity t3}\nmInputShown=false\n")
        self.assertEqual((shade["package"], shade["activity"], shade["ime"]), (None, "NotificationShade", False))
        only_app = rs.parse_focus("mFocusedApp=ActivityRecord{1 u0 com.vokativ.phoneagent.authlab/.PhoneActivity t3}\n")
        self.assertEqual((only_app["package"], only_app["activity"], only_app["ime"]), ("com.vokativ.phoneagent.authlab", "PhoneActivity", None))
        self.assertEqual(rs.parse_focus("")["package"], None)

    def test_stale_sinks_are_only_those_of_dead_captures(self):
        text = ("12\tmodule-null-sink\tsink_name=pba_review_mic_4242 sink_properties=device.description=x\n"
                "13\tmodule-null-sink\tsink_name=pba_review_mic_9999 sink_properties=device.description=x\n"
                "14\tmodule-null-sink\tsink_name=someone_elses_sink\n15\tmodule-loopback\tsink_name=pba_review_mic_4242\n"
                "16\tmodule-null-sink\tsink_name=pba_review_mic\n")
        self.assertEqual(rs.stale_sink_modules(text, alive=lambda pid: pid == 9999), ["12"])
        self.assertEqual(rs.stale_sink_modules(text, alive=lambda pid: True), [])

    def test_the_sink_has_the_pid_of_its_capture(self):
        self.assertEqual(rs.sink_name(77), "pba_review_mic_77")
        self.assertEqual(rs.sink_name(), f"pba_review_mic_{os.getpid()}")

    SINK_INPUTS = ('Sink Input #10\n\tSink: 1\n\tProperties:\n\t\tapplication.name = "firefox"\n\t\tapplication.process.id = "111"\n'
                   'Sink Input #11\n\tSink: 1\n\tProperties:\n\t\tapplication.name = "scrcpy"\n\t\tapplication.process.id = "222"\n'
                   'Sink Input #12\n\tSink: 2\n\tProperties:\n\t\tapplication.name = "scrcpy"\n\t\tapplication.process.id = "333"\n')

    def test_parse_sink_inputs(self):
        items = rs.parse_sink_inputs(self.SINK_INPUTS, rs.parse_short_sinks("1\talsa_output.pci\tPipeWire\n2\tpba_review_mic_5\tPipeWire\n"))
        self.assertEqual([(i["id"], i["sink"], i["app"], i["pid"]) for i in items],
                         [("10", "alsa_output.pci", "firefox", 111), ("11", "alsa_output.pci", "scrcpy", 222), ("12", "pba_review_mic_5", "scrcpy", 333)])

    def test_the_tones_are_valid_wav_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            beeper = rs.Beeper(tmp, {"PATH": ""})
            import wave
            for path in (beeper.ok_path, beeper.fail_path):
                with wave.open(str(path)) as wav:
                    self.assertEqual((wav.getnchannels(), wav.getsampwidth()), (1, 2))
                    self.assertGreater(wav.getnframes(), 3000)
            self.assertIsNone(beeper.player)


class BeeperTest(unittest.TestCase):
    def test_the_beep_goes_to_the_default_speakers_not_the_silent_sink(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            player = tmp / "player"
            player.write_text('#!/usr/bin/env bash\nprintf "%s pulse_sink=%s\\n" "$(basename "$1")" "${PULSE_SINK:-unset}" >> "$MARKER"\n')
            player.chmod(0o755)
            beeper = rs.Beeper(tmp, {"PATH": os.environ["PATH"], "REVIEW_BEEP_PLAYER": str(player), "PULSE_SINK": "pba_review_mic_1", "MARKER": str(tmp / "marker")})
            beeper.play(True)
            beeper.play(False)
            deadline = time.time() + 5
            while time.time() < deadline and len((tmp / "marker").read_text().splitlines() if (tmp / "marker").exists() else []) < 2:
                time.sleep(0.05)
            lines = sorted((tmp / "marker").read_text().splitlines())
            self.assertEqual(lines, ["beep-fail.wav pulse_sink=unset", "beep-ok.wav pulse_sink=unset"])
            beeper.close()


class FakeDevice:
    """adb as review-capture's function: (exit code, stdout bytes, stderr text)."""

    def __init__(self, png=None, focus=b"mCurrentFocus=Window{a u0 com.android.chrome/Main}\nmInputShown=false\n"):
        self.png, self.focus, self.calls = png, focus, []
        self.fail = False
        self.lock = threading.Lock()

    def __call__(self, serial, *args, timeout=60):
        with self.lock:
            self.calls.append((serial, args))
        if args[:2] == ("exec-out", "screencap"):
            return (1, b"", "screencap: no display\n") if self.fail or self.png is None else (0, self.png, "")
        if args[:1] == ("shell",):
            return 0, self.focus, ""
        return 1, b"", "unexpected"


class RingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = pathlib.Path(self.tmp.name)
        self.said = []
        self.now = [1000.0]

    def ring(self, device, **kwargs):
        ring = rs.ShotRing(self.out, "PHONE1", device, kwargs.pop("interval", 1.0), self.said.append, clock=lambda: self.now[0],
                           free_bytes=kwargs.pop("free_bytes", lambda: 50 * 1024 ** 3), **kwargs)
        return ring

    def step(self, ring, with_focus=True, advance=1.0):
        with open(ring.folder / "focus.jsonl", "a") as focus, open(ring.folder / rs.RING_LOG, "a") as log:
            ring.once(self.now[0], focus, log, with_focus)
        self.now[0] += advance

    def rows(self, name):
        return [json.loads(line) for line in (self.out / "shots" / "ring" / name).read_text().splitlines()]

    def test_distinct_screens_are_saved_and_identical_ones_are_not(self):
        device = FakeDevice(make_png(seed=1))
        ring = self.ring(device)
        for seed in (1, 1, 2, 2, 2, 1):
            device.png = make_png(seed=seed)
            self.step(ring)
        self.assertEqual((ring.seen, ring.saved), (6, 3))
        files = sorted((self.out / "shots" / "ring").glob("*.png"))
        self.assertEqual(len(files), 3)
        self.assertTrue(all(f.stem.isdigit() for f in files))
        self.assertTrue(all(rs.png_size(f.read_bytes()) == (48, 48) for f in files))
        self.assertTrue(all(oct(f.stat().st_mode & 0o777) == "0o600" for f in files))
        rows = self.rows(rs.RING_LOG)
        self.assertEqual(len(rows), 6)  # every attempt is logged, duplicates too
        self.assertEqual(rows[1]["file"], rows[0]["file"])  # a duplicate names the file it repeats
        self.assertNotEqual(rows[2]["file"], rows[1]["file"])
        self.assertTrue(all(r["ok"] for r in rows))

    def test_a_frame_is_named_by_the_middle_of_the_adb_call(self):
        def slow(serial, *args, timeout=60):
            if args[:2] == ("exec-out", "screencap"):
                self.now[0] += 0.4
            return 0, make_png(seed=5), ""
        ring = self.ring(slow)
        self.step(ring, with_focus=False)
        self.assertEqual([f.stem for f in (self.out / "shots" / "ring").glob("*.png")], ["1000200"])

    def test_the_foreground_is_sampled_into_focus_jsonl(self):
        device = FakeDevice(make_png())
        ring = self.ring(device)
        self.step(ring)
        self.step(ring, with_focus=False)
        rows = self.rows("focus.jsonl")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["package"], rows[0]["ime"]), ("com.android.chrome", False))

    def test_the_byte_budget_stops_saving_not_the_capture(self):
        device = FakeDevice()
        ring = self.ring(device, budget=len(make_png(seed=1)) + 10)
        for seed in (1, 2, 3):
            device.png = make_png(seed=seed)
            self.step(ring)
        self.assertEqual(ring.full, "budget")
        self.assertEqual(ring.saved, 2)  # the one that crossed the budget was kept, the next was refused
        self.assertEqual(len([m for m in self.said if "stopped saving" in m]), 1)

    def test_the_disk_reserve_stops_saving(self):
        device = FakeDevice(make_png())
        ring = self.ring(device, free_bytes=lambda: 1024 ** 3, reserve=5 * 1024 ** 3)
        self.step(ring)
        self.assertEqual((ring.full, ring.saved), ("disk", 0))
        self.assertEqual(device.calls, [])  # it did not even take a screencap
        self.assertTrue(any("GB of disk" in m for m in self.said))

    def test_a_failing_device_is_logged_and_said_once(self):
        device = FakeDevice(make_png())
        ring = self.ring(device)
        self.step(ring)
        device.fail = True
        for _ in range(3):
            self.step(ring)
        self.assertEqual(ring.failed, 3)
        self.assertEqual(len([m for m in self.said if "shot ring" in m]), 1)
        self.assertEqual([r["ok"] for r in self.rows(rs.RING_LOG)], [True, False, False, False])

    def test_a_busy_screencap_is_skipped_quietly(self):
        device = FakeDevice(make_png())
        ring = self.ring(device)
        with rs.SCREENCAP_LOCK:
            self.step(ring)
        self.assertEqual((ring.seen, ring.failed, self.said), (0, 0, []))

    def test_healthy_means_a_recent_good_screencap(self):
        device = FakeDevice(make_png())
        ring = self.ring(device)
        self.assertFalse(ring.healthy())  # not started
        ring.run = lambda: time.sleep(5)
        ring.start()
        self.addCleanup(ring.halt.set)
        self.step(ring)
        self.assertTrue(ring.healthy())
        self.now[0] += 10
        self.assertFalse(ring.healthy())

    def test_the_thread_runs_and_stops_when_asked(self):
        device = FakeDevice(make_png())
        ring = rs.ShotRing(self.out, "PHONE1", device, 0.5, self.said.append)
        ring.start()
        deadline = time.time() + 5
        while time.time() < deadline and ring.seen < 2:
            time.sleep(0.05)
        self.assertGreaterEqual(ring.seen, 2)
        self.assertTrue(ring.finish())
        self.assertFalse(ring.is_alive())
        self.assertEqual(ring.saved, 1)  # one static screen is one file


class FakePactl:
    def __init__(self):
        self.calls = []
        self.sink_of = {"10": "1", "11": "1", "12": "1"}  # sink input id -> sink id
        self.muted = {}

    def __call__(self, *args, env=None, timeout=10):
        self.calls.append(args)
        if args[:3] == ("list", "short", "sinks"):
            return 0, "1\talsa_output.pci\tPipeWire\n2\tpba_review_mic_5\tPipeWire\n"
        if args[:2] == ("list", "sink-inputs"):
            text = ""
            for ident, app, pid in (("10", "firefox", 111), ("11", "scrcpy", 222), ("12", "scrcpy", 333)):
                text += f'Sink Input #{ident}\n\tSink: {self.sink_of[ident]}\n\tProperties:\n\t\tapplication.name = "{app}"\n\t\tapplication.process.id = "{pid}"\n'
            return 0, text
        if args[0] == "set-sink-input-mute":
            self.muted[args[1]] = args[2]
            return 0, ""
        if args[0] == "move-sink-input":
            self.sink_of[args[1]] = "2" if args[2] == "pba_review_mic_5" else self.sink_of[args[1]]
            return 0, ""
        return 0, ""


class VoiceTapTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = pathlib.Path(self.tmp.name)
        (self.out / "shots").mkdir()
        self.said, self.emitted = [], []
        self.pactl = FakePactl()
        original = rs.pactl
        rs.pactl = self.pactl
        self.addCleanup(setattr, rs, "pactl", original)

    def tap(self, device, ring_healthy=lambda: False):
        tap = rs.VoiceTap(self.out, "PHONE1", {"PATH": os.environ["PATH"]}, device, lambda *a: self.emitted.append(a), self.said.append, ring_healthy)
        tap.sink = "pba_review_mic_5"
        self.plays = []
        tap.beeper = type("B", (), {"play": lambda _s, ok=True: self.plays.append(ok), "close": lambda _s: None})()
        tap.spare = rs.SpareTaker(self.out, "PHONE1", device)
        return tap

    def hit(self, tap, **fields):
        hit = {"t": 1000.0, "decode_s": 1.2, "matched": "take a screenshot", "audio_s": 9.5, **fields}
        with tap.wake:
            tap.queue.append(hit)
        worker = threading.Thread(target=tap.work)
        worker.start()
        deadline = time.time() + 5
        while time.time() < deadline and (tap.queue or not self.plays):
            time.sleep(0.02)
        tap.halt.set()
        with tap.wake:
            tap.wake.notify_all()
        worker.join(5)

    def test_a_hit_writes_the_bookmark_first_then_the_spare_then_the_rising_beep(self):
        device = FakeDevice(make_png())
        tap = self.tap(device)
        self.hit(tap)
        rows = [json.loads(line) for line in (self.out / "shots" / rs.LIVE_HITS).read_text().splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["matched"], rows[0]["spare"], rows[0]["decode_s"]), ("take a screenshot", "V01", 1.2))
        self.assertNotIn("heard", rows[0])
        self.assertTrue((self.out / "shots" / "V01" / "original.png").is_file())
        self.assertEqual(self.plays, [True])
        self.assertTrue(any("saved" in m for m in self.said))
        self.assertEqual(self.emitted[0][1], "shot")

    def test_a_failed_spare_with_a_working_ring_still_counts_as_saved(self):
        device = FakeDevice(None)
        tap = self.tap(device, ring_healthy=lambda: True)
        self.hit(tap)
        self.assertEqual(self.plays, [True])
        self.assertTrue((self.out / "shots" / rs.LIVE_HITS).is_file())  # the bookmark is there

    def test_nothing_saved_is_the_falling_beep_and_a_plain_warning(self):
        device = FakeDevice(None)
        tap = self.tap(device, ring_healthy=lambda: False)
        self.hit(tap)
        self.assertEqual(self.plays, [False])
        self.assertTrue(any("NOTHING full-resolution was saved" in m for m in self.said))

    def test_only_this_captures_scrcpy_stream_is_moved(self):
        tap = self.tap(FakeDevice(make_png()))
        tap.attach(333)
        thread = threading.Thread(target=tap.watch_sink)
        thread.start()
        deadline = time.time() + 5
        while time.time() < deadline and self.pactl.sink_of["12"] != "2":
            time.sleep(0.05)
        tap.halt.set()
        thread.join(5)
        self.assertEqual(self.pactl.sink_of, {"10": "1", "11": "1", "12": "2"})  # firefox and the other capture's scrcpy stay where they were
        self.assertNotIn("10", self.pactl.muted)
        self.assertNotIn("11", self.pactl.muted)
        self.assertEqual(self.pactl.muted["12"], "0")  # muted while it moved, unmuted after
        order = [c[0] for c in self.pactl.calls if c[0] in ("set-sink-input-mute", "move-sink-input")]
        self.assertEqual(order[:3], ["set-sink-input-mute", "move-sink-input", "set-sink-input-mute"])

    def test_nothing_is_touched_before_the_scrcpy_pid_is_known(self):
        tap = self.tap(FakeDevice(make_png()))
        thread = threading.Thread(target=tap.watch_sink)
        thread.start()
        time.sleep(0.5)
        tap.halt.set()
        thread.join(5)
        self.assertEqual([c for c in self.pactl.calls if c[0] in ("set-sink-input-mute", "move-sink-input")], [])

    def test_a_stream_that_will_not_move_stays_muted_and_the_owner_is_told(self):
        self.pactl.__class__ = type("Stubborn", (FakePactl,), {"__call__": lambda s, *a, **k: (1, "") if a[0] == "move-sink-input" and not s.calls.append(a) else FakePactl.__call__(s, *a, **k)})
        tap = self.tap(FakeDevice(make_png()))
        tap.attach(333)
        thread = threading.Thread(target=tap.watch_sink)
        thread.start()
        deadline = time.time() + 8
        while time.time() < deadline and not any("could not be moved" in m for m in self.said):
            time.sleep(0.1)
        tap.halt.set()
        thread.join(5)
        self.assertTrue(any("could not be moved" in m for m in self.said))
        self.assertEqual(self.pactl.muted["12"], "1")

    def test_stop_is_bounded_when_the_workers_hang_and_unloads_the_sink(self):
        tap = self.tap(FakeDevice(make_png()))
        tap.module = "77"
        tap.spotter_log = open(self.out / "voice-spotter.log", "wb")
        tap.parec = subprocess.Popen(["sleep", "60"], start_new_session=True)
        tap.spotter = subprocess.Popen(["sleep", "60"], start_new_session=True)
        original = rs.STOP_WAIT_S
        rs.STOP_WAIT_S = 0.5
        self.addCleanup(setattr, rs, "STOP_WAIT_S", original)
        began = time.monotonic()
        tap.request_stop()
        tap.stop()
        self.assertLess(time.monotonic() - began, 8)
        self.assertIsNotNone(tap.spotter.poll())
        self.assertIsNotNone(tap.parec.poll())
        self.assertIn(("unload-module", "77"), [c[:2] for c in self.pactl.calls])
        tap.stop()  # twice is fine

    def test_a_spotter_that_cannot_load_its_model_is_reported_not_fatal(self):
        tap = self.tap(FakeDevice(make_png()))
        tap.spotter_log = open(self.out / "voice-spotter.log", "wb")
        tap.spotter_log.write(b"listen: cannot load the model 'small' from the local cache (ValueError); this never downloads\n")
        tap.spotter_log.flush()
        tap.parec = subprocess.Popen(["true"])
        tap.spotter = subprocess.Popen(["bash", "-c", "exit 4"])
        tap.request_stop()
        tap.stop()
        self.assertTrue(any("the spotter stopped" in m and "cannot load the model" in m for m in self.said), self.said)


class LiveShotsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = pathlib.Path(self.tmp.name)
        self.said = []

    def test_without_voice_the_ring_runs_alone_and_scrcpy_gets_no_extra_environment(self):
        live = rs.LiveShots(self.out, "PHONE1", {}, FakeDevice(make_png()), lambda *a: None, self.said.append, interval=0.5)
        self.assertEqual(live.start(), {})
        self.assertFalse(live.voice)
        deadline = time.time() + 5
        while time.time() < deadline and live.ring.seen < 1:
            time.sleep(0.05)
        live.request_stop()
        info = live.stop()
        self.assertEqual(info["voice"], "off (add --voice for the beep)")
        self.assertGreaterEqual(info["ring"]["seen"], 1)
        self.assertEqual(info["voice_hits"], 0)

    def test_voice_that_cannot_start_is_a_warning_and_the_ring_goes_on(self):
        original = rs.find_whisper_python
        rs.find_whisper_python = lambda env: None
        self.addCleanup(setattr, rs, "find_whisper_python", original)
        live = rs.LiveShots(self.out, "PHONE1", {}, FakeDevice(make_png()), lambda *a: None, self.said.append, interval=0.5, voice=True)
        self.assertEqual(live.start(), {})
        self.assertFalse(live.voice)
        self.assertTrue(live.ring.is_alive())
        self.assertTrue(any("NO BEEP" in m for m in self.said))
        live.request_stop()
        info = live.stop()
        self.assertTrue(info["voice"].startswith("unavailable"))

    def test_stop_waits_for_the_ring_so_no_adb_call_follows_it(self):
        gate = threading.Event()

        def slow(serial, *args, timeout=60):
            if args[:2] == ("exec-out", "screencap"):
                gate.wait(1.0)
            return 0, make_png(), ""
        live = rs.LiveShots(self.out, "PHONE1", {}, slow, lambda *a: None, self.said.append, interval=0.5)
        live.start()
        time.sleep(0.2)
        live.request_stop()
        live.stop()
        self.assertFalse(live.ring.is_alive())


class VoiceStartCrashTest(unittest.TestCase):
    def test_any_voice_start_error_is_a_no_beep_fallback_with_the_ring_alive(self):
        with tempfile.TemporaryDirectory() as tmp:
            said = []
            live = rs.LiveShots(tmp, "PHONE1", {}, FakeDevice(make_png()), lambda *a: None, said.append, interval=0.5, voice=True)
            live.tap.start = lambda: (_ for _ in ()).throw(FileNotFoundError("parec"))
            self.assertEqual(live.start(), {})
            self.assertTrue(live.ring.is_alive())
            self.assertFalse(live.voice)
            self.assertTrue(any("NO BEEP" in m and "FileNotFoundError" in m for m in said))
            live.request_stop()
            live.stop()
            self.assertFalse(live.ring.is_alive())


if __name__ == "__main__":
    unittest.main()
