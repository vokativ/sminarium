#!/usr/bin/env python3
"""The restore test: a restore forces re-pairing (docs/RELEASE_PLAN.md item 4, LAUNCH_GATES.md "Secrets and pairing identities are outside backup").

    python3 lab/android-auth-lab/restore_test.py --serial emulator-5590 --apk <auth-lab.apk> --output <new-file>.jsonl [--uninstall-first]

EMULATORS ONLY (a serial that is not an emulator is refused before anything is touched): it uninstalls the app, which deletes its
Keystore keys and data, and the tablet holds the owner's sign-ins. No model runs and no provider sign-ins: the only jobs are `test-shell`
jobs, the only sign-ins are FAKE-... files the script plants, and no token is printed or written (the old job token and the old pairing
are held in memory and in a temporary directory that is deleted at the end).

The test is a negative one, so it first proves it can see data in a backup. The platform backup is Android's own, through `bmgr`, to the
emulator image's local transport (`com.android.localtransport/.LocalTransport`, a debug transport: the image has no Google account, so
Google's transport is not usable). If the image has no local transport the test stops with UNSUPPORTED and names what is missing.

Rows (PASS, FAIL, INFO, UNSUPPORTED, INCONCLUSIVE, ERROR):
  1. the APK's own manifest (aapt2): allowBackup false, fullBackupContent false; the installed package has no ALLOW_BACKUP flag;
  2. the backup manager: found state, the local transport selected (and put back at the end);
  3. POSITIVE CONTROL (backup_control.py): an app that allows backup, with a planted file, is backed up, uninstalled, installed again:
     the file comes back. If it does not, nothing below means anything and the run says INCONCLUSIVE;
  4. the app installed, first run done, paired with this workstation, a finished `test-shell` job, two FAKE sign-ins, the pairing list,
     the job token: the data a backup could carry;
  5. `bmgr backupnow` of the app: refused ("Backup is not allowed"), the app is in no backup set and not in the full-backup queue,
     while the control is in both;
  6. the app is uninstalled (its data and Keystore keys go, as on a new device) and installed again, and `bmgr restore` is run for it:
     NOTHING comes back: no file in files/, no_backup/, shared_prefs/, no pairing list, no job token, no fake sign-in;
  7. the app starts again: a new device identity, an empty paired list, a new job token; the OLD pairing is refused (the old phone sees
     another device: pin mismatch; the old phone key presented to the new device is refused with the app's own 403 text and log line); the OLD job token gets 401; the old
     job is unknown; a FRESH pairing is needed, and works;
  8. SIMULATED (not a platform restore): the old pairing list is written back by hand into a clean install that has no Keystore key, as a
     restore of files without keys would: the app wipes it at start and the old phone is still refused.
"""
import argparse
import base64
import os
import pathlib
import re
import secrets
import shutil
import ssl
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import backup_control  # noqa: E402
import emulator_lab as el  # noqa: E402
import phonelink  # noqa: E402
from jobclient import ApiError, JobClient  # noqa: E402

LOCAL_TRANSPORT = "com.android.localtransport/.LocalTransport"
CONTROL = backup_control.PACKAGE
PROBE = "files/probe.txt"
SCRIPT = "echo restore-test; exit 0"
# The phone role's own data (the pairing record under no_backup/phonelink, the task record in shared preferences) is planted as stand-in
# files at the real paths: this run installs the app as a host, and the backup refusal is the package's, so the stand-ins show the same
# thing for the daily phone's files (the phone role itself was not run).
PHONE_ROLE_STAND_INS = {"no_backup/phonelink/pairing.json": '{"stand_in":"phone role pairing record"}', "shared_prefs/phone_task.xml": "<map />"}
# Files that exist on a paired host and must not exist on a clean install, whatever the restore did.
ABSENT_AFTER_RESTORE = ("no_backup/pairing/devices.json", "files/jobserver/token", "shared_prefs/phone_client.xml", *PHONE_ROLE_STAND_INS)


