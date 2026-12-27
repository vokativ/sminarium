"""Output-directory hygiene shared by every lab and probe build.py (and by lab/clean.py).

Each build writes `run-<UTC>-<12 hex>/` into its output directory and, before this module, never removed an old one: 260 GiB
of APKs had piled up by 28 October 2026. This module holds the one policy.

What a run directory is, and who may delete it
- A build creates its run with `BuildRun`: the directory, a lock file `.lab-run` on which the build holds an exclusive
  `flock`, `staging/`, and at the very end a `COMPLETE` marker. The build then calls `close()` (staging/ removed; after a
  failure the lock is released too), then, after a success, `prune`, then `release()` (lock released). So a run is locked
  while it is being built and while its own build prunes, and no other prune deletes a locked run, however long that
  lasts. A build killed at any point loses its lock with the process; a complete run of a dead build is an ordinary
  finished run.
- Run states, as `prune` sees them: `pinned` (holds a file named `KEEP`: kept, see the pin cap below), `live` (lock held, or a `.lab-run`
  that is not a plain file: never touched), `fresh` (younger than IN_FLIGHT_GRACE and not complete: left alone), `finished`
  (COMPLETE and an APK or an app bundle, .aab; or, for a run made before this module existed, no lock file, an APK or .aab,
  and older than the grace),
  `abandoned` (no COMPLETE, older than the grace: a failed or killed build, deleted).
- `prune` keeps the newest N finished runs (default 3; `--keep`, PBA_LAB_KEEP), ordered by the timestamp in the name, and
  deletes older finished runs and abandoned runs. The run just built (`current`) is never deleted and counts as one of the N
  if it is finished. A live run is never deleted and uses no place, so while builds are still pruning, or after
  overlapping builds, more than N runs can exist until the next prune (the next build, or `clean.py`) restores N. A name
  that does not match RUN_NAME (with a real date) and a symlink are never touched, nor is anything else in the directory
  (the signing key, results/, split-*, keystore-probe/, termux-build/, local-debs/, logs, the `.lab-prune*` files). It acts
  only in a "managed"
  directory: a lab root `~/.phone-based-agent-android-lab-*`, a stream under one, or a directory that was empty when a
  build with --output started and got the `.lab-output` marker (a marked directory stays managed after it has files in
  it). A non-empty, unmarked --output directory is built into but never pruned; the harness cache (by its own path or its
  target, if it is a symlink) never is, marker or not.
- Pin cap (10 November 2026: agents had pinned all 19 runs of one stream, 36 GiB, for ever): per output directory only the
  newest M pinned runs (`--keep-pinned`, PBA_LAB_KEEP_PINNED, default 2; `keep_pinned` parameter of `plan`, `run_retention`
  and `prune`, None meaning env or default; `keep_pinned_limit(arguments)`) stay pinned, ordered by the timestamp in the
  name; the run just built counts if it is pinned. An older pinned run whose build is over (finished or abandoned) is
  deleted like an unpinned one (reason "pinned past the --keep-pinned limit"), after the same re-checks; one still being
  built is left. A pin the owner wants to keep for ever belongs in `private-artifacts/` or the docs, not in a KEEP file.
- `--stream NAME` writes `<root>/streams/NAME/.stream.json` ({"stream", "worktree", "branch", "recorded_utc"}; the git
  top level and branch of the build's current directory) at every build. `lab/clean.py --apply --streams` uses it, and
  `remove_stream`, to delete a stream whose worktree and branch are gone: everything except `results/`, `lab-debug.keystore*`
  (at any depth), pinned and locked runs.
- Pruning one directory is serialised: `run_retention` takes the directory's prune lock (`.lab-prune`, `flock`), plans
  inside it and applies the plan inside it, so two plans made apart are never applied. A pruner that finds the lock taken
  does not wait: it leaves a note (`.lab-prune-pending`, made before it tried the lock) and returns. The holder looks for
  the note after it lets go, and while there is one takes the lock again and plans again (at most PRUNE_PASSES passes), so
  a build that completed while another build pruned is usually covered by that holder's next pass. It is not guaranteed:
  a run whose build still holds its run lock is skipped by that pass, and a note left after the last pass stays. The next
  prune (the next build, or `clean.py`) services it and restores N. A holder that stays alive and hung inside its pass has
  no expiry: other pruners keep skipping until it ends (the free-space check is what stops builds then).
- Output: retention writes nothing to stderr or stdout. `prune` writes what it did to `.lab-prune.log` in the output
  directory (truncated each time; best effort: it is written outside the prune lock, so two prunes at once can leave a
  mixed report), so nothing a log reader does or fails to do can hold up a build, and a build's own exit status and one
  JSON line on stdout do not depend on it. Cleanup problems of the build itself are collected in `BuildRun.warnings`; a
  `staging/` that was left is seen again by the next prune, which says why it did not remove it in the log.

How a deletion is done (a deleted run cannot be gotten back)
- `plan` records each candidate's (st_dev, st_ino) and its parent's. `apply` works through directory file descriptors:
  it refuses if the parent path is not canonical (a symlink in it) or no longer the same directory, re-reads the candidate's
  identity, refuses a mount point (a different st_dev, or a mount point at or below it in /proc/self/mountinfo; an unreadable
  mount table is a refusal too), re-checks the state (a late KEEP, a late completion, a late lock all save the run), renames
  it to `.pruning-<name>-<hex>`, checks that what the rename moved is the planned inode (if not, it is put back, or kept as
  `.kept-<name>-<hex>` if its name is taken; never replaced), checks KEEP once more, and only then removes the opened
  directory entry by entry with unlink/rmdir relative to its descriptor, never following a symlink and never crossing
  devices. A `.pruning-run-*` left by an interrupted prune is finished by the next one (unless pinned or locked; a name
  with an impossible date is somebody else's and is kept).
- The build's own cleanup (`BuildRun.close`, `discard`) goes through the descriptor it opened. Its mount check is made on
  the path that descriptor has at that moment (`readlink` of /proc/self/fd/N, accepted only if that path names the same
  directory by device and inode, so a rename of the run or of an ancestor is followed and an unlinked directory is not
  mistaken for one called `... (deleted)`); it refuses a mount point at or below what it removes, an unreadable mount table,
  and a directory that is not at that path. `discard` removes the run's directory entry only if it still is the directory
  the build made.
- Prune never fails a successful build: every error is swallowed (and noted in the log).

Limits. This guards against mistakes and against lab builds running at the same time. It does not defend against a hostile
process of the same user that swaps directories at exact moments between two system calls; nothing a user-level tool does
with a file system can (the laptop yardstick: `rm -rf` of one's own build directory has no such protection either). No
real mount or bind mount has been used to test the mount checks (a synthetic mount table and mocks only).

Also here: `check_free_space`, and `add_arguments` / `resolve_output` (`--stream NAME` writes to
<root>/streams/NAME/ and signs with the root's own `lab-debug.keystore`, so `adb install -r` over the installed app keeps
working: a different key is refused by the device).

Standard library only (Linux: fcntl, openat-style file descriptors).
"""
import dataclasses
import datetime
import contextlib
import fcntl
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import sys
import subprocess
import uuid

