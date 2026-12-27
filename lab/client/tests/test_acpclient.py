#!/usr/bin/env python3
"""Tests of acpclient.py against an in-process stub of the phone-facing ACP routes (tests/acp_stub.py): every client path of
docs/ACP.md sections 4 to 7, including the reconnect rules of section 5, with connection resets, lost replies, repeated
events, trimmed logs and a busy host injected by the stub.

    python3 -m unittest discover -s lab/client/tests -p 'test_acpclient.py' -v
"""
import contextlib
import faulthandler
import io
import json
import os
import pathlib
import random
import shutil
import signal
import socket
import stat
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import acpclient  # noqa: E402
import jobclient  # noqa: E402
from acp_stub import Stub  # noqa: E402
from acpclient import AcpApiError, AcpClient, NotController, Renderer, Session  # noqa: E402

CLIENT = "test-client-0123456789"
OTHER = "other-phone-0123456789"


def setUpModule():
    faulthandler.dump_traceback_later(240, exit=True)  # a hung test must end the run with a traceback, not wait for the caller


def tearDownModule():
    faulthandler.cancel_dump_traceback_later()


class FakeTime:
    """A clock and a sleep that move together, so backoff and deadlines are exact and instant."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class Base(unittest.TestCase):
    def setUp(self):
        self.stub = Stub()
        self.addCleanup(self.stub.close)
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="acpclient-test-"))
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        self.token_file = self.dir / "token"
        self.token_file.write_text(self.stub.token + "\n")
        self.time = FakeTime()

    def client(self, **kwargs):
        options = dict(token_file=str(self.token_file), client_id=CLIENT, sleep=self.time.sleep, clock=self.time.clock,
                       rng=random.Random(7))
        options.update(kwargs)
        return AcpClient(self.stub.url, **options)

    def real_client(self, **kwargs):
        """A client on the real clock (for the tests that wait for the stub's own timing)."""
        return AcpClient(self.stub.url, token_file=str(self.token_file), client_id=CLIENT, **kwargs)

    def session(self, harness="test-acp"):
        session = self.stub.new_session(harness, "t")
        self.stub.make_ready(session)
        return session

    def seen(self, method=None, tail=None):
        return [r for r in self.stub.requests if (method is None or r["method"] == method) and (tail is None or r["path"].endswith(tail))]


# -- routes -------------------------------------------------------------------------------------------------------------

class Routes(Base):
    def test_harness_sessions_queries_pass_the_phone_front_door(self):
        """CLIENT-06: the request the client builds must pass phonelink.route_allowed (the listener's raw-query grammar): an absolute cwd and cursors with
        slash, plus, equals, space, ampersand are sent in the form the door takes and decode back, in one decoding, to what was asked."""
        import urllib.parse
        import phonelink
        client = self.client()
        cases = [("/home/agent/project", None), ("/a b/c+d", "abc"), ("/x", "a/b"), ("/x", "a+b=c"), (None, "p/q+r=s t&u#v"), ("/tmp/~x@y:z,w-1.2_3", "~._-@:,/")]
        for cwd, cursor in cases:
            target = client._path("/harness-sessions", query={"harness": "omp", "cwd": cwd, "cursor": cursor})
            self.assertTrue(phonelink.route_allowed("GET", target), target)
            parsed = urllib.parse.parse_qs(urllib.parse.urlsplit(target).query, keep_blank_values=True)
            self.assertEqual(parsed.get("cwd", [None])[0], cwd, target)
            self.assertEqual(parsed.get("cursor", [None])[0], cursor, target)
        self.assertIn("cwd=/home/agent/project", client._path("/harness-sessions", query={"harness": "omp", "cwd": "/home/agent/project"}), "a slash stays a slash")
        for bad in ("100%", "%2F", "caf\u00e9", "a\nb"):
            with self.assertRaises(ValueError, msg=bad):  # the door cannot carry it: said here, nothing sent
                client._path("/harness-sessions", query={"harness": "omp", "cursor": bad})
        self.assertEqual(client._path("", "0123456789abcdef", {"after": 5, "wait": "2.5", "limit": 10}).split("?")[1], "after=5&wait=2.5&limit=10", "other queries are unchanged")

    def test_harnesses_and_refresh(self):
        client = self.client()
        reply = client.harnesses()
        self.assertEqual([h["name"] for h in reply["harnesses"]], ["test-acp", "omp"])
        self.assertFalse(reply["refreshed"])
        self.assertTrue(client.harnesses(refresh=True)["refreshed"])
        self.assertEqual(self.seen("GET", "/harnesses")[1]["query"], {"refresh": "1"})
        self.assertEqual(client.health()["acp"]["enabled"], True)

    def test_every_request_carries_the_bearer_token(self):
        client = self.client()
        client.harnesses()
        client.sessions()
        self.assertTrue(all(r["headers"]["Authorization"] == "Bearer " + self.stub.token for r in self.stub.requests))
        with self.assertRaises(AcpApiError) as caught:
            self.client(token="wrong-token-" + "x" * 30).harnesses()
        self.assertEqual((caught.exception.status, caught.exception.code), (401, "unauthorized"))

    def test_create_sends_an_idempotency_key_and_is_replayed(self):
        client = self.client()
        reply = client.create("test-acp", title="hi", config={"mode": "plan", "verbose": True}, features={"elicitation_form": False},
                              files={"a.txt": b"x"}, key="k" * 20)
        self.assertIn(reply["state"], ("starting", "idle"))
        sent = self.seen("POST", "/sessions")[0]
        self.assertEqual(sent["headers"]["Idempotency-Key"], "k" * 20)
        self.assertEqual(sent["body"], {"harness": "test-acp", "title": "hi", "config": {"mode": "plan", "verbose": True},
                                        "features": {"elicitation_form": False}, "files": {"a.txt": "eA=="}})
        again = client.create("test-acp", title="hi", config={"mode": "plan", "verbose": True}, features={"elicitation_form": False},
                              files={"a.txt": b"x"}, key="k" * 20)
        self.assertEqual(again, {"id": reply["id"], "replayed": True})
        self.assertEqual(len(self.stub.sessions), 1)
        with self.assertRaises(AcpApiError) as caught:
            client.create("test-acp", title="other", key="k" * 20)
        self.assertEqual((caught.exception.status, caught.exception.code), (422, "key_reused"))

    def test_create_makes_a_fresh_key_each_time_and_validates_a_given_one(self):
        client = self.client()
        client.create("test-acp")
        client.create("test-acp")
        keys = [r["headers"]["Idempotency-Key"] for r in self.seen("POST", "/sessions")]
        self.assertEqual(len(set(keys)), 2)
        self.assertTrue(all(16 <= len(k) <= 64 for k in keys))
        for bad in ("short", "x" * 65, "has space in it 123456", 5):
            with self.assertRaises(ValueError):
                client.create("test-acp", key=bad)

    def test_create_retries_a_lost_reply_with_the_same_key_and_makes_one_session(self):
        self.stub.fault("lose_reply", "/sessions", "POST")
        reply = self.client().create("test-acp", title="lost")
        self.assertEqual(reply["replayed"], True)
        self.assertEqual(len(self.stub.sessions), 1)
        posts = self.seen("POST", "/sessions")
        self.assertEqual(len(posts), 2)
        self.assertEqual(posts[0]["headers"]["Idempotency-Key"], posts[1]["headers"]["Idempotency-Key"])
        self.assertEqual(len(self.time.sleeps), 1)

    def test_create_waits_out_a_busy_host_and_a_pending_first_try(self):
        self.stub.fault("status", "/sessions", "POST", status=503, body={"error": "busy", "code": "busy", "retry_after": 2})
        self.stub.fault("status", "/sessions", "POST", status=409, body={"error": "pending", "code": "idempotency_pending"})
        reply = self.client().create("test-acp")
        self.assertEqual(len(self.stub.sessions), 1)
        self.assertGreaterEqual(self.time.sleeps[0], 0.25)
        self.assertEqual(self.time.sleeps[1], 1.0)
        self.assertIn("id", reply)

    def test_create_gives_up_after_its_attempts_and_does_not_retry_refusals(self):
        self.stub.fault("reset", "/sessions", "POST", count=10)
        with self.assertRaises(AcpApiError) as caught:
            self.client().create("test-acp", attempts=3)
        self.assertIsNone(caught.exception.status)
        self.assertEqual(len(self.seen("POST", "/sessions")), 3)
        self.stub.faults.clear()
        before = len(self.seen("POST", "/sessions"))
        with self.assertRaises(AcpApiError) as caught:
            self.client().create("nonsense")
        self.assertEqual((caught.exception.status, caught.exception.code), (400, "unknown_harness"))
        self.assertEqual(len(self.seen("POST", "/sessions")), before + 1)
        with self.assertRaises(AcpApiError):
            self.client().create("omp")

    def test_list_and_snapshot(self):
        one, two = self.session(), self.session()
        client = self.client()
        listed = client.sessions()
        self.assertEqual({s["id"] for s in listed}, {one.id, two.id})
        self.assertTrue(all("frame" not in p for s in listed for p in s["pending"]))
        client.sessions(harness="test-acp", state="idle", limit=1, before=1.5)
        self.assertEqual(self.seen("GET", "/sessions")[-1]["query"], {"harness": "test-acp", "state": "idle", "limit": "1", "before": "1.5"})
        snap = client.snapshot(one.id)
        self.assertEqual((snap["id"], snap["state"], snap["head"]), (one.id, "idle", one.head))
        for bad in ("nope", "../x", one.id.upper(), "", None, 5):
            with self.assertRaises(ValueError):
                client.snapshot(bad)
        with self.assertRaises(AcpApiError) as caught:
            client.snapshot("0123456789abcdef")
        self.assertEqual((caught.exception.status, caught.exception.code), (404, "not_found"))

    def test_events_query_and_page(self):
        session = self.session()
        client = self.client()
        page = client.events(session.id, after=0, wait=0, limit=1)
        self.assertEqual([e["seq"] for e in page["events"]], [1])
        self.assertEqual(self.seen("GET", "/events")[0]["query"], {"after": "0", "limit": "1"})
        page = client.events(session.id, after=session.head)
        self.assertEqual((page["events"], page["gap"], page["state"]), ([], False, "idle"))
        client.events(session.id, after=1, wait=99)
        self.assertEqual(self.seen("GET", "/events")[-1]["query"]["wait"], "25")
        client.events(session.id, after=1, wait=0.25)
        self.assertEqual(self.seen("GET", "/events")[-1]["query"]["wait"], "0.250")
        for bad in (-1, "3", 1.5, True):
            with self.assertRaises(ValueError):
                client.events(session.id, after=bad)
        with self.assertRaises(AcpApiError) as caught:
            client.events(session.id, after=session.head + 5)
        self.assertEqual((caught.exception.status, caught.exception.code), (400, "bad_cursor"))

    def test_long_poll_wakes_on_an_event_and_times_out_empty(self):
        session = self.session()
        client = self.real_client()
        started = time.monotonic()
        page = client.events(session.id, after=session.head, wait=0.4)
        self.assertEqual(page["events"], [])
        self.assertGreaterEqual(time.monotonic() - started, 0.35)
        threading.Timer(0.2, self.stub.say, (session, "wake")).start()
        started = time.monotonic()
        page = client.events(session.id, after=session.head, wait=5)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(len(page["events"]), 1)

    def test_events_request_has_a_deadline_of_wait_plus_slack(self):
        session = self.session()
        client = self.real_client()
        self.stub.fault("hold", "/events", "GET", seconds=5)
        with mock.patch.object(acpclient, "POLL_SLACK", 0.3):
            started = time.monotonic()
            with self.assertRaises(TimeoutError):
                client.events(session.id, after=session.head, wait=0.2)
            self.assertLess(time.monotonic() - started, 2.5)

    def test_events_answer_without_an_events_list_is_an_error(self):
        session = self.session()
        self.stub.fault("status", "/events", "GET", status=200, body={"head": 1})
        with self.assertRaises(AcpApiError):
            self.client().events(session.id)

    def test_transcript_attach_close_delete(self):
        session = self.session()
        self.stub.say(session, "a ")
        self.stub.say(session, "b")
        client = self.client()
        page = client.transcript(session.id, limit=10)
        merged = [e for e in page["events"] if e["kind"] == "update"]
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["msg"]["params"]["update"]["content"]["text"], "a b")
        self.assertEqual(page["head"], session.head)
        client.transcript(session.id, before=3, limit=2)
        self.assertEqual(self.seen("GET", "/transcript")[-1]["query"], {"before": "3", "limit": "2"})
        snap = client.attach(session.id, "Pixel")
        self.assertEqual(snap["controller"]["client"], CLIENT)
        self.assertEqual(self.seen("POST", "/attach")[0]["body"], {"client": CLIENT, "name": "Pixel"})
        self.assertEqual(client.close(session.id)["state"], "parked")
        self.assertEqual(self.seen("POST", "/close")[0]["query"], {"client": CLIENT})
        self.assertTrue(client.delete(session.id)["deleted"])
        self.assertNotIn(session.id, self.stub.sessions)

    def test_close_and_delete_by_another_phone_are_not_controller(self):
        session = self.session()
        self.client(client_id=OTHER).attach(session.id, "Other")
        for call in (self.client().close, self.client().delete):
            with self.assertRaises(NotController) as caught:
                call(session.id)
            self.assertEqual(caught.exception.controller["client"], OTHER)
            self.assertEqual((caught.exception.status, caught.exception.code), (409, "not_controller"))
        self.assertIn(session.id, self.stub.sessions)

    def test_client_id_and_prefix_are_validated(self):
        for bad in ("short", "x" * 65, "has space 123456789012", "ünï" * 8):
            with self.assertRaises(ValueError):
                self.client(client_id=bad)
        self.assertRegex(self.client(client_id=None).client_id, r"^[A-Za-z0-9_-]{16,64}$")
        with self.assertRaises(ValueError):
            self.client(prefix="/other")
        vm = self.client(prefix="/vm")
        with self.assertRaises(AcpApiError):
            vm.harnesses()  # the stub is not behind a /vm prefix: the path reached it with the prefix
        self.assertEqual(self.seen("GET", "/harnesses")[-1]["path"], "/vm/v1/acp/harnesses")


