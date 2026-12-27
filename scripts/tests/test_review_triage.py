"""Tests for scripts/review-triage: segment merging, the clip and log windows, the logcat `Displayed` screen lookup, t_utc, the item
layout, FEEDBACK.md rows, empty or silent audio, the --delete-video advice (it never deletes), and the whisper python choice.

Pure functions and a fixture capture directory; the transcriber and the frame/clip extractor are stubbed (no ffmpeg, no whisper,
no adb, no device).

Run: python3 -m unittest discover -s scripts/tests -p test_review_triage.py
"""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "review-triage"


def load_script():
    loader = importlib.machinery.SourceFileLoader("review_triage", str(SCRIPT))
    spec = importlib.util.spec_from_loader("review_triage", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


rt = load_script()

ANCHOR = 1762790400  # 2025-11-10T16:00:00Z
AUTHLAB = "com.vokativ.phoneagent.authlab"
TOOLSLAB = "com.vokativ.phoneagent.toolslab"

PHONE_LOG = f"""--------- beginning of main
{ANCHOR + 1}.100  1000  1000 I ActivityTaskManager: Displayed {AUTHLAB}/.MainActivity: +412ms
{ANCHOR + 10}.000  2000  2000 D SomeNoise: nothing to see
{ANCHOR + 12}.500  1000  1000 I ActivityTaskManager: Displayed {AUTHLAB}/.PairingActivity for user 0: +200ms
{ANCHOR + 13}.000  3000  3000 D PhoneClient: paired {AUTHLAB}
a wrapped continuation line without a timestamp
{ANCHOR + 20}.000  3000  3000 W OtherTag: {TOOLSLAB} came up
{ANCHOR + 26}.000  3000  3000 D Unrelated: not ours
{ANCHOR + 100}.000 1000  1000 I ActivityTaskManager: Displayed {AUTHLAB}/.ScanActivity: +90ms
"""

TABLET_LOG = f"""{ANCHOR + 15}.000  4000  4000 I HostApp: serving {TOOLSLAB}
{ANCHOR + 15}.500  4000  4000 I com.other.app: not ours
{ANCHOR + 41}.000  4000  4000 I ActivityTaskManager: Displayed {TOOLSLAB}/.BoardActivity: +50ms
"""

EVENTS = [
    {"t": ANCHOR + 14, "type": "message", "n": 1},
    {"t": ANCHOR + 45, "type": "tool_call", "n": 2},
    {"t": (ANCHOR + 300) * 1000, "type": "milliseconds", "n": 3},
    {"type": "no time"},
]

ROWS = [
    {"start_s": 12.0, "end_s": 14.0, "text": "this is confusing"},
    {"start_s": 15.0, "end_s": 17.0, "text": "why does it ask again"},
    {"start_s": 40.0, "end_s": 42.0, "text": "the wording | is odd"},
    {"start_s": 120.0, "end_s": 125.0, "text": "scan did nothing"},
]


class FakeTools:
    def __init__(self, rows=ROWS, audio="ok", duration=128.0, fail_clip=False, fail_phrase=None):
        self.rows, self.audio, self.length, self.fail_clip, self.fail_phrase = rows, audio, duration, fail_clip, fail_phrase
        self.transcribed, self.frames, self.clips, self.frame_files = [], [], [], {}

    def duration(self, video):
        return self.length

    def audio_state(self, video):
        return self.audio

    def transcribe(self, video, model):
        self.transcribed.append(model)
        return [dict(r) for r in self.rows]

    def frame(self, video, t, out):
        out = pathlib.Path(out)
        if out.parent.name == "phrases" and out.name == self.fail_phrase:
            raise rt.ToolError("ffmpeg could not take the frame: boom")
        self.frames.append(round(t, 3))
        self.frame_files[f"{out.parent.name}/{out.name}"] = round(t, 3)
        out.write_bytes(b"png")

    def clip(self, video, lo, hi, out):
        self.clips.append((round(lo, 3), round(hi, 3)))
        if self.fail_clip:
            raise rt.ToolError("ffmpeg could not cut the clip: boom")
        pathlib.Path(out).write_bytes(b"mkv")


class CaptureCase(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="review-triage-test-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.cap = self.root / "2025-11-10-phone-1"
        (self.cap / "host-events").mkdir(parents=True)
        (self.cap / "session.json").write_text(json.dumps({"serial": "PHONE", "anchor_epoch": ANCHOR, "anchor_error_bound_s": 2.0}))
        (self.cap / "screen.mkv").write_bytes(b"video")
        (self.cap / "phone-logcat.txt").write_text(PHONE_LOG)
        (self.cap / "tablet-logcat.txt").write_text(TABLET_LOG)
        (self.cap / "host-events" / "acp-1.jsonl").write_text("\n".join(json.dumps(e) for e in EVENTS) + "\nnot json\n")

    def run_triage(self, tools=None, **kw):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, line = rt.triage(self.cap, tools or FakeTools(), **kw)
        return code, line, err.getvalue()

    def item(self, n):
        return json.loads((self.cap / "items" / f"{n:04d}" / "item.json").read_text())


class PureFunctions(unittest.TestCase):
    def seg(self, start, end, text="x"):
        return {"start_s": start, "end_s": end, "text": text}

    def test_merge_joins_gaps_under_two_seconds_only(self):
        merged = rt.merge_segments([self.seg(0, 3, "a"), self.seg(4.9, 6, "b"), self.seg(8.0, 9, "c"), self.seg(20, 21, "d")])
        self.assertEqual([(m["start_s"], m["end_s"], m["text"]) for m in merged], [(0, 6, "a b"), (8.0, 9, "c"), (20, 21, "d")],
                         "a gap of exactly 2 s (6 to 8) is not merged")

    def test_merge_orders_and_keeps_the_longest_end(self):
        merged = rt.merge_segments([self.seg(5, 6, "late"), self.seg(0, 10, "long"), self.seg(2, 3, "inside")])
        self.assertEqual(len(merged), 1)
        self.assertEqual((merged[0]["start_s"], merged[0]["end_s"], merged[0]["text"]), (0, 10, "long inside late"))

    def test_clip_window_is_clamped_to_the_file(self):
        self.assertEqual(rt.clip_window(12, 17, 128), (7, 22))
        self.assertEqual(rt.clip_window(2, 4, 128), (0, 9))
        self.assertEqual(rt.clip_window(120, 125, 128), (115, 128))
        self.assertEqual(rt.clip_window(12, 17, None), (7, 22))
        self.assertEqual(rt.clip_window(200, 210, 128), (128, 128), "a segment past the end of the file gives an empty window, not a negative one")

    def test_frame_time_stays_inside_the_file(self):
        self.assertEqual(rt.frame_time(12, 128), 12)
        self.assertAlmostEqual(rt.frame_time(130, 128), 127.9)
        self.assertEqual(rt.frame_time(5, None), 5)

    def test_t_utc_is_anchor_plus_start(self):
        self.assertEqual(rt.utc_text(ANCHOR + 12), "2025-11-10T16:00:12Z")
        self.assertEqual(rt.utc_text(ANCHOR + 3661.9), "2025-11-10T17:01:01Z")

    def test_session_anchor(self):
        self.assertEqual(rt.session_anchor({"anchor_epoch": 5}), 5.0)
        self.assertEqual(rt.session_anchor({"clock_anchor_epoch": 6.5}), 6.5)
        with self.assertRaises(ValueError):
            rt.session_anchor({"anchor_epoch": "soon"})

    def test_logsource_screens_and_window(self):
        log = rt.LogSource("phone", PHONE_LOG)
        self.assertEqual(len(log.entries), 7, "the header and the wrapped line carry no epoch and are dropped")
        self.assertEqual([c for _, c in log.screens()], [f"{AUTHLAB}/.MainActivity", f"{AUTHLAB}/.PairingActivity", f"{AUTHLAB}/.ScanActivity"],
                         "`for user 0` after the component does not leak into the name")
        lines = log.window(ANCHOR + 12, ANCHOR + 21, (AUTHLAB, TOOLSLAB))
        self.assertEqual(len(lines), 3, "Pairing Displayed, the authlab line and the toolslab line; SomeNoise (t+10) and Unrelated (t+26) are out")
        self.assertEqual(log.window(ANCHOR + 12.5, ANCHOR + 12.5, (AUTHLAB,))[0].split()[0], f"{ANCHOR + 12}.500", "both window ends are inclusive")

    def test_window_keeps_the_apps_own_log_tags(self):
        log = rt.LogSource("phone", "\n".join([
            f"{ANCHOR + 5}.000  5000  5000 I PhoneAgent: phone connection door=pairing from=10.0.0.2",
            f"{ANCHOR + 6}.000  5000  5100 E JobSessions: ACP sessions are off: boom",
            f"{ANCHOR + 7}.000  5000  5000 I PhoneAgentX: a different tag",
            f"{ANCHOR + 8}.000  5000  5000 D Unrelated: not ours",
        ]))
        lines = log.window(ANCHOR, ANCHOR + 10, (AUTHLAB, TOOLSLAB))
        self.assertEqual(len(lines), 2)
        self.assertIn("phone connection door=pairing", lines[0])
        self.assertIn("JobSessions", lines[1])

    def test_screen_at_is_the_last_displayed_line_before_the_time(self):
        screens = rt.LogSource("phone", PHONE_LOG).screens()
        self.assertIsNone(rt.screen_at(screens, ANCHOR + 0.5))
        self.assertEqual(rt.screen_at(screens, ANCHOR + 12.0), f"{AUTHLAB}/.MainActivity")
        self.assertEqual(rt.screen_at(screens, ANCHOR + 12.5), f"{AUTHLAB}/.PairingActivity")
        self.assertEqual(rt.screen_at(screens, ANCHOR + 9999), f"{AUTHLAB}/.ScanActivity")

    def test_events_window_reads_seconds_and_milliseconds(self):
        lines, ids = rt.events_window({"acp-1": EVENTS, "acp-2": []}, ANCHOR + 7, ANCHOR + 22)
        self.assertEqual([json.loads(l)["n"] for l in lines], [1])
        self.assertEqual(ids, ["acp-1"])
        lines, _ = rt.events_window({"acp-1": EVENTS}, ANCHOR + 299, ANCHOR + 301)
        self.assertEqual([json.loads(l)["n"] for l in lines], [3])

    def test_table_cell_escapes_pipes_and_newlines(self):
        self.assertEqual(rt.table_cell("a | b\nc"), "a \\| b c")
        self.assertEqual(rt.table_cell(None), "")


class Triage(CaptureCase):
    def test_layout_merging_and_windows(self):
        tools = FakeTools()
        code, line, err = self.run_triage(tools)
        self.assertEqual(code, 0, err)
        self.assertEqual(sorted(p.name for p in (self.cap / "items").iterdir()), ["0001", "0002", "0003"], "the first two segments (1 s apart) are one item")
        for n in (1, 2, 3):
            self.assertEqual(sorted(p.name for p in (self.cap / "items" / f"{n:04d}").iterdir()),
                             ["clip.mkv", "events.jsonl", "frame.png", "item.json", "logcat.txt"])
        self.assertEqual(tools.transcribed, ["small"])
        self.assertEqual([t for name, t in tools.frame_files.items() if name.endswith("frame.png")], [12.0, 40.0, 120.0])
        self.assertEqual(tools.clips, [(7.0, 22.0), (35.0, 47.0), (115.0, 128.0)], "start-5 .. end+5, clamped to the 128 s file")
        self.assertEqual(line, "review-triage: 2025-11-10-phone-1: 3 items, 3 screens seen, 16 transcript words, anchor is an estimate (+/-2s)")
        self.assertEqual([r["text"] for r in rt.read_jsonl(self.cap / "transcript.jsonl")][0], "this is confusing")
        self.assertTrue((self.cap / "screen.mkv").exists(), "the video is kept without --delete-video")

    def test_one_frame_per_transcript_phrase_and_a_transcript_listing_them(self):
        tools = FakeTools()
        code, _, err = self.run_triage(tools)
        self.assertEqual(code, 0, err)
        self.assertEqual(sorted(p.name for p in (self.cap / "phrases").iterdir()), ["0001.png", "0002.png", "0003.png", "0004.png"],
                         "one per transcript row, not one per merged item")
        self.assertEqual({k: v for k, v in tools.frame_files.items() if k.startswith("phrases/")},
                         {"phrases/0001.png": 13.0, "phrases/0002.png": 16.0, "phrases/0003.png": 41.0, "phrases/0004.png": 122.5},
                         "each frame is taken at the phrase midpoint")
        text = (self.cap / "TRANSCRIPT.md").read_text()
        self.assertIn("Private: never leaves private-artifacts/", text)
        self.assertIn("+/-2 s", text)
        self.assertEqual(text.count("![](phrases/"), 4)
        for n, (said, clock) in enumerate((("this is confusing", "16:00:12"), ("why does it ask again", "16:00:15"),
                                           ("the wording | is odd", "16:00:40"), ("scan did nothing", "16:02:00")), 1):
            self.assertIn(f"## {n:04d} · ", text)
            self.assertIn(f"{clock} UTC", text)
            self.assertIn(said, text)
            self.assertIn(f"![](phrases/{n:04d}.png)", text)

    def test_a_phrase_frame_that_cannot_be_taken_is_missing_evidence(self):
        code, _, err = self.run_triage(FakeTools(fail_phrase="0002.png"))
        self.assertEqual(code, 1)
        self.assertIn("phrases/0002.png", err)
        self.assertFalse((self.cap / "phrases" / "0002.png").exists())
        self.assertTrue((self.cap / "phrases" / "0003.png").is_file(), "the other phrases still get their frames")
        self.assertNotIn("![](phrases/0002.png)", (self.cap / "TRANSCRIPT.md").read_text())

    def test_force_rebuilds_the_phrases(self):
        self.run_triage()
        (self.cap / "phrases" / "0009.png").write_bytes(b"stale")
        code, _, err = self.run_triage(force=True)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(list((self.cap / "phrases").iterdir())), 4)

    def test_item_json(self):
        self.run_triage()
        item = self.item(1)
        self.assertEqual(item, {
            "id": "2025-11-10-phone-1/0001", "t_rel_s": 12.0, "end_rel_s": 17.0, "t_utc": "2025-11-10T16:00:12Z", "t_error_bound_s": 2.0,
            "screen": f"{AUTHLAB}/.MainActivity", "acp_session_id": "acp-1",
            "said": "this is confusing why does it ask again", "kind": None, "status": "open",
            "evidence": {"frame": "items/0001/frame.png", "clip": "items/0001/clip.mkv", "logcat": "items/0001/logcat.txt",
                         "events": "items/0001/events.jsonl"},
        })
        second = self.item(2)
        self.assertEqual((second["t_utc"], second["screen"], second["acp_session_id"]),
                         ("2025-11-10T16:00:40Z", f"{AUTHLAB}/.PairingActivity", "acp-1"))
        self.assertEqual(self.item(3)["screen"], f"{AUTHLAB}/.ScanActivity")
        self.assertIsNone(self.item(3)["acp_session_id"])

    def test_logcat_window_both_devices_filtered(self):
        self.run_triage()
        text = (self.cap / "items" / "0001" / "logcat.txt").read_text().splitlines()
        # window = start-10 .. end+10 = t+2 .. t+27 (item 1 runs t+12 .. t+17)
        self.assertEqual(len(text), 4)
        self.assertEqual(sum(l.startswith("[phone]") for l in text), 3)
        self.assertEqual(sum(l.startswith("[tablet]") for l in text), 1)
        self.assertTrue(any("HostApp" in l for l in text))
        self.assertTrue(any("PairingActivity" in l for l in text), "a Displayed line is kept")
        self.assertFalse(any("SomeNoise" in l or "Unrelated" in l or "com.other.app" in l for l in text), "other tags and packages are filtered")
        self.assertFalse(any("MainActivity" in l for l in text), "the Displayed line at t+1.1 is before the window")

    def test_app_log_tags_reach_the_item_logcat(self):
        extra = (f"{ANCHOR + 14}.000  5000  5000 I PhoneAgent: phone connection door=pairing\n"
                 f"{ANCHOR + 14}.200  5000  5100 E JobSessions: ACP sessions are off\n"
                 f"{ANCHOR + 14}.400  5000  5000 D Unrelated: not ours\n")
        (self.cap / "phone-logcat.txt").write_text(PHONE_LOG + extra)
        self.run_triage()
        text = (self.cap / "items" / "0001" / "logcat.txt").read_text()
        self.assertIn("PhoneAgent: phone connection door=pairing", text)
        self.assertIn("JobSessions: ACP sessions are off", text)
        self.assertEqual(text.count("Unrelated"), 0)

    def write_tablet_review(self, with_tablet_log=True):
        (self.cap / "session.json").write_text(json.dumps({"device": "tablet", "anchor_epoch": ANCHOR}))
        (self.cap / "phone-logcat.txt").unlink()
        (self.cap / "tablet-logcat.txt").unlink()
        if with_tablet_log:
            (self.cap / "tablet-logcat.txt").write_text(
                f"{ANCHOR + 1}.000  4000  4000 I ActivityTaskManager: Displayed {TOOLSLAB}/.BoardActivity: +50ms\n"
                f"{ANCHOR + 30}.000  4000  4000 I ActivityTaskManager: Displayed {TOOLSLAB}/.DetailActivity: +50ms\n")

    def test_tablet_review_takes_its_screens_from_the_tablet_log(self):
        self.write_tablet_review()
        code, line, err = self.run_triage()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.item(1)["screen"], f"{TOOLSLAB}/.BoardActivity")
        self.assertEqual(self.item(2)["screen"], f"{TOOLSLAB}/.DetailActivity")
        self.assertNotIn("is missing", line)
        self.assertNotIn("phone-logcat.txt", err)

    def test_phone_review_keeps_using_the_phone_log(self):
        (self.cap / "session.json").write_text(json.dumps({"device": "phone", "anchor_epoch": ANCHOR}))
        self.run_triage()
        self.assertEqual(self.item(1)["screen"], f"{AUTHLAB}/.MainActivity", "the tablet's own Displayed lines do not replace the phone's")

    def test_missing_screen_log_is_said_in_the_summary(self):
        self.write_tablet_review(with_tablet_log=False)
        code, line, err = self.run_triage()
        self.assertEqual(code, 0, err)
        self.assertIn("tablet-logcat.txt is missing so no item has a screen", line)
        self.assertIsNone(self.item(1)["screen"])
        shutil.rmtree(self.cap / "items")
        (self.cap / "session.json").write_text(json.dumps({"anchor_epoch": ANCHOR}))
        _, line, _ = self.run_triage()
        self.assertIn("phone-logcat.txt is missing so no item has a screen", line)

    def test_events_window_per_item(self):
        self.run_triage()
        first = (self.cap / "items" / "0001" / "events.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(l)["n"] for l in first], [1])
        second = (self.cap / "items" / "0002" / "events.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(l)["n"] for l in second], [2])
        self.assertEqual((self.cap / "items" / "0003" / "events.jsonl").read_text(), "")

    def test_no_host_events_dir_means_no_events_file(self):
        shutil.rmtree(self.cap / "host-events")
        self.run_triage()
        self.assertFalse((self.cap / "items" / "0001" / "events.jsonl").exists())
        self.assertNotIn("events", self.item(1)["evidence"])
        self.assertIsNone(self.item(1)["acp_session_id"])

    def test_feedback_md_rows(self):
        self.run_triage()
        lines = (self.cap / "FEEDBACK.md").read_text().splitlines()
        rows = [l for l in lines if l.startswith("| 2025")]
        self.assertEqual(lines[0], "# Feedback: 2025-11-10-phone-1")
        self.assertIn("| id | t_utc | screen | said | kind | status |", lines)
        self.assertIn("Times are wall-clock estimates, good to +/-2 s (the stated bound of the clock anchor, not a measurement).", lines)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0], f"| 2025-11-10-phone-1/0001 | 2025-11-10T16:00:12Z | {AUTHLAB}/.MainActivity | "
                                  "this is confusing why does it ask again |  | open |")
        self.assertIn("the wording \\| is odd", rows[1])

    def test_silent_audio_gives_an_empty_transcript_and_no_items(self):
        tools = FakeTools(audio="silent")
        code, line, err = self.run_triage(tools)
        self.assertEqual(code, 0)
        self.assertIn("a silent audio track", err)
        self.assertEqual(tools.transcribed, [])
        self.assertEqual((self.cap / "transcript.jsonl").read_text(), "")
        self.assertFalse((self.cap / "items").exists())
        self.assertEqual(line, "review-triage: 2025-11-10-phone-1: 0 items, 0 screens seen, 0 transcript words, anchor is an estimate (+/-2s)")
        self.assertNotIn("| 2025", (self.cap / "FEEDBACK.md").read_text())

    def test_missing_audio_track_is_said_plainly(self):
        _, _, err = self.run_triage(FakeTools(audio="missing"))
        self.assertIn("no audio track", err)

    def test_existing_items_need_force(self):
        self.run_triage()
        (self.cap / "items" / "0001" / "item.json").write_text('{"kind": "bug"}')
        code, line, err = self.run_triage()
        self.assertEqual(code, 2)
        self.assertIn("--force", err)
        self.assertIsNone(line)
        self.assertEqual(json.loads((self.cap / "items" / "0001" / "item.json").read_text()), {"kind": "bug"}, "the edit survives the refusal")
        code, _, _ = self.run_triage(force=True)
        self.assertEqual(code, 0)
        self.assertIsNone(self.item(1)["kind"])

    def test_reuse_transcript_skips_the_model(self):
        (self.cap / "transcript.jsonl").write_text(json.dumps({"start_s": 3, "end_s": 4, "text": "by hand"}) + "\n")
        tools = FakeTools()
        code, line, _ = self.run_triage(tools, reuse_transcript=True)
        self.assertEqual((code, tools.transcribed), (0, []))
        self.assertEqual(self.item(1)["said"], "by hand")
        self.assertIn("1 items", line)

    def test_model_override_reaches_the_transcriber(self):
        tools = FakeTools()
        self.run_triage(tools, model="/models/small-int8")
        self.assertEqual(tools.transcribed, ["/models/small-int8"])

    def write_session(self, **fields):
        (self.cap / "session.json").write_text(json.dumps(dict({"serial": "PHONE", "anchor_epoch": ANCHOR}, **fields)))

    def test_an_anchor_epoch_in_session_json_is_enough(self):
        self.write_session()
        code, line, err = self.run_triage()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.item(1)["t_utc"], "2025-11-10T16:00:12Z")
        self.assertNotIn("by hand", line)

    def test_a_legacy_calibration_field_neither_gates_nor_matters(self):
        self.write_session(anchor_calibrated=False)
        code, _, err = self.run_triage()
        self.assertEqual(code, 0, err)

    def test_items_carry_the_error_bound_from_session_json(self):
        self.write_session(anchor_error_bound_s=3.5)
        code, line, err = self.run_triage()
        self.assertEqual(code, 0, err)
        for n in (1, 2, 3):
            self.assertEqual(self.item(n)["t_error_bound_s"], 3.5)
        self.assertIn("Times are wall-clock estimates, good to +/-3.5 s", (self.cap / "FEEDBACK.md").read_text())
        self.assertTrue(line.endswith("anchor is an estimate (+/-3.5s)"), line)

    def test_the_error_bound_defaults_when_the_session_lacks_it(self):
        self.write_session()
        self.run_triage()
        self.assertEqual(self.item(1)["t_error_bound_s"], rt.ANCHOR_ERROR_BOUND_S)
        self.assertEqual(rt.ANCHOR_ERROR_BOUND_S, 2.0)
        self.assertEqual(rt.session_error_bound({"anchor_error_bound_s": "lots"}), 2.0)
        self.assertEqual(rt.session_error_bound({"anchor_error_bound_s": True}), 2.0)
        self.assertEqual(rt.session_error_bound({"anchor_error_bound_s": -1}), 2.0)

    def test_the_summary_says_the_anchor_is_an_estimate(self):
        _, line, _ = self.run_triage()
        self.assertIn("anchor is an estimate (+/-2s)", line)
        self.assertNotRegex(line, r"(?i)calibrat|exact|measured")

    def test_anchor_offset_adds_to_the_estimate(self):
        code, line, err = self.run_triage(anchor_offset=2.5)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.item(1)["t_utc"], "2025-11-10T16:00:14Z", "12 s into the video + 2.5 s correction on the estimate")
        self.assertIn("corrected by hand", line)
        self.assertIn("anchor is an estimate (+/-2s)", line)
        self.assertEqual(self.item(1)["t_error_bound_s"], 2.0)

    def test_anchor_epoch_replaces_the_estimate(self):
        code, line, err = self.run_triage(anchor_epoch=ANCHOR + 100)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.item(1)["t_utc"], "2025-11-10T16:01:52Z")
        self.assertIn("by hand", line)

    def test_anchor_epoch_stands_in_for_a_session_without_one(self):
        (self.cap / "session.json").write_text("{}")
        code, _, err = self.run_triage(anchor_epoch=ANCHOR)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.item(1)["t_error_bound_s"], 2.0)

    def test_session_without_anchor_is_refused(self):
        (self.cap / "session.json").write_text("{}")
        tools = FakeTools()
        code, line, err = self.run_triage(tools)
        self.assertEqual(code, 2)
        self.assertIsNone(line)
        self.assertIn("no clock anchor", err)
        self.assertFalse((self.cap / "items").exists())
        self.assertFalse((self.cap / "FEEDBACK.md").exists())
        self.assertEqual(tools.transcribed, [], "the refusal comes before any transcription")

    def test_anchor_offset_and_epoch_cannot_be_combined(self):
        code, _, err = self.run_triage(anchor_offset=1.0, anchor_epoch=ANCHOR)
        self.assertEqual(code, 2)
        self.assertIn("cannot be combined", err)

    def test_missing_tool_is_exit_4(self):
        class NoFfmpeg(FakeTools):
            def audio_state(self, video):
                raise rt.ToolError("ffprobe not found on PATH (set FFPROBE_BIN to its full path)")

        code, _, err = self.run_triage(NoFfmpeg())
        self.assertEqual(code, 4)
        self.assertIn("ffprobe not found", err)


