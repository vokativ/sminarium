"""review_shots: sign-in screenshots for the owner's review (docs/OWNER_REVIEW.md "Sign-in screenshots"). Shared by scripts/review-capture (the live
part), scripts/review-triage and scripts/review-shots (map, mask, contact sheet, approve; scripts/review_shots_post.py).

Live (review-capture --shots):
  * THE RING: about once a second, `adb exec-out screencap -p` (the full-resolution screen) is saved to shots/ring/<epoch-ms>.png unless it is
    byte for byte the last one saved, with every attempt logged in ring.jsonl and a foreground sample (package, Activity, keyboard up) in
    focus.jsonl. It has a byte budget and a free-space reserve and stops before it can starve the recording. The transcript, found afterwards,
    says which frames he wanted ("take a screenshot"): the frame is the one BEFORE the phrase, so the speech delay does not matter.
  * OPTIONAL, `--voice`: a live acknowledgement. scrcpy's microphone track is played into a silent PipeWire sink (a null sink named
    pba_review_mic_<pid>: nobody hears it), read back with `parec`, and a spotter (`review-shots listen`, under the whisper venv's python) decodes
    the last few seconds with faster-whisper while somebody is speaking. On the phrase it writes a bookmark (shots/live-hits.jsonl), takes one spare
    screencap, and plays a beep on the workstation: rising if the bookmark is saved AND a full-resolution picture exists, falling if not.
    scrcpy's recording file arrives in 256 KiB bursts, so it cannot be followed live (measured on 14 November 2026).
Nothing here reads a screen's text, takes a uiautomator dump, or stores what he said (the spotter keeps only the matched words).
"""
import hashlib
import json
import math
import os
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import wave
from array import array

HERE = pathlib.Path(__file__).resolve().parent

RATE = 16000  # the spotter's sample rate (s16le mono)
SINK_PREFIX = "pba_review_mic"
SHOTS_DIR = "shots"

# --- the phrase -----------------------------------------------------------------------------------------------------------------

SHOT = r"screen[\s-]?shot(?!s)"  # not the plural: "we can take screenshots" is talk about screenshots, not a request
VERBS = r"(?:take|make|grab|capture)"  # not get/do: "when I get the screenshot back" is talk, not a request
TRIGGER = re.compile(rf"\b{VERBS}\s+(?:me\s+)?(?:a|an|the|this|that|another|one|your)?\s*(?:quick\s+)?{SHOT}\b|\b{SHOT}[\s,]+(?:now|please)\b",
                     re.IGNORECASE)
NEGATION = re.compile(r"\b(?:don'?t|do\s+not|doesn'?t|did\s+not|didn'?t|never|not|no|won'?t|can'?t|cannot|shouldn'?t|without)\s+(?:\w+\s+)?$", re.IGNORECASE)


def match_trigger(text):
    """The matched words of the trigger phrase in `text` ("take a screenshot", "make a screenshot", "grab a screenshot", "screenshot now" ...),
    or None. The bare word "screenshot" does not fire (he used it five times in 17 minutes of talk, once as a request), the plural does not, and a
    negation just before the verb ("don't take a screenshot") does not."""
    for found in TRIGGER.finditer(text or ""):
        if NEGATION.search(text[:found.start()]):
            continue
        return " ".join(found.group(0).lower().split())
    return None


# --- the spotter ----------------------------------------------------------------------------------------------------------------

CHUNK_S = 0.1  # the energy meter's resolution
SPEECH_FLOOR_RMS = 250  # s16 units (about -42 dBFS): below this nothing counts as speech, whatever the noise floor is
SPEECH_OVER_NOISE = 2.5  # a chunk is speech when it is this many times louder than the quietest chunk of the last 5 s
WINDOW_S = 4.5  # how much audio one decode looks at: "take a screenshot" is about 1.3 s; whisper pads every window to 30 s, so shorter is not faster
BUFFER_S = 12.0  # audio kept
COOLDOWN_S = 6.0  # after a hit the same speech cannot fire again (he may say it twice; the first is the one)
MIN_STEP_S = 0.3  # least audio between the starts of two decodes
OVERLAP_S = 1.5  # a decode that follows a slow one starts this far before the previous decode began
MAX_WINDOW_S = 10.0  # ... and never looks back further than this


def rms(samples):
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


