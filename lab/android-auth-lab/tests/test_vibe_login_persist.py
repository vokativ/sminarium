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


class Vibe329AsyncAgentTest(unittest.TestCase):
    MODULES = (
        "vibe", "vibe.acp", "vibe.acp.auth", "vibe.acp.agent",
        "vibe.core", "vibe.core.config", "vibe.core.config.harness_files", "vibe.core.paths",
    )

    def tearDown(self):
        for name in self.MODULES:
            sys.modules.pop(name, None)

    def load_v329(self, *, status_field="completed", can_use=True, settings=None, sign_out_available=True,
                  start_flow="device", track_pending_oidc=True, initial_oidc=True, saved_oidc=True,
                  persist_result=None, legacy_env_key=False):
        events = []
        session_state = {"oidc": initial_oidc}

        class Response:
            def __init__(self, meta):
                self.field_meta = meta

        class State:
            def __init__(self):
                self.can_use_active_provider = can_use or legacy_env_key or session_state["oidc"]
                self.sign_out_available = sign_out_available

        class Provider:
            api_key_env_var = ""
            api_base = "http://127.0.0.1"

        class Context:
            provider = Provider()

        class OidcPort:
            async def has_session(self):
                return session_state["oidc"]

        class Controller:
            def __init__(self, *, context_loader, oidc_setup):
                events.append(("init", context_loader, oidc_setup))
                self._oidc = OidcPort()
                self._pending_oidc = {}

            async def signs_in_with_oidc(self):
                # Mirrors Vibe 3.2.9: returns False when a legacy .env key is active until OIDC completes.
                return session_state["oidc"]

            async def status(self):
                return State()

            async def _load_context(self):
                return Context()

            async def sign_out(self):
                events.append(("sign_out",))

            async def authenticate(self, method, arguments):
                if arguments["action"] == "start":
                    meta = {"signInUrl": "https://console.example/x", "attemptId": "a1"}
                    if start_flow is not None:
                        meta["flow"] = start_flow
                    if track_pending_oidc:
                        self._pending_oidc["a1"] = Provider()
                    return Response({"browser-auth-delegated": meta})
                self._pending_oidc.pop("a1", None)
                if status_field == "completed" and saved_oidc:
                    session_state["oidc"] = True
                meta = {"attemptId": "a1", "status": status_field}
                if persist_result is not None:
                    meta["persistResult"] = persist_result
                meta.update(settings or {})
                return Response({"browser-auth-delegated": meta})

        class Agent:
            def __init__(self, *, environ_before_dotenv_load=None):
                events.append(("agent_init", environ_before_dotenv_load is not None))
                self._auth = Controller(context_loader="loader", oidc_setup="oidc")

            async def close(self):
                events.append(("agent_close",))

        mods = {name: types.ModuleType(name) for name in self.MODULES}
        mods["vibe.acp.auth"].AcpAuthController = Controller
        mods["vibe.acp.agent"].VibeAcpAgent = Agent
        mods["vibe.core.config"].load_dotenv_values = lambda: events.append(("dotenv",))
        mods["vibe.core.config.harness_files"].init_harness_files_manager = lambda *args: events.append(("harness_files", args))
        mods["vibe.core.paths"].bootstrap_vibe_home = lambda: events.append(("bootstrap",))
        sys.modules.update(mods)
        spec = importlib.util.spec_from_file_location("vibe_login_v329_under_test", LOGIN)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module, events

    def test_v329_oidc_login_succeeds_and_closes_agent(self):
        module, events = self.load_v329(status_field="completed", can_use=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = asyncio.run(module.login())
        self.assertEqual(code, 0)
        self.assertIn("Signed in.", out.getvalue())
        self.assertIn(("bootstrap",), events)
        self.assertIn(("harness_files", ("user", "project")), events)
        self.assertIn(("dotenv",), events)
        self.assertIn(("agent_close",), events)

    def test_v329_legacy_env_key_to_oidc_transition_succeeds(self):
        # Upgraded install: preflight signs_in_with_oidc() is False because of legacy .env key, yet _start_delegated() chooses OIDC.
        module, events = self.load_v329(initial_oidc=False, saved_oidc=True, legacy_env_key=True, can_use=False)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = asyncio.run(module.login())
        self.assertEqual(code, 0)
        self.assertIn("Signed in.", out.getvalue())
        self.assertIn(("agent_close",), events)

    def test_v329_legacy_env_key_to_oidc_fails_when_oidc_session_not_stored(self):
        # can_use_active_provider stays True from legacy .env, so missing OIDC session must still fail.
        module, events = self.load_v329(initial_oidc=False, saved_oidc=False, legacy_env_key=True, can_use=False)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = asyncio.run(module.login())
        self.assertEqual(code, 1)
        self.assertIn("the key could not be saved", out.getvalue())
        self.assertNotIn("Signed in.", out.getvalue())
        self.assertIn(("agent_close",), events)

    def test_v329_api_key_fallback_honors_persist_result_without_leaking_reason(self):
        module, events = self.load_v329(start_flow=None, track_pending_oidc=False, initial_oidc=False, saved_oidc=False, persist_result="completed")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(asyncio.run(module.login()), 0)
        self.assertIn("Signed in.", out.getvalue())
        module, events = self.load_v329(start_flow=None, track_pending_oidc=False, initial_oidc=False, saved_oidc=False, persist_result=REASON)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(asyncio.run(module.login()), 1)
        self.assertNotIn("FAKEreasonText", out.getvalue())
        self.assertNotIn("/data/x", out.getvalue())

    def test_v329_oidc_login_fails_when_status_not_completed_or_key_unusable(self):
        for status_field, can_use, saved_oidc in (("failed", True, True), ("completed", False, False)):
            with self.subTest(status_field=status_field, can_use=can_use):
                module, events = self.load_v329(status_field=status_field, can_use=can_use, initial_oidc=False, saved_oidc=saved_oidc)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = asyncio.run(module.login())
                self.assertEqual(code, 1)
                self.assertNotIn("Signed in.", out.getvalue())
                self.assertIn(("agent_close",), events)

    def test_v329_oidc_login_fails_when_settings_write_fails(self):
        module, events = self.load_v329(settings={"persistProviderResult": "failed"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = asyncio.run(module.login())
        self.assertEqual(code, 1)
        self.assertNotIn("Signed in.", out.getvalue())
        self.assertIn(("agent_close",), events)

    def test_v329_status_and_logout_close_agent(self):
        module, events = self.load_v329(can_use=False, initial_oidc=False, sign_out_available=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(module.status(), 1)
            self.assertEqual(module.logout(), 0)
        self.assertIn(("sign_out",), events)
        self.assertEqual(events.count(("agent_close",)), 2)


if __name__ == "__main__":
    unittest.main()
