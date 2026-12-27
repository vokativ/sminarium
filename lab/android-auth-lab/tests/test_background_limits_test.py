"""background_limits_test.py without a device: reading ps, the log and a real Developer options dump, the pass rule (a run that measured
nothing is never a PASS), the argument rules, the toggle logic (one tap per change, never a second tap that would undo the first,
never a tap without --switch-restrictions) and the guarantee that the switch is put back, or reported as not put back, when a phase
fails. adb is never started.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import argparse
import json
import os
import pathlib
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import background_limits_test as bl  # noqa: E402
from runner_common import AdbError  # noqa: E402

DUMP = (HERE / "fixtures" / "developer_options_with_toggle.xml").read_text()

PS = """PID PPID USER NAME
1000 1 root zygote64
1001 1 root zygote
2000 1000 u0_a301 com.vokativ.phoneagent.authlab
2001 1000 u0_a999 com.other.app
3000 2000 u0_a301 sh
3001 3000 u0_a301 git
3002 1001 u0_a301 com.vokativ.phoneagent.authlab:remote
"""


class Parsing(unittest.TestCase):
    def test_restrictions_unset_counts_as_on_and_odd_values_are_refused(self):
        self.assertEqual([bl.restrictions(v) for v in ("false\n", "true", "", " TRUE ")], ["off", "on", "on", "on"])
        self.assertIsNone(bl.restrictions("1"))

    def test_user_of_the_app_comes_from_its_uid_and_only_for_user_zero_apps(self):
        text = "package:com.example.a uid:10234\npackage:com.example.b uid:1010234\npackage:android uid:1000"
        self.assertEqual(bl.uid_user(text, "com.example.a"), "u0_a234")
        self.assertIsNone(bl.uid_user(text, "com.example.b"))
        self.assertIsNone(bl.uid_user(text, "android"))
        self.assertIsNone(bl.uid_user(text, "com.example.missing"))

    def test_processes_counts_only_the_users_and_children_exclude_zygote_forks(self):
        # u0_a301: the app (zygote child), its sh and git (children), and a second app process forked by the other zygote
        self.assertEqual(bl.count_processes(PS, "u0_a301"), (4, 2))
        self.assertEqual(bl.count_processes(PS, "u0_a999"), (1, 0))
        self.assertEqual(bl.count_processes("PID PPID USER NAME\n", "u0_a301"), (0, 0))

    def test_text_that_is_not_a_process_table_is_not_zero_processes(self):
        for text in ("", "ps: bad -o 'NAME'\n", "/system/bin/sh: ps: not found", "error: closed"):
            self.assertIsNone(bl.count_processes(text, "u0_a301"), text)

    def test_phantom_log_lines_from_the_22_october_run_are_not_kills(self):
        noise = """I/sysui_multi_action( 2361): [757,853,758,4,833,39,854,disable_phantom_process_monitor,1089,0]
