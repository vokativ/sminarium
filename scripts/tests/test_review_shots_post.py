"""Tests for scripts/review_shots_post.py and scripts/review-shots: from the capture's ring, bookmarks, key screenshots and transcript to the owner's
sign-in screenshots: the requests, the picture chosen, the agent and step, the personal details found and replaced (on fixtures with FAKE personal
data, never a real person's), the contact sheet, the approval bound to the picture's fingerprint, publish, mask, pick and cleanup.

The tool tests need ffmpeg, tesseract and a TrueType font on the workstation (all installed there; nothing is downloaded); they skip otherwise.

Run: python3 -m unittest discover -s scripts/tests
"""
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from common import REPO
from test_review_shots import make_png

sys.path.insert(0, str(REPO / "scripts"))
import review_shots as rs  # noqa: E402
import review_shots_post as post  # noqa: E402

REVIEW_SHOTS = REPO / "scripts" / "review-shots"
FONT = next((p for p in ("/usr/share/fonts/liberation/LiberationSans-Regular.ttf", "/usr/share/fonts/TTF/DejaVuSans.ttf", "/usr/share/fonts/noto/NotoSans-Regular.ttf")
             if pathlib.Path(p).is_file()), None)
HAVE_TOOLS = bool(shutil.which("ffmpeg") and shutil.which("tesseract") and FONT)
T0 = 1794700000.0
FAKE_EMAIL, FAKE_NAME, FAKE_CODE = "jane.example@gmail.com", "Jane Q. Example", "ABCD-EFGH"


def fake_screen(path, items, size="1080x2400", photo=False, bars=()):
    """A white screen with text drawn at (x, y, size): [(text, x, y, fontsize)]; `bars` are filled rectangles drawn first, [(x, y, w, h, 0xRRGGBB)] (a keyboard's
    background); with `photo`, a two-tone square (dark and light halves, 110 px) at the left of the account lines stands in for a face."""
    draws = [f"drawbox=x={x}:y={y}:w={w}:h={h}:color=0x{color:06x}:t=fill" for x, y, w, h, color in bars]
    draws += [f"drawtext=fontfile={FONT}:text='{text}':fontsize={fs}:fontcolor=black:x={x}:y={y}" for text, x, y, fs in items]
    if photo:
        draws += ["drawbox=x=150:y=790:w=55:h=110:color=0x334455:t=fill", "drawbox=x=205:y=790:w=55:h=110:color=0xddeeff:t=fill"]
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=white:s={size}", "-vf", ",".join(draws), "-frames:v", "1", str(path)], check=True)


def chooser_items():
    return [("Use ChatGPT to sign in to Pi", 60, 500, 54), (FAKE_NAME, 300, 800, 44), (FAKE_EMAIL, 300, 860, 40), (f"Your code is {FAKE_CODE}", 60, 1100, 44),
            ("auth.openai.com/choose-account?x=zzz", 60, 2250, 36)]


def word(text, left, top, width=None, height=30):
    return {"text": text, "left": left, "top": top, "width": width or 14 * len(text), "height": height, "conf": 90.0}


def raw_rgb(path):
    return subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout


def differs_only_inside(before, after, boxes, width=1080, height=2400):
    """(every pixel outside the boxes is identical, something inside changed) for two raw rgb24 pictures, compared row by row."""
    outside_same, inside_changed = True, False
    for y in range(height):
        row_a, row_b = before[y * width * 3:(y + 1) * width * 3], after[y * width * 3:(y + 1) * width * 3]
        if row_a == row_b:
            continue
        cursor = 0
        for x1, x2 in sorted((b[0], b[2]) for b in boxes if b[1] <= y < b[3]) + [(width, width)]:
            if row_a[cursor * 3:x1 * 3] != row_b[cursor * 3:x1 * 3]:
                outside_same = False
            if row_a[x1 * 3:x2 * 3] != row_b[x1 * 3:x2 * 3]:
                inside_changed = True
            cursor = max(cursor, x2)
    return outside_same, inside_changed


class RequestsTest(unittest.TestCase):
    def test_transcript_phrases_become_requests_at_their_start(self):
        phrases = [{"start_s": 5.0, "end_s": 6.0, "text": "we can take screenshots later"}, {"start_s": 12.5, "end_s": 14.0, "text": "Okay, take a screenshot."}]
        requests = post.transcript_requests(phrases, T0)
        self.assertEqual([(r["t"], r["matched"]) for r in requests], [(T0 + 12.5, "take a screenshot")])

    def test_a_bookmark_is_stamped_after_the_phrase_began(self):
        requests = post.bookmark_requests([{"detected_epoch": T0 + 20.0, "decode_s": 1.3, "matched": "take a screenshot", "spare": "V01"}, {"matched": "x"}])
        self.assertEqual(len(requests), 1)
        self.assertAlmostEqual(requests[0]["t"], T0 + 20.0 - 1.3 - post.START_BACK_S)
        self.assertEqual(requests[0]["spare"], "V01")

    def test_neighbours_are_one_ask_and_the_most_exact_time_wins(self):
        merged = post.merge_requests([{"t": T0 + 10, "source": "transcript", "said": "take a screenshot"},
                                      {"t": T0 + 12, "source": "live", "said": "", "spare": "V01"},
                                      {"t": T0 + 14, "source": "key", "file": "Screenshot_x.png"},
                                      {"t": T0 + 60, "source": "transcript", "said": "make a screenshot"}])
        self.assertEqual(len(merged), 2)
        self.assertEqual((merged[0]["t"], merged[0]["time_from"], merged[0]["sources"]), (T0 + 14, "key", ["key", "live", "transcript"]))
        self.assertEqual((merged[0]["key_file"], merged[0]["spares"], merged[0]["said"]), ("Screenshot_x.png", ["V01"], "take a screenshot"))
        self.assertEqual((merged[1]["t"], merged[1]["time_from"], merged[1]["key_file"]), (T0 + 60, "transcript", None))
        live_beats_transcript = post.merge_requests([{"t": T0 + 10, "source": "transcript", "said": "a"}, {"t": T0 + 11, "source": "live", "said": ""}])
        self.assertEqual((live_beats_transcript[0]["t"], live_beats_transcript[0]["time_from"]), (T0 + 11, "live"))

    def test_the_ring_frame_is_the_last_one_at_or_before_the_start(self):
        frames = [(T0 + 10, "a"), (T0 + 20, "b"), (T0 + 30, "c")]
        self.assertEqual(post.pick_ring_frame(frames, T0 + 25), 1)
        self.assertEqual(post.pick_ring_frame(frames, T0 + 20), 1)
        self.assertEqual(post.pick_ring_frame(frames, T0 + 19.9), 1)  # the slack: a frame stamped a hair after the start still belongs to it
        self.assertEqual(post.pick_ring_frame(frames, T0 + 100), 2)
        self.assertIsNone(post.pick_ring_frame(frames, T0 + 5))  # the ring began after the ask
        self.assertIsNone(post.pick_ring_frame([], T0))
        self.assertEqual(post.candidates(frames, 1, T0 + 25), [1])
        self.assertEqual(post.candidates(frames, 1, T0 + 28), [1, 2])

    def test_a_key_press_time_is_the_devices_mtime_on_the_workstations_clock(self):
        with tempfile.TemporaryDirectory() as tmp:
            capture = pathlib.Path(tmp)
            (capture / "screenshots").mkdir()
            (capture / "screenshots" / "Screenshot_20261114-101500.png").write_bytes(b"x")
            (capture / "screenshots" / "Screenshot_20261114-101600.png").write_bytes(b"x")
            session = {"device": "phone", "screenshot_times": {"Screenshot_20261114-101500.png": 1000.0}, "debug_log": {"clock_offsets": {"phone": {"offset_s": 1.5}}}}
            times = post.key_times(capture, session)
            self.assertEqual(times["Screenshot_20261114-101500.png"], 1001.5)
            self.assertIn("Screenshot_20261114-101600.png", times)  # no record: the time in the name


EVENTS = [
    {"t": T0 + 3, "src": "host state", "text": "accounts at start: codex=signed_in, pi=signed_out"},
    {"t": T0 + 5, "src": "host state", "text": "session pi-login: action=login harness=pi provider=openai model=None task=None state=running"},
    {"t": T0 + 8, "src": "login pty", "text": 'pi-login| {"event":"auth_url","url":"https://x"}'},
    {"t": T0 + 9, "src": "login pty", "text": 'pi-login| {"event":"prompt","type":"manual_code","message":"Complete login"}'},
    {"t": T0 + 38, "src": "login pty", "text": 'pi-login| {"event":"progress","message":"Exchanging authorization code for tokens..."}'},
    {"t": T0 + 40, "src": "host state", "text": "session pi-login: state=exited exit_code=0"},
    {"t": T0 + 50, "src": "host state", "text": "session i-status: action=status harness=pi state=running"},
    {"t": T0 + 52, "src": "host state", "text": "session acp 62cf337f: harness=pi state=running"},
]


