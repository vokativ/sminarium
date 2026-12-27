"""Tests for agentd-forwarder-fix (the guest-side drop-in for the Terminal app's linux_vm_manager leak, docs/LINUX_VM_MODE.md
"The forwarder leak"). The script runs against a temporary unit directory, a fake systemctl and a fake cgroup directory; nothing
touches the machine's real units. The drop-in's own ExecStart is also run (with a stand-in for linux_vm_manager) to show that the
child it starts has SIGCHLD ignored, which is what makes the kernel reap the guest agent's children.

Run: python3 -m unittest discover -s lab/linux-vm/tests
"""
import os
import pathlib
import shlex
import stat
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent / "agentd" / "agentd-forwarder-fix"
SIGCHLD_BIT = 1 << (17 - 1)

FAKE_SYSTEMCTL = """#!/bin/sh
echo "$*" >> "$FAKE_CALLS"
case "$1" in
  show) echo "${FAKE_MAINPID:-0}" ;;
  list-units) cat "$FAKE_UNITS" 2>/dev/null || true ;;
esac
"""


class ForwarderFixTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(self.tmp.name)
        self.units = root / "units"
        self.units.mkdir()
        self.cgroup = root / "cgroup"
        self.cgroup.mkdir()
        self.calls = root / "calls"
        self.running = root / "running"
        fake = root / "systemctl"
        fake.write_text(FAKE_SYSTEMCTL)
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        self.env = dict(os.environ, FORWARDER_UNIT_DIR=str(self.units), FORWARDER_SYSTEMCTL=str(fake), FORWARDER_CGROUP=str(self.cgroup),
                        FAKE_CALLS=str(self.calls), FAKE_UNITS=str(self.running))
        self.dropin = self.units / "linux_vm_manager.service.d" / "sigchld-ignore.conf"

    def run_script(self, *args, check=True):
        result = subprocess.run(["sh", str(SCRIPT), *args], env=self.env, capture_output=True, text=True, timeout=30)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def calls_made(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_install_writes_the_drop_in_once_and_reloads(self):
        first = self.run_script("install")
        self.assertIn("drop-in written", first.stdout)
        text = self.dropin.read_text()
        self.assertIn("[Service]", text)
        self.assertIn("ExecStart=\nExecStart=/usr/bin/python3", text)  # the empty line clears the unit's own ExecStart first
        self.assertIn("SIG_IGN", text)
        self.assertEqual(stat.S_IMODE(self.dropin.stat().st_mode), 0o644)
        before = self.dropin.read_text()
        second = self.run_script("install")
        self.assertIn("already installed", second.stdout)
        self.assertEqual(self.dropin.read_text(), before)
        self.assertEqual(self.calls_made(), ["daemon-reload", "daemon-reload"])
        self.assertFalse([p for p in self.dropin.parent.iterdir() if p != self.dropin], "no temporary file is left")

    def test_install_never_restarts_the_service(self):
        self.run_script("install")
        self.assertFalse([c for c in self.calls_made() if c.startswith("restart")])

    def test_uninstall_removes_the_file_and_the_empty_directory_and_is_idempotent(self):
        self.run_script("install")
        self.assertIn("drop-in removed", self.run_script("uninstall").stdout)
        self.assertFalse(self.dropin.exists())
        self.assertFalse(self.dropin.parent.exists())
        self.assertIn("not installed", self.run_script("uninstall").stdout)

    def test_uninstall_keeps_a_directory_with_other_drop_ins(self):
        self.run_script("install")
        (self.dropin.parent / "other.conf").write_text("[Service]\n")
        self.run_script("uninstall")
        self.assertTrue((self.dropin.parent / "other.conf").exists())

    def test_check_reports_state_and_exit_codes(self):
        missing = self.run_script("check", check=False)
        self.assertEqual(missing.returncode, 3)  # the cgroup is unreadable here
        self.assertIn("unreadable", missing.stdout)
        (self.cgroup / "pids.current").write_text("347\n")
        (self.cgroup / "pids.max").write_text("4621\n")
        not_installed = self.run_script("check", check=False)
        self.assertEqual(not_installed.returncode, 1)
        self.assertIn("NOT installed", not_installed.stdout)
        self.assertIn("347 of 4621", not_installed.stdout)
        self.assertIn("agentd-forwarder-fix install", not_installed.stderr)
        self.run_script("install")
        installed = self.run_script("check")
        self.assertIn("drop-in: installed", installed.stdout)

    def test_restart_needs_the_drop_in_and_refuses_while_agentd_scopes_run(self):
        refused = self.run_script("restart", check=False)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("not installed", refused.stderr)
        self.run_script("install")
        self.running.write_text("agentd-acp-0123456789abcdef-1.scope loaded active running x\n")
        busy = self.run_script("restart", check=False)
        self.assertEqual(busy.returncode, 4)
        self.assertIn("1 agentd job or ACP session scope", busy.stderr)
        self.assertFalse([c for c in self.calls_made() if c.startswith("restart")])
        forced = self.run_script("restart", "--force")
        self.assertIn("restart of linux_vm_manager.service started", forced.stdout)
        self.assertIn("restart linux_vm_manager.service", self.calls_made())

    def test_restart_when_idle_and_other_scopes_do_not_count(self):
        self.run_script("install")
        self.running.write_text("agentd-acp-probe-0123456789ab.scope loaded active running x\nsession-3.scope loaded active running y\n")
        # A probe scope is an agentd-acp-* scope too: it is short and its connections are not a user's, but it is still agentd work,
        # so the guard is deliberately simple and counts it; only an empty list passes.
        self.assertEqual(self.run_script("restart", check=False).returncode, 4)
        self.running.write_text("")
        self.run_script("restart")
        self.assertIn("restart linux_vm_manager.service", self.calls_made())

    def test_unknown_command_is_usage(self):
        self.assertEqual(self.run_script("frobnicate", check=False).returncode, 2)
        self.assertEqual(self.run_script(check=False).returncode, 2)

    def test_the_drop_ins_exec_start_hands_over_with_sigchld_ignored(self):
        self.run_script("install")
        line = [l for l in self.dropin.read_text().splitlines() if l.startswith("ExecStart=/")][0]
        argv = shlex.split(line.removeprefix("ExecStart="))
        self.assertEqual(argv[:3], ["/usr/bin/python3", "-S", "-c"])
        standin = pathlib.Path(self.tmp.name) / "standin"
        # Not a shell script: bash installs its own SIGCHLD handler when it runs one, which would hide what it was handed.
        standin.write_text('#!/usr/bin/python3\nprint([l for l in open("/proc/self/status") if l.startswith("SigIgn")][0])\n')
        standin.chmod(0o755)
        argv[3] = argv[3].replace("/usr/bin/linux_vm_manager", str(standin))
        out = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        mask = int(out.stdout.split()[1], 16)
        self.assertTrue(mask & SIGCHLD_BIT, out.stdout)

    def test_a_child_of_a_process_started_that_way_leaves_no_zombie(self):
        """The leak itself, in miniature: a parent that starts children and never waits (as linux_vm_manager does), once with
        the drop-in's SIGCHLD setting and once without."""
        code = ("import os,subprocess,time;"
                "kids=[subprocess.Popen(['/bin/true']) for _ in range(20)];time.sleep(0.5)\n"
                "def zom(p):\n"
                " try: f=open('/proc/%s/stat'%p).read().rpartition(')')[2].split()\n"
                " except OSError: return False\n"
                " return f[0]=='Z' and f[1]==str(os.getpid())\n"
                "print(sum(1 for p in os.listdir('/proc') if p.isdigit() and zom(p)))")
        plain = subprocess.run(["python3", "-c", code], capture_output=True, text=True, timeout=30)
        ignoring = subprocess.run(["python3", "-c", "import signal;signal.signal(signal.SIGCHLD,signal.SIG_IGN);" + code],
                                  capture_output=True, text=True, timeout=30)
        self.assertEqual(plain.stdout.strip(), "20", plain.stderr)
        self.assertEqual(ignoring.stdout.strip(), "0", ignoring.stderr)


if __name__ == "__main__":
    unittest.main()
