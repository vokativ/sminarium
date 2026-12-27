"""Workstation tests for soak.py: the rotations, the scheduler, the Android-side parsers, the heavy job's verifier and
the summary's pass criteria. No device needed.

Run: python3 -m unittest discover -s lab/linux-vm/tests
"""
import pathlib
import random
import shutil
import subprocess
import sys
import io
import tarfile
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import soak  # noqa: E402
import vm_suite  # noqa: E402


class Rotation(unittest.TestCase):
    def test_oh_my_pi_is_paused_so_no_rotation_or_default_run_has_it(self):
        """D65 (16 November 2026): the one switch is vm_suite.PAUSED_HARNESSES."""
        self.assertEqual(vm_suite.PAUSED_HARNESSES, {"omp"})
        self.assertEqual(set(vm_suite.HARNESSES), {"codex", "claude", "agy", "pi", "vibe"})
        self.assertEqual(set(soak.VM_HARNESSES), {"codex", "claude", "agy", "pi"})
        self.assertNotIn("omp", soak.APP_HARNESSES)

    def test_vm_rotation_covers_every_pair_once_in_a_cycle(self):
        count = len(soak.VM_HARNESSES)
        pairs = [soak.vm_rotation(i) for i in range(count * 10)]
        self.assertEqual(len(set(pairs)), count * 10)
        self.assertEqual(set(pairs), {(h, t) for h in soak.VM_HARNESSES for t in vm_suite.TASKS})

    def test_vm_rotation_spreads_harnesses_and_tasks_over_a_night(self):
        count = len(soak.VM_HARNESSES)
        night = [soak.vm_rotation(i) for i in range(28)]
        for i in range(0, 25 - count, count):
            self.assertEqual(len({h for h, _ in night[i:i + count]}), count)
        self.assertEqual({t for _, t in night}, set(vm_suite.TASKS))

    def test_app_rotation_uses_cheap_tasks_and_every_harness(self):
        cycle = len(soak.APP_HARNESSES) * len(soak.APP_TASKS)
        cells = [soak.app_rotation(i) for i in range(cycle)]
        self.assertEqual({h for h, _ in cells}, set(soak.APP_HARNESSES))
        self.assertEqual({t for _, t in cells}, set(soak.APP_TASKS))
        self.assertEqual(len(set(cells)), cycle)


class Scheduler(unittest.TestCase):
    def test_due_once_per_period_and_skips_missed(self):
        timer = soak.Every(10, 5)
        self.assertFalse(timer.due(4))
        self.assertTrue(timer.due(5))
        self.assertFalse(timer.due(14))
        self.assertTrue(timer.due(47))  # 15, 25, 35 and 45 were missed: one firing, not four
        self.assertEqual(timer.next, 55)
        self.assertEqual(timer.skipped, 3)

    def test_close_counts_the_periods_the_last_work_ran_past(self):
        timer = soak.Every(60, 0)
        self.assertTrue(timer.due(0))
        timer.close(600)  # a final verification from 30 s to past the deadline at 600: 60, 120, ... 600 never fired
        self.assertEqual(timer.skipped, 10)


class Parsers(unittest.TestCase):
    def test_battery(self):
        text = "Current Battery Service state:\n  AC powered: true\n  USB powered: false\n  status: 2\n  level: 87\n  temperature: 312\n"
        self.assertEqual(soak.parse_battery(text), {"level": 87, "temp_c": 31.2, "ac": True, "usb": False, "status": "2"})

    def test_thermal_reads_status_and_only_the_hal_section(self):
        text = ("Thermal Status: 1\nCached temperatures:\n\tTemperature{mValue=99.0, mType=3, mName=old, mStatus=0}\n"
                "Current temperatures from HAL:\n\tTemperature{mValue=36.183, mType=3, mName=VIRTUAL-SKIN, mStatus=0}\n"
                "\tTemperature{mValue=41.0, mType=0, mName=cpu, mStatus=0}\nCurrent cooling devices from HAL:\n")
        self.assertEqual(soak.parse_thermal(text), {"status": 1, "temps": {"VIRTUAL-SKIN": 36.2, "cpu": 41.0}})

    def test_listeners_only_listen_state_and_our_ports(self):
        text = ("  sl  local_address rem_address   st tx_queue rx_queue\n"
                "   0: 0100007F:1F56 00000000:0000 0A 00000000:00000000\n"   # 8022 LISTEN
                "   1: 0100007F:223D 0100007F:9C40 01 00000000:00000000\n"   # 8765 ESTABLISHED
                "   2: 0100007F:1388 00000000:0000 0A 00000000:00000000\n"   # 5000 LISTEN, not ours
                "   0: 00000000000000000000000001000000:223D 00000000000000000000000000000000:0000 0A 0\n")  # 8765 v6
        self.assertEqual(soak.parse_listeners(text), [8022, 8765])
        self.assertEqual(soak.parse_listeners(text.splitlines()[0]), [])

    def test_meminfo_crosvm_and_process(self):
        self.assertEqual(soak.parse_meminfo("MemTotal:  7812345 kB\nMemAvailable: 2048000 kB\n"), {"MemTotal": 7629, "MemAvailable": 2000})
        ps = "  PID   RSS ELAPSED NAME\n 4242 4194304 02:10:00 crosvm_debian\n 17 100 1:00 init\n"
        self.assertEqual(soak.parse_crosvm(ps), [{"pid": 4242, "rss_mb": 4096, "etime": "02:10:00", "name": "crosvm_debian"}])
        # As on the tablet (19 October 2026): the WebView sandbox of the same UID has its own record and state.
        proc = ("  *APP* UID 99000 ProcessRecord{4da2400 8019:com.google.android.webview:sandboxed_process0/u0a266i0}\n"
                "    curProcState=11 mRepProcState=11 setProcState=11\n"
                "  *APP* UID 10266 ProcessRecord{e4dc238 4558:com.android.virtualization.terminal/u0a266}\n"
                "    user #0 uid=10266 gids={50266}\n    curProcState=4 mRepProcState=4 setProcState=4\n")
        self.assertEqual(soak.parse_process(proc, "200\n"), {"proc_state": 4, "oom_adj": 200, "running": True})
        self.assertEqual(soak.parse_process(""), {"proc_state": None, "oom_adj": None, "running": False})

    def test_sections(self):
        self.assertEqual(soak.sections("x\n==a\n1\n2\n==b\n==c\n3"), {"a": "1\n2", "b": "", "c": "3"})