W/ActivityManager( 1258): Stale PhantomProcessRecord {ef5e8fc 21079:20985:/0}, removing
I/ActivityManager( 1258): Process PhantomProcessRecord {f3c49c0 20071:3078:libagy_exec.so/u0a301} died
I/ActivityManager( 1258): unrelated line"""
        mentions, kills = bl.phantom_lines(noise)
        self.assertEqual(len(mentions), 3)
        self.assertEqual(kills, [])

    def test_a_line_saying_the_system_trimmed_phantom_processes_is_a_kill(self):
        for line in ("W/ActivityManager( 1258): Killing phantom process 1234 for excessive count",
                     "E/ActivityManager( 1258): Trimming phantom processes: too many phantom processes"):
            self.assertEqual(bl.phantom_lines(line)[1], [line.strip()], line)

    def test_exit_reasons(self):
        self.assertEqual(bl.exit_reasons("reason=0 (UNKNOWN) x reason=10 (USER_REQUESTED)"), ["UNKNOWN", "USER_REQUESTED"])


class Dump(unittest.TestCase):
    def test_finds_the_switch_of_the_row_and_reads_its_state(self):
        found = bl.find_toggle(DUMP)
        self.assertEqual(found["checked"], True)
        label = next(n for n in ET.fromstring(DUMP).iter("node") if n.get("text") == bl.LABEL)
        _, top, _, bottom = bl.parse_bounds(label.get("bounds"))
        # the switch is in the label's own row, not a neighbour's: the rows above and below are 100+ px away
        self.assertLess(abs(found["y"] - (top + bottom) // 2), 100)

    def test_a_screen_without_the_row_finds_nothing(self):
        self.assertIsNone(bl.find_toggle(DUMP.replace(bl.LABEL, "Something else")))
        self.assertIsNone(bl.find_toggle("not xml"))
        self.assertIsNone(bl.find_toggle(""))

    NEIGHBOUR = ('<hierarchy><node text="" bounds="[0,0][1000,1000]" checkable="false" clickable="CLICK">'
                 '<node text="Other row" bounds="[0,0][1000,200]"><node text="" checkable="true" checked="true" bounds="[900,50][990,150]"/></node>'
                 f'<node text="" bounds="[0,200][1000,400]"><node text="{bl.LABEL}" bounds="[0,200][800,300]"/></node>'
                 "</node></hierarchy>")

    def test_a_label_without_a_switch_finds_nothing_rather_than_a_neighbours_switch(self):
        self.assertIsNone(bl.find_toggle(self.NEIGHBOUR.replace("CLICK", "false")))

    def test_a_clickable_container_spanning_several_rows_does_not_lend_its_switch_to_the_label(self):
        # the review's counterexample: the whole list is one clickable container, the label's row has no switch of its own
        self.assertIsNone(bl.find_toggle(self.NEIGHBOUR.replace("CLICK", "true")))

    def test_two_switches_beside_the_label_are_ambiguous_and_find_nothing(self):
        xml = ('<hierarchy><node text="" bounds="[0,0][1000,400]" clickable="true">'
               f'<node text="" bounds="[0,100][800,300]"><node text="{bl.LABEL}" bounds="[0,100][800,200]"/></node>'
               '<node checkable="true" checked="false" bounds="[800,170][880,230]"/><node checkable="true" checked="true" bounds="[900,170][980,230]"/>'
               "</node></hierarchy>")
        self.assertIsNone(bl.find_toggle(xml))
        self.assertIsNotNone(bl.find_toggle(xml.replace('<node checkable="true" checked="true" bounds="[900,170][980,230]"/>', "")))

    def test_a_broad_parent_holding_the_label_directly_does_not_lend_a_neighbours_switch(self):
        # the fix check's counterexample: no narrow text block around the label; the label's parent is the whole clickable container
        xml = ('<hierarchy><node text="" bounds="[0,0][1000,400]" clickable="true">'
               '<node text="" checkable="true" checked="true" bounds="[900,50][990,150]"/>'
               f'<node text="{bl.LABEL}" bounds="[0,200][800,300]"/>'
               "</node></hierarchy>")
        self.assertIsNone(bl.find_toggle(xml))

    def test_a_switch_centred_on_a_broad_parent_but_far_from_the_label_is_not_the_labels(self):
        # the second fix check's counterexample: parent height exactly 8 label heights, another row's switch at the parent's centre
        xml = ('<hierarchy><node text="" bounds="[0,0][1000,400]" clickable="true">'
               '<node text="" bounds="[0,100][1000,250]"><node text="" checkable="true" checked="true" bounds="[900,170][990,230]"/></node>'
               f'<node text="{bl.LABEL}" bounds="[0,300][800,350]"/>'
               "</node></hierarchy>")
        self.assertIsNone(bl.find_toggle(xml))

    def test_a_block_much_taller_than_a_row_is_not_trusted(self):
        xml = ('<hierarchy><node text="" bounds="[0,0][1000,2000]" clickable="true">'
               f'<node text="{bl.LABEL}" bounds="[0,900][800,1000]"/>'
               '<node text="" checkable="true" checked="false" bounds="[900,950][990,1050]"/>'
               "</node></hierarchy>")
        self.assertIsNone(bl.find_toggle(xml))  # the parent is 2000 px for a 100 px label: a list, not a row

    def test_the_16_kb_compatibility_dialog_is_dismissed_with_ok_and_nothing_else_is_tapped(self):
        dialog = ('<hierarchy><node text="" bounds="[0,0][1600,2560]">'
                  '<node text="Android App Compatibility" resource-id="android:id/alertTitle" bounds="[252,1200][1348,1300]"/>'
                  '<node text="OK" class="android.widget.Button" resource-id="android:id/button2" bounds="[919,2348][1047,2456]"/>'
                  '<node text="Don\'t Show Again" class="android.widget.Button" resource-id="android:id/button1" bounds="[1047,2348][1324,2456]"/>'
                  "</node></hierarchy>")
        self.assertEqual(bl.find_compat_dialog_ok(dialog), (983, 2402))
        # another dialog with an OK button is not ours to tap
        self.assertIsNone(bl.find_compat_dialog_ok(dialog.replace("Android App Compatibility", "Allow access?")))
        self.assertIsNone(bl.find_compat_dialog_ok(DUMP))
        self.assertIsNone(bl.find_compat_dialog_ok("not xml"))

    def test_an_empty_or_failed_dump_says_nothing_on_screen(self):
        self.assertEqual(bl.visible_texts(""), [])
        self.assertEqual(bl.visible_texts(DUMP, limit=2), ["Use developer options", "Show notification channel warnings"])

    def test_swipes_land_inside_the_list_pane_of_a_wide_screen(self):
        # the real dump is a Pixel Tablet showing two panes: a menu at x 0-581 and the list at 581-1600
        x, top, bottom = bl.scroll_area(DUMP)
        self.assertTrue(581 < x < 1600)
        self.assertLess(top, bottom)
        self.assertIsNone(bl.scroll_area("<hierarchy><node bounds='[0,0][10,10]' scrollable='false'/></hierarchy>"))


class Judging(unittest.TestCase):
    def test_a_run_that_measured_nothing_is_an_error_not_a_pass(self):
        self.assertEqual(bl.judge_run("PASS", 0, "u0_a1", 90, 6), "PASS")
        self.assertEqual(bl.judge_run("PASS", 0, "u0_a1", 0, 0), "ERROR")      # ps never answered
        self.assertEqual(bl.judge_run("PASS", 0, "u0_a1", 50, 0), "ERROR")     # ps answered but never showed the app
        self.assertEqual(bl.judge_run("PASS", 0, None, 50, 6), "ERROR")        # no app user
        self.assertEqual(bl.judge_run(None, 1, "u0_a1", 50, 6), "ERROR")       # run_suite wrote no row

    def test_a_passing_task_row_does_not_hide_a_suite_that_failed_to_clean_up(self):
        self.assertEqual(bl.judge_run("PASS", 1, "u0_a1", 90, 6), "ERROR")
        self.assertEqual(bl.judge_run("PASS", None, "u0_a1", 90, 6), "ERROR")  # stopped after a timeout
        self.assertEqual(bl.judge_run("FAIL", 1, "u0_a1", 90, 6), "FAIL")

    def row(self, result="PASS"):
        return {"result": result}

    def test_pass_needs_a_run_every_run_no_kill_and_the_switch_back(self):
        self.assertEqual(bl.judge([self.row(), self.row()], [], True, False), "PASS")
        self.assertEqual(bl.judge([], [], True, False), "FAIL")
        self.assertEqual(bl.judge([self.row(), self.row("ERROR")], [], True, False), "FAIL")
        self.assertEqual(bl.judge([self.row()], ["Killing phantom process"], True, False), "FAIL")
        self.assertEqual(bl.judge([self.row()], [], False, False), "FAIL")

    def test_a_second_phase_that_was_asked_for_and_not_reached_is_incomplete_not_pass(self):
        self.assertEqual(bl.judge([self.row()], [], True, True), "INCOMPLETE")
        self.assertEqual(bl.judge([self.row("FAIL")], [], True, True), "FAIL")


class Arguments(unittest.TestCase):
    def args(self, **kw):
        base = dict(switch_restrictions=False, i_am_the_owner_present=False, check_toggle=False)
        return argparse.Namespace(**{**base, **kw})

    def test_a_real_device_needs_the_tablet_lock(self):
        self.assertIn("scripts/tablet", bl.check_arguments(self.args(), {}, False))
        self.assertIsNone(bl.check_arguments(self.args(), {"TABLET_LOCK_HELD": "1"}, False))
        self.assertIsNone(bl.check_arguments(self.args(), {}, True))

    def test_switching_a_developer_option_needs_the_owner(self):
        env = {"TABLET_LOCK_HELD": "1"}
        self.assertIn("owner", bl.check_arguments(self.args(switch_restrictions=True), env, False))
        self.assertIsNone(bl.check_arguments(self.args(switch_restrictions=True, i_am_the_owner_present=True), env, False))
        self.assertIn("changes no setting", bl.check_arguments(self.args(switch_restrictions=True, i_am_the_owner_present=True, check_toggle=True), env, False))


LABEL_ROW = ('<node clickable="true" bounds="[0,100][1000,300]"><node bounds="[0,100][800,300]">'
             f'<node text="{bl.LABEL}" bounds="[0,110][800,160]"/><node text="Disable restrictions on the system resource usage" bounds="[0,170][800,290]"/></node>'
             '<node checkable="true" checked="{own}" bounds="[900,170][990,230]"/></node>')
# the review's broad layout: the label sits directly under a clickable parent that also holds another row, whose switch is the only one
BROAD = ('<node clickable="true" bounds="[0,0][1000,400]"><node bounds="[0,100][1000,230]">'
         '<node checkable="true" checked="{neighbour}" bounds="[900,170][990,230]"/></node>'
         f'<node text="{bl.LABEL}" bounds="[0,240][800,290]"/></node>')
FOUND = {"x": 945, "y": 200, "checked": True}


class FakePhone(bl.Device):
    """A phone with a screen. The property changes only after `lag` reads following a tap on the label's own switch (and not at all with
    flips=False); layout 'row' is a normal settings row, 'broad' the layout where find_toggle picks a neighbouring row's switch;
    dialog_on_tap makes any tap open a dialog. `taps` counts tap_point calls. `reads` is a list of values the property returns first
    (an Exception instance raises; then the real state), `fail_reads` makes every read raise, `finds` has one entry per visit to Developer
    options (None: the row is not on screen that time), `fail_settings` makes `settings` reads fail."""

    def __init__(self, prop, lag=0, flips=True, reads=(), fail_reads=False, fail_settings=False, finds=None, layout="row", dialog_on_tap=False,
                 collateral=False, dump_raises_after_tap=False, fail_put=False):
        super().__init__("fake")
        self.value, self.lag, self.flips, self.taps, self.pending = prop, lag, flips, 0, None
        self.reads, self.fail_reads, self.fail_settings = list(reads), fail_reads, fail_settings
        self.finds, self.visit, self.layout, self.dialog_on_tap, self.dialog = finds, 0, layout, dialog_on_tap, False
        self.collateral, self.extra_on, self.dump_raises_after_tap = collateral, False, dump_raises_after_tap
        self.switch_on, self.neighbour_on = prop == "false", False
        self.stay_on_now, self.fail_put = "x", fail_put
        self.sleep = lambda s: None

    def adb(self, *args, **kwargs):
        if "settings" in args:
            if self.fail_settings:
                raise AdbError("settings get timed out")
            if "get" in args:
                return self.stay_on_now
            if not self.fail_put:  # a failing `put` or `delete` exits 0 and changes nothing: run_suite.py uses check=False for both
                self.stay_on_now = "null" if "delete" in args else args[-1]
            return ""
        return "x"

    def prop(self):
        if self.fail_reads:
            raise AdbError("adb getprop timed out")
        if self.reads:
            read = self.reads.pop(0)
            if isinstance(read, Exception):
                raise read
            return read
        if self.pending is not None:
            self.pending -= 1
            if self.pending < 0:
                self.value, self.pending = self.pending_value, None
        return self.value

    def open_developer_options(self):
        self.visit += 1

    def dump_ui(self):
        if self.dump_raises_after_tap and self.taps:
            raise AdbError("uiautomator dump timed out")
        hidden = self.finds is not None and self.visit <= len(self.finds) and self.finds[self.visit - 1] is None
        if self.dialog:
            body = '<node text="Are you sure?" bounds="[300,800][700,900]"/>'
        elif hidden:
            body = '<node text="Other setting" bounds="[0,0][800,50]"/>'
        elif self.layout == "broad":
            body = BROAD.format(neighbour=str(self.neighbour_on).lower())
        else:
            body = LABEL_ROW.format(own=str(self.switch_on).lower())
            if self.collateral:
                body += f'<node checkable="true" checked="{str(self.extra_on).lower()}" bounds="[900,400][990,460]"/>'
        xml = f'<hierarchy><node bounds="[0,0][1000,2000]">{body}</node></hierarchy>'
        self.last_screen = {"dump_message": "", "texts": []}
        return xml

    def tap_point(self, x, y):
        self.taps += 1
        if self.dialog_on_tap:
            self.dialog = True
            return
        if self.layout == "broad":
            if 900 <= x <= 990 and 170 <= y <= 230:
                self.neighbour_on = not self.neighbour_on
            return
        if 900 <= x <= 990 and 170 <= y <= 230:
            self.switch_on = not self.switch_on
            if self.collateral:
                self.extra_on = not self.extra_on
            if self.flips:
                self.pending, self.pending_value = self.lag, "true" if self.value == "false" else "false"


class Toggle(unittest.TestCase):
    def test_one_tap_when_the_property_follows_late_never_a_second_that_would_undo_it(self):
        phone = FakePhone("false", lag=3)
        self.assertTrue(phone.set_restrictions("on", lambda row: None))
        self.assertEqual((phone.taps, phone.value), (1, "true"))

    def test_no_tap_when_already_in_the_wanted_state(self):
        phone = FakePhone("", lag=0)  # unset counts as on
        self.assertTrue(phone.set_restrictions("on", lambda row: None))
        self.assertEqual(phone.taps, 0)

    def test_a_tap_that_changes_nothing_the_property_shows_is_undone_at_the_switchs_own_position(self):
        phone = FakePhone("false", flips=False)  # the switch on screen turns, the property does not follow
        rows = []
        self.assertFalse(phone.set_restrictions("on", rows.append))
        self.assertEqual(phone.taps, 2)  # the tap, and a second tap on the switch that the screen comparison says changed
        self.assertEqual(([(r["found"] is not None, r["undone"]) for r in rows], phone.switch_on, phone.strays), ([(True, True)], True, []))

    def test_a_neighbours_switch_picked_by_a_broad_layout_is_found_changed_and_put_back(self):
        # the review's broad-parent layout, where find_toggle picks the neighbouring row's switch: the tap flips that one, the property does not
        phone = FakePhone("false", layout="broad")
        self.assertFalse(phone.set_restrictions("on", lambda row: None))
        self.assertEqual((phone.taps, phone.neighbour_on, phone.strays), (2, False, []))

    def test_a_tap_that_opens_a_dialog_is_not_followed_by_a_blind_second_tap(self):
        phone = FakePhone("false", dialog_on_tap=True)
        self.assertFalse(phone.set_restrictions("on", lambda row: None))
        self.assertEqual(phone.taps, 1)  # the screen is no longer the one the tap was aimed at: nothing more is tapped
        self.assertEqual(len(phone.strays), 1)
        self.assertIn("look at Developer options", phone.strays[0])

    def test_a_tap_that_also_changed_another_switch_is_a_stray_even_when_the_property_followed_late(self):
        # the fix check's N7: the property reaches the wanted value, so a check that stops there never looks at the screen
        phone = FakePhone("false", lag=3, collateral=True)
        self.assertTrue(phone.set_restrictions("on", lambda row: None))
        self.assertEqual(phone.extra_on, True)
        self.assertEqual(len(phone.strays), 1)
        self.assertIn("2 switch(es) changed", phone.strays[0])

    def test_an_exception_after_the_tap_leaves_the_tap_on_record_as_unverified(self):
        # the fix check's N8: the dump after the tap fails; the neighbour was already switched and nothing says so
        phone = FakePhone("false", layout="broad", dump_raises_after_tap=True)
        with self.assertRaises(AdbError):
            phone.set_restrictions("on", lambda row: None)
        self.assertEqual((phone.neighbour_on, len(phone.strays)), (True, 1))
        self.assertIn("was not verified", phone.strays[0])

    def test_a_visit_that_does_not_find_the_switch_taps_nothing_and_tries_again_up_to_three_times(self):
        phone = FakePhone("false")
        phone.finds = [None, None, None, FOUND]
        self.assertFalse(phone.set_restrictions("on", lambda row: None))
        self.assertEqual(phone.taps, 0)
        phone = FakePhone("false")
        phone.finds = [None, FOUND]
        self.assertTrue(phone.set_restrictions("on", lambda row: None))
        self.assertEqual(phone.taps, 1)


class Screens(unittest.TestCase):
    def xml(self, **switches):
        nodes = "".join(f'<node checkable="true" checked="{str(v).lower()}" bounds="{k}"/>' for k, v in switches.items())
        return f'<hierarchy><node text="Row" bounds="[0,0][500,100]"/>{nodes}</hierarchy>'

    def test_same_layout_and_the_one_switch_that_changed(self):
        a = self.xml(**{"[900,170][990,230]": False, "[900,300][990,360]": True})
        b = self.xml(**{"[900,170][990,230]": True, "[900,300][990,360]": True})
        self.assertEqual(bl.diff_screens(a, b), (True, [(945, 200)]))
        self.assertEqual(bl.diff_screens(a, a), (True, []))

    def test_a_different_layout_or_an_unreadable_dump_is_not_the_same_screen(self):
        a = self.xml(**{"[900,170][990,230]": False})
        self.assertEqual(bl.diff_screens(a, self.xml(**{"[900,170][990,230]": False, "[1,1][2,2]": False}))[0], False)
        self.assertEqual(bl.diff_screens(a, a.replace("Row", "Other"))[0], False)
        self.assertEqual(bl.diff_screens(a, ""), (False, []))


class StayOn(unittest.TestCase):
    """restore_stay_on: run_suite.py's own restore is not read back, so the runner reads and, if needed, puts it back itself."""

    def test_a_baseline_other_than_15_that_the_child_left_at_15_is_put_back_and_read_back(self):
        phone = FakePhone("false")
        phone.stay_on_now = "15"
        self.assertEqual(bl.restore_stay_on(phone, "7"), (True, "7"))

    def test_an_unset_baseline_is_restored_by_deleting_not_by_writing(self):
        phone = FakePhone("false")
        phone.stay_on_now = "15"
        self.assertEqual(bl.restore_stay_on(phone, "null"), (True, "null"))

    def test_a_restore_that_does_not_take_effect_is_not_ok(self):
        phone = FakePhone("false", fail_put=True)
        phone.stay_on_now = "15"
        self.assertEqual(bl.restore_stay_on(phone, "7"), (False, "15"))

    def test_an_unreadable_setting_is_not_ok(self):
        self.assertEqual(bl.restore_stay_on(FakePhone("false", fail_settings=True), "7"), (False, None))

    def test_nothing_is_written_when_it_is_already_as_before(self):
        phone = FakePhone("false")
        phone.stay_on_now = "7"
        phone.fail_put = True  # a write would not take effect: it must not be attempted
        self.assertEqual(bl.restore_stay_on(phone, "7"), (True, "7"))


