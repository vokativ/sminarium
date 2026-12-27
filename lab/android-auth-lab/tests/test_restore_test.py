"""restore_test.py and backup_control.py without a device: the backup manager wrapper, the positive control's verdicts (a control that does
not come back makes the whole run INCONCLUSIVE, never a pass), the stop with UNSUPPORTED when the image has no local transport, the
emulator-only guard, the backup manager put back as found, and drift guards that keep the test honest about the product (the lab manifest
keeps backup off and the control's manifest keeps it on; the files the test expects to be absent are the ones the app really writes).
adb and the SDK are never started.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import base64
import json
import pathlib
import re
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(LAB))
import backup_control  # noqa: E402
import emulator_lab as el  # noqa: E402
import restore_test as rt  # noqa: E402

TRANSPORTS = ("    com.android.localtransport/.LocalTransport\n  * com.google.android.gms/.backup.BackupTransportService\n")
BACKUPNOW_CONTROL = "Package com.vokativ.phoneagent.backupcontrol with result: Success\nBackup finished with result: Success\n"
DUMPSYS_WITH_CONTROL = "Ever backed up: 1\n    com.vokativ.phoneagent.backupcontrol (Size: 3072 bytes)\nFull backup queue:1\n    1 : com.vokativ.phoneagent.backupcontrol\n"


class FakeTls:
    """What phone.connect returns: sends are kept, receives come from a script (bytes, or an exception to raise)."""

    def __init__(self, replies):
        self.replies, self.sent = list(replies), b""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def sendall(self, data):
        self.sent += data

    def recv(self, size):
        reply = self.replies.pop(0) if self.replies else b""
        if isinstance(reply, Exception):
            raise reply
        return reply


REFUSED = b'HTTP/1.0 403 Forbidden\r\nContent-Type: application/json\r\n\r\n{"error": "this phone is not paired"}'
PAIRING = {"addresses": ["127.0.0.1"], "last_port": 28771, "device_pin": "p" * 43}


class RefusalTest(unittest.TestCase):
    """The old phone key must be refused the way the app refuses an unknown key: its 403 body AND its own log line, not just any 403."""

    def phone(self, *replies):
        phone = mock.Mock()
        phone.connect.return_value = FakeTls(replies)
        return phone

    def lab(self, log):
        lab = mock.Mock()
        lab.adb.side_effect = lambda *args, timeout=60: (0, log) if args[:2] == ("logcat", "-d") else (0, "")
        lab.sleep = lambda seconds: None
        return lab

    LOG = "11-05 19:30:01 1 2 I PhoneAgent: phone connection door=main phone=unknown result=refused from=127.0.0.1 on=127.0.0.1:8771 kind=loopback\n"

    def test_raw_request_reads_the_status_and_the_text_of_the_refusal(self):
        phone = self.phone(REFUSED[:20], REFUSED[20:])
        self.assertEqual(rt.raw_request(phone, PAIRING), (403, '{"error": "this phone is not paired"}'))
        phone.connect.assert_called_once_with("127.0.0.1", 28771, "p" * 43)
        self.assertTrue(phone.connect.return_value.sent.startswith(b"GET /v1/health HTTP/1.0"))

    def test_a_reset_after_the_reply_still_shows_what_arrived(self):
        self.assertEqual(rt.raw_request(self.phone(REFUSED, ConnectionResetError("reset")), PAIRING)[0], 403)
        self.assertEqual(rt.raw_request(self.phone(ConnectionResetError("reset")), PAIRING), (None, ""))

    def test_the_apps_own_403_text_and_log_line_are_a_pass(self):
        ok, detail = rt.unknown_key_refusal(self.lab(self.LOG), self.phone(REFUSED), PAIRING)
        self.assertTrue(ok, detail)

    def test_a_bare_403_without_the_apps_text_is_not_a_pass(self):
        bare = b"HTTP/1.0 403 Forbidden\r\n\r\n"
        self.assertFalse(rt.unknown_key_refusal(self.lab(self.LOG), self.phone(bare), PAIRING)[0])
        other = b'HTTP/1.0 403 Forbidden\r\n\r\n{"error": "forbidden by a proxy"}'
        self.assertFalse(rt.unknown_key_refusal(self.lab(self.LOG), self.phone(other), PAIRING)[0])

    def test_a_403_with_no_refused_log_line_for_an_unknown_phone_is_not_a_pass(self):
        paired_log = "I PhoneAgent: phone connection door=main phone=0363a1c597925ade result=refused from=127.0.0.1\n"
        self.assertFalse(rt.unknown_key_refusal(self.lab(paired_log), self.phone(REFUSED), PAIRING)[0])
        self.assertFalse(rt.unknown_key_refusal(self.lab(""), self.phone(REFUSED), PAIRING)[0])

    def test_a_served_request_or_no_connection_is_not_a_pass(self):
        served = b'HTTP/1.0 200 OK\r\n\r\n{"ok": true}'
        self.assertFalse(rt.unknown_key_refusal(self.lab(self.LOG), self.phone(served), PAIRING)[0])
        phone = mock.Mock()
        phone.connect.side_effect = rt.phonelink.LinkError("is not the paired device")
        self.assertFalse(rt.unknown_key_refusal(self.lab(self.LOG), phone, PAIRING)[0])

    def test_both_places_use_it_and_none_accepts_a_bare_notpaired(self):
        source = pathlib.Path(rt.__file__).read_text()
        self.assertEqual(source.count(" = unknown_key_refusal(lab, phone"), 2)  # the old phone key, and the simulated file-level restore
        body = source.split("def run(")[1]
        self.assertEqual(body.count("except phonelink.NotPaired"), 1)  # only old_pairing_refused, where a 403 means the OLD PIN WAS ACCEPTED: a FAIL
        self.assertIn('report.add("old_pairing_refused", "FAIL", "403 where the old phone should have refused', body)
        listener = (LAB / "src" / "PhoneListener.java").read_text()
        self.assertIn('reply(out, 403, error("this phone is not paired"))', listener)
        # The main door is still written "door=main" (the short code's own port, PR #162, is "door=code"); restore_test reads the main door's line.
        self.assertIn('"phone connection door=" + (door == QR ? "pairing" : door == CODE ? "code" : "main") + " phone=" + phone + " result=" + result', listener)
        self.assertIn('logConnection(client, MAIN, pin, "refused")', listener)


class PhoneRoleTest(unittest.TestCase):
    def test_the_stand_ins_are_planted_at_the_real_paths_inside_the_app_and_a_failure_is_loud(self):
        lab = mock.Mock()
        lab.run_as.return_value = (0, "")
        self.assertEqual(rt.plant_phone_role_stand_ins(lab), ["no_backup/phonelink/pairing.json", "shared_prefs/phone_task.xml"])
        commands = [call.args[0] for call in lab.run_as.call_args_list]
        self.assertIn("mkdir -p no_backup/phonelink", commands[0])
        self.assertIn("> no_backup/phonelink/pairing.json", commands[0])
        self.assertIn("> shared_prefs/phone_task.xml", commands[1])
        lab.run_as.return_value = (1, "denied")
        self.assertRaises(RuntimeError, rt.plant_phone_role_stand_ins, lab)


class FakeLab:
    """What positive_control and BackupManager use of Lab, scripted. `restores` says where the control's file comes back."""

    def __init__(self, restores="install", installs=True):
        self.restores, self.installs = restores, installs
        self.files, self.calls = {}, []
        self.serial = "emulator-5590"

    def uninstall(self, package=el.PACKAGE):
        self.calls.append(("uninstall", package))
        self.files.pop(package, None)
        return True

    def install(self, apk, replace=False, timeout=900):
        self.calls.append(("install", str(apk)))
        if self.installs and self.restores == "install" and "planted" in self.files:
            self.files[rt.CONTROL] = self.files["planted"]
        return self.installs, None if self.installs else "INSTALL_FAILED_X", ""

    def shell(self, command, timeout=60):
        self.calls.append(("shell", command))
        if command.startswith("bmgr backupnow"):
            return BACKUPNOW_CONTROL
        if command.startswith("bmgr list sets"):
            return "  1 : Local disk image\n"
        if command.startswith("bmgr restore") and self.restores == "bmgr" and "planted" in self.files:
            self.files[rt.CONTROL] = self.files["planted"]
        if command == "dumpsys backup":
            return DUMPSYS_WITH_CONTROL
        return ""

    def run_as(self, command, timeout=60, package=el.PACKAGE):
        match = re.search(r"printf %s ([0-9a-f]+) >", command)
        if match:
            self.files["planted"] = match.group(1)
        return 0, ""

    def private(self, path, package=el.PACKAGE):
        return self.files.get(package)


