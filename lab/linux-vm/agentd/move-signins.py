#!/usr/bin/python3
"""move-signins.py [--from droid] [--to agent] [--dry-run]: move the harnesses and their sign-ins between home directories.

Run as root in the Linux VM, once, when jobs move from `droid` to the job user `agent` (backlog §18). Never copies (two
copies of a rotating refresh token log each other out). Each item is chowned to the new user and its absolute symlinks
into the moved items are re-pointed while it is still in the old home (0700, so the new user cannot interfere); then it
is renamed into the new home through directory descriptors opened without following symlinks, refusing to replace
anything. Refuses to start if the homes are on different filesystems (a rename there would copy), if the old home is not
0700, if any item already exists in the new home, or if any process has a file, mapping, working directory or executable
inside an item. Files that mention the old home are only listed. If a run stops, running it again moves the rest.
"""
import argparse
import ctypes
import json
import os
import pathlib
import pwd
import secrets
import stat
import sys

# The five harnesses' sign-ins and state, and their installs (Claude Code updates itself under ~/.local/share/claude).
ITEMS = [
    ".codex", ".claude", ".claude.json", ".gemini", ".pi", ".omp",
    ".local/bin/agy", ".local/bin/claude", ".local/bin/codex", ".local/bin/codex-code-mode-host", ".local/bin/omp",
    ".local/bin/pi", ".local/share/claude", ".local/opt/pi", ".local/state/claude",
]


class Refused(Exception):
    """Nothing was moved."""


class Stopped(Exception):
    """Some items were moved; running again moves the rest."""


def inside(path, roots):
    return any(path == root or path.startswith(root + "/") for root in roots)


def busy(roots, proc="/proc"):
    """{pid: [paths]} of processes with an executable, working directory, root, open or mapped file inside one of
    roots."""
    found = {}
    for entry in os.scandir(proc):
        if not entry.name.isdigit():
            continue
        links = [f"{entry.path}/exe", f"{entry.path}/cwd", f"{entry.path}/root"]
        try:
            links += [f"{entry.path}/fd/{fd}" for fd in os.listdir(f"{entry.path}/fd")]
        except OSError:  # gone, or a kernel thread
            pass
        targets = []
        for link in links:
            try:
                targets.append(os.readlink(link).removesuffix(" (deleted)"))
            except OSError:
                pass
        try:  # mapped files: libraries and add-ons a harness loaded from its install directory
            with open(f"{entry.path}/maps") as maps:
                fields = [line.split(None, 5) for line in maps]
            targets += [f[5].strip().removesuffix(" (deleted)") for f in fields if len(f) == 6]
        except OSError:
            pass
        hits = sorted({t for t in targets if inside(t, roots)})
        if hits:
            found[int(entry.name)] = hits
    return found


def plan(source, target, items, uid, gid):
    """The items to move. Raises Refused if they cannot be moved safely."""
    if os.stat(source).st_dev != os.stat(target).st_dev:
        raise Refused(f"{source} and {target} are on different filesystems; a move there would copy")
    if os.stat(source).st_mode & 0o077:
        raise Refused(f"{source} must be 0700: the new user must not reach items while they are prepared there")
    present = [item for item in items if os.path.lexists(source / item)]
    taken = [item for item in present if os.path.lexists(target / item)]
    if taken:
        raise Refused("already in the new home: " + ", ".join(taken))
    for item in present:
        if os.lstat(source / item).st_dev != os.stat(target).st_dev:
            raise Refused(f"{source / item} is on another filesystem (a mount); a move would copy")
    # A file hard-linked from outside the remaining items would be chowned at its other path too. One the new user
    # already owns gains nothing from the chown: its other names are in an item an interrupted run already moved.
    links = {}
    for item in present:
        top = source / item
        try:
            inner = [] if os.path.islink(top) or not os.path.isdir(top) else \
                [pathlib.Path(r) / n for r, ds, fs in os.walk(top, onerror=fail) for n in ds + fs]
            for path in [top] + inner:
                info = os.lstat(path)
                if not stat.S_ISDIR(info.st_mode) and info.st_nlink > 1 and (info.st_uid, info.st_gid) != (uid, gid):
                    links.setdefault(info.st_ino, [info.st_nlink, []])[1].append(str(path))
        except OSError as error:
            raise Refused(f"cannot read all of {item}: {error}")
    shared = [paths[0] for nlink, paths in links.values() if len(paths) < nlink]
    if shared:
        raise Refused("hard-linked from outside the items: " + ", ".join(sorted(shared)[:10]))
    return present


def fail(error):
    """os.walk's onerror: a directory that cannot be listed stops the item before its rename (a rerun retries it),
    instead of being skipped and moved half-finished."""
    raise error


def chown_tree(path, uid, gid):
    os.lchown(path, uid, gid)
    if os.path.isdir(path) and not os.path.islink(path):
        for root, dirs, files in os.walk(path, onerror=fail):
            for name in dirs + files:
                os.lchown(os.path.join(root, name), uid, gid)


