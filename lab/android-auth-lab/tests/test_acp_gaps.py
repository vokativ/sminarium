"""The app's ACP broker, part 4 (see test_acp_broker.py): the host-side gaps of 2 November 2026, with the fake ACP agent as the adapter and
tests/AcpServe.java as the server. docs/ACP.md 6.4 (send next: a prompt while a turn runs is queued), 6.5 (steering), 5.4 rule 2 (command
output appended in the transcript), 9.3 (revival order: resume, load, new; `revived.seconds`), 6.6 (delete asks the harness: the one-shot
adapter operation), 6.7 (list the harness's own sessions; import one with its history), 6.8 (fork, behind the capability flag). The state machine itself (the gate kept from turn to turn, a restart that drops the queue, resume falling to load) is in
tests/AcpCoreCheck.java with scripted adapters.

    python3 -m unittest discover -s lab/android-auth-lab/tests -p 'test_acp*.py' -v
"""
import hashlib
import json
import os
import pathlib
import random
import shutil
import sys
import threading
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import acp_testlib as lib  # noqa: E402
from acp_testlib import Handle, Server, cid, new_session, texts, wait_for  # noqa: E402

CLASSES = None
READY = bool(lib.BIN and lib.JAR)
ARGS = Server.DEFAULT + ("--max-send-next", "3", "--harness-op-wait", "2")


def setUpModule():
    global CLASSES
    if READY:
        CLASSES = lib.compile_classes()


def tearDownModule():
    if CLASSES:
        shutil.rmtree(CLASSES, ignore_errors=True)


def directive(handle, spec, rpc_id):
    """A prompt that scripts the fake agent's turn; returns (status, body)."""
    return handle.prompt("@fake " + json.dumps(spec), rpc_id=rpc_id)


def hosts(handle, type_=None):
    out = [e for e in handle.all_events() if e["kind"] == "host"]
    return [e for e in out if e["event"]["type"] == type_] if type_ else out


def responses(handle, rpc_id):
    return [e for e in handle.all_events() if e["kind"] == "response" and e["msg"]["id"] == rpc_id]


def hold(handle, rpc_id="a-hold"):
    """A turn that waits (a permission request nobody answers yet): returns when it is running."""
    status, body = directive(handle, {"tool": {"title": "t"}, "permission": {}}, rpc_id)
    assert status == 202 and "queued" not in body, (status, body)
    handle.wait_state("requires_action")
    return body["seq"]


def release(handle):
    """Allow the held permission request: the turn goes on and ends."""
    pending = handle.snapshot()["pending"]
    assert pending, "nothing is held"
    status, body = handle.answer(pending[0]["request_id"], "allow-once")
    assert status == 202, (status, body)


def type_of(event):
    return event["event"]["type"]


