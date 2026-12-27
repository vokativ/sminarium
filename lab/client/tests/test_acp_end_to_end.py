"""ACP sessions end to end through the phone listener, over real TLS 1.3, against the REAL brokers (docs/ACP.md sections 2 and 12).

Two chains, each built and torn down by its test class (lab/client/tests/acp_e2e_support.py has the plumbing):

    app:  AcpServe (JobServer + AcpBroker + the fake agent)  <-  PhoneListener (Java, pinned identities)  <-  phonelink.py bridge
    vm:   workstation agentd (its Python broker, the fake agent in a systemd user scope)  <-  PhoneListener, which adds agentd's
          ENROLLED token (made by the real agentd-enroll and the app's own AgentdEnrollment)  <-  the same bridge, prefix /vm

Between the listener and the backend sits a transparent TCP relay (HeadProxy) that only records what the backend is sent, so "the
phone's Authorization header never reaches the backend" is read at the backend's door. Each class runs the conformance suite
(acp_conformance.run with front_door=True, only the checks the listener can change: FRONT_DOOR_CHECKS), a client scenario with acpclient, the reconnect faults (listener killed mid long-poll,
bridge killed, backend killed, a permission pending across all of it), the security checks and the long-poll checks, then tears the
chain down and asserts that no process, port, temporary directory or systemd scope is left.

    python3 -m unittest discover -s lab/client/tests -p test_acp_end_to_end.py -v     (needs JDK 17, the android-36 android.jar,
                                                                                       openssl and, for the vm class, systemd --user)
"""
import json
import pathlib
import secrets
import sys
import threading
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import acp_e2e_support as support  # noqa: E402
import acp_conformance as conformance
import acpclient
import phonelink

lib = support.lib
HOST = conformance.host_type
HEADER_NAMES_THE_BACKEND_MAY_SEE = {"Authorization", "Content-Type", "Idempotency-Key", "Content-Length", "Connection"}


# The conformance checks that run through the listener in test_01 (see the comment there). Each is one the door can change:
#   auth, cursor_resume_exact, upload_bad_names: have their own front_door branch in the suite (the door's 404 for a path or query its
#       allow-list does not know; the phone's header is not the credential);
#   harnesses_listed: GET harnesses with ?refresh=1, GET health, the published limits;
#   create_idempotent: the Idempotency-Key header and a POST body relayed, bad paths 404 at the door;
#   long_poll_wakes_and_times_out: the events route with wait, held through the relay;
#   upload_and_read, files_tar: the files route, POST (client query) and GET (a streamed tar);
#   harness_sessions_listed: harness-sessions with its cwd query, and delete with a body (harness_copy);
#   import_with_history, import_failed: the import route (the door's large-body flag) and its 422 and 400 answers;
#   fork_flag_off, fork_copy: the fork route; which of the two runs depends on the capability flag;
#   jobs_unchanged: the job routes (POST /v1/jobs and the reads of a job), which no other test here sends.
FRONT_DOOR_CHECKS = {"auth", "harnesses_listed", "create_idempotent", "cursor_resume_exact", "long_poll_wakes_and_times_out", "upload_and_read",
                     "upload_bad_names", "files_tar", "harness_sessions_listed", "import_with_history", "import_failed", "fork_flag_off",
                     "fork_copy", "jobs_unchanged"}


def setUpModule():
    if support.READY:
        support.classes()


def tearDownModule():
    support.forget_classes()


def fake(**directive):
    return conformance.fake(**directive)


def option_id(frame_params, kind):
    """The optionId of the first option of this kind in a permission request's params."""
    for option in frame_params["options"]:
        if option["kind"] == kind:
            return option["optionId"]
    raise AssertionError(f"no {kind} option in {frame_params}")


def chunks_in(events):
    return len(conformance.updates(events, "agent_message_chunk"))


def turns_ended(events):
    return len(conformance.hosts(events, "turn_ended"))


def read_all(client, sid, after=0):
    """Every retained event after `after`, by pages (a plain read, no follower)."""
    out, cursor = [], after
    while True:
        page = client.events(sid, cursor, 0, 100)
        if page["gap"]:
            raise AssertionError(f"a gap at {cursor}: tail {page['tail']}")
        if not page["events"]:
            return out
        out.extend(page["events"])
        cursor = page["events"][-1]["seq"]


class LiveFollower(threading.Thread):
    """acpclient's Follower in a thread of its own, collecting what it yields, for the whole of a test."""

    def __init__(self, client, sid, after, wait=8, deadline_seconds=240):
        super().__init__(daemon=True)
        self.events, self.error, self.retries = [], None, []
        self.condition = threading.Condition()
        self.finished = False
        self.follower = client.follow(sid, after, wait=wait, deadline=time.monotonic() + deadline_seconds,
                                      on_retry=lambda error, delay, failures: self.retries.append((type(error).__name__, str(error)[:100], failures)))

    def run(self):
        try:
            for event in self.follower:
                with self.condition:
                    self.events.append(event)
                    self.condition.notify_all()
        except BaseException as error:  # reported by the test that owns this follower
            self.error = error
        finally:
            with self.condition:
                self.finished = True
                self.condition.notify_all()

    def wait_for(self, predicate, timeout=60):
        """True when predicate(events so far) holds; AssertionError at the limit or if the follower died."""
        end = time.monotonic() + timeout
        with self.condition:
            while True:
                snapshot = list(self.events)
                if predicate(snapshot):
                    return snapshot
                if self.finished:
                    raise AssertionError(f"the follower ended ({self.error!r}) before the condition held")
                left = end - time.monotonic()
                if left <= 0:
                    raise AssertionError(f"the follower did not see it in {timeout} s; last events: "
                                         f"{[(e.get('seq'), e.get('kind'), conformance.event_name(e) if e.get('kind') != 'resync' else 'resync') for e in snapshot[-6:]]}")
                self.condition.wait(min(left, 1.0))

    def end(self):
        self.follower.stop()
        self.join(40)


