#!/usr/bin/env python3
"""The update test, upgrade path only (docs/RELEASE_PLAN.md item 3, LAUNCH_GATES.md "Signed releases and updates"; results: docs/TESTING.md).

There is no previous release yet, so the scenario is built: two APKs of the host app, the same package, the same signer, versionCode N and
N+1 (`lab/android-auth-lab/build.py --stream <name>` and `... --version-code N+1`; `--apk-v1` and `--apk-v2` take any pair that meets that).

    python3 lab/android-auth-lab/update_test.py --serial emulator-5590 --apk-v1 <v1.apk> --apk-v2 <v2.apk> --output <new-file>.jsonl [--uninstall-first]

EMULATORS ONLY: the script uninstalls nothing without --uninstall-first, but it installs, updates and clears the app's data, and the
tablet holds the owner's sign-ins, so a serial that is not an emulator is refused before anything is touched. No model runs, no provider
sign-ins: the jobs are `test-shell` jobs of the job server's test mode, the sign-ins are FAKE-... files the script plants, and no token is
printed or written (the pairing key lives in a temporary directory that is deleted at the end).

What it does, each a row in --output (PASS, FAIL, INFO, UNSUPPORTED, ERROR):
  1. checks both APKs with aapt2 and apksigner: one package, v2's versionCode higher, one signer; checks the emulator;
  2. installs v1 and drives the first run as a user would (FirstRunActivity: "My agent device" to the pairing screen);
  3. turns Always on on, pairs this workstation as a phone (the listener of the app, through adb forwards), and creates state: a
     `test-shell` job through the paired phone with an Idempotency-Key, two FAKE sign-ins (codex, claude) sealed by the real vault
     (action=vault on, then a job), and the settings (Always on, the role, the vault mode);
  4. records the app's whole state (the SHA-256 of every file under files/jobserver, files/sessions, files/harness, files/vault,
     no_backup, shared_prefs and the device-protected storage), the device's identity (pin prefix), the paired phones;
  5. `adb install -r` v2, and without opening the app waits for the paired phone's request to be answered again (no re-pair, no tap);
  6. checks: the pairing and the device identity are the same and the old pairing works; settings are the same; no file of the state is
     missing or changed (except the few files the app rewrites by itself, which are named); the job's record is there and its
     Idempotency-Key replays to the same job with no second job; the vault is still sealed, the same size, and `vault=off` gives back
     the planted fake sign-ins byte for byte;
  7. `adb install -r` v1 over v2: Android must refuse it (INSTALL_FAILED_VERSION_DOWNGRADE) and leave v2 working with its data. Rollback
     is not promised (RELEASE_PLAN item 3); this row only documents what Android does.

What an emulator cannot do: run a harness or a passing job. The arm64 binaries run under translation and the job helper crashes (exit
139, seen on the emulator image of 5 November 2026), so the job in this test is a FINISHED job whose record is checked, not a passed one.
A payload-stripped copy (client_repack.py) of the APKs is used when the full 2 GB APK does not fit the emulator's disk or the host's.
"""
import argparse
import json
import os
import pathlib
import re
import shutil
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import emulator_lab as el  # noqa: E402
import phonelink  # noqa: E402

SERVICE_BACK_S = 120  # after `install -r`, how long the paired phone may wait for the app to answer again with no tap
ANSWER_SCRIPT = "echo update-test; exit 0"


def apk_row_problems(first, second):
    """What is wrong with the APK pair, as a list (empty: fine). Both are dicts from emulator_lab.apk_identity (or None)."""
    problems = []
    for name, apk in (("v1", first), ("v2", second)):
        if apk is None:
            problems.append(f"{name} is not an APK aapt2 can read")
        elif apk["package"] != el.PACKAGE:
            problems.append(f"{name} is {apk['package']}, not {el.PACKAGE}")
        elif not apk["signer"]:
            problems.append(f"{name} has no signature apksigner can verify")
    if not problems:
        if second["version_code"] <= first["version_code"]:
            problems.append(f"v2's versionCode {second['version_code']} is not higher than v1's {first['version_code']}")
        if first["signer"] != second["signer"]:
            problems.append("v1 and v2 are signed by different keys: Android refuses the update")
    return problems