def seqs_of(events, type_, **fields):
    return [e["seq"] for e in events if e["kind"] == "host" and type_of(e) == type_ and all(e["event"].get(k) == v for k, v in fields.items())]


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class SendNextTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES, args=ARGS)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def session(self, **kwargs):
        handle = new_session(self.server, **kwargs)
        self.addCleanup(lambda: handle.delete())
        handle.attach()
        return handle

    def test_queued_prompts_go_out_in_order_one_at_a_time_after_a_normal_end(self):
        handle = self.session()
        hold(handle)
        status, one = handle.prompt("second", rpc_id="q1")
        self.assertEqual((status, one["accepted"], one["queued"], one["position"]), (202, True, True, 1))
        status, two = handle.prompt("third", rpc_id="q2")
        self.assertEqual((status, two["queued"], two["position"]), (202, True, 2))
        snapshot = handle.snapshot()
        self.assertEqual([(q["request_id"], q["seq"]) for q in snapshot["send_next"]], [("q1", one["seq"]), ("q2", two["seq"])])
        self.assertTrue(all(isinstance(q["since"], float) for q in snapshot["send_next"]))
        lite = [s for s in self.server.ok(self.server.get("/v1/acp/sessions"))["sessions"] if s["id"] == handle.id][0]
        self.assertEqual([q["request_id"] for q in lite["send_next"]], ["q1", "q2"], "also in the snapshot-lite")
        self.assertEqual(snapshot["state"], "requires_action")
        queued_events = [e for e in handle.all_events() if e["kind"] == "client" and e.get("queued")]
        self.assertEqual([e["msg"]["id"] for e in queued_events], ["q1", "q2"], "a client event with queued:true, nothing else marked")
        self.assertEqual(len([e for e in handle.all_events() if e["kind"] == "client" and not e.get("queued")]), 1)
        release(handle)
        handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "q2", timeout=20)
        wait_for(lambda: len(seqs_of(handle.all_events(), "turn_ended")) == 3, 10, what="three turns ended")
        events = handle.all_events()
        for rpc_id in ("a-hold", "q1", "q2"):
            answers = responses(handle, rpc_id)
            self.assertEqual(len(answers), 1, rpc_id)
            self.assertEqual(answers[0]["msg"]["result"]["stopReason"], "end_turn", f"{rpc_id}: the adapter's own answer; a prompt sent while a turn runs would be -32603: {answers[0]}")
        started = [e for e in events if e["kind"] == "host" and type_of(e) == "turn_started"]
        self.assertEqual([(e["event"]["request_id"], e["event"].get("from_queue")) for e in started], [("a-hold", None), ("q1", True), ("q2", True)])
        ended = seqs_of(events, "turn_ended")
        self.assertEqual([s["seq"] for s in started[1:]], [ended[0] + 1, ended[1] + 1], "turn_started follows turn_ended at once: no idle in between")
        self.assertEqual(texts(events)[-4:], ["echo: ", "second", "echo: ", "third"])
        self.assertEqual(handle.snapshot()["send_next"], [])
        self.assertEqual(self.server.ok(self.server.get("/v1/acp/harnesses"))["limits"]["send_next_max"], 3)

    def test_the_bound_is_enforced_and_nothing_is_recorded_beyond_it(self):
        handle = self.session()
        hold(handle)
        for index in range(3):
            self.assertEqual(handle.prompt(f"m{index}", rpc_id=f"q{index}")[0], 202)
        head = handle.snapshot()["head"]
        status, body = handle.prompt("one too many", rpc_id="q-extra")
        self.assertEqual((status, body["code"]), (409, "queue_full"))
        self.assertEqual(handle.snapshot()["head"], head, "nothing recorded")
        self.assertEqual(len(handle.snapshot()["send_next"]), 3)
        handle.cancel()
        wait_for(lambda: handle.snapshot()["send_next"] == [] and handle.snapshot()["turn"] is None, 10, what="the queue to be dropped")

    def test_cancel_drops_the_running_turn_and_everything_queued_behind_it(self):
        handle = self.session()
        directive(handle, {"fault": "hang_cancelable"}, "a-run")
        handle.wait_host("turn_started")
        handle.prompt("second", rpc_id="q1")
        handle.prompt("third", rpc_id="q2")
        status, _ = handle.cancel()
        self.assertEqual(status, 202)
        handle.wait_host("turn_ended")
        events = handle.all_events()
        dropped = [e for e in events if e["kind"] == "host" and type_of(e) == "queue_dropped"]
        self.assertEqual([(e["event"]["request_id"], e["event"]["why"]) for e in dropped], [("q1", "cancelled"), ("q2", "cancelled")], "in queue order")
        for rpc_id in ("q1", "q2"):
            answers = responses(handle, rpc_id)
            self.assertEqual(len(answers), 1, rpc_id)
            result = answers[0]["msg"]["result"]
            self.assertEqual(result["stopReason"], "cancelled")
            self.assertEqual((result["_meta"]["phoneagent/synthesized"], result["_meta"]["phoneagent/queue_dropped"]), (True, "cancelled"))
        self.assertEqual(seqs_of(events, "turn_started"), seqs_of(events, "turn_started")[:1], "no queued prompt was ever sent")
        self.assertEqual(handle.snapshot()["send_next"], [])
        # the session goes on: a new prompt is an ordinary one, not marked
        status, body = handle.prompt("after", rpc_id="q3")
        self.assertEqual((status, "queued" in body), (202, False))

    def test_dequeue_removes_one_prompt_and_says_whether_it_did(self):
        handle = self.session()
        directive(handle, {"fault": "hang_cancelable"}, "a-run")
        handle.wait_host("turn_started")
        handle.prompt("second", rpc_id="q1")
        handle.prompt("third", rpc_id="q2")

        def dequeue(request_id):
            return handle.rpc({"jsonrpc": "2.0", "method": "_phoneagent/dequeue", "params": {"requestId": request_id}})

        status, body = dequeue("q1")
        self.assertEqual((status, body["accepted"], body["removed"]), (202, True, True))
        self.assertEqual([q["request_id"] for q in handle.snapshot()["send_next"]], ["q2"])
        self.assertEqual(responses(handle, "q1")[0]["msg"]["result"]["_meta"]["phoneagent/queue_dropped"], "dequeued")
        self.assertEqual([(e["event"]["request_id"], e["event"]["why"]) for e in hosts(handle, "queue_dropped")], [("q1", "dequeued")])
        client_events = [e for e in handle.all_events() if e["kind"] == "client" and e["msg"].get("method") == "_phoneagent/dequeue"]
        self.assertEqual(len(client_events), 1, "recorded like every phone frame")
        status, body = dequeue("q1")
        self.assertEqual((status, body["removed"]), (202, False))
        self.assertEqual(dequeue("nobody")[1]["removed"], False)
        self.assertEqual(handle.rpc({"jsonrpc": "2.0", "id": "x", "method": "_phoneagent/dequeue", "params": {"requestId": "q2"}})[0], 400, "a notification, not a request")
        self.assertEqual(handle.rpc({"jsonrpc": "2.0", "method": "_phoneagent/dequeue", "params": {}})[0], 400)
        other = cid("other")
        status, body = handle.rpc({"jsonrpc": "2.0", "method": "_phoneagent/dequeue", "params": {"requestId": "q2"}}, client=other)
        self.assertEqual((status, body["code"]), (409, "not_controller"), "needs control")
        self.assertEqual(len(handle.snapshot()["send_next"]), 1)
        handle.cancel()
        handle.wait_host("turn_ended")
        self.assertEqual([(e["event"]["request_id"], e["event"]["why"]) for e in hosts(handle, "queue_dropped")], [("q1", "dequeued"), ("q2", "cancelled")])

    def test_a_turn_that_the_adapter_ends_as_cancelled_drops_what_waits_behind_it(self):
        handle = self.session()
        directive(handle, {"tool": {"title": "t"}, "permission": {}, "stop": "cancelled"}, "a-run")
        handle.wait_state("requires_action")
        handle.prompt("second", rpc_id="q1")
        handle.prompt("third", rpc_id="q2")
        release(handle)
        handle.wait_host("turn_ended")
        wait_for(lambda: len(hosts(handle, "queue_dropped")) == 2, 10, what="both dropped")
        dropped = [e["event"] for e in hosts(handle, "queue_dropped")]
        self.assertEqual([(d["request_id"], d["why"], d["stop_reason"]) for d in dropped], [("q1", "turn_ended", "cancelled"), ("q2", "turn_ended", "cancelled")])
        for rpc_id in ("q1", "q2"):
            answers = responses(handle, rpc_id)
            self.assertEqual(len(answers), 1, rpc_id)
            self.assertEqual(answers[0]["msg"]["result"]["_meta"]["phoneagent/queue_dropped"], "turn_ended")
        self.assertEqual(len(seqs_of(handle.all_events(), "turn_started")), 1, "nothing was sent")
        self.assertEqual(handle.snapshot()["send_next"], [])
        ended = hosts(handle, "turn_ended")[-1]
        self.assertLess(ended["seq"], min(e["seq"] for e in hosts(handle, "queue_dropped")), "turn_ended comes first, then the drops")

    def test_a_close_drops_the_queue(self):
        handle = self.session()
        directive(handle, {"fault": "hang_cancelable"}, "a-run")
        handle.wait_host("turn_started")
        handle.prompt("second", rpc_id="q1")
        status, _ = handle.close()
        self.assertEqual(status, 200)
        handle.wait_state("parked")
        self.assertEqual([(e["event"]["request_id"], e["event"]["why"]) for e in hosts(handle, "queue_dropped")], [("q1", "closed")])
        self.assertEqual(len(responses(handle, "q1")), 1)

    def test_every_normal_stop_reason_sends_the_next_prompt(self):
        for stop in ("max_tokens", "max_turn_requests", "refusal", "end_turn"):
            with self.subTest(stop):
                handle = self.session()
                directive(handle, {"tool": {"title": "t"}, "permission": {}, "stop": stop}, "a-run")
                handle.wait_state("requires_action")
                handle.prompt("next", rpc_id="q1")
                release(handle)
                handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "q1", timeout=15)
                self.assertEqual(responses(handle, "a-run")[0]["msg"]["result"]["stopReason"], stop)
                self.assertEqual(responses(handle, "q1")[0]["msg"]["result"]["stopReason"], "end_turn")
                self.assertEqual(hosts(handle, "queue_dropped"), [])

    def test_the_same_id_again_is_a_replay_and_another_body_is_id_reused(self):
        handle = self.session()
        hold(handle)
        status, first = handle.prompt("second", rpc_id="q1")
        status, again = handle.prompt("second", rpc_id="q1")
        self.assertEqual((status, again["replayed"], again["seq"]), (202, True, first["seq"]))
        self.assertEqual(len(handle.snapshot()["send_next"]), 1, "nothing added")
        status, body = handle.prompt("something else", rpc_id="q1")
        self.assertEqual((status, body["code"]), (422, "id_reused"))
        handle.cancel()
        handle.wait_host("turn_ended")
        status, again = handle.prompt("second", rpc_id="q1")
        self.assertEqual((status, again["replayed"]), (202, True), "also after it was dropped: the id is remembered")
        self.assertEqual(len(responses(handle, "q1")), 1)

    def test_a_queued_client_event_starts_no_turn_in_the_transcript_and_a_queued_turn_starts_at_turn_started(self):
        handle = self.session()
        directive(handle, {"plan": ["a", "b"], "delay": 0.3, "chunks": ["x"]}, "a-run")
        handle.wait_host("turn_started")
        handle.prompt("@fake " + json.dumps({"plan": ["c"], "delay": 0.05}), rpc_id="q1")
        handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "q1", timeout=20)
        events = handle.all_events()
        queued = [e for e in events if e["kind"] == "client" and e.get("queued")]
        self.assertEqual(len(queued), 1)
        first_end = seqs_of(events, "turn_ended")[0]
        self.assertLess(queued[0]["seq"], first_end, "recorded while the first turn was still running")
        plans = [e for e in handle.transcript(limit=500)["events"] if e["kind"] == "update" and e["msg"]["params"]["update"].get("sessionUpdate") == "plan"]
        self.assertEqual(len(plans), 2, "the latest plan of each of the two turns: the queued prompt's client event did not split the first turn")
        second_start = seqs_of(events, "turn_started", from_queue=True)[0]
        self.assertLess(plans[0]["seq"], second_start)
        self.assertGreater(plans[1]["seq"], second_start)

    def test_a_prompt_to_a_session_with_no_turn_takes_the_ordinary_route(self):
        handle = self.session()
        status, body = handle.prompt("plain", rpc_id="p-plain")
        self.assertEqual((status, "queued" in body), (202, False))
        handle.wait_host("turn_ended")
        self.assertEqual([e for e in handle.all_events() if e["kind"] == "client" and e.get("queued")], [])


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class SendNextRestartTest(unittest.TestCase):
    def setUp(self):
        self.server = Server(CLASSES, args=ARGS)
        self.addCleanup(self.server.close)

    def test_a_restart_drops_the_queue_visibly_before_the_other_recovery_events(self):
        handle = new_session(self.server)
        handle.attach()
        hold(handle)
        handle.prompt("second", rpc_id="q1")
        handle.prompt("third", rpc_id="q2")
        state = json.loads((self.server.dir / "acp" / "sessions" / handle.id / "state.json").read_text())
        self.assertEqual([(q["request_id"]) for q in state["send_next"]], ["q1", "q2"], "the ids are in state.json")
        self.assertTrue(all(set(q) == {"request_id", "seq", "since"} for q in state["send_next"]), "no prompt content there")
        self.server.restart()
        handle = Handle(self.server, handle.id, handle.client)
        snapshot = handle.snapshot()
        self.assertEqual((snapshot["state"], snapshot["send_next"], snapshot["turn"]), ("parked", [], None))
        events = handle.all_events()
        dropped = [e for e in events if e["kind"] == "host" and type_of(e) == "queue_dropped"]
        self.assertEqual([(e["event"]["request_id"], e["event"]["why"]) for e in dropped], [("q1", "host_restarted"), ("q2", "host_restarted")])
        restarted = seqs_of(events, "host_restarted")[0]
        self.assertTrue(all(e["seq"] < restarted for e in dropped), "before host_restarted and the other recovery events")
        for rpc_id in ("a-hold", "q1", "q2"):
            self.assertEqual(len(responses(handle, rpc_id)), 1, f"exactly one response for {rpc_id}")
        result = responses(handle, "q1")[0]["msg"]["result"]
        self.assertEqual((result["stopReason"], result["_meta"]["phoneagent/queue_dropped"]), ("cancelled", "host_restarted"))
        self.assertEqual(responses(handle, "a-hold")[0]["msg"]["error"]["data"]["synthesized"], True)
        # a second restart answers nothing again
        self.server.restart()
        again = Handle(self.server, handle.id, handle.client)
        for rpc_id in ("a-hold", "q1", "q2"):
            self.assertEqual(len(responses(again, rpc_id)), 1, f"still one response for {rpc_id}")
        self.assertEqual(len([e for e in again.all_events() if e["kind"] == "host" and type_of(e) == "queue_dropped"]), 2)


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class SteeringTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES, args=ARGS)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def session(self, harness):
        handle = new_session(self.server, harness=harness)
        self.addCleanup(lambda: handle.delete())
        handle.attach()
        return handle

    def steer(self, handle, text="look here", rpc_id="s1", **params):
        frame = {"jsonrpc": "2.0", "id": rpc_id, "method": "_session/steering", "params": dict({"prompt": [{"type": "text", "text": text}]}, **params)}
        return handle.rpc(frame)

    def test_the_flag_is_in_the_snapshot_and_in_state_json(self):
        full = self.session("test-acp-full")
        plain = self.session("test-acp")
        self.assertIs(full.snapshot()["acp"]["steering"], True)
        self.assertIs(plain.snapshot()["acp"]["steering"], False)
        state = json.loads((self.server.dir / "acp" / "sessions" / full.id / "state.json").read_text())
        self.assertIs(state["acp"]["steering"], True)

    def test_an_adapter_without_steering_refuses_before_anything_else(self):
        handle = self.session("test-acp")
        status, body = self.steer(handle)
        self.assertEqual((status, body["code"]), (400, "unsupported"))
        self.assertEqual(self.steer(handle, prompt=[])[1]["code"], "unsupported", "unsupported comes first, also for an empty prompt")

    def test_the_checks_run_in_the_contracts_order(self):
        handle = self.session("test-acp-full")
        head = handle.snapshot()["head"]
        status, body = handle.rpc({"jsonrpc": "2.0", "id": "s0", "method": "_session/steering", "params": {"prompt": []}})
        self.assertEqual((status, body["code"]), (400, "bad_request"), "an empty prompt")
        status, body = self.steer(handle, rpc_id="s0b", prompt=[{"type": "audio", "data": "AAAA", "mimeType": "audio/wav"}])
        self.assertEqual((status, body["code"]), (400, "unsupported_content"))
        status, body = handle.rpc({"jsonrpc": "2.0", "method": "_session/steering", "params": {"prompt": [{"type": "text", "text": "x"}]}})
        self.assertEqual((status, body["code"]), (400, "bad_request"), "a request needs an id")
        status, body = self.steer(handle)
        self.assertEqual((status, body["code"]), (409, "not_running"), "idle: no turn has been sent")
        self.assertEqual(handle.snapshot()["head"], head, "none of them was recorded")

    def test_a_steering_message_joins_the_running_turn_with_the_idle_behaviour_the_host_sets(self):
        handle = self.session("test-acp-full")
        directive(handle, {"fault": "hang_cancelable"}, "a-run")
        handle.wait_host("turn_started")
        status, body = self.steer(handle, "turn left", _meta={"steering": {"idleBehavior": "startNewTurn", "queue": "followUp"}})
        self.assertEqual((status, body["accepted"]), (202, True))
        answer = handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "s1")
        self.assertEqual(answer["msg"]["result"]["outcome"], "injected")
        events = handle.all_events()
        client = [e for e in events if e["kind"] == "client" and e["msg"].get("method") == "_session/steering"]
        self.assertEqual((len(client), client[0]["seq"], client[0].get("queued")), (1, body["seq"], None), "recorded as a client event")
        chunk = [t for t in texts(events) if t and t.startswith("steered: ")]
        self.assertEqual(len(chunk), 1)
        text, meta = chunk[0].split(" | meta: ")
        self.assertEqual(text, "steered: turn left")
        self.assertEqual(json.loads(meta), {"steering": {"idleBehavior": "promptRequired", "queue": "followUp"}}, "the phone's own idleBehavior is overwritten, the rest stays")
        self.assertEqual(self.steer(handle, "turn left", rpc_id="s1", _meta={"steering": {"idleBehavior": "startNewTurn", "queue": "followUp"}})[1]["replayed"], True)
        self.assertEqual(len([e for e in handle.all_events() if e["kind"] == "response" and e["msg"]["id"] == "s1"]), 1)
        self.assertEqual(handle.snapshot()["send_next"], [], "a steering message is not queued")
        handle.cancel()
        handle.wait_host("turn_ended")
        self.assertEqual(len(seqs_of(handle.all_events(), "turn_started")), 1, "and starts no turn")

    def test_a_steering_message_while_a_request_is_pending_is_taken(self):
        handle = self.session("test-acp-full")
        hold(handle)
        status, body = self.steer(handle)
        self.assertEqual(status, 202, body)
        self.assertEqual(handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "s1")["msg"]["result"]["outcome"], "injected")
        release(handle)
        handle.wait_host("turn_ended")

    def test_steering_when_the_turn_is_only_queued_is_not_running(self):
        handle = self.session("test-acp-full")
        directive(handle, {"fault": "hang_cancelable"}, "a-run")
        handle.wait_host("turn_started")
        handle.prompt("queued", rpc_id="q1")
        status, body = self.steer(handle)
        self.assertEqual(status, 202, "the running turn takes it; the queued prompt is not what it is about")
        handle.cancel()
        handle.wait_host("turn_ended")
        handle.wait_state("idle")
        status, body = self.steer(handle, rpc_id="s2")
        self.assertEqual((status, body["code"]), (409, "not_running"))


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class TerminalOutputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES, args=ARGS)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def run_command(self, spec):
        handle = new_session(self.server)
        self.addCleanup(lambda: handle.delete())
        handle.attach()
        seq = handle.fake({"terminal_output": spec})
        handle.wait_event(lambda e: e["kind"] == "host" and type_of(e) == "turn_ended", seq)
        return handle

    @staticmethod
    def pieces(events, key):
        out = []
        for e in events:
            if e["kind"] == "update":
                meta = (e["msg"]["params"]["update"].get("_meta") or {}).get(key)
                if isinstance(meta, dict):
                    out.append(meta["data"])
        return out

    def test_chunks_are_appended_in_the_transcript_and_the_live_log_is_untouched(self):
        for key in ("terminal_output_delta", "terminal_output"):
            with self.subTest(key):
                chunks = ["he", "llo ", "wor", "ld\n"]
                handle = self.run_command({"chunks": chunks, "key": key, "exit": 7, "terminal_id": "t9"})
                live = self.pieces(handle.all_events(), key)
                self.assertEqual(live, chunks, "every chunk is its own update event, live")
                calls = [e for e in handle.transcript(limit=500)["events"] if e["kind"] == "update"
                         and e["msg"]["params"]["update"].get("sessionUpdate") in ("tool_call", "tool_call_update")]
                self.assertEqual([e["msg"]["params"]["update"]["sessionUpdate"] for e in calls], ["tool_call"], "one tool_call per command")
                meta = calls[0]["msg"]["params"]["update"]["_meta"]
                self.assertEqual(meta[key], {"terminal_id": "t9", "data": "".join(live)}, "the transcript and the live log show the same output")
                self.assertEqual(meta["terminal_exit"]["exit_code"], 7, "terminal_exit replaces")
                self.assertEqual(meta["terminal_info"]["terminal_id"], "t9", "terminal_info stays")
                self.assertEqual(meta["phoneagent/folded"][0] < meta["phoneagent/folded"][1], True)
                self.assertNotIn("phoneagent/terminal_cut", meta)
                self.assertEqual(calls[0]["msg"]["params"]["update"]["status"], "completed", "other fields still merge by replacement")

    def test_a_credential_split_across_chunks_is_masked_in_the_transcript(self):
        secret = "sk-ant-api03-" + "A1b2C3d4E5f6G7h8" * 3
        handle = self.run_command({"chunks": ["token is " + secret[:20], secret[20:] + "\n"]})
        calls = [e for e in handle.transcript(limit=500)["events"] if e["kind"] == "update" and e["msg"]["params"]["update"].get("sessionUpdate") == "tool_call"]
        data = calls[0]["msg"]["params"]["update"]["_meta"]["terminal_output_delta"]["data"]
        self.assertNotIn(secret, data)
        self.assertNotIn(secret[20:], data)
        self.assertIn("token is ", data)


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class RevivalOrderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.resume_first = Server(CLASSES, args=ARGS)
        cls.load_first = Server(CLASSES, args=ARGS + ("--revive-first", "load"))

    @classmethod
    def tearDownClass(cls):
        cls.resume_first.close()
        cls.load_first.close()

    def revive(self, server, harness):
        handle = new_session(server, harness=harness)
        self.addCleanup(lambda: handle.delete())
        handle.attach()
        handle.end_turn("remember me")
        handle.close()
        handle.wait_state("parked")
        seq = handle.say("what did I say")
        handle.wait_event(lambda e: e["kind"] == "host" and type_of(e) == "turn_ended", seq)
        return handle, [e["event"] for e in handle.all_events() if e["kind"] == "host" and type_of(e) == "revived"]

    def test_resume_comes_before_load_when_both_are_advertised(self):
        handle, revived = self.revive(self.resume_first, "test-acp")
        caps = handle.snapshot()["acp"]["agent_capabilities"]
        self.assertTrue(caps["loadSession"] and "resume" in caps["sessionCapabilities"], "the default variant advertises both")
        self.assertEqual([r["how"] for r in revived], ["resume"])
        self.assertEqual(texts(handle.all_events()), ["echo: ", "remember me", "echo: ", "what did I say"], "no replay in the log")

    def test_load_when_only_load_is_advertised(self):
        handle, revived = self.revive(self.resume_first, "test-acp-load")
        self.assertEqual([r["how"] for r in revived], ["load"])
        self.assertEqual(texts(handle.all_events()), ["echo: ", "remember me", "echo: ", "what did I say"], "the replay of the load is discarded")

    def test_resume_only_and_new_only(self):
        self.assertEqual([r["how"] for r in self.revive(self.resume_first, "test-acp-resume")[1]], ["resume"])
        self.assertEqual([r["how"] for r in self.revive(self.resume_first, "test-acp-new")[1]], ["new"])

    def test_revive_first_load_restores_the_old_order(self):
        handle, revived = self.revive(self.load_first, "test-acp")
        self.assertEqual([r["how"] for r in revived], ["load"])
        self.assertEqual([r["how"] for r in self.revive(self.load_first, "test-acp-resume")[1]], ["resume"], "with no load to prefer, resume is still used")

    def test_revived_carries_the_seconds_of_the_revival(self):
        for server, harness in ((self.resume_first, "test-acp"), (self.resume_first, "test-acp-load"), (self.resume_first, "test-acp-new")):
            with self.subTest(harness):
                _, revived = self.revive(server, harness)
                self.assertEqual(len(revived), 1)
                seconds = revived[0]["seconds"]
                self.assertIsInstance(seconds, (int, float))
                self.assertTrue(0 <= seconds < 30, seconds)

    def test_the_stored_conversation_is_really_back_after_a_resume(self):
        handle = new_session(self.resume_first, harness="test-acp")
        self.addCleanup(lambda: handle.delete())
        handle.attach()
        handle.fake({"remember": "purple"})
        handle.wait_host("turn_ended")
        handle.close()
        handle.wait_state("parked")
        seq = handle.fake({"recall": True})
        handle.wait_event(lambda e: e["kind"] == "host" and type_of(e) == "turn_ended", seq)
        self.assertIn("purple", " ".join(t for t in texts(handle.all_events()) if t))


