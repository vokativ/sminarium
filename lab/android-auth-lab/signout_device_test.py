#!/usr/bin/env python3
"""Sign out of an agent (POST /v1/accounts/<agent>/logout, D74; docs/PHONE_CLIENT.md 5.6) on a device, in the TEST-ONLY FIXTURE APP ONLY.

    python3 lab/pba_avd.py run --name pba-signout --port <even port> -- \\
        python3 lab/android-auth-lab/signout_device_test.py --apk <auth-lab-fixture.apk> --install --harness codex,claude,agy --output <new>.jsonl
    scripts/install-and-test --apk <auth-lab-fixture.apk> -- \\
        python3 lab/android-auth-lab/signout_device_test.py --output <new>.jsonl --uninstall-after

It refuses any package but com.vokativ.phoneagent.authlab.fixture (build.py --fixture): that copy has its own storage, so whatever this script
or the app does, the real app's sign-ins (files/harness/*) and accounts cache cannot be reached (owner, 23 November 2026, Q3). It talks only to the fixture's job server port (JobServer.FIXTURE_PORT, 8786), which the real app never binds. Every sign-in it
removes is a fake it planted itself (FAKE-<harness>-<random>), and no fake is ever printed or written to the output.

Checks, one JSON line each (PASS or FAIL; exit 0 only if all pass):
  fixture_only            the package under test is the fixture and is debuggable; the real app is not touched.
  confirm_checked         a wrong confirm, a paused or unknown agent: 400, nothing removed.
  busy_job                while a test-shell job runs: 409 busy job, nothing removed.
  <agent>_signed_out      per agent asked for: 200 removed true; its credential files are gone (Pi: no openai entry left; Vibe: no key in .env);
                          every other planted file is byte for byte as planted (Codex and Pi, both "ChatGPT", stay independent); the cache
                          says signed_out.
  <agent>_repeat          a second call: 200 removed false.
  vault_on_sign_out       with the fixture's vault on (fakes only): a sign-out of claude answers 200 (the app checked its newest sealed copy holds
                          no credential), and after the vault is off again claude's file did not come back while the others did, unchanged.
  replies_hold_no_fake    no reply of the run holds a planted value.
Not covered: a running ACP task of that agent (the second confirmation; workstation test tests/test_sign_out.py), the phone's screens
(phone_client_test.py scenario sign_out), and any real sign-in.
"""
import argparse
import base64
import hashlib
import http.client
import json
import pathlib
import secrets
import subprocess
import sys
import time

FIXTURE = "com.vokativ.phoneagent.authlab.fixture"
REAL = "com.vokativ.phoneagent.authlab"
PORT = 8786  # JobServer.FIXTURE_PORT
LOCAL = 18786
CREDENTIAL = {
    "codex": ["harness/codex/home/.codex/auth.json"],
    "claude": ["harness/claude/home/.claude/.credentials.json"],
    "agy": ["harness/agy/home/.gemini/antigravity-cli/antigravity-oauth-token", "harness/agy/home/.gemini/antigravity-cli/credentials.enc"],
    "pi": ["harness/pi/home/.pi/agent/auth.json"],
    "vibe": ["harness/vibe/home/.vibe/.env", "harness/vibe/home/.vibe/oidc_tokens.json"],
}
VIBE_AUTH_MECHANISM = "harness/vibe/home/.vibe/auth_mechanism.json"
OTHER = {  # a non-credential file per agent that must stay
    "codex": "harness/codex/home/.codex/config.toml",
    "claude": "harness/claude/home/.claude/settings.json",
    "agy": "harness/agy/home/.gemini/antigravity-cli/settings.json",
    "pi": "harness/pi/home/.pi/agent/settings.json",
    "vibe": "harness/vibe/home/.vibe/config.toml",
}


def adb(*args, check=True, data=None, timeout=120):
    done = subprocess.run(["adb", *args], input=data, capture_output=True, timeout=timeout)
    if check and done.returncode != 0:
        raise RuntimeError(f"adb {args[0]} failed ({done.returncode})")  # never the output: it could hold a planted value
    return done


