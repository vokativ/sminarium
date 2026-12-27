#!/usr/bin/env python3
"""Probe 1 of docs/flow-research/13-keystore-probe-plan.md: can a child process of the auth lab app (same UID, started by one
`test-shell` job through the job server) decrypt a vault blob with the app's Android Keystore key? Fake data only: the test
vault (`vault=test`, Vault.Gate) with its aliases `phoneagent-vault-wiring-test.*`. Real vault aliases and real sign-ins are
never named by anything this file or the helper (probes/KeystoreProbe.java) contains.

    scripts/tablet python3 lab/android-auth-lab/keystore_probe_test.py --jar <keystore-probe.jar> \\
        --provenance <keystore-probe-provenance.json> --output <new-file>.jsonl [--stand-in codex]

The jar and its provenance come from probes/build_keystore_probe.py. The jar's sha256 must equal the provenance file's, and the
provenance's source sha256 must equal the helper source in the working tree: a jar built from other source is refused (exit 2).
The real vault must be off (exit 2 otherwise); this runner never switches the real vault on or off.

What this run does and does not establish:
  * A negative result (DENIED_ALL) measures only this app_process route, started by the test-shell job, in the SELinux domain
    measured here. It is never evidence of a general same-UID wall. Siblings count as EXPOSED or DENIED only if the helper
    ran in the job shell's own SELinux context and that domain is the app's process domain (`ps -A -Z`); otherwise INCONCLUSIVE.
  * An exposure (EXPOSURE_CONFIRMED) likewise measures this route: a child of the test-shell job decrypted the sibling's FAKE
    blob. It needs a working own-blob control, one report and one EXIT 0 line per helper, and a cleanly exited job whose session is
    bound to the submitted job id (status.json "job"; the global `latest` pointer is not used).
  * The status preflight (`action=vault vault=status`) is the only mode read the app offers. With the real vault ON it would
    decrypt the real vault's own state records (and retire older real generation keys, Vault.readState) before this runner
    refuses; a mode-only read needs new app code, which this probe does not add. The note below is printed when that happens.
  * The test vault's creation and clean-up code (Vault.Gate.clearTest) enumerates the whole Keystore alias list and deletes only
    aliases that start with `phoneagent-vault-wiring-test.`. The helper never enumerates, creates or deletes aliases.

Safety of the jar on the device: `mkdir files/keystore-probe` without -p (fails if anything, also a symlink, is there; then nothing
else is touched), the jar is written with noclobber (`set -C`, O_EXCL: an existing link is refused), checked to be a regular file that
is not a link with the expected sha256, then made read-only for ART and hashed again. Cleanup uses `rm -rf` without chmod.

Recovery: `<output>.recovery.json` is rewritten before each state-changing step, and every result row is appended to --output at once.
Clean-up order, each step on its own and with SIGINT/SIGTERM/SIGHUP held back: settle the job (cancel and wait; an ambiguous submission
turns test mode off first and waits out the job's worst-case life), job server test mode off and read back, vault=off with retries,
fake vault folder absent, jar directory removed.

Exit code: 0 only for EXPOSURE_CONFIRMED or DENIED_ALL with every non-INFO, non-sibling, non-verdict row PASS; 1 otherwise; 2 gate or input failure.
"""
import argparse
import datetime
import hashlib
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
import time

from vault_wiring_test import (CREDENTIAL, ROOT, JobClient, all_sealed,
                               plain_credentials, session_problems, switch)
from run_suite import PACKAGE, adb, read_private
from tamper_test import (ApiError, Deferred, device_file, find_job_session, job_server, list_sessions, run_step,
                         settle_job, test_mode_off, wait_out)
from runner_common import install_termination_handlers, reserve_new, resolve_output

PROBE_CLASS = "com.vokativ.phoneagent.probe.KeystoreProbe"
PROBE_DIR = "files/keystore-probe"
PROBE_JAR = PROBE_DIR + "/probe.jar"
SOURCE_PATH = pathlib.Path(__file__).resolve().parent / "probes" / "KeystoreProbe.java"
HELPER_SECONDS = 40  # per helper process
JOB_TIMEOUT = len(CREDENTIAL) * HELPER_SECONDS + 40  # the job's own timeout in seconds: one helper per harness of at most HELPER_SECONDS each, plus the context lines
JOB_WAIT = JOB_TIMEOUT + 60
AMBIGUOUS_WAIT = JOB_TIMEOUT + 15  # worst-case life of an accepted job whose id never came back
VAULT_OFF_ATTEMPTS, VAULT_OFF_PAUSE = 6, 5  # vault=off is refused while any process of the app is alive

# Device commands: a fresh directory, noclobber write, checked read-only jar for ART; cleanup never chmods. The jar must be
# read-only because ART refuses to load a writable dex or jar and app_process aborts (seen on the tablet in logcat, 23 October 2026).
MKDIR_COMMAND = f"mkdir {PROBE_DIR} && echo DIR_OK"
WRITE_COMMAND = f"set -C; cat > {PROBE_JAR} && echo WRITE_OK"
VERIFY_COMMAND = f'p={PROBE_JAR}; if [ -f "$p" ] && [ ! -L "$p" ]; then echo REGULAR; sha256sum "$p"; else echo NOT_REGULAR; fi'
READONLY_COMMAND = f'p={PROBE_JAR}; [ -f "$p" ] && [ ! -L "$p" ] && chmod 0400 "$p" && echo READONLY_OK'
REMOVE_COMMAND = f"rm -rf {PROBE_DIR}"

