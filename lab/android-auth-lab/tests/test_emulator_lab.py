"""emulator_lab.py (the parts update_test.py and restore_test.py share) without a device: the parsers on text captured from the
emulator image of 5 November 2026 (Android 17, API 37), the state comparison, run_as's exit status, the emulator-only guard, the
results report, and drift guards that tie the planted fake sign-in paths and the state roots to the Java sources (as text).
adb is never started.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import json
import pathlib
import re
import sys
import tempfile
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(LAB))
import emulator_lab as el  # noqa: E402

BADGING = ("package: name='com.vokativ.phoneagent.authlab' versionCode='2' versionName='1.0' platformBuildVersionName='17' "
           "platformBuildVersionCode='37' compileSdkVersion='37' compileSdkVersionCodename='17'\nminSdkVersion:'30'\n")
SIGNER = ("Signer #1 certificate DN: CN=Android Auth Lab\n"
          "Signer #1 certificate SHA-256 digest: db73dbb3608240e8c0e3727be8d4e1d960150c1bcd30e26ea757905a6c786964\n"
          "Signer #1 certificate SHA-1 digest: 27c413b9ca5d2168e82dff136683114da15eab83\n")
DOWNGRADE = ("Performing Streamed Install\nadb: failed to install v1.apk: Failure [INSTALL_FAILED_VERSION_DOWNGRADE: "
             "Downgrade detected: Update version code 1 is older than current 2]\n")
STORAGE = "adb: failed to install x.apk: Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE: Failed to override installation location]"
PACKAGE_DUMP = """Packages:
  Package [com.vokativ.phoneagent.authlab] (6d6cfc5):
    userId=10232
    versionCode=2 minSdk=30 targetSdk=36
    versionName=1.0
    flags=[ DEBUGGABLE HAS_CODE ALLOW_CLEAR_USER_DATA ]
    privateFlags=[ PRIVATE_FLAG_ACTIVITIES_RESIZE_MODE_RESIZEABLE ]
    firstInstallTime=2026-11-05 19:13:28
    lastUpdateTime=2026-11-05 19:14:15
"""
XMLTREE = """      E: application (line=22)
        A: http://schemas.android.com/apk/res/android:debuggable(0x0101000f)=true
        A: http://schemas.android.com/apk/res/android:allowBackup(0x01010280)=false
        A: http://schemas.android.com/apk/res/android:extractNativeLibs(0x010104ea)=true
        A: http://schemas.android.com/apk/res/android:fullBackupContent(0x010104eb)=false
"""
BACKUPNOW = ("Running incremental backup for 1 requested packages.\n"
             "Package com.vokativ.phoneagent.authlab with result: Backup is not allowed\nBackup finished with result: Success\n")
BACKUPNOW_OK = ("Running incremental backup for 1 requested packages.\nPackage @pm@ with result: Success\n"
                "Package com.vokativ.phoneagent.backupcontrol with progress: 512/1024\n"
                "Package com.vokativ.phoneagent.backupcontrol with result: Success\nBackup finished with result: Success\n")
DUMPSYS_BACKUP = """Ancestral packages: none
Ever backed up: 1
    com.vokativ.phoneagent.backupcontrol (Size: 3072 bytes)
Pending key/value backup: 2
    BackupRequest{pkg=com.android.settings}
    BackupRequest{pkg=@pm@}
Full backup queue:3
    0 : com.android.providers.telephony
    1793877075538 : com.vokativ.phoneagent.backupcontrol
    0 : com.google.android.contacts
Transport clients created: 8
"""
TRANSPORTS = """    com.android.localtransport/.LocalTransport
    com.google.android.gms/.backup.migrate.service.D2dTransport
  * com.google.android.gms/.backup.BackupTransportService
    com.google.android.apps.restore/.transport.BackupTransportService