class StayOnMain(unittest.TestCase):
    def run_main(self, phone, argv=(), **kw):
        return Main.run_main(Main, lambda dev, name, args, emit: (phone.__setattr__("stay_on_now", "15"), ([{"result": "PASS", "peak_child_processes": 5}], []))[1],
                             phone, list(argv), **kw)

    def test_a_stay_awake_setting_the_child_could_not_restore_fails_the_run_even_without_touching_the_toggle(self):
        phone = FakePhone("false", fail_put=True)
        phone.stay_on_now = "7"
        code, rows = self.run_main(phone)
        self.assertEqual((code, rows[-1]["result"], rows[-1]["restored"], phone.taps), (1, "FAIL", False, 0))
        self.assertEqual([r for r in rows if r["event"] == "stay_on_not_restored"][0]["now"], "15")

    def test_a_stay_awake_setting_that_is_put_back_keeps_the_run_a_pass(self):
        phone = FakePhone("false")
        phone.stay_on_now = "7"
        code, rows = self.run_main(phone)
        self.assertEqual((code, rows[-1]["result"], phone.stay_on_now), (0, "PASS", "7"))

    def test_the_restored_event_does_not_say_ok_when_only_the_switch_was_put_back(self):
        phone = FakePhone("false", fail_put=True)
        phone.stay_on_now = "7"
        code, rows = self.run_main(phone, argv=["--switch-restrictions", "--i-am-the-owner-present"])
        restored = [r for r in rows if r["event"] == "restored"][0]
        self.assertEqual((code, restored["switch_ok"], restored["stay_on_ok"], restored["ok"], rows[-1]["restored"]), (1, True, False, False, False))


