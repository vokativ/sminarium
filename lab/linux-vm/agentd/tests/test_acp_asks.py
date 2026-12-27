"""The asks classifier of agentd's ACP broker (acp_asks.py, docs/ACP.md section 8A): the shared cases the app's AcpAsks.java is run through too
(lab/client/tests/acp_asks_cases.json), the labelled corpus as content-free feature vectors (lab/client/tests/acp_asks_corpus_vectors.json: the
published tier-1 and tier-2 counts of recommendation-v2.md must come out), the text of a running turn, and the broker's end of turn: the flag in
last_turn and in the turn_ended host event, content-free, and not set where the turn did not end normally.
Run: python3 -m unittest discover -s lab/linux-vm/agentd/tests -p 'test_acp_asks.py' -v
"""
import collections
import json
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import acp_asks  # noqa: E402
import acp_broker  # noqa: E402
from test_acp import Env, host_events  # noqa: E402

CASES = HERE.parent.parent.parent / "client" / "tests" / "acp_asks_cases.json"
VECTORS = HERE.parent.parent.parent / "client" / "tests" / "acp_asks_corpus_vectors.json"
CLASS_B = ["waiting_user", "decision_for_you", "your_call", "if_you"]
CLASS_A = ["should_i", "would_you", "do_you_want", "want_me", "let_me_know", "which", "tell_me", "please_x", "say_reply", "can_could_you", "before_i",
           "once_you", "i_need", "proceed_q", "reply_with", "how_would", "options", "sr"]


def expand(text):
    """A case's text: a string, or a list of strings and [string, repeat count]."""
    if isinstance(text, str):
        return text
    return "".join(part if isinstance(part, str) else part[0] * part[1] for part in text)


class ClassifierTest(unittest.TestCase):
    def test_the_class_lists_are_the_frozen_ones_in_report_order(self):
        self.assertEqual(list(acp_asks.CLASS_A), CLASS_A)
        self.assertEqual(list(acp_asks.CLASS_B), CLASS_B)
        self.assertEqual((acp_asks.QUESTION_MARK_WINDOW, acp_asks.PHRASE_WINDOW), (600, 250))

    def test_every_shared_case(self):
        cases = json.loads(CASES.read_text(encoding="utf-8"))["cases"]
        self.assertGreaterEqual(len(cases), 50)
        for case in cases:
            with self.subTest(case["name"]):
                self.assertEqual(acp_asks.classify(expand(case["text"])), (case["asks"], case["signals"]))

    def test_every_family_is_exercised_by_a_case(self):
        fired = set()
        for case in json.loads(CASES.read_text(encoding="utf-8"))["cases"]:
            fired.update(case["signals"])
        self.assertEqual(sorted(fired - {acp_asks.QMARK}), sorted(CLASS_A + CLASS_B))
        self.assertIn(acp_asks.QMARK, fired)

    def test_the_result_names_rules_and_never_text(self):
        tier, signals = acp_asks.classify("Should I delete production-db-7? Waiting for you.")
        self.assertEqual(tier, "question")
        self.assertTrue(all(name == "qmark" or name in CLASS_A or name in CLASS_B for name in signals))
        self.assertNotIn("production", json.dumps(signals))

    def test_a_value_that_is_not_text_is_no_flag(self):
        self.assertEqual(acp_asks.classify(None), (None, []))

    def test_the_corpus_vectors_give_the_published_counts(self):
        """recommendation-v2.md section 3: OMP user turns 68 tier-1 fires (65 W, 1 O, 2 D), tier 2 alone 14 (4 W, 2 O, 8 D); OMP all turns 90 (81, 2, 7) and 27 (13, 4, 10);
        Claude Code 9 (8, 1, 0) and 8 (3, 5, 0)."""
        rows = json.loads(VECTORS.read_text(encoding="utf-8"))["rows"]
        self.assertEqual(len(rows), 439)

        def counts(select):
            seen = {1: collections.Counter(), 2: collections.Counter()}
            for harness, trigger, label, qmark, families in rows:
                if not select(harness, trigger):
                    continue
                tier = acp_asks.tier((["qmark"] if qmark else []) + families)
                if tier:
                    seen[1 if tier == acp_asks.QUESTION else 2][label] += 1
            return {tier: (c["W"], c["O"], c["D"]) for tier, c in seen.items()}

        self.assertEqual(counts(lambda h, t: h == "omp" and t == "user"), {1: (65, 1, 2), 2: (4, 2, 8)})
        self.assertEqual(counts(lambda h, t: h == "omp"), {1: (81, 2, 7), 2: (13, 4, 10)})
        self.assertEqual(counts(lambda h, t: h == "claude"), {1: (8, 1, 0), 2: (3, 5, 0)})
        waiting = sum(1 for harness, trigger, label, *_ in rows if harness == "omp" and trigger == "user" and label == "W")
        self.assertEqual(waiting, 78)  # the 65 fires above are a recall of 0.83 on these


