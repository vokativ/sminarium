"""Round 4, slice 4 (docs/reviews/ACP_REVIEW_TRIAGE.md "Round 4"): the Linux broker's directory ownership, the LAN guard at import, fork and
steering, the one-shot adapter's stdin, the outgoing frame cap, and the import capture budget. Run: python3 -m unittest discover -s lab/linux-vm/agentd/tests
"""
import base64
import json
import os
import pathlib
import queue
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))  # acp_broker, when this file runs alone (scripts/wscheck)
import acp_broker  # noqa: E402
import test_acp  # noqa: E402
from test_acp import CLIENT, Env, PipeHost, PipeLauncher, wait_until, host_events  # noqa: E402
import test_agentd  # noqa: E402


class Recorder:
    """os.chown/os.fchown/os.fchmod seen in order, still performed (the files belong to the test user already)."""

    def __init__(self):
        self.calls = []
        self.real = {name: getattr(os, name) for name in ("chown", "fchown", "fchmod")}

    def __enter__(self):
        recorder = self

        def chown(path, uid, gid, *, dir_fd=None, follow_symlinks=True):
            recorder.calls.append(("chown", str(path), follow_symlinks))
            return recorder.real["chown"](path, uid, gid, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

        def fchown(fd, uid, gid):
            recorder.calls.append(("fchown", os.readlink(f"/proc/self/fd/{fd}")))
            return recorder.real["fchown"](fd, uid, gid)

        def fchmod(fd, mode):
            recorder.calls.append(("fchmod", os.readlink(f"/proc/self/fd/{fd}"), mode))
            return recorder.real["fchmod"](fd, mode)
        self.patches = [mock.patch.object(os, "chown", chown), mock.patch.object(os, "fchown", fchown), mock.patch.object(os, "fchmod", fchmod)]
        for patch in self.patches:
            patch.start()
        return self

    def __exit__(self, *exc):
        for patch in self.patches:
            patch.stop()


def make_tree(root):
    (root / "a" / "b").mkdir(parents=True)
    (root / "a" / "b" / "deep.txt").write_text("x")
    (root / "a" / "mid.txt").write_text("x")
    (root / "top.txt").write_text("x")


class TreeOwnershipTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name) / "work"
        self.root.mkdir()

    def test_children_are_owned_before_their_directory_and_the_root_is_last_and_opened_only_then(self):
        make_tree(self.root)
        os.chmod(self.root, 0o700)
        with Recorder() as seen:
            acp_broker.chown_tree_bottom_up(self.root, os.getuid(), os.getgid(), 0o755)
        files = {os.path.basename(c[1]): i for i, c in enumerate(seen.calls) if c[0] == "chown"}
        self.assertEqual(set(files), {"deep.txt", "mid.txt", "top.txt"})
        order = [call for call in seen.calls if call[0] in ("fchown", "fchmod")]
        self.assertEqual([c[0] for c in order][-2:], ["fchown", "fchmod"])  # the root: owned, then opened
        self.assertEqual(order[-1][1:], (str(self.root), 0o755))
        deep = [i for i, c in enumerate(seen.calls) if c[0] == "fchown" and c[1].endswith("/a/b")]
        mid = [i for i, c in enumerate(seen.calls) if c[0] == "fchown" and c[1].endswith("/work/a")]
        root = [i for i, c in enumerate(seen.calls) if c[0] == "fchown" and c[1] == str(self.root)]
        self.assertTrue(deep and mid and root)
        self.assertLess(deep[0], mid[0])
        self.assertLess(mid[0], root[0])
        self.assertEqual(root[0], max(i for i, c in enumerate(seen.calls) if c[0] in ("chown", "fchown")))  # nothing is owned after the root
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o755)
        self.assertTrue(all(call[2] is False for call in seen.calls if call[0] == "chown"))  # never follows a link

    def test_a_directory_replaced_by_a_link_is_not_followed(self):
        outside = pathlib.Path(self.tmp.name) / "outside"
        outside.mkdir()
        (outside / "secret").write_text("x")
        make_tree(self.root)
        os.chmod(self.root, 0o700)
        real_open = os.open

        def swapping(path, flags, *args, **kwargs):
            if path == "b" and not (self.root / "a" / "swapped").exists():  # the user, who owns "a" by now, swaps "b" for a link
                import shutil
                shutil.rmtree(self.root / "a" / "b")
                os.symlink(outside, self.root / "a" / "b")
                (self.root / "a" / "swapped").write_text("")
            return real_open(path, flags, *args, **kwargs)
        with Recorder() as seen, mock.patch.object(os, "open", swapping):
            with self.assertRaises(OSError):
                acp_broker.chown_tree_bottom_up(self.root, os.getuid(), os.getgid(), 0o755)
        self.assertFalse(any(str(outside) in str(call[1]) for call in seen.calls))  # nothing outside was touched
        self.assertNotEqual(stat.S_IMODE(self.root.stat().st_mode), 0o755)  # the root was never opened

    def test_the_session_work_tree_is_closed_until_the_files_are_owned(self):
        env = Env(self)
        seen = {}
        real = acp_broker.chown_tree_bottom_up

        def watching(root, uid, gid, mode):
            seen["before"] = stat.S_IMODE(os.stat(root).st_mode)
            real(root, uid, gid, mode)
            seen["after"] = stat.S_IMODE(os.stat(root).st_mode)
        with mock.patch.object(acp_broker, "chown_tree_bottom_up", watching):
            sid = env.create(files={"a/b.txt": base64.b64encode(b"hi").decode()})
        self.assertEqual((seen["before"], seen["after"]), (0o700, 0o755))
        self.assertEqual((env.state / "acp-work" / sid / "a" / "b.txt").read_bytes(), b"hi")

    def test_the_older_job_path_does_the_same(self):
        seen = {}
        real = acp_broker.chown_tree_bottom_up

        def watching(root, uid, gid, mode):
            seen["before"] = stat.S_IMODE(os.stat(root).st_mode)
            real(root, uid, gid, mode)
            seen["after"] = stat.S_IMODE(os.stat(root).st_mode)
        agentd = test_agentd.agentd
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agentd, "JOBS", pathlib.Path(tmp)), \
                mock.patch.object(agentd, "user_ids", lambda: (os.getuid(), os.getgid(), tmp)), \
                mock.patch.object(agentd, "jobs", {}), mock.patch.object(agentd, "work_queue", queue.Queue()), \
                mock.patch.object(agentd.acp_broker, "chown_tree_bottom_up", watching):
            job_id = agentd.create_job({"harness": "agy", "prompt": "p", "files": {"d/x": base64.b64encode(b"1").decode()}})
            self.assertEqual((pathlib.Path(tmp) / job_id / "work" / "d" / "x").read_bytes(), b"1")
        self.assertEqual((seen["before"], seen["after"]), (0o700, 0o755))