class DeleteVideo(CaptureCase):
    def test_delete_video_never_deletes_it_and_prints_the_manual_command_and_the_reasons(self):
        code, line, err = self.run_triage(delete_video=True)
        self.assertEqual(code, 0)
        self.assertTrue((self.cap / "screen.mkv").exists())
        self.assertNotIn("video deleted", line)
        self.assertIn(f"rm {self.cap / 'screen.mkv'}", err)
        self.assertIn("safe only when", err)
        self.assertIn("not safe when", err)
        self.assertIn("checked now: every item and phrase has its picture", err)

    def test_delete_video_after_a_failed_clip_keeps_it_and_says_it_is_not_safe(self):
        code, _, err = self.run_triage(FakeTools(fail_clip=True), delete_video=True)
        self.assertEqual(code, 1)
        self.assertTrue((self.cap / "screen.mkv").exists())
        self.assertIn("not safe now: some evidence could not be extracted", err)
        self.assertIn("evidence_errors", self.item(1))

    def test_evidence_failure_without_the_flag_is_exit_1(self):
        code, _, _ = self.run_triage(FakeTools(fail_clip=True))
        self.assertEqual(code, 1)
        self.assertTrue((self.cap / "screen.mkv").exists())

    def test_verify_items_rejects_an_empty_file(self):
        self.run_triage()
        items = [self.item(n) for n in (1, 2, 3)]
        rt.verify_items(self.cap, items)
        (self.cap / "items" / "0002" / "frame.png").write_bytes(b"")
        with self.assertRaises(rt.Refused):
            rt.verify_items(self.cap, items)

    def test_refused_when_a_phrase_frame_is_missing(self):
        code, _, err = self.run_triage(FakeTools(fail_phrase="0003.png"), delete_video=True)
        self.assertEqual(code, 1)
        self.assertIn("not safe now", err)
        self.assertTrue((self.cap / "screen.mkv").exists())

    def test_verify_phrases_names_the_missing_or_empty_frame(self):
        self.run_triage()
        rt.verify_phrases(self.cap, 4)
        (self.cap / "phrases" / "0004.png").write_bytes(b"")
        with self.assertRaises(rt.Refused) as caught:
            rt.verify_phrases(self.cap, 4)
        self.assertIn("phrases/0004.png", str(caught.exception))
        (self.cap / "phrases" / "0002.png").unlink()
        with self.assertRaises(rt.Refused) as caught:
            rt.verify_phrases(self.cap, 4)
        self.assertIn("phrases/0002.png", str(caught.exception))


