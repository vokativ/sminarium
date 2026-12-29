"""Workstation tests for agentd and agent-lan-guard, with fakes for systemd, iptables and the job process.

Run: python3 -m unittest discover -s lab/linux-vm/agentd/tests
They cover cases that cannot be produced on demand in the VM (a process that survives SIGKILL, a public gateway, a
failing disk). Everything else is tested in the VM itself (see docs/reviews/PR3_REVIEW_TRIAGE.md).
"""
import http.client
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import queue
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent.parent


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


agentd = load("agentd", HERE / "agentd.py")
guard = load("agent_lan_guard", HERE / "agent-lan-guard")


class Done:
    def __init__(self, stdout=""):
        self.returncode, self.stdout, self.stderr = 0, stdout, ""


class Unkillable:
    """A job process that never exits, whatever it is sent (as one stuck in uninterruptible I/O)."""
    pid = 4242

    def __init__(self, *args, **kwargs):
        self.signals = []

    def wait(self, timeout=None):
        if timeout is None:
            threading.Event().wait()  # as Popen.wait() on a process that never exits
        raise subprocess.TimeoutExpired("job", timeout)

    def terminate(self):
        self.signals.append("TERM")

    def kill(self):
        self.signals.append("KILL")


class HarnessModelTest(unittest.TestCase):
    def test_job_models_are_the_suites(self):
        """agentd runs each harness with run_suite.py's cheap TEST_MODELS (owner decision, 18 October 2026), and with
        the same command lines as vm_suite.py. Exception: the Linux VM stays on Vibe 3.0.4 (D91 paused), whose built-in
        alias is mistral-medium-3.5, while the Android app moved to Vibe 3.2.9 (mistral-5-0-nano)."""
        run_suite = load("run_suite", HERE.parent.parent / "android-auth-lab" / "run_suite.py")
        vm_suite = load("vm_suite", HERE.parent / "vm_suite.py")
        for key in ("chatgpt", "claude", "google"):
            self.assertEqual(agentd.TEST_MODELS[key], run_suite.TEST_MODELS[key])
        self.assertEqual(agentd.TEST_MODELS["mistral"], "mistral-medium-3.5")
        self.assertEqual(agentd.TEST_MODELS, vm_suite.TEST_MODELS)
        # The same command lines, except that agy's limit follows the job's timeout (the lab tasks keep 300 s).
        suite = {name: command for name, (_, command) in vm_suite.HARNESSES.items()}
        suite["agy"] = suite["agy"].replace("--print-timeout 300s", '--print-timeout "$PRINT_TIMEOUT"')
        self.assertEqual(agentd.HARNESSES, suite)
        self.assertIn("--auto-approve", agentd.HARNESSES["vibe"])
        self.assertTrue(agentd.HARNESSES["vibe"].endswith(f"--model {agentd.TEST_MODELS['mistral']}"))
        self.assertEqual(set(agentd.HARNESSES), {"codex", "claude", "agy", "pi", "vibe"})
        self.assertEqual(set(agentd.VERSIONS), set(agentd.HARNESSES))
        for name, (_, harness, extras) in run_suite.HARNESSES.items():
            if harness in agentd.acp_broker.PAUSED_HARNESSES:
                continue
            self.assertIn(f"--provider {extras['provider']} " if "provider" in extras else "", agentd.HARNESSES[harness])
            expected_model = agentd.TEST_MODELS["mistral"] if harness == "vibe" else extras["model"]
            self.assertRegex(agentd.HARNESSES[harness], f"(-m|--model) {expected_model}[ \"]|--model {expected_model}$")

    def test_acp_recommended_models_are_the_same_cheap_models(self):
        """docs/ACP.md section 4 `recommended_config`: the model an ACP session starts on is the suite's cheap model of the route
        each harness is tested on, spelled as the adapter offers it (Claude Code's alias `haiku` is its cheapest, the job's
        claude-haiku-5-5; Vibe stays on VM Vibe 3.0.4's built-in mistral-medium-3.5 while D91 is paused)."""
        run_suite = load("run_suite", HERE.parent.parent / "android-auth-lab" / "run_suite.py")
        chatgpt, google = run_suite.TEST_MODELS["chatgpt"], run_suite.TEST_MODELS["google"]
        self.assertEqual(agentd.ACP_RECOMMENDED, {
            "codex": {"model": chatgpt}, "claude": {"model": "haiku", "mode": "default"}, "agy": {"model": google},
            "pi": {"model": f"openai/{chatgpt}"},  # no omp: paused (D65)
            "vibe": {"model": "mistral-medium-3.5"}})
        self.assertIn(agentd.ACP_RECOMMENDED["claude"]["model"], run_suite.TEST_MODELS["claude"])
        self.assertEqual(set(agentd.ACP_RECOMMENDED), set(agentd.acp_broker.ACP_ADAPTERS))


