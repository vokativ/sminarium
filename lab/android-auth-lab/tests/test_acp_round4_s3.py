"""Round 4, slice 3, of the app broker (src/AcpBroker.java, AcpSession.java, JobServer.java), with the fake ACP agent and tests/AcpServe.java:
the delete that must verify removal (S3-04), the fork lease on the source (S3-05), the byte budget of an import (S3-06), the watchdog of import
and fork through the real HTTP handler (S3-07) and the drained stderr of one-shot adapters (S3-11). tests/acp_wrapper_agent.py is the fake agent
behind a wrapper that can flood stderr, delay a method or hold a session/load or session/resume until the test lets go.

    python3 -m unittest discover -s lab/android-auth-lab/tests -p 'test_acp_round4_s3.py' -v
"""
import http.client
import json
import os
import pathlib
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import acp_testlib as lib  # noqa: E402
from acp_testlib import Handle, Server, new_session, wait_for  # noqa: E402

CLASSES = None
READY = bool(lib.BIN and lib.JAR)
WRAPPER = ("--agent", f"python3 {HERE / 'acp_wrapper_agent.py'}")
BASE = Server.DEFAULT + ("--harness-op-wait", "3")


def setUpModule():
    global CLASSES
    if READY:
        CLASSES = lib.compile_classes()


def tearDownModule():
    if CLASSES:
        shutil.rmtree(CLASSES, ignore_errors=True)


def chunk(kind, text, message_id=None):
    update = {"sessionUpdate": kind, "content": {"type": "text", "text": text}}
    if message_id:
        update["messageId"] = message_id
    return update


def store_session(server, session_id, history=(), cwd="/laptop/proj", title="A title", updated="2026-11-02T10:00:00Z"):
    """A session the fake agent already has in its own store, as if the harness had made it before the host ever saw it (docs/ACP.md 6.7)."""
    directory = server.dir / "fake-agent-store"
    directory.mkdir(exist_ok=True)
    (directory / f"{session_id}.json").write_text(json.dumps({
        "id": session_id, "cwd": cwd, "created": updated, "updated": updated, "title": title, "mode": "default",
        "options": {"model": "fast", "verbose": False}, "history": list(history), "memory": None}))


def session_dirs(server):
    root = server.dir / "acp" / "sessions"
    return sorted(p.name for p in root.iterdir()) if root.is_dir() else []