class ShotsStep(CaptureCase):
    """review-shots process after the transcript when the capture ran with --shots, and the video's deletion waiting for the owner's answer."""

    def test_a_capture_without_shots_makes_no_sheet(self):
        code, line, _ = self.run_triage()
        self.assertEqual(code, 0)
        self.assertFalse((self.cap / "SHOTS.md").exists())
        self.assertFalse((self.cap / "shots").exists())

    def test_a_capture_with_a_shots_directory_gets_its_sheet(self):
        (self.cap / "shots" / "ring").mkdir(parents=True)
        code, line, err = self.run_triage()
        self.assertEqual(code, 0, err)
        self.assertTrue((self.cap / "SHOTS.md").is_file())
        self.assertTrue((self.cap / "shots-sheet.html").is_file())

    def test_no_shots_skips_the_step_even_when_the_directory_exists(self):
        (self.cap / "shots").mkdir()
        code, _, _ = self.run_triage(shots=False)
        self.assertEqual(code, 0)
        self.assertFalse((self.cap / "SHOTS.md").exists())

    def test_a_failure_of_the_shots_step_does_not_lose_the_items(self):
        (self.cap / "shots").mkdir()
        (self.cap / "session.json").write_text(json.dumps({"serial": "PHONE", "anchor_epoch": ANCHOR}))
        import review_shots_post as post
        real, post.process = post.process, lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
        self.addCleanup(setattr, post, "process", real)
        code, _, err = self.run_triage()
        self.assertEqual(code, 1)
        self.assertIn("could not be made", err)
        self.assertTrue((self.cap / "FEEDBACK.md").is_file())