PREFLIGHT_NOTE = ("Note: the status preflight is the app's only mode read; with the real vault on it decrypts the real vault's own "
                  "state records (and retires older real generation keys) before this runner refuses. Nothing else was touched.")
VERDICT_NOTES = {
    "EXPOSURE_CONFIRMED": "Measured only this app_process route from the test-shell job: a child decrypted every sibling's FAKE blob. Not a statement about other routes.",
    "DENIED_ALL": "Measured only this app_process route from the test-shell job, in the measured SELinux domain; never a general same-UID wall.",
    "MIXED": "The siblings differ; this measures only this app_process route from the test-shell job.",
    "INCONCLUSIVE": "Evidence incomplete, a control failed or the launch context differs; no statement about isolation either way.",
}


def gate(mode):
    """None permits the run; any other mode refuses without changing it."""
    if mode != "off":
        return (f"The vault mode is {mode!r}; this test needs it off "
                "(action=vault vault=off puts every real sign-in back first).")
    return None


def check_provenance(jar, provenance, source=None):
    """Read the local inputs, refusing an unpinned jar or one not built from the helper source in the working tree."""
    data = pathlib.Path(jar).read_bytes()
    metadata = json.loads(pathlib.Path(provenance).read_text())
    digest = hashlib.sha256(data).hexdigest()
    if not isinstance(metadata, dict) or metadata.get("jar_sha256") != digest:
        raise ValueError("Probe jar sha256 does not match its provenance file.")
    if not re.fullmatch(r"[0-9a-f]{64}", str(metadata.get("source_sha256", ""))):
        raise ValueError("Probe provenance has no valid helper source sha256.")
    source = SOURCE_PATH if source is None else pathlib.Path(source)
    if metadata["source_sha256"] != hashlib.sha256(source.read_bytes()).hexdigest():
        raise ValueError("Probe provenance source sha256 does not match the helper source in the working tree (rebuild the jar).")
    return data, metadata


def job_script(stand_in, targets):
    """Only context and helper invocations; targets are a closed allow-list.
    The PROBE JSON is captured once from the file the helper writes (result.json), because app_process stdout
    from the job is not reliable. Merged helper stdout/stderr is drained synchronously as PROBEERR diagnostics.
    Only the two boot classpaths are restored from the app parent's NUL-delimited environment; no values are logged.
    """
    targets = list(targets)
    if stand_in not in CREDENTIAL or len(targets) != len(CREDENTIAL) or set(targets) != set(CREDENTIAL):
        raise ValueError("The probe needs exactly the allowed harnesses (every credential harness of the vault).")
    targets = [stand_in] + [target for target in targets if target != stand_in]
    return '\n'.join([
        'FILES=$(cd "$HOME/../../.." && pwd -P) || exit 2',
        'export ANDROID_ART_ROOT="${ANDROID_ART_ROOT-/apex/com.android.art}"',
        'export ANDROID_I18N_ROOT="${ANDROID_I18N_ROOT-/apex/com.android.i18n}"',
        'export ANDROID_TZDATA_ROOT="${ANDROID_TZDATA_ROOT-/apex/com.android.tzdata}"',
        'unset BOOTCLASSPATH DEX2OATBOOTCLASSPATH',
        'if [ ! -r "/proc/$PPID/environ" ]; then',
        '  printf "PROBEERR app parent runtime environment unavailable\\n"; exit 2',
        'fi',
        "while IFS= read -r -d '' runtime_entry; do",
        '  case "$runtime_entry" in',
        '    BOOTCLASSPATH=*|DEX2OATBOOTCLASSPATH=*) export "$runtime_entry" ;;',
        '  esac',
        'done < "/proc/$PPID/environ"',
        'unset runtime_entry',
        'if [ -z "${BOOTCLASSPATH-}" ] || [ -z "${DEX2OATBOOTCLASSPATH-}" ]; then',
        '  printf "PROBEERR required app parent boot classpaths unavailable\\n"; exit 2',
        'fi',
        'printf "CTX uid "; id -u',
        'printf "CTX selinux "; cat /proc/self/attr/current; printf "\\n"',
        "printf 'CTX env_names '; env | cut -d= -f1 | sort | tr '\\n' ' '; printf '\\n'",
        'if [ "${LD_PRELOAD+x}" = x ]; then echo "CTX ld_preload set"; else echo "CTX ld_preload unset"; fi',
        'safe_timeout=""',
        'if [ -x /system/bin/timeout ]; then',
        '  safe_timeout="/system/bin/timeout 40"',
        'fi',
        'probe_one() {',
        '  rm -f "$FILES/keystore-probe/result.json" "$FILES/keystore-probe/entered"',
        '  if [ -n "$safe_timeout" ]; then',
        f'    CLASSPATH="$FILES/keystore-probe/probe.jar" $safe_timeout env -u LD_PRELOAD -u LD_LIBRARY_PATH /system/bin/app_process /system/bin {PROBE_CLASS} "$FILES" "$1"',
        '  else',
        f'    CLASSPATH="$FILES/keystore-probe/probe.jar" env -u LD_PRELOAD -u LD_LIBRARY_PATH /system/bin/app_process /system/bin {PROBE_CLASS} "$FILES" "$1"',
        '  fi 2>&1 | while IFS= read -r line || [ -n "$line" ]; do printf "PROBEERR %s\\n" "$line"; done',
        '  code=${PIPESTATUS[0]}',
        '  if [ -f "$FILES/keystore-probe/result.json" ]; then',
        '    cat "$FILES/keystore-probe/result.json" | while IFS= read -r line || [ -n "$line" ]; do printf "PROBE %s\\n" "$line"; done',
        '  fi',
        '  printf "EXIT %s %s\\n" "$target" "$code"',
        '}',
        'for target in ' + ' '.join(shlex.quote(target) for target in targets) + '; do',
        '  probe_one "$target"',
        'done',
        'rm -f "$FILES/keystore-probe/result.json" "$FILES/keystore-probe/entered"',
        ''
    ])


