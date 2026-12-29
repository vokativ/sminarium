#!/usr/bin/env python3
"""Mistral Vibe on the tablet, inside the app's own sandbox, without a sign-in and without quota.

    scripts/install-and-test --apk <auth-lab.apk> -- python3 lab/android-auth-lab/vibe_device_test.py --output <new-file>.jsonl

What it proves (and what it does not: a real model run and the sign-in need the owner's Mistral sign-in; run_suite.py --harness vibe
and a /v1/logins login do that):
  1. `status` of the vibe harness through the sign-in API (POST /v1/logins, action status): the app unpacks the runtime (glibc
     loader, CPython, wheels, links back to the library folder), starts vibe-login.py under the loader and gets an answer. It makes
     no model call: with no key it says "Not signed in."; with a key it asks Mistral's /models, which is free.
  2. One `test-shell` job of the app's job server (test mode, a debuggable lab build; adb forward 8766, token file read, never
     printed) runs the pieces by hand with the runtime the app unpacked, against a stand-in model API on this machine
     (vibe_fake_model.py, `adb reverse`): every native extension imports; `vibe-rs --version`; a one-shot `vibe-rs -p ... --auto-approve`
     in which the model asks for one bash command, whose real output (git, rg, python from the toolset, run by Vibe's own bash tool
     through $SHELL from a glibc process) comes back to the stand-in; `vibe-acp` answers `initialize`; `localhost` resolves under the
     compatibility shim; the config the app writes for a run, with its provider pointed at the stand-in, makes `--model <alias>` reach the API as the test model.
Cleanup always runs: test mode is switched off and read back (a `test-shell` submission must be refused), `adb reverse` is removed.
One row per check in --output (JSON lines, a new file), a summary at the end; the exit code is 0 only when every check passed.
With ANDROID_SERIAL set (scripts/tablet and install-and-test set it) it also appends one results-ledger row (app, vibe_device_test, vibe) with
the full APK sha256 in `build` and `install_skipped` (from APK_INSTALL_SKIPPED); its result is PASS_NO_INSTALL, not PASS, when the install was skipped or unknown.
Reinstall case: run it twice through `scripts/install-and-test --force-install` with the SAME APK (without --force-install the second
run skips the install, since the device already has that APK; the second install replaces the first; the runtime
kept from the first has the same digest, so only the relinking on every prepare makes `links_current` and the rest pass again).
"""
import argparse
import json
import pathlib
import sys
import tarfile
import os
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "client"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "android-lab-common"))
import results_ledger  # noqa: E402
from jobclient import ApiError, JobClient  # noqa: E402
import run_suite  # noqa: E402
from run_suite import PACKAGE, adb  # noqa: E402
import vibe_fake_model  # noqa: E402

# What the app writes for the recommended model (HarnessLaunch.writeVibeConfig): mistral-5-0-nano is not Vibe 3.2.9's offline built-in default (mistral-large-4-0), so config.toml includes a [[models]] block.
CONFIG = 'enable_telemetry = false\\nenable_update_checks = false\\n\\n[[models]]\\nname = "mistral-5-0-nano"\\nprovider = "mistral"\\nalias = "mistral-5-0-nano"\\n'
API_NAME = "mistral-5-0-nano"