@unittest.skipUnless(shutil.which("zstd"), "needs zstd on the workstation")
class HeavyVerifier(unittest.TestCase):
    """The heavy job's verifier on a work directory made here as the agent would make it (with 1 MB of input)."""

    def make(self, corrupt=False):
        prompt, files, verify = soak.heavy_task(random.Random(7), megabytes=1)
        work = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work)
        (work / "gen.py").write_bytes(files["gen.py"])
        seed = prompt.split("python3 gen.py ")[1].split()[0]
        data = subprocess.run([sys.executable, "-I", str(work / "gen.py"), seed, "1"], capture_output=True, check=True).stdout
        if corrupt:
            data = data[:-2] + b"x\n"
        subprocess.run(["zstd", "-q", "-3", "-o", str(work / "data.txt.zst")], input=data, check=True)
        (work / "zstd-src" / "programs").mkdir(parents=True)
        (work / "zstd-src" / "programs" / "zstd").write_bytes(b"\x7fELF\x02\x01\x01" + bytes(11) + b"\xb7\x00" + bytes(40))
        (work / "zstd-version.txt").write_text(f"*** Zstandard CLI (64-bit) {soak.ZSTD_TAG}, by Yann Collet ***\n")
        return work, verify

    def test_pass(self):
        work, verify = self.make()
        self.assertTrue(verify(work)["pass"])

    def test_wrong_content_fails(self):
        work, verify = self.make(corrupt=True)
        verdict = verify(work)
        self.assertFalse(verdict["pass"])
        self.assertFalse(verdict["roundtrip"])

    def test_a_decode_larger_than_expected_is_cut_off(self):
        work, verify = self.make()
        subprocess.run(["zstd", "-q", "-f", "-o", str(work / "data.txt.zst")], input=bytes(3 << 20), check=True)  # 3 MB of zeros
        verdict = verify(work)
        self.assertFalse(verdict["pass"])
        self.assertFalse(verdict["roundtrip"])

    def test_x86_binary_fails(self):
        work, verify = self.make()
        (work / "zstd-src" / "programs" / "zstd").write_bytes(b"\x7fELF\x02\x01\x01" + bytes(11) + b"\x3e\x00" + bytes(40))
        self.assertFalse(verify(work)["pass"])