def import_(server, session_id, harness="test-acp"):
    return server.post("/v1/acp/sessions/import", {"harness": harness, "session_id": session_id})


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
@unittest.skipIf(os.geteuid() == 0, "root reads every directory: there is no unreadable one to delete")
class DeleteVerifiesRemovalTest(unittest.TestCase):
    """S3-04: delete says deleted only when the files are gone; otherwise the session stays, whole, and the delete can be repeated."""

    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES, args=BASE)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def test_an_unreadable_nested_directory_keeps_the_session_and_a_retry_deletes_it(self):
        handle = new_session(self.server)
        handle.end_turn()
        directory = self.server.dir / "acp" / "sessions" / handle.id
        locked = directory / "work" / "nested" / "locked"
        (locked / "inner").mkdir(parents=True)
        (locked / "inner" / "file.txt").write_text("the adapter's own file")
        locked.chmod(0)
        self.addCleanup(lambda: locked.chmod(stat.S_IRWXU) if locked.exists() else None)
        status, body = handle.delete()
        self.assertEqual(status, 500, body)
        self.assertNotIn("deleted", body)
        self.assertTrue(directory.is_dir(), "the files stay")
        self.assertTrue((directory / "state.json").is_file() and (directory / "log.jsonl").is_file(), "the session's own record and log are untouched")
        self.assertEqual(self.server.get(handle.base)[0], 200, "the session is still registered")
        self.assertIn(handle.id, [s["id"] for s in self.server.ok(self.server.get("/v1/acp/sessions"))["sessions"]])
        self.assertEqual(self.server.get(handle.base + "/events")[0], 200)
        # the owner repairs the directory (or the disk recovers) and the same delete goes through
        locked.chmod(stat.S_IRWXU)
        status, body = handle.delete()
        self.assertEqual((status, body["deleted"]), (200, True), body)
        self.assertFalse(directory.exists())
        self.assertEqual(self.server.get(handle.base)[0], 404)


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class ForkLeaseTest(unittest.TestCase):
    """S3-05: while a fork's adapter loads the source, the source is neither deleted nor given a new turn."""

    @classmethod
    def setUpClass(cls):
        cls.hold = pathlib.Path(tempfile.mkdtemp(prefix="acp-hold-"))
        cls.server = Server(CLASSES, args=BASE + ("--unstable", "fork", "--harness-op-wait", "20") + WRAPPER, env={"ACP_WRAP_HOLD_DIR": str(cls.hold)})

    @classmethod
    def tearDownClass(cls):
        (cls.hold / "release").touch()
        cls.server.close()
        shutil.rmtree(cls.hold, ignore_errors=True)

    def setUp(self):
        for name in ("hold", "held", "release"):
            (self.hold / name).unlink(missing_ok=True)

    def test_delete_keep_and_a_new_prompt_wait_for_the_fork_and_the_source_survives_it(self):
        source = new_session(self.server, harness="test-acp-full")
        source.attach()
        self.addCleanup(lambda: source.delete())
        source.end_turn("to be forked")
        source.close()
        source.wait_state("parked")
        directory = self.server.dir / "acp" / "sessions" / source.id
        (self.hold / "hold").touch()
        answer = {}
        forker = threading.Thread(target=lambda: answer.update(result=self.server.post(source.base + f"/fork?client={source.client}", {"title": "the copy"})), daemon=True)
        forker.start()
        wait_for(lambda: (self.hold / "held").exists(), 20, what="the fork's session/resume to be held in the adapter")
        # the load is in flight: nothing may take the source's files or its conversation away
        status, body = self.server.post(source.base + f"/delete?client={source.client}", {"harness_copy": "keep"})
        self.assertEqual((status, body["code"]), (409, "busy"), body)
        self.assertTrue((directory / "log.jsonl").is_file() and (directory / "work").is_dir(), "the source's files are still there")
        status, body = source.prompt("a new turn on the source")
        self.assertEqual((status, body["code"]), (409, "busy"), body)
        status, body = self.server.post(source.base + f"/delete?client={source.client}", {})
        self.assertEqual((status, body["code"]), (409, "busy"), "a delete that would ask the harness to drop its copy waits too")
        self.assertEqual(self.server.get(source.base)[0], 200)
        (self.hold / "release").touch()
        forker.join(30)
        status, forked = answer["result"]
        self.assertEqual((status, forked["forked_from"]), (201, source.id), forked)
        self.addCleanup(lambda: Handle(self.server, forked["id"]).delete())
        # the lease is over: the source takes a turn again and is deleted as usual
        (self.hold / "hold").unlink()
        seq = source.say("after the fork")
        source.wait_host("turn_ended", seq)
        self.assertEqual(self.server.post(source.base + f"/delete?client={source.client}", {"harness_copy": "keep"})[0], 200)
        self.assertFalse(directory.exists())


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class ImportBudgetTest(unittest.TestCase):
    """S3-06: the encoded replay of an import is bounded (here 4 KiB; the app keeps 32 MiB)."""

    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES, args=BASE + ("--import-bytes", "4096"))

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def test_a_history_over_the_budget_is_refused_cleanly_and_the_next_import_still_works(self):
        store_session(self.server, "big-1", [chunk("agent_message_chunk", f"line {n} " + "y" * 300, f"m{n}") for n in range(60)])
        before = session_dirs(self.server)
        status, body = import_(self.server, "big-1")
        self.assertEqual((status, body["code"]), (422, "import_failed"), body)
        self.assertEqual(body["error"], "the history is too large to import")
        self.assertEqual(session_dirs(self.server), before, "nothing was published, and nothing is left on disk")
        self.assertEqual([s["id"] for s in self.server.ok(self.server.get("/v1/acp/sessions"))["sessions"]], [])
        # the adapter was stopped: the device is free for the next operation, and a history within the budget imports
        store_session(self.server, "small-1", [chunk("user_message_chunk", "hello", "u1"), chunk("agent_message_chunk", "hi there", "m1")])
        status, made = import_(self.server, "small-1")
        self.assertEqual(status, 201, made)
        self.addCleanup(lambda: Handle(self.server, made["id"]).delete())
        self.assertNotIn("uncontained_sessions", self.server.ok(self.server.get("/v1/health"))["acp"])


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class HttpWatchdogTest(unittest.TestCase):
    """S3-07: an import or a fork that runs past the usual connection deadline is answered; every other route keeps the usual one. The deadlines are
    shortened (2 s and 15 s here, 60 s and 180 s in the app) and the adapter is slowed (session/list, session/load and session/resume wait 3 s each)."""

    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES, args=BASE + ("--unstable", "fork", "--harness-op-wait", "10", "--request-seconds", "2", "--long-operation-seconds", "15") + WRAPPER,
                            env={"ACP_WRAP_DELAY": "3", "ACP_WRAP_DELAY_METHODS": "session/list,session/load,session/resume"})

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def test_an_import_that_takes_longer_than_the_usual_deadline_is_answered(self):
        store_session(self.server, "slow-1", [chunk("user_message_chunk", "hello", "u1"), chunk("agent_message_chunk", "hi there", "m1")])
        started = time.monotonic()
        status, made = self.server.post("/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "slow-1"}, timeout=40)
        took = time.monotonic() - started
        self.assertEqual(status, 201, made)
        self.assertGreater(took, 2.5, "the operation really did cross the usual deadline")
        self.addCleanup(lambda: Handle(self.server, made["id"]).delete())

    def test_a_fork_that_takes_longer_than_the_usual_deadline_is_answered(self):
        source = new_session(self.server, harness="test-acp-full")
        source.attach()
        self.addCleanup(lambda: source.delete())
        source.end_turn("to be forked")
        source.close()
        source.wait_state("parked")
        started = time.monotonic()
        status, forked = self.server.post(source.base + f"/fork?client={source.client}", {}, timeout=40)
        took = time.monotonic() - started
        self.assertEqual(status, 201, forked)
        self.assertGreater(took, 2.5, "the operation really did cross the usual deadline")
        self.addCleanup(lambda: Handle(self.server, forked["id"]).delete())

    def test_any_other_route_is_still_cut_at_the_usual_deadline(self):
        started = time.monotonic()
        answer = None
        try:  # the listing of the harness's sessions also waits 3 s in the adapter: its connection is closed at the usual 2 s, without an answer
            answer = self.server.get("/v1/acp/harness-sessions?harness=test-acp", timeout=40)
        except (OSError, http.client.HTTPException):
            pass
        took = time.monotonic() - started
        self.assertIsNone(answer, f"the route was answered, not cut: {answer}")  # outside the try: an AssertionError here is a failure, not a closed connection
        self.assertGreater(took, 1.5, "the connection was held to the usual deadline, not refused at once")
        self.assertLess(took, 2.9, "and closed there, before the adapter's 3 s")


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class OneShotStderrTest(unittest.TestCase):
    """S3-11: an adapter that writes more than a pipe holds to stderr before it answers initialize is still read to its answer."""

    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES, args=BASE + ("--harness-op-wait", "4") + WRAPPER, env={"ACP_WRAP_STDERR_BYTES": str(1 << 20)})

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def test_a_list_and_an_import_succeed_with_an_adapter_that_floods_stderr_first(self):
        store_session(self.server, "noisy-1", [chunk("user_message_chunk", "hello", "u1"), chunk("agent_message_chunk", "hi there", "m1")])
        status, body = self.server.get("/v1/acp/harness-sessions?harness=test-acp")
        self.assertEqual(status, 200, body)
        self.assertIn("noisy-1", [s["session_id"] if "session_id" in s else s.get("id") for s in body["sessions"]])
        status, made = import_(self.server, "noisy-1")
        self.assertEqual(status, 201, made)
        self.addCleanup(lambda: Handle(self.server, made["id"]).delete())


if __name__ == "__main__":
    unittest.main()
