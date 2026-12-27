#!/usr/bin/env python3
"""Run lab/linux-vm/agentd/agentd.py unchanged on the workstation, in test mode, for job-API and ACP protocol tests.

    python3 lab/client/tests/workstation_agentd.py DIR [--port N]

DIR must hold config/token (the bearer token); the launcher creates the rest (state/, home/, guard/). It prints
"listening on <port> units <prefix>" once the server is up, and stops all its job scopes on SIGTERM or SIGINT
(exit 0 only if they are confirmed stopped, 1 otherwise).

What differs from the VM, so that it runs as an ordinary user:
- systemd: `systemd-run --user` and `systemctl --user` (the user manager), with unit names tagged per launcher, so
  parallel launchers never touch each other's scopes. Jobs still run in their own scope (cgroup) and are killed with
  it, as in the VM. Under scripts/wscheck (WSCHECK_RUN in the environment) the tag is wsc<pid>x<ticks>x<target index>x<suffix> and
  systemd-run gets WSCHECK_RUN in its environment, so a launcher that is killed before it stops its scopes leaves units that wscheck
  finds by name (agentd-wsc<pid>x<ticks>x<target index>x*) and processes that carry the marker;
- no privilege drop: setpriv (with its --no-new-privs) and tar's user/group switch are removed, and jobs run as
  the current user (AGENTD_USER) with HOME at DIR/home;
- LAN guard: tests/fake-lan-guard, which only records the state (FAKE_LAN_GUARD_DIR=DIR/guard; see that script);
- harnesses: only the test ones (test-shell and the dummy version probes). The real harnesses are dropped, so no job
  can start a subscription harness on the workstation. ACP: the harnesses test-acp, test-acp-resume, test-acp-new,
  test-acp-plain, test-acp-auth, test-acp-forget, test-acp-stuck, test-acp-silent, test-acp-load, test-acp-full and test-acp-hangrevive run lab/client/tests/fake_acp_agent.py (AGENTD_TEST_ACP_CMD, unless the caller set it)
  in their own scope under the user manager, with stdio piped to agentd as in the VM; the real adapters (codex-acp, omp
  acp, ...) are pointed at a command that does not exist, so they are listed as not available and never start;
- ACP timers and limits: shortened as the conformance run expects (docs/ACP.md section 9.5) through AGENTD_ACP_* variables
  that the caller's environment may override; the enrollment offer goes to DIR/runtime;
- WORKSTATION_AGENTD_EXIT_WITH_PARENT=1 (set by test_acp_agentd.Server, which starts the launcher in a session of its own): if the
  parent process dies, the launcher stops like on SIGTERM (adapters, then its scopes) instead of running on as an orphan;
- the server listens on 127.0.0.1 only (agentd listens on 0.0.0.0 in the VM, behind the Terminal app's forwarder).
"""
import argparse
import http.server
import importlib.machinery
import importlib.util
import os
import pathlib
import re
import secrets
import shlex
import signal
import subprocess
import sys
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
AGENTD = HERE.parent.parent / "linux-vm" / "agentd" / "agentd.py"
MARKER_VAR = "WSCHECK_RUN"  # scripts/wscheck: <wscheck pid>:<its start ticks>:<target index>, in the environment of every target


def owned_tag(marker=None, env=os.environ):
    """The unit tag. Under scripts/wscheck (a WSCHECK_RUN marker in the environment) it is wsc<pid>x<ticks>x<index>x<suffix>, so every
    unit of this launcher, agentd-wsc<pid>x<ticks>x<index>x<suffix>-<kind>-….scope, names the wscheck run and target that own it: wscheck stops
    those units by name when the target ends, even if this launcher was killed before it stopped them. The suffix is WORKSTATION_AGENTD_TAG
    when set (tests that restart the launcher keep the tag), else 4 random hex digits. Without a marker: that tag, else ws<8 random hex digits."""
    marker = env.get(MARKER_VAR) if marker is None else marker
    suffix = env.get("WORKSTATION_AGENTD_TAG")
    parts = re.fullmatch(r"([0-9]+):([0-9]+):([0-9]+)", marker or "")
    if parts:
        return "wsc" + "x".join(parts.groups()) + "x" + (suffix or secrets.token_hex(2))
    return suffix or "ws" + secrets.token_hex(4)


TAG = owned_tag()
# docs/ACP.md section 9.5: the conformance run expects these test-mode values (it reads them from /v1/acp/harnesses).
ACP_TEST_DEFAULTS = {"IDLE_PARK": "3", "PENDING_TTL": "4", "CANCEL_GRACE": "2", "STALL": "4", "START_TIMEOUT": "10",
                     "TERM_GRACE": "2", "MAX_SESSIONS": "8", "MAX_PENDING": "3", "LOG_BYTES": "65536",
                     "MAX_FRAME_BYTES": str(1536 * 1024), "REVIVE_WAIT": "3"}


def tag_unit(arg):
    """agentd-job-…/agentd-probe-… (a unit name or pattern, or --unit=…) → agentd-<TAG>-job-…; anything else as is."""
    if arg.startswith("--unit="):
        return "--unit=" + tag_unit(arg.removeprefix("--unit="))
    for kind in ("job", "probe", "acp"):
        if arg.startswith(f"agentd-{kind}-"):
            return f"agentd-{TAG}-{kind}-" + arg.removeprefix(f"agentd-{kind}-")
    return arg


