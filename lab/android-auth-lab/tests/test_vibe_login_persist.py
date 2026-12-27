"""vibe-login.py's sign-in step with a stub of Vibe's AcpAuthController: a completed sign-in whose key could not be saved (Vibe reports
that as persistResult "save_error:<reason>", not as an exception) must fail, with a fixed message that does not repeat the reason."""
import asyncio
import contextlib
import importlib.util
import io
import pathlib
import sys
import types
import unittest

LOGIN = pathlib.Path(__file__).resolve().parent.parent / "assets" / "vibe-login.py"
REASON = "save_error:[Errno 28] No space left /data/x/.vibe/.env FAKEreasonText"


def load(persist_result, settings=None):
    class Response:
        def __init__(self, meta):
            self.field_meta = meta

    class Controller:
        async def authenticate(self, method, arguments):
            if arguments["action"] == "start":
                return Response({"browser-auth-delegated": {"signInUrl": "https://console.example/x", "attemptId": "a1"}})
            meta = {"attemptId": "a1", "status": "completed"}
            if persist_result is not None:
                meta["persistResult"] = persist_result
            meta.update(settings or {})  # persistProviderResult, persistConsoleBaseUrlResult, persistVibeBaseUrlResult: present only when auth.py wrote config.toml
            return Response({"browser-auth-delegated": meta})

    package = types.ModuleType("vibe")
    acp = types.ModuleType("vibe.acp")
    auth = types.ModuleType("vibe.acp.auth")
    auth.AcpAuthController = Controller
    sys.modules.update({"vibe": package, "vibe.acp": acp, "vibe.acp.auth": auth})
    spec = importlib.util.spec_from_file_location("vibe_login_persist_under_test", LOGIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PersistTest(unittest.TestCase):
    def run_login(self, persist_result, settings=None):
        module = load(persist_result, settings)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = asyncio.run(module.login())
        return code, out.getvalue()

    def tearDown(self):
        for name in ("vibe", "vibe.acp", "vibe.acp.auth"):
            sys.modules.pop(name, None)

    def test_a_failed_key_save_fails_the_login_without_the_reason(self):
        code, printed = self.run_login(REASON)
        self.assertEqual(code, 1)
        self.assertNotIn("FAKEreasonText", printed)
        self.assertNotIn("/data/x", printed)

    def test_a_missing_persist_result_fails_the_login(self):
        self.assertEqual(self.run_login(None)[0], 1)

    def test_a_completed_save_succeeds(self):
        self.assertEqual(self.run_login("completed")[0], 0)

    def test_a_settings_write_that_failed_fails_the_login_whichever_of_the_three_it_was(self):
        # The key was saved, but vibe/acp/auth.py reports the provider / console URL / Vibe URL write of the same sign-in as "failed".
        for name in ("persistProviderResult", "persistConsoleBaseUrlResult", "persistVibeBaseUrlResult"):
            with self.subTest(name=name):
                code, printed = self.run_login("completed", {name: "failed"})
                self.assertEqual(code, 1)
                self.assertNotIn("Signed in.", printed)

    def test_settings_writes_that_completed_do_not_stop_the_login(self):
        done = {"persistProviderResult": "completed", "persistConsoleBaseUrlResult": "completed", "persistVibeBaseUrlResult": "completed"}
        self.assertEqual(self.run_login("completed", done)[0], 0)


if __name__ == "__main__":
    unittest.main()
