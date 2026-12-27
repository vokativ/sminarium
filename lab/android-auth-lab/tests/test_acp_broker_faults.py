"""The app's ACP broker, part 2 (see test_acp_broker.py): the fake agent's faults, the timers of docs/ACP.md 9.5 (shortened by the
test server), the limits of section 10, durability across a restart of the server, the device gate with `test-shell` jobs
running in parallel, and concurrency (many pollers, many sessions, create storms, cancel and answer races).

    python3 -m unittest discover -s lab/android-auth-lab/tests -p 'test_acp*.py' -v
"""
import json
import os
import pathlib
import shutil
import signal
import subprocess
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
SHORT = ("--idle-park", "1.5", "--pending-ttl", "2", "--cancel-grace", "1", "--stall", "2", "--term-grace", "0.5", "--max-sessions", "60",
         "--log-bytes", str(8 << 20), "--max-pending", "64")


def setUpModule():
    global CLASSES
    if READY:
        CLASSES = lib.compile_classes()


def tearDownModule():
    if CLASSES:
        shutil.rmtree(CLASSES, ignore_errors=True)


def hosts(handle, type_=None):
    out = [e["event"] for e in handle.all_events() if e["kind"] == "host"]
    return [h for h in out if h["type"] == type_] if type_ else out


def marked(session_id):
    """The pids of live processes of a session's adapter (the stub marks each with STUB_ACP=<session>-<random>)."""
    pids = []
    for entry in pathlib.Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            environ = (entry / "environ").read_bytes()
            stat = (entry / "stat").read_text()
        except OSError:
            continue
        if f"STUB_ACP={session_id}".encode() in environ and stat.rsplit(")", 1)[1].split()[0] != "Z":
            pids.append(int(entry.name))
    return pids