def phones_of(answer):
    """[(id, paired_at)] of the phones in a phonelink status answer, in order."""
    return [(phone["id"], phone["paired_at"]) for phone in (answer or {}).get("phones", [])]


def wait_for_answer(lab, phone, pairing, limit=SERVICE_BACK_S):
    """Polls GET /v1/health through the paired phone until it is answered. Returns (seconds, reply, error): reply is the health JSON; a
    NotPaired (403) ends the wait at once, since waiting cannot bring a lost pairing back."""
    started = time.monotonic()
    last = None
    while time.monotonic() - started < limit:
        try:
            status, health = lab.call(phone, pairing, "GET", "/v1/health", read_timeout=15)
            if status == 200 and health:
                return time.monotonic() - started, health, None
            last = f"HTTP {status}"
        except phonelink.NotPaired as error:
            return time.monotonic() - started, None, f"NotPaired: {error}"
        except (phonelink.LinkError, OSError) as error:
            last = str(error)
        lab.sleep(2)
    return time.monotonic() - started, None, last


def job_dirs(lab):
    code, out = lab.run_as("ls files/jobserver/jobs 2>/dev/null")
    return sorted(line for line in out.split() if re.fullmatch(r"[0-9a-f]{16}", line))


def vault_session_problems(lab, job_id):
    """What is wrong with the status.json of the session of job `job_id` (the one the caller just ran), as a list (empty: fine). The
    latest session must be that job's own: status.json names its job."""
    latest = (lab.private("files/sessions/latest") or "").strip()
    try:
        status = json.loads(lab.private(f"files/sessions/{latest}/status.json") or "")
    except ValueError:
        return [f"no readable status.json for session {latest!r}"]
    if status.get("job") != job_id:
        return [f"the latest session {latest!r} is job {status.get('job')!r}, not the job {job_id!r} this check is about"]
    vault = status.get("vault") or {}
    problems = []
    if status.get("vault_error"):
        problems.append(f"vault_error: {status['vault_error']}")
    if vault.get("mode") != "on":
        problems.append(f"the session's vault mode is {vault.get('mode')!r}, not 'on'")
    return problems