class BackupManager:
    """`bmgr` and `dumpsys backup` on one emulator."""

    def __init__(self, lab):
        self.lab = lab

    def enabled(self):
        return "currently enabled" in self.lab.shell("bmgr enabled")

    def transports(self, timeout=60):
        return el.parse_transports(self.lab.shell("bmgr list transports", timeout=timeout))

    def transports_settled(self, timeout=90):
        """(current, [all], settled). settled is True when two reads in a row, 3 s apart, gave the same answer; False when no two
        identical reads came within about `timeout` seconds (the last read is returned). Right after a fresh boot `bmgr list transports`
        can show a partial list (7 November 2026: only LocalTransport, current None; the next fresh boot showed the Google transport as
        current). Each read is bounded by the time left, so the whole wait stays within about `timeout` seconds."""
        deadline, last = time.monotonic() + timeout, None
        while True:
            remaining = max(1, int(deadline - time.monotonic()))
            current, names = self.transports(timeout=remaining)
            if (current, tuple(names)) == last:
                return current, names, True
            last = (current, tuple(names))
            if time.monotonic() >= deadline:
                return current, names, False
            time.sleep(min(3, max(0, deadline - time.monotonic())))

    def dump(self):
        return self.lab.shell("dumpsys backup", timeout=90)

    def backupnow(self, package):
        text = self.lab.shell(f"bmgr backupnow {package}", timeout=180)
        results, overall = el.parse_backupnow(text)
        return results.get(package), overall, text

    def token(self):
        sets = el.parse_sets(self.lab.shell("bmgr list sets"))
        return sets[-1][0] if sets else None

    def restore(self, token, package):
        return self.lab.shell(f"bmgr restore {token} {package}", timeout=180)


def restore_found_state(lab, found):
    """Puts the backup manager back as it was found: the transport first (it can be set only while enabled), then the switch."""
    if found.get("transport"):
        lab.shell(f"bmgr transport {found['transport']}")
    lab.shell(f"bmgr enable {'true' if found.get('enabled') else 'false'}")

def left_as_found_result(found, current, enabled_now):
    """(result, detail-suffix) for the left_as_found row. found: {"enabled", "transport"} as read at the start; current and enabled_now:
    read after the put-back. A transport that was selected at the start must be selected again. With none selected at the start, bmgr
    can select a transport but cannot unselect one, so the only states it can leave are none (None) or LocalTransport: INFO then, when
    the switch matches; any other transport, or a switch that does not match, is a FAIL."""
    enabled_ok = enabled_now == found["enabled"]
    if found["transport"]:
        return ("PASS" if enabled_ok and current == found["transport"] else "FAIL"), ""
    if enabled_ok and current in (None, LOCAL_TRANSPORT):
        return "INFO", "; none was selected when found and bmgr cannot unselect one: not restorable with bmgr (INFO, not PASS)"
    return "FAIL", f"; none was selected when found, and bmgr can only leave none or {LOCAL_TRANSPORT}, not {current}"



def positive_control(lab, backup, apk_path, report):
    """Backup, uninstall, reinstall of an app that allows backup. Returns True if its planted file came back."""
    lab.uninstall(CONTROL)
    ok, code, text = lab.install(apk_path)
    if not ok:
        report.add("control_round_trip", "INCONCLUSIVE", f"the control app did not install: {code}")
        return False
    lab.shell(f"am start -W -n {CONTROL}/.Open")  # out of the stopped state: Android does not back up a stopped package
    nonce = secrets.token_hex(8)
    lab.run_as(f"mkdir -p files && printf %s {nonce} > {PROBE}", package=CONTROL)
    result, overall, _ = backup.backupnow(CONTROL)
    in_set = el.parse_ever_backed_up(backup.dump()).get(CONTROL, 0) > 0
    lab.uninstall(CONTROL)
    ok, code, text = lab.install(apk_path)  # Android restores a package's data at install when the transport has it
    at_install = (lab.private(PROBE, package=CONTROL) or "").strip()
    after_restore = None
    if at_install != nonce:
        token = backup.token()
        if token:
            backup.restore(token, CONTROL)
            after_restore = (lab.private(PROBE, package=CONTROL) or "").strip()
    came_back = nonce in (at_install, after_restore)
    how = "at install" if at_install == nonce else "by bmgr restore" if after_restore == nonce else "never"
    report.add("control_round_trip", "PASS" if result == "Success" and in_set and came_back else "INCONCLUSIVE",
               f"the control app (allowBackup true) was backed up (result {result}, backup finished {overall}, in the backup set {in_set}), uninstalled, installed again: "
               f"its planted file came back {how}")
    return result == "Success" and came_back and in_set


