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
import json
import os
import sys


PERSIST_SETTINGS = ("persistProviderResult", "persistConsoleBaseUrlResult", "persistVibeBaseUrlResult")  # vibe/acp/auth.py _persist_credentials


def say(text):
    print(text, flush=True)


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
    from vibe.acp.auth import AcpAuthController

    controller = AcpAuthController()
    started = await controller.authenticate("browser-auth-delegated", {"action": "start"})
    details = (started.field_meta or {}).get("browser-auth-delegated", {})
    link, attempt = details.get("signInUrl"), details.get("attemptId")
    if not link or not attempt:
        say("Sign-in could not start.")
        return 1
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
    outcome = (finished.field_meta or {}).get("browser-auth-delegated") or {}
    if outcome.get("persistResult") != "completed":
        say("Signed in, but the key could not be saved.")
        return 1
    # The same response also says whether the provider and the console/Vibe base URLs of this sign-in were written to config.toml ("completed" or
    # "failed"); the keys are there only when that write was needed. A key stored for settings that did not follow it is not a usable sign-in.
    if any(outcome.get(name, "completed") != "completed" for name in PERSIST_SETTINGS):
        say("Signed in, but the settings could not be saved.")
        return 1
    say("Signed in.")
    return 0


def stored_key_state():
    """(has_key, api_base) from Vibe's own view of the credentials: environment, then ~/.vibe/.env, then the keyring."""
    from vibe.acp.auth import AcpAuthController

    controller = AcpAuthController()
    state = controller.status()
    provider = controller._load_context().provider
    return state.can_use_active_provider, provider


def status():
    import os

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


def logout():
    from vibe.acp.auth import AcpAuthController

    controller = AcpAuthController()
    if controller.status().sign_out_available:
        controller.sign_out()
    say("Signed out.")
    return 0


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