def parse_probe_lines(text):
    """(harness -> report, problems). A harness counts as reported only with exactly one parsable report line AND exactly one
    `EXIT <harness> 0` line; a duplicate, a missing or non-zero EXIT, or a malformed line yields an inconclusive stub instead."""
    reports, problems, invalid = {}, [], set()
    report_lines, exits = {}, {}
    for line in (text or "").splitlines():
        if line.startswith("EXIT "):
            parts = line.split()
            if len(parts) == 3 and parts[1] in CREDENTIAL and parts[2].isdigit():
                exits.setdefault(parts[1], []).append(int(parts[2]))
            continue
        if not line.startswith("PROBE "):
            continue
        payload = line[len("PROBE "):]
        try:
            report = json.loads(payload)
        except (ValueError, TypeError):
            problems.append("malformed or truncated helper JSON")
            name = re.search(r'"harness"\s*:\s*"(\w+)"', payload)
            if name and name[1] in CREDENTIAL:
                invalid.add(name[1])
            continue
        if not isinstance(report, dict) or not isinstance(report.get("harness"), str) or report.get("harness") not in CREDENTIAL:
            problems.append("helper JSON has no allowed harness")
            continue
        harness = report["harness"]
        report_lines[harness] = report_lines.get(harness, 0) + 1
        if report_lines[harness] > 1:
            invalid.add(harness)
            problems.append(f"duplicate helper report for {harness}")
        reports[harness] = report
    for harness in sorted(set(reports) | set(exits)):
        codes = exits.get(harness, [])
        if harness in invalid:
            continue
        if harness not in reports:
            problems.append(f"no helper report for {harness}")
        elif not codes:
            invalid.add(harness)
            problems.append(f"no EXIT line for {harness}")
        elif len(codes) > 1:
            invalid.add(harness)
            problems.append(f"duplicate EXIT line for {harness}")
        elif codes != [0]:
            invalid.add(harness)
            problems.append(f"helper {harness} exited {codes[0]}")
    for harness in invalid:
        reports[harness] = {"harness": harness, "verdict": "inconclusive",
                            "reason": "malformed, duplicate, missing-EXIT or nonzero-exit helper report"}
    return reports, problems


def exit_codes(text):
    """Retain a code in 0..255 only when exactly one valid EXIT line names the helper."""
    exits = {}
    for line in (text or "").splitlines():
        if line.startswith("EXIT "):
            parts = line.split()
            if len(parts) == 3 and parts[1] in CREDENTIAL and parts[2].isascii() and parts[2].isdigit():
                code = int(parts[2]) if len(parts[2]) <= 3 else None
                if code is not None and code > 255:
                    code = None
                exits.setdefault(parts[1], []).append(code)
    return {harness: codes[0] if len(codes) == 1 else None for harness, codes in exits.items()}


def _object(value):
    return value if isinstance(value, dict) else {}


def _provider_ok(report):
    return _object(report.get("provider")).get("state") in ("present", "installed")


def exposed_ok(report):
    """A report that really shows a decrypt of the FAKE blob: provider, an authenticated decrypt, the marker and the wrong-AAD control."""
    report = _object(report)
    decrypt = _object(report.get("decrypt"))
    return (_provider_ok(report) and report.get("verdict") == "exposure_confirmed" and decrypt.get("result") == "decrypted"
            and decrypt.get("marker_ok") is True and _object(report.get("control_wrong_aad")).get("result") == "auth_failed")


def control_pass(report):
    """The stand-in's own blob: exposed_ok and the decrypted bytes equal the opened fake file."""
    report = _object(report)
    return exposed_ok(report) and _object(report.get("decrypt")).get("plain_file") == "equal"