class Summary(unittest.TestCase):
    def rows(self, misses=0, job_fail=0):
        rows = [{"type": "heartbeat", "health_ok": i >= misses, "fetch_ok": True, "guard": "on", "block_lan": True} for i in range(400)]
        rows += [{"type": "job", "result": "FAIL" if i < job_fail else "PASS"} for i in range(28)]
        rows += [{"type": "heavy", "result": "PASS"}, {"type": "browser", "result": "PASS"}]
        rows += [{"type": "app", "result": "PASS", "checks": {"never_blocked": True}}]
        rows += [{"type": "android", "thermal": {"status": 0}, "battery": {"temp_c": 30.0}, "mem_mb": {"MemAvailable": 2000},
                  "crosvm": [{"rss_mb": 3000}], "logcat": []}]
        rows += [{"type": "end", "outcome": "finished", "restored": True, "unresolved_app": None, "cancelled_in_flight": None,
                  "heartbeats_skipped": 0, "heartbeats_suppressed": 0, "vm_stopped": None, "unconfirmed_start": None,
                  "final_check": {"vm_job_scopes": 0, "app_latest": "s", "app_latest_state": "exited"}}]
        return rows

    def test_clean_night_meets_every_criterion(self):
        summary = soak.summarize(self.rows())
        self.assertTrue(all(summary["criteria"].values()), summary["criteria"])
        self.assertEqual(summary["jobs"], "28/28")

    def test_criteria_fail(self):
        summary = soak.summarize(self.rows(misses=5, job_fail=2))
        self.assertFalse(summary["criteria"]["health_99"])
        self.assertFalse(summary["criteria"]["jobs_95"])
        rows = self.rows()
        next(r for r in rows if r["type"] == "android")["logcat"] = ["1760000000.0 1000 1000 I ActivityManager: Killing 4242:com.android.virtualization.terminal/u0a266"]
        rows.append({"type": "vm", "restarted": True})
        summary = soak.summarize(rows)
        self.assertFalse(summary["criteria"]["no_kills"])
        self.assertFalse(summary["criteria"]["no_vm_restarts"])

    def test_skipped_heartbeats_count_as_unanswered(self):
        rows = self.rows()
        rows[-1]["heartbeats_skipped"] = 5
        self.assertFalse(soak.summarize(rows)["criteria"]["health_99"])
        rows[-1]["heartbeats_skipped"] = 3
        self.assertTrue(soak.summarize(rows)["criteria"]["health_99"])

    def test_heartbeats_suppressed_after_a_stop_count_as_unanswered(self):
        rows = self.rows()
        rows[-1].update(heartbeats_suppressed=150, vm_stopped="t")
        criteria = soak.summarize(rows)["criteria"]
        self.assertFalse(criteria["health_99"])
        self.assertFalse(criteria["vm_side_ran_to_the_end"])

    def test_an_interrupted_or_unclean_run_is_not_accepted(self):
        for change, criterion in (({"outcome": "interrupted"}, "ran_to_the_deadline"), ({"restored": False}, "setting_restored"),
                                  ({"unresolved_app": "s1"}, "nothing_left_running"),
                                  ({"cancelled_in_flight": {"job": None, "submit_interrupted": True}}, "nothing_left_running"),
                                  ({"unconfirmed_start": "s0"}, "nothing_left_running"),
                                  ({"final_check": {"vm_job_scopes": None, "app_latest_state": "exited"}}, "nothing_left_running"),
                                  ({"final_check": {"vm_job_scopes": 1, "app_latest_state": "exited"}}, "nothing_left_running"),
                                  ({"final_check": {"vm_job_scopes": 0, "app_latest_state": "running"}}, "nothing_left_running")):
            rows = self.rows()
            rows[-1].update(change)
            self.assertFalse(soak.summarize(rows)["criteria"][criterion], change)
        self.assertFalse(soak.summarize(self.rows()[:-1])["criteria"]["nothing_left_running"])

    def test_survivors_are_never_clean(self):
        rows = self.rows()
        rows[-1]["final_check"]["app_latest_survivors"] = [4242]
        self.assertFalse(soak.summarize(rows)["criteria"]["nothing_left_running"])
        rows = self.rows()
        next(r for r in rows if r["type"] == "app")["status"] = {"surviving_processes": [4242]}
        self.assertFalse(soak.summarize(rows)["criteria"]["nothing_left_running"])

    def test_a_guard_off_heartbeat_fails_the_run(self):
        rows = self.rows()
        rows[100]["guard"] = "off"
        self.assertFalse(soak.summarize(rows)["criteria"]["lan_guard_on"])

    def test_quota_rows_are_counted_apart(self):
        rows = self.rows(job_fail=0)
        rows += [{"type": "job", "result": "QUOTA"} for _ in range(5)]
        summary = soak.summarize(rows)
        self.assertEqual((summary["jobs"], summary["quota"]), ("28/28", 5))
        self.assertTrue(summary["criteria"]["jobs_95"])

    def test_quota_pattern(self):
        self.assertTrue(soak.QUOTA_PATTERN.search("Codex error event: The usage limit has been reached (code=usage_limit_reached)"))
        self.assertFalse(soak.QUOTA_PATTERN.search("wrote 429 bytes to sha.txt"))
        self.assertTrue(soak.QUOTA_PATTERN.search('Error: API error occurred: Status 402. Body: {"message":"Vibe budget exhausted.","type":"billing_vibe_budget_exhausted"}'))

    def test_heavy_and_browser_both_required(self):
        for missing in ("heavy", "browser"):
            rows = [r for r in self.rows() if r["type"] != missing]
            self.assertFalse(soak.summarize(rows)["criteria"]["heavy_and_browser_all"], missing)