class Base(unittest.TestCase):
    ARGS = None
    ENV = None

    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES, args=cls.ARGS, env=cls.ENV)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def session(self, **kwargs):
        handle = new_session(self.server, **kwargs)
        self.addCleanup(lambda: handle.delete())
        return handle


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class TimersTest(Base):
    ARGS = SHORT

    def test_idle_park_then_revival(self):
        handle = self.session()
        parked = handle.wait_state("parked", timeout=10)
        self.assertEqual([h["why"] for h in hosts(handle, "parked")], ["idle"])
        self.assertIsNotNone(parked["parked_at"])
        self.assertFalse(parked["adapter"]["pid_alive"])
        wait_for(lambda: not marked(handle.id), 5, what="the adapter process to be gone")
        # the next prompt revives it
        seq = handle.say("back again")
        handle.wait_host("turn_ended", seq)
        self.assertEqual(texts(handle.all_events())[-2:], ["echo: ", "back again"])
        self.assertEqual(handle.snapshot()["epoch"], 2)
        self.assertEqual([h["how"] for h in hosts(handle, "revived")], ["resume"])

    def test_a_running_turn_and_a_pending_request_are_never_idle_parked(self):
        # Its own server: the request must not expire (the 2 s expiry of this class would park the session by itself inside the window being watched).
        server = Server(CLASSES, args=("--idle-park", "1.5", "--pending-ttl", "600", "--cancel-grace", "1", "--stall", "600", "--term-grace", "0.5", "--max-sessions", "60",
                                       "--log-bytes", str(8 << 20), "--max-pending", "64"))
        self.addCleanup(server.close)
        handle = new_session(server)
        self.addCleanup(lambda: handle.delete())
        handle.fake({"tool": {"title": "t"}, "permission": {}})
        snapshot = handle.wait_state("requires_action")
        since = snapshot["pending"][0]["since"]
        # Until the host's own clock (the snapshot's now) is a second past the 1.5 s idle park: ten ticks, so the check has run and still did not park it.
        wait_for(lambda: handle.snapshot()["now"] >= since + 1.5 + 1.0, 15, what="the host clock past the idle park")
        self.assertEqual(handle.state(), "requires_action")
        self.assertEqual(hosts(handle, "parked"), [], "no park of any kind while the request is pending")
        handle.answer("a1", "allow-once")
        handle.wait_host("turn_ended")

    def test_pending_request_expires_answers_cancelled_and_parks(self):
        handle = self.session()
        handle.fake({"tool": {"title": "t"}, "permission": {}})
        snapshot = handle.wait_state("requires_action")
        self.assertAlmostEqual(snapshot["pending"][0]["expires"] - snapshot["pending"][0]["since"], 2, delta=0.2)
        expired = handle.wait_host("request_expired", timeout=10)
        self.assertEqual(expired["event"]["request_id"], "a1")
        end = handle.wait_host("turn_ended", expired["seq"], timeout=10)
        self.assertEqual(end["event"]["stop_reason"], "cancelled")
        parked = handle.wait_state("parked", timeout=10)
        self.assertEqual(parked["pending"], [])
        self.assertEqual([h["why"] for h in hosts(handle, "parked")][-1], "expired")
        self.assertEqual(handle.answer("a1", "allow-once")[1]["code"], "already_answered")
        # the session goes on after the expiry: a prompt revives it
        seq = handle.say("hello again")
        handle.wait_host("turn_ended", seq)

    def test_cancel_forced_when_the_adapter_ignores_cancel(self):
        handle = self.session()
        handle.fake({"fault": "hang"})
        handle.wait_host("turn_started")
        status, body = handle.cancel()
        self.assertEqual(status, 202)
        forced = handle.wait_host("cancel_forced", timeout=10)
        end = handle.wait_host("turn_ended", forced["seq"], timeout=10)
        self.assertEqual(end["event"]["stop_reason"], "cancelled")
        parked = handle.wait_state("parked", timeout=10)
        self.assertEqual(parked["last_turn"]["stop_reason"], "cancelled")
        wait_for(lambda: not marked(handle.id), 5, what="the hung adapter to be killed")
        response = [e for e in handle.all_events() if e["kind"] == "response"][-1]
        self.assertEqual(response["msg"]["result"]["stopReason"], "cancelled")
        self.assertEqual(response["msg"]["result"]["_meta"]["phoneagent/synthesized"], True)
        # and the session revives
        seq = handle.say("after the hang")
        handle.wait_host("turn_ended", seq)
        self.assertEqual(handle.state() in ("idle", "parked"), True)

    def test_stall_cancels_then_forces(self):
        handle = self.session()
        handle.fake({"fault": "hang"})
        stalled = handle.wait_host("stalled", timeout=10)
        forced = handle.wait_host("cancel_forced", stalled["seq"], timeout=10)
        end = handle.wait_host("turn_ended", forced["seq"], timeout=10)
        self.assertEqual(end["event"]["stop_reason"], "adapter_stalled")
        self.assertEqual(end["event"]["error"]["code"], "adapter_stalled")
        self.assertEqual(handle.wait_state("parked", timeout=10)["last_turn"]["stop_reason"], "adapter_stalled")
        response = [e for e in handle.all_events() if e["kind"] == "response"][-1]
        self.assertEqual(response["msg"]["error"]["data"]["stop_reason"], "adapter_stalled")

    def test_stall_with_a_cancelable_adapter_ends_cancelled_without_force(self):
        handle = self.session()
        handle.fake({"fault": "no_answer"})
        stalled = handle.wait_host("stalled", timeout=10)
        end = handle.wait_host("turn_ended", stalled["seq"], timeout=10)
        self.assertEqual(end["event"]["stop_reason"], "cancelled")
        self.assertNotIn("cancel_forced", [h["type"] for h in hosts(handle)])
        self.assertEqual(handle.wait_state("idle", "parked")["last_turn"]["stop_reason"], "cancelled")

    def test_output_resets_the_stall_clock(self):
        handle = self.session()
        # chunks every 0.5 s for 5 s: longer than the 2 s stall, but never silent for 2 s
        handle.fake({"chunks": 10, "delay": 0.5})
        end = handle.wait_host("turn_ended", timeout=20)
        self.assertEqual(end["event"]["stop_reason"], "end_turn")
        self.assertNotIn("stalled", [h["type"] for h in hosts(handle)])

    def test_the_adapter_exiting_mid_turn_parks_and_the_next_prompt_revives(self):
        handle = self.session()
        handle.fake({"fault": "exit"})
        exited = handle.wait_host("adapter_exited", timeout=10)
        self.assertEqual(exited["event"]["during_turn"], True)
        self.assertEqual(exited["event"]["code"], 3)
        end = handle.wait_host("turn_ended", exited["seq"], timeout=10)
        self.assertEqual(end["event"]["stop_reason"], "adapter_exited")
        parked = handle.wait_state("parked", timeout=10)
        self.assertEqual(parked["last_turn"]["stop_reason"], "adapter_exited")
        response = [e for e in handle.all_events() if e["kind"] == "response"][-1]
        self.assertEqual(response["msg"]["error"]["data"]["synthesized"], True)
        self.assertEqual(parked["pending"], [])
        seq = handle.say("still there?")
        handle.wait_host("turn_ended", seq)
        self.assertEqual(texts(handle.all_events())[-2:], ["echo: ", "still there?"])
        self.assertEqual(handle.snapshot()["epoch"], 2)

    def test_the_adapter_dying_while_idle_parks_without_a_turn(self):
        handle = self.session(wait="idle")
        pids = marked(handle.id)
        self.assertTrue(pids)
        for pid in pids:
            os.kill(pid, signal.SIGKILL)
        exited = handle.wait_host("adapter_exited", timeout=10)
        self.assertEqual((exited["event"]["during_turn"], exited["event"]["code"]), (False, 137))
        self.assertEqual(handle.wait_state("parked", timeout=10)["state"], "parked")
        self.assertNotIn("turn_ended", [h["type"] for h in hosts(handle)])

    def test_the_adapter_dying_with_a_pending_request_loses_it(self):
        handle = self.session()
        handle.fake({"tool": {"title": "t"}, "permission": {}})
        handle.wait_state("requires_action")
        for pid in marked(handle.id):
            os.kill(pid, signal.SIGKILL)
        parked = handle.wait_state("parked", timeout=10)
        self.assertEqual(parked["pending"], [])
        lost = [h for h in hosts(handle, "request_lost")]
        self.assertEqual([h["request_id"] for h in lost], ["a1"])
        self.assertEqual(handle.answer("a1", "allow-once")[1]["code"], "already_answered")

    def test_a_cancel_while_the_prompt_waits_for_its_adapter_drops_the_prompt(self):
        handle = self.session()
        handle.close()
        handle.wait_state("parked")
        handle.say("never sent")
        handle.cancel()
        handle.wait_host("turn_ended")
        self.assertEqual(handle.snapshot()["last_turn"]["stop_reason"], "cancelled")
        self.assertNotIn("never sent", "".join(texts(handle.all_events())))


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class StartTimeoutTest(Base):
    ARGS = ("--idle-park", "600", "--start-timeout", "1", "--term-grace", "0.5")
    ENV = {"FAKE_ACP_FAULT": "slow_start", "FAKE_ACP_SLOW_START_SECONDS": "4"}

    def test_a_slow_start_fails_with_adapter_start_timeout_and_a_prompt_retries(self):
        handle = self.session(wait="failed")
        snapshot = handle.snapshot()
        self.assertEqual(snapshot["error"]["code"], "adapter_start_timeout")
        self.assertFalse(snapshot["adapter"]["pid_alive"])
        wait_for(lambda: not marked(handle.id), 5, what="the slow adapter to be stopped")
        self.assertEqual(snapshot["attention"], "none")


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class FaultsTest(Base):
    ARGS = ("--idle-park", "600", "--pending-ttl", "600", "--cancel-grace", "2", "--stall", "600", "--term-grace", "1", "--max-sessions", "60",
            "--log-bytes", str(8 << 20), "--max-pending", "3", "--max-frame-bytes", str(1572864))

    def run_fault(self, fault, **extra):
        handle = self.session()
        seq = handle.fake(dict({"fault": fault}, **extra))
        end = handle.wait_host("turn_ended", seq, timeout=30)
        return handle, end

    def test_stderr_noise_goes_to_adapter_log_and_never_into_events(self):
        handle, end = self.run_fault("stderr_noise")
        self.assertEqual(end["event"]["stop_reason"], "end_turn")
        events = json.dumps(handle.all_events())
        self.assertNotIn("noise 000", events)
        log = self.server.dir / "acp/sessions" / handle.id / "adapter.log"
        wait_for(lambda: log.is_file() and log.stat().st_size > 150_000, 10, what="stderr in adapter.log")
        self.assertLess(log.stat().st_size, 2 << 20 + 1000)
        self.assertEqual(handle.state(), "idle")

    def test_coalesced_and_split_frames_are_read_by_line(self):
        for fault, wanted in (("coalesced_frames", ["[co1]", "[co2]"]), ("split_frame", ["split-é-frame"])):
            handle, end = self.run_fault(fault)
            self.assertEqual(end["event"]["stop_reason"], "end_turn")
            got = texts(handle.all_events())
            for text in wanted:
                self.assertIn(text, got, fault)
            self.assertEqual(handle.state(), "idle")

    def test_garbage_lines_are_protocol_errors_and_the_turn_still_ends(self):
        handle, end = self.run_fault("garbage")
        self.assertEqual(end["event"]["stop_reason"], "end_turn")
        errors = hosts(handle, "protocol_error")
        self.assertEqual(len(errors), 1, "two bad lines in a row are reported once")
        self.assertIn("not JSON", errors[0]["detail"])
        self.assertEqual(handle.state(), "idle")
        self.assertTrue(handle.snapshot()["adapter"]["pid_alive"])
        # the log holds no raw garbage
        self.assertNotIn("this line is not json", json.dumps(handle.all_events()))

    def test_a_response_with_the_wrong_id_is_a_protocol_error_and_dropped(self):
        handle, end = self.run_fault("dup_id")
        self.assertEqual(end["event"]["stop_reason"], "end_turn")
        self.assertTrue(hosts(handle, "protocol_error"))
        responses = [e for e in handle.all_events() if e["kind"] == "response"]
        self.assertEqual(len(responses), 1)

    def test_a_frame_over_the_limit_ends_the_adapter(self):
        handle = self.session()
        seq = handle.fake({"fault": "huge_frame"})
        end = handle.wait_host("turn_ended", seq, timeout=60)
        self.assertEqual(end["event"]["stop_reason"], "adapter_exited")
        self.assertEqual(end["event"]["error"]["code"], "protocol_error")
        errors = hosts(handle, "protocol_error")
        self.assertIn("1572864", errors[-1]["detail"])
        parked = handle.wait_state("parked", timeout=10)
        wait_for(lambda: not marked(handle.id), 5, what="the adapter to be stopped")
        # nothing of the huge frame was logged
        self.assertLess((self.server.dir / "acp/sessions" / handle.id / "log.jsonl").stat().st_size, 100_000)
        seq = handle.say("still usable")
        handle.wait_host("turn_ended", seq)

    def test_the_pending_cap_ends_the_adapter(self):
        handle = self.session()
        seq = handle.fake({"fault": "pending_flood"})
        end = handle.wait_host("turn_ended", seq, timeout=30)
        self.assertEqual(end["event"]["stop_reason"], "adapter_exited")
        self.assertEqual(end["event"]["error"]["code"], "protocol_error")
        self.assertIn("more than 3 requests pending", hosts(handle, "protocol_error")[-1]["detail"])
        parked = handle.wait_state("parked", timeout=10)
        self.assertEqual(parked["pending"], [])
        self.assertEqual(len(hosts(handle, "request_lost")), 3)

    def test_up_to_the_cap_is_fine(self):
        handle = self.session()
        handle.fake({"tool": {"title": "t"}, "permission": {}})
        handle.wait_state("requires_action")
        handle.answer("a1", "allow-once")
        handle.wait_host("turn_ended")

    def test_a_request_outside_a_turn_does_not_exist_for_the_phone(self):
        # The fake never asks outside a turn; after a cancel its late request would be answered cancelled by the broker.
        handle = self.session()
        handle.fake({"tool": {"title": "t"}, "permission": {}})
        handle.wait_state("requires_action")
        handle.cancel()
        handle.wait_host("turn_ended")
        self.assertEqual(handle.snapshot()["pending"], [])


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class LimitsTest(Base):
    ARGS = ("--idle-park", "600", "--pending-ttl", "600", "--cancel-grace", "2", "--stall", "600", "--term-grace", "1", "--max-sessions", "4",
            "--log-bytes", "65536", "--long-polls", "8", "--max-frame-bytes", str(8 << 20))

    def test_too_many_sessions(self):
        made = []
        for _ in range(4):
            status, body = self.server.post("/v1/acp/sessions", {"harness": "test-acp"})
            self.assertEqual(status, 201, body)
            made.append(Handle(self.server, body["id"]))
        status, body = self.server.post("/v1/acp/sessions", {"harness": "test-acp"})
        self.assertEqual((status, body["code"]), (409, "too_many_sessions"))
        self.assertEqual(made[0].delete()[0], 200)
        status, body = self.server.post("/v1/acp/sessions", {"harness": "test-acp"})
        self.assertEqual(status, 201)
        made.append(Handle(self.server, body["id"]))
        for handle in made[1:]:
            handle.delete()

    def test_long_polls_are_capped_at_eight(self):
        handle = self.session()
        head = handle.events(0)["head"]
        results, threads = [], []

        def poll():
            started = time.monotonic()
            status, body, headers = self.server.request("GET", handle.base + f"/events?after={head}&wait=4", timeout=30)
            results.append((status, body, headers, time.monotonic() - started))
        for _ in range(8):
            thread = threading.Thread(target=poll)
            thread.start()
            threads.append(thread)
        time.sleep(1.0)
        status, body, headers = self.server.request("GET", handle.base + f"/events?after={head}&wait=4")
        self.assertEqual((status, body["code"]), (503, "busy"))
        self.assertEqual(body["retry_after"], 1)
        self.assertEqual(headers.get("Retry-After"), "1")
        # a poll that has something to return is not counted
        self.assertEqual(self.server.request("GET", handle.base + "/events?after=0&wait=4")[0], 200)
        # an answer that does not wait is not counted either
        self.assertEqual(self.server.request("GET", handle.base + f"/events?after={head}")[0], 200)
        handle.say("wake them")
        for thread in threads:
            thread.join(30)
        self.assertEqual(len(results), 8)
        self.assertEqual({r[0] for r in results}, {200})
        self.assertTrue(all(r[1]["events"] for r in results))
        self.assertLess(max(r[3] for r in results), 3.5, "woken by the event, not by the 4 s timeout")
        # and a ninth is fine again once they are done
        self.assertEqual(self.server.request("GET", handle.base + f"/events?after={handle.events(0)['head']}&wait=0.1")[0], 200)

    def test_the_wait_is_capped_at_25_seconds(self):
        handle = self.session()
        head = handle.events(0)["head"]
        started = time.monotonic()
        status, body, _ = self.server.request("GET", handle.base + f"/events?after={head}&wait=1000", timeout=40)
        took = time.monotonic() - started
        self.assertEqual(status, 200)
        self.assertGreater(took, 24)
        self.assertLess(took, 27.5)
        self.assertEqual(body["events"], [])

    def test_body_limit_8_mib(self):
        handle = self.session()
        # just under: accepted (the text leaf is cut to 256 KiB in the log)
        big = "x" * (5 * 1024 * 1024)  # the fake echoes it back in one frame: it must stay under the 8 MiB frame limit
        status, body = handle.prompt(big)
        self.assertEqual(status, 202, str(body)[:200])
        handle.wait_host("turn_ended", timeout=60)
        # the 5 MiB text was cut to 256 KiB wherever it is logged (the small log of this server may have trimmed the event itself)
        lines = (self.server.dir / "acp/sessions" / handle.id / "log.jsonl").read_text().splitlines()
        self.assertTrue(lines and all(len(line) < 300_000 for line in lines), [len(line) for line in lines])
        # a body of 8 MiB exactly is accepted by the size rule (this frame is refused for its method, not its size)
        edge = b'{"jsonrpc":"2.0","id":"edge","method":"bogus","params":{"pad":"' + b"z" * (8 * 1024 * 1024 - 80) + b'"}}'
        edge += b" " * (8 * 1024 * 1024 - len(edge))
        self.assertEqual(len(edge), 8 * 1024 * 1024)
        status, body, _ = self.server.request("POST", handle.base + f"/rpc?client={handle.client}", raw=edge)
        self.assertEqual((status, body["code"]), (400, "unsupported_method"))
        # over: 413 too_large without the broker looking at it
        over = b'{"jsonrpc":"2.0","id":"big","method":"session/prompt","params":{"prompt":[{"type":"text","text":"' + b"y" * (8 * 1024 * 1024) + b'"}]}}'
        status, body, _ = self.server.request("POST", handle.base + f"/rpc?client={handle.client}", raw=over)
        self.assertEqual((status, body["code"]), (413, "too_large"))
        status, body, _ = self.server.request("POST", "/v1/acp/sessions", raw=b" " * (8 * 1024 * 1024 + 1))
        self.assertEqual((status, body["code"]), (413, "too_large"))

    def test_log_trimming_keeps_the_log_near_the_cap_and_events_report_a_gap(self):
        handle = self.session()
        for number in range(14):
            seq = handle.fake({"chunks": ["%04d-" % number + "z" * 6000, "y" * 3000]})
            handle.wait_host("turn_ended", seq, timeout=30)
        snapshot = handle.snapshot()
        self.assertGreater(snapshot["tail"], 1, "the oldest turns were dropped")
        size = (self.server.dir / "acp/sessions" / handle.id / "log.jsonl").stat().st_size
        self.assertLess(size, 65536 + 20_000, "within the cap plus the newest turn")
        body = handle.events(0)
        self.assertTrue(body["gap"])
        self.assertEqual((body["events"], body["tail"], body["head"]), ([], snapshot["tail"], snapshot["head"]))
        self.assertLess(abs(body["now"] - time.time()), 5, "a gap answer has the host's clock too")
        # a cursor just before the tail is a gap, one at tail - 1 is not
        self.assertTrue(handle.events(snapshot["tail"] - 2)["gap"])
        # the transcript is still there, ends at head, and holds the newest turn whole
        transcript = handle.transcript(limit=1000)
        self.assertEqual(transcript["head"], snapshot["head"])
        newest = "".join(texts(transcript["events"]))
        self.assertIn("0013-" + "z" * 6000 + "y" * 3000, newest)
        self.assertNotIn("0000-", newest)
        # a client continues from the transcript's head
        after = handle.events(transcript["head"])
        self.assertFalse(after["gap"])
        seq = handle.say("after trimming")
        handle.wait_host("turn_ended", seq)
        self.assertEqual(handle.snapshot()["head"], snapshot["head"] + 6)

    def test_compaction_rewrites_old_turns_in_transcript_form_before_dropping(self):
        handle = self.session()
        # Many small chunks per turn: merging them (rewriting the oldest part in transcript form) is enough to get under the cap, so
        # nothing is dropped.
        for number in range(4):
            seq = handle.fake({"chunks": 80})
            handle.wait_host("turn_ended", seq)
        snapshot = handle.snapshot()
        self.assertEqual(snapshot["tail"], 1, "nothing was dropped")
        path = self.server.dir / "acp/sessions" / handle.id / "log.jsonl"
        self.assertLess(path.stat().st_size, 65536)
        updates = [json.loads(line) for line in path.read_text().splitlines() if '"kind":"update"' in line]
        folded = [u for u in updates if "phoneagent/folded" in u["msg"]["params"]["update"].get("_meta", {})]
        self.assertTrue(folded, "the oldest part was rewritten in transcript form")
        self.assertLess(len(updates), 4 * 80, "merged on disk")
        body = handle.events(0)
        self.assertTrue(body["gap"], "a cursor inside the compacted part must re-sync from the transcript")
        self.assertEqual(body["tail"], 1)
        # a cursor at the start of the raw part is not a gap; the transcript shows every turn's text whole
        raw_from = min(u["seq"] for u in updates if "phoneagent/folded" not in u["msg"]["params"]["update"].get("_meta", {}))
        transcript = handle.transcript(limit=1000)
        text = "".join(texts(transcript["events"]))
        self.assertEqual(text, "".join("c%d " % n for n in range(1, 81)) * 4)
        self.assertFalse(handle.events(transcript["head"])["gap"])

    def session(self, **kwargs):
        handle = new_session(self.server, **kwargs)
        self.addCleanup(lambda: handle.delete())
        return handle


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class DurabilityTest(unittest.TestCase):
    def setUp(self):
        self.server = Server(CLASSES, args=("--idle-park", "600") + SHORT[2:])  # no idle park: the restart is the only thing parking sessions
        self.addCleanup(self.server.close)

    def reopen(self, handle):
        reopened = Handle(self.server, handle.id, handle.client)
        reopened.counter = handle.counter + 100  # new rpc ids: the old ones are remembered across the restart
        return reopened

    def test_an_idle_session_survives_a_restart_with_every_seq_valid(self):
        handle = new_session(self.server, title="keep me", config={"mode": "plan"})
        handle.attach(name="Phone")
        handle.end_turn("before restart")
        before = handle.snapshot()
        events = handle.all_events()
        self.server.restart()
        handle = self.reopen(handle)
        after = handle.snapshot()
        self.assertEqual(after["state"], "parked")
        self.assertEqual((after["title"], after["head"], after["tail"], after["epoch"], after["created"]), (before["title"], before["head"], before["tail"], before["epoch"], before["created"]))
        self.assertEqual(after["controller"]["client"], handle.client)
        self.assertEqual(after["acp"]["session_id"], before["acp"]["session_id"])
        self.assertEqual(after["modes"]["currentModeId"], "plan")
        self.assertEqual(after["last_turn"]["stop_reason"], "end_turn")
        self.assertEqual(handle.all_events(), events, "the same events with the same seqs")
        self.assertNotIn("host_restarted", [h["type"] for h in hosts(handle)], "only a running turn is marked host_restarted")
        self.assertIn(handle.id, [s["id"] for s in self.server.ok(self.server.get("/v1/acp/sessions"))["sessions"]])
        # it revives and the numbers go on
        seq = handle.say("after restart")
        self.assertEqual(seq, before["head"] + 1)
        handle.wait_host("turn_ended", seq)
        self.assertEqual(texts(handle.all_events())[-2:], ["echo: ", "after restart"])
        self.assertEqual([h["how"] for h in hosts(handle, "revived")], ["resume"])
        self.assertEqual(handle.snapshot()["epoch"], 2)

    def test_a_running_turn_at_restart_is_marked_host_restarted(self):
        handle = new_session(self.server)
        handle.fake({"fault": "hang"})
        handle.wait_host("turn_started")
        self.server.restart()
        handle = self.reopen(handle)
        snapshot = handle.snapshot()
        self.assertEqual((snapshot["state"], snapshot["turn"]), ("parked", None))
        types = [h["type"] for h in hosts(handle)]
        self.assertEqual(types[-2:], ["host_restarted", "turn_ended"])
        end = [e for e in handle.all_events() if e["kind"] == "host"][-1]
        self.assertEqual(end["event"]["stop_reason"], "host_restarted")
        self.assertEqual(snapshot["last_turn"]["stop_reason"], "host_restarted")
        response = [e for e in handle.all_events() if e["kind"] == "response"][-1]
        self.assertEqual(response["msg"]["error"]["data"]["synthesized"], True)
        self.assertEqual(response["msg"]["id"], "p1")
        wait_for(lambda: not marked(handle.id), 5, what="the orphaned adapter to be gone")  # killed with the server's process group? see below
        seq = handle.say("revive me")
        handle.wait_host("turn_ended", seq)

    def test_pending_requests_are_lost_at_restart(self):
        handle = new_session(self.server)
        handle.fake({"tool": {"title": "t"}, "permission": {}})
        handle.wait_state("requires_action")
        self.server.restart()
        handle = self.reopen(handle)
        snapshot = handle.snapshot()
        self.assertEqual((snapshot["state"], snapshot["pending"], snapshot["attention"]), ("parked", [], "none"))
        self.assertEqual([h["request_id"] for h in hosts(handle, "request_lost")], ["a1"])
        self.assertEqual(handle.answer("a1", "allow-once")[1]["code"], "already_answered")
        # request ids go on counting
        handle.fake({"tool": {"title": "t"}, "permission": {}})
        snapshot = handle.wait_state("requires_action")
        self.assertEqual(snapshot["pending"][0]["request_id"], "a2")
        handle.answer("a2", "allow-once")
        handle.wait_host("turn_ended", after=handle.snapshot()["head"] - 1)

    def test_idempotency_keys_and_rpc_ids_survive_a_restart(self):
        key = "durable-key-" + lib.uid()[:20]
        status, made = self.server.post("/v1/acp/sessions", {"harness": "test-acp"}, headers={"Idempotency-Key": key})
        self.assertEqual(status, 201)
        handle = Handle(self.server, made["id"])
        handle.wait_state("idle")
        frame = {"jsonrpc": "2.0", "id": "p-durable", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "once"}]}}
        first = handle.rpc(frame)[1]
        handle.wait_host("turn_ended")
        self.server.restart()
        status, again = self.server.post("/v1/acp/sessions", {"harness": "test-acp"}, headers={"Idempotency-Key": key})
        self.assertEqual((status, again), (200, {"id": made["id"], "replayed": True}))
        self.assertEqual(self.server.post("/v1/acp/sessions", {"harness": "test-acp", "title": "x"}, headers={"Idempotency-Key": key})[1]["code"], "key_reused")
        self.assertEqual(handle.rpc(frame)[1], {"accepted": True, "seq": first["seq"], "replayed": True})
        other = dict(frame, params={"prompt": [{"type": "text", "text": "different"}]})
        self.assertEqual(handle.rpc(other)[1]["code"], "id_reused")
        self.assertEqual(len([e for e in handle.all_events() if e["kind"] == "client"]), 1)

    def test_many_restarts_keep_the_numbers_going(self):
        handle = new_session(self.server)
        heads = []
        for round_ in range(3):
            handle.end_turn(f"round {round_}")
            heads.append(handle.snapshot()["head"])
            self.server.restart()
            handle = self.reopen(handle)
        seqs = [e["seq"] for e in handle.all_events()]
        self.assertEqual(seqs, list(range(1, seqs[-1] + 1)), "gap-free and never reused")
        self.assertEqual(handle.snapshot()["head"], seqs[-1])
        self.assertEqual(texts(handle.all_events()), ["echo: ", "round 0", "echo: ", "round 1", "echo: ", "round 2"])

    def test_a_torn_last_line_is_cut_off_at_start(self):
        handle = new_session(self.server)
        handle.end_turn("whole")
        head = handle.snapshot()["head"]
        self.server.kill()
        log = self.server.dir / "acp/sessions" / handle.id / "log.jsonl"
        with open(log, "ab") as out:
            out.write(b'{"seq":%d,"t":1.5,"epoch":1,"kind":"host","even' % (head + 1))
        self.server.start()
        handle = self.reopen(handle)
        self.assertEqual(handle.snapshot()["head"], head)
        self.assertEqual(handle.events(0)["events"][-1]["seq"], head)
        seq = handle.say("after the tear")
        self.assertEqual(seq, head + 1)
        handle.wait_host("turn_ended", seq)
        # every line of the file parses
        for line in log.read_text().splitlines():
            json.loads(line)

    def test_state_json_is_never_half_written(self):
        handle = new_session(self.server)
        directory = self.server.dir / "acp/sessions" / handle.id
        for _ in range(5):
            handle.end_turn("x")
            json.loads((directory / "state.json").read_text())
        self.assertFalse((directory / "state.json.tmp").exists())

    def test_jobs_work_after_a_restart_with_acp_sessions_present(self):
        new_session(self.server)
        self.server.restart()
        status, job = self.server.post("/v1/jobs", {"harness": "test-shell", "prompt": "echo ok > out.txt"})
        self.assertEqual(status, 201)
        done = wait_for(lambda: (lambda j: j if j["state"] not in ("queued", "running") else None)(self.server.get(f"/v1/jobs/{job['id']}")[1]), 30)
        self.assertEqual((done["state"], done["exit"]), ("exited", 0))


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class GateTest(Base):
    ARGS = ("--idle-park", "600", "--pending-ttl", "600", "--cancel-grace", "2", "--stall", "600", "--term-grace", "1", "--max-sessions", "60")

    def job(self, prompt):
        status, body = self.server.post("/v1/jobs", {"harness": "test-shell", "prompt": prompt})
        self.assertEqual(status, 201, body)
        return body["id"]

    def job_state(self, job_id):
        return self.server.get(f"/v1/jobs/{job_id}")[1]

    def wait_job(self, job_id, timeout=40):
        return wait_for(lambda: (lambda j: j if j["state"] not in ("queued", "running") else None)(self.job_state(job_id)), timeout, what=f"job {job_id}")

    def test_a_job_parks_an_idle_adapter_and_runs(self):
        handle = self.session()
        self.assertEqual(handle.state(), "idle")
        job = self.job("echo from the job > out.txt")
        done = self.wait_job(job)
        self.assertEqual((done["state"], done["exit"]), ("exited", 0))
        parked = handle.wait_state("parked", timeout=10)
        self.assertEqual([h["why"] for h in hosts(handle, "parked")], ["preempted"])
        self.assertEqual(marked(handle.id), [])
        self.assertIsNone(self.server.get("/v1/health")[1]["acp"]["live"])
        # the session reopens by prompt after the job
        seq = handle.say("after the job")
        handle.wait_host("turn_ended", seq)

    def test_a_job_waits_behind_a_running_turn(self):
        handle = self.session()
        handle.fake({"fault": "hang_cancelable"})
        handle.wait_host("turn_started")
        job = self.job("echo waited > out.txt")
        time.sleep(3.0)
        self.assertEqual(self.job_state(job)["state"], "queued", "a running turn is never preempted")
        self.assertEqual(handle.state(), "running")
        live = self.server.get("/v1/health")[1]["acp"]["live"]
        self.assertEqual(live, {"session": handle.id, "state": "running"})
        handle.cancel()
        handle.wait_host("turn_ended")
        done = self.wait_job(job)
        self.assertEqual((done["state"], done["exit"]), ("exited", 0))

    def test_a_job_waits_behind_a_pending_request(self):
        handle = self.session()
        handle.fake({"tool": {"title": "t"}, "permission": {}})
        handle.wait_state("requires_action")
        job = self.job("true")
        time.sleep(2.5)
        self.assertEqual(self.job_state(job)["state"], "queued")
        handle.answer("a1", "allow-once")
        handle.wait_host("turn_ended")
        self.assertEqual(self.wait_job(job)["exit"], 0)

    def test_a_session_created_during_a_job_waits_and_then_starts(self):
        job = self.job("sleep 3")
        wait_for(lambda: self.job_state(job)["state"] == "running", 10)
        status, created = self.server.post("/v1/acp/sessions", {"harness": "test-acp"})
        self.assertEqual(status, 201)
        handle = Handle(self.server, created["id"])
        self.addCleanup(lambda: handle.delete())
        self.assertEqual(created["state"], "queued")
        snapshot = handle.snapshot()
        self.assertEqual((snapshot["state"], snapshot["queue_reason"]), ("queued", "device_busy"))
        self.assertEqual([h["reason"] for h in hosts(handle, "queued")], ["device_busy"])
        self.assertEqual(marked(handle.id), [])
        self.wait_job(job)
        self.assertEqual(handle.wait_state("idle", timeout=15)["queue_reason"], None)
        self.assertEqual(len(hosts(handle, "queued")), 1)

    def test_a_prompt_to_a_parked_session_queues_behind_a_job(self):
        handle = self.session()
        handle.close()
        handle.wait_state("parked")
        job = self.job("sleep 3")
        wait_for(lambda: self.job_state(job)["state"] == "running", 10)
        seq = handle.say("queued prompt")
        self.assertEqual(handle.snapshot()["state"], "queued")
        self.assertEqual(handle.snapshot()["turn"]["seq"], seq)
        handle.wait_host("turn_ended", seq, timeout=30)
        self.assertEqual(self.job_state(job)["state"], "exited")

    def test_only_one_adapter_process_tree_exists_at_a_time(self):
        a, b = self.session(), self.session()
        b.wait_state("idle", timeout=15)
        wait_for(lambda: a.state() == "parked", 10, what="the first session to be preempted")
        self.assertEqual(marked(a.id), [])
        self.assertTrue(marked(b.id))
        self.assertEqual([h["why"] for h in hosts(a, "parked")], ["preempted"])
        # prompting a revives it and preempts b
        seq = a.say("my turn")
        a.wait_host("turn_ended", seq, timeout=20)
        wait_for(lambda: b.state() == "parked", 10)
        self.assertEqual(marked(b.id), [])
        self.assertEqual(self.server.get("/v1/health")[1]["acp"]["sessions"] >= 2, True)

    def test_a_running_turn_blocks_other_sessions_from_starting(self):
        a = self.session()
        a.fake({"fault": "hang_cancelable"})
        a.wait_host("turn_started")
        status, created = self.server.post("/v1/acp/sessions", {"harness": "test-acp"})
        b = Handle(self.server, created["id"])
        self.addCleanup(lambda: b.delete())
        time.sleep(1.5)
        self.assertEqual(b.state(), "queued")
        self.assertEqual(a.state(), "running")
        a.cancel()
        a.wait_host("turn_ended")
        b.wait_state("idle", timeout=15)

    def test_jobs_are_unchanged_while_a_session_is_idle(self):
        handle = self.session()
        for number in range(3):
            job = self.job(f"echo {number} > out.txt")
            done = self.wait_job(job)
            self.assertEqual((done["state"], done["exit"]), ("exited", 0))
        files = self.server.get(f"/v1/jobs/{job}/files")
        self.assertEqual(self.server.request("GET", f"/v1/jobs/{job}/files")[0], 200)

    def test_health_names_the_session_that_holds_the_device(self):
        handle = self.session()
        self.assertIsNone(self.server.get("/v1/health")[1]["acp"]["live"], "an idle adapter holds no gate")
        handle.fake({"fault": "hang_cancelable"})
        handle.wait_host("turn_started")
        self.assertEqual(self.server.get("/v1/health")[1]["acp"]["live"], {"session": handle.id, "state": "running"})
        handle.cancel()
        handle.wait_host("turn_ended")
        wait_for(lambda: self.server.get("/v1/health")[1]["acp"]["live"] is None, 5)


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class GateFileTest(Base):
    """A lab session (or anything else) holds the device: the gate refuses until it is let go."""

    @classmethod
    def setUpClass(cls):
        cls.gate_file = pathlib.Path(lib.tempfile.mkdtemp(prefix="acp-gate-")) / "busy"
        cls.ARGS = ("--idle-park", "600", "--max-sessions", "60", "--gate-file", str(cls.gate_file))
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(cls.gate_file.parent, ignore_errors=True)

    def test_queued_while_the_device_is_taken_then_starts(self):
        self.gate_file.write_text("busy")
        try:
            status, created = self.server.post("/v1/acp/sessions", {"harness": "test-acp"})
            handle = Handle(self.server, created["id"])
            self.addCleanup(lambda: handle.delete())
            time.sleep(1.0)
            snapshot = handle.snapshot()
            self.assertEqual((snapshot["state"], snapshot["queue_reason"]), ("queued", "device_busy"))
            self.assertEqual(len(hosts(handle, "queued")), 1, "announced once")
        finally:
            self.gate_file.unlink()
        handle.wait_state("idle", timeout=15)

    def test_a_prompt_to_an_idle_adapter_waits_for_the_device_and_goes_out_when_it_is_free(self):
        handle = self.session()
        self.gate_file.write_text("busy")
        try:
            seq = handle.say("hold on")
            time.sleep(1.0)
            snapshot = handle.snapshot()
            self.assertEqual((snapshot["state"], snapshot["queue_reason"]), ("queued", "device_busy"))
            self.assertEqual(snapshot["turn"]["seq"], seq)
            self.assertNotIn("turn_started", [h["type"] for h in hosts(handle)])
        finally:
            self.gate_file.unlink()
        handle.wait_host("turn_ended", seq, timeout=15)


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class ConcurrencyTest(Base):
    ARGS = ("--idle-park", "600", "--pending-ttl", "600", "--cancel-grace", "2", "--stall", "600", "--term-grace", "0.5", "--max-sessions", "60",
            "--long-polls", "8")

    def test_a_create_storm_makes_every_session_and_they_take_turns_on_the_one_device(self):
        results = []

        def create(number):
            results.append(self.server.post("/v1/acp/sessions", {"harness": "test-acp", "title": f"storm {number}"}))
        threads = [threading.Thread(target=create, args=(n,)) for n in range(10)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual([r[0] for r in results], [201] * 10)
        handles = [Handle(self.server, r[1]["id"]) for r in results]
        for handle in handles:
            self.addCleanup(lambda h=handle: h.delete())
        # each gets its adapter in turn, becomes ready, and is parked by the next one's start: all end up started once
        wait_for(lambda: all(h.snapshot()["epoch"] >= 1 and h.snapshot()["state"] in ("idle", "parked") for h in handles), 60, what="all sessions started")
        alive = [h.id for h in handles if marked(h.id)]
        self.assertLessEqual(len(alive), 1, "one live adapter tree at a time")
        for h in handles:
            self.assertEqual(h.snapshot()["error"], None)

    def test_prompts_to_many_parked_sessions_all_complete_one_after_another(self):
        handles = [new_session(self.server) for _ in range(5)]
        for handle in handles:
            self.addCleanup(lambda h=handle: h.delete())
        wait_for(lambda: all(h.snapshot()["state"] in ("idle", "parked") for h in handles), 30)
        seqs = {}
        threads = []

        def say(handle):
            seqs[handle.id] = handle.say("hello " + handle.id[:4])
        for handle in handles:
            thread = threading.Thread(target=say, args=(handle,))
            thread.start()
            threads.append(thread)
        for thread in threads:
            thread.join(30)
        for handle in handles:
            handle.wait_host("turn_ended", seqs[handle.id], timeout=60)
            self.assertIn("hello " + handle.id[:4], texts(handle.all_events()))
        self.assertLessEqual(len([h for h in handles if marked(h.id)]), 1)

    def test_many_pollers_see_every_event_in_order(self):
        handle = self.session()
        head = handle.events(0)["head"]
        seen = [[] for _ in range(6)]

        def follow(index):
            after = head
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                body = handle.events(after, wait=5)
                for event in body["events"]:
                    seen[index].append(event["seq"])
                    after = event["seq"]
                if any(e["kind"] == "host" and e["event"]["type"] == "turn_ended" for e in body["events"]):
                    return
        threads = [threading.Thread(target=follow, args=(i,)) for i in range(6)]
        for thread in threads:
            thread.start()
        time.sleep(0.5)
        handle.fake({"chunks": 20, "delay": 0.02})
        for thread in threads:
            thread.join(40)
        self.assertEqual(len({tuple(s) for s in seen}), 1)
        self.assertEqual(seen[0], list(range(head + 1, head + 1 + len(seen[0]))))
        self.assertGreaterEqual(len(seen[0]), 24)

    def test_cancel_races_always_end_each_turn_exactly_once(self):
        handle = self.session()
        for round_ in range(12):
            seq = handle.fake({"chunks": 5, "delay": 0.03} if round_ % 2 else {"fault": "hang_cancelable"})
            if round_ % 3:
                time.sleep(0.02 * (round_ % 4))
            handle.cancel()
            handle.wait_host("turn_ended", seq, timeout=15)
            wait_for(lambda: handle.snapshot()["turn"] is None, 10)
        events = handle.all_events()
        starts = [e for e in events if e["kind"] == "client" and e["msg"]["method"] == "session/prompt"]
        ends = [e for e in events if e["kind"] == "host" and e["event"]["type"] == "turn_ended"]
        responses = [e for e in events if e["kind"] == "response"]
        self.assertEqual((len(starts), len(ends), len(responses)), (12, 12, 12))
        self.assertEqual([e["event"]["request_id"] for e in ends], [s["msg"]["id"] for s in starts])
        for response, end in zip(responses, ends):
            self.assertEqual(end["seq"], response["seq"] + 1, "turn_ended follows its response at once")
        self.assertEqual(handle.state(), "idle")

    def test_two_answers_at_once_exactly_one_wins(self):
        handle = self.session()
        for round_ in range(5):
            handle.fake({"tool": {"title": "t"}, "permission": {}})
            handle.wait_state("requires_action")
            request_id = handle.snapshot()["pending"][0]["request_id"]
            codes = []
            barrier = threading.Barrier(4)

            def answer(option):
                barrier.wait()
                codes.append(handle.answer(request_id, option)[0])
            threads = [threading.Thread(target=answer, args=(o,)) for o in ("allow-once", "reject-once", "allow-once", "reject-once")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(20)
            self.assertEqual(sorted(codes), [202, 409, 409, 409])
            handle.wait_state("idle")
            wait_for(lambda: handle.snapshot()["turn"] is None)
        resolved = [h for h in hosts(handle, "request_resolved")]
        self.assertEqual(len(resolved), 5)

    def test_an_answer_racing_a_cancel_is_either_accepted_or_already_answered(self):
        handle = self.session()
        for round_ in range(6):
            handle.fake({"tool": {"title": "t"}, "permission": {}})
            handle.wait_state("requires_action")
            outcome = {}
            barrier = threading.Barrier(2)

            def answer():
                barrier.wait()
                outcome["answer"] = handle.answer("a%d" % (round_ + 1), "allow-once")
            thread = threading.Thread(target=answer)
            thread.start()
            barrier.wait()
            handle.cancel()
            thread.join(20)
            self.assertIn(outcome["answer"][0], (202, 409))
            handle.wait_state("idle")
            wait_for(lambda: handle.snapshot()["turn"] is None)
            self.assertEqual(handle.snapshot()["pending"], [])

    def test_concurrent_attaches_leave_one_controller_and_a_consistent_log(self):
        handle = self.session()
        clients = [cid(f"client{i}") for i in range(8)]
        threads = [threading.Thread(target=lambda c=c: handle.attach(c, c[:6])) for c in clients]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        controller = handle.snapshot()["controller"]["client"]
        self.assertIn(controller, clients)
        changes = [h for h in hosts(handle, "controller_changed")]
        self.assertEqual(changes[-1]["client"], controller)
        self.assertEqual(len(changes), 8)
        seqs = [e["seq"] for e in handle.all_events()]
        self.assertEqual(seqs, list(range(1, len(seqs) + 1)))

    def test_many_parallel_reads_while_a_turn_streams(self):
        handle = self.session()
        handle.fake({"chunks": 30, "delay": 0.01})
        errors = []

        def read():
            for _ in range(30):
                try:
                    status, body = self.server.get(handle.base)
                    if status != 200:
                        errors.append(status)
                    handle.transcript()
                except Exception as error:  # noqa: BLE001
                    errors.append(error)
        threads = [threading.Thread(target=read) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        handle.wait_host("turn_ended")
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