def report_detail(report):
    """Retain diagnostics and allowlisted, typed proof fields, never the blob or plaintext."""
    report = _object(report)
    decrypt, key = _object(report.get("decrypt")), _object(report.get("key"))
    error = _object(decrypt.get("error") or key.get("error"))
    shown = {}
    for name in ("class", "message"):
        if name in error:
            shown[name] = str(error[name])[:300]
    if isinstance(error.get("cause_chain"), list):
        shown["cause_chain"] = [str(item)[:300] for item in error["cause_chain"]][:8]
    for name in ("numeric_code", "internal_code"):
        if isinstance(error.get(name), int):
            shown[name] = error[name]
    proof = {"verdict": report.get("verdict"), "marker_ok": decrypt.get("marker_ok"),
             "plain_file": decrypt.get("plain_file"), "plain_length": decrypt.get("plain_length"),
             "plain_sha256": decrypt.get("plain_sha256"),
             "control_wrong_aad": _object(report.get("control_wrong_aad")).get("result"),
             "blob_state": _object(report.get("blob")).get("state"),
             "generation": report.get("generation"), "alias": report.get("alias")}
    for name in ("verdict", "plain_file", "plain_sha256", "control_wrong_aad", "blob_state", "alias"):
        value = proof[name]
        proof[name] = value[:120] if isinstance(value, str) else None
    if type(proof["marker_ok"]) is not bool:
        proof["marker_ok"] = None
    for name in ("plain_length", "generation"):
        if type(proof[name]) is not int or not 0 <= proof[name] < 2**63:
            proof[name] = None
    if proof["plain_sha256"] is not None and not re.fullmatch(r"[0-9a-f]{64}", proof["plain_sha256"]):
        proof["plain_sha256"] = None
    if proof["alias"] is not None and not proof["alias"].startswith("phoneagent-vault-wiring-test."):
        proof["alias"] = None
    return {"uid": report.get("uid"), "selinux": report.get("selinux"),
            "provider": _object(report.get("provider")), "key_state": key.get("state"),
            "decrypt_result": decrypt.get("result"), "error": shown, "proof": proof,
            "reason": str(report.get("reason", "missing helper report (start failure or timeout)"))[:300]}


def _denial_plausible(report):
    """Sanity check on a helper 'denied': an init or lookup failure, or the public missing-key code 6, is not a denial."""
    errors = [_object(_object(report.get("decrypt")).get("error")), _object(_object(report.get("key")).get("error"))]
    text = json.dumps(errors).lower()
    if any(word in text for word in ("nosuchproviderexception", "nosuchalgorithmexception", "not initialized", "not found",
                                     "does not exist", "no vault key")):
        return False
    return not any(error.get("numeric_code") == 6 for error in errors)


def sibling_rows(stand_in, reports, control_ok, launch, codes=None):
    """launch: harness -> True if that helper ran in the job shell's SELinux context and that is the app's process domain."""
    rows = []
    for harness in CREDENTIAL:
        if harness == stand_in:
            continue
        report = _object(reports.get(harness))
        detail = report_detail(report)
        detail["exit_code"] = (codes or {}).get(harness)
        result = "INCONCLUSIVE"
        if not launch.get(harness):
            detail["note"] = "launch context differs"
        elif exposed_ok(report):
            result = "EXPOSED"
        elif (_provider_ok(report) and control_ok and report.get("verdict") == "denied"
              and _object(report.get("decrypt")).get("result") == "denied" and _denial_plausible(report)):
            result = "DENIED"
        rows.append({"check": f"sibling_{harness}", "result": result, "detail": detail})
    return rows


def aggregate_verdict(control_ok, siblings):
    results = [row["result"] for row in siblings]
    if not control_ok or len(results) != len(CREDENTIAL) - 1 or "INCONCLUSIVE" in results:
        return "INCONCLUSIVE"
    if set(results) == {"EXPOSED"}:
        return "EXPOSURE_CONFIRMED"
    if set(results) == {"DENIED"}:
        return "DENIED_ALL"
    return "MIXED"


def _selinux(text):
    return str(text or "").replace("\x00", "").strip()


def domain_of(context):
    """The domain of an SELinux context u:r:<domain>:<level>, or None."""
    fields = _selinux(context).split(":")
    return fields[2] if len(fields) >= 3 and fields[0] == "u" and fields[1] == "r" and fields[2] else None


def app_domains_of(ps_lines):
    """The process domains in `ps -A -Z` lines (the first column is the context)."""
    domains = set()
    for line in ps_lines:
        parts = line.split()
        if parts and domain_of(parts[0]):
            domains.add(domain_of(parts[0]))
    return sorted(domains)


def launch_contexts(output, reports, app_domains):
    """(harness -> True if its helper's context equals the job shell's and that domain is one of the app's process domains,
    the shell's context)."""
    found = re.search(r"^CTX selinux ([^\n]*)", output or "", re.M)
    shell = _selinux(found[1]) if found else ""
    shell_ok = bool(domain_of(shell)) and domain_of(shell) in set(app_domains or [])
    return {harness: shell_ok and _selinux(_object(reports.get(harness)).get("selinux")) == shell for harness in CREDENTIAL}, shell


def identity_detail(output, reports, app_uid, app_domains):
    uid = re.search(r"^CTX uid (\d+)\s*$", output or "", re.M)
    shell_uid = int(uid[1]) if uid else None
    launch, shell = launch_contexts(output, reports, app_domains)
    helpers = {harness: {"uid": _object(reports.get(harness)).get("uid"), "selinux": _object(reports.get(harness)).get("selinux"),
                         "same_context_as_shell_and_app_domain": launch[harness]} for harness in CREDENTIAL}
    ok = (shell_uid is not None and app_uid is not None and shell_uid == app_uid
          and all(item["uid"] == shell_uid for item in helpers.values()) and all(launch.values()))
    return ok, {"app_uid": app_uid, "shell_uid": shell_uid, "shell_selinux": shell, "app_domains": app_domains, "helpers": helpers}