# The run directory names the build scripts create: "run-" or "verify-", UTC stamp, 12 hex digits.
RUN_NAME = re.compile(r"(run|verify)-([0-9]{8}T[0-9]{6}Z)-([0-9a-f]{12})")
LEFTOVER_RUN = re.compile(r"\.pruning-(?:run|verify)-([0-9]{8}T[0-9]{6}Z)-[0-9a-f]{12}-[0-9a-f]{8}")
LEFTOVER_STAGING = re.compile(r"\.pruning-staging-[0-9a-f]{8}")
STREAM_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
ROOT_PREFIX = ".phone-based-agent-android-lab-"
CACHE_NAME = ".phone-agent-harness-cache"
STAGING_LOCK = ".staging.lock"      # in the harness cache: see cache_lock
KEYSTORE = "lab-debug.keystore"
KEEP_MARKER = "KEEP"
LOCK_NAME = ".lab-run"
COMPLETE_NAME = "COMPLETE"
OUTPUT_MARKER = ".lab-output"
PRUNE_LOCK = ".lab-prune"
PRUNE_PENDING = ".lab-prune-pending"
LOG_NAME = ".lab-prune.log"
PRUNE_PASSES = 8
DEFAULT_KEEP = 3
DEFAULT_KEEP_PINNED = 2
STREAM_RECORD = ".stream.json"
RESULTS_DIR = "results"
UNKNOWN_BIG_DIR = 500 * 1024 ** 2
DEFAULT_MIN_FREE_GB = 10.0
# A run that is not complete may be a build of an older build.py (no lock file) or one just starting. Builds take minutes.
IN_FLIGHT_GRACE = 6 * 3600
GIB = 1024 ** 3
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _scan(fd):
    """os.scandir on the directory descriptor `fd`, from its first entry. A descriptor that was read, or that had entries
    created or removed through it, keeps its offset and on btrfs scandir(fd) then lists nothing, so always rewind first."""
    os.lseek(fd, 0, os.SEEK_SET)
    return os.scandir(fd)


def human(size):
    for unit, factor in (("GiB", GIB), ("MiB", 1024 ** 2), ("KiB", 1024)):
        if size >= factor:
            return f"{size / factor:.1f} {unit}"
    return f"{size} B"


def _ignore(message):
    pass


@contextlib.contextmanager
def cache_lock(cache, wait=True, create=True):
    """The harness cache's one advisory lock: `<cache>/.staging.lock`, an exclusive `flock`. `stage_harnesses.py` holds it
    from its first write of any version directory until harnesses.json and vibe.json are published; `lab/clean.py` holds it
    (`wait=False`) for the whole judge-and-delete of the harness cache, so a version that staging has written and not yet
    published is never judged unpinned and deleted. Yields True when held. With `wait=False` and the lock taken by another
    process it yields False at once (the caller must then do nothing). `create=False` (a dry run) does not make the lock
    file: a cache that never had one is yielded as held, nothing being able to hold it. The file is opened without following
    a symlink; any OSError opening it propagates. Released when the block ends (or the process dies)."""
    path = os.path.join(cache, STAGING_LOCK)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | (os.O_CREAT if create else 0), 0o600)
    except FileNotFoundError:
        if create:
            raise
        yield True
        return
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            held = False
        else:
            held = True
        yield held
    finally:
        os.close(fd)     # closing the descriptor releases the flock


def default_root(name):
    """~/.phone-based-agent-android-lab-<name>: auth, tools, omp, pi or webview."""
    return Path.home() / (ROOT_PREFIX + name)


def _env_number(variable, default, kind):
    raw = os.environ.get(variable)
    if raw is None or raw == "":
        return default
    try:
        return kind(raw)
    except ValueError:
        raise ValueError(f"{variable} must be a number, got {raw!r}") from None


def add_arguments(parser, name):
    """--output, --stream, --keep, --keep-pinned and --min-free-gb, the same on every build.py."""
    root = default_root(name)
    parser.add_argument("--output", help=f"advanced: an explicit output directory (default {root}); a directory named "
                                         f"~/{ROOT_PREFIX}<anything> other than the default is refused, use --stream. "
                                         f"Old runs are pruned there only if the directory was new or empty")
    parser.add_argument("--stream", metavar="NAME",
                        help=f"build into {root}/streams/NAME/ with the default directory's {KEYSTORE} (so adb install -r "
                             "keeps working); use one NAME per parallel worktree")
    parser.add_argument("--keep", type=int, metavar="N",
                        help=f"after a successful build keep the newest N finished runs in the output directory "
                             f"(default {DEFAULT_KEEP}, or PBA_LAB_KEEP); the run just built counts as one of them, a "
                             f"run holding a file named {KEEP_MARKER} is pinned (only the newest --keep-pinned of those "
                             f"stay)")
    parser.add_argument("--keep-pinned", type=int, metavar="M",
                        help=f"per output directory only the newest M runs holding a {KEEP_MARKER} file stay pinned "
                             f"(default {DEFAULT_KEEP_PINNED}, or PBA_LAB_KEEP_PINNED); older pinned runs are deleted "
                             f"like unpinned ones")
    parser.add_argument("--min-free-gb", type=float, metavar="GB",
                        help=f"refuse to build with less free space than this on the output's disk "
                             f"(default {DEFAULT_MIN_FREE_GB:g}, or PBA_LAB_MIN_FREE_GB; 0 turns the check off)")


def limits(arguments):
    """(keep, min_free_gb) from the arguments, then the environment, then the defaults."""
    keep = arguments.keep if arguments.keep is not None else _env_number("PBA_LAB_KEEP", DEFAULT_KEEP, int)
    min_free = arguments.min_free_gb if arguments.min_free_gb is not None else \
        _env_number("PBA_LAB_MIN_FREE_GB", DEFAULT_MIN_FREE_GB, float)
    if keep < 1:
        raise ValueError("--keep / PBA_LAB_KEEP must be at least 1")
    if not math.isfinite(min_free) or min_free < 0:
        raise ValueError("--min-free-gb / PBA_LAB_MIN_FREE_GB must be a finite number, 0 or more")
    return keep, min_free