class DeleteRig:
    """The server and helpers of the delete tests (docs/ACP.md 6.6). The fake agent's `full` variant (harness test-acp-full) advertises session/delete; `vibe`
    is wired to the fake agent's default variant, which has no `_session/delete` (the refusal is -32601). OP_WAIT is the server's --harness-op-wait."""

    OP_WAIT = "2"

    @classmethod
    def setUpClass(cls):
        cls.gate_file = pathlib.Path(lib.tempfile.mkdtemp(prefix="acp-gate-")) / "busy"
        cls.server = Server(CLASSES, args=ARGS + ("--harness-op-wait", cls.OP_WAIT, "--gate-file", str(cls.gate_file), "--wired", "vibe,claude", "--proven", "vibe,claude"))

    @classmethod
    def tearDownClass(cls):
        cls.server.close()
        shutil.rmtree(cls.gate_file.parent, ignore_errors=True)

    def setUp(self):
        self.gate_file.unlink(missing_ok=True)

    def store(self, handle, sid=None):
        return self.server.dir / "fake-agent-store" / ((sid or handle.snapshot()["acp"]["session_id"]) + ".json")

    def session(self, harness="test-acp-full", turn=True, wait="idle"):
        handle = new_session(self.server, harness=harness, wait=wait)
        self.addCleanup(lambda: handle.delete())
        handle.attach()
        if turn:
            handle.end_turn("keep this in the harness")
        return handle

    def delete(self, handle, **body):
        return self.server.post(handle.base + f"/delete?client={handle.client}", body)


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class DeleteAsksTheHarnessTest(DeleteRig, unittest.TestCase):
    """docs/ACP.md 6.6, on a server whose harness_op_wait is 2 s: the tests that end in "the device is busy" wait that long. Anything that needs a one-shot
    operation to finish is in ParkedDeleteTest."""

    def test_a_running_adapter_is_asked(self):
        handle = self.session()
        sid = handle.snapshot()["acp"]["session_id"]
        self.assertTrue(self.store(handle).is_file())
        status, body = self.delete(handle)
        self.assertEqual((status, body), (200, {"id": handle.id, "deleted": True, "harness_copy": "deleted"}))
        self.assertFalse(self.store(handle, sid).exists(), "the harness removed its own copy")
        self.assertEqual(self.server.get(handle.base)[0], 404)

    def test_an_adapter_in_the_middle_of_a_turn_is_asked_too(self):
        handle = self.session()
        directive(handle, {"fault": "hang_cancelable"}, "a-run")
        handle.wait_host("turn_started")
        sid = handle.snapshot()["acp"]["session_id"]
        status, body = self.delete(handle)
        self.assertEqual((status, body["harness_copy"]), (200, "deleted"), body)
        self.assertFalse(self.store(handle, sid).exists())

    def test_keep_leaves_the_harness_copy(self):
        handle = self.session()
        sid = handle.snapshot()["acp"]["session_id"]
        status, body = self.delete(handle, harness_copy="keep")
        self.assertEqual((status, body["harness_copy"], body["harness_copy_reason"]), (200, "kept", "keep requested"))
        self.assertTrue(self.store(handle, sid).is_file())
        status, body = self.delete(handle, harness_copy="something")
        self.assertEqual((status, body["code"]), (404, "not_found"), "deleted already")

    def test_a_bad_harness_copy_value_is_400_and_deletes_nothing(self):
        handle = self.session()
        status, body = self.delete(handle, harness_copy="maybe")
        self.assertEqual((status, body["code"]), (400, "bad_request"))
        self.assertEqual(handle.state(), "idle")

    def test_the_adapter_object_says_whether_a_delete_reaches_the_harness_copy(self):
        by_name = {h["name"]: h for h in self.server.ok(self.server.get("/v1/acp/harnesses"))["harnesses"]}
        self.assertIs(by_name["test-acp-full"]["adapter"]["deletes_harness_copy"], True)
        self.assertIs(by_name["test-acp"]["adapter"]["deletes_harness_copy"], False)
        self.assertIs(by_name["vibe"]["adapter"]["deletes_harness_copy"], True, "vibe has the extension request")
        self.assertIs(by_name["claude"]["adapter"]["deletes_harness_copy"], False)
        self.assertIsNone(by_name["codex"]["adapter"], "not available: no adapter object")
        for name, expected in (("test-acp-full", True), ("test-acp", False), ("vibe", True)):
            handle = self.session(harness=name, turn=False)
            self.assertIs(handle.snapshot()["adapter"]["deletes_harness_copy"], expected, name)
            lite = [s for s in self.server.ok(self.server.get("/v1/acp/sessions"))["sessions"] if s["id"] == handle.id][0]
            self.assertNotIn("deletes_harness_copy", lite["adapter"], "the full snapshot only")

    def test_a_harness_without_delete_is_unsupported(self):
        for harness in ("test-acp", "test-acp-load", "claude"):
            with self.subTest(harness):
                handle = self.session(harness=harness)
                status, body = self.delete(handle)
                self.assertEqual((status, body["harness_copy"]), (200, "unsupported"), body)
                self.assertEqual(body["harness_copy_reason"], "the adapter has no delete")

    def test_a_session_that_never_had_an_adapter_session_is_none(self):
        handle = self.session(harness="test-acp-auth", turn=False, wait="failed")
        self.assertEqual(handle.wait_state("failed")["error"]["code"], "auth_required")
        status, body = self.delete(handle)
        self.assertEqual((status, body["harness_copy"], body["harness_copy_reason"]), (200, "none", "the session never had an adapter session"), body)

    def test_vibe_asks_with_its_extension_and_a_refusal_is_kept_with_the_reason(self):
        handle = self.session(harness="vibe")
        status, body = self.delete(handle)
        self.assertEqual((status, body["harness_copy"]), (200, "kept"), body)
        self.assertTrue(body["harness_copy_reason"].startswith("the adapter refused: "), body)
        self.assertEqual(self.server.get(handle.base)[0], 404, "the host's files are deleted regardless")

    def test_a_busy_device_keeps_the_harness_copy_and_the_host_files_go_anyway(self):
        handle = self.session()
        sid = handle.snapshot()["acp"]["session_id"]
        handle.close()
        handle.wait_state("parked")
        directory = self.server.dir / "acp" / "sessions" / handle.id
        self.gate_file.write_text("busy")
        started = time.monotonic()
        status, body = self.delete(handle)
        took = time.monotonic() - started
        self.assertEqual((status, body["harness_copy"], body["harness_copy_reason"]), (200, "kept", "the device is busy"), body)
        self.assertGreaterEqual(took, 1.5, "it waited for the device (harness_op_wait is 2 s here)")
        self.assertLess(took, 12)
        self.assertTrue(self.store(handle, sid).is_file())
        self.assertFalse(directory.exists())

    def test_a_running_turn_of_another_session_is_never_preempted(self):
        parked = self.session()
        parked.close()
        parked.wait_state("parked")
        busy = self.session(harness="test-acp", turn=False)
        directive(busy, {"fault": "hang_cancelable"}, "a-run")
        busy.wait_host("turn_started")
        started = time.monotonic()
        status, body = self.delete(parked)
        self.assertEqual((status, body["harness_copy"], body["harness_copy_reason"]), (200, "kept", "the device is busy"), body)
        self.assertGreaterEqual(time.monotonic() - started, 1.5)
        self.assertEqual(busy.state(), "running", "the turn was not touched")
        busy.cancel()
        busy.wait_host("turn_ended")


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class ParkedDeleteTest(DeleteRig, unittest.TestCase):
    """A delete of a parked session is a one-shot adapter operation (start the adapter, initialize, session/delete, stop it), all inside harness_op_wait. Its
    speed is the machine's, not the broker's: on a loaded workstation two of them one after the other took longer than the 2 s the busy-device tests use.
    harness_op_wait here is only a ceiling (an operation that has its turn answers at once), so it is 60 s and these tests prove the sequence, not a speed."""

    OP_WAIT = "60"

    def test_a_parked_session_is_asked_through_a_one_shot_operation_and_nothing_stays_running(self):
        handle = self.session()
        sid = handle.snapshot()["acp"]["session_id"]
        handle.close()
        handle.wait_state("parked")
        self.assertTrue(self.store(handle, sid).is_file())
        status, body = self.delete(handle)
        self.assertEqual((status, body["harness_copy"]), (200, "deleted"), body)
        self.assertFalse(self.store(handle, sid).exists())
        self.assertEqual(lib_marked(handle.id), [], "no adapter process of the session is left")
        health = self.server.ok(self.server.get("/v1/health"))
        self.assertIsNone(health["acp"]["live"], "the device is free again")
        # the next one-shot works too: the slot and the gate were given back
        other = self.session()
        other.close()
        other.wait_state("parked")
        self.assertEqual(self.delete(other)[1]["harness_copy"], "deleted")

    def test_idle_adapters_of_other_sessions_are_parked_first(self):
        idle = self.session(harness="test-acp")
        handle = self.session()
        # `handle` holds the one slot; park it to make the situation: an idle adapter of another session is in the way of the parked one's operation
        handle.close()
        handle.wait_state("parked")
        other = self.session(harness="test-acp")
        self.assertEqual(other.state(), "idle")
        sid = handle.snapshot()["acp"]["session_id"]
        status, body = self.delete(handle)
        self.assertEqual((status, body["harness_copy"]), (200, "deleted"), body)
        self.assertFalse(self.store(handle, sid).exists())
        wait_for(lambda: other.state() == "parked", 10, what="the idle adapter of the other session to be parked")
        self.assertIn("preempted", [e["event"].get("why") for e in other.all_events() if e["kind"] == "host" and type_of(e) == "parked"])

    def test_two_parked_deletes_at_once_each_get_their_turn(self):
        first, second = self.session(), self.session()
        for handle in (first, second):
            handle.close()
            handle.wait_state("parked")
        results = {}

        def run(handle):
            results[handle.id] = self.delete(handle)

        threads = [threading.Thread(target=run, args=(h,)) for h in (first, second)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(120)
        self.assertFalse([t for t in threads if t.is_alive()], "both deletes answered")
        self.assertEqual(len(results), 2)
        self.assertEqual({v[1]["harness_copy"] for v in results.values()}, {"deleted"}, results)


SECRET = "sk-ant-abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMN"


def chunk(kind, text, message_id=None):
    update = {"sessionUpdate": kind, "content": {"type": "text", "text": text}}
    if message_id:
        update["messageId"] = message_id
    return update


def store_session(server, session_id, history=(), cwd="/laptop/proj", title="A title", memory=None, updated="2026-11-02T10:00:00Z"):
    """A session the fake agent already has in its own store, as if the harness had made it before the host ever saw it (docs/ACP.md 6.7)."""
    directory = server.dir / "fake-agent-store"
    directory.mkdir(exist_ok=True)
    (directory / f"{session_id}.json").write_text(json.dumps({
        "id": session_id, "cwd": cwd, "created": updated, "updated": updated, "title": title, "mode": "default",
        "options": {"model": "fast", "verbose": False}, "history": list(history), "memory": memory}))


def harness_sessions(server, harness="test-acp", query=""):
    return server.get(f"/v1/acp/harness-sessions?harness={harness}{query}")


def sessions_dir(server):
    return sorted(p.name for p in (server.dir / "acp" / "sessions").iterdir()) if (server.dir / "acp" / "sessions").is_dir() else []


def turn(handle, what="hi", timeout=30):
    """One turn to its end; what is a text or a directive for the fake agent. Returns the events from the prompt on."""
    seq = handle.fake(what) if isinstance(what, dict) else handle.say(what)
    handle.wait_event(lambda e: e["kind"] == "host" and e["event"]["type"] == "turn_ended", seq, timeout)
    return handle.events(seq - 1, limit=1000)["events"]


def client_texts(events, imported=None):
    out = []
    for e in events:
        if e["kind"] == "client" and (imported is None or bool(e.get("imported")) == imported):
            out.append(e["msg"]["params"]["prompt"][0]["text"])
    return out


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class HarnessSessionsTest(unittest.TestCase):
    """docs/ACP.md 6.7: GET /v1/acp/harness-sessions, the adapter's own session/list run as a one-shot operation."""

    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES, args=ARGS, env={"FAKE_ACP_LIST_PAGE": "2"})
        for index, (cwd, title) in enumerate([("/a", "one"), ("/b", "two"), ("/a", "three"), ("/a", "key " + SECRET)]):
            store_session(cls.server, f"list-{index}", cwd=cwd, title=title, updated=f"2026-11-02T10:0{index}:00Z")

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def pages(self, query=""):
        out, cursor = [], None
        while True:
            status, body = harness_sessions(self.server, query=query + (f"&cursor={cursor}" if cursor else ""))
            self.assertEqual(status, 200, body)
            out.append(body)
            cursor = body.get("next_cursor")
            if not cursor:
                return out

    def test_entries_have_the_contracts_fields_and_pages_follow_the_cursor(self):
        pages = self.pages()
        self.assertEqual([len(p["sessions"]) for p in pages], [2, 2], "two per page, a cursor between them")
        self.assertTrue(all(p["harness"] == "test-acp" for p in pages))
        self.assertNotIn("next_cursor", pages[-1])
        entries = [e for p in pages for e in p["sessions"]]
        self.assertEqual(sorted(e["session_id"] for e in entries), ["list-0", "list-1", "list-2", "list-3"])
        first = [e for e in entries if e["session_id"] == "list-0"][0]
        self.assertEqual(first, {"session_id": "list-0", "cwd": "/a", "title": "one", "updated_at": "2026-11-02T10:00:00Z", "imported": None})
        self.assertNotIn(SECRET[-30:], json.dumps(pages), "a credential in a title is masked like any text")

    def test_the_cwd_filter_goes_to_the_adapter(self):
        entries = [e for p in self.pages("&cwd=/a") for e in p["sessions"]]
        self.assertEqual(sorted(e["session_id"] for e in entries), ["list-0", "list-2", "list-3"])
        status, body = harness_sessions(self.server, query="&cwd=/nowhere")
        self.assertEqual((status, body["sessions"]), (200, []))

    def test_unsupported_unknown_missing_and_bad_values(self):
        status, body = harness_sessions(self.server, "test-acp-plain")
        self.assertEqual((status, body["code"]), (400, "unsupported"), "the adapter does not advertise session/list")
        status, body = harness_sessions(self.server, "no-such-harness")
        self.assertEqual((status, body["code"]), (400, "unknown_harness"))
        status, body = self.server.get("/v1/acp/harness-sessions")
        self.assertEqual((status, body["code"]), (400, "bad_request"))
        for query in ("&cwd=relative", "&cwd=", "&cursor="):
            self.assertEqual(harness_sessions(self.server, query=query)[0], 400, query)
        self.assertEqual(self.server.request("POST", "/v1/acp/harness-sessions?harness=test-acp", {})[0], 404)

    def test_nothing_stays_running_and_the_device_is_free_afterwards(self):
        self.assertEqual(harness_sessions(self.server)[0], 200)
        health = self.server.ok(self.server.get("/v1/health"))["acp"]
        self.assertIsNone(health["live"])
        handle = new_session(self.server)
        self.addCleanup(lambda: handle.delete())
        self.assertEqual(handle.state(), "idle", "a session can start right after")