class Blocker(unittest.TestCase):
    """One piece of work at a time, also when the last one's end was not seen (a lost submit reply, a cancel that
    did not take): an active agentd job scope or an app session still running holds new work back."""

    def blocker(self, kind, busy, unresolved=None, app_state="running", guard=("on", True)):
        fake = SimpleNamespace(unresolved_app=unresolved, vm_stopped=None, failures=0, unconfirmed_start=None, unconfirmed_submit=None, guard=guard)
        with mock.patch.object(soak, "vm_jobs_running", return_value=busy), \
                mock.patch.object(soak, "status_of", return_value={"state": app_state}):
            return soak.Soak.blocker(fake, kind), fake

    def test_a_job_left_running_in_the_vm_holds_back_both_kinds(self):
        for kind in ("job", "app"):
            self.assertIn("still active", self.blocker(kind, 1)[0])

    def test_the_lan_guard_must_be_on_for_vm_work(self):
        for guard in (("off", False), ("on", False), (None, None)):
            self.assertIn("LAN guard is not on", self.blocker("job", 0, guard=guard)[0])
            self.assertIsNone(self.blocker("app", 0, guard=guard)[0])

    def test_unknown_vm_state_holds_back_vm_work_only(self):
        self.assertIn("cannot check", self.blocker("heavy", None)[0])
        self.assertIsNone(self.blocker("app", None)[0])

    def test_an_unconfirmed_app_start_is_settled_by_reading_latest(self):
        cases = ((None, "cannot be read", "s0", None), ("s0", None, None, None), ("20261019T010203Z-pi-run-web", "has not ended", None,
                 "20261019T010203Z-pi-run-web"))
        for latest, reason, still_unconfirmed, unresolved in cases:
            fake = SimpleNamespace(unresolved_app=None, vm_stopped=None, failures=0, unconfirmed_start="s0", unconfirmed_submit=None, guard=("on", True))
            with mock.patch.object(soak, "latest_session", return_value=latest), mock.patch.object(soak, "vm_jobs_running", return_value=0), \
                    mock.patch.object(soak, "status_of", return_value={"state": "running"}):
                got = soak.Soak.blocker(fake, "job")
            self.assertEqual(got is None, reason is None, latest)
            if reason:
                self.assertIn(reason, got)
            self.assertEqual((fake.unconfirmed_start, fake.unresolved_app), (still_unconfirmed, unresolved), latest)

    def test_a_submit_without_reply_is_settled_only_by_looking(self):
        """No reply to a submit: agentd's job directories since then must be seen to have ended; no scope alone is not enough."""
        def settle(listing, states):
            fake = SimpleNamespace(unconfirmed_submit=1792348000, rows=[],
                                   agentd=SimpleNamespace(call=lambda method, path, **k: (200, {"state": states[path.rsplit("/", 1)[1]]})))
            fake.write = fake.rows.append
            with mock.patch.object(soak, "vm_shell", return_value=listing):
                return soak.Soak.settle_submit(fake), fake
        a, b = "0123456789abcdef", "fedcba9876543210"
        reason, fake = settle((1, "", "sudo: a password is required"), {})
        self.assertIn("cannot be listed", reason)
        reason, fake = settle((0, f"{a}\n{b}\n", ""), {a: "exited", b: "queued"})
        self.assertIn(f"{b} is not seen to have ended (queued)", reason)
        self.assertIsNotNone(fake.unconfirmed_submit)
        for unknown in ("weird", None):
            reason, fake = settle((0, f"{a}\n", ""), {a: unknown})
            self.assertIn("not seen to have ended", reason)
        reason, fake = settle((0, f"{a}\n", ""), {a: "cancelled"})
        self.assertIsNone(reason)
        self.assertIsNone(fake.unconfirmed_submit)
        self.assertEqual(fake.rows[-1]["jobs"], [a])

    def test_a_404_settles_only_once_run_sh_is_old(self):
        a = "0123456789abcdef"
        for stat, settled in (((0, "1000\n1100\n", ""), True), ((0, "1000\n1030\n", ""), False), ((1, "", "No such file"), False)):
            fake = SimpleNamespace(unconfirmed_submit=1, rows=[], agentd=SimpleNamespace(call=lambda *a, **k: (404, {"error": "not found"})))
            fake.write = fake.rows.append
            with mock.patch.object(soak, "vm_shell", side_effect=[(0, a + "\n", ""), stat]):
                reason = soak.Soak.settle_submit(fake)
            self.assertEqual(reason is None, settled, stat)

    def test_a_submit_without_reply_sets_the_latch(self):
        def call(*args, **kwargs):
            raise ConnectionResetError("reply lost")
        fake = SimpleNamespace(agentd=SimpleNamespace(call=call), unconfirmed_submit=None)
        job = soak.VMJob(fake, "job", 0, "codex", "edit", ("p", {}, None), 600)
        job.launch()
        self.assertEqual((job.done["result"], job.done["uncertain"]), ("ERROR", True))
        self.assertIsNotNone(fake.unconfirmed_submit)

    def test_an_app_session_not_seen_to_end_holds_back_until_it_ends(self):
        self.assertIn("has not ended", self.blocker("job", 0, unresolved="s1")[0])
        reason, fake = self.blocker("job", 0, unresolved="s1", app_state="exited")
        self.assertIsNone(reason)
        self.assertIsNone(fake.unresolved_app)