class Spotter:
    """The pure logic of the live trigger: audio in (feed), decodes when due (run_due), one hit per phrase. `transcribe(pcm_s16le_bytes) -> str`
    does the speech to text; tests pass a fake. Time is AUDIO time (samples fed / RATE), so a test can run it faster than real time.

    A decode is due when speech arrived since the start of the previous decode (so a word that ended during a decode gets one more decode right after
    it) and at least MIN_STEP_S of audio passed. A hit moves `floor` to the end of the audio, so the same words are never read twice, and starts the
    cooldown. feed() never blocks; run_due() blocks for the length of a decode. The text it decodes is never kept: a hit carries the matched words only."""

    def __init__(self, transcribe, window_s=WINDOW_S, cooldown_s=COOLDOWN_S, buffer_s=BUFFER_S, floor_rms=SPEECH_FLOOR_RMS, on_decode=None):
        self.transcribe, self.on_decode = transcribe, on_decode
        self.window = int(window_s * RATE)
        self.cooldown = int(cooldown_s * RATE)
        self.keep = int(buffer_s * RATE)
        self.floor_rms = floor_rms
        self.lock = threading.Lock()
        self.pcm = bytearray()  # s16le, the last `keep` samples
        self.total = 0  # samples fed so far
        self.pending = bytearray()  # a partial chunk of the energy meter
        self.recent = []  # rms of the last 50 chunks
        self.last_speech = -1  # sample index of the end of the last speech chunk
        self.decoded_from = 0  # sample count at the start of the latest decode
        self.floor = 0  # no decode looks before this sample
        self.blocked_until = 0
        self.peak = 0
        self.speech_seen = False
        self.decodes = 0

    # audio in -------------------------------------------------------------------------------------------------------------------
    def feed(self, data):
        with self.lock:
            self.pending += data
            size = int(CHUNK_S * RATE) * 2
            while len(self.pending) >= size:
                chunk, self.pending = bytes(self.pending[:size]), self.pending[size:]
                samples = array("h")
                samples.frombytes(chunk)
                level = rms(samples)
                self.peak = max(self.peak, max((abs(s) for s in samples), default=0))
                self.pcm += chunk
                self.total += len(samples)
                self.recent.append(level)
                self.recent = self.recent[-50:]
                quiet = min(self.recent)
                if level > max(self.floor_rms, quiet * SPEECH_OVER_NOISE):
                    self.last_speech = self.total
                    self.speech_seen = True
            extra = len(self.pcm) // 2 - self.keep
            if extra > 0:
                del self.pcm[:extra * 2]

    # decoding -------------------------------------------------------------------------------------------------------------------
    def due(self):
        with self.lock:
            return (self.last_speech > self.decoded_from and self.total - self.decoded_from >= int(MIN_STEP_S * RATE)
                    and self.total > self.floor)

    def run_due(self):
        """One decode if one is due. Returns a hit {"audio_s", "matched", "decode_s"} or None."""
        with self.lock:
            if not (self.last_speech > self.decoded_from and self.total - self.decoded_from >= int(MIN_STEP_S * RATE) and self.total > self.floor):
                return None
            previous, self.decoded_from = self.decoded_from, self.total
            end = self.total
            # normally the last WINDOW_S; after a slow decode (a starved CPU) it reaches back to the start of the previous one, minus an overlap, so the audio
            # between two decodes is never unheard; never more than MAX_WINDOW_S
            first = max(self.floor, min(end - self.window, previous - int(OVERLAP_S * RATE)), end - int(MAX_WINDOW_S * RATE))
            start_in_buffer = len(self.pcm) // 2 - (end - first)
            window = bytes(self.pcm[max(0, start_in_buffer) * 2:])
        began = time.monotonic()
        text = self.transcribe(window)
        took = time.monotonic() - began
        self.decodes += 1
        matched = match_trigger(text)
        if self.on_decode:
            self.on_decode(took, len(text.split()), matched, len(window) // 2 / RATE)
        with self.lock:
            if matched and end > self.blocked_until:
                self.floor = self.total  # everything heard so far has been read: only new speech counts
                self.blocked_until = self.total + self.cooldown
                return {"audio_s": round(end / RATE, 2), "matched": matched, "decode_s": round(took, 2)}
        return None

    def level_db(self):
        """The loudest sample so far in dBFS, or None before any sound (the worker's status line)."""
        with self.lock:
            return 20 * math.log10(self.peak / 32768) if self.peak else None


# --- the worker: runs under the whisper venv's python -------------------------------------------------------------------------------

DEFAULT_MODEL = "small"
DEFAULT_THREADS = 4  # the spotter must not starve the capture's own work (the redaction of a logcat stream, the host follower)
STATUS_EVERY_S = 10.0


class WhisperTranscriber:
    def __init__(self, model, threads=DEFAULT_THREADS):
        import numpy
        from faster_whisper import WhisperModel
        self.numpy = numpy
        self.engine = WhisperModel(model, device="cpu", compute_type="int8", local_files_only=True, cpu_threads=threads)

    def __call__(self, pcm):
        audio = self.numpy.frombuffer(pcm, dtype=self.numpy.int16).astype(self.numpy.float32) / 32768.0
        segments, _ = self.engine.transcribe(audio, language="en", beam_size=1, without_timestamps=True, condition_on_previous_text=False,
                                             vad_filter=False, temperature=0.0)
        return " ".join(seg.text.strip() for seg in segments)


def emit(event, **fields):
    print(json.dumps({"event": event, "t": round(time.time(), 3), **fields}, ensure_ascii=False), flush=True)


def listen(argv, stdin=None, transcribe=None):
    """`review-shots listen [--model small] [--threads N]`: PCM (s16le, 16 kHz, mono) on stdin; JSON lines on stdout: {"event":"ready"},
    {"event":"hit","audio_s","matched","decode_s"}, {"event":"status","peak_db","decodes","speech"} every 10 s, {"event":"end"}. What he says is never
    written anywhere. Runs at a low priority. Exit 4 when the model is not in the local cache (this never downloads)."""
    import argparse
    parser = argparse.ArgumentParser(prog="review-shots listen")
    parser.add_argument("--model", default=os.environ.get("WHISPER_MODEL", DEFAULT_MODEL))
    parser.add_argument("--threads", type=int, default=DEFAULT_THREADS)
    args = parser.parse_args(argv)
    stdin = stdin or sys.stdin.buffer
    began = time.monotonic()
    try:
        os.nice(10)
    except OSError:
        pass
    if transcribe is None:
        try:
            transcribe = WhisperTranscriber(args.model, args.threads)
        except Exception as why:  # a missing local model or an import error: said plainly, never downloaded
            print(f"listen: cannot load the model {args.model!r} from the local cache ({type(why).__name__}); this never downloads", file=sys.stderr)
            return 4
    def note(took, words, matched, window_s):  # numbers only, never the words: what the spotter spent and whether it fired
        print(f"decode {took:.2f}s window {window_s:.1f}s words {words} hit {'yes' if matched else 'no'}", file=sys.stderr, flush=True)

    spotter = Spotter(transcribe, on_decode=note)
    stop = threading.Event()
    hits = 0

    def reader():
        try:
            while True:
                data = stdin.read1(3200) if hasattr(stdin, "read1") else stdin.read(3200)
                if not data:
                    return
                spotter.feed(data)
        finally:
            stop.set()

    threading.Thread(target=reader, daemon=True).start()
    emit("ready", load_s=round(time.monotonic() - began, 2))
    next_status = time.monotonic() + STATUS_EVERY_S
    try:
        while True:
            hit = spotter.run_due()
            if hit:
                hits += 1
                emit("hit", **hit)
                continue
            if stop.is_set() and not spotter.due():
                break
            if time.monotonic() >= next_status:
                next_status = time.monotonic() + STATUS_EVERY_S
                peak = spotter.level_db()
                emit("status", peak_db=None if peak is None else round(peak, 1), decodes=spotter.decodes, speech=spotter.speech_seen)
            time.sleep(0.05)
    finally:
        emit("end", hits=hits, decodes=spotter.decodes)
    return 0


# --- the live part: the ring, the audio tap, the spare shot, the beep ------------------------------------------------------------------------

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
FOCUS_COMMAND = "dumpsys window | grep -E 'mCurrentFocus|mFocusedApp'; dumpsys input_method | grep -E 'mInputShown'"
FOCUS_WINDOW = re.compile(r"mCurrentFocus=Window\{\S+ \S+ (?P<name>[^}\s]+)\}")
FOCUSED_APP = re.compile(r"mFocusedApp=\S*ActivityRecord\{\S+ \S+ (?P<name>[^\s}]+)")
INPUT_SHOWN = re.compile(r"mInputShown=(true|false)")
SCREENCAP_TIMEOUT = 20
SCRCPY_APP = "scrcpy"
RING_DIR = "ring"
RING_LOG = "ring.jsonl"
LIVE_HITS = "live-hits.jsonl"
RING_BUDGET_BYTES = 1000 * 1024 ** 2  # the ring stops saving at this many bytes of PNG (about 5000 changed frames)
RING_RESERVE_BYTES = 5 * 1024 ** 3  # ... or when the disk has less than this free: the recording (about 8 MB a minute) and the logs come first
HEALTHY_S = 3.0  # the ring counts as working when its last good screencap is this recent
SCREENCAP_LOCK = threading.Lock()  # one screencap in flight: the ring and a spare never run two at once on the phone
STOP_WAIT_S = 8.0  # how long a worker gets to finish at stop (the recording is finalised first; nothing here may delay it)


class VoiceUnavailable(Exception):
    """The live trigger cannot start (the reason is for the owner's terminal). The ring does not depend on it: no beep, no bookmark, the transcript
    still picks the frames."""


def png_size(data):
    """(width, height) of a PNG from its IHDR, or None if `data` is not one."""
    if len(data) < 24 or data[:8] != PNG_SIGNATURE or data[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", data[16:24])


def parse_focus(text):
    """{"window", "package", "activity", "app", "ime"} from FOCUS_COMMAND's output; values are None when a line is missing. A window without a slash
    (NotificationShade, a status bar, the IME) has package None and its own name as the activity. The first non-null mCurrentFocus counts (the
    command prints one per display)."""
    out = {"window": None, "package": None, "activity": None, "app": None, "ime": None}
    found = FOCUS_WINDOW.search(text or "")
    if found:
        name = found.group("name")
        out["window"] = name[:160]
        package, _, activity = name.partition("/")
        out["package"], out["activity"] = (package, activity) if activity else (None, package)
    app = FOCUSED_APP.search(text or "")
    if app:
        out["app"] = app.group("name")[:160]
        if out["package"] is None and "/" in out["app"] and not out["window"]:
            package, _, activity = out["app"].partition("/")
            out["package"], out["activity"] = package, activity.lstrip(".")
    shown = INPUT_SHOWN.search(text or "")
    if shown:
        out["ime"] = shown.group(1) == "true"
    return out


def tone_wav(path, notes, rate=22050, volume=0.35):
    """Writes a mono 16-bit WAV of consecutive tones [(frequency, seconds)] with short fades."""
    frames = bytearray()
    for frequency, seconds in notes:
        count = int(rate * seconds)
        for i in range(count):
            fade = min(1.0, i / (rate * 0.01), (count - i) / (rate * 0.01))
            frames += struct.pack("<h", int(32767 * volume * fade * math.sin(2 * math.pi * frequency * i / rate)))
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(bytes(frames))


BEEP_OK = [(880, 0.09), (1320, 0.14)]  # rising: the bookmark is saved and a full-resolution picture exists
BEEP_FAIL = [(330, 0.22), (247, 0.30)]  # falling and low: it was heard but nothing could be saved


class Beeper:
    """Plays the confirmation on the workstation's default speakers (never on the null sink; it lands in the recorded voice track as a short tone,
    and the transcript never reads it as speech). Where no player exists it rings the terminal bell. play() never waits and never raises; the
    players it started are ended by close()."""

    def __init__(self, directory, env=None):
        self.env = {k: v for k, v in (env or os.environ).items() if k not in ("PULSE_SINK", "SDL_AUDIODRIVER")}
        self.player = next((p for p in (self.env.get("REVIEW_BEEP_PLAYER"), "paplay", "pw-play", "aplay") if p and shutil.which(p, path=self.env.get("PATH"))), None)
        directory = pathlib.Path(directory)
        self.ok_path, self.fail_path = directory / "beep-ok.wav", directory / "beep-fail.wav"
        tone_wav(self.ok_path, BEEP_OK)
        tone_wav(self.fail_path, BEEP_FAIL)
        self.children = []

    def play(self, ok=True):
        path = self.ok_path if ok else self.fail_path
        if self.player is None:
            print("\a", end="", flush=True)
            return
        try:
            self.children = [c for c in self.children if c.poll() is None]
            self.children.append(subprocess.Popen([self.player, str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                  env=self.env, start_new_session=True))
        except OSError:
            print("\a", end="", flush=True)

    def close(self):
        for child in self.children:
            if child.poll() is None:
                try:
                    child.kill()
                except OSError:
                    pass
        self.children = []


def screencap(adb, serial, timeout=SCREENCAP_TIMEOUT, blocking=True):
    """(png bytes, None) from `adb exec-out screencap -p`, or (None, reason). Only one screencap runs at a time; with blocking=False a busy lock
    gives (None, "busy")."""
    if not SCREENCAP_LOCK.acquire(blocking=blocking, timeout=timeout if blocking else -1):
        return None, "busy"
    try:
        code, data, err = adb(serial, "exec-out", "screencap", "-p", timeout=timeout)
    finally:
        SCREENCAP_LOCK.release()
    if code != 0 or png_size(data) is None or len(data) < 1000:
        return None, "screencap failed: " + ((err or "").strip().splitlines() or ["no PNG came back"])[0][:120]
    return data, None


def focus_sample(adb, serial, clock=time.time):
    """One foreground sample {"t", "window", "package", "activity", "app", "ime"}, or None when adb does not answer."""
    began = clock()
    code, data, _ = adb(serial, "shell", FOCUS_COMMAND, timeout=10)
    if code != 0:
        return None
    return {"t": round((began + clock()) / 2, 3), **parse_focus(data.decode("utf-8", "replace"))}


class ShotRing(threading.Thread):
    """The screencap ring: about every `interval` seconds one full-resolution screencap into <out>/shots/ring/<epoch-ms>.png, skipped when it is byte for
    byte the last one saved (a static screen is one file), every attempt logged in ring.jsonl ({t0, t1, ok, bytes, sha, file}: for a skipped duplicate
    `file` names the file it repeats, so a stale picture can be told from a fresh one), and a foreground sample into focus.jsonl. A frame's time is the
    middle of its adb call. A step shorter than the gap can be missed: the ring promises one look a second, not every screen. It never raises and never
    stops the capture: a failing device is said once and the loop goes on; reaching the byte budget or the disk reserve stops SAVING, said once.
    `adb(serial, *args, timeout=) -> (code, stdout bytes, stderr text)` is review-capture's."""

    def __init__(self, out, serial, adb, interval, say, clock=time.time, free_bytes=None, budget=RING_BUDGET_BYTES, reserve=RING_RESERVE_BYTES):
        super().__init__(daemon=True, name="shot-ring")
        self.folder = pathlib.Path(out) / SHOTS_DIR / RING_DIR
        self.folder.mkdir(parents=True, exist_ok=True)
        self.serial, self.adb, self.interval, self.say, self.clock = serial, adb, max(0.5, float(interval)), say, clock
        self.free_bytes = free_bytes or (lambda: shutil.disk_usage(self.folder).free)
        self.budget, self.reserve = budget, reserve
        self.halt = threading.Event()
        self.saved = self.seen = self.failed = self.bytes = 0
        self.last_hash = self.last_file = None
        self.last_ok_epoch = 0.0
        self.said_failure = False
        self.full = None  # None while saving; "budget" or "disk" once it stopped

    def healthy(self):
        return self.is_alive() and self.clock() - self.last_ok_epoch <= HEALTHY_S and self.full is None

    def run(self):
        focus_every = max(1, round(1.0 / self.interval))
        loops = 0
        with open(self.folder / "focus.jsonl", "a", encoding="utf-8", buffering=1) as focus, open(self.folder / RING_LOG, "a", encoding="utf-8", buffering=1) as log:
            while not self.halt.is_set():
                began = self.clock()
                try:
                    self.once(began, focus, log, loops % focus_every == 0)
                except Exception as why:  # the ring must never take the capture down
                    self.failed += 1
                    if not self.said_failure:
                        self.said_failure = True
                        self.say(f"warning: shot ring: {type(why).__name__}; it keeps trying")
                loops += 1
                if self.full is not None:
                    return
                self.halt.wait(max(0.0, self.interval - (self.clock() - began)))

    def once(self, began, focus, log, with_focus):
        if self.bytes >= self.budget:
            self.full = "budget"
            self.say(f"warning: shot ring: {self.budget // 1024 ** 2} MB of pictures saved, the ring stopped saving (the recording goes on)")
            return
        if self.free_bytes() < self.reserve:
            self.full = "disk"
            self.say(f"warning: shot ring: less than {self.reserve // 1024 ** 3} GB of disk is free, the ring stopped saving (the recording goes on)")
            return
        data, why = screencap(self.adb, self.serial, blocking=False)
        ended = self.clock()
        middle = (began + ended) / 2
        if data is None:
            if why != "busy":
                self.failed += 1
                log.write(json.dumps({"t0": round(began, 3), "t1": round(ended, 3), "ok": False}) + "\n")
                if not self.said_failure:
                    self.said_failure = True
                    self.say(f"warning: shot ring: {why}; it keeps trying")
            return
        self.seen += 1
        self.last_ok_epoch = ended
        digest = hashlib.sha1(data).digest()
        row = {"t0": round(began, 3), "t1": round(ended, 3), "ok": True, "bytes": len(data), "sha": digest.hex()[:12]}
        if digest != self.last_hash:
            self.last_hash = digest
            path = self.folder / f"{int(round(middle * 1000))}.png"
            path.write_bytes(data)
            os.chmod(path, 0o600)
            self.saved += 1
            self.bytes += len(data)
            self.last_file = path.name
        row["file"] = self.last_file
        log.write(json.dumps(row) + "\n")
        if with_focus:
            sample = focus_sample(self.adb, self.serial, self.clock)
            if sample:
                focus.write(json.dumps(sample) + "\n")

    def request_stop(self):
        self.halt.set()

    def finish(self):
        """Waits for the loop to end. Its last adb call has a timeout of SCREENCAP_TIMEOUT (or 10 s for the focus sample), so the wait is bounded: the
        capture releases the tablet lock only after this, so no ring call can run after it. True when the thread is gone."""
        self.halt.set()
        self.join(STOP_WAIT_S)
        if self.is_alive():
            self.join(SCREENCAP_TIMEOUT + 5)
        return not self.is_alive()


class SpareTaker:
    """What a live hit does besides the beep: one immediate full-resolution screencap (shots/V<NN>/original.png), the spare for when the ring has no
    frame. Never raises."""

    def __init__(self, out, serial, adb, clock=time.time):
        self.out, self.serial, self.adb, self.clock = pathlib.Path(out), serial, adb, clock
        self.count = 0
        (self.out / SHOTS_DIR).mkdir(exist_ok=True)

    def next_name(self):
        return f"V{self.count + 1:02d}"

    def take(self):
        """(name, shot epoch, None) or (name, epoch, reason)."""
        self.count += 1
        name = f"V{self.count:02d}"
        folder = self.out / SHOTS_DIR / name
        folder.mkdir(mode=0o700, exist_ok=True)
        data, why = screencap(self.adb, self.serial)
        epoch = self.clock()
        if data is not None:
            path = folder / "original.png"
            path.write_bytes(data)
            os.chmod(path, 0o600)
        return name, epoch, why


def pactl(*args, env=None, timeout=10):
    """(exit code, stdout text). pactl missing or stuck: (-1, "")."""
    try:
        done = subprocess.run(["pactl", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return -1, ""
    return done.returncode, done.stdout


def sink_name(pid=None):
    """The silent sink of ONE capture: pba_review_mic_<pid of the capture>. A leftover of a dead capture is recognised by its dead pid."""
    return f"{SINK_PREFIX}_{pid or os.getpid()}"


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def stale_sink_modules(text, alive=pid_alive):
    """Module ids of `module-null-sink sink_name=pba_review_mic_<pid>` whose capture (the pid) is gone, from `pactl list short modules`. A sink of a
    capture that is still running is never touched."""
    ids = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) >= 3 and parts[1] == "module-null-sink":
            found = re.search(rf"sink_name={SINK_PREFIX}_(\d+)\b", parts[2])
            if found and not alive(int(found.group(1))):
                ids.append(parts[0])
    return ids


def parse_sink_inputs(text, sinks):
    """[{"id", "sink" (a sink NAME or None), "app", "pid"}] from `pactl list sink-inputs`; `sinks` maps sink id -> name (`pactl list short sinks`)."""
    inputs = []
    for block in re.split(r"\n(?=Sink Input #)", text.replace("\r", "")):
        head = re.match(r"Sink Input #(\d+)", block.strip())
        if not head:
            continue
        sink = re.search(r"^\s*Sink:\s*(\d+)", block, re.MULTILINE)
        app = re.search(r'application\.name\s*=\s*"([^"]*)"', block)
        pid = re.search(r'application\.process\.id\s*=\s*"(\d+)"', block)
        inputs.append({"id": head.group(1), "sink": sinks.get(sink.group(1)) if sink else None, "app": app.group(1) if app else None,
                       "pid": int(pid.group(1)) if pid else None})
    return inputs


def parse_short_sinks(text):
    sinks = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0].isdigit():
            sinks[parts[0]] = parts[1]
    return sinks


def find_whisper_python(env):
    """The python that can import faster_whisper: WHISPER_PYTHON (default the venv, docs/OWNER_REVIEW.md section 6), else sys.executable; None if neither."""
    wanted = os.path.expanduser(env.get("WHISPER_PYTHON") or "~/.local/opt/whisper-venv/bin/python")
    for candidate in dict.fromkeys((wanted, sys.executable)):
        if os.access(candidate, os.X_OK):
            done = subprocess.run([candidate, "-c", "import faster_whisper, numpy"], capture_output=True, timeout=120)
            if done.returncode == 0:
                return candidate
    return None


def die_with_parent():
    """preexec for the workers: SIGTERM when the capture dies (even by SIGKILL), so no parec or spotter outlives it (Linux)."""
    try:
        import ctypes
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, 15)  # PR_SET_PDEATHSIG, SIGTERM
    except (OSError, AttributeError):
        pass


class VoiceTap:
    """The optional live acknowledgement: the silent sink, parec, the spotter, and the threads that turn a hit into a bookmark, a spare screencap and a
    beep. start() raises VoiceUnavailable before anything runs; request_stop() and stop() end it, bounded, and are safe twice and after a failed start.
    `source` (tests): a command whose stdout is s16le 16 kHz mono PCM, instead of parec reading the sink's monitor."""

    def __init__(self, out, serial, env, adb, emit, say, ring_healthy, source=None, clock=time.time):
        self.out, self.serial, self.env, self.adb, self.emit, self.say = pathlib.Path(out), serial, dict(env), adb, emit, say
        self.ring_healthy, self.source, self.clock = ring_healthy, source, clock
        self.sink = sink_name()
        self.module = None
        self.parec = self.spotter = self.spotter_log = None
        self.threads = []
        self.halt = threading.Event()
        self.queue = []
        self.wake = threading.Condition()
        self.hits = 0
        self.audio_seen = False
        self.beeper = self.spare = None
        self.scrcpy_pid = None  # set by attach(): only THIS capture's scrcpy stream is moved or muted

    def start(self):
        python = find_whisper_python(self.env)
        if python is None:
            raise VoiceUnavailable("faster-whisper is not importable in WHISPER_PYTHON or this python (docs/OWNER_REVIEW.md section 6)")
        if self.source is None:
            code, _ = pactl("info", env=self.env)
            if code != 0:
                raise VoiceUnavailable("pactl does not answer: the voice trigger needs PipeWire or PulseAudio")
            code, modules = pactl("list", "short", "modules", env=self.env)
            for stale in stale_sink_modules(modules):
                pactl("unload-module", stale, env=self.env)
            code, text = pactl("load-module", "module-null-sink", f"sink_name={self.sink}", f"sink_properties=device.description={self.sink}", env=self.env)
            if code != 0 or not text.strip().isdigit():
                raise VoiceUnavailable(f"could not create the silent PipeWire sink {self.sink}")
            self.module = text.strip()
        try:
            self.beeper = Beeper(self.out, self.env)
            self.spare = SpareTaker(self.out, self.serial, self.adb, self.clock)
            source = self.source or ["parec", f"--device={self.sink}.monitor", f"--rate={RATE}", "--channels=1", "--format=s16le", "--raw", "--latency-msec=50"]
            self.parec = subprocess.Popen(source, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
                                          preexec_fn=die_with_parent)
            command = [python, str(HERE / "review-shots"), "listen", "--model", self.env.get("WHISPER_MODEL") or DEFAULT_MODEL]
            self.spotter_log = open(self.out / "voice-spotter.log", "wb")
            self.spotter = subprocess.Popen(command, stdin=self.parec.stdout, stdout=subprocess.PIPE, stderr=self.spotter_log, start_new_session=True,
                                            env={**self.env, "HF_HUB_OFFLINE": "1"}, preexec_fn=die_with_parent)
            self.parec.stdout.close()  # the spotter owns the pipe now
        except Exception:
            self.request_stop()
            self.stop()
            raise
        for name, target in (("events", self.read_events), ("shots", self.work), ("sink", self.watch_sink)):
            thread = threading.Thread(target=target, name=f"voice-{name}", daemon=True)
            thread.start()
            self.threads.append(thread)
        return {"PULSE_SINK": self.sink, "SDL_AUDIODRIVER": "pulseaudio"} if self.source is None else {}

    def attach(self, scrcpy_pid):
        """The pid of THIS capture's scrcpy: the stream the watcher moves is the one that carries it."""
        self.scrcpy_pid = scrcpy_pid

    # threads ----------------------------------------------------------------------------------------------------------------------
    def read_events(self):
        started = time.monotonic()
        for raw in iter(self.spotter.stdout.readline, b""):
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            kind = event.get("event")
            if kind == "ready":
                self.say(f"voice shots: listening (model loaded in {event.get('load_s')} s). Say \"take a screenshot\": a rising beep means saved")
            elif kind == "hit":
                self.hits += 1
                with self.wake:
                    self.queue.append(event)
                    self.wake.notify()
            elif kind == "status":
                if event.get("peak_db") is not None:
                    self.audio_seen = True
                elif time.monotonic() - started > 60 and not self.audio_seen:
                    self.say("warning: voice shots: no sound has come from the phone's microphone in 60 s (scrcpy's mic leg or the sink): "
                             "say something; the ring and the transcript still pick the frames, only the beep is missing")
                    started = time.monotonic() + 3600
        self.halt.set()
        with self.wake:
            self.wake.notify_all()

    def work(self):
        while True:
            with self.wake:
                while not self.queue and not self.halt.is_set():
                    self.wake.wait(0.5)
                if not self.queue:
                    return
                hit = self.queue.pop(0)
            try:
                spare = self.spare.next_name()
                row = {"detected_epoch": hit.get("t"), "decode_s": hit.get("decode_s"), "matched": hit.get("matched"), "audio_s": hit.get("audio_s"),
                       "spare": spare}
                with open(self.out / SHOTS_DIR / LIVE_HITS, "a", encoding="utf-8") as log:  # the bookmark first: durable before anything else
                    log.write(json.dumps(row, ensure_ascii=False) + "\n")
                name, epoch, why = self.spare.take()
                saved = why is None or self.ring_healthy()
                self.beeper.play(saved)
                self.emit(epoch, "shot", f"{name} " + (f"spare screenshot after '{hit.get('matched')}'" if why is None else f"spare FAILED: {why}"))
                self.say(f"voice shots: heard '{hit.get('matched')}': " + ("saved" if why is None else f"spare screenshot failed ({why})") +
                         ("" if saved else "; the ring is not working either: NOTHING full-resolution was saved for this request"))
            except Exception as why:  # a shot that fails must never take the recording down
                self.say(f"warning: voice shots: handling a hit failed ({type(why).__name__})")

    def watch_sink(self):
        """scrcpy's stream of the phone's microphone must end up on the silent sink. PULSE_SINK alone did not do it (14 November 2026: the stream
        went to the speakers: SDL picks the default sink by name), so the stream that carries THIS capture's scrcpy pid, and no other, is muted, moved
        and unmuted; one that will not move stays muted: his voice must never come out of the speakers (the phone's microphone would hear it again)."""
        if self.source is not None:
            return
        stuck = {}
        warned = False
        while not self.halt.wait(0.1):
            if self.scrcpy_pid is None:
                continue
            code, short = pactl("list", "short", "sinks", env=self.env)
            code2, listing = pactl("list", "sink-inputs", env=self.env)
            if code or code2:
                continue
            for item in parse_sink_inputs(listing, parse_short_sinks(short)):
                if item["pid"] != self.scrcpy_pid or item["sink"] == self.sink:
                    continue
                pactl("set-sink-input-mute", item["id"], "1", env=self.env)
                code, _ = pactl("move-sink-input", item["id"], self.sink, env=self.env)
                if code == 0:
                    pactl("set-sink-input-mute", item["id"], "0", env=self.env)
                    stuck.pop(item["id"], None)
                else:
                    stuck.setdefault(item["id"], time.monotonic())
                    if not warned and time.monotonic() - stuck[item["id"]] > 3:
                        warned = True
                        self.say("warning: voice shots: scrcpy's audio stream could not be moved to the silent sink, so it is muted: no beep "
                                 "this run (the ring and the transcript still pick the frames)")

    # stop -------------------------------------------------------------------------------------------------------------------------
    def request_stop(self):
        """Admission closes: no new hit starts work, parec is ended (the spotter then decodes what is left and exits). Does not wait."""
        self.halt.set()
        if self.parec is not None and self.parec.poll() is None:
            try:
                os.killpg(self.parec.pid, 15)
            except OSError:
                pass

    def stop(self):
        """Waits, bounded (STOP_WAIT_S for the spotter, then SIGKILL), for the spotter and the threads, ends the beeps and unloads the sink."""
        if self.spotter is not None:
            try:
                self.spotter.wait(STOP_WAIT_S)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.spotter.pid, 9)
                except OSError:
                    pass
                self.spotter.wait(5)
            if self.spotter_log is not None:
                self.spotter_log.close()
            if self.spotter.returncode not in (0, None, -9):
                tail = (self.out / "voice-spotter.log").read_text(errors="replace").strip().splitlines()
                self.say("warning: voice shots: the spotter stopped" + (f" ({tail[-1][:160]})" if tail else ""))
        for thread in self.threads:
            thread.join(STOP_WAIT_S)
        if self.parec is not None:
            try:
                self.parec.wait(3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.parec.pid, 9)
                except OSError:
                    pass
        if self.beeper is not None:
            self.beeper.close()
        if self.module is not None:
            pactl("unload-module", self.module, env=self.env)
            self.module = None
        self.threads = []


class LiveShots:
    """What review-capture --shots runs: the ring and, with voice=True, the voice tap. start() returns the extra environment scrcpy needs (its microphone
    track is played into the silent sink) or {}; `voice` is True when the tap runs (scrcpy must then keep its audio playback on). request_stop() closes
    admission and returns at once; stop() waits, bounded, and returns a dict for session.json. The capture calls request_stop(), then finalises the
    recording, then stop()."""

    def __init__(self, out, serial, env, adb, emit, say, interval=1.0, voice=False, source=None, clock=time.time, budget=RING_BUDGET_BYTES,
                 reserve=RING_RESERVE_BYTES, free_bytes=None):
        self.out, self.say = pathlib.Path(out), say
        self.ring = ShotRing(out, serial, adb, interval, say, clock, free_bytes, budget, reserve)
        self.tap = VoiceTap(out, serial, env, adb, emit, say, self.ring.healthy, source, clock) if voice else None
        self.voice = False
        self.voice_note = "off (add --voice for the beep)" if not voice else None

    def start(self):
        self.ring.start()
        env = {}
        if self.tap is not None:
            try:
                env = self.tap.start()
                self.voice = True
                self.voice_note = "listening"
            except Exception as why:  # VoiceUnavailable, or anything else (a missing parec, a full process table): no beep, the ring goes on
                reason = why if isinstance(why, VoiceUnavailable) else f"{type(why).__name__}: {str(why)[:80]}"
                self.voice_note = f"unavailable: {reason}"
                self.say(f"warning: voice shots: NO BEEP this run ({reason}). The ring still saves the screen and the transcript picks the shots.")
        return env

    def attach(self, scrcpy_pid):
        if self.tap is not None and self.voice:
            self.tap.attach(scrcpy_pid)

    def request_stop(self):
        self.ring.request_stop()
        if self.tap is not None:
            self.tap.request_stop()

    def stop(self):
        finished = self.ring.finish()
        if self.tap is not None:
            self.tap.stop()
        if not finished:
            self.say("warning: shot ring: its last adb call did not end in time (adb itself is stuck?)")
        return {"ring": {"interval_s": self.ring.interval, "saved": self.ring.saved, "seen": self.ring.seen, "failed": self.ring.failed,
                         "bytes": self.ring.bytes, "stopped_saving": self.ring.full},
                "voice": self.voice_note, "voice_hits": self.tap.hits if self.tap is not None else 0}