def repoint(path, source, target, roots):
    """Absolute symlinks at or under path that point into one of roots (the items being moved) get the item's new
    place. Returns them as "link -> new target", named by their new place."""
    links = [path] if os.path.islink(path) else []
    if os.path.isdir(path) and not os.path.islink(path):
        links += [pathlib.Path(root) / name for root, dirs, files in os.walk(path, onerror=fail) for name in dirs + files
                  if os.path.islink(os.path.join(root, name))]
    changed = []
    for link in links:
        old = os.readlink(link)
        if os.path.isabs(old) and inside(old, roots):
            new = str(target) + old[len(str(source)):]
            # Made under a fresh temporary name and renamed over the old one: a crash leaves either link, never none,
            # and nothing that already has a name like it is touched (symlink() refuses an existing name).
            info = os.lstat(link)
            while True:
                temporary = f"{link}.move-signins-{secrets.token_hex(4)}"
                try:
                    os.symlink(new, temporary)
                    break
                except FileExistsError:
                    continue
            try:
                os.lchown(temporary, info.st_uid, info.st_gid)
                os.replace(temporary, link)
            except OSError:
                os.unlink(temporary)  # ours: made just above under a name that did not exist
                raise
            changed.append(f"{target / pathlib.Path(link).relative_to(source)} -> {new}")
    return changed


def mentions(path, source, limit=2 << 20):
    """Regular files (up to 2 MB) at or under path that contain the old home's path; listed, never edited."""
    needle, found = (str(source) + "/").encode(), []
    files = [path] if os.path.isfile(path) else [pathlib.Path(r) / n for r, _, fs in os.walk(path) for n in fs]
    for file in files:
        try:
            info = os.lstat(file)  # regular files only: opening a FIFO would block for ever
            if stat.S_ISREG(info.st_mode) and info.st_size <= limit and needle in file.read_bytes():
                found.append(str(file))
        except OSError:
            pass
    return found


def open_parent(target, item, uid, gid):
    """A descriptor for item's parent directory in target, opened one component at a time without following symlinks;
    missing directories are created (0755, owned by the new user). The new user owns target and can put a symlink
    anywhere in it, so nothing inside target is ever resolved by name."""
    fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in pathlib.PurePath(item).parts[:-1]:
            try:
                os.mkdir(part, 0o755, dir_fd=fd)
                created = True
            except FileExistsError:
                created = False
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            if created:
                os.fchown(child, uid, gid)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


_libc = ctypes.CDLL(None, use_errno=True)
AT_FDCWD, RENAME_NOREPLACE = -100, 1


def rename_noreplace(src, dir_fd, name):
    """rename(2) into a directory descriptor; fails if the name exists (never replaces what the new user put there)."""
    if _libc.renameat2(AT_FDCWD, os.fsencode(src), dir_fd, os.fsencode(name), RENAME_NOREPLACE) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), name)


def move(source, target, uid, gid, items=ITEMS, dry_run=False, proc="/proc"):
    """Each item is finished (chowned, its symlinks re-pointed) while still in the old home, which the new user cannot
    enter, then renamed into the new home in one step. An interrupted run leaves each item untouched, finished but not
    moved, or moved; running again moves the rest."""
    source, target = pathlib.Path(source), pathlib.Path(target)
    present = plan(source, target, items, uid, gid)
    roots = [str(source / item) for item in present]
    using = busy(roots, proc)
    # Links are re-pointed into every item, also those an interrupted run already moved.
    every = [str(source / item) for item in items]
    if using:
        raise Refused("in use: " + json.dumps(using))
    found = [str(target / pathlib.Path(f).relative_to(source)) for item in present for f in mentions(source / item, source)]
    report = {"moved": [], "absent": [item for item in items if item not in present], "symlinks_repointed": [],
              # mostly session transcripts and logs; the first few show what kind
              "files_mentioning_old_home": {"count": len(found), "first": sorted(found)[:20]}}
    if dry_run:
        return dict(report, moved=present)
    for item in present:
        try:
            report["symlinks_repointed"] += repoint(source / item, source, target, every)
            chown_tree(source / item, uid, gid)
            fd = open_parent(target, item, uid, gid)
            try:
                rename_noreplace(source / item, fd, pathlib.PurePath(item).name)
            finally:
                os.close(fd)
        except OSError as error:
            raise Stopped(f"stopped at {item}: {error}; moved so far: {report['moved']}; run again to move the rest")
        report["moved"].append(item)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--from", dest="source", default="droid")
    parser.add_argument("--to", dest="target", default="agent")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if os.geteuid() != 0:
        sys.exit("run as root")
    source, target = pwd.getpwnam(args.source), pwd.getpwnam(args.target)
    try:
        report = move(source.pw_dir, target.pw_dir, target.pw_uid, target.pw_gid, dry_run=args.dry_run)
    except Refused as error:
        sys.exit(f"nothing moved: {error}")
    except Stopped as error:
        sys.exit(str(error))
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