def systemd_user(args, env):
    """Rewrite one systemd-run/systemctl command line for the user manager, or return it unchanged."""
    if not args or args[0] not in ("systemd-run", "systemctl"):
        return args, env
    # systemd-run: only its own options, before "--"; what follows is the command it runs (paths, scripts).
    end = args.index("--") if args[0] == "systemd-run" and "--" in args else len(args)
    args = [args[0], "--user"] + [tag_unit(a) for a in args[1:end]] + args[end:]
    if "setpriv" in args:  # setpriv --reuid=… --regid=… --init-groups CMD…: keep CMD…
        start = end = args.index("setpriv")
        end += 1
        while args[end].startswith("--"):
            end += 1
        del args[start:end]
    if env is not None:  # agentd gives jobs a minimal environment; the user manager is found through these
        env = dict(env, **{k: os.environ[k] for k in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS") if k in os.environ})
        if args[0] == "systemd-run" and MARKER_VAR in os.environ:  # --scope passes its environment on: the adapter or job carries the marker too
            env[MARKER_VAR] = os.environ[MARKER_VAR]
    return args, env


class UserPopen(subprocess.Popen):
    def __init__(self, args, *rest, **kwargs):
        if isinstance(args, (list, tuple)):
            args, env = systemd_user(list(args), kwargs.get("env"))
            if env is not None:
                kwargs["env"] = env
        for name in ("user", "group", "extra_groups"):  # tar runs as the VM user in agentd; here we are that user
            kwargs.pop(name, None)
        super().__init__(args, *rest, **kwargs)


def stop_scopes(run=subprocess.run):
    """Stop this launcher's job and probe scopes. True only if systemctl stop succeeded and the user manager then
    lists none of them; otherwise says why on stderr (the launcher then exits 1)."""
    pattern = f"agentd-{TAG}-*.scope"
    try:  # inside the launcher, run is UserPopen-backed, which adds --user
        stopped = run(["systemctl", "stop", pattern], capture_output=True, text=True, timeout=30)
        listed = run(["systemctl", "list-units", "--plain", "--no-legend", pattern], capture_output=True, text=True,
                     timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"workstation agentd: could not stop {pattern}: {error!r}", file=sys.stderr, flush=True)
        return False
    left = [line.split()[0] for line in listed.stdout.splitlines() if line.strip()]
    if stopped.returncode != 0 or listed.returncode != 0 or left:
        print(f"workstation agentd: {pattern} not confirmed stopped (stop exit {stopped.returncode}: "
              f"{stopped.stderr.strip()}; list exit {listed.returncode}; still listed: {left})", file=sys.stderr,
              flush=True)
        return False
    return True


class LoopbackServer(http.server.ThreadingHTTPServer):
    def __init__(self, address, handler):
        super().__init__(("127.0.0.1", address[1]), handler)
        print(f"listening on {self.server_address[1]} units agentd-{TAG}-", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("dir")
    parser.add_argument("--port", type=int, default=0, help="0 picks a free port")
    args = parser.parse_args()
    root = pathlib.Path(args.dir).resolve()
    if not (root / "config" / "token").is_file():
        sys.exit(f"{root}/config/token missing")
    for name in ("state", "home", "guard", "runtime"):
        (root / name).mkdir(exist_ok=True)
    os.environ.update(AGENTD_CONFIG=str(root / "config"), AGENTD_STATE=str(root / "state"), AGENTD_TEST_MODE="1",
                      AGENTD_LAN_GUARD=str(HERE / "fake-lan-guard"), AGENTD_PORT=str(args.port),
                      FAKE_LAN_GUARD_DIR=str(root / "guard"), AGENTD_RUNTIME=str(root / "runtime"))
    os.environ.setdefault("AGENTD_TEST_ACP_CMD", f"{shlex.quote(sys.executable)} {shlex.quote(str(HERE / 'fake_acp_agent.py'))}")
    for name, value in ACP_TEST_DEFAULTS.items():
        os.environ.setdefault("AGENTD_ACP_" + name, value)

    subprocess.Popen = UserPopen  # subprocess.run uses it too
    http.server.ThreadingHTTPServer = LoopbackServer
    loader = importlib.machinery.SourceFileLoader("agentd", str(AGENTD))
    agentd = importlib.util.module_from_spec(importlib.util.spec_from_loader("agentd", loader))
    loader.exec_module(agentd)
    agentd.USER = os.environ.get("USER") or str(os.getuid())
    uid, gid, home = os.getuid(), os.getgid(), str(root / "home")
    agentd.user_ids = lambda: (uid, gid, home)
    for table in (agentd.HARNESSES, agentd.VERSIONS):
        for name in [n for n in table if not n.startswith("test-")]:
            del table[name]
    for name in agentd.acp_broker.ACP_ADAPTERS:
        agentd.acp_broker.ACP_ADAPTERS[name] = ["acp-adapter-dropped-by-the-workstation-launcher"]

    def stop(signum, frame):
        if agentd.BROKER:  # adapters, including one that is just being started, stop before the scopes are counted
            agentd.BROKER.shutdown()
        os._exit(0 if stop_scopes() else 1)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if os.environ.get("WORKSTATION_AGENTD_EXIT_WITH_PARENT"):
        parent = os.getppid()

        def watch_parent():
            while True:
                time.sleep(1)
                if os.getppid() != parent:  # reparented: the process that started this launcher is gone
                    stop(signal.SIGTERM, None)

        threading.Thread(target=watch_parent, daemon=True).start()
    agentd.main()


if __name__ == "__main__":
    main()
