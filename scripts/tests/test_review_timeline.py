"""Tests for scripts/review_timeline.py: the redaction every followed line goes through (a pasted authorization code, a device code, a callback
address with code=, a token must not survive; the app's own debug lines and plain facts must), the merge and sort into one timeline, the
rendered TIMELINE.md table, the live view's lines, the host follower (against an in-memory app sandbox: nothing replayed, a timestamp per new
chunk, the pasted-text file never read, ACP text withheld), the logcat tee, and the timer burned into stills and clips (ffmpeg drawtext, run for
real when ffmpeg is installed).

Run: python3 -m unittest discover -s scripts/tests -p test_review_timeline.py
"""
import io
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import review_timeline as tl  # noqa: E402

CODE = "4/0AeaYSHDxyz1234567890abcdefABCDEFG-hij"  # what a pasted Google authorization code looks like
CLAUDE_CODE = "kq3m9XfPw2LsT8vYhN4cRz1aJdU6oBeG0iVxWy7Qp5A#state1234567890abc"  # code#state, what Claude Code asks to be pasted
SECRETS = (CODE, "0AeaYSHDxyz1234567890", CLAUDE_CODE, "kq3m9XfPw2LsT8vYhN4c", "ABCD-EFGH2", "ya29.a0Af")


def redactor():
    return tl.Redactor()