SCRIPT = r'''
set -u
# Every row also goes to a file of the job's work directory: the job's log_tail holds only its last 4000 bytes, so a row that came early
# could be cut off the end of the output; the host downloads this file instead (vibe_device_test.py read_checks).
RESULTS=$PWD/checks.txt; : > "$RESULTS"
check() { printf 'CHECK %s %s %s\n' "$1" "$2" "$3" | tee -a "$RESULTS"; }
NATIVE=$(dirname "${LD_PRELOAD%%:*}")
FILES=$(cd "$HOME/../../.." && pwd)
ROOT=$(ls -d "$FILES"/vibe-runtime/*/ 2>/dev/null | head -1); ROOT=${ROOT%/}
[ -f "$ROOT/.complete" ] && check runtime_unpacked PASS "$(find "$ROOT" -type l | wc -l) links" || { check runtime_unpacked FAIL "no runtime under $FILES/vibe-runtime"; exit 1; }
# Every link of the runtime must read the library folder of THIS install: Android gives each install a new one, and a runtime kept
# from an earlier install of the same APK (same digest, no new unpack) used to keep the old links (2 November 2026: 3/15).
stale=$(find "$ROOT" -type l | while read -r l; do case "$(readlink "$l")" in "$NATIVE"/*) ;; *) echo "$l";; esac; done | wc -l)
[ "$stale" = 0 ] && check links_current PASS "every link reads $NATIVE" || check links_current FAIL "$stale links do not read $NATIVE"
LD=$NATIVE/libvibe_glibc_ld.so; PY=$NATIVE/libvibe_python_exec.so; RS=$NATIVE/libvibe_rs_exec.so; SHIM=$NATIVE/libvibe_compat.so
gl() { "$LD" --library-path "$ROOT/glibc/lib" --preload "$SHIM" "$@"; }
export PYTHONHOME=$ROOT/py PYTHONPATH=$ROOT/site PYTHONNOUSERSITE=1 PYTHONUTF8=1 NO_COLOR=1 SHELL=$(command -v bash)
export VIBE_HOME=$PWD/vh; mkdir -p "$VIBE_HOME"
# As HarnessLaunch names Vibe's app server: the launcher script it would start itself is a shebang file in app storage.
export VIBE_APP_SERVER_CMD="$LD --library-path $ROOT/glibc/lib --preload $SHIM $PY -c 'from vibe.app_server.stdio import main; main()'"
out=$(gl "$PY" -c 'import sys, platform; print(sys.version_info[:2], platform.libc_ver()[0])' 2>&1); case "$out" in *"(3, 14) glibc"*) check python PASS "$out";; *) check python FAIL "$out";; esac
bad=""; for m in pydantic_core cryptography.hazmat.bindings._rust rpds tree_sitter tree_sitter_bash uuid_utils watchfiles yaml _cffi_backend google._upb._message mistralai_vibe_local_harness._native websockets.speedups charset_normalizer.md; do
  gl "$PY" -c "import $m" >/dev/null 2>&1 || bad="$bad $m"; done
[ -z "$bad" ] && check native_imports PASS "14 modules" || check native_imports FAIL "$bad"
out=$(gl "$RS" --version 2>&1 | head -1); case "$out" in "vibe 3."*) check vibe_rs_version PASS "$out";; *) check vibe_rs_version FAIL "$out";; esac
out=$(gl "$PY" -c 'import socket; print(socket.getaddrinfo("localhost", 80, type=socket.SOCK_STREAM)[0][4][0])' 2>&1 | tail -1); [ "$out" = 127.0.0.1 ] && check localhost PASS "$out" || check localhost FAIL "$out"
out=$( (printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":1,"clientCapabilities":{}}}'; sleep 15) | timeout 60 "$LD" --library-path "$ROOT/glibc/lib" --preload "$SHIM" "$PY" -m vibe.acp.entrypoint 2>&1 | head -n 1 | head -c 600 )
case "$out" in *'"name":"@mistralai/mistral-vibe"'*) check vibe_acp_initialize PASS "agentInfo answered";; *) check vibe_acp_initialize FAIL "$out";; esac
# A one-shot run against the stand-in model, with the config the app writes for a run (HarnessLaunch.writeVibeConfig: telemetry and
# update checks off; the test model is the built-in alias) plus a [[providers]] block that points that provider at the stand-in.
# `--model <alias>` must then reach the API under the built-in model's API name.
printf '%b' '__CONFIG__' > "$VIBE_HOME/config.toml"
cat >> "$VIBE_HOME/config.toml" <<TOML

[[providers]]
name = "mistral"
api_base = "http://127.0.0.1:__PORT__/v1"
api_key_env_var = "MISTRAL_API_KEY"
backend = "generic"
TOML
export MISTRAL_API_KEY=fake
mkdir -p w && cd w
out=$(timeout 150 "$LD" --library-path "$ROOT/glibc/lib" --preload "$SHIM" "$RS" -p "do the thing" --auto-approve --output text --model __MODEL__ --max-turns 4 2>&1 | tail -3)
case "$out" in *"All done."*) check one_shot_output PASS "$(echo "$out" | tail -1)";; *) check one_shot_output FAIL "$out";; esac
[ "$(cat answer.txt 2>/dev/null)" = hello ] && check bash_tool_wrote_file PASS "answer.txt" || check bash_tool_wrote_file FAIL "no answer.txt"
exit 0
'''


