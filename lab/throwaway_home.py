#!/usr/bin/env python3
"""Run a command with HOME pointing at a throwaway home that holds a reflink copy of the harness cache; delete it afterwards.

For tests that fake HOME (a build or lock check against a privately staged cache, lab/android-tools-lab/tests/inputs_lock_negative.py
style): the real ~/.phone-agent-harness-cache is shared by every worktree and must never be written, so the command gets its own
copy of it under its own HOME.

  1. Makes <parent>/pba-home-<pid>-XXXX with mode 0700. <parent> is the first of $XDG_RUNTIME_DIR, /tmp, ~/.cache/pba-throwaway
     that is on the same filesystem as the cache (a reflink cannot cross filesystems, and the cache is several GB: on a tmpfs
     /run/user and /tmp that leaves ~/.cache/pba-throwaway). --parent names one directory instead; it must be on the cache's filesystem too.
  2. Copies the cache into it with `cp -a --reflink=always`: a copy that cannot be a reflink (a filesystem without reflinks) is refused,
     never a plain copy (docs/HARDENING_BACKLOG.md section 13; a plain copy of 7 GB is the disk problem this avoids).
  3. Runs the command with HOME set to the throwaway home (nothing else in the environment is changed; every tool that asks for the
     home, Python's Path.home() included, reads HOME). The command's working directory stays the caller's.
  4. Deletes the whole throwaway home on every exit path: normal exit, an error before or after the command, SIGINT, SIGTERM and SIGHUP
     (the signal is passed to the command's process group first, then the home is removed, and the exit status is 128 + the signal).
     Once one of those signals has arrived, further ones are ignored: the command's group gets the signal, then SIGKILL after GRACE
     seconds, and only when the group is gone is the home removed (a command that ignores SIGTERM delays the exit by GRACE seconds and
     never keeps its home).
     A SIGKILL of this script cannot be caught: a later run removes `pba-home-<pid>-*` homes of its own user in the parent directories
     above, but only when that pid is gone AND the directory is over an hour old (a younger one may be mid-creation, or in use by a
     command that outlived its script; a pid in another PID namespace looks gone too, which the age guard covers).

The command's exit status is this script's; a command killed by a signal gives 128 + the signal, as a shell reports it. 2: refused (no
cache, no reflink possible, a bad parent), nothing was run. 127: the command could not be started.

Usage: python3 lab/throwaway_home.py [--parent DIR] -- <command...>
"""
import argparse
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

CACHE_NAME = ".phone-agent-harness-cache"
PREFIX = "pba-home-"
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
GRACE = 10  # seconds between the signal to the command's group and the SIGKILL
STALE_AFTER = 3600  # seconds: a home of a dead script is swept only when it is at least this old


class Refused(Exception):
    """The run must not start; the message says why."""


class Interrupted(BaseException):
    """A termination signal arrived (raised by the handler so the finally blocks run)."""

    def __init__(self, number):
        super().__init__(number)
        self.number = number


def candidates(environ, home):
    runtime = environ.get("XDG_RUNTIME_DIR")
    return [Path(p) for p in (runtime, "/tmp") if p] + [home / ".cache" / "pba-throwaway"]


def choose_parent(cache, explicit, environ, home):
    """The directory to make the throwaway home in: on the cache's filesystem, or Refused."""
    device = cache.stat().st_dev
    if explicit:
        parent = Path(explicit)
        if not parent.is_dir() or parent.stat().st_dev != device:
            raise Refused(f"--parent {parent} is not a directory on the cache's filesystem (a reflink cannot cross filesystems)")
        return parent
    for parent in candidates(environ, home):
        if parent.is_dir() and parent.stat().st_dev == device:
            return parent
        if parent == home / ".cache" / "pba-throwaway":
            parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if parent.stat().st_dev == device:
                return parent
    raise Refused("no place on the cache's filesystem for a throwaway home")


def make_removable(root):
    """chmod 0700 every real directory in the tree under root (root included): a command may have left some read-only or unreadable.
    A symlink, at the root or below, is never chmodded or entered."""
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            if stat.S_ISLNK(os.lstat(directory).st_mode):
                continue
            os.chmod(directory, 0o700)
            with os.scandir(directory) as entries:
                pending.extend(entry.path for entry in entries if entry.is_dir(follow_symlinks=False))
        except OSError:
            pass


def remove_tree(path):
    """Removes the throwaway home `path` and everything in it, also what a command left read-only (a directory without write
    permission refuses its entries); only real directories inside `path` are ever chmodded. A `path` that is a symlink is unlinked,
    never followed. Returns True when `path` is gone."""
    if os.path.islink(path):
        try:
            os.unlink(path)
        except OSError:
            pass
        return not os.path.lexists(path)
    shutil.rmtree(path, ignore_errors=True)
    if os.path.lexists(path):
        make_removable(path)
        shutil.rmtree(path, ignore_errors=True)
    return not os.path.lexists(path)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OverflowError):
        return True  # another user's process, or no such pid is possible: not ours to sweep
    return True


