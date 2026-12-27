"""LoginLinkChannel (src/LoginLinkChannel.java), the structured channel for Mistral Vibe's sign-in link, and vibe-login.py's side of it.

    python3 -m unittest lab/android-auth-lab/tests/test_login_link_channel.py -v

The app's Redactor masks `token=<value>` in a harness's printed text, which cut the one-time `complete_token` out of Mistral's
link, so for the `vibe` login the link goes through a private file instead (SessionRunner names it in PHONEAGENT_LOGIN_LINK_FILE;
the script writes one JSON line {"sign_in_url": ...}; the app keeps the link in memory and deletes the file at once). What runs here:
  * tests/LoginLinkChannelCheck.java: every right and wrong shape of the file, on a JVM;
  * vibe-login.py's hand_over() with the real Python: the file's mode, the one line, the rename, the printed words;
  * tests/test_logins.py (LoginsTest: the live login record, the files of the scripted session and the end of the session).
No device. SessionRunner itself is Android code; the stub harness (tests/StubLogins.java) uses the real LoginLinkChannel the same way
(evidence label [ws]: what SessionRunner holds on the tablet is not measured here).
"""
import asyncio
import contextlib
import io
import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(HERE))
from test_jobserver import BIN, JAR  # noqa: E402

LOGIN = LAB / "assets" / "vibe-login.py"


@unittest.skipUnless(BIN and JAR, "needs JDK 17 and the SDK's android-36 android.jar")
class ChannelShapes(unittest.TestCase):
    def test_every_shape_on_a_jvm(self):
        build = pathlib.Path(tempfile.mkdtemp(prefix="login-link-"))
        self.addCleanup(shutil.rmtree, build, True)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "-source", "8", "-target", "8", "-Xlint:-options", "-nowarn", "-bootclasspath", JAR,
                        "-d", build, LAB / "src/LoginLinkChannel.java", LAB / "src/Json.java"], check=True)
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "17", "-cp", build, "-d", build, HERE / "LoginLinkChannelCheck.java"], check=True)
        done = subprocess.run([BIN / "java", "-cp", build, "com.vokativ.phoneagent.authlab.LoginLinkChannelCheck"], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ALL PASS", done.stdout)
        self.assertGreaterEqual(done.stdout.count("PASS "), 20)


class LoginScript(unittest.TestCase):
    """The script's hand_over(), with vibe's own imports out of the way (it imports them only inside login())."""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("vibe_login_under_test", LOGIN)
        cls.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.module)

    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="login-script-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.file = self.dir / "channel"
        self.old = os.environ.get("PHONEAGENT_LOGIN_LINK_FILE")
        self.addCleanup(lambda: os.environ.pop("PHONEAGENT_LOGIN_LINK_FILE", None) if self.old is None else os.environ.__setitem__("PHONEAGENT_LOGIN_LINK_FILE", self.old))

    def test_the_link_is_written_whole_as_one_json_line_with_mode_0600_and_no_temporary_file_is_left(self):
        link = "https://login.mistral.test/vibe/sign-in?process=abc&complete_token=0123456789abcdef0123456789abcdef"
        os.environ["PHONEAGENT_LOGIN_LINK_FILE"] = str(self.file)
        self.assertTrue(self.module.hand_over(link))
        text = self.file.read_text()
        self.assertTrue(text.endswith("\n") and text.count("\n") == 1)
        self.assertEqual(json.loads(text), {"sign_in_url": link})
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        self.assertEqual(os.listdir(self.dir), ["channel"])

    def test_without_the_variable_there_is_no_channel(self):
        os.environ.pop("PHONEAGENT_LOGIN_LINK_FILE", None)
        self.assertFalse(self.module.hand_over("https://a.test/x"))
        self.assertEqual(os.listdir(self.dir), [])

    LINK = "https://login.mistral.test/vibe/sign-in?process=abc&complete_token=0123456789abcdef0123456789abcdef"

    def run_login(self):
        """login() against a stub of Vibe's AcpAuthController that hands out LINK and completes: (exit code, what it printed)."""
        link = self.LINK

        class Response:
            def __init__(self, meta):
                self.field_meta = meta

        class Controller:
            async def authenticate(self, method, arguments):
                if arguments["action"] == "start":
                    return Response({"browser-auth-delegated": {"signInUrl": link, "attemptId": "a1"}})
                return Response({"browser-auth-delegated": {"persistResult": "completed"}})

        names = ("vibe", "vibe.acp", "vibe.acp.auth")
        saved = {name: sys.modules.get(name) for name in names}
        self.addCleanup(lambda: [sys.modules.pop(name, None) if old is None else sys.modules.__setitem__(name, old) for name, old in saved.items()])
        package, acp, auth = (types.ModuleType(name) for name in names)
        auth.AcpAuthController = Controller
        sys.modules.update(dict(zip(names, (package, acp, auth))))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = asyncio.run(self.module.login())
        return code, out.getvalue()

    def test_with_a_channel_the_link_goes_whole_to_the_file_and_nothing_printed_holds_any_of_it(self):
        os.environ["PHONEAGENT_LOGIN_LINK_FILE"] = str(self.file)
        code, printed = self.run_login()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(self.file.read_text()), {"sign_in_url": self.LINK})  # whole: no percent-escaped word in it
        for part in ("complete_token", "0123456789abcdef", "login.mistral.test", "https://"):
            self.assertNotIn(part, printed)
        self.assertEqual(os.listdir(self.dir), ["channel"])

    def test_without_a_channel_the_link_is_printed_unaltered_and_no_file_is_made(self):
        os.environ.pop("PHONEAGENT_LOGIN_LINK_FILE", None)
        code, printed = self.run_login()
        self.assertEqual(code, 0)
        self.assertIn(self.LINK, printed)
        self.assertEqual(os.listdir(self.dir), [])


if __name__ == "__main__":
    unittest.main()
