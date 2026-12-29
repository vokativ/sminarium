"""JobServer (src/JobServer.java) on the workstation, with tests/StubJobRunner.java in place of SessionRunner:
lab/client/conformance.py's 13 checks, then the server's own rules (docs/JOB_API.md "Where the app differs").

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH) and the SDK's android-36 android.jar (ANDROID_HOME,
ANDROID_SDK_ROOT or ~/Android/Sdk): JobServer.java is compiled with the auth lab's own javac flags against it, so
it cannot use anything the app lacks. Jobs run as you, with `sh`; no harness and no device is involved.
"""
import hashlib
import json
import re
import os
import pathlib
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(LAB.parent / "client"))
import conformance  # noqa: E402
sys.path.insert(0, str(LAB))
import job_each  # noqa: E402
from jobclient import ApiError, JobClient, complete_tar, probe  # noqa: E402

MAIN = "com.vokativ.phoneagent.authlab.StubJobRunner"


def java_home():
    for home in (os.environ.get("JAVA_HOME"), pathlib.Path.home() / ".local/share/mise/installs/java/temurin-17"):
        if home and (pathlib.Path(home) / "bin/javac").is_file():
            return pathlib.Path(home) / "bin"
    javac = shutil.which("javac")
    return pathlib.Path(javac).parent if javac else None


