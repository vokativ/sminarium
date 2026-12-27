"""Workstation checks of the pure parts of the Antigravity Remote Control trial runner (the terms screen of agy 1.5.25)."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import agy_remote_trial as trial  # noqa: E402

BOX = "> [x] Yes, I agree to help improve Antigravity CLI by allowing"
HINT = "↑/↓ Navigate · enter Toggle"


class TermsScreenTest(unittest.TestCase):
    def test_cursor_on_the_ticked_box_only(self):
        self.assertTrue(trial.box_on_cursor(BOX))
        self.assertFalse(trial.box_on_cursor("> [ ] Yes, I agree to help improve Antigravity CLI by allowing"))
        self.assertFalse(trial.box_on_cursor("  [x] Yes, I agree to help improve Antigravity CLI by allowing"))
        self.assertFalse(trial.box_on_cursor(""))

    def test_enter_toggle_hint(self):
        self.assertTrue(trial.toggle_hint(["[Previous]      [Done]", HINT]))
        self.assertTrue(trial.toggle_hint(["[Previous]      [Done]", "Toggle"]))  # agy's first draw splits the hint line (tablet, 8 December 2026)
        self.assertFalse(trial.toggle_hint(["[Previous]      [Done]", "Done"]))
        self.assertFalse(trial.toggle_hint(None))

    def test_cursor_on_a_button(self):
        for line in ("> Done", ">  Done", "> [Done]", ">  Confirm", "> Confirm"):
            with self.subTest(line=line):
                self.assertTrue(trial.on_button(line))
        for line in (BOX, ">  Previous", "[Previous]      [Done]", "Done", ""):
            with self.subTest(line=line):
                self.assertFalse(trial.on_button(line))

    def test_buttons_share_one_row(self):
        row = ">  Previous       [Done]"
        self.assertEqual(trial.focus_item(row), "previous")
        self.assertTrue(trial.on_buttons_row(row))
        self.assertFalse(trial.on_button(row))  # the cursor is before Previous, not Done
        for done in ("[Previous]      >  Done", "[Previous]      > [Done]", "> Done", ">  Done"):
            with self.subTest(row=done):
                self.assertTrue(trial.on_button(done))
                self.assertEqual(trial.focus_item(done), "done")
        self.assertTrue(trial.on_button(">  Confirm"))
        self.assertIsNone(trial.focus_item(BOX))  # a box row has no item
        self.assertFalse(trial.on_buttons_row(BOX))
        self.assertTrue(trial.box_on_cursor("  " + BOX.strip()))

    def test_focus_line_of_status(self):
        self.assertEqual(trial.focus_of({"focus_line": ">  Previous"}), ">  Previous")
        self.assertEqual(trial.focus_of({"focus_line": None}), "")

    def test_confirm_button_is_not_agys_hint_row(self):
        self.assertTrue(trial.confirm_button(">  Confirm"))
        self.assertTrue(trial.confirm_button("[Previous]      [Confirm]"))
        self.assertFalse(trial.confirm_button("Confirm"))
        self.assertFalse(trial.confirm_button("↑/↓ Navigate · enter Confirm"))
        self.assertFalse(trial.confirm_button(""))

    def test_link_marks_are_counted_across_escapes(self):
        mark = "antigravity.google.com" + "/r/"
        self.assertEqual(trial.link_marks(b"plain text only"), 0)
        self.assertEqual(trial.link_marks(("see " + mark + "abc").encode()), 1)
        split = ("antigravity.google" + "\x1b[1m" + ".com/" + "\x1b]8;;x\x07" + "r/abc").encode()
        self.assertEqual(trial.link_marks(split), 1)

    def test_recorded_prompt_seen_is_safe(self):
        self.assertEqual(trial.recorded({"prompt_seen": "see https://x.example/accept"})["prompt_seen"], "[link line dropped]")
        self.assertEqual(trial.recorded({"prompt_seen": "Enter ABCD-EFGH to accept"})["prompt_seen"], "Enter <code> to accept")

    def test_first_words_skip_link_lines_and_mask(self):
        tail = ["What would you like to do today in this folder please", "[link line dropped]"]
        self.assertEqual(trial.first_words(tail), "What would you like to do today in")

    def test_recorded_drops_a_focus_line_that_holds_a_link(self):
        self.assertIsNone(trial.recorded({"focus_line": "> antigravity.google.com/x"})["focus_line"])
        self.assertIsNone(trial.recorded({"focus_line": "> https://accounts.example.com/o/oauth2"})["focus_line"])
        self.assertEqual(trial.recorded({"focus_line": "> Done"})["focus_line"], "> Done")

    def test_recorded_drops_other_urls_and_their_wrapped_rest(self):
        tail = ["Open https://accounts.example.com/o/oauth2/auth?x=1", "wrapped/rest?of=the&link=1", "A row with spaces", "see www.example.com/a", "tail_only_one_word"]
        out = trial.recorded({"screen_tail": tail, "terms_lines": ["terms at http://x.example/terms"]})
        self.assertEqual(out["screen_tail"], ["[link line dropped]", "[link line dropped]", "A row with spaces", "[link line dropped]", "[link line dropped]"])
        self.assertEqual(out["terms_lines"], ["[link line dropped]"])

    def test_recorded_masks_device_codes_and_long_runs(self):
        out = trial.recorded({"screen_tail": ["Enter the code ABCD-EFGH here", "key " + "q" * 24 + " end", "short_run_" + "q" * 10]})["screen_tail"]
        self.assertEqual(out, ["Enter the code <code> here", "key <token> end", "short_run_" + "q" * 10])


class TrialId(unittest.TestCase):
    def test_the_session_is_found_by_one_grep_over_every_remote_session(self):
        seen = []
        saved = trial.adb
        trial.adb = lambda *a, **k: (seen.append(a), "files/sessions/20261208T070000Z-agy-remote/status.json\n")[1]
        try:
            self.assertEqual(trial.find_session("a" * 16), "20261208T070000Z-agy-remote")
            trial.adb = lambda *a, **k: ""
            self.assertIsNone(trial.find_session("c" * 16))
            trial.adb = lambda *a, **k: "grep: files/sessions/*-agy-remote/status.json: No such file or directory\n"
            self.assertIsNone(trial.find_session("c" * 16))
        finally:
            trial.adb = saved
        self.assertEqual(len(seen), 1)
        command = seen[0][1]
        self.assertIn("sh -c", command)
        self.assertIn("files/sessions/*-agy-remote/status.json", command)
        self.assertIn("a" * 16, command)

    def test_key_and_terms_commands_carry_the_trial_id(self):
        sent = []
        saved, trial.am, old_id = trial.am, lambda *a: sent.append(a), trial.TRIAL_ID
        trial.TRIAL_ID = "f" * 16
        try:
            trial.press_key("enter")
        finally:
            trial.am, trial.TRIAL_ID = saved, old_id
        self.assertEqual(sent[0][-2:], ("trial_id", "f" * 16))


class LinkScan(unittest.TestCase):
    def test_grep_marker_decides(self):
        self.assertEqual(trial.count_files(0, "PBA_GREP_RC=1\n"), 0)
        self.assertEqual(trial.count_files(0, "a\nb\nPBA_GREP_RC=0\n"), 2)
        # no marker: run-as or sh never ran grep (a missing package, a refused run-as) -> unverified, never "none found"
        self.assertIsNone(trial.count_files(0, ""))
        self.assertIsNone(trial.count_files(0, "a\nb\n"))
        self.assertIsNone(trial.count_files(0, "PBA_GREP_RC=2\n"))
        self.assertIsNone(trial.count_files(0, "PBA_GREP_RC=127\n"))
        self.assertIsNone(trial.count_files(0, "PBA_GREP_RC=\n"))
        self.assertIsNone(trial.count_files(1, "PBA_GREP_RC=1\n"))
        self.assertIsNone(trial.count_files(None, "PBA_GREP_RC=1\n"))

    def test_scan_command_runs_grep_under_sh_with_the_marker(self):
        seen = []
        original = trial.run_command
        trial.run_command = lambda *a: (seen.append(a), (0, "PBA_GREP_RC=1\n"))[1] if len(seen) == 0 else (0, "")
        try:
            self.assertEqual(trial.link_counts("s1"), (0, 0))
        finally:
            trial.run_command = original
        self.assertEqual(seen[0][:2], ("adb", "shell"))
        self.assertIn("sh -c", seen[0][2])
        self.assertIn("echo PBA_GREP_RC=$?", seen[0][2])

    def test_a_failed_logcat_is_unread_not_clean(self):
        self.assertIsNone(trial.count_logcat(1, ""))
        self.assertIsNone(trial.count_logcat(None, ""))
        self.assertEqual(trial.count_logcat(0, ""), 0)

    def test_logcat_counts_link_lines_but_not_adbd(self):
        out = f"I/app : see {trial.LINK_MARK}x\nI/adbd : shell {trial.LINK_MARK}\nI/app : nothing\n"
        self.assertEqual(trial.count_logcat(0, out), 1)

    def test_unread_surface_is_unverified_and_not_true(self):
        self.assertEqual(trial.link_check(None), "unverified")
        self.assertIsNot(trial.link_check(None), True)
        self.assertIs(trial.link_check(0), True)
        self.assertIs(trial.link_check(2), False)

    def test_link_counts_uses_the_exit_statuses(self):
        replies = iter([(0, "PBA_GREP_RC=2\n"), (1, "")])
        original = trial.run_command
        trial.run_command = lambda *a: next(replies)
        try:
            self.assertEqual(trial.link_counts("s1"), (None, None))
        finally:
            trial.run_command = original

if __name__ == "__main__":
    unittest.main()
