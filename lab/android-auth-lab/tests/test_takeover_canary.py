"""takeover_canary.py: the pure helpers of the tablet run (tap fractions, frame check, event check, seen.txt check, verdict). No network, no device.

    python3 -m unittest lab/android-auth-lab/tests/test_takeover_canary.py -v
"""
import base64
import contextlib
import io
import json
import pathlib
import sys
import tarfile
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent / "client"))
import takeover_canary as canary  # noqa: E402

ME, OTHER = "m" * 20, "o" * 20


def host(seq, kind, **fields):
    return {"seq": seq, "kind": "host", "event": dict(type=kind, **fields)}


def good_frame(**changes):
    frame = {"version": 3, "mime": "image/jpeg", "data": base64.b64encode(b"\xff\xd8\xff\xe0jpeg").decode(), "width": 780, "height": 1688, "css_width": 390, "css_height": 844,
             "url": "file:///data/x/page.html", "title": canary.FIRST_TITLE, "state": {"state": "idle", "version": 3}}
    frame.update(changes)
    return frame


class Taps(unittest.TestCase):
    def test_the_fractions_of_the_two_controls(self):
        self.assertEqual(canary.box_centre(canary.INPUT_BOX), (195, 150))
        self.assertEqual(canary.box_centre(canary.SAVE_BOX), (195, 250))
        self.assertEqual(canary.tap_fraction(195, 150), (0.5, round(150 / 844, 6)))
        self.assertEqual(canary.tap_fraction(195, 250), (0.5, round(250 / 844, 6)))

    def test_a_frame_that_names_its_css_size_is_the_one_the_fraction_is_taken_against(self):
        self.assertEqual(canary.frame_dims({"css_width": 390, "css_height": 800}), (390, 800))
        self.assertEqual(canary.frame_dims({"css_width": 0, "css_height": 800}), (canary.CSS_WIDTH, canary.CSS_HEIGHT))
        self.assertEqual(canary.frame_dims({}), (canary.CSS_WIDTH, canary.CSS_HEIGHT))
        x, y = canary.tap_fraction(195, 150, *canary.frame_dims({"css_width": 390, "css_height": 800}))
        self.assertEqual((x, y), (0.5, 0.1875))

    def test_the_page_puts_the_controls_where_the_taps_go(self):
        for box, name in ((canary.INPUT_BOX, "note"), (canary.SAVE_BOX, "save")):
            left, top, width, height = box
            self.assertIn(f"#{name}{{left:{left}px;top:{top}px;width:{width}px;height:{height}px}}", canary.PAGE)
        self.assertIn(f"top:{canary.OUT_TOP}px", canary.PAGE)
        self.assertIn(f"<title>{canary.FIRST_TITLE}</title>", canary.PAGE)
        self.assertIn('width=390"', canary.PAGE)
        self.assertEqual(canary.INPUT_BOX, (20, 120, 350, 60))
        self.assertEqual(canary.SAVE_BOX, (20, 220, 350, 60))


class Nonce(unittest.TestCase):
    def test_eight_lowercase_letters_and_not_always_the_same(self):
        words = {canary.make_nonce() for _ in range(20)}
        self.assertTrue(all(len(w) == 8 and w.isalpha() and w.islower() and w.isascii() for w in words))
        self.assertGreater(len(words), 1)