class ControlTest(unittest.TestCase):
    def verdict(self, lab):
        with tempfile.TemporaryDirectory() as tmp:
            report = el.Report(pathlib.Path(tmp) / "out.jsonl")
            ok = rt.positive_control(lab, rt.BackupManager(lab), "control.apk", report)
        return ok, [row["result"] for row in report.rows], report.rows

    def test_data_that_comes_back_at_install_is_a_pass(self):
        ok, results, rows = self.verdict(FakeLab("install"))
        self.assertEqual((ok, results), (True, ["PASS"]))
        self.assertIn("came back at install", rows[0]["detail"])

    def test_data_that_comes_back_by_bmgr_restore_is_a_pass_and_says_how(self):
        ok, results, rows = self.verdict(FakeLab("bmgr"))
        self.assertEqual((ok, results), (True, ["PASS"]))
        self.assertIn("by bmgr restore", rows[0]["detail"])

    def test_data_that_never_comes_back_makes_the_run_inconclusive_not_failed(self):
        ok, results, rows = self.verdict(FakeLab("never"))
        self.assertEqual((ok, results), (False, ["INCONCLUSIVE"]))
        self.assertIn("never", rows[0]["detail"])

    def test_a_control_app_that_will_not_install_is_inconclusive(self):
        ok, results, rows = self.verdict(FakeLab(installs=False))
        self.assertEqual((ok, results), (False, ["INCONCLUSIVE"]))

    def test_the_control_app_is_opened_so_it_is_not_in_the_stopped_state(self):
        lab = FakeLab()
        self.verdict(lab)
        commands = [call[1] for call in lab.calls if call[0] == "shell"]
        self.assertTrue(any(c.startswith(f"am start -W -n {backup_control.PACKAGE}/.Open") for c in commands))
        self.assertLess(next(i for i, c in enumerate(commands) if c.startswith("am start")), next(i for i, c in enumerate(commands) if c.startswith("bmgr backupnow")))