def update(kind, **fields):
    return dict(sessionUpdate=kind, **fields)


def chunk(text, kind="agent_message_chunk"):
    return update(kind, content={"type": "text", "text": text})


class TurnTextTest(unittest.TestCase):
    def test_chunks_join_and_a_tool_call_starts_the_message_over(self):
        turn = acp_asks.TurnText()
        for item in (chunk("I will look. "), update("tool_call", toolCallId="t1"), chunk("Should I "), chunk("go on?")):
            turn.note(item)
        self.assertEqual(turn.take(), "Should I go on?")
        self.assertEqual(turn.take(), "")

    def test_thoughts_updates_and_tool_updates_change_nothing_but_the_user_echo_resets(self):
        turn = acp_asks.TurnText()
        turn.note(chunk("Done."))
        for item in (chunk("hmm", "agent_thought_chunk"), update("tool_call_update", toolCallId="t1"), update("plan", entries=[]), update("usage_update"),
                     update("agent_message_chunk", content={"type": "image", "data": "x"}), update("agent_message_chunk", content={"type": "text"})):
            turn.note(item)
        self.assertEqual(turn.take(), "Done.")
        turn.note(chunk("old"))
        turn.note(chunk("echo of the prompt", "user_message_chunk"))
        self.assertEqual(turn.take(), "")
        turn.note(None)
        turn.note({"sessionUpdate": None})

    def test_only_the_newest_text_is_kept(self):
        turn = acp_asks.TurnText()
        turn.note(chunk("x" * (acp_asks.MAX_TEXT + 10)))
        turn.note(chunk("end"))
        text = turn.take()
        self.assertEqual((len(text), text[-3:]), (acp_asks.MAX_TEXT, "end"))


class TrimTest(unittest.TestCase):
    def test_the_bound_counts_code_points_and_can_evict_an_opening_fence_alike_on_both_backends(self):
        """The same construction is in AcpAsksCheck.java: ``` + (MAX_TEXT - 6) emoji + ``` + ' Done.' is MAX_TEXT + 6 code points; the 6 oldest go."""
        turn = acp_asks.TurnText()
        turn.note({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "```" + "\U0001F600" * (acp_asks.MAX_TEXT - 6) + "``` Done."}})
        text = turn.take()
        self.assertEqual(len(text), acp_asks.MAX_TEXT)
        self.assertEqual(text[:3], "\U0001F600" * 3)  # the opening fence and three emoji went
        self.assertEqual(acp_asks.classify(text), (None, []))


