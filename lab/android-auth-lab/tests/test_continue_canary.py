"""continue_canary.py (the tablet run of "Continue in Claude", docs/ACP.md 6.10), against a made-up host client: it passes only when everything it
claims is proven, and it fails or says "not complete" when a required behaviour is not.

    python3 -m unittest lab/android-auth-lab/tests/test_continue_canary.py -v
"""
import io
import json
import pathlib
import shutil
import signal
import sys
import tempfile
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent / "client"))
sys.path.insert(0, str(HERE.parent.parent / "client" / "tests"))
import continue_canary as canary  # noqa: E402
from acp_stub import Stub  # noqa: E402
from acpclient import AcpApiError  # noqa: E402


class MadeUpHost:
    """The few calls the canary makes, answered from a table."""

    def __init__(self, remote="connected", reply=None, leak=False, off_epoch=1, snapshot_epoch=1, split=False):
        self.remote_state = remote
        self.reply = reply or {"result": {"stopReason": "end_turn"}}
        self.leak = leak
        self.split = split
        self.off_epoch = off_epoch  # the adapter (epoch) that says it is off; the connect was on epoch 1
        self.snapshot_epoch = snapshot_epoch  # the adapter the task is on now
        self.events_list = []
        if remote == "connected":
            self.events_list.append({"seq": 1, "epoch": 1, "kind": "host", "event": {"type": "remote_control", "state": "connected"}})
        self.deleted = False

    def harnesses(self):
        return {"harnesses": [{"name": "claude", "available": True, "continue_native": True, "recommended_config": {}}], "limits": {"remote_idle_park": 1800, "native_quiet": 120}}

    def create(self, harness, **kwargs):
        self.features = kwargs.get("features")
        return {"id": "0123456789abcdef"}

    def attach(self, session_id, name=None):
        return {}

    def snapshot(self, session_id):
        if self.deleted:
            raise AcpApiError(404, "no such session", {"code": "not_found"})
        reason = "needs a plan [Claude session link] sorry" if self.remote_state == "not_connected" else None  # the host scrubs the link before it answers
        native = getattr(self, "native_snapshot", False)
        return {"state": "running" if native else "idle", "epoch": self.snapshot_epoch, "head": len(self.events_list), "remote_control": {"wanted": self.remote_state != "off", "state": self.remote_state, "reason": reason, "writer": "claude" if native else "phone"}}

    def events(self, session_id, after=0, wait=0, limit=None):
        if getattr(self, "pages", None):  # what happens while the canary works: the next page shows up
            for event in self.pages.pop(0):
                self.events_list.append(dict(event, seq=len(self.events_list) + 1))
        batch = [e for e in self.events_list if e["seq"] > after][: limit or 1000]
        return {"events": batch, "head": len(self.events_list), "gap": False}

    def prompt(self, session_id, text, rpc_id=None):
        if getattr(self, "refuse", None) is True:
            raise AcpApiError(409, "the Claude app has the turn", {"code": "handed_off"})
        seq = len(self.events_list) + 1
        self.events_list.append({"seq": seq, "kind": "client", "msg": {"id": rpc_id}})
        body = dict(self.reply, id=rpc_id)
        self.events_list.append({"seq": seq + 1, "kind": "response", "msg": body})
        if self.leak:
            self.events_list.append({"seq": seq + 2, "kind": "update", "msg": {"params": {"update": {"content": {"text": "see https://claude.ai/code/session_SECRET2"}}}}})
        if self.split:
            for number, text in enumerate(("the link is https://claude.ai/co", "de/session_SECRET3 and that is all")):
                self.events_list.append({"seq": len(self.events_list) + 1, "kind": "update",
                                         "msg": {"params": {"update": {"sessionUpdate": "agent_message_chunk", "messageId": "m1", "content": {"type": "text", "text": text}}}}})
        return {"accepted": True}

    def rpc(self, session_id, frame):
        self.remote_state = "off"
        self.events_list.append({"seq": len(self.events_list) + 1, "epoch": self.off_epoch, "kind": "host", "event": {"type": "remote_control", "state": "off"}})
        return {"accepted": True}

    def transcript(self, session_id, before=None, limit=None):
        return {"events": []}

    def delete(self, session_id, harness_copy=None):
        self.deleted = True
        return {}

    def made(self):  # the ledger of the real client: this host made nothing it still owes
        return []

    def unconfirmed(self):
        return 0

    def cancel(self, session_id):
        self.native_snapshot = False
        for event in getattr(self, "after_cancel", []):
            self.events_list.append(dict(event, seq=len(self.events_list) + 1))