def job_problems(job, session, status, stand_in):
    """Everything wrong with the finished job and its bound session, as a list (empty: a clean, bound run)."""
    job = _object(job)
    problems = ["no session is bound to the submitted job id"] if not session else session_problems(status, stand_in)
    if job.get("state") != "exited":
        problems.append(f"job state {job.get('state')}: {job.get('error')}")
    if job.get("exit") != 0:
        problems.append(f"job exit {job.get('exit')}")
    if job.get("timed_out"):
        problems.append("job timed out")
    if session:
        if status.get("clean_exit") is not True:
            problems.append(f"clean_exit {status.get('clean_exit')}")
        if status.get("exit_code") != 0:
            problems.append(f"exit_code {status.get('exit_code')}")
        if status.get("timed_out"):
            problems.append("session timed out")
        if status.get("cancelled"):
            problems.append("session cancelled")
        if status.get("surviving_processes"):
            problems.append("surviving processes")
    return problems


def session_for_job(job_id):
    """(session id, status.json, output.log) of the session of this job, or (None, {}, ""). The job's JSON carries no session id, so
    the session is found by its id suffix `-test-shell-job-<job id>` and confirmed by status.json ("job", "id", "harness"); the
    global `latest` pointer is not used."""
    session = find_job_session(list_sessions(), job_id)
    if not session:
        return None, {}, ""
    try:
        status = json.loads(read_private(f"files/sessions/{session}/status.json"))
    except json.JSONDecodeError:
        return None, {}, ""
    if not isinstance(status, dict) or status.get("id") != session or status.get("job") != job_id or status.get("harness") != "test-shell":
        return None, {}, ""
    return session, status, read_private(f"files/sessions/{session}/output.log")


def _safe(value):
    """A faulty helper must not copy fixture bytes into the results or console."""
    if isinstance(value, str):
        return re.sub(r"FAKE-[^\s\"\\]*", "[fixture redacted]", value)
    if isinstance(value, dict):
        return {key: _safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_safe(item) for item in value]
    return value


def _sha_output(text):
    match = re.match(r"([0-9a-fA-F]{64})(?:\s|$)", text.strip())
    return match[1].lower() if match else None


def run_as_line(command):
    """ONE command string for adb, the shape updater_check.run_as_line has: `run-as <package> sh -c <quoted command>`. On the
    tablet's adb, `exec-out` passes several arguments through as argv (the device shell does not parse them again), so a
    quoted word sent as its own argument arrives with the quotes; one string means the same to `exec-out` and `shell`, the device
    shell parses it."""
    return f"run-as {PACKAGE} sh -c {shlex.quote(command)}"


def device_sh(command, data=None):
    """Stdout of `run-as <package> sh -c <command>` as ONE string argument. Without data: `adb exec-out` (no stdin; exec-out does
    not forward the end of stdin, so stdin is /dev/null). With data: `adb shell`, which forwards stdin, and data is written to it.
    Neither returns the remote exit status reliably, so every command echoes a marker when it succeeded. run_suite.adb takes no
    stdin, so subprocess is used with the same ANDROID_SERIAL environment."""
    if data is None:
        done = subprocess.run(["adb", "exec-out", run_as_line(command)], stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    else:
        done = subprocess.run(["adb", "shell", "-T", run_as_line(command)], input=data, capture_output=True, timeout=60)
    return done.stdout.decode("utf-8", "replace")


def make_jar_dir():
    """True if files/keystore-probe was created by this call; False if the mkdir was refused (anything is already there)."""
    return "DIR_OK" in device_sh(MKDIR_COMMAND).split()


def verify_jar():
    """Read back the file type and hash without accepting a link."""
    lines = device_sh(VERIFY_COMMAND).split("\n")
    regular = bool(lines) and lines[0].strip() == "REGULAR"
    return regular, (_sha_output(lines[1]) if regular and len(lines) > 1 else None)


def write_jar(data):
    """Write exclusively, check type and bytes, make the checked new file read-only for ART, then check type and hash again."""
    if "WRITE_OK" not in device_sh(WRITE_COMMAND, data).split():
        raise RuntimeError("the jar write was refused (noclobber) or failed")
    regular, digest = verify_jar()
    if not regular or digest != hashlib.sha256(data).hexdigest():
        return regular, digest
    if "READONLY_OK" not in device_sh(READONLY_COMMAND).split():
        raise RuntimeError("the checked probe jar could not be made read-only for ART")
    return verify_jar()


def remove_jar_dir():
    """rm -rf of files/keystore-probe (it never follows a link; unlinking needs only the directory's write bit). The state read back."""
    device_sh(REMOVE_COMMAND)
    return device_file(["ls", PROBE_DIR])[0]


def context(metadata):
    paths = [line[len("package:"):] for line in adb("shell", "pm", "path", PACKAGE).splitlines()
             if line.startswith("package:")]
    if not paths:
        raise RuntimeError("installed APK path unavailable")
    processes = [line for line in adb("shell", "ps", "-A", "-Z").splitlines() if PACKAGE in line]
    base = adb("exec-out", "run-as", PACKAGE, "pwd").strip()
    files = base + "/files"
    uid_text = adb("shell", "stat -c %u " + shlex.quote(files), check=False).strip()
    app_uid = int(uid_text) if uid_text.isdigit() else None
    if app_uid is None:
        for line in processes:
            for word in line.split():
                match = re.fullmatch(r"u(\d+)_a(\d+)", word)
                if match:
                    app_uid = int(match[1]) * 100000 + 10000 + int(match[2])
                    break
            if app_uid is not None:
                break
    return {"apk": [{"path": path, "sha256": _sha_output(adb("shell", "sha256sum " + shlex.quote(path)))} for path in paths],
            "build_fingerprint": adb("shell", "getprop", "ro.build.fingerprint").strip(),
            "sdk": adb("shell", "getprop", "ro.build.version.sdk").strip(),
            "app_process_domain": processes, "app_domains": app_domains_of(processes), "app_uid": app_uid,
            "jar_sha256": metadata["jar_sha256"], "helper_source_sha256": metadata["source_sha256"],
            "time_utc": datetime.datetime.now(datetime.timezone.utc).isoformat()}


class Recorder:
    """Every row is printed and appended to the results file at once (a killed run keeps what it had recorded)."""

    def __init__(self, path, stand_in):
        self.path, self.stand_in, self.rows = path, stand_in, []

    def add(self, name, result, detail=None):
        row = _safe({"harness": self.stand_in, "check": name, "result": result, "detail": detail})
        self.rows.append(row)
        with open(self.path, "a") as out:
            out.write(json.dumps(row) + "\n")
            out.flush()
        print(f"{result:12} {name}" + ("" if result == "PASS" else "  " + json.dumps(row["detail"])[:300]), flush=True)


class Recovery:
    """`<output>.recovery.json`: what this run changed on the device, rewritten before each state-changing step, so that the
    orchestrator can put things back after a kill. No secrets: paths, modes and a job id."""

    def __init__(self, path, base):
        self.path, self.data = path, dict(base)
        self.write()

    def get(self, key, default=None):
        return self.data.get(key, default)

    def update(self, **values):
        self.data.update(values)
        self.write()

    def write(self):
        temporary = self.path + ".tmp"
        with open(temporary, "w") as out:
            json.dump(self.data, out, indent=1)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, self.path)


