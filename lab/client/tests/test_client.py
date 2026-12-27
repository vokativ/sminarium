"""Workstation tests for the job-API client: the conformance checks against agentd.py run on this machine in test
mode (tests/workstation_agentd.py), agentd's LAN-guard failure paths, and the client's own safety rules against a
stub server.

Run: python3 -m unittest discover -s lab/client/tests -v      (about two minutes; needs a systemd user manager)
"""
import hashlib
import http.server
import io
import json
import os
import pathlib
import secrets
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import conformance  # noqa: E402
import jobclient  # noqa: E402
import workstation_agentd  # noqa: E402
from jobclient import ApiError, JobClient, complete_tar  # noqa: E402


class AgentdTest(unittest.TestCase):
    """agentd.py, unchanged, on 127.0.0.1 with a fresh token, state directory and fake LAN guard."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = pathlib.Path(cls.tmp.name)
        (cls.root / "config").mkdir()
        (cls.root / "config" / "token").write_text(secrets.token_hex(24) + "\n")
        cls.stderr = open(cls.root / "agentd.log", "w")
        cls.launch()

    @classmethod
    def launch(cls):
        """Start agentd on the state directory; a restart on the same one after stop()."""
        cls.server = subprocess.Popen([sys.executable, str(HERE / "workstation_agentd.py"), str(cls.root)],
                                      stdout=subprocess.PIPE, stderr=cls.stderr, text=True)
        words = cls.server.stdout.readline().split()  # "listening on PORT units PREFIX"
        if len(words) != 5:
            cls.tearDownClass()
            raise RuntimeError("workstation agentd did not start: " + (cls.root / "agentd.log").read_text())
        cls.port, cls.units = int(words[2]), words[4]
        cls.client = JobClient(f"http://127.0.0.1:{cls.port}", token_file=str(cls.root / "config" / "token"))

    @classmethod
    def stop(cls):
        cls.server.terminate()
        code = cls.server.wait(timeout=60)
        cls.server.stdout.close()
        if code != 0:  # the launcher exits 1 when it cannot confirm its scopes stopped
            raise RuntimeError(f"workstation agentd exited {code}:\n{(cls.root / 'agentd.log').read_text()[-2000:]}")

    @classmethod
    def tearDownClass(cls):
        if cls.server.poll() is None:
            cls.stop()
        cls.stderr.close()
        cls.tmp.cleanup()

    def log(self):
        return (self.root / "agentd.log").read_text()

    def guard_fails(self, code):
        failure = self.root / "guard" / "fail"
        if code is None:
            failure.unlink(missing_ok=True)
        else:
            failure.write_text(str(code))

    def scopes(self):
        return list_scopes(self.units)


def list_scopes(prefix, run=subprocess.run):
    """Units of the user manager whose names start with prefix; raises if they cannot be listed (an empty answer
    from a failed query is not proof that nothing is left)."""
    listed = run(["systemctl", "--user", "list-units", "--all", "--plain", "--no-legend", prefix + "*"],
                 capture_output=True, text=True, timeout=30)
    if listed.returncode != 0:
        raise RuntimeError(f"systemctl --user list-units failed (exit {listed.returncode}): {listed.stderr.strip()}")
    return [line.split()[0] for line in listed.stdout.splitlines() if line.strip()]


def _conformance_test(name):
    def test(self):
        [result] = conformance.run(conformance.Context(self.client, toggle_settings=True), only=[name])
        self.assertEqual(result["result"], "PASS", f"{result['detail']}\n--- agentd log:\n{self.log()}")
    test.__doc__ = getattr(conformance, name).__doc__
    return test


class ConformanceTest(AgentdTest):
    def test_failed_check_leaves_no_job_behind(self):
        """A check that fails with a job running and one queued: run() cancels both before the next check."""
        submitted = []

        def failing(ctx):
            submitted.extend([ctx.client.submit("test-shell", "sleep 300"), ctx.client.submit("test-shell", "sleep 300")])
            conformance.expect(False, "deliberate failure")

        with mock.patch.object(conformance, "CHECKS", [failing]):
            [result] = conformance.run(conformance.Context(self.client))
        self.assertEqual(result["result"], "FAIL")
        self.assertEqual([self.client.job(j)["state"] for j in submitted], ["cancelled", "cancelled"])

    def test_zz_no_scope_outlives_its_job(self):
        """Run last (names sort): every job and probe scope is gone once its job is over."""
        deadline = time.monotonic() + 20
        while self.scopes() and time.monotonic() < deadline:
            time.sleep(1)
        self.assertEqual(self.scopes(), [])


for _check in conformance.CHECKS:
    setattr(ConformanceTest, f"test_{_check.__name__}", _conformance_test(_check.__name__))


class RestartTest(AgentdTest):
    def test_keys_survive_a_restart_but_their_jobs_do_not(self):
        """docs/JOB_API.md: a restart keeps the Idempotency-Keys under 24 hours old (a replay answers with the old id and
        "replayed": true, and makes no job), the job is unknown (404), and an older record is forgotten."""
        c = conformance.Tracked(self.client)
        key = secrets.token_urlsafe(16)
        body = json.dumps({"harness": "test-shell", "prompt": "echo once >> ran", "timeout": 60}).encode()
        status, made = conformance.keyed_post(c, key, body)
        self.assertEqual(status, 201)
        self.assertEqual(self.client.wait(made["id"], limit=60)["state"], "exited")
        record = self.root / "state" / "jobs" / made["id"] / "idempotency"
        self.assertEqual(json.loads(record.read_text())["sha256"], hashlib.sha256(body).hexdigest())
        self.assertEqual(oct(record.stat().st_mode & 0o777), "0o600")
        bad = self.root / "state" / "jobs" / "0123456789abcdef"  # a damaged record is no reason not to start
        bad.mkdir()
        (bad / "idempotency").write_text("{not json")

        self.stop()
        self.launch()
        c = conformance.Tracked(self.client)
        for sent in (key, '"' + key + '"'):
            self.assertEqual(conformance.keyed_post(c, sent, body), (200, {"id": made["id"], "replayed": True}))
        status, reply = conformance.keyed_post(c, key, body + b" ")
        self.assertEqual(status, 422, reply)
        with self.assertRaises(ApiError) as unknown:
            self.client.job(made["id"])
        self.assertEqual(unknown.exception.status, 404)  # unknown, never run again
        self.assertEqual(sorted(os.listdir(self.root / "state" / "jobs")), sorted([made["id"], "0123456789abcdef"]))
        self.assertEqual((self.root / "state" / "jobs" / made["id"] / "work" / "ran").read_text(), "once\n")

        self.stop()  # the record is now 25 hours old: the key is forgotten
        old = json.loads(record.read_text())
        old["created"] -= 25 * 3600
        record.write_text(json.dumps(old))
        self.launch()
        c = conformance.Tracked(self.client)
        status, again = conformance.keyed_post(c, key, body)
        self.assertEqual(status, 201, again)
        self.assertNotEqual(again["id"], made["id"])
        self.assertEqual(self.client.wait(again["id"], limit=60)["state"], "exited")


class DefaultSettingsTest(AgentdTest):
    def test_fresh_config_has_the_guard_off_and_jobs_run(self):
        """D18: with no settings.json the LAN guard is off, and jobs are accepted without turning it on."""
        self.assertEqual(self.client.settings(), {"block_lan": False})
        self.assertEqual(self.client.health()["lan_guard"]["state"], "off")
        self.assertEqual(self.client.wait(self.client.submit("test-shell", "true"), limit=30)["state"], "exited")


class GuardFailureTest(AgentdTest):
    def setUp(self):
        self.client.set_settings(True)  # these tests are about the guard when it is on

    def tearDown(self):
        self.guard_fails(None)
        self.client.set_settings(True)

    def test_failed_change_keeps_setting_and_rules(self):
        """Guard exit 1 (old rules kept): 500, the setting is not saved, the guard stays on, jobs still run."""
        self.guard_fails(1)
        with self.assertRaises(ApiError) as caught:
            self.client.set_settings(False)
        self.assertEqual(caught.exception.status, 500)
        self.assertEqual(caught.exception.body["settings"], {"block_lan": True})
        self.assertEqual(self.client.settings(), {"block_lan": True})
        health = self.client.health()
        self.assertEqual(health["lan_guard"]["state"], "on")
        self.assertIn("fake guard failure", health["lan_guard"]["error"])
        self.assertEqual(self.client.wait(self.client.submit("test-shell", "true"), limit=30)["state"], "exited")

    def test_unknown_rules_refuse_jobs_until_reapplied(self):
        """Guard exit 2 (rules unknown) while LAN protection is on: jobs get 503 until the guard is applied again."""
        self.guard_fails(2)
        with self.assertRaises(ApiError):
            self.client.set_settings(False)
        self.assertEqual(self.client.health()["lan_guard"]["state"], "unknown")
        with self.assertRaises(ApiError) as caught:
            self.client.submit("test-shell", "true")
        self.assertEqual(caught.exception.status, 503)
        self.guard_fails(None)
        self.assertEqual(self.client.set_settings(True), {"block_lan": True})
        self.assertEqual(self.client.wait(self.client.submit("test-shell", "true"), limit=30)["state"], "exited")


class Recorder(http.server.BaseHTTPRequestHandler):
    """Stub server: replies from self.server.replies[path] = (status, headers, body[, delay[, seconds per byte]])
    and records each request."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.seen.append((self.command, self.path, self.headers.get("Authorization")))
        entry = self.server.replies.get(self.path, (404, {}, b'{"error": "not found"}'))
        if callable(entry):  # a scripted reply writes to the socket itself
            return entry(self)
        status, headers, body, *timing = entry
        delay, trickle = (list(timing) + [0, 0])[:2]
        time.sleep(delay)
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        if "Content-Length" not in headers:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not trickle:
            self.wfile.write(body)
        for i in range(len(body) if trickle else 0):
            self.wfile.write(body[i:i + 1])
            self.wfile.flush()
            time.sleep(trickle)

    do_POST = do_GET