class MadeUpHooks:
    """What the host-side grep on the device answers (counts only)."""

    def __init__(self, answer):
        self.answer = answer

    def adb(self, *args, **kwargs):
        return self.answer


CLEAN = "PRESENT state.json\nPRESENT log.jsonl\nPRESENT adapter.log\n      6 RC 1\nFILES 6"  # one grep per file: RC 1 = found nothing, RC 0 = a hit, RC 2 = could not read; counts per status


def started(how):
    return {"epoch": 1, "kind": "host", "event": {"type": "native_turn_started", "how": how}}


def ended(why):
    return {"epoch": 1, "kind": "host", "event": {"type": "native_turn_ended", "why": why}}


def update(kind, **fields):
    return {"epoch": 1, "kind": "update", "msg": {"params": {"update": dict({"sessionUpdate": kind}, **fields)}}}


MARKED = update("user_message_chunk", content={"type": "text", "text": "pba-canary-abc"}, _meta={"phoneagent/native_user": True})
REPLY = update("agent_message_chunk", content={"type": "text", "text": "ok"})
STARTED_APP = started("app_message")
STARTED = started
ENDED = ended
GOOD = [MARKED, STARTED_APP, REPLY, ENDED("turn_result")]


def run(host, wait_app=0, disk=CLEAN):
    out = io.StringIO()
    run_it = canary.Canary(host, out, wait_app, None if disk is None else MadeUpHooks(disk))
    ok = run_it.run("claude")
    run_it.cleanup()
    return ok, run_it.rows


def results(rows):
    return {row["task"]: row["result"] for row in rows}