class RestoreSwitch(unittest.TestCase):
    """restore_switch decides from a fresh read: the final read failing or disagreeing after a restore that looked fine."""

    def test_a_final_read_that_raises_after_a_good_first_read_is_not_restored(self):
        phone = FakePhone("false", reads=["false", AdbError("getprop timed out")])  # first read: already as before; final read fails
        restored, after, error = bl.restore_switch(phone, "false", lambda row: None)
        self.assertEqual((restored, after, phone.taps), (False, None, 0))
        self.assertIn("AdbError", error)

    def test_a_final_read_that_disagrees_is_not_restored(self):
        phone = FakePhone("false", reads=["false", "true"])
        restored, after, error = bl.restore_switch(phone, "false", lambda row: None)
        self.assertEqual((restored, after, error), (False, "true", None))

    def test_a_restore_that_reads_back_as_before_is_restored(self):
        phone = FakePhone("true")
        restored, after, error = bl.restore_switch(phone, "false", lambda row: None)
        self.assertEqual((restored, after, error, phone.taps), (True, "false", None, 1))

    def test_even_a_system_exit_from_the_tapping_is_reported_not_raised(self):
        phone = FakePhone("true")
        phone.open_developer_options = mock.Mock(side_effect=SystemExit("Device will not stay awake and unlocked"))
        restored, after, error = bl.restore_switch(phone, "false", lambda row: None)
        self.assertEqual((restored, after), (False, None))
        self.assertIn("SystemExit", error)


