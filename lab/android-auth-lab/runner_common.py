"""What background_limits_test.py and battery_states_test.py share: adb that fails loudly, a child process that is stopped so that its
own clean-up runs, and the signal handlers that make SIGTERM and SIGHUP end a run like Ctrl-C (so `finally` blocks restore what the run
changed).

A run that dies by SIGKILL, a host that loses power or a pulled USB cable runs no clean-up at all. Both runners therefore write what they
are about to change into their first row (`start`) before they change anything, so the owner can put it back by hand.
"""
import os
import signal
import subprocess


class AdbError(RuntimeError):
    """adb did not run, timed out, or the command on the device exited non-zero."""


def adb(serial, *args, timeout=60, check=True):
    """stdout of `adb -s <serial> <args>`. With check (the default) a timeout or a non-zero exit raises AdbError: a failed read
    must never look like an empty answer, because the runners restore settings from what they read."""
    try:
        done = subprocess.run(["adb", "-s", serial, *args], capture_output=True, text=True, timeout=timeout, errors="replace")
    except subprocess.TimeoutExpired:
        raise AdbError(f"adb {' '.join(args[:4])} timed out after {timeout} s") from None
    if check and done.returncode != 0:
        raise AdbError(f"adb {' '.join(args[:4])} exited {done.returncode}: {(done.stderr or done.stdout).strip()[:200]}")
    return done.stdout


def stop_child(proc, graces=(90, 30)):
    """Ends a child so that its own `finally` clean-up can run: SIGINT, then after graces[0] seconds SIGTERM, then after graces[1]
    SIGKILL. subprocess.run kills at once, which would skip the child's restore of what it changed. This is best effort: a clean-up
    that takes longer than the graces (run_suite.py and always_on_test.py restore with a handful of adb calls, seconds in practice) is
    cut short by the escalation, and a child that ignores SIGINT is stopped by SIGTERM, which run_suite.py does not handle (it dies
    without its `finally`; always_on_test.py handles it). Callers record what the child changes in their own first row so that it can be put back by hand.
    A SIGINT is not re-sent: CPython can miss one that lands between its last signal check and a blocking call (the handler then never runs),
    but a second SIGINT while the child's `finally` already runs would cut that restore short, which is worse; SIGTERM after graces[0] is the net.
    Returns (stdout, stderr)."""
    for signum, wait in zip((signal.SIGINT, signal.SIGTERM), graces):
        try:
            proc.send_signal(signum)
            return proc.communicate(timeout=wait)
        except subprocess.TimeoutExpired:
            continue
        except ProcessLookupError:
            return proc.communicate()
    proc.kill()
    return proc.communicate()


def run_child(argv, cwd, timeout):
    """(returncode, stdout, stderr, timed_out). A timeout, Ctrl-C, SIGTERM or SIGHUP in this process stops the child with stop_child
    first, then ends this run (the interrupt is raised again)."""
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace", cwd=cwd)
    try:
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err, False
    except subprocess.TimeoutExpired:
        out, err = stop_child(proc)
        return proc.returncode, out, err, True
    except BaseException:
        stop_child(proc)
        raise


def install_termination_handlers():
    """SIGTERM and SIGHUP raise KeyboardInterrupt like Ctrl-C does, and SIGINT is KeyboardInterrupt even if the shell started this
    process with it ignored (a background job), so `finally` blocks run."""
    def interrupt(signum, frame):
        raise KeyboardInterrupt(signal.Signals(signum).name)
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, interrupt)
    signal.signal(signal.SIGINT, signal.default_int_handler)


def resolve_output(path):
    """The absolute path of a results file given on the command line, fixed once, before anything runs, so the parent that reads it and
    the children (which run in another directory) that write it mean the same file. The directory part is resolved (symlinked
    directories followed); the file name is kept as given. ValueError for an empty name, a directory that does not exist, a name that is a
    directory, or a file name that is a symlink (also a dangling one): a runner appends to its results and must not be redirected."""
    name = os.path.basename(path)
    if not name:
        raise ValueError(f"{path!r} is a directory, not a results file")
    parent = os.path.realpath(os.path.dirname(os.path.abspath(path)))
    if not os.path.isdir(parent):
        raise ValueError(f"the directory {parent} does not exist (it is not created for you)")
    full = os.path.join(parent, name)
    if os.path.islink(full):
        raise ValueError(f"{full} is a symlink: refusing to append through it")
    if os.path.isdir(full):
        raise ValueError(f"{full} is a directory, not a results file")
    return full


def sibling(path, suffix):
    """`path` with its terminal `.jsonl` (only that) replaced by `suffix`: /d/out.jsonl + '-A-suite.jsonl' -> /d/out-A-suite.jsonl. A name
    without `.jsonl` keeps its whole name, and a directory that contains '.jsonl' is never touched."""
    stem = path[:-len(".jsonl")] if path.endswith(".jsonl") else path
    return stem + suffix


def reserve_new(path):
    """Creates `path` empty, failing if it already exists (O_EXCL, atomic): a child that appends to its results must start from a file
    this run owns, so old rows cannot be judged as this run's. FileExistsError if it exists."""
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644))