def android_jar():
    for sdk in (os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"), pathlib.Path.home() / "Android/Sdk"):
        if sdk and (pathlib.Path(sdk) / "platforms/android-36/android.jar").is_file():
            return pathlib.Path(sdk) / "platforms/android-36/android.jar"
    return None


class Server:
    """One StubJobRunner process with its own directory and token."""

    def __init__(self, classes, token="t" * 64, test_mode=True, extra=(), directory=None, env=None):
        """directory: the state directory of an earlier Server (stopped, not closed): this one is its restart. env: added to the environment."""
        self.dir = pathlib.Path(directory) if directory else pathlib.Path(tempfile.mkdtemp(prefix="jobserver-"))
        self.token_file = self.dir / "token"
        self.token_file.write_text(token)
        self.process = subprocess.Popen([str(BIN / "java"), "-cp", str(classes), MAIN, str(self.dir)]
                                        + (["--test-mode"] if test_mode else []) + list(extra),
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env={**os.environ, **(env or {})})
        line = self.process.stdout.readline()
        if not line.startswith("listening on "):
            self.close()
            raise RuntimeError(f"StubJobRunner did not start: {line!r}")
        self.port = int(line.split()[-1])
        self.url = f"http://127.0.0.1:{self.port}"

    def client(self):
        return JobClient(self.url, token_file=str(self.token_file))

    def stop(self):
        """Kill the process and keep the directory."""
        self.process.kill()
        self.process.wait()
        self.process.stdout.close()

    def close(self):
        self.stop()
        subprocess.run(["chmod", "-R", "u+rwX", str(self.dir)], check=False)  # mode-000 test output
        shutil.rmtree(self.dir, ignore_errors=True)


BIN = java_home()
JAR = android_jar()


def java_table(source, name):
    """The rows of a String[][] constant of JobSessions.java: `NAME = {...};` or, with the paused harnesses filtered out of it, `NAME = offered(new String[][] {...});`.
    The declared rows (OMP's among them, behind HarnessModules.PAUSED) are what is compared, so re-enabling OMP needs no change here."""
    start = source.index(name + " = ")
    start = source.index("{", start)
    stops = [at for at in (source.find("};", start), source.find("});", start)) if at >= 0]
    return source[start:min(stops)]


class JobModelsTest(unittest.TestCase):
    def test_job_models_are_the_suites(self):
        """JobSessions.java runs each harness with run_suite.py's provider and model (the cheap TEST_MODELS)."""
        import re
        sys.path.insert(0, str(LAB))
        import run_suite
        source = (LAB / "src/JobSessions.java").read_text()
        table = java_table(source, "HARNESSES")
        rows = re.findall(r'\{"([a-z]+)", (null|"[^"]*"), (null|"[^"]*")\}', table)
        java = {name: (None if p == "null" else p.strip('"'), None if m == "null" else m.strip('"')) for name, p, m in rows}
        suite = {name: (extras.get("provider"), extras.get("model")) for name, (_, harness, extras) in run_suite.DECLARED_HARNESSES.items()}
        self.assertEqual(java, suite)

    def test_the_suite_sends_agy_the_hydrogen_model_and_counts_it_as_google(self):
        """run_suite's agy cell sends RUN_MODELS' slug (the tablet's account offers no Flash, 14 December 2026); the table and the quota provider stay."""
        from unittest import mock
        import argparse
        sys.path.insert(0, str(LAB))
        import run_suite
        self.assertEqual(run_suite.RUN_MODELS, {"agy": "gemini-4-hydrogen-low"})
        self.assertEqual(run_suite.HARNESSES["agy"][2]["model"], run_suite.TEST_MODELS["google"])   # the app's table is unchanged
        sent = []
        def cell(harness, extras, task, timeout):
            sent.append((harness, dict(extras)))
            return {"result": "QUOTA", "exit": 1, "seconds": 1, "tail": "usage limit"}
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(run_suite, "run_task", side_effect=cell), \
                mock.patch.object(run_suite, "first_row_context", return_value={}), mock.patch.object(run_suite, "ledger_append") as ledger:
            arguments = argparse.Namespace(harness=["agy", "codex"], task=["script", "edit"], timeout=60, output=os.path.join(folder, "out.jsonl"))
            rows = []
            run_suite.run_all(arguments, rows)
        self.assertEqual(sent[0], ("agy", {"model": "gemini-4-hydrogen-low"}))
        self.assertEqual(sent[1][1]["model"], run_suite.TEST_MODELS["chatgpt"])   # other harnesses keep the table's model
        self.assertEqual(len([s for s in sent if s[0] == "agy"]), 1, "a QUOTA cell still stops the provider's next cell")

    def test_agy_job_model_preference_starts_with_the_table_model_then_hydrogen(self):
        """agy jobs pick their model from `agy models` (owner, 8 December 2026: Flash where available, else Hydrogen); the HARNESSES row is the first choice and the fallback."""
        import re
        source = (LAB / "src/JobSessions.java").read_text()
        preference = re.search(r'AGY_MODEL_PREFERENCE = java\.util\.Arrays\.asList\(([^)]*)\)', source)
        self.assertTrue(preference)
        slugs = re.findall(r'"([^"]*)"', preference.group(1))
        agy = [m for n, p, m in re.findall(r'\{"([a-z]+)", (null|"[^"]*"), ("[^"]*")\}', java_table(source, "HARNESSES")) if n == "agy"]
        self.assertEqual(slugs, [agy[0].strip('"'), "gemini-4-hydrogen-medium"])

    def test_acp_recommended_models_are_the_job_models_in_the_adapters_spelling(self):
        """JobSessions.ACP_RECOMMENDED names the same cheap model per harness as HARNESSES; only the spelling differs."""
        import re
        source = (LAB / "src/JobSessions.java").read_text()
        recommended = re.findall(r'\{"([a-z]+)", "([a-z]+)", "([^"]*)"\}', java_table(source, "ACP_RECOMMENDED"))
        # The model for every harness, plus Claude's mode "default": claude-agent-acp 0.101+ starts in auto, where the phone gets no "Needs you" asks.
        self.assertEqual([(n, o) for n, o, _ in recommended if o != "model"], [("claude", "mode")])
        self.assertEqual([v for n, o, v in recommended if (n, o) == ("claude", "mode")], ["default"])
        acp = {}
        for name, option, value in recommended:
            if option == "model": acp.setdefault(name, value)  # several rows for one option are an ordered list: the first is the one listed and the one the job uses
        self.assertEqual([v for n, o, v in recommended if (n, o) == ("agy", "model")], ["gemini-3.8-flash", "gemini-4-hydrogen"], "agy: Flash where offered, else Hydrogen (owner, 8 December 2026)")
        table = java_table(source, "HARNESSES")
        jobs = {name: (None if p == "null" else p.strip('"'), m.strip('"')) for name, p, m in re.findall(r'\{"([a-z]+)", (null|"[^"]*"), ("[^"]*")\}', table)}
        self.assertEqual(set(acp), set(jobs), "every real harness with a job model has a recommendation")
        for name, (provider, model) in jobs.items():
            if name == "claude":
                # Claude Code's alias for its cheapest model: claude-haiku-5-5 is spelled "haiku" in the adapter's model option.
                self.assertEqual((model, acp[name]), ("claude-haiku-5-5", "haiku"))
            elif provider is not None:
                self.assertEqual(acp[name], provider + "/" + model, name)  # pi names its models provider/model
            else:
                self.assertEqual(acp[name], model, name)
        # The model HarnessLaunch writes into Vibe's config for its ACP "model" option is the recommended one.
        launch = (LAB / "src/HarnessLaunch.java").read_text()
        self.assertIn(f'VIBE_ACP_MODEL = "{acp["vibe"]}";', launch)


@unittest.skipUnless(BIN and JAR, "needs JDK 17 and the SDK's android-36 android.jar")
class JobServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = pathlib.Path(tempfile.mkdtemp(prefix="jobserver-classes-"))
        # The auth lab's javac flags (build.py) for the server, its sign-in flows and the redactor the scripted login runs
        # through, then the stubs with JDK 17.
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "-source", "8", "-target", "8", "-Xlint:-options", "-nowarn",
                        "-bootclasspath", JAR, "-d", cls.build, LAB / "src/JobServer.java", LAB / "src/HarnessModules.java", LAB / "src/Json.java", LAB / "src/Wire.java", LAB / "src/LoginFlows.java",
                        LAB / "src/Redactor.java", LAB / "src/LoginLinkChannel.java", LAB / "src/AgyLogin.java", LAB / "src/PasteShape.java"], check=True)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "17", "-cp", cls.build, "-d", cls.build,
                        HERE / "StubJobRunner.java", HERE / "StubLogins.java"], check=True)
        cls.server = Server(cls.build)
        cls.client = cls.server.client()

    @classmethod
    def tearDownClass(cls):
        cls.server.close()
        shutil.rmtree(cls.build, ignore_errors=True)

    def finish(self, job_id, limit=60):
        return self.client.wait(job_id, limit=limit)

    def test_conformance(self):
        results = conformance.run(conformance.Context(self.client))
        self.assertEqual([r["check"] for r in results], [f.__name__ for f in conformance.CHECKS])
        failed = [r for r in results if r["result"] != "PASS"]
        self.assertEqual(failed, [])

    def requests_with_the_flag(self, flag):
        """Runs a few requests on a server started with PBA_DEBUGLOG=flag (or none) and returns what it printed after "listening"."""
        server = Server(self.build, env={"PBA_DEBUGLOG": flag} if flag else {})
        try:
            time.sleep(0.2)
            probe(server.url + "/v1/health", "GET", {"Authorization": "Bearer " + "t" * 64})
            probe(server.url + "/v1/health", "GET", {"Authorization": "Bearer wrong"})
            probe(server.url + "/v1/jobs/0123456789abcdef/cancel?code=QUERYSECRET", "POST", {"Authorization": "Bearer " + "t" * 64},
                  b'{"prompt": "PASTED-CODE-4711"}')
            probe(server.url + "/v1/settings", "POST", {"Authorization": "Bearer " + "t" * 64}, b'{"block_lan": true}')
            time.sleep(0.3)
        finally:
            server.process.kill()
            server.process.wait()
            output = server.process.stdout.read()
            server.process.stdout.close()
            server.close()
        return output

    def test_with_the_debug_flag_each_request_is_one_line_of_route_status_and_time(self):
        """The owner's live review (docs/OWNER_REVIEW.md section 2): a PbaDebug line per answer, no body, no query, no whole id."""
        output = self.requests_with_the_flag("1")
        lines = [re.sub(r"^PbaDebug \d{9,11}\.\d{3} ", "PbaDebug ", line) for line in output.splitlines() if re.match(r"PbaDebug \d{9,11}\.\d{3} host ", line)]
        self.assertEqual(len(lines), 4, output)
        # A line is written once its answer has gone out, by the handler thread: the next request may log first, so the order is not checked.
        shapes = sorted(re.sub(r" \d+ms$", " Nms", line) for line in lines)
        self.assertEqual(shapes, sorted(["PbaDebug host GET /v1/health -> 200 Nms", "PbaDebug host GET /v1/health -> 401 Nms",
                                         "PbaDebug host POST /v1/jobs/0123../cancel -> 404 Nms", "PbaDebug host POST /v1/settings -> 501 Nms"]))
        for secret in ("PASTED-CODE-4711", "QUERYSECRET", "0123456789abcdef", "block_lan"):
            self.assertNotIn(secret, output)

    def test_without_the_debug_flag_the_server_logs_nothing(self):
        self.assertNotIn("PbaDebug", self.requests_with_the_flag(""))

    def test_listens_on_loopback_only(self):
        listening = []
        for table in ("tcp", "tcp6"):
            for line in pathlib.Path("/proc/net", table).read_text().splitlines()[1:]:
                local, state = line.split()[1], line.split()[3]
                if state == "0A" and int(local.split(":")[1], 16) == self.server.port:
                    listening.append(local.split(":")[0])
        # 127.0.0.1, as itself or (Java's dual-stack socket) as ::ffff:127.0.0.1; nothing else
        self.assertEqual(len(listening), 1, listening)
        self.assertIn(listening[0], ("0100007F", "0000000000000000FFFF00000100007F"))

    def test_without_a_token_every_request_is_503(self):
        for token in ("", "  \n"):
            server = Server(self.build, token=token)
            try:
                for method, path in (("GET", "/v1/health"), ("POST", "/v1/jobs")):
                    for header in ({}, {"Authorization": "Bearer"}, {"Authorization": "Bearer " + token.strip()}):
                        status, _ = probe(server.url + path, method, header, b"{}" if method == "POST" else None)
                        self.assertEqual(status, 503, (token, method, path, header))
            finally:
                server.close()

    def test_test_harness_needs_test_mode(self):
        server = Server(self.build, test_mode=False)
        try:
            client = server.client()
            with self.assertRaises(ApiError) as caught:
                client.submit("test-shell", "true")
            self.assertEqual(caught.exception.status, 400)
        finally:
            server.close()

    def test_jobs_run_with_the_default_settings(self):
        """No settings call is needed: LAN protection is off, and lan_guard says there is none (D18)."""
        c = self.client
        self.assertEqual(c.settings(), {"block_lan": False})
        health = c.health()
        self.assertEqual(health["settings"], {"block_lan": False})
        self.assertEqual(health["lan_guard"], {"state": "none", "error": None})
        self.assertEqual(self.finish(c.submit("test-shell", "true", timeout=60))["exit"], 0)

    def test_a_saved_settings_file_is_ignored(self):
        """Older builds saved block_lan in settings.json, true by default; this one never reads or writes it."""
        server = Server(self.build)
        try:
            (server.dir / "settings.json").write_text('{"block_lan": true}')
            c = server.client()
            self.assertEqual(c.settings(), {"block_lan": False})
            self.assertEqual(c.wait(c.submit("test-shell", "true", timeout=60), limit=60)["exit"], 0)
            c.set_settings(False)
            self.assertEqual((server.dir / "settings.json").read_text(), '{"block_lan": true}')
        finally:
            server.close()

    def test_turning_lan_protection_on_is_501_and_changes_nothing(self):
        c = self.client
        with self.assertRaises(ApiError) as caught:
            c.set_settings(True)
        self.assertEqual(caught.exception.status, 501)
        self.assertEqual(caught.exception.message, "LAN protection is not available yet on this backend")
        self.assertEqual(c.settings(), {"block_lan": False})
        health = c.health()
        self.assertEqual((health["settings"], health["lan_guard"]), ({"block_lan": False}, {"state": "none", "error": None}))
        self.assertEqual(c.set_settings(False), {"block_lan": False})  # 200, a no-op
        self.assertEqual(c.call("POST", "/v1/settings", {}), {"block_lan": False})
        self.assertEqual(self.finish(c.submit("test-shell", "true", timeout=60))["exit"], 0)
        self.assertFalse((self.server.dir / "settings.json").exists())
        for body in ({"block_lan": None}, {"block_lan": "true"}, {"block_lan": 1}):
            with self.assertRaises(ApiError, msg=body) as caught:
                c.call("POST", "/v1/settings", body)
            self.assertEqual(caught.exception.status, 400, body)

    def test_conformance_toggle_where_there_is_no_lan_protection(self):
        results = conformance.run(conformance.Context(self.client, toggle_settings=True), only=["settings"])
        self.assertEqual([(r["check"], r["result"], r["detail"]) for r in results], [("settings", "PASS", None)])

    def test_health_has_a_service_object_only_when_the_supplier_gives_one(self):
        status = {"always_on": True, "state": "ready", "since": 1760900000000, "limits": {"standby_bucket": 10}}
        text = json.dumps(status, separators=(",", ":"))
        for extra, expected in ((["--service-status", text], status), (["--service-status-fails"], None),
                                (["--service-status", "[1]"], None), (["--service-status", "{"], None), ([], None)):
            server = Server(self.build, extra=extra)
            try:
                reply, raw = server.client().health(), probe(server.url + "/v1/health", "GET",
                                                              {"Authorization": "Bearer " + "t" * 64})[1]
                self.assertTrue(reply["ok"], extra)
                self.assertEqual(reply.get("service"), expected, extra)
                self.assertEqual("service" in reply, expected is not None, extra)
                if expected is not None:
                    self.assertIn(b'"service":' + text.encode(), raw)  # integers stay integers
            finally:
                server.close()

    def test_worker_survives_an_error_from_the_runner(self):
        """An Error (not only an Exception) in prepare() or run() fails that job with a plain message; the next job runs."""
        c = self.client
        job = self.finish(c.submit("test-shell", "#error in prepare", timeout=60))
        self.assertEqual(job["state"], "failed")
        self.assertIn("internal error", job["error"])
        self.assertNotIn("started", job)
        job = self.finish(c.submit("test-shell", "#run-error in run", timeout=60))
        self.assertEqual(job["state"], "failed")
        self.assertIn("internal error", job["error"])
        self.assertIn("started", job)
        self.assertEqual(c.health()["queue"], 0)
        self.assertEqual(self.finish(c.submit("test-shell", "echo alive", timeout=60))["log_tail"], "alive\n")

    def test_strict_requests(self):
        """What agentd is lenient about (JOB_API.md "Where agentd differs" 1, 2, 5, 6, 7), the app refuses with 400."""
        c = self.client
        for path, body in (("/v1/settings", {"block_lan": "false"}), ("/v1/settings", {"block_lan": 0}),
                           ("/v1/jobs", {"harness": "test-shell", "prompt": "true", "timeout": "30"}),
                           ("/v1/jobs", {"harness": "test-shell", "prompt": "true", "files": {"a": "ab!c"}}),
                           ("/v1/jobs", {"harness": "test-shell", "prompt": "true", "files": {"a": 1}}),
                           ("/v1/jobs", {"harness": "test-shell", "prompt": "true", "files": ["a"]}),
                           ("/v1/jobs", []), ("/v1/jobs", 1), ("/v1/jobs", "x"), ("/v1/settings", [])):
            with self.assertRaises(ApiError, msg=(path, body)) as caught:
                c.call("POST", path, body)
            self.assertEqual(caught.exception.status, 400, (path, body))
        token = "Bearer " + self.server.token_file.read_text()
        for data in (b"{", b'{"a": 1} x', b"\xff\xfe", b'{"a": tru}', b"[" * 100 + b"]" * 100):
            status, body = probe(self.server.url + "/v1/settings", "POST", {"Authorization": token}, data)
            self.assertEqual(status, 400, data[:20])
            self.assertIn("error", json.loads(body))
        status, _ = probe(self.server.url + "/v1/health", "GET", {"Authorization": token.strip()})
        self.assertEqual(status, 200)
        status, _ = probe(self.server.url + "/v1/health", "GET", {"Authorization": token.split()[1]})
        self.assertEqual(status, 401)  # agentd takes a bare token; the contract does not
        self.assertEqual(c.settings(), {"block_lan": False})

    def test_input_names_are_normalised_inside_the_work_directory(self):
        job = self.client.submit("test-shell", "find . -type f | sort", timeout=60,
                                 files={"a/./b//c.txt": b"1", "d/../e.txt": b"2"})
        self.assertEqual(self.finish(job)["log_tail"], "./a/b/c.txt\n./e.txt\n")
        for names in ({"x": b"", "./x": b""}, {"f": b"", "f/g": b""}, {"x/..": b""}, {".": b""}):
            with self.assertRaises(ApiError, msg=names) as caught:
                self.client.submit("test-shell", "true", files=names)
            self.assertEqual(caught.exception.status, 400, names)

    def test_archive_keeps_long_names_links_and_modes(self):
        """Names and link targets over 100 bytes go in PAX records; jobclient's completeness walk and tarfile both
        read the archive; modes and empty directories come through."""
        long_dir = "d" * 60 + "/" + "e" * 60
        target = "/" + "t" * 150
        job = self.client.submit("test-shell", f"mkdir -p {long_dir} empty; echo hi > {long_dir}/{'f' * 80}.txt; "
                                               f"ln -s {target} long-link; echo x > run.sh; chmod 750 run.sh", timeout=60)
        self.assertEqual(self.finish(job)["exit"], 0)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "work.tar")
            self.client.download(job, path)
            complete_tar(path)
            with tarfile.open(path) as tar:
                members = {m.name: m for m in tar}
                content = tar.extractfile(f"./{long_dir}/{'f' * 80}.txt").read()
        self.assertEqual(content, b"hi\n")
        self.assertTrue(members["./long-link"].issym())
        self.assertEqual(members["./long-link"].linkname, target)
        self.assertEqual(members["./run.sh"].mode, 0o750)
        self.assertTrue(members["./empty"].isdir())
        self.assertTrue(members["."].isdir())

    def test_unreadable_output_fails_the_download(self):
        """A file or directory the server cannot read ends /files without the end-of-archive marker, so the client
        rejects the archive and keeps the file it already had (PR #16 review R1-1). Needs a user without
        CAP_DAC_OVERRIDE (not root)."""
        if os.geteuid() == 0:
            self.skipTest("root reads mode-000 files")
        for prompt in ("echo y > ok.txt; echo x > result.txt; chmod 000 result.txt",
                       "mkdir d; echo x > d/f; chmod 000 d"):
            job = self.client.submit("test-shell", prompt, timeout=60)
            self.assertEqual(self.finish(job)["exit"], 0, prompt)
            with tempfile.TemporaryDirectory() as tmp:
                path = pathlib.Path(tmp, "work.tar")
                path.write_bytes(b"earlier")
                with self.assertRaises(ApiError, msg=prompt):
                    self.client.download(job, str(path))
                self.assertEqual(path.read_bytes(), b"earlier")
                self.assertEqual(os.listdir(tmp), ["work.tar"])

    def test_job_each_reads_the_whole_product_file(self):
        """job_each.py compares the whole of product.txt, never a prefix (PR #16 review R4-2)."""
        for content, expected in (("123\n", "123"), ("123" + " " * 70 + "WRONG", "<78 bytes>"),
                                  ("123" + " " * 40 + "WRONG", "123" + " " * 40 + "WRONG")):
            job = self.client.submit("test-shell", f"printf '%s' '{content}' > product.txt", timeout=60)
            self.assertEqual(self.finish(job)["exit"], 0)
            self.assertEqual(job_each.product_of(self.client, job), expected)

    def test_job_each_cancels_a_job_it_gives_up_on(self):
        """A job still queued when job_each.py stops waiting is cancelled, so it never starts (PR #16 review R4-1)."""
        c = self.client
        blocker = c.submit("test-shell", "echo blocking; sleep 300", timeout=600)
        try:
            conformance.wait_running(c, blocker, "blocking")
            line = job_each.run_one(c, "stub", limit=2)  # the stub's name: accepted, queued behind the blocker
            self.assertEqual(line["result"], "ERROR")
            self.assertIn("TimeoutError", line["error"])
            self.assertEqual(line["state_after_cancel"], "cancelled")
            self.assertNotIn("started", c.job(line["job"]))
        finally:
            c.cancel(blocker)
            self.finish(blocker)

    def test_job_each_cancels_a_job_when_interrupted(self):
        """Ctrl-C while job_each.py waits cancels the job and stops the run (PR #16 review R5-1)."""
        c = self.client

        class Interrupting:
            def __getattr__(self, name):
                return getattr(c, name)

            def wait(self, job_id, limit=None, poll=1.0):
                if limit == 900:  # run_one's own wait, not stop()'s
                    raise KeyboardInterrupt
                return c.wait(job_id, limit=limit, poll=poll)

        blocker = c.submit("test-shell", "echo blocking; sleep 300", timeout=600)
        try:
            conformance.wait_running(c, blocker, "blocking")
            with self.assertRaises(job_each.Interrupted) as caught:
                job_each.run_one(Interrupting(), "stub")
            line = caught.exception.line
            self.assertEqual((line["result"], line["state_after_cancel"]), ("ERROR", "cancelled"))
            self.assertIn("note", line)
            self.assertNotIn("started", c.job(line["job"]))
        finally:
            c.cancel(blocker)
            self.finish(blocker)

    def test_harness_the_runner_cannot_start_ends_failed(self):
        job = self.finish(self.client.submit("stub", "true", timeout=60))
        self.assertEqual(job["state"], "failed")
        self.assertIn("could not start", job["error"])
        self.assertNotIn("started", job)

    def test_slow_clients_do_not_hold_the_server(self):
        """Connections that send nothing take no more than the handler pool; others are still served."""
        idle = [socket.create_connection(("127.0.0.1", self.server.port)) for _ in range(40)]
        try:
            time.sleep(0.5)
            start = time.monotonic()
            for s in idle[:20]:
                s.close()
            self.assertTrue(self.client.health()["ok"])
            self.assertLess(time.monotonic() - start, 40)
        finally:
            for s in idle:
                s.close()

    def test_keys_survive_a_restart_but_their_jobs_do_not(self):
        """docs/JOB_API.md: a restart keeps the Idempotency-Keys under 24 hours old (a replay answers with the old id and
        "replayed": true, and makes no job), the job is unknown (404), and an older record is forgotten."""
        first, restarts = Server(self.build), []
        try:
            c = conformance.Tracked(first.client())
            key = secrets.token_urlsafe(16)
            body = json.dumps({"harness": "test-shell", "prompt": "echo once >> ran", "timeout": 60}).encode()
            status, made = conformance.keyed_post(c, key, body)
            self.assertEqual(status, 201)
            self.assertEqual(self.finish_on(first.client(), made["id"])["state"], "exited")
            first.stop()
            record = first.dir / "jobs" / made["id"] / "idempotency"
            self.assertEqual(json.loads(record.read_text())["sha256"], hashlib.sha256(body).hexdigest())
            self.assertEqual(json.loads(record.read_text())["key"], key)
            bad = first.dir / "jobs" / "0123456789abcdef"  # a damaged record is no reason not to start
            bad.mkdir()
            (bad / "idempotency").write_text("{not json")

            second = Server(self.build, directory=first.dir)
            restarts.append(second)
            c = conformance.Tracked(second.client())
            for sent in (key, '"' + key + '"'):
                self.assertEqual(conformance.keyed_post(c, sent, body), (200, {"id": made["id"], "replayed": True}))
            status, reply = conformance.keyed_post(c, key, body + b" ")
            self.assertEqual(status, 422, reply)
            with self.assertRaises(ApiError) as unknown:
                second.client().job(made["id"])
            self.assertEqual(unknown.exception.status, 404)  # unknown, never run again
            self.assertEqual(sorted(os.listdir(first.dir / "jobs")), sorted([made["id"], "0123456789abcdef"]))
            self.assertEqual((first.dir / "jobs" / made["id"] / "work" / "ran").read_text(), "once\n")

            second.stop()  # the record is now 25 hours old: the key is forgotten
            old = json.loads(record.read_text())
            old["created"] -= 25 * 3600
            record.write_text(json.dumps(old))
            third = Server(self.build, directory=first.dir)
            restarts.append(third)
            c = conformance.Tracked(third.client())
            status, again = conformance.keyed_post(c, key, body)
            self.assertEqual(status, 201, again)
            self.assertNotEqual(again["id"], made["id"])
            self.finish_on(third.client(), again["id"])
        finally:
            for server in restarts:
                server.stop()
            first.close()

    def test_stop_releases_port_immediately_and_allows_rebind(self):
        """backlog §61: JobServer.stop() closes its listening socket immediately so the port can be bound again."""
        probe_src = pathlib.Path(tempfile.mkdtemp(prefix="jobserver-stop-"))
        self.addCleanup(lambda: shutil.rmtree(probe_src, ignore_errors=True))
        probe_java = probe_src / "StopCheck.java"
        probe_java.write_text(
            "package com.vokativ.phoneagent.authlab;\n"
            "import java.io.*; import java.net.*; import java.nio.file.*; import java.util.*;\n"
            "public class StopCheck {\n"
            "  public static void main(String[] args) throws Exception {\n"
            "    File root = new File(args[0]);\n"
            "    JobServer.Runner noop = new JobServer.Runner() {\n"
            "      public Map<String, String> versions() { return Collections.emptyMap(); }\n"
            "      public JobServer.Run prepare(String i, String h, String p, File w, int t) { return null; }\n"
            "    };\n"
            "    JobServer a = new JobServer(root, noop);\n"
            "    int port = a.start(0);\n"
            "    Socket held = new Socket(\"127.0.0.1\", port);\n"
            "    held.setSoTimeout(3000);\n"
            "    long acceptDeadline = System.currentTimeMillis() + 2000;\n"
            "    while (a.openSocketCount() != 1 && System.currentTimeMillis() < acceptDeadline) Thread.sleep(10);\n"
            "    if (a.openSocketCount() != 1) throw new AssertionError(\"held socket was not accepted before stop()\");\n"
            "    a.stop();\n"
            "    if (held.getInputStream().read() != -1) throw new AssertionError(\"accepted socket stayed open after stop()\");\n"
            "    held.close();\n"
            "    long exitDeadline = System.currentTimeMillis() + 2000;\n"
            "    while (a.acceptAlive() && System.currentTimeMillis() < exitDeadline) Thread.sleep(10);\n"
            "    if (a.acceptAlive()) throw new AssertionError(\"accept thread still alive after stop()\");\n"
            "    boolean refused = false;\n"
            "    try (Socket s = new Socket(\"127.0.0.1\", port)) { } catch (ConnectException e) { refused = true; }\n"
            "    if (!refused) throw new AssertionError(\"port still open after stop()\");\n"
            "    JobServer b = new JobServer(root, noop);\n"
            "    int rebound = b.start(port);\n"
            "    if (rebound != port) throw new AssertionError(\"expected rebound port \" + port + \", got \" + rebound);\n"
            "    try (Socket s = new Socket(\"127.0.0.1\", rebound)) { }\n"
            "    b.stop();\n"
            "    System.out.println(\"STOP_OK\");\n"
            "  }\n"
            "}\n"
        )
        root = probe_src / "state"
        root.mkdir()
        (root / "token").write_text("t" * 64)
        subprocess.run([str(BIN / "javac"), "-cp", str(self.build), "-d", str(probe_src), str(probe_java)], check=True)
        run = subprocess.run([str(BIN / "java"), "-cp", f"{self.build}{os.pathsep}{probe_src}", "com.vokativ.phoneagent.authlab.StopCheck", str(root)],
                             capture_output=True, text=True, timeout=15)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("STOP_OK", run.stdout)

    def finish_on(self, client, job_id, limit=60):
        return client.wait(job_id, limit=limit)


if __name__ == "__main__":
    unittest.main()