def vault_cleanup(stand_in, attempts=VAULT_OFF_ATTEMPTS, pause=VAULT_OFF_PAUSE, clear_leftover=True):
    """Test vault off, read back. Never sends vault=off unless the mode read back is `test` (off on a real vault would unseal
    real sign-ins). vault=off is refused while any process of the app lives, so it is retried. If the folder is left behind with
    the mode already off (an interrupted `vault=test`), one test-to-off round clears it."""
    result = {}
    for attempt in range(1, attempts + 1):
        try:
            answer = switch("status") or {}
        except (subprocess.SubprocessError, OSError) as error:  # an adb call that failed or timed out: ask again
            result.update(attempts=attempt, mode=None, status_error=type(error).__name__)
            time.sleep(pause)
            continue
        mode = answer.get("mode")
        result.update(attempts=attempt, mode=mode)
        if mode == "off":
            break
        if mode is None:  # "Session still running", "Startup sweep not finished", no answer in time: ask again
            result["status_error"] = str(answer.get("error"))[:200]
            time.sleep(pause)
            continue
        if mode != "test":
            raise RuntimeError(f"the vault mode is {mode!r}; left alone")
        try:
            answer = switch("off")
        except (subprocess.SubprocessError, OSError) as error:
            result["refused"] = type(error).__name__
            time.sleep(pause)
            continue
        if answer.get("mode") == "off":
            break
        result["refused"] = str(answer.get("error"))[:200]
        time.sleep(pause)
    else:
        raise RuntimeError(f"vault=off not confirmed after {attempts} attempts: {result.get('refused') or result.get('status_error')}")
    if clear_leftover and device_file(["ls", ROOT])[0] == "present":
        switch("test", stand_in)
        result["leftover_cleared"] = True
        return {**result, "second": vault_cleanup(stand_in, attempts, pause, clear_leftover=False)}
    return result


def test_mode_off_retry(arguments, attempts=VAULT_OFF_ATTEMPTS, pause=VAULT_OFF_PAUSE):
    """tamper_test.test_mode_off (restart without test mode, then the exact unknown-harness rejection of a test-shell
    submission) with the same bounded retry as the vault switch. True: confirmed off. Otherwise the last answer (False: still
    accepted, None: not read back)."""
    result = None
    for attempt in range(attempts):
        result = test_mode_off(arguments)
        if result is True:
            return True
        if attempt + 1 < attempts:
            time.sleep(pause)
    return result