def sweep_stale(parents, min_age=STALE_AFTER, now=None):
    """Remove throwaway homes a SIGKILL or a crash left. Conservative: only `pba-home-<pid>-*` directories of this user (not symlinks)
    whose pid is gone and whose last change is at least `min_age` seconds old (a younger one may be mid-creation, or in use by a
    command that outlived its script; a pid of another PID namespace looks gone). Any error skips that entry. Returns the paths removed."""
    now = time.time() if now is None else now
    removed = []
    for parent in parents:
        try:
            entries = list(parent.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                pid = entry.name[len(PREFIX):].split("-", 1)[0] if entry.name.startswith(PREFIX) else ""
                if not (pid.isascii() and pid.isdigit()) or alive(int(pid)):
                    continue
                info = entry.lstat()
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or now - info.st_mtime < min_age:
                    continue
                if remove_tree(entry):
                    removed.append(str(entry))
            except (OSError, ValueError):
                continue
    return removed


def reflink_copy(source, destination):
    done = subprocess.run(["cp", "-a", "--reflink=always", str(source), str(destination)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    if done.returncode != 0:
        raise Refused(f"cp --reflink=always {source} failed (no reflinks here? a plain copy is refused): {done.stderr.strip()}")


def ignore_signals():
    """Once a signal is being handled, a further one must not cut the clean-up short."""
    for number in SIGNALS:
        signal.signal(number, signal.SIG_IGN)


def exit_status(status):
    """A command killed by a signal has the negative status -N from subprocess; report it as a shell does, 128 + N."""
    return status if status >= 0 else 128 - status


def run_command(command, home, environ=None):
    """Runs `command` with HOME=home in its own process group; a signal to this script is passed on to that group. Returns the status.
    Whatever way the command's leader ends (normal exit, failure, signal), the rest of its group is stopped before this returns, so
    nothing a background child of the command does can touch the home once the caller deletes it."""
    process = subprocess.Popen(command, env={**(environ if environ is not None else os.environ), "HOME": str(home)}, start_new_session=True)
    try:
        status = exit_status(process.wait())
    except Interrupted as stop:
        stop_group(process, stop.number)
        raise
    except BaseException:
        stop_group(process, signal.SIGTERM)
        raise
    stop_group(process, signal.SIGTERM)
    return status


def group_gone(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    return False


def stop_group(process, number):
    """Passes the signal to the command's group, waits up to GRACE seconds for the whole group (leader and any children that outlive
    it) to end, then kills what is left and waits (at most 5 s) until no process of the group exists. Further termination signals are
    ignored from here on, so nothing cuts this short and the caller deletes the home only after the group has stopped."""
    ignore_signals()
    pgid = process.pid
    try:
        os.killpg(pgid, number)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + GRACE
    while True:
        process.poll()  # reaps the leader: a zombie leader keeps the group "alive"
        if group_gone(pgid) or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()
    for _ in range(100):  # SIGKILL is asynchronous
        if group_gone(pgid):
            break
        time.sleep(0.05)


def main(argv=None, environ=None):
    environ = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--parent", metavar="DIR", help="where to make the throwaway home (default: the first of $XDG_RUNTIME_DIR, /tmp, ~/.cache/pba-throwaway on the cache's filesystem)")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="after `--`: the command to run")
    arguments = parser.parse_args(argv)
    command = arguments.command[1:] if arguments.command[:1] == ["--"] else arguments.command
    if not command:
        parser.error("give a command after --")
    home = Path.home()
    cache = home / CACHE_NAME
    if not cache.is_dir() or cache.is_symlink():
        print(f"throwaway_home: {cache} is not a directory", file=sys.stderr)
        return 2

    def interrupted(number, frame):
        ignore_signals()
        raise Interrupted(number)

    previous = {number: signal.signal(number, interrupted) for number in SIGNALS}
    throwaway = None
    try:
        try:
            parent = choose_parent(cache, arguments.parent, environ, home)
            sweep_stale(list(dict.fromkeys([*candidates(environ, home), parent])))
            throwaway = Path(tempfile.mkdtemp(prefix=f"{PREFIX}{os.getpid()}-", dir=parent))
            os.chmod(throwaway, 0o700)
            reflink_copy(cache, throwaway / CACHE_NAME)
        except Refused as problem:
            print(f"throwaway_home: {problem}", file=sys.stderr)
            return 2
        try:
            return run_command(command, throwaway, environ)
        except OSError as problem:  # the command could not be started
            print(f"throwaway_home: cannot run {command[0]}: {problem}", file=sys.stderr)
            return 127
    except Interrupted as stop:
        return 128 + stop.number
    finally:
        ignore_signals()  # a second signal during the clean-up must not skip it
        try:
            if throwaway is not None and not remove_tree(throwaway):
                print(f"throwaway_home: could not remove {throwaway}; a later run removes it once this script's pid is gone and it is an hour old", file=sys.stderr)
        finally:
            for number, handler in previous.items():
                signal.signal(number, handler)


if __name__ == "__main__":
    sys.exit(main())
