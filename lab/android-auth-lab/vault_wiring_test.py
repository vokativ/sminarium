#!/usr/bin/env python3
"""Area 1: the vault wiring end to end on FAKE sign-ins. It never touches the real ones: the test vault (`action=vault --es
vault test`, Vault.Gate) lives under files/vault-wiring-test/ with fake files at the real relative paths, and while it is on
only the job server's `test-shell` harness may run (a real harness would use its real home under files/harness, which D22
forbids before the owner says go; SessionRunner refuses it, and check 5 below proves that).

    scripts/tablet python3 lab/android-auth-lab/vault_wiring_test.py --output <new-file>.jsonl [--harness codex]

Needs the real vault OFF (it stops if the mode is not off) and spends no quota: every session is a `test-shell` job run as the
stand-in harness (--harness), started through the job server in test mode (the script starts it and runs
`adb forward tcp:8766 tcp:8766`; the job token file is read as job_each.py does).

Checks, in order (each is one JSON line, PASS or FAIL; the exit code is 0 only if all pass):
  test_vault_made             `vault=test` answers mode test with all six harnesses sealed.
  no_fake_sign_in_in_plain    none of the six fake credential files exists in plain.
  job_through_vault           a job: its script sees exactly the stand-in's fake sign-in (the other four are sealed), status.json
                              has a vault object (mode test, the stand-in, the timings and the vault's size) and no vault_error,
                              and afterwards no fake sign-in is in plain.
  config_change_undone        a planted change in the stand-in's fake config file: the next job lists it under vault.restored,
                              shows "configuration changed by another agent" in status.json and output.log, and the file is
                              the baseline's again.
  real_harness_refused        a `status` session of a real harness fails at once, before anything of it is built: the error says
                              only the test shell runs, and status.json has no argv.
  unexpected_plaintext_blocks_session  a different file at another harness's fake credential path: the next job fails with
                              "unexpected plaintext" before the harness starts, and the file is still there, unchanged.
  recovers_after_residue_removed       with the file removed, the next job passes again.
  vault_error_fails_closed    the vault's state file of another harness is deleted: the next job fails with "Vault error while",
                              before the harness started (no argv in status.json).
  switch_off_cleans_up        `vault=off` leaves the mode off and the test vault gone.
Everything it plants is in the test vault's fake files; the last step deletes them.
"""
import argparse
import json
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "client"))
from jobclient import JobClient  # noqa: E402
from run_suite import PACKAGE, adb, read_private, wake  # noqa: E402
from tamper_test import NOTICE, device_file, run_status  # noqa: E402

ROOT = "files/vault-wiring-test"
# Every credential path and the first config path of each harness (Vault.CREDENTIALS, Vault.CONFIG): tests/test_vault_wiring_test.py
# checks the whole credential lists, in order, against Vault.java.
CREDENTIAL = {
    "codex": ["harness/codex/home/.codex/auth.json"],
    "claude": ["harness/claude/home/.claude/.credentials.json"],
    "agy": ["harness/agy/home/.gemini/antigravity-cli/antigravity-oauth-token", "harness/agy/home/.gemini/antigravity-cli/credentials.enc"],
    "pi": ["harness/pi/home/.pi/agent/auth.json"],
    "omp": ["harness/omp/home/.omp/agent/agent.db", "harness/omp/home/.omp/agent/agent.db-wal", "harness/omp/home/.omp/agent/agent.db-shm"],
    "vibe": ["harness/vibe/home/.vibe/.env", "harness/vibe/home/.vibe/oidc_tokens.json"],
}
CONFIG = {
    "codex": "harness/codex/home/.codex/config.toml",
    "claude": "harness/claude/home/.claude/settings.json",
    "agy": "harness/agy/home/.gemini/antigravity-cli/settings.json",
    "pi": "harness/pi/home/.pi/agent/settings.json",
    "omp": "harness/omp/home/.omp/agent/config.yml",
    "vibe": "harness/vibe/home/.vibe/config.toml",
}
TIMINGS = ("prepare_millis", "verify_millis", "unseal_millis", "seal_millis", "snapshot_millis", "vault_bytes")
SWITCH_ANSWER = "files/sessions/vault-switch.json"
REFUSAL = "only the test shell runs"