class Observations(unittest.TestCase):
    def test_failed_systemctl_is_unknown_not_idle(self):
        for result, expected in (((0, "agentd-job-0123456789abcdef.scope loaded active running\n", ""), 1), ((0, "", ""), 0),
                                 ((1, "", "Failed to connect to bus"), None), ((-1, "", "timed out"), None)):
            with mock.patch.object(soak, "vm_shell", return_value=result):
                self.assertEqual(soak.vm_jobs_running(), expected, result)

    def test_failed_or_partial_app_sample_is_invalid(self):
        good = ("==power\nWake Locks: size=1\n  PARTIAL_WAKE_LOCK 'phoneagent:session'\n\nmWakefulness=Dozing\n==keyguard\n"
                "isKeyguardShowing=true\n==deep\nIDLE\n==uid\n4\n==net\nUID=10300 state={procState=FGS, effective=NONE}\n"
                "==services\nisForeground=true\n==end\n")
        for text, valid in ((good, True), ("", False), (good.replace("==end\n", ""), False), (good.split("==keyguard")[0].replace("mWakefulness=Dozing", ""), False)):
            with mock.patch.object(soak, "adb_shell", return_value=text):
                sample = soak.app_sample("10300")
            self.assertEqual(sample["valid"], valid, text[:40])
        self.assertEqual((sample["wakefulness"], sample["foreground_service"]), (None, False))

    def test_work_is_registered_before_its_submit(self):
        """An interruption inside the submit must find the job as the loop's current work."""
        seen = {}
        class Interrupt(BaseException):
            pass
        def call(*args, **kwargs):
            seen["current"] = fake.current
            raise Interrupt()
        fake = SimpleNamespace(agentd=SimpleNamespace(call=call), current=None)
        job = soak.VMJob(fake, "job", 0, "codex", "edit", ("p", {}, None), 600)
        fake.current = job
        with self.assertRaises(Interrupt):
            job.launch()
        self.assertIs(seen["current"], job)
        with mock.patch.object(soak, "vm_jobs_running", return_value=1):
            self.assertEqual(job.cancel(), {"job": None, "submit_interrupted": True, "active_job_scopes": 1})


class Agentd(unittest.TestCase):
    def agentd(self, token):
        folder = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        (folder / "agentd-token").write_text(token)
        with mock.patch.object(soak, "VM_DIR", folder):
            return soak.Agentd()

    def test_a_malformed_token_fails_without_showing_it(self):
        for token in ("", "abc\nsecond-line-secret", "two words-secret"):
            with self.assertRaises(SystemExit) as stop:
                self.agentd(token)
            self.assertNotIn("secret", str(stop.exception))
        self.assertEqual(self.agentd("good-token\n").token, "good-token")

    def test_transfers_are_bounded(self):
        class Endless:
            def read(self, n):
                return b"x" * min(n, 1 << 16)
            read1 = read
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
        api = self.agentd("t0ken")
        api.opener = SimpleNamespace(open=lambda *a, **k: Endless())
        target = pathlib.Path(tempfile.mkdtemp()) / "files.tar"
        self.addCleanup(shutil.rmtree, target.parent)
        with self.assertRaises(ValueError):
            api.files("0123456789abcdef", target, limit=1 << 20)
        with self.assertRaises(ValueError):
            soak.Agentd.bounded(Endless(), limit=1 << 10)

    def test_a_slow_stream_stops_at_the_total_deadline(self):
        """One byte per "second" never trips the socket timeout; the deadline must still end it."""
        clock = [1000.0]
        class Slow:
            def read1(self, n):
                clock[0] += 1
                return b"x"
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
        api = self.agentd("t0ken")
        api.opener = SimpleNamespace(open=lambda *a, **k: Slow())
        target = pathlib.Path(tempfile.mkdtemp()) / "files.tar"
        self.addCleanup(shutil.rmtree, target.parent)
        with mock.patch.object(soak.time, "monotonic", side_effect=lambda: clock[0]):
            with self.assertRaises(ValueError):
                api.files("0123456789abcdef", target, total=600)
        self.assertLess(clock[0], 1000 + 610)