class Sampling(unittest.TestCase):
    def sample(self, replies, tail=PS):
        """Runs a Sampler against scripted `ps` answers (an AdbError instance raises), then one last answer `tail`; returns it."""
        replies = list(replies)
        sampler = bl.Sampler(mock.Mock(), "u0_a301")

        def answer(*args, **kwargs):
            if not replies:
                sampler.halt = True
                return tail
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        sampler.dev.adb = answer
        with mock.patch.object(bl, "SAMPLE_SECONDS", 0):
            sampler.run()
        return sampler

    def test_failing_or_garbage_ps_is_an_error_count_not_zero_processes(self):
        sampler = self.sample([AdbError("timed out"), "ps: bad -o", PS])
        self.assertEqual((sampler.errors, sampler.samples, sampler.peak_total, sampler.peak_children), (2, 2, 4, 2))

    def test_only_failures_leave_no_samples_so_the_run_cannot_pass(self):
        sampler = self.sample([AdbError("x"), AdbError("x")], tail="")
        self.assertEqual((sampler.samples, sampler.errors), (0, 3))
        self.assertEqual(bl.judge_run("PASS", 0, "u0_a301", sampler.samples, sampler.peak_total), "ERROR")


class RunPhase(unittest.TestCase):
    def run_phase(self, suite_row, suite_exit, user="u0_a301"):
        """One codex/repo run through run_phase with a fake run_suite that appends `suite_row` and exits `suite_exit`."""
        phone = FakePhone("false")
        phone.user = lambda: user
        phone.adb = lambda *a, **k: PS if "ps" in a else ""
        rows = []
        with tempfile.TemporaryDirectory() as tmp:
            args = argparse.Namespace(output=str(pathlib.Path(tmp) / "out.jsonl"), harness=["codex"], task=["repo"])

            def fake_child(argv, cwd, timeout):
                if suite_row is not None:
                    with open(argv[argv.index("--output") + 1], "a") as out:
                        out.write(json.dumps(suite_row) + "\n")
                return suite_exit, "", "", False
            with mock.patch.object(bl, "run_child", fake_child), mock.patch.object(bl, "SAMPLE_SECONDS", 0.001):
                runs, kills = bl.run_phase(phone, "A", args, rows.append)
        return runs[0], kills

    ROW = {"harness": "codex", "task": "repo", "result": "PASS"}

    def test_a_pass_with_a_clean_suite_exit_is_a_pass(self):
        run, _ = self.run_phase(self.ROW, 0)
        self.assertEqual((run["result"], run["suite_result"]), ("PASS", "PASS"))

    def test_a_pass_row_with_a_failing_suite_exit_is_an_error(self):
        run, _ = self.run_phase(self.ROW, 1)
        self.assertEqual((run["result"], run["suite_result"], run["suite_exit"]), ("ERROR", "PASS", 1))

    def test_no_suite_row_is_an_error(self):
        run, _ = self.run_phase(None, 2)
        self.assertEqual(run["result"], "ERROR")

    def test_a_row_for_another_harness_or_task_is_not_this_runs_row(self):
        for row in ({**self.ROW, "harness": "claude"}, {**self.ROW, "task": "media"}, {"result": "PASS"}):
            run, _ = self.run_phase(row, 0)
            self.assertEqual((run["result"], run["suite_result"]), ("ERROR", None), row)

    def test_several_new_rows_are_ambiguous_and_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "suite.jsonl"
            path.write_text(json.dumps(self.ROW) + "\n" + json.dumps(self.ROW) + "\n")
            self.assertIsNone(bl.suite_row(str(path), 0, "codex", "repo"))
            self.assertEqual(bl.suite_row(str(path), 1, "codex", "repo"), self.ROW)
            path.write_text("not json\n")
            self.assertIsNone(bl.suite_row(str(path), 0, "codex", "repo"))

    def test_no_app_user_stops_the_phase_before_anything_runs(self):
        with self.assertRaises(AdbError):
            self.run_phase(self.ROW, 0, user=None)


