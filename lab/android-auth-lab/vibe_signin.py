#!/usr/bin/env python3
"""vibe_signin: the owner's Mistral Vibe sign-in, started from the workstation through the tablet's own job server (docs/JOB_API.md
`/v1/logins`, mode `open_link`). No app on the daily phone is involved: the owner opens one https link in ANY browser (this
workstation's, the daily phone's) and signs in to Mistral there.

    scripts/tablet python3 lab/android-auth-lab/vibe_signin.py [--open] [--output <new-file>.jsonl]
    scripts/tablet python3 lab/android-auth-lab/vibe_signin.py --check        (everything but the sign-in itself; no link is made)

Why any browser works (Vibe 3.0.4 source, vibe/setup/auth/browser_sign_in.py and http_browser_sign_in_gateway.py): the sign-in is a
process on Mistral's server. Vibe posts a PKCE challenge to `<api>/vibe/sign-in`, gets `sign_in_url` and `poll_url` back, and then
polls `poll_url` every 3 s until it says `completed`; it exchanges the result with its PKCE verifier. There is no local callback
server and no redirect to localhost, so the tablet needs no open port and the link need not be opened on the tablet.

What it does, in order (the tablet lock must be held: run it under scripts/tablet; an emulator serial is exempt):
  1. wakes the screen; starts the app's job server (`action=jobserver`, no test mode); forwards 8766; reads the job server's token
     from the device when the workstation has none or the server answers 401 (the token is never printed or put in a result row);
  2. refuses when the installed build has no `vibe` harness, or when the account is already signed in (`--again` overrides);
  3. `POST /v1/logins {"harness": "vibe", "provider": null, "action": "login"}` and polls it: prints the link ONCE, to stdout only
     (never to a result row or a log: whoever approves the link decides which Mistral account the tablet gets, so show it to the
     owner and nobody else); `--open` also hands it to this workstation's browser (xdg-open);
  4. waits until the login ends by itself (done, failed, cancelled, timed_out); Ctrl-C cancels it; then reads `/v1/accounts`.
The Mistral API key is minted and stored by Vibe itself in ~/.vibe/.env of the harness home; this script never reads it.

Exit codes: 0 signed in (or already, or --check passed); 1 the sign-in did not end `done` or the account is not signed in after it;
2 not usable (no lock, no device, build without Vibe, server unreachable); 3 the tablet is busy with another sign-in or a job.
Result rows (--output, appended): check, result PASS/FAIL/ERROR, the login's end state, seconds, the installed APK's sha256.
"""
import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.parse

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "client"))
import runner_common as rc  # noqa: E402
from jobclient import ApiError, JobClient  # noqa: E402

PACKAGE = "com.vokativ.phoneagent.authlab"
URL = "http://127.0.0.1:8766"
TOKEN_FILE = "~/.config/phone-based-agent/app/jobserver-token"
TERMINAL = ("done", "failed", "cancelled", "timed_out")
POLL_SECONDS, WAKE_SECONDS, START_SECONDS = 2.0, 60.0, 60.0


def apk_sha256(serial):
    """sha256 of the installed APK, read on the device (a result without it is not evidence: TESTING.md)."""
    shown = rc.adb(serial, "shell", "pm", "path", PACKAGE).strip().splitlines()
    path = shown[0].removeprefix("package:") if shown else ""
    found = re.match(r"[0-9a-f]{64}", rc.adb(serial, "shell", "sha256sum", path)) if path else None
    return found[0] if found else None


def wake(serial):
    rc.adb(serial, "shell", "input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard", check=False)