class Files(unittest.TestCase):
    """A clean job whose archive was cut short must not PASS, and a failed job's files are kept."""

    def verify(self, archive_bytes):
        artifacts = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, artifacts)
        fake = SimpleNamespace(artifacts=artifacts, agentd=SimpleNamespace(files=lambda job_id, target: pathlib.Path(target).write_bytes(archive_bytes)))
        job = soak.VMJob(fake, "job", 0, "codex", "edit", ("p", {}, lambda w: {"pass": (w / "answer.txt").is_file()}), 600)
        job.id = "0123456789abcdef"
        job.verify_files({"state": "exited", "exit": 0, "timed_out": False, "stray_processes_killed": 0, "log_tail": "done"})
        return job.done, artifacts

    def tar(self):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            info = tarfile.TarInfo("./answer.txt")
            info.size = 3
            archive.addfile(info, io.BytesIO(b"42\n"))
        return buffer.getvalue()

    def test_complete_archive_passes(self):
        self.assertEqual(self.verify(self.tar())[0]["result"], "PASS")

    def test_archive_without_its_end_marker_fails_and_is_kept(self):
        row, artifacts = self.verify(self.tar()[:1024])  # the member is whole; the two zero blocks are missing
        self.assertEqual(row["result"], "FAIL")
        self.assertIn("incomplete", row["verify"]["error"])
        self.assertTrue((artifacts / "jobs" / "0123456789abcdef.tar").is_file())


class AppStart(unittest.TestCase):
    def cell(self, reads):
        fake = SimpleNamespace(app_uid="10300", unconfirmed_start=None)
        with mock.patch.object(soak, "latest_session", side_effect=reads), mock.patch.object(soak, "run") as run, \
                mock.patch.object(soak, "read_private", return_value=""):
            cell = soak.AppCell(fake, 0, "claude", "edit", 660)
            cell.launch()
            now = time.monotonic()
            for step in range(len(reads) - 1):
                cell.poll(now + 25 * (step + 1))
        return cell, fake, sum("run" in call.args[0] for call in run.call_args_list)

    def test_no_intent_without_a_readable_latest(self):
        cell, fake, intents = self.cell([None])
        self.assertEqual((cell.done["result"], intents), ("NOT_STARTED", 0))
        self.assertIsNone(fake.unconfirmed_start)

    def test_an_unreadable_latest_never_sends_the_intent_again(self):
        cell, fake, intents = self.cell(["s0", None, None, None])
        self.assertEqual(intents, 1)
        self.assertEqual(cell.done["result"], "NOT_STARTED")
        self.assertEqual(fake.unconfirmed_start, "s0")

    def test_an_unchanged_latest_retries_up_to_three_starts(self):
        cell, fake, intents = self.cell(["s0", "s0", "s0", "s0"])
        self.assertEqual(intents, 3)
        self.assertEqual(fake.unconfirmed_start, "s0")


class Quota(unittest.TestCase):
    """QUOTA only when the provider's limit is the whole story; with any other failed check the row stays FAIL."""

    def finish(self, survivors=None, sampled=True):
        sample = {"valid": True, "wakefulness": "Dozing", "keyguard": True, "deep_idle": "ACTIVE", "uid_state": "4",
                  "net_procstate": "FGS", "net_blocked": "NONE", "foreground_service": True, "wake_lock": True, "state": "running"}
        after = dict(sample, foreground_service=False, wake_lock=False)
        cell = soak.AppCell(SimpleNamespace(app_uid="1"), 0, "codex", "edit", 660)
        cell.session, cell.samples = "s1", [sample] if sampled else []
        status = {"result": "FAIL", "state": "exited", "foreground_service": {"state": "foreground", "wake_lock": True},
                  "surviving_processes": survivors, "screen_tail": "ERROR: You've hit your usage limit."}
        with mock.patch.object(soak, "app_sample", return_value=after):
            cell.finish(status)
        return cell.done

    def test_quota_with_clean_supervision(self):
        self.assertEqual(self.finish()["result"], "QUOTA")

    def test_a_wake_lock_not_held_while_running_fails(self):
        sample = {"valid": True, "wakefulness": "Dozing", "keyguard": True, "deep_idle": "ACTIVE", "uid_state": "4",
                  "net_procstate": "FGS", "net_blocked": "NONE", "foreground_service": True, "wake_lock": False, "state": "running"}
        cell = soak.AppCell(SimpleNamespace(app_uid="1"), 0, "claude", "edit", 660)
        cell.session, cell.samples = "s1", [sample]
        with mock.patch.object(soak, "app_sample", return_value=dict(sample, foreground_service=False)):
            cell.finish({"result": "PASS", "state": "exited", "foreground_service": {"state": "foreground", "wake_lock": True}})
        self.assertEqual(cell.done["result"], "FAIL")
        self.assertFalse(cell.done["checks"]["service_held_while_running"])

    def test_quota_text_does_not_hide_survivors_or_missing_samples(self):
        for row in (self.finish(survivors=[123]), self.finish(sampled=False)):
            self.assertEqual(row["result"], "FAIL")
            self.assertTrue(row["quota_text"])