def plant_phone_role_stand_ins(lab):
    """Writes the phone role's stand-in files (private to the app, mode 600); returns the paths."""
    for path, text in PHONE_ROLE_STAND_INS.items():
        code, out = lab.run_as(f"mkdir -p {path.rsplit('/', 1)[0]} && printf %s '{text}' > {path} && chmod 600 {path}")
        if code != 0:
            raise RuntimeError(f"cannot plant {path}: {out.strip()[:200]}")
    return list(PHONE_ROLE_STAND_INS)


def listing(lab):
    """What the app's private storage holds right now (the state roots, hashed on the device); {} on a clean install."""
    return lab.hashes()


REFUSAL_TEXT = "this phone is not paired"  # the listener's own 403 body for a key it does not know (PhoneListener.java)
REFUSAL_LOG = re.compile(r"phone connection door=main phone=unknown result=refused")  # and its own log line for the same connection


def raw_request(phone, pairing, path="/v1/health"):
    """(status, body text) of one request on a TLS connection made as `phone`, reading the reply as it comes. phonelink.request raises
    NotPaired on any 403 before the body is read, so it cannot show WHAT refused; the device closes right after a refusal, so an
    error while reading just ends the read."""
    tls = phone.connect(pairing["addresses"][0], pairing["last_port"], pairing["device_pin"])
    data = b""
    with tls:
        try:
            tls.sendall(f"GET {path} HTTP/1.0\r\nConnection: close\r\n\r\n".encode())
            while True:
                chunk = tls.recv(65536)
                if not chunk:
                    break
                data += chunk
        except (OSError, ssl.SSLError):
            pass
    head, _, body = data.partition(b"\r\n\r\n")
    found = re.match(rb"HTTP/1\.\d (\d{3})", head)
    return (int(found.group(1)) if found else None), body.decode("utf-8", "replace")


def unknown_key_refusal(lab, phone, pairing):
    """(ok, detail): the new install refuses an unknown phone key the way the app does it, not just with some 403: status 403, the body
    `{"error": "this phone is not paired"}`, and the app's own log line `phone=unknown result=refused` for that connection."""
    lab.adb("logcat", "-c", timeout=15)
    try:
        status, body = raw_request(phone, pairing)
    except (phonelink.LinkError, OSError) as error:
        return False, f"no reply to read: {error}"
    lab.sleep(1)
    logged = REFUSAL_LOG.search(lab.adb("logcat", "-d", "-s", "PhoneAgent:I", timeout=20)[1]) is not None
    return status == 403 and REFUSAL_TEXT in body and logged, f"HTTP {status}, body {body.strip()[:80]!r}, the app's log line 'phone=unknown result=refused' seen: {logged}"


def write_back_pairing_list(lab, text):
    """Writes the old pairing list into no_backup/pairing/devices.json of the installed app, as a file-level restore would."""
    encoded = base64.b64encode(text.encode()).decode()
    code, out = lab.run_as(f"mkdir -p no_backup/pairing && echo {encoded} | base64 -d > no_backup/pairing/devices.json")
    if code != 0:
        raise RuntimeError(f"cannot write the old pairing list back: {out.strip()[:200]}")


