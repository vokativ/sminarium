"""Continue in Claude on the app's ACP broker (docs/ACP.md 6.10): tests/AcpRemoteCheck.java (the adapter's own /remote-control sent only after it is advertised, the failures,
the turns the Claude app starts, the one writer, parking and revival, no session link anywhere) and the same path through a real AcpServe with the fake agent playing the
adapter (FAKE_ACP_RC), driven over HTTP.

    python3 -m unittest lab/android-auth-lab/tests/test_acp_remote.py -v
"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / "client"))
import acp_testlib as lib  # noqa: E402

READY = bool(lib.BIN and lib.JAR)
CLASSES = None
RESULT = {}
LINK = "session_FAKE0123456789abcdef"  # the link the fake agent answers with (fake_acp_agent.RC_LINK)
ARGS = lib.Server.DEFAULT + ("--wired", "claude", "--proven", "claude")


def setUpModule():
    global CLASSES
    if not READY:
        return
    CLASSES = lib.compile_classes(extra_tests=("AcpCoreCheck", "AcpRemoteCheck"))
    done = subprocess.run([str(lib.BIN / "java"), "-cp", str(CLASSES), f"{lib.PACKAGE}.AcpRemoteCheck"], capture_output=True, text=True, timeout=600,
                          env={**os.environ, "ACP_REDACTION_RULES": str(lib.RULES_FILE)})
    parsed = {}
    for line in done.stdout.splitlines():
        match = re.match(r"(PASS|FAIL) (.*?)(?:\t(.*))?$", line)
        if match:
            parsed[match.group(2)] = (match.group(1) == "PASS", match.group(3) or "")
    RESULT.update({"checks": parsed, "returncode": done.returncode, "output": done.stdout + done.stderr})


def tearDownModule():
    if CLASSES:
        shutil.rmtree(CLASSES, ignore_errors=True)


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class RemoteCheckTest(unittest.TestCase):
    def test_the_check_exits_cleanly_and_every_check_ran(self):
        self.assertEqual(RESULT["returncode"], 0, RESULT["output"])
        self.assertIn("ALL PASS", RESULT["output"])
        self.assertGreaterEqual(len(RESULT["checks"]), 26, RESULT["output"])

    def test_each_check_passes(self):
        for name, (passed, detail) in RESULT["checks"].items():
            with self.subTest(name):
                self.assertTrue(passed, detail)


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class ThroughTheServerTest(unittest.TestCase):
    """A real AcpServe and the fake agent as the adapter: connect, a turn of the phone's, a turn typed in the app, Off."""

    @classmethod
    def setUpClass(cls):
        cls.server = lib.Server(CLASSES, args=ARGS, env={"FAKE_ACP_RC": "ok"})
        cls.store = pathlib.Path(cls.server.dir) / "fake-agent-store"  # where AcpServe has the fake agent keep its sessions, and where it writes what it was asked (rc-calls.txt)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def calls(self):
        path = self.store / "rc-calls.txt"
        return path.read_text().split("\n")[:-1] if path.exists() else []

    def remote(self, handle):
        return handle.snapshot().get("remote_control") or {}

    def test_connect_writer_turn_off(self):
        harnesses = self.server.ok(self.server.get("/v1/acp/harnesses"))
        claude = [h for h in harnesses["harnesses"] if h["name"] == "claude"]
        self.assertTrue(claude and claude[0].get("continue_native") is True, harnesses)
        handle = lib.new_session(self.server, "claude", features={"continue_native": True})
        remote = lib.wait_for(lambda: (lambda r: r if r.get("state") == "connected" else None)(self.remote(handle)), 15, what="connected")
        self.assertEqual(remote["wanted"], True)
        self.assertEqual(remote["writer"], "phone")
        self.assertEqual(len(self.calls()), 1)
        self.assertTrue(self.calls()[0].endswith("connect"))
        # an ordinary turn of the phone's still works, and the connection is not asked for again
        handle.end_turn("hello")
        self.assertEqual(len(self.calls()), 1)
        # a turn typed in the Claude app: running, the phone only watches, Stop is not refused
        (self.store / "native-turn.json").write_text(json.dumps({"text": "from the app", "directive": {"chunks": ["a ", "b ", "c ", "d "], "delay": 0.4}}))
        handle.wait_event(lambda e: e["kind"] == "host" and e["event"]["type"] == "native_turn_started", 0, 15, "the app's turn begins")
        snapshot = handle.snapshot()
        self.assertEqual(snapshot["state"], "running")
        self.assertEqual(snapshot["remote_control"]["writer"], "claude")
        status, body = handle.prompt("me too")
        self.assertEqual(status, 409, body)
        self.assertEqual(body.get("code"), "handed_off", body)
        handle.wait_host("native_turn_ended", 0, 20)
        handle.wait_state("idle")
        self.assertEqual(self.remote(handle)["writer"], "phone")
        handle.end_turn("and now me")
        # Off disconnects, after the turn if one runs
        status, body = handle.rpc({"jsonrpc": "2.0", "method": "_phoneagent/remote_control", "params": {"enabled": False}})
        self.assertEqual(status, 202, body)
        lib.wait_for(lambda: self.remote(handle).get("state") == "off", 15, what="off")
        self.assertEqual([c.split()[-1] for c in self.calls()], ["connect", "off"])
        # the session link is in no event, snapshot, transcript or state file
        everything = json.dumps(handle.all_events()) + json.dumps(handle.snapshot()) + json.dumps(handle.transcript())
        for path in pathlib.Path(self.server.dir).rglob("*"):
            if path.is_file() and path.stat().st_size < 4 << 20:
                everything += path.read_text(errors="replace")
        self.assertNotIn(LINK, everything)

    def test_a_task_made_without_it_is_never_connected(self):
        before = len(self.calls())
        handle = lib.new_session(self.server, "claude", features={"continue_native": False})
        self.assertEqual(self.remote(handle).get("state"), "off")
        handle.end_turn("hello")
        self.assertEqual(len(self.calls()), before)


if __name__ == "__main__":
    unittest.main()