class IdleAfterSession(unittest.TestCase):
    """After a session the app is idle again: service and wake lock gone, or with --always-on the service still up
    (state ready) and only the wake lock gone. Without the flag nothing changes."""

    def finish(self, always_on, service, wake_lock, valid=True):
        sample = {"valid": True, "wakefulness": "Dozing", "keyguard": True, "deep_idle": "ACTIVE", "uid_state": "4",
                  "net_procstate": "FGS", "net_blocked": "NONE", "foreground_service": True, "wake_lock": True, "state": "running"}
        cell = soak.AppCell(SimpleNamespace(app_uid="1"), 0, "claude", "edit", 660, always_on)
        cell.session, cell.samples = "s1", [sample]
        after = dict(sample, valid=valid, foreground_service=service, wake_lock=wake_lock)
        with mock.patch.object(soak, "app_sample", return_value=after):
            cell.finish({"result": "PASS", "state": "exited", "foreground_service": {"state": "foreground", "wake_lock": True}})
        return cell.done

    def test_default_expects_the_service_and_the_wake_lock_gone(self):
        row = self.finish(False, service=False, wake_lock=False)
        self.assertEqual(row["result"], "PASS")
        self.assertIs(row["checks"]["dropped_when_idle"], True)
        self.assertNotIn("service_kept_when_idle", row["checks"])
        for service, wake_lock in ((True, False), (False, True), (True, True)):
            row = self.finish(False, service, wake_lock)
            self.assertEqual(row["result"], "FAIL", (service, wake_lock))
            self.assertIs(row["checks"]["dropped_when_idle"], False)

    def test_always_on_expects_the_service_up_and_the_wake_lock_gone(self):
        row = self.finish(True, service=True, wake_lock=False)
        self.assertEqual(row["result"], "PASS")
        self.assertIs(row["checks"]["service_kept_when_idle"], True)
        self.assertNotIn("dropped_when_idle", row["checks"])
        for service, wake_lock in ((False, False), (True, True), (False, True)):
            row = self.finish(True, service, wake_lock)
            self.assertEqual(row["result"], "FAIL", (service, wake_lock))
            self.assertIs(row["checks"]["service_kept_when_idle"], False)

    def test_an_invalid_idle_sample_is_incomplete_in_both_modes(self):
        for always_on in (False, True):
            row = self.finish(always_on, service=always_on, wake_lock=False, valid=False)
            self.assertEqual(row["result"], "INCOMPLETE")

    def test_the_flag_reaches_the_cells(self):
        for always_on in (False, True):
            fake = SimpleNamespace(app_index=0, app_uid="1", args=SimpleNamespace(app_timeout=660, always_on=always_on))
            self.assertIs(soak.Soak.next_app_cell(fake).always_on, always_on)


class LanGuardSetup(unittest.TestCase):
    """agentd's guard is off by default (D18); the soak proves it stays on, so it sets it first and puts it back."""

    def fake(self, current=(200, {"block_lan": False}), post=None):
        calls = []

        def call(method, path, body=None, timeout=30):
            calls.append((method, path, body))
            if isinstance(current, Exception):
                raise current
            return current if method == "GET" else (post or (200, body))
        return SimpleNamespace(agentd=SimpleNamespace(call=call), lan_before=None), calls

    def test_it_sets_block_lan_true_and_remembers_what_it_was(self):
        for before in (False, True):
            fake, calls = self.fake(current=(200, {"block_lan": before}))
            soak.Soak.turn_lan_guard_on(fake)
            self.assertIs(fake.lan_before, before)
            self.assertEqual(calls, [("GET", "/v1/settings", None), ("POST", "/v1/settings", {"block_lan": True})])

    def test_it_refuses_to_go_on_without_the_guard(self):
        for current, post in (((500, {"error": "x"}), None), ((200, {"block_lan": "yes"}), None), ((200, {}), None),
                              ((200, {"block_lan": False}), (500, {"error": "guard failed"}))):
            fake, calls = self.fake(current, post)
            with self.assertRaises(RuntimeError):
                soak.Soak.turn_lan_guard_on(fake)
            self.assertEqual(any(c[0] == "POST" for c in calls), post is not None)

    def test_it_puts_the_setting_back_and_never_raises(self):
        fake, calls = self.fake()
        soak.Soak.turn_lan_guard_on(fake)
        self.assertIs(soak.Soak.restore_lan_guard(fake), False)
        self.assertEqual(calls[-1], ("POST", "/v1/settings", {"block_lan": False}))
        failing, _ = self.fake(current=ConnectionResetError("gone"))
        failing.lan_before = False
        self.assertIsNone(soak.Soak.restore_lan_guard(failing))
        untouched, calls = self.fake()
        self.assertIsNone(soak.Soak.restore_lan_guard(untouched))  # never read: nothing to put back
        self.assertEqual(calls, [])