def run(args, report):
    lab = el.Lab(args.serial, args.job_port)
    lab.require_emulator()
    phonelink.PORTS = (args.listener_port,)  # the client probes only our own forward, never another forwarded device's listener
    workdir = pathlib.Path(tempfile.mkdtemp(prefix="update-test-"))
    phone = phonelink.Phone(workdir / "phone")
    undo = []
    try:
        # 1. the APKs and the emulator
        first, second = el.apk_identity(args.apk_v1), el.apk_identity(args.apk_v2)
        problems = apk_row_problems(first, second)
        report.passed("apk_pair", not problems, "; ".join(problems) or f"{first['package']} versionCode {first['version_code']} then {second['version_code']}, one signer {first['signer'][:12]}",
                      v1={"sha256": el.file_sha256(args.apk_v1), "bytes": os.path.getsize(args.apk_v1), **(first or {})},
                      v2={"sha256": el.file_sha256(args.apk_v2), "bytes": os.path.getsize(args.apk_v2), **(second or {})},
                      payload_stripped=max(os.path.getsize(args.apk_v1), os.path.getsize(args.apk_v2)) < 100 << 20)
        if problems:
            return
        report.add("emulator", "INFO", f"{args.serial}: Android {lab.shell('getprop ro.build.version.release').strip()} (API {lab.sdk()}), "
                   f"abis {lab.shell('getprop ro.product.cpu.abilist').strip()}, {lab.shell('getprop ro.build.fingerprint').strip()}")
        if lab.installed():
            if not args.uninstall_first:
                report.add("preflight", "INCONCLUSIVE", f"{el.PACKAGE} is already installed on {args.serial}: pass --uninstall-first to remove it and its data")
                return
            report.passed("uninstalled_first", lab.uninstall(), "the emulator's copy and its data were removed")
        lab.wake_quietly()

        # 2. v1 and the first run
        ok, code, text = lab.install(args.apk_v1)
        info = lab.package_dump()
        if not report.passed("install_v1", ok and info["version_code"] == first["version_code"], text if not ok else f"versionCode {info['version_code']}"):
            return
        try:
            prefs = lab.first_run()
        except el.pct.Check as error:
            report.add("first_run", "FAIL", f"{error}: " + " | ".join(el.pct.texts(lab_screen(lab))))
            return
        report.passed("first_run", prefs.get("role") == "device" and prefs.get("step") == 4, f"role {prefs.get('role')}, step {prefs.get('step')} (the pairing screen)")

        # 3. Always on, the pairing, and the state to keep
        service = lab.always_on(True)
        report.passed("always_on_on", bool(service and service.get("always_on")), f"state {service and service.get('state')}")
        status = lab.listener_status()
        if not report.passed("listener_up", bool(status and status.get("listener_port")), f"port {status and status.get('listener_port')}"):
            return
        lab.pair(phone, "Workstation (update test)", status["listener_port"], args.listener_port, args.pairing_port)
        pairing = phone.pairing()
        health_status, _ = lab.call(phone, pairing, "GET", "/v1/health")
        if not report.passed("paired", health_status == 200, f"paired once through the app's own offer; GET /v1/health {health_status}"):
            return
        lab.test_mode(True)
        job_id, job, key = lab.run_test_job(phone, pairing, ANSWER_SCRIPT)
        report.passed("job_finished_before", job.get("state") in ("exited", "failed", "cancelled"),
                      f"job {job_id} final state {job.get('state')}, exit {job.get('exit')}" + (f", error {job['error']}" if job.get("error") else ""), job_state=job.get("state"), job_exit=job.get("exit"))
        planted = lab.plant_fake_sign_ins()
        vault_on = lab.vault("on")
        undo.append(lambda: lab.vault("off"))
        vault_job_id, vault_job, _ = lab.run_test_job(phone, pairing, ANSWER_SCRIPT)
        sealed = lab.vault("status")
        plain = lab.fake_sign_in_hashes()
        report.passed("vault_sealed_before", vault_on.get("mode") == "on" and not plain and sealed.get("mode") == "on"
                      and set((sealed.get("harnesses") or {}).values()) == {"sealed"} and sealed.get("vault_bytes", 0) > 0 and not vault_session_problems(lab, vault_job_id),
                      f"mode {sealed.get('mode')}, harnesses {sealed.get('harnesses')}, {sealed.get('vault_bytes')} bytes, fake sign-ins in plain: {sorted(plain)}, session problems {vault_session_problems(lab, vault_job_id)}")

        # 4. what to compare
        before = {"hashes": lab.hashes(), "dump": lab.package_dump(), "status": lab.listener_status(), "pid": lab.shell(f"pidof {el.PACKAGE}").strip(),
                  "jobs": job_dirs(lab), "prefs": el.parse_prefs(lab.private("shared_prefs/phone_client.xml") or ""),
                  "alwayson": el.parse_prefs(lab.private(f"/data/user_de/0/{el.PACKAGE}/shared_prefs/alwayson.xml") or "")}
        report.add("state_recorded", "INFO", f"{len(before['hashes'])} files hashed; {len(before['jobs'])} job dirs; phones {len(phones_of(before['status']))}; "
                   f"device pin {before['status'].get('device_pin')}; Always on enabled {before['alwayson'].get('enabled')}")

        # 5. the update
        started = time.monotonic()
        ok, code, text = lab.install(args.apk_v2, replace=True)
        after_dump = lab.package_dump()
        if not report.passed("update_to_v2", ok and after_dump["version_code"] == second["version_code"] and after_dump["first_install"] == before["dump"]["first_install"]
                             and after_dump["last_update"] != before["dump"]["last_update"],
                             text if not ok else f"versionCode {before['dump']['version_code']} to {after_dump['version_code']} in {time.monotonic() - started:.0f} s; first install time kept {after_dump['first_install']}, last update {after_dump['last_update']}"):
            return
        seconds, health, problem = wait_for_answer(lab, phone, pairing)
        service_after = (health or {}).get("service") or {}
        report.passed("answers_again_with_no_tap", health is not None, f"the paired phone's request was answered {seconds:.0f} s after the update finished; service {service_after.get('state')}; "
                      f"app process {before['pid'] or 'none'} then {lab.shell(f'pidof {el.PACKAGE}').strip() or 'none'}" if health is not None else f"no answer: {problem}")
        if health is None:
            return

        # 6. what survived. The files are hashed first: the lab commands below (action=vault) rewrite their own answer file.
        after_hashes = lab.hashes()
        status_after = lab.listener_status()
        same_pairing = bool(status_after) and phones_of(status_after) == phones_of(before["status"]) and phones_of(status_after) != [] \
            and status_after.get("device_pin") == before["status"].get("device_pin")
        report.passed("pairing_survives", same_pairing, f"phones {phones_of(before['status'])} then {phones_of(status_after)}; device pin {before['status'].get('device_pin')} then {status_after and status_after.get('device_pin')}; "
                      "the workstation's pairing record was never touched and the old request was answered")
        prefs_after = el.parse_prefs(lab.private("shared_prefs/phone_client.xml") or "")
        alwayson_after = el.parse_prefs(lab.private(f"/data/user_de/0/{el.PACKAGE}/shared_prefs/alwayson.xml") or "")
        vault_after = lab.vault("status")
        report.passed("settings_survive", prefs_after == before["prefs"] and alwayson_after.get("enabled") is True and vault_after.get("mode") == "on",
                      f"role/step {prefs_after}, Always on enabled {alwayson_after.get('enabled')}, vault mode {vault_after.get('mode')}")
        missing, changed, added = el.diff_state(before["hashes"], after_hashes)
        report.passed("state_files_survive", not missing and not changed,
                      f"{len(before['hashes'])} files before, {len(after_hashes)} after; missing {missing}; changed {changed}; added {added}; "
                      f"rewritten by the app itself and not counted: {sorted(p for p in before['hashes'] if p in after_hashes and before['hashes'][p] != after_hashes[p] and p not in changed)}",
                      missing=missing, changed=changed, added=added)
        dirs_after = job_dirs(lab)
        report.passed("job_records_survive", dirs_after == before["jobs"] and not [p for p in missing if "/jobs/" in p or "/sessions/" in p],
                      f"job directories {len(before['jobs'])} before, {len(dirs_after)} after; the first job's directory {'is' if job_id in dirs_after else 'is NOT'} there")
        status_old, _ = lab.call(phone, pairing, "GET", f"/v1/jobs/{job_id}")
        report.add("job_after_restart", "INFO", f"GET /v1/jobs/{job_id} after the restart: HTTP {status_old} (docs/JOB_API.md: a job id is unknown after a restart; never re-run)")
        lab.test_mode(True)
        replay_status, replay = lab.call(phone, pairing, "POST", "/v1/jobs", {"harness": "test-shell", "prompt": ANSWER_SCRIPT, "timeout": 60}, key=key)
        dirs_replay = job_dirs(lab)
        report.passed("retry_runs_no_second_job", replay_status == 200 and (replay or {}).get("id") == job_id and (replay or {}).get("replayed") is True and dirs_replay == before["jobs"],
                      f"the same Idempotency-Key and body after the update: HTTP {replay_status}, same id {(replay or {}).get('id') == job_id}, replayed {(replay or {}).get('replayed')}; "
                      f"job directories {len(before['jobs'])} then {len(dirs_replay)}")
        plain_after = lab.fake_sign_in_hashes()
        report.passed("vault_survives", vault_after.get("mode") == "on" and set((vault_after.get("harnesses") or {}).values()) == {"sealed"} and not plain_after
                      and vault_after.get("vault_bytes") == sealed.get("vault_bytes"),
                      f"mode {vault_after.get('mode')}, harnesses {vault_after.get('harnesses')}, {sealed.get('vault_bytes')} then {vault_after.get('vault_bytes')} bytes, fake sign-ins in plain {sorted(plain_after)}")
        after_job_id, job_after, _ = lab.run_test_job(phone, pairing, ANSWER_SCRIPT)
        problems_after = vault_session_problems(lab, after_job_id)
        # The job's own state is not a condition: an emulator cannot run a job to a pass (exit 139, or `failed` on a stripped APK). What is
        # checked is the vault: the new session's status.json has the vault object in mode on and no vault_error.
        report.passed("vault_works_after_update", not problems_after,
                      f"a new job after the update ran through the vault: session problems {problems_after}; the job itself ended {job_after.get('state')}, exit {job_after.get('exit')} (not a condition)")
        off = lab.vault("off")
        undo.clear()
        restored = lab.fake_sign_in_hashes()
        report.passed("fake_sign_ins_come_back", off.get("mode") == "off" and restored == planted,
                      f"vault off: mode {off.get('mode')}; the fake sign-ins are back in plain, identical to what was planted: {restored == planted} ({sorted(restored)})")

        # 7. the downgrade
        ok, code, text = lab.install(args.apk_v1, replace=True)
        still = lab.package_dump()
        seconds, health_after_downgrade, problem = wait_for_answer(lab, phone, pairing, 60)
        report.passed("downgrade_refused", not ok and code == "INSTALL_FAILED_VERSION_DOWNGRADE" and still["version_code"] == second["version_code"] and health_after_downgrade is not None,
                      f"adb install -r of v1 over v2: {code}; installed versionCode {still['version_code']}; the paired phone is still answered {health_after_downgrade is not None}"
                      + ("" if health_after_downgrade is not None else f" ({problem})"), failure=text if not ok else None)
        report.add("rollback", "INFO", "documented, not promised: Android refuses a lower versionCode (RELEASE_PLAN item 3); `-d` was not tried")
    finally:
        for step in reversed(undo):
            try:
                step()
            except Exception as error:  # noqa: BLE001: cleanup must not hide the result
                print(f"cleanup step failed: {error}", file=sys.stderr)
        try:
            pairing = phone.pairing()
            if pairing:
                try:
                    lab.call(phone, pairing, "POST", "/gw/v1/unpair", {})
                except (phonelink.LinkError, OSError):
                    pass
        finally:
            lab.drop_forwards()
            shutil.rmtree(workdir, ignore_errors=True)