# The rows the script must produce, once each; a missing, repeated, unknown or malformed one fails the run.
MANDATORY = ("runtime_unpacked", "links_current", "python", "native_imports", "vibe_rs_version", "localhost", "vibe_acp_initialize",
             "one_shot_output", "bash_tool_wrote_file")
CHECKS_FILE = "checks.txt"


def parse_checks(text):
    """[(check, result, detail)] for the script's whole output: each mandatory row exactly once as printed, then a FAIL row for each
    that is missing or repeated, and one for each unknown or malformed row. Lines that do not start with CHECK are the commands'
    own output and are ignored."""
    seen, problems = {}, []
    for line in text.splitlines():
        if not line.startswith("CHECK"):
            continue
        parts = line.split(" ", 3)
        name, result = (parts[1], parts[2]) if len(parts) >= 3 else (None, None)
        detail = parts[3] if len(parts) > 3 else ""
        if parts[0] != "CHECK" or name is None or result not in ("PASS", "FAIL"):
            problems.append(("checks_output", "FAIL", f"malformed row {line[:80]!r}"))
        elif name not in MANDATORY:
            problems.append(("checks_output", "FAIL", f"unknown check {name!r}"))
        elif name in seen:
            problems.append((name, "FAIL", "reported more than once"))
        else:
            seen[name] = (name, result, detail)
    missing = [(name, "FAIL", "not reported") for name in MANDATORY if name not in seen]
    return [seen[name] for name in MANDATORY if name in seen] + missing + problems


def job_rows(final, text):
    """The rows for a finished test-shell job: its mandatory checks from `text` (None when the output could not be read), and the job
    itself, which must have ended clean: exited, exit 0, not timed out."""
    rows = parse_checks(text) if text is not None else [("checks_output", "FAIL", "the complete output could not be read")]
    if final.get("state") != "exited" or final.get("exit") != 0 or final.get("timed_out") is not False:
        rows.append(("test_shell_job", "FAIL", f"state {final.get('state')} exit {final.get('exit')} timed_out {final.get('timed_out')}"))
    return rows


def read_checks(client, job):
    """The script's complete result file from the job's work directory, or None if it cannot be read."""
    with tempfile.TemporaryDirectory() as directory:
        archive = pathlib.Path(directory) / "work.tar"
        try:
            client.download(job, archive)
            with tarfile.open(archive) as tar:
                member = next((m for m in tar.getmembers() if m.isfile() and pathlib.PurePosixPath(m.name).name == CHECKS_FILE
                               and len(pathlib.PurePosixPath(m.name).parts) <= 2), None)
                return tar.extractfile(member).read().decode("utf-8", "replace") if member else None
        except (ApiError, OSError, ValueError, tarfile.TarError):
            return None


def script_text(port, model):
    return SCRIPT.replace("__PORT__", str(port)).replace("__MODEL__", model).replace("__CONFIG__", CONFIG)


def job_server(test_mode):
    adb("forward", "tcp:8766", "tcp:8766")
    command = ["shell", "am", "start", "-f", "0x10008000", "-n", f"{PACKAGE}/.AuthLabActivity", "--es", "action", "jobserver"]
    if test_mode:
        command += ["--es", "test_mode", "1"]
    adb(*command)
    time.sleep(4)


def test_mode_is_off(url, token_file):
    """True when a test-shell submission is refused with the server's own unknown-harness answer; None when it could not be read."""
    try:
        job_server(False)
        client = JobClient(url, token_file=token_file)
        try:
            job = client.submit("test-shell", "true", timeout=10)
        except ApiError as error:
            return True if (error.status == 400 and error.message == "unknown harness") else None
        client.cancel(job)
        return False
    except Exception:
        return None


def login_status(client):
    """POST /v1/logins {vibe, status}, polled to its end: (final reply, account state)."""
    started = client.call("POST", "/v1/logins", {"harness": "vibe", "provider": None, "action": "status"})
    login = started["id"]
    deadline = time.time() + 180
    reply = {}
    while time.time() < deadline:
        reply = client.call("GET", f"/v1/logins/{login}")
        if reply.get("state") in ("done", "failed", "cancelled", "timed_out"):
            break
        time.sleep(2)
    accounts = client.call("GET", "/v1/accounts")["accounts"]
    return reply, next((a for a in accounts if a["harness"] == "vibe"), {}).get("state")