def switch(value, stand_in=None, wait=30):
    """action=vault: returns the answer (the status record, or {"error": ...}) as files/sessions/vault-switch.json holds it."""
    wake()
    time.sleep(1.2)  # the answer's time_utc has one-second resolution; a new answer must differ from the old
    before = read_private(SWITCH_ANSWER)
    command = ["shell", "am", "start", "-f", "0x10008000", "-n", f"{PACKAGE}/.AuthLabActivity", "--es", "action", "vault", "--es", "vault", value]
    if stand_in:
        command += ["--es", "vault_harness", stand_in]
    adb(*command)
    deadline = time.time() + wait
    while time.time() < deadline:
        time.sleep(1)
        text = read_private(SWITCH_ANSWER)
        if text and text != before:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                continue
    return {"error": "no answer from action=vault within %d s" % wait}


def in_plain(path):
    """True if the fake file at path (relative to the test vault's base) exists."""
    return device_file(["ls", f"{ROOT}/base/{path}"])[0] == "present"


def plain_credentials():
    """Every fake credential path (of any harness) that exists in plain."""
    return sorted(path for paths in CREDENTIAL.values() for path in paths if in_plain(path))


def own_paths(harness):
    """The credential paths a job running as this harness must see, and no others."""
    return sorted(CREDENTIAL[harness])


def all_sealed(answer):
    harnesses = answer.get("harnesses") or {}
    return set(harnesses) == set(CREDENTIAL) and set(harnesses.values()) == {"sealed"}


def session_problems(status, stand_in):
    """What is wrong with a test-vault job session's status.json, as a list (empty: fine)."""
    vault = status.get("vault") or {}
    problems = []
    if status.get("state") != "exited":
        problems.append(f"state {status.get('state')}: {status.get('error')}")
    if status.get("vault_error"):
        problems.append(f"vault_error: {status['vault_error']}")
    if vault.get("mode") != "test" or vault.get("harness") != stand_in:
        problems.append(f"vault object: mode {vault.get('mode')}, harness {vault.get('harness')}")
    problems += [f"missing {key}" for key in TIMINGS if key not in vault]
    return problems


def job_script(stand_in):
    """The test-shell job's script: for each fake credential path, say whether this job can see it. $HOME of a job is
    files/harness/test-shell/home, so files/ is three levels up."""
    lines = ['B="$HOME/../../../vault-wiring-test/base"']
    lines += [f'if [ -e "$B/{path}" ]; then echo "VISIBLE {path}"; else echo "SEALED {path}"; fi' for paths in CREDENTIAL.values() for path in paths]
    return "\n".join(lines) + "\n"


def visible_in(log):
    """The credential paths the job's output says it could see."""
    return sorted(line.split()[1] for line in (log or "").splitlines() if line.startswith("VISIBLE "))


def run_job(client, script):
    """One test-shell job. Returns (the job, its session id, the session's status.json, its output.log); the id is None if
    no new session appeared."""
    previous = read_private("files/sessions/latest").strip()
    job = client.wait(client.submit("test-shell", script, timeout=60), limit=180, poll=2)
    session = read_private("files/sessions/latest").strip()
    if not session or session == previous:
        return job, None, {}, ""
    try:
        status = json.loads(read_private(f"files/sessions/{session}/status.json"))
    except json.JSONDecodeError:
        status = {}
    return job, session, status, read_private(f"files/sessions/{session}/output.log")