"""


class ParserTest(unittest.TestCase):
    def test_badging_and_signer(self):
        self.assertEqual(el.parse_badging(BADGING), {"package": "com.vokativ.phoneagent.authlab", "version_code": 2, "version_name": "1.0"})
        self.assertIsNone(el.parse_badging("not an apk"))
        self.assertEqual(el.parse_signer(SIGNER), "db73dbb3608240e8c0e3727be8d4e1d960150c1bcd30e26ea757905a6c786964")
        self.assertIsNone(el.parse_signer("DOES NOT VERIFY"))

    def test_install_failure(self):
        self.assertEqual(el.parse_install_failure(DOWNGRADE), ("INSTALL_FAILED_VERSION_DOWNGRADE", "Downgrade detected: Update version code 1 is older than current 2"))
        self.assertEqual(el.parse_install_failure(STORAGE)[0], "INSTALL_FAILED_INSUFFICIENT_STORAGE")
        self.assertIsNone(el.parse_install_failure("Performing Streamed Install\nSuccess\n"))
        self.assertEqual(el.parse_install_failure("Performing Streamed Install\n")[0], "UNKNOWN")  # no Success and no Failure line is not a success

    def test_package_dump(self):
        info = el.parse_package_dump(PACKAGE_DUMP)
        self.assertEqual((info["version_code"], info["version_name"], info["first_install"], info["last_update"]), (2, "1.0", "2026-11-05 19:13:28", "2026-11-05 19:14:15"))
        self.assertEqual(info["flags"], {"DEBUGGABLE", "HAS_CODE", "ALLOW_CLEAR_USER_DATA"})
        self.assertNotIn("ALLOW_BACKUP", info["flags"])
        self.assertEqual(el.parse_package_dump("")["flags"], set())

    def test_manifest_backup_attributes(self):
        self.assertEqual(el.parse_manifest_backup(XMLTREE), {"allowBackup": "false", "fullBackupContent": "false", "dataExtractionRules": None})
        self.assertEqual(el.parse_manifest_backup("")["allowBackup"], None)

    def test_prefs(self):
        xml = """<?xml version='1.0' encoding='utf-8' standalone='yes' ?>
<map>
    <int name="step" value="4" />
    <string name="role">device</string>
    <boolean name="enabled" value="true" />
    <long name="last_exit_time" value="12345" />