class AsksBrokerTest(unittest.TestCase):
    """The broker's end of a turn, with the scripted adapter of test_acp.py."""

    def env(self):
        return Env(self)

    def end_turn(self, env, say, request_id="p1", stop="end_turn", tool=False):
        sid = env.create()
        return sid, self.run_turn(env, sid, say, request_id, stop, tool)

    def run_turn(self, env, sid, say, request_id="p1", stop="end_turn", tool=False):
        proc, frame = env.start_turn(sid, text="work", request_id=request_id)
        if tool:
            proc.chunk("Should I look at this first? ")
            proc.update("tool_call", toolCallId="t1", title="ls", kind="execute", status="in_progress")
        for part in say:
            proc.chunk(part)
        proc.reply(frame, {"stopReason": stop})
        env.wait_state(sid, "idle")
        return env.snap(sid)["last_turn"]

    def test_a_question_at_the_end_is_tier_1_in_last_turn_and_in_the_event(self):
        env = self.env()
        sid, last = self.end_turn(env, ["I finished the refactor. ", "Should I also ", "bump the version?"])
        self.assertEqual((last["stop_reason"], last["asks"], last["asks_signals"]), ("end_turn", "question", ["qmark", "should_i"]))
        ended = host_events(env.all(sid), "turn_ended")[-1]
        self.assertEqual((ended["asks"], ended["asks_signals"]), ("question", ["qmark", "should_i"]))
        self.assertEqual(env.snap(sid)["last_turn"]["asks"], "question")

    def test_a_hand_off_is_tier_2(self):
        env = self.env()
        sid, last = self.end_turn(env, ["Everything is pushed. ", "Waiting for you to review."])
        self.assertEqual((last["asks"], last["asks_signals"]), ("maybe", ["waiting_user"]))
        self.assertEqual(host_events(env.all(sid), "turn_ended")[-1]["asks"], "maybe")

    def test_a_plain_report_is_not_flagged_but_is_counted_as_classified(self):
        env = self.env()
        sid, last = self.end_turn(env, ["All tests pass."])
        self.assertEqual((last["asks"], last["asks_signals"]), (None, []))
        ended = host_events(env.all(sid), "turn_ended")[-1]
        self.assertIn("asks", ended)  # the denominator of the shadow review: this turn was classified and left alone
        self.assertEqual((ended["asks"], ended["asks_signals"]), (None, []))

    def test_text_before_the_last_tool_call_is_not_the_last_message(self):
        env = self.env()
        sid, last = self.end_turn(env, ["The listing is clean."], tool=True)
        self.assertEqual(last["asks"], None)

    def test_a_turn_with_no_text_after_its_last_tool_call_is_classified_as_nothing(self):
        env = self.env()
        sid, last = self.end_turn(env, [], tool=True)
        self.assertEqual((last["asks"], last["asks_signals"]), (None, []))
        self.assertIn("asks", host_events(env.all(sid), "turn_ended")[-1])

    def test_the_next_turn_starts_from_nothing(self):
        env = self.env()
        sid, first = self.end_turn(env, ["Should I continue?"])
        self.assertEqual(first["asks"], "question")
        second = self.run_turn(env, sid, ["Done."], "p2")
        self.assertEqual((second["asks"], second["asks_signals"]), (None, []))

    def test_a_turn_that_did_not_end_normally_is_not_classified(self):
        env = self.env()
        sid = env.create()
        proc, frame = env.start_turn(sid)
        proc.chunk("Should I stop?")
        env.cancel(sid)
        proc.reply(frame, {"stopReason": "cancelled"})
        env.wait_state(sid, "idle")
        last = env.snap(sid)["last_turn"]
        self.assertEqual((last["stop_reason"], last.get("asks"), last.get("asks_signals")), ("cancelled", None, None))  # no keys: not classified
        self.assertNotIn("asks", host_events(env.all(sid), "turn_ended")[-1])

    def test_nothing_the_agent_said_is_in_the_flag_the_event_or_the_snapshot(self):
        env = self.env()
        sid, last = self.end_turn(env, ["The key is for prod-db-7. Should I rotate prod-db-7? Let me know."])
        ended = host_events(env.all(sid), "turn_ended")[-1]
        for value in (last, ended):
            self.assertNotIn("prod-db", json.dumps(value))
        self.assertEqual(set(ended) - {"type", "request_id", "stop_reason"}, {"asks", "asks_signals"})

    def test_the_flag_survives_a_restart_of_the_broker(self):
        env = self.env()
        sid, last = self.end_turn(env, ["Which one do you prefer?"])
        again = env.restart_after_crash()
        kept = again.snap(sid)["last_turn"]
        self.assertEqual((kept["asks"], kept["asks_signals"]), (last["asks"], last["asks_signals"]))
        self.assertEqual(kept["asks"], "question")

    def test_a_query_string_in_a_link_is_not_a_question(self):
        env = self.env()
        sid, last = self.end_turn(env, ["The page is https://example.com/x?a=1 and it works."])
        self.assertEqual(last["asks"], None)


if __name__ == "__main__":
    unittest.main()