def keep_pinned_limit(arguments=None):
    """How many of the newest KEEP-pinned runs per output directory stay pinned: `arguments.keep_pinned` (--keep-pinned), then
    PBA_LAB_KEEP_PINNED, then DEFAULT_KEEP_PINNED. `arguments` may be None or lack the attribute (a build.py that does not
    parse the flag yet): then the environment and the default decide. 0 is allowed (no pin survives); negative is refused."""
    given = getattr(arguments, "keep_pinned", None)
    value = given if given is not None else _env_number("PBA_LAB_KEEP_PINNED", DEFAULT_KEEP_PINNED, int)
    if value < 0:
        raise ValueError("--keep-pinned / PBA_LAB_KEEP_PINNED must be 0 or more")
    return value


def _canonical(path):
    return Path(os.path.realpath(path))


def _inside_or_equal(path, parent):
    return path == parent or parent in path.parents


def _is_marker_file(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def mark_output(output, require_empty=False):
    """Write the `.lab-output` marker: this directory was made for lab builds, so retention may act in it. True when the
    directory is marked afterwards. A marker that is already there (a parallel build marked it first) is fine; one that
    is not a plain file is not. With require_empty a directory holding anything else is left unmarked. The directory is
    opened once, without following a symlink, and the check and the marker both go through that descriptor under flock."""
    fd = os.open(output, _DIR_FLAGS)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            return stat.S_ISREG(os.stat(OUTPUT_MARKER, dir_fd=fd, follow_symlinks=False).st_mode)
        except FileNotFoundError:
            pass
        if require_empty:
            with _scan(fd) as entries:
                if any(True for _ in entries):
                    return False
        try:
            os.close(os.open(OUTPUT_MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd))
        except FileExistsError:
            return stat.S_ISREG(os.stat(OUTPUT_MARKER, dir_fd=fd, follow_symlinks=False).st_mode)
        return True
    finally:
        os.close(fd)


def _in_cache(real, real_home):
    """True when the real path `real` is the harness cache or inside it, by the cache's own path or its real one (the
    cache may be a symlink)."""
    cache = real_home / CACHE_NAME
    return _inside_or_equal(real, cache) or _inside_or_equal(real, _canonical(cache))


def is_managed(output, home=None):
    """True where retention may delete: a lab root, a stream under one, or a directory marked `.lab-output`.
    Never inside the harness cache, whatever else is true."""
    real = _canonical(output)
    real_home = _canonical(home if home is not None else Path.home())
    if _in_cache(real, real_home):
        return False
    if _is_marker_file(real / OUTPUT_MARKER):
        return True
    roots = [real]
    if real.parent.name == "streams":
        roots.append(real.parent.parent)
    return any(root.parent == real_home and root.name.startswith(ROOT_PREFIX) for root in roots)


def resolve_output(arguments, name, private_output):
    """Returns (output, key_directory). `private_output` is the script's own mode-0700 directory check/creator.

    Default and --output: the key lives in the output. --stream NAME: output is <root>/streams/NAME and the key is the
    root's (created there by the first build, never copied). An explicit --output is compared by its real path: never the
    harness cache (or its target, if the cache is a symlink) or anything inside it, never beside or inside a lab root
    other than the default one. It is marked as managed (old runs may be pruned) only if it is empty when the build
    starts."""
    root = default_root(name)
    if arguments.stream and arguments.output:
        raise ValueError("--stream and --output cannot be combined")
    if arguments.output:
        explicit = Path(arguments.output).expanduser().absolute()
        if explicit.is_symlink():
            raise ValueError("Output may not be a symlink")
        real, home, real_root = _canonical(explicit), _canonical(Path.home()), _canonical(root)
        if _in_cache(real, home):
            raise ValueError(f"--output {arguments.output}: the harness cache {home / CACHE_NAME} is an input, never an output")
        for part in (real, *real.parents):
            if part.parent == home and part.name.startswith(ROOT_PREFIX) and real != real_root:
                raise ValueError(f"--output {arguments.output}: a per-build directory beside or inside the lab roots gets its "
                                 f"own {KEYSTORE}, which the installed app refuses. Use --stream NAME instead.")
        output = private_output(real)
        if real != real_root:
            mark_output(output, require_empty=True)
        return output, output
    if not arguments.stream:
        output = private_output(root)
        return output, output
    if not STREAM_NAME.fullmatch(arguments.stream):
        raise ValueError("--stream NAME: letters, digits, . _ - only (1 to 64 characters, starting with a letter or digit)")
    key_directory = private_output(root)
    private_output(root / "streams")
    output = private_output(root / "streams" / arguments.stream)
    write_stream_record(output, arguments.stream)
    return output, key_directory


def _git_line(*words):
    """One line of `git <words>` run in the current directory, "" when git or the directory cannot say."""
    try:
        done = subprocess.run(["git", *words], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def write_stream_record(output, stream):
    """`.stream.json` in a stream directory: the worktree and branch the builds come from (`git rev-parse` in the current
    directory), so lab/clean.py can tell a finished stream from a live one without guessing from names. Best effort for the
    git answers (an empty string when git fails); the file itself is always written, atomically, every build. Returns True
    when it was written. A detached HEAD records branch "HEAD"."""
    record = {"stream": stream, "worktree": _git_line("rev-parse", "--show-toplevel"),
              "branch": _git_line("rev-parse", "--abbrev-ref", "HEAD"),
              "recorded_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    path = Path(output) / STREAM_RECORD
    temporary = Path(output) / f".{STREAM_RECORD}.{secrets.token_hex(4)}"
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, (json.dumps(record, indent=1) + "\n").encode())
        finally:
            os.close(fd)
        os.replace(temporary, path)
        return True
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        return False


def check_free_space(path, min_free_gb):
    """Refuse (ValueError) when the disk holding `path` has less than min_free_gb free."""
    free = shutil.disk_usage(path).free
    if free < min_free_gb * GIB:
        raise ValueError(f"Only {free / GIB:.1f} GiB free on the disk holding {path}; a build needs at least "
                         f"{min_free_gb:g} GiB (--min-free-gb or PBA_LAB_MIN_FREE_GB). Run `python3 lab/clean.py` to see "
                         "what old lab output can go, then `python3 lab/clean.py --apply`.")


def _require_no_mount(path):
    """Raise MountTableError unless `path` and everything below it is certainly not a mount point."""
    if _mount_inside(path):
        raise MountTableError(f"a mount point is at or below {path}")


def _fd_path(fd):
    """The path the directory open as `fd` has right now. It is the kernel's answer (/proc/self/fd), so it follows a rename of
    the directory or of an ancestor, and it is accepted only if that path names this very directory (same device and inode:
    an unlinked directory, shown with a ` (deleted)` suffix, fails that test, and a directory whose real name ends in
    ` (deleted)` passes it). MountTableError when it cannot be told."""
    try:
        path = os.readlink(f"/proc/self/fd/{fd}")
        named = os.stat(path, follow_symlinks=False)
    except OSError as error:
        raise MountTableError(f"cannot tell where the directory is: {error.strerror}") from None
    if not path.startswith("/") or _ident(named) != _ident(os.fstat(fd)):
        raise MountTableError(f"the directory is no longer at {path}")
    return Path(path)


def _remove_staging(dir_fd):
    """Delete `staging` inside the run directory open as `dir_fd`. The mount check is made on the directory's path as it is
    now (`_fd_path`), for the object that is emptied. Nothing is deleted at or below a mount point or without a readable
    mount table. Returns None, or a sentence saying why `staging/` was left (never raises: a failed build's own error is
    the one the caller sees)."""
    try:
        info = os.stat("staging", dir_fd=dir_fd, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            _require_no_mount(_fd_path(dir_fd) / "staging")
            _remove_tree(dir_fd, "staging", os.fstat(dir_fd).st_dev)
        else:
            os.unlink("staging", dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except MountTableError as error:
        return f"staging/ left in place: {error}; nothing is deleted at or below a mount point or without the mount table"
    except OSError as error:
        return f"could not remove staging/: {error}"
    return None


class BuildRun:
    """One build's run directory: created, locked, `staging/` made. The lock is held until `release()` on success and until
    `close()` on failure, so no other prune takes the run while the build is still using it, pruning included. Everything
    the object does to the directory goes through the descriptor it opened, so a path swapped afterwards is not followed.

        run = BuildRun(path)
        try:
            ... build ...
            run.complete()
        finally:
            run.close()                            # staging/ removed (after a failure the lock is released too)
        try:
            prune(output, keep, current=run.path)  # only after a successful build; the run is locked: nobody else deletes it
        finally:
            run.release()

    Every build, `--verify-only` included, also prunes once at its start; the prune above is the second one, after a normal
    build's `close()`, and is not run for a check-only build.
    Cleanup problems are collected in `warnings` (nothing is written to stderr).
    """

    def __init__(self, path):
        self.path = Path(path)
        self.staging = self.path / "staging"
        self.warnings = []
        self._dir = self._lock = None
        self._completed = False
        os.mkdir(self.path, 0o700)
        self._real = _canonical(self.path)
        try:
            self._dir = os.open(self.path, _DIR_FLAGS)
            self._ident = _ident(os.fstat(self._dir))
            self._lock = os.open(LOCK_NAME, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self._dir)
            fcntl.flock(self._lock, fcntl.LOCK_EX)      # a pruner may hold it for a moment while it looks at the new run
            os.mkdir("staging", 0o700, dir_fd=self._dir)
        except BaseException:
            self._release()
            raise

    def complete(self):
        """The build's last step: every file of the run is written."""
        os.close(os.open(COMPLETE_NAME, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self._dir))
        self._completed = True

    def close(self):
        """Remove staging/. After a failure (no complete()) the lock is released as well; after complete() it is held until
        `release()`, except when this call itself is interrupted (Ctrl-C): then nobody else will release it, so it is
        released here."""
        try:
            if self._dir is not None:
                message = _remove_staging(self._dir)
                if message:
                    self.warnings.append(message)
        except BaseException:
            self._release()
            raise
        finally:
            if not self._completed:
                self._release()

    def release(self):
        """Let go of the run's lock and directory."""
        self._release()

    def discard(self):
        """--verify-only: remove the whole run directory (nothing at or below a mount point, or without the mount table),
        then release the lock. The directory entry itself is removed only if it still is the directory this object made."""
        emptied = False
        try:
            if self._dir is not None:
                _require_no_mount(_fd_path(self._dir))
                _empty(self._dir, os.fstat(self._dir).st_dev)
                emptied = True
        except MountTableError as error:
            self.warnings.append(f"{self.path} left in place: {error}; nothing is deleted at or below a mount point or "
                                 "without the mount table")
        except OSError as error:
            self.warnings.append(f"could not empty {self.path}: {error}")
        finally:
            self._release()
        if emptied:
            self._remove_entry()

    def _remove_entry(self):
        parent = None
        try:
            parent = os.open(self._real.parent, _DIR_FLAGS)
            info = os.stat(self._real.name, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISDIR(info.st_mode) or _ident(info) != self._ident:
                self.warnings.append(f"{self.path} is no longer the directory this build made; left alone")
                return
            os.rmdir(self._real.name, dir_fd=parent)
        except OSError as error:
            self.warnings.append(f"could not remove {self.path}: {error}")
        finally:
            if parent is not None:
                os.close(parent)

    def _release(self):
        for attribute in ("_lock", "_dir"):
            fd = getattr(self, attribute)
            if fd is not None:
                setattr(self, attribute, None)
                os.close(fd)


@dataclasses.dataclass
class Action:
    path: Path               # canonical, absolute
    reason: str
    size: int
    kind: str                # "run" | "staging" | "leftover"
    expect: str              # the state this must still be in at deletion: "finished", "abandoned" or "leftover"
    ident: tuple             # (st_dev, st_ino) of path when planned
    parent_ident: tuple      # the same for path.parent
    stamp_time: float = 0.0  # of the run the name (or the owning run) carries
    deleted: bool = False
    error: str = ""
    skipped: str = ""
    over_pin: bool = False   # a KEEP-pinned run past the --keep-pinned limit: deleted although KEEP is there

    @property
    def label(self):
        """run-<...> for a run, run-<...>/staging for a staging directory."""
        return f"{self.path.parent.name}/{self.path.name}" if self.kind == "staging" else self.path.name


def tree_size(path):
    """Disk bytes under `path` (st_blocks), without following symlinks. A mount point (also a same-device bind mount) is
    not entered, itself or below: nothing there would be deleted, and scanning it can take long; the rest of the tree is
    counted. Without a readable mount table only the entries directly in `path` are counted (no directory is entered)."""
    try:
        mounts = _mount_points()
    except MountTableError:
        mounts = None
    start = str(path)
    if mounts is not None and start in mounts:
        return 0
    total, pending = 0, [start]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    info = entry.stat(follow_symlinks=False)
                    total += info.st_blocks * 512
                    if stat.S_ISDIR(info.st_mode) and mounts is not None and entry.path not in mounts:
                        pending.append(entry.path)
        except OSError:
            continue
    return total


def _stamp_time(stamp):
    return datetime.datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()


def _ident(info):
    return (info.st_dev, info.st_ino)


def _exists(fd, name):
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False


def _has_package(fd):
    """True when the run holds what a build is for: an APK, or an Android App Bundle (a Google Play build has only play.aab)."""
    with _scan(fd) as entries:
        return any(e.name.endswith((".apk", ".aab")) and e.is_file(follow_symlinks=False) for e in entries)


def _probe(fd, stamp_time, now, hold=False, ignore_pin=False):
    """The state of the run directory open as `fd`: pinned, live, fresh, finished or abandoned. With hold=True the second
    value is the flocked lock descriptor, for the caller to close (None when pinned or live). With ignore_pin=True a KEEP
    file is not looked at: the state is what the run would be without it (used only for pins past the limit)."""
    if not ignore_pin and _exists(fd, KEEP_MARKER):
        return "pinned", None
    age, lock = now - stamp_time, None
    try:
        # O_NONBLOCK: a FIFO named .lab-run must not hang the open. Only a regular file is a lock file.
        lock = os.open(LOCK_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        pass
    except OSError:      # a symlink, a socket or unreadable: not ours to judge
        return "live", None
    try:
        if lock is not None:
            if not stat.S_ISREG(os.fstat(lock).st_mode):
                return "live", None
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return "live", None
            if _exists(fd, COMPLETE_NAME) and _has_package(fd):
                state = "finished"
            else:
                state = "abandoned" if age > IN_FLIGHT_GRACE else "fresh"
        elif age <= IN_FLIGHT_GRACE:
            state = "fresh"
        else:
            state = "finished" if _has_package(fd) else "abandoned"
        if hold and lock is not None:
            held, lock = lock, None
            return state, held
        return state, None
    finally:
        if lock is not None:
            os.close(lock)


def _is_pinned_run(out_fd, name):
    try:
        fd = os.open(name, _DIR_FLAGS, dir_fd=out_fd)
    except OSError:
        return False
    try:
        return _exists(fd, KEEP_MARKER)
    finally:
        os.close(fd)


def pinned_runs(output):
    """[(path, size)] of the runs in `output` that hold a KEEP file, newest first (the order `plan` uses to decide which pins
    stay). Read only; [] when the directory cannot be read."""
    found = []
    try:
        out_fd = os.open(output, _DIR_FLAGS)
    except OSError:
        return found
    try:
        with _scan(out_fd) as entries:
            names = [e.name for e in entries if e.is_dir(follow_symlinks=False)]
        for name in names:
            match = RUN_NAME.fullmatch(name)
            if match and _is_pinned_run(out_fd, name):
                found.append((match.group(2), name))
    finally:
        os.close(out_fd)
    return [(Path(output) / name, tree_size(Path(output) / name)) for _, name in sorted(found, reverse=True)]


def plan(output, keep=DEFAULT_KEEP, current=None, now=None, home=None, warn=_ignore, keep_pinned=None):
    """What prune would delete from `output`: a list of Action, nothing touched. [] when `output` is not managed.
    `keep_pinned` (None: `keep_pinned_limit()`, i.e. PBA_LAB_KEEP_PINNED or DEFAULT_KEEP_PINNED): of the runs holding a KEEP
    file only the newest this many are left alone; older ones become Actions (over_pin=True) unless still being built."""
    keep_pinned = keep_pinned_limit() if keep_pinned is None else keep_pinned
    if keep_pinned < 0:
        raise ValueError("--keep-pinned / PBA_LAB_KEEP_PINNED must be 0 or more")
    now = datetime.datetime.now(datetime.timezone.utc).timestamp() if now is None else now
    current = Path(current).name if current else None
    output = _canonical(output)
    if not is_managed(output, home):
        warn(f"{output} is not a lab output directory this tool created (no {OUTPUT_MARKER} marker, not a lab root): "
             "old runs there are left alone")
        return []
    try:
        out_fd = os.open(output, _DIR_FLAGS)
    except OSError:
        return []
    actions = []
    try:
        out_ident = _ident(os.fstat(out_fd))
        finished, pinned = [], []
        with _scan(out_fd) as entries:
            names = [(e.name, e.is_dir(follow_symlinks=False)) for e in entries]
        for name, is_dir in sorted(names, reverse=True):
            if not is_dir:                         # a symlink or file with a run's name is not a directory here
                continue
            leftover = LEFTOVER_RUN.fullmatch(name)
            if leftover:
                try:
                    _stamp_time(leftover.group(1))
                except ValueError:      # not a name this tool could have made: it is somebody's directory
                    warn(f"skipping {output / name}: {leftover.group(1)} is not a date")
                    continue
                actions.append(_leftover(out_fd, out_ident, output / name, name, warn))
                continue
            match = RUN_NAME.fullmatch(name)
            if not match:
                continue
            try:
                stamp_time = _stamp_time(match.group(2))
            except ValueError:
                warn(f"skipping {output / name}: {match.group(2)} is not a date")
                continue
            if name == current:
                if _is_pinned_run(out_fd, name):      # the run just built is never deleted, but it is the newest pin
                    pinned.append((match.group(2), name, output / name, None, stamp_time, None))
                continue
            try:
                fd = os.open(name, _DIR_FLAGS, dir_fd=out_fd)
            except OSError:
                continue
            try:
                info = os.fstat(fd)
                state, _ = _probe(fd, stamp_time, now)
                path = output / name
                if state == "pinned":
                    under, _ = _probe(fd, stamp_time, now, ignore_pin=True)
                    pinned.append((match.group(2), name, path, _ident(info), stamp_time, under))
                elif state == "abandoned":
                    actions.append(Action(path, "no completed build (failed or killed)", tree_size(path), "run",
                                          "abandoned", _ident(info), out_ident, stamp_time))
                elif state == "finished":
                    finished.append((match.group(2), name, path, _ident(info), stamp_time))
                    actions.extend(_staging_actions(fd, path, _ident(info), stamp_time))
            finally:
                os.close(fd)
        current_finished = _current_is_finished(out_fd, current, now)
        places = max(keep - current_finished, 0)      # the run just built takes one of the places
        for stamp, name, path, ident, stamp_time in finished[places:]:
            actions = [a for a in actions if not (a.kind == "staging" and a.path.parent == path)]
            actions.append(Action(path, f"older than the newest {keep} runs", tree_size(path), "run", "finished", ident,
                                  out_ident, stamp_time))
        # Only the newest `keep_pinned` pinned runs stay pinned. An older pinned run is deletable like any other when its
        # build is over (finished or abandoned); one still being built (live, fresh) is left, but takes a place.
        pinned.sort(key=lambda item: item[:2], reverse=True)
        for stamp, name, path, ident, stamp_time, under in pinned[keep_pinned:]:
            if under in ("finished", "abandoned"):
                actions.append(Action(path, f"pinned past the --keep-pinned limit ({keep_pinned})", tree_size(path), "run",
                                      under, ident, out_ident, stamp_time, over_pin=True))
        # A run (or leftover, or staging) holding results/ or a keystore is never deleted (see _apply_one): leave it out of the
        # plan, so a dry run does not promise a deletion --apply will refuse.
        device, kept = os.fstat(out_fd).st_dev, []
        for action in actions:
            if action is None:
                continue
            try:
                fd = os.open(str(action.path.relative_to(output)), _DIR_FLAGS, dir_fd=out_fd)
            except OSError:
                kept.append(action)
                continue
            try:
                protected = holds_protected(fd, device)
            finally:
                os.close(fd)
            if protected:
                warn(f"keeping {action.label}: holds results/ or a signing key (never deleted); remove it by hand if you mean to")
            else:
                kept.append(action)
        actions = kept
    finally:
        os.close(out_fd)
    return [a for a in actions if a is not None]


def _leftover(out_fd, out_ident, path, name, warn):
    try:
        info = os.stat(name, dir_fd=out_fd, follow_symlinks=False)
    except OSError:
        return None
    return Action(path, "left by an interrupted deletion", tree_size(path), "leftover", "leftover", _ident(info), out_ident)


def _staging_actions(run_fd, run_path, run_ident, stamp_time):
    """staging/ (or an interrupted `.pruning-staging-*`) inside a finished run: a killed build's leftover."""
    found = []
    with _scan(run_fd) as entries:
        names = [(e.name, e.is_dir(follow_symlinks=False)) for e in entries]
    for name, is_dir in names:
        if is_dir and (name == "staging" or LEFTOVER_STAGING.fullmatch(name)):
            path = run_path / name
            found.append(Action(path, "staging/ left by a killed build", tree_size(path), "staging", "finished",
                                _ident(os.stat(name, dir_fd=run_fd, follow_symlinks=False)), run_ident, stamp_time))
    return found


def _current_is_finished(out_fd, current, now):
    """1 when the run just built is a finished run: it takes one of the N places."""
    if not current:
        return 0
    try:
        fd = os.open(current, _DIR_FLAGS, dir_fd=out_fd)
    except OSError:
        return 0
    try:
        return int(_exists(fd, COMPLETE_NAME) and _has_package(fd) and not _exists(fd, KEEP_MARKER))
    finally:
        os.close(fd)


class MountTableError(OSError):
    """The mount table could not be read or understood: nothing is deleted without it."""


def _mount_points(mountinfo="/proc/self/mountinfo"):
    """The set of mount points (Linux /proc/self/mountinfo, which also shows same-device bind mounts). Raises
    MountTableError when the table is unreadable or empty: that is not an answer of "no"."""
    try:
        text = Path(mountinfo).read_bytes().decode("utf-8", "surrogateescape")
    except OSError as error:
        raise MountTableError(f"cannot read {mountinfo}: {error.strerror}") from None
    points = set()
    for line in text.splitlines():
        fields = line.split()
        if len(fields) > 4:
            points.add(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[4]))
    if not points:
        raise MountTableError(f"{mountinfo} lists no mounts")
    return points


def _mount_inside(path, mountinfo="/proc/self/mountinfo"):
    """True when `path` or anything below it is a mount point."""
    prefix = str(path)
    return any(mount == prefix or mount.startswith(prefix + "/") for mount in _mount_points(mountinfo))


def holds_protected(fd, device):
    """True when the directory open as `fd` holds, at any depth, an entry named like `results` or `lab-debug.keystore*`
    (conservative: any entry type, any error counts as yes). No symlink is followed; other devices are not entered."""
    try:
        if os.fstat(fd).st_dev != device:
            return False
        with _scan(fd) as entries:
            children = [(e.name, e.is_dir(follow_symlinks=False)) for e in entries]
        for name, is_dir in children:
            if is_protected_name(name):
                return True
            if is_dir:
                sub = os.open(name, _DIR_FLAGS, dir_fd=fd)
                try:
                    if holds_protected(sub, device):
                        return True
                finally:
                    os.close(sub)
    except OSError:
        return True
    return False


def _empty(fd, device):
    """Delete everything inside the directory open as `fd`, entry by entry relative to descriptors: no symlink is
    followed, no other device is entered."""
    if os.fstat(fd).st_dev != device:
        raise OSError("the directory is on another device")
    with _scan(fd) as entries:
        children = [(e.name, e.is_dir(follow_symlinks=False)) for e in entries]
    for child, is_dir in children:
        if is_dir:
            _remove_tree(fd, child, device)
        else:
            os.unlink(child, dir_fd=fd)


def _remove_tree(parent_fd, name, device):
    """Delete directory `name` of `parent_fd` with everything in it (see `_empty`)."""
    fd = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
    try:
        _empty(fd, device)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=parent_fd)


def _unclaim(parent_fd, claimed, name):
    """Give a claimed directory that is not ours to delete back its name, or, if the name is taken meanwhile, a `.kept-`
    name no prune ever touches (never replace what is there). Returns the name it has now."""
    try:
        os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        try:
            os.rename(claimed, name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
            return name
        except OSError:
            pass
    kept = f".kept-{name.lstrip('.')}-{secrets.token_hex(4)}"
    os.rename(claimed, kept, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
    return kept


def _apply_one(action, now, current):
    path, parent = action.path, action.path.parent
    if action.kind != "staging" and path.name == current:
        action.skipped = "the run just built"
        return
    if str(_canonical(parent)) != str(parent):
        action.skipped = f"{parent} is no longer a canonical path (a symlink in it)"
        return
    try:
        parent_fd = os.open(parent, _DIR_FLAGS)
    except OSError as error:
        action.skipped = f"cannot open {parent}: {error.strerror}"
        return
    child_fd = lock = None
    try:
        parent_info = os.fstat(parent_fd)
        if _ident(parent_info) != action.parent_ident:
            action.skipped = f"{parent} is not the directory that was planned"
            return
        info = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode) or _ident(info) != action.ident:
            action.skipped = "replaced since it was planned"
            return
        if info.st_dev != parent_info.st_dev:
            action.skipped = "a mount point is at or below it"
            return
        try:
            mounted = _mount_inside(path)
        except MountTableError as error:
            action.skipped = f"{error}: no deletion without the mount table"
            return
        if mounted:
            action.skipped = "a mount point is at or below it"
            return
        child_fd = os.open(path.name, _DIR_FLAGS, dir_fd=parent_fd)
        if _ident(os.fstat(child_fd)) != action.ident:
            action.skipped = "replaced since it was planned"
            return
        if holds_protected(child_fd, parent_info.st_dev):
            action.skipped = "holds results/ or a signing key (never deleted); remove it by hand if you mean to"
            return
        owner = parent_fd if action.kind == "staging" else child_fd
        state, lock = _probe(owner, action.stamp_time, now, hold=True, ignore_pin=action.over_pin)
        if action.kind == "leftover":       # already claimed by an earlier prune: finish it unless pinned or in use
            if state in ("pinned", "live"):
                action.skipped = "pinned (KEEP)" if state == "pinned" else "in use (locked)"
                return
            _empty(child_fd, parent_info.st_dev)
            os.rmdir(path.name, dir_fd=parent_fd)
            action.deleted = True
            return
        if state != action.expect:
            action.skipped = f"no longer eligible (now {state})"
            return
        if action.over_pin and not _exists(owner, KEEP_MARKER):
            action.skipped = "no longer pinned: the normal rule decides at the next prune"
            return
        token = secrets.token_hex(4)
        claimed = f".pruning-staging-{token}" if action.kind == "staging" else f".pruning-{path.name}-{token}"
        os.rename(path.name, claimed, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        # What the rename moved is whatever had the name at that instant. It is ours only if it is the directory that
        # was planned and opened (child_fd); anything else goes back untouched.
        got = os.stat(claimed, dir_fd=parent_fd, follow_symlinks=False)
        if not stat.S_ISDIR(got.st_mode) or _ident(got) != action.ident:
            action.skipped = f"what was claimed was not the planned directory; it is now {_unclaim(parent_fd, claimed, path.name)}"
            return
        if not action.over_pin and _exists(owner, KEEP_MARKER):      # pinned in the last instant
            where = _unclaim(parent_fd, claimed, path.name)
            action.skipped = "pinned (KEEP) at the last moment" + ("" if where == path.name else f"; it is now {where}")
            return
        if action.over_pin:       # claimed: drop the pin now, so an interrupted deletion is a plain leftover, not a hidden pin
            try:
                os.unlink(KEEP_MARKER, dir_fd=child_fd)
            except FileNotFoundError:
                pass
        _empty(child_fd, parent_info.st_dev)  # the verified object itself, not a name looked up again
        os.rmdir(claimed, dir_fd=parent_fd)
        action.deleted = True
    finally:
        for fd in (lock, child_fd, parent_fd):
            if fd is not None:
                os.close(fd)


def apply(actions, now=None, current=None):
    """Delete each planned Action after re-checking it (see the module doc). A refusal or failure is recorded on the
    Action (`skipped`, `error`), never raised."""
    now = datetime.datetime.now(datetime.timezone.utc).timestamp() if now is None else now
    current = Path(current).name if current else None
    for action in actions:
        try:
            _apply_one(action, now, current)
        except OSError as error:
            action.error = str(error)
    return actions


def _touch(dir_fd, name):
    try:
        os.close(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=dir_fd))
    except OSError:
        pass


@contextlib.contextmanager
def _prune_lock(dir_fd):
    """Yield True while this process holds the prune lock of the output directory open as `dir_fd`, False when another prune
    holds it (or the lock file is not a plain file)."""
    lock = None
    try:
        lock = os.open(PRUNE_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=dir_fd)
        held = False
        if stat.S_ISREG(os.fstat(lock).st_mode):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = True
            except BlockingIOError:
                pass
        yield held
    finally:
        if lock is not None:
            os.close(lock)


def run_retention(output, keep=DEFAULT_KEEP, current=None, apply_changes=True, now=None, home=None, warn=_ignore,
                  keep_pinned=None):
    """The whole policy for one output directory: (actions, busy). With apply_changes, planning and deleting happen under
    the directory's prune lock and the plan is made inside it, so two pruners never act on plans made apart.

    A pruner that finds the lock taken does not wait: it leaves a `.lab-prune-pending` note (made before it tried the lock)
    and returns busy. The holder looks for the note after it lets go of the lock and, while there is one, takes the lock
    again and plans again, so a build that completed after the holder's plan is usually covered without a later build or a
    manual clean (a run whose build still holds its run lock is skipped by that pass; that run is left for the next prune).
    There are at most PRUNE_PASSES passes, so a stream of contending prunes cannot hold a finished build for ever: a note
    still there after the last pass stays, and the next prune or `clean.py` services it. A note that cannot be removed (a
    directory with that name) is one pass. Without apply_changes: a plan only, nothing touched, no lock or note written."""
    keep_pinned = keep_pinned_limit() if keep_pinned is None else keep_pinned
    if not apply_changes:
        return plan(output, keep, current, now, home, warn, keep_pinned), False
    real = _canonical(output)
    if not is_managed(real, home):
        return plan(real, keep, current, now, home, warn, keep_pinned), False      # says why it does nothing, and returns []
    dir_fd = os.open(real, _DIR_FLAGS)
    done, first = [], True
    try:
        _touch(dir_fd, PRUNE_PENDING)
        for _ in range(PRUNE_PASSES):
            with _prune_lock(dir_fd) as held:
                if not held:
                    return done, first
                first = False
                try:
                    os.unlink(PRUNE_PENDING, dir_fd=dir_fd)      # this pass covers everything completed so far
                    cleared = True
                except FileNotFoundError:
                    cleared = True
                except OSError:
                    cleared = False
                done += apply(plan(real, keep, current, now, home, warn, keep_pinned), now=now, current=current)
            if not cleared or not _exists(dir_fd, PRUNE_PENDING):
                break
        return done, False
    finally:
        os.close(dir_fd)


def _write_log(output, keep, current, lines, home=None):
    """Best effort: `.lab-prune.log` in the output directory holds what the last prune that did the work reported (truncated
    each time). Retention writes nothing to stderr, so nothing a log reader does or fails to do can hold up a build."""
    try:
        real = _canonical(output)
        if not is_managed(real, home):
            return
        text = "\n".join([f"{datetime.datetime.now(datetime.timezone.utc):%Y-%m-%dT%H:%M:%SZ} prune keep={keep} "
                          f"current={Path(current).name if current else '-'}", *(lines or ["nothing to remove"])]) + "\n"
        dir_fd = os.open(real, _DIR_FLAGS)
        try:
            fd = os.open(LOG_NAME, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=dir_fd)
            try:
                os.ftruncate(fd, 0)
                os.write(fd, text.encode("utf-8", "replace"))
            finally:
                os.close(fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def prune(output, keep=DEFAULT_KEEP, current=None, home=None, keep_pinned=None):
    """The build.py hook, after a successful build and its `close()`, while the build still holds its run's lock: delete what
    the policy lists (see `run_retention`) and write what happened to `.lab-prune.log` in the output directory. Never raises
    and never writes to stderr or stdout: a build that has succeeded must not fail or hang because of housekeeping.
    `keep_pinned`: None means PBA_LAB_KEEP_PINNED or the default (see `keep_pinned_limit`); build.py may pass the parsed
    --keep-pinned value."""
    lines = []
    try:
        actions, busy = run_retention(output, keep, current, home=home, warn=lambda m: lines.append(f"warning: {m}"),
                                      keep_pinned=keep_pinned)
    except Exception as error:      # noqa: BLE001  (housekeeping must never turn a good build into a failure)
        lines.append(f"warning: skipped, {type(error).__name__}: {error}")
        actions, busy = [], False
    if busy:
        return []      # another prune holds the lock and looks again before it lets go: it covers this build's run
    for action in actions:
        if action.deleted:
            lines.append(f"removed {action.label} ({action.reason}, {human(action.size)})")
        elif action.skipped:
            lines.append(f"kept {action.label}: {action.skipped}")
        else:
            lines.append(f"could not remove {action.path}: {action.error}")
    _write_log(output, keep, current, lines, home)
    return actions


@dataclasses.dataclass
class StreamSweep:
    size: int = 0                                          # disk bytes deleted (without apply_changes: that would be)
    kept: list = dataclasses.field(default_factory=list)   # [(path relative to the stream, why)] left in place
    removed: bool = False                                  # the stream directory itself is gone (would be)
    skipped: str = ""                                      # why nothing was done at all


_STREAM_META = (STREAM_RECORD, PRUNE_LOCK, PRUNE_PENDING, LOG_NAME, OUTPUT_MARKER)


def is_protected_name(name):
    """results/ and the signing key (`lab-debug.keystore`, and anything named like it): never deleted by any tool here."""
    return name == RESULTS_DIR or name.startswith(KEYSTORE)


def read_stream_record(stream):
    """The dict in `<stream>/.stream.json`, or None when it is missing, not a plain file, not JSON or not an object."""
    path = Path(stream) / STREAM_RECORD
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 1 << 20:
            return None
        record = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _sweep(fd, device, rel, top, apply_changes, now, result):
    """Remove (or count) everything in the directory open as `fd` except protected names, runs that are pinned or in use, and
    other devices; True when nothing was kept, i.e. the directory itself may go."""
    with _scan(fd) as entries:
        children = [(e.name, e.is_dir(follow_symlinks=False)) for e in entries]
    clean, meta = True, []
    for name, is_dir in sorted(children):
        here = f"{rel}{name}"
        if is_protected_name(name):
            result.kept.append((here, "protected (results and keystores are never deleted)"))
            clean = False
            continue
        if top and name.startswith(".kept-"):      # a claimed directory that was given back under another name: no tool deletes it
            result.kept.append((here, "kept by an earlier prune (never deleted by a tool)"))
            clean = False
            continue
        if top and not is_dir and name in _STREAM_META:
            meta.append(name)
            continue
        lock = child = None
        try:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if not is_dir:
                if apply_changes:
                    os.unlink(name, dir_fd=fd)
                result.size += info.st_blocks * 512
                continue
            if info.st_dev != device:
                result.kept.append((here, "on another device"))
                clean = False
                continue
            child = os.open(name, _DIR_FLAGS, dir_fd=fd)
            if top and (RUN_NAME.fullmatch(name) or LEFTOVER_RUN.fullmatch(name)) and holds_protected(child, device):
                result.kept.append((here, "holds results/ or a signing key: the whole run stays"))
                clean = False
                continue
            if top and (RUN_NAME.fullmatch(name) or LEFTOVER_RUN.fullmatch(name)):
                state, lock = _probe(child, 0, now, hold=True)      # stamp 0: only "pinned" and "live" matter here
                if state in ("pinned", "live"):
                    result.kept.append((here, "pinned (KEEP)" if state == "pinned" else "in use (locked)"))
                    clean = False
                    continue
            if _sweep(child, device, here + "/", False, apply_changes, now, result):
                if apply_changes:
                    os.rmdir(name, dir_fd=fd)
                result.size += info.st_blocks * 512
            else:
                clean = False
        except OSError as error:
            result.kept.append((here, f"error: {error.strerror or error}"))
            clean = False
        finally:
            for held in (lock, child):
                if held is not None:
                    os.close(held)
    if top and clean:
        for name in meta:
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if apply_changes:
                    os.unlink(name, dir_fd=fd)
                result.size += info.st_blocks * 512
            except FileNotFoundError:
                pass
            except OSError as error:
                result.kept.append((name, f"error: {error.strerror or error}"))
                clean = False
    return clean


def remove_stream(stream, apply_changes=False, now=None, home=None):
    """Delete the stream directory `stream` (<lab root>/streams/NAME) except what must stay, or with apply_changes=False only
    count what that would delete. The caller decides that the stream is finished (lab/clean.py does: see its docstring); this
    is only the safe mechanism. Never deleted, whatever else is true: any entry named `results` or `lab-debug.keystore*` at
    any depth (its parents stay), a run holding KEEP or whose build holds its lock, anything on another device. No symlink is
    followed (a link is removed as a link). Descriptor-relative like the run deletion; refuses a path that is not canonical,
    not a stream of a lab root, a mount point at or below it, and a stream whose prune lock another process holds. The record
    `.stream.json` and the prune files go only when nothing else stays. Returns a StreamSweep; never raises on the file system."""
    now = datetime.datetime.now(datetime.timezone.utc).timestamp() if now is None else now
    result = StreamSweep()
    path = Path(stream)
    real = _canonical(path)
    if real != path.absolute() or real.parent.name != "streams" or not is_managed(real, home) \
            or is_protected_name(real.name):
        result.skipped = "not a stream directory of a lab root (or reached through a symlink)"
        return result
    try:
        if _mount_inside(real):
            result.skipped = "a mount point is at or below it"
            return result
    except MountTableError as error:
        result.skipped = f"{error}: no deletion without the mount table"
        return result
    parent_fd = fd = None
    try:
        parent_fd = os.open(real.parent, _DIR_FLAGS)
        fd = os.open(real.name, _DIR_FLAGS, dir_fd=parent_fd)
        if os.fstat(fd).st_dev != os.fstat(parent_fd).st_dev:
            result.skipped = "a mount point is at or below it"
            return result
        lock_context = _prune_lock(fd) if apply_changes else contextlib.nullcontext(True)
        with lock_context as held:
            if not held:
                result.skipped = "another prune (a build or another clean.py) is running here"
                return result
            clean = _sweep(fd, os.fstat(fd).st_dev, "", True, apply_changes, now, result)
            if clean:
                if apply_changes:
                    os.rmdir(real.name, dir_fd=parent_fd)
                result.removed = True
    except OSError as error:
        result.skipped = f"{type(error).__name__}: {error.strerror or error}"
    finally:
        for held_fd in (fd, parent_fd):
            if held_fd is not None:
                os.close(held_fd)
    return result
