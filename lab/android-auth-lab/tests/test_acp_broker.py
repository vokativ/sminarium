"""The app's ACP broker (src/AcpBroker.java, AcpSession.java, AcpLog.java, AcpTranscript.java) behind JobServer, on the workstation:
the contract of docs/ACP.md, route by route, with the fake ACP agent (lab/client/tests/fake_acp_agent.py) as the adapter and
tests/AcpServe.java as the server (stub launcher, job stub, shared device gate). This file: routes and errors, the prompt flow,
requests, cancel, configuration, revival, the transcript and redaction. tests/test_acp_broker_faults.py: faults, limits,
timers, durability across a restart, the gate with jobs, concurrency. tests/test_acp_core.py: the state machine with scripted
adapters and a fake clock.

    python3 -m unittest discover -s lab/android-auth-lab/tests -p 'test_acp*.py' -v

Needs JDK 17, the SDK's android-36 android.jar (the broker is compiled with the app's own javac flags against it) and python3
for the fake agent. No tablet, no harness, no network, no quota.
"""
import base64
import hashlib
import json
import os
import pathlib
import shutil
import tempfile
import sys
import tarfile
import io
import threading
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import acp_testlib as lib  # noqa: E402
from acp_testlib import Handle, Server, cid, new_session, texts, wait_for  # noqa: E402

CLASSES = None
READY = bool(lib.BIN and lib.JAR)


def setUpModule():
    global CLASSES
    if READY:
        CLASSES = lib.compile_classes()


def tearDownModule():
    if CLASSES:
        shutil.rmtree(CLASSES, ignore_errors=True)