class CanaryTest(unittest.TestCase):
    def test_everything_proven_is_exit_0(self):
        host = MadeUpHost()
        ok, rows = run(host)
        self.assertEqual(host.features, {"continue_native": True})
        self.assertEqual(results(rows), {"preflight": "PASS", "start": "PASS", "connect": "PASS", "turn": "PASS", "off": "PASS", "links": "PASS", "cleanup": "PASS"})
        self.assertEqual(canary.verdict(ok, rows), 0)

    def test_not_connected_is_not_complete_and_its_reason_has_no_link(self):
        ok, rows = run(MadeUpHost(remote="not_connected"))
        self.assertEqual(results(rows)["connect"], "NOT_CONNECTED")
        reason = [row for row in rows if row["task"] == "connect"][0]["detail"]["reason"]
        self.assertNotIn("claude.ai", reason)
        self.assertEqual(canary.verdict(ok, rows), 3)

    def test_a_failed_prompt_is_not_a_pass_even_if_the_task_is_idle_again(self):
        ok, rows = run(MadeUpHost(reply={"error": {"code": -32603, "message": "boom"}}))
        self.assertEqual(results(rows)["turn"], "FAIL")
        self.assertEqual(canary.verdict(ok, rows), 1)

    def test_a_link_in_the_raw_events_fails_the_run(self):
        ok, rows = run(MadeUpHost(leak=True))
        self.assertEqual(results(rows)["links"], "FAIL")
        self.assertEqual(canary.verdict(ok, rows), 1)

    def test_the_app_turn_asked_for_and_not_run_is_not_complete(self):
        ok, rows = run(MadeUpHost(remote="not_connected"), wait_app=60)
        self.assertEqual(results(rows)["app_turn"], "NOT_RUN")
        self.assertEqual(canary.verdict(ok, rows), 3)

    def test_the_delete_is_checked(self):
        host = MadeUpHost()
        ok, rows = run(host)
        self.assertTrue(host.deleted)
        self.assertEqual([row for row in rows if row["task"] == "cleanup"][0]["result"], "PASS")

    def test_off_told_by_another_adapter_is_not_a_confirmed_disconnect(self):
        ok, rows = run(MadeUpHost(off_epoch=2))
        self.assertEqual(results(rows)["off"], "FAIL")
        self.assertEqual(canary.verdict(ok, rows), 1)

    def test_a_connect_result_whose_epoch_has_no_connected_event_is_not_a_pass(self):
        ok, rows = run(MadeUpHost(snapshot_epoch=2, off_epoch=2))
        self.assertEqual(results(rows)["connect"], "FAIL")
        self.assertEqual(canary.verdict(ok, rows), 1)

    def test_a_link_split_across_two_chunks_is_found_where_the_chunks_are_joined(self):
        ok, rows = run(MadeUpHost(split=True))
        self.assertEqual(results(rows)["links"], "FAIL")
        self.assertEqual(canary.verdict(ok, rows), 1)

    def test_a_link_in_the_files_on_the_device_fails_the_run(self):
        ok, rows = run(MadeUpHost(), disk="PRESENT state.json\nPRESENT log.jsonl\nPRESENT adapter.log\n      2 RC 0\n      4 RC 1\nFILES 6")
        self.assertEqual(results(rows)["links"], "FAIL")
        self.assertEqual(canary.verdict(ok, rows), 1)

    def test_a_grep_that_failed_to_read_is_not_proven_even_with_no_hits_and_enough_files(self):
        ok, rows = run(MadeUpHost(), disk="PRESENT state.json\nPRESENT log.jsonl\nPRESENT adapter.log\n      5 RC 1\n      1 RC 2\nFILES 6")
        self.assertEqual(results(rows)["links"], "NOT_PROVEN")
        self.assertEqual(canary.verdict(ok, rows), 3)

    def test_a_file_the_sweep_did_not_reach_is_not_proven(self):
        ok, rows = run(MadeUpHost(), disk="PRESENT state.json\nPRESENT log.jsonl\nABSENT adapter.log\n      4 RC 1\nFILES 6")
        self.assertEqual(results(rows)["links"], "NOT_PROVEN")

    def test_a_missing_broker_record_is_not_proven(self):
        ok, rows = run(MadeUpHost(), disk="PRESENT state.json\nABSENT log.jsonl\nABSENT adapter.log\n      5 RC 1\nFILES 5")
        self.assertEqual(results(rows)["links"], "NOT_PROVEN")

    def test_a_hit_in_the_adapter_log_fails_the_run(self):
        ok, rows = run(MadeUpHost(), disk="PRESENT state.json\nPRESENT log.jsonl\nPRESENT adapter.log\n      1 RC 0\n      5 RC 1\nFILES 6")
        self.assertEqual(results(rows)["links"], "FAIL")

    def test_an_oversized_event_the_api_left_out_is_not_proven(self):
        host = MadeUpHost()
        host.events_list.append({"seq": 2, "epoch": 1, "kind": "host", "event": {"type": "oversized_event_omitted", "seq": 2}})
        ok, rows = run(host)
        self.assertEqual(results(rows)["links"], "NOT_PROVEN")
        self.assertEqual(canary.verdict(ok, rows), 3)

    def app(self, pages, refuse=True, snapshot_epoch=1):
        """The page the canary reads first, and the pages that show up while it works (after its refusal). A flat list is one page."""
        pages = pages if pages and isinstance(pages[0], list) else [pages]
        host = MadeUpHost()
        host.refuse, host.native_snapshot = refuse, True
        cursor = len(host.events_list)
        host.pages = [[dict(event) for event in page] for page in pages]
        run_it = canary.Canary(host, io.StringIO(), 5, MadeUpHooks(CLEAN))
        run_it.id = "0123456789abcdef"
        host.snapshot_epoch = snapshot_epoch
        run_it.app_turn(1, cursor, marker="pba-canary-abc")
        return results(run_it.rows)["app_turn"]

    def test_the_app_turn_passes_with_the_marker_the_start_the_refusal_the_reply_and_the_result_in_one_turn(self):
        self.assertEqual(self.app([[MARKED, STARTED_APP], [REPLY, ENDED("turn_result")]]), "PASS")

    def test_a_turn_that_had_already_ended_when_the_refusal_was_tried_does_not_pass(self):
        # the whole turn is on the first page: the refusal and the snapshots came after it, so a later turn on the same epoch could have lent the 409
        self.assertEqual(self.app(GOOD), "FAIL")

    def test_a_turn_that_ends_without_a_reply_is_not_rescued_by_a_later_turn_in_the_same_page(self):
        events = [[MARKED, STARTED_APP], [ENDED("quiet"), STARTED("activity"), REPLY, ENDED("turn_result")]]
        self.assertEqual(self.app(events), "FAIL")

    def test_a_background_turn_before_the_owner_types_does_not_stand_for_the_owners_turn(self):
        events = [[STARTED("activity"), ENDED("quiet"), MARKED, STARTED_APP], [REPLY, ENDED("turn_result")]]
        self.assertEqual(self.app(events), "PASS")

    def test_an_accepted_phone_message_during_the_app_turn_is_a_failure(self):
        self.assertEqual(self.app([[MARKED, STARTED_APP], [REPLY, ENDED("turn_result")]], refuse=False), "FAIL")

    def test_a_start_that_is_not_the_owners_message_is_not_the_proof(self):
        self.assertEqual(self.app([[MARKED, STARTED("activity")], [REPLY, ENDED("turn_result")]]), "FAIL")

    def test_a_refusal_snapshot_on_another_adapter_is_a_failure(self):
        self.assertEqual(self.app([[MARKED, STARTED_APP], [REPLY, ENDED("turn_result")]], snapshot_epoch=2), "FAIL")

    def stop(self, after_cancel, processes="  4242 node /x/claude-agent-acp\n", running=True, epoch_after=1, tool=True, text=False):
        """The Stop phase: the owner's marked message starts a turn, Stop is pressed, and `after_cancel` is what the host records afterwards."""
        host = MadeUpHost()
        host.native_snapshot = running
        host.pages = [[dict(MARKED), dict(STARTED_APP)]] + ([[update("tool_call", toolCallId="t1", status="in_progress")]] if tool else [[REPLY]] if text else [])
        host.after_cancel = [dict(event) for event in after_cancel]
        run_it = canary.Canary(host, io.StringIO(), 0, MadeUpHooks(processes), stop_app=5)
        run_it.id = "0123456789abcdef"
        run_it.tool_wait = 1
        slept, canary.time.sleep = canary.time.sleep, lambda seconds: None
        try:
            run_it.stop_turn(1, marker="pba-canary-abc")
        finally:
            canary.time.sleep = slept
        return results(run_it.rows)["stop_app_turn"]

    def test_stop_on_the_apps_turn_passes_when_the_turn_ends_with_no_second_adapter_and_the_processes_stay(self):
        self.assertEqual(self.stop([ENDED("turn_result")]), "PASS")

    def test_a_second_adapter_started_by_the_stop_fails(self):
        self.assertEqual(self.stop([ENDED("turn_result"), {"epoch": 2, "kind": "host", "event": {"type": "adapter_started"}}]), "FAIL")

    def test_a_process_list_that_never_showed_the_adapter_is_not_proven(self):
        self.assertEqual(self.stop([ENDED("turn_result")], processes=""), "NOT_PROVEN")

    def test_stop_while_text_streams_with_no_tool_passes(self):
        self.assertEqual(self.stop([ENDED("turn_result")], tool=False, text=True), "PASS")

    def test_a_stop_with_no_tool_running_is_not_proven(self):
        self.assertEqual(self.stop([ENDED("turn_result")], tool=False), "NOT_PROVEN")

    def test_a_turn_that_was_not_running_when_stop_was_due_fails(self):
        self.assertEqual(self.stop([ENDED("turn_result")], running=False), "FAIL")

    def test_files_that_could_not_be_read_are_not_proven(self):
        ok, rows = run(MadeUpHost(), disk="NODIR")
        self.assertEqual(results(rows)["links"], "NOT_PROVEN")
        self.assertEqual(canary.verdict(ok, rows), 3)

    def test_no_disk_scan_at_all_is_not_proven(self):
        ok, rows = run(MadeUpHost(), disk=None)
        self.assertEqual(results(rows)["links"], "NOT_PROVEN")
        self.assertEqual(canary.verdict(ok, rows), 3)

    def test_a_revival_between_the_connect_and_off_is_not_the_connection_that_was_reported(self):
        host = MadeUpHost()
        run_it = canary.Canary(host, io.StringIO(), 0, MadeUpHooks(CLEAN))
        run_it.id = "0123456789abcdef"
        host.snapshot_epoch = 2  # the task was revived on another adapter after the connect
        run_it.off(1)
        self.assertEqual(results(run_it.rows)["off"], "FAIL")