def importable(server):
    return server.ok(server.get("/v1/acp/importable"))


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class ImportableCountTest(unittest.TestCase):
    """docs/ACP.md 6.7, GET /v1/acp/importable: the count of the agents' own sessions that are not on the board, from the host's memory. It starts no adapter and
    knows nothing until a listing or the idle scan has filled it."""

    # A listing or a delete first makes room (the idle adapter of a live session is parked), then starts an adapter and waits for its answers, all inside one
    # --harness-op-wait. ARGS shrinks it to 2 s so that the tests of a hung adapter are quick; none of these tests is about that bound, so here it is the product's 30 s:
    # a loaded machine must not read as an adapter that does not answer (502 adapter_failed).
    OP_WAIT = ("--harness-op-wait", "30")

    def server_with(self, *extra, env=None):
        server = Server(CLASSES, args=ARGS + self.OP_WAIT + tuple(extra), env=dict({"FAKE_ACP_LIST_PAGE": "2"}, **(env or {})))
        self.addCleanup(server.close)
        for index in range(4):
            store_session(server, f"imp-{index}", title=f"t{index}", updated=f"2026-11-02T10:0{index}:00Z")
        return server

    def ids_listed(self, server, harness="test-acp"):
        """The whole listing, page by page (it fills the count's cache the way the Import screen does)."""
        seen, cursor = [], None
        while True:
            status, body = harness_sessions(server, harness, f"&cursor={cursor}" if cursor else "")
            self.assertEqual(status, 200, body)
            seen += [e["session_id"] for e in body["sessions"]]
            cursor = body.get("next_cursor")
            if not cursor:
                return seen

    def test_nothing_is_known_at_first_and_asking_starts_no_adapter(self):
        server = self.server_with()
        answer = importable(server)
        self.assertEqual(answer, {"count": None, "more": False, "harnesses": {}, "scanned_at": None})
        self.assertIsNone(server.ok(server.get("/v1/health"))["acp"]["live"])
        self.assertEqual(sessions_dir(server), [])
        self.assertEqual(server.request("POST", "/v1/acp/importable", {})[0], 404)

    def test_a_listing_fills_it_page_by_page_and_a_cwd_filter_does_not(self):
        server = self.server_with()
        self.assertEqual(harness_sessions(server, query="&cwd=/laptop/proj")[0], 200)
        self.assertIsNone(importable(server)["count"], "a listing narrowed to a directory says nothing about the rest")
        status, first = harness_sessions(server)
        self.assertEqual((status, len(first["sessions"])), (200, 2))
        answer = importable(server)
        self.assertEqual((answer["count"], answer["more"], answer["harnesses"]), (2, True, {"test-acp": 2}), "the first page only: at least two")
        self.assertIsInstance(answer["scanned_at"], (int, float))
        self.assertEqual(harness_sessions(server, query="&cursor=" + first["next_cursor"])[0], 200)
        answer = importable(server)
        self.assertEqual((answer["count"], answer["more"]), (4, False), "the second page adds its ids and ends the listing")

    def test_what_is_on_the_board_is_not_counted_and_deleting_the_agents_copy_removes_it(self):
        full = "test-acp-full"  # the fake agent's variant that advertises session/delete
        server = self.server_with()
        self.ids_listed(server, full)
        self.assertEqual(importable(server)["count"], 4)
        status, body = server.post("/v1/acp/sessions/import", {"harness": full, "session_id": "imp-0"})
        self.assertEqual(status, 201, body)
        self.assertEqual(importable(server)["count"], 3, "an imported session is on the board at once, with no new listing")
        native = new_session(server, harness=full)
        self.addCleanup(native.delete)
        sid = native.snapshot()["acp"]["session_id"]
        self.ids_listed(server, full)
        answer = importable(server)
        self.assertEqual((answer["count"], answer["harnesses"][full]), (3, 3), "five on the agent's list; the imported one and the native one are on the board")
        native.close()
        native.wait_state("parked")
        status, body = server.post(native.base + f"/delete?client={native.client}", {"harness_copy": "delete"})
        self.assertEqual((status, body["harness_copy"]), (200, "deleted"), body)
        self.assertEqual(importable(server)["harnesses"][full], 3, "the session left the board and the agent's copy is gone: nothing new to count")
        self.assertNotIn(sid, self.ids_listed(server, full))

    def test_a_session_deleted_with_the_agents_copy_kept_can_be_brought_in_again(self):
        server = self.server_with()
        native = new_session(server)
        native.close()
        native.wait_state("parked")
        sid = native.snapshot()["acp"]["session_id"]
        self.ids_listed(server)
        before = importable(server)["harnesses"]["test-acp"]
        status, body = server.post(native.base + f"/delete?client={native.client}", {"harness_copy": "keep"})
        self.assertEqual((status, body["harness_copy"]), (200, "kept"), body)
        self.assertEqual(importable(server)["harnesses"]["test-acp"], before + 1, "on the agent's list and no longer on the board")
        self.assertIn(sid, self.ids_listed(server))

    def test_a_harness_that_cannot_import_is_left_out(self):
        server = self.server_with("--cwd-bound", "test-acp")
        self.ids_listed(server)
        self.assertEqual(importable(server), {"count": None, "more": False, "harnesses": {}, "scanned_at": None})

    def test_the_scan_is_off_unless_asked_for(self):
        server = self.server_with()
        time.sleep(3)
        self.assertIsNone(importable(server)["count"])
        self.assertEqual(sessions_dir(server), [])

    def test_the_idle_scan_fills_it_only_while_the_device_is_free(self):
        server = self.server_with("--import-scan", "1")
        live = new_session(server)
        self.addCleanup(live.delete)
        time.sleep(3.5)
        self.assertIsNone(importable(server)["harnesses"].get("test-acp"), "an adapter is running for a session: the scan never takes its place")
        live.close()
        live.wait_state("parked")
        wait_for(lambda: importable(server)["harnesses"].get("test-acp") is not None, 20, what="the scan to fill the count once the device is free")
        answer = importable(server)
        self.assertEqual(answer["harnesses"]["test-acp"], 4, "the four stored sessions; the live session's own is on the board")
        self.assertFalse(answer["more"])
        self.assertIsNone(server.ok(server.get("/v1/health"))["acp"]["live"], "no adapter is left running by the scan")

    def test_a_host_without_the_route_says_404(self):
        server = self.server_with("--no-importable")
        self.assertEqual(server.get("/v1/acp/importable")[0], 404)

    def test_a_new_task_never_waits_behind_the_scan(self):
        """The scan's adapter is held in session/list for 20 s (the wrapper's delay; a probe-style one-shot would give up after 10 s here). A new task that comes
        meanwhile stops the scan at once: it is idle within 4 s, where waiting for the scan would take about 7 s or more."""
        marker = f"20.{random.randrange(10**8, 10**9)}"  # the delay, and a value no other run's adapters carry
        server = Server(CLASSES, args=ARGS + ("--import-scan", "1", "--agent", f"python3 {HERE / 'acp_wrapper_agent.py'}"),
                        env={"ACP_WRAP_DELAY": marker, "ACP_WRAP_DELAY_METHODS": "session/list"})
        self.addCleanup(server.close)
        store_session(server, "held-0")
        wait_for(lambda: adapter_processes(f"ACP_WRAP_DELAY={marker}", server.process.pid), 30, what="the scan's adapter")
        time.sleep(3)  # agents that cannot list are done by now: the scan's adapter waits in session/list
        self.assertTrue(adapter_processes(f"ACP_WRAP_DELAY={marker}", server.process.pid), "a scan holds the device")
        self.assertIsNone(importable(server)["harnesses"].get("test-acp"))
        started = time.monotonic()
        handle = new_session(server)
        self.addCleanup(handle.delete)
        took = time.monotonic() - started
        self.assertLess(took, 4, f"the new task waited {took:.1f} s behind the scan")
        self.assertEqual(handle.state(), "idle")


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class HarnessSessionsCutTest(unittest.TestCase):
    def test_at_most_200_entries_and_truncated(self):
        server = Server(CLASSES, args=ARGS, env={"FAKE_ACP_LIST_PAGE": "1000"})
        self.addCleanup(server.close)
        for index in range(205):
            store_session(server, f"many-{index:03d}", updated=f"2026-11-02T{index // 60:02d}:{index % 60:02d}:00Z")
        status, body = harness_sessions(server)
        self.assertEqual(status, 200, body)
        self.assertEqual((len(body["sessions"]), body["truncated"]), (200, True))
        self.assertNotIn("next_cursor", body)


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class OneShotSlotTest(unittest.TestCase):
    """A second list, import or fork while one runs is 409 busy at once; with no device (a turn runs) it is 503 busy with retry_after after harness_op_wait."""

    def test_a_second_operation_is_409_busy_at_once_and_the_first_goes_on(self):
        # the first operation holds the one-shot slot while its adapter sleeps in `initialize`: long enough that even a loaded machine sends both requests
        # meanwhile. The slot is known to be held once that adapter exists, and "at once, not after a wait" is judged by the first operation still running
        # when both are answered, not by a wall time
        # a marker no other run shares (several test runs at once each have their own server and adapter): the slot is held only when THIS server's adapter exists
        slow = f"6.{random.randrange(10**8, 10**9)}"
        server = Server(CLASSES, args=Server.DEFAULT + ("--harness-op-wait", "30"), env={"FAKE_ACP_FAULT": "slow_start", "FAKE_ACP_SLOW_START_SECONDS": slow})
        self.addCleanup(server.close)
        store_session(server, "slow-1")
        first = {}
        thread = threading.Thread(target=lambda: first.update(zip(("status", "body"), harness_sessions(server))))
        thread.start()
        wait_for(lambda: adapter_processes(f"FAKE_ACP_SLOW_START_SECONDS={slow}", server.process.pid), 60, what="the first listing's adapter to be running")
        status, body = harness_sessions(server)
        self.assertEqual((status, body.get("code")), (409, "busy"), body)
        status, body = server.post("/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "slow-1"})
        self.assertEqual((status, body.get("code")), (409, "busy"), body)
        self.assertTrue(thread.is_alive(), "both were answered while the first operation was still running: at once, not after a wait for it")
        thread.join(60)
        self.assertEqual((first["status"], [e["session_id"] for e in first["body"]["sessions"]]), (200, ["slow-1"]))
        self.assertEqual(harness_sessions(server)[0], 200, "the slot is free again")
        self.assertEqual(server.ok(server.get("/v1/acp/sessions"))["sessions"], [], "nothing was created")

    def test_no_device_is_503_busy_with_retry_after_and_the_running_turn_is_not_touched(self):
        server = Server(CLASSES, args=ARGS)
        self.addCleanup(server.close)
        store_session(server, "busy-1")
        handle = new_session(server)
        handle.attach()
        hold(handle)
        started = time.monotonic()
        status, body, headers = server.request("GET", "/v1/acp/harness-sessions?harness=test-acp")
        self.assertEqual((status, body["code"], body["retry_after"]), (503, "busy", 2), body)
        self.assertEqual(headers.get("Retry-After"), "2")
        self.assertGreaterEqual(time.monotonic() - started, 1.5, "it waited for the device (harness_op_wait is 2 s here)")
        status, body = server.post("/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "busy-1"})
        self.assertEqual((status, body["code"]), (503, "busy"), body)
        self.assertEqual(sessions_dir(server), [handle.id], "the failed import created nothing")
        self.assertEqual(handle.state(), "requires_action", "never preempted")
        release(handle)
        handle.wait_state("idle")
        self.assertEqual(harness_sessions(server)[0], 200)


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class ImportTest(unittest.TestCase):
    """docs/ACP.md 6.7: POST /v1/acp/sessions/import."""

    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES, args=ARGS)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def import_(self, session_id, harness="test-acp", **body):
        status, out = self.server.post("/v1/acp/sessions/import", dict(body, harness=harness, session_id=session_id))
        if status == 201:
            self.addCleanup(lambda: Handle(self.server, out["id"]).delete())
        return status, out

    def imported(self, session_id, **kwargs):
        status, out = self.import_(session_id, **kwargs)
        self.assertEqual(status, 201, out)
        return Handle(self.server, out["id"])

    HISTORY = [chunk("user_message_chunk", "first ", "u1"), chunk("user_message_chunk", "question", "u1"), chunk("agent_message_chunk", "echo: first question", "m1"),
               {"sessionUpdate": "tool_call", "toolCallId": "tc1", "title": "run", "status": "pending"},
               {"sessionUpdate": "tool_call_update", "toolCallId": "tc1", "status": "completed"},
               chunk("user_message_chunk", "second"), chunk("agent_message_chunk", "echo: second", "m2"),
               {"sessionUpdate": "session_info_update", "title": "Stored title"}]

    def test_the_history_is_client_events_and_marked_updates_and_makes_no_turn_events(self):
        store_session(self.server, "hist-1", self.HISTORY)
        status, made = self.import_("hist-1")
        self.assertEqual((status, made["state"], made["imported"]), (201, "parked", True), made)
        handle = Handle(self.server, made["id"])
        events = handle.all_events()
        self.assertEqual([(e["kind"], e["event"]["type"] if e["kind"] == "host" else None) for e in events[:2]], [("host", "session_created"), ("host", "imported")])
        mark = events[1]["event"]
        self.assertEqual((mark["harness_session_id"], mark["cwd"], mark["events"]), ("hist-1", "/laptop/proj", 7), "the cwd is the adapter's own, found in its list; 2 messages and 5 updates")
        self.assertEqual([e["kind"] for e in events[2:]], ["client", "update", "update", "update", "client", "update", "update"])
        clients = [e for e in events if e["kind"] == "client"]
        self.assertEqual([c["msg"]["params"]["prompt"] for c in clients], [[{"type": "text", "text": "first question"}], [{"type": "text", "text": "second"}]])
        self.assertTrue(all(c["imported"] is True and c["client"] == "imported" and c["msg"]["method"] == "session/prompt" and "queued" not in c for c in clients))
        self.assertEqual([c["msg"]["id"] for c in clients], ["imp-1", "imp-2"])
        updates = [e for e in events if e["kind"] == "update"]
        for e in updates:
            update = e["msg"]["params"]["update"]
            self.assertNotEqual(update["sessionUpdate"], "user_message_chunk")
            self.assertIs(update["_meta"]["phoneagent/imported"], True)
            self.assertEqual(update["_meta"]["phoneagent/seq"], e["seq"])
        self.assertFalse([e for e in events if e["kind"] in ("response", "request")] + [e for e in events if e["kind"] == "host" and e["event"]["type"].startswith("turn_")])
        # the transcript compacts the replay like any log: the turns are right and the tool call keeps its id with its final status
        transcript = handle.transcript()["events"]
        calls = [e["msg"]["params"]["update"] for e in transcript if e["kind"] == "update" and e["msg"]["params"]["update"]["sessionUpdate"] == "tool_call"]
        self.assertEqual([(c["toolCallId"], c["status"]) for c in calls], [("tc1", "completed")])
        snapshot = handle.snapshot()
        self.assertEqual((snapshot["state"], snapshot["acp"]["session_id"], snapshot["acp"]["context_reset"], snapshot["harness"]), ("parked", "hist-1", False, "test-acp"))
        self.assertEqual(snapshot["title"], "A title", "no title in the body: the harness's own from its list")
        self.assertIsNone(snapshot["turn"])
        state = json.loads((self.server.dir / "acp" / "sessions" / made["id"] / "state.json").read_text())
        self.assertEqual(state["acp"]["session_id"], "hist-1")
        self.assertIn("loadSession", state["acp"]["agent_capabilities"], "state.json holds what a revival needs")
        self.assertEqual(state["harness"], "test-acp")

    def test_a_body_title_wins_and_a_session_without_a_listed_title_takes_the_replayed_one(self):
        store_session(self.server, "title-1", self.HISTORY, title=None)
        self.assertEqual(self.imported("title-1").snapshot()["title"], "Stored title")
        store_session(self.server, "title-2", self.HISTORY)
        self.assertEqual(self.imported("title-2", title="Mine").snapshot()["title"], "Mine")

    def test_the_first_prompt_revives_it_by_resume_and_the_conversation_is_there(self):
        store_session(self.server, "revive-1", self.HISTORY, memory="saffron")
        handle = self.imported("revive-1")
        handle.attach()
        events = turn(handle, {"recall": True})
        self.assertEqual([e["event"]["how"] for e in events if e["kind"] == "host" and e["event"]["type"] == "revived"], ["resume"])
        self.assertIn("saffron", texts(events))
        self.assertEqual(handle.snapshot()["acp"]["session_id"], "revive-1")
        for index, event in enumerate(handle.all_events()):
            self.assertEqual(event["seq"], index + 1, "one gap-free log: the replay, then the live turn")

    def test_load_when_resume_is_not_advertised_and_resume_when_load_is_not(self):
        store_session(self.server, "load-1", self.HISTORY, memory="cardamom")
        handle = self.imported("load-1", harness="test-acp-load")
        self.assertEqual(len([e for e in handle.all_events() if e["kind"] == "client"]), 2, "load replays the history")
        handle.attach()
        events = turn(handle, {"recall": True})
        self.assertEqual([e["event"]["how"] for e in events if e["kind"] == "host" and e["event"]["type"] == "revived"], ["load"])
        self.assertIn("cardamom", texts(events))
        store_session(self.server, "resume-1", self.HISTORY, memory="clove")
        handle = self.imported("resume-1", harness="test-acp-resume")
        events = handle.all_events()
        self.assertEqual([e["kind"] for e in events], ["host", "host"], "resume replays nothing")
        self.assertEqual(events[1]["event"]["events"], 0)
        self.assertEqual(events[1]["event"]["cwd"], "/laptop/proj", "the fake's resume variant still lists")
        handle.attach()
        self.assertIn("clove", texts(turn(handle, {"recall": True})))

    def test_neither_load_nor_resume_is_unsupported_and_creates_nothing(self):
        store_session(self.server, "new-1", self.HISTORY)
        before = sessions_dir(self.server)
        status, body = self.import_("new-1", harness="test-acp-new")
        self.assertEqual((status, body["code"]), (400, "unsupported"), body)
        self.assertEqual(sessions_dir(self.server), before)

    def test_the_same_session_twice_is_already_imported_and_the_list_names_the_session(self):
        store_session(self.server, "twice-1", self.HISTORY)
        handle = self.imported("twice-1")
        status, body = self.import_("twice-1")
        self.assertEqual((status, body["code"], body["id"]), (409, "already_imported", handle.id), body)
        status, body = harness_sessions(self.server)
        self.assertEqual([e["imported"] for e in body["sessions"] if e["session_id"] == "twice-1"], [handle.id])
        # an ordinary session on the same harness session id does not count as imported
        other = new_session(self.server)
        self.addCleanup(lambda: other.delete())
        status, body = harness_sessions(self.server)
        self.assertEqual([e["imported"] for e in body["sessions"] if e["session_id"] == other.snapshot()["acp"]["session_id"]], [None])

    def test_a_failed_import_is_422_and_nothing_is_created(self):
        before = sessions_dir(self.server)
        status, body = self.import_("no-such-session")
        self.assertEqual((status, body["code"]), (422, "import_failed"), body)
        self.assertIn("not found", body["error"], "the adapter's own message")
        self.assertEqual(sessions_dir(self.server), before, "no directory")
        self.assertEqual(sorted(s["id"] for s in self.server.ok(self.server.get("/v1/acp/sessions"))["sessions"]), before, "no session")
        self.assertEqual(harness_sessions(self.server)[0], 200, "the one-shot slot is free again")

    def test_bad_bodies_are_400(self):
        for body in ({}, {"harness": "test-acp"}, {"session_id": "x"}, {"harness": "no-such-harness", "session_id": "x"}, {"harness": "test-acp", "session_id": 5},
                     {"harness": "test-acp", "session_id": ""}, {"harness": "test-acp", "session_id": "x", "title": 5}, {"harness": 7, "session_id": "x"}):
            status, out = self.server.post("/v1/acp/sessions/import", body)
            self.assertEqual(status, 400, (body, out))
        self.assertEqual(self.server.request("POST", "/v1/acp/sessions/import", raw=b"[1]")[0], 400)
        self.assertEqual(self.server.request("GET", "/v1/acp/sessions/import")[0], 404)

    def test_bad_config_bodies_are_400_and_create_nothing(self):
        store_session(self.server, "cfg-bad", self.HISTORY)
        before = sessions_dir(self.server)
        for config in ([1], "smart", 7, {"model": 5}, {"model": None}, {"model": ["smart"]}, {"model": {"a": 1}}, {f"k{i}": "v" for i in range(33)}):
            status, out = self.import_("cfg-bad", harness="test-acp-full", config=config)
            self.assertEqual((status, out.get("code")), (400, "bad_request"), (config, out))
        self.assertEqual(sessions_dir(self.server), before)

    def test_a_config_is_put_back_at_the_first_revival_before_the_prompt(self):
        store_session(self.server, "cfg-1", self.HISTORY, memory="saffron")
        handle = self.imported("cfg-1", harness="test-acp-full", config={"model": "smart"})
        handle.attach()
        state = json.loads((self.server.dir / "acp" / "sessions" / handle.id / "state.json").read_text())
        self.assertEqual((state["desired_config"], state["unrestored"]), ({"model": "smart"}, {"model": "smart"}))
        events = turn(handle, {"recall": True})
        types = [(e["event"]["type"], e["event"].get("id")) for e in events if e["kind"] == "host"]
        self.assertLess(types.index(("config_restored", "model")), types.index(("turn_started", None)))
        self.assertIn("saffron", texts(events))
        self.assertEqual({o["id"]: o["currentValue"] for o in handle.snapshot()["config_options"]}["model"], "smart")
        self.assertEqual(json.loads((self.server.dir / "acp" / "sessions" / handle.id / "state.json").read_text())["unrestored"], {}, "tried once")

    def test_a_model_the_adapter_refuses_stops_the_prompt(self):
        store_session(self.server, "cfg-2", self.HISTORY, memory="saffron")
        handle = self.imported("cfg-2", harness="test-acp-stuck", config={"model": "smart"})
        handle.attach()
        head = handle.snapshot()["head"]
        status, body = handle.prompt("what did I say")
        self.assertEqual(status, 202, body)
        response = handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "p1", head)
        error = response["msg"]["error"]
        self.assertTrue(error["message"].startswith("the model could not be restored: "), error)
        self.assertEqual(error["data"]["config_failed"], "model")
        after = [e for e in handle.all_events() if e["seq"] > head]
        self.assertNotIn("turn_started", [e["event"]["type"] for e in after if e["kind"] == "host"])
        self.assertEqual(texts(after), [])

    def test_without_config_the_harness_settings_stay(self):
        store_session(self.server, "cfg-3", self.HISTORY)
        handle = self.imported("cfg-3", harness="test-acp-full")
        handle.attach()
        events = turn(handle, "hi")
        self.assertEqual([e for e in events if e["kind"] == "host" and e["event"]["type"] in ("config_restored", "config_failed")], [])
        self.assertEqual({o["id"]: o["currentValue"] for o in handle.snapshot()["config_options"]}["model"], "fast")

    def test_a_credential_in_a_replayed_message_is_masked_everywhere(self):
        store_session(self.server, "secret-1", [chunk("user_message_chunk", "my key is " + SECRET, "u1"), chunk("agent_message_chunk", "noted " + SECRET, "m1")])
        handle = self.imported("secret-1")
        events = handle.all_events()
        self.assertIn("my key is ", client_texts(events)[0])
        self.assertNotIn(SECRET[-30:], json.dumps(events) + json.dumps(handle.transcript()))
        directory = self.server.dir / "acp" / "sessions" / handle.id
        for name in ("log.jsonl", "state.json"):
            self.assertNotIn(SECRET[-30:], (directory / name).read_text(), name)

    def test_delete_of_an_imported_session_asks_the_harness_too(self):
        store_session(self.server, "del-1", self.HISTORY)
        handle = self.imported("del-1", harness="test-acp-full")
        status, body = self.server.post(handle.base + f"/delete?client={handle.client}", {})
        self.assertEqual((status, body["harness_copy"]), (200, "deleted"), body)
        self.assertFalse((self.server.dir / "fake-agent-store" / "del-1.json").exists())

    def test_a_user_message_with_no_text_block_is_dropped(self):
        store_session(self.server, "image-1", [{"sessionUpdate": "user_message_chunk", "messageId": "u1", "content": {"type": "image", "data": "AAAA", "mimeType": "image/png"}},
                                               chunk("agent_message_chunk", "ok", "m1")])
        events = self.imported("image-1").all_events()
        self.assertEqual([e["kind"] for e in events], ["host", "host", "update"])
        self.assertEqual(events[1]["event"]["events"], 1)


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class ImportLimitsTest(unittest.TestCase):
    def test_a_replay_larger_than_the_log_cap_is_trimmed_to_it_and_the_newest_turn_stays(self):
        cap = 40_000
        server = Server(CLASSES, args=ARGS + ("--log-bytes", str(cap)))
        self.addCleanup(server.close)
        history = []
        for index in range(300):
            history += [chunk("user_message_chunk", f"question {index}", f"u{index}"), chunk("agent_message_chunk", f"answer {index} " + "x" * 400, f"m{index}")]
        store_session(server, "big-1", history, memory="mace")
        status, made = server.post("/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "big-1"})
        self.assertEqual(status, 201, made)
        handle = Handle(server, made["id"])
        snapshot = handle.snapshot()
        self.assertGreater(snapshot["tail"], 1, "the oldest turns were dropped")
        size = (server.dir / "acp" / "sessions" / made["id"] / "log.jsonl").stat().st_size
        self.assertLess(size, 2 * cap, "the cap holds for an import larger than it")
        events = handle.transcript(limit=1000)["events"]
        wanted = client_texts(events)
        self.assertEqual(wanted[-1], "question 299", "the newest turn is kept")
        self.assertNotIn("question 0", wanted)
        self.assertTrue(handle.events(0)["gap"], "a reader from the start is told to fetch the transcript")
        handle.attach()
        self.assertIn("mace", texts(turn(handle, {"recall": True})), "and the session still revives")

    def test_too_many_sessions(self):
        server = Server(CLASSES, args=ARGS + ("--max-sessions", "2"))
        self.addCleanup(server.close)
        store_session(server, "cap-1")
        for _ in range(2):
            new_session(server)
        before = sessions_dir(server)
        status, body = server.post("/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "cap-1"})
        self.assertEqual((status, body["code"]), (409, "too_many_sessions"), body)
        self.assertEqual(sessions_dir(server), before)

    def test_an_imported_session_survives_a_restart_and_is_still_imported(self):
        server = Server(CLASSES, args=ARGS)
        self.addCleanup(server.close)
        store_session(server, "keep-1", ImportTest.HISTORY, memory="anise")
        status, made = server.post("/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "keep-1"})
        self.assertEqual(status, 201, made)
        before = Handle(server, made["id"]).all_events()
        server.restart()
        handle = Handle(server, made["id"])
        self.assertEqual(handle.snapshot()["state"], "parked")
        self.assertEqual(handle.all_events()[:len(before)], before, "the log is the same")
        status, body = server.post("/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "keep-1"})
        self.assertEqual((status, body["code"], body["id"]), (409, "already_imported", made["id"]))
        self.assertEqual([e["imported"] for e in harness_sessions(server)[1]["sessions"]], [made["id"]])
        handle.attach()
        self.assertIn("anise", texts(turn(handle, {"recall": True})))


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class ForkFlagOffTest(unittest.TestCase):
    def test_without_the_flag_there_is_no_fork_route_and_nothing_says_fork(self):
        server = Server(CLASSES, args=ARGS)
        self.addCleanup(server.close)
        handle = new_session(server, harness="test-acp-full")
        handle.attach()
        status, body = server.post(handle.base + f"/fork?client={handle.client}", {})
        self.assertEqual((status, body["code"]), (404, "not_found"), body)
        harnesses = server.ok(server.get("/v1/acp/harnesses"))
        self.assertEqual(harnesses["limits"]["unstable"], [], "published even when empty")
        self.assertFalse([h for h in harnesses["harnesses"] if h.get("fork")])


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class ForkTest(unittest.TestCase):
    """docs/ACP.md 6.8 with the capability flag on (`--unstable fork`)."""

    @classmethod
    def setUpClass(cls):
        cls.gate_file = pathlib.Path(lib.tempfile.mkdtemp(prefix="acp-gate-")) / "busy"
        cls.server = Server(CLASSES, args=ARGS + ("--unstable", "fork", "--gate-file", str(cls.gate_file)))

    @classmethod
    def tearDownClass(cls):
        cls.server.close()
        shutil.rmtree(cls.gate_file.parent, ignore_errors=True)

    def setUp(self):
        self.gate_file.unlink(missing_ok=True)

    def session(self, harness="test-acp-full", **body):
        handle = new_session(self.server, harness=harness, **body)
        self.addCleanup(lambda: handle.delete())
        handle.attach()
        return handle

    def fork(self, handle, client=None, **body):
        return self.server.post(handle.base + f"/fork?client={client or handle.client}", body)

    def forked(self, handle, **body):
        status, out = self.fork(handle, **body)
        self.assertEqual(status, 201, out)
        self.addCleanup(lambda: Handle(self.server, out["id"]).delete())
        return Handle(self.server, out["id"]), out

    def test_the_flag_is_published_and_only_adapters_that_advertise_fork_say_so(self):
        harnesses = self.server.ok(self.server.get("/v1/acp/harnesses"))
        self.assertEqual(harnesses["limits"]["unstable"], ["fork"])
        by_name = {h["name"]: h for h in harnesses["harnesses"]}
        self.assertIs(by_name["test-acp-full"].get("fork"), True)
        self.assertNotIn("fork", by_name["test-acp"])

    def test_a_fork_is_a_parked_copy_with_the_sources_transcript_and_the_conversation_memory(self):
        source = self.session(config={"model": "smart"})
        turn(source, {"remember": "saffron", "chunks": ["noted"]})
        turn(source, "to be forked")
        old_head = source.snapshot()["head"]
        status, out = self.fork(source, title="the copy")
        self.assertEqual((status, out["state"], out["forked_from"]), (201, "parked", source.id), out)
        copy = Handle(self.server, out["id"])
        self.addCleanup(lambda: copy.delete())
        snapshot = copy.snapshot()
        self.assertEqual((snapshot["state"], snapshot["title"], snapshot["harness"]), ("parked", "the copy", "test-acp-full"))
        self.assertNotEqual(snapshot["acp"]["session_id"], source.snapshot()["acp"]["session_id"])
        events = copy.all_events()
        self.assertEqual([e["seq"] for e in events], list(range(1, len(events) + 1)), "renumbered from 1, gap free")
        self.assertEqual([e["event"]["type"] for e in events[:2]], ["session_created", "forked"])
        self.assertEqual((events[1]["event"]["from"], events[1]["event"]["at_seq"]), (source.id, old_head), "at_seq is the source's head when it was copied")
        self.assertEqual(len([e for e in events if e["kind"] == "host" and e["event"]["type"] == "session_created"]), 1, "the source's own session_created is not copied")
        wanted = [e for e in source.transcript(limit=1000)["events"] if not (e["kind"] == "host" and e["event"]["type"] == "session_created")][:len(events) - 2]  # the source's adapter was parked after the copy
        self.assertEqual([(e["kind"], e["t"], e["epoch"]) for e in events[2:]], [(e["kind"], e["t"], e["epoch"]) for e in wanted], "everything else, with its own time and epoch")
        self.assertEqual(client_texts(events[2:]), client_texts(wanted))
        for e in events:
            if e["kind"] == "update":
                self.assertEqual(e["msg"]["params"]["update"]["_meta"]["phoneagent/seq"], e["seq"])
                self.assertNotIn("phoneagent/folded", e["msg"]["params"]["update"]["_meta"])
        self.assertIn("noted", "".join(texts(events)))
        directory = self.server.dir / "acp" / "sessions"
        self.assertEqual(list((directory / out["id"] / "work").iterdir()), [], "an empty work directory")
        saved, original = (json.loads((directory / name / "state.json").read_text()) for name in (out["id"], source.id))
        self.assertEqual(saved["desired_config"], original["desired_config"], "the source's remembered settings")
        self.assertEqual(saved["acp"]["session_id"], snapshot["acp"]["session_id"])
        # the copy revives on its own adapter session and keeps the memory; the source goes on as before
        copy.attach()
        again = turn(copy, {"recall": True})
        self.assertEqual([e["event"]["how"] for e in again if e["kind"] == "host" and e["event"]["type"] == "revived"], ["resume"])
        self.assertIn("saffron", texts(again), "the conversation memory came with the fork")
        self.assertEqual(copy.snapshot()["acp"]["session_id"], snapshot["acp"]["session_id"])
        self.assertIn("saffron", texts(turn(source, {"recall": True})), "the source is untouched")

    def spilled(self, handle):
        """The picture blocks of the session's events: the stored ones have an empty `data` and a `pba-media:` uri."""
        return [u["content"] for u in (e["msg"]["params"]["update"] for e in handle.all_events() if e["kind"] == "update")
                if isinstance(u.get("content"), dict) and u["content"].get("type") == "image"]

    def media(self, handle):
        return self.server.dir / "acp" / "sessions" / handle.id / "media"

    def test_a_fork_keeps_its_own_copy_of_the_sources_spilled_pictures(self):
        """Review of #175: the copied events named a blob only the source had, so the fork's picture was gone (and so after the source's delete)."""
        source = self.session()
        turn(source, {"picture": {"edge": 400}})
        [stored] = self.spilled(source)
        name = stored["uri"].removeprefix("pba-media:")
        raw = (self.media(source) / name).read_bytes()
        copy, _ = self.forked(source)
        [picture] = self.spilled(copy)
        self.assertEqual((picture["uri"], picture["data"]), (stored["uri"], ""))
        self.assertEqual(picture["_meta"]["phoneagent/bytes"], len(raw))
        self.assertEqual((self.media(copy) / name).read_bytes(), raw)
        self.assertEqual(source.delete()[0], 200)
        self.assertFalse(self.media(source).exists())
        self.assertEqual((self.media(copy) / name).read_bytes(), raw, "the fork outlives the source's pictures")

    def test_a_fork_whose_source_picture_cannot_be_read_says_the_picture_is_unavailable(self):
        source = self.session()
        turn(source, {"picture": {"edge": 400}})
        [stored] = self.spilled(source)
        name = stored["uri"].removeprefix("pba-media:")
        (self.media(source) / name).write_bytes(b"damaged")  # the content no longer hashes to its name
        copy, _ = self.forked(source)
        [picture] = self.spilled(copy)
        self.assertNotIn("uri", picture)
        self.assertEqual(picture["data"], "")
        self.assertEqual(picture["_meta"]["phoneagent/bytes"], stored["_meta"]["phoneagent/bytes"])
        self.assertFalse((self.media(copy) / name).exists())

    def test_a_picture_that_cannot_be_written_leaves_the_earlier_ones_in_place(self):
        """Review of #175: at the cap the oldest picture was deleted before the new one was written, so a failed write lost both. The server
        may write no file over 500 000 bytes (EFBIG, deletes still work): a 640 KB picture cannot be stored, a 490 KB one can."""
        server = Server(CLASSES, args=ARGS, fsize_limit=500_000)
        self.addCleanup(server.close)
        handle = new_session(server)
        handle.attach()
        turn(handle, "hello")
        media = server.dir / "acp" / "sessions" / handle.id / "media"
        media.mkdir(mode=0o700, exist_ok=True)
        names = [hashlib.sha256(str(n).encode()).hexdigest() for n in range(256)]
        for number, name in enumerate(names):
            (media / name).write_bytes(b"x")
            os.utime(media / name, (1000 + number, 1000 + number))
        turn(handle, {"picture": {"edge": 400}})
        [failed] = self.spilled(handle)
        self.assertEqual((failed["data"], "uri" in failed), ("", False))
        self.assertEqual(sorted(p.name for p in media.iterdir()), sorted(names), "nothing was evicted for a picture that was not stored, and no temporary file stayed")
        turn(handle, {"picture": {"edge": 350}})
        stored = self.spilled(handle)[-1]
        self.assertTrue(stored["uri"].startswith("pba-media:"))
        files = sorted(p.name for p in media.iterdir())
        self.assertEqual(len(files), 256)
        self.assertIn(stored["uri"].removeprefix("pba-media:"), files)
        self.assertNotIn(names[0], files, "once the new picture is in place the oldest goes")

    def full_media(self, server):
        """A session whose media directory holds 256 stored pictures (the cap), in a known order, oldest first: (handle, directory, names)."""
        handle = new_session(server)
        handle.attach()
        turn(handle, "hello")
        media = server.dir / "acp" / "sessions" / handle.id / "media"
        media.mkdir(mode=0o700, exist_ok=True)
        names = [hashlib.sha256(str(n).encode()).hexdigest() for n in range(256)]
        for number, name in enumerate(names):
            (media / name).write_bytes(b"x")
            os.utime(media / name, (1000 + number, 1000 + number))
        return handle, media, names

    def test_a_failed_deletion_still_counts_toward_the_cap_and_the_next_file_is_tried(self):
        """Review of #180: a failed deletion was subtracted as if it had worked, so 257 files could stay behind a stored picture."""
        server = Server(CLASSES, args=ARGS + ("--fail-media-deletes", "1"))
        self.addCleanup(server.close)
        handle, media, names = self.full_media(server)
        turn(handle, {"picture": {"edge": 400}})
        stored = self.spilled(handle)[-1]
        self.assertTrue(stored["uri"].startswith("pba-media:"))
        files = sorted(p.name for p in media.iterdir())
        self.assertEqual(len(files), 256, "not 257")
        self.assertIn(names[0], files, "the one whose deletion failed")
        self.assertNotIn(names[1], files, "the next oldest went instead")
        self.assertIn(stored["uri"].removeprefix("pba-media:"), files)

    def test_when_no_old_deletion_works_the_new_picture_is_not_kept_over_the_cap(self):
        server = Server(CLASSES, args=ARGS + ("--fail-media-deletes", "256"))  # all 256 old files are stuck; taking back the new picture works
        self.addCleanup(server.close)
        handle, media, names = self.full_media(server)
        turn(handle, {"picture": {"edge": 400}})
        [failed] = self.spilled(handle)
        self.assertEqual((failed["data"], "uri" in failed), ("", False))
        self.assertEqual(sorted(p.name for p in media.iterdir()), sorted(names), "every earlier picture is there, nothing over the cap, no temporary file")

    def test_a_picture_left_over_the_cap_by_a_failed_rollback_is_trimmed_when_it_is_stored_again(self):
        """Review of #180: the reused-picture path returned its URI without looking at the caps, so 257 files could stay for good."""
        server = Server(CLASSES, args=ARGS + ("--fail-media-deletes", "257"))  # the 256 old files and then the rollback of the new one all fail
        self.addCleanup(server.close)
        handle, media, names = self.full_media(server)
        turn(handle, {"picture": {"edge": 400}})
        [failed] = self.spilled(handle)
        self.assertNotIn("uri", failed)
        self.assertEqual(len(list(media.iterdir())), 257, "the new picture could not be taken back and stays for now")
        turn(handle, {"picture": {"edge": 400}})  # the same picture again; deletions work now
        again = self.spilled(handle)[-1]
        self.assertTrue(again["uri"].startswith("pba-media:"))
        files = sorted(p.name for p in media.iterdir())
        self.assertEqual(len(files), 256, "the reused picture is returned only after the directory is back under the cap")
        self.assertIn(again["uri"].removeprefix("pba-media:"), files)
        self.assertNotIn(names[0], files)

    def test_a_blob_whose_size_is_not_its_contents_is_written_again_not_reused(self):
        """Review of #180 (check 2): a cut-short or grown blob was reused, counted by the incoming size, and its URI returned."""
        handle = new_session(self.server)
        handle.attach()
        self.addCleanup(handle.delete)
        turn(handle, {"picture": {"edge": 400}})
        [stored] = self.spilled(handle)
        blob = self.media(handle) / stored["uri"].removeprefix("pba-media:")
        raw = blob.read_bytes()
        for damage in (b"cut", raw + b"extra"):
            blob.write_bytes(damage)
            turn(handle, {"picture": {"edge": 400}})  # the same picture again
            self.assertEqual(blob.read_bytes(), raw, "repaired, not reused as it was")
            self.assertTrue(self.spilled(handle)[-1]["uri"].startswith("pba-media:"))

    def test_a_fork_copies_only_a_regular_file_of_the_source_not_a_link_or_a_fifo(self):
        """Review of #180: the copy re-opened the checked path (following links, blocking on a FIFO); it now opens as the fetch route does."""
        for kind in ("fifo", "link"):
            with self.subTest(kind):
                source = self.session()
                turn(source, {"picture": {"edge": 400}})
                [stored] = self.spilled(source)
                name = stored["uri"].removeprefix("pba-media:")
                blob = self.media(source) / name
                raw = blob.read_bytes()
                elsewhere = self.media(source).parent / "elsewhere.png"
                elsewhere.write_bytes(raw)  # the same bytes, so only the kind of entry can refuse it
                blob.unlink()
                if kind == "fifo":
                    os.mkfifo(blob)
                else:
                    os.symlink(elsewhere, blob)
                copy, _ = self.forked(source)  # must come back (a FIFO must not block it)
                [picture] = self.spilled(copy)
                self.assertNotIn("uri", picture)
                self.assertFalse((self.media(copy) / name).exists())

    def test_a_parked_source_forks_too_and_the_title_defaults_to_the_sources(self):
        source = self.session(title="Original")
        turn(source, "hello")
        source.close()
        source.wait_state("parked")
        copy, out = self.forked(source)
        self.assertEqual(copy.snapshot()["title"], "Original")
        self.assertEqual(source.state(), "parked", "the source was not started by the fork")

    def test_the_adapter_that_does_not_fork_the_running_turn_and_another_phone_are_refused(self):
        plain = self.session(harness="test-acp")
        status, body = self.fork(plain)
        self.assertEqual((status, body["code"]), (400, "unsupported"), body)
        busy = self.session()
        directive(busy, {"fault": "hang_cancelable"}, "a-run")
        busy.wait_host("turn_started")
        status, body = self.fork(busy)
        self.assertEqual((status, body["code"]), (409, "turn_active"), body)
        busy.cancel()
        busy.wait_host("turn_ended")
        status, body = self.fork(busy, client=cid("other"))
        self.assertEqual((status, body["code"]), (409, "not_controller"), body)
        status, body = self.fork(busy, title=5)
        self.assertEqual(status, 400, body)
        self.assertEqual(self.server.post("/v1/acp/sessions/0123456789abcdef/fork?client=" + cid(), {})[0], 404)

    def test_a_session_with_no_adapter_session_yet_is_not_ready(self):
        self.gate_file.write_text("busy")
        handle = new_session(self.server, harness="test-acp-full", wait="queued")
        self.addCleanup(lambda: handle.delete())
        handle.attach()
        status, body = self.fork(handle)
        self.assertEqual((status, body["code"]), (409, "not_ready"), body)

    def test_a_failed_fork_is_422_and_creates_nothing(self):
        source = self.session()
        turn(source, "hello")
        source.close()
        source.wait_state("parked")
        (self.server.dir / "fake-agent-store" / (source.snapshot()["acp"]["session_id"] + ".json")).unlink()  # the harness lost it
        before = sessions_dir(self.server)
        status, body = self.fork(source)
        self.assertEqual((status, body["code"]), (422, "fork_failed"), body)
        self.assertIn("not found", body["error"])
        self.assertEqual(sessions_dir(self.server), before)
        self.assertEqual(len(self.server.ok(self.server.get("/v1/acp/sessions"))["sessions"]), len(before))

    def test_a_failed_fork_reason_carries_the_errors_data(self):
        source = self.session()
        turn(source, "hello")
        source.close()
        source.wait_state("parked")
        sid = source.snapshot()["acp"]["session_id"]
        (self.server.dir / "fake-agent-store" / (sid + ".json")).unlink()
        status, body = self.fork(source)
        self.assertEqual((status, body["code"]), (422, "fork_failed"), body)
        self.assertEqual(body["error"], 'session not found: {"sessionId":"%s"}' % sid, "the message, then the error's data as compact JSON")

    def test_a_fork_counts_toward_the_session_cap(self):
        server = Server(CLASSES, args=ARGS + ("--unstable", "fork", "--max-sessions", "2"))
        self.addCleanup(server.close)
        one, two = new_session(server, harness="test-acp-full"), new_session(server, harness="test-acp-full")
        one.attach()
        status, body = server.post(one.base + f"/fork?client={one.client}", {})
        self.assertEqual((status, body["code"]), (409, "too_many_sessions"), body)
        self.assertEqual(len(sessions_dir(server)), 2)


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class ForkConformanceTest(unittest.TestCase):
    """The shared conformance check of the fork (lab/client/acp_conformance.py `fork_copy`, which is skipped unless limits.unstable has fork) against a server
    with the flag on and the short timers of docs/ACP.md 9.5, which the shared run's own server does not have."""

    def test_fork_copy_passes_with_the_flag_on(self):
        sys.path.insert(0, str(lib.REPO / "lab/client"))
        import acp_conformance
        server = Server(CLASSES, args=["--unstable", "fork"])
        self.addCleanup(server.close)
        context = acp_conformance.Context(f"http://127.0.0.1:{server.port}", server.token, restart=server.restart)
        results = acp_conformance.run(context, only=["fork_copy", "fork_flag_off"])
        self.assertEqual({r["check"]: r["result"] for r in results}, {"fork_copy": "PASS", "fork_flag_off": "SKIP"}, results)


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class ReviveWaitTest(unittest.TestCase):
    """docs/ACP.md 9.3: a revival call that does not answer is a failed call. The fake's `hangrevive` variant never answers session/resume or session/load."""

    def test_a_hanging_revival_falls_back_to_new_with_a_reason_inside_the_start_budget(self):
        server = Server(CLASSES, args=ARGS + ("--revive-wait", "1", "--start-timeout", "15"))
        self.addCleanup(server.close)
        self.assertEqual(server.ok(server.get("/v1/acp/harnesses"))["limits"]["revive_wait"], 1)
        handle = new_session(server, harness="test-acp-hangrevive")
        self.addCleanup(lambda: handle.delete())
        handle.attach()
        first = handle.snapshot()["acp"]["session_id"]
        handle.end_turn("before")
        handle.close()
        handle.wait_state("parked")
        started = time.monotonic()
        seq = handle.say("after")
        handle.wait_host("turn_ended", seq, timeout=20)
        took = time.monotonic() - started
        self.assertLess(took, 8, "two bounds of 1 s, not the 15 s start budget")
        resets = hosts(handle, "context_reset")
        self.assertEqual([e["event"]["why"] for e in resets], ["revive_timeout"])
        revived = hosts(handle, "revived")
        self.assertEqual([e["event"]["how"] for e in revived], ["new"])
        self.assertGreaterEqual(revived[0]["event"]["seconds"], 1.5, "the time the user waited covers both calls")
        snapshot = handle.snapshot()
        self.assertEqual((snapshot["state"], snapshot["acp"]["context_reset"]), ("idle", True))
        self.assertNotEqual(snapshot["acp"]["session_id"], first)
        self.assertNotIn("protocol_error", handle.host_types())


OMP_NOTE = "OMP loads a session only under the directory it was recorded with, so it cannot import or branch a session into a new work directory."


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class CanFlagsTest(unittest.TestCase):
    """docs/ACP.md 6.7: adapter.can_import, can_fork, limit_note."""

    @classmethod
    def setUpClass(cls):
        cls.default = Server(CLASSES, args=ARGS + ("--wired", "omp", "--proven", "omp"))  # default table (omp), no fork flag
        cls.forking = Server(CLASSES, args=ARGS + ("--unstable", "fork", "--cwd-bound", "test-acp-load"))

    @classmethod
    def tearDownClass(cls):
        cls.default.close()
        cls.forking.close()

    @staticmethod
    def adapters(server):
        return {h["name"]: h["adapter"] for h in server.ok(server.get("/v1/acp/harnesses"))["harnesses"]}

    def flags(self, adapter):
        return adapter["can_import"], adapter["can_fork"], adapter["limit_note"]

    def test_the_default_table_limits_only_its_own_harnesses_and_omp_is_paused_out_of_the_listing(self):
        by_name = self.adapters(self.default)
        self.assertNotIn("omp", by_name, "OMP is paused (HarnessModules.PAUSED); its row in the table stays for the day it is back")
        self.assertEqual(self.flags(by_name["test-acp-full"]), (True, False, None), "list and load, fork flag off")
        self.assertEqual(self.flags(by_name["test-acp-plain"]), (False, False, None), "no session/list")

    def test_the_flags_are_in_the_full_snapshot_only(self):
        for server, name, expected in ((self.default, "test-acp-full", (True, False, None)), (self.forking, "test-acp-full", (True, True, None)),
                                       (self.default, "test-acp-plain", (False, False, None))):
            handle = new_session(server, harness=name, turn=False)
            self.addCleanup(lambda h=handle: h.delete())
            self.assertEqual(self.flags(handle.snapshot()["adapter"]), expected, name)
            lite = [s for s in server.ok(server.get("/v1/acp/sessions"))["sessions"] if s["id"] == handle.id][0]
            for key in ("can_import", "can_fork", "limit_note"):
                self.assertNotIn(key, lite["adapter"])

    def test_a_harness_on_the_table_cannot_import_or_fork_and_nothing_is_created(self):
        by_name = self.adapters(self.forking)
        self.assertEqual(self.flags(by_name["test-acp-full"]), (True, True, None))
        self.assertEqual(self.flags(by_name["test-acp-load"]), (False, False, OMP_NOTE))
        handle = new_session(self.forking, harness="test-acp-load", turn=False)
        self.addCleanup(lambda: handle.delete())
        self.assertEqual(self.flags(handle.snapshot()["adapter"]), (False, False, OMP_NOTE))
        ids = lambda: sorted(s["id"] for s in self.forking.ok(self.forking.get("/v1/acp/sessions"))["sessions"])
        before = ids()
        status, body = self.forking.post("/v1/acp/sessions/import", {"harness": "test-acp-load", "session_id": "list-0"})
        self.assertEqual((status, body["code"], body["error"]), (400, "unsupported", OMP_NOTE))
        handle.attach()
        status, body = self.forking.post(handle.base + f"/fork?client={handle.client}", {})
        self.assertEqual((status, body["code"], body["error"]), (400, "unsupported", OMP_NOTE))
        self.assertEqual(ids(), before, "nothing was created")


def lib_marked(session_id):
    import subprocess
    out = subprocess.run(["bash", "-c", f"grep -l 'STUB_ACP={session_id}' /proc/[0-9]*/environ 2>/dev/null | wc -l"], capture_output=True, text=True).stdout
    return [] if out.strip() == "0" else [out.strip()]


def parent_of(pid):
    """The parent pid of pid, or None when it is gone (comm may hold spaces and parentheses: parse after its last ')')."""
    try:
        stat = pathlib.Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    return int(stat[stat.rindex(")") + 2:].split()[1])


def descends_from(pid, ancestor):
    while pid and pid != 1:
        if pid == ancestor:
            return True
        pid = parent_of(pid)
    return False


def adapter_processes(marker, under):
    """The fake-agent processes whose environment holds marker and that descend from process id under (not the server's own JVM, which holds the marker too)."""
    found = []
    for entry in pathlib.Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            environ = (entry / "environ").read_bytes().split(b"\0")
        except OSError:
            continue
        if "fake_acp_agent" in cmdline and "AcpServe" not in cmdline and marker.encode() in environ and descends_from(int(entry.name), under):
            found.append(entry.name)
    return found


if __name__ == "__main__":
    unittest.main()