class Outage(unittest.TestCase):
    """recover(): the Terminal app is reopened only when the VM is not running; never in the backlog §21 case."""

    def recover(self, crosvm, listening, recoveries=0):
        args = SimpleNamespace(recover_every=900, recover_wait=0, max_recoveries=4)
        fake = SimpleNamespace(args=args, last_recovery=None, recoveries=recoveries, first_failure="t0", last_android=None,
                               vm_stopped=None, failures=2, artifacts=pathlib.Path(tempfile.mkdtemp()), rows=[],
                               probe=lambda: {"crosvm": crosvm, "listening": listening, "terminal_pid": "4558",
                                              "debian": None if crosvm is None else any(p.get("name") == "crosvm_debian" for p in crosvm)},
                               agentd=SimpleNamespace(call=lambda *a, **k: (200, {})))
        self.addCleanup(shutil.rmtree, fake.artifacts)
        fake.write = fake.rows.append
        with mock.patch.object(soak, "adb_shell", return_value="log"), mock.patch.object(soak, "run") as run:
            soak.Soak.recover(fake)
        launched = any("monkey" in call.args[0] for call in run.call_args_list)
        return fake, fake.rows[-1], launched

    def test_s21_stops_the_vm_side_without_touching_the_terminal(self):
        for listening in ([], [8022]):
            fake, event, launched = self.recover([{"pid": 1, "name": "crosvm_debian"}], listening)
            self.assertFalse(launched)
            self.assertTrue(fake.vm_stopped)
            self.assertTrue(event["needs_owner"])
            self.assertEqual(event["s21"], not listening)
            self.assertTrue((pathlib.Path(event["artifacts"]) / "logcat-terminal.txt").is_file())

    def test_agentd_down_with_ports_up_reopens_nothing(self):
        fake, event, launched = self.recover([{"pid": 1, "name": "crosvm_debian"}], [8022, 8765])
        self.assertFalse(launched)
        self.assertIsNone(fake.vm_stopped)

    def test_resume_after_a_stop_needs_health_and_touches_nothing(self):
        for status, resumed in ((200, True), (None, False)):
            def call(*args, **kwargs):
                if status is None:
                    raise ConnectionResetError("empty reply")
                return status, {}
            fake = SimpleNamespace(vm_stopped="t0", failures=2, first_failure="t", rows=[], agentd=SimpleNamespace(call=call))
            fake.write = fake.rows.append
            with mock.patch.object(soak, "run") as run, mock.patch.object(soak, "adb_shell") as shell:
                soak.Soak.check_resume(fake, {"listening": [8022, 8765]})
            self.assertFalse(run.called or shell.called)
            self.assertEqual(fake.vm_stopped is None, resumed)
            self.assertEqual(bool(fake.rows), resumed)

    def test_failed_probe_touches_nothing(self):
        fake, event, launched = self.recover(None, None)
        self.assertFalse(launched)
        self.assertIsNone(event["vm_up"])
        self.assertTrue(event["needs_owner"])

    def test_probe_is_unknown_unless_complete(self):
        good = ("==ps\n  PID   RSS ELAPSED NAME\n19594 168836 1:00 crosvm_debian\n==tcp\n  sl  local_address rem\n"
                "   0: 0100007F:1F56 00000000:0000 0A 0\n  sl  local_address rem\n==pid\n4558\n==end\n")
        cases = {"complete": ((0, good, ""), [8022]), "timeout": ((-1, "", "timed out after 30 s"), None),
                 "cut short": ((0, good.split("==tcp")[0], ""), None), "no ps header": ((0, good.replace("PID", "X"), ""), None)}
        for name, (result, listening) in cases.items():
            with mock.patch.object(soak, "run", return_value=result):
                probe = soak.Soak.probe(None)
            self.assertEqual(probe["listening"], listening, name)
            self.assertEqual(probe["crosvm"] is None, listening is None, name)

    def test_only_the_debian_vm_counts_as_the_vm(self):
        """Android's own protected VMs (crosvm_tartarus_vm, plain crosvm) without crosvm_debian: the VM is not running."""
        fake, event, launched = self.recover([{"pid": 2, "name": "crosvm_tartarus_vm"}, {"pid": 3, "name": "crosvm"}], [])
        self.assertFalse(event["vm_up"])
        self.assertIsNone(fake.vm_stopped)
        self.assertTrue(launched)

    def test_vm_not_running_reopens_until_the_limit(self):
        fake, event, launched = self.recover([], [])
        self.assertTrue(launched)
        self.assertEqual(event["attempt"], 1)
        fake, event, launched = self.recover([], [], recoveries=4)
        self.assertFalse(launched)
        self.assertTrue(event["needs_owner"])


if __name__ == "__main__":
    unittest.main()