</map>"""
        self.assertEqual(el.parse_prefs(xml), {"step": 4, "role": "device", "enabled": True, "last_exit_time": 12345})
        self.assertEqual(el.parse_prefs("cat: x: No such file or directory"), {})

    def test_hash_list(self):
        digest = "ab" * 32
        self.assertEqual(el.parse_hash_list(f"{digest}  files/a b/c\nsha256sum: x: No such file\n{digest}  no_backup/d\n"), {"files/a b/c": digest, "no_backup/d": digest})

    def test_backupnow(self):
        self.assertEqual(el.parse_backupnow(BACKUPNOW), ({"com.vokativ.phoneagent.authlab": "Backup is not allowed"}, "Success"))
        results, overall = el.parse_backupnow(BACKUPNOW_OK)
        self.assertEqual(results["com.vokativ.phoneagent.backupcontrol"], "Success")  # the last result line, not the progress lines
        self.assertEqual(results["@pm@"], "Success")
        self.assertEqual(el.parse_backupnow("garbage"), ({}, None))

    def test_dumpsys_backup(self):
        self.assertEqual(el.parse_ever_backed_up(DUMPSYS_BACKUP), {"com.vokativ.phoneagent.backupcontrol": 3072})
        self.assertEqual(el.parse_ever_backed_up("Ever backed up: 0\nPending key/value backup: 0\n"), {})
        self.assertEqual(el.parse_full_backup_queue(DUMPSYS_BACKUP), {"com.android.providers.telephony", "com.vokativ.phoneagent.backupcontrol", "com.google.android.contacts"})
        self.assertEqual(el.parse_full_backup_queue("nothing"), set())

    def test_transports_and_sets(self):
        current, names = el.parse_transports(TRANSPORTS)
        self.assertEqual(current, "com.google.android.gms/.backup.BackupTransportService")
        self.assertIn("com.android.localtransport/.LocalTransport", names)
        self.assertEqual(len(names), 4)
        self.assertEqual(el.parse_transports("")[0], None)
        self.assertEqual(el.parse_sets("  1 : Local disk image\n  2 : Local disk image\n"), [("1", "Local disk image"), ("2", "Local disk image")])
        self.assertEqual(el.parse_sets(""), [])


class StateDiffTest(unittest.TestCase):
    def test_a_missing_file_is_always_a_loss(self):
        before = {"files/a": "1", "files/sessions/startup-sweep.json": "1"}
        self.assertEqual(el.diff_state(before, {"files/a": "1"}), (["files/sessions/startup-sweep.json"], [], []))  # even a volatile one

    def test_a_changed_file_counts_unless_the_app_rewrites_it_by_itself(self):
        before = {"files/vault/codex/state.bin": "1", "files/sessions/startup-sweep.json": "1", "/data/user_de/0/p/shared_prefs/alwayson.xml": "1",
                  "/data/user_de/0/p/files/alwayson-events.jsonl": "1", "files/sessions/latest": "1"}
        after = {path: "2" for path in before}
        self.assertEqual(el.diff_state(before, after), ([], ["files/vault/codex/state.bin"], []))

    def test_an_added_file_is_reported_not_a_loss(self):
        self.assertEqual(el.diff_state({"a": "1"}, {"a": "1", "b": "2"}), ([], [], ["b"]))

    def test_the_vault_switch_answer_is_not_volatile(self):
        # The lab commands rewrite it, so update_test.py hashes the files before it runs any: a change here would be a real change.
        self.assertEqual(el.diff_state({"files/sessions/vault-switch.json": "1"}, {"files/sessions/vault-switch.json": "2"})[1], ["files/sessions/vault-switch.json"])


class LabTest(unittest.TestCase):
    def lab(self, replies):
        lab = el.Lab("emulator-5590")
        calls = []

        def adb(*args, timeout=60):
            calls.append(args)
            return replies(args) if callable(replies) else replies
        lab.adb = adb
        lab.calls = calls
        return lab

    def test_run_as_reads_the_commands_own_exit_status_from_the_marker(self):
        lab = self.lab((0, "hello__rc=0\n"))
        self.assertEqual(lab.run_as("printf hello"), (0, "hello"))
        self.assertEqual(lab.run_as("x")[0], 0)
        self.assertEqual(lab.calls[0][:4], ("exec-out", "run-as", el.PACKAGE, "sh"))
        self.assertIn("echo __rc=$?", lab.calls[0][-1])
        self.assertEqual(self.lab((0, "cat: nope: No such file or directory\n__rc=1\n")).run_as("cat nope"), (1, "cat: nope: No such file or directory\n"))
        self.assertEqual(self.lab((0, "partial output")).run_as("x"), (-1, "partial output"))  # no marker: the command did not finish
        self.assertEqual(self.lab((-1, "")).run_as("x")[0], -1)

    def test_private_is_none_for_a_missing_file_and_exact_for_a_present_one(self):
        self.assertIsNone(self.lab((0, "cat: x: No such file or directory\n__rc=1\n")).private("x"))
        self.assertEqual(self.lab((0, "role__rc=0\n")).private("x"), "role")
        self.assertFalse(self.lab((0, "__rc=1\n")).private_exists("x"))
        self.assertTrue(self.lab((0, "__rc=0\n")).private_exists("x"))

    def test_hashes_asks_the_device_to_hash_and_never_reads_a_file_here(self):
        digest = "cd" * 32
        lab = self.lab((0, f"{digest}  files/jobserver/token\n__rc=0\n"))
        self.assertEqual(lab.hashes(), {"files/jobserver/token": digest})
        script = lab.calls[0][-1]
        self.assertIn("sha256sum", script)
        self.assertNotIn("cat ", script)
        for root in el.STATE_ROOTS:
            self.assertIn(root, script)

    def test_a_failed_inspection_is_an_error_not_an_empty_snapshot_or_an_absent_file(self):
        for reply in ((0, "find: x: Permission denied\n__rc=1\n"), (0, "partial output"), (-1, "")):
            with self.assertRaises(el.InspectionError):
                self.lab(reply).hashes()
        digest = "cd" * 32
        with self.assertRaises(el.InspectionError):  # a good line followed by a failure still fails the whole listing
            self.lab((0, f"{digest}  files/a\nfind: boom\n__rc=1\n")).hashes()
        with self.assertRaises(el.InspectionError):  # exit 0 but text that is not a hash list
            self.lab((0, "garbage\n__rc=0\n")).hashes()
        self.assertEqual(self.lab((0, "__rc=0\n")).hashes(), {})  # a truly empty listing is fine
        for reply in ((0, "__rc=2\n"), (-1, "")):
            with self.assertRaises(el.InspectionError):
                self.lab(reply).private_exists("x")
        with self.assertRaises(el.InspectionError):
            self.lab(lambda args: (0, "__rc=0\n") if "test -e" in args[-1] else (0, "sha256sum: denied\n__rc=1\n")).fake_sign_in_hashes()

    def test_the_listing_script_stops_at_the_first_failure(self):
        lab = self.lab((0, "__rc=0\n"))
        lab.hashes()
        self.assertIn("|| exit 1", lab.calls[0][-1])
        self.assertNotIn("{} +", lab.calls[0][-1])

    def test_fake_sign_ins_are_planted_random_and_hashed_from_what_was_written(self):
        written = []
        lab = self.lab(lambda args: (written.append(args[-1]) or (0, "__rc=0\n")))
        planted = lab.plant_fake_sign_ins()
        self.assertEqual(sorted(planted), ["claude", "codex"])
        self.assertEqual(len(written), 2)
        for command in written:
            text = re.search(r"printf %s '(FAKE-[a-z]+-[0-9a-f]{24})'", command).group(1)
            self.assertIn(el.sha256_text(text), planted.values())
        self.assertEqual(len(set(planted.values())), 2)
        self.assertRaises(RuntimeError, self.lab((0, "mkdir: nope\n__rc=1\n")).plant_fake_sign_ins)

    def test_fake_sign_in_hashes_see_only_plain_files(self):
        digest = "ef" * 32
        replies = iter([(0, "__rc=0\n"), (0, f"{digest}  files/harness/codex/home/.codex/auth.json\n__rc=0\n"), (0, "__rc=1\n")])  # codex: exists, hashed; claude: absent
        self.assertEqual(self.lab(lambda args: next(replies)).fake_sign_in_hashes(), {"codex": digest})

    def test_install_reads_the_failure_from_standard_error(self):
        lab = el.Lab("emulator-5590")
        done = mock.Mock(stdout=DOWNGRADE, returncode=1)
        with mock.patch.object(el.subprocess, "run", return_value=done) as run:
            self.assertEqual(lab.install("v1.apk", replace=True)[:2], (False, "INSTALL_FAILED_VERSION_DOWNGRADE"))
        self.assertEqual(run.call_args[0][0], ["adb", "-s", "emulator-5590", "install", "-r", "v1.apk"])
        self.assertIs(run.call_args[1]["stderr"], el.subprocess.STDOUT)
        with mock.patch.object(el.subprocess, "run", return_value=mock.Mock(stdout="Performing Streamed Install\nSuccess\n", returncode=0)):
            self.assertEqual(lab.install("v2.apk")[:2], (True, None))

    def test_a_device_that_is_not_an_emulator_is_refused_before_anything_is_touched(self):
        lab = el.Lab("TABLETSERIAL01")
        with self.assertRaises(SystemExit) as stop:
            lab.require_emulator()
        self.assertIn("not an emulator", str(stop.exception))
        lab = el.Lab("emulator-5590")
        lab.getprop = lambda name: {"ro.kernel.qemu": "1\n", "ro.hardware": "ranchu\n"}[name]
        lab.require_emulator()
        phone_named_like_one = el.Lab("emulator-phone:5555")
        phone_named_like_one.getprop = lambda name: {"ro.kernel.qemu": "0", "ro.hardware": "tensor"}[name]
        with self.assertRaises(SystemExit):
            phone_named_like_one.require_emulator()

    def test_lab_command_waits_for_the_json_of_the_matching_log_line(self):
        lines = ("11-05 19:04:55 15853 16842 I PhoneAgent: {\"always_on\":true}\n"
                 "11-05 19:05:03 15853 16931 I PhoneAgent: {\"listener_port\":8771,\"phones\":[],\"device_pin\":\"UfuBBYCe...\"}\n")
        lab = el.Lab("emulator-5590")
        lab.sleep = lambda seconds: None
        lab.shell = lambda command, timeout=60: ""
        lab.adb = lambda *args, timeout=60: (0, lines if args[0] == "logcat" and args[1] == "-d" else "")
        self.assertEqual(lab.lab_command([("action", "phonelink")], match='"listener_port"')["listener_port"], 8771)
        self.assertEqual(lab.lab_command([("action", "alwayson")], match='"always_on"')["always_on"], True)
        self.assertIsNone(lab.lab_command([("action", "x")], wait=0, match='"nothing"'))


class VaultAnswerTest(unittest.TestCase):
    """action=vault's answer file has one-second time resolution: it is removed before the command, so only this command's answer can appear."""

    def lab(self, answers):
        lab = el.Lab("emulator-5590")
        lab.sleep = lambda seconds: None
        order = []
        lab.run_as = lambda command, timeout=60, package=el.PACKAGE: order.append(("run_as", command)) or (0, "")
        lab.shell = lambda command, timeout=60: order.append(("shell", command)) or ""
        replies = iter(answers)
        lab.private = lambda path, package=el.PACKAGE: order.append(("private", path)) or next(replies)
        lab.order = order
        return lab

    def test_the_old_answer_is_removed_before_the_command_starts(self):
        lab = self.lab([None, '{"mode": "on", "time_utc": "x"}'])
        self.assertEqual(lab.vault("on")["mode"], "on")
        self.assertEqual(lab.order[0], ("run_as", "rm -f files/sessions/vault-switch.json"))
        self.assertTrue(lab.order[1][1].startswith("am start") and "--es vault on" in lab.order[1][1])

    def test_a_half_written_answer_is_skipped_and_no_answer_is_an_error_row(self):
        self.assertEqual(self.lab([None, '{"mode": "o', '{"mode": "off"}']).vault("off")["mode"], "off")
        lab = self.lab([None] * 100)
        self.assertIn("no answer from action=vault", lab.vault("status", wait=0)["error"])

    def test_no_fixed_sleep_stands_in_for_the_old_answers_timestamp(self):
        source = (LAB / "emulator_lab.py").read_text()
        self.assertNotIn("sleep(1.2)", source)


class ReportTest(unittest.TestCase):
    def test_the_summary_says_how_many_passes_were_simulated_and_names_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = el.Report(pathlib.Path(tmp) / "out.jsonl")
            report.passed("a", True)
            report.passed("b", True, "x", simulated=True)
            self.assertEqual(report.summary_text(), "2 PASS (1 of them simulated, not the real thing), 0 FAIL")
            report.passed("c", False)
            self.assertEqual(report.summary_text(), "2 PASS (1 of them simulated, not the real thing), 1 FAIL: ['c']")
            self.assertEqual(json.loads((pathlib.Path(tmp) / "out.jsonl").read_text().splitlines()[1])["simulated"], True)

    def test_rows_are_appended_and_the_exit_code_follows_the_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "out.jsonl"
            report = el.Report(path)
            report.passed("a", True, "fine")
            report.add("b", "INFO", "seen")
            self.assertEqual(report.exit_code(), 0)
            report.add("c", "UNSUPPORTED", "no transport")
            self.assertEqual(report.exit_code(), 3)
            report.passed("d", False, "broke")
            self.assertEqual((report.failed(), report.exit_code()), (["d"], 1))
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual([row["result"] for row in rows], ["PASS", "INFO", "UNSUPPORTED", "FAIL"])
            with self.assertRaises(SystemExit):
                el.Report(path)  # a results file is never appended to by a second run


class DriftTest(unittest.TestCase):
    def test_the_fake_sign_in_paths_are_the_vaults_credential_paths(self):
        vault = (LAB / "src" / "Vault.java").read_text()
        for harness, path in el.FAKE_SIGN_INS.items():  # Vault.java's paths are relative to files/
            self.assertTrue(path.startswith("files/"))
            self.assertRegex(vault, rf'CREDENTIALS\.put\("{harness}", Arrays\.asList\("{re.escape(path[len("files/"):])}"')

    def test_the_state_roots_cover_where_the_app_keeps_its_state(self):
        sources = {name: (LAB / "src" / name).read_text() for name in ("PhoneGateway.java", "JobSessions.java", "Vault.java", "AlwaysOn.java", "Role.java")}
        self.assertIn('new File(app.getNoBackupFilesDir(), "pairing")', sources["PhoneGateway.java"])  # no_backup/pairing
        self.assertIn('new File(app.getFilesDir(), "jobserver")', sources["JobSessions.java"])  # files/jobserver (token, jobs)
        self.assertIn('PREFS = "vault"', sources["Vault.java"])  # device-protected prefs
        self.assertIn('PREFS = "alwayson"', sources["AlwaysOn.java"])
        self.assertIn('PREFS = "phone_client"', sources["Role.java"])  # shared_prefs/phone_client.xml
        for root in ("files/jobserver", "files/sessions", "files/vault", "no_backup", "shared_prefs"):
            self.assertIn(root, el.STATE_ROOTS)
        self.assertTrue(any(root.endswith("/shared_prefs") and root.startswith("/data/user_de/0/") for root in el.STATE_ROOTS))


if __name__ == "__main__":
    unittest.main()