class BackupManagerTest(unittest.TestCase):
    def test_enabled_transports_and_the_last_set(self):
        lab = mock.Mock()
        lab.shell.side_effect = lambda command, timeout=60: {"bmgr enabled": "Backup Manager currently enabled\n", "bmgr list transports": TRANSPORTS,
                                                              "bmgr list sets": "  1 : Local disk image\n  2 : Local disk image\n"}[command]
        manager = rt.BackupManager(lab)
        self.assertTrue(manager.enabled())
        self.assertEqual(manager.transports()[0], "com.google.android.gms/.backup.BackupTransportService")
        self.assertEqual(manager.token(), "2")
        lab.shell.side_effect = lambda command, timeout=60: "Backup Manager currently disabled\n" if command == "bmgr enabled" else ""
        self.assertFalse(manager.enabled())
        self.assertIsNone(manager.token())

    def test_the_backup_manager_is_put_back_as_found(self):
        lab = mock.Mock()
        rt.restore_found_state(lab, {"enabled": False, "transport": "com.google.android.gms/.backup.BackupTransportService"})
        self.assertEqual([c.args[0] for c in lab.shell.call_args_list], ["bmgr transport com.google.android.gms/.backup.BackupTransportService", "bmgr enable false"])
        lab = mock.Mock()
        rt.restore_found_state(lab, {"enabled": True, "transport": rt.LOCAL_TRANSPORT})
        self.assertEqual([c.args[0] for c in lab.shell.call_args_list], [f"bmgr transport {rt.LOCAL_TRANSPORT}", "bmgr enable true"])
        lab = mock.Mock()
        rt.restore_found_state(lab, {"enabled": False, "transport": None})
        self.assertEqual([c.args[0] for c in lab.shell.call_args_list], ["bmgr enable false"])

    def test_the_old_pairing_list_is_written_back_through_base64_not_the_shell_quoting(self):
        lab = mock.Mock()
        lab.run_as.return_value = (0, "")
        text = '{"phones":[{"name":"it\'s \\"quoted\\""}]}'
        rt.write_back_pairing_list(lab, text)
        command = lab.run_as.call_args[0][0]
        self.assertIn("no_backup/pairing/devices.json", command)
        self.assertEqual(base64.b64decode(re.search(r"echo (\S+) \| base64 -d", command).group(1)).decode(), text)
        lab.run_as.return_value = (1, "denied")
        self.assertRaises(RuntimeError, rt.write_back_pairing_list, lab, "{}")