def ledger_fields(failed, env):
    """(result, build, extra) of the ledger row. `env` is the environment of the run: INSTALLED_APK_SHA256 (the full sha256 of the APK that
    scripts/install-and-test read back from the device) and APK_INSTALL_SKIPPED (0: it installed, 1: the same APK was already on the device).
    A passing run counts as PASS only when the install is known to have happened; a skipped or unknown install gives PASS_NO_INSTALL, which
    settles nothing in `scripts/plan owed` (the reinstall case needs real installs). `install_skipped` is True, False or None (not known)."""
    sha = env.get("INSTALLED_APK_SHA256")
    skipped = {"1": True, "0": False}.get(env.get("APK_INSTALL_SKIPPED"))
    result = "FAIL" if failed else "PASS" if skipped is False else "PASS_NO_INSTALL"
    return result, ({"apk_sha256": sha} if sha else {}), {"install_skipped": skipped}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", required=True, help="JSON lines results file (a new file)")
    parser.add_argument("--url", default="http://127.0.0.1:8766")
    parser.add_argument("--token-file", default="~/.config/phone-based-agent/app/jobserver-token")
    parser.add_argument("--port", type=int, default=18080, help="port of the stand-in model on this machine and, through adb reverse, on the device")
    arguments = parser.parse_args()
    output = pathlib.Path(arguments.output)
    if output.exists():
        parser.error("--output must be a new file: " + str(output))
    rows = []
    started = time.monotonic()

    def row(check, result, detail=""):
        rows.append({"check": check, "result": result, "detail": detail})
        print(f"{result:5s} {check}  {detail}"[:200], flush=True)
    fake = vibe_fake_model.FakeModel(port=arguments.port).start()
    reversed_port = False
    try:
        job_server(True)
        client = JobClient(arguments.url, token_file=arguments.token_file)
        reply, account = login_status(client)
        row("login_status", "PASS" if reply.get("state") == "done" else "FAIL",
            f"state {reply.get('state')}; message {reply.get('message')!r}; account {account}")
        adb("reverse", f"tcp:{arguments.port}", f"tcp:{arguments.port}")
        reversed_port = True
        job = client.submit("test-shell", script_text(arguments.port, run_suite.TEST_MODELS["mistral"]), timeout=600)
        final = client.wait(job, limit=660, poll=3)
        for name, result, detail in job_rows(final, read_checks(client, job)):
            row(name, result, detail)
        # What the model API saw: Vibe's own bash tool, run from a glibc process, started the toolset's programs.
        results = "\n".join(fake.tool_results)
        for name, needle in (("tool_result_git", "git version"), ("tool_result_rg", "ripgrep"), ("tool_result_python", "Python 3")):
            row(name, "PASS" if needle in results else "FAIL", needle if needle in results else f"not in {results[:200]!r}")
        model = run_suite.TEST_MODELS["mistral"]
        row("model_api_calls", "PASS" if sum(1 for l in fake.log_lines if l.startswith("POST")) >= 2 else "FAIL", "; ".join(fake.log_lines[-3:]))
        row("alias_reaches_the_api_as_model_name", "PASS" if any(f"model={API_NAME} " in l for l in fake.log_lines) else "FAIL",
            f"wanted model={API_NAME} (alias {model}); saw {sorted({l.split('model=')[1].split(' ')[0] for l in fake.log_lines if 'model=' in l})}")
    finally:
        if reversed_port:
            adb("reverse", "--remove", f"tcp:{arguments.port}", check=False)
        fake.stop()
        off = test_mode_is_off(arguments.url, arguments.token_file)
        row("test_mode_off", "PASS" if off is True else "FAIL", {True: "test-shell refused", False: "STILL ON", None: "not read back"}[off])
        with output.open("x") as handle:
            for item in rows:
                handle.write(json.dumps(item) + "\n")
    failed = [r["check"] for r in rows if r["result"] != "PASS"]
    print(f"{len(rows) - len(failed)}/{len(rows)} passed" + (f"; failed: {', '.join(failed)}" if failed else ""))
    if os.environ.get("ANDROID_SERIAL"):
        result, build, extra = ledger_fields(failed, os.environ)
        error = results_ledger.append(backend="app", runner="vibe_device_test", harness="vibe", task="vibe_device_test", result=result,
                                      seconds=round(time.monotonic() - started, 1), build=build, file=output, extra=extra)
        if error:
            print("warning: " + error, file=sys.stderr)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