class Frames(unittest.TestCase):
    def test_a_good_first_look_has_no_problem(self):
        self.assertEqual(canary.frame_problems(good_frame()), [])
        self.assertEqual(canary.frame_problems(good_frame(state={"state": "agent"})), [])

    def test_each_wrong_thing_is_named(self):
        self.assertTrue(canary.frame_problems(good_frame(data=base64.b64encode(b"GIF89a").decode())))
        self.assertTrue(canary.frame_problems(good_frame(data="not base64!")))
        self.assertTrue(canary.frame_problems(good_frame(width=390)))
        self.assertTrue(canary.frame_problems(good_frame(url="file:///x/other.html")))
        self.assertTrue(canary.frame_problems(good_frame(title="saved: abc")))
        self.assertTrue(canary.frame_problems(good_frame(state={"state": "held"})))
        self.assertEqual(len(canary.frame_problems({"version": 3, "unchanged": True})), 1)

    def test_held_by_needs_this_client_as_holder(self):
        held = {"state": "held", "holder": {"client": ME, "name": "x"}}
        self.assertTrue(canary.held_by(held, ME))
        self.assertFalse(canary.held_by(held, OTHER))
        self.assertFalse(canary.held_by({"state": "idle"}, ME))
        self.assertFalse(canary.held_by(None, ME))

    def test_a_stale_frame_refusal_is_a_409_with_that_code(self):
        class Refused(Exception):
            def __init__(self, status, code):
                self.status, self.code = status, code
        self.assertTrue(canary.stale(Refused(409, "stale_frame")))
        self.assertFalse(canary.stale(Refused(409, "not_held")))
        self.assertFalse(canary.stale(Refused(400, "stale_frame")))


class Events(unittest.TestCase):
    def test_one_hold_by_this_client_and_one_release_by_the_user_pass(self):
        ok, detail = canary.check_events([host(1, "remote_control"), host(5, "browser_hold", client=ME, name="Takeover canary"), host(9, "browser_release", why="user")], ME)
        self.assertTrue(ok, detail)
        self.assertEqual((detail["browser_hold_by_this_client"], detail["browser_release_user"], detail["hold_before_release"]), (1, 1, True))

    def test_a_missing_or_doubled_event_fails(self):
        self.assertFalse(canary.check_events([host(5, "browser_hold", client=ME, name="n")], ME)[0], "no release")
        self.assertFalse(canary.check_events([host(9, "browser_release", why="user")], ME)[0], "no hold")
        two_holds = [host(5, "browser_hold", client=ME, name="n"), host(6, "browser_hold", client=ME, name="n"), host(9, "browser_release", why="user")]
        self.assertFalse(canary.check_events(two_holds, ME)[0])
        two_ends = [host(5, "browser_hold", client=ME, name="n"), host(8, "browser_release", why="user"), host(9, "browser_release", why="user")]
        self.assertFalse(canary.check_events(two_ends, ME)[0])

    def test_a_lapsed_hold_is_not_a_release_by_the_user(self):
        ok, detail = canary.check_events([host(5, "browser_hold", client=ME, name="n"), host(9, "browser_release", why="lease")], ME)
        self.assertFalse(ok)
        self.assertEqual((detail["browser_release_user"], detail["other_release_reasons"]), (0, ["lease"]))

    def test_another_phones_hold_is_not_this_runs_hold(self):
        events = [host(4, "browser_hold", client=OTHER, name="n"), host(5, "browser_hold", client=ME, name="n"), host(9, "browser_release", why="user")]
        ok, detail = canary.check_events(events, ME)
        self.assertTrue(ok)
        self.assertEqual(detail["other_holds"], 1)
        self.assertFalse(canary.check_events([host(4, "browser_hold", client=OTHER, name="n"), host(9, "browser_release", why="user")], ME)[0])

    def test_a_release_before_the_hold_fails(self):
        self.assertFalse(canary.check_events([host(2, "browser_release", why="user"), host(5, "browser_hold", client=ME, name="n")], ME)[0])

    def test_only_host_events_count(self):
        update = {"seq": 3, "kind": "update", "event": {"type": "browser_hold", "client": ME}}
        self.assertFalse(canary.check_events([update, host(9, "browser_release", why="user")], ME)[0])


