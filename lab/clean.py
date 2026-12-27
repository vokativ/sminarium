#!/usr/bin/env python3
"""Show, and with --apply delete, old lab build output under ~/.phone-based-agent-android-lab-*.

Dry run by default: nothing is deleted without --apply. For every lab root, and every <root>/streams/NAME, it applies the build
scripts' retention policy (lab/android-lab-common/lab_retention.py, whose docstring is the full rule): keep the newest N
finished runs (--keep, PBA_LAB_KEEP, default 3), delete older ones and failed or killed ones (6 hours after they started),
never a run whose build still holds its lock, never a symlink, nothing but run-*/verify-* directories and a stale staging/
inside a run (also inside legacy per-stream directories and SDK roots: only the directory itself is kept). A run holding a
KEEP file is pinned, but only the newest M pinned runs per directory stay pinned (--keep-pinned, PBA_LAB_KEEP_PINNED,
default 2); older pinned runs are deleted like any other, and --apply does it. Each deletion is re-checked at the moment it
is done and goes through a rename first (a leftover of an interrupted deletion is finished without a new rename), under the
directory's prune lock (a directory a build or another cleaner is pruning is skipped).

What the report lists, per directory:
  - every pinned run with its size: "kept" (one of the newest M) or "past the limit" (--apply deletes it);
  - top-level directories that retention does not know (l5/, split-* and the like) and that are larger than 500 MiB:
    report only, never deleted;
  - for a stream (<root>/streams/NAME) with a `.stream.json` (written by build.py --stream: the worktree path and branch it
    was built from): whether it is DEAD. Dead = ALL of: its worktree is not in `git worktree list` and its directory is not
    on disk (a separate clone counts as alive); its branch is no local or remote branch; its newest run directory is more
    than 3 days old. A dead stream is deleted only by `--apply --streams`, everything in it except results/ and
    lab-debug.keystore* (never touched, at any depth), any run directory that holds one of those anywhere inside (the whole
    run stays, so it is never left hollow), `.kept-*` directories, runs holding KEEP and runs still locked; the stream
    directory stays when anything is left. Ordinary retention refuses a run that holds results/ or a keystore the same way.
    A stream without `.stream.json`, or whose record has no worktree path or no branch name (git failed when it was written;
    only the branch "HEAD" is a known detached checkout), is never deleted: it is reported (the first with a hint to delete
    it by hand).
It also lists:
  - every pba-* Android virtual device (names as lab/pba_avd.py makes them: pba-[a-z0-9][a-z0-9-]*; in $ANDROID_AVD_HOME,
    else ~/.android/avd, which is reported, not entered, when it is a symlink) with its size; --apply deletes
    `pba-NAME.avd/` and `pba-NAME.ini`
    (a device with a lock file inside, an emulator probably running, is skipped; so is one whose lifecycle lock
    `pba-NAME.pba-lock` another process holds: lab/pba_avd.py run holds it from before it creates the AVD until after it
    deleted it ("in use by pba_avd.py"), in the dry run too; a lock nobody holds is stale and is deleted with the AVD; a
    lock path that is a symlink or not a regular file leaves the AVD alone; no other AVD is ever touched, no symlink
    is followed);
  - harness cache versions that nothing pins ("unpinned harness versions"): the directories ~/.phone-agent-harness-cache/
    harnesses/NAME-VERSION and legacy top-level directories that no inputs.lock.json names, by path or by the SHA-256 of a
    file inside, on main, on origin/main, on any local branch or in any registered worktree's files, and that harnesses.json
    and vibe.json in the cache do not name (a re-stage writes them before the locks). `--apply --harness-cache` deletes
    them; the whole judgement and deletion runs under the cache's `.staging.lock` (the lock stage_harnesses.py holds from its
    first write until it has published harnesses.json and vibe.json), taken without waiting: while staging runs, nothing is
    judged or deleted ("staging is running: harness cache not judged"). A legacy directory that source code under lab/ or
    scripts/ still names, and everything this tool cannot judge
    (git fails, `git worktree list` fails, a worktree cannot be read, a lock or manifest cannot be read), is reported only;
  - per-stream and legacy directories (~/.phone-based-agent-android-lab-auth-R and the like) whose worktree is gone, and
    streams without `.stream.json` that no worktree or branch seems to match: by hand only;
  - emulator SDK roots (a directory with sdk/system-images) and their size;
  - copies of the harness cache outside ~ (under ~/.claude/jobs/*/tmp/).
Never touched by any option: every results/ directory, every lab-debug.keystore, the SDK, any AVD that is not pba-*.

Usage: python3 lab/clean.py [--apply] [--keep N] [--keep-pinned M] [--streams] [--harness-cache]
"""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