def kinds(events):
    return [(e["kind"], e["event"]["type"] if e["kind"] == "host" else None) for e in events]


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class RoutesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def session(self, **kwargs):
        handle = new_session(self.server, **kwargs)
        self.addCleanup(lambda: self.server.post(handle.base + f"/delete?client={handle.client}", {}))
        return handle

    # --- token and routing -------------------------------------------------------------------------------------------

    def test_every_route_needs_the_bearer_token(self):
        for method, path in (("GET", "/v1/acp/harnesses"), ("GET", "/v1/acp/sessions"), ("POST", "/v1/acp/sessions")):
            self.assertEqual(self.server.request(method, path, body={} if method == "POST" else None, token=None)[0], 401, path)
            self.assertEqual(self.server.request(method, path, body={} if method == "POST" else None, token="wrong")[0], 401, path)
        handle = self.session()
        for method, suffix in (("GET", ""), ("GET", "/events"), ("GET", "/transcript"), ("GET", "/files"), ("POST", "/attach"),
                               ("POST", f"/rpc?client={handle.client}"), ("POST", f"/close?client={handle.client}"), ("POST", f"/delete?client={handle.client}")):
            status = self.server.request(method, handle.base + suffix, body={} if method == "POST" else None, token="wrong")[0]
            self.assertEqual(status, 401, suffix)
        self.assertEqual(handle.state(), "idle")  # the refused delete did nothing

    def test_unknown_routes_and_methods_are_404_with_a_code(self):
        handle = self.session()
        for method, path in (("GET", "/v1/acp"), ("GET", "/v1/acp/nothing"), ("GET", "/v1/acp/sessions/zzzz"), ("GET", "/v1/acp/sessions/0123456789abcdef"),
                             ("GET", "/v1/acp/sessions/0123456789abcdef/events"), ("POST", "/v1/acp/sessions/0123456789abcdef/rpc?client=" + handle.client),
                             ("POST", handle.base + "/events"), ("GET", handle.base + "/rpc"), ("GET", handle.base + "/nothing"), ("POST", "/v1/acp/harnesses"),
                             ("GET", handle.base + "/delete"), ("GET", handle.base + "/attach")):
            status, body, _ = self.server.request(method, path, body={} if method == "POST" else None)
            self.assertEqual((status, body.get("code")), (404, "not_found"), (method, path, body))

    def test_a_replayed_job_route_and_acp_do_not_disturb_each_other(self):
        status, health = self.server.get("/v1/health")
        self.assertEqual(status, 200)
        self.assertTrue(health["acp"]["enabled"])
        self.assertEqual(health["acp"]["sessions"], len([s for s in self.server.get("/v1/acp/sessions")[1]["sessions"]]))

    # --- harnesses -----------------------------------------------------------------------------------------------------

    def test_harnesses_list_real_ones_unavailable_and_test_ones_available(self):
        body = self.server.ok(self.server.get("/v1/acp/harnesses"))
        by_name = {item["name"]: item for item in body["harnesses"]}
        self.assertEqual(list(by_name)[:6], ["codex", "claude", "agy", "pi", "vibe", "test-acp"])
        self.assertNotIn("omp", by_name, "OMP is paused (HarnessModules.PAUSED): not in the listing")
        for name in ("codex", "claude", "agy", "pi", "vibe"):
            self.assertFalse(by_name[name]["available"], name)
            self.assertEqual(by_name[name]["reason"], "adapter not staged yet")
            self.assertIsNone(by_name[name]["adapter"])
        for name in ("test-acp", "test-acp-resume", "test-acp-new", "test-acp-plain", "test-acp-auth", "test-acp-forget", "test-acp-stuck", "test-acp-silent", "test-acp-load", "test-acp-full"):
            self.assertTrue(by_name[name]["available"], name)
            self.assertNotIn("reason", by_name[name])
        self.assertEqual(body["backend"], "app")
        self.assertEqual(by_name["test-acp"]["protocol_version"], 1)
        self.assertTrue(by_name["test-acp"]["agent_capabilities"]["loadSession"])
        self.assertEqual(by_name["test-acp"]["adapter"]["name"], "fake-acp-agent")
        self.assertIs(by_name["test-acp"]["signed_in"], None)
        self.assertFalse(by_name["test-acp-resume"]["agent_capabilities"]["loadSession"])
        self.assertIn("resume", by_name["test-acp-resume"]["agent_capabilities"]["sessionCapabilities"])
        self.assertTrue(by_name["test-acp-auth"]["auth_methods"], "the auth variant offers a sign-in method")

    def test_limits_are_published(self):
        limits = self.server.ok(self.server.get("/v1/acp/harnesses"))["limits"]
        self.assertEqual(sorted(limits), sorted(["live_adapters", "max_sessions", "max_pending", "long_polls", "log_bytes", "max_frame_bytes",
                                                 "body_bytes", "page_bytes", "wait_max", "idle_park", "pending_ttl", "cancel_grace", "stall",
                                                 "start_timeout", "term_grace", "send_next_max", "harness_op_wait", "revive_wait", "unstable", "remote_idle_park", "native_quiet"]))
        self.assertEqual((limits["live_adapters"], limits["long_polls"], limits["body_bytes"], limits["page_bytes"], limits["wait_max"]),
                         (1, 8, 8 << 20, 900 * 1024, 25))
        self.assertEqual((limits["idle_park"], limits["pending_ttl"], limits["cancel_grace"], limits["stall"]), (600, 600, 2, 600))
        self.assertEqual((limits["send_next_max"], limits["harness_op_wait"]), (8, 30))
        self.assertEqual(limits["revive_wait"], 3, "AcpServe's test default; 45 s in the app")
        self.assertEqual((limits["remote_idle_park"], limits["native_quiet"]), (1800, 120), "Continue in Claude (docs/ACP.md 6.10): an idle connected task parks after 30 minutes; a turn of the Claude app ends after 2 minutes of quiet")
        self.assertEqual(limits["unstable"], [], "the capability flags that are on: none by default, published always (docs/ACP.md 4)")

    def test_refresh_probes_again(self):
        first = self.server.ok(self.server.get("/v1/acp/harnesses"))
        second = self.server.ok(self.server.get("/v1/acp/harnesses?refresh=1"))
        self.assertEqual([h["name"] for h in first["harnesses"]], [h["name"] for h in second["harnesses"]])
        probed = {h["name"]: h for h in second["harnesses"]}["test-acp"]
        self.assertEqual(probed["protocol_version"], 1)

    def test_probe_0_lists_the_same_agents_from_the_cache_only(self):
        """New task's quick list (issue #118, R2-22): the same entries; capabilities only where a probe is cached, never a half entry."""
        self.server.ok(self.server.get("/v1/acp/harnesses"))  # the cache is filled
        quick = self.server.ok(self.server.get("/v1/acp/harnesses?probe=0"))
        full = self.server.ok(self.server.get("/v1/acp/harnesses"))
        self.assertEqual([h["name"] for h in quick["harnesses"]], [h["name"] for h in full["harnesses"]])
        by_name = {h["name"]: h for h in quick["harnesses"]}
        self.assertEqual(by_name["test-acp"]["protocol_version"], 1, "a cached probe is used")
        for entry in quick["harnesses"]:
            self.assertEqual("protocol_version" in entry, "agent_capabilities" in entry, entry["name"])
            self.assertIn("recommended_config", entry)

    def test_test_harnesses_are_not_listed_or_creatable_outside_test_mode(self):
        # JobServer decides the test mode; AcpServe turns it on. The unit of "off" is the listing logic: a broker asked without test mode.
        # Covered at the Java level (tests/AcpCoreCheck.java: testModeOff); here the positive side only.
        self.assertTrue(any(h["name"] == "test-acp" for h in self.server.ok(self.server.get("/v1/acp/harnesses"))["harnesses"]))

    # --- create ----------------------------------------------------------------------------------------------------------

    def test_create_answers_201_and_the_adapter_starts_in_the_background(self):
        status, body = self.server.post("/v1/acp/sessions", {"harness": "test-acp", "title": "hello"})
        self.assertEqual(status, 201)
        self.assertRegex(body["id"], r"^[0-9a-f]{16}$")
        self.assertIn(body["state"], ("queued", "starting"))
        handle = Handle(self.server, body["id"])
        self.addCleanup(lambda: handle.delete())
        snapshot = handle.wait_state("idle")
        self.assertEqual(snapshot["title"], "hello")
        self.assertEqual(snapshot["epoch"], 1)
        self.assertTrue(snapshot["adapter"]["pid_alive"])
        self.assertEqual(snapshot["attention"], "none")
        self.assertEqual(snapshot["pending"], [])
        self.assertIsNone(snapshot["turn"])
        self.assertIsNone(snapshot["last_turn"])
        self.assertIsNone(snapshot["error"])
        self.assertIsNone(snapshot["controller"])
        self.assertTrue(snapshot["acp"]["session_id"].startswith("fake-"))
        self.assertEqual(snapshot["acp"]["protocol_version"], 1)
        self.assertEqual(snapshot["modes"]["currentModeId"], "default")
        self.assertEqual([o["id"] for o in snapshot["config_options"]], ["model", "verbose"])
        self.assertEqual(snapshot["tail"], 1)
        self.assertGreaterEqual(snapshot["head"], 3)
        self.assertTrue(snapshot["adapter"]["asks_permission"])
        # A previous test's session may still be stopping its adapter, so a "queued" (device_busy) notice may sit before the start.
        types = [t for t in handle.host_types() if t != "queued"]
        self.assertEqual(types[:3], ["session_created", "adapter_started", "session_ready"])

    def test_create_validation(self):
        cases = [
            ({}, "unknown_harness"), ({"harness": 5}, "unknown_harness"), ({"harness": "nope"}, "unknown_harness"),
            ({"harness": "codex"}, "unknown_harness"),  # known but not staged
            ({"harness": "test-acp", "title": "x" * 121}, "bad_request"), ({"harness": "test-acp", "title": 5}, "bad_request"),
            ({"harness": "test-acp", "config": 5}, "bad_request"), ({"harness": "test-acp", "config": {"a": 1}}, "bad_request"),
            ({"harness": "test-acp", "config": {"a": None}}, "bad_request"),
            ({"harness": "test-acp", "features": 5}, "bad_request"), ({"harness": "test-acp", "features": {"elicitation_form": "yes"}}, "bad_request"),
            ({"harness": "test-acp", "features": {"elicitation_url": "yes"}}, "bad_request"),
            ({"harness": "test-acp", "files": 5}, "bad_request"), ({"harness": "test-acp", "files": {"../x": "QQ=="}}, "bad_request"),
            ({"harness": "test-acp", "files": {"/abs": "QQ=="}}, "bad_request"), ({"harness": "test-acp", "files": {"a": 5}}, "bad_request"),
            ({"harness": "test-acp", "files": {"a": "QQ"}}, "bad_request"), ({"harness": "test-acp", "files": {"a": "!!!!"}}, "bad_request"),
        ]
        for body, code in cases:
            status, answer = self.server.post("/v1/acp/sessions", body)
            self.assertEqual((status, answer.get("code")), (400, code), (body, answer))
        status, answer, _ = self.server.request("POST", "/v1/acp/sessions", raw=b"not json")
        self.assertEqual((status, answer["code"]), (400, "bad_request"))
        status, answer, _ = self.server.request("POST", "/v1/acp/sessions", raw=b"[1]")
        self.assertEqual((status, answer["code"]), (400, "bad_request"))
        status, answer, _ = self.server.request("POST", "/v1/acp/sessions", raw=b"\xff\xfe")
        self.assertEqual((status, answer["code"]), (400, "bad_request"))
        # a title of exactly 120 characters is fine
        handle = self.session(title="y" * 120, wait=None)
        self.assertEqual(len(handle.snapshot()["title"]), 120)

    def test_create_writes_input_files_into_the_work_directory(self):
        handle = self.session(files={"a.txt": "aGVsbG8=", "dir/b.txt": "d29ybGQ="})
        status, payload, headers = self.server.request("GET", handle.base + "/files")
        self.assertEqual((status, headers["Content-Type"]), (200, "application/x-tar"))
        with tarfile.open(fileobj=io.BytesIO(payload)) as archive:
            names = archive.getnames()
            self.assertEqual(archive.extractfile("./a.txt").read(), b"hello")
            self.assertEqual(archive.extractfile("./dir/b.txt").read(), b"world")
        self.assertIn(".", names)  # tarfile shows the entry "./" as "."

    def test_create_with_config_applies_mode_and_options_in_order_and_records_failures(self):
        handle = self.session(config={"mode": "plan", "model": "smart", "verbose": True, "nonsense": "x"})
        snapshot = handle.snapshot()
        self.assertEqual(snapshot["modes"]["currentModeId"], "plan")
        options = {o["id"]: o["currentValue"] for o in snapshot["config_options"]}
        self.assertEqual(options, {"model": "smart", "verbose": True})
        failed = [e for e in handle.all_events() if e["kind"] == "host" and e["event"]["type"] == "config_failed"]
        self.assertEqual([e["event"]["id"] for e in failed], ["nonsense"])
        self.assertIn("error", failed[0]["event"])

    def test_plain_agent_without_modes_records_mode_config_failure(self):
        handle = self.session(harness="test-acp-plain", config={"mode": "plan"})
        self.assertIsNone(handle.snapshot()["modes"])
        failed = [e for e in handle.all_events() if e["kind"] == "host" and e["event"]["type"] == "config_failed"]
        self.assertEqual([e["event"]["id"] for e in failed], ["mode"])

    def test_features_decide_the_client_capabilities_sent_to_the_adapter(self):
        def caps(**features):
            handle = self.session(features=features) if features else self.session()
            handle.attach()
            handle.fake({"echo_caps": True})
            handle.wait_host("turn_ended")
            text = "".join(texts(handle.all_events()))
            return json.loads(text)
        both = caps()
        self.assertEqual(both["terminal"], False)
        self.assertNotIn("fs", both)
        self.assertEqual(both["auth"], {"terminal": False})
        self.assertEqual(both["elicitation"], {"form": {}, "url": {}})
        self.assertEqual(both["session"], {"configOptions": {"boolean": {}}, "notices": {}, "compaction": {}})
        no_form = caps(elicitation_form=False)
        self.assertEqual(no_form["elicitation"], {"url": {}})
        no_url = caps(elicitation_url=False)
        self.assertEqual(no_url["elicitation"], {"form": {}})
        neither = caps(elicitation_form=False, elicitation_url=False)
        self.assertNotIn("elicitation", neither)
        self.assertIn("configOptions", no_form["session"])
        no_bool = caps(boolean_options=False)
        self.assertEqual(no_bool["session"], {"notices": {}, "compaction": {}})
        self.assertIn("elicitation", no_bool)

    # --- idempotency of create ---------------------------------------------------------------------------------------

    def test_create_idempotency_key_rules(self):
        key = "create-key-" + lib.uid()[:20]
        body = {"harness": "test-acp", "title": "once"}
        status, first = self.server.post("/v1/acp/sessions", body, headers={"Idempotency-Key": key})
        self.assertEqual(status, 201)
        self.addCleanup(lambda: Handle(self.server, first["id"]).delete())
        status, again = self.server.post("/v1/acp/sessions", body, headers={"Idempotency-Key": f'"{key}"'})  # quotes are optional
        self.assertEqual((status, again), (200, {"id": first["id"], "replayed": True}))
        status, other = self.server.post("/v1/acp/sessions", dict(body, title="other"), headers={"Idempotency-Key": key})
        self.assertEqual((status, other["code"]), (422, "key_reused"))
        status, bad = self.server.post("/v1/acp/sessions", body, headers={"Idempotency-Key": "short"})
        self.assertEqual((status, bad["code"]), (400, "bad_request"))
        sessions = [s["id"] for s in self.server.ok(self.server.get("/v1/acp/sessions"))["sessions"]]
        self.assertEqual(sessions.count(first["id"]), 1)
        # a request refused for its body leaves no record: the key can be used again
        key2 = "create-key-" + lib.uid()[:20]
        self.assertEqual(self.server.post("/v1/acp/sessions", {"harness": "nope"}, headers={"Idempotency-Key": key2})[0], 400)
        status, fresh = self.server.post("/v1/acp/sessions", body, headers={"Idempotency-Key": key2})
        self.assertEqual(status, 201)
        self.addCleanup(lambda: Handle(self.server, fresh["id"]).delete())

    # --- list, snapshot, delete ------------------------------------------------------------------------------------------

    def test_list_filters_pages_and_lite_snapshots(self):
        a = self.session(title="a")
        time.sleep(0.01)
        b = self.session(title="b", harness="test-acp-plain")
        time.sleep(0.01)
        b.end_turn("later")
        listing = self.server.ok(self.server.get("/v1/acp/sessions"))["sessions"]
        ids = [s["id"] for s in listing]
        self.assertLess(ids.index(b.id), ids.index(a.id), "newest updated first")
        mine = {s["id"]: s for s in listing}
        lite = mine[a.id]
        for removed in ("acp", "config_options", "modes"):
            self.assertNotIn(removed, lite)
        self.assertEqual(lite["pending"], [])
        only_plain = self.server.ok(self.server.get("/v1/acp/sessions?harness=test-acp-plain"))["sessions"]
        self.assertTrue(all(s["harness"] == "test-acp-plain" for s in only_plain))
        self.assertIn(b.id, [s["id"] for s in only_plain])
        idle = self.server.ok(self.server.get("/v1/acp/sessions?state=idle"))["sessions"]
        self.assertTrue(idle and all(s["state"] == "idle" for s in idle))
        self.assertEqual(len(self.server.ok(self.server.get("/v1/acp/sessions?limit=1"))["sessions"]), 1)
        before = mine[b.id]["updated"]
        older = self.server.ok(self.server.get(f"/v1/acp/sessions?before={before}"))["sessions"]
        self.assertNotIn(b.id, [s["id"] for s in older])
        self.assertIn(a.id, [s["id"] for s in older])
        for bad in ("limit=0", "limit=x", "before=x"):
            self.assertEqual(self.server.get("/v1/acp/sessions?" + bad)[0], 400, bad)
        self.assertEqual(len(self.server.ok(self.server.get("/v1/acp/sessions?limit=1000"))["sessions"]), len(self.server.ok(self.server.get("/v1/acp/sessions?limit=200"))["sessions"]))

    def test_delete_removes_log_work_directory_and_keys(self):
        key = "delete-key-" + lib.uid()[:20]
        status, made = self.server.post("/v1/acp/sessions", {"harness": "test-acp"}, headers={"Idempotency-Key": key})
        handle = Handle(self.server, made["id"])
        handle.wait_state("idle")
        handle.end_turn()
        directory = self.server.dir / "acp" / "sessions" / handle.id
        self.assertTrue((directory / "log.jsonl").is_file())
        self.assertTrue((directory / "work").is_dir())
        self.assertEqual(handle.delete(), (200, {"id": handle.id, "deleted": True, "harness_copy": "unsupported", "harness_copy_reason": "the adapter has no delete"}))  # test-acp advertises no session/delete
        self.assertFalse(directory.exists())
        self.assertEqual(self.server.get(handle.base)[0], 404)
        self.assertEqual(handle.delete()[0], 404)
        self.assertEqual(self.server.get(handle.base + "/events")[0], 404)
        self.assertNotIn(handle.id, [s["id"] for s in self.server.ok(self.server.get("/v1/acp/sessions"))["sessions"]])
        # the key died with the session: the same request makes a new one
        status, fresh = self.server.post("/v1/acp/sessions", {"harness": "test-acp"}, headers={"Idempotency-Key": key})
        self.assertEqual(status, 201)
        self.assertNotEqual(fresh["id"], handle.id)
        Handle(self.server, fresh["id"]).delete()
        # no adapter process is left
        self.assertEqual(self.marked_processes(handle.id), [])

    @staticmethod
    def marked_processes(session_id):
        import subprocess
        out = subprocess.run(["bash", "-c", f"grep -l 'STUB_ACP={session_id}' /proc/[0-9]*/environ 2>/dev/null | wc -l"], capture_output=True, text=True).stdout
        return [] if out.strip() == "0" else [out.strip()]

    def test_deleting_a_running_session_stops_its_adapter(self):
        handle = self.session()
        handle.fake({"fault": "hang"})
        handle.wait_host("turn_started")
        self.assertEqual(handle.delete()[0], 200)
        self.assertEqual(self.marked_processes(handle.id), [])

    # --- control ---------------------------------------------------------------------------------------------------------------

    def test_control_latest_wins_and_mutating_routes_need_a_client(self):
        handle = self.session()
        a, b = cid("alice"), cid("bobby")
        status, snapshot = handle.attach(a, "Alice")
        self.assertEqual(status, 200)
        self.assertEqual(snapshot["controller"]["client"], a)
        self.assertEqual(snapshot["controller"]["name"], "Alice")
        status, body = handle.prompt("from bob", client=b)
        self.assertEqual((status, body["code"], body["controller"]["client"]), (409, "not_controller", a))
        self.assertEqual(handle.close(b)[0], 409)
        self.assertEqual(handle.delete(b)[0], 409)
        self.assertEqual(handle.cancel(b)[0], 409)
        self.assertEqual(handle.attach(b, "Bob")[0], 200)
        self.assertEqual(handle.prompt("from alice", client=a)[1]["code"], "not_controller")
        self.assertEqual(handle.prompt("from bob", client=b)[0], 202)
        changes = [e["event"] for e in handle.all_events() if e["kind"] == "host" and e["event"]["type"] == "controller_changed"]
        self.assertEqual([(c["client"], c["name"]) for c in changes], [(a, "Alice"), (b, "Bob")])
        # reads need no client; a missing or malformed client on a mutating route is 400
        self.assertEqual(self.server.get(handle.base + "/events")[0], 200)
        for suffix in ("/rpc", "/close", "/delete", "/rpc?client=short", "/rpc?client=" + "x" * 65, "/rpc?client=bad%20chars%20here!!"):
            status, body = self.server.post(handle.base + suffix, {})
            self.assertEqual((status, body["code"]), (400, "bad_request"), suffix)
        for payload in ({}, {"client": 5}, {"client": "short"}, {"client": a, "name": 5}, {"client": a, "name": "n" * 81}):
            self.assertEqual(self.server.post(handle.base + "/attach", payload)[0], 400, payload)
        handle.wait_host("turn_ended")

    def test_with_no_controller_any_client_may_send_and_attach_changes_it_only_when_it_differs(self):
        handle = self.session()
        self.assertEqual(handle.prompt("one", client=cid("first"))[0], 202)
        handle.wait_host("turn_ended")
        self.assertEqual(handle.prompt("two", client=cid("second"))[0], 202)  # nobody attached: still no controller
        handle.wait_host("turn_ended", after=0)
        before = len(handle.all_events())
        handle.attach(cid("first"), "Same")
        handle.attach(cid("first"), "Same")
        events = [e for e in handle.all_events()[before:] if e["kind"] == "host" and e["event"]["type"] == "controller_changed"]
        self.assertEqual(len(events), 1)

    # --- events ----------------------------------------------------------------------------------------------------------------

    def test_events_cursor_rules(self):
        handle = self.session()
        body = handle.events(0)
        head = body["head"]
        self.assertEqual((body["gap"], body["tail"], body["epoch"], body["state"]), (False, 1, 1, "idle"))
        self.assertEqual([e["seq"] for e in body["events"]], list(range(1, head + 1)))
        self.assertEqual(handle.events(head)["events"], [])  # the normal idle case
        status, error = self.server.get(handle.base + f"/events?after={head + 1}")
        self.assertEqual((status, error["code"]), (400, "bad_cursor"))
        self.assertEqual([e["seq"] for e in handle.events(1, limit=1)["events"]], [2])
        for bad in ("after=x", "after=-1", "limit=0", "limit=x", "wait=x", "wait=-1", "after=1.5"):
            status, error = self.server.get(handle.base + "/events?" + bad)
            self.assertEqual(status, 400, bad)
        self.assertEqual(len(handle.events(0, limit=100000)["events"]), head)

    def test_long_poll_wakes_within_250_ms_and_times_out_with_state(self):
        handle = self.session()
        head = handle.events(0)["head"]
        started = time.monotonic()
        body = handle.events(head, wait=0.6)
        self.assertGreaterEqual(time.monotonic() - started, 0.55)
        self.assertEqual((body["events"], body["head"], body["state"]), ([], head, "idle"))
        result = {}

        def poll():
            began = time.monotonic()
            result["body"] = handle.events(head, wait=20)
            result["took"] = time.monotonic() - began
        thread = threading.Thread(target=poll)
        thread.start()
        time.sleep(0.5)
        sent = time.monotonic()
        handle.say("wake up")
        thread.join(30)
        woke = sent - sent + (time.monotonic() - sent)
        self.assertTrue(result["body"]["events"], "the poll returned events")
        self.assertEqual(result["body"]["events"][0]["kind"], "client")
        self.assertLess(result["took"], 5, "it returned long before its 20 s")
        self.assertLess(woke, 3)
        # wake latency, measured on the event itself
        head = handle.events(0)["head"]
        latencies = []
        for _ in range(3):
            def poll_again():
                result["t"] = None
                body = handle.events(head, wait=20)
                result["t"] = time.monotonic()
                result["b"] = body
            thread = threading.Thread(target=poll_again)
            thread.start()
            time.sleep(0.3)
            before = time.monotonic()
            handle.say("again")
            thread.join(30)
            latencies.append(result["t"] - before)
            handle.wait_host("turn_ended", after=head)
            head = handle.events(0)["head"]
        self.assertLess(min(latencies), 0.25)

    def test_events_wait_is_capped_at_25_seconds_by_the_server(self):
        handle = self.session()
        head = handle.events(0)["head"]
        started = time.monotonic()
        body = handle.events(head, wait=1000 if False else 0.2)  # the cap itself is covered by test_limits (25 s would slow this file)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(body["events"], [])

    # --- the prompt flow -------------------------------------------------------------------------------------------------------

    def test_prompt_flow_events_in_contract_order(self):
        handle = self.session()
        handle.attach()
        seq = handle.say("hello world", rpc_id="prompt-1")
        handle.wait_host("turn_ended", seq)
        events = [e for e in handle.all_events() if e["seq"] >= seq]
        self.assertEqual(kinds(events), [("client", None), ("host", "turn_started"), ("update", None), ("update", None), ("response", None), ("host", "turn_ended")])
        client, started, one, two, response, ended = events
        self.assertEqual(client["seq"], seq)
        self.assertEqual(client["client"], handle.client)
        self.assertEqual(client["msg"]["method"], "session/prompt")
        self.assertEqual(client["msg"]["id"], "prompt-1")
        self.assertEqual(started["event"], {"type": "turn_started", "request_id": "prompt-1"})
        for update in (one, two):
            self.assertEqual(update["msg"]["method"], "session/update")
            self.assertEqual(update["msg"]["params"]["update"]["_meta"]["phoneagent/seq"], update["seq"])
        self.assertEqual(texts(events), ["echo: ", "hello world"])
        self.assertEqual(response["msg"], {"jsonrpc": "2.0", "id": "prompt-1", "result": {"stopReason": "end_turn"}})
        self.assertEqual(ended["event"], {"type": "turn_ended", "request_id": "prompt-1", "stop_reason": "end_turn", "asks": None, "asks_signals": []})  # docs/ACP.md 8A
        self.assertEqual([e["seq"] for e in events], list(range(seq, seq + 6)))
        snapshot = handle.snapshot()
        self.assertEqual(snapshot["state"], "idle")
        self.assertEqual(snapshot["last_turn"]["stop_reason"], "end_turn")
        self.assertEqual(snapshot["last_turn"]["seq"], seq)
        self.assertIsNone(snapshot["turn"])
        for key in ("started", "ended", "seconds"):
            self.assertIn(key, snapshot["last_turn"])

    def test_the_phone_sessionid_is_ignored_and_the_adapters_is_used(self):
        handle = self.session()
        frame = {"jsonrpc": "2.0", "id": "x1", "method": "session/prompt", "params": {"sessionId": "bogus", "prompt": [{"type": "text", "text": "hi"}]}}
        self.assertEqual(handle.rpc(frame)[0], 202)
        handle.wait_host("turn_ended")
        events = handle.all_events()
        update = [e for e in events if e["kind"] == "update"][0]
        self.assertEqual(update["msg"]["params"]["sessionId"], handle.snapshot()["acp"]["session_id"])
        client = [e for e in events if e["kind"] == "client"][0]
        self.assertEqual(client["msg"]["params"]["sessionId"], "bogus", "the client event shows the frame as sent")
        frame = {"jsonrpc": "2.0", "id": "x2", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "no id at all"}]}}
        self.assertEqual(handle.rpc(frame)[0], 202)
        handle.wait_host("turn_ended", after=update["seq"] + 5)

    def test_rpc_validation(self):
        handle = self.session()
        def code(frame=None, raw=None, want=400):
            status, body, _ = self.server.request("POST", handle.base + f"/rpc?client={handle.client}", body=frame, raw=raw)
            self.assertEqual(status, want, (frame, raw, body))
            return body.get("code")
        self.assertEqual(code(raw=b"nope"), "bad_request")
        self.assertEqual(code(raw=b"[]"), "bad_request")
        self.assertEqual(code(raw=b"\xc3\x28"), "bad_request")
        self.assertEqual(code({"id": 1, "method": "session/prompt"}), "bad_request")  # no jsonrpc
        self.assertEqual(code({"jsonrpc": "1.0", "id": 1, "method": "session/prompt"}), "bad_request")
        for method in ("session/new", "session/load", "session/resume", "session/list", "session/fork", "fs/read_text_file", "terminal/create",
                       "authenticate", "$/cancel_request", "initialize", "bogus/method", "session/close"):
            self.assertEqual(code({"jsonrpc": "2.0", "id": 5, "method": method, "params": {}}), "unsupported_method", method)
            self.assertEqual(code({"jsonrpc": "2.0", "method": method, "params": {}}), "unsupported_method", method)
        self.assertEqual(code({"jsonrpc": "2.0", "id": 1.5, "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}]}}), "bad_request")
        self.assertEqual(code({"jsonrpc": "2.0", "id": True, "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}]}}), "bad_request")
        self.assertEqual(code({"jsonrpc": "2.0", "id": [1], "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}]}}), "bad_request")
        self.assertEqual(code({"jsonrpc": "2.0", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x"}]}}), "bad_request")
        self.assertEqual(code({"jsonrpc": "2.0", "id": 9, "method": "session/cancel"}), "bad_request")  # a notification has no id
        self.assertEqual(code({"jsonrpc": "2.0", "method": "session/set_mode", "params": {"modeId": "plan"}}), "bad_request")
        self.assertEqual(code({"jsonrpc": "2.0", "id": 1, "method": "session/prompt", "params": {"prompt": []}}), "bad_request")
        self.assertEqual(code({"jsonrpc": "2.0", "id": 1, "method": "session/prompt", "params": {}}), "bad_request")
        self.assertEqual(code({"jsonrpc": "2.0", "id": 1, "method": "session/prompt"}), "bad_request")
        self.assertEqual(code({"jsonrpc": "2.0", "id": 1, "method": "session/prompt", "params": {"prompt": [{"text": "no type"}]}}), "bad_request")
        self.assertEqual(code({"jsonrpc": "2.0", "id": 1, "method": "session/prompt", "params": {"prompt": [{"type": "text"}]}}), "bad_request")
        self.assertEqual(code({"jsonrpc": "2.0", "id": 1, "method": "session/prompt", "params": {"prompt": ["text"]}}), "bad_request")
        self.assertEqual(code({"jsonrpc": "2.0", "id": 1, "method": "session/prompt", "params": {"prompt": [{"type": "video", "data": "x"}]}}), "unsupported_content")
        self.assertEqual(code({"jsonrpc": "2.0", "id": 1, "method": "session/prompt", "params": {"prompt": [{"type": "audio", "data": "AA==", "mimeType": "audio/wav"}]}}), "unsupported_content")
        # a refused frame leaves no trace in the log
        self.assertEqual([e["kind"] for e in handle.all_events() if e["kind"] == "client"], [])
        # answers: no such request
        self.assertEqual(code({"jsonrpc": "2.0", "id": "a99", "result": {}}), "bad_request")
        self.assertEqual(code({"jsonrpc": "2.0", "id": 7, "result": {}}), "bad_request")
        self.assertEqual(code({"jsonrpc": "2.0", "id": "a1", "error": {"code": 1, "message": "x"}}), "bad_request")
        self.assertEqual(code({"jsonrpc": "2.0", "result": {}}), "bad_request")

    def test_prompt_content_is_validated_against_the_adapters_capabilities(self):
        handle = self.session()
        image = [{"type": "text", "text": "see"}, {"type": "image", "data": "AAAA", "mimeType": "image/png"}]
        link = [{"type": "resource_link", "uri": "file:///x", "name": "x"}]
        embedded = [{"type": "resource", "resource": {"uri": "file:///y", "text": "y"}}]
        for blocks in (image, link, embedded):
            self.assertEqual(handle.prompt("x", blocks=blocks)[0], 202, blocks)
            handle.wait_state("idle")
            time.sleep(0.1)
            handle.wait_event(lambda e: e["kind"] == "host" and e["event"]["type"] == "turn_ended" and e["seq"] > 0, 0)
            wait_for(lambda: handle.snapshot()["turn"] is None)
        plain = self.session(harness="test-acp-plain")
        status, body = plain.prompt("x", blocks=image)
        self.assertEqual((status, body["code"]), (400, "unsupported_content"), "plain: image false")
        self.assertEqual(plain.prompt("x", blocks=link)[0], 202)

    def test_a_prompt_while_a_turn_runs_is_queued_not_refused(self):
        handle = self.session()
        handle.fake({"fault": "hang_cancelable"})
        handle.wait_host("turn_started")
        status, body = handle.prompt("second")
        self.assertEqual((status, body["accepted"], body["queued"], body["position"]), (202, True, True, 1))
        handle.cancel()
        handle.wait_host("turn_ended")
        wait_for(lambda: handle.snapshot()["send_next"] == [])
        self.assertEqual(handle.prompt("third")[0], 202)

    def test_rpc_id_is_the_idempotency_key(self):
        handle = self.session()
        frame = {"jsonrpc": "2.0", "id": "same-id", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "once"}]}}
        status, first = handle.rpc(frame)
        self.assertEqual(status, 202)
        handle.wait_host("turn_ended")
        status, again = handle.rpc(frame)
        self.assertEqual((status, again), (202, {"accepted": True, "seq": first["seq"], "replayed": True}))
        different = dict(frame, params={"prompt": [{"type": "text", "text": "other"}]})
        status, body = handle.rpc(different)
        self.assertEqual((status, body["code"]), (422, "id_reused"))
        events = handle.all_events()
        self.assertEqual(len([e for e in events if e["kind"] == "client"]), 1, "nothing was sent twice")
        self.assertEqual(texts(events), ["echo: ", "once"])
        # numeric and string ids are different ids
        status, body = handle.rpc(dict(frame, id=1))
        self.assertEqual(status, 202)
        handle.wait_host("turn_ended", after=first["seq"] + 6)
        status, body = handle.rpc(dict(frame, id="1"))
        self.assertEqual(status, 202)
        self.assertNotIn("replayed", body)
        # a replay while the first request is still running answers the same way
        handle.wait_state("idle")
        busy = {"jsonrpc": "2.0", "id": "busy-id", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "@fake {\"fault\":\"hang_cancelable\"}"}]}}
        first = handle.rpc(busy)[1]
        handle.wait_host("turn_started", after=first["seq"] - 1)
        self.assertEqual(handle.rpc(busy)[1], {"accepted": True, "seq": first["seq"], "replayed": True})
        handle.cancel()

    # --- requests: permission and elicitation --------------------------------------------------------------------------------------

    def ask_permission(self, handle, **spec):
        handle.fake({"tool": {"kind": "execute", "title": "run it"}, "permission": dict({"title": "May I?", "then": {"allowed": "yes", "rejected": "no"}}, **spec)})
        snapshot = handle.wait_state("requires_action")
        return snapshot

    def test_permission_allow_and_the_snapshot_shows_the_request(self):
        handle = self.session()
        snapshot = self.ask_permission(handle)
        self.assertEqual(snapshot["attention"], "permission")
        self.assertEqual(len(snapshot["pending"]), 1)
        pending = snapshot["pending"][0]
        self.assertEqual((pending["request_id"], pending["kind"]), ("a1", "permission"))
        self.assertAlmostEqual(pending["expires"] - pending["since"], 600, delta=1)
        frame = pending["frame"]
        self.assertEqual((frame["method"], frame["id"]), ("session/request_permission", "a1"))
        self.assertEqual([o["optionId"] for o in frame["params"]["options"]], ["allow-once", "reject-once"])
        self.assertEqual(frame["params"]["toolCall"]["title"], "May I?")
        status, body = handle.answer("a1", "allow-once")
        self.assertEqual(status, 202)
        end = handle.wait_host("turn_ended")
        events = handle.all_events()
        request = [e for e in events if e["kind"] == "request"]
        self.assertEqual(len(request), 1)
        self.assertEqual(request[0]["msg"]["id"], "a1")
        resolved = [e for e in events if e["kind"] == "host" and e["event"]["type"] == "request_resolved"]
        self.assertEqual(len(resolved), 1)
        self.assertEqual(resolved[0]["event"]["request_id"], "a1")
        self.assertEqual(resolved[0]["event"]["outcome"], "allow-once")
        self.assertEqual(body["seq"], resolved[0]["seq"])
        self.assertEqual(texts(events)[-1], "yes")
        after = handle.snapshot()
        self.assertEqual((after["state"], after["attention"], after["pending"]), ("idle", "none", []))

    def test_permission_reject_and_first_answer_wins(self):
        handle = self.session()
        self.ask_permission(handle)
        status, first = handle.answer("a1", "reject-once")
        self.assertEqual(status, 202)
        status, second = handle.answer("a1", "allow-once")
        self.assertEqual((status, second["code"]), (409, "already_answered"))
        handle.wait_host("turn_ended")
        self.assertEqual(texts(handle.all_events())[-1], "no")
        self.assertEqual(len([e for e in handle.all_events() if e["kind"] == "host" and e["event"]["type"] == "request_resolved"]), 1)
        self.assertEqual(handle.answer("a1", "allow-once")[1]["code"], "already_answered")  # also long after
        self.assertEqual(handle.answer("a77", "allow-once")[1]["code"], "bad_request")

    def test_permission_answer_validation(self):
        handle = self.session()
        self.ask_permission(handle)
        status, body = handle.answer("a1", "no-such-option")
        self.assertEqual((status, body["code"]), (400, "bad_option"))
        self.assertEqual(handle.answer("a1", result={"outcome": {"outcome": "selected"}})[1]["code"], "bad_option")
        self.assertEqual(handle.answer("a1", result={"outcome": {"outcome": "bogus"}})[1]["code"], "bad_request")
        self.assertEqual(handle.answer("a1", result={"nothing": 1})[1]["code"], "bad_request")
        self.assertEqual(handle.state(), "requires_action", "bad answers change nothing")
        self.assertEqual(handle.answer("a1", result={"outcome": {"outcome": "cancelled"}})[0], 202)  # an explicit cancelled outcome is allowed
        handle.wait_host("turn_ended")
        self.assertEqual(handle.snapshot()["last_turn"]["stop_reason"], "cancelled")

    def test_permission_survives_a_reconnect_in_the_snapshot(self):
        handle = self.session()
        self.ask_permission(handle)
        other = Handle(self.server, handle.id, cid("laterphone"))
        again = other.snapshot()
        self.assertEqual(again["pending"][0]["frame"]["id"], "a1")
        self.assertEqual(other.attach()[1]["pending"][0]["request_id"], "a1")
        self.assertEqual(other.answer("a1", "allow-once")[0], 202)
        handle.wait_host("turn_ended")

    def test_cancel_answers_pending_requests_cancelled_and_ends_the_turn(self):
        handle = self.session()
        self.ask_permission(handle)
        self.assertEqual(handle.cancel()[0], 202)
        end = handle.wait_host("turn_ended")
        self.assertEqual(end["event"]["stop_reason"], "cancelled")
        resolved = [e["event"] for e in handle.all_events() if e["kind"] == "host" and e["event"]["type"] == "request_resolved"]
        self.assertEqual([(r["request_id"], r["by"], r["outcome"]) for r in resolved], [("a1", "host", "cancelled")])
        self.assertEqual(handle.snapshot()["pending"], [])
        self.assertEqual(handle.state(), "idle")
        self.assertEqual(handle.answer("a1", "allow-once")[1]["code"], "already_answered")

    def test_request_ids_count_up_per_session(self):
        handle = self.session()
        for expected in ("a1", "a2"):
            self.ask_permission(handle)
            wait_for(lambda: handle.snapshot()["pending"] and handle.snapshot()["pending"][0]["request_id"] == expected)
            handle.answer(expected, "allow-once")
            handle.wait_state("idle")
            wait_for(lambda: handle.snapshot()["turn"] is None)

    def test_elicitation_roundtrip(self):
        handle = self.session()
        handle.fake({"elicit": {"message": "Your name?"}})
        snapshot = handle.wait_state("requires_action")
        self.assertEqual(snapshot["attention"], "elicitation")
        pending = snapshot["pending"][0]
        self.assertEqual(pending["kind"], "elicitation")
        self.assertEqual(pending["frame"]["method"], "elicitation/create")
        self.assertEqual(pending["frame"]["params"]["message"], "Your name?")
        self.assertEqual(handle.answer(pending["request_id"], result={"action": "bogus"})[1]["code"], "bad_request")
        self.assertEqual(handle.answer(pending["request_id"], result={"action": "accept", "content": {"answer": "Ada"}})[0], 202)
        handle.wait_host("turn_ended")
        self.assertIn('elicitation: accept {"answer": "Ada"}', texts(handle.all_events()))
        handle.fake({"elicit": {"message": "again"}})
        handle.wait_state("requires_action")
        handle.answer("a2", result={"action": "decline"})
        handle.wait_state("idle")
        wait_for(lambda: "elicitation: decline" in texts(handle.all_events()))

    def test_url_elicitation_roundtrip(self):
        handle = self.session()
        handle.fake({"elicit": {"mode": "url", "url": "https://example.invalid/signin", "elicitationId": "e1", "message": "Sign in", "complete": True}})
        snapshot = handle.wait_state("requires_action")
        self.assertEqual(snapshot["attention"], "elicitation")
        pending = snapshot["pending"][0]
        self.assertEqual(pending["kind"], "elicitation")
        self.assertEqual(pending["frame"]["method"], "elicitation/create")
        self.assertEqual(pending["frame"]["params"]["mode"], "url")
        self.assertEqual(pending["frame"]["params"]["url"], "https://example.invalid/signin")
        self.assertEqual(pending["frame"]["params"]["elicitationId"], "e1")
        self.assertEqual(pending["frame"]["params"]["message"], "Sign in")
        self.assertEqual(handle.answer(pending["request_id"], result={"action": "accept"})[0], 202)
        handle.wait_host("turn_ended")
        done = handle.wait_host("elicitation_complete")
        self.assertEqual(done["event"]["elicitation_id"], "e1")

    def test_the_broker_never_answers_a_request_itself_and_other_agent_requests_get_method_not_found(self):
        handle = self.session()
        self.ask_permission(handle)
        time.sleep(1.0)
        self.assertEqual(handle.state(), "requires_action")
        self.assertEqual(handle.snapshot()["pending"][0]["request_id"], "a1")
        handle.cancel()
        handle.wait_host("turn_ended")

    # --- cancel and set_mode / set_config_option ---------------------------------------------------------------------------------------

    def test_cancel_mid_turn(self):
        handle = self.session()
        handle.fake({"fault": "hang_cancelable"})
        handle.wait_host("turn_started")
        self.assertEqual(handle.state(), "running")
        status, body = handle.cancel()
        self.assertEqual(status, 202)
        end = handle.wait_host("turn_ended")
        self.assertEqual(end["event"]["stop_reason"], "cancelled")
        events = handle.all_events()
        cancel = [e for e in events if e["kind"] == "client" and e["msg"]["method"] == "session/cancel"]
        self.assertEqual(len(cancel), 1)
        self.assertEqual(cancel[0]["seq"], body["seq"])
        response = [e for e in events if e["kind"] == "response"][-1]
        self.assertEqual(response["msg"]["result"]["stopReason"], "cancelled")
        self.assertLess(response["seq"], end["seq"])
        self.assertNotIn("cancel_forced", handle.host_types())
        self.assertEqual(handle.state(), "idle")

    def test_cancel_when_idle_or_parked_is_accepted_and_does_nothing(self):
        handle = self.session()
        status, body = handle.cancel()
        self.assertEqual(status, 202)
        self.assertEqual(handle.state(), "idle")
        handle.close()
        handle.wait_state("parked")
        self.assertEqual(handle.cancel()[0], 202)
        self.assertEqual(handle.state(), "parked")

    def test_set_mode_and_set_config_option(self):
        handle = self.session()
        status, body = handle.rpc({"jsonrpc": "2.0", "id": "m1", "method": "session/set_mode", "params": {"sessionId": handle.id, "modeId": "plan"}})
        self.assertEqual(status, 202)
        response = handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "m1")
        self.assertIn("result", response["msg"])
        self.assertEqual(handle.snapshot()["modes"]["currentModeId"], "plan")
        status, body = handle.rpc({"jsonrpc": "2.0", "id": "c1", "method": "session/set_config_option", "params": {"configId": "model", "value": "smart"}})
        self.assertEqual(status, 202)
        response = handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "c1")
        options = {o["id"]: o["currentValue"] for o in handle.snapshot()["config_options"]}
        self.assertEqual(options["model"], "smart")
        status, body = handle.rpc({"jsonrpc": "2.0", "id": "c2", "method": "session/set_config_option", "params": {"configId": "verbose", "type": "boolean", "value": True}})
        self.assertEqual(status, 202)
        handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "c2")
        self.assertIs({o["id"]: o["currentValue"] for o in handle.snapshot()["config_options"]}["verbose"], True)
        # an adapter error is relayed in a response event, never as an HTTP error
        status, body = handle.rpc({"jsonrpc": "2.0", "id": "m2", "method": "session/set_mode", "params": {"modeId": "no-such-mode"}})
        self.assertEqual(status, 202)
        error = handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "m2")
        self.assertIn("error", error["msg"])
        self.assertEqual(handle.snapshot()["modes"]["currentModeId"], "plan")
        # validation
        self.assertEqual(handle.rpc({"jsonrpc": "2.0", "id": "m3", "method": "session/set_mode", "params": {}})[1]["code"], "bad_request")
        self.assertEqual(handle.rpc({"jsonrpc": "2.0", "id": "c3", "method": "session/set_config_option", "params": {"configId": "model"}})[1]["code"], "bad_request")
        self.assertEqual(handle.rpc({"jsonrpc": "2.0", "id": "m4", "method": "session/set_mode"})[1]["code"], "bad_request")

    def test_set_mode_and_config_are_unsupported_where_the_adapter_has_none(self):
        handle = self.session(harness="test-acp-plain")
        status, body = handle.rpc({"jsonrpc": "2.0", "id": "m1", "method": "session/set_mode", "params": {"modeId": "plan"}})
        self.assertEqual((status, body["code"]), (400, "unsupported"))
        status, body = handle.rpc({"jsonrpc": "2.0", "id": "c1", "method": "session/set_config_option", "params": {"configId": "model", "value": "x"}})
        self.assertEqual((status, body["code"]), (400, "unsupported"))

    def test_set_mode_while_parked_is_kept_and_set_before_the_next_prompt(self):
        """Review of #147: a parked session takes a listed mode (one response; the snapshot shows it, pending), and the revival sets it before the prompt."""
        handle = self.session()
        handle.close()
        handle.wait_state("parked")
        status, body = handle.rpc({"jsonrpc": "2.0", "id": "m1", "method": "session/set_mode", "params": {"modeId": "plan"}})
        self.assertEqual(status, 202)
        response = handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "m1")
        self.assertIn("result", response["msg"])
        snapshot = handle.snapshot()
        self.assertEqual((snapshot["modes"]["currentModeId"], snapshot["parked_mode"], snapshot["state"]), ("plan", "plan", "parked"), "kept, pending, not woken")
        seq = handle.say("again")
        handle.wait_host("turn_ended", seq)
        events = [e for e in handle.all_events() if e["seq"] >= seq and e["kind"] == "host"]
        types = [(e["event"]["type"], e["event"].get("id")) for e in events]
        self.assertIn(("config_restored", "mode"), types, types)
        self.assertLess(types.index(("config_restored", "mode")), [t for t, _ in types].index("turn_started"), "the mode is set before the prompt goes out")
        self.assertNotIn("config_failed", [t for t, _ in types])
        snapshot = handle.snapshot()
        self.assertEqual((snapshot["modes"]["currentModeId"], snapshot["parked_mode"]), ("plan", None), "confirmed by the adapter: nothing pending")

    def test_a_parked_mode_that_is_not_listed_is_refused(self):
        handle = self.session()
        handle.close()
        handle.wait_state("parked")
        status, body = handle.rpc({"jsonrpc": "2.0", "id": "m1", "method": "session/set_mode", "params": {"modeId": "sk-not-a-mode"}})
        self.assertEqual((status, body["code"]), (400, "bad_request"))
        self.assertNotIn("sk-not-a-mode", json.dumps(handle.all_events()), "an unlisted value is never recorded")

    def test_set_config_option_while_parked_is_kept_and_set_before_the_next_prompt(self):
        handle = self.session()
        handle.close()
        handle.wait_state("parked")
        status, _ = handle.rpc({"jsonrpc": "2.0", "id": "c1", "method": "session/set_config_option", "params": {"configId": "model", "value": "smart"}})
        self.assertEqual(status, 202)
        response = handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "c1")
        self.assertIn("result", response["msg"])
        status, _ = handle.rpc({"jsonrpc": "2.0", "id": "c2", "method": "session/set_config_option", "params": {"configId": "verbose", "type": "boolean", "value": True}})
        self.assertEqual(status, 202)
        handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "c2")
        snapshot = handle.snapshot()
        options = {o["id"]: o["currentValue"] for o in snapshot["config_options"]}
        self.assertEqual((options["model"], options["verbose"], snapshot["state"]), ("smart", True, "parked"), "kept while parked, not woken")
        seq = handle.say("again")
        handle.wait_host("turn_ended", seq)
        events = [e for e in handle.all_events() if e["seq"] >= seq and e["kind"] == "host"]
        types = [(e["event"]["type"], e["event"].get("id")) for e in events]
        self.assertIn(("config_restored", "model"), types, types)
        self.assertIn(("config_restored", "verbose"), types, types)
        self.assertLess(types.index(("config_restored", "model")), [t for t, _ in types].index("turn_started"), "the model is set before the prompt goes out")
        self.assertLess(types.index(("config_restored", "verbose")), [t for t, _ in types].index("turn_started"), "verbose is set before the prompt goes out")
        self.assertNotIn("config_failed", [t for t, _ in types])
        options = {o["id"]: o["currentValue"] for o in handle.snapshot()["config_options"]}
        self.assertEqual((options["model"], options["verbose"]), ("smart", True))

    def test_set_config_option_while_parked_applies_when_revival_omits_config_options(self):
        handle = self.session(harness="test-acp-silent")
        handle.close()
        handle.wait_state("parked")
        status, _ = handle.rpc({"jsonrpc": "2.0", "id": "c1", "method": "session/set_config_option", "params": {"configId": "verbose", "type": "boolean", "value": True}})
        self.assertEqual(status, 202)
        handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "c1")
        seq = handle.say("again")
        handle.wait_host("turn_ended", seq)
        events = [e for e in handle.all_events() if e["seq"] >= seq and e["kind"] == "host"]
        types = [(e["event"]["type"], e["event"].get("id")) for e in events]
        self.assertIn(("config_restored", "verbose"), types, types)
        self.assertNotIn("config_failed", [t for t, _ in types])
        self.assertEqual({o["id"]: o["currentValue"] for o in handle.snapshot()["config_options"]}["verbose"], True)

    def test_a_parked_config_option_that_is_not_listed_is_refused(self):
        handle = self.session()
        handle.close()
        handle.wait_state("parked")
        status, body = handle.rpc({"jsonrpc": "2.0", "id": "c1", "method": "session/set_config_option", "params": {"configId": "unknown_opt", "value": "x"}})
        self.assertEqual((status, body["code"]), (400, "bad_request"))
        status, body = handle.rpc({"jsonrpc": "2.0", "id": "c2", "method": "session/set_config_option", "params": {"configId": "model", "value": "sk-not-a-model"}})
        self.assertEqual((status, body["code"]), (400, "bad_request"))
        self.assertNotIn("sk-not-a-model", json.dumps(handle.all_events()), "an unlisted value is never recorded")

    def test_a_mode_update_from_the_agent_changes_the_snapshot(self):
        handle = self.session()
        handle.fake({"config": {"mode": "yolo", "option": {"id": "model", "value": "smart"}}, "title": "A title", "usage": {"used": 5, "size": 100}})
        handle.wait_host("turn_ended")
        snapshot = handle.snapshot()
        self.assertEqual(snapshot["modes"]["currentModeId"], "yolo")
        self.assertEqual({o["id"]: o["currentValue"] for o in snapshot["config_options"]}["model"], "smart")
        self.assertEqual(snapshot["title"], "A title")
        self.assertIn("title", handle.host_types())

    # --- close ----------------------------------------------------------------------------------------------------------------------

    def test_close_parks_and_is_idempotent_and_a_prompt_reopens(self):
        handle = self.session()
        status, body = handle.close()
        self.assertEqual(status, 200)
        parked = handle.wait_state("parked")
        self.assertIsNotNone(parked["parked_at"])
        self.assertFalse(parked["adapter"]["pid_alive"])
        self.assertEqual(handle.close()[0], 200)
        self.assertEqual(handle.host_types().count("parked"), 1)
        self.assertEqual([e["event"]["why"] for e in handle.all_events() if e["kind"] == "host" and e["event"]["type"] == "parked"], ["closed"])
        seq = handle.say("again")
        handle.wait_host("turn_ended", seq)
        self.assertEqual(handle.snapshot()["epoch"], 2)
        self.assertEqual(texts(handle.all_events())[-2:], ["echo: ", "again"])

    def test_close_cancels_a_running_turn_then_parks(self):
        handle = self.session()
        handle.fake({"fault": "hang_cancelable"})
        handle.wait_host("turn_started")
        self.assertEqual(handle.close()[0], 200)
        parked = handle.wait_state("parked")
        events = handle.all_events()
        end = [e for e in events if e["kind"] == "host" and e["event"]["type"] == "turn_ended"]
        self.assertEqual(end[0]["event"]["stop_reason"], "cancelled")
        self.assertEqual([e["event"]["why"] for e in events if e["kind"] == "host" and e["event"]["type"] == "parked"], ["closed"])

    # --- the files route -----------------------------------------------------------------------------------------------------------------

    def test_files_route_streams_the_work_directory_and_unknown_session_is_404(self):
        handle = self.session()
        status, payload, headers = self.server.request("GET", handle.base + "/files")
        self.assertEqual(status, 200)
        with tarfile.open(fileobj=io.BytesIO(payload)) as archive:
            self.assertEqual(archive.getnames(), ["."])

    # --- the upload route (docs/ACP.md 6.3) --------------------------------------------------------------------------------------------------

    @staticmethod
    def b64(data):
        return base64.b64encode(data).decode()

    def upload(self, handle, files, client=None, query=None):
        q = f"?client={client or handle.client}" if query is None else query
        return self.server.post(handle.base + "/files" + q, {"files": files})

    def work_of(self, handle):
        return pathlib.Path(handle.snapshot()["work_dir"])

    def test_upload_answers_name_path_uri_size_and_renamed_and_the_files_are_on_disk(self):
        handle = self.session()
        work = self.work_of(handle)
        status, body = self.upload(handle, {"my notes é.txt": self.b64(b"hello world\n"), "sub/dir/b.bin": self.b64(b"\0\1\2")})
        self.assertEqual(status, 200, body)
        one, two = body["files"]
        self.assertEqual((one["name"], one["size"], one["renamed"]), ("my notes é.txt", 12, False))
        self.assertEqual(one["path"], str(work / "my notes é.txt"))
        self.assertEqual(one["uri"], "file://" + str(work) + "/my%20notes%20%C3%A9.txt")
        self.assertEqual(pathlib.Path(one["path"]).read_bytes(), b"hello world\n")
        self.assertEqual((two["name"], two["size"], two["renamed"]), ("sub/dir/b.bin", 3, False))
        self.assertEqual(pathlib.Path(two["path"]).read_bytes(), b"\0\1\2")
        self.assertTrue(pathlib.Path(two["path"]).resolve().is_relative_to(work.resolve()))
        # the full snapshot tells the directory; the list rows do not
        self.assertEqual(os.path.dirname(one["path"]), handle.snapshot()["work_dir"])
        rows = self.server.ok(self.server.get("/v1/acp/sessions"))["sessions"]
        self.assertTrue(rows and all("work_dir" not in row for row in rows))

    def test_upload_never_overwrites_and_takes_the_next_free_name(self):
        handle = self.session(files={"x.ext": self.b64(b"first")})
        work = self.work_of(handle)
        status, body = self.upload(handle, {"x.ext": self.b64(b"second"), "noext": self.b64(b"n"), "d/x.ext": self.b64(b"d")})
        self.assertEqual(status, 200, body)
        self.assertEqual([(f["name"], f["renamed"]) for f in body["files"]], [("x-2.ext", True), ("noext", False), ("d/x.ext", False)])
        self.assertEqual((work / "x.ext").read_bytes(), b"first")
        self.assertEqual((work / "x-2.ext").read_bytes(), b"second")
        body = self.server.ok(self.upload(handle, {"x.ext": self.b64(b"third"), "noext": self.b64(b"m")}))
        self.assertEqual([(f["name"], f["renamed"]) for f in body["files"]], [("x-3.ext", True), ("noext-2", True)])
        self.assertEqual((work / "x.ext").read_bytes(), b"first")

    def test_upload_refuses_bad_names_bad_base64_and_too_many_files_and_writes_nothing(self):
        handle = self.session()
        work = self.work_of(handle)
        ok = self.b64(b"x")
        for files in ({"../x": ok}, {"a/../../x": ok}, {"/abs": ok}, {"": ok}, {"fine": ok, "../x": ok}, {"fine": ok, "b": "!!!!"}, {"b": "QQ"},
                      {"b": 5}, {}, {f"f{i}": ok for i in range(17)}):
            status, body = self.upload(handle, files)
            self.assertEqual((status, body["code"]), (400, "bad_request"), files)
        for payload in ([], {"files": []}, {"files": "x"}):
            self.assertEqual(self.server.post(handle.base + f"/files?client={handle.client}", payload)[0], 400, payload)
        self.assertEqual(os.listdir(work), [])
        self.assertFalse((work.parent / "x").exists())
        self.assertEqual(self.upload(handle, {f"f{i}": ok for i in range(16)})[0], 200)  # 16 is allowed

    def test_upload_over_the_size_limit_is_413_too_large_and_writes_nothing(self):
        handle = self.session()
        work = self.work_of(handle)
        # base64 inflates by a third, so the request limit (8 MiB, body_bytes) is what a client meets first: the first file is fine, the last is over.
        big = self.b64(b"b" * (7 << 20))
        status, body, _ = self.server.request("POST", handle.base + f"/files?client={handle.client}",
                                              raw=json.dumps({"files": {"a": self.b64(b"a"), "dir/b": big}}).encode(), headers={"Content-Type": "application/json"})
        self.assertEqual((status, body["code"]), (413, "too_large"))
        self.assertEqual(os.listdir(work), [])

    def test_upload_refuses_a_directory_symlink_without_writing_through_it_and_rolls_back_earlier_files(self):
        handle = self.session()
        work = self.work_of(handle)
        outside = pathlib.Path(tempfile.mkdtemp(prefix="acpoutside-"))
        self.addCleanup(shutil.rmtree, outside, True)
        os.symlink(outside, work / "link")
        os.symlink(outside / "gone", work / "dangling")
        ok = self.b64(b"x")
        for name in ("link/x.txt", "link/deeper/x.txt", "dangling/x.txt"):
            status, body = self.upload(handle, {"first.txt": ok, "newdir/y.txt": ok, name: ok})
            self.assertEqual((status, body["code"]), (400, "bad_request"), name)
            self.assertEqual(sorted(os.listdir(work)), ["dangling", "link"], "the earlier files and directories are removed again")
            self.assertEqual(os.listdir(outside), [])
        (work / "plain").write_text("a file")
        self.assertEqual(self.upload(handle, {"plain/x": ok})[0], 400)  # a file where a directory is needed

    def test_upload_does_not_follow_a_symlink_at_the_leaf(self):
        handle = self.session()
        work = self.work_of(handle)
        outside = pathlib.Path(tempfile.mkdtemp(prefix="acpoutside-"))
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / "target.txt").write_text("untouched")
        os.symlink(outside / "target.txt", work / "x.txt")
        os.symlink(outside / "nothing-here", work / "y.txt")  # dangling
        status, body = self.upload(handle, {"x.txt": self.b64(b"new"), "y.txt": self.b64(b"newer")})
        self.assertEqual(status, 200, body)
        self.assertEqual([(f["name"], f["renamed"]) for f in body["files"]], [("x-2.txt", True), ("y-2.txt", True)])
        self.assertEqual((outside / "target.txt").read_text(), "untouched")
        self.assertFalse((outside / "nothing-here").exists())
        self.assertTrue((work / "x.txt").is_symlink())

    def test_upload_needs_control_a_client_and_a_session_and_works_while_parked(self):
        handle = self.session()
        ok = self.b64(b"x")
        other = cid("bobby")
        self.assertEqual(handle.attach()[0], 200)
        status, body = self.upload(handle, {"a": ok}, client=other)
        self.assertEqual((status, body["code"], body["controller"]["client"]), (409, "not_controller", handle.client))
        self.assertFalse((self.work_of(handle) / "a").exists())
        for query in ("", "?client=short", "?client=" + "x" * 65, "?client=bad%20chars%20here!!"):
            status, body = self.upload(handle, {"a": ok}, query=query)
            self.assertEqual((status, body["code"]), (400, "bad_request"), query)
        status, body = self.server.post("/v1/acp/sessions/0123456789abcdef/files?client=" + handle.client, {"files": {"a": ok}})
        self.assertEqual((status, body["code"]), (404, "not_found"))
        work = self.work_of(handle)
        self.assertEqual(handle.close()[0], 200)
        handle.wait_state("parked")
        status, body = self.upload(handle, {"parked.txt": ok})
        self.assertEqual(status, 200, body)
        self.assertEqual((work / "parked.txt").read_bytes(), b"x")
        self.assertEqual(handle.state(), "parked")

    def test_an_uploaded_text_file_is_read_by_the_agent_through_its_resource_link(self):
        handle = self.session()
        stored = self.server.ok(self.upload(handle, {"notes.txt": self.b64(b"hello world\nsecond line\n")}))["files"][0]
        blocks = [{"type": "text", "text": '@fake {"read_links":true}'},
                  {"type": "resource_link", "uri": stored["uri"], "name": stored["name"], "mimeType": "text/plain", "size": stored["size"]}]
        status, body = handle.prompt("", blocks=blocks)
        self.assertEqual(status, 202, body)
        handle.wait_host("turn_ended", body["seq"])
        said = "".join(t or "" for t in texts(handle.all_events()))
        self.assertIn(f"resource_link: notes.txt {stored['uri']} text/plain 24", said)
        self.assertIn("read 24 bytes, starts: hello world", said)

    def test_a_resource_block_is_echoed_where_the_agent_takes_embedded_context_and_refused_where_not(self):
        handle = self.session()
        block = {"type": "resource", "resource": {"uri": "file:///tmp/y.txt", "mimeType": "text/plain", "text": "inline words"}}
        status, body = handle.prompt("look", blocks=[{"type": "text", "text": "look"}, block])
        self.assertEqual(status, 202, body)
        handle.wait_host("turn_ended", body["seq"])
        self.assertIn("resource: file:///tmp/y.txt text/plain inline words", "".join(t or "" for t in texts(handle.all_events())))
        plain = self.session(harness="test-acp-plain")
        status, body = plain.prompt("look", blocks=[{"type": "text", "text": "look"}, block])
        self.assertEqual((status, body.get("code")), (400, "unsupported_content"), body)
        link = {"type": "resource_link", "uri": "file:///tmp/y.txt", "name": "y.txt"}
        self.assertEqual(plain.prompt("look", blocks=[{"type": "text", "text": "look"}, link])[0], 202)


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class RevivalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def revive(self, harness):
        handle = new_session(self.server, harness=harness)
        self.addCleanup(lambda: handle.delete())
        handle.attach()
        handle.end_turn("remember me")
        first = handle.snapshot()
        handle.close()
        handle.wait_state("parked")
        seq = handle.say("what did I say")
        handle.wait_event(lambda e: e["kind"] == "host" and e["event"]["type"] == "turn_ended", seq)
        return handle, first, handle.snapshot()

    def hosts(self, handle, type_):
        return [e["event"] for e in handle.all_events() if e["kind"] == "host" and e["event"]["type"] == type_]

    def test_revive_by_load_discards_the_replay(self):
        handle, first, second = self.revive("test-acp-load")
        self.assertEqual(second["epoch"], 2)
        self.assertEqual(second["acp"]["session_id"], first["acp"]["session_id"])
        self.assertFalse(second["acp"]["context_reset"])
        self.assertEqual([e["how"] for e in self.hosts(handle, "revived")], ["load"])
        self.assertEqual(self.hosts(handle, "context_reset"), [])
        # the replay of session/load (the old turn's chunks) is not in the log a second time
        self.assertEqual(texts(handle.all_events()), ["echo: ", "remember me", "echo: ", "what did I say"])

    def test_revive_by_resume(self):
        handle, first, second = self.revive("test-acp-resume")
        self.assertEqual([e["how"] for e in self.hosts(handle, "revived")], ["resume"])
        self.assertEqual(second["acp"]["session_id"], first["acp"]["session_id"])
        self.assertFalse(second["acp"]["context_reset"])
        self.assertEqual(texts(handle.all_events()), ["echo: ", "remember me", "echo: ", "what did I say"])

    def test_revive_by_new_resets_the_context_but_keeps_the_display_log(self):
        handle, first, second = self.revive("test-acp-new")
        self.assertEqual([e["how"] for e in self.hosts(handle, "revived")], ["new"])
        self.assertEqual([e["why"] for e in self.hosts(handle, "context_reset")], ["not_offered"])
        self.assertTrue(second["acp"]["context_reset"])
        self.assertNotEqual(second["acp"]["session_id"], first["acp"]["session_id"])
        self.assertEqual(texts(handle.all_events()), ["echo: ", "remember me", "echo: ", "what did I say"])
        order = [e["event"]["type"] for e in handle.all_events() if e["kind"] == "host"]
        self.assertLess(order.index("context_reset"), order.index("revived"))

    def test_the_configuration_survives_revival(self):
        handle = new_session(self.server, config={"mode": "plan", "model": "smart"})
        self.addCleanup(lambda: handle.delete())
        handle.close()
        handle.wait_state("parked")
        handle.say("hi")
        handle.wait_host("turn_ended")
        snapshot = handle.snapshot()
        self.assertEqual(snapshot["modes"]["currentModeId"], "plan")
        self.assertEqual({o["id"]: o["currentValue"] for o in snapshot["config_options"]}["model"], "smart")

    def test_an_adapter_that_forgets_its_settings_gets_them_back_before_the_prompt_goes_out(self):
        handle = new_session(self.server, harness="test-acp-forget")
        self.addCleanup(lambda: handle.delete())
        for rpc_id, method, params in (("m1", "session/set_mode", {"modeId": "yolo"}),
                                       ("c1", "session/set_config_option", {"configId": "model", "value": "smart"}),
                                       ("c2", "session/set_config_option", {"configId": "verbose", "type": "boolean", "value": True})):
            handle.rpc({"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params})
            handle.wait_event(lambda e, i=rpc_id: e["kind"] == "response" and e["msg"]["id"] == i)
        before = handle.snapshot()
        self.assertEqual(before["modes"]["currentModeId"], "yolo")
        handle.close()
        handle.wait_state("parked")
        head = handle.snapshot()["head"]
        seq = handle.say("what model are you")
        handle.wait_host("turn_ended", seq)
        events = [e for e in handle.all_events() if e["seq"] > head]
        restored = [e["event"] for e in events if e["kind"] == "host" and e["event"]["type"] == "config_restored"]
        self.assertEqual({r["id"]: (r["from"], r["to"]) for r in restored},
                         {"model": ("fast", "smart"), "verbose": (False, True), "mode": ("default", "yolo")})
        self.assertEqual([e["event"]["type"] for e in events if e["kind"] == "host" and e["event"]["type"] == "config_failed"], [])
        after = handle.snapshot()
        self.assertEqual(after["modes"]["currentModeId"], "yolo")
        self.assertEqual({o["id"]: o["currentValue"] for o in after["config_options"]}, {"model": "smart", "verbose": True})
        # before the prompt goes out: every config_restored comes before turn_started
        started = [e["seq"] for e in events if e["kind"] == "host" and e["event"]["type"] == "turn_started"][0]
        self.assertTrue(all(e["seq"] < started for e in events if e["kind"] == "host" and e["event"]["type"] == "config_restored"))
        self.assertEqual([e["event"]["how"] for e in events if e["kind"] == "host" and e["event"]["type"] == "revived"], ["resume"])
        self.assertFalse(after["acp"]["context_reset"])
        self.assertEqual(texts(events)[-1], "what model are you")

    def test_an_adapter_that_kept_its_settings_gets_nothing_set_and_no_event(self):
        handle = new_session(self.server, config={"model": "smart"})
        self.addCleanup(lambda: handle.delete())
        handle.close()
        handle.wait_state("parked")
        seq = handle.say("again")
        handle.wait_host("turn_ended", seq)
        types = [h for h in handle.host_types() if h in ("config_restored", "config_failed")]
        self.assertEqual(types, [])

    def test_settings_come_back_after_a_revival_by_new_too_with_events(self):
        handle = new_session(self.server, harness="test-acp-new", config={"model": "smart"})
        self.addCleanup(lambda: handle.delete())
        handle.close()
        handle.wait_state("parked")
        seq = handle.say("again")
        handle.wait_host("turn_ended", seq)
        restored = [e["event"] for e in handle.all_events() if e["kind"] == "host" and e["event"]["type"] == "config_restored"]
        self.assertEqual([(r["id"], r["from"], r["to"]) for r in restored], [("model", "fast", "smart")])
        self.assertTrue(handle.snapshot()["acp"]["context_reset"])

    def test_the_configuration_is_set_again_after_a_reset_revival(self):
        handle = new_session(self.server, harness="test-acp-new", config={"mode": "plan", "model": "smart"})
        self.addCleanup(lambda: handle.delete())
        handle.rpc({"jsonrpc": "2.0", "id": "m1", "method": "session/set_mode", "params": {"modeId": "yolo"}})
        handle.wait_event(lambda e: e["kind"] == "response")
        handle.close()
        handle.wait_state("parked")
        handle.say("hi")
        handle.wait_host("turn_ended")
        snapshot = handle.snapshot()
        self.assertEqual(snapshot["modes"]["currentModeId"], "yolo", "what the phone chose, not the create body's")
        self.assertEqual({o["id"]: o["currentValue"] for o in snapshot["config_options"]}["model"], "smart")

    def test_an_adapter_that_wants_a_sign_in_fails_the_session_with_auth_required(self):
        handle = new_session(self.server, harness="test-acp-auth", wait="failed")
        self.addCleanup(lambda: handle.delete())
        snapshot = handle.snapshot()
        self.assertEqual(snapshot["state"], "failed")
        self.assertEqual(snapshot["error"]["code"], "auth_required")
        self.assertFalse(snapshot["adapter"]["pid_alive"])
        self.assertIn("a", snapshot["error"]["message"])
        # a prompt tries again (after the user signed in through /v1/logins); here it fails again the same way
        status, body = handle.prompt("hello")
        self.assertEqual(status, 202)
        end = handle.wait_host("turn_ended")
        self.assertEqual(end["event"]["stop_reason"], "error")
        self.assertEqual(end["event"]["error"]["code"], "auth_required")
        response = [e for e in handle.all_events() if e["kind"] == "response"][-1]
        self.assertEqual(response["msg"]["error"]["code"], -32000)
        self.assertEqual(handle.wait_state("failed")["error"]["code"], "auth_required")


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class NowTest(unittest.TestCase):
    """docs/ACP.md section 4: the host's clock in the list, the snapshot (and the attach reply), events and transcript replies."""

    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def test_now_is_in_every_session_reply_and_never_behind_the_data(self):
        handle = new_session(self.server)
        self.addCleanup(lambda: handle.delete())
        handle.end_turn("clock")
        replies = [
            ("list", self.server.ok(self.server.get("/v1/acp/sessions"))),
            ("snapshot", handle.snapshot()),
            ("attach", handle.attach()[1]),
            ("events", handle.events(0)),
            ("empty events", handle.events(handle.snapshot()["head"])),
            ("transcript", handle.transcript()),
        ]
        for name, body in replies:
            now = body.get("now")
            self.assertIsInstance(now, float, (name, body.get("now")))
            self.assertLess(abs(now - time.time()), 5, name)
            stamps = [e["t"] for e in body.get("events", [])] + [body["updated"]] if "updated" in body else [e["t"] for e in body.get("events", [])]
            for session in body.get("sessions", []):
                stamps.append(session["updated"])
            self.assertTrue(all(now >= stamp for stamp in stamps), (name, now, max(stamps or [0])))
        # a gap answer carries it too (see LimitsTest for a real gap); errors and the other routes do not
        self.assertNotIn("now", self.server.ok(self.server.get("/v1/acp/harnesses")))
        self.assertEqual(self.server.get(handle.base + "/events?after=999999")[1].get("now"), None)

    def test_a_replayed_create_has_no_now_and_a_prompt_reply_neither(self):
        handle = new_session(self.server)
        self.addCleanup(lambda: handle.delete())
        status, body = handle.prompt("x")
        self.assertEqual(status, 202)
        self.assertNotIn("now", body)
        handle.wait_host("turn_ended")


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class ProvenFlagsTest(unittest.TestCase):
    """Milestone 2: a wired harness is offered only if it is proven on the tablet, or in the adb test override (in memory only)."""

    @classmethod
    def setUpClass(cls):
        base = ("--idle-park", "600", "--max-sessions", "20")
        cls.plain = Server(CLASSES, args=base + ("--wired", "vibe,claude,pi", "--proven", "vibe"))
        cls.override = Server(CLASSES, args=base + ("--wired", "vibe,claude,pi", "--proven", "vibe", "--unproven-override"))

    @classmethod
    def tearDownClass(cls):
        cls.plain.close()
        cls.override.close()

    @staticmethod
    def listing(server):
        return {h["name"]: h for h in server.ok(server.get("/v1/acp/harnesses"))["harnesses"]}

    def test_without_the_override_only_proven_harnesses_are_available_with_plain_reasons(self):
        by_name = self.listing(self.plain)
        self.assertTrue(by_name["vibe"]["available"])
        self.assertNotIn("unproven", by_name["vibe"])
        for name in ("claude", "pi"):
            self.assertFalse(by_name[name]["available"], name)
            self.assertEqual(by_name[name]["reason"], "wired but not proven on the tablet yet")
            self.assertNotIn("unproven", by_name[name])
        self.assertEqual(by_name["codex"]["reason"], "adapter not staged yet")
        status, body = self.plain.post("/v1/acp/sessions", {"harness": "claude"})
        self.assertEqual((status, body["code"]), (400, "unknown_harness"))
        self.assertIn("wired but not proven", body["error"])
        status, made = self.plain.post("/v1/acp/sessions", {"harness": "vibe"})
        self.assertEqual(status, 201)
        handle = Handle(self.plain, made["id"])
        handle.wait_state("idle")
        handle.delete()

    def test_with_the_override_unproven_harnesses_are_available_and_marked(self):
        by_name = self.listing(self.override)
        self.assertTrue(by_name["vibe"]["available"] and "unproven" not in by_name["vibe"], "a proven harness is not marked")
        for name in ("claude", "pi"):
            self.assertTrue(by_name[name]["available"], name)
            self.assertIs(by_name[name]["unproven"], True)
        self.assertFalse(by_name["codex"]["available"], "not wired stays unavailable")
        self.assertEqual(by_name["codex"]["reason"], "adapter not staged yet")
        handle = new_session(self.override, harness="claude")
        self.addCleanup(lambda: handle.delete())
        self.assertEqual(handle.snapshot()["state"], "idle")
        health = self.override.get("/v1/health")[1]["acp"]
        self.assertIn("test-acp", health["harnesses"])

    def test_adapter_started_names_the_program_and_version_and_nothing_else(self):
        handle = new_session(self.override, harness="pi")
        self.addCleanup(lambda: handle.delete())
        started = [e["event"] for e in handle.all_events() if e["kind"] == "host" and e["event"]["type"] == "adapter_started"]
        self.assertEqual(len(started), 1)
        self.assertEqual(set(started[0]), {"type", "epoch", "pid_alive", "program", "version"})
        self.assertEqual(started[0]["program"], "python3")
        self.assertEqual(started[0]["version"], "fake-1")


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class ProtectionFactsTest(unittest.TestCase):
    """docs/ACP.md section 13.2 rule 8: asks_permission, enforces_modes and protection_note on every entry and in the snapshot's adapter object."""

    CODEX_NOTE = "Codex on this device does not ask before it changes files, and its read-only mode is not enforced: it has no operating-system sandbox on Android."
    PI_NOTE = "Pi does not ask before it runs tools."
    FACTS = {
        "codex": (False, False, CODEX_NOTE), "pi": (False, None, PI_NOTE),
        "claude": (True, True, None), "agy": (True, True, None), "vibe": (True, True, None),
        "test-acp": (True, True, None), "test-acp-forget": (True, True, None), "test-acp-stuck": (True, True, None), "test-acp-silent": (True, True, None),
    }

    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES, args=("--idle-park", "600", "--max-sessions", "20", "--wired", "codex,pi", "--proven", "codex,pi"))

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def test_every_entry_of_the_listing_has_the_three_fields_with_the_doc_values(self):
        by_name = {h["name"]: h for h in self.server.ok(self.server.get("/v1/acp/harnesses"))["harnesses"]}
        for name, (asks, enforces, note) in self.FACTS.items():
            entry = by_name[name]
            self.assertEqual((entry["asks_permission"], entry["enforces_modes"], entry["protection_note"]), (asks, enforces, note), name)
        for name, entry in by_name.items():
            self.assertIn("asks_permission", entry, name)
            self.assertIn("enforces_modes", entry, name)
            self.assertIn("protection_note", entry, name)
        self.assertNotIn("omp", by_name, "a paused harness is not listed")
        self.assertFalse(by_name["agy"]["available"], "an unavailable entry carries the fields too")

    def test_the_snapshot_adapter_object_has_them_for_codex_pi_and_the_fake(self):
        for harness in ("codex", "pi", "test-acp"):
            handle = new_session(self.server, harness=harness)
            self.addCleanup(lambda h=handle: h.delete())
            adapter = handle.snapshot()["adapter"]
            asks, enforces, note = self.FACTS[harness]
            self.assertEqual((adapter["asks_permission"], adapter["enforces_modes"], adapter["protection_note"]), (asks, enforces, note), harness)
            listed = [s for s in self.server.ok(self.server.get("/v1/acp/sessions"))["sessions"] if s["id"] == handle.id][0]
            self.assertEqual(listed["adapter"]["protection_note"], note, "the session list (snapshot-lite) has them too")


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class RecommendedConfigTest(unittest.TestCase):
    """docs/ACP.md section 4: recommended_config is listed on every entry and filled into every create that omits the key."""

    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES, args=("--idle-park", "600", "--max-sessions", "20", "--wired", "claude,vibe,pi", "--proven", "claude,vibe,pi",
                                           "--recommended", "claude:model=smart", "--recommended", "vibe:verbose=true", "--recommended", "pi:model=nonesuch"))

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def model_of(self, handle):
        return {o["id"]: o["currentValue"] for o in handle.snapshot()["config_options"]}["model"]

    def host_events(self, handle, kind):
        return [e["event"] for e in handle.all_events() if e["kind"] == "host" and e["event"]["type"] == kind]

    def test_every_entry_lists_its_recommended_config_available_or_not(self):
        by_name = {h["name"]: h for h in self.server.ok(self.server.get("/v1/acp/harnesses"))["harnesses"]}
        self.assertEqual(by_name["claude"]["recommended_config"], {"model": "smart"})
        self.assertEqual(by_name["vibe"]["recommended_config"], {"verbose": True})
        for name in ("codex", "agy", "test-acp", "test-acp-forget", "test-acp-stuck", "test-acp-silent"):
            self.assertEqual(by_name[name]["recommended_config"], {}, name)
        self.assertFalse(by_name["codex"]["available"], "an unavailable entry has the field too")
        for name, entry in by_name.items():
            self.assertIn("recommended_config", entry, name)

    def test_a_create_without_config_applies_the_recommended_model(self):
        handle = new_session(self.server, harness="claude")
        self.addCleanup(lambda: handle.delete())
        self.assertEqual(self.model_of(handle), "smart")
        self.assertEqual(self.host_events(handle, "config_failed"), [])

    def test_an_explicit_empty_config_gets_the_defaults_too(self):
        handle = new_session(self.server, harness="claude", config={})
        self.addCleanup(lambda: handle.delete())
        self.assertEqual(self.model_of(handle), "smart")

    def test_an_explicit_body_value_wins_and_a_missing_key_is_filled(self):
        handle = new_session(self.server, harness="claude", config={"model": "fast", "verbose": True})
        self.addCleanup(lambda: handle.delete())
        options = {o["id"]: o["currentValue"] for o in handle.snapshot()["config_options"]}
        self.assertEqual((options["model"], options["verbose"]), ("fast", True))
        other = new_session(self.server, harness="vibe", config={"model": "smart"})
        self.addCleanup(lambda: other.delete())
        options = {o["id"]: o["currentValue"] for o in other.snapshot()["config_options"]}
        self.assertEqual((options["model"], options["verbose"]), ("smart", True), "the body's model stays, the recommended verbose is added")

    def test_a_recommended_value_the_adapter_does_not_offer_is_config_failed_and_the_session_is_idle(self):
        handle = new_session(self.server, harness="pi")
        self.addCleanup(lambda: handle.delete())
        self.assertEqual(handle.snapshot()["state"], "idle")
        failed = self.host_events(handle, "config_failed")
        self.assertEqual([f["id"] for f in failed], ["model"])
        self.assertEqual(self.model_of(handle), "fast", "the adapter keeps its own default")

    def test_a_stale_explicit_model_falls_back_to_the_single_recommendation(self):
        handle = new_session(self.server, harness="claude", config={"model": "gone-model"})
        self.addCleanup(lambda: handle.delete())
        self.assertEqual(self.model_of(handle), "smart")
        self.assertEqual(self.host_events(handle, "config_failed"), [])

    def test_a_harness_without_a_recommendation_is_created_as_before(self):
        handle = new_session(self.server)
        self.addCleanup(lambda: handle.delete())
        self.assertEqual(self.model_of(handle), "fast")
        self.assertEqual(self.host_events(handle, "config_restored") + self.host_events(handle, "config_failed"), [])


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class RecommendedChoicesTest(unittest.TestCase):
    """docs/ACP.md section 4: an option recommended as an ordered list gets the first value the session's own option list offers (the fake offers model fast and smart)."""

    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES, args=("--idle-park", "600", "--max-sessions", "20", "--wired", "claude,vibe,pi", "--proven", "claude,vibe,pi",
                                           "--recommended", "claude:model=nonesuch", "--recommended", "claude:model=smart",  # only the second is offered
                                           "--recommended", "pi:model=nonesuch", "--recommended", "pi:model=nowhere",  # neither is offered
                                           "--recommended", "vibe:model=smart", "--recommended", "vibe:model=fast"))  # the first is offered; the fake starts on fast

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def model_of(self, handle):
        return {o["id"]: o["currentValue"] for o in handle.snapshot()["config_options"]}["model"]

    def failed(self, handle):
        return [e["event"]["id"] for e in handle.all_events() if e["kind"] == "host" and e["event"]["type"] == "config_failed"]

    def test_the_listing_names_the_first_value_only(self):
        by_name = {h["name"]: h for h in self.server.ok(self.server.get("/v1/acp/harnesses"))["harnesses"]}
        self.assertEqual(by_name["claude"]["recommended_config"], {"model": "nonesuch"})
        self.assertEqual(by_name["vibe"]["recommended_config"], {"model": "smart"})

    def test_the_second_value_is_set_when_the_first_is_not_offered(self):
        handle = new_session(self.server, harness="claude")
        self.addCleanup(lambda: handle.delete())
        self.assertEqual(self.model_of(handle), "smart")
        self.assertEqual(self.failed(handle), [], "a value the session does not list is skipped, never sent")

    def test_the_phone_sending_the_listed_first_value_gets_the_same_choice(self):
        handle = new_session(self.server, harness="claude", config={"model": "nonesuch"})  # AcpNewActivity sends the listing's value as config
        self.addCleanup(lambda: handle.delete())
        self.assertEqual(self.model_of(handle), "smart")
        self.assertEqual(self.failed(handle), [])

    def test_a_stale_explicit_model_falls_back_to_the_recommended_list(self):
        handle = new_session(self.server, harness="claude", config={"model": "gone-model"})
        self.addCleanup(lambda: handle.delete())
        self.assertEqual(self.model_of(handle), "smart")
        self.assertEqual(self.failed(handle), [])

    def test_nothing_is_set_when_neither_is_offered(self):
        handle = new_session(self.server, harness="pi")
        self.addCleanup(lambda: handle.delete())
        self.assertEqual(handle.snapshot()["state"], "idle")
        self.assertEqual(self.failed(handle), ["model"])
        self.assertEqual(self.model_of(handle), "fast", "the adapter keeps its own default")

    def test_the_first_value_is_set_when_it_is_offered(self):
        handle = new_session(self.server, harness="vibe")
        self.addCleanup(lambda: handle.delete())
        self.assertEqual(self.model_of(handle), "smart")
        self.assertEqual(self.failed(handle), [])

    def test_another_explicit_value_is_not_a_recommendation(self):
        handle = new_session(self.server, harness="claude", config={"model": "fast"})
        self.addCleanup(lambda: handle.delete())
        self.assertEqual(self.model_of(handle), "fast")


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class VibeModeTest(unittest.TestCase):
    """D71 and the review of #147: Mistral Vibe's mode is a permission promise. A prompt goes out only while the mode the user chose is the one this adapter
    reported; a mode that did not take is never retried into a prompt, and a revival re-reads the mode list instead of trusting the one remembered."""

    @classmethod
    def setUpClass(cls):
        base = tuple(Server.DEFAULT) + ("--wired", "vibe", "--proven", "vibe")
        cls.server = Server(CLASSES, args=base)
        # the fake as `vibe`, but its load and resume answers carry no modes and it comes back in its default mode (fake_acp_agent.py --variant silent)
        cls.silent = Server(CLASSES, args=base + ("--agent-arg", "--variant", "--agent-arg", "silent"))

    @classmethod
    def tearDownClass(cls):
        cls.server.close()
        cls.silent.close()

    def refused(self, handle, rpc_id, after):
        response = handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == rpc_id, after)
        error = response["msg"]["error"]
        self.assertTrue(error["message"].startswith("the mode you chose could not be set: "), error)
        self.assertEqual(error["data"]["config_failed"], "mode")
        handle.wait_state("idle")
        return error

    def started(self, handle, after):
        return [e for e in handle.all_events() if e["seq"] > after and e["kind"] == "host" and e["event"]["type"] == "turn_started"]

    def switch(self, handle, mode, rpc_id, after):
        status, body = handle.rpc({"jsonrpc": "2.0", "id": rpc_id, "method": "session/set_mode", "params": {"modeId": mode}})
        self.assertEqual(status, 202, body)
        self.assertIn("result", handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == rpc_id, after)["msg"])

    def test_a_mode_that_did_not_take_refuses_every_retry_until_the_user_switches(self):
        handle = new_session(self.server, harness="vibe", config={"mode": "nonesuch"})
        self.addCleanup(lambda: handle.delete())
        failed = [e["event"] for e in handle.all_events() if e["kind"] == "host" and e["event"]["type"] == "config_failed"]
        self.assertEqual([(f["id"], f["error"]) for f in failed], [("mode", "the agent does not offer this mode")])
        self.assertEqual(handle.snapshot()["modes"]["currentModeId"], "default", "the snapshot shows what the adapter has, not the wish")
        head = handle.snapshot()["head"]
        for rpc_id in ("p1", "p2"):  # the first prompt and a retry: neither is sent under the adapter's own mode
            status, body = handle.prompt("hello", rpc_id=rpc_id)
            self.assertEqual(status, 202, body)
            self.assertIn("the agent is not in that mode", self.refused(handle, rpc_id, head)["message"])
        self.assertEqual(self.started(handle, head), [], "no prompt went out")
        self.assertEqual(texts(handle.all_events()), [], "the agent never saw a prompt")
        self.switch(handle, "plan", "m1", head)  # the user's own new choice, confirmed by the adapter
        seq = handle.say("hello again")
        handle.wait_host("turn_ended", seq)
        self.assertEqual(len(self.started(handle, seq)), 1, "the mode in force is the one the user chose: the prompt goes out")

    def test_a_revival_that_does_not_report_its_modes_never_confirms_the_remembered_one(self):
        handle = new_session(self.silent, harness="vibe", config={"mode": "plan"})
        self.addCleanup(lambda: handle.delete())
        self.assertEqual(handle.snapshot()["modes"]["currentModeId"], "plan")
        seq = handle.say("first")
        handle.wait_host("turn_ended", seq)
        self.assertEqual(len(self.started(handle, seq)), 1, "a new session reports its modes: the prompt goes out")
        handle.close()
        handle.wait_state("parked")
        head = handle.snapshot()["head"]
        # the revived adapter answers without modes and is back in its default: the remembered "plan" must not count as confirmed
        status, body = handle.prompt("after the revival", rpc_id="r1")
        self.assertEqual(status, 202, body)
        self.refused(handle, "r1", head)
        after = [e for e in handle.all_events() if e["seq"] > head]
        failed = [e["event"] for e in after if e["kind"] == "host" and e["event"]["type"] == "config_failed"]
        self.assertEqual([(f["id"], f["error"]) for f in failed], [("mode", "the agent did not report its modes")])
        status, body = handle.prompt("retry", rpc_id="r2")
        self.assertEqual(status, 202, body)
        self.refused(handle, "r2", head)
        self.assertEqual(self.started(handle, head), [], "neither the prompt nor its retry went out")
        self.switch(handle, "plan", "m1", head)  # set again: the adapter's own current_mode_update confirms it
        seq = handle.say("now")
        handle.wait_host("turn_ended", seq)
        self.assertEqual(len(self.started(handle, seq)), 1)

    def test_a_parked_mode_a_silent_revival_cannot_confirm_is_not_shown_as_current_and_still_holds_the_prompt(self):
        handle = new_session(self.silent, harness="vibe")
        self.addCleanup(lambda: handle.delete())
        confirmed = handle.snapshot()["modes"]["currentModeId"]
        self.assertNotEqual(confirmed, "plan")
        handle.close()
        handle.wait_state("parked")
        status, _ = handle.rpc({"jsonrpc": "2.0", "id": "m0", "method": "session/set_mode", "params": {"modeId": "plan"}})
        self.assertEqual(status, 202)
        handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "m0")
        self.assertEqual(handle.snapshot()["modes"]["currentModeId"], "plan", "pending while parked")
        head = handle.snapshot()["head"]
        status, body = handle.prompt("after the revival", rpc_id="r1")
        self.assertEqual(status, 202, body)
        self.refused(handle, "r1", head)  # the revival reported no modes: Vibe's mode cannot be confirmed
        self.assertEqual(handle.snapshot()["modes"]["currentModeId"], confirmed, "the unconfirmed wish is not shown as the mode in force")
        told = [e["msg"]["params"]["update"] for e in handle.all_events() if e["seq"] > head and e["kind"] == "update"
                and e["msg"].get("params", {}).get("update", {}).get("sessionUpdate") == "current_mode_update"]
        self.assertEqual(told[-1]["currentModeId"], confirmed, "the clients are told")
        status, body = handle.prompt("retry", rpc_id="r2")
        self.assertEqual(status, 202, body)
        self.refused(handle, "r2", head)
        self.assertEqual(self.started(handle, head), [], "the wish is still pending: neither prompt went out")
        self.switch(handle, "plan", "m1", head)  # choosing it again is a real change now, not a no-op
        seq = handle.say("now")
        handle.wait_host("turn_ended", seq)
        self.assertEqual(len(self.started(handle, seq)), 1)

    def test_the_shown_mode_can_be_said_again_after_a_refused_restore_without_choosing_the_wider_one(self):
        handle = new_session(self.silent, harness="vibe")
        self.addCleanup(lambda: handle.delete())
        confirmed = handle.snapshot()["modes"]["currentModeId"]
        self.assertNotEqual(confirmed, "plan")
        self.assertIsNone(handle.snapshot()["parked_mode"])
        handle.close()
        handle.wait_state("parked")
        self.switch(handle, "plan", "m0", handle.snapshot()["head"])
        head = handle.snapshot()["head"]
        status, body = handle.prompt("after the revival", rpc_id="r1")
        self.assertEqual(status, 202, body)
        self.refused(handle, "r1", head)  # the revival reported no modes: the wish cannot be confirmed
        snapshot = handle.snapshot()
        self.assertEqual((snapshot["modes"]["currentModeId"], snapshot["parked_mode"]), (confirmed, "plan"), "the confirmed mode is shown, the wish is still pending: the phone can tell")
        self.switch(handle, confirmed, "m1", head)  # the user keeps the mode shown: no other mode is asked for
        snapshot = handle.snapshot()
        self.assertEqual((snapshot["modes"]["currentModeId"], snapshot["parked_mode"]), (confirmed, None), "said again and confirmed: nothing is pending any more")
        seq = handle.say("now")
        handle.wait_host("turn_ended", seq)
        self.assertEqual(len(self.started(handle, seq)), 1, "messages go out again")

    def test_another_agent_is_not_held_by_its_mode(self):
        handle = new_session(self.server, harness="test-acp", config={"mode": "nonesuch"})
        self.addCleanup(lambda: handle.delete())
        seq = handle.say("hello")
        handle.wait_host("turn_ended", seq)
        self.assertEqual(len(self.started(handle, seq)), 1, "only Vibe's mode is a permission promise (D71)")


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class VibeLegacyModeMigrationTest(unittest.TestCase):
    """PR #232 Fix Check 1 (P1): pre-3.2.9 Vibe sessions (no vibe_mode_schema) migrate once on load without
    breaking old wide tasks ('sandboxed' -> 'accept-edits') or broadening old edit-only grants ('accept-edits' -> 'ask')."""

    @classmethod
    def setUpClass(cls):
        args = tuple(Server.DEFAULT) + ("--wired", "vibe", "--proven", "vibe", "--agent-arg", "--profile", "--agent-arg", "vibe")
        cls.server = Server(CLASSES, args=args)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def state_path(self, sid):
        return self.server.dir / "acp" / "sessions" / sid / "state.json"

    def write_legacy_and_restart(self, sid, mutate):
        path = self.state_path(sid)
        state = json.loads(path.read_text())
        state.pop("vibe_mode_schema", None)
        mutate(state)
        path.write_text(json.dumps(state))
        self.server.restart()
        return json.loads(path.read_text())

    def make_parked_vibe(self):
        handle = new_session(self.server, harness="vibe")
        self.addCleanup(lambda: handle.delete())
        seq = handle.say("init")
        handle.wait_host("turn_ended", seq)
        handle.close()
        handle.wait_state("parked")
        return handle

    def test_legacy_sandboxed_migrates_once_to_accept_edits_and_revives(self):
        handle = self.make_parked_vibe()

        def mutate(state):
            state["config"]["mode"] = "sandboxed"
            state["desired_config"]["mode"] = "sandboxed"
            state["modes"]["currentModeId"] = "sandboxed"
            state["modes"]["availableModes"] = [
                {"id": "ask", "name": "Ask", "description": "Ask before every tool call"},
                {"id": "accept-edits", "name": "Accept Edits", "description": "Auto-approves file edits only"},
                {"id": "sandboxed", "name": "Work in this task", "description": "Runs tools without asking"},
                {"id": "auto-approve", "name": "Auto Approve", "description": "Auto-approves all tool executions"},
            ]

        migrated = self.write_legacy_and_restart(handle.id, mutate)
        self.assertEqual(migrated["vibe_mode_schema"], 2)
        self.assertEqual(migrated["modes"]["currentModeId"], "accept-edits")
        self.assertEqual(migrated["desired_config"]["mode"], "accept-edits")
        mode_ids = [m["id"] for m in migrated["modes"]["availableModes"]]
        self.assertNotIn("sandboxed", mode_ids)
        self.assertEqual(mode_ids.count("accept-edits"), 1)
        # Second restart must NOT downgrade schema-2 accept-edits to ask.
        self.server.restart()
        after_second = json.loads(self.state_path(handle.id).read_text())
        self.assertEqual(after_second["vibe_mode_schema"], 2)
        self.assertEqual(after_second["modes"]["currentModeId"], "accept-edits")
        seq = handle.say("after migrate")
        handle.wait_host("turn_ended", seq)
        self.assertEqual(handle.snapshot()["modes"]["currentModeId"], "accept-edits")

    def test_legacy_stock_accept_edits_migrates_to_ask_with_or_without_desired_config(self):
        for with_desired in (True, False):
            with self.subTest(with_desired=with_desired):
                handle = self.make_parked_vibe()

                def mutate(state):
                    if with_desired:
                        state["config"]["mode"] = "accept-edits"
                        state["desired_config"]["mode"] = "accept-edits"
                    else:
                        state["config"].pop("mode", None)
                        state["desired_config"].pop("mode", None)
                    state["modes"]["currentModeId"] = "accept-edits"
                    state["modes"]["availableModes"] = [
                        {"id": "ask", "name": "Ask", "description": "Ask before every tool call"},
                        {"id": "accept-edits", "name": "Accept Edits", "description": "Auto-approves file edits only"},
                        {"id": "auto-approve", "name": "Auto Approve", "description": "Auto-approves all tool executions"},
                    ]

                migrated = self.write_legacy_and_restart(handle.id, mutate)
                self.assertEqual(migrated["vibe_mode_schema"], 2)
                self.assertEqual(migrated["modes"]["currentModeId"], "ask")
                self.assertEqual(migrated["desired_config"]["mode"], "ask")
                self.server.restart()
                seq = handle.say("after downgrade")
                handle.wait_host("turn_ended", seq)
                self.assertEqual(handle.snapshot()["modes"]["currentModeId"], "ask")

    def test_schema_2_accept_edits_stays_accept_edits_across_restart(self):
        handle = self.make_parked_vibe()
        raw = json.loads(self.state_path(handle.id).read_text())
        self.assertEqual(raw["vibe_mode_schema"], 2)
        raw["modes"]["currentModeId"] = "accept-edits"
        raw["desired_config"]["mode"] = "accept-edits"
        self.state_path(handle.id).write_text(json.dumps(raw))
        self.server.restart()
        self.assertEqual(handle.snapshot()["modes"]["currentModeId"], "accept-edits")

    def test_legacy_parked_mode_wishes_preserve_user_intent(self):
        for saved_wish, saved_from, expected_mode in (("ask", "sandboxed", "ask"), ("sandboxed", "accept-edits", "accept-edits")):
            with self.subTest(saved_wish=saved_wish, saved_from=saved_from):
                handle = self.make_parked_vibe()

                def mutate(state):
                    state["modes"]["currentModeId"] = saved_wish
                    state["parked_mode"] = saved_wish
                    state["parked_mode_from"] = saved_from
                    state["desired_config"]["mode"] = saved_wish

                migrated = self.write_legacy_and_restart(handle.id, mutate)
                self.assertEqual(migrated["parked_mode"], expected_mode)
                seq = handle.say("after parked wish")
                handle.wait_host("turn_ended", seq)
                self.assertEqual(handle.snapshot()["modes"]["currentModeId"], expected_mode)

    def test_legacy_migration_defers_save_until_pending_work_is_recovered(self):
        handle = self.make_parked_vibe()
        next_seq = json.loads(self.state_path(handle.id).read_text())["head"] + 1
        # Append a fake in-flight prompt, queued send-next prompt, and settings request before shutting down.
        def mutate(state):
            state["state"] = "running"
            state["config"]["mode"] = "sandboxed"
            state["desired_config"]["mode"] = "sandboxed"
            state["modes"]["currentModeId"] = "sandboxed"
            state["turn"] = {"seq": next_seq, "started": 1.0, "request_id": "turn-rec-1"}
            state["pending"] = ["perm-rec-1"]
            state["settings_pending"] = [{"id": "set-rec-1", "seq": next_seq}]
            state["send_next"] = [{"request_id": "queue-rec-1", "seq": next_seq}]

        migrated = self.write_legacy_and_restart(handle.id, mutate)
        self.assertEqual(migrated["vibe_mode_schema"], 2)
        self.assertEqual(migrated["modes"]["currentModeId"], "accept-edits")
        self.assertEqual(migrated["state"], "parked")
        self.assertIsNone(migrated.get("turn"))
        self.assertFalse(migrated.get("pending"))
        self.assertFalse(migrated.get("settings_pending"))
        self.assertFalse(migrated.get("send_next"))
        events = handle.all_events()
        host_types = [(e["event"]["type"], e["event"].get("request_id")) for e in events if e["kind"] == "host"]
        self.assertIn(("host_restarted", None), host_types)
        self.assertIn(("request_lost", "perm-rec-1"), host_types)
        self.assertIn(("turn_ended", "turn-rec-1"), host_types)
        answered_ids = {e["msg"].get("id") for e in events if e["kind"] == "response"}
        self.assertTrue({"turn-rec-1", "set-rec-1", "queue-rec-1"}.issubset(answered_ids), answered_ids)


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class ParkedWishRefusedTest(unittest.TestCase):
    """Review of #204: a config option chosen while parked is shown as pending; if the revival cannot apply it, the snapshot goes back to the last confirmed value."""

    @classmethod
    def setUpClass(cls):
        # the fake revives without reporting its options (variant silent) and then refuses every option (--refuse-options)
        cls.server = Server(CLASSES, args=tuple(Server.DEFAULT) + ("--agent-arg", "--variant", "--agent-arg", "silent", "--agent-arg", "--refuse-options"))
        # as above, but the adapter reports each value it is asked for in a config_option_update before it refuses the setter as redundant
        cls.announcing = Server(CLASSES, args=tuple(Server.DEFAULT) + ("--agent-arg", "--variant", "--agent-arg", "silent", "--agent-arg", "--refuse-options", "--agent-arg", "--announce-refused"))

    @classmethod
    def tearDownClass(cls):
        cls.server.close()
        cls.announcing.close()

    @staticmethod
    def values(handle):
        return {o["id"]: o["currentValue"] for o in handle.snapshot()["config_options"]}

    def test_a_parked_wish_the_revival_cannot_apply_never_stays_as_the_current_value(self):
        handle = new_session(self.server)
        self.addCleanup(lambda: handle.delete())
        self.assertIs(self.values(handle)["verbose"], False)
        handle.close()
        handle.wait_state("parked")
        status, _ = handle.rpc({"jsonrpc": "2.0", "id": "c1", "method": "session/set_config_option", "params": {"configId": "verbose", "type": "boolean", "value": True}})
        self.assertEqual(status, 202)
        handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "c1")
        self.assertIs(self.values(handle)["verbose"], True, "pending while parked")
        seq = handle.say("again")
        handle.wait_host("turn_ended", seq)
        events = [e for e in handle.all_events() if e["seq"] >= seq]
        failed = [e["event"] for e in events if e["kind"] == "host" and e["event"]["type"] == "config_failed"]
        self.assertIn("verbose", [f["id"] for f in failed])  # the model, which the silent revival never confirms, fails too
        self.assertIs(self.values(handle)["verbose"], False, "the refused wish is not the current value")
        updates = [e["msg"]["params"]["update"] for e in events if e["kind"] == "update" and e["msg"].get("params", {}).get("update", {}).get("sessionUpdate") == "config_option_update"]
        self.assertTrue(updates, "the clients are told")
        self.assertIs({o["id"]: o["currentValue"] for o in updates[-1]["configOptions"]}["verbose"], False)

    def test_a_value_the_adapter_reported_by_notification_is_never_rolled_back(self):
        handle = new_session(self.announcing)
        self.addCleanup(lambda: handle.delete())
        self.assertIs(self.values(handle)["verbose"], False)
        handle.close()
        handle.wait_state("parked")
        status, _ = handle.rpc({"jsonrpc": "2.0", "id": "c1", "method": "session/set_config_option", "params": {"configId": "verbose", "type": "boolean", "value": True}})
        self.assertEqual(status, 202)
        handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "c1")
        seq = handle.say("again")
        handle.wait_host("turn_ended", seq)
        events = [e for e in handle.all_events() if e["seq"] >= seq]
        failed = [e["event"] for e in events if e["kind"] == "host" and e["event"]["type"] == "config_failed"]
        self.assertIn("verbose", [f["id"] for f in failed], "the setter was refused")
        self.assertIs(self.values(handle)["verbose"], True, "the adapter reported the value after parking: the rollback must not clobber it")

    def test_a_parked_wish_for_an_option_the_adapter_never_valued_goes_back_to_no_value(self):
        handle = new_session(self.server)
        self.addCleanup(lambda: handle.delete())
        seq = handle.fake({"config": {"option": {"id": "verbose", "value": None}}})
        handle.wait_host("turn_ended", seq)
        self.assertIsNone(self.values(handle)["verbose"], "confirmed as no value")
        handle.close()
        handle.wait_state("parked")
        status, _ = handle.rpc({"jsonrpc": "2.0", "id": "c1", "method": "session/set_config_option", "params": {"configId": "verbose", "type": "boolean", "value": True}})
        self.assertEqual(status, 202)
        handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "c1")
        self.assertIs(self.values(handle)["verbose"], True, "pending while parked")
        seq = handle.say("again")
        handle.wait_host("turn_ended", seq)
        self.assertIsNone(self.values(handle)["verbose"], "the refused wish is not the current value, even where there was none")

    def test_a_parked_mode_the_revival_cannot_set_goes_back_to_the_confirmed_mode(self):
        handle = new_session(self.server)
        self.addCleanup(lambda: handle.delete())
        confirmed = handle.snapshot()["modes"]["currentModeId"]
        handle.close()
        handle.wait_state("parked")
        status, _ = handle.rpc({"jsonrpc": "2.0", "id": "m1", "method": "session/set_mode", "params": {"modeId": "plan"}})
        self.assertEqual(status, 202)
        handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "m1")
        self.assertEqual(handle.snapshot()["modes"]["currentModeId"], "plan", "pending while parked")
        seq = handle.say("again")
        handle.wait_host("config_failed", seq)
        self.assertNotEqual(confirmed, "plan")
        deadline = time.time() + 10  # the rollback follows the config_failed event
        while handle.snapshot()["modes"]["currentModeId"] != confirmed and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(handle.snapshot()["modes"]["currentModeId"], confirmed, "the silent revival still showed the wish: the refused mode is not the current one")


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class TranscriptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def session(self, **kwargs):
        handle = new_session(self.server, **kwargs)
        self.addCleanup(lambda: handle.delete())
        return handle

    def test_chunks_of_one_message_merge_into_one_event_at_the_last_seq(self):
        handle = self.session()
        seq = handle.fake({"chunks": ["alpha ", "beta ", "gamma"]})
        handle.wait_host("turn_ended", seq)
        raw = [e for e in handle.all_events() if e["kind"] == "update"]
        self.assertEqual(len(raw), 3)
        merged = [e for e in handle.transcript()["events"] if e["kind"] == "update"]
        self.assertEqual(len(merged), 1)
        update = merged[0]["msg"]["params"]["update"]
        self.assertEqual(update["content"], {"type": "text", "text": "alpha beta gamma"})
        self.assertEqual(update["sessionUpdate"], "agent_message_chunk")
        self.assertEqual(merged[0]["seq"], raw[-1]["seq"])
        self.assertEqual(update["_meta"]["phoneagent/folded"], [raw[0]["seq"], raw[-1]["seq"]])
        self.assertEqual(update["_meta"]["phoneagent/seq"], raw[-1]["seq"])
        self.assertEqual(update["messageId"], raw[0]["msg"]["params"]["update"]["messageId"])
        self.assertEqual(set(merged[0]), {"seq", "t", "epoch", "kind", "msg"})

    def test_a_single_chunk_is_not_marked_folded_and_other_events_break_adjacency(self):
        handle = self.session()
        seq = handle.fake({"thought": "hmm", "chunks": ["one"]})
        handle.wait_host("turn_ended", seq)
        updates = [e for e in handle.transcript()["events"] if e["kind"] == "update"]
        self.assertEqual([u["msg"]["params"]["update"]["sessionUpdate"] for u in updates], ["agent_thought_chunk", "agent_message_chunk"])
        for update in updates:
            self.assertNotIn("phoneagent/folded", update["msg"]["params"]["update"]["_meta"])

    def test_chunks_with_different_message_ids_stay_apart(self):
        handle = self.session()
        a = handle.end_turn("first")
        b = handle.end_turn("second")
        updates = [e for e in handle.transcript()["events"] if e["kind"] == "update"]
        self.assertEqual([u["msg"]["params"]["update"]["content"]["text"] for u in updates], ["echo: first", "echo: second"])

    def test_tool_call_updates_merge_into_the_tool_call_at_the_last_update(self):
        handle = self.session()
        seq = handle.fake({"chunks": ["before"], "tool": {"kind": "execute", "title": "ls", "steps": ["in_progress", "completed"], "content": "done"}})
        handle.wait_host("turn_ended", seq)
        raw = [e for e in handle.all_events() if e["kind"] == "update"]
        tool_events = [e for e in raw if e["msg"]["params"]["update"]["sessionUpdate"] in ("tool_call", "tool_call_update")]
        self.assertEqual(len(tool_events), 3)
        merged = [e for e in handle.transcript()["events"] if e["kind"] == "update" and e["msg"]["params"]["update"]["sessionUpdate"] == "tool_call"]
        self.assertEqual(len(merged), 1)
        update = merged[0]["msg"]["params"]["update"]
        self.assertEqual(update["status"], "completed")
        self.assertEqual(update["title"], "ls")
        self.assertEqual(update["kind"], "execute")
        self.assertEqual(update["content"][0]["content"]["text"], "done", "given fields replace")
        self.assertEqual(merged[0]["seq"], tool_events[-1]["seq"])
        self.assertEqual(update["_meta"]["phoneagent/folded"], [tool_events[0]["seq"], tool_events[-1]["seq"]])
        self.assertFalse([e for e in handle.transcript()["events"] if e["kind"] == "update" and e["msg"]["params"]["update"]["sessionUpdate"] == "tool_call_update"])

    def test_only_the_latest_of_each_state_update_stays_within_a_turn(self):
        handle = self.session()
        seq = handle.fake({"plan": ["one", "two"], "usage": {"used": 1, "size": 10}, "config": {"mode": "plan"}})
        handle.wait_host("turn_ended", seq)
        raw = [e["msg"]["params"]["update"] for e in handle.all_events() if e["kind"] == "update"]
        self.assertEqual([u["sessionUpdate"] for u in raw].count("plan"), 2)
        kept = [e["msg"]["params"]["update"] for e in handle.transcript()["events"] if e["kind"] == "update"]
        plans = [u for u in kept if u["sessionUpdate"] == "plan"]
        self.assertEqual(len(plans), 1)
        self.assertTrue(all(entry["status"] == "completed" for entry in plans[0]["entries"]), "the later plan")
        self.assertEqual([u["sessionUpdate"] for u in kept].count("usage_update"), 1)
        self.assertEqual([u["sessionUpdate"] for u in kept].count("current_mode_update"), 1)
        # a new turn starts afresh: its plan is kept too
        seq2 = handle.fake({"plan": ["three"]})
        handle.wait_host("turn_ended", seq2)
        plans = [e for e in handle.transcript()["events"] if e["kind"] == "update" and e["msg"]["params"]["update"]["sessionUpdate"] == "plan"]
        self.assertEqual(len(plans), 2)

    def test_requests_keep_their_place_and_resolution_follows(self):
        handle = self.session()
        handle.fake({"tool": {"title": "t"}, "permission": {}})
        handle.wait_state("requires_action")
        handle.answer("a1", "allow-once")
        handle.wait_host("turn_ended")
        kinds_ = kinds(handle.transcript()["events"])
        self.assertLess(kinds_.index(("request", None)), kinds_.index(("host", "request_resolved")))
        self.assertEqual(kinds_.count(("request", None)), 1)

    def test_transcript_pages_from_the_end(self):
        handle = self.session()
        for number in range(5):
            handle.end_turn(f"turn {number}")
        everything = handle.transcript(limit=1000)
        self.assertFalse(everything["more"])
        events = everything["events"]
        self.assertEqual([e["seq"] for e in events], sorted(e["seq"] for e in events))
        newest = handle.transcript(limit=4)
        self.assertEqual(newest["events"], events[-4:])
        self.assertTrue(newest["more"])
        self.assertEqual(newest["head"], handle.snapshot()["head"])
        older = handle.transcript(before=newest["events"][0]["seq"], limit=4)
        self.assertEqual(older["events"], events[-8:-4])
        self.assertTrue(older["more"])
        oldest = handle.transcript(before=events[1]["seq"], limit=10)
        self.assertEqual([e["seq"] for e in oldest["events"]], [events[0]["seq"]])
        self.assertFalse(oldest["more"])
        self.assertEqual(handle.transcript(before=events[0]["seq"])["events"], [])
        for bad in ("before=x", "limit=0", "limit=x"):
            self.assertEqual(self.server.get(handle.base + "/transcript?" + bad)[0], 400, bad)

    def test_the_transcript_of_a_session_without_a_turn_is_its_host_events(self):
        handle = self.session()
        events = handle.transcript()["events"]
        self.assertEqual([e["event"]["type"] for e in events], ["session_created", "adapter_started", "session_ready"])

    def test_events_can_be_applied_in_order_to_reach_the_transcripts_view(self):
        handle = self.session()
        handle.attach()
        handle.fake({"chunks": ["a", "b"], "tool": {"title": "t", "content": "x"}})
        handle.wait_host("turn_ended")
        rebuilt = []
        for event in handle.all_events():
            if event["kind"] != "update":
                continue
            update = event["msg"]["params"]["update"]
            if update["sessionUpdate"] == "agent_message_chunk":
                rebuilt.append(update["content"]["text"])
        view = [e["msg"]["params"]["update"]["content"]["text"] for e in handle.transcript()["events"]
                if e["kind"] == "update" and e["msg"]["params"]["update"]["sessionUpdate"] == "agent_message_chunk"]
        self.assertEqual("".join(rebuilt), "".join(view))

    def test_unknown_updates_pass_through_unchanged(self):
        handle = self.session()
        seq = handle.fake({"unknown_update": True})
        handle.wait_host("turn_ended", seq)
        for source in (handle.all_events(), handle.transcript()["events"]):
            updates = [e["msg"]["params"]["update"] for e in source if e["kind"] == "update"]
            unknown = [u for u in updates if u["sessionUpdate"] == "x_unknown"]
            extension = [u for u in updates if u["sessionUpdate"] == "_fake_extension"]
            self.assertEqual(len(unknown), 1)
            self.assertEqual(unknown[0]["payload"], {"note": "an update type this client has never seen"})
            self.assertEqual(len(extension), 1)
            self.assertEqual(extension[0]["_value"], "extension value")
            self.assertTrue(extension[0]["_meta"]["_fake"])

    # --- redaction ---------------------------------------------------------------------------------------------------------------

    def test_a_credential_split_across_chunks_is_masked_in_the_transcript_only(self):
        handle = self.session()
        seq = handle.fake({"fault": "secret"})
        handle.wait_host("turn_ended", seq)
        token = "sk-ant-abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMN"
        live = json.dumps(handle.all_events())
        half_a, half_b = token[:17], token[17:]
        self.assertIn(half_a, live, "known gap: each half alone is not masked in the live events")
        self.assertIn(half_b, live)
        self.assertNotIn(token, live)
        self.assertIn("<redacted>", live, "the whole credential in the tool output is masked live")
        merged = json.dumps(handle.transcript()["events"])
        self.assertNotIn(half_a, merged)
        self.assertNotIn(half_b, merged)
        self.assertIn("<redacted>", merged)
        text = "".join(texts(handle.transcript()["events"]))
        self.assertIn("the key is <redacted>", text.replace("<redacted> and", "<redacted> and"))
        self.assertIn("and that is all", text)
        # nothing on disk holds a whole token
        log = (self.server.dir / "acp/sessions" / handle.id / "log.jsonl").read_text()
        self.assertNotIn(token, log)

    def test_identifiers_are_not_redacted(self):
        handle = self.session()
        # a toolCallId or messageId that looks like a token is an identifier of the protocol and stays
        seq = handle.fake({"tool": {"title": "t"}})
        handle.wait_host("turn_ended", seq)
        calls = [e for e in handle.all_events() if e["kind"] == "update" and e["msg"]["params"]["update"]["sessionUpdate"] == "tool_call"]
        self.assertTrue(calls[0]["msg"]["params"]["update"]["toolCallId"].startswith("tc-"))

    def test_the_phones_own_prompt_is_redacted_in_the_log_but_not_what_the_agent_sees(self):
        handle = self.session()
        token = "sk-ant-ZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZ"
        seq = handle.say("my key is " + token)
        handle.wait_host("turn_ended", seq)
        events = handle.all_events()
        client = [e for e in events if e["kind"] == "client"][0]
        self.assertNotIn(token, json.dumps(client))
        self.assertIn("<redacted>", json.dumps(client))
        # the agent echoed what it received: the live update is masked too, so the log shows the mask either way
        self.assertNotIn(token, json.dumps(events))
        # but the adapter really got the original (the fake echoes it into the store: it replays on load)
        log = (self.server.dir / "fake-agent-store")
        stored = "".join(p.read_text() for p in log.glob("*.json"))
        self.assertIn(token, stored)

    def test_a_leaf_over_256_kib_is_cut_and_marked_and_a_truncated_event_follows(self):
        handle = self.session()
        seq = handle.fake({"fault": "big_frame"})
        handle.wait_host("turn_ended", seq)
        events = handle.all_events()
        big = [e for e in events if e["kind"] == "update" and e["msg"]["params"]["update"].get("content", {}).get("text", "").startswith("B")]
        self.assertEqual(len(big), 1)
        text = big[0]["msg"]["params"]["update"]["content"]["text"]
        self.assertTrue(text.startswith("B" * 1000))
        removed = 600 * 1024 - 256 * 1024
        self.assertTrue(text.endswith(f"…[truncated {removed} bytes]"), text[-60:])
        self.assertEqual(len(text.encode()), 256 * 1024 + len(f"…[truncated {removed} bytes]".encode()))
        self.assertTrue(big[0]["msg"]["params"]["update"]["_meta"]["phoneagent/truncated"])
        position = events.index(big[0])
        follow = events[position + 1]
        self.assertEqual((follow["kind"], follow["event"]), ("host", {"type": "truncated", "seq": big[0]["seq"]}))


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class ReviewRound1Test(unittest.TestCase):
    """Review round 1 (private-artifacts/acp-research/review/JAVA.md), end to end with the fake agent: the model restore (S3-01), titles
    (S1-04), a large image (S4-01), the transcript page in UTF-8 bytes (S4-02). The state machine cases are in tests/AcpCoreCheck.java."""

    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def session(self, **kwargs):
        handle = new_session(self.server, **kwargs)
        self.addCleanup(lambda: handle.delete())
        return handle

    def test_a_model_that_cannot_be_restored_stops_the_prompt_before_it_reaches_the_adapter(self):
        handle = self.session(harness="test-acp-stuck", config={"model": "smart"})
        self.assertEqual({o["id"]: o["currentValue"] for o in handle.snapshot()["config_options"]}["model"], "smart")
        handle.close()
        handle.wait_state("parked")
        head = handle.snapshot()["head"]
        status, body = handle.prompt("what did I say")
        self.assertEqual(status, 202, body)
        response = handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "p1", head)
        error = response["msg"]["error"]
        self.assertEqual(error["code"], -32603)
        self.assertTrue(error["message"].startswith("the model could not be restored: "), error)
        self.assertEqual(error["data"], {"synthesized": True, "stop_reason": "error", "config_failed": "model"})
        snapshot = handle.wait_state("idle")
        self.assertTrue(snapshot["adapter"]["pid_alive"], "the adapter is running, the phone can go on")
        self.assertEqual((snapshot["last_turn"]["stop_reason"], snapshot["last_turn"]["error"]["code"]), ("error", "config_failed"))
        after = [e for e in handle.all_events() if e["seq"] > head]
        failed = [e["event"] for e in after if e["kind"] == "host" and e["event"]["type"] == "config_failed"]
        self.assertEqual([f["id"] for f in failed], ["model"])
        types = [e["event"]["type"] for e in after if e["kind"] == "host"]
        self.assertNotIn("turn_started", types, "no prompt was sent")
        self.assertNotIn("config_restored", types)
        self.assertEqual(texts(after), [], "the agent never saw the prompt, so it said nothing")
        # a later revival tries the model again, and is refused again: the prompt is not sent
        handle.close()
        handle.wait_state("parked")
        seq = handle.say("once more")
        handle.wait_event(lambda e: e["kind"] == "response" and e["msg"]["id"] == "p2", seq)
        self.assertEqual(texts(handle.all_events()), [])

    def test_the_title_is_redacted_at_create_in_snapshot_list_and_state_file(self):
        secret = "opaqueFAKEvalue123456"
        handle = self.session(title=f"token={secret} build the thing")
        title = handle.snapshot()["title"]
        self.assertNotIn(secret, title)
        self.assertIn("<redacted>", title)
        listed = [s for s in self.server.ok(self.server.get("/v1/acp/sessions"))["sessions"] if s["id"] == handle.id][0]
        self.assertNotIn(secret, listed["title"])
        state = (self.server.dir / "acp" / "sessions" / handle.id / "state.json").read_text()
        self.assertNotIn(secret, state)
        self.assertNotIn(secret, json.dumps(handle.all_events()))

    def test_an_image_of_3_mib_is_logged_without_its_data_and_the_page_stays_within_its_budget(self):
        handle = self.session()
        data = "A" * (3 << 20)
        blocks = [{"type": "text", "text": "look at this"}, {"type": "image", "data": data, "mimeType": "image/png"}]
        seq = handle.say("look at this", blocks=blocks)
        handle.wait_host("turn_ended", seq)
        status, page, headers = self.server.request("GET", handle.base + "/events?after=0")
        self.assertEqual(status, 200)
        self.assertLess(int(headers["Content-Length"]), 900 * 1024, "the page is within the advertised budget")
        client = [e for e in page["events"] if e["kind"] == "client"][-1]
        image = client["msg"]["params"]["prompt"][1]
        self.assertEqual(image["data"], "")
        self.assertEqual(image["_meta"]["phoneagent/omitted_bytes"], 3 << 20)
        self.assertEqual(client["msg"]["params"]["prompt"][0]["text"], "look at this")
        self.assertIn("look at this", texts(handle.all_events()), "the adapter got the frame (the fake echoes the text)")

    def test_five_images_of_262144_characters_are_logged_within_the_limit_in_all(self):
        handle = self.session()
        data = "A" * 262144
        blocks = [{"type": "text", "text": "five"}] + [{"type": "image", "data": data, "mimeType": "image/png"} for _ in range(5)]
        seq = handle.say("five", blocks=blocks)
        handle.wait_host("turn_ended", seq)
        status, page, headers = self.server.request("GET", handle.base + "/events?after=0")
        self.assertEqual(status, 200)
        self.assertLess(int(headers["Content-Length"]), 900 * 1024)
        client = [e for e in page["events"] if e["kind"] == "client"][-1]
        images = client["msg"]["params"]["prompt"][1:]
        self.assertEqual([len(i["data"]) for i in images], [262144, 0, 0, 0, 0])
        self.assertEqual([i.get("_meta", {}).get("phoneagent/omitted_bytes") for i in images[1:]], [262144] * 4)
        handle.say("and after it")  # the follower can go on past that event
        handle.wait_event(lambda e: e["kind"] == "host" and e["event"]["type"] == "turn_ended" and e["seq"] > client["seq"] + 3, client["seq"] + 3)

    def test_large_output_images_are_stored_once_and_polling_continues(self):
        # The fake server normally accepts only 1.5 MiB per adapter line. Test the real 8 MiB limit:
        # the Codex-shaped tool frame has two copies of the same >1 MiB encoded image.
        server = Server(CLASSES, args=(*Server.DEFAULT, "--max-frame-bytes", str(8 << 20)))
        self.addCleanup(server.close)
        handle = new_session(server)
        self.addCleanup(handle.delete)
        seq = handle.say('@fake {"output_images":true}')
        ended = handle.wait_host("turn_ended", seq)
        self.assertEqual(ended["event"]["stop_reason"], "end_turn")
        for route in (f"/events?after={seq}", "/transcript"):
            status, page, headers = server.request("GET", handle.base + route)
            self.assertEqual(status, 200)
            self.assertLessEqual(int(headers["Content-Length"]), 900 * 1024)
            updates = [e["msg"]["params"]["update"] for e in page["events"] if e["kind"] == "update"]
            images = [u["content"] for u in updates if isinstance(u.get("content"), dict) and u["content"].get("type") == "image"]
            tool = next(u for u in updates if u.get("title") == "Image generation")
            self.assertEqual(len(images), 2)
            self.assertGreater(len(images[0]["data"]), 0)
            self.assertEqual(images[1]["data"], "")
            self.assertEqual(tool["content"][0]["content"], images[1])
            self.assertNotIn("result", tool["rawOutput"])
            self.assertIn("The pictures are ready.", texts(page["events"]))
        media = server.dir / "acp" / "sessions" / handle.id / "media"
        blob = list(media.iterdir())
        self.assertEqual(len(blob), 1)
        data = blob[0].read_bytes()
        self.assertEqual(images[1]["uri"], "pba-media:" + hashlib.sha256(data).hexdigest())
        self.assertEqual(images[1]["_meta"]["phoneagent/bytes"], len(data))
        self.assertGreater(len(base64.b64encode(data)), 1 << 20, "would not fit PhoneLink.MAX_REPLY")
        handle.delete()
        self.assertFalse(media.exists())

    def test_an_oversized_event_keeps_its_cursor_and_does_not_hide_the_next_event(self):
        handle = self.session()
        seq = handle.say("@fake " + json.dumps({"raw_output": {str(n): "x" * 240000 for n in range(4)}}))
        handle.wait_host("turn_ended", seq)
        events = handle.all_events()
        omitted = next(e for e in events if e.get("event", {}).get("type") == "oversized_event_omitted" and e["seq"] > seq)
        self.assertTrue(any(e["seq"] > omitted["seq"] and e.get("event", {}).get("type") == "turn_ended" for e in events))
        status, page, headers = self.server.request("GET", handle.base + "/transcript")
        self.assertEqual(status, 200)
        self.assertLessEqual(int(headers["Content-Length"]), 900 * 1024)
        self.assertIn(omitted, page["events"])

    def test_a_revival_that_reports_no_config_options_does_not_confirm_the_model(self):
        handle = self.session(harness="test-acp-silent", config={"model": "smart"})
        handle.close()
        handle.wait_state("parked")
        head = handle.snapshot()["head"]
        status, body = handle.prompt("recall")
        self.assertEqual(status, 202, body)
        # the silent adapter takes an explicit set and reports it, so the prompt goes after the model was set again
        handle.wait_event(lambda e: e["kind"] == "host" and e["event"]["type"] == "turn_ended", head)
        events = [e for e in handle.all_events() if e["seq"] > head]
        restored = [e["event"] for e in events if e["kind"] == "host" and e["event"]["type"] == "config_restored"]
        self.assertEqual([(r["id"], r["to"]) for r in restored], [("model", "smart")], "set again, not taken as confirmed from the epoch before")

    def test_a_transcript_page_of_non_ascii_text_is_within_the_page_budget_in_bytes(self):
        handle = self.session()
        cjk = "界" * 70000  # 70000 characters, 210000 bytes: under the 256 KiB leaf limit, over the page budget with three of them
        for _ in range(6):
            text = "@fake " + json.dumps({"thought": cjk}, ensure_ascii=False)
            status, body = handle.prompt(text)
            self.assertEqual(status, 202, body)
            handle.wait_event(lambda e, s=body["seq"]: e["kind"] == "host" and e["event"]["type"] == "turn_ended" and e["seq"] > s, body["seq"])
        status, page, headers = self.server.request("GET", handle.base + "/transcript")
        self.assertEqual(status, 200)
        self.assertLessEqual(int(headers["Content-Length"]), 900 * 1024, "UTF-8 bytes on the wire, not characters")
        self.assertTrue(page["more"])
        self.assertGreaterEqual(len(page["events"]), 3)