class RunGuardsTest(unittest.TestCase):
    def args(self, **extra):
        values = dict(serial="emulator-5590", apk="app.apk", control_apk=None, output="x", uninstall_first=False, job_port=1, listener_port=2, pairing_port=3)
        values.update(extra)
        return mock.Mock(**values)

    def test_a_device_that_is_not_an_emulator_is_refused_before_adb_or_the_apk_is_touched(self):
        with mock.patch.object(el.subprocess, "run", side_effect=AssertionError("adb or aapt2 was started")), \
                mock.patch.object(el, "apk_identity", side_effect=AssertionError("the APK was read")):
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(SystemExit) as stop:
                    rt.main(["--serial", "TABLETSERIAL01", "--apk", "a.apk", "--output", str(pathlib.Path(tmp) / "o.jsonl")])
        self.assertIn("not an emulator", str(stop.exception))

    def rows_of(self, lab, flags=None):
        with tempfile.TemporaryDirectory() as tmp:
            report = el.Report(pathlib.Path(tmp) / "out.jsonl")
            with mock.patch.object(el, "Lab", return_value=lab), \
                    mock.patch.object(el, "apk_identity", return_value={"package": el.PACKAGE, "version_code": 1, "version_name": "1", "signer": "ab" * 32}), \
                    mock.patch.object(el, "apk_backup_flags", return_value=flags or {"allowBackup": "false", "fullBackupContent": "false", "dataExtractionRules": None}), \
                    mock.patch.object(el, "file_sha256", return_value="00"), mock.patch.object(rt.os.path, "getsize", return_value=10):
                rt.run(self.args(uninstall_first=True), report)
        return report.rows

    def lab(self, transports):
        lab = mock.Mock()
        lab.installed.return_value = False
        lab.sdk.return_value = 37
        lab.shell.side_effect = lambda command, timeout=60: {"bmgr enabled": "Backup Manager currently disabled\n", "bmgr list transports": transports,
                                                              "dumpsys backup": "Backup Manager is disabled / setup complete / not pending init\nAuto-restore is enabled\n"}.get(command, "x")
        return lab

    def test_no_local_transport_stops_with_unsupported_and_names_what_is_missing(self):
        lab = self.lab("  * com.google.android.gms/.backup.BackupTransportService\n")
        rows = self.rows_of(lab)
        unsupported = [row for row in rows if row["check"] == "backup_transport"]
        self.assertEqual([(row["check"], row["result"]) for row in unsupported], [("backup_transport", "UNSUPPORTED")])
        self.assertEqual([row["result"] for row in rows if row["check"] == "left_as_found"], ["PASS"])  # enabled to read the selection, then put back disabled
        self.assertIn("com.android.localtransport/.LocalTransport", unsupported[0]["detail"])
        self.assertIn("Google account", unsupported[0]["detail"])
        lab.install.assert_not_called()  # nothing was installed or removed: the test stopped before touching the app
        self.assertEqual([c.args[0] for c in lab.shell.call_args_list if str(c.args[0]).startswith(("bmgr enable ", "bmgr transport "))],
                         ["bmgr enable true", "bmgr transport com.google.android.gms/.backup.BackupTransportService", "bmgr enable false"])  # enabled to read, then put back as found

    def test_a_manifest_that_allows_backup_fails_the_first_row_and_the_test_stops_there_or_goes_on_to_show_it(self):
        lab = self.lab(TRANSPORTS)
        rows = self.rows_of(lab, flags={"allowBackup": "true", "fullBackupContent": None, "dataExtractionRules": None})
        self.assertEqual((rows[0]["check"], rows[0]["result"]), ("manifest_backup_off", "FAIL"))

    def test_an_installed_copy_is_not_removed_without_the_flag(self):
        lab = self.lab(TRANSPORTS)
        lab.installed.return_value = True
        with tempfile.TemporaryDirectory() as tmp:
            report = el.Report(pathlib.Path(tmp) / "out.jsonl")
            with mock.patch.object(el, "Lab", return_value=lab), mock.patch.object(el, "apk_identity", return_value={"package": el.PACKAGE, "version_code": 1, "version_name": "1", "signer": "x"}), \
                    mock.patch.object(el, "apk_backup_flags", return_value={"allowBackup": "false", "fullBackupContent": "false", "dataExtractionRules": None}), \
                    mock.patch.object(el, "file_sha256", return_value="00"), mock.patch.object(rt.os.path, "getsize", return_value=10):
                rt.run(self.args(), report)
        self.assertEqual([row["result"] for row in report.rows if row["check"] == "preflight"], ["INCONCLUSIVE"])
        lab.uninstall.assert_not_called()