class Redaction(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.red = redactor()

    def assertMasked(self, line, *secrets):
        out = self.red.line(line)
        for secret in secrets:
            self.assertNotIn(secret, out, line)
        return out

    def test_a_pasted_google_code_does_not_survive_in_a_pty_echo(self):
        out = self.assertMasked(f"Paste code here if prompted > {CODE}", CODE, "0AeaYSHDxyz")
        self.assertIn("Paste code here if prompted >", out)

    def test_a_pasted_code_does_not_survive_without_a_prompt_around_it(self):
        self.assertMasked(f"> {CODE}", CODE)
        self.assertMasked(f"echo: {CLAUDE_CODE}", CLAUDE_CODE, "kq3m9XfPw2LsT8vYhN4c")
        self.assertMasked(f"he pasted {CODE} and pressed enter", CODE)

    def test_a_callback_address_keeps_its_names_and_loses_every_value(self):
        out = self.assertMasked(f"http://localhost:1455/auth/callback?code={CODE}&state=abc123&scope=openid", CODE, "abc123", "openid")
        self.assertEqual(out, "http://localhost:1455/auth/callback?code=<redacted>&state=<redacted>&scope=<redacted>")
        self.assertMasked("https://accounts.google.com/o/oauth2/auth?client_id=1234.apps&redirect_uri=urn:x&code_challenge=Zm9vYmFy", "Zm9vYmFy", "1234.apps")
        self.assertMasked("got callback localhost:1455/cb#access_token=abc.def.ghi&token_type=bearer", "abc.def.ghi")

    def test_code_pairs_outside_a_url(self):
        self.assertMasked('{"code": "AB12cd", "x": 1}', "AB12cd")
        self.assertMasked("code=zz91kq", "zz91kq")
        self.assertMasked("user_code: ZXCV9", "ZXCV9")
        self.assertMasked("device_code=GmRhmhcxhwAzkoEqiMEg_DnyEysNkuNhszS", "GmRhmhcxhwAzkoEq")
        self.assertMasked("authorization_code: 12ab34cd", "12ab34cd")
        self.assertMasked("code_verifier=short1", "short1")

    def test_device_codes(self):
        self.assertMasked("Enter this one-time code ABCD-EFGH2 at the page", "ABCD-EFGH2")
        self.assertMasked("Your code: WXYZ-1234", "WXYZ-1234")

    def test_tokens_from_the_repository_rules_still_go(self):
        self.assertMasked("Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123456789", "abcdefghijklmnopqrstuvwxyz0123456789")
        self.assertMasked("token sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789ABCDEF", "abcdefghijklmnopqrstuvwxyz0123456789")
        self.assertMasked("id_token eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJl", "eyJhbGciOiJSUzI1NiJ9")
        self.assertMasked("access_token=ya29.a0AfH6SMBx3q2tS9fR", "ya29.a0Af")

    def test_what_the_review_needs_to_read_survives(self):
        for line in ("exit code: 1", "I PbaDebug: link POST /v1/logins/ab12../input -> 409 41ms in=44B out=60B",
                     "I PbaDebug: host GET /v1/logins/ab12.. -> 200 12ms state=waiting", "I PbaDebug: host POST /v1/logins -> 409 7ms busy=job",
                     "I PbaDebug: host POST /v1/acp/sessions -> 400 3ms err=bad_request",
                     "link state RECONNECTING attempt=2", "session 01234567: state=running harness=agy action=login links_seen=1",
                     "/data/user/0/com.vokativ.phoneagent.authlab/files/sessions/20261112 ok", "Displayed com.vokativ.phoneagent.authlab/.MainActivity: +412ms",
                     "error=IOException: could not reach the device", "he said: the button is gray",
                     "session 01234567: state=exited started_utc=2026-11-12T09:48:59Z input_bytes_forwarded=0 exit_code=139"):
            self.assertEqual(self.red.line(line), line)

    def test_a_masked_line_stays_masked_when_it_goes_through_again(self):
        once = self.red.line(f"Paste code here if prompted > {CODE}")
        self.assertEqual(self.red.line(once), once)

    def test_a_huge_line_is_cut_and_still_redacted_in_a_moment(self):
        import time as clock
        started = clock.monotonic()
        out = self.red.line(("a/b" * 40000) + f" http://x/y?code={CODE} " + ("c" * 200000))
        self.assertLess(clock.monotonic() - started, 5)
        self.assertLessEqual(len(out), tl.Redactor.LINE_MAX + 20)
        self.assertNotIn(CODE, out)

    def test_a_line_is_one_line(self):
        self.assertNotIn("\n", self.red.line("a\nb\r\nc"))

    def test_a_paste_shape_line_keeps_its_port_path_key_names_and_length(self):
        """Issue #125, R4-21: the app's paste line holds no value by construction (PasteShape, PR #123); its fields survive."""
        for where in ("I PbaDebug: paste phone sent ", "PbaDebug 1794485210.297 paste host accepted "):
            shape = "kind=address scheme=http host=127.0.0.1:1455 path=/auth/callback keys=code,scope,state len=2122"
            self.assertEqual(self.red.line(where + shape), where + shape)
        for shape in ("kind=code len=73", "kind=address scheme=https host=example.test userinfo=yes path=/cb/<29>/<1> keys=<37>,<2> len=121"):
            self.assertTrue(self.red.line("paste phone refused " + shape).endswith(shape))

    def test_a_paste_line_that_carries_a_value_is_still_redacted(self):
        secret = "4%2F0AeanS0SECRETVALUE123456789"
        self.assertMasked("paste phone sent kind=address scheme=http host=127.0.0.1:1455 path=/auth/callback?code=" + secret + " keys=code len=99", secret)
        self.assertMasked("paste phone sent kind=address scheme=http host=127.0.0.1:1455 path=/auth/hunter2xyz keys=code len=99", "hunter2xyz")
        self.assertMasked("paste host accepted kind=address scheme=http host=127.0.0.1:1455 path=/auth/callback keys=code=" + secret + " len=99", secret)
        self.assertMasked("paste phone sent code=" + secret + " kind=code len=12", secret)

    def test_text_redacts_every_line(self):
        out = self.red.text(f"one\nPaste the code: {CODE}\nthree")
        self.assertNotIn(CODE, out)
        self.assertEqual(len(out.splitlines()), 3)

    def test_a_failure_in_the_redaction_withholds_the_line_never_passes_it(self):
        broken = tl.Redactor()

        class Boom:
            def redact(self, text):
                raise RuntimeError("boom")
        broken.acp = Boom()
        self.assertEqual(broken.line(f"the code is {CODE}"), tl.Redactor.WITHHELD)

    def test_missing_rules_make_the_redactor_refuse_to_exist(self):
        saved = {name: sys.modules.pop(name, None) for name in ("acp_redact", "acp_broker", "acp_asks")}
        old_path, old_agentd = list(sys.path), tl.AGENTD
        try:
            tl.AGENTD = pathlib.Path("/nonexistent-agentd")
            sys.path[:] = [entry for entry in sys.path if "agentd" not in entry]
            with self.assertRaises(tl.RedactionUnavailable):
                tl.Redactor()
        finally:
            tl.AGENTD = old_agentd
            sys.path[:] = old_path
            for name, module in saved.items():
                if module is not None:
                    sys.modules[name] = module


class Terminal(unittest.TestCase):
    def test_escapes_redraws_blanks_and_repeats_are_dropped(self):
        raw = "\x1b[2J\x1b[32mOpen this link\x1b[0m\r\n\r\n\x1b]8;;https://x.example\x07click\x1b]8;;\x07\nspinner\rspinner\rspinner\n   \nDone\x07\n"
        self.assertEqual(tl.plain_lines(raw), ["Open this link", "click", "spinner", "Done"])

    def test_times(self):
        self.assertEqual(tl.clock_text(1762940000.123), "09:33:20.123")
        self.assertEqual(tl.video_text(83.44), "01:23.4")
        self.assertEqual(tl.video_text(0), "00:00.0")
        self.assertEqual(tl.video_text(-3.2), "-00:03.2")
        self.assertEqual(tl.video_text(3723.0), "1:02:03.0")
        self.assertEqual(tl.video_text(59.96), "01:00.0")


class Logcat(unittest.TestCase):
    def line(self, tag, message, level="I", epoch="1762940000.100"):
        return f"{epoch}  1234  5678 {level} {tag:<8}: {message}"

    def test_the_apps_tags_crashes_screens_and_process_news_are_kept_the_systems_chatter_dropped(self):
        pkg = ("com.vokativ.phoneagent.authlab",)
        keep = tl.logcat_event("phone", self.line("PbaDebug", "link GET /v1/accounts -> 200 12ms"), pkg)
        self.assertEqual((keep["src"], keep["text"], keep["t"]), ("phone", "link GET /v1/accounts -> 200 12ms", 1762940000.1))
        self.assertEqual(tl.logcat_event("tablet", self.line("PhoneAgent", "enroll ok"), pkg)["text"], "I PhoneAgent: enroll ok")
        self.assertIn("AndroidRuntime", tl.logcat_event("phone", self.line("AndroidRuntime", "FATAL EXCEPTION: main", "E"), pkg)["text"])
        self.assertIn("Displayed", tl.logcat_event("phone", self.line("ActivityTaskManager", "Displayed com.x/.A: +9ms"), pkg)["text"])
        self.assertIn("died", tl.logcat_event("phone", self.line("ActivityManager", "Process com.vokativ.phoneagent.authlab (pid 12) has died"), pkg)["text"])
        self.assertIn("ANR", tl.logcat_event("phone", self.line("ActivityManager", "ANR in com.vokativ.phoneagent.authlab", "E"), pkg)["text"])
        self.assertIsNotNone(tl.logcat_event("phone", self.line("Other", "binder for com.vokativ.phoneagent.authlab failed", "E"), pkg))
        # dropped: the system's chatter about the app, a shell's runtime start, other screens' work, lines with no tag format
        self.assertIsNone(tl.logcat_event("phone", self.line("AndroidRuntime", ">>>>>> START com.android.internal.os.RuntimeInit uid 2000 <<<<<<", "D"), pkg))
        self.assertIsNone(tl.logcat_event("phone", self.line("Launcher.IconCache", "loading ComponentInfo{com.vokativ.phoneagent.authlab/.Main}", "D"), pkg))
        self.assertIsNone(tl.logcat_event("phone", self.line("AccessibilityNodeInfoDumper", "packageName: com.vokativ.phoneagent.authlab"), pkg))
        self.assertIsNone(tl.logcat_event("phone", self.line("ActivityTaskManager", "START u0 {act=x}"), pkg))
        self.assertIsNone(tl.logcat_event("phone", self.line("Noise", "nothing"), pkg))
        self.assertIsNone(tl.logcat_event("phone", "--------- beginning of main", pkg))

    def test_the_tee_writes_a_redacted_file_and_gives_the_live_view_the_apps_lines(self):
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        red = redactor()
        sink = tl.Sink(tmp, red, tl.Anchor(1762940000.0))
        stream = io.BytesIO((self.line("Other", f"pasted {CODE}") + "\n" + self.line("PbaDebug", "host GET /v1/accounts -> 200 3ms") + "\n").encode())
        tee = tl.LogcatTee(stream, tmp / "phone-logcat.txt", "phone", red, sink, ("com.vokativ.phoneagent.authlab",), since=1762939999.0)
        tee.run()
        sink.close()
        text = (tmp / "phone-logcat.txt").read_text()
        self.assertNotIn(CODE, text)
        self.assertEqual(len(text.splitlines()), 2)
        live = (tmp / "live.log").read_text()
        self.assertIn("host GET /v1/accounts -> 200 3ms", live)
        self.assertEqual((tmp / "debug-events.jsonl").read_text(), "")  # logcat lines are live only: triage reads the logcat files


class Timeline(unittest.TestCase):
    def test_merge_sorts_by_time_then_by_source_order_and_keeps_arrival_order_for_equal_keys(self):
        a = tl.make_event(10.0, "host state", "second")
        b = tl.make_event(5.0, "tablet", "first")
        c = tl.make_event(10.0, "phone", "phone before host state at the same time")
        d = tl.make_event(10.0, "phone", "later phone line")
        merged = tl.merge([a, b], [c, d])
        self.assertEqual([e["text"] for e in merged], ["first", "phone before host state at the same time", "later phone line", "second"])

    def test_the_table_has_wall_time_video_time_source_and_line_and_interleaves_the_transcript(self):
        anchor = 1762940000.0
        phrases = [{"start_s": 83.0, "end_s": 86.0, "text": "why did it ask again"}]
        events = [tl.make_event(anchor + 83.4, "tablet", "host POST /v1/logins/ab12../input -> 409 12ms busy=job"),
                  tl.make_event(anchor + 82.0, "login pty", "01234567| Paste code here if prompted > <redacted>"),
                  tl.make_event(anchor - 4.0, "phone", "before the recording"),
                  tl.make_event(anchor + 500.0, "host state", "after the recording"),
                  *tl.transcript_events(phrases, anchor)]
        md = tl.render_timeline("2026-11-12-phone-1", events, anchor, 2.0, duration=300.0, notes=["No debug-events.jsonl: test note"])
        rows = [line for line in md.splitlines() if line.startswith("| ") and "---" not in line][1:]
        self.assertEqual([row.split(" | ")[2] for row in rows], ["phone", "login pty", "transcript", "tablet", "host state"])
        self.assertIn("| 09:34:43.000 | 01:23.0 | transcript | he said: \"why did it ask again\" |", "".join(r + "\n" for r in rows))
        self.assertIn("| 09:33:16.000 | -00:04.0* | phone | before the recording |", "\n".join(rows))  # outside the recording: starred
        self.assertIn("| 09:41:40.000 | 08:20.0* | host state | after the recording |", "\n".join(rows))
        self.assertIn("busy=job |", md)
        self.assertIn("+/-2 s", md)
        self.assertIn("No debug-events.jsonl: test note", md)
        self.assertIn("| wall (UTC) | video | source | line |", md)

    def test_the_video_time_of_a_phrase_is_exact_not_the_anchor_estimate(self):
        events = tl.transcript_events([{"start_s": 12.5, "end_s": 14.0, "text": "hello"}], 1000.0)
        md = tl.render_timeline("x", events, 1003.0, 2.0)  # the estimate moved by hand: the phrase is still at 12.5 s in the file
        self.assertIn("| 00:16:52.500 | 00:12.5 | transcript |", md)

    def test_pipes_and_newlines_in_a_line_do_not_break_the_table(self):
        md = tl.render_timeline("x", [tl.make_event(1.0, "phone", "a | b\nc")], 0.0, 2.0)
        self.assertIn("| a \\| b c |", md)

    def test_read_events_skips_bad_lines(self):
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        path = tmp / "debug-events.jsonl"
        path.write_text(json.dumps(tl.make_event(1, "host state", "ok")) + '\nnot json\n{"t": "x"}\n' + json.dumps({"t": 2, "src": "login pty", "text": "also ok"}) + "\n")
        self.assertEqual([e["text"] for e in tl.read_events(path)], ["ok", "also ok"])
        self.assertEqual(tl.read_events(tmp / "missing.jsonl"), [])

    def test_live_line(self):
        event = tl.make_event(1762940083.4, "tablet", "host GET /v1/accounts -> 200 3ms")
        self.assertEqual(tl.live_line(event, 1762940000.0), "09:34:43.400  v~01:23.4   tablet      host GET /v1/accounts -> 200 3ms")
        self.assertIn("v?", tl.live_line(event, None))


class SinkTest(unittest.TestCase):
    def test_every_line_is_redacted_again_at_the_sink_and_lands_in_both_files_and_on_the_terminal(self):
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        seen = []
        anchor = tl.Anchor(100.0)
        sink = tl.Sink(tmp, redactor(), anchor, terminal=seen.append)
        sink.emit(105.0, "login pty", f"0123| Paste code here if prompted > {CODE}")
        anchor.epoch = 101.0  # a better estimate arrived: the live view follows it
        sink.emit(106.0, "host state", "session 0123: state=done")
        sink.close()
        live, events = (tmp / "live.log").read_text(), (tmp / "debug-events.jsonl").read_text()
        for text in (live, events, "".join(seen)):
            self.assertNotIn(CODE, text)
            self.assertNotIn("0AeaYSHDxyz", text)
        self.assertIn("v~00:05.0", seen[0])
        self.assertIn("v~00:05.0", seen[1])  # 106 - 101
        self.assertEqual([json.loads(line)["src"] for line in events.splitlines()], ["login pty", "host state"])
        self.assertIn("live view of the review", live.splitlines()[0])


class FakeApp:
    """The app's sandbox as run-as shows it: a dict of path -> bytes plus mtimes, and the commands the follower may use (ls, stat, cat, tail)."""

    def __init__(self):
        self.files, self.mtime, self.calls, self.now = {}, {}, [], 1000.0
        self.broken = False

    def put(self, path, data, mtime=None):
        self.files[path] = data if isinstance(data, bytes) else data.encode()
        self.mtime[path] = int(self.now if mtime is None else mtime)

    def append(self, path, data):
        self.put(path, self.files.get(path, b"") + (data if isinstance(data, bytes) else data.encode()))

    def __call__(self, *args):
        self.calls.append(args)
        if self.broken:
            return False, b"run-as: not debuggable"
        command, rest = args[0], args[1:]
        if command == "ls" and rest[0] == "files":
            return True, b"jobserver\nsessions"
        if command == "ls":
            prefix = rest[0].rstrip("/") + "/"
            names = sorted({p[len(prefix):].split("/")[0] for p in self.files if p.startswith(prefix)})
            return (True, "\n".join(names).encode()) if names else (False, b"ls: no such file")
        if command == "stat":
            lines = [f"{self.mtime[p]},{len(self.files[p])},{p}" for p in rest[2:] if p in self.files]
            return len(lines) == len(rest[2:]), "\n".join(lines).encode()
        if command == "cat":
            return (True, self.files[rest[0]]) if rest[0] in self.files else (False, b"")
        if command == "tail":
            offset = int(rest[1].lstrip("+")) - 1
            return (True, self.files[rest[2]][offset:]) if rest[2] in self.files else (False, b"")
        return False, b""


class FileTailTest(unittest.TestCase):
    def test_a_fake_hosts_lines_become_tablet_events_without_the_tag_and_a_cut_line_waits(self):
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        sink = tl.Sink(tmp, redactor(), tl.Anchor(1000.0))
        log = tmp / "host.log"
        tail = tl.FileTail(log, "tablet", sink, interval=0.05)
        tail.drain()  # the file is not there yet: nothing, no error
        log.write_text("PbaDebug 1762940001.250 host GET /v1/accounts -> 200 3ms\nPbaDebug host POST /v1/logins -> 409 7ms busy=job\nPbaDebug host GET /v1/h")
        tail.drain()
        with open(log, "a") as handle:
            handle.write("ealth -> 200 1ms\nNOTE: some stderr line with " + CODE + "\n")
        tail.finish()
        sink.close()
        events = tl.read_events(tmp / "debug-events.jsonl")
        self.assertEqual([e["src"] for e in events], ["tablet"] * 4)
        self.assertEqual([e["text"] for e in events][:3], ["host GET /v1/accounts -> 200 3ms", "host POST /v1/logins -> 409 7ms busy=job", "host GET /v1/health -> 200 1ms"])
        self.assertEqual(events[0]["t"], 1762940001.25, "a stamped line keeps the time the host gave it")
        self.assertGreater(events[1]["t"], 1762940002.0, "a line with no stamp is stamped on arrival")
        self.assertNotIn(CODE, (tmp / "live.log").read_text() + (tmp / "debug-events.jsonl").read_text())


class Follower(unittest.TestCase):
    S, A = "files/sessions", "files/jobserver/acp/sessions"

    def setUp(self):
        self.app, self.out, self.clock = FakeApp(), [], [1000.0]
        self.follower = tl.HostFollower(self.app, lambda t, src, text: self.out.append((t, src, text)), clock=lambda: self.clock[0])

    def poll(self, advance=1.0):
        self.clock[0] += advance
        self.app.now = self.clock[0]
        self.assertTrue(self.follower.poll())
        taken, self.out = self.out, []
        return taken

    def test_the_first_poll_is_a_baseline_nothing_that_existed_is_replayed(self):
        self.app.put(f"{self.S}/old0000000000001/status.json", json.dumps({"state": "done"}), mtime=10)
        self.app.put(f"{self.S}/old0000000000001/output.log", "yesterday\n")
        self.app.put(f"{self.A}/oldacp/state.json", json.dumps({"state": "idle"}), mtime=10)
        self.app.put(f"{self.A}/oldacp/log.jsonl", json.dumps({"seq": 1, "kind": "x"}) + "\n", mtime=10)
        self.app.put("files/jobserver/accounts.json", json.dumps({"accounts": [{"harness": "agy", "state": "signed_in"}]}))
        self.app.put(f"{self.S}/last-error.json", json.dumps({"action": "login", "error": "old"}))
        first = self.poll()
        self.assertEqual([text for _, _, text in first], ["accounts at start: agy=signed_in"])
        self.assertEqual(self.poll(), [])  # nothing changed, nothing shown
        self.assertFalse([c for c in self.app.calls if c[0] == "cat" and "old" in c[1]], "an old finished session was fetched")

    def test_a_new_login_session_shows_its_state_and_each_chunk_of_its_terminal_with_its_poll_time(self):
        self.poll()
        sid = "20261112a1b2c3d4"
        self.app.put(f"{self.S}/{sid}/status.json", json.dumps({"id": sid, "state": "running", "harness": "agy", "action": "login", "argv": ["agy", "secret-flag"],
                                                                "links": ["https://a.example/x?code=1"], "device_codes": [], "screen_tail": CODE}))
        self.app.put(f"{self.S}/{sid}/output.log", "\x1b[1mWelcome\x1b[0m\nOpen the link\n")
        first = self.poll()
        self.assertEqual([(src, text) for _, src, text in first],
                         [("host state", "session a1b2c3d4: state=running harness=agy action=login links_seen=1 device_codes_seen=0"),
                          ("login pty", "a1b2c3d4| Welcome"), ("login pty", "a1b2c3d4| Open the link")])
        self.assertEqual({t for t, _, _ in first}, {1002.0})
        self.app.append(f"{self.S}/{sid}/output.log", "Paste code here if prompted > ")  # a prompt: no newline
        self.assertEqual(self.poll(), [])  # the first time it is seen: wait one poll for it to settle
        settled = self.poll()
        self.assertEqual([(t, text) for t, _, text in settled], [(1004.0, "a1b2c3d4| [no newline] Paste code here if prompted >")])
        self.assertEqual(self.poll(), [])  # not repeated
        self.app.append(f"{self.S}/{sid}/output.log", f"{CODE}\nSigned in\n")
        later = self.poll()
        self.assertEqual([text for _, _, text in later][-1], "a1b2c3d4| Signed in")
        self.assertIn(CODE, later[0][2], "(the follower reports what the app wrote; the sink is what redacts it)")
        self.app.put(f"{self.S}/{sid}/status.json", json.dumps({"id": sid, "state": "done", "harness": "agy", "action": "login", "exit_code": 0, "links": [], "device_codes": []}))
        done = self.poll()
        self.assertEqual([text for _, _, text in done], ["session a1b2c3d4: state=done exit_code=0 links_seen=0"])
        self.assertEqual(self.poll(), [])
        shown = " ".join(text for _, _, text in done)
        self.assertNotIn("secret-flag", shown)

    def test_the_file_with_the_pasted_text_the_token_and_the_pairing_are_never_read(self):
        self.poll()
        sid = "20261112a1b2c3d4"
        self.app.put(f"{self.S}/{sid}/status.json", json.dumps({"state": "running"}))
        self.app.put(f"{self.S}/{sid}/output.log", "hi\n")
        self.app.put(f"{self.S}/{sid}/input", CODE)
        self.app.put("files/jobserver/token", "TOKEN")
        self.app.put("files/pairing.json", "PIN")
        self.poll(), self.poll()
        touched = " ".join(" ".join(call) for call in self.app.calls)
        for name in ("input", "token", "pairing", "screen.txt"):
            self.assertNotIn(name, touched)
        self.assertEqual({call[0] for call in self.app.calls}, {"ls", "stat", "cat", "tail"})  # read only

    def test_a_long_burst_of_terminal_lines_is_cut_and_counted(self):
        self.poll()
        sid = "20261112a1b2c3d4"
        self.app.put(f"{self.S}/{sid}/status.json", json.dumps({"state": "running"}))
        self.app.put(f"{self.S}/{sid}/output.log", "".join(f"frame {n}\n" for n in range(30)))
        lines = [text for _, src, text in self.poll() if src == "login pty"]
        self.assertEqual(len(lines), tl.MAX_PER_POLL + 1)
        self.assertEqual(lines[-1], f"a1b2c3d4| (+{30 - tl.MAX_PER_POLL} more lines)")

    def test_acp_state_changes_and_events_without_their_text(self):
        self.poll()
        base = f"{self.A}/acps0001"
        self.app.put(f"{base}/state.json", json.dumps({"id": "acps0001", "harness": "claude", "state": "running", "attention": "none", "turn": {"seq": 3}, "pending": ["x"], "error": None}))
        self.app.put(f"{base}/log.jsonl", json.dumps({"seq": 1, "t": 1001.5, "kind": "turn_started", "request_id": "r1"}) + "\n" +
                     json.dumps({"seq": 2, "t": 1001.9, "kind": "agent_message", "text": "a private paragraph " * 5}) + "\n" + '{"seq": 3, "t": 1002.0')
        out = self.poll()
        self.assertEqual(out[0][1:], ("host state", "acp acps0001: harness=claude state=running attention=none turn=3 pending=1"))
        self.assertEqual([(t, text) for t, _, text in out[1:]], [(1001.5, "acp acps0001 #1 turn_started request_id=r1"), (1001.9, "acp acps0001 #2 agent_message text_len=100")])
        self.assertNotIn("private", str(out))
        self.app.append(f"{base}/log.jsonl", ', "kind": "turn_ended", "stop_reason": "end_turn"}\n')
        done = self.poll()
        self.assertEqual([text for _, _, text in done], ["acp acps0001 #3 turn_ended stop_reason=end_turn"])  # the cut line waited for its end
        self.app.put(f"{base}/state.json", json.dumps({"id": "acps0001", "harness": "claude", "state": "idle", "turn": None, "pending": []}))
        self.assertEqual([text for _, _, text in self.poll()], ["acp acps0001: state=idle turn=none pending=0"])

    def test_the_real_acp_envelopes_keep_their_meaning_and_lose_their_text(self):
        """AcpSession.emit's records: host events nest {type, ...} under "event"; client, update, request and response records nest the
        JSON-RPC frame under "msg"."""
        cases = [
            ({"seq": 4, "t": 1, "epoch": 1, "kind": "host", "event": {"type": "adapter_exited", "code": 139, "signal": None}}, "#4 host adapter_exited code=139"),
            ({"seq": 5, "t": 1, "epoch": 1, "kind": "host", "event": {"type": "turn_ended", "reason": "stalled"}}, "#5 host turn_ended reason=stalled"),
            ({"seq": 6, "t": 1, "epoch": 1, "kind": "client", "client": "c1", "queued": True,
              "msg": {"jsonrpc": "2.0", "id": 3, "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "PRIVATE words"}]}}},
             "#6 client session/prompt text_len=13 queued"),
            ({"seq": 7, "t": 1, "epoch": 1, "kind": "update",
              "msg": {"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "PRIVATE"}}}}},
             "#7 update session/update update=agent_message_chunk text_len=7"),
            ({"seq": 8, "t": 1, "epoch": 1, "kind": "response", "msg": {"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn"}}}, "#8 response stopReason=end_turn"),
            ({"seq": 9, "t": 1, "epoch": 1, "kind": "response", "msg": {"jsonrpc": "2.0", "id": 4, "error": {"code": -32603, "message": "PRIVATE"}}}, "#9 response error=-32603"),
        ]
        for event, expected in cases:
            text = tl.summarize_acp_event(event)
            self.assertNotIn("PRIVATE", text)
            self.assertEqual(text, expected)

    def test_an_acp_record_longer_than_one_read_is_skipped_and_the_follower_moves_on(self):
        self.poll()
        base = f"{self.A}/acps0002"
        self.app.put(f"{base}/state.json", json.dumps({"state": "running"}))
        self.app.put(f"{base}/log.jsonl", json.dumps({"seq": 1, "t": 1001.0, "kind": "x", "text": "y" * (tl.CHUNK + 10)}) + "\n"
                     + json.dumps({"seq": 2, "t": 1001.5, "kind": "after"}) + "\n")
        texts = [t for _, _, t in self.poll()] + [t for _, _, t in self.poll()]
        self.assertTrue(any("was skipped" in t for t in texts), texts)
        self.assertIn("acp acps0002 #2 after", texts)
        self.assertEqual(self.poll(), [])
        # skipping, then the log is rewritten shorter (the cap): the first record of the new file is not taken for the rest of the old one
        self.app.append(f"{base}/log.jsonl", json.dumps({"seq": 3, "kind": "big", "text": "z" * (tl.CHUNK + 10)}))
        self.poll()
        self.app.put(f"{base}/log.jsonl", json.dumps({"seq": 9, "t": 1003.0, "kind": "kept"}) + "\n")
        self.assertIn("acp acps0002 #9 kept", [t for _, _, t in self.poll()])

    def test_acp_event_times_are_moved_by_the_hosts_clock_offset(self):
        follower = tl.HostFollower(self.app, lambda t, src, text: self.out.append((t, src, text)), clock=lambda: self.clock[0], shift=2.5)
        self.follower = follower
        self.poll()
        base = f"{self.A}/acps0003"
        self.app.put(f"{base}/state.json", json.dumps({"state": "running"}))
        self.app.put(f"{base}/log.jsonl", json.dumps({"seq": 1, "t": 1000.0, "kind": "host", "event": {"type": "started"}}) + "\n")
        event = next(e for e in self.poll() if "#1" in e[2])
        self.assertEqual(event[0], 1002.5)

    def test_accounts_and_the_last_error(self):
        self.app.put("files/jobserver/accounts.json", json.dumps({"accounts": [{"harness": "agy", "provider": None, "state": "unknown", "checked": None},
                                                                              {"harness": "pi", "provider": "openai", "state": "signed_in", "checked": 1.0}]}))
        self.assertEqual([t for _, _, t in self.poll()], ["accounts at start: agy=unknown, pi=signed_in"])
        self.app.put("files/jobserver/accounts.json", json.dumps({"accounts": [{"harness": "agy", "provider": None, "state": "signed_in", "checked": 7.0},
                                                                              {"harness": "pi", "provider": "openai", "state": "signed_in", "checked": 9.0}]}))
        self.app.put(f"{self.S}/last-error.json", json.dumps({"action": "login", "harness": "agy", "error": "java.io.IOException: no space", "time_utc": "t"}))
        out = [t for _, _, t in self.poll()]
        self.assertEqual(out, ["account agy: unknown -> signed_in provider=-", "account pi: checked again, still signed_in",
                               "last error: action=login harness=agy error=java.io.IOException: no space time_utc=t"])

    def test_an_unreadable_app_stops_the_follower_with_a_reason(self):
        self.app.broken = True
        self.assertFalse(self.follower.poll())
        self.assertIn("cannot be read", self.follower.failure)

    def test_a_log_that_shrinks_is_read_from_the_start_again(self):
        self.poll()
        sid = "20261112a1b2c3d4"
        self.app.put(f"{self.S}/{sid}/status.json", json.dumps({"state": "running"}))
        self.app.put(f"{self.S}/{sid}/output.log", "one\ntwo\n")
        self.poll()
        self.app.put(f"{self.S}/{sid}/output.log", "three\n")
        self.assertEqual([t for _, s, t in self.poll() if s == "login pty"], ["a1b2c3d4| three"])


class Timer(unittest.TestCase):
    def test_the_stamp_names_the_video_time_the_wall_time_and_the_bound(self):
        self.assertEqual(tl.stamp_text(83.44, 1762940000.0, 2.0), "v 01:23.4  w 09:34:43.4Z  +/-2s")

    def test_the_still_filter_scales_and_burns_a_static_stamp(self):
        vf = tl.still_filter(720, 83.44, 1762940000.0, 2.0)
        self.assertTrue(vf.startswith("scale='min(720,iw)':-2,drawtext=text='v 01\\:23.4  w 09\\:34\\:43.4Z  +/-2s':"))

    def test_the_clip_filter_shifts_the_frame_clock_by_the_cut_start_and_back(self):
        vf = tl.clip_filter(7.0, 1762940000.0, 2.0)
        self.assertTrue(vf.startswith("drawtext=text='v %{pts\\:hms\\:7.000}  w %{pts\\:gmtime\\:1762940007.000\\:%H\\\\\\:%M\\\\\\:%S}Z  +/-2s'"))
        self.assertNotIn("setpts", vf)  # the clip's own timestamps stay as ffmpeg makes them (0 at the cut)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_ffmpeg_accepts_both_filters_and_the_clip_keeps_its_length(self):
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        source = tmp / "src.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=360x800:rate=10:duration=12", "-f", "lavfi", "-i", "sine=duration=12",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "libopus", str(source)], check=True)
        still = tmp / "still.png"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "4.0", "-i", str(source), "-frames:v", "1", "-vf", tl.still_filter(720, 4.0, 1762940000.0, 2.0), str(still)], check=True)
        self.assertGreater(still.stat().st_size, 1000)
        clip = tmp / "clip.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "4.000", "-i", str(source), "-t", "5.000", "-vf", tl.clip_filter(4.0, 1762940000.0, 2.0),
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-pix_fmt", "yuv420p", "-c:a", "libopus", "-b:a", "32k", str(clip)], check=True)
        length = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(clip)],
                                      capture_output=True, text=True, check=True).stdout)
        self.assertAlmostEqual(length, 5.0, delta=0.3)
        # the stamp is really on the frame: the same frame without it differs
        plain = tmp / "plain.png"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "4.0", "-i", str(source), "-frames:v", "1", "-vf", "scale='min(720,iw)':-2", str(plain)], check=True)
        self.assertNotEqual(plain.read_bytes(), still.read_bytes())


if __name__ == "__main__":
    unittest.main()