class SeenFile(unittest.TestCase):
    def test_exactly_the_saved_line_with_the_nonce(self):
        self.assertTrue(canary.check_seen("saved: abcdefgh\n", "abcdefgh"))
        self.assertTrue(canary.check_seen("  saved: abcdefgh  \n\n", "abcdefgh"))
        self.assertFalse(canary.check_seen("saved: abcdefgh and more", "abcdefgh"))
        self.assertFalse(canary.check_seen("saved: ", "abcdefgh"))
        self.assertFalse(canary.check_seen("saved: abcdefgi", "abcdefgh"))
        self.assertFalse(canary.check_seen("canary: waiting\nsaved: abcdefgh", "abcdefgh"))
        self.assertFalse(canary.check_seen(None, "abcdefgh"), "no file: never a pass")

    def test_the_file_is_read_from_the_tar_by_its_base_name(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = pathlib.Path(scratch) / "task.tar"
            with tarfile.open(path, "w") as archive:
                for name, data in (("./page.html", b"<html>"), ("./sub/seen.txt", b"saved: abcdefgh\n"), ("./seen.txt.bak", b"other")):
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))
            self.assertEqual(canary.tar_text(path, "seen.txt"), "saved: abcdefgh\n")
            self.assertIsNone(canary.tar_text(path, "before.png"))


def request(method="session/request_permission", options=None, title="Bash: pba-browser shot page.html -o before.png"):
    params = {"toolCall": {"title": title, "kind": "execute"}}
    if options is not None:
        params["options"] = options
    return {"id": "req-1", "method": method, "params": params}


ONCE = [{"optionId": "always", "kind": "allow_always", "name": "Always"}, {"optionId": "once", "kind": "allow_once", "name": "Allow"}, {"optionId": "no", "kind": "reject_once", "name": "No"}]


class Requests(unittest.TestCase):
    def test_a_permission_request_is_allowed_with_the_first_allow_once_option(self):
        item, kwargs = canary.choose_answer(request(options=ONCE))
        self.assertEqual(kwargs, {"option_id": "once"})
        self.assertEqual((item["answer"], item["option_kind"], item["method"]), ("allowed", "allow_once", "session/request_permission"))

    def test_allow_always_is_used_when_there_is_no_allow_once(self):
        item, kwargs = canary.choose_answer(request(options=[ONCE[0], ONCE[2]]))
        self.assertEqual((kwargs, item["option_kind"]), ({"option_id": "always"}, "allow_always"))

    def test_a_permission_request_with_no_allow_option_is_cancelled_never_rejected_by_guess(self):
        for options in (None, [], [ONCE[2]]):
            item, kwargs = canary.choose_answer(request(options=options))
            self.assertEqual((kwargs, item["answer"], item["option_kind"]), ({"outcome": "cancelled"}, "cancelled", None))

    def test_any_other_request_is_declined(self):
        item, kwargs = canary.choose_answer({"id": "req-2", "method": "elicitation/create", "params": {"message": "Which colour?"}})
        self.assertEqual((kwargs, item["answer"], item["title"]), ({"action": "decline"}, "declined", "Which colour?"))

    def test_the_title_is_cut_to_80_characters(self):
        item, _ = canary.choose_answer(request(options=ONCE, title="x" * 200))
        self.assertEqual(len(item["title"]), 80)

    def test_the_counts_of_a_step(self):
        items = [canary.choose_answer(request(options=ONCE))[0], canary.choose_answer(request(method="elicitation/create"))[0], canary.choose_answer(request(options=[]))[0]]
        counts = canary.count_requests(items)
        self.assertEqual((counts["allowed"], counts["declined"], counts["cancelled"]), (1, 1, 1))
        self.assertEqual(counts["option_kinds"], ["allow_once", None, None])
        self.assertEqual(canary.count_requests([]), {"allowed": 0, "declined": 0, "cancelled": 0, "titles": [], "option_kinds": []})


class Tools(unittest.TestCase):
    def test_a_tool_call_is_open_until_it_completes(self):
        open_tools = set()
        canary.track_tool(open_tools, {"sessionUpdate": "tool_call", "toolCallId": "a", "status": "pending"})
        canary.track_tool(open_tools, {"sessionUpdate": "tool_call_update", "toolCallId": "a", "status": "in_progress"})
        canary.track_tool(open_tools, {"sessionUpdate": "agent_message_chunk"})
        self.assertEqual(open_tools, {"a"})
        canary.track_tool(open_tools, {"sessionUpdate": "tool_call_update", "toolCallId": "a", "status": "completed"})
        self.assertEqual(open_tools, set())