# -- prompt, cancel, answer ----------------------------------------------------------------------------------------------------

class Sending(Base):
    def test_prompt_uses_a_fresh_random_id_each_time_and_sends_text_blocks(self):
        session = self.session()
        client = self.client()
        first = client.prompt(session.id, "hello")
        self.assertTrue(first["accepted"] and isinstance(first["seq"], int))
        deadline = time.monotonic() + 5
        while self.stub.sessions[session.id].state != "idle" and time.monotonic() < deadline:
            time.sleep(0.02)
        second = client.prompt(session.id, [{"type": "text", "text": "again"}, {"type": "resource_link", "uri": "file:///x", "name": "x"}])
        self.assertNotEqual(first["id"], second["id"])
        frames = [r for r in self.seen("POST", "/rpc")]
        self.assertEqual(frames[0]["body"], {"jsonrpc": "2.0", "id": first["id"], "method": "session/prompt",
                                             "params": {"sessionId": session.id, "prompt": [{"type": "text", "text": "hello"}]}})
        self.assertEqual(frames[0]["query"], {"client": CLIENT})
        self.assertRegex(first["id"], r"^p-[A-Za-z0-9_-]{16}$")

    def test_prompt_content_validation(self):
        session = self.session()
        client = self.client()
        for bad in ("", "   ", [], None, 5, ["text"], [{"text": "no type"}]):
            with self.assertRaises(ValueError):
                client.prompt(session.id, bad)
        self.assertEqual(self.seen("POST", "/rpc"), [])
        with self.assertRaises(AcpApiError) as caught:
            client.prompt(session.id, [{"type": "image", "data": "AAAA", "mimeType": "image/png"}])
        self.assertEqual((caught.exception.status, caught.exception.code), (400, "unsupported_content"))

    def test_same_rpc_id_is_a_replay_and_another_body_is_refused(self):
        session = self.session()
        client = self.client()
        first = client.prompt(session.id, "hello", rpc_id="fixed-id-1")
        again = client.prompt(session.id, "hello", rpc_id="fixed-id-1")
        self.assertEqual((again["id"], again["replayed"], again["seq"]), ("fixed-id-1", True, first["seq"]))
        with self.assertRaises(AcpApiError) as caught:
            client.prompt(session.id, "different", rpc_id="fixed-id-1")
        self.assertEqual((caught.exception.status, caught.exception.code), (422, "id_reused"))
        for bad in (True, 1.5, None.__class__, ["x"]):
            with self.assertRaises(ValueError):
                client.request(session.id, "session/prompt", {}, rpc_id=bad)
        self.assertEqual(len([e for e in self.stub.sessions[session.id].log if e["kind"] == "client"]), 1)

    def test_a_lost_reply_is_repeated_with_the_same_id_and_the_turn_runs_once(self):
        session = self.session()
        self.stub.fault("lose_reply", "/rpc", "POST")
        reply = self.client().prompt(session.id, "hello")
        self.assertTrue(reply["replayed"])
        posts = self.seen("POST", "/rpc")
        self.assertEqual(len(posts), 2)
        self.assertEqual(posts[0]["body"], posts[1]["body"])
        self.assertEqual(len([e for e in self.stub.sessions[session.id].log if e["kind"] == "client"]), 1)

    def test_prompt_reset_before_the_host_saw_it_is_sent_again(self):
        session = self.session()
        self.stub.fault("reset", "/rpc", "POST", count=2)
        reply = self.client().prompt(session.id, "hello")
        self.assertNotIn("replayed", reply)
        self.assertEqual(len(self.seen("POST", "/rpc")), 3)
        self.assertEqual(len(self.time.sleeps), 2)

    def test_prompt_gives_up_after_three_tries(self):
        session = self.session()
        self.stub.fault("reset", "/rpc", "POST", count=9)
        with self.assertRaises(AcpApiError) as caught:
            self.client().prompt(session.id, "hello")
        self.assertIsNone(caught.exception.status)
        self.assertEqual(len(self.seen("POST", "/rpc")), 3)

    def test_turn_active_is_refused_without_retry(self):
        session = self.session()
        client = self.client()
        client.prompt(session.id, "slow please")
        with self.assertRaises(AcpApiError) as caught:
            client.prompt(session.id, "second")
        self.assertEqual((caught.exception.status, caught.exception.code), (409, "turn_active"))
        self.assertEqual(len(self.seen("POST", "/rpc")), 2)
        client.cancel(session.id)

    def test_not_controller_then_auto_attach_takes_over(self):
        session = self.session()
        self.client(client_id=OTHER).attach(session.id, "Other phone")
        with self.assertRaises(NotController) as caught:
            self.client().prompt(session.id, "hello")
        self.assertEqual(caught.exception.controller["name"], "Other phone")
        self.assertEqual(self.seen("POST", "/attach")[-1]["body"]["client"], OTHER)
        reply = self.client(auto_attach=True).prompt(session.id, "hello")
        self.assertTrue(reply["accepted"])
        self.assertEqual(self.stub.sessions[session.id].controller["client"], CLIENT)
        self.assertEqual(len(self.seen("POST", "/rpc")), 3)  # refused, refused again, then accepted after the attach

    def test_cancel_is_a_notification_set_mode_and_config_are_requests(self):
        session = self.session()
        client = self.client()
        client.cancel(session.id)
        client.set_mode(session.id, "plan")
        client.set_config_option(session.id, "model", "smart")
        client.set_config_option(session.id, "verbose", True)
        frames = [r["body"] for r in self.seen("POST", "/rpc")]
        self.assertEqual(frames[0], {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": session.id}})
        self.assertNotIn("id", frames[0])
        self.assertEqual(frames[1]["method"], "session/set_mode")
        self.assertEqual(frames[1]["params"], {"sessionId": session.id, "modeId": "plan"})
        self.assertEqual(frames[2]["params"], {"sessionId": session.id, "configId": "model", "value": "smart"})
        self.assertEqual(frames[3]["params"], {"sessionId": session.id, "configId": "verbose", "type": "boolean", "value": True})
        self.assertEqual(len({frames[i]["id"] for i in (1, 2, 3)}), 3)

    def test_rpc_checks_the_frame(self):
        session = self.session()
        for bad in ({}, {"jsonrpc": "1.0"}, [], "x", None):
            with self.assertRaises(ValueError):
                self.client().rpc(session.id, bad)

    def answer_setup(self):
        session = self.session()
        client = self.client()
        client.prompt(session.id, "ask for me")
        deadline = time.monotonic() + 5
        while not self.stub.sessions[session.id].pending and time.monotonic() < deadline:
            time.sleep(0.02)
        return session, client

    def test_answer_frames(self):
        session, client = self.answer_setup()
        self.assertTrue(client.answer(session.id, "a1", option_id="allow-once")["accepted"])
        frame = self.seen("POST", "/rpc")[-1]["body"]
        self.assertEqual(frame, {"jsonrpc": "2.0", "id": "a1", "result": {"outcome": {"outcome": "selected", "optionId": "allow-once"}}})

    def test_answer_cancel_and_elicitation_shapes(self):
        session = self.session()
        client = self.client()
        shapes = [({"outcome": "cancelled"}, {"outcome": {"outcome": "cancelled"}}),
                  ({"action": "accept", "content": {"name": "Ada", "n": 3}}, {"action": "accept", "content": {"name": "Ada", "n": 3}}),
                  ({"action": "accept"}, {"action": "accept"}), ({"action": "decline"}, {"action": "decline"}),
                  ({"action": "cancel"}, {"action": "cancel"})]
        for kwargs, result in shapes:
            with self.assertRaises(AcpApiError):  # the stub knows no such request; the frame is what matters
                client.answer(session.id, "a9", **kwargs)
            self.assertEqual(self.seen("POST", "/rpc")[-1]["body"], {"jsonrpc": "2.0", "id": "a9", "result": result})

    def test_answer_argument_errors(self):
        session = self.session()
        client = self.client()
        bad = [dict(), dict(option_id="x", outcome="cancelled"), dict(outcome="selected"), dict(action="maybe"),
               dict(action="decline", content={"a": 1}), dict(option_id="x", action="accept")]
        for kwargs in bad:
            with self.assertRaises(ValueError, msg=str(kwargs)):
                client.answer(session.id, "a1", **kwargs)
        for request_id in ("", "a b", "x" * 65, None, 7):
            with self.assertRaises(ValueError):
                client.answer(session.id, request_id, option_id="x")
        self.assertEqual(self.seen("POST", "/rpc"), [])

    def test_first_answer_wins_and_a_bad_option_is_refused(self):
        session, client = self.answer_setup()
        with self.assertRaises(AcpApiError) as caught:
            client.answer(session.id, "a1", option_id="surprise")
        self.assertEqual((caught.exception.status, caught.exception.code), (400, "bad_option"))
        client.answer(session.id, "a1", option_id="reject-once")
        with self.assertRaises(AcpApiError) as caught:
            client.answer(session.id, "a1", option_id="allow-once")
        self.assertEqual((caught.exception.status, caught.exception.code), (409, "already_answered"))

    def test_a_repeat_after_a_lost_reply_that_meets_its_own_answer_is_not_an_error(self):
        session, client = self.answer_setup()
        self.stub.fault("lose_reply", "/rpc", "POST")
        reply = client.answer(session.id, "a1", option_id="allow-once")
        self.assertEqual(reply, {"accepted": None, "already_answered": True})
        self.assertEqual(self.stub.sessions[session.id].pending["a1"]["choice"], "allow-once")

    def test_upload_sends_base64_with_the_client_id_and_returns_the_list_in_order(self):
        session = self.session()
        client = self.client()
        got = client.upload(session.id, {"notes.txt": b"hello\n", "sub/b.bin": b"\0\1"})
        self.assertEqual([(f["name"], f["size"], f["renamed"]) for f in got], [("notes.txt", 6, False), ("sub/b.bin", 2, False)])
        self.assertTrue(all(f["uri"].startswith("file://") and f["path"] for f in got))
        post = self.seen("POST", "/files")[0]
        self.assertEqual(post["query"], {"client": CLIENT})
        self.assertEqual(post["body"], {"files": {"notes.txt": "aGVsbG8K", "sub/b.bin": "AAE="}})
        again = client.upload(session.id, {"notes.txt": b"second"})
        self.assertEqual((again[0]["name"], again[0]["renamed"]), ("notes-2.txt", True))
        self.assertEqual(self.stub.sessions[session.id].uploaded["notes.txt"], b"hello\n")
        self.assertEqual(self.session_helper(session).upload({"z": b"1"})[0]["name"], "z")
        for bad in ({}, None, [("a", b"x")]):
            with self.assertRaises(ValueError):
                client.upload(session.id, bad)

    def session_helper(self, stub_session):
        return Session(self.client(), stub_session.id)

    def test_upload_repeats_after_a_lost_reply_and_the_host_never_overwrites(self):
        session = self.session()
        self.stub.fault("lose_reply", "/files", "POST")
        got = self.client().upload(session.id, {"a.txt": b"x"})
        self.assertEqual(len(self.seen("POST", "/files")), 2)
        self.assertEqual((got[0]["name"], got[0]["renamed"]), ("a-2.txt", True))  # the first try was stored, the repeat took the next name
        self.assertEqual(sorted(self.stub.sessions[session.id].uploaded), ["a-2.txt", "a.txt"])

    def test_upload_gives_up_after_three_tries_and_a_refusal_is_not_repeated(self):
        session = self.session()
        self.stub.fault("reset", "/files", "POST", count=9)
        with self.assertRaises(AcpApiError) as caught:
            self.client().upload(session.id, {"a": b"x"})
        self.assertIsNone(caught.exception.status)
        self.assertEqual(len(self.seen("POST", "/files")), 3)
        self.stub.faults.clear()
        before = len(self.seen("POST", "/files"))
        self.client(client_id=OTHER).attach(session.id, "Other")
        with self.assertRaises(NotController):
            self.client().upload(session.id, {"a": b"x"})
        self.assertEqual(len(self.seen("POST", "/files")), before + 1)
        self.assertEqual(self.client(auto_attach=True).upload(session.id, {"b": b"x"})[0]["name"], "b")



# -- the follower ---------------------------------------------------------------------------------------------------------

class Following(Base):
    def drain(self, follower, count, limit=10.0):
        """The first `count` items of a follower, with a thread-free safety net: a real-time limit."""
        out = []
        end = time.monotonic() + limit
        for item in follower:
            out.append(item)
            if len(out) >= count:
                break
            self.assertLess(time.monotonic(), end, "the follower is slow")
        return out

    def test_follows_in_order_across_pages(self):
        session = self.session()
        for number in range(7):
            self.stub.say(session, "c%d" % number)
        events = self.drain(self.client().follow(session.id, 0, wait=0, limit=3), 8)
        self.assertEqual([e["seq"] for e in events], list(range(1, 9)))
        pages = self.seen("GET", "/events")
        self.assertEqual([p["query"]["after"] for p in pages], ["0", "3", "6"])

    def test_after_skips_what_the_caller_has(self):
        session = self.session()
        for number in range(4):
            self.stub.say(session, "c%d" % number)
        events = self.drain(self.client().follow(session.id, 3, wait=0), 2)
        self.assertEqual([e["seq"] for e in events], [4, 5])

    def test_long_poll_delivers_a_new_event_and_then_keeps_waiting(self):
        session = self.session()
        follower = self.real_client().follow(session.id, session.head, wait=5)
        threading.Timer(0.2, self.stub.say, (session, "late")).start()
        started = time.monotonic()
        event = next(iter(follower))
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(event["msg"]["params"]["update"]["content"]["text"], "late")
        self.assertEqual((follower.cursor, follower.state, follower.connected), (event["seq"], "idle", True))

    def test_an_empty_answer_is_alive_and_with_wait_zero_the_follower_does_not_spin(self):
        session = self.session()
        client = self.client()
        follower = client.follow(session.id, session.head, wait=0, max_failures=0)

        def add_later():
            time.sleep(0.5)
            self.stub.say(session, "x")

        threading.Thread(target=add_later, daemon=True).start()
        event = next(iter(follower))
        self.assertEqual(event["seq"], session.head)
        self.assertTrue(self.time.sleeps)
        self.assertTrue(all(delay == 0.25 for delay in self.time.sleeps), self.time.sleeps)
        self.assertEqual((follower.failures, follower.connected), (0, True))
        self.assertGreater(len(self.seen("GET", "/events")), 1)

    def test_reconnects_after_a_connection_reset_without_losing_or_repeating(self):
        session = self.session()
        for number in range(5):
            self.stub.say(session, "c%d" % number)
        self.stub.fault("reset", "/events", "GET", count=2)
        retries = []
        follower = self.client().follow(session.id, 0, wait=0, limit=2, on_retry=lambda e, d, n: retries.append((type(e).__name__, n)),
                                        on_connected=lambda: retries.append("connected"))
        events = self.drain(follower, 6)
        self.assertEqual([e["seq"] for e in events], [1, 2, 3, 4, 5, 6])
        self.assertEqual(retries, [("AcpApiError", 1), ("AcpApiError", 2), "connected"])
        self.assertEqual(follower.reconnects, 1)
        afters = [p["query"]["after"] for p in self.seen("GET", "/events")]
        self.assertEqual(afters[:3], ["0", "0", "0"])  # the same cursor, asked again after each failure
        self.assertEqual(afters[3], "2")

    def test_midpoll_failures_keep_the_cursor(self):
        session = self.session()
        client = self.client()
        follower = client.follow(session.id, 0, wait=0, limit=1)
        got = [next(iter(follower))]
        self.stub.say(session, "later")
        self.stub.fault("cut", "/events", "GET")  # half a reply, then the connection closes
        self.stub.fault("status", "/events", "GET", status=502, body={"error": "bad gateway", "code": "bad_gateway"})
        gen = iter(follower)
        got.append(next(gen))
        self.assertEqual([e["seq"] for e in got], [1, 2])

    def test_an_answer_that_repeats_old_events_never_delivers_them_twice(self):
        session = self.session()
        for number in range(4):
            self.stub.say(session, "c%d" % number)
        self.stub.overlap = 3
        events = self.drain(self.client().follow(session.id, 0, wait=0, limit=2), 5)
        self.assertEqual([e["seq"] for e in events], [1, 2, 3, 4, 5])

    def test_backoff_bounds_cap_and_reset(self):
        session = self.session()
        self.stub.fault("reset", "/events", "GET", count=12)
        self.stub.say(session, "x")
        follower = self.client().follow(session.id, 0, wait=0, backoff_base=0.5, backoff_cap=4.0)
        self.drain(follower, 1)
        delays = self.time.sleeps
        self.assertEqual(len(delays), 12)
        for number, delay in enumerate(delays, start=1):
            step = min(4.0, 0.5 * 2 ** (number - 1))
            self.assertTrue(0.5 * step <= delay <= step, (number, delay, step))
        self.assertLessEqual(max(delays), 4.0)
        self.assertGreater(len({round(d, 6) for d in delays[-5:]}), 1, "no jitter")
        self.assertEqual(follower.failures, 0)
        # after a success the next failure starts from the base again
        self.time.sleeps.clear()
        self.stub.fault("reset", "/events", "GET")
        self.stub.say(session, "y")
        self.drain(follower, 1)
        self.assertTrue(0.25 <= self.time.sleeps[0] <= 0.5)

    def test_busy_host_is_waited_out_for_at_least_its_retry_after(self):
        session = self.session()
        self.stub.say(session, "x")
        self.stub.fault("status", "/events", "GET", status=503, body={"error": "busy", "code": "busy", "retry_after": 3})
        self.drain(self.client().follow(session.id, 0, wait=0), 2)
        self.assertGreaterEqual(self.time.sleeps[0], 3)

    def test_a_ninth_long_poll_gets_busy_and_the_follower_retries(self):
        session = self.session()
        self.stub.max_polls = 0
        client = self.client()
        with self.assertRaises(AcpApiError) as caught:
            client.events(session.id, 0, wait=1)
        self.assertEqual((caught.exception.status, caught.exception.code, caught.exception.retry_after), (503, "busy", 1))
        self.stub.max_polls = 8
        self.stub.fault("status", "/events", "GET", status=503, body={"error": "busy", "code": "busy", "retry_after": 1})
        self.stub.say(session, "x")
        self.drain(client.follow(session.id, 0, wait=1), 2)

    def test_refusals_a_retry_cannot_change_are_raised_at_once(self):
        session = self.session()
        cases = [(404, {"error": "no", "code": "not_found"}), (401, {"error": "no", "code": "unauthorized"}),
                 (400, {"error": "no", "code": "bad_cursor"}), (403, {"error": "no", "code": "forbidden"}),
                 (503, {"error": "no", "code": "acp_disabled"}), (503, {"error": "no", "code": "not_enrolled"})]
        for status, body in cases:
            with self.subTest(status=status, code=body["code"]):
                self.stub.fault("status", "/events", "GET", status=status, body=body)
                before = len(self.seen("GET", "/events"))
                with self.assertRaises(AcpApiError) as caught:
                    next(iter(self.client().follow(session.id, 0, wait=0)))
                self.assertEqual((caught.exception.status, caught.exception.code), (status, body["code"]))
                self.assertEqual(len(self.seen("GET", "/events")), before + 1)
        self.assertEqual(self.time.sleeps, [])

    def test_other_server_errors_are_retried(self):
        session = self.session()
        self.stub.say(session, "x")
        for status in (500, 502, 503, 504):
            self.stub.fault("status", "/events", "GET", status=status, body={"error": "x", "code": "internal"})
        self.drain(self.client().follow(session.id, 0, wait=0), 2)
        self.assertEqual(len(self.time.sleeps), 4)

    def test_max_failures_raises_the_last_error(self):
        session = self.session()
        self.stub.fault("reset", "/events", "GET", count=20)
        follower = self.client().follow(session.id, 0, wait=0, max_failures=3)
        with self.assertRaises(AcpApiError):
            next(iter(follower))
        self.assertEqual(len(self.time.sleeps), 3)
        self.assertEqual(follower.failures, 4)

    def test_deadline_ends_the_wait_with_a_timeout(self):
        session = self.session()
        self.stub.fault("reset", "/events", "GET", count=50)
        deadline = self.time.clock() + 10
        follower = self.client().follow(session.id, 0, wait=0, deadline=deadline, backoff_cap=4.0)
        with self.assertRaises(TimeoutError):
            next(iter(follower))
        self.assertLessEqual(self.time.clock(), deadline + 1e-9)
        self.assertGreaterEqual(self.time.clock(), deadline - 4.0)
        # a deadline already passed raises before any request
        before = len(self.seen("GET", "/events"))
        with self.assertRaises(TimeoutError):
            next(iter(self.client().follow(session.id, 0, deadline=self.time.clock() - 1)))
        self.assertEqual(len(self.seen("GET", "/events")), before)

    def test_deadline_shortens_the_long_poll(self):
        session = self.session()
        self.stub.say(session, "x")
        follower = self.real_client().follow(session.id, 1, wait=25, deadline=time.monotonic() + 3)
        with self.assertRaises(TimeoutError):
            list(follower)
        waits = [float(p["query"].get("wait", 0)) for p in self.seen("GET", "/events")]
        self.assertTrue(all(w <= 2.0 for w in waits), waits)

    def test_stop_ends_the_follower_quietly(self):
        session = self.session()
        for number in range(3):
            self.stub.say(session, "c%d" % number)
        follower = self.client().follow(session.id, 0, wait=0)
        seen = []
        for event in follower:
            seen.append(event["seq"])
            if len(seen) == 2:
                follower.stop()
        self.assertEqual(seen, [1, 2])

    def test_gap_fetches_the_transcript_and_continues_from_its_head(self):
        session = self.session()
        for number in range(10):
            self.stub.say(session, "c%d " % number)
        self.stub.trim(session, 6)  # tail 7
        follower = self.client().follow(session.id, 2, wait=0, limit=100)
        out = self.drain(follower, 2)
        self.assertEqual(out[0]["kind"], "resync")
        self.assertEqual((out[0]["head"], out[0]["tail"], out[0]["more"], out[0]["from"]), (12, 7, False, 2))
        self.assertEqual(out[1]["msg"]["params"]["update"]["content"]["text"], "c4 c5 c6 c7 c8 c9 ")
        self.assertEqual(follower.cursor, 12)
        self.assertEqual(follower.gaps, 1)
        self.stub.say(session, "fresh")
        more = self.drain(follower, 1)
        self.assertEqual([e["seq"] for e in more], [13])
        afters = [p["query"]["after"] for p in self.seen("GET", "/events")]
        self.assertEqual(afters, ["2", "12"])
        self.assertEqual(len(self.seen("GET", "/transcript")), 1)

    def test_a_hole_in_the_numbers_is_treated_as_a_gap(self):
        session = self.session()
        for number in range(5):
            self.stub.say(session, "c%d " % number)
        page = {"head": 6, "tail": 1, "gap": False, "epoch": 1, "state": "idle",
                "events": [dict(session.log[0]), dict(session.log[4])]}  # seq 1 then 5: 2 to 4 are missing
        self.stub.fault("status", "/events", "GET", status=200, body=page)
        follower = self.client().follow(session.id, 0, wait=0)
        out = self.drain(follower, 3)
        self.assertEqual(out[0]["seq"], 1)
        self.assertEqual(out[1]["kind"], "resync")
        self.assertEqual(follower.cursor, session.head)

    def test_gap_when_the_transcript_fetch_fails_is_retried(self):
        session = self.session()
        for number in range(6):
            self.stub.say(session, "c%d" % number)
        self.stub.trim(session, 4)
        self.stub.fault("reset", "/transcript", "GET", count=2)
        out = self.drain(self.client().follow(session.id, 0, wait=0), 2)
        self.assertEqual(out[0]["kind"], "resync")
        self.assertEqual(len(self.seen("GET", "/transcript")), 3)

    def test_malformed_events_are_refused(self):
        session = self.session()
        self.stub.fault("status", "/events", "GET", status=200, body={"head": 1, "tail": 1, "gap": False, "events": [{"kind": "x"}]})
        with self.assertRaises(AcpApiError):
            next(iter(self.client().follow(session.id, 0, wait=0)))

    def test_bad_after_is_refused_up_front(self):
        for bad in (-1, "0", None, 1.0):
            with self.assertRaises(ValueError):
                self.client().follow("0123456789abcdef", bad)


# -- the session helper ---------------------------------------------------------------------------------------------------

class SessionHelper(Base):
    def test_create_and_wait_state(self):
        self.stub.start_delay = 0.4
        client = self.real_client()
        session = Session.create(client, "test-acp", title="demo")
        self.assertEqual(session.state, "starting")
        started = time.monotonic()
        snap = session.wait_state("idle", timeout=10)
        self.assertEqual(snap["state"], "idle")
        self.assertGreaterEqual(time.monotonic() - started, 0.3)
        self.assertEqual(session.wait_state("idle", "parked", timeout=1)["state"], "idle")

    def test_wait_state_times_out_and_raises_on_failure(self):
        client = self.real_client()
        session = Session(client, self.stub.new_session().id)
        with self.assertRaises(TimeoutError) as caught:
            session.wait_state("idle", timeout=0.6)
        self.assertIn("starting", str(caught.exception))
        self.stub.fail_start = True
        failing = Session.create(client, "test-acp")
        with self.assertRaises(RuntimeError) as caught:
            failing.wait_state("idle", timeout=5)
        self.assertIn("auth_required", str(caught.exception))
        self.assertEqual(failing.wait_state("failed", timeout=5)["error"]["code"], "auth_required")

    def test_run_turn_returns_the_events_of_that_turn(self):
        client = self.real_client()
        session = Session(client, self.session().id)
        first = session.run_turn("one")
        kinds = [e["kind"] for e in first]
        self.assertEqual(kinds[0], "client")
        self.assertEqual(kinds[-1], "host")
        self.assertEqual(first[-1]["event"]["stop_reason"], "end_turn")
        text = "".join(e["msg"]["params"]["update"]["content"]["text"] for e in first if e["kind"] == "update")
        self.assertEqual(text, "echo: one")
        self.assertEqual([e["kind"] for e in first], ["client", "update", "update", "response", "host"])
        second = session.run_turn("two")
        self.assertEqual("".join(e["msg"]["params"]["update"]["content"]["text"] for e in second if e["kind"] == "update"), "echo: two")
        self.assertGreater(second[0]["seq"], first[-1]["seq"])
        self.assertEqual(session.cursor, second[-1]["seq"])

    def test_run_turn_answers_requests_through_the_callback(self):
        client = self.real_client()
        session = Session(client, self.session().id)
        seen = []

        def decide(event):
            seen.append(event["msg"]["id"])
            return {"option_id": "reject-once"}

        events = session.run_turn("ask now", on_request=decide)
        self.assertEqual(seen, ["a1"])
        self.assertTrue(any(e["kind"] == "request" for e in events))
        self.assertIn("rejected", "".join(e["msg"]["params"]["update"]["content"]["text"] for e in events if e["kind"] == "update"))
        self.assertTrue(any(e["kind"] == "host" and e["event"]["type"] == "request_resolved" for e in events))

    def test_run_turn_without_a_callback_leaves_the_request_pending_until_the_limit(self):
        client = self.real_client()
        session = Session(client, self.session().id)
        with self.assertRaises(TimeoutError):
            session.run_turn("ask now", timeout=1.0)
        self.assertEqual(self.stub.sessions[session.id].state, "requires_action")
        self.assertEqual(len(session.snapshot()["pending"]), 1)
        session.cancel()

    def test_cancel_through_the_helper_ends_a_turn_cancelled(self):
        client = self.real_client()
        session = Session(client, self.session().id)
        threading.Timer(0.4, session.cancel).start()
        events = session.run_turn("slow one", timeout=10)
        self.assertEqual(events[-1]["event"]["stop_reason"], "cancelled")

    def test_wait_for_and_its_timeout(self):
        client = self.real_client()
        stub_session = self.session()
        session = Session(client, stub_session.id)
        threading.Timer(0.3, self.stub.say, (stub_session, "needle")).start()
        event = session.wait_for(lambda e: "needle" in json.dumps(e), timeout=10, wait=1)
        self.assertEqual(event["seq"], stub_session.head)
        self.assertEqual(session.cursor, event["seq"])
        with self.assertRaises(TimeoutError):
            session.wait_for(lambda e: False, timeout=0.8, wait=0.3)

    def test_wrappers_pass_the_id(self):
        client = self.real_client()
        session = Session(client, self.session().id)
        session.attach("me")
        session.set_mode("plan")
        session.set_config_option("model", "smart")
        session.cancel()
        self.assertEqual(session.transcript()["head"], self.stub.sessions[session.id].head)
        self.assertEqual(session.close()["state"], "parked")
        self.assertTrue(session.delete()["deleted"])
        with self.assertRaises(ValueError):
            Session(client, "bad")


# -- files ------------------------------------------------------------------------------------------------------------------

class Files(Base):
    def test_download_checks_the_end_marker(self):
        session = self.session()
        out = self.dir / "work.tar"
        size = self.real_client().files(session.id, out)
        self.assertEqual(size, out.stat().st_size)
        with tarfile.open(out) as archive:
            self.assertEqual(archive.extractfile("hello.txt").read(), b"hello from the work directory\n")
        self.assertEqual([p.name for p in self.dir.iterdir() if p.name.endswith(".part")], [])

    def test_a_stream_cut_before_the_end_marker_is_a_failure_and_leaves_no_file(self):
        session = self.session()
        out = self.dir / "cut.tar"
        self.stub.tar_cut = True
        with self.assertRaises(AcpApiError) as caught:
            self.real_client().files(session.id, out)
        self.assertIn("ended early", str(caught.exception))
        self.assertFalse(out.exists())
        self.assertEqual([p.name for p in self.dir.iterdir() if "cut.tar" in p.name], [])

    def test_a_failed_download_does_not_replace_an_existing_file(self):
        session = self.session()
        out = self.dir / "keep.tar"
        out.write_bytes(b"old")
        self.stub.tar_cut = True
        with self.assertRaises(AcpApiError):
            self.real_client().files(session.id, out)
        self.assertEqual(out.read_bytes(), b"old")

    def test_wrong_content_type_and_unknown_session(self):
        session = self.session()
        self.stub.tar_type = "text/html"
        with self.assertRaises(AcpApiError) as caught:
            self.real_client().files(session.id, self.dir / "x.tar")
        self.assertIn("application/x-tar", str(caught.exception))
        with self.assertRaises(AcpApiError) as caught:
            self.real_client().files("0123456789abcdef", self.dir / "y.tar")
        self.assertEqual((caught.exception.status, caught.exception.code), (404, "not_found"))
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["token"])

    def test_size_limit(self):
        session = self.session()
        with self.assertRaises(ApiErrorBase):
            self.real_client().files(session.id, self.dir / "big.tar", max_bytes=100)
        self.assertFalse((self.dir / "big.tar").exists())


ApiErrorBase = jobclient.ApiError


# -- safety rules ------------------------------------------------------------------------------------------------------------

class Safety(Base):
    def test_only_loopback_unless_allowed(self):
        for url in ("http://192.0.2.1:8765", "http://example.invalid:80", "http://10.0.0.5:1"):
            with self.assertRaises(ValueError):
                AcpClient(url, token="t" * 20)
        AcpClient("http://192.0.2.1:8765", token="t" * 20, allow_remote=True)
        AcpClient("http://localhost:8765", token="t" * 20)
        AcpClient("http://[::1]:8765", token="t" * 20)
        for bad in ("https://127.0.0.1:1", "http://127.0.0.1:1/path", "http://127.0.0.1:1?x=1", "ftp://127.0.0.1"):
            with self.assertRaises(ValueError):
                AcpClient(bad, token="t" * 20)

    def test_token_rules_and_it_is_never_in_repr(self):
        for bad in ("", "two\nlines", "a\rb"):
            with self.assertRaises(ValueError):
                AcpClient(self.stub.url, token=bad)
        client = self.client()
        self.assertNotIn(self.stub.token, repr(client))
        self.assertNotIn(self.stub.token, str(vars(client).get("url")))

    def test_redirects_are_not_followed_so_the_token_goes_to_one_host(self):
        self.stub.fault("status", "/harnesses", "GET", status=302, body={"error": "moved", "code": "moved"},
                        headers={"Location": "http://127.0.0.1:9/elsewhere"})
        with self.assertRaises(AcpApiError) as caught:
            self.client().harnesses()
        self.assertEqual(caught.exception.status, 302)
        self.assertEqual(len(self.seen("GET", "/harnesses")), 1)

    def test_proxy_variables_are_ignored(self):
        with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9", "no_proxy": ""}):
            self.assertEqual(self.client().harnesses()["backend"], "app")

    def test_connection_refused_is_an_api_error_without_status(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        client = AcpClient(f"http://127.0.0.1:{port}", token="t" * 20, client_id=CLIENT)
        with self.assertRaises(AcpApiError) as caught:
            client.harnesses()
        self.assertIsNone(caught.exception.status)
        self.assertNotIn("t" * 20, str(caught.exception))

    def test_is_transient_classification(self):
        mk = lambda status, code=None: AcpApiError(status, "x", {"code": code} if code else None)
        for error in (TimeoutError(), mk(None), mk(500), mk(502), mk(503, "busy"), mk(504)):
            self.assertTrue(acpclient.is_transient(error), error)
        for error in (mk(400), mk(401), mk(403), mk(404), mk(409), mk(413), mk(422), mk(503, "acp_disabled"), mk(503, "not_enrolled"),
                      ValueError("x")):
            self.assertFalse(acpclient.is_transient(error), error)

    def test_client_id_file_is_made_once_private_and_stable(self):
        path = self.dir / "sub" / "client-id"
        first = acpclient.load_client_id(str(path))
        self.assertRegex(first, r"^[A-Za-z0-9_-]{16,64}$")
        self.assertEqual(acpclient.load_client_id(str(path)), first)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        path.write_text("bad id\n")
        self.assertNotEqual(acpclient.load_client_id(str(path)), "bad id")


# -- the readable view -----------------------------------------------------------------------------------------------------------

def update_event(seq, **update):
    return {"seq": seq, "kind": "update", "msg": {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "s", "update": update}}}


class MadeSessions(Base):
    """What a test that makes tasks on a real host leaves behind: the client keeps the ids of the sessions it made and deletes exactly those, on every
    way out (docs/TESTING.md, "Tests that make tasks on the real host"): after a lost reply, a refused create, another phone's control, a failing
    delete and Ctrl-C."""

    def test_it_deletes_what_it_made_and_nothing_else(self):
        strangers = [self.session(), self.session()]  # made by someone else, same title and harness: never ours
        client = self.client()
        mine = sorted(client.create("test-acp", title="t")["id"] for _ in range(2))
        self.assertEqual(client.made(), mine)
        outcome = client.delete_made()
        self.assertEqual((outcome["deleted"], outcome["left"]), (mine, {}))
        self.assertEqual(sorted(self.stub.sessions), sorted(s.id for s in strangers))
        self.assertEqual((client.made(), client.unconfirmed()), ([], 0))
        self.assertEqual(client.delete_made(), {"deleted": [], "left": {}}, "nothing owed: no request is made")
        self.assertEqual(len(self.seen("POST", "/delete")), 2)

    def test_a_delete_the_host_confirmed_strikes_the_id(self):
        client = self.client()
        one, two = client.create("test-acp")["id"], client.create("test-acp")["id"]
        client.attach(one)
        client.delete(one)
        self.assertEqual(client.made(), [two])

    def test_a_refused_create_leaves_nothing_owed(self):
        client = self.client()
        with self.assertRaises(AcpApiError):
            client.create("nonsense")
        self.assertEqual((client.made(), client.unconfirmed()), ([], 0))
        before = len(self.stub.requests)
        self.assertEqual(client.delete_made(), {"deleted": [], "left": {}})
        self.assertEqual(len(self.stub.requests), before)

    def test_a_create_whose_answers_were_all_lost_is_found_again_by_its_key_and_deleted(self):
        self.stub.fault("lose_reply", "/sessions", "POST", count=2)
        client = self.client()
        with self.assertRaises(AcpApiError):
            client.create("test-acp", title="lost", attempts=2)
        self.assertEqual((len(self.stub.sessions), client.made(), client.unconfirmed()), (1, [], 1))
        outcome = client.delete_made()
        self.assertEqual((len(outcome["deleted"]), outcome["left"]), (1, {}))
        self.assertEqual((self.stub.sessions, client.unconfirmed()), ({}, 0))
        posts = self.seen("POST", "/sessions")
        self.assertEqual(len({p["headers"]["Idempotency-Key"] for p in posts}), 1, "the same key every time")

    def test_a_create_that_never_reached_the_host_leaves_no_session_when_the_sweep_asks_again(self):
        self.stub.fault("reset", "/sessions", "POST", count=2)
        client = self.client()
        with self.assertRaises(AcpApiError):
            client.create("test-acp", attempts=2)
        self.assertEqual(len(self.stub.sessions), 0)
        outcome = client.delete_made()  # the host makes it now, and it is deleted at once
        self.assertEqual((len(outcome["deleted"]), outcome["left"], self.stub.sessions), (1, {}, {}))

    def test_ctrl_c_during_a_create_keeps_the_key_and_the_sweep_deletes_the_session(self):
        client = self.client()
        real = client._post_create

        def interrupted(key, body, attempts):
            real(key, body, attempts)  # the host handled it ...
            raise KeyboardInterrupt  # ... and the reply never came back to the caller

        with mock.patch.object(client, "_post_create", interrupted):
            with self.assertRaises(KeyboardInterrupt):
                client.create("test-acp")
        self.assertEqual((len(self.stub.sessions), client.made(), client.unconfirmed()), (1, [], 1))
        self.assertEqual(len(client.delete_made()["deleted"]), 1)
        self.assertEqual(self.stub.sessions, {})

    def test_a_session_another_phone_took_over_is_taken_back_and_deleted(self):
        client = self.client()
        sid = client.create("test-acp")["id"]
        self.client(client_id=OTHER).attach(sid)
        self.assertEqual(client.delete_made(), {"deleted": [sid], "left": {}})
        self.assertEqual(self.stub.sessions, {})
        self.assertEqual([r["body"]["client"] for r in self.seen("POST", "/attach")], [OTHER, CLIENT])

    def test_a_session_the_host_no_longer_knows_counts_as_deleted(self):
        client = self.client()
        sid = client.create("test-acp")["id"]
        self.stub.sessions.pop(sid)
        self.assertEqual(client.delete_made(), {"deleted": [sid], "left": {}})
        self.assertEqual(client.made(), [])

    def test_a_delete_that_keeps_failing_is_tried_attempts_times_reported_and_kept(self):
        client = self.client()
        sid = client.create("test-acp")["id"]
        self.stub.fault("status", "/delete", "POST", count=3, status=500, body={"error": "boom", "code": "boom"})
        outcome = client.delete_made(attempts=3)
        self.assertEqual(outcome["deleted"], [])
        self.assertEqual(list(outcome["left"]), [sid])
        self.assertIn("500", outcome["left"][sid])
        self.assertEqual(len(self.seen("POST", "/delete")), 3)
        self.assertEqual(client.made(), [sid], "still owed")
        self.assertEqual(client.delete_made()["deleted"], [sid], "the next sweep finishes it")

    def test_a_transient_failure_of_the_delete_is_retried(self):
        client = self.client()
        sid = client.create("test-acp")["id"]
        self.stub.fault("reset", "/delete", "POST")
        self.assertEqual(client.delete_made(), {"deleted": [sid], "left": {}})
        self.assertEqual(len(self.seen("POST", "/delete")), 2)

    def test_import_and_fork_replies_are_recorded_too(self):
        client = self.client()
        with mock.patch.object(client, "acall", return_value={"id": "1" * 16, "state": "parked"}):
            client.import_session("test-acp", "harness-session")
        with mock.patch.object(client, "acall", return_value={"id": "2" * 16, "state": "parked"}):
            client.fork("0" * 16)
        self.assertEqual(client.made(), ["1" * 16, "2" * 16])
        with mock.patch.object(client, "acall", return_value={"error": "no id"}):
            client.fork("0" * 16)
        self.assertEqual(len(client.made()), 2, "a reply without a valid id is not recorded")
        self.assertEqual(client.delete_made(), {"deleted": ["1" * 16, "2" * 16], "left": {}}, "the host does not know them: 404 is done")

    def test_ctrl_c_during_the_sweep_does_not_skip_the_rest_and_is_raised_at_the_end(self):
        client = self.client()
        for _ in range(3):
            client.create("test-acp")
        real, calls = client._delete_owned, []

        def cut_once(session_id, attempts):
            calls.append((session_id, attempts))
            if len(calls) == 1:
                raise KeyboardInterrupt
            return real(session_id, attempts)

        with mock.patch.object(client, "_delete_owned", cut_once):
            with self.assertRaises(KeyboardInterrupt):
                client.delete_made(attempts=3)
        self.assertEqual(self.stub.sessions, {}, "every session was deleted")
        self.assertEqual(client.made(), [])
        self.assertEqual([attempts for _, attempts in calls], [3, 1, 1, 1], "after the interrupt each remaining delete is tried once")
        self.assertEqual(calls[0][0], calls[1][0], "the interrupted one is tried again")

    def test_a_second_ctrl_c_ends_the_sweep_at_once_and_the_rest_stays_owed(self):
        client = self.client()
        ids = sorted(client.create("test-acp")["id"] for _ in range(3))

        def always_cut(session_id, attempts):
            raise KeyboardInterrupt

        with mock.patch.object(client, "_delete_owned", always_cut):
            with self.assertRaises(KeyboardInterrupt):
                client.delete_made()
        self.assertEqual(client.made(), ids)
        self.assertEqual(len(self.stub.sessions), 3)
        self.assertEqual(client.delete_made()["deleted"], ids, "a later sweep (the caller's message names the ids) finishes the job")

    def test_an_interrupt_between_the_answer_and_the_record_loses_nothing(self):
        client = self.client()
        client._made = InterruptOnce()
        with self.assertRaises(KeyboardInterrupt):
            client.create("test-acp")  # the host answered; the id was not yet recorded
        self.assertEqual((len(self.stub.sessions), client.made(), client.unconfirmed()), (1, [], 1), "the key is still held")
        self.assertEqual(len(client.delete_made()["deleted"]), 1)
        self.assertEqual((self.stub.sessions, client.unconfirmed()), ({}, 0))

    def test_recovery_survives_an_interrupt_at_its_own_handoff(self):
        self.stub.fault("lose_reply", "/sessions", "POST", count=2)
        client = self.client()
        with self.assertRaises(AcpApiError):
            client.create("test-acp", attempts=2)
        client._made = InterruptOnce()
        with self.assertRaises(KeyboardInterrupt):
            client.delete_made()  # cut at the record, tried again, finished; the interrupt is raised at the end
        self.assertEqual((self.stub.sessions, client.made(), client.unconfirmed()), ({}, [], 0))

    def test_a_signal_while_an_import_or_fork_is_on_the_wire_waits_and_the_id_is_recorded(self):
        client = self.client()
        before = signal.getsignal(signal.SIGINT)

        def answered(method, path, body=None, timeout=120, **kwargs):
            self.assertEqual(timeout, acpclient.LONG_OPERATION_TIMEOUT)
            signal.raise_signal(signal.SIGINT)  # Ctrl-C while the host works on the request
            return {"id": "1" * 16 if path.endswith("/import") else "2" * 16, "state": "parked"}

        for call, expected in ((lambda: client.import_session("test-acp", "harness-session"), "1" * 16), (lambda: client.fork("0" * 16), "2" * 16)):
            with mock.patch.object(client, "acall", side_effect=answered), contextlib.redirect_stderr(io.StringIO()) as err:
                with self.assertRaises(KeyboardInterrupt):
                    call()
            self.assertIn(expected, client.made())
            self.assertIn("interrupt noted", err.getvalue())
            self.assertIs(signal.getsignal(signal.SIGINT), before, "the caller's handler is back")
        self.assertEqual(client.made(), ["1" * 16, "2" * 16])

    def test_a_second_signal_stops_the_wait_and_the_handler_is_restored(self):
        client = self.client()
        before = signal.getsignal(signal.SIGINT)

        def answered(method, path, body=None, timeout=120, **kwargs):
            signal.raise_signal(signal.SIGINT)
            signal.raise_signal(signal.SIGINT)  # the user will not wait
            return {"id": "1" * 16, "state": "parked"}

        with mock.patch.object(client, "acall", side_effect=answered), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                client.import_session("test-acp", "harness-session")
        self.assertEqual(client.made(), [])
        self.assertIs(signal.getsignal(signal.SIGINT), before)

    def test_an_attach_that_answers_404_is_not_a_delete_with_or_without_auto_attach(self):
        def not_found(session_id, name=None):
            raise AcpApiError(404, "no such session", {"code": "not_found"})  # the Linux backend does this while another delete is under way

        for auto_attach in (False, True):
            with self.subTest(auto_attach=auto_attach):
                client = self.client(auto_attach=auto_attach)
                sid = client.create("test-acp")["id"]
                self.client(client_id=OTHER).attach(sid)  # another phone controls it, so the first delete is refused
                with mock.patch.object(client, "attach", not_found):
                    outcome = client.delete_made(attempts=2)
                self.assertEqual((outcome["deleted"], list(outcome["left"]), client.made()), ([], [sid], [sid]))
                self.assertIn(sid, self.stub.sessions, "the session is still there: nothing was reported deleted")
                self.assertEqual(client.delete_made()["deleted"], [sid], "the real attach and delete finish it")

    def test_a_404_from_the_attach_inside_the_public_delete_does_not_strike_the_id(self):
        client = self.client(auto_attach=True)
        sid = client.create("test-acp")["id"]
        self.client(client_id=OTHER).attach(sid)
        with mock.patch.object(client, "attach", side_effect=AcpApiError(404, "no such session", {"code": "not_found"})):
            with self.assertRaises(AcpApiError) as caught:
                client.delete(sid)
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(client.made(), [sid], "the 404 came from the attach: the delete route was never asked")

    def test_recovery_cut_after_the_key_is_dropped_is_not_a_crash_and_the_sweep_goes_on(self):
        self.stub.fault("lose_reply", "/sessions", "POST", count=2)
        client = self.client()
        with self.assertRaises(AcpApiError):
            client.create("test-acp", attempts=2)
        other = client.create("test-acp")["id"]  # a second session of this client: the sweep must still reach it
        client._unconfirmed = InterruptAfterRemove(client._unconfirmed)
        with self.assertRaises(KeyboardInterrupt):
            client.delete_made()  # cut right after the key went: tried again, nothing left to recover, then every id is deleted
        self.assertEqual((self.stub.sessions, client.made(), client.unconfirmed()), ({}, [], 0))
        self.assertNotIn(other, self.stub.sessions)

    def test_a_signal_during_the_handler_swap_waits_and_leaves_no_handler_replaced(self):
        before = {n: signal.getsignal(n) for n in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}

        def as_ctrl_c(number, frame):
            raise KeyboardInterrupt(signal.Signals(number).name)  # what runner_common installs: a regression shows as a failure, not a dead test run

        real, sent = signal.signal, []

        def swapping(number, handler):
            old = real(number, handler)
            if not sent and handler is not as_ctrl_c and number == signal.SIGINT:
                sent.append(number)
                signal.raise_signal(signal.SIGTERM)  # arrives after the SIGINT handler was replaced and before the SIGTERM one
            return old

        client = self.client()
        try:
            real(signal.SIGTERM, as_ctrl_c)
            real(signal.SIGHUP, as_ctrl_c)
            with mock.patch.object(signal, "signal", swapping), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(KeyboardInterrupt) as caught:
                    with mock.patch.object(client, "acall", return_value={"id": "1" * 16, "state": "parked"}):
                        client.import_session("test-acp", "harness-session")
            self.assertEqual(str(caught.exception), "SIGTERM", "the signal waited for the swap, was held, and is raised after the id was recorded")
            self.assertEqual(client.made(), ["1" * 16])
            self.assertIs(signal.getsignal(signal.SIGINT), before[signal.SIGINT], "no temporary handler is left installed")
            self.assertIs(signal.getsignal(signal.SIGTERM), as_ctrl_c)
            self.assertIs(signal.getsignal(signal.SIGHUP), as_ctrl_c)
        finally:
            for number, handler in before.items():
                real(number, handler)


class InterruptOnce(dict):
    """A record that is cut by Ctrl-C the first time something is written to it, before the write."""

    armed = True

    def __setitem__(self, key, value):
        if self.armed:
            self.armed = False
            raise KeyboardInterrupt
        super().__setitem__(key, value)


class InterruptAfterRemove(dict):
    """A table that loses Ctrl-C right after the first key is removed from it."""

    armed = True

    def pop(self, key, *default):
        value = super().pop(key, *default)
        if self.armed:
            self.armed = False
            raise KeyboardInterrupt
        return value


class Rendering(unittest.TestCase):
    def render(self, events, **kwargs):
        out = io.StringIO()
        renderer = Renderer(out, "0123456789abcdef", **kwargs)
        for event in events:
            renderer.feed(event)
        renderer.end_text()
        return out.getvalue()

    def test_message_text_streams_on_one_line(self):
        chunk = lambda n, text: update_event(n, sessionUpdate="agent_message_chunk", messageId="m", content={"type": "text", "text": text})
        self.assertEqual(self.render([chunk(1, "Hel"), chunk(2, "lo "), chunk(3, "world\nnext")]), "Hello world\nnext\n")

    def test_thoughts_user_text_and_switching_kinds(self):
        events = [update_event(1, sessionUpdate="agent_thought_chunk", content={"type": "text", "text": "hmm"}),
                  update_event(2, sessionUpdate="agent_message_chunk", content={"type": "text", "text": "ok"}),
                  update_event(3, sessionUpdate="user_message_chunk", content={"type": "text", "text": "q"})]
        self.assertEqual(self.render(events), "(thinking) hmm\nok\nyou> q\n")
        self.assertEqual(self.render(events, show_thoughts=False), "ok\nyou> q\n")

    def test_tool_calls_show_title_kind_and_status(self):
        events = [update_event(1, sessionUpdate="tool_call", toolCallId="t1", title="Edit x", kind="edit", status="pending",
                               content=[{"type": "diff", "path": "/x", "oldText": "a\n", "newText": "a\nb\n"}]),
                  update_event(2, sessionUpdate="tool_call_update", toolCallId="t1", status="in_progress"),
                  update_event(3, sessionUpdate="tool_call_update", toolCallId="t1", status="completed",
                               content=[{"type": "content", "content": {"type": "text", "text": "l1\nl2"}}]),
                  update_event(4, sessionUpdate="tool_call_update", toolCallId="unknown", status="failed")]
        self.assertEqual(self.render(events), "[tool] Edit x (edit) pending\n    diff /x (1 -> 2 lines)\n[tool] Edit x in_progress\n"
                                              "[tool] Edit x completed\n    | l1\n    | l2\n[tool] unknown failed\n")

    def test_plan_mode_config_usage_title_and_unknown(self):
        events = [update_event(1, sessionUpdate="plan", entries=[{"content": "a", "priority": "medium", "status": "completed"},
                                                                  {"content": "b", "priority": "medium", "status": "in_progress"},
                                                                  {"content": "c", "priority": "medium", "status": "pending"}]),
                  update_event(2, sessionUpdate="current_mode_update", currentModeId="plan"),
                  update_event(3, sessionUpdate="config_option_update", configOptions=[{"id": "model", "currentValue": "smart"}]),
                  update_event(4, sessionUpdate="usage_update", used=5, size=100, cost={"amount": 0.5, "currency": "USD"}),
                  update_event(5, sessionUpdate="session_info_update", title="T"),
                  update_event(6, sessionUpdate="x_unknown")]
        self.assertEqual(self.render(events), "[plan]\n  [x] a\n  [>] b\n  [ ] c\n[mode] plan\n[config] model=smart\n[usage] 5/100 0.5 USD\n[title] T\n[update x_unknown]\n")

    def test_permission_request_shows_options_and_how_to_answer(self):
        event = {"seq": 5, "kind": "request", "msg": {"jsonrpc": "2.0", "id": "a7", "method": "session/request_permission", "params": {
            "toolCall": {"toolCallId": "t", "title": "rm -rf build", "kind": "execute"},
            "options": [{"optionId": "allow-once", "name": "Allow", "kind": "allow_once"}, {"optionId": "reject-once", "name": "No", "kind": "reject_once"}]}}}
        self.assertEqual(self.render([event]), "[REQUEST a7] permission: rm -rf build (execute)\n  options: allow-once (allow_once), reject-once (reject_once)\n"
                                               "  answer: acpclient.py answer 0123456789abcdef a7 <option> | --cancel\n")

    def test_elicitation_request(self):
        event = {"seq": 5, "kind": "request", "msg": {"jsonrpc": "2.0", "id": "a2", "method": "elicitation/create", "params": {
            "message": "Name?", "requestedSchema": {"type": "object", "properties": {"n": {"type": "string", "title": "Name"}}, "required": ["n"]}}}}
        text = self.render([event])
        self.assertIn("[REQUEST a2] question: Name?", text)
        self.assertIn("field n*: string (Name)", text)
        self.assertIn("--accept --content", text)

    def test_url_elicitation_request(self):
        event = {"seq": 5, "kind": "request", "msg": {"jsonrpc": "2.0", "id": "a3", "method": "elicitation/create", "params": {
            "mode": "url", "message": "Sign in to continue", "url": "https://auth.example.com/device?code=FAKE",
            "elicitationId": "e1"}}}
        text = self.render([event])
        self.assertIn("[REQUEST a3] sign-in link: Sign in to continue", text)
        self.assertIn("open in a browser: https://auth.example.com/device?code=FAKE", text)
        self.assertIn("--accept (you opened it)", text)

    def test_client_response_host_and_resync_events(self):
        events = [{"seq": 1, "kind": "client", "client": "c", "msg": {"jsonrpc": "2.0", "id": "p", "method": "session/prompt",
                                                                     "params": {"prompt": [{"type": "text", "text": "hi"}, {"type": "image", "data": "x"}]}}},
                  {"seq": 2, "kind": "client", "client": "c", "msg": {"jsonrpc": "2.0", "method": "session/cancel", "params": {}}},
                  {"seq": 3, "kind": "response", "msg": {"jsonrpc": "2.0", "id": "p", "result": {"stopReason": "end_turn"}}},
                  {"seq": 4, "kind": "response", "msg": {"jsonrpc": "2.0", "id": "q", "error": {"code": -32000, "message": "auth"}}},
                  {"seq": 5, "kind": "host", "event": {"type": "turn_ended", "request_id": "p", "stop_reason": "cancelled"}},
                  {"seq": 6, "kind": "host", "event": {"type": "parked", "why": "idle"}},
                  {"seq": 7, "kind": "host", "event": {"type": "adapter_started", "epoch": 2, "pid_alive": True}},
                  {"kind": "resync", "head": 40, "tail": 10, "more": True, "from": 3}]
        self.assertEqual(self.render(events), "you> hi [image]\n[cancel requested]\n[response error -32000] auth\n[turn ended: cancelled]\n"
                                              "[host] parked why=idle\n[host] adapter_started epoch=2 pid_alive=true\n"
                                              "[resync] missed events were trimmed; showing the transcript up to seq 40 (older items omitted)\n")

    def test_turn_ended_helper(self):
        self.assertEqual(acpclient.turn_ended({"kind": "host", "event": {"type": "turn_ended", "stop_reason": "refusal"}}), "refusal")
        self.assertIsNone(acpclient.turn_ended({"kind": "host", "event": {"type": "parked"}}))
        self.assertIsNone(acpclient.turn_ended({"kind": "update"}))

    def test_format_snapshot(self):
        snap = {"id": "0123456789abcdef", "harness": "omp", "state": "requires_action", "attention": "permission", "title": "T", "head": 9,
                "tail": 1, "epoch": 2, "updated": 990.0, "controller": {"client": "c", "name": "Pixel"}, "turn": {"seq": 4},
                "last_turn": {"stop_reason": "end_turn", "seconds": 3.2}, "pending": [{"request_id": "a1", "kind": "permission"}],
                "error": {"code": "x", "message": "y"}, "queue_reason": "device_busy"}
        text = acpclient.format_snapshot(snap, now=1000.0)
        for part in ("requires_action  needs you: permission", '"T"', "updated 10s ago", "controller: Pixel", "turn running since seq 4",
                     "last turn: end_turn in 3.2 s", "pending a1: permission", "error: x: y", "waiting: device_busy"):
            self.assertIn(part, text)


# -- the command line ---------------------------------------------------------------------------------------------------------

class CommandLine(Base):
    def run_cli(self, *args, expect=0, stdin_none=True):
        out, err = io.StringIO(), io.StringIO()
        code = acpclient.main(["--url", self.stub.url, "--token-file", str(self.token_file), "--client-id-file", str(self.dir / "cid"),
                               *args], out=out, err=err)
        self.assertEqual(code, expect, f"{args}: stdout {out.getvalue()!r} stderr {err.getvalue()!r}")
        self.assertNotIn(self.stub.token, out.getvalue() + err.getvalue(), "the token must never be printed")
        return out.getvalue(), err.getvalue()

    def test_harnesses_readable_and_json(self):
        out, _ = self.run_cli("harnesses")
        self.assertIn("backend: app", out)
        self.assertIn("test-acp", out)
        self.assertIn("omp              unavailable (adapter not staged yet)", out)
        data = json.loads(self.run_cli("harnesses", "--json")[0])
        self.assertEqual(data["backend"], "app")
        self.assertEqual(json.loads(self.run_cli("health")[0])["ok"], True)

    def test_create_list_show(self):
        out, _ = self.run_cli("create", "test-acp", "--title", "T", "--config", "mode=plan", "--config", "verbose=true", "--no-forms",
                              "--no-boolean", "--key", "cli-key-0123456789")
        session_id = out.split()[0]
        body = self.seen("POST", "/sessions")[0]["body"]
        self.assertEqual(body["config"], {"mode": "plan", "verbose": True})
        self.assertEqual(body["features"], {"elicitation_form": False, "boolean_options": False})
        self.assertIn("(replayed)", self.run_cli("create", "test-acp", "--title", "T", "--config", "mode=plan", "--config", "verbose=true",
                                                 "--no-forms", "--no-boolean", "--key", "cli-key-0123456789")[0])
        self.stub.make_ready(self.stub.sessions[session_id])
        listing = self.run_cli("list")[0]
        self.assertIn(session_id, listing)
        self.assertIn("idle", listing)
        self.assertEqual(json.loads(self.run_cli("list", "--json")[0])[0]["id"], session_id)
        shown = self.run_cli("show", session_id)[0]
        self.assertIn(f"{session_id}  test-acp  idle", shown)
        self.assertEqual(json.loads(self.run_cli("show", session_id, "--json")[0])["id"], session_id)

    def test_prompt_follow_shows_the_turn_and_exits_by_how_it_ended(self):
        session = self.session()
        out, err = self.run_cli("prompt", session.id, "hello", "there", "--follow")
        self.assertIn("you> hello there", out)
        self.assertIn("echo: hello there", out)
        self.assertIn("[turn ended: end_turn]", out)
        self.assertEqual(json.loads(err.strip().splitlines()[0])["replayed"], False)

    def test_prompt_follow_exits_4_when_the_turn_is_cancelled(self):
        session = self.session()
        threading.Timer(0.5, lambda: self.real_client().cancel(session.id)).start()
        out, _ = self.run_cli("prompt", session.id, "slow", "please", "--follow", expect=4)
        self.assertIn("[turn ended: cancelled]", out)

    def test_prompt_without_follow_prints_the_reply_and_blocks_come_from_image_and_link(self):
        session = self.session()
        image = self.dir / "pic.png"
        image.write_bytes(b"\x89PNG")
        reply = json.loads(self.run_cli("prompt", session.id, "see", "--link", "file:///a/b.txt")[0])
        self.assertTrue(reply["accepted"])
        blocks = self.seen("POST", "/rpc")[0]["body"]["params"]["prompt"]
        self.assertEqual(blocks, [{"type": "text", "text": "see"}, {"type": "resource_link", "uri": "file:///a/b.txt", "name": "b.txt"}])
        self.run_cli("cancel", session.id)
        deadline = time.monotonic() + 5
        while self.stub.sessions[session.id].state != "idle" and time.monotonic() < deadline:
            time.sleep(0.02)
        _, err = self.run_cli("prompt", session.id, "--image", str(image), expect=1)  # an image block: the stub refuses it (400)
        self.assertIn("no such content", err)
        _, err = self.run_cli("prompt", session.id, "--image", str(self.dir / "token"), expect=1)
        self.assertIn("not an image", err)

    def test_follow_json_is_one_event_per_line_and_until_turn_end(self):
        session = self.session()
        self.real_client().prompt(session.id, "hello")
        out, _ = self.run_cli("follow", session.id, "--json", "--after", "0", "--until-turn-end", "--timeout", "10")
        events = [json.loads(line) for line in out.strip().splitlines()]
        self.assertEqual([e["seq"] for e in events], list(range(1, len(events) + 1)))
        self.assertEqual(events[-1]["event"]["stop_reason"], "end_turn")

    def test_follow_until_turn_end_waits_for_the_next_turn_and_not_the_last_one(self):
        session = self.session()
        client = self.real_client()
        client.prompt(session.id, "first")
        deadline = time.monotonic() + 5
        while self.stub.sessions[session.id].state != "idle" and time.monotonic() < deadline:
            time.sleep(0.02)
        threading.Timer(0.5, lambda: client.prompt(session.id, "second")).start()
        out, _ = self.run_cli("follow", session.id, "--until-turn-end", "--timeout", "10")
        self.assertIn("echo: second", out)
        self.assertNotIn("echo: first", out)

    def wait_idle(self, session, seconds=5):
        deadline = time.monotonic() + seconds
        while self.stub.sessions[session.id].state != "idle" and time.monotonic() < deadline:
            time.sleep(0.02)

    def keep_history_in_the_transcript(self, session):
        """The host's compaction keeps the older turns in the transcript after the live log is trimmed past them (docs/ACP.md section 5);
        the stub's trim drops them, so the transcript answer gets the events from before now back."""
        old = json.loads(json.dumps(session.log))
        original = self.stub.transcript

        def with_history(target, before, limit):
            page = original(target, before, limit)
            have = {event["seq"] for event in page["events"]}
            page["events"] = [event for event in old if event["seq"] not in have] + page["events"]
            return page

        self.stub.transcript = with_history

    def force_a_gap(self, session, trim_at, cancel_at, client):
        """The first events poll of the CLI is held; the log is trimmed past its cursor meanwhile (a gap, healed from the transcript); the
        running turn is cancelled once the follower has resynced."""
        self.stub.fault("hold", "/events", "GET", seconds=1.2)
        threading.Timer(trim_at, lambda: self.stub.trim(session, session.head - 1)).start()
        threading.Timer(cancel_at, lambda: client.cancel(session.id)).start()

    def test_prompt_follow_ignores_an_older_turn_that_a_gap_replays(self):
        # A prior turn ended end_turn; the transcript that heals the gap still holds it. The old code exited 0 on that replayed end while
        # the new turn was still running (and then cancelled).
        session = self.session()
        client = self.real_client()
        client.prompt(session.id, "first")
        self.wait_idle(session)
        self.keep_history_in_the_transcript(session)
        self.force_a_gap(session, 0.4, 1.8, client)
        out, _ = self.run_cli("prompt", session.id, "slow", "please", "--follow", expect=4)
        self.assertIn("[resync]", out)
        self.assertIn("[turn ended: cancelled]", out)

    def test_follow_until_turn_end_ignores_an_older_turn_that_a_gap_replays_for_the_running_turn(self):
        session = self.session()
        client = self.real_client()
        client.prompt(session.id, "first")
        self.wait_idle(session)
        self.keep_history_in_the_transcript(session)
        client.prompt(session.id, "slow please")
        self.force_a_gap(session, 0.4, 1.8, client)
        out, _ = self.run_cli("follow", session.id, "--until-turn-end", "--timeout", "10", expect=4)
        self.assertIn("[resync]", out)
        self.assertIn("[turn ended: cancelled]", out)

    def test_follow_until_turn_end_waiting_for_the_next_turn_ignores_the_replayed_older_one(self):
        session = self.session()
        client = self.real_client()
        client.prompt(session.id, "first")
        self.wait_idle(session)
        self.keep_history_in_the_transcript(session)
        threading.Timer(0.2, lambda: client.prompt(session.id, "slow please")).start()
        self.force_a_gap(session, 0.7, 1.8, client)
        out, _ = self.run_cli("follow", session.id, "--until-turn-end", "--timeout", "10", expect=4)
        self.assertIn("[resync]", out)
        self.assertIn("[turn ended: cancelled]", out)

    def test_session_run_turn_ends_only_with_its_own_request(self):
        session = self.session()
        client = self.real_client()
        handle = Session(client, session.id)
        stub = self.stub
        original = stub.run_turn

        def other_turn_ends_first(target, rpc_id, text):
            with stub.cond:  # an end of another request's turn lands before this turn's own
                stub.emit(target, "host", event={"type": "turn_ended", "request_id": "someone-else", "stop_reason": "refusal"})
            original(target, rpc_id, text)

        stub.run_turn = other_turn_ends_first
        events = handle.run_turn("hello", timeout=10)
        ended = [e for e in events if acpclient.turn_ended(e)]
        self.assertEqual([e["event"]["stop_reason"] for e in ended], ["refusal", "end_turn"])
        self.assertEqual(ended[-1]["event"]["request_id"], events[-1]["event"]["request_id"])

    def test_follow_timeout_exits_3(self):
        session = self.session()
        _, err = self.run_cli("follow", session.id, "--after", str(session.head), "--timeout", "1.5", expect=3)
        self.assertIn("deadline", err)

    def test_follow_reports_a_lost_connection_and_the_reconnect_on_stderr(self):
        session = self.session()
        self.stub.say(session, "x")
        self.stub.fault("reset", "/events", "GET", count=1)
        out, err = self.run_cli("follow", session.id, "--after", "1", "--timeout", "4", expect=3)
        self.assertIn("connection lost", err)
        self.assertIn("connected", err)
        self.assertIn("x", out)

    def test_answer_cancel_mode_config_close_delete_attach(self):
        session = self.session()
        client = self.real_client()
        client.prompt(session.id, "ask me")
        deadline = time.monotonic() + 5
        while not self.stub.sessions[session.id].pending and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(json.loads(self.run_cli("answer", session.id, "a1", "allow-once")[0])["accepted"])
        self.run_cli("mode", session.id, "plan")
        self.run_cli("config", session.id, "verbose", "true")
        self.run_cli("config", session.id, "model", "smart")
        frames = [r["body"] for r in self.seen("POST", "/rpc")]
        self.assertEqual(frames[-2]["params"], {"sessionId": session.id, "configId": "verbose", "type": "boolean", "value": True})
        self.assertEqual(frames[-1]["params"]["value"], "smart")
        self.run_cli("attach", session.id, "--name", "Laptop")
        self.assertEqual(self.stub.sessions[session.id].controller["name"], "Laptop")
        self.assertEqual(json.loads(self.run_cli("close", session.id)[0])["state"], "parked")
        self.assertTrue(json.loads(self.run_cli("delete", session.id)[0])["deleted"])

    def test_answer_variants_and_usage_errors(self):
        session = self.session()
        for args, result in ((("--cancel",), {"outcome": {"outcome": "cancelled"}}), (("--decline",), {"action": "decline"}),
                             (("--dismiss",), {"action": "cancel"}),
                             (("--accept", "--content", '{"a": 1}'), {"action": "accept", "content": {"a": 1}})):
            self.run_cli("answer", session.id, "a5", *args, expect=1)  # the stub knows no a5: only the frame is checked
            self.assertEqual(self.seen("POST", "/rpc")[-1]["body"]["result"], result)
        _, err = self.run_cli("answer", session.id, "a5", expect=1)
        self.assertIn("exactly one", err)
        _, err = self.run_cli("answer", session.id, "a5", "x", "--content", "{}", expect=1)
        self.assertIn("goes with --accept", err)
        _, err = self.run_cli("answer", session.id, "a5", "--accept", "--content", "[1]", expect=1)
        self.assertIn("JSON object", err)
        with self.assertRaises(SystemExit) as caught, contextlib.redirect_stderr(io.StringIO()):
            self.run_cli("answer", session.id, "a5", "--cancel", "--decline")
        self.assertEqual(caught.exception.code, 2)

    def test_transcript_readable_and_json(self):
        session = self.session()
        self.stub.say(session, "a ")
        self.stub.say(session, "b")
        out, _ = self.run_cli("transcript", session.id)
        self.assertIn("a b", out)
        self.assertIn(f"-- head {session.head}, tail 1", out)
        self.assertEqual(json.loads(self.run_cli("transcript", session.id, "--json", "--limit", "1")[0])["head"], session.head)

    def test_files_command(self):
        session = self.session()
        out, _ = self.run_cli("files", session.id, str(self.dir / "w.tar"))
        self.assertEqual(json.loads(out)["tar"], str(self.dir / "w.tar"))
        self.stub.tar_cut = True
        _, err = self.run_cli("files", session.id, str(self.dir / "w2.tar"), expect=1)
        self.assertIn("ended early", err)

    def test_another_controller_exits_5_and_take_over_works(self):
        session = self.session()
        self.client(client_id=OTHER).attach(session.id, "Tablet")
        _, err = self.run_cli("close", session.id, expect=5)
        self.assertIn("Tablet controls this session", err)
        self.assertIn("--take-over", err)
        out, _ = self.run_cli("--take-over", "close", session.id)
        self.assertEqual(json.loads(out)["state"], "parked")

    def test_errors_exit_1_without_the_token(self):
        _, err = self.run_cli("show", "0123456789abcdef", expect=1)
        self.assertIn("not_found" if False else "no such session", err)
        _, err = self.run_cli("show", "not-an-id", expect=1)
        self.assertIn("not a session id", err)
        _, err = self.run_cli("create", "nonsense", expect=1)
        self.assertIn("unknown or unavailable harness", err)
        _, err = self.run_cli("create", "test-acp", "--config", "novalue", expect=1)
        self.assertIn("NAME=VALUE", err)
        bad = io.StringIO()
        code = acpclient.main(["--url", "http://127.0.0.1:1", "--token-file", str(self.token_file), "--client-id-file", str(self.dir / "cid"), "health"],
                              out=io.StringIO(), err=bad)
        self.assertEqual(code, 1)
        self.assertIn("cannot reach", bad.getvalue())
        self.assertNotIn(self.stub.token, bad.getvalue())
        code = acpclient.main(["--url", "http://192.0.2.9:80", "--token-file", str(self.token_file), "--client-id-file", str(self.dir / "cid"), "health"],
                              out=io.StringIO(), err=bad)
        self.assertEqual(code, 1)
        self.assertIn("not loopback", bad.getvalue())
        code = acpclient.main(["--url", self.stub.url, "--token-file", str(self.dir / "missing"), "health"], out=io.StringIO(), err=bad)
        self.assertEqual(code, 1)

    def test_the_client_id_is_kept_between_runs(self):
        session = self.session()
        self.run_cli("attach", session.id)
        self.run_cli("close", session.id)
        ids = {r["query"].get("client") or r["body"].get("client") for r in self.stub.requests if r["method"] == "POST" and r["path"].endswith(("/close", "/attach"))}
        self.assertEqual(len(ids), 1)
        self.assertEqual(ids.pop(), (self.dir / "cid").read_text().strip())

    def test_prefix_option_changes_the_path(self):
        out, err = io.StringIO(), io.StringIO()
        code = acpclient.main(["--url", self.stub.url, "--prefix", "/vm", "--token-file", str(self.token_file),
                               "--client-id-file", str(self.dir / "cid"), "harnesses"], out=out, err=err)
        self.assertEqual(code, 1)
        self.assertEqual(self.seen("GET", "/harnesses")[-1]["path"], "/vm/v1/acp/harnesses")

    def test_usage_errors_exit_2(self):
        for args in (["nonsense"], [], ["show"], ["--prefix", "/x", "harnesses"]):
            with self.assertRaises(SystemExit) as caught, contextlib.redirect_stderr(io.StringIO()):
                acpclient.main(args)
            self.assertEqual(caught.exception.code, 2, args)


if __name__ == "__main__":
    unittest.main()