class GuardTest(unittest.TestCase):
    """S4-03: with the guard rule against it, an import, a fork and a steering message reach no adapter."""

    def env(self, **limits):
        env = Env(self, **limits)
        env.launcher.caps["sessionCapabilities"]["list"] = {}
        env.launcher.caps["sessionCapabilities"]["fork"] = {}
        env.launcher.init["_meta"] = {"steering": {"supported": True}}
        return env

    @staticmethod
    def block(env):
        env.broker.host.blocked = "block_lan is on and the guard is not confirmed"

    def test_import_is_refused_before_any_adapter_starts(self):
        env = self.env()
        self.block(env)
        before = len(env.launcher.procs)
        status, body = env.api("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "h-1"})
        self.assertEqual((status, body["code"]), (503, "guard_not_active"))
        self.assertEqual(len(env.launcher.procs), before)
        self.assertEqual(env.launcher.loaded, [])
        self.assertFalse(env.broker.op_active)
        self.assertEqual(env.ok("GET", "/v1/acp/sessions")["sessions"], [])

    def test_fork_is_refused_before_any_adapter_starts(self):
        env = Env(self, unstable=("fork",))
        env.launcher.caps["sessionCapabilities"]["fork"] = {}
        sid = env.create()
        env.close_session(sid)
        self.block(env)
        before = len(env.launcher.procs)
        status, body = env.api("POST", f"/v1/acp/sessions/{sid}/fork", {}, f"client={CLIENT}")
        self.assertEqual((status, body["code"]), (503, "guard_not_active"))
        self.assertEqual(len(env.launcher.procs), before)
        self.assertEqual(env.launcher.forks, [])

    def test_the_guard_going_down_between_steps_stops_the_load(self):
        env = self.env()
        real = env.broker.guard_problem
        calls = []

        def flipping():
            calls.append(1)
            return real() if len(calls) < 3 else acp_broker.ApiError(503, "guard_not_active", "down")
        with mock.patch.object(env.broker, "guard_problem", flipping):
            status, body = env.api("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "h-1"})
        self.assertNotEqual(status, 201)
        self.assertEqual(env.launcher.loaded, [])  # session/load never went out

    def test_steering_is_refused_and_nothing_reaches_the_adapter(self):
        env = self.env()
        sid = env.create()
        proc, _ = env.start_turn(sid)
        self.block(env)
        frame = {"jsonrpc": "2.0", "id": "st1", "method": "_session/steering", "params": {"prompt": [{"type": "text", "text": "more"}]}}
        status, body = env.api("POST", f"/v1/acp/sessions/{sid}/rpc", frame, f"client={CLIENT}")
        self.assertEqual((status, body["code"]), (503, "guard_not_active"))
        self.assertEqual([r for r in proc.requests if r.get("method") == "_session/steering"], [])

    def test_reads_and_listing_stay_available(self):
        env = self.env()
        sid = env.create()
        self.block(env)
        self.assertEqual(env.snap(sid)["id"], sid)
        env.ok("GET", "/v1/acp/harness-sessions", query="harness=test-acp")


STUCK_ADAPTER = r'''
import json, signal, sys, time
%(prelude)s
def send(frame):
    sys.stdout.write(json.dumps(frame) + "\n")
    sys.stdout.flush()
for line in sys.stdin:
    frame = json.loads(line)
    method = frame.get("method")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": frame["id"], "result": {"protocolVersion": 1, "authMethods": [],
              "agentCapabilities": {"loadSession": True, "sessionCapabilities": {"list": {}}}}})
    elif method == "session/list":
        send({"jsonrpc": "2.0", "id": frame["id"], "result": {"sessions": []}})
    if method == %(trigger)r:
        for n in range(%(count)d):  # requests with long ids: every refusal we must send back carries the id, so the replies fill the pipe
            send({"jsonrpc": "2.0", "id": "x" * %(size)d + str(n), "method": "vendor/unknown", "params": {}})
        break
time.sleep(600)  # and stdin is never read again
'''


class StuckLauncher(PipeLauncher):
    def __init__(self, host, count, size, trigger, ignore_term=False):
        PipeLauncher.__init__(self, host)
        self.script = STUCK_ADAPTER % {"count": count, "size": size, "trigger": trigger,
                                       "prelude": "signal.signal(signal.SIGTERM, signal.SIG_IGN)  # only SIGKILL ends it" if ignore_term else ""}

    def start(self, spec):
        process = self.host.subprocess.Popen([sys.executable, "-c", self.script], stdin=self.host.subprocess.PIPE,
                                             stdout=self.host.subprocess.PIPE, stderr=self.host.subprocess.PIPE,
                                             start_new_session=True, bufsize=64 * 1024, cwd=spec.cwd)
        self.host.groups[spec.unit] = process
        self.processes.append(process)
        return acp_broker.ScopeAdapter(process, spec.unit, self.host)


class OneShotPipeTest(unittest.TestCase):
    """S4-04: a one-shot adapter that stops reading its stdin, over real pipes."""

    def test_a_step_sent_while_the_pipe_is_full_ends_at_the_deadline_and_the_adapter_is_stopped(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # the adapter answers initialize, then sends requests whose refusals (they carry the id back) are far bigger than a pipe, and reads no more
        launcher = StuckLauncher(PipeHost(tmp.name), count=3, size=300_000, trigger="initialize")
        self.addCleanup(launcher.kill_all)
        env = Env(self, launcher=launcher, term_grace=0.3)
        gate, finished, result = threading.Event(), threading.Event(), {}
        deadline = []

        def steps(init, ask):
            gate.wait(10)  # the next step goes out only now, while the refusals are stuck in the pipe
            deadline.append(time.monotonic() + 1.5)
            return [("session/load", {"sessionId": "h-1", "cwd": tmp.name, "mcpServers": []})]

        def run():
            result["done"] = env.broker.one_shot("test-acp", ["adapter"], steps, expired=lambda: bool(deadline) and time.monotonic() >= deadline[0])
            finished.set()
        threading.Thread(target=run, daemon=True).start()
        wait_until(lambda: launcher.processes, 5, "the one-shot adapter")
        time.sleep(1.0)  # the refusals fill the pipe
        gate.set()
        self.assertTrue(finished.wait(15), "the one-shot must end at its deadline although the adapter's stdin is full")
        self.assertEqual(result["done"].answers, [None])
        wait_until(lambda: launcher.processes[0].poll() is not None, 5, "the adapter to be stopped")
        self.assertTrue(result["done"].contained)


class FloodTest(unittest.TestCase):
    """S4-05: an adapter that does not read and makes more replies owed than the cap allows is terminated."""

    def test_an_unknown_method_flood_against_a_non_reading_adapter_is_bounded_and_ends_it(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        host = PipeHost(tmp.name)
        launcher = StuckLauncher(host, count=2000, size=4000, trigger="initialize")
        self.addCleanup(launcher.kill_all)
        env = Env(self, launcher=launcher, term_grace=0.3)
        peak = [0]
        real = acp_broker.Broker.deliver

        def watching(broker, adapter, frame):
            real(broker, adapter, frame)
            peak[0] = max(peak[0], adapter.queued_frames)
        with mock.patch.object(acp_broker.Broker, "deliver", watching):
            sid = env.ok("POST", "/v1/acp/sessions", {"harness": "test-acp"}, status=201)["id"]
            wait_until(lambda: launcher.processes, 5, "the adapter")
            wait_until(lambda: launcher.processes[0].poll() is not None, 20, "the flooding adapter to be terminated")
        self.assertLessEqual(peak[0], acp_broker.QUEUE_FRAMES)
        self.assertIn(env.snap(sid)["state"], ("parked", "error", "closed", "failed"))

    def test_every_frame_goes_through_the_one_cap(self):
        env = Env(self)
        sid = env.create()
        adapter = env.broker.sessions[sid].lc.live_adapter
        adapter.proc.blocked.set()  # does not read
        terminated = threading.Event()
        adapter.proc.terminate = terminated.set
        for n in range(acp_broker.QUEUE_FRAMES + 5):
            env.broker.deliver(adapter, {"jsonrpc": "2.0", "id": n, "result": {}})
        self.assertLessEqual(adapter.queued_frames, acp_broker.QUEUE_FRAMES)
        self.assertTrue(terminated.wait(2))
        adapter.proc.blocked.clear()


class SingleFrameByteBoundTest(unittest.TestCase):
    """R5-4-09: the byte cap holds for the first frame into an empty queue as well (FloodTest above counts frames only): a frame larger than
    QUEUE_BYTES is never queued, in a session (deliver) and in a one-shot (send), and ends the adapter through the same stop."""

    def adapter_that_does_not_read(self, env):
        sid = env.create()
        adapter = env.broker.sessions[sid].lc.live_adapter
        terminated = threading.Event()
        adapter.proc.terminate = terminated.set
        return sid, adapter, terminated

    def test_a_session_frame_over_the_cap_is_not_queued_on_an_empty_queue_and_stops_the_adapter(self):
        env = Env(self)
        _, adapter, terminated = self.adapter_that_does_not_read(env)
        self.assertEqual((adapter.queued_frames, adapter.queued_bytes), (0, 0))
        env.broker.deliver(adapter, {"jsonrpc": "2.0", "id": 1, "result": {"pad": "x" * acp_broker.QUEUE_BYTES}})
        self.assertEqual((adapter.queued_frames, adapter.queued_bytes, adapter.overflowed), (0, 0, True))
        self.assertTrue(terminated.wait(2), "the adapter is stopped through the overflow path")

    def test_frames_under_the_cap_are_queued_and_together_over_it_stop_the_adapter(self):
        env = Env(self)
        _, adapter, terminated = self.adapter_that_does_not_read(env)
        adapter.proc.blocked.set()  # does not read: the frames stay counted
        self.addCleanup(adapter.proc.blocked.clear)
        half = {"jsonrpc": "2.0", "id": 1, "result": {"pad": "x" * (acp_broker.QUEUE_BYTES // 2 - 100)}}
        env.broker.deliver(adapter, half)
        self.assertFalse(adapter.overflowed)
        self.assertGreater(adapter.queued_bytes, acp_broker.QUEUE_BYTES // 2 - 100)
        env.broker.deliver(adapter, dict(half, id=2, result={"pad": "x" * (acp_broker.QUEUE_BYTES // 2 + 1000)}))
        self.assertTrue(adapter.overflowed)
        self.assertTrue(terminated.wait(2))

    def test_a_prompt_that_can_never_be_queued_is_refused_before_it_is_accepted(self):
        env = Env(self)
        sid = env.create()
        proc = env.proc(sid)
        frame = {"jsonrpc": "2.0", "id": "big1", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x" * acp_broker.QUEUE_BYTES}]}}
        status, body = env.api("POST", f"/v1/acp/sessions/{sid}/rpc", frame, f"client={CLIENT}")
        self.assertEqual((status, body["code"]), (413, "too_large"))
        self.assertEqual([r for r in proc.requests if r.get("method") == "session/prompt"], [])
        self.assertEqual(env.snap(sid)["state"], "idle")

    def test_a_one_shot_frame_over_the_cap_ends_the_one_shot_and_stops_the_adapter(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        launcher = StuckLauncher(PipeHost(tmp.name), count=0, size=1, trigger="never")  # answers initialize, then reads on
        self.addCleanup(launcher.kill_all)
        env = Env(self, launcher=launcher, term_grace=0.3)
        finished, result = threading.Event(), {}

        def steps(init, ask):
            return [("session/load", {"sessionId": "h-1", "cwd": tmp.name, "mcpServers": [], "pad": "x" * acp_broker.QUEUE_BYTES})]

        def run():
            result["done"] = env.broker.one_shot("test-acp", ["adapter"], steps, expired=lambda: False)
            finished.set()
        threading.Thread(target=run, daemon=True).start()
        self.assertTrue(finished.wait(10), "the frame is refused at send(); nothing waits for an answer to it")
        self.assertEqual(result["done"].answers, [None])
        wait_until(lambda: launcher.processes[0].poll() is not None, 5, "the adapter to be stopped")


class PromptEnvelopeAdmissionTest(unittest.TestCase):
    """FC6-1-02: a prompt is admitted by the size of the frame the adapter will really be sent (jsonrpc envelope, call id, session id, newline),
    not by an estimate: a prompt that does not fit gets 413 before anything is recorded, one that fits exactly is sent, and neither stops the
    adapter. The tests build the frame themselves, the way JSON puts it on the wire."""

    LONG_ID = "\U0001F600" * acp_broker.HARNESS_ID_LIMIT  # 512 characters, 4 bytes each in UTF-8

    @staticmethod
    def wire_size(call_id, session_id, pad):
        frame = {"jsonrpc": "2.0", "id": call_id, "method": "session/prompt",
                 "params": {"prompt": [{"type": "text", "text": "x" * pad}], "sessionId": session_id}}
        return len((json.dumps(frame, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8"))

    def prompt(self, env, sid, pad, request_id):
        frame = {"jsonrpc": "2.0", "id": request_id, "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "x" * pad}]}}
        return env.api("POST", f"/v1/acp/sessions/{sid}/rpc", frame, f"client={CLIENT}")

    def untouched(self, env, sid, proc, events, adapter):
        self.assertEqual(len(env.all(sid)), events, "nothing was recorded for the refused prompt")
        self.assertEqual(env.snap(sid)["state"], "idle")
        self.assertEqual(proc.prompts(), [])
        self.assertEqual((adapter.overflowed, proc.exit_event.is_set(), proc.signals), (False, False, []), "the adapter was not stopped")

    def test_a_multibyte_long_session_id_makes_the_cap_exact_one_byte_over_is_413_and_an_exact_fit_is_sent(self):
        env = Env(self)
        sid = env.create()
        session = env.broker.sessions[sid]
        session.acp["session_id"] = self.LONG_ID
        adapter, proc = session.lc.live_adapter, env.proc(sid)
        fit = acp_broker.QUEUE_BYTES - self.wire_size(adapter.next_id, self.LONG_ID, 0)
        self.assertEqual(self.wire_size(adapter.next_id, self.LONG_ID, fit), acp_broker.QUEUE_BYTES)
        events = len(env.all(sid))
        status, body = self.prompt(env, sid, fit + 1, "over")
        self.assertEqual((status, body["code"]), (413, "too_large"))
        self.untouched(env, sid, proc, events, adapter)
        status, body = self.prompt(env, sid, fit, "fits")
        self.assertEqual((status, body["accepted"]), (202, True))
        [sent] = wait_until(lambda: proc.prompts() or None, 10, "the exactly fitting prompt at the adapter")
        self.assertEqual((sent["params"]["sessionId"], len(sent["params"]["prompt"][0]["text"])), (self.LONG_ID, fit))
        self.assertEqual((adapter.overflowed, proc.exit_event.is_set(), proc.signals), (False, False, []))

    def test_a_prompt_that_waits_behind_a_turn_is_measured_with_the_worst_session_and_call_id(self):
        """It is sent later, to an adapter whose call id and (after a revival) session id are not known now: the widest ones are counted."""
        env = Env(self)
        sid = env.create()
        session = env.broker.sessions[sid]
        adapter = session.lc.live_adapter
        proc, first = env.start_turn(sid, text="first", request_id="p1")
        worst_id = "\x00" * acp_broker.HARNESS_ID_LIMIT  # a control character is the longest a character can be in JSON: \u0000
        fit = acp_broker.QUEUE_BYTES - self.wire_size(2 ** 63 - 1, worst_id, 0)
        events = len(env.all(sid))
        status, body = self.prompt(env, sid, fit + 1, "over")
        self.assertEqual((status, body["code"]), (413, "too_large"))
        self.assertEqual((len(env.all(sid)), env.snap(sid)["send_next"], adapter.overflowed, proc.exit_event.is_set()), (events, [], False, False))
        status, body = self.prompt(env, sid, fit, "fits")
        self.assertEqual((status, body["queued"]), (202, True))
        proc.reply(first, {"stopReason": "end_turn"})
        [_, second] = wait_until(lambda: len(proc.prompts()) == 2 and proc.prompts(), 10, "the queued prompt at the adapter")
        self.assertEqual(len(second["params"]["prompt"][0]["text"]), fit)
        self.assertEqual((adapter.overflowed, proc.exit_event.is_set(), proc.signals), (False, False, []))

    def test_a_session_id_over_the_limit_in_a_session_new_answer_is_not_adopted(self):
        """The bound above holds because no adapter id is longer than HARNESS_ID_LIMIT characters: session/new's is checked like import's and fork's."""
        env = Env(self)
        launcher = env.launcher
        original = launcher.start

        def start(spec):
            proc = original(spec)
            proc.auto["session/new"] = lambda frame: ("result", {"sessionId": "i" * (acp_broker.HARNESS_ID_LIMIT + 1)})
            return proc
        launcher.start = start
        sid = env.create(ready=False)
        snap = env.wait_state(sid, "failed")
        self.assertEqual(snap["error"]["code"], "adapter_start_failed")


class UnconfirmableHost(PipeHost):
    """A host whose scope stop kills but never confirms (what a scope that stays in `deactivating` looks like)."""

    def stop_scope(self, unit, wait=None):
        PipeHost.stop_scope(self, unit, wait)
        return False


class FloodIgnoringTermTest(unittest.TestCase):
    """FC4-2-02: the overflow is a stop through the lifecycle, so an adapter that ignores SIGTERM and does not read stdin is killed
    after the grace and confirmed, or quarantined; it is never left running."""

    def flood(self, host_class):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        host = host_class(tmp.name)
        launcher = StuckLauncher(host, count=2000, size=4000, trigger="initialize", ignore_term=True)
        self.addCleanup(launcher.kill_all)
        env = Env(self, launcher=launcher, term_grace=0.3)
        sid = env.ok("POST", "/v1/acp/sessions", {"harness": "test-acp"}, status=201)["id"]
        wait_until(lambda: launcher.processes, 5, "the adapter")
        return env, sid, launcher.processes[0]

    def test_an_adapter_that_ignores_sigterm_and_does_not_read_is_killed_and_confirmed(self):
        env, sid, process = self.flood(PipeHost)
        wait_until(lambda: process.poll() is not None, 20, "the flooding adapter to be killed after the TERM grace")
        self.assertEqual(process.returncode, -9)  # SIGKILL: it had ignored SIGTERM
        lifecycle = env.broker.sessions[sid].lc
        wait_until(lambda: lifecycle.state == lifecycle.GONE, 10, "the stop to be confirmed")
        self.assertFalse(lifecycle.suspect)
        self.assertEqual(env.snap(sid)["state"], "failed")  # it never got past the handshake

    def test_when_the_kill_cannot_be_confirmed_the_session_is_quarantined(self):
        env, sid, process = self.flood(UnconfirmableHost)
        lifecycle = env.broker.sessions[sid].lc
        wait_until(lambda: lifecycle.state == lifecycle.QUARANTINED, 20, "the unconfirmed stop to be quarantined")
        self.assertEqual(process.wait(5), -9)
        snap = env.snap(sid)
        self.assertEqual((snap["state"], snap["error"]["code"]), ("failed", "not_stopped"))


class CaptureBudgetTest(unittest.TestCase):
    """S4-16: the replay an import keeps is bounded in bytes while it is captured."""

    def test_an_import_over_the_budget_is_refused_plainly_and_nothing_is_published(self):
        env = Env(self)
        env.launcher.replay_frames = [("agent_message_chunk", {"messageId": f"a{n}", "content": {"type": "text", "text": "y" * 40000}}) for n in range(20)]
        retained = [0]
        real = acp_broker.OneShot

        class Tracking(real):
            def __init__(self):
                real.__init__(self)
                owner = self

                class Updates(list):
                    def append(self, frame):
                        list.append(self, frame)
                        retained[0] = max(retained[0], sum(len(json.dumps(f)) for f in self))
                owner.updates = Updates()
        with mock.patch.object(acp_broker, "IMPORT_CAPTURE_BYTES", 200_000), mock.patch.object(acp_broker, "OneShot", Tracking):
            status, body = env.api("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "h-1"})
        self.assertEqual((status, body["code"], body["error"] if "error" in body else body.get("message")), (422, "import_failed", "the history is too large to import"))
        self.assertLessEqual(retained[0], 200_000 + 100)  # the peak, not only the final log
        self.assertEqual(env.ok("GET", "/v1/acp/sessions")["sessions"], [])
        self.assertFalse(env.broker.op_active)
        self.assertEqual(list((env.state / "acp-work").iterdir()) if (env.state / "acp-work").exists() else [], [])
        proc = [p for p in env.launcher.procs if p.spec.session is None][0]
        self.assertTrue(proc.confirmed or proc.stops > 0)  # the adapter was stopped, not left running

    def test_an_import_within_the_budget_still_works(self):
        env = Env(self)
        env.launcher.replay_frames = [("agent_message_chunk", {"messageId": "a1", "content": {"type": "text", "text": "fine"}})]
        status, body = env.api("POST", "/v1/acp/sessions/import", {"harness": "test-acp", "session_id": "h-1"})
        self.assertEqual(status, 201, body)


if __name__ == "__main__":
    unittest.main()


class LateStdinStalledTest(unittest.TestCase):
    """FC5-2-01: the overflow thread runs late; for an adapter that is no longer the live one it must emit nothing."""

    def test_a_retired_adapter_leaves_no_protocol_error_event(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = Env(self)
        sid = env.ok("POST", "/v1/acp/sessions", {"harness": "test-acp"}, status=201)["id"]
        session = env.broker.sessions[sid]
        before = len(host_events(env.all(sid), "protocol_error"))
        env.broker.stdin_stalled(session, object())  # not the adapter this lifecycle holds
        self.assertEqual(len(host_events(env.all(sid), "protocol_error")), before)