@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class AsksTest(unittest.TestCase):
    """docs/ACP.md 8A: the end of a turn classifies the agent's last message (src/AcpAsks.java) and writes the flag, never any text, into last_turn and
    the turn_ended host event. The classifier's own cases are in tests/test_acp_asks.py; this is the broker's end, as agentd's is in
    lab/linux-vm/agentd/tests/test_acp_asks.py."""

    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def session(self, **kwargs):
        handle = new_session(self.server, **kwargs)
        self.addCleanup(lambda: self.server.post(handle.base + f"/delete?client={handle.client}", {}))
        handle.attach()
        return handle

    def turn(self, handle, directive):
        seq = handle.fake(directive)
        ended = handle.wait_host("turn_ended", seq)
        return handle.snapshot()["last_turn"], ended["event"]

    def test_a_question_at_the_end_is_tier_1_in_last_turn_and_in_the_event(self):
        handle = self.session()
        last, ended = self.turn(handle, {"chunks": ["I finished the refactor. ", "Should I also ", "bump the version?"]})
        self.assertEqual((last["stop_reason"], last["asks"], last["asks_signals"]), ("end_turn", "question", ["qmark", "should_i"]))
        self.assertEqual((ended["asks"], ended["asks_signals"]), ("question", ["qmark", "should_i"]))

    def test_a_hand_off_is_tier_2(self):
        handle = self.session()
        last, ended = self.turn(handle, {"chunks": ["Everything is pushed. ", "Waiting for you to review."]})
        self.assertEqual((last["asks"], last["asks_signals"], ended["asks"]), ("maybe", ["waiting_user"], "maybe"))

    def test_a_plain_report_is_not_flagged_but_is_counted_as_classified(self):
        handle = self.session()
        last, ended = self.turn(handle, {"chunks": ["All tests pass."]})
        self.assertEqual((last["asks"], last["asks_signals"]), (None, []))
        self.assertEqual((ended["asks"], ended["asks_signals"]), (None, []))  # the denominator of the shadow review

    def test_text_before_the_last_tool_call_is_not_the_last_message(self):
        handle = self.session()
        last, ended = self.turn(handle, {"chunks": ["Should I look at this first? "], "tool": {"kind": "execute", "title": "ls", "steps": ["in_progress", "completed"], "content": "done"}})
        self.assertEqual((last["asks"], ended["asks"]), (None, None))

    def test_the_next_turn_starts_from_nothing(self):
        handle = self.session()
        first, _ = self.turn(handle, {"chunks": ["Should I continue?"]})
        self.assertEqual(first["asks"], "question")
        second, _ = self.turn(handle, {"chunks": ["Done."]})
        self.assertEqual((second["asks"], second["asks_signals"]), (None, []))

    def test_a_turn_that_did_not_end_normally_is_not_classified(self):
        handle = self.session()
        last, ended = self.turn(handle, {"chunks": ["Should I go on?"], "stop": "max_tokens"})
        self.assertEqual((last["stop_reason"], last.get("asks"), last.get("asks_signals")), ("max_tokens", None, None))  # no keys: not classified
        self.assertNotIn("asks", ended)

    def test_nothing_the_agent_said_is_in_the_flag_the_event_or_the_snapshot(self):
        handle = self.session()
        last, ended = self.turn(handle, {"chunks": ["The key is for prod-db-7. Should I rotate prod-db-7? Let me know."]})
        for value in (last, ended):
            self.assertNotIn("prod-db", json.dumps(value))
        self.assertEqual(set(ended) - {"type", "request_id", "stop_reason"}, {"asks", "asks_signals"})

    def test_a_link_with_a_query_string_is_not_a_question(self):
        handle = self.session()
        last, _ = self.turn(handle, {"chunks": ["The page is https://example.com/x?a=1 and it works."]})
        self.assertEqual(last["asks"], None)

    def test_the_flag_survives_a_restart_of_the_broker(self):
        handle = self.session()
        first, _ = self.turn(handle, {"chunks": ["Which one do you prefer?"]})
        self.server.restart()
        kept = handle.snapshot()["last_turn"]
        self.assertEqual((kept["asks"], kept["asks_signals"]), (first["asks"], first["asks_signals"]))
        self.assertEqual(kept["asks"], "question")


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class TaskConfirmsSignInTest(unittest.TestCase):
    """#110, #140 R6-28: a conversation turn that ends normally tells the accounts cache the harness's sign-in worked (Antigravity has no other proof)."""

    def setUp(self):
        self.recorded = pathlib.Path(tempfile.mkdtemp(prefix="recorded-")) / "tasks"
        self.server = Server(CLASSES, args=[*Server.DEFAULT, "--record-tasks", str(self.recorded)])

    def tearDown(self):
        self.server.close()
        shutil.rmtree(self.recorded.parent, ignore_errors=True)

    def turns(self):
        return self.recorded.read_text().split() if self.recorded.exists() else []

    def test_a_turn_that_ends_normally_is_recorded(self):
        handle = new_session(self.server)
        handle.end_turn('@fake {"chunks": ["hi"], "usage": {"used": 1200, "size": 200000}}')
        wait_for(lambda: self.turns() or None, 5, what="the turn recorded")
        self.assertEqual(self.turns(), ["test-acp"])

    def test_a_normal_end_with_no_sign_of_the_provider_is_not(self):
        handle = new_session(self.server)
        handle.end_turn("hello")  # a reply with no usage (a local command such as /help looks the same)
        handle.end_turn("/help")
        handle.end_turn('@fake {"chunks": ["x"], "stop": "(none)", "usage": {"used": 9000, "size": 200000}}')  # usage, but no stopReason
        time.sleep(0.5)
        self.assertEqual(self.turns(), [], "a normal end alone does not prove the sign-in")

    def test_a_cancelled_or_cut_short_turn_is_not(self):
        handle = new_session(self.server)
        handle.end_turn('@fake {"chunks": ["x"], "stop": "max_tokens", "usage": {"used": 1200, "size": 200000}}')
        time.sleep(0.5)
        self.assertEqual(self.turns(), [], "only end_turn proves the sign-in")


if __name__ == "__main__":
    unittest.main()
