"""The two file routes of docs/ACP.md section 4 (GET /v1/acp/sessions/<id>/ls and .../file) on the app backend, on the workstation: the listing and its
bounds, the path-safe open (src/AcpWorkFiles.java), the races of the walk and of the open on cue (tests/AcpWorkFilesRaceCheck.java), the streaming with an exact
length (src/JobServer.java), the cap of three streams (src/AcpBroker.java), and the phone's side of the wire (the UTF-8 percent-codec, AcpLink's URLs and the phone's
front door, tests/AcpFilesCheck.java).

    python3 -m unittest lab/android-auth-lab/tests/test_acp_files_route.py -v

Needs JDK 17 and the SDK's android-36 android.jar (as test_acp_broker.py) and python3 for the fake agent. No tablet, no harness, no network, no quota. What this
does not run: android.system.Os (the app's descriptor checks run on the JDK's NOFOLLOW_LINKS fallback here; the Android branch is compiled against android.jar
and checked on a device), and the relay of the phone's listener (tests/AcpFilesCheck.java only matches the allow-list; the relay of the file routes, their stall
limit and the door's 404 are tests/PhoneAcpCheck.java, run by test_phone_link.py).
"""
import hashlib
import http.client
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import time
import unittest
import urllib.parse

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import acp_client_runner as runner  # noqa: E402
import acp_testlib as lib  # noqa: E402
from acp_testlib import Server, new_session, wait_for  # noqa: E402

CLASSES = None
READY = bool(lib.BIN and lib.JAR)
RUN = runner.Run("AcpFilesCheck")


def setUpModule():
    global CLASSES
    RUN.setup()
    if READY:
        CLASSES = lib.compile_classes(extra_tests=("AcpWorkFilesRaceCheck",))


def tearDownModule():
    if CLASSES:
        shutil.rmtree(CLASSES, ignore_errors=True)


PhoneSideTest = RUN.test_class("PhoneSideTest", __name__, 8)


def run_races():
    """AcpWorkFilesRaceCheck once: its PASS or FAIL line per check, and the whole output for a failure's message."""
    env = dict(os.environ)
    env.setdefault("ACP_REDACTION_RULES", str(lib.RULES_FILE))  # AcpRulesFile.load(), as AcpServe does
    done = subprocess.run([str(lib.BIN / "java"), "-cp", str(CLASSES), f"{lib.PACKAGE}.AcpWorkFilesRaceCheck"], capture_output=True, text=True, timeout=300, env=env)
    parsed = {}
    for line in done.stdout.splitlines():
        match = re.match(r"(PASS|FAIL) ([^\t]*)(?:\t(.*))?$", line)
        if match:
            parsed[match.group(2)] = (match.group(1) == "PASS", match.group(3) or "")
    return parsed, done.returncode, done.stdout + done.stderr


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class WalkAndOpenRaceTest(unittest.TestCase):
    """A folder swapped for a link after the walk checked it, and a FIFO swapped in after the lstat, each on cue (finding 10 of the #177 review)."""

    @classmethod
    def setUpClass(cls):
        cls.checks, cls.returncode, cls.output = run_races()

    def test_every_race_check_ran_and_the_program_exited_cleanly(self):
        self.assertEqual(self.returncode, 0, self.output)
        self.assertIn("ALL PASS", self.output)
        self.assertGreaterEqual(len(self.checks), 7, self.output)


def _add_race_tests():
    source = (HERE / "AcpWorkFilesRaceCheck.java").read_text(encoding="utf-8")
    for index, name in enumerate(re.findall(r'check\("((?:[^"\\]|\\.)*)"', source)):
        def test(self, name=name):
            found = self.checks.get(name)
            self.assertIsNotNone(found, f"AcpWorkFilesRaceCheck did not report {name!r}:\n{self.output}")
            self.assertTrue(found[0], f"{name}: {found[1]}")
        setattr(WalkAndOpenRaceTest, f"test_race_{index:02d}", test)


_add_race_tests()