class CleanupTest(unittest.TestCase):
    """The task the canary makes is deleted, by its id, on every way out of main(): a finished run, a run that raises, Ctrl-C, a create whose answer
    was lost, a delete that fails. A session of someone else (same title) is never touched. A real AcpClient against the in-process stub of the host."""

    def setUp(self):
        self.stub = Stub()
        self.addCleanup(self.stub.close)
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="canary-cleanup-"))
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        self.token = self.dir / "token"
        self.token.write_text(self.stub.token + "\n")
        for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):  # main() installs its own handlers: put the test runner's back
            self.addCleanup(signal.signal, number, signal.getsignal(number))
        self.stranger = self.stub.new_session("test-acp", "PBA continue canary")  # not ours: it must stay
        self.stub.make_ready(self.stranger)
        self.number = 0

    def main(self, body, *extra):
        self.number += 1
        self.out = self.dir / f"r{self.number}.jsonl"

        class Hooks:
            def __init__(self, url):
                pass

            def setup(self):
                pass

        with mock.patch.object(canary.acp_suite, "AdbHooks", Hooks), mock.patch.object(canary.Canary, "run", body), mock.patch("sys.stderr", io.StringIO()) as err:
            code = canary.main(["--output", str(self.out), "--url", self.stub.url, "--token-file", str(self.token), *extra])
        return code, err.getvalue()

    def rows(self):
        return [(row["task"], row["result"]) for row in map(json.loads, self.out.read_text().splitlines())]

    def only_the_stranger_is_left(self):
        self.assertEqual(sorted(self.stub.sessions), [self.stranger.id])

    @staticmethod
    def makes_a_task(run_it, harness):
        run_it.id = run_it.client.create("test-acp", title="PBA continue canary")["id"]
        run_it.client.attach(run_it.id, name="continue canary")
        return True

    def test_a_finished_run_deletes_its_task_and_nothing_else(self):
        code, _ = self.main(self.makes_a_task)
        self.assertEqual((code, self.rows()), (0, [("cleanup", "PASS")]))
        self.only_the_stranger_is_left()

    def test_a_run_that_raises_still_deletes_its_task(self):
        def body(run_it, harness):
            self.makes_a_task(run_it, harness)
            raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            self.main(body)
        self.assertEqual(self.rows(), [("cleanup", "PASS")])
        self.only_the_stranger_is_left()

    def test_ctrl_c_deletes_the_task_and_exits_130(self):
        def body(run_it, harness):
            self.makes_a_task(run_it, harness)
            raise KeyboardInterrupt

        code, err = self.main(body)
        self.assertEqual(code, 130)
        self.assertIn("interrupted", err)
        self.assertEqual(self.rows(), [("cleanup", "PASS")])
        self.only_the_stranger_is_left()

    def test_sigterm_and_sighup_are_turned_into_ctrl_c_before_the_run_starts(self):
        seen = []

        def body(run_it, harness):
            self.makes_a_task(run_it, harness)
            for number in (signal.SIGTERM, signal.SIGHUP):
                try:
                    signal.getsignal(number)(number, None)  # what the signal would do
                except KeyboardInterrupt:
                    seen.append(number)
            return True

        self.assertEqual(self.main(body)[0], 0)
        self.assertEqual(seen, [signal.SIGTERM, signal.SIGHUP])
        self.only_the_stranger_is_left()

    def test_a_create_whose_answer_was_lost_is_found_by_its_key_and_deleted(self):
        self.stub.fault("lose_reply", "/sessions", "POST")

        def body(run_it, harness):
            run_it.client.create("test-acp", title="PBA continue canary", attempts=1)  # the host made it, the answer never came: run_it.id stays None

        with self.assertRaises(AcpApiError):
            self.main(body)
        self.assertEqual(self.rows(), [("cleanup_sweep", "PASS")])
        self.only_the_stranger_is_left()

    def test_a_task_another_phone_took_over_is_still_deleted(self):
        def body(run_it, harness):
            self.makes_a_task(run_it, harness)
            self.stub.sessions[run_it.id].controller = {"client": "other-phone-0123456789", "name": "a phone", "since": 0}
            return True

        code, _ = self.main(body)
        self.assertEqual((code, self.rows()), (0, [("cleanup", "PASS")]))
        self.only_the_stranger_is_left()

    def test_a_delete_that_failed_is_tried_again_by_the_sweep(self):
        self.stub.fault("status", "/delete", "POST", status=500, body={"error": "boom", "code": "boom"})
        code, _ = self.main(self.makes_a_task)
        self.assertEqual((code, self.rows()), (1, [("cleanup", "FAIL"), ("cleanup_sweep", "PASS")]))
        self.only_the_stranger_is_left()

    def test_a_delete_that_cannot_be_done_names_the_id_and_fails_the_run(self):
        self.stub.fault("status", "/delete", "POST", count=4, status=500, body={"error": "boom", "code": "boom"})
        code, err = self.main(self.makes_a_task)
        mine = [sid for sid in self.stub.sessions if sid != self.stranger.id]
        self.assertEqual((code, len(mine)), (1, 1))
        self.assertEqual(self.rows(), [("cleanup", "FAIL"), ("cleanup_sweep", "FAIL")])
        self.assertIn(mine[0], err)

    def test_keep_leaves_the_task_and_says_which(self):
        code, err = self.main(self.makes_a_task, "--keep")
        mine = [sid for sid in self.stub.sessions if sid != self.stranger.id]
        self.assertEqual((code, len(mine)), (0, 1))
        self.assertIn(mine[0], err)

    def test_ctrl_c_inside_the_delete_still_runs_the_sweep(self):
        class Host(MadeUpHost):
            swept = False

            def delete(self, session_id, harness_copy=None):
                raise KeyboardInterrupt

            def made(self):
                return [] if self.swept else ["0123456789abcdef"]

            def delete_made(self):
                self.swept = True
                return {"deleted": ["0123456789abcdef"], "left": {}}

        host = Host()
        run_it = canary.Canary(host, io.StringIO(), 0, None)
        run_it.id = "0123456789abcdef"
        with self.assertRaises(KeyboardInterrupt):
            run_it.cleanup()
        self.assertTrue(host.swept)
        self.assertEqual(results(run_it.rows), {"cleanup_sweep": "PASS"})


if __name__ == "__main__":
    unittest.main()