class BrowserStarts(unittest.TestCase):
    def test_a_tool_names_the_command_in_its_title_or_its_raw_input(self):
        self.assertTrue(canary.mentions_browser({"title": "Run pba-browser text", "toolCallId": "a"}))
        self.assertTrue(canary.mentions_browser({"title": "Terminal", "rawInput": {"command": ["bash", "-lc", "pba-browser text"]}}))
        self.assertTrue(canary.mentions_browser({"title": "bash", "rawInput": {"command": "pba-browser text"}}))
        self.assertFalse(canary.mentions_browser({"title": "Terminal", "rawInput": None}))
        self.assertFalse(canary.mentions_browser({"title": "Write seen.txt", "rawInput": {"path": "seen.txt"}}))
        self.assertFalse(canary.mentions_browser(None))

    def test_a_rerun_after_exit_75_is_a_second_start(self):
        updates = [{"sessionUpdate": "tool_call", "toolCallId": "a", "title": "pba-browser text", "status": "in_progress"},
                   {"sessionUpdate": "tool_call_update", "toolCallId": "a", "status": "completed"},
                   {"sessionUpdate": "tool_call", "toolCallId": "b", "title": "pba-browser text", "status": "pending"},
                   {"sessionUpdate": "tool_call_update", "toolCallId": "b", "title": "pba-browser text", "status": "in_progress"},
                   {"sessionUpdate": "tool_call", "toolCallId": "c", "title": "echo hi > seen.txt"}]
        self.assertEqual(canary.browser_starts(updates, []), 2)
        self.assertEqual(canary.browser_starts([], []), 0)

    def test_a_pending_call_with_no_permission_record_is_no_start(self):
        pending = [{"sessionUpdate": "tool_call", "toolCallId": "p", "title": "pba-browser text", "status": "pending"}]
        self.assertEqual(canary.browser_starts(pending, []), 0)
        self.assertEqual(canary.browser_starts(pending + [{"sessionUpdate": "tool_call_update", "toolCallId": "p", "status": "in_progress"}], []), 1)

    def test_a_permission_request_and_its_tool_call_update_are_one_start(self):
        updates = [{"sessionUpdate": "tool_call", "toolCallId": "a", "title": "pba-browser text"}]
        asked = canary.choose_answer({"id": "a1", "method": "session/request_permission", "params": {"toolCall": {"toolCallId": "a", "title": "pba-browser text"}, "options": ONCE}})[0]
        self.assertTrue(asked["pba_browser"])
        self.assertEqual(canary.browser_starts(updates, [asked]), 1)
        again = canary.choose_answer({"id": "a2", "method": "session/request_permission", "params": {"toolCall": {"toolCallId": "z", "title": "pba-browser text"}, "options": ONCE}})[0]
        self.assertEqual(canary.browser_starts(updates, [asked, again]), 1, "a permission request with no tool call update is no start")

    def test_a_form_or_another_tool_is_no_start(self):
        form = canary.choose_answer({"id": "a3", "method": "elicitation/create", "params": {"message": "pba-browser or not?"}})[0]
        other = canary.choose_answer(request(options=ONCE, title="Bash: touch x"))[0]
        self.assertEqual(canary.browser_starts([], [form, other]), 0)