class DriftTest(unittest.TestCase):
    def test_the_lab_manifest_keeps_backup_off(self):
        manifest = (LAB / "AndroidManifest.xml").read_text()
        self.assertIn('android:allowBackup="false"', manifest)
        self.assertIn('android:fullBackupContent="false"', manifest)
        self.assertNotIn("dataExtractionRules", manifest)  # a rules file would be a second place that decides what is backed up
        self.assertNotIn('android:allowBackup="true"', manifest)

    def test_the_control_app_allows_backup_and_is_debuggable_so_the_test_can_plant_and_read_its_file(self):
        manifest = (LAB / "backup_control" / "AndroidManifest.xml").read_text()
        self.assertIn('android:allowBackup="true"', manifest)
        self.assertIn('android:debuggable="true"', manifest)
        self.assertIn(f'package="{backup_control.PACKAGE}"', manifest)
        self.assertNotEqual(backup_control.PACKAGE, el.PACKAGE)
        self.assertIn(".Open", manifest)
        self.assertIn("class Open extends Activity", (LAB / "backup_control" / "Open.java").read_text())

    def test_the_files_expected_to_be_absent_are_the_ones_the_app_writes(self):
        gateway = (LAB / "src" / "PhoneGateway.java").read_text()
        sessions = (LAB / "src" / "JobSessions.java").read_text()
        role = (LAB / "src" / "Role.java").read_text()
        self.assertIn('new File(app.getNoBackupFilesDir(), "pairing")', gateway)
        self.assertIn('"devices.json"', gateway)
        self.assertIn('new File(app.getFilesDir(), "jobserver")', sessions)
        self.assertIn('new File(root, "token")', sessions)
        self.assertIn('PREFS = "phone_client"', role)
        self.assertEqual(rt.ABSENT_AFTER_RESTORE, ("no_backup/pairing/devices.json", "files/jobserver/token", "shared_prefs/phone_client.xml",
                                                    "no_backup/phonelink/pairing.json", "shared_prefs/phone_task.xml"))
        link, phone_link, task = [(LAB / "src" / name).read_text() for name in ("Link.java", "PhoneLink.java", "TaskActivity.java")]
        self.assertIn('new File(context.getApplicationContext().getNoBackupFilesDir(), "phonelink")', link)  # the phone role's pairing directory
        self.assertIn('new File(directory, "pairing.json")', phone_link)
        self.assertIn('PREFS = "phone_task"', task)

    def test_a_listener_key_missing_with_a_pairing_list_present_wipes_the_list_at_start(self):
        gateway = (LAB / "src" / "PhoneGateway.java").read_text()
        self.assertRegex(gateway, r"!keyExisted && new File\(pairingDir, \"devices\.json\"\)\.exists\(\)")
        self.assertIn("stale.delete()", gateway)

    def test_the_control_builder_uses_the_sdk_pieces_build_py_uses(self):
        build = (LAB / "build.py").read_text()
        self.assertIn(f'tool_dir = sdk / "build-tools/{backup_control.BUILD_TOOLS}"', build)
        self.assertIn(f'platforms/{backup_control.PLATFORM}/android.jar', build)