REPOSITORY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent / "android-lab-common"))
import lab_retention as lr  # noqa: E402

KINDS = ("auth", "tools", "omp", "pi", "webview")
CACHE_NAME = ".phone-agent-harness-cache"
DEAD_STREAM_DAYS = 3
LOCK_FILE = "inputs.lock.json"
AVD_PREFIX = "pba-"
AVD_NAME = re.compile(r"pba-[a-z0-9][a-z0-9-]*")      # the same names as NAME in lab/pba_avd.py (matched whole)
LIFECYCLE_LOCK_SUFFIX = ".pba-lock"                   # <avd home>/<name>.pba-lock: lab/pba_avd.py run's lifecycle lock
# Top-level names of an output directory that retention or the build scripts own: not "unknown".
KNOWN_PREFIXES = ("run-", "verify-", ".lab-", ".pruning-", ".kept-")
KNOWN_DIRECTORIES = ("streams", "sdk", lr.RESULTS_DIR)


def worktrees(repository=REPOSITORY):
    """[(path, branch)] from `git worktree list --porcelain`, or None when git cannot say."""
    try:
        done = subprocess.run(["git", "-C", str(repository), "worktree", "list", "--porcelain"],
                              capture_output=True, text=True, check=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    found, path, branch = [], None, ""
    for line in done.stdout.splitlines() + [""]:
        if line.startswith("worktree "):
            path, branch = line[len("worktree "):], ""
        elif line.startswith("branch "):
            branch = line[len("branch "):].removeprefix("refs/heads/")
        elif not line and path is not None:
            found.append((path, branch))
            path = None
    return found


def git_branches(repository=REPOSITORY):
    """The set of local and remote branch names (a remote's `origin/x` counts as `x`), or None when git cannot say."""
    try:
        done = subprocess.run(["git", "-C", str(repository), "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes"],
                              capture_output=True, text=True, check=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    names = set()
    for ref in done.stdout.split():
        if ref.startswith("refs/heads/"):
            names.add(ref[len("refs/heads/"):])
        elif ref.startswith("refs/remotes/"):
            names.add(ref[len("refs/remotes/"):].partition("/")[2])
    return names


GENERIC = {"lab", "build", "test", "wt", "pba"}


def tokens(text):
    return {token for token in re.split(r"[-_./\s]+", text.lower()) if token and token not in GENERIC}


def worktree_matches(name, trees):
    """True when a word of `name` is a word of some worktree's directory name or branch (a heuristic for hints only, never for
    a deletion: streams are named by hand, e.g. stream R for the worktree ~/Work/pba-wt/R or branch area2/R-fgs)."""
    wanted = tokens(name)
    return any(wanted & (tokens(Path(path).name) | tokens(branch)) for path, branch in trees)


def classify(entry_name):
    """('root', kind) for a main lab root, ('legacy', suffix) for a per-stream directory beside it, else ('other', '')."""
    rest = entry_name[len(lr.ROOT_PREFIX):]
    for kind in KINDS:
        if rest == kind:
            return "root", kind
        if rest.startswith(kind) and rest != kind:
            suffix = rest[len(kind):].lstrip("-_")
            if suffix:
                return "legacy", suffix
    return "other", ""


def lab_roots(home):
    roots = []
    with os.scandir(home) as entries:
        for entry in sorted(entries, key=lambda e: e.name):
            if entry.name.startswith(lr.ROOT_PREFIX):
                roots.append(Path(entry.path))
    return roots


def real_dir(path):
    return path.is_dir() and not path.is_symlink()


def sdk_root(root):
    return real_dir(root / "sdk" / "system-images")


def cache_copies(home):
    found = []
    for pattern in (".claude/jobs/*/tmp/*/" + CACHE_NAME, ".claude/jobs/*/tmp/" + CACHE_NAME):
        found += [p for p in home.glob(pattern) if real_dir(p)]
    return sorted(found)


def unknown_big_dirs(directory, threshold=None):
    """[(name, bytes)] of the top-level real directories of `directory` that retention does not know and that are bigger than
    `threshold`: hand-made experiment directories. Report only."""
    found, threshold = [], lr.UNKNOWN_BIG_DIR if threshold is None else threshold
    try:
        with os.scandir(directory) as entries:
            names = sorted(e.name for e in entries if e.is_dir(follow_symlinks=False))
    except OSError:
        return found
    for name in names:
        if name in KNOWN_DIRECTORIES or name.startswith(KNOWN_PREFIXES):
            continue
        size = lr.tree_size(Path(directory) / name)
        if size > threshold:
            found.append((name, size))
    return found


def unknown_lines(directory, indent):
    return [f"{indent}UNKNOWN DIRECTORY {name}/  ({lr.human(size)}): not made by the build scripts or retention; report only, "
            f"never deleted. Delete it by hand when its results are copied to private-artifacts/"
            for name, size in unknown_big_dirs(directory)]


def pin_lines(output, keep_pinned, indent):
    """One line per pinned run (a KEEP file): kept, or past the limit (the plan that follows deletes it)."""
    pins = lr.pinned_runs(output)
    lines = []
    for index, (path, size) in enumerate(pins):
        verdict = (f"kept (one of the newest {keep_pinned})" if index < keep_pinned
                   else f"past the limit of {keep_pinned}: --apply deletes it unless its build is still running")
        lines.append(f"{indent}pinned {path.name}  ({lr.human(size)}): {verdict}")
    return lines


def retention_lines(output, keep, apply, indent="  ", home=None, keep_pinned=None):
    """Apply (or plan) the policy to one output directory; returns (lines, freed_bytes). One directory's failure is
    a line in the report, never the end of the walk."""
    lines, freed = [], 0
    try:
        limit = lr.keep_pinned_limit() if keep_pinned is None else keep_pinned
        lines += pin_lines(output, limit, indent)
        actions, busy = lr.run_retention(output, keep, apply_changes=apply, home=home, keep_pinned=limit,
                                         warn=lambda message: lines.append(f"{indent}warning: {message}"))
    except Exception as error:      # noqa: BLE001
        return lines + [f"{indent}skipped: {type(error).__name__}: {error}"], 0
    if busy:
        return lines + [f"{indent}another prune (a build or another clean.py) is running here: skipped"], 0
    for action in actions:
        if action.deleted:
            lines.append(f"{indent}deleted {action.label}: {action.reason}, {lr.human(action.size)}")
            freed += action.size
        elif apply and action.skipped:
            lines.append(f"{indent}kept {action.label}: {action.skipped}")
        elif apply:
            lines.append(f"{indent}COULD NOT delete {action.label}: {action.error}")
        else:
            lines.append(f"{indent}would delete {action.label}: {action.reason}, {lr.human(action.size)}")
            freed += action.size
    if not actions:
        lines.append(f"{indent}nothing to delete")
    return lines, freed


# ---- streams of finished worktrees -------------------------------------------------------------------------------------

def _same_path(left, right):
    return left == right or os.path.realpath(left) == os.path.realpath(right)


def newest_run_time(stream):
    """The newest mtime among the stream's run-*/verify-* directories; without any, the mtime of `.stream.json`; None when
    neither can be read."""
    newest = None
    try:
        with os.scandir(stream) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False) and (lr.RUN_NAME.fullmatch(entry.name) or lr.LEFTOVER_RUN.fullmatch(entry.name)):
                    newest = max(newest or 0, entry.stat(follow_symlinks=False).st_mtime)
        if newest is None:
            newest = os.lstat(Path(stream) / lr.STREAM_RECORD).st_mtime
    except OSError:
        return newest
    return newest


def stream_verdict(stream, trees, branches, now=None):
    """(state, text) for a stream directory. state: "unrecorded" (no usable .stream.json: never deleted), "unknown" (a
    record, but git or the record cannot say: no worktree path, or no branch name; only the explicit branch "HEAD" is a known
    detached checkout), "alive" (its worktree or branch exists), "recent" (gone, but the newest run
    is not older than DEAD_STREAM_DAYS), "dead" (deletable by --apply --streams)."""
    now = time.time() if now is None else now
    record = lr.read_stream_record(stream)
    if record is None:
        return "unrecorded", "no .stream.json (built before it was written): never deleted automatically"
    worktree, branch = record.get("worktree"), record.get("branch")
    worktree = worktree if isinstance(worktree, str) else ""
    branch = branch if isinstance(branch, str) else ""
    if not worktree:
        return "unknown", "its .stream.json records no worktree path (git failed when it was written): never deleted"
    if trees is None or branches is None:
        return "unknown", "git cannot list worktrees or branches now: not judged"
    if any(_same_path(worktree, path) for path, _ in trees):
        return "alive", f"worktree {worktree} exists"
    if os.path.isdir(worktree):      # a separate clone (not a registered worktree of this repository) is still there
        return "alive", f"worktree directory {worktree} exists on disk"
    if not branch:
        return "unknown", "its .stream.json records no branch (git failed when it was written): never deleted"
    if branch != "HEAD" and branch in branches:
        return "alive", f"branch {branch} exists"
    newest = newest_run_time(stream)
    if newest is None:
        return "unknown", "cannot tell how old its newest run is: not judged"
    days = (now - newest) / 86400
    gone = f"worktree {worktree} and branch {branch if branch != 'HEAD' else '(detached)'} are gone"
    if days <= DEAD_STREAM_DAYS:
        return "recent", f"{gone}, but its newest run is only {days:.1f} days old (more than {DEAD_STREAM_DAYS} needed)"
    return "dead", f"{gone}, newest run {days:.0f} days old"


def stream_lines(stream, label, trees, branches, apply, streams, indent, now=None, home=None):
    """(lines, bytes counted for the total) for the stream's verdict, and its deletion when apply and streams."""
    state, text = stream_verdict(stream, trees, branches, now)
    if state == "unrecorded":
        hint = (f"; no worktree or branch matches '{stream.name}': probably finished, delete the stream directory by hand"
                if trees is not None and not worktree_matches(stream.name, trees) else "")
        return [f"{indent}{text}{hint}"], 0
    if state != "dead":
        return [f"{indent}stream {state}: {text}"], 0
    delete = apply and streams
    result = lr.remove_stream(stream, apply_changes=delete, now=now, home=home)
    if result.skipped:
        return [f"{indent}DEAD STREAM: {text}; not removed: {result.skipped}"], 0
    leftovers = [f"{indent}  kept {path}: {why}" for path, why in result.kept]
    if delete:
        head = (f"{indent}deleted the dead stream {label}: {text}, {lr.human(result.size)}" if result.removed else
                f"{indent}emptied the dead stream {label} except what stays: {text}, {lr.human(result.size)}")
    else:
        head = (f"{indent}DEAD STREAM {label}: {text}; `--apply --streams` would delete {lr.human(result.size)}"
                + ("" if result.removed else " and keep the directory for what must stay"))
    return [head] + leftovers, result.size if streams else 0


# ---- pba-* emulators ---------------------------------------------------------------------------------------------------

def avd_home(home):
    """Where pba_avd.py puts AVDs: $ANDROID_AVD_HOME, else ~/.android/avd."""
    given = os.environ.get("ANDROID_AVD_HOME")
    return Path(given) if given else Path(home) / ".android" / "avd"


def pba_avds(home):
    """[(name, avd_dir or None, ini or None)] for each pba-* AVD under the AVD home whose name is one lab/pba_avd.py can make
    (AVD_NAME), real entries only (a symlink is not listed as deletable). A symlinked AVD home is not entered: avd_lines
    reports it."""
    home_dir = avd_home(home)
    if not real_dir(home_dir):
        return []
    names = set()
    with os.scandir(home_dir) as entries:
        for entry in entries:
            for suffix in (".avd", ".ini"):
                if entry.name.endswith(suffix) and AVD_NAME.fullmatch(entry.name[:-len(suffix)]):
                    names.add(entry.name[:-len(suffix)])
    found = []
    for name in sorted(names):
        avd, ini = home_dir / (name + ".avd"), home_dir / (name + ".ini")
        found.append((name, avd if real_dir(avd) else None, ini if ini.is_file() and not ini.is_symlink() else None))
    return found


def _in_use(avd):
    """True when the AVD directory holds a lock file or directory (the emulator keeps *.lock while it runs)."""
    try:
        with os.scandir(avd) as entries:
            return any(entry.name.endswith(".lock") for entry in entries)
    except OSError:
        return True


def _lifecycle_lock(home_dir, name):
    """Probe `<home_dir>/<name>.pba-lock`, the lifecycle lock lab/pba_avd.py run holds from before it creates the AVD until
    after it deleted it. Returns (state, fd): "none" (no lock file, fd None), "held" (another process holds the flock, fd
    None), "odd" (a symlink or not a regular file: never opened further, fd None) or "stale" (nobody holds it; fd is open
    with the exclusive flock taken, which the caller closes: holding it keeps a starting run out while the AVD is deleted)."""
    path = home_dir / (name + LIFECYCLE_LOCK_SUFFIX)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return "none", None
    except OSError:
        return "odd", None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            return "odd", None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return "held", None
        if not _names_inode(path, fd):   # unlinked and recreated while we opened it: a new run holds the new file
            os.close(fd)
            return "replaced", None
    except BaseException:
        os.close(fd)
        raise
    return "stale", fd


def _names_inode(path, fd):
    """True when `path` still names the very file `fd` is open on (same device and inode, not a symlink)."""
    try:
        now, mine = os.lstat(path), os.fstat(fd)
    except OSError:
        return False
    return (now.st_dev, now.st_ino) == (mine.st_dev, mine.st_ino)


def _remove_directory(parent, name):
    """Delete the real directory `name` of `parent` descriptor-relative (lab_retention's deleter: no symlink followed, no
    other device entered), refusing a mount point at or below. Raises OSError."""
    path = Path(parent) / name
    if lr._mount_inside(path):
        raise OSError("a mount point is at or below it")
    parent_fd = os.open(parent, lr._DIR_FLAGS)
    try:
        lr._remove_tree(parent_fd, name, os.fstat(parent_fd).st_dev)
    finally:
        os.close(parent_fd)


def avd_lines(home, apply):
    """(lines, bytes) for the pba-* AVDs; with apply they are deleted (never any other AVD)."""
    lines, total = [], 0
    home_dir = avd_home(home)
    if home_dir.is_symlink():
        return [f"  {home_dir} is a symlink: not entered, no pba-* AVD there is listed or deleted; delete them by hand "
                f"(python3 lab/pba_avd.py list)"], 0
    for name, avd, ini in pba_avds(home):
        size = (lr.tree_size(avd) if avd else 0) + (os.lstat(ini).st_blocks * 512 if ini else 0)
        label = f"{home_dir}/{name}"
        odd = [entry for entry, real in ((home_dir / (name + ".avd"), avd), (home_dir / (name + ".ini"), ini))
               if real is None and os.path.lexists(entry)]
        if odd or (avd is None and ini is None):
            lines.append(f"  {label}: {', '.join(e.name for e in odd) or 'nothing'} is a symlink or not a plain "
                         f"file/directory: this AVD is not touched")
            continue
        lock_state, lock_fd = _lifecycle_lock(home_dir, name)
        if lock_state == "odd":
            lines.append(f"  kept {label}: {name}{LIFECYCLE_LOCK_SUFFIX} is a symlink or not a regular file: this AVD is "
                         f"not touched")
            continue
        if lock_state in ("held", "replaced"):
            lines.append(f"  kept {label}.avd: in use by pba_avd.py (lifecycle lock "
                         f"{'held' if lock_state == 'held' else 'replaced'})")
            continue
        if not apply:
            if lock_fd is not None:
                os.close(lock_fd)
            lines.append(f"  {label}.avd  ({lr.human(size)}): would delete the AVD directory and its .ini")
            total += size
            continue
        try:
            if avd is not None and _in_use(avd):
                lines.append(f"  kept {label}.avd: a lock file is inside (emulator running?); stop it or delete by hand")
                continue
            if lock_fd is not None and not _names_inode(home_dir / (name + LIFECYCLE_LOCK_SUFFIX), lock_fd):
                lines.append(f"  kept {label}.avd: in use by pba_avd.py (lifecycle lock replaced)")
                continue
            try:
                if avd is not None:
                    _remove_directory(home_dir, avd.name)
                if ini is not None:
                    os.unlink(ini)
                if lock_state == "stale":
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(home_dir / (name + LIFECYCLE_LOCK_SUFFIX))   # still holding its flock
                lines.append(f"  deleted {label}.avd and .ini  ({lr.human(size)})")
                total += size
            except OSError as error:
                lines.append(f"  COULD NOT delete {label}: {error.strerror or error}")
        finally:
            if lock_fd is not None:
                os.close(lock_fd)
    return lines, total


# ---- harness cache: versions no inputs.lock.json pins -------------------------------------------------------------------

def _git(repository, *args):
    """stdout of `git -C repository args`, None when git fails (an exit status other than 0, or cannot run)."""
    try:
        done = subprocess.run(["git", "-C", str(repository), *args], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _lock_pins(text, paths, hashes):
    """Add what one inputs.lock.json pins: the paths in "files", "links" and "trees", and the SHA-256 of each file."""
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("not an object")
    for key in ("files", "links", "trees"):
        section = data.get(key, {})
        if not isinstance(section, dict):
            raise ValueError(f'"{key}" is not an object')
        paths.update(section)
        if key == "files":
            hashes.update(value for value in section.values() if isinstance(value, str))


def _ref_pins(repository, ref, paths, hashes):
    """Add the pins of every inputs.lock.json in the tree of `ref`. Returns (locks found, problem text or "")."""
    found = 0
    listing = _git(repository, "ls-tree", "-r", "--name-only", ref)
    if listing is None:
        return found, f"git ls-tree {ref} failed"
    for path in listing.splitlines():
        if Path(path).name == LOCK_FILE:
            text = _git(repository, "show", f"{ref}:{path}")
            if text is None:
                return found, f"git show {ref}:{path} failed"
            _lock_pins(text, paths, hashes)
            found += 1
    return found, ""


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def manifest_pins(cache):
    """(set of cache-relative paths, problem): what harnesses/harnesses.json and harnesses/vibe.json in the cache name. A
    re-stage writes new versions and these manifests before any inputs.lock.json is updated, so a version they name is pinned.
    A string counts relative to the cache and to its harnesses/ directory (the manifests hold paths relative to their own
    directory, or absolute paths into the cache)."""
    pins, cache = set(), Path(cache)
    for name in ("harnesses.json", "vibe.json"):
        path = cache / "harnesses" / name
        try:
            text = path.read_text()
        except FileNotFoundError:
            continue
        except OSError as error:
            return pins, f"{path} cannot be read: {error}"
        try:
            data = json.loads(text)
        except ValueError as error:
            return pins, f"{path} is not JSON: {error}"
        for string in _strings(data):
            relative = string
            if os.path.isabs(string):
                try:
                    relative = os.path.relpath(string, cache)
                except ValueError:
                    continue
                if relative.startswith(".."):
                    continue
            relative = relative.removeprefix("./")
            if relative.startswith("../") or os.path.isabs(relative) or not relative:
                continue
            pins.add(relative)
            pins.add("harnesses/" + relative)
    return pins, ""


def collect_pins(repository=REPOSITORY, trees=None):
    """(paths, hashes, problem): everything pinned by an inputs.lock.json on main, on origin/main (when it exists), on every
    local branch, and in the checked-out files of every registered worktree. `trees` None (git could not list worktrees), a
    worktree whose files cannot be read and a detached worktree whose directory is gone all make `problem` a text: then
    nothing may be judged unpinned (a deletion needs every source of pins read)."""
    paths, hashes, found = set(), set(), 0
    if trees is None:
        return paths, hashes, "git worktree list failed"
    refs = ["main"] + (["origin/main"] if _git(repository, "rev-parse", "--verify", "--quiet", "origin/main") is not None else [])
    branches = _git(repository, "for-each-ref", "--format=%(refname)", "refs/heads")
    if branches is None:
        return paths, hashes, "git for-each-ref failed"
    refs += [ref for ref in branches.split() if ref != "refs/heads/main"]
    refs += [f"refs/heads/{branch}" for _, branch in trees if branch and f"refs/heads/{branch}" not in refs and branch != "main"]
    try:
        for ref in refs:
            count, problem = _ref_pins(repository, ref, paths, hashes)
            if problem:
                return paths, hashes, problem
            found += count
        for tree, branch in trees:
            if not os.path.isdir(tree):
                if branch:
                    continue          # its directory is gone; its branch (read above) is all that is left of it
                return paths, hashes, f"worktree {tree} (detached) is missing: its lock files cannot be read"
            listing = _git(tree, "ls-files", "--", "*" + LOCK_FILE)
            if listing is None:
                return paths, hashes, f"git ls-files in {tree} failed"
            for path in listing.splitlines():
                if Path(path).name != LOCK_FILE:
                    continue
                try:
                    _lock_pins(Path(tree, path).read_text(), paths, hashes)
                except FileNotFoundError:
                    continue          # in the index but deleted in that worktree: pins nothing there
                found += 1
    except (OSError, ValueError) as error:
        return paths, hashes, f"a {LOCK_FILE} cannot be read: {error}"
    if not found:
        return paths, hashes, f"no {LOCK_FILE} found on main"
    return paths, hashes, ""


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _hash_pinned(directory, hashes):
    """The first file inside `directory` (symlinks not followed) whose SHA-256 a lock records, as a relative path, or None."""
    for current, directories, files in os.walk(directory):
        directories[:] = [d for d in directories if not os.path.islink(os.path.join(current, d))]
        for name in files:
            path = os.path.join(current, name)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            try:
                if _sha256(path) in hashes:
                    return os.path.relpath(path, directory)
            except OSError:
                return "(unreadable file: not judged)"
    return None


def _named_in_source(name, repository, trees):
    """The first file under lab/ or scripts/ (other than a lock file) that names `name`, on main or in a worktree checkout;
    "(git failed)" when git cannot answer, None when nothing does."""
    sources = [(repository, ["main"])] + [(tree, []) for tree, _ in trees or [] if os.path.isdir(tree)]
    for where, ref in sources:
        try:
            done = subprocess.run(["git", "-C", str(where), "grep", "-l", "-F", "-e", name, *ref, "--", "lab", "scripts"],
                                  capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.SubprocessError):
            return "(git failed)"
        if done.returncode not in (0, 1):
            return "(git failed)"
        for line in done.stdout.splitlines():
            if Path(line).name != LOCK_FILE:
                return line
    return None


def harness_candidates(cache):
    """[(relative name, path, kind)]: harnesses/NAME-VERSION directories ("version") and legacy top-level directories
    ("legacy"). Real directories only, no hidden ones."""
    found = []
    harnesses = cache / "harnesses"
    if real_dir(harnesses):
        with os.scandir(harnesses) as entries:
            found += [(f"harnesses/{e.name}", Path(e.path), "version") for e in entries
                      if e.is_dir(follow_symlinks=False) and not e.name.startswith(".")]
    with os.scandir(cache) as entries:
        found += [(e.name, Path(e.path), "legacy") for e in entries
                  if e.is_dir(follow_symlinks=False) and e.name != "harnesses" and not e.name.startswith(".")]
    return sorted(found)


def harness_lines(home, apply, delete, repository=REPOSITORY, trees=None):
    """(lines, bytes) for the harness cache's unpinned versions; deleted only when apply and delete (--harness-cache). The
    whole judge-and-delete runs under the cache's staging lock (lr.cache_lock), taken without waiting: while
    stage_harnesses.py holds it nothing is judged or deleted (a version it wrote is not in harnesses.json yet)."""
    cache = Path(home) / CACHE_NAME
    if cache.is_symlink() or not cache.is_dir():
        return [], 0
    with contextlib.ExitStack() as stack:
        try:
            held = stack.enter_context(lr.cache_lock(cache, wait=False, create=apply and delete))
        except OSError as error:
            return [f"\n{cache}", f"  cannot take {lr.STAGING_LOCK} ({error.strerror or error}): harness cache not judged, "
                                  f"nothing is deleted"], 0
        if not held:
            return [f"\n{cache}", f"  staging is running ({lr.STAGING_LOCK} is held): harness cache not judged, nothing is "
                                  f"deleted"], 0
        return _harness_lines_locked(cache, apply, delete, repository, trees)


def _harness_lines_locked(cache, apply, delete, repository, trees):
    candidates = harness_candidates(cache)
    if not candidates:
        return [], 0
    paths, hashes, problem = collect_pins(repository, trees)
    manifest, manifest_problem = manifest_pins(cache)
    paths |= manifest
    problem = problem or manifest_problem
    lines = [f"\n{cache}  ({lr.human(lr.tree_size(cache))})"]
    if problem:
        return lines + [f"  cannot tell what is pinned ({problem}): no version is judged, nothing is deleted"], 0
    total, unpinned = 0, []
    for name, path, kind in candidates:
        if any(key == name or key.startswith(name + "/") for key in paths):
            continue
        by_hash = _hash_pinned(path, hashes)
        if by_hash:
            lines.append(f"  {name}: pinned by the SHA-256 of {by_hash}" if not by_hash.startswith("(")
                         else f"  {name}: {by_hash}; kept")
            continue
        named = _named_in_source(name, repository, trees) if kind == "legacy" else None
        size = lr.tree_size(path)
        if named:
            lines.append(f"  {name}  ({lr.human(size)}): not in any inputs.lock.json, but {named} names it; report only")
            continue
        unpinned.append((name, path, size))
    for name, path, size in unpinned:
        if not (apply and delete):
            lines.append(f"  unpinned harness version {name}  ({lr.human(size)}): no inputs.lock.json on main, origin/main, any "
                         f"local branch or any worktree's checked-out files pins it, and no manifest in the cache names it"
                         + ("; `--apply --harness-cache` deletes it" if not delete else "; --apply deletes it"))
            total += size if delete else 0
            continue
        try:
            _remove_directory(path.parent, path.name)
            lines.append(f"  deleted unpinned harness version {name}  ({lr.human(size)})")
            total += size
        except OSError as error:
            lines.append(f"  COULD NOT delete {name}: {error.strerror or error}")
    if not unpinned:
        lines.append("  no unpinned harness versions")
    return lines, total


# ---- the walk ----------------------------------------------------------------------------------------------------------

def report(home, keep, apply, trees, write=print, keep_pinned=None, streams=False, harness_cache=False, branches=None,
           repository=REPOSITORY, now=None):
    """Walk the lab roots under `home`; returns the bytes deleted (apply) or that --apply would delete. `streams` and
    `harness_cache` are the --streams and --harness-cache flags: without them dead streams and unpinned harness versions are
    reported, never deleted. `branches` is the set of branch names (None: git could not say, so no stream is judged)."""
    total = 0
    verb = "deleted" if apply else "would delete"
    for root in lab_roots(home):
        name = "~/" + root.name
        if root.is_symlink() or not root.is_dir():
            write(f"{name}: not a real directory, skipped")
            continue
        kind, detail = classify(root.name)
        write(f"\n{name}  ({lr.human(lr.tree_size(root))})")
        if kind == "legacy":
            gone = trees is not None and not worktree_matches(detail, trees)
            write(f"  per-stream directory from before --stream (builds now use <root>/streams/NAME)"
                  + (f"; no worktree or branch matches '{detail}': probably finished, delete the directory by hand "
                     f"if its builds are not needed" if gone else ""))
        elif kind == "other":
            write("  not a build output directory of a lab script")
        if sdk_root(root):
            write(f"  EMULATOR SDK ROOT ({lr.human(lr.tree_size(root / 'sdk'))} in sdk/): report only, never deleted. "
                  f"Delete the directory when probing is done and the results are copied to private-artifacts/ "
                  f"(or install the images into ~/Android/Sdk with sdkmanager instead).")
        outputs = [(root, "")]
        streams_dir = root / "streams"
        if real_dir(streams_dir):
            try:
                outputs += [(Path(e.path), "streams/" + e.name) for e in sorted(os.scandir(streams_dir), key=lambda e: e.name)
                            if e.is_dir(follow_symlinks=False)]
            except OSError as error:
                write(f"  streams/: cannot be listed ({error.strerror}), skipped")
        for output, label in outputs:
            indent = "    " if label else "  "
            if label:
                write(f"  {label}  ({lr.human(lr.tree_size(output))})")
            for line in unknown_lines(output, indent):
                write(line)
            lines, freed = retention_lines(output, keep, apply, indent, home, keep_pinned)
            for line in lines:
                write(line)
            total += freed
            if label:
                lines, counted = stream_lines(output, label, trees, branches, apply, streams, indent, now, home)
                for line in lines:
                    write(line)
                total += counted
    shared = home / "Android" / "Sdk"
    if real_dir(shared / "system-images"):
        write(f"\n~/Android/Sdk  ({lr.human(lr.tree_size(shared))}): the shared SDK, report only; not for deletion")
    avds, counted = avd_lines(home, apply)
    if avds:
        write("\n~/.android/avd: emulators made by the lab (names starting with pba-); every other AVD is never touched")
        for line in avds:
            write(line)
        total += counted
    lines, counted = harness_lines(home, apply, harness_cache, repository, trees)
    for line in lines:
        write(line)
    total += counted
    for copy in cache_copies(home):
        write(f"\n{copy}  ({lr.human(lr.tree_size(copy))}): a COPY of the harness cache outside ~; report only. "
              "A test home should use `cp -a --reflink=always` (it fails rather than copy 3 GB), not a plain copy.")
    write(f"\n{verb} in total: {lr.human(total)}")
    return total


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="delete (default: only list)")
    parser.add_argument("--keep", type=int, metavar="N", help="finished runs (COMPLETE, with an APK or .aab) to keep per directory (default 3, or PBA_LAB_KEEP)")
    parser.add_argument("--keep-pinned", type=int, metavar="M",
                        help=f"newest KEEP-pinned runs to keep per directory (default {lr.DEFAULT_KEEP_PINNED}, or PBA_LAB_KEEP_PINNED)")
    parser.add_argument("--streams", action="store_true",
                        help="with --apply: also delete dead streams (worktree and branch gone, newest run over 3 days old; "
                             "results/ and lab-debug.keystore stay)")
    parser.add_argument("--harness-cache", action="store_true",
                        help="with --apply: also delete harness cache versions that no inputs.lock.json pins")
    arguments = parser.parse_args(argv)
    try:
        keep, _ = lr.limits(argparse.Namespace(keep=arguments.keep, min_free_gb=None))
        keep_pinned = lr.keep_pinned_limit(arguments)
    except ValueError as error:
        parser.error(str(error))
    home = Path.home()
    usage = os.statvfs(home)
    print(("APPLY: deleting" if arguments.apply else "DRY RUN: nothing is deleted; add --apply to delete")
          + f". Keeping the newest {keep} finished runs and the newest {keep_pinned} pinned runs per directory. "
            f"Disk holding ~: {lr.human(usage.f_bavail * usage.f_frsize)} free of {lr.human(usage.f_blocks * usage.f_frsize)}.")
    trees = worktrees()
    if trees is None:
        print("git worktree list failed: worktree flags are off")
    report(home, keep, arguments.apply, trees, keep_pinned=keep_pinned, streams=arguments.streams,
           harness_cache=arguments.harness_cache, branches=git_branches())
    return 0


if __name__ == "__main__":
    sys.exit(main())