def quote(text):
    """The phone's codec (AcpUri.query): UTF-8, everything but the unreserved characters as %XX."""
    return urllib.parse.quote(text, safe="")


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class HostFilesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Server(CLASSES)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def setUp(self):
        self.handle = new_session(self.server)
        self.addCleanup(lambda: self.server.post(self.handle.base + f"/delete?client={self.handle.client}", {}))
        self.work = pathlib.Path(self.handle.snapshot()["work_dir"])
        self.dir = self.work.parent
        self.outside = pathlib.Path(self.dir.parent.parent / ("outside-" + self.handle.id))  # not under the session
        self.outside.mkdir()
        self.addCleanup(shutil.rmtree, self.outside, True)

    # --- helpers -------------------------------------------------------------------------------------------------------

    def put(self, relative, data=b"x", mtime=None):
        path = self.work / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode())
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def ls(self, query="", base=None):
        status, body = self.server.get((base or self.handle.base) + "/ls" + query)
        self.assertEqual(status, 200, body)
        return body

    def names(self, listing):
        return [entry["path"] for entry in listing["entries"]]

    def fetch(self, relative=None, media=None, raw=None, timeout=20, base=None):
        query = raw if raw is not None else ("path=" + quote(relative) if media is None else "media=" + media)
        return self.server.request("GET", (base or self.handle.base) + "/file?" + query, timeout=timeout)

    def assertNotFound(self, status_body_headers, what=""):
        status, body, headers = status_body_headers
        self.assertEqual(status, 404, f"{what}: {status} {body!r:.200}")
        self.assertEqual(body["code"], "not_found", what)

    # --- the listing -----------------------------------------------------------------------------------------------------

    def test_list_shows_regular_files_with_size_time_and_the_host_clock(self):
        before = time.time()
        self.put("out/report.html", "<p>hi</p>", mtime=1_700_000_000.25)
        self.put("notes.txt", "hello")
        listing = self.ls()
        self.assertEqual(listing["work_dir_exists"], True)
        self.assertEqual(listing["truncated"], False)
        self.assertEqual(listing["skipped"], 0)
        self.assertEqual(listing["generated"], [])
        self.assertGreaterEqual(listing["now"], before - 1)
        self.assertLessEqual(listing["now"], time.time() + 1)
        entries = {e["path"]: e for e in listing["entries"]}
        self.assertEqual(sorted(entries), ["notes.txt", "out/report.html"])
        report = entries["out/report.html"]
        self.assertEqual(report["size"], 9)
        self.assertAlmostEqual(report["mtime"], 1_700_000_000.25, places=2)
        self.assertIs(report["secret_hint"], False)
        self.assertNotIn("changed", report)
        self.assertNotIn("generated", report)

    def test_list_leaves_out_links_hard_links_fifos_and_hidden_names(self):
        self.put("real.txt")
        self.put(".hidden")
        self.put(".git/config")
        self.put("dir/.env")
        self.put("dir/ok.txt")
        os.symlink(self.work / "real.txt", self.work / "link.txt")
        os.symlink(self.work / "dir", self.work / "linkdir")
        os.symlink("/etc/hostname", self.work / "etc.txt")
        (self.outside / "shared").write_text("x")
        os.link(self.outside / "shared", self.work / "hard.txt")
        os.mkfifo(self.work / "pipe")
        self.assertEqual(self.names(self.ls()), ["dir/ok.txt", "real.txt"])

    def test_list_non_ascii_names_are_listed_as_they_are(self):
        self.put("报告 é.pdf", b"%PDF")
        self.put("日本/データ.txt", "x")
        self.assertEqual(self.names(self.ls()), ["报告 é.pdf", "日本/データ.txt"])

    def test_list_skips_names_that_are_not_valid_utf8_and_counts_them(self):
        # the file route decodes strictly, so the phone can never ask for these: they are left out and counted, files and folders alike; a hidden bad name is hidden, not counted
        self.put("fine.txt", "ok")
        self.put("bad\udcff.txt", "x")  # the byte 0xFF on disk
        self.put("folder\udcfe/inner.txt", "x")
        self.put(".hidden\udcff", "x")
        listing = self.ls()
        self.assertEqual(self.names(listing), ["fine.txt"])
        self.assertEqual(listing["skipped"], 2)
        self.assertEqual(self.fetch("fine.txt")[1], b"ok")
        self.assertNotFound(self.fetch(raw="path=bad%FF.txt"), "the bad name cannot be asked for")
        self.assertNotFound(self.fetch(raw="path=bad%EF%BF%BD.txt"), "nor by what it is decoded to")

    def test_list_keeps_a_valid_name_with_u_fffd_and_skips_only_the_malformed_one(self):
        # U+FFFD is a valid character and also what the decoder shows for a bad byte: a name is skipped only when its decoded form is not a name on disk
        self.put("report-\ufffd.pdf", b"%PDF")
        self.put("only-bad\udcff.txt", "x")
        listing = self.ls()
        self.assertEqual(self.names(listing), ["report-\ufffd.pdf"])
        self.assertEqual(listing["skipped"], 1)
        self.assertEqual(self.fetch("report-\ufffd.pdf")[1], b"%PDF", "the strict file route serves the valid name")

    def test_list_a_valid_u_fffd_name_and_a_malformed_one_that_decode_alike(self):
        self.put("x\ufffd.txt", "valid")
        self.put("x\udcff.txt", "malformed")  # the byte 0xFF: decoded, it reads the same as the valid name
        listing = self.ls()
        self.assertEqual(self.names(listing), ["x\ufffd.txt"], "listed once")
        self.assertEqual(listing["skipped"], 1, "the malformed one is counted")
        self.assertEqual(self.fetch("x\ufffd.txt")[1], b"valid")

    def test_list_secret_hint_by_name_and_by_content(self):
        for name in ("server.pem", "id_rsa", "id_rsa.pub", "id_ed25519", "auth.json", "credentials.json", "credentials", "my.key", "UPPER.PEM"):
            self.put("keys/" + name, "nothing in here")
        self.put("config.txt", "database = x\npassword = hunter2hunter2hunter2\n")
        self.put("deep/settings.ini", "x" * 1000 + "\napi_key: abcdef0123456789abcdef0123456789\n")
        self.put("plain.txt", "just some words\nand a number 12345\n")
        self.put("blob.bin", b"\x00password = hunter2hunter2\x00")
        self.put("late.txt", "a" * (70 << 10) + "\npassword = hunter2hunter2hunter2\n")  # after the first 64 KiB
        hints = {e["path"]: e["secret_hint"] for e in self.ls()["entries"]}
        for name in ("server.pem", "id_rsa", "id_rsa.pub", "id_ed25519", "auth.json", "credentials.json", "credentials", "my.key", "UPPER.PEM"):
            self.assertTrue(hints["keys/" + name], name)
        self.assertTrue(hints["config.txt"])
        self.assertTrue(hints["deep/settings.ini"])
        for name in ("plain.txt", "blob.bin", "late.txt"):
            self.assertFalse(hints[name], name)

    def test_list_changed_since_marks_files_modified_since(self):
        self.put("old.txt", mtime=1_700_000_000)
        self.put("new.txt", mtime=1_700_000_500)
        listing = self.ls("?changed_since=1700000100.5")
        marks = {e["path"]: e.get("changed", False) for e in listing["entries"]}
        self.assertEqual(marks, {"old.txt": False, "new.txt": True})
        self.assertEqual({e["path"] for e in self.ls("?changed_since=0")["entries"] if e.get("changed")}, {"old.txt", "new.txt"})
        self.assertFalse(any("changed" in e for e in self.ls()["entries"]))

    def test_list_noise_folders_are_reported_and_listed_only_when_asked(self):
        self.put("src/main.py")
        for index in range(3):
            self.put(f"node_modules/pkg/f{index}.js")
        self.put("web/build/bundle.js")
        self.put("web/node_modules/x/y.js")
        self.put("web/app.js")
        self.put("__pycache__/m.pyc")
        self.put(".venv/lib/a.py")
        self.put(".cache/c")
        self.put("dist/d.whl")
        self.put("target/t")
        listing = self.ls()
        self.assertEqual(self.names(listing), ["src/main.py", "web/app.js"])
        self.assertEqual({g["path"]: g["files"] for g in listing["generated"]},
                         {"__pycache__": 1, "dist": 1, "node_modules": 3, "target": 1, "web/build": 1, "web/node_modules": 1})  # the dot names are not mentioned
        everything = self.ls("?generated=1")
        self.assertEqual(everything["generated"], [])
        flags = {e["path"]: e.get("generated", False) for e in everything["entries"]}
        self.assertEqual(sorted(flags), sorted(["src/main.py", "web/app.js", "node_modules/pkg/f0.js", "node_modules/pkg/f1.js", "node_modules/pkg/f2.js", "web/build/bundle.js",
                                                "web/node_modules/x/y.js", "__pycache__/m.pyc", "dist/d.whl", "target/t"]))
        self.assertFalse(flags["src/main.py"] or flags["web/app.js"])
        self.assertTrue(all(flag for name, flag in flags.items() if name not in ("src/main.py", "web/app.js")))
        self.assertEqual(self.server.get(self.handle.base + "/ls?generated=2")[0], 400)
        self.assertEqual(self.server.get(self.handle.base + "/ls?changed_since=x")[0], 400)

    def test_list_a_noise_folder_over_the_bounds_has_no_count(self):
        folder = self.work / "node_modules"
        folder.mkdir()
        deep = folder
        for level in range(9):
            deep = deep / f"d{level}"
        deep.mkdir(parents=True)
        (deep / "f").write_text("x")
        listing = self.ls()
        self.assertEqual(listing["generated"], [{"path": "node_modules", "files": None}])

    def test_list_one_budget_for_the_whole_walk_including_the_noise_counts(self):
        # a monorepo: 50 packages, each with a node_modules of 1,000 files. The counts of the folders left out stop at the shared budget (MAX_COUNT, 10,000
        # stats for all of them together) and report null; the listing itself stays complete and fast.
        for package in range(50):
            folder = self.work / "packages" / f"p{package:02d}" / "node_modules"
            folder.mkdir(parents=True)
            for index in range(1000):
                (folder / f"f{index}.js").write_bytes(b"")
            self.put(f"packages/p{package:02d}/index.js")
        started = time.time()
        listing = self.ls()
        self.assertLess(time.time() - started, 20)
        counted = [g["files"] for g in listing["generated"]]
        self.assertEqual(len(counted), 50)
        self.assertEqual(sum(1 for files in counted if files is not None), 9)  # 9 x 1,001 stats fit in 10,000 with the walk's own reads
        self.assertTrue(all(files == 1000 for files in counted if files is not None))
        self.assertEqual(len(listing["entries"]), 50)
        self.assertFalse(listing["truncated"])

    def test_list_generated_entries_get_no_content_scan_for_secret_hint(self):
        self.put("node_modules/pkg/leak.js", "password = hunter2hunter2hunter2\n")
        self.put("node_modules/pkg/server.pem", "x")
        self.put("src/config.txt", "password = hunter2hunter2hunter2\n")
        hints = {e["path"]: e["secret_hint"] for e in self.ls("?generated=1")["entries"]}
        self.assertFalse(hints["node_modules/pkg/leak.js"])
        self.assertTrue(hints["node_modules/pkg/server.pem"])  # the name still counts
        self.assertTrue(hints["src/config.txt"])

    def test_list_bounds_entries_depth_and_reply_size(self):
        for index in range(2005):
            self.put(f"many/f{index:05d}.txt", b"")
        listing = self.ls()
        self.assertEqual(len(listing["entries"]), 2000)
        self.assertTrue(listing["truncated"])
        shutil.rmtree(self.work / "many")
        # depth: a file with 8 segments is listed, one with 9 is not
        self.put("a/b/c/d/e/f/g/h.txt")
        self.put("a/b/c/d/e/f/g/h/i.txt")
        deep = self.ls()
        self.assertEqual(self.names(deep), ["a/b/c/d/e/f/g/h.txt"])
        self.assertFalse(deep["truncated"])
        shutil.rmtree(self.work / "a")
        # reply size: names of 250 bytes make the reply reach 512 KiB before 2,000 entries
        for index in range(1900):
            self.put(f"long/{('n' * 240)}{index:05d}.txt", b"")
        body = self.server.request("GET", self.handle.base + "/ls")
        self.assertEqual(body[0], 200)
        text = http_length(body)
        self.assertLessEqual(text, (512 << 10) + 512)
        listing = body[1]
        self.assertTrue(listing["truncated"])
        self.assertLess(len(listing["entries"]), 1900)
        self.assertGreater(len(listing["entries"]), 1000)

    def test_list_counts_the_generated_folders_it_leaves_out_in_the_reply_bound(self):
        # thousands of folders with a node_modules each, under long names: the "generated" array alone would pass 512 KiB (critical review of #177)
        for index in range(2200):
            (self.work / f"{'p' * 240}{index:05d}" / "node_modules").mkdir(parents=True)
        body = self.server.request("GET", self.handle.base + "/ls")
        self.assertEqual(body[0], 200)
        self.assertLessEqual(http_length(body), (512 << 10) + 512)
        listing = body[1]
        self.assertTrue(listing["truncated"], "the bound was reached by the folders left out")
        self.assertGreater(len(listing["generated"]), 1000)
        self.assertLess(len(listing["generated"]), 2200)

    def test_list_of_a_missing_work_folder_and_a_deleted_session(self):
        shutil.rmtree(self.work)
        listing = self.ls()
        self.assertEqual((listing["work_dir_exists"], listing["entries"], listing["truncated"]), (False, [], False))
        gone = new_session(self.server)
        self.assertEqual(self.server.post(gone.base + f"/delete?client={gone.client}", {})[0], 200)
        self.assertNotFound(self.server.request("GET", gone.base + "/ls"), "ls of a deleted session")
        self.assertNotFound(self.server.request("GET", gone.base + "/file?path=a"), "file of a deleted session")
        self.assertNotFound(self.server.request("GET", gone.base + "/file?media=" + "0" * 64), "media of a deleted session")

    def test_list_does_not_follow_a_symlinked_work_folder(self):
        (self.outside / "secret.txt").write_text("secret")
        shutil.rmtree(self.work)
        os.symlink(self.outside, self.work)
        self.assertEqual(self.ls()["work_dir_exists"], False)
        self.assertNotFound(self.fetch("secret.txt"), "a work folder replaced by a link")

    def test_routes_need_the_token_and_only_get(self):
        for suffix in ("/ls", "/file?path=a"):
            self.assertEqual(self.server.request("GET", self.handle.base + suffix, token=None)[0], 401)
            self.assertEqual(self.server.request("GET", self.handle.base + suffix, token="wrong")[0], 401)
            self.assertEqual(self.server.request("POST", self.handle.base + suffix, body={})[0], 404)

    # --- the open ---------------------------------------------------------------------------------------------------------

    def test_file_returns_the_exact_bytes_with_the_headers_of_the_contract(self):
        data = bytes(range(256)) * 17
        self.put("out/data.bin", data)
        status, body, headers = self.fetch("out/data.bin")
        self.assertEqual(status, 200)
        self.assertEqual(body, data)
        self.assertEqual(headers["Content-Length"], str(len(data)))
        self.assertEqual(headers["Content-Type"], "application/octet-stream")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertNotIn("Accept-Ranges", headers)
        self.put("empty.txt", b"")
        status, body, headers = self.fetch("empty.txt")
        self.assertEqual((status, body, headers["Content-Length"]), (200, b"", "0"))

    def test_file_ignores_a_range_header(self):
        self.put("r.bin", b"0123456789")
        status, body, headers = self.server.request("GET", self.handle.base + "/file?path=r.bin", headers={"Range": "bytes=2-4"})
        self.assertEqual((status, body), (200, b"0123456789"))

    def test_file_non_ascii_name_round_trip_through_the_codec(self):
        for name, data in (("报告 é.pdf", b"%PDF-1.7 \xe6\x8a\xa5"), ("日本/データ 100%.txt", b"jp"), ("emoji \U0001F600.png", b"\x89PNG"), ("a+b&c=d#e.txt", b"plus")):
            self.put(name, data)
            status, body, _ = self.fetch(name)
            self.assertEqual((status, body), (200, data), name)
        listed = self.names(self.ls())
        for name in ("报告 é.pdf", "日本/データ 100%.txt", "emoji \U0001F600.png", "a+b&c=d#e.txt"):
            self.assertIn(name, listed)
        self.assertEqual(self.fetch(raw="path=" + quote("报告 é.pdf").lower())[0], 200)  # lower-case hex digits

    def test_file_refuses_every_bad_path_with_one_404(self):
        self.put("ok.txt", b"ok")
        self.put("dir/inner.txt", b"x")
        self.put(".hidden", b"h")
        self.put("dir/.env", b"KEY=1")
        (self.outside / "secret.txt").write_text("secret")
        cases = {
            "empty": "path=",
            "traversal": "path=" + quote("../../outside-" + self.handle.id + "/secret.txt"),
            "traversal inside": "path=" + quote("dir/../ok.txt"),
            "traversal up": "path=" + quote(".."),
            "absolute": "path=" + quote(str(self.work / "ok.txt")),
            "absolute short": "path=" + quote("/etc/passwd"),
            "backslash": "path=" + quote("dir\\inner.txt"),
            "NUL": "path=ok.txt%00.png",
            "NUL alone": "path=%00",
            "control": "path=ok%01.txt",
            "newline": "path=ok%0A.txt",
            "DEL": "path=ok%7F.txt",
            "C1 control": "path=" + quote("ok\u0085.txt"),
            "dot segment": "path=" + quote("./ok.txt"),
            "dot segment inside": "path=" + quote("dir/./inner.txt"),
            "hidden file": "path=" + quote(".hidden"),
            "hidden in a folder": "path=" + quote("dir/.env"),
            "hidden folder": "path=" + quote(".git/config"),
            "trailing slash": "path=" + quote("ok.txt/"),
            "double slash": "path=" + quote("dir//inner.txt"),
            "a directory": "path=" + quote("dir"),
            "missing": "path=" + quote("nothing.txt"),
            "missing in a folder": "path=" + quote("dir/nothing.txt"),
            "a file as a folder": "path=" + quote("ok.txt/x"),
            "too long": "path=" + quote("n" * 1025),
            "too long in bytes": "path=" + quote("é" * 513),
            "invalid UTF-8": "path=%FF%FE.txt",
            "overlong UTF-8": "path=%C0%AFetc",
            "lone surrogate": "path=%ED%A0%80",
            "bad escape": "path=%G1",
            "cut escape": "path=ok%2",
            "both path and media": "path=ok.txt&media=" + "0" * 64,
            "neither": "x=1",
            "media bad": "media=" + "A" * 64,
            "media short": "media=abc",
            "media traversal": "media=../work/ok.txt",
        }
        for label, query in cases.items():
            self.assertNotFound(self.fetch(raw=query), label)
        self.assertEqual(self.fetch("ok.txt")[1], b"ok")  # the same file by a good path

    def test_file_a_path_of_exactly_1024_bytes_is_accepted(self):
        name = ("n" * 200 + "/") * 4 + "n" * 220  # 4 * 201 + 220 = 1024 bytes
        self.assertEqual(len(name.encode()), 1024)
        self.put(name, b"long")
        self.assertEqual(self.fetch(name)[:2], (200, b"long"))

    def test_file_refuses_a_symlink_to_a_file_inside_and_outside(self):
        self.put("real.txt", b"real")
        (self.outside / "secret.txt").write_text("secret")
        os.symlink(self.work / "real.txt", self.work / "inside.txt")
        os.symlink(self.outside / "secret.txt", self.work / "escape.txt")
        os.symlink("/etc/hostname", self.work / "etc.txt")
        for name in ("inside.txt", "escape.txt", "etc.txt"):
            self.assertNotFound(self.fetch(name), name)
        self.assertEqual(self.fetch("real.txt")[1], b"real")

    def test_file_refuses_a_symlinked_directory_component(self):
        (self.outside / "dir").mkdir()
        (self.outside / "dir" / "secret.txt").write_text("secret")
        self.put("real/inner.txt", b"inner")
        os.symlink(self.outside / "dir", self.work / "escape")
        os.symlink(self.work / "real", self.work / "alias")
        self.assertNotFound(self.fetch("escape/secret.txt"), "a link to a folder outside")
        self.assertNotFound(self.fetch("alias/inner.txt"), "a link to a folder inside")
        self.assertEqual(self.fetch("real/inner.txt")[1], b"inner")

    def test_file_refuses_a_hard_link(self):
        (self.outside / "token").write_text("sign-in")
        os.link(self.outside / "token", self.work / "token-copy")
        self.put("a.txt", b"a")
        os.link(self.work / "a.txt", self.work / "b.txt")  # two names inside the folder: nlink 2 for both
        for name in ("token-copy", "a.txt", "b.txt"):
            self.assertNotFound(self.fetch(name), name)
        os.unlink(self.work / "b.txt")
        self.assertEqual(self.fetch("a.txt")[1], b"a")  # one link again

    def test_file_refuses_a_fifo_at_once(self):
        os.mkfifo(self.work / "pipe")
        started = time.monotonic()
        self.assertNotFound(self.fetch("pipe", timeout=5), "a FIFO")
        self.assertLess(time.monotonic() - started, 4)

    def test_file_refuses_a_socket_and_a_device_name(self):
        sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(sock.close)
        sock.bind(str(self.work / "s"))
        self.assertNotFound(self.fetch("s"), "a socket")

    def test_media_serves_only_a_regular_file_of_the_media_folder(self):
        digest = hashlib.sha256(b"png-bytes").hexdigest()
        (self.dir / "media").mkdir(exist_ok=True)
        (self.dir / "media" / digest).write_bytes(b"png-bytes")
        status, body, headers = self.fetch(media=digest)
        self.assertEqual((status, body, headers["Content-Length"], headers["X-Content-Type-Options"]), (200, b"png-bytes", "9", "nosniff"))
        self.assertNotFound(self.fetch(media="0" * 64), "unknown media")
        self.assertNotFound(self.fetch(media=digest.upper()), "upper-case media")
        (self.dir / "media" / ("1" * 64)).mkdir()
        self.assertNotFound(self.fetch(media="1" * 64), "a directory")
        os.symlink("/etc/hostname", self.dir / "media" / ("2" * 64))
        self.assertNotFound(self.fetch(media="2" * 64), "a link")
        os.link(self.dir / "media" / digest, self.dir / "media" / ("3" * 64))
        self.assertNotFound(self.fetch(media="3" * 64), "a hard link")
        self.assertNotFound(self.fetch(media=digest, base=self.handle.base.replace(self.handle.id, "0" * 16)), "an unknown session")

    def test_media_is_not_a_way_into_the_session_folder(self):
        self.put("x.txt", b"x")
        for name in ("state.json", "../state.json", "work/x.txt", "events.jsonl", "media/" + "0" * 64):
            self.assertNotFound(self.fetch(raw="media=" + quote(name)), name)
            self.assertNotFound(self.fetch(name), name)  # and as a work path these do not exist there

    # --- streaming and the cap ---------------------------------------------------------------------------------------------

    def test_file_streams_a_big_file_with_an_exact_length(self):
        size = (48 << 20) + 12345
        path = self.work / "big.bin"
        digest = hashlib.sha256()
        with open(path, "wb") as out:
            written = 0
            block = os.urandom(1 << 20)
            while written < size:
                chunk = block[: min(len(block), size - written)]
                out.write(chunk)
                digest.update(chunk)
                written += len(chunk)
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=60)
        try:
            connection.request("GET", self.handle.base + "/file?path=big.bin", headers={"Authorization": "Bearer " + self.server.token})
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(int(response.getheader("Content-Length")), size)
            got, total = hashlib.sha256(), 0
            while True:
                chunk = response.read(1 << 20)
                if not chunk:
                    break
                got.update(chunk)
                total += len(chunk)
        finally:
            connection.close()
        self.assertEqual(total, size)
        self.assertEqual(got.hexdigest(), digest.hexdigest())

    def test_at_most_three_file_streams_at_a_time_then_503_busy(self):
        path = self.work / "stream.bin"
        with open(path, "wb") as out:
            out.write(os.urandom(1 << 20) * 64)  # 64 MiB: more than the socket buffers hold, so a slow reader keeps the stream open
        held = []
        request = (f"GET {self.handle.base}/file?path=stream.bin HTTP/1.0\r\nAuthorization: Bearer {self.server.token}\r\n\r\n").encode()
        try:
            for _ in range(3):
                client = socket.create_connection(("127.0.0.1", self.server.port), timeout=20)
                client.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
                client.sendall(request)
                head = b""
                while b"\r\n\r\n" not in head:
                    head += client.recv(1024)
                self.assertTrue(head.startswith(b"HTTP/1.0 200"), head[:80])
                held.append(client)
            status, body, headers = self.fetch("stream.bin")
            self.assertEqual(status, 503, body)
            self.assertEqual(body["code"], "busy")
            self.assertEqual(headers.get("Retry-After"), "1")
            self.assertEqual(self.ls()["entries"][0]["path"], "stream.bin")  # the listing is not one of the three
            held.pop().close()  # one stream ends: its slot comes back
            wait_for(lambda: self.fetch("stream.bin", timeout=30)[0] == 200 or None, timeout=30, what="a free slot")
        finally:
            for client in held:
                client.close()

    def test_a_stalled_reader_gives_its_slot_back(self):
        server = Server(CLASSES, args=Server.DEFAULT + ("--file-stall-seconds", "2"))
        self.addCleanup(server.close)
        handle = new_session(server)
        work = pathlib.Path(handle.snapshot()["work_dir"])
        with open(work / "stream.bin", "wb") as out:
            out.write(os.urandom(1 << 20) * 64)
        request = (f"GET {handle.base}/file?path=stream.bin HTTP/1.0\r\nAuthorization: Bearer {server.token}\r\n\r\n").encode()
        held = []
        self.addCleanup(lambda: [client.close() for client in held])
        for _ in range(3):  # three readers that take the head and then stop reading: the kernel keeps ACKing with a zero window
            client = socket.create_connection(("127.0.0.1", server.port), timeout=20)
            client.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            client.sendall(request)
            head = b""
            while b"\r\n\r\n" not in head:
                head += client.recv(1024)
            self.assertTrue(head.startswith(b"HTTP/1.0 200"), head[:80])
            held.append(client)
        self.assertEqual(server.request("GET", handle.base + "/file?path=stream.bin", timeout=30)[0], 503)
        started = time.time()
        wait_for(lambda: server.request("GET", handle.base + "/file?path=stream.bin", timeout=30)[0] == 200 or None, timeout=30, what="a slot freed by the stall limit")
        self.assertLess(time.time() - started, 20)

    def test_a_refused_open_does_not_keep_a_slot(self):
        for _ in range(10):
            self.assertNotFound(self.fetch("nothing.txt"))
        os.mkfifo(self.work / "p")
        for _ in range(5):
            self.assertNotFound(self.fetch("p", timeout=5))
        self.put("fine.txt", b"fine")
        for _ in range(8):
            self.assertEqual(self.fetch("fine.txt")[1], b"fine")


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class HostPreviewTest(unittest.TestCase):
    """GET /v1/acp/sessions/<id>/preview (docs/ACP.md section 4, Build 3 of the outputs work): an HTML page of the task folder as pictures. The page is drawn by a fake
    (tests/AcpServe.java --preview), so what is tested is everything the broker does around the browser: the path rules and the open it shares with GET .../file, the size cap,
    the answers for each way the drawing can fail, the time cap, the cap of two at a time, and where the pictures and the text are kept. The drawing itself (BrowserHost) runs on a
    device: lab/android-auth-lab/browser_test.py and the phone scenario acp_html_open."""

    PNG = b"\x89PNG\r\n\x1a\n"

    def serve(self, *args):
        server = Server(CLASSES, args=Server.DEFAULT + args)
        self.addCleanup(server.close)
        handle = new_session(server)
        work = pathlib.Path(handle.snapshot()["work_dir"])
        return server, handle, work

    def preview(self, server, handle, relative=None, raw=None, timeout=60, token="default"):
        query = raw if raw is not None else "path=" + quote(relative)
        return server.request("GET", handle.base + "/preview?" + query, timeout=timeout, token=token)

    @staticmethod
    def calls(server):
        log = server.dir / "preview-calls.log"
        return log.read_text().splitlines() if log.exists() else []

    def put(self, work, relative, data="<p>hi</p>"):
        path = work / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode())
        return path

    def media(self, server, handle, sha):
        return server.request("GET", handle.base + "/file?media=" + sha)

    def test_a_page_comes_back_as_pictures_and_text_kept_as_media_of_the_session(self):
        server, handle, work = self.serve("--preview", "ok")
        self.put(work, "out/report.html")
        status, body, headers = self.preview(server, handle, "out/report.html")
        self.assertEqual(status, 200, body)
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(body["title"], "A fake page")
        self.assertEqual(body["width"], 16)
        self.assertEqual(body["page_cut"], False)
        self.assertEqual(len(body["tiles"]), 2)
        for tile in body["tiles"]:
            self.assertRegex(tile["media"], r"^[0-9a-f]{64}$")
            self.assertEqual(tile["height"], 24)
            got, data, got_headers = self.media(server, handle, tile["media"])
            self.assertEqual(got, 200)
            self.assertTrue(data.startswith(self.PNG), "a picture")
            self.assertEqual((len(data), hashlib.sha256(data).hexdigest()), (tile["bytes"], tile["media"]), "named by its hash, sized exactly")
        self.assertNotEqual(body["tiles"][0]["media"], body["tiles"][1]["media"])
        got, text, _ = self.media(server, handle, body["text"]["media"])
        self.assertEqual((got, text.decode("utf-8")), (200, "Hello from the fake page \u00e9\n"))
        self.assertEqual((body["text"]["bytes"], body["text"]["cut"]), (len(text), False))
        self.assertEqual(self.calls(server), [f"{handle.id} work out/report.html"], "the drawer got the session, the work folder and the path as the broker opened it")
        self.assertEqual(self.preview(server, handle, "out/report.html")[1]["tiles"], body["tiles"], "the same page again: the same names (stored by content, no second copy)")

    def test_a_page_with_no_text_has_no_text_entry_and_a_cut_page_says_so(self):
        server, handle, work = self.serve("--preview", "notext")
        self.put(work, "a.html")
        body = self.preview(server, handle, "a.html")[1]
        self.assertNotIn("text", body)
        self.assertEqual(len(body["tiles"]), 2)
        server2, handle2, work2 = self.serve("--preview", "cut")
        self.put(work2, "long.htm")
        self.assertEqual(self.preview(server2, handle2, "long.htm")[1]["page_cut"], True)

    def test_an_svg_is_a_page_of_the_same_route_with_the_same_path_rules_and_no_text(self):
        server, handle, work = self.serve("--preview", "ok")
        self.put(work, "art/book 24.svg", '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><script>alert(1)</script></svg>')
        self.put(work, ".secret.svg")
        self.put(work, "pic.png")
        self.put(work, "a.svgz")
        status, body, _ = self.preview(server, handle, "art/book 24.svg")
        self.assertEqual(status, 200, body)
        self.assertEqual(len(body["tiles"]), 2)
        self.assertNotIn("text", body, "an svg is a picture: it has no text, however the drawer's page reads")
        self.assertEqual(self.calls(server), [f"{handle.id} work art/book 24.svg"], "the drawer was given the svg as the broker opened it")
        for refused in (".secret.svg", "pic.png", "a.svgz", "missing.svg"):
            self.assertEqual(self.preview(server, handle, refused)[0], 404, refused)
        self.assertEqual(self.calls(server), [f"{handle.id} work art/book 24.svg"], "nothing refused was drawn")

    def test_an_svg_reply_names_the_bytes_it_was_drawn_from_and_their_secret_hint(self):
        import hashlib
        server, handle, work = self.serve("--preview", "ok")
        clean = b'<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>'
        self.put(work, "clean.svg", clean)
        self.put(work, "credentials.svg", clean)
        self.put(work, "page.html")
        body = self.preview(server, handle, "clean.svg")[1]
        self.assertEqual(body["source"], {"sha256": hashlib.sha256(clean).hexdigest(), "secret_hint": False})
        self.assertEqual(self.preview(server, handle, "credentials.svg")[1]["source"]["secret_hint"], True, "a key's name is a hint whatever the bytes")
        self.assertNotIn("source", self.preview(server, handle, "page.html")[1], "a page has no source identity: only an svg's original is exported")
        self.put(work, "clean.svg", b'<svg xmlns="http://www.w3.org/2000/svg" width="9" height="8"/>')
        self.assertNotEqual(self.preview(server, handle, "clean.svg")[1]["source"]["sha256"], body["source"]["sha256"], "other bytes of any length are another identity")

    def test_at_most_eight_pictures_are_named(self):
        server, handle, work = self.serve("--preview", "many")
        self.put(work, "a.html")
        self.assertEqual(len(self.preview(server, handle, "a.html")[1]["tiles"]), 8)

    def test_non_ascii_page_names_round_trip(self):
        server, handle, work = self.serve("--preview", "ok")
        self.put(work, "报告 é/页面 100%.html")
        status, body, _ = self.preview(server, handle, "报告 é/页面 100%.html")
        self.assertEqual(status, 200, body)
        self.assertEqual(self.calls(server), [f"{handle.id} work 报告 é/页面 100%.html"])

    def test_every_refused_path_is_the_same_404_and_nothing_is_drawn(self):
        server, handle, work = self.serve("--preview", "ok")
        self.put(work, "ok.html")
        self.put(work, "dir/inner.html")
        self.put(work, ".hidden.html")
        self.put(work, ".git/page.html")
        self.put(work, "notes.txt", "text")
        self.put(work, "page.xhtml")
        self.put(work, "page.html.txt")
        outside = pathlib.Path(handle.snapshot()["work_dir"]).parent.parent / ("outside-" + handle.id)
        outside.mkdir()
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / "secret.html").write_text("<p>secret</p>")
        os.symlink(work / "ok.html", work / "inside.html")
        os.symlink(outside / "secret.html", work / "escape.html")
        os.symlink(outside, work / "linkdir")
        os.link(outside / "secret.html", work / "hard.html")
        os.mkfifo(work / "pipe.html")
        cases = {
            "empty": "path=", "no path": "x=1", "no query": "", "an extra key": "path=ok.html&x=1", "media": "media=" + "0" * 64,
            "traversal": "path=" + quote("../../outside-" + handle.id + "/secret.html"), "traversal inside": "path=" + quote("dir/../ok.html"),
            "absolute": "path=" + quote(str(work / "ok.html")), "backslash": "path=" + quote("dir\\inner.html"), "NUL": "path=ok.html%00.png", "control": "path=ok%01.html",
            "dot segment": "path=" + quote("./ok.html"), "hidden file": "path=" + quote(".hidden.html"), "hidden folder": "path=" + quote(".git/page.html"),
            "trailing slash": "path=" + quote("ok.html/"), "a directory": "path=" + quote("dir"), "missing": "path=" + quote("nothing.html"),
            "not a page": "path=" + quote("notes.txt"), "xhtml": "path=" + quote("page.xhtml"), "a page name that is not the extension": "path=" + quote("page.html.txt"),
            "a link to a page inside": "path=" + quote("inside.html"), "a link to a page outside": "path=" + quote("escape.html"), "through a linked folder": "path=" + quote("linkdir/secret.html"),
            "a hard link": "path=" + quote("hard.html"), "a FIFO": "path=" + quote("pipe.html"),
            "too long": "path=" + quote("n" * 1025 + ".html"), "invalid UTF-8": "path=%FF%FE.html", "bad escape": "path=%G1",
        }
        for label, query in cases.items():
            status, body, _ = self.preview(server, handle, raw=query, timeout=10)
            self.assertEqual((status, body.get("code") if isinstance(body, dict) else body), (404, "not_found"), label)
        self.assertEqual(self.calls(server), [], "no refused path reached the drawer")
        self.assertEqual(self.preview(server, handle, "ok.html")[0], 200)  # the same folder with a good path
        self.assertEqual(self.calls(server), [f"{handle.id} work ok.html"])

    def test_a_work_folder_replaced_by_a_link_and_a_deleted_session_are_404(self):
        server, handle, work = self.serve("--preview", "ok")
        outside = work.parent.parent / ("outside-" + handle.id)
        outside.mkdir()
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / "page.html").write_text("<p>x</p>")
        shutil.rmtree(work)
        os.symlink(outside, work)
        self.assertEqual(self.preview(server, handle, "page.html")[0], 404)
        gone = new_session(server)
        self.assertEqual(server.post(gone.base + f"/delete?client={gone.client}", {})[0], 200)
        self.assertEqual(self.preview(server, gone, "page.html")[0], 404)
        self.assertEqual(self.calls(server), [])

    def test_the_page_file_is_capped_at_4_mib(self):
        server, handle, work = self.serve("--preview", "ok")
        self.put(work, "exact.html", b"x" * (4 << 20))
        self.put(work, "over.html", b"x" * ((4 << 20) + 1))
        self.assertEqual(self.preview(server, handle, "exact.html")[0], 200)
        status, body, _ = self.preview(server, handle, "over.html")
        self.assertEqual((status, body["code"]), (413, "too_large"))
        self.assertEqual(self.calls(server), [f"{handle.id} work exact.html"], "the page over the cap was never drawn")

    def reads(self, server):
        import json
        return json.loads((server.dir / "preview-reads.json").read_text())

    def test_the_page_and_each_file_it_reads_come_from_one_checked_descriptor(self):
        server, handle, work = self.serve("--preview", "reads")
        outside = work.parent.parent / ("outside-" + handle.id)
        outside.mkdir()
        self.addCleanup(shutil.rmtree, outside, True)
        secret = outside / "secret.txt"
        secret.write_text("a sign-in file")
        self.put(work, "page.html", "<p>page</p>")
        self.put(work, "style.css", "a { color: red }")
        self.put(work, "sub/inner.css", "b { color: blue }")
        os.symlink(secret, work / "link.css")
        os.link(secret, work / "hard.css")
        self.put(work, ".hidden.css", "hidden")
        self.assertEqual((os.stat(work / "hard.css").st_ino, os.stat(work / "hard.css").st_nlink), (os.stat(secret).st_ino, 2), "the hard-link fixture is one inode with two links")
        (server.dir / "preview-go").write_text("go")
        status, body, _ = self.preview(server, handle, "page.html")
        self.assertEqual(status, 200, body)
        got = self.reads(server)
        sha = lambda text: hashlib.sha256(text.encode()).hexdigest()
        self.assertEqual(got["page"], sha("<p>page</p>"))
        self.assertEqual(got["style.css"], sha("a { color: red }"), "a file of the folder is read through the checked open")
        self.assertEqual(got["sub/inner.css"], sha("b { color: blue }"))
        for refused in ("link.css", "hard.css", ".hidden.css", "missing.css"):
            self.assertEqual(got[refused], "refused", refused)

    def test_a_path_changed_after_the_check_changes_nothing_the_page_gets(self):
        import json  # noqa: F401
        import threading
        server, handle, work = self.serve("--preview", "reads")
        outside = work.parent.parent / ("outside-" + handle.id)
        (outside / "sub").mkdir(parents=True)
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / "style.css").write_text("outside style")
        (outside / "sub" / "inner.css").write_text("outside inner")
        (outside / "page.html").write_text("<p>outside page</p>")
        self.put(work, "page.html", "<p>checked page</p>")
        self.put(work, "style.css", "checked style")
        answers = []
        thread = threading.Thread(target=lambda: answers.append(self.preview(server, handle, "page.html")))
        thread.start()
        deadline = time.time() + 15
        while not self.calls(server) and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(self.calls(server)), 1, "the drawer started")
        # After the broker's check and before the drawer reads anything: the page file is replaced, and the folder itself becomes a link to another folder of the app.
        self.put(work, "page.html", "<p>swapped page</p>")
        os.rename(work, work.parent / "work-moved")
        os.symlink(outside, work)
        (server.dir / "preview-go").write_text("go")
        thread.join()
        self.assertEqual(answers[0][0], 200, answers[0][1])
        got = self.reads(server)
        self.assertEqual(got["page"], hashlib.sha256(b"<p>checked page</p>").hexdigest(), "the page is what the checked descriptor held, not what the path names now")
        self.assertEqual(got["style.css"], hashlib.sha256(b"checked style").hexdigest(), "a file of the folder that was checked (held), not of the one the name links to now")
        self.assertEqual(got["sub/inner.css"], "refused", "the checked folder has no such file; the linked folder's is not served")

    def test_a_work_folder_replaced_by_another_real_folder_is_not_read(self):
        import threading
        server, handle, work = self.serve("--preview", "reads")
        self.put(work, "page.html", "<p>checked page</p>")
        self.put(work, "style.css", "checked style")
        answers = []
        thread = threading.Thread(target=lambda: answers.append(self.preview(server, handle, "page.html")))
        thread.start()
        deadline = time.time() + 15
        while not self.calls(server) and time.time() < deadline:
            time.sleep(0.02)
        # A real folder, not a link, now stands where the checked one was; it holds a single-link file of the same name.
        os.rename(work, work.parent / "work-moved")
        work.mkdir()
        (work / "style.css").write_text("replacement style")
        (server.dir / "preview-go").write_text("go")
        thread.join()
        self.assertEqual(answers[0][0], 200, answers[0][1])
        got = self.reads(server)
        self.assertEqual(got["page"], hashlib.sha256(b"<p>checked page</p>").hexdigest())
        self.assertEqual(got["style.css"], hashlib.sha256(b"checked style").hexdigest(), "the files come from the folder that was checked (held), not the replacement")

    def test_a_delete_while_a_page_is_being_drawn_wins_and_nothing_is_written_after_it(self):
        import threading
        server, handle, work = self.serve("--preview", "gate")
        self.put(work, "page.html", "<p>checked page</p>")
        session_dir = work.parent
        answers = []
        thread = threading.Thread(target=lambda: answers.append(self.preview(server, handle, "page.html")))
        thread.start()
        deadline = time.time() + 15
        while not self.calls(server) and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(self.calls(server)), 1, "the drawer is holding the render")
        self.assertEqual(server.post(handle.base + f"/delete?client={handle.client}", {})[0], 200, "the delete does not wait for a drawing")
        self.assertFalse(session_dir.exists(), "the session is gone")
        (server.dir / "preview-go").write_text("go")
        thread.join()
        self.assertEqual(answers[0][0], 404, "the drawing that finished after the delete is refused")
        self.assertFalse(session_dir.exists(), "its pictures did not bring the folder back, nor leave a half-deleted session")

    def test_a_phone_that_drops_the_request_is_seen_by_the_drawer(self):
        import socket
        server, handle, work = self.serve("--preview", "watch")
        self.put(work, "page.html", "<p>x</p>")
        peer = socket.create_connection(("127.0.0.1", server.port), timeout=10)
        try:
            request = f"GET {handle.base}/preview?path=page.html HTTP/1.0\r\nAuthorization: Bearer {server.token}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            peer.sendall(request.encode())
            deadline = time.time() + 15
            while not self.calls(server) and time.time() < deadline:
                time.sleep(0.02)
            self.assertEqual(len(self.calls(server)), 1, "the drawer started")
        finally:
            peer.close()  # the phone's Cancel closes the connection
        watch = server.dir / "preview-watch"
        deadline = time.time() + 8
        while not watch.exists() and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(watch.read_text() if watch.exists() else None, "gone", "the drawer was told the phone had gone, well before its own time")

    def test_descriptors_of_the_files_a_page_opens_are_closed(self):
        import json
        server, handle, work = self.serve("--preview", "ok")
        self.put(work, "a.html")
        self.put(work, "style.css", "x" * 1000)
        self.assertEqual(self.preview(server, handle, "a.html")[0], 200)
        (server.dir / "preview-mode").write_text("fds")
        self.assertEqual(self.preview(server, handle, "a.html")[0], 200)
        (server.dir / "preview-mode").write_text("ok")
        self.assertEqual(self.preview(server, handle, "a.html")[0], 200)
        counts = [int(line) for line in (server.dir / "preview-open.log").read_text().split()]
        fds = json.loads((server.dir / "preview-fds.json").read_text())
        self.assertLessEqual(fds["closed"] - fds["before"], 1, "200 opens and closes leave no descriptor behind: " + str(fds))
        self.assertGreaterEqual(fds["held"] - fds["closed"], 20, "the 20 held ones are open until the call ends: " + str(fds))
        self.assertLessEqual(counts[2] - counts[0], 1, "the 20 left open are closed when the call ends: " + str(counts))

    def test_each_way_the_drawing_can_fail_has_its_own_answer(self):
        expected = {"busy": (503, "busy"), "timeout": (504, "preview_timeout"), "unavailable": (501, "preview_unavailable"), "fail": (422, "preview_failed"),
                    "bomb": (422, "preview_failed"), "big": (422, "preview_failed")}
        for mode, want in expected.items():
            with self.subTest(mode=mode):
                server, handle, work = self.serve("--preview", mode)
                self.put(work, "a.html")
                status, body, headers = self.preview(server, handle, "a.html")
                self.assertEqual((status, body["code"]), want, body)
                self.assertIn("error", body)
                if status == 503:
                    self.assertEqual(headers.get("Retry-After"), "2")
        server, handle, work = self.serve("--preview", "fail")
        self.put(work, "a.html")
        self.assertEqual(self.preview(server, handle, "a.html")[1]["error"], "The page did not load.", "the drawer's own sentence reaches the phone")

    def test_a_host_with_no_drawer_answers_501_and_still_404s_a_bad_path(self):
        server, handle, work = self.serve()
        self.put(work, "a.html")
        status, body, _ = self.preview(server, handle, "a.html")
        self.assertEqual((status, body["code"]), (501, "preview_unavailable"))
        self.assertEqual(self.preview(server, handle, "../a.html")[0], 404)

    def test_the_whole_call_has_a_time_cap_and_a_slot_is_given_back(self):
        server, handle, work = self.serve("--preview", "slow", "--preview-seconds", "1")
        self.put(work, "a.html")
        for _ in range(4):  # more calls than the two slots: each one ends at the cap and frees its slot
            started = time.time()
            status, body, _ = self.preview(server, handle, "a.html")
            self.assertEqual((status, body["code"]), (504, "preview_timeout"))
            self.assertGreaterEqual(time.time() - started, 0.9)
            self.assertLess(time.time() - started, 6)

    def test_two_pages_at_a_time_and_a_third_is_busy_at_once(self):
        import threading
        server, handle, work = self.serve("--preview", "hold")
        self.put(work, "a.html")
        answers = []
        def ask():
            started = time.time()
            answers.append((self.preview(server, handle, "a.html")[0], time.time() - started))
        threads = [threading.Thread(target=ask) for _ in range(2)]
        for thread in threads:
            thread.start()
            time.sleep(0.3)
        third = self.preview(server, handle, "a.html", timeout=10)
        self.assertEqual((third[0], third[1]["code"]), (503, "busy"))
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(status for status, _ in answers), [200, 200])
        self.assertEqual(self.preview(server, handle, "a.html")[0], 200, "the slots are free again")

    def test_the_pictures_of_one_task_are_not_served_for_another(self):
        server, handle, work = self.serve("--preview", "ok")
        self.put(work, "a.html")
        body = self.preview(server, handle, "a.html")[1]
        other = new_session(server)
        for sha in [tile["media"] for tile in body["tiles"]] + [body["text"]["media"]]:
            self.assertEqual(self.media(server, other, sha)[0], 404)

    def test_the_route_needs_the_token_and_only_get(self):
        server, handle, work = self.serve("--preview", "ok")
        self.put(work, "a.html")
        self.assertEqual(self.preview(server, handle, "a.html", token=None)[0], 401)
        self.assertEqual(self.preview(server, handle, "a.html", token="wrong")[0], 401)
        self.assertEqual(server.request("POST", handle.base + "/preview?path=a.html", body={})[0], 404)
        self.assertEqual(self.calls(server), [])


def http_length(response):
    """The size of the JSON body a request returned (status, parsed, headers)."""
    return int(response[2]["Content-Length"])


if __name__ == "__main__":
    unittest.main()