def run(args, report):
    lab = el.Lab(args.serial, args.job_port)
    lab.require_emulator()
    phonelink.PORTS = (args.listener_port,)  # the client probes only our own forward, never another forwarded device's listener
    backup = BackupManager(lab)
    workdir = pathlib.Path(tempfile.mkdtemp(prefix="restore-test-"))
    phone = phonelink.Phone(workdir / "phone")
    found = None
    changed = {"backup": False, "control": False, "always_on": False}  # what the finally block has to put back
    try:
        # 1. the manifest as built
        ident = el.apk_identity(args.apk)
        flags = el.apk_backup_flags(args.apk)
        off = flags["allowBackup"] == "false" and flags["fullBackupContent"] == "false"
        report.passed("manifest_backup_off", bool(ident) and ident["package"] == el.PACKAGE and off,
                      f"{ident and ident['package']} versionCode {ident and ident['version_code']}: allowBackup={flags['allowBackup']}, fullBackupContent={flags['fullBackupContent']}, "
                      f"dataExtractionRules={flags['dataExtractionRules']}", apk_sha256=el.file_sha256(args.apk), bytes=os.path.getsize(args.apk),
                      payload_stripped=os.path.getsize(args.apk) < 100 << 20)
        if not ident or ident["package"] != el.PACKAGE:
            return
        report.add("emulator", "INFO", f"{args.serial}: Android {lab.shell('getprop ro.build.version.release').strip()} (API {lab.sdk()}), "
                   f"{lab.shell('getprop ro.build.fingerprint').strip()}")
        if lab.installed():
            if not args.uninstall_first:
                report.add("preflight", "INCONCLUSIVE", f"{el.PACKAGE} is already installed on {args.serial}: pass --uninstall-first to remove it and its data")
                return
            report.passed("uninstalled_first", lab.uninstall(), "the emulator's copy and its data were removed")
        lab.wake_quietly()

        # 2. the backup manager
        # a fresh image lists no transports while the manager is disabled: enable it to read the selection; put back in the finally block
        found_enabled = backup.enabled()
        if not found_enabled:
            changed["backup"] = True
            lab.shell("bmgr enable true")
        current, names, settled = backup.transports_settled()
        found = {"enabled": found_enabled, "transport": current, "transports": names, "settled": settled}
        header = [line.strip() for line in backup.dump().splitlines()[:6] if line.strip().startswith(("Backup Manager", "Auto-restore"))]
        report.add("backup_manager_found", "INFO" if settled else "INCONCLUSIVE",
                   f"enabled {found['enabled']}, current transport {current}, available {names}"
                   + ("" if settled else "; the transport list never gave the same answer twice in the settle window, so nothing was changed for it")
                   + f"; {header}")
        if not settled:
            report.add("conclusion", "INCONCLUSIVE", "the backup manager did not settle; the switch is put back, the transport was not touched")
            return
        if LOCAL_TRANSPORT not in names:
            report.add("backup_transport", "UNSUPPORTED", f"this emulator image has no {LOCAL_TRANSPORT}: transports are {names}. Google's transport needs a signed-in Google account "
                       "(none here), so no platform backup can be made or restored; what can be shown is the manifest row and `dumpsys package` flags")
            return
        changed["backup"] = True
        lab.shell("bmgr enable true")
        lab.shell(f"bmgr transport {LOCAL_TRANSPORT}")
        now, _ = backup.transports()
        if not report.passed("backup_transport", backup.enabled() and now == LOCAL_TRANSPORT, f"backup manager enabled, transport {now}"):
            return

        # 3. the positive control
        control_apk = pathlib.Path(args.control_apk) if args.control_apk else backup_control.build(workdir / "backup-control.apk")
        changed["control"] = True
        if not positive_control(lab, backup, control_apk, report):
            report.add("conclusion", "INCONCLUSIVE", "the control app's data did not survive this emulator's backup and restore, so a negative result for the app would say nothing")
            return

        # 4. the app, installed, paired, with data a backup could carry
        ok, code, text = lab.install(args.apk)
        if not report.passed("install_app", ok and lab.package_dump()["version_code"] == ident["version_code"], text if not ok else f"versionCode {ident['version_code']}"):
            return
        info = lab.package_dump()
        report.passed("installed_flags", "ALLOW_BACKUP" not in info["flags"], f"dumpsys package flags {sorted(info['flags'])}")
        try:
            prefs = lab.first_run()
        except el.pct.Check as error:
            report.add("first_run", "FAIL", f"{error}: " + " | ".join(el.pct.texts(el.pct.Device(lab.serial).dump())))
            return
        report.passed("first_run", prefs.get("role") == "device" and prefs.get("step") == 4, f"role {prefs.get('role')}, step {prefs.get('step')}")
        changed["always_on"] = True  # found off: a fresh install, or one removed above
        lab.always_on(True)
        status = lab.listener_status()
        if not report.passed("listener_up", bool(status and status.get("listener_port")), f"port {status and status.get('listener_port')}"):
            return
        lab.pair(phone, "Workstation (restore test)", status["listener_port"], args.listener_port, args.pairing_port)
        old_pairing = phone.pairing()
        health_status, _ = lab.call(phone, old_pairing, "GET", "/v1/health")
        lab.test_mode(True)
        old_job, job, _ = lab.run_test_job(phone, old_pairing, SCRIPT)
        planted = lab.plant_fake_sign_ins()
        stand_ins = plant_phone_role_stand_ins(lab)
        old_token = (lab.private("files/jobserver/token") or "").strip()
        old_devices = lab.private("no_backup/pairing/devices.json") or ""
        old_files = listing(lab)
        old_pin_prefix = status.get("device_pin")
        has = {"pairing list": bool(old_devices.strip()), "job token": bool(old_token), "job record": f"files/jobserver/jobs/{old_job}/idempotency" in old_files,
               "fake sign-ins": lab.fake_sign_in_hashes() == planted, "role preference": "shared_prefs/phone_client.xml" in old_files,
               "phone-role stand-ins": all(path in old_files for path in stand_ins)}
        report.passed("data_a_backup_could_carry", health_status == 200 and all(has.values()),
                      f"paired (GET /v1/health {health_status}); present: {has}; {len(old_files)} state files; job {old_job} final state {job.get('state')}")

        # 5. the platform backup of the app
        result, overall, raw = backup.backupnow(el.PACKAGE)
        dump = backup.dump()
        ever, queue = el.parse_ever_backed_up(dump), el.parse_full_backup_queue(dump)
        report.passed("backup_of_app_refused", result is not None and result != "Success" and el.PACKAGE not in ever and el.PACKAGE not in queue
                      and CONTROL in ever and CONTROL in queue,
                      f"bmgr backupnow {el.PACKAGE}: '{result}' (backup finished: {overall}); in a backup set: {el.PACKAGE in ever}; in the full-backup queue of {len(queue)} packages: {el.PACKAGE in queue}; "
                      f"the control app: in a backup set {CONTROL in ever}, in the queue {CONTROL in queue}", bmgr_output=raw.strip()[-300:])

        # 6. a clean install, then the restore
        token = backup.token()
        phone_device_pin = old_pairing["device_pin"]
        removed = lab.uninstall()
        ok, code, text = lab.install(args.apk)
        after_install = listing(lab)
        present = [path for path in (*ABSENT_AFTER_RESTORE, *el.FAKE_SIGN_INS.values()) if lab.private_exists(path)]
        report.passed("clean_install_holds_nothing", removed and ok and after_install == {} and not present,
                      f"after uninstall and install (Android restores at install when it has data): state files {len(after_install)}; of the pairing list, job token, role preference, "
                      f"phone-role stand-ins and fake sign-ins, present: {present}")
        output = backup.restore(token, el.PACKAGE)
        after_restore = listing(lab)
        present = [path for path in (*ABSENT_AFTER_RESTORE, *el.FAKE_SIGN_INS.values()) if lab.private_exists(path)]
        report.passed("bmgr_restore_brings_nothing", "restoreStarting: 0 packages" in output and "onUpdate" not in output and after_restore == {} and not present,
                      f"bmgr restore {token} {el.PACKAGE}: {' | '.join(output.split())[:200]}; state files afterwards {len(after_restore)}; present: {present}")

        # 7. the app starts again: what the old client and the old token get
        lab._token = lab._client = None
        status_new = lab.listener_status()
        new_token = (lab.private("files/jobserver/token") or "").strip()
        report.passed("nothing_paired_after_restore", bool(status_new) and status_new.get("phones") == [] and status_new.get("device_pin") != old_pin_prefix,
                      f"paired phones {status_new and status_new.get('phones')}; device pin {old_pin_prefix} before, {status_new and status_new.get('device_pin')} now (a new device identity)")
        report.passed("job_token_is_new", bool(new_token) and new_token != old_token, f"a job token exists again and is not the old one: {bool(new_token) and new_token != old_token}")
        lab.forward_port(args.listener_port, status_new["listener_port"])
        lab.forward_port(args.job_port, 8766)
        try:
            phonelink.request(phone, old_pairing, "GET", "/v1/health")
            report.add("old_pairing_refused", "FAIL", "the old pairing reached the new install")
        except phonelink.NotPaired:
            report.add("old_pairing_refused", "FAIL", "403 where the old phone should have refused the device first (the pin is not the old one)")
        except phonelink.LinkError as error:
            report.passed("old_pairing_refused", "not the paired device" in str(error), f"the old phone's request: {error}")
        offer, pairing_port = lab.open_offer()
        as_if_pinned = dict(old_pairing, device_pin=offer["pin"])
        refused_ok, refused_detail = unknown_key_refusal(lab, phone, as_if_pinned)
        report.passed("old_phone_key_refused", refused_ok, f"the old phone key, pinned to the new device on purpose to reach this check: {refused_detail}")
        try:
            JobClient(f"http://127.0.0.1:{args.job_port}", token=old_token).call("GET", "/v1/health", timeout=15)
            report.add("old_job_token_refused", "FAIL", "the old job token was accepted by the new install")
        except ApiError as error:
            report.passed("old_job_token_refused", error.status == 401, f"the old job token: HTTP {error.status}")
        except OSError as error:
            report.add("old_job_token_refused", "FAIL", f"the job server did not answer: {error}")
        try:
            JobClient(f"http://127.0.0.1:{args.job_port}", token=new_token).call("GET", "/v1/health", timeout=15)
            report.add("new_job_token_works", "PASS", "the new install's own token is accepted (the 401 above is the token, not a dead server)")
        except (ApiError, OSError) as error:
            report.add("new_job_token_works", "FAIL", str(error))
        lab.pair(phone, "Workstation (restore test)", status_new["listener_port"], args.listener_port, args.pairing_port, opened=(offer, pairing_port))
        fresh = phone.pairing()
        fresh_status, _ = lab.call(phone, fresh, "GET", "/v1/health")
        old_status, _ = lab.call(phone, fresh, "GET", f"/v1/jobs/{old_job}")
        report.passed("fresh_pairing_works", fresh_status == 200 and fresh["device_pin"] != phone_device_pin and old_status == 404,
                      f"a fresh pairing (a new offer) works: GET /v1/health {fresh_status}; the old job {old_job}: HTTP {old_status} (unknown), directory present {lab.private_exists(f'files/jobserver/jobs/{old_job}')}")

        # 8. simulated: the old pairing list written back into a clean install, no Keystore key
        lab.always_on(False)
        changed["always_on"] = False
        lab.uninstall()
        ok, code, text = lab.install(args.apk)
        lab.shell(f"am force-stop {el.PACKAGE}")
        write_back_pairing_list(lab, old_devices)
        wrote = lab.private_exists("no_backup/pairing/devices.json")
        lab._token = lab._client = None
        status_files = lab.listener_status()
        lab.forward_port(args.listener_port, (status_files or {}).get("listener_port", 8771))
        offer2, _ = lab.open_offer()
        refused, refused_detail = unknown_key_refusal(lab, phone, dict(old_pairing, device_pin=offer2["pin"], last_port=args.listener_port))
        report.passed("simulated_file_level_restore_is_wiped", ok and wrote and bool(status_files) and status_files.get("phones") == [] and refused,
                      f"SIMULATED, not a platform restore: the old pairing list ({len(old_devices)} bytes) was written back before the first start of a clean install; at start the app listed paired phones "
                      f"{status_files and status_files.get('phones')} and the old phone key was refused: {refused_detail}", simulated=True)
    finally:
        if changed["always_on"]:
            try:
                lab.always_on(False)
            except Exception:  # noqa: BLE001
                pass
        try:
            pairing = phone.pairing()
            if pairing:
                lab.call(phone, pairing, "POST", "/gw/v1/unpair", {})
        except Exception:  # noqa: BLE001: cleanup must not hide the result
            pass
        if changed["control"]:
            lab.uninstall(CONTROL)
        if changed["backup"]:
            detail = "the control app removed; the app under test is left installed"
            if found is None:  # enabled to read the selection, and the read never completed: only the switch can be put back
                lab.shell("bmgr enable false")
                report.add("left_as_found", "INCONCLUSIVE", "the backup manager was enabled to read it and the read never completed; it is put back disabled; " + detail)
            elif not found["settled"]:
                lab.shell(f"bmgr enable {'true' if found['enabled'] else 'false'}")
                report.add("left_as_found", "INCONCLUSIVE", "the transport did not settle, so only the switch was put back; " + detail)
            else:
                restore_found_state(lab, found)
                current, _ = backup.transports()
                result, suffix = left_as_found_result(found, current, backup.enabled())
                report.add("left_as_found", result,
                           f"backup manager enabled {backup.enabled()} (found {found['enabled']}), transport {current} (found {found['transport']}); " + detail + suffix)
        lab.drop_forwards()
        shutil.rmtree(workdir, ignore_errors=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--serial", required=True, help="the emulator, e.g. emulator-5590 (a serial that is not an emulator is refused)")
    parser.add_argument("--apk", required=True, help="the host app APK to test (a payload-stripped copy from client_repack.py will do)")
    parser.add_argument("--control-apk", help="the backup control APK (default: built from lab/android-auth-lab/backup_control/ with the SDK)")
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