class LeftAsFoundTest(unittest.TestCase):
    GMS = "com.google.android.gms/.backup.BackupTransportService"

    def test_a_transport_selected_at_the_start_must_be_selected_again(self):
        found = {"enabled": False, "transport": self.GMS}
        self.assertEqual(rt.left_as_found_result(found, self.GMS, False)[0], "PASS")
        self.assertEqual(rt.left_as_found_result(found, rt.LOCAL_TRANSPORT, False)[0], "FAIL")  # the skip-the-put-back mutant
        self.assertEqual(rt.left_as_found_result(found, None, False)[0], "FAIL")
        self.assertEqual(rt.left_as_found_result(found, self.GMS, True)[0], "FAIL")  # the switch does not match

    def test_none_at_the_start_is_info_only_when_the_switch_matches_and_the_transport_is_one_bmgr_can_leave(self):
        found = {"enabled": False, "transport": None}
        self.assertEqual(rt.left_as_found_result(found, None, False)[0], "INFO")
        self.assertEqual(rt.left_as_found_result(found, rt.LOCAL_TRANSPORT, False)[0], "INFO")
        self.assertEqual(rt.left_as_found_result(found, self.GMS, False)[0], "FAIL")  # a dirty selection, not the none case
        self.assertEqual(rt.left_as_found_result(found, None, True)[0], "FAIL")  # the switch does not match


class FakeBackupManager:
    """A stateful emulator's backup manager: the switch and the selected transport, as bmgr reports them."""

    def __init__(self, enabled=False, transport=LeftAsFoundTest.GMS):
        self.state = {"enabled": enabled, "transport": transport}

    def shell(self, command, timeout=60):
        state = self.state
        if command == "bmgr enabled":
            return "Backup Manager currently enabled\n" if state["enabled"] else "Backup Manager currently disabled\n"
        if command in ("bmgr enable true", "bmgr enable false"):
            state["enabled"] = command.endswith("true")
            return ""
        if command.startswith("bmgr transport ") and state["enabled"]:
            state["transport"] = command.split(" ", 2)[2]
            return ""
        if command == "bmgr list transports":
            return "".join(("  * " if name == state["transport"] else "    ") + name + "\n" for name in (rt.LOCAL_TRANSPORT, LeftAsFoundTest.GMS))
        if command == "dumpsys backup":
            return "Backup Manager is disabled / setup complete / not pending init\nAuto-restore is enabled\n"
        return "x"