CODE = "4/0AeaYSHDxyz1234567890abcdefABCDEFG-hij"  # what a pasted Google authorization code looks like


class TimelineTest(CaptureCase):
    """TIMELINE.md: one sorted table of the logcat lines of both devices, the host's polled sources and the transcript, redacted, with the
    video time and the wall time; and the timer burned into the stills and clips."""

    def setUp(self):
        super().setUp()
        (self.cap / "session.json").write_text(json.dumps({"serial": "PHONE", "anchor_epoch": ANCHOR, "anchor_error_bound_s": 2.0,
                                                           "record_started_epoch": ANCHOR - 1}))
        (self.cap / "phone-logcat.txt").write_text(
            f"{ANCHOR - 600}.000  1  1 I PbaDebug: link GET /v1/accounts -> 200 3ms in=0B out=10B\n"  # history: before the capture started
            f"{ANCHOR + 14}.000  1  1 I PbaDebug: link POST /v1/logins/ab12../input -> 409 41ms in=44B out=60B\n"
            f"{ANCHOR + 15}.000  1  1 D Noise: not the app's\n"
            f"{ANCHOR + 16}.000  1  1 D PhoneAgent: callback http://localhost:1455/cb?code={CODE}&state=zz and pasted {CODE}\n")
        (self.cap / "tablet-logcat.txt").write_text(f"{ANCHOR + 14}.200  2  2 I PbaDebug: host POST /v1/logins/ab12../input -> 409 5ms busy=job\n")
        events = [rt.tl.make_event(ANCHOR + 13.0, "login pty", "01234567| Paste code here if prompted > <redacted>"),
                  rt.tl.make_event(ANCHOR + 13.5, "login pty", f"01234567| echo {CODE}"),  # a capture that let one through: the triage redacts again
                  rt.tl.make_event(ANCHOR + 14.4, "host state", "session 01234567: state=failed exit_code=1")]
        (self.cap / "debug-events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))

    def timeline(self, **kw):
        code, _, err = self.run_triage(**kw)
        self.assertEqual(code, 0, err)
        return (self.cap / "TIMELINE.md").read_text()

    def rows(self, text):
        return [[cell.strip() for cell in line.strip("|").split(" | ")] for line in text.splitlines() if line.startswith("| ") and "---" not in line][1:]

    def test_one_sorted_table_with_both_devices_the_host_and_the_transcript(self):
        text = self.timeline()
        rows = self.rows(text)
        times = [row[0] for row in rows]
        self.assertEqual(times, sorted(times))
        by_source = [row[2] for row in rows]
        self.assertEqual(set(by_source), {"phone", "tablet", "login pty", "host state", "transcript"})
        self.assertEqual(by_source.count("transcript"), 4)
        # "he said X at 00:12" next to what the sign-in's terminal printed, what the phone asked and what the host answered
        lines = [f"{row[1]} {row[2]} {row[3]}" for row in rows]
        said = next(i for i, line in enumerate(lines) if "he said: \"this is confusing\"" in line)
        self.assertEqual(lines[said:said + 6], [
            '00:12.0 transcript he said: "this is confusing"',
            "00:13.0 login pty 01234567\\| Paste code here if prompted > <redacted>",
            "00:13.5 login pty 01234567\\| echo 4/<redacted>",
            "00:14.0 phone link POST /v1/logins/ab12../input -> 409 41ms in=44B out=60B",
            "00:14.2 tablet host POST /v1/logins/ab12../input -> 409 5ms busy=job",
            "00:14.4 host state session 01234567: state=failed exit_code=1"])
        self.assertNotIn("history", text)

    def test_the_header_says_what_the_times_are(self):
        text = self.timeline()
        self.assertIn("# Timeline: 2025-11-10-phone-1", text)
        self.assertIn("+/-2 s", text)
        self.assertIn("| wall (UTC) | video | source | line |", text)
        self.assertIn("never leaves private-artifacts", text)

    def test_a_pasted_code_does_not_survive_in_the_timeline_nor_in_the_item_logs(self):
        self.timeline()
        everything = "".join(path.read_text(errors="replace") for path in self.cap.rglob("*") if path.is_file() and path.suffix in (".md", ".txt", ".json", ".jsonl")
                             and path.name not in ("phone-logcat.txt", "debug-events.jsonl"))  # those two are the inputs, as an older capture left them
        self.assertNotIn(CODE, everything)
        self.assertNotIn("0AeaYSHDxyz1234567890", everything)
        self.assertIn("code=<redacted>", (self.cap / "TIMELINE.md").read_text())

    def test_the_capture_start_cuts_the_logcat_history_away(self):
        text = self.timeline()
        self.assertNotIn("link GET /v1/accounts -> 200 3ms", text)

    def test_a_transcript_phrase_is_redacted_too(self):
        rows = [{"start_s": 5.0, "end_s": 6.0, "text": f"the code is {CODE} right"}]
        code, _, err = self.run_triage(FakeTools(rows=rows))
        self.assertEqual(code, 0, err)
        self.assertNotIn(CODE, (self.cap / "TIMELINE.md").read_text())

    def test_a_capture_without_debug_events_still_gets_a_timeline_and_says_why(self):
        (self.cap / "debug-events.jsonl").unlink()
        text = self.timeline()
        self.assertIn("No debug-events.jsonl", text)
        self.assertEqual({row[2] for row in self.rows(text)}, {"phone", "tablet", "transcript"})

    def test_no_transcript_still_gives_the_followed_lines(self):
        code, _, err = self.run_triage(FakeTools(rows=[]))
        self.assertEqual(code, 0, err)
        self.assertNotIn("transcript", {row[2] for row in self.rows((self.cap / "TIMELINE.md").read_text())})

    def test_the_stamp_reaches_the_tools_and_the_video_time_follows_a_hand_corrected_anchor(self):
        tools = FakeTools()
        code, _, err = self.run_triage(tools, anchor_offset=3.0)
        self.assertEqual(code, 0, err)
        self.assertEqual(tools.stamp, (ANCHOR + 3.0, 2.0))
        rows = self.rows((self.cap / "TIMELINE.md").read_text())
        tablet = next(row for row in rows if row[2] == "tablet")
        self.assertEqual(tablet[1], "00:11.2")  # 14.2 s after the old anchor, 3 s later anchor
        said = next(row for row in rows if row[2] == "transcript")
        self.assertEqual(said[1], "00:12.0")  # his words are at 12.0 s in the file, whatever the anchor

    def test_a_capture_against_a_fake_host_expects_no_tablet_log(self):
        (self.cap / "session.json").write_text(json.dumps({"serial": "PHONE", "anchor_epoch": ANCHOR, "debug_log": {"host_log": "fake-host.log"}}))
        (self.cap / "tablet-logcat.txt").unlink()
        code, _, err = self.run_triage()
        self.assertEqual(code, 0, err)
        self.assertNotIn("tablet-logcat.txt is missing", err)

    def test_the_measured_clock_offsets_move_each_devices_lines_onto_the_workstations_clock(self):
        session = json.loads((self.cap / "session.json").read_text())
        session["debug_log"] = {"clock_offsets": {"phone": {"offset_s": 0.5, "uncertainty_s": 0.02}, "tablet": None}}
        (self.cap / "session.json").write_text(json.dumps(session))
        rows = self.rows(self.timeline())
        phone = next(row for row in rows if row[2] == "phone" and "409 41ms" in row[3])
        tablet = next(row for row in rows if row[2] == "tablet")
        self.assertEqual((phone[1], tablet[1]), ("00:14.5", "00:14.2"))  # the phone 0.5 s on; the tablet, with no offset measured, as logged

    def test_without_the_rules_nothing_is_written(self):
        class Broken:
            def __init__(self):
                raise rt.tl.RedactionUnavailable("rules missing (test)")
        real, rt.tl.Redactor = rt.tl.Redactor, Broken
        self.addCleanup(setattr, rt.tl, "Redactor", real)
        code, _, err = self.run_triage()
        self.assertEqual(code, 4)
        self.assertIn("TIMELINE.md must not be written unredacted", err)
        self.assertFalse((self.cap / "TIMELINE.md").exists())
        self.assertFalse((self.cap / "items").exists())

    def test_item_logs_are_redacted_even_when_the_capture_left_raw_logcat(self):
        self.run_triage()
        text = (self.cap / "items" / "0002" / "logcat.txt").read_text()
        self.assertNotIn(CODE, text)


class BurnedTimer(unittest.TestCase):
    """The ffmpeg command lines the real Tools builds: a stamp makes a still carry its timer and a clip a re-encode; no stamp is the old behaviour."""

    class Recorder(rt.Tools):
        def __init__(self):
            super().__init__({"PATH": "/usr/bin"})
            self.commands = []

        def _bin(self, name, override):
            return name

        def _run(self, cmd, **kw):
            self.commands.append(cmd)
            pathlib.Path(cmd[-1]).write_bytes(b"x")
            return subprocess.CompletedProcess(cmd, 0, "", "")

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_a_stamped_still_scales_then_burns_the_video_time_and_the_wall_time(self):
        tools = self.Recorder()
        tools.stamp = (ANCHOR, 2.0)
        tools.frame("v.mkv", 83.4, self.tmp / "f.png")
        vf = tools.commands[0][tools.commands[0].index("-vf") + 1]
        self.assertIn("scale='min(720,iw)':-2,drawtext=text='v 01\\:23.4  w 16\\:01\\:23.4Z  +/-2s'", vf)

    def test_a_stamped_clip_is_reencoded_and_reads_the_frame_clock(self):
        tools = self.Recorder()
        tools.stamp = (ANCHOR, 2.0)
        tools.clip("v.mkv", 7.0, 22.0, self.tmp / "c.mkv")
        cmd = tools.commands[0]
        self.assertNotIn("copy", cmd)
        self.assertIn("libx264", cmd)
        self.assertIn("libopus", cmd)
        vf = cmd[cmd.index("-vf") + 1]
        self.assertIn("%{pts\\:hms\\:7.000}", vf)
        self.assertIn(f"%{{pts\\:gmtime\\:{ANCHOR + 7:.3f}", vf)
        self.assertEqual(cmd[cmd.index("-t") + 1], "15.000")

    def test_without_a_stamp_the_still_and_the_clip_are_what_they_were(self):
        tools = self.Recorder()
        tools.frame("v.mkv", 1.0, self.tmp / "f.png")
        tools.clip("v.mkv", 1.0, 5.0, self.tmp / "c.mkv")
        self.assertEqual(tools.commands[0][tools.commands[0].index("-vf") + 1], "scale='min(720,iw)':-2")
        self.assertIn("copy", tools.commands[1])
        self.assertNotIn("-vf", tools.commands[1])


class Entry(unittest.TestCase):
    def test_not_a_capture_dir_exits_non_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            done = subprocess.run([sys.executable, str(SCRIPT), tmp], capture_output=True, text=True)
            self.assertEqual(done.returncode, 2)
            self.assertIn("not a capture directory", done.stderr)
            (pathlib.Path(tmp) / "session.json").write_text("{}")
            self.assertFalse(rt.is_capture_dir(tmp), "session.json alone is not enough")

    def test_script_is_executable(self):
        self.assertTrue(os.access(SCRIPT, os.X_OK))


class WhisperPython(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="review-triage-py-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def fake_python(self, name, code):
        path = self.tmp / name
        path.write_text(f"#!/bin/sh\nexit {code}\n")
        path.chmod(0o755)
        return str(path)

    def test_the_named_python_wins_when_it_imports(self):
        good = self.fake_python("venv-python", 0)
        self.assertEqual(rt.Tools({"WHISPER_PYTHON": good, "PATH": os.environ["PATH"]}).whisper_python(), good)

    def test_falls_back_to_sys_executable_with_a_warning(self):
        bad, good = self.fake_python("bad", 1), self.fake_python("good", 0)
        err = io.StringIO()
        with mock.patch.object(sys, "executable", good), contextlib.redirect_stderr(err):
            self.assertEqual(rt.Tools({"WHISPER_PYTHON": bad}).whisper_python(), good)
        self.assertIn("not importable", err.getvalue())

    def test_neither_working_is_a_plain_error(self):
        bad = self.fake_python("bad", 1)
        with mock.patch.object(sys, "executable", bad), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(rt.ToolError) as caught:
                rt.Tools({"WHISPER_PYTHON": str(self.tmp / "missing")}).whisper_python()
        self.assertIn("WHISPER_PYTHON", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