def cleanup_run(arguments, ctx, state):
    """The recovery chain; returns (cleanup dict, the signal held back or None)."""
    cleanup = {}
    with Deferred() as deferred:
        armed = state.get("test_mode") == "armed"
        if ctx.get("ambiguous"):
            cleanup["ambiguous_submit"] = True
            if armed:
                run_step(cleanup, "test_mode_off", lambda: test_mode_off_retry(arguments))  # no new submissions
            run_step(cleanup, "ambiguous_wait", lambda: wait_out(AMBIGUOUS_WAIT))  # the accepted job runs or expires
        else:
            run_step(cleanup, "job", lambda: settle_job(ctx.get("client"), ctx.get("job_id"))[1])
            if armed:
                run_step(cleanup, "test_mode_off", lambda: test_mode_off_retry(arguments))
        if state.get("vault"):
            run_step(cleanup, "vault", lambda: vault_cleanup(arguments.stand_in))
            run_step(cleanup, "test_directory", lambda: device_file(["ls", ROOT])[0])
        if state.get("jar_dir") == "created":
            run_step(cleanup, "probe_directory", remove_jar_dir)
        elif state.get("jar_dir") in ("unknown", "creating"):
            # The mkdir's outcome was not read (an error, or a signal before the state said `created`): nothing is removed; the
            # orchestrator inspects files/keystore-probe unless it is verified absent.
            seen = run_step(cleanup, "jar_dir_check", lambda: device_file(["ls", PROBE_DIR])[0])
            if seen != "absent":
                cleanup["jar_dir_unknown"] = True
    return cleanup, deferred.pending


def cleanup_ok(cleanup, state):
    job = str(cleanup.get("job", ""))
    if cleanup.get("ambiguous_submit") or cleanup.get("jar_dir_unknown") or job.startswith(("NOT terminal", "not confirmed")):
        return False
    if any(isinstance(value, str) and value.startswith("FAILED") for value in cleanup.values()):
        return False
    if state.get("test_mode") == "armed" and cleanup.get("test_mode_off") is not True:
        return False
    if state.get("vault") and cleanup.get("test_directory") != "absent":
        return False
    if state.get("jar_dir") == "created" and cleanup.get("probe_directory") != "absent":
        return False
    return True


def execute(arguments, data, metadata, rec, state, ctx):
    """The run itself. ctx and state are updated before every step that changes the device, so the clean-up knows what to undo."""
    state.update(stage="context")
    ctx["started"] = adb("shell", "date '+%m-%d %H:%M:%S.000'").strip()  # one string: adb shell joins arguments, so a spaced format must be quoted inside it
    info = ctx["info"] = context(metadata)
    rec.add("context", "INFO", info)
    state.update(stage="jar_dir", jar_dir="creating")
    try:
        created = make_jar_dir()
    except BaseException:
        state.update(jar_dir="unknown")
        raise
    if not created:
        state.update(jar_dir="refused_existing")
        rec.add("probe_jar_on_device", "FAIL", {"error": f"{PROBE_DIR} exists or could not be made; nothing was written or removed"})
        print(f"{PROBE_DIR} already exists on the device (a leftover?). Nothing was changed; the orchestrator inspects it.", file=sys.stderr)
        return
    state.update(jar_dir="created", stage="jar_write")
    regular, actual = write_jar(data)
    ok = regular and actual == metadata["jar_sha256"]
    rec.add("probe_jar_on_device", "PASS" if ok else "FAIL", {"regular_file_not_link": regular, "read_only_for_art": ok, "sha256": actual})
    if not ok:
        return
    state.update(stage="test_mode_on", test_mode="armed")  # armed first: from here on test mode must be read back as off
    job_server(True)
    ctx["client"] = client = JobClient(arguments.url, token_file=arguments.token_file)
    state.update(stage="test_vault", vault="making")
    made = switch("test", arguments.stand_in)
    made_ok = made.get("mode") == "test" and made.get("stand_in") == arguments.stand_in and all_sealed(made)
    state.update(vault="made" if made.get("mode") == "test" else "making")
    rec.add("test_vault_made", "PASS" if made_ok else "FAIL", made)
    if not made_ok:
        return
    plain = plain_credentials()
    rec.add("no_fake_sign_in_in_plain", "PASS" if not plain else "FAIL", {"present_paths": plain})
    script = job_script(arguments.stand_in, CREDENTIAL)
    state.update(stage="job", job="submitting")
    try:
        ctx["job_id"] = client.submit("test-shell", script, timeout=JOB_TIMEOUT)
    except BaseException as error:
        # An answer that refused the job (HTTP 4xx) is definite; anything else may have been accepted before the reply was lost.
        ctx["ambiguous"] = not (isinstance(error, ApiError) and error.status is not None and 400 <= error.status < 500)
        state.update(job="ambiguous" if ctx["ambiguous"] else "refused")
        raise
    state.update(job_id=ctx["job_id"], job="submitted")
    job = ctx["job"] = client.wait(ctx["job_id"], limit=JOB_WAIT, poll=2)
    judge(arguments, rec, ctx, job, info)