class LeftAsFoundRunTest(unittest.TestCase):
    """run() with a stateful emulator: the test selects LocalTransport, then stops at the control app, and the finally block must put back what it found."""

    def run_with(self, fake, restore=None):
        lab = mock.Mock()
        lab.installed.return_value = False
        lab.sdk.return_value = 37
        lab.shell.side_effect = fake.shell
        args = types.SimpleNamespace(serial="emulator-5590", apk="app.apk", control_apk="control.apk", output="x", uninstall_first=True,
                                     job_port=1, listener_port=2, pairing_port=3)
        with tempfile.TemporaryDirectory() as tmp:
            report = el.Report(pathlib.Path(tmp) / "out.jsonl")
            patches = [mock.patch.object(el, "Lab", return_value=lab),
                       mock.patch.object(el, "apk_identity", return_value={"package": el.PACKAGE, "version_code": 1, "version_name": "1", "signer": "x"}),
                       mock.patch.object(el, "apk_backup_flags", return_value={"allowBackup": "false", "fullBackupContent": "false", "dataExtractionRules": None}),
                       mock.patch.object(el, "file_sha256", return_value="00"), mock.patch.object(rt.os.path, "getsize", return_value=10),
                       mock.patch.object(rt, "positive_control", return_value=False)]  # stop at the control app: the app is never installed
            if restore is not None:
                patches.append(mock.patch.object(rt, "restore_found_state", restore))
            for patch in patches:
                patch.start()
            try:
                rt.run(args, report)
            finally:
                for patch in patches:
                    patch.stop()
        return {row["check"]: row["result"] for row in report.rows}

    def test_the_put_back_restores_the_transport_and_the_row_passes(self):
        fake = FakeBackupManager()
        results = self.run_with(fake)
        self.assertEqual(results["left_as_found"], "PASS")
        self.assertEqual(fake.state, {"enabled": False, "transport": LeftAsFoundTest.GMS})

    def test_a_run_that_skips_the_put_back_fails_the_row(self):
        fake = FakeBackupManager()
        results = self.run_with(fake, restore=lambda lab, found: None)  # the mutant: no put-back at all
        self.assertEqual(results["left_as_found"], "FAIL")
        self.assertEqual(fake.state["transport"], rt.LOCAL_TRANSPORT)  # the state the check exists to catch


class SettleTest(unittest.TestCase):
    class Clock:
        def __init__(self):
            self.now = 0.0

        def monotonic(self):
            return self.now

        def sleep(self, seconds):
            self.now += seconds

    def test_two_identical_reads_settle_even_with_no_current_transport(self):
        lab = mock.Mock()
        lab.shell.return_value = "    com.android.localtransport/.LocalTransport\n"
        with mock.patch.object(rt, "time", self.Clock()):
            self.assertEqual(rt.BackupManager(lab).transports_settled(), (None, [rt.LOCAL_TRANSPORT], True))

    def test_no_two_identical_reads_within_the_window_does_not_settle_and_stays_within_it(self):
        lab = mock.Mock()
        texts = iter(["    a/a\n", "    b/b\n"] * 100)
        lab.shell.side_effect = lambda command, timeout=60: next(texts)
        clock = self.Clock()
        with mock.patch.object(rt, "time", clock):
            current, names, settled = rt.BackupManager(lab).transports_settled(timeout=90)
        self.assertFalse(settled)
        self.assertLessEqual(clock.now, 90)  # the bound holds: no sleep past the deadline
        self.assertLessEqual(max(c.kwargs["timeout"] for c in lab.shell.call_args_list), 90)  # each call is bounded by the time left


if __name__ == "__main__":
    unittest.main()