def lab_screen(lab):
    return el.pct.Device(lab.serial).dump()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--serial", required=True, help="the emulator, e.g. emulator-5590 (a serial that is not an emulator is refused)")
    parser.add_argument("--apk-v1", required=True, help="the older APK (lower versionCode)")
    parser.add_argument("--apk-v2", required=True, help="the newer APK (same package and signer, higher versionCode)")
    parser.add_argument("--output", required=True, help="JSON lines results file (new name every run)")
    parser.add_argument("--uninstall-first", action="store_true", help="remove an installed copy of the app (and its data) from the emulator first")
    parser.add_argument("--job-port", type=int, default=28766, help="workstation port forwarded to the app's job server")
    parser.add_argument("--listener-port", type=int, default=28771, help="workstation port forwarded to the app's phone listener")
    parser.add_argument("--pairing-port", type=int, default=28772, help="workstation port forwarded to the app's pairing port")
    args = parser.parse_args(argv)
    report = el.Report(args.output)
    try:
        run(args, report)
    except SystemExit:
        raise
    except Exception as error:  # noqa: BLE001: a script failure is a row, not a lost run
        report.add("script", "ERROR", f"{type(error).__name__}: {error}")
    verdict = "FAIL" if report.failed() else "PASS" if report.exit_code() == 0 else "INCONCLUSIVE"
    report.add("summary", verdict, report.summary_text())
    return report.exit_code()


if __name__ == "__main__":
    sys.exit(main())