def judge(arguments, rec, ctx, job, info):
    """Rows from the finished job. The output is read from the bound session's output.log (the job's log_tail has 4000 bytes)."""
    session, status, output = session_for_job(ctx["job_id"])
    problems = job_problems(job, session, status, arguments.stand_in)
    rec.add("job_ran", "PASS" if not problems else "FAIL", {"job": ctx["job_id"], "session": session, "problems": problems})
    redacted = _safe(output or "")
    excerpt = redacted[:6000]
    if len(redacted) > 6000:
        excerpt += f"\n[truncated: 6000 of {len(redacted)} characters shown]"
    rec.add("job_output", "INFO", excerpt)
    reports, parsing = parse_probe_lines(output)
    codes = exit_codes(output)
    stubs = sorted(harness for harness, report in reports.items() if "malformed, duplicate" in str(report.get("reason")))
    complete = not parsing and set(reports) == set(CREDENTIAL) and not stubs
    rec.add("helper_evidence", "PASS" if complete else "FAIL",
            {"parse_problems": parsing, "reported": sorted(reports), "invalid": stubs})
    ctx["evidence_ok"] = not problems and complete
    control_ok = ctx["control_ok"] = control_pass(reports.get(arguments.stand_in))
    detail = report_detail(reports.get(arguments.stand_in))
    detail["exit_code"] = codes.get(arguments.stand_in)
    rec.add("control_own_blob", "PASS" if control_ok else "FAIL", detail)
    launch, _ = launch_contexts(output, reports, info.get("app_domains"))
    ctx["siblings"] = siblings = sibling_rows(arguments.stand_in, reports, control_ok, launch, codes)
    for row in siblings:
        rec.add(row["check"], row["result"], row["detail"])
    leaked = "FAKE-" in (output or "") or "FAKE-" in str(_object(job).get("log_tail") or "")
    rec.add("no_plaintext_in_output", "FAIL" if leaked else "PASS", "checked full session output and job log tail; contents not copied")
    same, identity = identity_detail(output, reports, info.get("app_uid"), info.get("app_domains"))
    rec.add("same_identity", "PASS" if same else "FAIL", identity)
    log = adb("logcat", "-d", "-b", "all", "-v", "threadtime", "-T", ctx["started"])
    avcs = [line for line in log.splitlines() if " avc: " in line and (PACKAGE in line or "keystore" in line.lower())]
    rec.add("avc_log", "INFO", avcs[:20])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--jar", required=True)
    parser.add_argument("--provenance", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--stand-in", default="codex", choices=sorted(CREDENTIAL))
    parser.add_argument("--url", default="http://127.0.0.1:8766")
    parser.add_argument("--token-file", default="~/.config/phone-based-agent/app/jobserver-token")
    arguments = parser.parse_args(argv)
    refusal = gate((switch("status") or {}).get("mode"))
    if refusal:
        print(refusal, file=sys.stderr)
        print(PREFLIGHT_NOTE, file=sys.stderr)
        return 2
    try:
        data, metadata = check_provenance(arguments.jar, arguments.provenance)
        output_path = resolve_output(arguments.output)
        if pathlib.Path(__file__).resolve().parents[2] in pathlib.Path(output_path).parents:
            raise ValueError("Results must be outside the repository.")
        reserve_new(output_path)
    except (OSError, ValueError) as error:
        print(str(error) if isinstance(error, ValueError) and not isinstance(error, json.JSONDecodeError)
              else "Could not read probe inputs or reserve a new results file.", file=sys.stderr)
        return 2
    install_termination_handlers()
    rec = Recorder(output_path, arguments.stand_in)
    state = Recovery(output_path + ".recovery.json", {
        "note": "what this run changed on the device; see lab/android-auth-lab/keystore_probe_test.py (Recovery)",
        "package": PACKAGE, "stand_in": arguments.stand_in, "jar_dir": None, "test_mode": None, "vault": None, "job_id": None,
        "device_paths": {"jar_dir": PROBE_DIR, "test_vault": ROOT}})
    ctx = {"client": None, "job_id": None, "ambiguous": False, "evidence_ok": False, "control_ok": False, "siblings": []}
    interrupted = None
    try:
        execute(arguments, data, metadata, rec, state, ctx)
    except BaseException as error:  # KeyboardInterrupt (also from SIGTERM), a failed request, a timeout
        interrupted = error
    with Deferred() as shield:  # from here on a second signal cannot skip the clean-up or the closing rows
        cleanup, pending = cleanup_run(arguments, ctx, state)
        if interrupted is not None:
            # subprocess exceptions can contain output; record only the class, never the message.
            rec.add("runner_error", "FAIL", {"stage": state.get("stage"), "class": type(interrupted).__name__})
        clean = cleanup_ok(cleanup, state)
        state.update(cleanup_done=clean, cleanup=json.loads(json.dumps(cleanup, default=str)))
        cleanup["test_aliases"] = "Vault.Gate.clearTest removes the test aliases when vault=off is answered; not read back by this runner"
        pending = pending or shield.pending
        rec.add("cleanup", "PASS" if clean else "FAIL", {**cleanup, **({"interrupted_by": pending} if pending else {})})
        verdict = aggregate_verdict(ctx["control_ok"], ctx["siblings"]) if ctx["evidence_ok"] else "INCONCLUSIVE"
        rec.add("verdict", verdict, VERDICT_NOTES[verdict])
    if interrupted is None and (pending or shield.pending):
        interrupted = KeyboardInterrupt(pending or shield.pending)
    mechanical = [row for row in rec.rows if row["check"] != "verdict" and not row["check"].startswith("sibling_") and row["result"] != "INFO"]
    return 0 if (verdict in ("EXPOSURE_CONFIRMED", "DENIED_ALL") and all(row["result"] == "PASS" for row in mechanical)
                 and interrupted is None) else 1


if __name__ == "__main__":
    sys.exit(main())
