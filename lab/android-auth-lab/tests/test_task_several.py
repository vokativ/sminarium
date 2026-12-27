"""The checks of task_several_test.py that need no device: what counts as the right answer, and overlap read from the log times. Evidence label [ws]."""
import pathlib
import sys
import unittest

LAB = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAB))
sys.path.insert(0, str(LAB.parent / "client"))
import task_several_test as t  # noqa: E402

NUMBERS = "\n".join(str(n) for n in range(1, 31))


class AnswerTest(unittest.TestCase):
    def test_the_numbers_in_order_then_the_word_alone(self):
        self.assertTrue(t.answer_ok(NUMBERS + "\nFINISHEDAB12", "FINISHEDAB12"))

    def test_a_refusal_that_quotes_the_word_is_not_an_answer(self):
        self.assertFalse(t.answer_ok("I will not write FINISHEDAB12.", "FINISHEDAB12"))
        self.assertFalse(t.answer_ok("not FINISHEDAB12 yet\n" + NUMBERS, "FINISHEDAB12"))

    def test_other_lines_before_or_after_are_not_the_answer(self):
        self.assertFalse(t.answer_ok("Sure!\n" + NUMBERS + "\nFINISHEDAB12", "FINISHEDAB12"))
        self.assertFalse(t.answer_ok(NUMBERS + "\nFINISHEDAB12\nDone.", "FINISHEDAB12"))

    def test_a_short_or_shuffled_count_is_not_an_answer(self):
        self.assertFalse(t.answer_ok("1\n2\n3\nFINISHEDAB12", "FINISHEDAB12"))
        self.assertFalse(t.answer_ok("\n".join(reversed(NUMBERS.split("\n"))) + "\nFINISHEDAB12", "FINISHEDAB12"))


class OverlapTest(unittest.TestCase):
    def test_two_turns_that_ran_together(self):
        self.assertEqual(t.overlap([(0, 10), (5, 15)]), (True, 2))

    def test_serialized_turns_never_overlap_even_when_read_close_together(self):
        self.assertEqual(t.overlap([(0, 10), (10, 20), (20, 30)]), (False, 1))

    def test_three_at_once_and_a_turn_with_no_end_is_ignored(self):
        self.assertEqual(t.overlap([(0, 10), (1, 9), (2, 8), (3, None)]), (True, 3))


class FakeClient:
    def __init__(self, pages):
        self.pages = pages

    def events(self, sid, after):
        if not self.pages:
            raise OSError("late page failed")
        return {"events": self.pages.pop(0)}


class CollectTest(unittest.TestCase):
    def test_a_page_that_fails_later_keeps_what_was_read(self):
        chunk = {"seq": 1, "t": 5.0, "msg": {"params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "hello"}}}}}
        text, first, end, adapter = t.collect(FakeClient([[chunk]]), "s")
        self.assertEqual((text, first, end, adapter), ("hello", None, None, False))

    def test_the_host_turn_times_and_the_adapters_own_end_turn(self):
        events = [{"seq": 1, "t": 5.0, "kind": "host", "event": {"type": "turn_started"}},
                  {"seq": 2, "t": 6.0, "kind": "response", "msg": {"result": {"stopReason": "end_turn"}}},
                  {"seq": 3, "t": 7.0, "kind": "host", "event": {"type": "turn_ended"}}]
        self.assertEqual(t.collect(FakeClient([events]), "s"), ("", 5.0, 7.0, True))

    def test_a_synthesized_or_empty_response_is_not_the_adapters_end_turn(self):
        for result in ({}, {"stopReason": "end_turn", "_meta": {"phoneagent/synthesized": True}}):
            events = [{"seq": 1, "t": 5.0, "kind": "response", "msg": {"result": result}}]
            self.assertFalse(t.collect(FakeClient([events]), "s")[3])


class PlanCommandTest(unittest.TestCase):
    def test_a_typo_or_a_missing_flag_fails_the_contract(self):
        base = ["--agents", "claude", "--allow-unauthenticated-loopback", "--output", "/dev/null"]
        for extra in (["--expect-maxx", "2", "--expect-reason", "agent_busy"], ["--expect-reason", "agent_busy"], ["--expect-max", "2"]):
            with self.assertRaises(SystemExit):
                t.parse_args(base + extra)

    def test_the_published_command_passes_the_argument_contract(self):
        import json, shlex, subprocess
        root = LAB.parent.parent
        rules = json.loads((root / "scripts/test_mapping.json").read_text())
        commands = [c["cmd"] for c in _walk(rules) if "task_several_test.py" in c.get("cmd", "")]
        self.assertTrue(commands)
        for cmd in commands:
            argv = shlex.split(cmd.split(" -- ", 1)[1].split("   (")[0])
            argv = [a.replace("<new>.jsonl", "/dev/null") for a in argv]
            args = t.parse_args(argv[2:])  # the real options and their checks; an unknown or missing one exits here
            self.assertEqual(args.expect_max, 2)
            self.assertIn(args.expect_reason, t.RESOURCE_REASONS)


def _walk(node):
    if isinstance(node, dict):
        if "cmd" in node:
            yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


if __name__ == "__main__":
    unittest.main()