def run_as(*command, data=None, check=True):
    return adb("exec-out", "run-as", FIXTURE, *command, data=data, check=check)


class Run:
    def __init__(self, output):
        self.output = output
        self.failures = 0
        self.seen = []
        self.fakes = {}
        self.token = None
        self.canaries = set()

    def record(self, check, ok, detail=None):
        line = {"check": check, "result": "PASS" if ok else "FAIL", "detail": detail, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        if not ok:
            self.failures += 1
        with open(self.output, "a") as out:
            out.write(json.dumps(line) + "\n")
        print(json.dumps(line), flush=True)

    def call(self, method, path, body=None, timeout=300):
        connection = http.client.HTTPConnection("127.0.0.1", LOCAL, timeout=timeout)
        data = None if body is None else json.dumps(body).encode()
        headers = {"Authorization": "Bearer " + self.token}
        if data is not None:
            headers["Content-Type"] = "application/json"
        try:
            connection.request(method, path, body=data, headers=headers)
            reply = connection.getresponse()
            content = reply.read()
            self.seen.append(content)
            return reply.status, (json.loads(content) if content else None)
        finally:
            connection.close()

    # --- the device -----------------------------------------------------------------------------------------------------------

    def plant(self, harnesses):
        """A fake at every credential path and a plain file at each OTHER path, for every agent (not only those signed out)."""
        self.fakes = {}
        for harness in CREDENTIAL:
            for path in CREDENTIAL[harness]:
                fake = f"FAKE-{harness}-{secrets.token_hex(12)}"
                self.fakes[path] = fake
                if harness == "pi":  # Pi's file holds an entry per provider: openai (the phone's) and a second one that must stay
                    other = f"FAKE-pi-keep-{secrets.token_hex(8)}"
                    self.fakes[path + "#keep"] = other
                    text = json.dumps({"openai": {"type": "oauth", "access": fake, "refresh": fake, "expires": int(time.time() * 1000) + 86_400_000,
                                                  "accountId": "fixture"},
                                       "anthropic": {"type": "api_key", "key": other}})
                elif path == CREDENTIAL["vibe"][1]:
                    text = json.dumps({"version": 1, "entries": {"cli-oidc:v1:tokens": json.dumps({"access_token": fake, "refresh_token": fake})}}) + "\n"
                elif harness == "vibe":
                    text = f"MISTRAL_API_KEY={fake}\n"
                else:
                    text = fake + "\n"
                self.write(path, text.encode())
            self.write(OTHER[harness], f"# planted by signout_device_test for {harness}\n".encode())
        self.write(VIBE_AUTH_MECHANISM, b'{"version":1,"mechanism":"oidc","source":"explicit"}\n')
        self.planted = {path: self.digest(path) for path in self.all_paths()}
        if None in self.planted.values():
            raise RuntimeError("a planted file could not be read back")
        self.canaries |= set(self.fakes.values())  # every value ever planted, for the final scan (replanting must not forget earlier ones)

    def all_paths(self):
        return [p for paths in CREDENTIAL.values() for p in paths] + list(OTHER.values()) + [VIBE_AUTH_MECHANISM]

    def write(self, path, data):
        # adb exec-out does not pass stdin on, so the planted bytes travel base64 in the command: fakes only, never printed or logged here.
        encoded = base64.b64encode(data).decode()
        run_as("sh", "-c", f"mkdir -p 'files/{str(pathlib.PurePosixPath(path).parent)}' && echo {encoded} | base64 -d > 'files/{path}'")

    def read(self, path):
        """The file's bytes, or None when nothing is at the path. adb exec-out does not pass the exit status on, so absence is said in-band."""
        f = f"files/{path}"
        # P<bytes> only when cat succeeded; A only when the directory was listed and the name is not in it; E for anything else.
        done = run_as("sh", "-c", f"if [ -e '{f}' ] || [ -L '{f}' ]; then if c=$(cat '{f}' | base64); then printf P; printf %s \"$c\" | base64 -d; else printf E; fi; "
                                  f"elif ls -a \"$(dirname '{f}')\" >/dev/null 2>&1; then printf A; else printf E; fi", check=False)
        if done.stdout[:1] == b"P":
            return done.stdout[1:]
        if done.stdout == b"A":
            return None
        raise RuntimeError("a fixture file could not be read: no proof either way")  # never counted as absent

    def digest(self, path):
        data = self.read(path)
        return None if data is None else hashlib.sha256(data).hexdigest()

    def content(self, path):
        data = self.read(path)
        return None if data is None else data.decode("utf-8", "replace")

    def start_server(self):
        adb("shell", "input", "keyevent", "KEYCODE_WAKEUP", check=False)
        adb("shell", "wm", "dismiss-keyguard", check=False)
        adb("shell", "am", "start", "-W", "-n", f"{FIXTURE}/{REAL}.AuthLabActivity", "--es", "action", "jobserver", "--es", "test_mode", "1")
        deadline = time.time() + 60
        while time.time() < deadline:
            token = self.read("jobserver/token")
            if token and token.strip():
                self.token = token.decode().strip()
                break
            time.sleep(1)
        if not self.token:
            raise RuntimeError("the fixture's job server made no token")
        adb("forward", f"tcp:{LOCAL}", f"tcp:{PORT}")
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                if self.call("GET", "/v1/health", timeout=10)[0] == 200:
                    return
            except OSError:
                pass
            time.sleep(1)
        raise RuntimeError("the fixture's job server did not answer")

    def vault(self, value):
        before = self.content("sessions/vault-switch.json")
        adb("shell", "am", "start", "-n", f"{FIXTURE}/{REAL}.AuthLabActivity", "--es", "action", "vault", "--es", "vault", value)
        deadline = time.time() + 60
        while time.time() < deadline:
            time.sleep(1)
            now = self.content("sessions/vault-switch.json")
            if now and now != before:
                return json.loads(now)
        return {"error": "no answer"}

    def accounts(self):
        return {a["harness"]: a for a in self.call("GET", "/v1/accounts")[1]["accounts"]}

    # --- the checks -----------------------------------------------------------------------------------------------------------

    def others_unchanged(self, removed):
        changed = [p for p in self.all_paths() if p not in removed and self.digest(p) != self.planted[p]]
        return changed

    def sign_out(self, harness):
        status, reply = self.call("POST", f"/v1/accounts/{harness}/logout", {"confirm": harness})
        removed = CREDENTIAL[harness] if harness not in ("pi", "vibe") else []
        problems = []
        if status != 200 or not (reply or {}).get("removed"):
            problems.append(f"answer {status}")  # never the reply: a regression could put a planted value in it
        if harness in ("codex", "claude", "agy"):
            problems += [f"still there: {p}" for p in CREDENTIAL[harness] if self.digest(p) is not None]
        elif harness == "pi":
            text = self.content(CREDENTIAL["pi"][0]) or ""
            if self.fakes[CREDENTIAL["pi"][0]] in text or '"openai"' in text:
                problems.append("Pi's openai entry is still there")
            if self.fakes[CREDENTIAL["pi"][0] + "#keep"] not in text:
                problems.append("Pi's other entry was removed")
            removed = CREDENTIAL["pi"]
        elif harness == "vibe":
            if self.fakes[CREDENTIAL["vibe"][0]] in (self.content(CREDENTIAL["vibe"][0]) or ""):
                problems.append("Vibe's key is still in .env")
            if self.digest(CREDENTIAL["vibe"][1]) is not None:
                problems.append("Vibe's oidc_tokens.json is still there")
            if self.digest(VIBE_AUTH_MECHANISM) is not None:
                problems.append("Vibe's auth_mechanism.json is still there")
            removed = [*CREDENTIAL["vibe"], VIBE_AUTH_MECHANISM]
        changed = self.others_unchanged(set(removed) | set(self.gone))
        if changed:
            problems.append(f"changed: {changed}")
        if self.accounts()[harness]["state"] != "signed_out":
            problems.append("the cache does not say signed_out")
        self.gone |= set(removed)
        self.record(f"{harness}_signed_out", not problems, "; ".join(problems) or None)
        status, reply = self.call("POST", f"/v1/accounts/{harness}/logout", {"confirm": harness})
        ok = status == 200 and reply.get("removed") is False
        self.record(f"{harness}_repeat", ok, None if ok else f"answer {status}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", required=True)
    parser.add_argument("--harness", default="codex,claude,agy,pi,vibe")
    parser.add_argument("--apk", help="install this APK first (the emulator path; on the tablet scripts/install-and-test installs it)")
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--uninstall-after", action="store_true", help="remove the fixture app at the end (it holds only fakes)")
    parser.add_argument("--skip-vault", action="store_true")
    arguments = parser.parse_args()
    harnesses = [h for h in arguments.harness.split(",") if h]
    if not set(harnesses) <= set(CREDENTIAL):
        parser.error("unknown agent in --harness")
    if pathlib.Path(arguments.output).exists():
        parser.error("the output file exists: use a new name")
    run = Run(arguments.output)
    run.gone = set()
    try:
        if arguments.install:
            badging = subprocess.run(["aapt2", "dump", "badging", arguments.apk], capture_output=True, text=True).stdout
            if f"package: name='{FIXTURE}'" not in badging:
                raise SystemExit("the APK is not the fixture: refusing to install it")
            adb("install", "-r", arguments.apk, timeout=2400)
        packages = adb("shell", "pm", "list", "packages", FIXTURE).stdout.decode()
        debuggable = run_as("id", check=False).returncode == 0
        run.record("fixture_only", f"package:{FIXTURE}\n" in packages + "\n" and debuggable, None if debuggable else "not installed or not debuggable")
        if run.failures:
            return 1
        run.start_server()
        run.plant(harnesses)

        problems = []
        for path, body in (("/v1/accounts/codex/logout", {"confirm": "pi"}), ("/v1/accounts/codex/logout", {}),
                           ("/v1/accounts/omp/logout", {"confirm": "omp"}), ("/v1/accounts/nobody/logout", {"confirm": "nobody"})):
            status, _ = run.call("POST", path, body)
            if status != 400:
                problems.append(f"{path} {body}: {status}")
        if run.others_unchanged(set()):
            problems.append("a file changed")
        run.record("confirm_checked", not problems, "; ".join(problems) or None)

        status, job = run.call("POST", "/v1/jobs", {"harness": "test-shell", "prompt": "sleep 120\n", "timeout": 300})
        busy = None
        if status == 201:
            deadline = time.time() + 60
            while time.time() < deadline and run.call("GET", f"/v1/jobs/{job['id']}")[1]["state"] != "running":
                time.sleep(0.5)
            busy = run.call("POST", "/v1/accounts/agy/logout", {"confirm": "agy"})
            run.call("POST", f"/v1/jobs/{job['id']}/cancel", {})
        ok = busy is not None and busy[0] == 409 and busy[1].get("busy") == "job" and not run.others_unchanged(set())
        run.record("busy_job", ok, None if ok else f"job {status}, answer {busy[0] if busy else None}")
        deadline = time.time() + 90
        while status == 201 and time.time() < deadline and run.call("GET", f"/v1/jobs/{job['id']}")[1]["state"] not in ("exited", "failed", "cancelled"):
            time.sleep(0.5)

        for harness in harnesses:
            run.sign_out(harness)

        if not arguments.skip_vault and "claude" in harnesses:
            run.plant(harnesses)
            run.gone = set()
            on = run.vault("on")
            status, reply = run.call("POST", "/v1/accounts/claude/logout", {"confirm": "claude"})
            off = run.vault("off")
            problems = []
            if on.get("error") or off.get("error"):
                problems.append(f"vault switch: on {on.get('error')}, off {off.get('error')}")
            if status != 200:
                problems.append(f"answer {status}")  # never the reply: a regression could put a planted value in it
            if run.digest(CREDENTIAL["claude"][0]) is not None:
                problems.append("claude's sign-in came back after the vault was turned off")
            changed = run.others_unchanged(set(CREDENTIAL["claude"]))
            if changed:
                problems.append(f"changed: {changed}")
            run.record("vault_on_sign_out", not problems, "; ".join(problems) or None)

        if not arguments.skip_vault and "vibe" in harnesses:
            run.plant(harnesses)
            run.write(CREDENTIAL["vibe"][0], b"OTHER_SETTING=kept\n")
            run.planted[CREDENTIAL["vibe"][0]] = run.digest(CREDENTIAL["vibe"][0])
            run.gone = set()
            on = run.vault("on")
            probe_status, probe_job = run.call("POST", "/v1/jobs", {
                "harness": "test-shell",
                "prompt": 'B="$HOME/../../.."; test -d "$B/harness/vibe/home/.vibe" && echo CTRL_OK || echo CTRL_MISS; test ! -e "$B/harness/vibe/home/.vibe/oidc_tokens.json" && ! test -L "$B/harness/vibe/home/.vibe/oidc_tokens.json" && echo SEALED || echo EXPOSED\n',
                "timeout": 120,
            })
            probe_ok = False
            probe_detail = None
            if probe_status == 201:
                deadline = time.time() + 90
                while time.time() < deadline:
                    j = run.call("GET", f"/v1/jobs/{probe_job['id']}")[1]
                    if j["state"] in ("exited", "failed", "cancelled"):
                        out_raw = j.get("log_tail") or ""
                        probe_ok = j["state"] == "exited" and j.get("exit") == 0 and "CTRL_OK" in out_raw and "SEALED" in out_raw and "EXPOSED" not in out_raw
                        if not probe_ok:
                            probe_detail = f"state={j['state']} exit={j.get('exit')} tail={out_raw[:120]!r}"
                        break
                    time.sleep(0.5)
            else:
                probe_detail = f"submit={probe_status}"
            status, reply = run.call("POST", "/v1/accounts/vibe/logout", {"confirm": "vibe"})
            off = run.vault("off")
            problems = []
            if on.get("error") or off.get("error"):
                problems.append(f"vault switch: on {on.get('error')}, off {off.get('error')}")
            if not probe_ok:
                problems.append(f"oidc_tokens.json was not sealed away from sibling test-shell job ({probe_detail})")
            if status != 200 or not (reply or {}).get("removed"):
                problems.append(f"answer {status}")
            if run.digest(CREDENTIAL["vibe"][1]) is not None:
                problems.append("vibe's oidc_tokens.json came back after the vault was turned off")
            if run.digest(VIBE_AUTH_MECHANISM) is not None:
                problems.append("vibe's auth_mechanism.json stayed or came back")
            changed = run.others_unchanged({CREDENTIAL["vibe"][1], VIBE_AUTH_MECHANISM})
            if changed:
                problems.append(f"changed: {changed}")
            run.record("vault_on_vibe_oidc_sign_out", not problems, "; ".join(problems) or None)

        joined = b"".join(run.seen).decode("utf-8", "replace")
        leaked = sum(1 for fake in run.canaries if fake in joined)
        run.record("replies_hold_no_fake", not leaked, f"{leaked} planted values in replies" if leaked else None)
    finally:
        adb("forward", "--remove", f"tcp:{LOCAL}", check=False)
        if arguments.uninstall_after:
            adb("uninstall", FIXTURE, check=False)  # the fixture only; never the real app (AGENTS.md R6)
    passed = sum(1 for line in open(arguments.output) if '"PASS"' in line)
    print(f"{passed} PASS, {run.failures} FAIL", flush=True)
    return 1 if run.failures else 0


if __name__ == "__main__":
    sys.exit(main())