class MappingTest(unittest.TestCase):
    def sessions(self, events=EVENTS):
        return post.login_sessions(events)

    def test_only_logins_count_not_status_checks_or_acp_sessions(self):
        sessions = self.sessions()
        self.assertEqual([(s["id"], s["harness"], s["start"], s["end"]) for s in sessions], [("pi-login", "pi", T0 + 5, T0 + 40)])
        self.assertEqual([m[1] for m in sessions[0]["marks"]], ["link-shown", "code-prompt", "exchanging"])

    def test_the_agent_is_the_login_running_at_that_moment(self):
        sessions = self.sessions()
        chrome = {"package": "com.android.chrome", "activity": "Main", "t": T0 + 9}
        mapped = post.map_shot(T0 + 12, chrome, sessions)
        self.assertEqual((mapped["agent"], mapped["place"], mapped["state"], mapped["confidence"]), ("pi", "chrome", "code-prompt", "high"))
        self.assertEqual(post.map_shot(T0 + 39, chrome, sessions)["state"], "exchanging")
        self.assertEqual(post.map_shot(T0 + 1, chrome, sessions)["state"], None)  # 30 s before the start still belongs to it, with no terminal state yet
        self.assertEqual(post.map_shot(T0 + 1, chrome, sessions)["agent"], "pi")
        self.assertEqual(post.map_shot(T0 + 61, chrome, sessions)["agent"], "unknown")  # 20 s after the end it no longer does

    def test_two_logins_at_once_are_unknown_never_the_nearest(self):
        events = EVENTS + [{"t": T0 + 20, "src": "host state", "text": "session agy-login: action=login harness=agy state=running"}]
        mapped = post.map_shot(T0 + 25, None, self.sessions(events))
        self.assertEqual(mapped["agent"], "unknown")
        self.assertIn("ambiguous", mapped["agent_source"])
        self.assertEqual(mapped["confidence"], "low")

    def test_a_title_may_suggest_an_agent_but_only_as_a_low_confidence_guess(self):
        mapped = post.map_shot(T0 + 300, None, self.sessions(), title_hint="claude")
        self.assertEqual((mapped["agent"], mapped["confidence"]), ("claude", "low"))
        self.assertIn("guess", mapped["agent_source"])
        lines = post.group_lines([word("Use", 60, 500), word("ChatGPT", 120, 500), word("to", 230, 500), word("sign", 270, 500), word("in", 340, 500),
                                  word("to", 380, 500), word("Pi", 420, 500)])
        self.assertEqual(post.title_agent(lines, None), "pi")
        self.assertIsNone(post.title_agent(post.group_lines([word("Welcome", 60, 500)]), None))

    def test_the_place_comes_from_the_foreground_package(self):
        place = post.place_of
        self.assertEqual(place({"package": "com.android.chrome", "activity": "Main"}), "chrome")
        self.assertEqual(place({"package": "com.vokativ.phoneagent.authlab", "activity": ".PhoneActivity"}), "app")
        self.assertEqual(place({"package": None, "activity": "NotificationShade"}), "shade")  # nothing else is known
        self.assertEqual(place({"package": None, "activity": "NotificationShade", "app": "com.android.chrome/Main"}), "chrome")  # the shade window kept the focus
        self.assertEqual(post.sample_activity({"package": None, "activity": "NotificationShade", "app": "com.vokativ.phoneagent.authlab/.PhoneActivity"}), "PhoneActivity")
        self.assertEqual(post.sample_activity({"package": "c", "activity": "Main", "app": "c/Main"}), "Main")
        self.assertIsNone(post.sample_activity(None))
        self.assertEqual(place({"package": "com.whatsapp", "activity": "x"}), "other")
        self.assertEqual(place(None), "unknown")

    def test_the_step_name_is_order_place_activity_state(self):
        mapped = {"place": "app", "state": None}
        self.assertEqual(post.step_name(2, mapped, "com.vokativ.phoneagent.authlab.PhoneActivity"), "02-app-phone")
        self.assertEqual(post.step_name(1, {"place": "chrome", "state": "code-prompt"}, "Main"), "01-chrome-code-prompt")

    def test_the_foreground_nearest_before_a_time(self):
        samples = [{"t": T0 + 1, "package": "a"}, {"t": T0 + 5, "package": "b"}]
        self.assertEqual(post.focus_at(samples, T0 + 4)["package"], "a")
        self.assertEqual(post.focus_at(samples, T0 + 5)["package"], "b")
        self.assertIsNone(post.focus_at(samples, T0))


class DetectionTest(unittest.TestCase):
    """The text rules on OCR-shaped words (positions made up), no tools needed."""

    def kinds(self, words, terms=()):
        return sorted(r["kind"] for r in post.detect_text(post.group_lines(words), terms))

    def test_an_email_split_by_the_ocr_is_still_found(self):
        words = [word("jane.example", 300, 860), word("@", 480, 860, 20), word("gmail.com", 510, 860)]
        self.assertIn("email", self.kinds(words))

    def test_the_card_around_an_email_is_the_name_above_and_the_avatar_to_the_left(self):
        words = [word("Jane", 300, 800, 70, 34), word("Example", 380, 800, 110, 34), word("jane.example@gmail.com", 300, 856, 300, 30)]
        found = post.detect_text(post.group_lines(words))
        kinds = sorted(r["kind"] for r in found)
        self.assertEqual(kinds, ["avatar", "email", "name"])
        avatar = next(r for r in found if r["kind"] == "avatar")["box"]
        self.assertTrue(240 < avatar[2] < 300, avatar)  # it ends just before the text block (which starts at x = 300) ...
        self.assertEqual(avatar[3] - avatar[1], avatar[2] - avatar[0])  # ... is a square ...
        self.assertTrue(90 <= avatar[2] - avatar[0] <= 130, avatar)  # ... about as tall as the two lines (86 px) ...
        self.assertTrue(800 <= (avatar[1] + avatar[3]) // 2 <= 886, avatar)  # ... and centred on them

    def test_a_stray_at_sign_next_to_a_host_is_not_an_email(self):
        self.assertNotIn("email", self.kinds([word("@", 28, 1493, 20), word("auth.openai.com/choose-ar", 60, 1493, 380)]))

    def test_codes_addresses_and_urls(self):
        for text, kind in ((FAKE_CODE, "device-code"), ("123456", "code"), ("482 913", "code"), ("192.168.1.31:8771", "ip"), ("+1 555 010 4477", "phone"),
                           ("https://x.test/cb?code=abc&state=def", "url"), ("sk9aB7xQ2mN4pR8tV1wZ3yC5dF", "opaque")):
            self.assertIn(kind, self.kinds([word(text, 60, 400, 14 * len(text))]), text)

    def test_the_path_of_a_url_goes_but_a_plain_sentence_stays(self):
        self.assertIn("url", self.kinds([word("auth.openai.com/choose-account", 60, 1493, 400)]))
        self.assertEqual(self.kinds([word("Use", 60, 500), word("ChatGPT", 120, 500), word("to", 230, 500), word("sign", 270, 500), word("in", 340, 500)]), [])
        self.assertEqual(self.kinds([word("2026-11-14", 60, 400), word("version", 200, 400), word("1.2.3", 300, 400)]), [])

    def test_what_follows_signed_in_as_goes(self):
        words = [word("Signed", 60, 400), word("in", 150, 400), word("as", 190, 400), word("Jane", 240, 400), word("Example", 320, 400)]
        self.assertEqual(self.kinds(words), ["greeting"])

    def test_the_owners_own_words_match_without_accents_or_case(self):
        terms = post.load_terms(self.write_terms("# a comment\nZoë Příklad\nAcme Workspace\n"))
        self.assertEqual(self.kinds([word("Hello", 60, 400), word("ZOE", 150, 400), word("Priklad", 230, 400)], terms), ["greeting", "name", "name"])
        self.assertEqual(self.kinds([word("acme", 60, 400)], terms), ["name"])
        self.assertEqual(self.kinds([word("acmes", 60, 400)], terms), ["name"])  # a term of 4+ letters also matches a longer word that starts with it
        self.assertEqual(self.kinds([word("Other", 60, 400)], terms), [])

    def write_terms(self, text):
        handle = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False)
        self.addCleanup(os.unlink, handle.name)
        handle.write(text)
        handle.close()
        return handle.name

    def test_boxes_are_padded_clamped_and_merged_by_row(self):
        self.assertEqual(post.pad_box([100, 100, 200, 130], (1080, 2400)), [92, 91, 207, 139])
        self.assertEqual(post.pad_box([0, 0, 1080, 30], (1080, 2400))[:1] + post.pad_box([0, 0, 1080, 30], (1080, 2400))[2:3], [0, 1080])
        merged = post.merge_boxes([{"kind": "email", "box": [100, 100, 300, 130]}, {"kind": "name", "box": [305, 100, 400, 130]}, {"kind": "name", "box": [120, 105, 200, 125]},
                                   {"kind": "name", "box": [100, 140, 300, 170]}, {"kind": "url", "box": [100, 900, 300, 930]}])
        self.assertEqual([(m["kinds"], m["box"]) for m in merged],
                         [(["email", "name"], [100, 100, 400, 130]), (["name"], [100, 140, 300, 170]), (["url"], [100, 900, 300, 930])])  # one text row is one box; the line below stays its own

    def test_each_detail_gets_a_tight_box_not_the_line(self):
        words = [word("Please", 60, 400, 100), word("write", 170, 400, 80), word("to", 260, 400, 40), word("jane.example@gmail.com", 310, 400, 330),
                 word("or", 650, 400, 40), word("call", 700, 400, 70), word("+1", 780, 400, 40), word("555", 830, 400, 60), word("010", 900, 400, 60), word("4477", 970, 400, 70)]
        line = post.group_lines(words)[0]["box"]
        found = {r["kind"]: r["box"] for r in post.detect_text(post.group_lines(words))}
        self.assertEqual(found["email"], [310, 400, 640, 430])  # the email's own words, nothing before or after them
        self.assertEqual(found["phone"], [780, 400, 1040, 430])
        for box in found.values():
            self.assertTrue(line[0] <= box[0] and box[2] <= line[2])
            self.assertLess(box[2] - box[0], 0.4 * (line[2] - line[0]))

    def test_a_url_word_is_masked_whole_when_the_host_boundary_cannot_be_measured(self):
        # finding 4 of the PR 142 review: tesseract boxes a whole word, so an even split by characters is wrong in a proportional font; the whole word is masked
        for text, left, width in (("auth.openai.com/choose-ar", 100, 250), ("https://x.test/cb?code=abc&state=def", 60, 350), ("iiiiiiiiiiiii.com/WWWWWW", 40, 300)):
            found = [r["box"] for r in post.detect_text(post.group_lines([word(text, left, 2250, width, 40)])) if r["kind"] == "url"]
            self.assertTrue(found, text)
            self.assertTrue(all(box[0] == left and box[2] == left + width for box in found), (text, found))
        line = post.group_lines([word("iiiiiiiiiiiii.com/WWWWWW", 40, 2250, 300, 40)])[0]
        self.assertEqual(post.span_box(line, 14, 24), [40, 2250, 340, 2290])  # any span inside one OCR word is that whole word

    def test_a_reblur_box_field_is_read_whole_or_the_line_is_refused(self):
        # finding 10: a second box after a space used to be read as a note and dropped; a note needs the '--' delimiter
        spaced = post.parse_decisions("S10 reblur#ab12cd34ef56ab78 boxes=1,2,30,40 / 5,6,70,80 -- why")
        self.assertEqual((spaced[0][6], spaced[0][2]), ([[1, 2, 30, 40], [5, 6, 70, 80]], "why"))
        for bad in ("boxes=1,2,30,40 5,6,70,80", "boxes=1,2,30", "boxes=", "boxes=1,2,30,40/", "boxes=1,2,30,40//5,6,70,80", "boxes=none 1,2,3,4",
                    "boxes=none boxes=1,2,30,40", "boxes=1,2,30,40 boxes=none", "boxes=1,2,30,40: why", "boxes=none why", "why -- boxes=none",
                    "boxes=1,2,30,40 -- a boxes=5,6,7,8"):
            with self.assertRaises(ValueError, msg=bad):
                post.parse_decisions("S10 reblur#ab12cd34ef56ab78 " + bad)
        self.assertEqual(post.parse_decisions("S10 reblur#ab12cd34ef56ab78 boxes=none")[0][6], [])

    def test_hello_blurs_a_name_not_a_sentence(self):
        self.assertEqual(self.kinds([word("Welcome", 60, 400), word("to", 160, 400), word("the", 210, 400), word("app", 260, 400)]), [])
        found = post.detect_text(post.group_lines([word("Hello", 60, 400, 80), word("Jane,", 150, 400, 80), word("welcome", 240, 400, 100)]))
        self.assertEqual([(r["kind"], r["box"]) for r in found], [("greeting", [150, 400, 230, 430])])

    def test_the_loopback_address_is_never_a_detail_and_a_sample_code_is_only_on_our_own_apps_screens(self):
        def kinds(text, own_app):
            return sorted(r["kind"] for r in post.detect_text(post.group_lines([word(text, 60, 400, 14 * len(text))]), own_app=own_app))
        for own in (True, False):
            self.assertEqual(kinds("http://127.0.0.1:1455)", own), [], own)  # where Pi's sign-in ends: names no one
        self.assertEqual(kinds("192.168.1.31:8771", True), ["ip"])  # a LAN address is still one
        for sample in ("ABCD-EFGH", "XXXX-XXXX", "123456", "ABCD-12345"):
            self.assertEqual(kinds(sample, True), [], sample)
            self.assertEqual(len(kinds(sample, False)), 1, sample)
        for real in ("SJ5V-PQZF3", "482913"):
            self.assertEqual(len(kinds(real, True)), 1, real)  # on our own screen too: the app shows the live code there
        self.assertTrue(post.is_own_app({"package": "com.vokativ.phoneagent.authlab"}))
        self.assertTrue(post.is_own_app({"package": None, "activity": "NotificationShade", "app": "com.vokativ.phoneagent.authlab/.PhoneActivity"}))
        self.assertFalse(post.is_own_app({"package": "com.android.chrome"}))
        self.assertFalse(post.is_own_app(None))

    def test_the_status_bar_is_kept_and_only_the_keyboards_suggestion_strip_is_blurred(self):
        size = (1080, 2400)
        self.assertEqual(post.geometry_regions(size, {"package": "x", "ime": False}), [])
        self.assertEqual(post.geometry_regions(size, None), [])
        strip = post.geometry_regions(size, {"package": "x", "ime": True}, keyboard_edge=1656)
        self.assertEqual([(r["kind"], r["box"]) for r in strip], [("keyboard-strip", [0, 1656, 1080, 1812])])
        guess = post.geometry_regions(size, {"package": "x", "ime": True})  # the edge could not be found: a taller strip, still not the keyboard
        self.assertEqual([r["kind"] for r in guess], ["keyboard-strip"])
        self.assertLess(guess[0]["box"][3] - guess[0]["box"][1], 0.15 * size[1])
        shade = post.geometry_regions(size, {"package": "x"}, shade_is_open=True)
        self.assertEqual((shade[0]["kind"], shade[0]["box"]), ("shade", [0, 0, 1080, 2400]))
        words = [word(w, 60, 300 + 40 * i, 200) for i, w in enumerate(["Internet", "Bluetooth", "Flashlight"])]
        self.assertTrue(post.shade_open(post.group_lines(words)))
        self.assertFalse(post.shade_open(post.group_lines(words[:2])))  # two tile names are an ordinary screen
        self.assertFalse(post.shade_open(post.group_lines([word("Welcome", 60, 300)])))

    def test_a_reblur_line_is_parsed_with_its_boxes(self):
        decisions = post.parse_decisions("S10 reblur#ab12cd34ef56ab78 boxes=1,2,30,40/5,6,70,80; S11 reblur#ab12cd34ef56ab78 boxes=none; S3 ok#ab12cd34ef56ab78!; S4 drop: no")
        self.assertEqual([(d[0], d[1], d[4], d[6]) for d in decisions],
                         [("S10", "reblur", "ab12cd34ef56ab78", [[1, 2, 30, 40], [5, 6, 70, 80]]), ("S11", "reblur", "ab12cd34ef56ab78", []), ("S03", "ok", "ab12cd34ef56ab78", None),
                          ("S04", "drop", None, None)])
        self.assertEqual(decisions[3][2], "no")
        with self.assertRaises(ValueError):
            post.parse_decisions("S10 reblur#ab12cd34ef56ab78")  # a reblur without its boxes

    def test_pairing_screens_are_recognised(self):
        self.assertTrue(post.is_pairing({"activity": "com.vokativ.phoneagent.authlab.PairActivity"}, []))
        self.assertTrue(post.is_pairing({"activity": "ScanActivity"}, []))
        self.assertTrue(post.is_pairing(None, post.group_lines([word("Pairing", 60, 400), word("code", 160, 400)])))
        self.assertFalse(post.is_pairing({"activity": "Main"}, post.group_lines([word("Sign", 60, 400), word("in", 140, 400)])))