def fetch_token(serial, token_file):
    """Copies the job server's token from the app's private files to token_file (mode 0600) without printing it."""
    done = subprocess.run(["adb", "-s", serial, "exec-out", "run-as", PACKAGE, "cat", "files/jobserver/token"], capture_output=True, timeout=60)
    token = done.stdout.decode("ascii", "replace").strip()
    if done.returncode != 0 or not re.fullmatch(r"[0-9a-f]{64}", token):
        raise rc.AdbError("cannot read the job server's token from the app (is the app installed, and has the server ever started?)")
    path = pathlib.Path(os.path.expanduser(token_file))
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(str(path) + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        handle.write(token + "\n")
    os.replace(str(path) + ".new", path)


def start_server(serial, url, token_file, make_client=JobClient):
    """The server running, port 8766 forwarded, a client that it accepts, and its health. Raises rc.AdbError or ApiError."""
    wake(serial)
    rc.adb(serial, "shell", "am", "start", "-n", PACKAGE + "/.AuthLabActivity", "--es", "action", "jobserver")
    port = urllib.parse.urlsplit(url).port
    rc.adb(serial, "forward", f"tcp:{port}", f"tcp:{port}")
    if not pathlib.Path(os.path.expanduser(token_file)).is_file():
        fetch_token(serial, token_file)
    client, refreshed, end, last = make_client(url, token_file=token_file), False, time.monotonic() + START_SECONDS, None
    while time.monotonic() < end:
        try:
            return client, client.health()
        except ApiError as error:
            last = error
            if error.status == 401 and not refreshed:  # a token from an earlier install of the app
                fetch_token(serial, token_file)
                client, refreshed = make_client(url, token_file=token_file), True
                continue
        time.sleep(2)
    raise ApiError(None, f"the job server did not answer within {START_SECONDS:.0f} s: {last}")


def account(client, harness="vibe"):
    for item in client.call("GET", "/v1/accounts").get("accounts", []):
        if item.get("harness") == harness:
            return item
    return {}


def sign_in(client, serial, say, open_link=False, opener=None):
    """Starts the login and follows it to its end. Returns (end state, seconds, message)."""
    login = client.call("POST", "/v1/logins", {"harness": "vibe", "provider": None, "action": "login"})["id"]
    began, shown, last_wake, state, message = time.monotonic(), False, time.monotonic(), "starting", ""
    try:
        while state not in TERMINAL:
            reply = client.call("GET", f"/v1/logins/{login}")
            state, message = reply["state"], reply.get("message") or ""
            link = reply.get("link")
            if link and not shown:
                if urllib.parse.urlsplit(link).scheme != "https":  # the handler below cancels the login
                    raise rc.AdbError("the sign-in offered a link that is not https; cancelled")
                shown = True
                say("OPEN THIS LINK in any browser and sign in to Mistral (nothing to paste back):")
                say(link)
                if open_link:
                    (opener or (lambda target: subprocess.run(["xdg-open", target], check=False)))(link)
            if state in TERMINAL:
                break
            if time.monotonic() - last_wake >= WAKE_SECONDS:
                wake(serial)
                last_wake = time.monotonic()
            time.sleep(POLL_SECONDS)
    except BaseException:
        try:
            client.call("POST", f"/v1/logins/{login}/cancel", {}, timeout=20)
        except Exception:
            pass
        raise
    return state, time.monotonic() - began, message


def main(argv=None, say=print):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--serial", default=os.environ.get("ANDROID_SERIAL"), help="adb serial (default: $ANDROID_SERIAL, which scripts/tablet sets)")
    parser.add_argument("--url", default=URL)
    parser.add_argument("--token-file", default=TOKEN_FILE)
    parser.add_argument("--open", action="store_true", help="also open the link in this workstation's default browser (xdg-open)")
    parser.add_argument("--again", action="store_true", help="sign in even if the account already shows as signed in")
    parser.add_argument("--check", action="store_true", help="start the server and look at the build and the account; make no sign-in")
    parser.add_argument("--output", help="JSONL file to append the result row to (never holds the link)")
    args = parser.parse_args(argv)
    if not args.serial:
        parser.error("no device: pass --serial, or run under scripts/tablet (it sets ANDROID_SERIAL)")
    if not args.serial.startswith("emulator-") and not os.environ.get("TABLET_LOCK_HELD"):
        parser.error("the tablet must be used under scripts/tablet (the lock); TABLET_LOCK_HELD is not set")
    row = {"check": "vibe_signin", "result": "ERROR", "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    code = 2
    try:
        row["apk_sha256"] = apk_sha256(args.serial)
        client, health = start_server(args.serial, args.url, args.token_file)
        if "vibe" not in (health.get("harnesses") or {}):
            say("The installed app build has no Mistral Vibe (its /v1/health lists no `vibe`). Install the build with Vibe first.")
            row["error"] = "build without vibe"
        else:
            state = account(client).get("state", "unknown")
            row["account_before"] = state
            if args.check:
                say(f"Ready: job server answers, build has Vibe {health['harnesses']['vibe']}, account state: {state}.")
                row["result"], code = "PASS", 0
            elif state == "signed_in" and not args.again:
                say("Mistral Vibe already shows as signed in on the tablet (use --again to sign in again).")
                row["result"], code = "PASS", 0
            else:
                end, seconds, message = sign_in(client, args.serial, say, open_link=args.open)
                after = account(client).get("state", "unknown")
                row.update(login_end=end, seconds=round(seconds, 1), account_after=after)
                say(f"Sign-in ended: {end}. {message}".strip())
                say(f"Mistral Vibe account on the tablet: {after}.")
                row["result"], code = ("PASS", 0) if end == "done" and after == "signed_in" else ("FAIL", 1)
    except ApiError as error:
        if error.status == 409:
            say(f"The tablet is busy with another sign-in or a job ({error.message}). Try again when it is done.")
            row["error"], code = "busy", 3
        else:
            say(f"Job server problem: {error.message}")
            row["error"] = str(error.message)[:200]
    except (rc.AdbError, TimeoutError, OSError) as error:
        say(f"Not usable: {error}")
        row["error"] = str(error)[:200]
    except KeyboardInterrupt:
        say("Interrupted; the sign-in was cancelled.")
        row["error"], code = "interrupted", 130
    if args.output:
        with open(args.output, "a") as handle:
            handle.write(json.dumps(row) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
