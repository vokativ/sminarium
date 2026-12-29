"""Sign in to Mistral Vibe without a terminal or a browser on this device (the app's sign-in step for the `vibe` harness).

    vibe-login.py            sign in: hand one https link to the app, wait while the user opens it (on any device) and signs in
                             to Mistral, then store the API key the sign-in mints (Vibe's own code: ~/.vibe/.env here, as
                             there is no OS keyring). Exit 0 when a key is stored.
    vibe-login.py --status   exit 0 when a key is stored and Mistral does not refuse it (a network failure counts as "not
                             refused": the key is there), 1 when there is none or Mistral refuses it
    vibe-login.py --logout   remove the stored key; exit 0

This is the delegated browser sign-in of Vibe's ACP server (vibe/acp/auth.py AcpAuthController): start an attempt, show its
URL, complete it by polling. Run with the app's glibc Python and the VIBE_HOME of the harness. Output is fixed words; the link
does not travel as text, because the app's redaction masks the one-time `complete_token=...` in it. The app names a private file in
PHONEAGENT_LOGIN_LINK_FILE and this script writes ONE JSON line there, {"sign_in_url": "<the whole link>"} (a temporary sibling
file, then a rename); only without that variable (run by hand) is the link printed. The key never leaves Vibe's own storage and is
never printed.
"""
import asyncio
import inspect
import json
import os
import sys


PERSIST_SETTINGS = ("persistProviderResult", "persistConsoleBaseUrlResult", "persistVibeBaseUrlResult")  # vibe/acp/auth.py _persist_credentials


def say(text):
    print(text, flush=True)


async def _maybe_await(value):
    return await value if inspect.isawaitable(value) else value


async def _open_controller():
    """Return (controller, agent_to_close). Supports Vibe <= 3.1.x / unit-test stubs and Vibe 3.2.9+ (VibeAcpAgent)."""
    from vibe.acp.auth import AcpAuthController

    try:
        return AcpAuthController(), None
    except TypeError:
        from vibe.acp.agent import VibeAcpAgent
        from vibe.core.config import load_dotenv_values
        from vibe.core.config.harness_files import init_harness_files_manager
        from vibe.core.paths import bootstrap_vibe_home

        bootstrap_vibe_home()
        init_harness_files_manager("user", "project")
        env_before = os.environ.copy()
        load_dotenv_values()
        agent = VibeAcpAgent(environ_before_dotenv_load=env_before)
        return agent._auth, agent


async def _close_agent(agent):
    if agent is not None:
        await agent.close()


def hand_over(link):
    """True when the link went to the app's channel file (mode 0600, renamed into place); False when there is no channel."""
    path = os.environ.get("PHONEAGENT_LOGIN_LINK_FILE")
    if not path:
        return False
    temporary = path + ".tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as out:
        out.write(json.dumps({"sign_in_url": link}) + "\n")
    os.replace(temporary, path)
    return True