def run(harness, client):
    checks = []

    def check(name, ok, detail=None):
        row = {"check": name, "result": "PASS" if ok else "FAIL"}
        if detail is not None:
            row["detail"] = detail
        checks.append(row)
        print(f"{row['result']:5} {name}" + ("" if ok or detail is None else f"  {json.dumps(detail)[:300]}"), flush=True)
        return ok

    made = switch("test", harness)
    check("test_vault_made", made.get("mode") == "test" and all_sealed(made), made)
    if made.get("mode") != "test":
        return checks  # nothing else can mean anything
    check("no_fake_sign_in_in_plain", plain_credentials() == [])

    job, session, status, output = run_job(client, job_script(harness))
    problems = session_problems(status, harness) if session else ["no session"]
    seen = visible_in(job.get("log_tail"))
    check("job_through_vault", not problems and seen == own_paths(harness) and plain_credentials() == [],
          {"session": session, "problems": problems, "visible": seen, "plain_after": plain_credentials()})

    config = f"{ROOT}/base/{CONFIG[harness]}"
    baseline = device_file(["cat", config])[1]
    adb("exec-out", "run-as", PACKAGE, "sh", "-c", f"echo planted > {config}")
    job, session, status, output = run_job(client, job_script(harness))
    after_state, after = device_file(["cat", config])
    vault = status.get("vault") or {}
    check("config_change_undone", vault.get("restored") == [CONFIG[harness]] and NOTICE in (status.get("vault_notice") or "")
          and NOTICE in output and after_state == "present" and after == baseline and "planted" not in after,
          {"session": session, "restored": vault.get("restored"), "problems": session_problems(status, harness)})

    session, status, _ = run_status(harness, 120)
    check("real_harness_refused", status.get("state") == "failed" and REFUSAL in (status.get("error") or "") and "argv" not in status and "cwd" not in status,
          {"session": session, "state": status.get("state"), "error": (status.get("error") or "")[:300], "argv": "argv" in status})

    other = "pi" if harness != "pi" else "claude"
    residue = f"{ROOT}/base/{CREDENTIAL[other][0]}"
    adb("exec-out", "run-as", PACKAGE, "sh", "-c", f"echo planted > {residue}")
    job, session, status, output = run_job(client, job_script(harness))
    kept = device_file(["cat", residue]) == ("present", "planted\n")
    check("unexpected_plaintext_blocks_session", status.get("state") == "failed" and "unexpected plaintext" in (status.get("error") or "")
          and "argv" not in status and kept, {"session": session, "state": status.get("state"), "error": (status.get("error") or "")[:300], "kept": kept})
    adb("exec-out", "run-as", PACKAGE, "rm", "-f", residue)
    job, session, status, output = run_job(client, job_script(harness))
    check("recovers_after_residue_removed", not session_problems(status, harness) and visible_in(job.get("log_tail")) == own_paths(harness),
          {"session": session, "problems": session_problems(status, harness)})

    adb("exec-out", "run-as", PACKAGE, "rm", "-f", f"{ROOT}/vault/{other}/state.bin")
    job, session, status, output = run_job(client, job_script(harness))
    check("vault_error_fails_closed", status.get("state") == "failed" and "Vault error while" in (status.get("error") or "") and "argv" not in status,
          {"session": session, "state": status.get("state"), "error": (status.get("error") or "")[:300], "argv": "argv" in status})

    off = switch("off")
    check("switch_off_cleans_up", off.get("mode") == "off" and device_file(["ls", ROOT])[0] == "absent", off)
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--harness", default="codex", choices=sorted(CREDENTIAL), help="the stand-in harness of the test-shell jobs (also the harness named in the refusal check)")
    parser.add_argument("--url", default="http://127.0.0.1:8766")
    parser.add_argument("--token-file", default="~/.config/phone-based-agent/app/jobserver-token")
    parser.add_argument("--output", required=True, help="JSON lines results file (appended; use a new name every run)")
    arguments = parser.parse_args()
    wake()
    mode = (switch("status") or {}).get("mode")
    if mode != "off":
        print(f"The vault mode is {mode!r}; this test needs it off (action=vault vault=off puts every real sign-in back first).", file=sys.stderr)
        return 2
    adb("forward", "tcp:8766", "tcp:8766")
    adb("shell", "am", "start", "-f", "0x10008000", "-n", f"{PACKAGE}/.AuthLabActivity", "--es", "action", "jobserver", "--es", "test_mode", "1")
    time.sleep(4)
    client = JobClient(arguments.url, token_file=arguments.token_file)
    try:
        checks = run(arguments.harness, client)
    finally:
        if (switch("status") or {}).get("mode") == "test":  # a failed run must not leave the test vault on
            switch("off")
    with open(arguments.output, "a") as out:
        for row in checks:
            out.write(json.dumps({"harness": arguments.harness, **row}) + "\n")
    return 0 if checks and all(row["result"] == "PASS" for row in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
