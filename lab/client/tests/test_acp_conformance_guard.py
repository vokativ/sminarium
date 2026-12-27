#!/usr/bin/env python3
"""acp_conformance.py must not touch a backend that is not a disposable test backend, and must clean up only its own sessions
(review round 1, finding S3-02). A tiny HTTP server stands in for the backend and records every request.

    python3 -m unittest discover -s lab/client/tests -p 'test_acp_conformance_guard.py' -v
"""
import http.server
import io
import json
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import acp_conformance  # noqa: E402

TEST_LIMITS = {"live_adapters": 1, "max_sessions": 8, "max_pending": 3, "long_polls": 8, "log_bytes": 65536, "max_frame_bytes": 1 << 20,
               "body_bytes": 8 << 20, "page_bytes": 1 << 20, "wait_max": 25, "idle_park": 2, "pending_ttl": 3, "cancel_grace": 1, "stall": 3,
               "start_timeout": 10, "term_grace": 1}
REAL_LIMITS = dict(TEST_LIMITS, max_sessions=200, max_pending=64, log_bytes=8 << 20, idle_park=300, pending_ttl=86400, cancel_grace=30, stall=1800)
TOKEN = "t" * 40


def entry(name):
    return {"name": name, "available": True, "protocol_version": 1, "agent_capabilities": {}, "recommended_config": {}}