async def login():
    controller, agent = await _open_controller()
    try:
        started = await controller.authenticate("browser-auth-delegated", {"action": "start"})
        details = (started.field_meta or {}).get("browser-auth-delegated", {})
        link, attempt = details.get("signInUrl"), details.get("attemptId")
        if not link or not attempt:
            say("Sign-in could not start.")
            return 1
        # Identify OIDC from the attempt that actually started, never from signs_in_with_oidc() before start:
        # on an upgraded install with a legacy .env key, preflight can report api_key while _start_delegated() chooses OIDC.
        pending_oidc = getattr(controller, "_pending_oidc", None)
        oidc_attempt = details.get("flow") in ("browser", "device") or (
            isinstance(pending_oidc, dict) and attempt in pending_oidc
        )
        try:
            handed = hand_over(link)
        except OSError:
            say("Sign-in could not hand over the link.")
            return 1
        if handed:
            say("Open the sign-in link shown by the app.")
        else:
            say("Open this link and sign in to Mistral: " + link)
        say("Waiting for the sign-in.")
        finished = await controller.authenticate("browser-auth-delegated", {"action": "complete", "attemptId": attempt})
        # Vibe reports a failed key save as a result text, not an exception (api_key_persistence.persist_api_key): only an explicit
        # "completed" counts, and the text is never shown (it may carry a path or an error message).
        # On Vibe 3.2.9+, Mistral SaaS delegated browser sign-in uses OIDC and omits persistResult; verify the stored OIDC session directly.
        outcome = (finished.field_meta or {}).get("browser-auth-delegated") or {}
        if "persistResult" in outcome:
            if outcome.get("persistResult") != "completed":
                say("Signed in, but the key could not be saved.")
                return 1
        elif oidc_attempt:
            if outcome.get("status") != "completed":
                say("Signed in, but the key could not be saved.")
                return 1
            state = await _maybe_await(controller.status())
            if not state.can_use_active_provider:
                say("Signed in, but the key could not be saved.")
                return 1
            oidc_port = getattr(controller, "_oidc", None)
            if oidc_port is not None and hasattr(oidc_port, "has_session"):
                if not bool(await _maybe_await(oidc_port.has_session())):
                    say("Signed in, but the key could not be saved.")
                    return 1
            elif hasattr(controller, "signs_in_with_oidc"):
                if not bool(await _maybe_await(controller.signs_in_with_oidc())):
                    say("Signed in, but the key could not be saved.")
                    return 1
        else:
            say("Signed in, but the key could not be saved.")
            return 1
        # The same response also says whether the provider and the console/Vibe base URLs of this sign-in were written to config.toml ("completed" or
        # "failed"); the keys are there only when that write was needed. A key stored for settings that did not follow it is not a usable sign-in.
        if any(outcome.get(name, "completed") != "completed" for name in PERSIST_SETTINGS):
            say("Signed in, but the settings could not be saved.")
            return 1
        say("Signed in.")
        return 0
    finally:
        await _close_agent(agent)


async def _stored_key_state():
    """(has_key, api_base) from Vibe's own view of the credentials: environment, then ~/.vibe/.env, then the keyring."""
    controller, agent = await _open_controller()
    try:
        state = await _maybe_await(controller.status())
        context = await _maybe_await(controller._load_context())
        return state.can_use_active_provider, context.provider
    finally:
        await _close_agent(agent)


def stored_key_state():
    return asyncio.run(_stored_key_state())


def status():
    has_key, provider = stored_key_state()
    if not has_key:
        say("Not signed in.")
        return 1
    key = os.environ.get(provider.api_key_env_var or "")
    if key and provider.api_base.startswith("https://"):
        import urllib.error
        import urllib.request

        request = urllib.request.Request(provider.api_base.rstrip("/") + "/models", headers={"Authorization": "Bearer " + key})
        try:
            urllib.request.urlopen(request, timeout=20).close()
        except urllib.error.HTTPError as refused:
            if refused.code in (401, 403):
                say("Mistral refused the stored key.")
                return 1
        except OSError:
            say("Signed in (not checked: no answer from Mistral).")
            return 0
    say("Signed in.")
    return 0


async def _logout():
    controller, agent = await _open_controller()
    try:
        state = await _maybe_await(controller.status())
        if state.sign_out_available:
            await _maybe_await(controller.sign_out())
    finally:
        await _close_agent(agent)
    say("Signed out.")
    return 0


def logout():
    return asyncio.run(_logout())


def main(argv):
    if len(argv) > 2 or (len(argv) == 2 and argv[1] not in ("--status", "--logout")):
        say("usage: vibe-login.py [--status|--logout]")
        return 2
    try:
        if len(argv) == 2 and argv[1] == "--status":
            return status()
        if len(argv) == 2:
            return logout()
        return asyncio.run(login())
    except SystemExit:
        raise
    except BaseException as error:  # fixed words: Vibe's own error text may name a URL or a response, never the key
        say(f"Sign-in failed: {type(error).__name__}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