class CreateJobTest(unittest.TestCase):
    def test_a_paused_harness_is_refused_with_a_message_that_says_so(self):
        """Owner decision D65: Oh My Pi is paused, the job API answers it like an unknown harness (a 400), saying why."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agentd, "JOBS", pathlib.Path(tmp)), \
                mock.patch.object(agentd, "jobs", {}), mock.patch.object(agentd, "work_queue", queue.Queue()):
            with self.assertRaisesRegex(ValueError, "omp is paused"):
                agentd.create_job({"harness": "omp", "prompt": "p"})
            with self.assertRaisesRegex(ValueError, "harness and prompt required"):
                agentd.create_job({"harness": "nope", "prompt": "p"})
            self.assertEqual(list(pathlib.Path(tmp).iterdir()), [])

    def test_agy_stops_after_the_jobs_timeout(self):
        """agy's --print-timeout is the job's (clamped) timeout plus 30 s, so the job's own timeout decides. The job's
        run.sh is run with `exec` replaced by `echo`, to show the command line the shell builds."""
        for asked, limit in ((None, "630s"), (330, "360s"), (1, "40s"), (99999, "3630s")):
            request = {"harness": "agy", "prompt": "p", **({} if asked is None else {"timeout": asked})}
            with self.subTest(timeout=asked), tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(agentd, "JOBS", pathlib.Path(tmp)), \
                    mock.patch.object(agentd, "user_ids", lambda: (os.getuid(), os.getgid(), tmp)), \
                    mock.patch.object(agentd, "jobs", {}), mock.patch.object(agentd, "work_queue", queue.Queue()):
                job_id = agentd.create_job(request)
                self.assertEqual(f"{agentd.jobs[job_id]['timeout'] + 30}s", limit)
                script = (pathlib.Path(tmp) / job_id / "run.sh").read_text()
                shown = subprocess.run(["bash", "-c", script.replace("&& exec agy", "&& echo agy")],
                                       capture_output=True, text=True, check=True).stdout
                self.assertIn(f" --print-timeout {limit} ", shown)


class IdempotencyTest(unittest.TestCase):
    """docs/JOB_API.md "Idempotency-Key": the key table, the record in the job's directory, and what the handler answers."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        (self.root / "config").mkdir()
        (self.root / "config" / "token").write_text("0123456789abcdef0123456789abcdef\n")
        self.jobs_dir = self.root / "jobs"
        self.jobs_dir.mkdir()
        self.queue = queue.Queue()
        for patch in (mock.patch.object(agentd, "CONFIG", self.root / "config"), mock.patch.object(agentd, "JOBS", self.jobs_dir),
                      mock.patch.object(agentd, "user_ids", lambda: (os.getuid(), os.getgid(), str(self.root))),
                      mock.patch.object(agentd, "jobs", {}), mock.patch.object(agentd, "keys", {}),
                      mock.patch.object(agentd, "work_queue", self.queue), mock.patch.object(agentd, "guard_blocks_jobs", lambda: None),
                      mock.patch.dict(agentd.HARNESSES, {"test-shell": "sh"})):
            patch.start()
            self.addCleanup(patch.stop)
        self.key = "k" * 16 + "-_" + "Z9"
        self.body = json.dumps({"harness": "test-shell", "prompt": "true"}).encode()

    def serve(self):
        class Quiet(agentd.http.server.ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                pass  # e.g. the reply to a connection the test cut off

        server = Quiet(("127.0.0.1", 0), agentd.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_port

    def post(self, port, key, data, quoted=False):
        headers = {"Authorization": "Bearer 0123456789abcdef0123456789abcdef", "Content-Length": str(len(data))}
        if key is not None:
            headers["Idempotency-Key"] = f'"{key}"' if quoted else key
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        connection.request("POST", "/v1/jobs", data, headers)
        reply = connection.getresponse()
        result = reply.status, json.loads(reply.read())
        connection.close()
        return result

    def test_a_key_is_16_to_64_characters_quoted_or_not(self):
        for value in ("k" * 16, "k" * 64, "Ab0_-" * 4, f'"{"k" * 16}"', f'  {"k" * 16} '):
            with self.subTest(value=value):
                self.assertEqual(agentd.idempotency_key(value), value.strip().strip('"'))
        for value in ("k" * 15, "k" * 65, "k" * 15 + "!", "k" * 15 + " k", '"' + "k" * 16, "k" * 16 + '"', '""', "", "é" * 20):
            with self.subTest(value=value):
                self.assertIsNone(agentd.idempotency_key(value))

    def test_a_claimed_key_is_pending_until_a_job_records_it_or_it_is_released(self):
        self.assertIsNone(agentd.claim_key(self.key))
        self.assertTrue(agentd.claim_key(self.key)["pending"])
        agentd.release_key(self.key)
        self.assertIsNone(agentd.claim_key(self.key))
        agentd.keys[self.key].update(pending=False, id="0123456789abcdef", sha256="x", created=time.time())
        agentd.release_key(self.key)  # a recorded key stays
        self.assertEqual(agentd.claim_key(self.key)["id"], "0123456789abcdef")

    def test_a_record_is_forgotten_after_24_hours(self):
        agentd.keys[self.key] = {"sha256": "x", "id": "0123456789abcdef", "created": time.time() - 24 * 3600, "pending": False}
        self.assertIsNone(agentd.claim_key(self.key))
        self.assertTrue(agentd.keys[self.key]["pending"])

    def test_a_created_job_records_its_key_before_it_is_queued(self):
        agentd.claim_key(self.key)
        job_id = agentd.create_job(json.loads(self.body), self.key, "abc")
        record = self.jobs_dir / job_id / "idempotency"
        self.assertEqual(json.loads(record.read_text()), {"key": self.key, "sha256": "abc", "created": agentd.jobs[job_id]["created"]})
        self.assertEqual(record.stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.jobs_dir / job_id / "idempotency.tmp").exists())
        self.assertEqual(agentd.keys[self.key], {"sha256": "abc", "id": job_id, "created": agentd.jobs[job_id]["created"], "pending": False})
        self.assertEqual(self.queue.get_nowait(), job_id)

    def test_a_job_made_without_a_key_records_none(self):
        job_id = agentd.create_job(json.loads(self.body))
        self.assertFalse((self.jobs_dir / job_id / "idempotency").exists())
        self.assertEqual(agentd.keys, {})

    def test_a_refused_job_leaves_no_directory_and_no_record(self):
        agentd.claim_key(self.key)
        with self.assertRaises(ValueError):
            agentd.create_job({"harness": "test-shell"}, self.key, "abc")
        self.assertEqual(list(self.jobs_dir.iterdir()), [])
        self.assertTrue(agentd.keys[self.key]["pending"])  # the handler releases it

    def test_a_record_that_cannot_be_written_refuses_the_job_with_500(self):
        port = self.serve()
        with mock.patch.object(agentd.os, "replace", side_effect=OSError("disk full")):
            status, reply = self.post(port, self.key, self.body)
        self.assertEqual(status, 500)
        self.assertIn("disk full", reply["error"])
        deadline = time.monotonic() + 5
        while self.key in agentd.keys and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual((list(self.jobs_dir.iterdir()), agentd.jobs, agentd.keys, self.queue.qsize()), ([], {}, {}, 0))
        self.assertEqual(self.post(port, self.key, self.body)[0], 201)  # the key was free again

    def test_load_keys_takes_records_under_24_hours_old_from_job_directories(self):
        now = time.time()

        def record(name, key, age, sha="s", raw=None):
            directory = self.jobs_dir / name
            directory.mkdir()
            (directory / "idempotency").write_text(raw if raw is not None else json.dumps({"key": key, "sha256": sha, "created": now - age}))

        record("0000000000000001", self.key, 3600)
        record("0000000000000002", "o" * 20, 24 * 3600 + 1)
        record("0000000000000003", "n" * 20, 0, raw="{not json")
        record("0000000000000004", "short", 0)
        record("0000000000000005", 7, 0)
        record("not-a-job-dir-name", "m" * 20, 0)
        record("0000000000000006", self.key, 60, sha="newer")  # the same key twice: the younger record
        (self.jobs_dir / "0000000000000007").mkdir()  # a job without a key
        agentd.load_keys()
        self.assertEqual(sorted(agentd.keys), [self.key])
        self.assertEqual({k: v for k, v in agentd.keys[self.key].items() if k != "created"},
                         {"sha256": "newer", "id": "0000000000000006", "pending": False})
        self.assertAlmostEqual(agentd.keys[self.key]["created"], now - 60, delta=1)

    def test_the_handler_replays_refuses_and_leaves_no_second_job(self):
        port = self.serve()
        status, first = self.post(port, self.key, self.body)
        self.assertEqual((status, set(first)), (201, {"id"}))
        for quoted in (False, True):
            self.assertEqual(self.post(port, self.key, self.body, quoted), (200, {"id": first["id"], "replayed": True}))
        for other in (self.body + b" ", json.dumps({"harness": "test-shell", "prompt": "other"}).encode()):
            status, reply = self.post(port, self.key, other)
            self.assertEqual((status, reply), (422, {"error": "that Idempotency-Key was used for a different request"}))
        self.assertEqual(([p.name for p in self.jobs_dir.iterdir()], self.queue.qsize()), ([first["id"]], 1))

    def wait_key_free(self):
        deadline = time.monotonic() + 30  # a ceiling: it ends as soon as the handler thread has run its finally
        while self.key in agentd.keys and time.monotonic() < deadline:
            time.sleep(0.01)

    def test_a_bad_key_or_body_is_400_and_leaves_the_key_free(self):
        port = self.serve()
        for key in ("short", "k" * 65):
            status, reply = self.post(port, key, self.body)
            self.assertEqual(status, 400)
            self.assertIn("Idempotency-Key", reply["error"])
        # agentd replies first and releases the reservation of a request that made no job afterwards (do_POST's finally), so the
        # key is free only once it has left the table; a request sent before that is answered 409 ("ask again"), as documented.
        self.assertEqual(self.post(port, self.key, b'{"harness": "test-shell"}')[0], 400)
        self.wait_key_free()
        self.assertEqual(self.post(port, self.key, b"{not json")[0], 400)
        self.wait_key_free()
        self.assertEqual((list(self.jobs_dir.iterdir()), agentd.keys), ([], {}))
        self.assertEqual(self.post(port, self.key, self.body)[0], 201)
        self.assertEqual(self.post(port, None, self.body)[0], 201)  # no header: as before, a second job
        self.assertEqual(len(list(self.jobs_dir.iterdir())), 2)

    def held_request(self, port):
        """A request with the key whose last 5 body bytes have not been sent; returns once agentd holds the key."""
        held = socket.create_connection(("127.0.0.1", port), timeout=10)
        held.sendall((f"POST /v1/jobs HTTP/1.0\r\nAuthorization: Bearer 0123456789abcdef0123456789abcdef\r\n"
                      f"Idempotency-Key: {self.key}\r\nContent-Length: {len(self.body)}\r\n\r\n").encode() + self.body[:-5])
        deadline = time.monotonic() + 10
        while self.key not in agentd.keys and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIn(self.key, agentd.keys)
        self.addCleanup(held.close)
        return held

    def test_a_key_being_handled_is_409_until_that_request_ends(self):
        port = self.serve()
        held = self.held_request(port)
        self.assertEqual(self.post(port, self.key, self.body)[0], 409)
        self.assertEqual(self.post(port, self.key, b'{"harness": "test-shell", "prompt": "other"}')[0], 409)
        held.sendall(self.body[-5:])
        reply = b""
        while chunk := held.recv(4096):
            reply += chunk
        self.assertIn(b" 201 ", reply.split(b"\r\n")[0])
        self.assertEqual(self.post(port, self.key, self.body)[0], 200)
        self.assertEqual(len(list(self.jobs_dir.iterdir())), 1)

    def test_a_connection_cut_off_mid_body_releases_the_key(self):
        port = self.serve()
        self.held_request(port).close()
        deadline = time.monotonic() + 10
        while self.key in agentd.keys and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual((agentd.keys, list(self.jobs_dir.iterdir())), ({}, []))
        self.assertEqual(self.post(port, self.key, self.body)[0], 201)

    def test_a_cut_short_body_with_valid_json_prefix_is_400_and_leaves_no_record(self):
        """Review F4: declared Content-Length larger than received bytes, but prefix is valid JSON: must return 400 and leave no key or job."""
        port = self.serve()
        valid_prefix = b'{"harness": "test-shell", "prompt": "true"}'
        declared_length = len(valid_prefix) + 20  # declared longer than actually sent
        s = socket.create_connection(("127.0.0.1", port))
        token = (agentd.CONFIG / "token").read_text().strip()
        req = (f"POST /v1/jobs HTTP/1.0\r\nAuthorization: Bearer {token}\r\n"
               f"Idempotency-Key: {self.key}\r\nContent-Type: application/json\r\n"
               f"Content-Length: {declared_length}\r\nConnection: close\r\n\r\n").encode() + valid_prefix
        s.sendall(req)
        s.shutdown(socket.SHUT_WR)
        reply = s.recv(4096)
        s.close()
        self.assertIn(b" 400 ", reply.split(b"\r\n")[0])
        deadline = time.monotonic() + 5
        while self.key in agentd.keys and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(list(self.jobs_dir.iterdir())), 0)
        self.assertNotIn(self.key, agentd.keys)


class RunJobTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        patches = [
            mock.patch.object(agentd, "JOBS", pathlib.Path(self.tmp.name)),
            mock.patch.object(agentd, "TERM_GRACE", 0.2),
            mock.patch.object(agentd, "KILL_GRACE", 0.5),
            mock.patch.object(agentd, "user_ids", lambda: (1001, 1001, "/home/agent")),
            mock.patch.object(agentd, "guard_blocks_jobs", lambda: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def job(self, timeout):
        job_id = "0123456789abcdef"
        (agentd.JOBS / job_id).mkdir()
        agentd.jobs[job_id] = {"id": job_id, "state": "queued", "timeout": timeout, "created": 0}
        return job_id

    def test_timeout_with_unkillable_process_gives_up_and_reports(self):
        """F20: after SIGKILL the runner stops waiting, marks the job failed and lets the queue go on."""
        # The scope never becomes inactive and still holds the process.
        def systemctl(*args, timeout=30):
            return Done("deactivating" if "--property=ActiveState" in args else "/system.slice/x.scope")
        process = Unkillable()
        with mock.patch.object(agentd, "systemctl", systemctl), \
                mock.patch.object(agentd, "scope_processes", lambda unit, timeout=30: [4242]), \
                mock.patch.object(agentd.subprocess, "Popen", lambda *a, **k: process):
            job_id = self.job(timeout=0.1)
            finished = threading.Event()
            threading.Thread(target=lambda: (agentd.run_job(job_id), finished.set()), daemon=True).start()
            self.assertTrue(finished.wait(10), "run_job did not return")
        job = agentd.jobs[job_id]
        self.assertEqual(job["state"], "failed")
        self.assertIn("could not confirm", job["error"])
        self.assertTrue(job["timed_out"])
        self.assertIsNone(job["exit"])
        self.assertEqual(process.signals, ["TERM", "KILL"])
        self.assertIn(job_id, agentd.uncontained)

    def test_abandoned_job_stays_failed_even_if_its_scope_goes_away(self):
        """R3-02: a job that outlived SIGKILL is failed, not "exited", even when the scope is gone by cleanup time."""
        with mock.patch.object(agentd, "systemctl", lambda *a, **k: Done("inactive")), \
                mock.patch.object(agentd, "scope_processes", lambda unit, timeout=30: []), \
                mock.patch.object(agentd.subprocess, "Popen", lambda *a, **k: Unkillable()):
            job_id = self.job(timeout=0.1)
            agentd.run_job(job_id)
        job = agentd.jobs[job_id]
        self.assertEqual(job["state"], "failed")
        self.assertIn("did not exit", job["error"])
        self.assertNotIn(job_id, agentd.uncontained)

    def test_unknown_process_list_is_not_reported_as_zero(self):
        """F04 residual: if the cgroup cannot be read, the stray count is unknown (None), not 0."""
        process = mock.Mock(pid=4242)
        process.wait.return_value = 0
        with mock.patch.object(agentd, "systemctl", lambda *a, **k: Done("inactive")), \
                mock.patch.object(agentd, "scope_processes", mock.Mock(side_effect=[None, [], []])), \
                mock.patch.object(agentd.subprocess, "Popen", lambda *a, **k: process):
            job_id = self.job(timeout=60)
            agentd.run_job(job_id)
        self.assertEqual(agentd.jobs[job_id]["state"], "exited")
        self.assertIsNone(agentd.jobs[job_id]["stray_processes_killed"])


class ScopeTest(unittest.TestCase):
    def test_stop_scope_keeps_to_its_budget(self):
        """R3-01: every systemctl call gets at most the time left, so a stuck scope costs about `wait` seconds."""
        timeouts = []

        def systemctl(*args, timeout=30):
            timeouts.append(timeout)
            return Done("deactivating")
        with mock.patch.object(agentd, "systemctl", systemctl):
            started = agentd.time.monotonic()
            self.assertFalse(agentd.stop_scope("agentd-job-x.scope", wait=2))
            self.assertLess(agentd.time.monotonic() - started, 3.5)
        self.assertTrue(timeouts and max(timeouts) <= 2)

    def test_leftovers_from_a_previous_agentd_stay_listed_until_gone(self):
        """R3-05: a scope that a restart could not stop is listed again, and cleared once it is gone."""
        unit = "agentd-job-00000000000000aa.scope"
        listing = Done(f"{unit} loaded deactivating running agentd job\n")
        with mock.patch.object(agentd, "systemctl", lambda *a, **k: listing), \
                mock.patch.object(agentd, "stop_scope", lambda u, wait=None: False):
            agentd.stop_leftover_scopes()
        self.assertIn("00000000000000aa", agentd.uncontained)
        with mock.patch.object(agentd, "stop_scope", lambda u, wait=None: True):
            agentd.recheck_uncontained()
        self.assertNotIn("00000000000000aa", agentd.uncontained)


class SettingsTest(unittest.TestCase):
    def read_settings(self, content=None):
        """settings() for a fresh config dir, or for one whose settings.json holds `content` (bytes)."""
        with tempfile.TemporaryDirectory() as config, mock.patch.object(agentd, "CONFIG", pathlib.Path(config)), \
                mock.patch.object(agentd, "log", mock.Mock()) as log:
            if content is not None:
                (pathlib.Path(config) / "settings.json").write_bytes(content)
            return agentd.settings(), log

    def test_missing_file_or_no_key_has_the_guard_off(self):
        """D18 (19 October 2026): only a missing settings file, or an object without the key block_lan, means off."""
        for content in (None, b"{}", b'{"block_lan": false}'):
            with self.subTest(content=content):
                self.assertEqual(self.read_settings(content)[0], {"block_lan": False})

    def test_a_boolean_is_used_and_any_other_present_value_turns_the_guard_on(self):
        self.assertEqual(self.read_settings(b'{"block_lan": true}')[0], {"block_lan": True})
        for content in (b'{"block_lan": 1}', b'{"block_lan": 0}', b'{"block_lan": "true"}', b'{"block_lan": "false"}',
                        b'{"block_lan": null}', b'{"block_lan": []}'):
            with self.subTest(content=content):
                result, log = self.read_settings(content)
                self.assertEqual(result, {"block_lan": True})
                self.assertIn("invalid", log.call_args[0][0])

    def test_a_file_that_exists_but_is_not_a_good_object_keeps_the_guard_on(self):
        """The owner may have saved true: an empty, whitespace-only, truncated, corrupt, non-object, undecodable or
        unreadable file errs on the guard-on side, and is logged."""
        for content in (b"", b" \n\t", b"\n", b"{", b'{"block_lan": tr', b"{not json", b"[true]", b"true", b"\xff\xfe"):
            with self.subTest(content=content):
                result, log = self.read_settings(content)
                self.assertEqual(result, {"block_lan": True})
                self.assertIn("unreadable", log.call_args[0][0])
        with tempfile.TemporaryDirectory() as config, mock.patch.object(agentd, "CONFIG", pathlib.Path(config)), \
                mock.patch.object(agentd, "log", mock.Mock()):
            (pathlib.Path(config) / "settings.json").mkdir()  # exists, cannot be read as a file
            self.assertEqual(agentd.settings(), {"block_lan": True})

    def test_save_failure_rolls_the_guard_back(self):
        """F22: if settings.json cannot be written, the live rules are put back and the reply is 500."""
        applied = []
        with tempfile.TemporaryDirectory() as config, \
                mock.patch.object(agentd, "CONFIG", pathlib.Path(config)), \
                mock.patch.object(agentd, "apply_lan_guard", lambda block: applied.append(block)), \
                mock.patch.object(agentd, "save_settings", mock.Mock(side_effect=OSError("disk full"))):
            (pathlib.Path(config) / "settings.json").write_text('{"block_lan": true}')
            server = agentd.http.server.ThreadingHTTPServer(("127.0.0.1", 0), agentd.Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)
            with mock.patch.object(agentd.Handler, "authorized", lambda self: True):
                request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/v1/settings", method="POST",
                                                 data=json.dumps({"block_lan": False}).encode())
                with self.assertRaises(urllib.error.HTTPError) as reply:
                    urllib.request.urlopen(request, timeout=10)
            self.assertEqual(reply.exception.code, 500)
            body = json.loads(reply.exception.read())
            self.assertIn("rolled back", body["error"])
            self.assertEqual(body["settings"], {"block_lan": True})
        self.assertEqual(applied, [False, True])  # switched off, then back on


class AuthTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.object(agentd, "CONFIG", pathlib.Path(self.tmp.name))
        patch.start()
        self.addCleanup(patch.stop)
        server = agentd.http.server.ThreadingHTTPServer(("127.0.0.1", 0), agentd.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/v1/settings"

    def status(self, token_file, header=None):
        if token_file is not None:
            (agentd.CONFIG / "token").write_bytes(token_file)
        request = urllib.request.Request(self.url, headers={} if header is None else {"Authorization": header})
        try:
            with urllib.request.urlopen(request, timeout=10) as reply:
                return reply.status
        except urllib.error.HTTPError as error:
            error.close()
            return error.code

    def test_blank_or_missing_token_authorizes_nobody(self):
        """O1: an empty, whitespace-only, missing or non-text token file gives 503, with or without a header."""
        for name, token_file in (("empty", b""), ("whitespace", b" \n\t\n"), ("missing", None), ("binary", b"\xff\xfe")):
            for header in (None, "", "Bearer ", "Bearer  ", "Bearer x"):
                with self.subTest(name, header=header):
                    (agentd.CONFIG / "token").unlink(missing_ok=True)
                    with mock.patch.object(agentd, "log"):
                        self.assertEqual(self.status(token_file, header), 503)

    def test_correct_token_only(self):
        token = b"0123456789abcdef0123456789abcdef\n"
        self.assertEqual(self.status(token, "Bearer 0123456789abcdef0123456789abcdef"), 200)
        for header in (None, "", "Bearer ", "Bearer 0123456789abcdef", "Bearer é"):
            with self.subTest(header=header):
                self.assertEqual(self.status(token, header), 401)


    def test_malformed_token_file_is_not_logged(self):
        """PR #4 review: a token file that is not valid UTF-8 gives 503, and the log holds neither the token nor its bytes."""
        with mock.patch.object(agentd, "log") as log:
            self.assertEqual(self.status(b"0123456789abcdef0123456789abcdef\xff\n", "Bearer 0123456789abcdef0123456789abcdef"), 503)
        logged = " ".join(str(call) for call in log.call_args_list)
        self.assertIn("UnicodeDecodeError", logged)
        self.assertNotIn("0123456789abcdef", logged)
        self.assertNotIn("xff", logged)


class JobUserTest(unittest.TestCase):
    """Backlog §18: jobs run as a user that cannot become root."""

    def assert_dropped(self, argv):
        """systemd-run … -- setpriv --reuid=1001 … --no-new-privs <command>"""
        tail = argv[argv.index("--") + 1:]
        self.assertEqual(tail[0], "setpriv")
        self.assertIn("--reuid=1001", tail)
        self.assertIn("--regid=1001", tail)
        self.assertIn("--no-new-privs", tail)

    def test_job_runs_as_the_user_with_no_new_privs(self):
        calls = []
        def popen(argv, **kwargs):
            calls.append(argv)
            return mock.Mock(pid=4242, wait=mock.Mock(return_value=0))
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(agentd, "JOBS", pathlib.Path(tmp)), \
                mock.patch.object(agentd, "user_ids", lambda: (1001, 1001, "/home/agent")), \
                mock.patch.object(agentd, "guard_blocks_jobs", lambda: None), \
                mock.patch.object(agentd, "systemctl", lambda *a, **k: Done("inactive")), \
                mock.patch.object(agentd, "scope_processes", lambda unit, timeout=30: []), \
                mock.patch.object(agentd.subprocess, "Popen", popen):
            job_id = "00000000000000ff"
            (agentd.JOBS / job_id).mkdir()
            agentd.jobs[job_id] = {"id": job_id, "state": "queued", "timeout": 60, "created": 0}
            agentd.run_job(job_id)
        self.assertEqual(len(calls), 1)
        self.assert_dropped(calls[0])
        self.assertEqual(agentd.jobs[job_id]["state"], "exited")

    def test_version_probe_runs_as_the_user_with_no_new_privs(self):
        calls = []
        def popen(argv, **kwargs):
            calls.append(argv)
            return mock.Mock(returncode=0, communicate=mock.Mock(return_value=("v1\n", "")))
        with mock.patch.object(agentd, "user_ids", lambda: (1001, 1001, "/home/agent")), \
                mock.patch.object(agentd, "stop_scope", lambda unit, wait=None: True), \
                mock.patch.dict(agentd.versions_cache, {"at": 0.0, "data": None}), \
                mock.patch.object(agentd.subprocess, "Popen", popen):
            versions = agentd.harness_versions(refresh=True)
        self.assertEqual(set(versions.values()), {"v1"})
        self.assertEqual(len(calls), len(agentd.VERSIONS))
        for argv in calls:
            self.assert_dropped(argv)

    def check(self, uid=1001, gid=1001, groups=(1001,), group_ids=None):
        group_ids = {"root": 0, "sudo": 27} if group_ids is None else group_ids
        def getgrnam(name):
            if name not in group_ids:
                raise KeyError(name)
            return mock.Mock(gr_gid=group_ids[name])
        with mock.patch.object(agentd.pwd, "getpwnam", lambda name: mock.Mock(pw_uid=uid, pw_gid=gid)), \
                mock.patch.object(agentd.os, "getgrouplist", lambda name, g: [g, *groups]), \
                mock.patch.object(agentd.grp, "getgrnam", getgrnam):
            return agentd.job_user_problem()

    def test_plain_user_is_accepted(self):
        self.assertIsNone(self.check())
        self.assertIsNone(self.check(group_ids={}))  # a system without a sudo group

    def test_root_or_sudo_group_is_refused(self):
        self.assertIn("is root", self.check(uid=0, gid=0))
        self.assertIn("sudo", self.check(groups=(1001, 27)))
        self.assertIn("root", self.check(gid=0))

    def test_missing_user_is_refused(self):
        with mock.patch.object(agentd.pwd, "getpwnam", mock.Mock(side_effect=KeyError("agent"))):
            self.assertIn("does not exist", agentd.job_user_problem())


class InstallProbeTest(unittest.TestCase):
    """PR #4 review: install.sh's readiness probe carries the token, so it must reach agentd directly even when an
    http_proxy is set. Runs the probe from install.sh against stub servers (never the real port 8765)."""

    def serve(self, hits, reply):
        class Stub(agentd.http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append((self.path, self.headers.get("Authorization")))
                self.send_response(reply(self))
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass
        server = agentd.http.server.ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_port

    def test_probe_ignores_http_proxy(self):
        script = (HERE / "install.sh").read_text()
        probe = script.split("python3 -c '", 1)[1].split("\n' ||", 1)[0]
        self.assertIn("127.0.0.1:8765", probe)
        direct, proxied = [], []
        agent = self.serve(direct, lambda h: 200 if h.headers.get("Authorization") == "Bearer secret-token" else 401)
        proxy = self.serve(proxied, lambda h: 200)
        env = {"PATH": "/usr/bin:/bin", "AGENTD_TOKEN": "secret-token",
               "http_proxy": f"http://127.0.0.1:{proxy}", "HTTP_PROXY": f"http://127.0.0.1:{proxy}"}
        result = subprocess.run(["python3", "-c", probe.replace("127.0.0.1:8765", f"127.0.0.1:{agent}")], env=env, timeout=60)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(proxied, [])
        self.assertEqual(direct, [("/v1/settings", "Bearer secret-token")])

class RulesetTest(unittest.TestCase):
    def rules(self, data, version=4, jumps=(1,)):
        return guard.ruleset(version, True, data, list(jumps)).splitlines()

    def test_public_gateway_gets_only_dns_and_dhcp(self):
        """F21: a gateway outside the private ranges is still rejected after its DNS and DHCP rules."""
        rules = self.rules({"dns": ["1.1.1.1"], "gateways": ["203.0.113.1"], "dhcp": ["203.0.113.1"]})
        gateway = [r for r in rules if "203.0.113.1/32" in r]
        self.assertEqual(gateway, [
            "-A AGENT_LAN -d 203.0.113.1/32 -p udp --dport 53 -j RETURN",
            "-A AGENT_LAN -d 203.0.113.1/32 -p tcp --dport 53 -j RETURN",
            "-A AGENT_LAN -d 203.0.113.1/32 -p udp --sport 68 --dport 67 -j RETURN",
            "-A AGENT_LAN -d 203.0.113.1/32 -j REJECT",
        ])

    def test_public_ipv6_gateway_rejected(self):
        rules = self.rules({"dns": [], "gateways": ["2001:db8::1"], "dhcp": []}, version=6)
        self.assertIn("-A AGENT_LAN -d 2001:db8::1/128 -j REJECT", rules)

    def test_directly_connected_public_networks_rejected(self):
        """O8: a home's global IPv6 /64 the VM is on is rejected (after DNS to a resolver inside it); the internet is not."""
        data = {"dns": ["2001:db8:1::53"], "gateways": ["fe80::1"], "dhcp": [],
                "prefixes": ["203.0.113.0/24", "2001:db8:1::/64"]}
        rules = self.rules(data, version=6)
        self.assertIn("-A AGENT_LAN -d 2001:db8:1::/64 -j REJECT", rules)
        self.assertLess(rules.index("-A AGENT_LAN -d 2001:db8:1::53/128 -p udp --dport 53 -j RETURN"),
                        rules.index("-A AGENT_LAN -d 2001:db8:1::/64 -j REJECT"))
        self.assertNotIn("203.0.113.0/24", "\n".join(rules))
        self.assertEqual([r for r in rules if r.endswith("REJECT") and "-d " not in r], [])  # no catch-all
        self.assertIn("-A AGENT_LAN -d 203.0.113.0/24 -j REJECT", self.rules(data, version=4))

    def test_prefixes_from_routes(self):
        """O8: only kernel/RA/DHCP routes without a gateway, outside the private ranges, count as the VM's networks."""
        routes = {"-4": "default via 10.200.0.220 dev enp0s12 proto dhcp src 10.200.0.5 metric 100\n"
                        "0.0.0.0/1 dev tun0 scope link\n"
                        "10.200.0.0/24 dev enp0s12 proto kernel scope link src 10.200.0.5\n"
                        "198.51.100.0/24 via 10.200.0.220 dev enp0s12 proto dhcp\n"
                        "203.0.113.0/24 dev eth1 proto kernel scope link src 203.0.113.9\n",
                  "-6": "::1 dev lo proto kernel metric 256 pref medium\n"
                        "2001:db8:1::/64 dev enp0s12 proto ra metric 100 expires 86391sec pref medium\n"
                        "2001:db8:2::/48 via fe80::1 dev enp0s12 proto ra metric 100 pref medium\n"
                        "fd00:1::/64 dev enp0s12 proto kernel metric 256 pref medium\n"
                        "fe80::/64 dev enp0s12 proto kernel metric 256 pref medium\n"
                        "unreachable 2001:db8:3::/64 dev lo proto kernel metric 1024\n"
                        "default via fe80::1 dev enp0s12 proto ra metric 100 pref medium\n"}

        def run(argv, stdin=None):
            if argv[:1] != ["ip"]:
                return Done("")
            lines = routes[argv[1]].splitlines(keepends=True)
            return Done("".join(l for l in lines if argv[4:] != ["default"] or l.startswith("default")))
        with mock.patch.object(guard, "run", run):
            found = guard.inputs()
        self.assertEqual(found["prefixes"], ["203.0.113.0/24", "2001:db8:1::/64"])
        self.assertIn("fe80::1", found["gateways"])

    def test_failed_route_query_keeps_the_old_rules(self):
        """PR #4 review: `ip route` exiting nonzero is a failure, not an empty table that drops the prefix rules."""
        class Failed(Done):
            def __init__(self):
                super().__init__("")
                self.returncode, self.stderr = 1, "RTNETLINK answers: Operation not permitted"
        calls = []

        def run(argv, stdin=None):
            calls.append(argv)
            return Failed() if argv[:1] == ["ip"] and argv[4:] != ["default"] else Done("")
        with mock.patch.object(guard, "run", run), self.assertRaisesRegex(guard.Failure, "Operation not permitted"):
            guard.apply(True)
        self.assertFalse([a for a in calls if a[0].endswith("-restore")])  # no rules were replaced

    def test_only_replies_to_connections_opened_to_the_vm(self):
        """F12 residual: a connection the VM itself opened to the LAN is not kept alive by conntrack."""
        rules = self.rules({"dns": [], "gateways": [], "dhcp": []})
        self.assertIn("-A AGENT_LAN -m conntrack --ctstate ESTABLISHED,RELATED --ctdir REPLY -j RETURN", rules)

    def test_jump_moved_first(self):
        """F03 residual: a rule inserted before the jump would bypass the guard; the jump is put back first."""
        rules = self.rules({"dns": [], "gateways": [], "dhcp": []}, jumps=(2,))
        self.assertEqual(rules[2:4], ["-D OUTPUT -j AGENT_LAN", "-I OUTPUT 1 -j AGENT_LAN"])
        self.assertNotIn("-I OUTPUT 1 -j AGENT_LAN", self.rules({"dns": [], "gateways": [], "dhcp": []}))


class GuardTest(unittest.TestCase):
    SAVED = {4: "*filter\n:OUTPUT ACCEPT [0:0]\n-A OUTPUT -d 10.9.9.9/32 -j ACCEPT\n-A OUTPUT -j AGENT_LAN\n"
                "-A AGENT_LAN -d 10.0.0.0/8 -j REJECT\nCOMMIT\n",
             6: "*filter\n:OUTPUT ACCEPT [0:0]\n-A OUTPUT -j AGENT_LAN\nCOMMIT\n"}

    def test_rollback_restores_jump_positions(self):
        """R3-04: IPv6 fails after IPv4 was committed; IPv4's chain and its jump at position 2 are put back."""
        restores = []

        def run(argv, stdin=None):
            if argv[0].endswith("-save"):
                return Done(self.SAVED[6 if argv[0].startswith("ip6") else 4])
            restores.append((argv[0], "--test" in argv, stdin))
            failed = argv[0].startswith("ip6") and "--test" not in argv
            return mock.Mock(returncode=1 if failed else 0, stdout="", stderr="boom" if failed else "")
        data = {"dns": [], "gateways": [], "dhcp": []}
        with mock.patch.object(guard, "run", run), mock.patch.object(guard, "inputs", lambda: data):
            with self.assertRaises(guard.Failure):
                guard.apply(True)
        rollback = [s for name, test, s in restores if name == "iptables-legacy-restore" and not test][-1]
        self.assertIn("-A AGENT_LAN -d 10.0.0.0/8 -j REJECT", rollback)
        self.assertIn("-D OUTPUT -j AGENT_LAN\n-I OUTPUT 2 -j AGENT_LAN", rollback)

    def test_check_fails_when_applied_for_the_other_setting(self):
        """R3-03: after a manual `off`, `check on` reports a difference although the live rules match the file."""
        with tempfile.TemporaryDirectory() as tmp:
            applied = pathlib.Path(tmp) / "applied"
            applied.write_text(json.dumps({"block": False, "rules": {"4": ["x", [1]], "6": ["y", [1]]}}))
            with mock.patch.object(guard, "APPLIED", applied), \
                    mock.patch.object(guard, "snapshot", lambda: {"4": ["x", [1]], "6": ["y", [1]]}):
                for wanted, code in (("on", 3), ("off", 0)):
                    with mock.patch.object(guard.sys, "argv", ["agent-lan-guard", "check", wanted]), \
                            self.assertRaises(SystemExit) as exit_:
                        guard.main()
                    self.assertEqual(exit_.exception.code, code, wanted)


class ForwarderHealthTest(unittest.TestCase):
    """vm_forwarder(): the Terminal app's linux_vm_manager unit, read from a fake cgroup directory (docs/LINUX_VM_MODE.md "The
    forwarder leak"). One real zombie is made so the count reads /proc as it does on the VM."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cgroup = pathlib.Path(tmp.name) / "cg"
        self.cgroup.mkdir()
        self.dropin = pathlib.Path(tmp.name) / "sigchld-ignore.conf"
        for name, value in (("FORWARDER_CGROUP", self.cgroup), ("FORWARDER_DROPIN", self.dropin)):
            patcher = mock.patch.object(agentd, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def fill(self, current, maximum, pids):
        (self.cgroup / "pids.current").write_text(f"{current}\n")
        (self.cgroup / "pids.max").write_text(f"{maximum}\n")
        (self.cgroup / "cgroup.procs").write_text("".join(f"{p}\n" for p in pids))

    def zombie(self):
        child = subprocess.Popen(["true"])
        self.addCleanup(child.wait)
        for _ in range(200):
            stat = pathlib.Path(f"/proc/{child.pid}/stat").read_text().rpartition(")")[2].split()[0]
            if stat == "Z":
                return child.pid
            time.sleep(0.01)
        self.fail("the child did not become a zombie")

    def test_unreadable_outside_the_vm(self):
        self.assertEqual(agentd.vm_forwarder(), {"readable": False})

    def test_counts_zombies_among_the_unit_tasks_and_is_quiet_below_half(self):
        self.fill(3, 4621, [os.getpid(), self.zombie(), 99999999])  # a pid that is gone is skipped
        found = agentd.vm_forwarder()
        self.assertEqual((found["readable"], found["tasks"], found["tasks_max"], found["zombies"]), (True, 3, 4621, 1))
        self.assertFalse(found["mitigation_installed"])
        self.assertIsNone(found["warning"])

    def test_warns_in_plain_words_from_half_of_the_limit_and_names_the_fix(self):
        self.fill(2311, 4621, [self.zombie()])
        warning = agentd.vm_forwarder()["warning"]
        self.assertIn("2311 of 4621", warning)
        self.assertIn("agentd-forwarder-fix install", warning)
        self.fill(2310, 4621, [])
        self.assertIsNone(agentd.vm_forwarder()["warning"])  # 2310 < half of 4621 (2310.5)

    def test_installed_but_not_running_says_restart(self):
        self.dropin.write_text("[Service]\n")
        self.fill(4000, 4621, [])
        found = agentd.vm_forwarder()
        self.assertTrue(found["mitigation_installed"])
        self.assertIn("installed but not running yet", found["warning"])
        self.assertNotIn("install, then", found["warning"])

    def test_no_limit_means_no_warning(self):
        self.fill(5000, "max", [])
        found = agentd.vm_forwarder()
        self.assertIsNone(found["tasks_max"])
        self.assertIsNone(found["warning"])


if __name__ == "__main__":
    unittest.main()