class ChainTests:
    """The tests both chains share. A subclass names the chain and, where the chains differ, overrides one hook."""
    chain_class = None
    chain = None
    checked_leaks = False

    @classmethod
    def setUpClass(cls):
        cls.started = time.monotonic()
        cls.chain = cls.chain_class()

    @classmethod
    def tearDownClass(cls):
        if cls.chain is not None and not cls.checked_leaks:  # a run of one test: still clean up and look
            cls.chain.close()
            problems = cls.chain.leaks()
            if problems:
                raise AssertionError("left behind: " + "; ".join(problems))

    def setUp(self):
        self.chain.ensure_up()
        self.tidy()

    # -- helpers ------------------------------------------------------------------------------------------------------

    def use(self, mode):
        self.chain.configure(mode)

    def tidy(self):
        """Deletes every session an earlier test left (the backends cap the sessions)."""
        client = self.chain.acp()
        client.auto_attach = True
        for item in client.sessions(limit=200):
            try:
                client.delete(item["id"])
            except acpclient.AcpApiError:
                pass

    def new_session(self, client, harness="test-acp", **kwargs):
        sid = client.create(harness, **kwargs)["id"]
        session = acpclient.Session(client, sid)
        session.wait_state("idle", timeout=40)
        session.attach("end to end")
        return session

    def assert_same_as_a_fresh_read(self, followed, client, sid, first_seq):
        """What a follower handed out, in order, is exactly the log from `first_seq` on: no event lost, none repeated or reordered,
        and the same JSON as a fresh read of the log."""
        followed = [e for e in followed if e.get("kind") != "resync"]
        seqs = [e["seq"] for e in followed]
        self.assertTrue(seqs, "the follower saw nothing")
        self.assertEqual(seqs, list(range(seqs[0], seqs[0] + len(seqs))), "events lost, repeated or out of order")
        self.assertEqual(seqs[0], first_seq)
        fresh = [e for e in read_all(client, sid, after=0) if seqs[0] <= e["seq"] <= seqs[-1]]
        self.assertEqual(followed, fresh)

    def assert_backend_saw_only_the_listeners_token(self, since=0):
        """Every request the backend was sent has exactly one Authorization header, the backend's own token (never a phone's), and
        no header the listener does not add itself; none has the /vm prefix."""
        chain = self.chain
        records = [r for r in chain.proxy.since(since) if r["head"] is not None]
        self.assertTrue(records)
        for record in records:
            line, headers = support.split_head(record["head"])
            self.assertTrue(set(headers) <= HEADER_NAMES_THE_BACKEND_MAY_SEE, (line, sorted(headers)))
            method, target, version = line.split(" ")
            self.assertNotIn("/vm", target.split("?")[0], line)
            self.assertEqual(version, "HTTP/1.0")
            if (method, target) == ("POST", "/v1/enroll"):
                self.assertNotIn("Authorization", headers, "the enrollment route takes no token")
                continue
            self.assertEqual(len(headers.get("Authorization", [])), 1, line)
            token = headers["Authorization"][0]
            self.assertTrue(token.startswith("Bearer ") and token[7:] in chain.known_tokens, f"{line}: an Authorization the listener did not add")

    # -- 1. the conformance suite ---------------------------------------------------------------------------------------

    def test_01_the_front_door_checks_of_the_conformance_suite_pass_through_the_listener(self):
        # The whole suite already runs against agentd directly (test_acp_agentd.ConformanceTest) and against the app's broker
        # (lab/android-auth-lab/tests/test_acp_core.py). Through the door only the checks that can fail because of the door run: those
        # that send a header, a path, a query or a body that the listener's allow-list, its token swap or its relay could change.
        # Left out on purpose, with where they are covered here: the restart checks (test_05 kills the backend behind the listener),
        # limits (test_08 holds the long-poll cap, test_16 the 8 MiB body), the permission, cancel, steering and queue checks (same
        # rpc route as test_02 and test_06) and the revive, redaction and transcript-compaction checks (the broker's own work).
        self.use("short")
        chain = self.chain
        context = conformance.Context(chain.url, "unused-token", prefix=chain.prefix, front_door=True)
        before = chain.proxy.count()
        results = conformance.run(context, only=sorted(FRONT_DOOR_CHECKS))
        self.assertEqual([r["check"] for r in results], [f.__name__ for f in conformance.CHECKS if f.__name__ in FRONT_DOOR_CHECKS])
        self.assertEqual({r["check"] for r in results}, FRONT_DOOR_CHECKS, "a name in FRONT_DOOR_CHECKS is not a check of the suite")
        flag_checks = ("fork_copy", "fork_flag_off")  # SKIP by design: which one runs depends on the host's fork capability flag (docs/ACP.md 6.8)
        not_passed = [(r["check"], r["result"], r["detail"]) for r in results if r["result"] != "PASS" and not (r["check"] in flag_checks and r["result"] == "SKIP")]
        self.assertEqual(not_passed, [], "\n" + chain.backend_log_tail())
        # the run really went through the chain to the backend, and the backend only ever saw the listener's token
        self.assertGreater(chain.proxy.count() - before, 100)
        self.assert_backend_saw_only_the_listeners_token(before)
        chain.wait_ready()

    # -- 2. a client session ------------------------------------------------------------------------------------------------

    def test_02_a_client_runs_a_whole_session_through_the_stack(self):
        self.use("long")
        chain = self.chain
        client = chain.acp(client_id="e2e-phone-first-000000")
        other = chain.acp(client_id="e2e-phone-second-00000")
        listing = client.harnesses()
        self.assertEqual(listing["backend"], "vm" if chain.prefix else "app")
        self.assertTrue({h["name"]: h for h in listing["harnesses"]}["test-acp"]["available"])
        self.assertEqual(client.health()["acp"]["enabled"], True)

        # create (idempotent), attach
        key = secrets.token_urlsafe(16)
        files = {"hello.txt": b"hello from the phone\n"}
        created = client.create("test-acp", title="end to end", key=key, files=files)
        again = client.create("test-acp", title="end to end", key=key, files=files)
        self.assertEqual((again["id"], again.get("replayed")), (created["id"], True))
        session = acpclient.Session(client, created["id"])
        sid = session.id
        snapshot = session.wait_state("idle", timeout=40)
        self.assertEqual(snapshot["title"], "end to end")
        self.assertEqual(session.attach("E2E phone")["controller"]["client"], client.client_id)
        head = snapshot["head"]
        live = LiveFollower(client, sid, head, wait=10)
        live.start()
        self.addCleanup(live.end)

        # another phone reads but may not write until it attaches (latest wins)
        with self.assertRaises(acpclient.NotController) as refused:
            other.prompt(sid, "from the other phone")
        self.assertEqual(refused.exception.controller["client"], client.client_id)
        self.assertEqual(other.snapshot(sid)["id"], sid)

        # a turn with every kind of update and a permission request, answered from the client, followed live
        directive = fake(thought="thinking", chunks=["alpha ", "beta ", "gamma"], delay=0.1, plan=["step one", "step two"],
                         tool={"kind": "edit", "title": "Write it", "steps": ["in_progress", "completed"], "content": "tool-output"},
                         permission={"title": "Run it", "options": ["allow_once", "reject_once"], "then": {"allowed": "WAS-ALLOWED", "rejected": "WAS-REJECTED"}})
        answered = []

        def answer(event):
            answered.append(event["msg"]["id"])
            return {"option_id": option_id(event["msg"]["params"], "allow_once")}

        turn = session.run_turn(directive, on_request=answer, timeout=60)
        self.assertEqual(len(answered), 1)
        self.assertIn("WAS-ALLOWED", conformance.text_of(turn))
        self.assertEqual(turns_ended(turn), 1)
        resolved = conformance.hosts(turn, "request_resolved")
        self.assertEqual([e["event"]["request_id"] for e in resolved], answered)
        kinds = {conformance.event_name(e) for e in turn}
        self.assertTrue({"agent_thought_chunk", "agent_message_chunk", "plan", "tool_call", "tool_call_update", "session/request_permission"} <= kinds, kinds)
        live.wait_for(lambda events: turns_ended(events) >= 1, 30)
        self.assertEqual([e["seq"] for e in turn], [e["seq"] for e in live.events if e["seq"] >= turn[0]["seq"]][:len(turn)])

        # cancel mid-turn
        session.prompt(fake(chunks=100, delay=0.2))
        live.wait_for(lambda events: chunks_in(events) >= 5, 30)
        session.cancel()
        events = live.wait_for(lambda events: turns_ended(events) >= 2, 30)
        ended = conformance.hosts(events, "turn_ended")[-1]["event"]
        self.assertEqual(ended["stop_reason"], "cancelled")
        self.assertEqual(session.wait_state("idle", timeout=30)["last_turn"]["stop_reason"], "cancelled")

        # set mode
        modes = session.snapshot()["modes"]
        target = [m["id"] for m in modes["availableModes"] if m["id"] != modes["currentModeId"]][0]
        reply = session.set_mode(target)
        event = live.wait_for(lambda events: conformance.response_of(events, reply["id"]) is not None, 30)
        self.assertNotIn("error", conformance.response_of(event, reply["id"])["msg"])
        self.assertEqual(session.snapshot()["modes"]["currentModeId"], target)

        # the work directory (created with a file) as a tar
        destination = chain.root / "work.tar"
        self.assertGreater(session.files(destination), 0)
        import tarfile
        with tarfile.open(destination) as archive:
            self.assertIn("hello.txt", [member.name.lstrip("./") for member in archive.getmembers()])
        destination.unlink()

        # the followed sequence equals a fresh read of the whole log; the list shows the session without the heavy fields
        live.wait_for(lambda events: turns_ended(events) >= 2, 10)
        live.end()
        self.assertIsNone(live.error)
        self.assert_same_as_a_fresh_read(live.events, client, sid, head + 1)
        lite = [s for s in client.sessions() if s["id"] == sid][0]
        self.assertEqual((lite["state"], lite["harness"]), ("idle", "test-acp"))
        self.assertEqual(set(lite) & {"acp", "modes", "config_options"}, set())
        self.assertEqual([s["id"] for s in client.sessions(state="running")], [])
        self.assertIn(sid, [s["id"] for s in client.sessions(harness="test-acp", limit=5)])
        self.assertEqual(session.snapshot()["head"], live.events[-1]["seq"])

        # a transcript after a gap: turns that overflow the (test-mode) log cap trim the oldest events
        for _ in range(10):
            session.run_turn(fake(chunks=220, delay=0.0), timeout=60)
            if session.snapshot()["tail"] > 1:
                break
        snapshot = session.snapshot()
        self.assertGreater(snapshot["tail"], 1, "the log was never trimmed")
        self.assertTrue(client.events(sid, 0)["gap"])
        follower = client.follow(sid, 0, wait=1, deadline=time.monotonic() + 60)
        got = []
        for event in follower:
            got.append(event)
            if len(got) >= 3:
                break
        self.assertEqual((got[0]["kind"], follower.gaps), ("resync", 1))
        transcript = client.transcript(sid)
        self.assertEqual(got[0]["head"], transcript["head"])
        self.assertEqual(got[1:3], transcript["events"][:2])
        # and the follower carries on past the transcript's head, seq by seq
        session.run_turn("after the gap", timeout=60)
        more = []
        for event in follower:
            more.append(event)
            if turns_ended([e for e in more if e["seq"] > transcript["head"]]):
                break
        beyond = [e["seq"] for e in more if e["seq"] > transcript["head"]]
        self.assertEqual(beyond, list(range(transcript["head"] + 1, transcript["head"] + 1 + len(beyond))))
        self.assertTrue(beyond, "the follower did not carry on past the transcript")
        self.assertEqual(follower.gaps, 1)

        # close parks, a prompt revives; then delete
        session.close()
        self.assertEqual(session.snapshot()["state"], "parked")
        revived = session.run_turn("back again", timeout=60)
        self.assertTrue(conformance.hosts(revived, "turn_ended"))
        self.assertEqual(session.delete()["deleted"], True)
        with self.assertRaises(acpclient.AcpApiError) as gone:
            client.snapshot(sid)
        self.assertEqual((gone.exception.status, gone.exception.code), (404, "not_found"))
        self.assertNotIn(sid, [s["id"] for s in client.sessions()])
        self.assert_backend_saw_only_the_listeners_token()

    # -- 3-6. reconnects through the real stack -----------------------------------------------------------------------------------

    def test_03_the_listener_is_killed_mid_long_poll_and_restarted(self):
        self.use("long")
        chain = self.chain
        client = chain.acp()
        session = self.new_session(client)
        sid = session.id
        head = session.snapshot()["head"]
        pin, port = chain.listener.info["pin"], chain.listener.port
        live = LiveFollower(client, sid, head)
        live.start()
        self.addCleanup(live.end)
        lib.wait_for(lambda: chain.proxy.live >= 1, 60, what="the follower's held poll at the backend")
        chain.listener.kill()
        lib.wait_for(lambda: chain.proxy.live == 0, 30, what="the held backend connection to be cut with the listener")
        status, body = chain.through_bridge("GET", f"{chain.prefix}/v1/health")
        self.assertEqual((status, body["code"]), (502, "bad_gateway"), "a clean failure while the listener is down")
        # the follower keeps asking while the listener is down: wait until it has failed and backed off at least once (replaces a fixed 2.5 s sleep)
        lib.wait_for(lambda: len(live.retries) >= 1, 15, what="the follower to notice the outage")
        chain.listener.start()
        self.assertEqual((chain.listener.port, chain.listener.info["pin"]), (port, pin), "the same address and the same device key")
        chain.wait_ready()
        self.assertEqual(len(chain.listener.ask("phones")["phones"]), 1, "the pairing survived the restart")

        session.prompt(fake(chunks=40, delay=0.15))
        live.wait_for(lambda events: chunks_in(events) >= 4, 30)
        noticed = len(live.retries)
        chain.listener.kill()
        lib.wait_for(lambda: len(live.retries) > noticed, 15, what="the follower to notice the second outage")  # (replaces a fixed 1.5 s sleep)
        chain.listener.start()
        chain.wait_ready()
        live.wait_for(lambda events: turns_ended(events) >= 1, 60)
        live.end()
        self.assertIsNone(live.error)
        self.assertGreaterEqual(len(live.retries), 2, "the follower never noticed the outages")
        self.assertGreaterEqual(live.follower.reconnects, 1)
        self.assertEqual(chunks_in(live.events), 40)
        self.assert_same_as_a_fresh_read(live.events, client, sid, head + 1)

    def test_04_the_bridge_is_dropped_and_the_client_resumes(self):
        self.use("long")
        chain = self.chain
        client = chain.acp()
        session = self.new_session(client)
        sid = session.id
        head = session.snapshot()["head"]
        live = LiveFollower(client, sid, head)
        live.start()
        self.addCleanup(live.end)
        session.prompt(fake(chunks=40, delay=0.15))
        live.wait_for(lambda events: chunks_in(events) >= 4, 30)
        chain.bridge.kill()
        with self.assertRaises(acpclient.AcpApiError) as down:
            client.snapshot(sid)
        self.assertTrue(acpclient.is_transient(down.exception), "a dropped bridge is a failure a retry can heal")
        lib.wait_for(lambda: len(live.retries) >= 1, 15, what="the follower to notice the bridge is gone")  # (replaces a fixed 2 s sleep)
        chain.bridge.start()
        chain.wait_ready()
        live.wait_for(lambda events: turns_ended(events) >= 1, 60)
        live.end()
        self.assertIsNone(live.error)
        self.assertGreaterEqual(len(live.retries), 1)
        self.assertEqual(chunks_in(live.events), 40)
        self.assert_same_as_a_fresh_read(live.events, client, sid, head + 1)

    def test_05_the_backend_is_killed_and_restarted_behind_the_listener(self):
        self.use("long")
        chain = self.chain
        client = chain.acp()
        session = self.new_session(client)
        sid = session.id
        head = session.snapshot()["head"]
        live = LiveFollower(client, sid, head)
        live.start()
        self.addCleanup(live.end)
        session.prompt(fake(chunks=100, delay=0.2))
        live.wait_for(lambda events: chunks_in(events) >= 3, 30)
        # The backend stays dead until the follower has failed a request during this outage: a restart quicker than the follower's next request would leave it nothing to notice.
        down = []

        def noticed():
            down.append(len(live.retries))  # retries of earlier failures do not count
            lib.wait_for(lambda: len(live.retries) > down[0], 60, what="the follower to notice the backend is gone")
        chain.restart_backend(kill=True, while_down=noticed)  # the listener and the bridge stay up
        events = live.wait_for(lambda events: any(HOST(e) == "host_restarted" for e in events) and turns_ended(events) >= 1, 60)
        self.assertEqual(conformance.hosts(events, "turn_ended")[-1]["event"]["stop_reason"], "host_restarted")
        snapshot = session.wait_state("parked", timeout=30)
        self.assertEqual(snapshot["last_turn"]["stop_reason"], "host_restarted")
        self.assertEqual(snapshot["turn"], None)
        # the same session, the same cursor: the next prompt revives it and the follower goes on
        again = session.run_turn("after the restart", timeout=60)
        self.assertEqual(conformance.stop_reason(again, again[0]["msg"]["id"]), "end_turn")
        live.wait_for(lambda events: turns_ended(events) >= 2, 30)
        live.end()
        self.assertIsNone(live.error)
        self.assertGreaterEqual(len(live.retries), 1, "the follower never noticed the backend being gone")
        self.assert_same_as_a_fresh_read(live.events, client, sid, head + 1)
        self.assertGreater(session.snapshot()["epoch"], 1)

    def test_06_a_pending_permission_is_answered_after_the_listener_and_the_bridge_were_gone(self):
        self.use("long")
        chain = self.chain
        client = chain.acp()
        session = self.new_session(client)
        sid = session.id
        head = session.snapshot()["head"]
        live = LiveFollower(client, sid, head)
        live.start()
        self.addCleanup(live.end)
        session.prompt(fake(permission={"title": "Pending across faults", "options": ["allow_once", "reject_once"],
                                        "then": {"allowed": "WAS-ALLOWED", "rejected": "WAS-REJECTED"}}))
        snapshot = session.wait_state("requires_action", timeout=30)
        pending = snapshot["pending"][0]
        allow = option_id(pending["frame"]["params"], "allow_once")
        live.wait_for(lambda events: any(e["kind"] == "request" for e in events), 30)
        chain.listener.kill()
        with self.assertRaises(acpclient.AcpApiError) as outage:  # the answer cannot be sent, and says so; nothing was applied
            client.answer(sid, pending["request_id"], option_id=allow)
        self.assertTrue(acpclient.is_transient(outage.exception), outage.exception)
        noticed = len(live.retries)
        chain.bridge.kill()
        with self.assertRaises(acpclient.AcpApiError):
            client.snapshot(sid)
        lib.wait_for(lambda: len(live.retries) > noticed, 15, what="the follower to notice the outage")  # (replaces a fixed 1 s sleep)
        chain.listener.start()
        chain.bridge.start()
        chain.wait_ready()
        fresh = client.snapshot(sid)  # the request is still there, whole, for a phone that has only now reconnected
        self.assertEqual((fresh["state"], fresh["pending"][0]["request_id"]), ("requires_action", pending["request_id"]))
        self.assertEqual(fresh["pending"][0]["frame"], pending["frame"])
        self.assertTrue(client.answer(sid, pending["request_id"], option_id=allow)["accepted"])
        events = live.wait_for(lambda events: turns_ended(events) >= 1, 40)
        self.assertIn("WAS-ALLOWED", conformance.text_of(events))
        self.assertEqual(len(conformance.hosts(events, "request_resolved")), 1)
        with self.assertRaises(acpclient.AcpApiError) as twice:
            client.answer(sid, pending["request_id"], option_id=allow)
        self.assertEqual((twice.exception.status, twice.exception.code), (409, "already_answered"))
        live.end()
        self.assertIsNone(live.error)
        self.assertGreaterEqual(len(live.retries), 1)
        self.assert_same_as_a_fresh_read(live.events, client, sid, head + 1)

    # -- 7. long polls through TLS ----------------------------------------------------------------------------------------------

    def test_07_a_long_poll_is_held_for_its_wait_woken_by_an_event_and_let_go_when_the_phone_leaves(self):
        self.use("long")
        chain = self.chain
        client = chain.acp()
        session = self.new_session(client)
        sid = session.id
        head = session.snapshot()["head"]
        mark = chain.proxy.count()
        started = time.monotonic()
        page = client.events(sid, head, wait=3)
        took = time.monotonic() - started
        self.assertEqual((page["events"], page["state"], page["head"]), ([], "idle", head))
        self.assertGreaterEqual(took, 2.7, "the poll returned before its wait")  # (no upper bound: how late a loaded machine answers is not the claim)
        held = [r for r in chain.proxy.since(mark) if f"/events?after={head}&wait=3" in r["head"]]
        self.assertEqual(len(held), 1)
        lib.wait_for(lambda: held[0]["end"] is not None, 30, what="the proxy to note the end of the held connection")
        self.assertGreaterEqual(held[0]["end"] - held[0]["start"], 2.7, "the backend connection was held for the wait")

        result = {}
        WAIT = 25  # the broker's cap (docs/ACP.md 5.2): the longest a poll can be held, so the most headroom the wake has to beat

        def poll():
            result["page"] = client.events(sid, head, wait=WAIT)

        mark = chain.proxy.count()
        thread = threading.Thread(target=poll)
        thread.start()
        waiting = lib.wait_for(lambda: chain.proxy.open_request(mark, f"/events?after={head}&wait={WAIT}"), 60, what="the long poll to be held at the backend")  # (an event, not a sleep)
        session.prompt("wake the poll")  # sent only once the proxy shows the poll open at the backend
        thread.join(WAIT + 30)
        self.assertFalse(thread.is_alive(), "the waiting poll never returned")
        self.assertTrue(result["page"]["events"], "the waiting poll returned no events")
        self.assertEqual(result["page"]["events"][0]["seq"], head + 1)
        lib.wait_for(lambda: waiting["end"] is not None, 30, what="the proxy to note the end of the woken connection")
        # The oracle is that request's own record, not a clock around the call: the backend starts its WAIT s only after the proxy
        # accepted the connection, so a poll that ran out its wait (and, at that deadline, returned whatever the log held by then,
        # the prompt's events included) ends no earlier than start + WAIT. One that ends before is the event's doing. How late a loaded
        # machine is only moves the end toward that bound; the whole wait is the headroom.
        self.assertLess(waiting["end"] - waiting["start"], WAIT, "an event wakes the poll: it was answered before its own wait ran out")
        session.wait_state("idle", timeout=30)

        # a phone that goes away mid-poll frees the listener's handler and the backend connection at once (not after 25 s)
        head = session.snapshot()["head"]
        mark = chain.proxy.count()
        tls = chain.phone.connect("127.0.0.1", chain.listener.port, chain.phone.pairing()["device_pin"])
        tls.sendall(f"GET {chain.prefix}/v1/acp/sessions/{sid}/events?after={head}&wait=25 HTTP/1.0\r\nConnection: close\r\n\r\n".encode())
        held_poll = lib.wait_for(lambda: chain.proxy.open_request(mark, f"/events?after={head}&wait=25"), 60, what="the held poll at the backend")
        tls.close()
        lib.wait_for(lambda: held_poll["end"] is not None, 20, what="the backend connection to be let go")
        # not by the poll running out: the backend starts its 25 s wait after the proxy saw the connection, so a natural end is later than that
        self.assertLess(held_poll["end"] - held_poll["start"], 25, "the backend connection was let go because the phone left, not when its wait ran out")

    def test_08_sixteen_parallel_held_polls_and_normal_requests_all_get_through(self):
        self.use("pool")
        chain = self.chain
        client = chain.acp()
        session = self.new_session(client)
        sid = session.id
        head = session.snapshot()["head"]
        cap = client.harnesses()["limits"]["long_polls"]
        held_at_once = min(16, cap)
        chain.proxy.max_live = chain.proxy.live
        results, lock = [], threading.Lock()

        def poll(i):
            t0 = time.monotonic()
            try:
                status, body = chain.through_bridge("GET", f"{chain.prefix}/v1/acp/sessions/{sid}/events?after={head}&wait=4", timeout=40)
            except Exception as error:
                status, body = type(error).__name__, str(error)
            with lock:
                results.append(("poll", i, status, body, time.monotonic() - t0))

        def normal(i):
            time.sleep(0.5 + 0.15 * i)
            t0 = time.monotonic()
            try:
                path = (f"{chain.prefix}/v1/health", f"{chain.prefix}/v1/acp/sessions/{sid}", f"{chain.prefix}/v1/acp/sessions")[i % 3]
                status, body = chain.through_bridge("GET", path, timeout=40)
            except Exception as error:
                status, body = type(error).__name__, str(error)
            with lock:
                results.append(("normal", i, status, body, time.monotonic() - t0))

        threads = [threading.Thread(target=poll, args=(i,)) for i in range(16)] + [threading.Thread(target=normal, args=(i,)) for i in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        polls = [r for r in results if r[0] == "poll"]
        normals = [r for r in results if r[0] == "normal"]
        self.assertEqual((len(polls), len(normals)), (16, 12), results)
        ok = [r for r in polls if r[2] == 200]
        busy = [r for r in polls if r[2] == 503]
        self.assertEqual(len(ok) + len(busy), 16, [r[2:4] for r in polls])
        self.assertEqual(len(ok), held_at_once, f"the broker's cap is {cap}")
        for r in busy:  # the broker's own cap, relayed cleanly with its retry hint
            self.assertEqual((r[3]["code"], bool(r[3].get("retry_after"))), ("busy", True))
        for r in ok:
            self.assertEqual(r[3]["events"], [])
            self.assertGreaterEqual(r[4], 3.5, "a poll was not held for its wait")
        self.assertGreaterEqual(chain.proxy.max_live, held_at_once, "the held polls were not held at the backend together")
        for r in normals:
            self.assertEqual(r[2], 200, r)
            self.assertLess(r[4], 10.0, "a normal request waited behind the held polls")
        self.assertEqual(chain.through_bridge("GET", f"{chain.prefix}/v1/health")[0], 200)

    # -- 8-11. security through the stack -----------------------------------------------------------------------------------------

    def test_09_the_phones_authorization_header_never_reaches_the_backend(self):
        self.use("long")
        chain = self.chain
        client = chain.acp()
        mark = chain.proxy.count()
        secret = "Bearer phone-side-secret-" + secrets.token_hex(8)
        # straight to the listener with a header of its own, a cookie, a forwarded-for and a host: a backend that got the header
        # would answer 401, so the 200 is the first proof; the head the backend was sent is the second
        status, body = chain.direct("GET", f"{chain.prefix}/v1/acp/harnesses", headers={
            "Authorization": secret, "Cookie": "session=abc", "X-Forwarded-For": "203.0.113.7", "Host": "evil.example", "X-Evil": "1", "Idempotency-Key": "k" * 20})
        self.assertEqual(status, 200, body)
        session = self.new_session(client, title="headers")  # through the bridge: AcpClient sends its own token as an Authorization header
        session.run_turn("hello", timeout=60)
        records = chain.proxy.since(mark)
        self.assertGreater(len(records), 5)
        text = "\n".join(r["head"] for r in records)
        for needle in (secret[7:], "session=abc", "203.0.113.7", "evil.example", "X-Evil", "a-token-the-backend-must-never-see"):
            self.assertNotIn(needle, text)
        self.assert_backend_saw_only_the_listeners_token(mark)
        # a wrong phone-side header changes nothing: the listener's own is set whatever the phone sends
        for header in ("Bearer x", "Basic Zm9vOmJhcg==", "", "Bearer " + "y" * 4000):
            status, _ = chain.direct("GET", f"{chain.prefix}/v1/acp/sessions", headers={"Authorization": header})
            self.assertEqual(status, 200, header[:20])
        self.assert_backend_saw_only_the_listeners_token(mark)

    def test_10_an_unpaired_identity_is_refused_on_every_acp_route_and_a_phone_the_device_unpaired_is_cut_off(self):
        self.use("long")
        chain = self.chain
        client = chain.acp()
        session = self.new_session(client)
        sid = session.id
        stranger, record = chain.stranger()
        routes = [("GET", "/acp/harnesses"), ("GET", "/acp/harnesses?refresh=1"), ("GET", "/acp/sessions"), ("POST", "/acp/sessions"),
                  ("GET", f"/acp/sessions/{sid}"), ("GET", f"/acp/sessions/{sid}/events?after=0&wait=1"), ("GET", f"/acp/sessions/{sid}/transcript"),
                  ("GET", f"/acp/sessions/{sid}/files"), ("POST", f"/acp/sessions/{sid}/attach"),
                  ("POST", f"/acp/sessions/{sid}/rpc?client={client.client_id}"), ("POST", f"/acp/sessions/{sid}/close?client={client.client_id}"),
                  ("POST", f"/acp/sessions/{sid}/delete?client={client.client_id}")]
        mark = chain.proxy.count()
        for prefix in ("/v1", "/vm/v1"):
            for method, tail in routes:
                with self.assertRaises(phonelink.NotPaired, msg=f"{method} {prefix}{tail}"):
                    phonelink.request(stranger, record, method, prefix + tail, b"{}" if method == "POST" else None,
                                      {"Content-Type": "application/json"} if method == "POST" else None)
        with self.assertRaises(phonelink.NotPaired):
            phonelink.request(stranger, record, "GET", "/gw/v1/info")
        self.assertEqual(chain.proxy.count(), mark, "a request of an unpaired identity reached the backend")
        self.assertEqual(client.snapshot(sid)["id"], sid)
        self.assertEqual(len(chain.listener.ask("phones")["phones"]), 1)

        # the device unpairs the workstation while a follower is mid-poll: the next request is a 403 and the follower stops with it
        live = LiveFollower(client, sid, session.snapshot()["head"])
        live.start()
        self.addCleanup(live.end)
        lib.wait_for(lambda: chain.proxy.live >= 1, 60, what="a held poll")
        phone_id = chain.listener.ask("phones")["phones"][0]
        self.assertTrue(chain.listener.ask(f"unpair {phone_id}")["unpaired"])
        live.join(40)
        self.assertFalse(live.is_alive())
        self.assertIsInstance(live.error, acpclient.AcpApiError)
        self.assertEqual((live.error.status, live.error.code), (403, "not_paired"))
        with self.assertRaises(phonelink.NotPaired):
            chain.direct("GET", f"{chain.prefix}/v1/acp/sessions")
        chain.pair(chain.listener)  # the owner pairs it again (the same key)
        chain.wait_ready()
        self.assertEqual(client.snapshot(sid)["id"], sid)

    def test_11_linux_mode_has_no_sign_in_or_account_routes_and_unlisted_paths_never_reach_a_backend(self):
        chain = self.chain
        mark = chain.proxy.count()
        for method, path in (("GET", "/vm/v1/logins"), ("POST", "/vm/v1/logins"), ("GET", "/vm/v1/logins/0123456789abcdef"),
                             ("POST", "/vm/v1/logins/0123456789abcdef/code"), ("GET", "/vm/v1/accounts"), ("POST", "/vm/v1/accounts"),
                             ("GET", "/vm/v1/acp/nothing"), ("GET", "/vm/v1/jobs/../health"), ("GET", "/vm/v1/acp/sessions/0123456789abcdef/events?after=-1"),
                             ("GET", "/vm/v1/acp/sessions?x=1"), ("GET", "/vm//v1/health"), ("GET", "/vm/v2/health")):
            body = b"{}" if method == "POST" else None
            status, answer = chain.direct(method, path, body)  # the listener's own table
            self.assertEqual(status, 404, (method, path, answer))
            status, answer = chain.through_bridge(method, path, body)  # the bridge's copy of it
            self.assertEqual(status, 404, (method, path, answer))
        self.assertEqual(chain.proxy.count(), mark, "an unlisted path reached the backend")

    # -- 12-16. the body limit; then the end --------------------------------------------------------------------------------------

    def test_16_a_body_over_8_mib_is_refused_before_any_backend_sees_it_and_one_of_exactly_8_mib_is_not(self):
        self.use("long")
        chain = self.chain
        client = chain.acp()
        session = self.new_session(client)
        path = f"{chain.prefix}/v1/acp/sessions/{session.id}/rpc?client={client.client_id}"
        head = b'{"jsonrpc":"2.0","id":"big","method":"session/prompt","params":{"prompt":[{"type":"text","text":"'
        tail = b'"}]}}'
        big = head + b"a" * ((9 << 20) - len(head) - len(tail)) + tail
        mark = chain.proxy.count()
        # through the bridge: the caller, still sending, gets a clean 413 and not a broken pipe
        status, body = chain.through_bridge("POST", path, big, timeout=60)
        self.assertEqual((status, body["code"]), (413, "too_large"))
        # straight at the listener: it refuses (400) or cuts the connection; either way the backend is sent nothing
        try:
            status, body = chain.direct("POST", path, big, read_timeout=60)
            self.assertEqual(status, 400, body)
        except phonelink.LinkError:
            pass
        self.assertEqual(chain.proxy.count(), mark, "a body over 8 MiB reached the backend")
        self.assertEqual(session.snapshot()["state"], "idle")  # (this read is a request to the backend too)
        mark = chain.proxy.count()
        # exactly 8 MiB is within the door's limit: it is relayed and the backend answers (a malformed frame here: nothing is done)
        frame = b'{"jsonrpc":"1.0","pad":"'
        exact = frame + b"a" * ((8 << 20) - len(frame) - len(b'"}')) + b'"}'
        self.assertEqual(len(exact), 8 << 20)
        status, body = chain.through_bridge("POST", path, exact, timeout=60)
        self.assertIn(status, (400, 413), (status, body))
        self.assertEqual(chain.proxy.count(), mark + 1, "a body of exactly 8 MiB must reach the backend")
        status, body = chain.direct("POST", path, exact, read_timeout=60)
        self.assertIn(status, (400, 413), (status, body))
        self.assertEqual(chain.proxy.count(), mark + 2)
        self.assertEqual(session.snapshot()["state"], "idle")

    def test_zz_tearing_the_chain_down_leaves_nothing_behind(self):
        chain = self.chain
        chain.ensure_up()
        self.tidy()
        chain.close()
        type(self).checked_leaks = True
        self.assertEqual(chain.leaks(), [])


@unittest.skipUnless(support.READY, "needs JDK 17, the SDK's android-36 android.jar and openssl")
class AppChainTest(ChainTests, unittest.TestCase):
    """AcpServe <- PhoneListener <- bridge."""
    chain_class = support.AppChain

    def test_12_linux_mode_is_not_enrolled_on_this_listener(self):
        chain = self.chain
        mark = chain.proxy.count()
        status, body = chain.direct("GET", "/vm/v1/acp/harnesses")
        self.assertEqual((status, body["code"]), (503, "not_enrolled"))
        status, body = chain.direct("GET", "/gw/v1/info")
        self.assertEqual(status, 200)
        self.assertEqual([(b["id"], b.get("enrolled")) for b in body["backends"]], [("app", None), ("vm", False)])
        self.assertEqual([b.get("supported") for b in body["backends"] if b["id"] == "vm"], [True])  # the fixture is a device that supports Linux mode
        self.assertEqual(chain.proxy.count(), mark)


@unittest.skipUnless(support.READY, "needs JDK 17, the SDK's android-36 android.jar and openssl")
class VmChainTest(ChainTests, unittest.TestCase):
    """workstation agentd <- PhoneListener (enrolled token) <- bridge, prefix /vm."""
    chain_class = support.VmChain

    def test_12_enrollment_is_real_the_token_is_agentds_own_and_never_the_root_token(self):
        chain = self.chain
        token = chain.enrolled_token()
        self.assertNotEqual(token, chain.root_token)
        self.assertEqual(len(token), 32)
        record = json.loads((chain.agentd.root / "config" / "tokens.d" / chain.enrolled_id).read_text())
        import hashlib
        self.assertEqual(record["sha256"], hashlib.sha256(token.encode()).hexdigest())
        self.assertEqual(record["name"], "E2E phone")
        self.assertEqual(oct(chain.token_path.stat().st_mode & 0o777), "0o600")
        self.assertEqual(oct(chain.token_dir.stat().st_mode & 0o777), "0o700")
        self.assertFalse((chain.agentd.root / "runtime" / "enroll.json").exists(), "the offer is used up")
        enroll_heads = [r["head"] for r in chain.proxy.since(0) if r["head"].startswith("POST /v1/enroll ")]
        self.assertEqual(len(enroll_heads), 1)
        self.assertNotIn("Authorization", enroll_heads[0])
        # what the phone sees: the backend list says Linux mode is enrolled; the token is not in it
        status, info = chain.direct("GET", "/gw/v1/info")
        self.assertEqual(status, 200)
        self.assertEqual([(b["id"], b.get("enrolled")) for b in info["backends"]], [("app", None), ("vm", True)])
        self.assertNotIn(token, json.dumps(info))
        self.assertNotIn(chain.root_token, json.dumps(info))
        # the health agentd reports counts clients, it does not list tokens
        status, health = chain.direct("GET", "/vm/v1/health")
        self.assertEqual(status, 200)
        self.assertNotIn(token, json.dumps(health))
        self.assertGreaterEqual(health["enrolled_clients"], 1)
        # every request so far carried the enrolled token, none the root token
        self.assert_backend_saw_only_the_listeners_token()
        self.assertNotIn(chain.root_token, "\n".join(r["head"] for r in chain.proxy.since(0)))

    def test_13_without_enrollment_the_vm_routes_say_not_enrolled_and_nothing_reaches_agentd(self):
        chain = self.chain
        client = chain.acp()
        sid = self.new_session(client).id
        chain.listener.ask("forget")
        self.addCleanup(chain.enroll)  # leave it enrolled for the next test
        mark = chain.proxy.count()
        for method, tail in (("GET", "/acp/harnesses"), ("GET", "/acp/sessions"), ("POST", "/acp/sessions"), ("GET", f"/acp/sessions/{sid}"),
                             ("GET", f"/acp/sessions/{sid}/events?after=0"), ("POST", f"/acp/sessions/{sid}/rpc?client={client.client_id}"),
                             ("GET", "/health"), ("GET", "/settings")):
            for how in ("direct", "bridge"):
                body = b"{}" if method == "POST" else None
                status, answer = (chain.direct if how == "direct" else chain.through_bridge)(method, "/vm/v1" + tail, body)
                self.assertEqual((status, answer["code"]), (503, "not_enrolled"), (how, method, tail, answer))
        self.assertEqual(chain.proxy.count(), mark, "agentd was asked without an enrolled token")
        status, info = chain.direct("GET", "/gw/v1/info")
        self.assertEqual([(b["id"], b.get("enrolled")) for b in info["backends"]], [("app", None), ("vm", False)])
        with self.assertRaises(acpclient.AcpApiError) as refused:  # not a failure a retry can heal: the user has to enroll
            client.sessions()
        self.assertEqual((refused.exception.status, refused.exception.code), (503, "not_enrolled"))
        self.assertFalse(acpclient.is_transient(refused.exception))
        # a logins path is 404 enrolled or not, and the app's own backend is untouched by all this
        self.assertEqual(chain.direct("GET", "/vm/v1/logins")[0], 404)
        self.assertEqual(chain.direct("GET", "/v1/health")[0], 200)

    def test_14_a_wrong_or_revoked_agentd_token_fails_cleanly_and_the_root_token_is_never_the_fallback(self):
        chain = self.chain
        client = chain.acp()
        session = self.new_session(client)
        sid = session.id
        good = chain.enrolled_token()
        enrolled_id = chain.enrolled_id

        def every_route_says(status, code=None):
            for method, tail in (("GET", "/acp/harnesses"), ("GET", "/acp/sessions"), ("GET", f"/acp/sessions/{sid}"),
                                 ("GET", f"/acp/sessions/{sid}/events?after=0&wait=5"), ("POST", f"/acp/sessions/{sid}/attach"), ("GET", "/health")):
                started = time.monotonic()
                got, answer = chain.direct(method, "/vm/v1" + tail, b"{}" if method == "POST" else None)
                self.assertEqual(got, status, (method, tail, answer))
                self.assertIsInstance(answer, dict)
                self.assertIsInstance(answer.get("error"), str)
                self.assertNotIn(good, json.dumps(answer))
                self.assertNotIn(chain.root_token, json.dumps(answer))
                self.assertLess(time.monotonic() - started, 4, "a refusal must not be held like a long-poll")

        # 1. a wrong token (well formed, but not one agentd issued): agentd's 401 comes through, the client does not loop on it
        wrong = secrets.token_hex(16)
        chain.known_tokens.add(wrong)
        chain.token_path.write_text(wrong + "\n")
        try:
            every_route_says(401)
            started = time.monotonic()
            with self.assertRaises(acpclient.AcpApiError) as refused:
                client.snapshot(sid)
            self.assertEqual(refused.exception.status, 401)
            self.assertFalse(acpclient.is_transient(refused.exception))
            with self.assertRaises(acpclient.AcpApiError):
                list(client.follow(sid, 0, wait=5, deadline=time.monotonic() + 30))
            self.assertLess(time.monotonic() - started, 10, "a follower must give up on a 401, not retry it")
        finally:
            chain.token_path.write_text(good + "\n")
        self.assertEqual(client.snapshot(sid)["id"], sid)
        every_route_says_ok = client.harnesses()["harnesses"]  # the right token again: served
        self.assertTrue(every_route_says_ok)

        # 2. revoked by agentd's own command: the same 401; the root token still works at agentd, the listener does not use it
        clients_before = chain.agentd.request("GET", "/v1/health")[1]["enrolled_clients"]
        done = chain.revoke(enrolled_id)
        self.assertEqual(done.returncode, 0, done.stderr)
        healed = []
        self.addCleanup(lambda: healed or chain.enroll())  # leave it enrolled for whatever runs next
        every_route_says(401)
        status, direct_root, _ = chain.agentd.request("GET", "/v1/health")
        self.assertEqual(status, 200)
        self.assertEqual(direct_root["enrolled_clients"], clients_before - 1)  # exactly this client went; the root token has no entry at all
        self.assertEqual(chain.agentd.request("GET", "/v1/health", token=good)[0], 401)
        with self.assertRaises(acpclient.AcpApiError) as revoked:
            client.sessions()
        self.assertEqual(revoked.exception.status, 401)

        # 3. enrolling again heals it, with a new token, and the old one stays dead
        new_id = chain.enroll()
        healed.append(new_id)
        self.assertNotEqual(new_id, enrolled_id)
        self.assertNotEqual(chain.enrolled_token(), good)
        self.assertEqual(client.snapshot(sid)["id"], sid)
        self.assertEqual(chain.agentd.request("GET", "/v1/health", token=good)[0], 401)
        self.assert_backend_saw_only_the_listeners_token()
        self.assertNotIn(chain.root_token, "\n".join(r["head"] for r in chain.proxy.since(0)))

    def test_15_agentd_unreachable_is_a_clean_502_and_comes_back(self):
        chain = self.chain
        client = chain.acp()
        chain.agentd.stop()
        chain.proxy.pause()  # nothing listens where agentd was, as in the app: the listener's connect is refused
        try:
            status, answer = chain.direct("GET", "/vm/v1/acp/harnesses")
            self.assertEqual((status, answer["code"]), (502, "upstream_unreachable"))
            with self.assertRaises(acpclient.AcpApiError) as down:
                client.harnesses()
            self.assertTrue(acpclient.is_transient(down.exception))
        finally:
            chain.agentd.start(chain.agentd.port)
            chain.proxy.resume()
        chain.wait_ready()
        self.assertTrue(client.harnesses()["harnesses"])

    def test_16_the_fork_check_passes_through_the_listener_with_the_capability_flag_on(self):
        """docs/ACP.md 6.8: agentd with AGENTD_ACP_UNSTABLE=fork; the fork route goes through the listener's allow-list."""
        chain = self.chain
        self.use("short")
        chain.agentd.env["AGENTD_ACP_UNSTABLE"] = "fork"

        def restore():
            chain.agentd.env.pop("AGENTD_ACP_UNSTABLE", None)
            chain.restart_backend(kill=False)
            chain.wait_ready()
        self.addCleanup(restore)
        chain.restart_backend(kill=False)
        chain.wait_ready()
        context = conformance.Context(chain.url, "unused-token", prefix=chain.prefix, front_door=True)
        results = conformance.run(context, only=["fork_copy", "fork_flag_off"])
        self.assertEqual({r["check"]: r["result"] for r in results}, {"fork_flag_off": "SKIP", "fork_copy": "PASS"}, "\n" + chain.backend_log_tail())


if __name__ == "__main__":
    unittest.main()
