"""Regression for the escape of the workstation launcher's units from scripts/wscheck's per-target containment.

agentd starts every ACP adapter in a `systemd-run --scope` of its own with a minimal environment, so the adapter and what it spawns
(here an environment-cleared `setsid sleep`, as the fake agent's `spawn_escapes` does) are in a cgroup that is not the target's wscheck
scope and carry no WSCHECK_RUN marker. If the launcher is killed before it stops its scopes (the target is killed, the launcher's own shutdown
takes longer than wscheck waits), nothing but the unit's name says whose it is: workstation_agentd.owned_tag() puts the wscheck run and target
into it (agentd-wsc<pid>x<ticks>x<index>x<tag>-...) and scripts/wscheck stops those units after the target's own scope.

Run: python3 -m unittest discover -s lab/client/tests -p test_wscheck_nested_scopes.py
"""
import fnmatch
import importlib.machinery
import importlib.util
import os
import pathlib
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE))
import workstation_agentd  # noqa: E402


def load_wscheck():
    loader = importlib.machinery.SourceFileLoader("wscheck_nested", str(REPO / "scripts" / "wscheck"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("wscheck_nested", loader))
    loader.exec_module(module)
    return module


ws = load_wscheck()
needs_scopes = unittest.skipUnless(ws.scopes_available(), "systemd-run --user --scope is not available here")


def wait_until(predicate, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return bool(predicate())


class OwnedTagTest(unittest.TestCase):
    def test_a_marker_puts_the_wscheck_run_and_target_into_the_tag(self):
        self.assertEqual(workstation_agentd.owned_tag("12:345:6", {}).rsplit("x", 1)[0], "wsc12x345x6")
        self.assertRegex(workstation_agentd.owned_tag("12:345:6", {}), r"wsc12x345x6x[0-9a-f]{4}")
        self.assertEqual(workstation_agentd.owned_tag("12:345:6", {"WORKSTATION_AGENTD_TAG": "ws1234abcd"}), "wsc12x345x6xws1234abcd")  # a restart keeps its tag

    def test_the_marker_is_read_from_the_environment(self):
        self.assertEqual(workstation_agentd.owned_tag(None, {"WSCHECK_RUN": "7:8:9", "WORKSTATION_AGENTD_TAG": "t"}), "wsc7x8x9xt")

    def test_without_a_marker_the_tag_is_what_it_was(self):
        self.assertEqual(workstation_agentd.owned_tag(None, {"WORKSTATION_AGENTD_TAG": "ws1234abcd"}), "ws1234abcd")
        self.assertRegex(workstation_agentd.owned_tag(None, {}), r"ws[0-9a-f]{8}")
        for bad in ("", "1:2", "1:2:3:4", "a:b:c", "1:2:3\n", "-1:2:3"):
            self.assertRegex(workstation_agentd.owned_tag(bad, {}), r"ws[0-9a-f]{8}", repr(bad))

    def test_every_unit_kind_gets_a_name_that_wscheck_finds_for_its_own_target_only(self):
        tag = workstation_agentd.owned_tag("12:345:6", {})
        with mock.patch.object(workstation_agentd, "TAG", tag):
            names = [workstation_agentd.tag_unit(f"agentd-{kind}-0123456789ab.scope") for kind in ("job", "probe", "acp")]
            names.append(workstation_agentd.tag_unit("--unit=agentd-acp-probe-0123456789ab.scope").removeprefix("--unit="))
        for name in names:
            self.assertTrue(name.startswith(f"agentd-{tag}-"), name)
            self.assertEqual(ws._NESTED_NAME.fullmatch(name).groups(), ("12", "345", "6"), name)
            self.assertTrue(fnmatch.fnmatchcase(name, ws.nested_pattern((12, 345), 6)), name)
            self.assertTrue(fnmatch.fnmatchcase(name, ws.nested_pattern((12, 345))), name)
            for other in ((12, 345), 60), ((12, 346), 6), ((13, 345), 6), ((2, 345), 6):
                self.assertFalse(fnmatch.fnmatchcase(name, ws.nested_pattern(*other)), (name, other))

    def test_systemd_run_gets_the_marker_in_its_environment_and_nothing_else_does(self):
        run = ["systemd-run", "--scope", "--unit=agentd-acp-0123456789abcdef-1.scope", "--", "env", "A=1", "adapter"]
        with mock.patch.dict(os.environ, {"WSCHECK_RUN": "12:345:6"}):
            _, env = workstation_agentd.systemd_user(list(run), {"HOME": "/h", "PATH": "/usr/bin"})
            self.assertEqual(env["WSCHECK_RUN"], "12:345:6")
            self.assertEqual(env["HOME"], "/h")
            self.assertNotIn("WSCHECK_RUN", workstation_agentd.systemd_user(["systemctl", "stop", "x"], {"HOME": "/h"})[1])
            self.assertIsNone(workstation_agentd.systemd_user(list(run), None)[1])  # inherits this process's environment, marker included
        with mock.patch.dict(os.environ):
            os.environ.pop("WSCHECK_RUN", None)
            self.assertNotIn("WSCHECK_RUN", workstation_agentd.systemd_user(list(run), {"HOME": "/h"})[1])


# Run as a wscheck target. Starts the real launcher with an adapter command that leaves an environment-cleared setsid sleep behind, makes an
# ACP session so that adapter runs, then kills the launcher (SIGKILL: it cannot stop its scopes) and writes its ready file.
DRIVER = r"""
import http.client, json, os, shlex, signal, subprocess, sys, time
root, seconds, ready, launcher_path, fake_agent = sys.argv[1:6]
os.makedirs(root + "/config", exist_ok=True)
token = "t" * 32
open(root + "/config/token", "w").write(token + "\n")
command = "sh -c " + shlex.quote("env -i setsid sleep " + seconds + ' >/dev/null 2>&1 & exec "$0" "$@"') + " " + shlex.quote(sys.executable) + " " + shlex.quote(fake_agent)
launcher = subprocess.Popen([sys.executable, launcher_path, root], stdout=subprocess.PIPE, text=True, start_new_session=True,
                            env=dict(os.environ, AGENTD_TEST_ACP_CMD=command))
words = launcher.stdout.readline().split()
port, units = int(words[2]), words[4]

def call(method, path, body=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    connection.request(method, path, None if body is None else json.dumps(body), {"Authorization": "Bearer " + token})
    reply = connection.getresponse()
    return reply.status, json.loads(reply.read())

status, made = call("POST", "/v1/acp/sessions", {"harness": "test-acp"})
assert status == 201, (status, made)
end = time.monotonic() + 30
while call("GET", "/v1/acp/sessions/" + made["id"])[1]["state"] != "idle":
    assert time.monotonic() < end, "the session never became idle"
    time.sleep(0.1)
os.kill(launcher.pid, signal.SIGKILL)
launcher.wait()
with open(ready + ".tmp", "w") as out:
    json.dump({"launcher": launcher.pid, "units": units, "session": made["id"]}, out)
os.rename(ready + ".tmp", ready)
if len(sys.argv) > 6:
    time.sleep(600)
"""


def sleepers(seconds):
    """Pids of every `sleep <seconds>` on the machine (exact argv), whatever their environment, session or cgroup."""
    found = []
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                with open(f"/proc/{entry}/cmdline", "rb") as f:
                    if f.read() == f"sleep\0{seconds}\0".encode():
                        found.append(int(entry))
            except OSError:
                pass
    return [pid for pid in found if ws.process_alive(pid)]


@needs_scopes
class KilledLauncherTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        (self.dir / "logs").mkdir()
        self.seconds = 7000 + secrets.randbelow(2000)  # nothing else on the machine runs `sleep <this>`
        self.runner = ws.Runner(dict(os.environ), self.dir / "logs", timeout=120, repo=REPO, grace=1.0, scopes=True)
        self.addCleanup(self.last_resort)
        self.bystanders = []

    def last_resort(self):
        for pid in sleepers(self.seconds):
            os.kill(pid, signal.SIGKILL)
        ws.contain_nested(self.runner.run_key, None, 1.0)
        for unit, child in self.bystanders:
            child.kill()
            child.wait()
            ws.contain_scopes([unit], 1.0)

    def bystander(self, unit):
        """A `sleep 600` in a scope of another name that neither carries this run's marker nor lives in its scope: wscheck must leave it alone."""
        child = subprocess.Popen(ws.scope_argv(unit, ["env", "-i", shutil.which("sleep"), "600"]), start_new_session=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.bystanders.append((unit, child))
        self.assertTrue(wait_until(lambda: child.pid in ws.scope_members(unit)), f"{unit} never got its process")
        return child

    def target(self, linger):
        argv = [sys.executable, "-c", DRIVER, str(self.dir / "agentd"), str(self.seconds), str(self.dir / "ready"),
                str(HERE / "workstation_agentd.py"), str(HERE / "fake_acp_agent.py")]
        return ws.Target("killed-launcher", argv + (["linger"] if linger else []), "step")

    def run_in_thread(self, target):
        outcomes = []
        thread = threading.Thread(target=lambda: outcomes.append(self.runner.run_target(target)))
        thread.start()
        self.addCleanup(thread.join, 60)
        return thread, outcomes

    def leftover(self, target):
        """The state the dead launcher left, checked while the target still runs or has just ended: (the sleeper's pid, the launcher's units)."""
        ready = self.dir / "ready"
        self.assertTrue(wait_until(ready.exists, 60), "the driver never got to the point of killing the launcher")
        pids = sleepers(self.seconds)
        self.assertEqual(len(pids), 1, f"expected one environment-cleared sleeper: {pids}")
        (pid,) = pids
        self.assertIsNone(ws.read_marker(pid), "the sleeper must carry no WSCHECK_RUN (that is the case under test)")
        self.assertNotIn(pid, ws.scope_members(self.runner.unit(target)), "the sleeper must be outside the target's scope")
        units = ws.nested_units(self.runner.run_key, self.runner.target_index(target))
        sessions = [u for u in units if "-acp-" in u and "-probe-" not in u]
        self.assertEqual(len(sessions), 1, units)
        self.assertRegex(sessions[0], rf"agentd-wsc{self.runner.run_id.replace(':', 'x')}x0x[0-9a-f]{{4}}-acp-[0-9a-f]{{16}}-1")
        self.assertIn(pid, ws.scope_members(sessions[0]))
        return pid, units

    def assert_gone(self, pid, units, bystander):
        self.assertTrue(wait_until(lambda: not ws.process_alive(pid)), f"the sleeper (pid {pid}) survived")
        self.assertEqual(sleepers(self.seconds), [])
        self.assertEqual(ws.nested_units(self.runner.run_key), [], "a unit of the dead launcher is still loaded")
        for unit in units:
            self.assertEqual(ws.scope_members(unit), [])
        self.assertIsNone(bystander.poll(), "a unit with another name must not be touched")

    def test_after_an_interrupt(self):
        bystander = self.bystander(f"agentd-ws{secrets.token_hex(4)}-acp-0123456789abcdef-1")
        target = self.target(linger=True)
        thread, outcomes = self.run_in_thread(target)
        pid, units = self.leftover(target)
        self.runner.kill_all()
        thread.join(60)
        self.assertEqual((self.runner.survivors, outcomes[0].result), ([], "CANCELLED"))
        self.assert_gone(pid, units, bystander)

    def test_after_a_target_that_passes(self):
        """Same cleanup as after a timeout (one `finally`): the launcher's unit and its sleeper are there when it begins, gone when it ends,
        and the target still passes: nothing survived."""
        bystander = self.bystander(f"agentd-ws{secrets.token_hex(4)}-acp-0123456789abcdef-1")
        target = self.target(linger=False)
        seen = []
        real = ws.contain_nested

        def spy(run_key, index=None, grace=ws.KILL_GRACE):
            seen.append((ws.nested_units(run_key, index), sleepers(self.seconds)))  # what the cleanup finds before it acts
            return real(run_key, index, grace)

        with mock.patch.object(ws, "contain_nested", spy):
            outcome = self.runner.run_target(target)
        self.assertEqual((outcome.result, outcome.note), ("PASS", ""), outcome.log and pathlib.Path(outcome.log).read_text())
        (units, pids), = seen
        self.assertEqual(len(pids), 1, "the sleeper was there when the cleanup began")
        self.assertEqual(len([u for u in units if "-acp-" in u]), 1, units)
        self.assertTrue(wait_until(lambda: not ws.process_alive(pids[0])))
        self.assert_gone(pids[0], units, bystander)


if __name__ == "__main__":
    unittest.main()