class RelativeOutput(unittest.TestCase):
    """Greptile's finding: --output given relative, children run in another directory. The parent and the children must mean the same file."""

    def test_a_relative_output_from_another_directory_reaches_both_the_children_and_the_parent(self):
        seen = {}

        def fake_child(argv, cwd, timeout):
            seen["cwd"], seen["output"] = cwd, argv[argv.index("--output") + 1]
            target = os.path.join(cwd, seen["output"])  # a real child starts in `cwd`, so a relative path would land there
            with open(target, "a") as out:
                out.write(json.dumps({"harness": "codex", "task": "repo", "result": "PASS"}) + "\n")
            return 0, "", "", False

        phone = FakePhone("false")
        phone.user = lambda: "u0_a301"
        phone.adb = lambda *a, **k: PS if "ps" in a else ("15" if "settings" in a else "false" if "getprop" in a else "")
        with tempfile.TemporaryDirectory() as tmp:
            here = os.getcwd()
            os.chdir(tmp)
            try:
                with mock.patch.object(bl, "Device", lambda serial: phone), mock.patch.object(bl, "is_emulator", return_value=True), \
                        mock.patch.object(bl, "run_child", fake_child), mock.patch.object(bl, "install_termination_handlers"), \
                        mock.patch.object(bl, "SAMPLE_SECONDS", 0.001):
                    code = bl.main(["--serial", "fake", "--harness", "codex", "--task", "repo", "--output", "out.jsonl"])
            finally:
                os.chdir(here)
            self.assertEqual(code, 0)
            self.assertTrue(os.path.isabs(seen["output"]))
            self.assertEqual(os.path.dirname(seen["output"]), os.path.realpath(tmp))
            self.assertEqual(seen["cwd"], bl.HERE)  # the children still run beside run_suite.py; only the paths are absolute
            self.assertTrue((pathlib.Path(tmp) / "out.jsonl").exists())

    def test_a_missing_directory_is_refused_before_anything_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit):
                bl.main(["--serial", "fake", "--output", str(pathlib.Path(tmp) / "no" / "out.jsonl")])

    def test_a_symlinked_suite_file_is_refused_before_any_child_runs_dangling_or_not(self):
        for target_exists in (False, True):
            with tempfile.TemporaryDirectory() as tmp:
                target = pathlib.Path(tmp) / "elsewhere.jsonl"
                if target_exists:
                    target.write_text("")
                os.symlink(target, pathlib.Path(tmp) / "out-A-as-found-suite.jsonl")
                children = []
                phone = FakePhone("false")
                with mock.patch.object(bl, "Device", lambda serial: phone), mock.patch.object(bl, "is_emulator", return_value=True), \
                        mock.patch.object(bl, "run_child", lambda *a, **k: children.append(a) or (0, "", "", False)), \
                        mock.patch.object(bl, "install_termination_handlers"):
                    with self.assertRaises(SystemExit):
                        bl.main(["--serial", "fake", "--output", str(pathlib.Path(tmp) / "out.jsonl")])
                self.assertEqual(children, [])
                self.assertEqual(target.exists() and target.read_text(), "" if target_exists else False)