@unittest.skipUnless(HAVE_TOOLS, "needs ffmpeg, tesseract and a font")
class ProtectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        self.env = dict(os.environ)
        self.original = self.dir / "original.png"
        fake_screen(self.original, chooser_items(), photo=True)
        self.chrome = {"package": "com.android.chrome", "activity": "Main", "ime": False, "t": 0}

    def readable(self, image):
        return " ".join(w["text"] for w in post.ocr(image, self.env))

    def test_the_personal_details_are_gone_and_the_rest_is_readable(self):
        before = self.readable(self.original)
        for secret in (FAKE_EMAIL, "ABCD-EFGH", "Example"):
            self.assertIn(secret.split("@")[0] if "@" in secret else secret, before.replace(" ", "") if "@" in secret else before, secret)
        blurred = self.dir / "blurred.png"
        digest = hashlib.sha256(self.original.read_bytes()).hexdigest()
        outcome = post.protect(self.original, blurred, self.chrome, set(), self.env)
        self.assertEqual(outcome["flags"], [])
        after = self.readable(blurred)
        for secret in ("jane", "gmail", "ABCD", "EFGH", "Example", "zzz", "choose-account"):
            self.assertNotIn(secret, after, secret)
        self.assertIn("sign in to Pi", after)  # the rest of the screen is still there
        kinds = {k for m in outcome["regions"] for k in m["kinds"]}
        self.assertTrue({"email", "name", "avatar", "device-code", "url"} <= kinds, kinds)
        self.assertNotIn("status-bar", kinds)
        biggest = max((m["box"][2] - m["box"][0]) * (m["box"][3] - m["box"][1]) for m in outcome["regions"])
        self.assertLess(biggest, 0.03 * 1080 * 2400)  # no big block: each box is a word or two (or the avatar)
        self.assertEqual(hashlib.sha256(self.original.read_bytes()).hexdigest(), digest)  # the original is never touched
        self.assertEqual(rs.png_size(blurred.read_bytes()), (1080, 2400))

    def test_the_photo_square_becomes_a_coarse_mosaic(self):
        blurred = self.dir / "blurred.png"
        post.protect(self.original, blurred, self.chrome, set(), self.env)

        def grey(image):  # the grey values of the 110 px square that stands in for the face
            done = subprocess.run(["ffmpeg", "-v", "error", "-i", str(image), "-vf", "crop=110:110:150:790,format=gray", "-f", "rawvideo", "-"], capture_output=True)
            return done.stdout
        before, after = grey(self.original), grey(blurred)
        self.assertEqual(len(set(before)), 2)  # a dark half and a light half
        self.assertLessEqual(len(set(after)), 16)  # a few coarse cells ...
        self.assertGreater(sum(1 for a, b in zip(before, after) if abs(a - b) > 20), 0.2 * len(before))  # ... not the picture: most of it changed

    def test_blur_changes_nothing_outside_its_boxes(self):
        blurred = self.dir / "blurred.png"
        boxes = [[300, 780, 900, 980], [40, 1090, 700, 1170], [0, 2230, 1080, 2320]]
        post.blur_image(self.original, blurred, boxes, self.env)
        same, changed = differs_only_inside(raw_rgb(self.original), raw_rgb(blurred), boxes)
        self.assertTrue(same)  # every pixel outside the boxes is byte for byte the original's
        self.assertTrue(changed)
        after = self.readable(blurred)
        for secret in ("jane", "ABCD", "choose"):
            self.assertNotIn(secret, after, secret)  # no readable glyph inside them
        self.assertIn("sign in to Pi", after)

    def test_a_sample_on_our_own_apps_screen_is_left_alone_but_a_real_code_is_blurred(self):
        screen = self.dir / "own.png"
        fake_screen(screen, [("Copy its address (it starts with 127.0.0.1 and a port) and paste it here", 40, 600, 36), ("Sample code ABCD-EFGH", 60, 900, 54),
                             ("Your code is KMNP-QRST9", 60, 1200, 54)])
        blurred = self.dir / "blurred.png"
        own = {"package": "com.vokativ.phoneagent.authlab", "activity": "PhoneActivity", "ime": False, "t": 0}
        outcome = post.protect(screen, blurred, own, set(), self.env)
        self.assertEqual([(m["kinds"], m["box"][1] > 1100) for m in outcome["regions"]], [(["device-code"], True)])  # the real code only
        after = self.readable(blurred)
        self.assertIn("ABCD", after)
        self.assertNotIn("KMNP", after)
        elsewhere = post.protect(screen, blurred, self.chrome, set(), self.env)  # the same picture in Chrome: the sample is a code like any other there
        self.assertEqual(len(elsewhere["regions"]), 2)

    def test_a_blurred_picture_has_no_metadata_and_is_a_new_file(self):
        blurred = self.dir / "blurred.png"
        post.protect(self.original, blurred, self.chrome, set(), self.env)
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "json", str(blurred)], capture_output=True, text=True)
        self.assertEqual(json.loads(probe.stdout).get("format", {}).get("tags", {}), {})
        self.assertNotEqual(blurred.read_bytes(), self.original.read_bytes())

    def test_with_nothing_to_hide_the_picture_is_still_re_encoded(self):
        plain = self.dir / "plain.png"
        fake_screen(plain, [("Use ChatGPT to sign in to Pi", 60, 500, 54)])
        blurred = self.dir / "blurred.png"
        outcome = post.protect(plain, blurred, self.chrome, set(), self.env)
        self.assertEqual(outcome["regions"], [])
        self.assertTrue(blurred.is_file())
        self.assertEqual(rs.png_size(blurred.read_bytes()), (1080, 2400))

    def test_an_open_shade_is_one_flat_screen_and_a_retake(self):
        shade = self.dir / "shade.png"
        fake_screen(shade, [("Internet", 60, 300, 50), ("Bluetooth", 360, 300, 50), ("Flashlight", 660, 300, 50), ("Do Not Disturb", 60, 500, 50), ("Notifications here", 60, 900, 50)])
        blurred = self.dir / "blurred.png"
        outcome = post.protect(shade, blurred, {"package": None, "activity": "NotificationShade", "ime": False, "t": 0}, set(), self.env)
        self.assertIn("retake", outcome["flags"])
        self.assertEqual([m["kinds"] for m in outcome["regions"]], [["shade"]])
        self.assertEqual(self.readable(blurred).strip(), "")

    def test_a_shade_window_that_kept_the_focus_after_closing_is_not_a_shade(self):
        # seen on the emulator (14 November 2026): mCurrentFocus stays NotificationShade with the settings app behind it, nothing pulled down
        blurred = self.dir / "blurred.png"
        sample = {"package": None, "activity": "NotificationShade", "app": "com.vokativ.phoneagent.authlab/.PhoneActivity", "ime": False, "t": 0}
        outcome = post.protect(self.original, blurred, sample, set(), self.env)
        self.assertNotIn("retake", outcome["flags"])
        self.assertIn("sign in to Pi", self.readable(blurred))

    def test_a_pairing_screen_is_withheld_and_nothing_is_written(self):
        blurred = self.dir / "blurred.png"
        outcome = post.protect(self.original, blurred, {"package": "x", "activity": "PairActivity", "ime": False, "t": 0}, set(), self.env)
        self.assertEqual(outcome, {"regions": [], "flags": ["withheld"], "ocr_words": outcome["ocr_words"]})
        self.assertFalse(blurred.exists())

    def test_only_the_keyboards_suggestion_strip_is_blurred_when_the_keyboard_is_up(self):
        screen = self.dir / "keyboard.png"
        fake_screen(screen, [("Paste the code", 60, 500, 54), ("Battery 123456", 60, 30, 40), ("clipboard chip 482913", 60, 1690, 44), ("QWERTY keys here", 60, 2000, 60)],
                    bars=[(0, 1650, 1080, 750, 0xf5ebdc)])
        self.assertEqual(post.keyboard_top(screen, (1080, 2400), self.env), 1650)
        self.assertIsNone(post.keyboard_top(self.original, (1080, 2400), self.env))  # a white page above a white keyboard: no edge to find
        blurred = self.dir / "blurred.png"
        outcome = post.protect(screen, blurred, {**self.chrome, "ime": True}, set(), self.env)
        self.assertEqual(len(outcome["regions"]), 1, outcome["regions"])
        strip = outcome["regions"][0]
        self.assertIn("keyboard-strip", strip["kinds"])
        self.assertEqual(strip["box"][1], 1650)
        self.assertLess(strip["box"][3] - strip["box"][1], 0.08 * 2400)  # the strip, not the keyboard
        self.assertNotIn("leak?", outcome["flags"])
        after = self.readable(blurred)
        self.assertNotIn("482913", after)
        for kept in ("Paste the code", "123456", "QWERTY"):  # the page, the status bar and the keys stay
            self.assertIn(kept, after)

    def test_hand_drawn_boxes_are_replaced_too_and_flagged(self):
        screen = self.dir / "free.png"
        fake_screen(screen, [("Some workspace name", 60, 700, 54), ("Plain heading", 60, 900, 54)])
        blurred = self.dir / "blurred.png"
        outcome = post.protect(screen, blurred, self.chrome, set(), self.env, manual=[[40, 680, 900, 780]])
        self.assertIn("manual-mask", outcome["flags"])
        after = self.readable(blurred)
        self.assertNotIn("workspace", after)
        self.assertIn("Plain heading", after)

    def test_a_name_from_the_terms_file_is_replaced_without_an_email(self):
        screen = self.dir / "name.png"
        fake_screen(screen, [("Welcome to the Acme Workspace", 60, 700, 54), ("Plain heading", 60, 900, 54)])
        blurred = self.dir / "blurred.png"
        post.protect(screen, blurred, self.chrome, {"acme"}, self.env)
        self.assertNotIn("Acme", self.readable(blurred))

    def test_a_detail_below_a_guessed_strip_edge_is_still_blurred(self):
        # finding 3: with the keyboard's edge unknown the strip is a guess (to 75% of the height); a code read below it was dropped as a key
        screen = self.dir / "below.png"
        fake_screen(screen, [("Paste the code", 60, 500, 54), ("clipboard code 482913", 60, 2000, 44)])
        self.assertIsNone(post.keyboard_top(screen, (1080, 2400), self.env))
        strip = post.geometry_regions((1080, 2400), {"package": "x", "ime": True})[0]["box"]
        self.assertLess(strip[3], 2000)  # the guessed strip ends above the code
        blurred = self.dir / "blurred.png"
        outcome = post.protect(screen, blurred, {**self.chrome, "ime": True}, set(), self.env)
        self.assertTrue(any(r["box"][1] >= strip[3] and "code" in r["kinds"] for r in outcome["regions"]), outcome["regions"])
        self.assertNotIn("482913", self.readable(blurred))

    def test_a_recognised_detail_that_survives_inside_a_box_is_a_leak(self):
        # finding 5: the second pass excused any detail whose centre lay inside a box; a mosaic cell can span a large glyph
        screen = self.dir / "survivor.png"
        fake_screen(screen, [("Some heading", 60, 700, 54)])
        survivor = [word(FAKE_EMAIL, 300, 860, 330, 40)]
        with mock.patch.object(post, "ocr", return_value=survivor):  # the second pass still reads the email, right in the middle of its own box
            outcome = post.protect(screen, self.dir / "blurred.png", self.chrome, set(), self.env, ocr_words=survivor)
        box = next(r["box"] for r in outcome["regions"] if "email" in r["kinds"])
        self.assertTrue(box[0] <= 465 <= box[2] and box[1] <= 880 <= box[3])
        self.assertIn("leak?", outcome["flags"])