class ClientTest(unittest.TestCase):
    TOKEN = "stub-token-" + secrets.token_hex(8)

    def stub(self, replies=None):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
        server.replies, server.seen = replies or {}, []
        server.handle_error = lambda request, address: None  # a client that gave up waiting breaks the pipe
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, f"http://127.0.0.1:{server.server_address[1]}"

    def test_only_loopback_http_without_override(self):
        for url in ("http://192.168.1.20:8765", "http://example.com:8765", "https://127.0.0.1:8765",
                    "http://127.0.0.1:8765/v1", "ftp://127.0.0.1"):
            with self.assertRaises(ValueError, msg=url):
                JobClient(url, token=self.TOKEN)
        for url in ("http://127.0.0.1:8765", "http://localhost:1/", "http://[::1]:8765", "http://127.0.0.2:9"):
            JobClient(url, token=self.TOKEN)
        JobClient("http://192.168.1.20:8765", token=self.TOKEN, allow_remote=True)

    def test_token_file_must_hold_a_token(self):
        with tempfile.NamedTemporaryFile("w") as handle:
            handle.write("\n")
            handle.flush()
            with self.assertRaises(ValueError):
                JobClient(token_file=handle.name)

    def test_token_never_in_repr_or_errors(self):
        server, url = self.stub({"/v1/health": (401, {}, b'{"error": "unauthorized"}')})
        client = JobClient(url, token=self.TOKEN)
        with self.assertRaises(ApiError) as caught:
            client.health()
        self.assertEqual(caught.exception.status, 401)
        for text in (repr(client), str(caught.exception), repr(caught.exception.body)):
            self.assertNotIn(self.TOKEN, text)
        self.assertEqual(server.seen, [("GET", "/v1/health", "Bearer " + self.TOKEN)])

    def test_redirect_is_not_followed(self):
        """urllib would resend the Authorization header to the redirect's target."""
        elsewhere, other = self.stub({"/": (200, {}, b"{}")})
        server, url = self.stub({"/v1/health": (302, {"Location": other + "/"}, b"")})
        with self.assertRaises(ApiError) as caught:
            JobClient(url, token=self.TOKEN).health()
        self.assertEqual(caught.exception.status, 302)
        self.assertEqual(elsewhere.seen, [])

    def test_proxy_variables_are_ignored(self):
        proxy, proxy_url = self.stub()
        server, url = self.stub({"/v1/settings": (200, {}, b'{"block_lan": true}')})
        with mock.patch.dict(os.environ, {"http_proxy": proxy_url, "HTTP_PROXY": proxy_url, "no_proxy": "",
                                          "NO_PROXY": ""}):
            self.assertEqual(JobClient(url, token=self.TOKEN).settings(), {"block_lan": True})
        self.assertEqual(proxy.seen, [])
        self.assertEqual(len(server.seen), 1)

    def test_job_ids_are_checked_before_use(self):
        server, url = self.stub()
        client = JobClient(url, token=self.TOKEN)
        for bad in ("../settings", "0123456789ABCDEF", "0123456789abcde", "", None):
            with self.assertRaises(ValueError):
                client.job(bad)
        self.assertEqual(server.seen, [])

    def test_submit_rejects_a_reply_without_a_job_id(self):
        server, url = self.stub({"/v1/jobs": (201, {}, b'{"id": "../../v1/settings"}')})
        with self.assertRaises(ValueError):
            JobClient(url, token=self.TOKEN).submit("test-shell", "true")

    def test_cut_tar_stream_is_an_error_and_leaves_no_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = pathlib.Path(tmp, "src")
            source.mkdir()
            (source / "a").write_bytes(os.urandom(3000))
            (source / "b").write_bytes(b"b")
            with tarfile.open(pathlib.Path(tmp, "full.tar"), "w") as tar:
                tar.add(source, ".")
            full = pathlib.Path(tmp, "full.tar").read_bytes()
            with tarfile.open(pathlib.Path(tmp, "full.tar")) as tar:
                last = tar.getmembers()[-1]
            end = last.offset_data + -(-last.size // 512) * 512  # where the end-of-archive marker starts
            job = "0123456789abcdef"
            for cut, complete in ((len(full), True), (end + 1024, True), (end + 512, False), (end, False),
                                  (600, False), (2000, False), (0, False)):
                server, url = self.stub({f"/v1/jobs/{job}/files": (200, {"Content-Type": "application/x-tar"},
                                                                   full[:cut])})
                out = pathlib.Path(tmp, f"out-{cut}.tar")
                pathlib.Path(tmp, "cut.tar").write_bytes(full[:cut])
                self.assertEqual(complete_tar(pathlib.Path(tmp, "cut.tar")), complete, cut)
                if complete:
                    JobClient(url, token=self.TOKEN).download(job, out)
                    self.assertEqual(out.read_bytes(), full[:cut])
                else:
                    with self.assertRaises(ApiError):
                        JobClient(url, token=self.TOKEN).download(job, out)
                    self.assertFalse(out.exists())
                self.assertEqual(list(pathlib.Path(tmp).glob("*.part")), [], "a staging file was left behind")

    def test_download_touches_no_other_file(self):
        """A file already at the old fixed staging name (out.tar.part), or a link there, is left alone."""
        job = "0123456789abcdef"
        with tempfile.TemporaryDirectory() as tmp:
            victim = pathlib.Path(tmp, "victim")
            victim.write_text("keep")
            pathlib.Path(tmp, "out.tar.part").symlink_to(victim)
            server, url = self.stub({f"/v1/jobs/{job}/files": (500, {}, b'{"error": "boom"}')})
            with self.assertRaises(ApiError):
                JobClient(url, token=self.TOKEN).download(job, pathlib.Path(tmp, "out.tar"))
            self.assertTrue(pathlib.Path(tmp, "out.tar.part").is_symlink())
            self.assertEqual(victim.read_text(), "keep")
            self.assertEqual(sorted(p.name for p in pathlib.Path(tmp).iterdir()), ["out.tar.part", "victim"])

    def test_wait_keeps_to_its_limit(self):
        """No server holds wait() past its limit: one that keeps answering "running", one that stalls before its
        headers, and one that trickles a final record a byte every 0.2 s (each read is within the socket timeout)."""
        job = "0123456789abcdef"
        running = json.dumps({"id": job, "state": "running"}).encode()
        exited = json.dumps({"id": job, "state": "exited", "exit": 0}).encode()
        for body, delay, trickle in ((running, 0, 0), (running, 5, 0), (exited, 0, 0.2)):
            server, url = self.stub({f"/v1/jobs/{job}": (200, {}, body, delay, trickle)})
            start = time.monotonic()
            with self.assertRaises(TimeoutError):
                JobClient(url, token=self.TOKEN).wait(job, limit=1.5, poll=1)
            self.assertLess(time.monotonic() - start, 3, f"server delay {delay}, trickle {trickle}")

    def test_settings_are_restored_even_if_reads_fail(self):
        """--toggle-settings: protection switched off, then GET /v1/settings breaks; the check still POSTs the
        original value back, and says so loudly if that fails too."""
        class Flaky:
            def __init__(self, restore_works):
                self.reads, self.posts, self.restore_works = 0, [], restore_works

            def settings(self):
                self.reads += 1
                if self.reads > 1:
                    raise ApiError(None, "reads broke")
                return {"block_lan": True}

            def health(self):
                return {"lan_guard": {"state": "on"}}

            def set_settings(self, value):
                if self.posts and not self.restore_works:
                    raise ApiError(500, "posts broke")
                self.posts.append(value)
                return {"block_lan": value}

        flaky = Flaky(restore_works=True)
        with self.assertRaises(ApiError):
            conformance.settings(conformance.Context(flaky, toggle_settings=True))
        self.assertEqual(flaky.posts, [False, True])
        flaky = Flaky(restore_works=False)
        with self.assertRaisesRegex(AssertionError, "NOT restored"):
            conformance.settings(conformance.Context(flaky, toggle_settings=True))

    def test_fixture_output_counts_only_if_the_job_succeeded(self):
        """Right files from a job that ended failed (agentd: processes not confirmed stopped) are not a PASS, and
        clean_up reports a submitted job that ended failed."""
        job = "0123456789abcdef"

        class FailedJobs:
            url, submitted = "http://127.0.0.1:1", []

            def submit(self, *args, **kwargs):
                self.submitted.append(job)
                return job

            def job(self, job_id, **kwargs):
                return {"id": job_id, "state": "failed", "error": "could not confirm that the job's processes stopped"}

            wait = lambda self, job_id, **kwargs: self.job(job_id)

            def download(self, *args):
                raise AssertionError("files were read although the job failed")

        for check in (conformance.files_archive, conformance.log_tail, conformance.stray_processes):
            with self.assertRaisesRegex(AssertionError, "did not exit cleanly", msg=check.__name__):
                check(conformance.Context(FailedJobs()))
        tracked = conformance.Tracked(FailedJobs())
        tracked.submit("test-shell", "true")
        self.assertEqual(conformance.clean_up(tracked), ([], [job]))

    def test_downloads_are_bounded(self):
        """An agent can fill its work directory with anything: /files is bounded in size and time, and a reply cut
        short is an ApiError like a refused connection."""
        job = "0123456789abcdef"
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as tar:
            for i in range(5):
                info = tarfile.TarInfo(f"f{i}")
                info.size = 2000
                tar.addfile(info, io.BytesIO(b"x" * 2000))
        archive = buffer.getvalue()
        path = f"/v1/jobs/{job}/files"
        tar_type = {"Content-Type": "application/x-tar"}
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp, "out.tar")
            server, url = self.stub({path: (200, tar_type, archive)})
            with self.assertRaisesRegex(ApiError, "larger than"):
                JobClient(url, token=self.TOKEN).download(job, out, max_bytes=len(archive) - 1)
            server, url = self.stub({path: (200, tar_type, archive[:2048], 0, 0.01)})
            start = time.monotonic()
            with self.assertRaises(TimeoutError):
                JobClient(url, token=self.TOKEN).download(job, out, limit=1)
            self.assertLess(time.monotonic() - start, 3)
            server, url = self.stub({path: (200, {**tar_type, "Content-Length": str(len(archive))}, archive[:1000])})
            with self.assertRaisesRegex(ApiError, "while reading"):
                JobClient(url, token=self.TOKEN).download(job, out)
            server, url = self.stub({f"/v1/jobs/{job}": (200, {"Content-Length": "500"}, b'{"id": ')})
            with self.assertRaises(ApiError):
                JobClient(url, token=self.TOKEN).job(job)
            self.assertFalse(out.exists())
            self.assertEqual(list(pathlib.Path(tmp).iterdir()), [])

    def test_auth_probes_follow_no_redirect(self):
        """A server that redirects only the real token under another scheme must not get it sent elsewhere."""
        token, job = "real-" + secrets.token_hex(8), "0123456789abcdef"
        elsewhere, other = self.stub()

        def server(handler):
            if handler.headers.get("Authorization", "") in ("Basic " + token, "Token " + token):
                handler.send_response(302)
                handler.send_header("Location", other + "/login")
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
            body = b'{"error": "unauthorized"}'
            handler.send_response(401)
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)

        paths = ["/v1/health", "/v1/settings", "/v1/jobs", f"/v1/jobs/{job}", f"/v1/jobs/{job}/files",
                 f"/v1/jobs/{job}/cancel", "/v1/jobs/0123456789abcdef"]
        probed, url = self.stub({path: server for path in paths})
        with self.assertRaisesRegex(AssertionError, "HTTP 302"):
            conformance.unauthorized(url, job, token)
        self.assertEqual(elsewhere.seen, [])

    def test_error_replies_keep_to_the_deadline_and_size(self):
        """An error status is read with the same bounds as a success: trickled, oversized and cut short."""
        job = "0123456789abcdef"
        error = json.dumps({"error": "busy " + "x" * 60}).encode()
        server, url = self.stub({f"/v1/jobs/{job}": (503, {}, error, 0, 0.2)})
        start = time.monotonic()
        with self.assertRaises(TimeoutError):
            JobClient(url, token=self.TOKEN).wait(job, limit=1.5)
        self.assertLess(time.monotonic() - start, 3)
        server, url = self.stub({f"/v1/jobs/{job}": (503, {}, error)})
        with mock.patch.object(jobclient, "MAX_JSON", 20), self.assertRaisesRegex(ApiError, "unreadable") as caught:
            JobClient(url, token=self.TOKEN).job(job)
        self.assertEqual(caught.exception.status, 503)
        server, url = self.stub({f"/v1/jobs/{job}": (503, {"Content-Length": "500"}, error)})
        with self.assertRaisesRegex(ApiError, "unreadable") as caught:
            JobClient(url, token=self.TOKEN).job(job)
        self.assertEqual(caught.exception.status, 503)

    def test_stalls_and_trickled_headers_end_at_the_deadline(self):
        """Headers trickled a byte at a time, a body that stops after its headers, and a status reply that stalls
        after a late first chunk: each ends within about a second of the limit, not at a socket timeout."""
        job = "0123456789abcdef"

        def trickled_headers(handler):
            for byte in b"HTTP/1.0 200 OK\r\nContent-Type: application/json\r\nX-Slow: " + b"y" * 200:
                handler.wfile.write(bytes([byte]))
                handler.wfile.flush()
                time.sleep(0.05)

        def stalled_body(kind, late):
            def reply(handler):
                handler.send_response(200)
                handler.send_header("Content-Type", kind)
                handler.send_header("Content-Length", "1000")
                handler.end_headers()
                handler.wfile.flush()
                time.sleep(late)
                handler.wfile.write(b'{"id": "0123')
                handler.wfile.flush()
                time.sleep(30)
            return reply

        for name, entry, run in (
                ("trickled headers", trickled_headers, lambda c: c.wait(job, limit=1.5)),
                ("download stall", stalled_body("application/x-tar", 0), lambda c: c.download(job, out, limit=1)),
                ("late chunk then stall", stalled_body("application/json", 1.2), lambda c: c.wait(job, limit=1.5))):
            with tempfile.TemporaryDirectory() as tmp:
                out = pathlib.Path(tmp, "out.tar")
                server, url = self.stub({f"/v1/jobs/{job}": entry, f"/v1/jobs/{job}/files": entry})
                start = time.monotonic()
                with self.assertRaises(TimeoutError, msg=name):
                    run(JobClient(url, token=self.TOKEN))
                self.assertLess(time.monotonic() - start, 2.5, name)
                self.assertEqual(list(pathlib.Path(tmp).iterdir()), [], name)

    def test_completeness_walk_reads_bounded_extension_records(self):
        """The completeness walk reads extension records itself: a huge PAX record, a huge GNU long name and a chain
        of long-name records are refused without being read whole (and without tarfile); ordinary PAX and GNU
        archives, with long names and a PAX size= record, are complete; a cut inside a long-name record is not."""
        def archive(fmt, members):
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w", format=fmt) as tar:
                for info, data in members:
                    tar.addfile(info, io.BytesIO(data))
            return buffer.getvalue()

        def member(name, data=b"", **pax):
            info = tarfile.TarInfo(name)
            info.size, info.pax_headers = len(data), pax
            return info, data

        huge_pax = archive(tarfile.PAX_FORMAT, [member("small", comment="c" * (jobclient.MAX_EXTENSION + 1))])
        huge_name = archive(tarfile.GNU_FORMAT, [member("n" * (jobclient.MAX_EXTENSION + 1))])
        one_long = archive(tarfile.GNU_FORMAT, [member("dir/" * 150 + "f", b"data")])
        record = one_long[:512 + 1024]  # the ././@LongLink header and its 600-byte name, padded to 1024
        chained = record * (jobclient.MAX_EXTENSION_CHAIN + 1) + one_long[512 + 1024:]
        normal = [archive(tarfile.PAX_FORMAT, [member("é/" + "p/" * 100 + "f", b"pax data", comment="ok")]),
                  one_long, archive(tarfile.PAX_FORMAT, [member("sized", b"12345", size="5")])]
        with tempfile.TemporaryDirectory() as tmp:
            for name, data in (("huge-pax", huge_pax), ("huge-name", huge_name), ("chained", chained)):
                path = pathlib.Path(tmp, name + ".tar")
                path.write_bytes(data)
                with mock.patch.object(tarfile.TarFile, "next", side_effect=AssertionError("tarfile parsed it")):
                    with self.assertRaisesRegex(ValueError, "extension header over the limit", msg=name):
                        complete_tar(path)
            for i, data in enumerate(normal):
                path = pathlib.Path(tmp, f"normal-{i}.tar")
                path.write_bytes(data)
                self.assertTrue(complete_tar(path), i)
            path = pathlib.Path(tmp, "cut.tar")
            path.write_bytes(one_long[:700])  # inside the long-name record
            self.assertFalse(complete_tar(path))

    def test_completeness_walk_takes_only_work_directory_forms(self):
        """Forms GNU tar does not write for a work directory are not taken for a complete archive: PAX GNU sparse
        metadata, a directory with a size, an old-style directory with one, Solaris X and PAX global headers, a
        negative size. A valid archive built the same way is complete."""
        def header(name, kind, size, raw_size=None):
            info = tarfile.TarInfo(name)
            info.type, info.size = kind, size
            block = bytearray(info.tobuf(tarfile.USTAR_FORMAT))
            if raw_size is not None:  # a size field tobuf would not write, such as a negative base-256 number
                block[124:136] = raw_size
                block[148:156] = b"        "
                block[148:156] = b"%06o\0 " % tarfile.calc_chksums(bytes(block))[0]
            return bytes(block)

        def pad(data):
            return data + bytes(-len(data) % 512)

        def pax(**records):
            body = b""
            for key, value in records.items():
                line = f" {key.replace('_', '.')}={value}\n".encode()
                length = len(line) + len(str(len(line)))
                length += len(str(length)) - len(str(len(line)))
                body += str(length).encode() + line
            return header("././@PaxHeader", tarfile.XHDTYPE, len(body)) + pad(body)

        end = bytes(1024)
        empty = header("hidden-1", tarfile.REGTYPE, 0) + header("hidden-2", tarfile.REGTYPE, 0)
        cases = {
            "sparse": pax(GNU_sparse_map="0,1", GNU_sparse_realsize=str(1 << 40))
                      + header("sparse", tarfile.REGTYPE, 1) + pad(b"x") + end,
            "sized directory": header("dir", tarfile.DIRTYPE, len(empty)) + empty + end,
            "old-style directory": header("old/", tarfile.AREGTYPE, len(empty)) + empty + end,
            "solaris": header("x", b"X", 10) + pad(b"10 a=bcde\n") + header("f", tarfile.REGTYPE, 0) + end,
            "negative": header("././@LongLink", tarfile.GNUTYPE_LONGNAME, 0, raw_size=b"\xff" * 12) + end,
            "global pax": header("g", tarfile.XGLTYPE, 0) + header("f", tarfile.REGTYPE, 0) + end,
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, data in cases.items():
                path = pathlib.Path(tmp, name.replace(" ", "-") + ".tar")
                path.write_bytes(data)
                with mock.patch.object(tarfile.TarFile, "next", side_effect=AssertionError("tarfile parsed it")):
                    with self.assertRaises(ValueError, msg=name):
                        complete_tar(path)
            path = pathlib.Path(tmp, "plain.tar")  # the same builders make a valid archive
            path.write_bytes(header("dir", tarfile.DIRTYPE, 0) + header("f", tarfile.REGTYPE, 1) + pad(b"x") + end)
            self.assertTrue(complete_tar(path))

    def test_connecting_keeps_to_the_deadline(self):
        """A resolver that does not answer, and several addresses that each hang, still end at the deadline."""
        def slow_lookup(*args, **kwargs):
            time.sleep(5)
            return []

        start = time.monotonic()
        with mock.patch("socket.getaddrinfo", slow_lookup), self.assertRaises(TimeoutError):
            JobClient("http://localhost:9", token=self.TOKEN).call("GET", "/v1/health", timeout=1)
        self.assertLess(time.monotonic() - start, 2)

        many = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 9))] * 5

        def hanging_connect(sock, address):
            time.sleep(sock.gettimeout())
            raise TimeoutError("timed out")

        start = time.monotonic()
        with mock.patch("socket.getaddrinfo", lambda *a, **k: many), \
                mock.patch.object(socket.socket, "connect", hanging_connect), self.assertRaises(TimeoutError):
            JobClient("http://localhost:9", token=self.TOKEN).wait("0123456789abcdef", limit=1)
        self.assertLess(time.monotonic() - start, 2)

    def test_probe_is_bounded_like_the_client(self):
        """conformance's wrong-credential requests: a trickled, an oversized and a cut-short 401 all end in an
        error within the limit (run() then cleans up the check's jobs, test_failed_check_leaves_no_job_behind)."""
        body = json.dumps({"error": "unauthorized " + "x" * 60}).encode()
        server, url = self.stub({"/v1/health": (401, {}, body, 0, 0.2)})
        start = time.monotonic()
        with self.assertRaises(TimeoutError):
            jobclient.probe(url + "/v1/health", "GET", {}, limit=1)
        self.assertLess(time.monotonic() - start, 2.5)
        server, url = self.stub({"/v1/health": (401, {}, body)})
        with mock.patch.object(jobclient, "MAX_JSON", 20), self.assertRaisesRegex(ApiError, "larger than"):
            jobclient.probe(url + "/v1/health", "GET", {}, limit=1)
        server, url = self.stub({"/v1/health": (401, {"Content-Length": "500"}, body)})
        with self.assertRaisesRegex(ApiError, "while reading"):
            jobclient.probe(url + "/v1/health", "GET", {}, limit=1)
        server, url = self.stub({"/v1/health": (401, {}, body)})
        self.assertEqual(jobclient.probe(url + "/v1/health", "GET", {}, limit=1), (401, body))

    def test_default_deadline_covers_a_reply_held_open(self):
        """A call without an explicit deadline: valid JSON with no Content-Length, then the connection held open
        past the timeout, is a TimeoutError, not a success (the watchdog's shutdown reads as a normal end)."""
        def held_open(handler):
            handler.wfile.write(b'HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n\r\n{"block_lan": true}')
            handler.wfile.flush()
            time.sleep(10)

        server, url = self.stub({"/v1/settings": held_open})
        start = time.monotonic()
        with self.assertRaises(TimeoutError):
            JobClient(url, token=self.TOKEN).call("GET", "/v1/settings", timeout=1)
        self.assertLess(time.monotonic() - start, 2.5)

    def test_run_shows_the_job_when_the_download_fails(self):
        """run --tar: a cut archive leaves no file, the job record is still printed, and the exit code is 2."""
        job = "0123456789abcdef"
        with tempfile.TemporaryDirectory() as tmp:
            token = pathlib.Path(tmp, "token")
            token.write_text(self.TOKEN)
            server, url = self.stub({
                "/v1/jobs": (201, {}, json.dumps({"id": job}).encode()),
                f"/v1/jobs/{job}": (200, {}, json.dumps({"id": job, "state": "exited", "exit": 0, "timed_out": False,
                                                         "log_tail": "DONE"}).encode()),
                f"/v1/jobs/{job}/files": (200, {"Content-Type": "application/x-tar"}, b"\0" * 100)})
            stdout = io.StringIO()
            with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", io.StringIO()):
                code = jobclient.main(["--url", url, "--token-file", str(token), "run", "test-shell", "true",
                                       "--tar", str(pathlib.Path(tmp, "out.tar"))])
            shown = json.loads(stdout.getvalue())
            self.assertEqual(code, 2)
            self.assertEqual((shown["state"], shown["log_tail"]), ("exited", "DONE"))
            self.assertIn("ended early", shown["download_error"])
            self.assertFalse(pathlib.Path(tmp, "out.tar").exists())

    def test_conformance_exit_code_needs_every_check(self):
        with tempfile.NamedTemporaryFile("w") as token:
            token.write(self.TOKEN)
            token.flush()
            argv = ["conformance.py", "--url", "http://127.0.0.1:9", "--token-file", token.name]
            for ran, code in ((len(conformance.CHECKS), 0), (1, 3), (0, 3)):
                results = [{"result": "PASS"}] * ran
                with mock.patch.object(conformance, "run", lambda *a, **k: results), \
                        mock.patch("sys.argv", argv), mock.patch("sys.stderr", io.StringIO()):
                    self.assertEqual(conformance.main(), code, ran)

    def test_auth_check_wants_an_error_only_401_without_the_token(self):
        """A 401 that carries the token, an extra field, or no JSON fails the check, and the failure message never
        contains the body (it could hold the token)."""
        token, job = "secret-" + secrets.token_hex(8), "0123456789abcdef"
        paths = ["/v1/health", "/v1/settings", "/v1/jobs", f"/v1/jobs/{job}", f"/v1/jobs/{job}/files",
                 f"/v1/jobs/{job}/cancel", "/v1/jobs/0123456789abcdef"]
        escaped = '{"error": "' + "".join(f"\\u{ord(ch):04x}" for ch in token) + '"}'  # no literal token bytes
        for body, reason in ((json.dumps({"error": "unauthorized", "token": token}), "contains the token"),
                             (json.dumps({"error": "unauthorized", "debug": "x"}), "not just"),
                             (escaped, "without the token"),
                             ("nope", "not just")):
            server, url = self.stub({path: (401, {}, body.encode()) for path in paths})
            with self.assertRaisesRegex(AssertionError, reason) as caught:
                conformance.unauthorized(url, job, token)
            self.assertNotIn(token, str(caught.exception))
        server, url = self.stub({path: (401, {}, b'{"error": "unauthorized"}') for path in paths})
        conformance.unauthorized(url, job, token)  # agentd's own reply passes

    def test_a_submit_with_no_reply_stops_the_run(self):
        """A submit that fails without an error status may have queued a job nobody can identify: the check fails
        and no later check runs. A refused submit (HTTP 503) is an ordinary failure and the run goes on."""
        ran = []

        class NoReply:
            url = "http://127.0.0.1:1"

            def __init__(self, error):
                self.error = error

            def submit(self, *args, **kwargs):
                raise self.error

        def submitting(ctx):
            ctx.client.submit("test-shell", "sleep 300")

        def later(ctx):
            ran.append(True)

        for error, stops in ((ApiError(None, "connection failed while reading the reply"), True),
                             (TimeoutError("no reply by the deadline"), True),
                             (ApiError(503, "LAN guard is not active"), False)):
            ran.clear()
            with mock.patch.object(conformance, "CHECKS", [submitting, later]), mock.patch("sys.stdout", io.StringIO()):
                results = conformance.run(conformance.Context(NoReply(error)))
            self.assertEqual(results[0]["result"], "FAIL")
            self.assertEqual(("run stopped" in results[0]["detail"], ran), (stops, [] if stops else [True]), error)

    def test_malformed_job_probes_are_tracked(self):
        """bad_requests' hand-made jobs go through submit_raw: a job a faulty server accepts is kept for clean_up,
        and an accepted reply without an id, or no reply at all, stops the run."""
        job = "0123456789abcdef"
        cases = ((201, json.dumps({"id": job}).encode(), [job], False),
                 (201, b'{"ok": true}', [], True),
                 (400, b'{"error": "bad"}', [], False))
        for status, body, kept, uncertain in cases:
            server, url = self.stub({"/v1/jobs": (status, {}, body)})
            tracked = conformance.Tracked(JobClient(url, token=self.TOKEN))
            if status == 400:
                with self.assertRaises(ApiError):
                    tracked.submit_raw({"harness": "test-shell", "prompt": "true", "timeout": "soon"})
            else:
                with self.assertRaises(AssertionError):  # refused() fails on the acceptance
                    conformance.refused(400, tracked.submit_raw, {"harness": "test-shell", "timeout": "soon"})
            self.assertEqual((tracked.submitted, tracked.uncertain), (kept, uncertain), status)
        tracked = conformance.Tracked(JobClient("http://127.0.0.1:9", token=self.TOKEN))  # nothing listens
        with self.assertRaises(ApiError):
            tracked.submit_raw({"harness": "test-shell", "prompt": "true"})
        self.assertTrue(tracked.uncertain)

    def test_run_success_needs_every_field_stated(self):
        """run exits 0 only for state exited, an integer exit 0 and timed_out false, all present in the record."""
        job = "0123456789abcdef"
        records = (({"state": "exited", "exit": 0, "timed_out": False}, 0),
                   ({"state": "exited", "exit": 0}, 2), ({"state": "exited", "exit": 0, "timed_out": None}, 2),
                   ({"state": "exited", "exit": False, "timed_out": False}, 2),
                   ({"state": "exited", "exit": 0.0, "timed_out": False}, 2))
        with tempfile.TemporaryDirectory() as tmp:
            token = pathlib.Path(tmp, "token")
            token.write_text(self.TOKEN)
            for record, code in records:
                server, url = self.stub({"/v1/jobs": (201, {}, json.dumps({"id": job}).encode()),
                                         f"/v1/jobs/{job}": (200, {}, json.dumps({"id": job, **record}).encode())})
                with mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
                    self.assertEqual(jobclient.main(["--url", url, "--token-file", str(token), "run", "test-shell",
                                                     "true"]), code, record)

    def test_launcher_shutdown_reports_scopes_it_could_not_stop(self):
        """stop_scopes is True only when systemctl stop succeeded and no scope is listed afterwards."""
        def fake(stop_code, listed):
            def run(args, **kwargs):
                if args[1] == "stop":
                    return subprocess.CompletedProcess(args, stop_code, stdout="", stderr="Failed to connect to bus")
                return subprocess.CompletedProcess(args, 0, stdout=listed, stderr="")
            return run

        unit = f"agentd-{workstation_agentd.TAG}-job-0123456789abcdef.scope loaded active running\n"
        for stop_code, listed, ok in ((0, "", True), (1, "", False), (0, unit, False)):
            with mock.patch("sys.stderr", io.StringIO()) as stderr:
                self.assertEqual(workstation_agentd.stop_scopes(run=fake(stop_code, listed)), ok, (stop_code, listed))
            self.assertEqual("not confirmed stopped" in stderr.getvalue(), not ok)

    def test_failed_scope_listing_is_not_an_empty_one(self):
        failed = lambda *a, **k: subprocess.CompletedProcess(a, 1, stdout="", stderr="Failed to connect to bus")
        with self.assertRaises(RuntimeError):
            list_scopes("agentd-ws0-", run=failed)

    def test_launcher_tags_unit_names_only(self):
        """The run.sh path after "--" keeps its name even if it contains agentd-job-; units and patterns get the tag."""
        tag = workstation_agentd.TAG
        script = "/tmp/agentd-job-fixture/state/jobs/0123456789abcdef/run.sh"
        args, _ = workstation_agentd.systemd_user(
            ["systemd-run", "--scope", "--unit=agentd-job-0123456789abcdef.scope", "--", "setpriv", "--reuid=1000",
             "--regid=1000", "--init-groups", "/bin/bash", script], None)
        self.assertEqual(args, ["systemd-run", "--user", "--scope", f"--unit=agentd-{tag}-job-0123456789abcdef.scope",
                                "--", "/bin/bash", script])
        args, _ = workstation_agentd.systemd_user(["systemctl", "stop", "--no-block", "agentd-probe-*.scope"], None)
        self.assertEqual(args, ["systemctl", "--user", "stop", "--no-block", f"agentd-{tag}-probe-*.scope"])



if __name__ == "__main__":
    unittest.main()