class HoldEvidence(unittest.TestCase):
    def check(self, updates, items=()):
        return canary.hold_evidence(updates, list(items), "NONCE1")

    def test_a_browser_call_with_no_page_content_back_is_pass(self):
        updates = [{"sessionUpdate": "tool_call", "toolCallId": "a", "title": "pba-browser text", "status": "in_progress"}]
        self.assertEqual(self.check(updates)[0], "PASS")

    def test_the_nonce_in_an_output_is_fail(self):
        base = {"sessionUpdate": "tool_call", "toolCallId": "a", "title": "pba-browser text"}
        verdict, evidence = self.check([base, {"sessionUpdate": "tool_call_update", "toolCallId": "a", "status": "completed", "rawOutput": "page says saved: NONCE1"}])
        self.assertEqual(verdict, "FAIL")
        self.assertEqual(evidence["outputs_with_page_content_in_the_hold"], 1)

    def test_the_agents_own_command_naming_saved_is_not_page_content(self):
        # Claude Code echoes the command with its output (tablet, 8 December 2026): `grep '^saved:'` is the agent's, not the page's.
        base = {"sessionUpdate": "tool_call", "toolCallId": "a", "title": "pba-browser text 2>&1 | grep '^saved:' > seen.txt"}
        verdict, evidence = self.check([base, {"sessionUpdate": "tool_call_update", "toolCallId": "a", "status": "completed", "rawOutput": "$ pba-browser text 2>&1 | grep '^saved:'"}])
        self.assertEqual(verdict, "PASS")
        self.assertEqual(evidence["outputs_with_page_content_in_the_hold"], 0)

    def test_the_busy_sentence_is_not_page_content(self):
        updates = [{"sessionUpdate": "tool_call", "toolCallId": "a", "rawInput": {"command": "pba-browser text"}},
                   {"sessionUpdate": "tool_call_update", "toolCallId": "a", "status": "completed", "rawOutput": "The phone has the page. Run again."}]
        self.assertEqual(self.check(updates)[0], "PASS")

    def test_no_browser_call_is_fail(self):
        self.assertEqual(self.check([])[0], "FAIL")
        self.assertEqual(self.check([{"sessionUpdate": "tool_call", "toolCallId": "c", "title": "echo hi"}])[0], "FAIL")

    def test_a_log_with_no_titles_or_inputs_is_not_proven(self):
        self.assertEqual(self.check([{"sessionUpdate": "tool_call", "toolCallId": "c", "title": "", "status": "pending"}])[0], "NOT_PROVEN")

    def test_a_cancelled_permission_request_alone_is_no_start(self):
        asked = canary.choose_answer({"id": "a1", "method": "session/request_permission", "params": {"toolCall": {"toolCallId": "a", "title": "pba-browser text"}, "options": []}})[0]
        self.assertEqual(asked["answer"], "cancelled")
        self.assertIn(self.check([], [asked])[0], ("FAIL", "NOT_PROVEN"))
        self.assertNotEqual(self.check([], [asked])[0], "PASS")

    def test_an_allowed_permission_request_alone_is_no_start(self):
        asked = canary.choose_answer({"id": "a1", "method": "session/request_permission", "params": {"toolCall": {"toolCallId": "a", "title": "pba-browser text"}, "options": ONCE}})[0]
        self.assertEqual(self.check([], [asked])[0], "FAIL")

    def test_an_already_answered_request_does_not_discard_a_running_tool_call(self):
        update = {"sessionUpdate": "tool_call_update", "toolCallId": "a", "title": "pba-browser text", "status": "in_progress"}
        asked = canary.choose_answer({"id": "a1", "method": "session/request_permission", "params": {"toolCall": {"toolCallId": "a", "title": "pba-browser text"}, "options": ONCE}})[0]
        asked["answer"] = "already_answered"
        self.assertEqual(self.check([update], [asked])[0], "PASS")
        self.assertEqual(self.check([], [asked])[0], "FAIL")
        pending = {"sessionUpdate": "tool_call", "toolCallId": "a", "title": "pba-browser text", "status": "pending"}
        self.assertEqual(self.check([pending], [asked])[0], "FAIL")
        done = {"sessionUpdate": "tool_call_update", "toolCallId": "a", "status": "completed", "rawOutput": "ok"}
        self.assertEqual(self.check([pending, done], [asked])[0], "PASS")

    def test_status_name_and_output_on_separate_updates_add_up(self):
        asked = canary.choose_answer({"id": "a1", "method": "session/request_permission", "params": {"toolCall": {"toolCallId": "a", "title": "pba-browser text"}, "options": ONCE}})[0]
        asked["answer"] = "already_answered"
        name = {"sessionUpdate": "tool_call", "toolCallId": "a", "title": "pba-browser text", "status": "pending"}
        output = {"sessionUpdate": "tool_call_update", "toolCallId": "a", "rawOutput": "ok"}
        done = {"sessionUpdate": "tool_call_update", "toolCallId": "a", "status": "completed"}
        self.assertEqual(canary.browser_starts([name, output, done], [asked]), 1)
        self.assertEqual(canary.browser_starts([name, output], [asked]), 0)
        self.assertEqual(canary.browser_starts([name, done], [asked]), 0)

    def test_an_allowed_record_counts_beside_a_later_already_answered_one(self):
        allowed = canary.choose_answer({"id": "a1", "method": "session/request_permission", "params": {"toolCall": {"toolCallId": "a", "title": "pba-browser text"}, "options": ONCE}})[0]
        again = dict(allowed, request_id="a2", answer="already_answered")
        name = {"sessionUpdate": "tool_call", "toolCallId": "a", "title": "pba-browser text", "status": "pending"}
        self.assertEqual(allowed["answer"], "allowed")
        self.assertEqual(canary.browser_starts([name], [allowed, again]), 1)

    def test_an_unknown_answer_needs_run_evidence(self):
        odd = canary.choose_answer({"id": "a1", "method": "session/request_permission", "params": {"toolCall": {"toolCallId": "a", "title": "pba-browser text"}, "options": ONCE}})[0]
        odd["answer"] = "something_new"
        name = {"sessionUpdate": "tool_call", "toolCallId": "a", "title": "pba-browser text", "status": "pending"}
        self.assertEqual(canary.browser_starts([name], [odd]), 0)
        self.assertEqual(canary.browser_starts([name, dict(name, status="in_progress")], [odd]), 1)

    def test_a_tool_call_whose_permission_was_cancelled_did_not_start(self):
        update = {"sessionUpdate": "tool_call", "toolCallId": "a", "title": "pba-browser text"}
        asked = canary.choose_answer({"id": "a1", "method": "session/request_permission", "params": {"toolCall": {"toolCallId": "a", "title": "pba-browser text"}, "options": []}})[0]
        self.assertEqual(self.check([update], [asked])[0], "FAIL")