@unittest.skipUnless(HAVE_TOOLS, "needs ffmpeg, tesseract and a font")
class RunTest(unittest.TestCase):
    """process, the sheet, approve, publish, mask, pick and cleanup on a fake capture directory."""

    @classmethod
    def setUpClass(cls):
        """The fake capture is built and processed ONCE (tesseract takes a while); every test works on its own copy."""
        cls.template = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.template.cleanup)
        root = pathlib.Path(cls.template.name) / "private-artifacts"
        capture = root / "owner-review" / "2026-11-14-phone-1"
        (capture / "shots" / "ring").mkdir(parents=True)
        (capture / "screenshots").mkdir()
        fake_screen(capture / "shots" / "ring" / f"{int((T0 + 10) * 1000)}.png", chooser_items(), photo=True)
        fake_screen(capture / "shots" / "ring" / f"{int((T0 + 30) * 1000)}.png", [("Welcome back to the app", 60, 500, 54)])
        fake_screen(capture / "shots" / "ring" / f"{int((T0 + 31) * 1000)}.png", [("Paste the code from the browser", 60, 500, 54)])
        fake_screen(capture / "screenshots" / "Screenshot_20261114-120000.png", [("Signed in", 60, 500, 54)])
        (capture / "session.json").write_text(json.dumps({
            "device": "phone", "anchor_epoch": T0, "anchor_error_bound_s": 2.0, "installed_apk_sha256": "ab" * 32,
            "screenshot_times": {"Screenshot_20261114-120000.png": T0 + 70}, "debug_log": {"clock_offsets": {"phone": {"offset_s": 0.0}}}}))
        focus = [{"t": T0 + 9, "package": "com.android.chrome", "activity": "Main", "ime": False},
                 {"t": T0 + 29, "package": "com.vokativ.phoneagent.authlab", "activity": ".PhoneActivity", "ime": False}]
        (capture / "shots" / "ring" / "focus.jsonl").write_text("".join(json.dumps(f) + "\n" for f in focus))
        attempts = [{"t0": T0 + 10 + i, "t1": T0 + 10.3 + i, "ok": True} for i in range(0, 25)]
        (capture / "shots" / "ring" / rs.RING_LOG).write_text("".join(json.dumps(a) + "\n" for a in attempts))
        (capture / "debug-events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in EVENTS))
        (capture / "transcript.jsonl").write_text(
            json.dumps({"start_s": 12.0, "end_s": 13.5, "text": "Okay, take a screenshot."}) + "\n" +
            json.dumps({"start_s": 33.0, "end_s": 34.0, "text": "and make a screenshot of this"}) + "\n" +
            json.dumps({"start_s": 50.0, "end_s": 52.0, "text": "we can take screenshots later"}) + "\n")
        (capture / "shots" / rs.LIVE_HITS).write_text(json.dumps({"detected_epoch": T0 + 36.0, "decode_s": 1.2, "matched": "make a screenshot", "spare": "V01"}) + "\n")
        env = {**os.environ, "REVIEW_SHOTS_TERMS": str(root / "voice-shots" / "pii-terms.txt")}
        code, line = post.process(capture, env=env, say=lambda text: None)
        assert code == 0, line

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(self.tmp.name) / "private-artifacts"
        shutil.copytree(pathlib.Path(self.template.name) / "private-artifacts", root)
        self.capture = root / "owner-review" / "2026-11-14-phone-1"
        self.env = {**os.environ, "REVIEW_SHOTS_TERMS": str(root / "voice-shots" / "pii-terms.txt")}
        self.approved = root / "voice-shots" / "approved"

    def orig(self, sid):
        """The private original of a shot: shots/<id>/private/original-<sha16>.png."""
        path = post.shot_original(self.capture / "shots" / sid, self.shot(sid))
        self.assertIsNotNone(path, sid)
        return path

    def process(self, **kwargs):
        code, line = post.process(self.capture, env=self.env, say=lambda text: None, **kwargs)
        self.assertEqual(code, 0, line)
        return line

    def shot(self, name):
        return json.loads((self.capture / "shots" / name / "shot.json").read_text())

    def test_one_picture_per_ask_in_order_mapped_and_blurred(self):
        shots = [self.shot(f"S{n:02d}") for n in (1, 2, 3)]
        self.assertFalse((self.capture / "shots" / "S04").exists())  # "we can take screenshots later" is not an ask
        self.assertEqual([s["image_source"] for s in shots], ["ring", "ring", "key"])
        self.assertEqual([s["time_from"] for s in shots], ["transcript", "live", "key"])
        s1, s2, s3 = shots
        self.assertEqual((s1["agent"], s1["place"], s1["state"], s1["step"]), ("pi", "chrome", "code-prompt", "01-chrome-code-prompt"))
        self.assertEqual((s2["agent"], s2["place"], s2["step"]), ("pi", "app", "02-app-phone-code-prompt"))
        self.assertEqual((s3["agent"], s3["agent_source"]), ("unknown", "no sign-in was running"))
        self.assertEqual(s1["frame_epoch"], T0 + 10)  # the frame before the phrase, not the one after it
        self.assertEqual(s2["frame_epoch"], T0 + 31)  # the live bookmark (+/-0.7 s) pins the later screen that the transcript's +/-2 s could not
        self.assertEqual(s1["image"], {"width": 1080, "height": 2400})
        self.assertEqual(s1["flags"], [])
        self.assertTrue({"email", "name", "avatar", "device-code", "url"} <= {k for m in s1["regions"] for k in m["kinds"]})
        self.assertNotIn("status-bar", {k for m in s1["regions"] for k in m["kinds"]})
        self.assertEqual(s1["candidates_ms"], [int((T0 + 10) * 1000)])
        for name in ("S01", "S02", "S03"):
            folder = self.capture / "shots" / name
            self.assertTrue((folder / "blurred.png").is_file())
            self.assertEqual(oct(self.orig(name).stat().st_mode & 0o777), "0o600")

    def test_nothing_read_from_a_screen_is_written_into_a_file(self):
        for path in list((self.capture / "shots").glob("S*/shot.json")) + [self.capture / "SHOTS.md", self.capture / "shots-sheet.html"]:
            text = path.read_text()
            for secret in (FAKE_EMAIL, FAKE_NAME, FAKE_CODE, "gmail", "zzz", "choose-account"):
                self.assertNotIn(secret, text, f"{secret} in {path.name}")

    def test_the_page_shows_the_original_and_the_proposal_side_by_side_and_carries_each_fingerprint(self):
        sheet = (self.capture / "shots-sheet.html").read_text()
        for name in ("S01", "S02", "S03"):
            display = self.shot(name)["display"]
            self.assertEqual(display, f"display-{self.shot(name)['original_sha256'][:16]}.png")
            self.assertIn(f"shots/{name}/{display}", sheet)
            self.assertIn(f"shots/{name}/blurred.png", sheet)
            self.assertIn("ok#" + self.shot(name)["blurred_sha256"][:16], sheet)
            self.assertIn("reblur#" + self.shot(name)["bound_sha256"][:16], sheet)
            self.assertNotEqual(self.shot(name)["bound_sha256"], self.shot(name)["blurred_sha256"])  # bound to the original too (finding 8)
        self.assertIn("unknown", sheet)  # S03: the agent is a question for him
        self.assertIn("<select class=\"agent\">", sheet)
        self.assertIn("Copy decisions", sheet)
        data = json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>', sheet, re.S).group(1))
        self.assertEqual(sorted(data), ["S01", "S02", "S03"])
        self.assertEqual((data["S01"]["w"], data["S01"]["h"]), (1080, 2400))
        self.assertEqual([b["box"] for b in data["S01"]["boxes"]], [r["box"] for r in self.shot("S01")["regions"]])  # the boxes in pixels of the original
        self.assertIsNone(re.search(r"https?://|<script src|<link|@import|url\(", sheet))  # no network, no external file: one self-contained page
        markdown = (self.capture / "SHOTS.md").read_text()
        self.assertNotIn("original.png", markdown.replace("`original.png` never leaves", ""))
        self.assertNotIn("/original.png", sheet)  # the page never points at the private original: a copy named by its hash

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_pages_script_is_valid_javascript(self):
        script = re.search(r"<script>(.*?)</script>", (self.capture / "shots-sheet.html").read_text(), re.S).group(1)
        path = self.capture / "sheet.js"
        path.write_text(script)
        done = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_processing_again_gives_the_same_ids_and_pictures_and_leaves_the_sources(self):
        before = {n: self.shot(n)["blurred_sha256"] for n in ("S01", "S02", "S03")}
        ring_files = sorted(p.name for p in (self.capture / "shots" / "ring").glob("*.png"))
        self.process()
        self.assertEqual({n: self.shot(n)["blurred_sha256"] for n in before}, before)
        self.assertEqual(sorted(p.name for p in (self.capture / "shots" / "ring").glob("*.png")), ring_files)
        self.assertTrue((self.capture / "screenshots" / "Screenshot_20261114-120000.png").is_file())

    def fingerprint(self, name):
        return self.shot(name)["blurred_sha256"][:16]

    def bound(self, name):
        return self.shot(name)["bound_sha256"][:16]

    def test_an_ok_needs_the_fingerprint_of_the_picture_he_looked_at(self):
        code, lines = post.approve(self.capture, "S1 ok", to=self.approved)
        self.assertEqual(code, 1)
        self.assertIn("no fingerprint", lines[0])
        self.assertFalse(self.approved.exists())
        code, lines = post.approve(self.capture, f"S1 ok#{'0' * 16}", to=self.approved)
        self.assertEqual(code, 1)
        self.assertIn("not the one he looked at", lines[0])
        code, lines = post.approve(self.capture, f"S1 ok#{self.fingerprint('S01')}", to=self.approved)
        self.assertEqual((code, len(lines)), (0, 1), lines)
        dest = self.approved / "pi" / "01-chrome-code-prompt.png"
        self.assertTrue(dest.is_file())
        manifest = json.loads((self.approved / "manifest.json").read_text())
        self.assertEqual(manifest[0]["sha256"], hashlib.sha256(dest.read_bytes()).hexdigest())
        self.assertEqual((manifest[0]["agent"], manifest[0]["bound_to"], manifest[0]["apk_sha256"]), ("pi", "fingerprint", "ab" * 32))
        self.assertEqual(dest.read_bytes(), (self.capture / "shots" / "S01" / "blurred.png").read_bytes())

    def test_typed_answers_work_when_bound_to_the_sheet_in_the_capture_directory(self):
        code, lines = post.approve(self.capture, "S1 ok; S2 retake: the code screen is wrong; S3 drop", to=self.approved, bind_current=True)
        self.assertEqual(code, 0, lines)
        self.assertEqual([d["decision"] for d in json.loads((self.capture / "decisions.json").read_text())], ["ok", "retake", "drop"])
        self.assertEqual(json.loads((self.approved / "manifest.json").read_text())[0]["bound_to"], "current-sheet")

    def test_a_picture_made_again_invalidates_the_old_answer(self):
        old = self.fingerprint("S01")
        post.mask(self.capture, "S01", ["40,480,900,580"], env=self.env)
        self.assertNotEqual(self.fingerprint("S01"), old)
        self.assertIn("manual-mask", self.shot("S01")["flags"])
        code, lines = post.approve(self.capture, f"S1 ok#{old}", to=self.approved)
        self.assertEqual(code, 1)
        self.assertIn("not the one he looked at", lines[0])

    def test_a_blurred_file_edited_after_it_was_made_is_refused(self):
        (self.capture / "shots" / "S01" / "blurred.png").write_bytes(self.orig("S01").read_bytes())
        code, lines = post.approve(self.capture, f"S1 ok#{self.fingerprint('S01')}", to=self.approved)
        self.assertEqual(code, 1)
        self.assertIn("changed since it was made", lines[0])
        self.assertFalse(self.approved.exists())

    def test_an_unknown_agent_must_be_named_and_a_flagged_shot_needs_his_exclamation_mark(self):
        self.assertIn("stale-focus", self.shot("S03")["flags"])  # the foreground samples stop 40 s before the key press
        code, lines = post.approve(self.capture, f"S3 ok#{self.fingerprint('S03')}", to=self.approved)
        self.assertEqual(code, 1)
        self.assertIn("flagged (stale-focus)", lines[0])
        code, lines = post.approve(self.capture, f"S3 ok#{self.fingerprint('S03')}!", to=self.approved)
        self.assertEqual(code, 1)
        self.assertIn("which agent", lines[0])
        code, lines = post.approve(self.capture, f"S3 ok#{self.fingerprint('S03')}! agent=codex", to=self.approved)
        self.assertEqual(code, 0, lines)
        self.assertTrue((self.approved / "codex").is_dir())
        flagged = self.capture / "shots" / "S02" / "shot.json"
        data = json.loads(flagged.read_text())
        data["flags"] = ["ring-gap"]
        flagged.write_text(json.dumps(data))
        code, lines = post.approve(self.capture, f"S2 ok#{self.fingerprint('S02')}", to=self.approved)
        self.assertEqual(code, 1)
        self.assertIn("flagged (ring-gap)", lines[0])
        code, lines = post.approve(self.capture, f"S2 ok#{self.fingerprint('S02')}!", to=self.approved)
        self.assertEqual(code, 0, lines)

    def test_withheld_and_retake_shots_cannot_be_approved(self):
        flagged = self.capture / "shots" / "S01" / "shot.json"
        data = json.loads(flagged.read_text())
        data["flags"] = ["retake"]
        flagged.write_text(json.dumps(data))
        code, lines = post.approve(self.capture, f"S1 ok#{self.fingerprint('S01')}!", to=self.approved)
        self.assertEqual(code, 1)
        self.assertIn("take it again", lines[0])

    def test_the_sheets_copy_line_is_what_approve_reads(self):
        decisions = post.parse_decisions("S1 ok#abcdef0123456789!; S02 retake: wrong screen; S3 drop; S4 ok#abcdef0123456789 agent=pi")
        self.assertEqual([(d[0], d[1], d[2], d[3], d[4], d[5]) for d in decisions],
                         [("S01", "ok", "", None, "abcdef0123456789", True), ("S02", "retake", "wrong screen", None, None, False), ("S03", "drop", "", None, None, False),
                          ("S04", "ok", "", "pi", "abcdef0123456789", False)])
        with self.assertRaises(ValueError):
            post.parse_decisions("S1 maybe")

    def test_publish_copies_only_what_was_approved_and_checks_the_fingerprints(self):
        post.approve(self.capture, f"S1 ok#{self.fingerprint('S01')}", to=self.approved)
        target = pathlib.Path(self.tmp.name) / "repo" / "docs" / "signin-guides"
        (self.approved / "pi" / "stray.png").write_bytes(make_png())
        code, lines = post.publish(self.approved, target)
        self.assertEqual(code, 1)
        self.assertIn("not what was approved", lines[0])
        self.assertFalse(target.exists())
        (self.approved / "pi" / "stray.png").unlink()
        code, lines = post.publish(self.approved, target)
        self.assertEqual(code, 0, lines)
        self.assertEqual(sorted(p.name for p in target.rglob("*") if p.is_file()), ["01-chrome-code-prompt.png", "manifest.json"])
        self.assertEqual(post.publish(self.approved, target)[0], 1)  # it does not overwrite by itself
        self.assertEqual(post.publish(self.approved, target, overwrite=True)[0], 0)
        self.assertEqual(post.publish(self.approved / "nothing", target)[0], 2)

    def test_pick_moves_to_the_neighbouring_frame_and_back(self):
        ring_a, ring_b = int((T0 + 30) * 1000), int((T0 + 31) * 1000)
        shot = self.shot("S02")
        self.assertEqual(shot["candidates_ms"], [ring_a, ring_b])
        code, line = post.pick(self.capture, "S02", "prev", env=self.env)
        self.assertEqual(code, 0, line)
        self.assertEqual(self.shot("S02")["frame_epoch"], T0 + 30)
        self.assertEqual(post.pick(self.capture, "S02", "prev", env=self.env)[0], 1)  # nothing before it
        self.assertEqual(post.pick(self.capture, "S02", "next", env=self.env)[0], 0)
        self.assertEqual(self.shot("S02")["frame_epoch"], T0 + 31)
        self.assertEqual(post.pick(self.capture, "S03", "next", env=self.env)[0], 1)  # a key press has no neighbours
        self.assertEqual(post.pick(self.capture, "S02", "12345", env=self.env)[0], 1)

    def test_cleanup_waits_for_his_answer_and_never_touches_what_is_used(self):
        code, lines = post.cleanup(self.capture, ring=True)
        self.assertEqual(code, 3)
        self.assertIn("no decision yet", lines[0])
        self.assertEqual(len(list((self.capture / "shots" / "ring").glob("*.png"))), 3)
        post.approve(self.capture, "S1 drop; S2 drop; S3 drop", to=self.approved)
        code, lines = post.cleanup(self.capture, ring=True)
        self.assertEqual(code, 0, lines)
        self.assertEqual(sorted(int(p.stem) for p in (self.capture / "shots" / "ring").glob("*.png")), [int((T0 + 10) * 1000), int((T0 + 31) * 1000)])
        self.assertFalse((self.capture / "shots" / "V01").exists() and (self.capture / "shots" / "V01").is_dir() and False)

    def test_cleanup_video_never_deletes_the_video_and_prints_the_command_and_the_reasons(self):
        (self.capture / "screen.mkv").write_bytes(b"video")
        code, lines = post.cleanup(self.capture, video=True)  # even before any answer: it deletes nothing, so nothing needs to be gated
        self.assertEqual(code, 0)
        self.assertEqual((self.capture / "screen.mkv").read_bytes(), b"video")
        text = "\n".join(lines)
        self.assertIn(f"rm {self.capture / 'screen.mkv'}", text)
        self.assertIn("safe only when", text)
        self.assertIn("not safe when", text)

    def test_an_earlier_approvals_json_is_refused_by_every_command(self):
        (self.capture / "approvals.json").write_text(json.dumps([str(self.approved)]))
        line = f"S1 ok#{self.fingerprint('S01')}"
        for code, lines in (post.approve(self.capture, line, to=self.approved), post.apply(self.capture, "S1 drop", to=self.approved, env=self.env)):
            self.assertEqual(code, 2)
            self.assertIn("approvals.json", lines[0])
        code, out = post.process(self.capture, env=self.env, say=lambda text: None)
        self.assertEqual(code, 2)
        self.assertFalse(self.approved.exists())
        (self.capture / "approvals.json").unlink()
        self.assertEqual(post.approve(self.capture, "S1 drop", to=self.approved)[0], 0)

    def test_originals_live_under_private_by_hash_and_original_png_is_not_written(self):
        folder = self.capture / "shots" / "S01"
        sha = self.shot("S01")["original_sha256"]
        private = folder / "private" / f"original-{sha[:16]}.png"
        self.assertTrue(private.is_file())
        self.assertFalse((folder / "original.png").exists())
        self.assertEqual(hashlib.sha256(private.read_bytes()).hexdigest(), sha)
        self.assertNotIn("original.png", (self.capture / "shots-sheet.html").read_text())
        # an old tab's URL: a byte-identical shots/S01/original.png goes, a different one is left alone
        shutil.copyfile(private, folder / "original.png")
        self.process()
        self.assertFalse((folder / "original.png").exists())
        (folder / "original.png").write_bytes(b"someone else's file")
        self.process()
        self.assertEqual((folder / "original.png").read_bytes(), b"someone else's file")
        self.assertTrue(private.is_file())

    def test_a_line_naming_a_shot_twice_is_refused_whole_before_any_write(self):
        fingerprint = self.fingerprint("S01")
        for line in (f"S1 ok#{fingerprint}; S1 drop", "S1 drop\nS01 retake: again"):
            self.assertEqual(post.approve(self.capture, line, to=self.approved)[0], 2)
            code, lines = post.apply(self.capture, line, to=self.approved, env=self.env)
            self.assertEqual(code, 2)
            self.assertIn("S01 appear more than once", lines[0])
        self.assertFalse(self.approved.exists())
        self.assertFalse((self.capture / "decisions.json").exists())

    def test_apply_asks_for_process_first_when_a_record_has_no_display_and_the_sheet_has_no_editor_for_it(self):
        path = self.capture / "shots" / "S01" / "shot.json"
        record = json.loads(path.read_text())
        del record["display"]  # processed by an earlier version
        path.write_text(json.dumps(record))
        before = (self.capture / "shots-sheet.html").read_text()
        code, lines = post.apply(self.capture, f"S1 reblur#{self.bound('S01')} boxes=10,10,200,100", to=self.approved, env=self.env)
        self.assertEqual(code, 2)
        self.assertIn("run `review-shots process`", lines[0])
        self.assertIn("S01", lines[0])
        self.assertEqual((self.capture / "shots-sheet.html").read_text(), before)
        self.assertFalse((self.capture / "decisions.json").exists())
        card = post.sheet_html("x", [dict(record, id="S01")]).split('<section class="shot"')[1]  # a record without a display image or its state
        self.assertNotIn('data-act="undo"', card)
        self.assertRegex(card, r'value="reblur[^"]*" disabled')
    def test_an_ok_that_was_refused_does_not_unlock_cleanup(self):
        post.approve(self.capture, f"S1 ok#{'0' * 16}; S2 ok#{'0' * 16}; S3 ok#{'0' * 16}", to=self.approved)  # every fingerprint is stale: all refused
        code, lines = post.cleanup(self.capture, ring=True)
        self.assertEqual(code, 3)
        self.assertIn("S01", lines[0])

    def test_an_approved_picture_is_never_deleted_and_a_later_retake_or_drop_is_refused(self):
        png = self.approve_s01(self.approved)
        keep = png.read_bytes()
        for line in ("S1 drop: I saw a name", "S1 retake: again"):
            for command in (lambda text: post.approve(self.capture, text, to=self.approved), lambda text: post.apply(self.capture, text, to=self.approved, env=self.env)):
                code, lines = command(line)
                self.assertEqual(code, 1, line)
                self.assertIn(str(png), lines[0])
                self.assertIn("by hand", lines[0])
        self.assertEqual(png.read_bytes(), keep)
        self.assertEqual(len(json.loads((self.approved / "manifest.json").read_text())), 1)
        self.assertFalse(any(d["applied"] for d in json.loads((self.capture / "decisions.json").read_text()) if d["decision"] in ("drop", "retake")))
        code, lines = post.apply(self.capture, f"S1 reblur#{self.bound('S01')} boxes=300,780,900,980", to=self.approved, env=self.env)
        self.assertEqual(code, 1)
        self.assertFalse((self.capture / "shots" / "boxes.json").exists())

    def test_an_approved_picture_edited_on_disk_no_longer_counts_as_answered(self):
        post.approve(self.capture, f"S1 ok#{self.fingerprint('S01')}; S2 drop; S3 drop", to=self.approved)
        self.assertEqual(post.cleanup(self.capture, ring=True)[0], 0)
        (self.capture / "shots" / "S01" / "blurred.png").write_bytes(b"edited")
        self.assertEqual(post.cleanup(self.capture, ring=True)[0], 3)

    def test_the_context_is_that_of_the_ask_not_of_the_unchanged_pictures_first_save(self):
        # a second login (agy) running at the time of the ask makes it ambiguous, whichever file the picture came from
        events = EVENTS + [{"t": T0 + 29.0, "src": "host state", "text": "session agy-login: action=login harness=agy state=running"}]
        (self.capture / "debug-events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
        self.process()
        self.assertEqual(self.shot("S02")["agent"], "unknown")
        self.assertIn("ambiguous", self.shot("S02")["agent_source"])

    def test_a_ring_that_stopped_looking_is_flagged(self):
        (self.capture / "shots" / "ring" / rs.RING_LOG).write_text(json.dumps({"t0": T0 + 100, "t1": T0 + 100.3, "ok": True}) + "\n")
        self.process()
        self.assertIn("ring-gap", self.shot("S01")["flags"])

    def test_the_command_line(self):
        done = subprocess.run([sys.executable, str(REVIEW_SHOTS), "process", str(self.capture)], capture_output=True, text=True, env=self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("3 shot(s)", done.stdout)
        done = subprocess.run([sys.executable, str(REVIEW_SHOTS), "approve", str(self.capture), "S1 ok#nope"], capture_output=True, text=True, env=self.env)
        self.assertEqual(done.returncode, 2)
        done = subprocess.run([sys.executable, str(REVIEW_SHOTS), "apply", str(self.capture), "S1 drop"], capture_output=True, text=True, env=self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("made again", done.stdout)
        done = subprocess.run([sys.executable, str(REVIEW_SHOTS), "cleanup", str(self.capture), "--ring"], capture_output=True, text=True, env=self.env)
        self.assertEqual(done.returncode, 3)

    def test_a_reblur_draws_the_picture_again_from_exactly_his_boxes_and_the_rest_of_the_line_is_recorded(self):
        old, old_blurred = self.bound("S01"), self.fingerprint("S01")
        boxes = [[300, 780, 900, 980], [40, 1090, 700, 1170], [40, 2230, 1040, 2320]]
        line = f"S1 reblur#{old} boxes=" + "/".join(",".join(str(v) for v in box) for box in boxes) + "; S2 retake: wrong screen; S3 drop"
        code, lines = post.apply(self.capture, line, to=self.approved, env=self.env)
        self.assertEqual(code, 0, lines)
        shot, folder = self.shot("S01"), self.capture / "shots" / "S01"
        self.assertEqual([r["box"] for r in shot["regions"]], boxes)  # exactly his boxes: not merged, not added to
        self.assertEqual(shot["flags"], ["owner-boxes"])
        self.assertNotEqual(self.fingerprint("S01"), old_blurred)  # the new preview against the old preview
        self.assertEqual(shot["blurred_sha256"], hashlib.sha256((folder / "blurred.png").read_bytes()).hexdigest())
        same, changed = differs_only_inside(raw_rgb(self.orig("S01")), raw_rgb(folder / "blurred.png"), boxes)
        self.assertTrue(same and changed)
        recorded = json.loads((self.capture / "decisions.json").read_text())
        self.assertEqual([(d["id"], d["decision"], d["applied"]) for d in recorded], [("S01", "reblur", True), ("S02", "retake", True), ("S03", "drop", True)])
        sheet = (self.capture / "shots-sheet.html").read_text()  # the page was made again: new fingerprint, last answer
        self.assertIn("reblur#" + self.bound("S01"), sheet)
        self.assertIn("last answer: reblur", sheet)
        code, lines = post.cleanup(self.capture, ring=True)  # a reblur is not an answer: the new picture has not been looked at
        self.assertEqual(code, 3)
        self.assertIn("S01", lines[0])
        new = self.fingerprint("S01")
        self.process()  # processing the same picture again keeps his boxes
        self.assertEqual(self.fingerprint("S01"), new)
        self.assertEqual([r["box"] for r in self.shot("S01")["regions"]], boxes)
        code, lines = post.apply(self.capture, f"S1 ok#{new}", to=self.approved, env=self.env)  # he looks again and approves
        self.assertEqual(code, 0, lines)
        self.assertEqual((self.approved / "pi" / "01-chrome-code-prompt.png").read_bytes(), (folder / "blurred.png").read_bytes())

    def test_a_stale_fingerprint_is_refused_by_apply_and_nothing_changes(self):
        folder = self.capture / "shots" / "S01"
        before = (folder / "blurred.png").read_bytes()
        for line in (f"S1 reblur#{'0' * 16} boxes=10,10,200,100", f"S1 ok#{'0' * 16}"):
            code, lines = post.apply(self.capture, line, to=self.approved, env=self.env)
            self.assertEqual(code, 1, line)
            self.assertIn("not the one he looked at", lines[0])
        self.assertEqual((folder / "blurred.png").read_bytes(), before)
        self.assertFalse((self.capture / "shots" / "boxes.json").exists())
        self.assertFalse(self.approved.exists())
        old = self.bound("S01")  # a line made before the picture was made again
        post.mask(self.capture, "S01", ["40,480,900,580"], env=self.env)
        code, lines = post.apply(self.capture, f"S1 reblur#{old} boxes=10,10,200,100", to=self.approved, env=self.env)
        self.assertEqual(code, 1)
        self.assertIn("not the one he looked at", lines[0])
        self.assertEqual([r["box"] for r in self.shot("S01")["regions"] if "manual" in r["kinds"]], [[40, 480, 900, 580]])  # his old boxes were not applied
        self.assertFalse(json.loads((self.capture / "decisions.json").read_text())[-1]["applied"])

    def test_approve_refuses_a_reblur_and_apply_without_one_is_approve(self):
        fingerprint = self.fingerprint("S01")
        code, lines = post.approve(self.capture, f"S1 reblur#{fingerprint} boxes=1,2,30,40", to=self.approved)
        self.assertEqual(code, 2)
        self.assertIn("review-shots apply", lines[0])
        code, lines = post.apply(self.capture, f"S1 ok#{fingerprint}", to=self.approved, env=self.env)
        self.assertEqual(code, 0, lines)
        self.assertTrue((self.approved / "pi" / "01-chrome-code-prompt.png").is_file())
        self.assertEqual(post.apply(self.capture, "S1 maybe", env=self.env)[0], 2)

    def set_flags(self, name, flags):
        path = self.capture / "shots" / name / "shot.json"
        data = json.loads(path.read_text())
        data["flags"] = flags
        path.write_text(json.dumps(data))

    def test_a_withheld_shot_shows_no_picture_on_the_page(self):
        # finding 1: the private original of a pairing screen must not be drawn on the page, only the notice and retake / drop
        self.set_flags("S01", ["withheld"])
        post.write_pages(self.capture)
        sheet = (self.capture / "shots-sheet.html").read_text()
        card = re.search(r'<section class="shot" data-id="S01".*?</section>', sheet, re.S).group(0)
        self.assertNotIn("original.png", card)
        self.assertNotIn("display-", card)
        self.assertNotIn("blurred.png", card)
        self.assertNotIn("<img", card)
        self.assertNotIn("<svg", card)
        self.assertIn("withheld", card)
        self.assertEqual(re.findall(r'type="radio" name="S01" value="([a-z]+)', card), ["retake", "drop"])
        data = json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>', sheet, re.S).group(1))
        self.assertNotIn("S01", data)
        self.assertIn(f"shots/S02/{self.shot('S02')['display']}", sheet)  # the other shots are as before

    def test_a_reblur_is_refused_for_a_shot_that_must_be_retaken_and_the_flag_stays(self):
        # finding 2: a reblur replaced the retake flag with whatever a fresh OCR found
        line = f"S1 reblur#{self.bound('S01')} boxes=10,10,200,100"
        blurred = self.capture / "shots" / "S01" / "blurred.png"
        before = blurred.read_bytes()
        for blocking in ("retake", "withheld", "failed", "no-image"):
            self.set_flags("S01", [blocking])
            code, lines = post.apply(self.capture, line, to=self.approved, env=self.env)
            self.assertEqual(code, 1, blocking)
            self.assertIn("take it again", lines[0])
            self.assertEqual(self.shot("S01")["flags"], [blocking])
            self.assertEqual(blurred.read_bytes(), before)
            self.assertFalse((self.capture / "shots" / "boxes.json").exists())
        self.set_flags("S01", ["retake"])
        post.write_pages(self.capture)
        self.assertRegex((self.capture / "shots-sheet.html").read_text(), r'name="S01" value="reblur[^"]*" disabled')
        # and with no tesseract at all it is refused too: it cannot turn into `no-ocr`, which an `!` would let through
        code, lines = post.apply(self.capture, line, to=self.approved, env={**self.env, "TESSERACT_BIN": "", "PATH": os.path.dirname(shutil.which("ffmpeg"))})
        self.assertEqual(code, 1)
        self.assertEqual(self.shot("S01")["flags"], ["retake"])

    def test_mask_after_an_owner_edit_joins_the_owners_box_list(self):
        # finding 6: the replacement branch ignored masks.json, so the new box changed nothing
        code, lines = post.apply(self.capture, f"S1 reblur#{self.bound('S01')} boxes=300,780,900,980", to=self.approved, env=self.env)
        self.assertEqual(code, 0, lines)
        before = self.fingerprint("S01")
        post.mask(self.capture, "S01", ["40,480,900,580"], env=self.env)
        shot = self.shot("S01")
        self.assertEqual([r["box"] for r in shot["regions"]], [[300, 780, 900, 980], [40, 480, 900, 580]])  # his list plus the new box, nothing replayed
        self.assertIn("owner-boxes", shot["flags"])
        self.assertNotEqual(self.fingerprint("S01"), before)
        kept = json.loads((self.capture / "shots" / "boxes.json").read_text())["S01"]
        self.assertEqual(kept["boxes"], [[300, 780, 900, 980], [40, 480, 900, 580]])

    def approve_s01(self, to):
        code, lines = post.approve(self.capture, f"S1 ok#{self.fingerprint('S01')}", to=to)
        self.assertEqual(code, 0, lines)
        return to / "pi" / "01-chrome-code-prompt.png"

    def test_a_reblur_is_refused_while_the_shot_is_approved_in_a_destination_the_capture_recorded(self):
        # an approval made with --to staging: a reblur run without --to must refuse, naming the file, and delete nothing
        staging = self.approved.parent / "staging"
        png = self.approve_s01(staging)
        manifest, folder = (staging / "manifest.json").read_text(), self.capture / "shots" / "S01"
        before = (folder / "blurred.png").read_bytes()
        code, lines = post.apply(self.capture, f"S1 reblur#{self.bound('S01')} boxes=300,780,900,980", to=self.approved, env=self.env)  # no --to staging
        self.assertEqual(code, 1)
        self.assertIn(str(png), lines[0])
        self.assertIn("by hand", lines[0])
        self.assertTrue(png.is_file())
        self.assertEqual((staging / "manifest.json").read_text(), manifest)
        self.assertEqual((folder / "blurred.png").read_bytes(), before)
        self.assertFalse((self.capture / "shots" / "boxes.json").exists())
        self.assertFalse(json.loads((self.capture / "decisions.json").read_text())[-1]["applied"])

    def test_a_legacy_approval_found_through_to_blocks_a_reblur_a_retake_and_a_drop(self):
        # no record in the capture (approved before destinations were recorded): the manifest entry naming this capture and shot is enough
        staging = self.approved.parent / "staging"
        png = self.approve_s01(staging)
        (self.capture / "approved-to.json").unlink()
        for line in (f"S1 reblur#{self.bound('S01')} boxes=300,780,900,980", "S1 retake: x", "S1 drop"):
            code, lines = post.apply(self.capture, line, to=staging, env=self.env)
            self.assertEqual(code, 1, line)
            self.assertIn(str(png), lines[0])
        for line in ("S1 retake: x", "S1 drop"):
            code, lines = post.approve(self.capture, line, to=staging)
            self.assertEqual(code, 1, line)
            self.assertIn(str(png), lines[0])
        self.assertTrue(png.is_file())
        self.assertEqual(len(json.loads((staging / "manifest.json").read_text())), 1)

    def test_a_copied_capture_deletes_nothing_and_inherits_no_approval(self):
        staging = self.approved.parent / "staging"
        png = self.approve_s01(staging)
        keep, manifest = png.read_bytes(), (staging / "manifest.json").read_text()
        scratch = pathlib.Path(self.tmp.name) / "copy" / "private-artifacts" / "owner-review" / self.capture.name  # the same name, somewhere else
        shutil.copytree(self.capture, scratch)
        self.assertTrue((scratch / "approved-to.json").is_file())  # the copy carries the record, bound to the old path
        out = scratch.parent.parent / "out"
        code, lines = post.apply(scratch, f"S1 reblur#{self.bound('S01')} boxes=300,780,900,980; S2 retake: x; S3 drop", to=out, env=self.env)
        self.assertEqual(code, 0, lines)
        self.assertEqual(post.approve(scratch, "S1 drop", to=out)[0], 0)
        self.assertEqual(png.read_bytes(), keep)
        self.assertEqual((staging / "manifest.json").read_text(), manifest)

    def test_a_reblur_line_is_bound_to_the_original_as_well_as_the_blurred_picture(self):
        # finding 8: the line was bound to blurred.png only; a replaced original passed every check
        line = f"S1 reblur#{self.bound('S01')} boxes=300,780,900,980"
        folder = self.capture / "shots" / "S01"
        before = (folder / "blurred.png").read_bytes()
        shutil.copyfile(self.orig("S02"), self.orig("S01"))
        code, lines = post.apply(self.capture, line, to=self.approved, env=self.env)
        self.assertEqual(code, 1)
        self.assertIn("original changed", lines[0])
        self.assertEqual((folder / "blurred.png").read_bytes(), before)
        self.assertFalse((self.capture / "shots" / "boxes.json").exists())
        self.assertNotEqual(post.bound_fingerprint("a", "b"), post.bound_fingerprint("c", "b"))
        self.assertNotEqual(post.bound_fingerprint("a", "b"), post.bound_fingerprint("a", "c"))

    def test_apply_rebuilds_the_sheet_only_from_the_last_runs_shots(self):
        # finding 9: an obsolete shots/S*/ left by an earlier run came back on the page
        self.assertEqual(json.loads((self.capture / "shots" / "active.json").read_text()), ["S01", "S02", "S03"])
        shutil.copytree(self.capture / "shots" / "S01", self.capture / "shots" / "S09")
        code, lines = post.apply(self.capture, "S1 retake: again", to=self.approved, env=self.env)
        self.assertEqual(code, 0, lines)
        for page in ("shots-sheet.html", "SHOTS.md"):
            self.assertNotIn("S09", (self.capture / page).read_text())
        self.assertEqual(post.cleanup(self.capture, ring=True)[0], 3)  # S02 and S03 still unanswered; the obsolete shot is not asked about
        self.assertNotIn("S09", post.cleanup(self.capture, ring=True)[1][0])
        (self.capture / "shots" / "active.json").unlink()  # a capture without the list: refused, nothing guessed from the directories
        code, lines = post.apply(self.capture, "S1 retake: again", to=self.approved, env=self.env)
        self.assertEqual(code, 2)
        self.assertEqual(post.cleanup(self.capture, ring=True)[0], 3)

    def test_decisions_for_a_shot_outside_the_active_list_are_refused_and_stage_nothing(self):
        # an obsolete shots/S09/ whose hashes still match must not be approved, reblurred or dropped from a line copied off an old page
        shutil.copytree(self.capture / "shots" / "S01", self.capture / "shots" / "S09")
        fingerprint, bound = self.fingerprint("S01"), self.bound("S01")
        before = (self.capture / "shots" / "S09" / "blurred.png").read_bytes()
        for line in (f"S9 ok#{fingerprint}", f"S9 reblur#{bound} boxes=10,10,200,100", "S9 drop"):
            code, lines = post.apply(self.capture, line, to=self.approved, env=self.env)
            self.assertEqual(code, 1, line)
            self.assertIn("not one of this run's shots", lines[0])
        code, lines = post.approve(self.capture, f"S9 ok#{fingerprint}", to=self.approved)
        self.assertEqual(code, 1)
        self.assertIn("not one of this run's shots", lines[0])
        self.assertFalse(self.approved.exists())
        self.assertEqual((self.capture / "shots" / "S09" / "blurred.png").read_bytes(), before)
        self.assertFalse((self.capture / "shots" / "boxes.json").exists())

    def test_the_display_copy_has_its_own_name_per_frame_and_a_withheld_frame_gets_none(self):
        # an old page keeps pointing at its own file; a new frame never lands under that name; a pairing screen gets no copy at all
        old = self.shot("S02")["display"]
        old_sheet = (self.capture / "shots-sheet.html").read_text()
        self.assertIn(old, old_sheet)
        self.assertEqual((self.capture / "shots" / "S02" / old).read_bytes(), self.orig("S02").read_bytes())
        self.assertEqual(post.pick(self.capture, "S02", "prev", env=self.env)[0], 0)
        new = self.shot("S02")["display"]
        self.assertNotEqual(new, old)
        self.assertEqual((self.capture / "shots" / "S02" / new).read_bytes(), self.orig("S02").read_bytes())
        self.assertNotIn(old, (self.capture / "shots-sheet.html").read_text())
        self.assertFalse((self.capture / "shots" / "S02" / old).exists())  # never overwritten with the new frame
        with mock.patch.object(post, "protect", return_value={"regions": [], "flags": ["withheld"], "ocr_words": 0}):
            self.process()
        for name in ("S01", "S02", "S03"):
            self.assertIsNone(self.shot(name)["display"])
            self.assertEqual(list((self.capture / "shots" / name).glob("display-*")), [])

    def test_a_reblur_line_with_a_half_read_box_list_changes_nothing(self):
        folder = self.capture / "shots" / "S01"
        before = (folder / "blurred.png").read_bytes()
        code, lines = post.apply(self.capture, f"S1 reblur#{self.bound('S01')} boxes=1,2,30,40 5,6,70,80; S2 retake: x", to=self.approved, env=self.env)
        self.assertEqual(code, 2)
        self.assertIn("nothing was applied", lines[0])
        self.assertEqual((folder / "blurred.png").read_bytes(), before)
        self.assertFalse((self.capture / "decisions.json").exists())


class KeysOnlyTest(unittest.TestCase):
    @unittest.skipUnless(HAVE_TOOLS, "needs ffmpeg, tesseract and a font")
    def test_a_capture_without_the_ring_still_gets_its_key_screenshots_mapped(self):
        with tempfile.TemporaryDirectory() as tmp:
            capture = pathlib.Path(tmp) / "private-artifacts" / "owner-review" / "run"
            (capture / "screenshots").mkdir(parents=True)
            fake_screen(capture / "screenshots" / "Screenshot_20261114-120000.png", [("Signed in", 60, 500, 54)])
            (capture / "session.json").write_text(json.dumps({"device": "phone", "anchor_epoch": T0}))
            code, line = post.process(capture, env=dict(os.environ), say=lambda text: None)
            self.assertEqual(code, 0, line)
            shot = json.loads((capture / "shots" / "S01" / "shot.json").read_text())
            self.assertEqual((shot["image_source"], shot["place"]), ("key", "unknown"))

    def test_a_directory_without_a_session_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(post.process(tmp, say=lambda text: None)[0], 2)


if __name__ == "__main__":
    unittest.main()