class Backend:
    """GET /v1/acp/harnesses and /v1/acp/sessions, create, attach and delete, recording (method, path) of every request."""

    def __init__(self, harnesses, limits, sessions):
        self.harness_data = {"backend": "vm", "harnesses": [entry(name) for name in harnesses], "limits": limits}
        self.sessions = list(sessions)
        self.requests = []
        self.created = []
        self.delete_status = 200  # what a delete answers (409: the session is not stopped yet)
        backend = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *args):
                pass

            def send_json(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def handle_request(self, method):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                body = json.loads(raw) if raw else None
                path = self.path.split("?")[0]
                backend.requests.append((method, path))
                if method == "GET" and path == "/v1/acp/harnesses":
                    self.send_json(200, backend.harness_data)
                elif method == "GET" and path == "/v1/acp/sessions":
                    self.send_json(200, {"sessions": backend.sessions})
                elif method == "POST" and path == "/v1/acp/sessions":
                    backend.created.append(body)
                    self.send_json(201, {"id": "0123456789abcdef"})
                elif method == "POST" and path.endswith("/attach"):
                    self.send_json(200, {})
                elif method == "POST" and path.endswith("/delete"):
                    session_id = path.split("/")[-2]
                    if backend.delete_status != 200:
                        self.send_json(backend.delete_status, {"code": "not_stopped"})
                        return
                    backend.sessions = [s for s in backend.sessions if s["id"] != session_id]
                    self.send_json(200, {"id": session_id, "deleted": True})
                else:
                    self.send_json(200, {})

            def do_GET(self):
                self.handle_request("GET")

            def do_POST(self):
                self.handle_request("POST")

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def mutations(self):
        return [r for r in self.requests if r[0] != "GET"]


def session(number, harness, title):
    return {"id": "%016x" % number, "harness": harness, "title": title, "state": "idle"}


class Guard(unittest.TestCase):
    def backend(self, harnesses, limits, sessions=()):
        backend = Backend(harnesses, limits, sessions)
        self.addCleanup(backend.close)
        return backend

    def test_a_backend_that_is_not_in_test_mode_is_refused_before_anything_is_changed(self):
        # The old run listed every session and deleted it before it looked at the harness list (and --only skipped that look).
        real = self.backend(["codex", "claude", "omp"], REAL_LIMITS, [session(1, "omp", "my real work"), session(2, "codex", "x")])
        for only in (None, ["auth"], ["harnesses_listed"]):
            with self.subTest(only=only):
                context = acp_conformance.Context(real.url, TOKEN)
                with self.assertRaises(acp_conformance.NotATestBackend) as caught:
                    acp_conformance.run(context, only=only)
                self.assertIn("nothing was changed", str(caught.exception))
        self.assertEqual(real.mutations(), [], "no create, attach or delete may reach a backend that is not a test backend")
        self.assertNotIn(("GET", "/v1/acp/sessions"), real.requests, "not even the session list is read")
        self.assertEqual(len(real.sessions), 2)

    def test_a_backend_with_the_test_harness_but_the_real_timers_is_refused_too(self):
        backend = self.backend(["test-acp", "codex"], REAL_LIMITS, [session(1, "test-acp", acp_conformance.MARK + " old")])
        with self.assertRaises(acp_conformance.NotATestBackend):
            acp_conformance.run(acp_conformance.Context(backend.url, TOKEN), only=["auth"])
        self.assertEqual(backend.mutations(), [])

    def test_an_unreadable_harness_list_is_refused_without_a_change(self):
        backend = self.backend(["test-acp"], TEST_LIMITS)
        backend.harness_data = {"harnesses": "not a list"}
        with self.assertRaises(acp_conformance.NotATestBackend):
            acp_conformance.run(acp_conformance.Context(backend.url, TOKEN))
        self.assertEqual(backend.mutations(), [])

    def test_the_command_line_exits_2_with_a_plain_message_and_changes_nothing(self):
        real = self.backend(["codex"], REAL_LIMITS, [session(1, "codex", "mine")])
        with tempfile.TemporaryDirectory() as tmp:
            token_file = pathlib.Path(tmp, "token")
            token_file.write_text(TOKEN + "\n")
            err = io.StringIO()
            with mock.patch.object(sys, "argv", ["acp_conformance.py", "--url", real.url, "--token-file", str(token_file), "--only", "auth"]), \
                    mock.patch("sys.stderr", err):
                code = acp_conformance.main()
        self.assertEqual(code, 2)
        self.assertIn("test mode", err.getvalue())
        self.assertEqual(real.mutations(), [])

    def test_the_clean_up_deletes_only_this_suites_test_sessions(self):
        mark = acp_conformance.MARK
        backend = self.backend(["test-acp", "test-acp-stuck", "omp"], TEST_LIMITS, [
            session(1, "test-acp", mark + " order"),          # ours: an earlier aborted run
            session(2, "test-acp-stuck", mark),               # ours
            session(3, "test-acp", "somebody's test session"),  # a test harness, but not made by this suite
            session(4, "omp", mark + " but a real harness"),    # carries the mark, is not a test harness
            session(5, "omp", "real work"),
            session(6, "test-acp", None)])
        # no check runs (an `only` that names none); the guard and the clean-up are what is under test
        acp_conformance.run(acp_conformance.Context(backend.url, TOKEN), only=["no_such_check"])
        self.assertEqual(sorted(s["id"] for s in backend.sessions), ["%016x" % n for n in (3, 4, 5, 6)])
        deleted = [path for method, path in backend.requests if method == "POST" and path.endswith("/delete")]
        self.assertEqual(sorted(deleted), sorted("/v1/acp/sessions/%016x/delete" % n for n in (1, 2)))
        attached = [path for method, path in backend.requests if method == "POST" and path.endswith("/attach")]
        self.assertEqual(sorted(attached), sorted("/v1/acp/sessions/%016x/attach" % n for n in (1, 2)), "no foreign session was taken over")

    def test_every_session_the_suite_creates_carries_the_mark(self):
        backend = self.backend(["test-acp"], TEST_LIMITS)
        context = acp_conformance.Context(backend.url, TOKEN)
        context.create()
        context.create(title="order")
        context.create(title="x" * 300)
        titles = [body["title"] for body in backend.created]
        self.assertTrue(all(t.startswith(acp_conformance.MARK) for t in titles), titles)
        self.assertEqual(titles[1], acp_conformance.MARK + " order")
        self.assertLessEqual(len(titles[2]), 120)
        self.assertTrue(acp_conformance.is_ours(session(1, "test-acp-new", titles[1])))
        self.assertFalse(acp_conformance.is_ours(session(1, "codex", titles[1])))
        self.assertFalse(acp_conformance.is_ours(session(1, "test-acp", "order")))

    def run_one_passing_check(self, backend):
        def passing(ctx):
            ctx.create()
        with mock.patch.object(acp_conformance, "CHECKS", [passing]), mock.patch("builtins.print"):
            return acp_conformance.run(acp_conformance.Context(backend.url, TOKEN))

    def test_a_check_whose_session_cannot_be_deleted_does_not_pass_and_the_session_stays_owned(self):
        backend = self.backend(["test-acp"], TEST_LIMITS)
        context = acp_conformance.Context(backend.url, TOKEN)
        context.create()
        backend.delete_status = 409
        left = acp_conformance.clean_up(context)
        self.assertEqual(left, ["0123456789abcdef"])
        self.assertEqual(context.sessions, ["0123456789abcdef"])
        backend.delete_status = 200
        self.assertEqual(acp_conformance.clean_up(context), [])
        self.assertEqual(context.sessions, [])

    def test_a_refused_clean_up_turns_a_passing_check_into_a_failure(self):
        backend = self.backend(["test-acp"], TEST_LIMITS)
        self.assertEqual([r["result"] for r in self.run_one_passing_check(backend)], ["PASS"])
        backend.delete_status = 409
        self.assertEqual([r["result"] for r in self.run_one_passing_check(backend)], ["FAIL"])

    def test_a_clean_up_that_cannot_reach_the_backend_turns_a_passing_check_into_a_failure(self):
        backend = self.backend(["test-acp"], TEST_LIMITS)

        def passing(ctx):
            ctx.create()
            backend.close()  # the backend goes away after the check's own assertions
        with mock.patch.object(acp_conformance, "CHECKS", [passing]), mock.patch("builtins.print"):
            results = acp_conformance.run(acp_conformance.Context(backend.url, TOKEN))
        self.assertEqual([r["result"] for r in results], ["FAIL"])

    def test_the_new_checks_are_registered(self):
        names = [function.__name__ for function in acp_conformance.CHECKS]
        for name in ("revival_model_failure_is_fatal_for_the_prompt", "revival_without_config_options_is_fatal_for_the_prompt",
                     "structured_credential_fields_masked", "title_is_redacted"):
            self.assertEqual(names.count(name), 1, name)


if __name__ == "__main__":
    unittest.main()