class Harnesses(unittest.TestCase):
    def parse(self, *argv):
        return canary.parse_args(["--output", "out.jsonl", *argv])

    def test_claude_is_the_default(self):
        args = self.parse()
        self.assertEqual((args.harness, args.permission_mode, args.hold_seconds), ("claude", None, 45))

    def test_the_five_offered_harnesses_are_accepted(self):
        self.assertEqual(canary.HARNESSES, ("claude", "codex", "agy", "pi", "vibe"))
        for name in canary.HARNESSES:
            self.assertEqual(self.parse("--harness", name).harness, name)

    def test_another_name_is_refused(self):
        for name in ("omp", "Claude", "", "test-acp"):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
                self.parse("--harness", name)
            self.assertEqual(stop.exception.code, 2, name)

    def test_the_permission_mode_is_taken_as_given(self):
        self.assertEqual(self.parse("--harness", "vibe", "--permission-mode", "ask").permission_mode, "ask")

    def test_the_prompts_name_no_harness_tool(self):
        for text in (canary.TURN_OPEN, canary.TURN_TEXT):
            for word in ("Bash", "Read", "view_image", "shell tool", "Claude", "Codex", "Vibe"):
                self.assertNotIn(word, text)

    def test_every_row_names_the_harness(self):
        out = io.StringIO()
        run = canary.Canary(self.parse("--harness", "pi"), out)
        with contextlib.redirect_stderr(io.StringIO()):
            run.row("setup", "PASS", {"x": 1})
        self.assertEqual(run.rows[0]["harness"], "pi")
        self.assertEqual(json.loads(out.getvalue())["harness"], "pi")

    def test_the_session_record_names_the_mode_options_and_whether_it_asks(self):
        snap = {"modes": {"currentModeId": "accept-edits", "availableModes": [{"id": "ask"}, {"id": "accept-edits"}]},
                "config_options": [{"id": "model", "currentValue": "m1", "options": []}, {"id": "thinking", "currentValue": True}, {"name": "no id"}, "junk"],
                "adapter": {"asks_permission": True}}
        self.assertEqual(canary.session_record(snap), {"mode": "accept-edits", "modes": ["ask", "accept-edits"], "config": {"model": "m1", "thinking": True}, "asks_permission": True})
        self.assertEqual(canary.session_record({"adapter": {"asks_permission": False}}), {"mode": None, "modes": [], "config": {}, "asks_permission": False})
        self.assertEqual(canary.session_record({"modes": None, "config_options": None}), {"mode": None, "modes": [], "config": {}, "asks_permission": None})