class Main(unittest.TestCase):
    def run_main(self, phase, phone, argv, catch_interrupt=False):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "out.jsonl"
            with mock.patch.object(bl, "Device", lambda serial: phone), mock.patch.object(bl, "is_emulator", return_value=True), \
                    mock.patch.object(bl, "run_phase", phase), mock.patch.object(bl, "install_termination_handlers"):
                try:
                    code = bl.main(["--serial", "fake", *argv, "--output", str(out)])
                except (RuntimeError, AdbError):
                    code = "raised"
                except KeyboardInterrupt:
                    if not catch_interrupt:
                        raise
                    code = "interrupted"
            rows = [json.loads(line) for line in out.read_text().splitlines()] if out.exists() else []
        return code, rows

    def test_an_interrupt_while_the_failure_note_replaces_the_pending_one_still_leaves_a_note_and_a_failed_restore(self):
        # the fix check's N9: Ctrl-C between recording the stray change and dropping the pending note must not leave nothing
        class InterruptOnRemove(list):
            def remove(self, item):
                raise KeyboardInterrupt("SIGTERM")

        phone = FakePhone("false", flips=False, collateral=True)  # the tap switches another switch too and the property does not follow
        phone.strays = InterruptOnRemove()
        code, rows = self.run_main(self.passing(), phone, self.SWITCH, catch_interrupt=True)
        restored = [r for r in rows if r["event"] == "restored"][0]
        self.assertEqual((code, restored["ok"], phone.extra_on, bool(phone.strays)), ("interrupted", False, True, True))
        self.assertIn("look at Developer options", restored["error"])

    def test_an_interrupt_during_the_restore_still_emits_a_failed_restored_row(self):
        phone = FakePhone("false")
        original = phone.set_restrictions
        calls = []

        def set_restrictions(want, emit):
            calls.append(want)
            if len(calls) == 2:  # the restore, after the flip to the other state
                raise KeyboardInterrupt("SIGHUP")
            return original(want, emit)

        phone.set_restrictions = set_restrictions
        code, rows = self.run_main(self.passing(), phone, self.SWITCH, catch_interrupt=True)
        restored = [r for r in rows if r["event"] == "restored"][0]
        self.assertEqual((code, restored["ok"]), ("interrupted", False))
        self.assertIn("interrupted", restored["error"])

    @staticmethod
    def passing(peak=5):
        return lambda dev, name, args, emit: ([{"result": "PASS", "peak_child_processes": peak}], [])

    SWITCH = ["--switch-restrictions", "--i-am-the-owner-present"]

    def test_the_switch_is_put_back_when_the_second_phase_blows_up(self):
        calls = []

        def phase(dev, name, args, emit):
            calls.append(name)
            if name.startswith("B"):
                raise RuntimeError("adb died")
            return [{"result": "PASS", "peak_child_processes": 3}], []

        phone = FakePhone("false")
        code, rows = self.run_main(phase, phone, self.SWITCH)
        self.assertEqual(code, "raised")
        self.assertEqual(calls, ["A-as-found", "B-other-state"])
        self.assertEqual((phone.value, phone.taps), ("false", 2))  # tapped to "on" for B, and tapped back
        self.assertTrue([r for r in rows if r["event"] == "restored"][0]["ok"])

    def test_a_ctrl_c_mid_phase_puts_the_switch_back_too(self):
        def phase(dev, name, args, emit):
            if name.startswith("B"):
                raise KeyboardInterrupt("SIGTERM")
            return [{"result": "PASS", "peak_child_processes": 3}], []

        phone = FakePhone("false")
        with self.assertRaises(KeyboardInterrupt):
            self.run_main(phase, phone, self.SWITCH)
        self.assertEqual((phone.value, phone.taps), ("false", 2))

    def test_a_full_run_reports_pass_and_restores(self):
        phone = FakePhone("false")
        code, rows = self.run_main(lambda dev, name, args, emit: ([{"result": "PASS", "peak_child_processes": 6 if name.startswith("B") else 9}], []),
                                   phone, self.SWITCH)
        summary = rows[-1]
        self.assertEqual((code, summary["result"], summary["restored"], summary["peak_child_processes"]), (0, "PASS", True, 9))
        self.assertEqual(phone.value, "false")

    def test_without_switch_restrictions_the_toggle_is_never_tapped_even_if_the_property_reads_differently_later(self):
        # the property reads 'false' at the start and 'true' afterwards (a flaky read, or someone else changed it): no owner approval
        # was given for a change, so none is made
        phone = FakePhone("true", reads=["false"])
        code, rows = self.run_main(self.passing(), phone, [])
        self.assertEqual((code, phone.taps), (0, 0))
        self.assertFalse([r for r in rows if r["event"] == "restored"])

    def test_an_unreadable_property_stops_before_anything_is_changed(self):
        phone = FakePhone("false", fail_reads=True)
        code, rows = self.run_main(self.passing(), phone, self.SWITCH)
        self.assertEqual((code, phone.taps, rows), ("raised", 0, []))

    def test_a_switch_that_cannot_be_put_back_fails_the_run_and_says_so(self):
        phone = FakePhone("false")
        phone.finds = [FOUND, None, None, None]  # the second visit to Developer options does not find the row
        code, rows = self.run_main(self.passing(), phone, self.SWITCH)
        restored = [r for r in rows if r["event"] == "restored"][0]
        self.assertEqual((code, restored["ok"], rows[-1]["result"], rows[-1]["restored"]), (1, False, "FAIL", False))
        self.assertIn("to_restore_by_hand", rows[0])

    def test_a_second_state_that_cannot_be_reached_is_incomplete_and_the_stray_tap_is_undone(self):
        phone = FakePhone("false", flips=False)  # the tap changes nothing the property shows: it hit something else
        code, rows = self.run_main(self.passing(), phone, self.SWITCH)
        self.assertEqual((code, rows[-1]["result"], rows[-1]["phase_b_skipped"], phone.taps), (1, "INCOMPLETE", True, 2))  # tap and undo
        tap = [r for r in rows if r["event"] == "toggle_tap"][0]
        self.assertTrue(tap["undone"])

    def test_a_final_read_that_fails_is_not_a_verified_restore(self):
        phone = FakePhone("false")

        def phase(dev, name, args, emit):
            if name.startswith("B"):
                phone.fail_reads = True  # from here every read of the property raises: the restore cannot be checked
            return [{"result": "PASS", "peak_child_processes": 3}], []

        code, rows = self.run_main(phase, phone, self.SWITCH)
        restored = [r for r in rows if r["event"] == "restored"][0]
        self.assertEqual((code, restored["ok"], restored["prop_after"], rows[-1]["restored"], rows[-1]["result"]), (1, False, None, False, "FAIL"))

    def test_a_stray_change_that_could_not_be_undone_fails_the_run_even_though_the_property_is_as_before(self):
        phone = FakePhone("false", dialog_on_tap=True)  # the first tap opens a dialog: unknown change, no blind second tap
        code, rows = self.run_main(self.passing(), phone, self.SWITCH)
        restored = [r for r in rows if r["event"] == "restored"][0]
        self.assertEqual((code, restored["ok"], restored["prop_after"], rows[-1]["result"], phone.taps), (1, False, "false", "FAIL", 1))
        self.assertIn("look at Developer options", restored["error"])

    def test_an_unreadable_stay_on_baseline_stops_the_run_before_run_suite_can_change_it(self):
        phone = FakePhone("false", fail_settings=True)
        code, rows = self.run_main(self.passing(), phone, self.SWITCH)
        self.assertEqual((code, phone.taps, rows), ("raised", 0, []))


if __name__ == "__main__":
    unittest.main()