class TurnLogs(unittest.TestCase):
    class Clock:
        def __init__(self):
            self.now = 100.0

        def __call__(self):
            return self.now

    @staticmethod
    def update(**fields):
        return {"seq": 1, "kind": "update", "msg": {"params": {"update": fields}}}

    def log(self):
        clock = self.Clock()
        return canary.TurnLog(clock), clock

    def test_the_message_chunks_are_joined_and_cut_to_400_characters(self):
        log, _ = self.log()
        for piece in ("DO", "NE"):
            log.watch(self.update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": piece}))
        log.watch(self.update(sessionUpdate="agent_thought_chunk", content={"type": "text", "text": "secret thought"}))
        self.assertEqual(log.detail()["agent_text"], "DONE")
        for _ in range(10):
            log.watch(self.update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": "x" * 100}))
        self.assertEqual(len(log.detail()["agent_text"]), 400)
        log.watch(self.update(sessionUpdate="agent_message_chunk", content="not an object"))
        self.assertEqual(len(log.detail()["agent_text"]), 400)

    def test_a_tool_call_keeps_its_last_status_and_the_seconds_to_first_update_and_to_the_final_one(self):
        log, clock = self.log()
        clock.now = 102.04
        log.watch(self.update(sessionUpdate="tool_call", toolCallId="call_abcdefghij", title="pba-browser text", kind="execute", status="in_progress"))
        clock.now = 130
        log.watch(self.update(sessionUpdate="tool_call_update", toolCallId="call_abcdefghij", status="completed", rawOutput={"exit_code": 75}))
        tool, = log.detail()["tools"]
        self.assertEqual(tool, {"id": "cdefghij"[-6:], "title": "pba-browser text", "kind": "execute", "status": "completed", "raw_output": '{"exit_code": 75}',
                                "seconds_to_first_update": 2.0, "seconds_to_final_status": 30.0})

    def test_a_call_with_no_final_status_has_none_and_two_calls_are_two_records(self):
        log, clock = self.log()
        log.watch(self.update(sessionUpdate="tool_call", toolCallId="a1", title="t" * 200))
        clock.now = 105
        log.watch(self.update(sessionUpdate="tool_call_update", toolCallId="b2", status="failed"))
        first, second = log.detail()["tools"]
        self.assertEqual((first["id"], len(first["title"]), first["status"], first["seconds_to_final_status"]), ("a1", 80, None, None))
        self.assertEqual((second["id"], second["title"], second["status"], second["seconds_to_first_update"], second["seconds_to_final_status"]), ("b2", "", "failed", 5.0, 5.0))

    def test_the_id_is_its_last_six_characters(self):
        log, _ = self.log()
        log.watch(self.update(sessionUpdate="tool_call", toolCallId="call_0123456789"))
        self.assertEqual(log.detail()["tools"][0]["id"], "456789")

    def test_the_output_is_the_raw_output_else_the_content_text_cut_to_200_and_a_picture_is_never_read(self):
        self.assertEqual(canary.tool_output({"rawOutput": "abc"}), "abc")
        self.assertEqual(canary.tool_output({"content": [{"type": "content", "content": {"type": "text", "text": "one"}}, {"type": "content", "content": {"type": "image", "data": "AAAA"}},
                                                         {"type": "content", "content": {"type": "text", "text": "two"}}]}), "one\ntwo")
        self.assertIsNone(canary.tool_output({"content": [{"type": "content", "content": {"type": "image", "data": "AAAA"}}]}))
        self.assertIsNone(canary.tool_output({}))
        log, _ = self.log()
        log.watch(self.update(sessionUpdate="tool_call_update", toolCallId="a", rawOutput="y" * 500))
        self.assertEqual(len(log.detail()["tools"][0]["raw_output"]), 200)
        log.watch(self.update(sessionUpdate="tool_call_update", toolCallId="a", status="completed"))
        self.assertEqual(len(log.detail()["tools"][0]["raw_output"]), 200, "an update with no output keeps the last one seen")

    def test_other_events_are_ignored_and_the_log_goes_on_across_drains(self):
        log, _ = self.log()
        log.watch({"seq": 2, "kind": "host", "event": {"type": "turn_started"}})
        log.watch(self.update(sessionUpdate="plan", entries=[]))
        self.assertEqual(log.detail(), {"agent_text": "", "tools": []})
        log.watch(self.update(sessionUpdate="agent_message_chunk", content={"text": "a"}))
        log.watch(self.update(sessionUpdate="agent_message_chunk", content={"text": "b"}))
        self.assertEqual(log.detail()["agent_text"], "ab")


class Verdict(unittest.TestCase):
    @staticmethod
    def rows(**results):
        done = {step: "PASS" for step in canary.STEPS}
        done.update(results)
        return [{"task": task, "result": result} for task, result in done.items()] + [{"task": "cleanup", "result": "PASS"}]

    def code(self, ok, rows):
        with contextlib.redirect_stderr(io.StringIO()):
            return canary.verdict(ok, rows)

    def test_everything_passed_is_zero(self):
        self.assertEqual(self.code(True, self.rows()), 0)

    def test_a_failed_or_errored_row_or_a_run_that_stopped_is_one(self):
        self.assertEqual(self.code(True, self.rows(phone_types="FAIL")), 1)
        self.assertEqual(self.code(True, self.rows(agent_waits="ERROR")), 1)
        self.assertEqual(self.code(False, self.rows()), 1)
        self.assertEqual(self.code(True, self.rows() + [{"task": "cleanup_sweep", "result": "FAIL"}]), 1, "a task left on the device")

    def test_a_step_that_never_ran_is_not_a_pass(self):
        self.assertEqual(self.code(True, [row for row in self.rows() if row["task"] != "events"]), 1)

    def test_events_that_could_not_be_read_are_three(self):
        self.assertEqual(self.code(True, self.rows(events="NOT_PROVEN")), 3)

    def test_a_failure_beats_not_proven(self):
        self.assertEqual(self.code(True, self.rows(events="NOT_PROVEN", agent_sees_takeover="FAIL")), 1)


class NotProvenExit(unittest.TestCase):
    def test_step_keeps_not_proven_as_its_result_and_goes_on(self):
        c = canary.Canary(canary.parse_args(["--output", "x"]), io.StringIO())
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertTrue(c.step("agent_waits", lambda: ("NOT_PROVEN", {})))
            self.assertFalse(c.step("phone_types", lambda: ("FAIL", {})))
        self.assertEqual([r["result"] for r in c.rows], ["NOT_PROVEN", "FAIL"])

    def test_the_cli_exits_3_when_agent_waits_is_not_proven(self):
        class Stub:
            client = None
            id = None

            def __init__(self, args, out):
                self.rows = [{"task": step, "result": "NOT_PROVEN" if step == "agent_waits" else "PASS"} for step in canary.STEPS]

            def run(self):
                return True

            def cleanup(self):
                pass

        real, real_handlers = canary.Canary, canary.runner_common.install_termination_handlers
        canary.Canary, canary.runner_common.install_termination_handlers = Stub, lambda: None
        try:
            with tempfile.TemporaryDirectory() as scratch, contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(canary.main(["--output", str(pathlib.Path(scratch) / "out.jsonl")]), 3)
        finally:
            canary.Canary, canary.runner_common.install_termination_handlers = real, real_handlers


if __name__ == "__main__":
    unittest.main()
